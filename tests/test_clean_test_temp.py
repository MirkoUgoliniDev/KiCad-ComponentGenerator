"""@brief tools/clean_test_temp.py and the fixed base temp slots (binding user rule, 2026-11-20).

On 2026-11-20 `.venv` held 1.1 TB: a new ``--basetemp`` per run, never
deleted, each test with its own profile database. Each rule has a positive
and a negative case that differ structurally: listing deletes nothing while
``--yes`` deletes; a folder carrying the suite's marker goes while a folder
without it (whatever its shape), protected folders and root files stay; a
slot is allowed while a new name (also one level below a slot) is refused; a
slot is taken once while a second taker is refused; a passed test loses its
databases while a failed one (also in teardown) keeps them; links are never
followed.
"""
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import clean_test_temp as ct  # noqa: E402


def _base_temp(folder: Path) -> Path:
    """Make `folder` look like a base temp of this suite: a test folder and the marker."""
    (folder / "test_one0").mkdir(parents=True)
    (folder / "test_one0" / "profiles.sqlite3").write_bytes(b"\0" * 1000)
    ct.write_marker(folder)
    return folder


def _venv(root: Path) -> Path:
    """A fake virtual environment: environment folders, user data, two base temps, root files."""
    venv = root / "venv"
    (venv / "Lib" / "site-packages").mkdir(parents=True)
    (venv / "Lib" / "site-packages" / "keep.py").write_text("x = 1\n")
    (venv / "backup-consolidati").mkdir()
    (venv / "backup-consolidati" / "accepted.sqlite3").write_bytes(b"user data")
    (venv / "pyvenv.cfg").write_text("home = x\n")
    (venv / "claude-run.log").write_text("log\n")
    for name in ("claude-test-a", "fix-e-run3"):
        _base_temp(venv / name)
    return venv


# ── Listing and deleting ────────────────────────────────────────────────

def test_listing_finds_the_work_folders_and_deletes_nothing(tmp_path):
    venv = _venv(tmp_path)
    report = ct.clean(venv)
    assert report.found == ["claude-test-a", "fix-e-run3"] and report.size > 2000
    assert report.removed == [] and (venv / "claude-test-a").is_dir() and (venv / "fix-e-run3").is_dir()


def test_yes_deletes_the_work_folders_and_keeps_protected_folders_and_root_files(tmp_path):
    venv = _venv(tmp_path)
    report = ct.clean(venv, delete=True)
    assert sorted(report.removed) == ["claude-test-a", "fix-e-run3"] and report.freed == report.size
    assert not report.left
    assert not (venv / "claude-test-a").exists() and not (venv / "fix-e-run3").exists()
    assert (venv / "Lib" / "site-packages" / "keep.py").is_file()
    assert (venv / "backup-consolidati" / "accepted.sqlite3").read_bytes() == b"user data"
    assert (venv / "pyvenv.cfg").is_file() and (venv / "claude-run.log").is_file()


def test_a_folder_without_the_marker_is_never_deleted_whatever_its_shape(tmp_path):
    """Review 2026-11-20 (second round, finding 1): dated backups, numbered training runs
    and an empty folder have the shape of a base temp but no marker: user data, kept."""
    venv = _venv(tmp_path)
    (venv / "backups" / "2026-11-19").mkdir(parents=True)
    (venv / "backups" / "2026-11-19" / "accepted.sqlite3").write_bytes(b"backup")
    (venv / "yolo-runs" / "train3").mkdir(parents=True)
    (venv / "empty-user-folder").mkdir()
    (venv / "old-run" / "test_x0").mkdir(parents=True)
    assert ct.inspect(venv).suspects == ["old-run"], "unmarked but test-shaped: shown by the warning"
    report = ct.clean(venv, delete=True)
    assert report.unknown == ["backups", "empty-user-folder", "old-run", "yolo-runs"]
    assert (venv / "backups" / "2026-11-19" / "accepted.sqlite3").read_bytes() == b"backup"
    assert (venv / "yolo-runs" / "train3").is_dir() and (venv / "empty-user-folder").is_dir()
    assert (venv / "old-run" / "test_x0").is_dir(), "a suspect is shown, never deleted"
    assert sorted(report.removed) == ["claude-test-a", "fix-e-run3"]


def test_environment_folders_are_kept_in_any_case_and_layout(tmp_path):
    """First round, finding 4: the environment's folders are never work folders, even marked."""
    venv = _venv(tmp_path)
    for name in ("bin", "lib", "include", "DLLs"):
        _base_temp(venv / name)  # marked on purpose: the name alone protects them
    report = ct.clean(venv, delete=True)
    assert all((venv / name).is_dir() for name in ("bin", "lib", "include", "DLLs"))
    assert sorted(report.removed) == ["claude-test-a", "fix-e-run3"]


def test_a_folder_without_pyvenv_cfg_is_refused_and_left_intact(tmp_path):
    venv = _venv(tmp_path)
    (venv / "pyvenv.cfg").unlink()
    with pytest.raises(ct.NotAVirtualEnvironment):
        ct.clean(venv, delete=True)
    assert (venv / "claude-test-a").is_dir() and (venv / "fix-e-run3").is_dir()
    assert ct.main(["--yes", "--venv", str(venv)]) == 2


def test_a_read_only_file_does_not_stop_the_removal(tmp_path):
    venv = _venv(tmp_path)
    locked = venv / "claude-test-a" / "test_one0" / "profiles.sqlite3"
    os.chmod(locked, stat.S_IREAD)
    report = ct.clean(venv, delete=True)
    assert "claude-test-a" in report.removed and not (venv / "claude-test-a").exists()


def test_main_lists_by_default_and_says_how_to_delete(tmp_path, capsys):
    venv = _venv(tmp_path)
    assert ct.main(["--venv", str(venv)]) == 0
    text = capsys.readouterr().out
    assert "Test work folders" in text and ": 2," in text and "--yes" in text
    assert (venv / "claude-test-a").is_dir()


def _junction(link: Path, target: Path) -> None:
    """Create a Windows junction (no administrator rights needed)."""
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_junction_is_never_followed(tmp_path):
    """Positive: a junction inside a work folder goes, its target stays; the file walk
    does not enter it. Negative: a top-level junction is reported and left alone."""
    venv = _venv(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.sqlite3").write_text("keep me")
    # Inside a test's folder, where tests create junctions.
    _junction(venv / "claude-test-a" / "test_one0" / "link", outside)
    _junction(venv / "top-link", outside)
    assert not [e for e in ct.iter_files(venv / "claude-test-a") if e.name == "precious.sqlite3"]
    report = ct.clean(venv, delete=True)
    assert "claude-test-a" in report.removed and report.links == ["top-link"]
    assert (outside / "precious.sqlite3").read_text() == "keep me"
    assert (venv / "top-link").exists()


# ── Which base temps are allowed ────────────────────────────────────────

def test_a_slot_or_a_child_below_its_parent_or_a_path_outside_the_repository_is_allowed(tmp_path):
    repo = tmp_path / "repo"
    focused = repo / ".venv" / "pytest-work" / "focused"
    assert ct.basetemp_problem(None, repo) is None
    assert ct.basetemp_problem(focused, repo) is None
    assert ct.basetemp_problem(repo / ".venv" / "pytest-work" / "full-2", repo) is None
    holder = ct.SlotLock(focused)
    holder.acquire()  # the parent run holds its slot while its children run
    try:
        assert ct.basetemp_problem(focused / "test_x0" / "child", repo, parent=focused) is None, "a child run"
    finally:
        holder.release()
    assert ct.basetemp_problem(tmp_path / "elsewhere" / "run", repo) is None, "outside the repository"


def test_the_repository_or_a_folder_containing_it_is_refused(tmp_path):
    """Sixth round, finding 1: pytest empties its base temp, so an ancestor of the checkout
    would delete it. Negative: a sibling folder outside the repository stays allowed."""
    repo = tmp_path / "parent" / "repo"
    repo.mkdir(parents=True)
    for bad in (repo, repo.parent, tmp_path, Path(repo.anchor), repo / ".venv", repo / ".venv" / "pytest-work"):
        problem = ct.basetemp_problem(bad, repo)
        assert problem and "folder that contains one of them" in problem, bad
    assert ct.basetemp_problem(repo.parent / "sibling-run", repo) is None


@pytest.mark.skipif(os.name != "nt", reason="device and UNC spellings are Windows forms")
def test_device_volume_and_network_spellings_are_refused(tmp_path):
    """Sixth round, finding 2: such spellings are not mapped back to the drive, so they
    could name a slot without its lock. Negative: the long-path prefix before a drive
    letter is ordinary and allowed outside the repository."""
    repo = tmp_path / "repo"
    slot_tail = str(repo / ".venv" / "pytest-work" / "agent-1")[3:]
    for bad in ("\\\\?\\Volume{00000000-0000-0000-0000-000000000000}\\" + slot_tail,
                "\\\\?\\UNC\\localhost\\c$\\" + slot_tail,
                "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume3\\" + slot_tail,
                "\\\\localhost\\c$\\" + slot_tail):
        problem = ct.basetemp_problem(bad, repo)
        assert problem and "drive path" in problem, bad
    assert ct.basetemp_problem("\\\\?\\" + str(tmp_path / "elsewhere"), repo) is None


@pytest.mark.skipif(os.name != "nt", reason="drive letters are a Windows form")
def test_a_drive_letter_mapped_to_a_share_is_refused_with_its_own_reason(tmp_path, monkeypatch):
    """Seventh and eighth rounds: `net use Y: \\\\localhost\\c$` resolves to UNC, never to the
    local drive, so it could alias a slot without its lock. Negative: a local drive path,
    also with the `\\\\?\\` prefix, is still accepted outside the repository."""
    repo = tmp_path / "repo"
    real = ct._canonical

    def fake_canonical(path):
        text = str(path)
        if text[:2].upper() == "Y:":
            return Path("\\\\localhost\\c$" + text[2:])
        return real(path)

    monkeypatch.setattr(ct, "_canonical", fake_canonical)
    problem = ct.basetemp_problem("Y:\\Lavori\\repo\\.venv\\pytest-work\\agent-1", repo)
    assert problem and "mapped to a network share" in problem
    assert ct.basetemp_problem(tmp_path / "local-run", repo) is None
    assert ct.basetemp_problem("\\\\?\\" + str(tmp_path / "local-run"), repo) is None


@pytest.mark.skipif(os.name != "nt", reason="paths differ only by case on Windows alone")
def test_on_windows_a_slot_is_recognised_in_any_case(tmp_path):
    repo = tmp_path / "repo"
    assert ct.basetemp_problem(repo / ".VENV" / "Pytest-Work" / "AGENT-3", repo) is None


def test_a_new_name_in_the_repository_is_refused_also_one_level_below_a_slot(tmp_path):
    """Negative twin. First round, finding 2: `focused/run-<n>` with a new n per run piles
    up exactly as before, so below a slot only a child of the declaring parent run is allowed."""
    repo = tmp_path / "repo"
    work = repo / ".venv" / "pytest-work"
    for bad in (repo / ".venv" / "claude-test-m12l", work / "my-run", repo / "tmp-run",
                work / "agent-9", work / "full", work / "focused" / "run-123"):
        problem = ct.basetemp_problem(bad, repo)
        assert problem and ".venv/pytest-work/focused" in problem, bad
    # CONTRACT CHANGED (seventh round): pytest-work itself holds every slot, so it is
    # refused as a folder that contains them, no longer as «not a slot».
    assert "folder that contains one of them" in ct.basetemp_problem(work, repo)
    assert ct.basetemp_problem(work / "focused" / "run-123", repo, parent=work / "full-1"), \
        "below a slot, but not below the declaring parent"


@pytest.mark.skipif(os.name != "nt", reason="the long-path prefix is a Windows form")
def test_the_long_path_prefix_does_not_hide_a_path_inside_the_repository(tmp_path):
    """First round, finding 7: `\\\\?\\C:\\...` is the same place as `C:\\...`."""
    repo = tmp_path / "repo"
    (repo / ".venv").mkdir(parents=True)
    assert ct.basetemp_problem("\\\\?\\" + str(repo / ".venv" / "claude-x"), repo)
    assert ct.basetemp_problem("\\\\?\\" + str(repo / ".venv" / "pytest-work" / "full-1"), repo) is None


def test_inside_a_worktree_the_main_repository_venv_is_inside_too(tmp_path):
    """First round, finding 7: a run in a worktree under .claude/worktrees must not treat the
    main repository's .venv as outside. Negative: a plain checkout has only its own root."""
    main = tmp_path / "main"
    worktree = main / ".claude" / "worktrees" / "w1"
    (main / ".git" / "worktrees" / "w1").mkdir(parents=True)
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'w1'}\n")
    assert ct.basetemp_problem(main / ".venv" / "claude-x", worktree)
    assert ct.basetemp_problem(main / ".venv" / "pytest-work" / "full-1", worktree) is None
    assert ct.repository_roots(main) == [ct._canonical(main)]


def test_run_test_halves_gives_each_half_its_own_slot_only_when_no_base_temp_is_given(monkeypatch):
    """Second round, finding 5: one slot per half, so the second never wipes the first one's evidence."""
    import run_test_halves as halves
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    first, second = halves.with_default_basetemp(["-x"], 1), halves.with_default_basetemp(["-x"], 2)
    assert first == ["-x", f"--basetemp={halves.DEFAULT_BASETEMPS[1]}"] and first != second
    assert all(ct.slot_name(path) for path in halves.DEFAULT_BASETEMPS.values()), "both are fixed slots"
    assert halves.with_default_basetemp(["--basetemp=x"], 2) == ["--basetemp=x"]
    assert halves.with_default_basetemp(["--basetemp", "x"], 1) == ["--basetemp", "x"]
    monkeypatch.setenv("PYTEST_ADDOPTS", "--basetemp=y")
    assert halves.with_default_basetemp(["-x"], 1) == ["-x"], "never override PYTEST_ADDOPTS"
    monkeypatch.delenv("PYTEST_ADDOPTS")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert halves.with_default_basetemp(["-x"], 1) == ["-x"], "pytest's own temp folder on CI"


# ── Slots: one run each ─────────────────────────────────────────────────

def test_a_slot_is_taken_by_one_run_at_a_time(tmp_path):
    """First round, finding 1: the second taker is refused while the first holds it, and gets it after."""
    slot = tmp_path / "pytest-work" / "focused"
    first, second = ct.SlotLock(slot), ct.SlotLock(slot)
    first.acquire()
    try:
        with pytest.raises(ct.SlotBusy):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


def test_a_lock_file_that_cannot_be_created_is_a_slot_error_not_a_crash(tmp_path):
    """Second round, finding 8: a clear SlotError, not a raw PermissionError from pytest_configure."""
    blocker = tmp_path / "pytest-work"
    blocker.write_text("a file where the folder should be")
    with pytest.raises(ct.SlotError) as raised:
        ct.SlotLock(blocker / "focused").acquire()
    assert not isinstance(raised.value, ct.SlotBusy) and "lock file" in str(raised.value)


@pytest.mark.skipif(os.name != "nt", reason="an open file blocks its deletion only on Windows")
def test_a_file_held_open_in_a_slot_is_named_instead_of_failing_every_test(tmp_path):
    """First round, finding 1: what pytest's own emptying turned into an error in every test is reported once."""
    slot = tmp_path / "pytest-work" / "focused"
    (slot / "test_a0").mkdir(parents=True)
    held = open(slot / "test_a0" / "held.txt", "w")
    try:
        outcome = ct.empty_slot(slot)
        assert outcome.left and outcome.left[0].endswith("held.txt") and not outcome.access_denied
    finally:
        held.close()
    assert ct.empty_slot(slot).left == [] and not slot.exists()


def test_a_permission_refusal_is_told_apart_from_a_file_held_open(tmp_path, monkeypatch):
    """Second round, finding 2: a slot made by an elevated run needs an administrator, not
    «end the process holding the file». Negative: a sharing violation is not access denied."""
    slot = tmp_path / "pytest-work" / "focused"
    (slot / "test_a0").mkdir(parents=True)
    (slot / "test_a0" / "x.txt").write_text("x")

    def refuse(code):
        """An rmtree whose removal of the one file fails, also on the retry, with Windows error `code`."""
        def fake_rmtree(path, onexc=None):
            def remove(_target):
                error = PermissionError(13, "refused")
                error.winerror = code
                raise error
            try:
                remove(None)
            except PermissionError as first:
                onexc(remove, str(slot / "test_a0" / "x.txt"), first)
        return fake_rmtree

    monkeypatch.setattr(ct.shutil, "rmtree", refuse(ct._ERROR_ACCESS_DENIED))
    assert ct.empty_slot(slot).access_denied
    if os.name == "nt":
        monkeypatch.setattr(ct.shutil, "rmtree", refuse(ct._ERROR_SHARING_VIOLATION))
        assert not ct.empty_slot(slot).access_denied


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_base_temp_reached_through_a_link_in_the_repository_is_refused(tmp_path):
    """Fourth round, findings 1-2: a slot that is a junction to another drive, or a
    `.venv` moved away through a junction, must not count as «outside the repository»:
    pytest would empty the target. Negative: the same slot as a real folder is allowed."""
    repo = tmp_path / "repo"
    (repo / ".venv" / "pytest-work").mkdir(parents=True)
    elsewhere = tmp_path / "other-drive"
    elsewhere.mkdir()
    slot = repo / ".venv" / "pytest-work" / "agent-1"
    _junction(slot, elsewhere)
    problem = ct.basetemp_problem(slot, repo)
    assert problem and "link or junction" in problem and ct.basetemp_is_link(slot)
    real = repo / ".venv" / "pytest-work" / "agent-2"
    real.mkdir()
    assert ct.basetemp_problem(real, repo) is None and ct.slot_name(real, repo) == "agent-2"

    # Fifth round, finding 1: the same places spelt through a junction ABOVE the root.
    above = tmp_path / "J"
    _junction(above, repo)
    assert ct.basetemp_problem(above / ".venv" / "pytest-work" / "agent-1", repo), "linked slot via J"
    assert ct.basetemp_problem(above / ".venv" / "pytest-work" / "agent-2", repo) is None
    assert ct.slot_name(above / ".venv" / "pytest-work" / "agent-2", repo) == "agent-2", "same slot, any spelling"
    assert ct.basetemp_problem(above / ".venv" / "claude-new-name", repo), "a new name via J"

    moved = tmp_path / "repo2"
    moved.mkdir()
    venv_elsewhere = tmp_path / "venv-elsewhere"
    (venv_elsewhere / "pytest-work").mkdir(parents=True)
    _junction(moved / ".venv", venv_elsewhere)
    assert ct.basetemp_problem(moved / ".venv" / "claude-new-name", moved), "a moved .venv keeps the rule"
    # Seventh round, finding 1: the moved venv's real place and its ancestors are protected too.
    for bad in (venv_elsewhere, tmp_path):
        problem = ct.basetemp_problem(bad, moved)
        assert problem and "folder that contains one of them" in problem, bad
    assert ct.basetemp_problem(tmp_path / "sibling-of-the-venv", moved) is None
    assert ct.slot_name(moved / ".venv" / "pytest-work" / "full-1", moved) == "full-1", \
        "a moved .venv keeps its slots (and so its lock)"
    above = tmp_path / "J2"
    _junction(above, moved)
    assert ct.basetemp_problem(above / ".venv" / "claude-new-name", moved), "moved .venv reached via J"


def test_a_parent_base_temp_is_trusted_only_when_it_is_itself_allowed(tmp_path):
    """Fifth round, finding 4, and sixth round, finding 4: the parent comes from the
    environment. Positive: below a slot parent whose run holds the slot's lock, the child is
    allowed. Negatives: the same parent with nobody holding the slot (a stale or forged
    variable), and a parent that is the .venv itself (not a slot), open nothing."""
    repo = tmp_path / "repo"
    focused = repo / ".venv" / "pytest-work" / "focused"
    child = focused / "test_a0" / "child"
    holder = ct.SlotLock(focused)
    holder.acquire()
    try:
        assert ct.basetemp_problem(child, repo, parent=focused) is None
    finally:
        holder.release()
    assert ct.basetemp_problem(child, repo, parent=focused), "nobody holds the slot: a stale parent"
    assert ct.basetemp_problem(repo / ".venv" / "claude-new", repo, parent=repo / ".venv")
    # Seventh round, finding 2: a parent that CONTAINS the repository opens nothing.
    for ancestor in (repo.parent, tmp_path):
        assert ct.basetemp_problem(repo / ".venv" / "claude-new", repo, parent=ancestor), ancestor
    outside = tmp_path / "outside" / "run"
    assert ct.basetemp_problem(repo / ".venv" / "claude-new", repo, parent=outside), \
        "a parent outside is valid, but the child is not below it"


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_the_harness_refuses_a_linked_base_temp_and_keeps_the_target(tmp_path):
    """Fourth and fifth rounds, through the real conftest: exit 4 and the target's files
    intact. The refusal does not depend on where this run's tmp folder is (inside the
    repository locally, under %TEMP% on GitHub): a linked base temp is refused everywhere."""
    from test_test_infrastructure import outcome
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep.txt").write_text("keep me")
    _junction(tmp_path / "link", target)
    result = _child_with_basetemp(tmp_path, tmp_path / "link")
    assert result.returncode == 4 and "link or junction" in result.stderr + result.stdout, outcome(result)
    assert (target / "keep.txt").read_text() == "keep me"


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_slot_that_is_a_junction_is_reported_as_a_link_and_its_target_kept(tmp_path):
    """Third round, finding 5: not «a file held open», and never emptied through the link.
    Negative: a real folder slot is emptied."""
    target = tmp_path / "other-drive"
    target.mkdir()
    (target / "f.txt").write_text("keep")
    work = tmp_path / "pytest-work"
    work.mkdir()
    _junction(work / "focused", target)
    outcome = ct.empty_slot(work / "focused")
    assert outcome.is_link and not outcome.access_denied and outcome.left
    assert (target / "f.txt").read_text() == "keep"
    # Fifth round, finding 3: --include-slots reports it as a link, never «could not remove».
    venv = _venv(tmp_path)
    (venv / "pytest-work").mkdir()
    _junction(venv / "pytest-work" / "focused", target)
    report = ct.clean(venv, delete=True, include_slots=True)
    assert "pytest-work/focused" in report.links and "pytest-work/focused" not in report.left
    assert (target / "f.txt").read_text() == "keep"
    # Sixth round, finding 3: a linked pytest-work is not followed to empty its slots.
    data = tmp_path / "user-data"
    (data / "focused").mkdir(parents=True)
    (data / "focused" / "notes.txt").write_text("mine")
    venv2 = _venv(tmp_path / "second")
    _junction(venv2 / "pytest-work", data)
    report = ct.clean(venv2, delete=True, include_slots=True)
    assert not [name for name in report.removed if name.startswith("pytest-work")]
    assert (data / "focused" / "notes.txt").read_text() == "mine"
    (work / "agent-1" / "test_a0").mkdir(parents=True)
    assert not ct.empty_slot(work / "agent-1").is_link and not (work / "agent-1").exists()


def test_slots_are_kept_unless_asked_and_a_busy_slot_is_never_emptied(tmp_path):
    """First round, finding 3: --yes leaves .venv/pytest-work alone; --include-slots empties idle slots only."""
    venv = _venv(tmp_path)
    work = venv / "pytest-work"
    for slot in ("full-1", "focused"):
        (work / slot / "test_a0").mkdir(parents=True)
    (work / "stray-run").mkdir()
    assert ct.inspect(venv).strays == ["stray-run"]
    ct.clean(venv, delete=True)
    assert (work / "full-1").is_dir() and (work / "focused").is_dir()
    busy = ct.SlotLock(work / "full-1")
    busy.acquire()
    try:
        report = ct.clean(venv, delete=True, include_slots=True)
    finally:
        busy.release()
    assert report.busy_slots == ["pytest-work/full-1"] and (work / "full-1" / "test_a0").is_dir()
    assert "pytest-work/focused" in report.removed and not (work / "focused").exists()


# ── The harness, in a child pytest ──────────────────────────────────────

def test_the_harness_removes_a_passed_test_databases_and_keeps_a_failed_one(tmp_path):
    """Positive: a passed test's database is gone, an ordinary file stays, the base temp is
    marked. Negative: a test failing in its call or only in its teardown keeps its database
    (first round finding 8, second round finding 3)."""
    from test_test_infrastructure import outcome, run_child
    result = run_child(tmp_path, """
        import os
        from pathlib import Path
        import pytest

        @pytest.fixture
        def breaks_at_teardown():
            yield
            raise RuntimeError("teardown fails on purpose")

        def test_passes(tmp_path):
            Path(os.environ["KICADGEN_PROFILE_DB"]).write_bytes(b"x" * 1000)
            (tmp_path / "keep.txt").write_text("kept")

        def test_fails(tmp_path):
            Path(os.environ["KICADGEN_PROFILE_DB"]).write_bytes(b"x" * 1000)
            assert False, "on purpose"

        def test_fails_in_teardown(tmp_path, breaks_at_teardown):
            Path(os.environ["KICADGEN_PROFILE_DB"]).write_bytes(b"x" * 1000)

        def test_passes_leaving_a_connection_open(tmp_path):
            import sqlite3
            connection = sqlite3.connect(os.environ["KICADGEN_PROFILE_DB"])
            connection.execute("create table t (x)")
            connection.commit()
            # A cycle keeps it alive until the cyclic collector runs: on
            # Windows the file cannot be deleted meanwhile (third round).
            box = [connection]
            box.append(box)
    """)
    assert result.returncode == 1, outcome(result)
    work = tmp_path / "child-tmp"
    assert list(work.rglob("keep.txt")) and (work / ct.BASETEMP_MARKER).is_file(), outcome(result)
    owners = sorted(path.parent.name for path in work.rglob("*.sqlite3*"))
    assert owners and all(name.startswith("test_fails") for name in owners), owners
    assert any(name.startswith("test_fails_in_teardown") for name in owners), owners
    assert not any(name.startswith("test_passes_leaving") for name in owners), \
        "a passed test that left a connection open still loses its database"


def _child_with_basetemp(tmp_path, basetemp, *options, as_child=False):
    """Run a trivial child test under the real harness with the given --basetemp (no extra child run).

    With `as_child` the child keeps this run's base temp as its parent, so a
    base temp below our own tmp folder is allowed; otherwise it is judged as
    a top-level run.
    """
    from test_test_infrastructure import _LOADER, REPO
    folder = tmp_path / "child"
    folder.mkdir(exist_ok=True)
    (folder / "conftest.py").write_text(_LOADER, encoding="utf-8")
    (folder / "test_child.py").write_text(textwrap.dedent("def test_trivial():\n    pass\n"), encoding="utf-8")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for name in ("PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS") + (() if as_child else (ct.PARENT_BASETEMP_ENV,)):
        env.pop(name, None)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(REPO / "pytest.ini"),
         "--rootdir", str(folder), "--confcutdir", str(folder), "--basetemp", str(basetemp), *options,
         str(folder / "test_child.py")],
        cwd=folder, env=env, capture_output=True, text=True, timeout=240)


def test_the_harness_refuses_a_base_temp_outside_the_slots_before_creating_it(tmp_path):
    from test_test_infrastructure import REPO, outcome
    forbidden = REPO / ".venv" / "claude-forbidden-basetemp-check"
    result = _child_with_basetemp(tmp_path, forbidden)
    assert result.returncode == 4, outcome(result)
    assert "fixed slots" in result.stderr + result.stdout, outcome(result)
    assert not forbidden.exists()


def test_the_harness_gives_a_clear_error_when_the_base_temp_parent_cannot_be_made(tmp_path):
    """Third round, finding 2: a usage error (exit 4), not an INTERNALERROR traceback."""
    from test_test_infrastructure import outcome
    blocker = tmp_path / "a-file"
    blocker.write_text("not a folder")
    result = _child_with_basetemp(tmp_path, blocker / "inner" / "base", as_child=True)
    assert result.returncode == 4 and "cannot create" in result.stderr + result.stdout, outcome(result)
    assert "INTERNALERROR" not in result.stderr + result.stdout


def test_the_harness_refuses_a_busy_slot_and_collect_only_never_empties_one(tmp_path):
    """Positive: a run in a held slot stops at once, the slot's files intact, and the
    message never invites taking another slot (H9-L4). Negative: --collect-only in the
    same held slot runs normally and empties nothing (second round, finding 6).
    CONTRACT CHANGED (review 2026-11-21, H9-L1): the real agent-8 slot, assigned to
    parallel agents, is no longer borrowed; the suite-only slot «suite-check»
    (`SUITE_ONLY_SLOTS`, never assigned to a run) is held by this test for its whole
    body, so it is ours to empty before and after."""
    from test_test_infrastructure import REPO, outcome
    assert "suite-check" in ct.SUITE_ONLY_SLOTS and "suite-check" not in ct.PUBLIC_SLOTS
    slot = REPO / ".venv" / "pytest-work" / "suite-check"
    assert not ct._is_link(slot), "suite-check must be a real folder, never a link"
    holder = ct.SlotLock(slot)
    try:
        holder.acquire()
    except ct.SlotBusy:
        pytest.skip("another run of this test holds suite-check right now")
    try:
        assert ct.empty_slot(slot).left == [], "what an interrupted run of this test left"
        marker = slot / "test_marker0" / "mine.txt"
        marker.parent.mkdir(parents=True)
        marker.write_text("still here")
        result = _child_with_basetemp(tmp_path, slot)
        text = result.stderr + result.stdout
        assert result.returncode == 4 and "in use by another pytest run" in text, outcome(result)
        assert "wait for that run to end" in text and "another slot" not in text, outcome(result)
        assert marker.read_text() == "still here"
        listed = _child_with_basetemp(tmp_path, slot, "--collect-only")
        assert listed.returncode == 0, outcome(listed)
        assert marker.read_text() == "still here", "--collect-only emptied the slot"
    finally:
        ct.empty_slot(slot)
        holder.release()


def test_the_suite_only_slot_is_accepted_but_never_offered(tmp_path):
    """H9-L1: «suite-check» is a slot for the guard (the busy-slot test needs its lock), but
    the refusal message lists only the slots people and agents are assigned."""
    repo = tmp_path / "repo"
    assert ct.basetemp_problem(repo / ".venv" / "pytest-work" / "suite-check", repo) is None
    problem = ct.basetemp_problem(repo / ".venv" / "claude-new", repo)
    assert problem and ".venv/pytest-work/agent-8" in problem and "suite-check" not in problem


# ── Strays of pytest-work (review 2026-11-21, H9-M1) ────────────────────

def test_yes_removes_marked_strays_and_lists_unmarked_ones_for_removal_by_hand(tmp_path, capsys):
    """Positive: a marked stray of pytest-work is listed and removed by --yes (no
    --include-slots needed, no lock). Negative: an unmarked stray folder and a stray file
    are listed with «remove it by hand» and kept; a marked slot, the slot locks and the
    lock of run_test_halves.py are not strays and are kept."""
    venv = _venv(tmp_path)
    work = venv / "pytest-work"
    _base_temp(work / "claude-old")
    (work / "agent-9" / "test_a0").mkdir(parents=True)
    (work / "notes.txt").write_text("mine")
    _base_temp(work / "full-1")
    (work / "full-1.lock").write_text("")
    (work / f"{ct.BOTH_LOCK_NAME}.lock").write_text("")
    inventory = ct.inspect(venv)
    assert inventory.strays == ["agent-9", "claude-old", "notes.txt"]
    assert [p.name for p in inventory.stray_work] == ["claude-old"]
    assert inventory.stray_other == ["agent-9", "notes.txt"]
    assert ct.main(["--venv", str(venv)]) == 0
    listing = capsys.readouterr().out
    assert "pytest-work/claude-old" in listing and "--yes removes it" in listing
    for name in ("pytest-work/agent-9", "pytest-work/notes.txt"):
        assert f"remove it by hand if it is not needed): {name}" in listing
    assert (work / "claude-old").is_dir(), "listing deletes nothing"
    assert ct.main(["--yes", "--venv", str(venv)]) == 0
    assert "removed pytest-work/claude-old" in capsys.readouterr().out
    assert not (work / "claude-old").exists()
    assert (work / "agent-9" / "test_a0").is_dir() and (work / "notes.txt").read_text() == "mine"
    assert (work / "full-1" / "test_one0").is_dir() and (work / "full-1.lock").is_file()
    assert (work / f"{ct.BOTH_LOCK_NAME}.lock").is_file()


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_stray_that_is_a_junction_to_a_marked_folder_is_never_followed(tmp_path):
    """A link is judged as a link, not by its target's marker: kept, target intact.
    Negative: the same marked folder as a real stray is removed."""
    venv = _venv(tmp_path)
    (venv / "pytest-work").mkdir()
    target = _base_temp(tmp_path / "outside-marked")
    _junction(venv / "pytest-work" / "linked", target)
    _base_temp(venv / "pytest-work" / "real-stray")
    report = ct.clean(venv, delete=True)
    assert "pytest-work/real-stray" in report.removed and "pytest-work/linked" in report.strays_by_hand
    assert (target / "test_one0" / "profiles.sqlite3").is_file() and (venv / "pytest-work" / "linked").exists()


class _Reporter:
    """A terminal reporter that records the sections and lines written to it."""

    def __init__(self):
        """Start with nothing written."""
        self.text = []

    def section(self, title, **_kwargs):
        """Record a section title."""
        self.text.append(f"== {title}")

    def line(self, text, **_kwargs):
        """Record a line."""
        self.text.append(text)

    write_line = line


def test_the_end_of_run_warning_tells_marked_folders_from_unmarked_strays(tmp_path, monkeypatch):
    """H9-M1: the warning says exactly what the tool does. Positive: marked folders (top of
    .venv and pytest-work strays) are named with «--yes removes them»; unmarked strays with
    «remove them by hand». Negative: with only slots, no warning at all."""
    import conftest as harness
    venv = _venv(tmp_path)
    work = venv / "pytest-work"
    _base_temp(work / "claude-old")
    (work / "agent-9").mkdir(parents=True)
    tool = harness._clean_test_temp_tool()
    monkeypatch.setattr(tool, "DEFAULT_VENV", venv)
    reporter = _Reporter()
    harness.pytest_terminal_summary(reporter, 0, None)
    text = "\n".join(reporter.text)
    assert "4 test work folders left in .venv outside the fixed slots" in text, text
    assert "claude-test-a, fix-e-run3, pytest-work/claude-old" in text and "--yes removes them" in text
    assert "pytest-work/agent-9\nWithout the suite's marker" in text and "remove them by hand" in text
    clean = _venv(tmp_path / "clean")
    for name in ("claude-test-a", "fix-e-run3"):
        shutil.rmtree(clean / name)
    _base_temp(clean / "pytest-work" / "focused")
    monkeypatch.setattr(tool, "DEFAULT_VENV", clean)
    reporter = _Reporter()
    harness.pytest_terminal_summary(reporter, 0, None)
    assert not any("outside the fixed slots" in line for line in reporter.text), reporter.text


# ── An existing folder outside the repository (review 2026-11-21, H9-M2) ─

def test_an_existing_unmarked_folder_with_files_is_never_given_to_pytest_to_empty(tmp_path):
    """Positive: outside the repository, a folder holding files without the suite's marker,
    or a file, is refused and left as it was. Negatives: a new path, an empty folder and a
    marked folder (a base temp this suite used) are accepted; a slot holding unmarked files
    is accepted (its lock and empty_slot protect it)."""
    repo = tmp_path / "repo"
    user = tmp_path / "user-data"
    user.mkdir()
    (user / "precious.txt").write_text("keep")
    problem = ct.basetemp_problem(user, repo)
    assert problem and str(user) in problem and "carries no" in problem and "would delete" in problem
    (tmp_path / "a-file").write_text("x")
    assert "not a folder" in ct.basetemp_problem(tmp_path / "a-file", repo)
    assert (user / "precious.txt").read_text() == "keep"
    (tmp_path / "empty").mkdir()
    assert ct.basetemp_problem(tmp_path / "empty", repo) is None
    assert ct.basetemp_problem(tmp_path / "new-run", repo) is None
    assert ct.basetemp_problem(_base_temp(tmp_path / "marked"), repo) is None
    slot = repo / ".venv" / "pytest-work" / "agent-2"
    slot.mkdir(parents=True)
    (slot / "left.txt").write_text("from an earlier run")
    assert ct.basetemp_problem(slot, repo) is None


def test_the_harness_refuses_an_existing_folder_with_files_and_keeps_them(tmp_path):
    """Through the real conftest: exit 4, the folder's files intact. Negative: a new path in
    the same place runs. As a child of this run, so it holds wherever this run's tmp folder
    is (outside the repository: H9-M2; below a slot: a child's base temp must be new, H9-L3)."""
    from test_test_infrastructure import outcome
    user = tmp_path / "user-data"
    user.mkdir()
    (user / "precious.txt").write_text("keep")
    result = _child_with_basetemp(tmp_path, user, as_child=True)
    assert result.returncode == 4 and "already exists" in result.stderr + result.stdout, outcome(result)
    assert (user / "precious.txt").read_text() == "keep"
    fresh = _child_with_basetemp(tmp_path, tmp_path / "new-base", as_child=True)
    assert fresh.returncode == 0, outcome(fresh)


# ── A child below a live slot (review 2026-11-21, H9-L3) ────────────────

def test_a_child_below_a_live_slot_must_be_new_and_asking_creates_no_lock_file(tmp_path):
    """Positive: with the slot held, a new path below it is a child; an existing one is
    refused (a leaked parent variable no longer opens every folder below a live slot).
    Negative: asking about a free slot creates neither pytest-work nor its lock file."""
    repo = tmp_path / "repo"
    work = repo / ".venv" / "pytest-work"
    focused = work / "focused"
    assert ct.basetemp_problem(focused / "test_a0" / "child", repo, parent=focused), "nobody holds it"
    assert not work.exists(), "asking about a free slot created pytest-work or its lock file"
    assert not ct.SlotLock(focused).is_held() and not work.exists()
    existing = focused / "test_a0"
    existing.mkdir(parents=True)
    (existing / "f.txt").write_text("x")
    assert not ct.SlotLock(focused).is_held() and not (work / "focused.lock").exists()
    holder = ct.SlotLock(focused)
    holder.acquire()
    try:
        assert ct.SlotLock(focused).is_held()
        problem = ct.basetemp_problem(existing, repo, parent=focused)
        assert problem and "already exists" in problem
        assert ct.basetemp_problem(existing / "child", repo, parent=focused) is None
    finally:
        holder.release()
    assert not ct.SlotLock(focused).is_held(), "a free lock file reads as free"
    assert (existing / "f.txt").read_text() == "x"


# ── run_test_halves.py: both halves never share nor steal a slot (H9-L2) ─

def _fake_halves(monkeypatch, tmp_path):
    """run_test_halves with its default slots under `tmp_path` and a recording run_half."""
    import run_test_halves as halves
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv(ct.BOTH_RUN_ENV, raising=False)
    slots = {half: tmp_path / "pytest-work" / f"full-{half}" for half in (1, 2)}
    monkeypatch.setattr(halves, "DEFAULT_BASETEMPS", slots)
    calls = []
    states = []

    def record(command, timeout_s=None, env=None):
        """Record the pytest command instead of running it, with what the half would see.

        `states` gets, per half: whether the `both` lock is held right then
        (R6-L2), the note in its lock file and the half's BOTH_RUN_ENV value.
        """
        calls.append(command)
        states.append({"held": halves.both_lock().is_held(), "note": halves.both_lock().read_note(),
                       "token": None if env is None else env.get(ct.BOTH_RUN_ENV)})
        return 0

    monkeypatch.setattr(halves, "run_half", record)
    monkeypatch.setattr(halves, "recorded_states", states, raising=False)
    return halves, slots, calls


def test_both_refuses_a_base_temp_given_by_the_caller_and_a_lone_half_accepts_it(tmp_path, monkeypatch):
    """Positive: `both` with a base temp after -- or in PYTEST_ADDOPTS runs nothing (the
    second half would empty the first one's evidence). Negative: `first` alone with the
    same base temp runs with it."""
    halves, _slots, calls = _fake_halves(monkeypatch, tmp_path)
    assert halves.main(["both", "--", "--basetemp=x"]) == 2 and calls == []
    assert halves.main(["both", "--", "--basetemp", "x"]) == 2 and calls == []
    monkeypatch.setenv("PYTEST_ADDOPTS", "--basetemp=y")
    assert halves.main(["both"]) == 2 and calls == []
    monkeypatch.delenv("PYTEST_ADDOPTS")
    assert halves.main(["first", "--", "--basetemp=x"]) == 0
    assert len(calls) == 1 and "--basetemp=x" in calls[0]


def test_both_never_starts_while_a_full_slot_or_another_both_is_in_use(tmp_path, monkeypatch):
    """Positive: with full-2 held (a run on its second half) or another `both` running,
    `both` runs nothing and the first half's evidence stays; a lone half is refused (exit
    2, it does not wait) while a `both` runs. Negatives: with everything free `both` runs
    both halves in their own slots and gives its lock back; a lone `first` while only
    full-2 is held runs (its own slot, guarded by conftest)."""
    halves, slots, calls = _fake_halves(monkeypatch, tmp_path)
    evidence = slots[1] / "test_failed0" / "kept.sqlite3"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("evidence")
    holder = ct.SlotLock(slots[2])
    holder.acquire()
    try:
        assert halves.main(["both"]) == 2 and calls == []
        assert halves.main(["first"]) == 0 and len(calls) == 1, "a lone half in its own free slot"
    finally:
        holder.release()
    calls.clear()
    other = halves.both_lock()
    other.acquire()
    try:
        assert halves.main(["both"]) == 2 and halves.main(["first"]) == 2 and halves.main(["second"]) == 2
        assert calls == []
    finally:
        other.release()
    assert evidence.read_text() == "evidence"
    assert halves.main(["both"]) == 0
    assert len(calls) == 2
    assert f"--basetemp={slots[1]}" in calls[0] and f"--basetemp={slots[2]}" in calls[1]
    assert not halves.both_lock().is_held(), "the lock of `both` is given back at the end"



def test_both_holds_its_lock_during_each_half_and_a_lone_half_does_not(tmp_path, monkeypatch):
    """R6-L2. Positive: during each half of `both` its lock is held and the half carries
    `<token>:<its slot>`, the token being the note in the lock file. Negative: a lone
    `first` holds no lock and carries no token (removing the lock block of `main` now
    fails this test)."""
    halves, _slots, _calls = _fake_halves(monkeypatch, tmp_path)
    assert halves.main(["both"]) == 0
    states = halves.recorded_states
    assert [state["held"] for state in states] == [True, True], states
    note = states[0]["note"]
    assert note and states[1]["note"] == note, "one token for the whole run"
    assert [state["token"] for state in states] == [f"{note}:full-1", f"{note}:full-2"]
    assert not halves.both_lock().is_held()
    states.clear()
    assert halves.main(["first"]) == 0
    assert states == [{"held": False, "note": note, "token": None}], "a lone half takes no lock"
    states.clear()
    assert halves.main(["both"]) == 0
    assert states[0]["note"] != note, "every `both` writes a new token"


def test_a_lone_half_given_a_full_slot_is_refused_while_a_both_runs(tmp_path, monkeypatch):
    """R6-L3 in run_test_halves. Positive: with another `both` running, a lone half given
    full-1 or full-2 after -- or in PYTEST_ADDOPTS (also relative to the repository root
    where the halves run) runs nothing. Negatives: the same half given another base temp
    runs; given full-1 with no `both` running it runs."""
    halves, slots, calls = _fake_halves(monkeypatch, tmp_path)
    other = halves.both_lock()
    other.acquire()
    try:
        assert halves.main(["first", "--", f"--basetemp={slots[1]}"]) == 2
        assert halves.main(["second", "--", "--basetemp", str(slots[2])]) == 2
        with monkeypatch.context() as patch:
            # Asked of slot_problem directly: main would first fail to split a tests folder under tmp_path.
            patch.setattr(halves, "ROOT", tmp_path)
            assert halves.slot_problem("first", ["--basetemp=pytest-work/full-1"])
            assert halves.slot_problem("first", ["--basetemp=pytest-work/full-9"]) is None
        monkeypatch.setenv("PYTEST_ADDOPTS", f"--basetemp={slots[1].as_posix()}")
        assert halves.main(["first"]) == 2
        assert calls == []
        monkeypatch.delenv("PYTEST_ADDOPTS")
        assert halves.main(["first", "--", f"--basetemp={tmp_path / 'elsewhere'}"]) == 0 and len(calls) == 1
    finally:
        other.release()
    assert halves.main(["first", "--", f"--basetemp={slots[1]}"]) == 0 and len(calls) == 2


def _repo_with_slot(tmp_path, slot):
    """A fake repository with `.venv/pytest-work/<slot>`: the root, the slot path and a file of evidence in it."""
    repo = tmp_path / "repo"
    base = repo / ".venv" / "pytest-work" / slot
    evidence = base / "test_failed0" / "kept.sqlite3"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("evidence")
    return repo, base, evidence


def test_a_full_slot_belongs_to_the_halves_of_a_running_both_only(tmp_path):
    """R6-L3 in the guard. Positive: with the `both` lock held, full-1 is refused to a run
    without the token, with a wrong token, or with the token of the other half. Negatives:
    the half carrying `<token>:full-1` is accepted; with the lock free any run is; a slot
    that is not a full one is never concerned."""
    repo, base, _evidence = _repo_with_slot(tmp_path, "full-1")
    agent = repo / ".venv" / "pytest-work" / "agent-1"
    assert ct.both_run_problem(base, repo) is None, "no `both` running"
    holder = ct.SlotLock(base.parent / ct.BOTH_LOCK_NAME)
    holder.acquire()
    try:
        holder.write_note("abc123")
        for token in (None, "", "wrong:full-1", "abc123:full-2", "abc123"):
            problem = ct.both_run_problem(base, repo, run_token=token)
            assert problem and "run_test_halves.py both" in problem, token
        assert ct.both_run_problem(base, repo, run_token="abc123:full-1") is None
        assert ct.both_run_problem(base.parent / "full-2", repo, run_token="abc123:full-2") is None
        assert ct.both_run_problem(agent, repo) is None, "agent slots are not the halves' slots"
        assert ct.both_run_problem(None, repo) is None
    finally:
        holder.release()
    assert ct.both_run_problem(base, repo, run_token="wrong:full-1") is None


def test_a_lock_note_is_written_only_by_its_holder_and_replaces_the_older_one(tmp_path):
    """Positive: the holder's note is read back by another reader while held, and a shorter
    new note replaces a longer one whole. Negative: an object that does not hold the lock
    cannot write a note, and a missing lock file reads as no note."""
    lock = ct.SlotLock(tmp_path / "run-both")
    assert lock.read_note() is None
    with pytest.raises(ct.SlotError):
        lock.write_note("x")
    lock.acquire()
    try:
        lock.write_note("a-long-token")
        assert ct.SlotLock(tmp_path / "run-both").read_note() == "a-long-token"
        lock.write_note("short")
        assert ct.SlotLock(tmp_path / "run-both").read_note() == "short"
    finally:
        lock.release()


def test_acquire_retries_a_lock_taken_for_an_instant_and_still_refuses_a_held_one(tmp_path):
    """R6-L4. Positive: a lock another descriptor holds for an instant (as `is_held` does
    while it probes) and then gives back is taken, not reported busy. Negative: a lock
    held for longer than ACQUIRE_RETRY_S still raises SlotBusy."""
    import threading
    import time as _time
    slot = tmp_path / "pytest-work" / "agent-3"
    holder = ct.SlotLock(slot)
    holder.acquire()
    releaser = threading.Timer(ct.ACQUIRE_RETRY_S / 4, holder.release)
    releaser.start()
    try:
        taker = ct.SlotLock(slot)
        taker.acquire()
        taker.release()
    finally:
        releaser.join()
    holder.acquire()
    try:
        started = _time.monotonic()
        with pytest.raises(ct.SlotBusy):
            ct.SlotLock(slot).acquire()
        assert _time.monotonic() - started >= ct.ACQUIRE_RETRY_S * 0.9, "it retried before giving up"
    finally:
        holder.release()


def _run_fake_harness(repo, base, token=None):
    """Run a trivial test under a copy of the harness whose repository root is `repo`, with --basetemp=`base`.

    The copy of tests/conftest.py loads the copy of tools/clean_test_temp.py
    next to it, so the guard sees `repo` as the repository and its slots,
    never the real ones.
    """
    from test_test_infrastructure import REPO
    (repo / ".venv" / "pyvenv.cfg").write_text("home = x\n")
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tools").mkdir(exist_ok=True)
    shutil.copy2(REPO / "tests" / "conftest.py", repo / "tests" / "conftest.py")
    shutil.copy2(REPO / "tools" / "clean_test_temp.py", repo / "tools" / "clean_test_temp.py")
    shutil.copy2(REPO / "pytest.ini", repo / "pytest.ini")
    (repo / "tests" / "test_child.py").write_text("def test_trivial():\n    pass\n", encoding="utf-8")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               PYTHONPATH=os.pathsep.join([str(REPO / "tests"), str(REPO)]))
    for name in ("PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS", ct.PARENT_BASETEMP_ENV, ct.BOTH_RUN_ENV):
        env.pop(name, None)
    if token is not None:
        env[ct.BOTH_RUN_ENV] = token
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(repo),
         "--basetemp", str(base), str(repo / "tests" / "test_child.py")],
        cwd=repo, env=env, capture_output=True, text=True, timeout=240)


def test_the_harness_keeps_full_1_for_the_half_of_a_running_both(tmp_path):
    """R6-L3 end to end, on a copy of the harness rooted in a fake repository. Positive:
    while a `both` holds its lock, a hand-run pytest with --basetemp=full-1 stops with a
    usage error and the first half's evidence stays. Negative: the run carrying that
    `both`'s token for full-1 (its own half) runs and empties the slot as usual."""
    from test_test_infrastructure import outcome
    repo, base, evidence = _repo_with_slot(tmp_path, "full-1")
    holder = ct.SlotLock(base.parent / ct.BOTH_LOCK_NAME)
    holder.acquire()
    try:
        holder.write_note("feedface")
        refused = _run_fake_harness(repo, base)
        assert refused.returncode == 4, outcome(refused)
        assert "run_test_halves.py both" in refused.stderr + refused.stdout, outcome(refused)
        assert evidence.read_text() == "evidence", "the first half's evidence was emptied"
        accepted = _run_fake_harness(repo, base, token="feedface:full-1")
        assert accepted.returncode == 0, outcome(accepted)
        assert not evidence.exists(), "its own half empties the slot as usual"
    finally:
        holder.release()
