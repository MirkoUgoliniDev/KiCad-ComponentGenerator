"""@brief Review 2026-11-21, RK4-L1: races between ``run_test_halves.py both`` and ``clean_test_temp.py``.

Three gaps, each with a positive and a structurally different negative case:

1. ``both`` used to check full-1/full-2 BEFORE taking its lock, so a clean
   with ``--include-slots`` could take full-1 in between (finding the lock
   still free) and waste the run. Now the lock is held while the checks run,
   and given back when they refuse.
2. ``SlotLock.is_held`` probes by taking a free lock for an instant and never
   retried: two probes meeting there read a free lock as held. It now retries
   for ``ACQUIRE_RETRY_S`` like ``SlotLock.acquire``.
3. An error of the ``both`` lock check made after a full slot's lock was
   taken left that slot locked; the check now sits inside the ``finally``
   that gives the slot back.

Every folder lives under pytest's ``tmp_path``, never in the real `.venv`.
"""
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import clean_test_temp as ct  # noqa: E402


def _halves(monkeypatch, tmp_path):
    """@brief run_test_halves with its default slots under `tmp_path`, a recording run_half and evidence in full-1.

    @param monkeypatch pytest's monkeypatch fixture.
    @param tmp_path pytest's temporary folder, made a fake virtual
        environment (``pyvenv.cfg``) so that `ct.clean` accepts it.
    @return (module, slots by half, recorded commands, evidence file in full-1).
    """
    import run_test_halves as halves
    for name in ("GITHUB_ACTIONS", "PYTEST_ADDOPTS", ct.BOTH_RUN_ENV):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "pyvenv.cfg").write_text("home = x\n")
    slots = {half: tmp_path / ct.WORK_DIR_NAME / f"full-{half}" for half in (1, 2)}
    monkeypatch.setattr(halves, "DEFAULT_BASETEMPS", slots)
    evidence = slots[1] / "test_failed0" / "kept.sqlite3"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("evidence")
    calls = []

    def record(command, timeout_s=None, env=None):
        """Record the pytest command instead of running it."""
        calls.append(command)
        return 0

    monkeypatch.setattr(halves, "run_half", record)
    return halves, slots, calls, evidence


# ── 1. The both lock is held while the slots are checked ────────────────


def test_a_clean_during_the_slot_checks_of_both_finds_the_lock_held_and_keeps_full_1(tmp_path, monkeypatch):
    """@brief Positive: a clean running while `both` checks its slots finds them busy; `both` runs both halves.

    Before the fix the clean ran in that gap with the `both` lock free,
    emptied full-1 and the first half was refused at its slot lock.
    """
    halves, _slots, calls, evidence = _halves(monkeypatch, tmp_path)
    real_problem = halves.slot_problem
    seen = []

    def clean_in_the_gap(mode, extra, holding_both_lock=False):
        """A clean with --include-slots runs exactly while `both` checks its slots."""
        seen.append((halves.both_lock().is_held(), holding_both_lock))
        seen.append(ct.clean(tmp_path, delete=True, include_slots=True, measure=False))
        return real_problem(mode, extra, holding_both_lock)

    monkeypatch.setattr(halves, "slot_problem", clean_in_the_gap)
    assert halves.main(["both"]) == 0
    assert seen[0] == (True, True), "the both lock is held while its slots are checked"
    assert seen[1].busy_slots == ["pytest-work/full-1"] and seen[1].removed == []
    assert evidence.read_text() == "evidence"
    assert len(calls) == 2, "both halves ran"
    assert not halves.both_lock().is_held(), "given back at the end"


def test_with_the_both_lock_free_the_same_clean_empties_full_1(tmp_path, monkeypatch):
    """@brief Negative: the same clean with no `both` holding its lock takes full-1 and empties it.

    So the slot of the positive case is kept by the lock held during the
    checks, not by anything else in the clean.
    """
    halves, _slots, _calls, evidence = _halves(monkeypatch, tmp_path)
    report = ct.clean(tmp_path, delete=True, include_slots=True, measure=False)
    assert report.removed == ["pytest-work/full-1"] and not evidence.exists()
    assert not halves.both_lock().is_held()


def test_a_refused_both_gives_its_lock_back_and_empties_nothing(tmp_path, monkeypatch):
    """@brief Positive: full-2 in use, `both` refuses (exit 2) holding its lock during the check, then frees it.

    Negative in the same test: a lone `first` while the lock is free and
    full-2 is in use runs (its own slot), so the refusal comes from the
    `both` checks, not from the lock left behind.
    """
    halves, slots, calls, evidence = _halves(monkeypatch, tmp_path)
    real_problem = halves.slot_problem
    held_during = []

    def watch(mode, extra, holding_both_lock=False):
        """Record whether the both lock is held while the checks run."""
        held_during.append(halves.both_lock().is_held())
        return real_problem(mode, extra, holding_both_lock)

    monkeypatch.setattr(halves, "slot_problem", watch)
    holder = ct.SlotLock(slots[2])
    holder.acquire()
    try:
        assert halves.main(["both"]) == 2 and calls == []
        assert held_during == [True]
        assert not halves.both_lock().is_held(), "a refusal gives the lock back"
        assert evidence.read_text() == "evidence", "nothing emptied before the checks"
        assert halves.main(["first"]) == 0 and len(calls) == 1
        assert held_during[1] is False, "a lone half takes no lock"
    finally:
        holder.release()


def test_an_error_in_the_slot_checks_gives_the_both_lock_back(tmp_path, monkeypatch):
    """@brief Positive: the checks raise; the lock is not left held. Negative: no error, the run goes on."""
    halves, _slots, calls, _evidence = _halves(monkeypatch, tmp_path)

    def broken(mode, extra, holding_both_lock=False):
        """A check that fails with an operating-system error."""
        raise OSError("probe failed")

    with monkeypatch.context() as patch:
        patch.setattr(halves, "slot_problem", broken)
        with pytest.raises(OSError):
            halves.main(["both"])
    assert not halves.both_lock().is_held()
    assert calls == []
    assert halves.main(["both"]) == 0 and len(calls) == 2


# ── 2. A probe never makes a concurrent probe or acquire fail ───────────


def _lock_file(tmp_path) -> ct.SlotLock:
    """@brief A slot lock whose lock file exists and is free (taken and given back once).

    @param tmp_path pytest's temporary folder.
    @return The unacquired lock.
    """
    lock = ct.SlotLock(tmp_path / ct.WORK_DIR_NAME / "agent-3")
    lock.acquire()
    lock.release()
    return lock


def test_a_probe_meeting_another_probe_reads_a_free_lock_as_free(tmp_path, monkeypatch):
    """@brief Positive: the first attempt finds the lock taken by another probe's instant; it retries and reads free."""
    lock = _lock_file(tmp_path)
    real_try = ct.SlotLock._try_lock_once
    attempts = []

    def taken_once(fd):
        """The first attempt meets another probe holding the lock; later ones are real."""
        attempts.append(fd)
        return False if len(attempts) == 1 else real_try(fd)

    monkeypatch.setattr(ct.SlotLock, "_try_lock_once", staticmethod(taken_once))
    assert lock.is_held() is False
    assert len(attempts) >= 2, "it tried again"


def test_a_lock_given_back_within_the_retry_reads_free_and_a_held_one_reads_held(tmp_path):
    """@brief Positive: a lock released after a quarter of the retry reads free. Negative: one held throughout reads held."""
    lock = _lock_file(tmp_path)
    holder = ct.SlotLock(tmp_path / ct.WORK_DIR_NAME / "agent-3")
    holder.acquire()
    releaser = threading.Timer(ct.ACQUIRE_RETRY_S / 4, holder.release)
    releaser.start()
    try:
        assert lock.is_held() is False
    finally:
        releaser.join()
    holder.acquire()
    try:
        started = time.monotonic()
        assert lock.is_held() is True
        assert time.monotonic() - started >= ct.ACQUIRE_RETRY_S * 0.9, "it retried before answering"
    finally:
        holder.release()


def test_both_is_not_refused_by_a_full_slot_probed_at_the_same_instant(tmp_path, monkeypatch):
    """@brief Positive: full-1 taken for an instant (a probe) while `both` checks: `both` runs. Negative: held throughout, refused."""
    halves, slots, calls, _evidence = _halves(monkeypatch, tmp_path)
    prober = ct.SlotLock(slots[1])
    prober.acquire()
    releaser = threading.Timer(ct.ACQUIRE_RETRY_S / 4, prober.release)
    releaser.start()
    try:
        assert halves.main(["both"]) == 0 and len(calls) == 2
    finally:
        releaser.join()
    calls.clear()
    prober.acquire()
    try:
        assert halves.main(["both"]) == 2 and calls == []
    finally:
        prober.release()


# ── 3. An error after a full slot's lock is taken gives the slot back ───


def _clean_venv(root: Path) -> tuple[Path, Path]:
    """@brief A fake virtual environment whose ``pytest-work`` holds full-1 with evidence.

    @param root pytest's temporary folder.
    @return (venv, pytest-work).
    """
    venv = root / "venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = x\n")
    work = venv / ct.WORK_DIR_NAME
    evidence = work / "full-1" / "test_failed0" / "kept.sqlite3"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("evidence")
    return venv, work


def test_an_error_in_the_both_check_after_the_slot_lock_releases_the_slot(tmp_path, monkeypatch):
    """@brief Positive: the second check of the both lock (full-1 held) raises: full-1 is given back and kept."""
    venv, work = _clean_venv(tmp_path)
    real_is_held = ct.SlotLock.is_held
    both_checks = []

    def second_check_fails(self):
        """The check of the both lock made while full-1 is held raises."""
        if self.path.name == f"{ct.BOTH_LOCK_NAME}.lock":
            both_checks.append(self.path.name)
            if len(both_checks) == 2:
                raise OSError("probe failed")
        return real_is_held(self)

    monkeypatch.setattr(ct.SlotLock, "is_held", second_check_fails)
    with pytest.raises(OSError):
        ct.clean(venv, delete=True, include_slots=True, measure=False)
    assert len(both_checks) == 2
    assert real_is_held(ct.SlotLock(work / "full-1")) is False, "the slot lock was given back"
    assert (work / "full-1" / "test_failed0" / "kept.sqlite3").is_file()


def test_without_an_error_the_idle_full_slot_is_emptied_and_given_back(tmp_path):
    """@brief Negative: the same clean with a working check empties full-1 and leaves its lock free."""
    venv, work = _clean_venv(tmp_path)
    report = ct.clean(venv, delete=True, include_slots=True, measure=False)
    assert report.removed == ["pytest-work/full-1"] and not (work / "full-1").exists()
    assert ct.SlotLock(work / "full-1").is_held() is False
