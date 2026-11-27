"""@brief Review 2026-11-21, S3-F1: `clean_test_temp.py --include-slots` never empties a full slot of a running ``both``.

During the second half of a ``both`` the first half's slot (full-1) has a
free lock of its own, yet it holds that half's evidence of failed tests.
Positive case: with the ``both`` lock held, full-1 is reported busy and kept
although nothing holds its own lock. Negative cases, structurally different:
without the ``both`` lock the same idle full-1 is emptied; with the ``both``
lock held, a slot that is not a full slot (focused, agent-1) is still emptied.
Every folder lives under pytest's own ``tmp_path``, never in the real `.venv`.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import clean_test_temp as ct  # noqa: E402


def _fake_venv(root: Path) -> tuple[Path, Path]:
    """A fake virtual environment whose ``pytest-work`` holds full-1, full-2, focused and agent-1 with files."""
    venv = root / "venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = x\n")
    work = venv / ct.WORK_DIR_NAME
    for slot in ("full-1", "full-2", "focused", "agent-1"):
        evidence = work / slot / "test_failed0" / "kept.sqlite3"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("evidence")
    return venv, work


def test_while_a_both_runs_the_idle_first_half_slot_is_kept_as_busy(tmp_path):
    """Positive: the both lock held and full-2 running; full-1's own lock is free, still kept."""
    venv, work = _fake_venv(tmp_path)
    both = ct.SlotLock(work / ct.BOTH_LOCK_NAME)
    both.acquire()
    second_half = ct.SlotLock(work / "full-2")
    second_half.acquire()
    try:
        assert not ct.SlotLock(work / "full-1").is_held()
        report = ct.clean(venv, delete=True, include_slots=True)
    finally:
        second_half.release()
        both.release()
    assert (work / "full-1" / "test_failed0" / "kept.sqlite3").is_file()
    assert (work / "full-2" / "test_failed0" / "kept.sqlite3").is_file()
    assert sorted(report.busy_slots) == ["pytest-work/full-1", "pytest-work/full-2"]
    # Slots that do not belong to the both are emptied as before.
    assert not (work / "focused").exists() and not (work / "agent-1").exists()
    assert "pytest-work/focused" in report.removed and "pytest-work/agent-1" in report.removed


def test_between_the_halves_both_full_slots_are_kept(tmp_path):
    """Positive: the both lock held while no half runs (between the halves): both full slots stay."""
    venv, work = _fake_venv(tmp_path)
    both = ct.SlotLock(work / ct.BOTH_LOCK_NAME)
    both.acquire()
    try:
        report = ct.clean(venv, delete=True, include_slots=True)
    finally:
        both.release()
    assert (work / "full-1").is_dir() and (work / "full-2").is_dir()
    assert sorted(report.busy_slots) == ["pytest-work/full-1", "pytest-work/full-2"]


def test_without_a_both_the_idle_full_slots_are_emptied(tmp_path):
    """Negative: no both lock (a lock file left by an ended run is not held): idle full slots go."""
    venv, work = _fake_venv(tmp_path)
    ended = ct.SlotLock(work / ct.BOTH_LOCK_NAME)
    ended.acquire()
    ended.release()
    assert (work / f"{ct.BOTH_LOCK_NAME}.lock").is_file()
    report = ct.clean(venv, delete=True, include_slots=True)
    assert report.busy_slots == []
    assert not (work / "full-1").exists() and not (work / "full-2").exists()
    assert "pytest-work/full-1" in report.removed and "pytest-work/full-2" in report.removed


def test_listing_during_a_both_deletes_nothing_and_main_names_the_kept_slots(tmp_path, capsys):
    """Listing never deletes; --yes --include-slots during a both names the full slots and exits 1."""
    venv, work = _fake_venv(tmp_path)
    both = ct.SlotLock(work / ct.BOTH_LOCK_NAME)
    both.acquire()
    try:
        listed = ct.clean(venv, delete=False, include_slots=True)
        assert listed.busy_slots == [] and (work / "focused").is_dir()
        status = ct.main(["--yes", "--include-slots", "--no-size", "--venv", str(venv)])
    finally:
        both.release()
    out = capsys.readouterr().out
    assert status == 1
    assert "Slot in use by a running pytest, left alone: pytest-work/full-1" in out
    assert (work / "full-1").is_dir() and not (work / "focused").exists()
