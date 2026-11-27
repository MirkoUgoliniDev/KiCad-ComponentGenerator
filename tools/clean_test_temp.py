"""@brief List, and on request delete, the pytest work folders left inside ``.venv``; guard the fixed base temp slots.

Usage::

    python tools/clean_test_temp.py                  # list only: count and size, nothing deleted
    python tools/clean_test_temp.py --yes            # delete the marked work folders (top of .venv and
                                                     # strays of .venv/pytest-work)
    python tools/clean_test_temp.py --yes --include-slots   # also empty the idle slots of .venv/pytest-work

What ``--yes`` deletes: every folder carrying `BASETEMP_MARKER` at the top
of ``.venv`` (left by runs made before the slot rule) and every marked
folder of ``.venv/pytest-work`` that is not a slot (a «stray»: no slot lock
is needed, a stray is never the base temp of a run under the rule). An
unmarked stray (a folder or file of ``pytest-work`` without the marker) is
listed with «remove by hand» and never deleted.

Every test run started with ``--basetemp=.venv/<name>`` left its folder
behind: pytest empties a base temp only when the same name is used again.
With a new name per run, about 4,900 folders and 1.1 TB had piled up by
2026-11-20, mostly the per-test copies of the profile database
(``tests/conftest.py``, ``KICADGEN_PROFILE_DB``).

The rule that keeps it from happening again (2026-11-20, binding user rule):
inside the repository a base temp lives only in ``.venv/pytest-work/<slot>``
with a slot of `SLOTS`, or below the base temp of a parent pytest run (the
child runs some tests start). ``tests/conftest.py`` refuses any other
(`basetemp_problem`), holds an exclusive lock on its slot for the whole run
(`SlotLock`), empties the slot itself with a clear error when a file there is
still open (`empty_slot`), and warns at the end of a run about what is left
elsewhere (`inspect`).

@note Only folders that carry `BASETEMP_MARKER`, written by the suite into
    every base temp it uses, are deleted (`looks_like_basetemp`): a folder
    of anything else, user data included, is reported and left alone. Links (symbolic links, junctions) are never
    followed nor deleted.
@note The tool refuses to work on a folder without ``pyvenv.cfg``, so a wrong
    ``--venv`` cannot empty an arbitrary directory.
"""
from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: The virtual environment cleaned by default.
DEFAULT_VENV = ROOT / ".venv"
#: Folders never deleted whatever they hold, compared without case: the
#: environment's own folders (Windows and POSIX layouts) and user data kept
#: there on purpose (2026-11-20: the backups of the accepted-components
#: archive in «backup-consolidati»).
PROTECTED = frozenset(name.casefold() for name in (
    "Lib", "lib64", "Scripts", "bin", "Include", "share", "etc", "man", "DLLs", "libs", "Tools",
    "__pycache__", "backup-consolidati", "review146_scratch",
))
#: Name of the one folder of `.venv` that holds every pytest base temp
#: inside the repository (rule of 2026-11-20).
WORK_DIR_NAME = "pytest-work"
#: The only base temps allowed under `WORK_DIR_NAME`: a reused base temp is
#: emptied at start, so the disk used stays bounded by this list.
#: «full-1»/«full-2» for the two halves of tools/run_test_halves.py (one
#: each, so the second half never wipes the first one's evidence),
#: «focused» for the coordinator's focused runs, «agent-N» for an agent
#: running tests in parallel.
PUBLIC_SLOTS = ("full-1", "full-2", "focused") + tuple(f"agent-{n}" for n in range(1, 9))
#: Slots used only by the suite's own tests of this harness (never assigned
#: to a person or an agent, never named in the refusal message): the
#: busy-slot test of tests/test_clean_test_temp.py holds one while it runs a
#: child pytest in it, so it never takes a slot another run may be using
#: (review 2026-11-21, H9-L1).
SUITE_ONLY_SLOTS = ("suite-check",)
#: Every slot the guard accepts.
SLOTS = PUBLIC_SLOTS + SUITE_ONLY_SLOTS
#: Lock held by tools/run_test_halves.py for a whole ``both`` run, next to
#: the slots as ``<name>.lock``: a second ``both``, or a lone half, never
#: empties full-1 while a ``both`` is on its second half (H9-L2).
BOTH_LOCK_NAME = "run-both"
#: The slots of the two halves of a ``both`` run: while `BOTH_LOCK_NAME` is
#: held, only that run's own half may use them (`both_run_problem`).
FULL_SLOTS = ("full-1", "full-2")
#: Environment variable that tools/run_test_halves.py sets for each half of
#: a ``both`` run: ``<token>:<slot>``, where the token is the one written in
#: the lock file of `BOTH_LOCK_NAME` (`SlotLock.write_note`). A hand-run
#: pytest, or a lone half, in full-1/full-2 meanwhile has no matching value
#: and is refused (review 2026-11-21, R6-L3).
BOTH_RUN_ENV = "KICADGEN_TEST_BOTH_RUN"
#: How long `SlotLock.acquire` keeps trying a lock it finds taken before it
#: reports the slot busy, in seconds: `SlotLock.is_held` takes a free lock
#: for an instant, and a run starting in that instant must not read a free
#: slot as busy (review 2026-11-21, R6-L4). A real holder keeps its lock for
#: a whole run, far longer than this.
ACQUIRE_RETRY_S = 0.2
#: Pause between two attempts of `SlotLock.acquire`, in seconds.
_ACQUIRE_STEP_S = 0.02
#: Offset of the note in a lock file: byte 0 is the locked byte (Windows
#: locks a byte range; another handle can still read past it).
_NOTE_OFFSET = 1
#: Longest note read back from a lock file, in bytes.
_NOTE_MAX = 256
#: File that tests/conftest.py writes at the top of every base temp it uses:
#: the positive evidence that a folder is a pytest base temp of this suite
#: (review 2026-11-20: a shape test alone took dated user backups for one).
BASETEMP_MARKER = ".kicadgen-pytest-basetemp"
#: Environment variable that a pytest run sets to its own base temp, so a
#: child pytest it starts may place its base temp below it.
PARENT_BASETEMP_ENV = "KICADGEN_TEST_PARENT_BASETEMP"
#: Windows error codes told apart when a slot cannot be emptied.
_ERROR_ACCESS_DENIED = 5
_ERROR_SHARING_VIOLATION = 32


class NotAVirtualEnvironment(ValueError):
    """@brief The folder given as the virtual environment has no ``pyvenv.cfg``."""


class SlotError(RuntimeError):
    """@brief A slot cannot be used: its lock is held or cannot be created."""


class SlotBusy(SlotError):
    """@brief Another pytest run holds the lock of the slot."""


# ── Paths ───────────────────────────────────────────────────────────────


def _strip_long_prefix(text: str) -> str:
    """Remove the Windows long-path prefix ``\\\\?\\`` from `text`."""
    return text[4:] if text.startswith("\\\\?\\") else text


def _canonical(path: Path | str) -> Path:
    """Return `path` absolute, with links, junctions and 8.3 names resolved, the long-path prefix removed, case-folded on Windows."""
    resolved = Path(os.path.abspath(_strip_long_prefix(str(path)))).resolve(strict=False)
    return Path(os.path.normcase(_strip_long_prefix(str(resolved))))


def _raw_roots(root: Path) -> list[Path]:
    """The checkout `root` and, for a git worktree, the main repository's root, as given."""
    roots = [Path(root)]
    marker = Path(root) / ".git"
    try:
        if marker.is_file():
            text = marker.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("gitdir:"):
                gitdir = Path(text[len("gitdir:"):].strip())
                if not gitdir.is_absolute():
                    gitdir = Path(root) / gitdir
                if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                    roots.append(gitdir.parent.parent.parent)
    except OSError:
        pass
    return roots


def repository_roots(root: Path = ROOT) -> list[Path]:
    """@brief The checkout `root` and, when it is a git worktree, the main repository it belongs to.

    @param root A checkout folder.
    @return Canonical roots, `root` first. A worktree's ``.git`` is a file
        «gitdir: <main>/.git/worktrees/<name>»: the main repository's own
        ``.venv`` is then inside the repository too.
    """
    return [_canonical(raw) for raw in _raw_roots(root)]


def _anchors(root: Path) -> list[Path]:
    """The physical folders that count as «the repository»: each root, its `.venv` and its `pytest-work`, resolved.

    Comparing resolved folders makes every way of writing a path agree (a
    junction or subst above the root, an 8.3 short name, a `.venv` moved
    elsewhere through a junction): review 2026-11-20, fifth round.
    """
    anchors = []
    for raw in _raw_roots(root):
        for folder in (raw, raw / ".venv", raw / ".venv" / WORK_DIR_NAME):
            anchors.append(_canonical(folder))
    return anchors


def _work_dirs(root: Path) -> list[Path]:
    """The resolved ``.venv/pytest-work`` folder of each repository root."""
    return [_canonical(raw / ".venv" / WORK_DIR_NAME) for raw in _raw_roots(root)]


def _inside(path: Path | str, root: Path) -> bool:
    """True when `path`, resolved, is one of the `_anchors` or below one."""
    resolved = _canonical(path)
    return any(resolved == anchor or anchor in resolved.parents for anchor in _anchors(root))


def basetemp_is_link(basetemp: Path | str) -> bool:
    """@brief Whether the base temp folder itself is a symbolic link or a junction.

    @param basetemp A base temp path, in any form.
    @return True when its last component, as written, is a link. pytest
        empties a base temp with ``rm_rf`` after resolving it, so it would
        delete the link's TARGET: refused everywhere, inside the repository
        or not (review 2026-11-20, fourth and fifth rounds).
    """
    try:
        return _is_link(Path(os.path.abspath(_strip_long_prefix(str(basetemp)))))
    except OSError:
        return False


def slot_name(basetemp: Path | str | None, root: Path = ROOT) -> str | None:
    """@brief The slot `basetemp` is, when it is physically ``<repository>/.venv/pytest-work/<slot>``.

    @param basetemp A base temp path, or None.
    @param root The repository root.
    @return The slot name of `SLOTS`, or None (not given, not a slot itself).
    @note Decided on resolved folders, so any spelling of the same place is
        the same slot; a slot that is itself a link is refused separately by
        `basetemp_problem`.
    """
    if not basetemp:
        return None
    resolved = _canonical(basetemp)
    slots = {os.path.normcase(slot): slot for slot in SLOTS}
    if resolved.name in slots and resolved.parent in _work_dirs(root):
        return slots[resolved.name]
    return None


def _plain_drive_path(path: Path | str) -> bool:
    """True when `path` is an ordinary path: on Windows a drive-letter path (`X:\\`, also `\\\\?\\X:\\`) once absolute.

    Device, volume-GUID and UNC spellings (`\\\\?\\Volume{...}`, `\\\\?\\UNC\\`,
    `\\\\localhost\\c$\\`) are not mapped back to the drive by `resolve`, so
    they could name a slot without matching it, and so without its lock
    (review 2026-11-20, sixth round): they are refused instead.
    """
    if os.name != "nt":
        return True
    text = str(path)
    if text.startswith("\\\\?\\"):
        text = text[4:]
        if not (len(text) >= 3 and text[1] == ":" and text[2] in "\\/"):
            return False
    if text.startswith(("\\\\", "//")):
        return False
    absolute = os.path.abspath(text)
    if not (len(absolute) >= 3 and absolute[1] == ":" and absolute[2] in "\\/"):
        return False
    # A drive letter mapped to a share (`net use Y: \\localhost\c$`) resolves
    # to the UNC form, never to the local drive (seventh round): refused too.
    return not str(_canonical(absolute)).startswith("\\\\")


def _mapped_to_share(path: Path | str) -> bool:
    """True when `path` is written with a drive letter that is mapped to a network share (it resolves to UNC)."""
    if os.name != "nt":
        return False
    absolute = os.path.abspath(_strip_long_prefix(str(path)))
    return (len(absolute) >= 3 and absolute[1] == ":" and absolute[2] in "\\/"
            and str(_canonical(absolute)).startswith("\\\\"))


def _contains_a_root(path: Path | str, root: Path) -> bool:
    """True when `path`, resolved, is one of the `_anchors` or an ancestor of one (pytest would empty it).

    Every anchor counts, not only the roots (review 2026-11-20, seventh
    round): a `.venv` or `pytest-work` moved elsewhere through a junction
    has its own resolved place, whose ancestors would delete the venv or
    every slot.
    """
    resolved = _canonical(path)
    return any(resolved == anchor or resolved in anchor.parents for anchor in _anchors(root))


def _valid_parent(parent: Path | str, root: Path) -> bool:
    """True when a parent run's base temp is itself acceptable and alive.

    Outside the repository it is accepted as it is. Inside, it must be a slot
    or below one, AND that slot's lock must be held by another process right
    now: a stale or forged environment variable naming a slot whose run has
    ended opens nothing (review 2026-11-20, sixth round). The check creates
    nothing: a free slot does not get a lock file just for being asked about
    (review 2026-11-21, H9-L3).
    """
    if not _plain_drive_path(parent) or _contains_a_root(parent, root):
        # A parent that contains the repository would let every folder in it
        # pass as «its child» (seventh round).
        return False
    if not _inside(parent, root):
        return True
    resolved = _canonical(parent)
    slot_dir = next((folder for folder in (resolved, *resolved.parents) if slot_name(folder, root)), None)
    if slot_dir is None:
        return False
    # The parent holds this slot for its whole run, so «held» is the expected
    # answer: no retry (RL4-L2 of the 2026-11-21 review).
    return SlotLock(slot_dir).is_held(expect_held=True)


def _unmarked_contents(basetemp: Path | str) -> str | None:
    """Why pytest must not empty `basetemp`: it exists and holds something without this suite's marker; None when it may.

    pytest removes an existing base temp with everything in it before the
    first test (review 2026-11-21, H9-M2: outside the repository the guard
    let pytest empty any folder, e.g. Git Bash turning ``--basetemp=$EMPTY/``
    into ``C:/Program Files/Git/``). A new path, an empty folder or a folder
    carrying `BASETEMP_MARKER` (a base temp this suite used before) may be
    emptied; anything else is refused. An unreadable folder counts as
    holding something: refusing costs a clear message, deleting costs data.
    """
    path = Path(os.path.abspath(_strip_long_prefix(str(basetemp))))
    if not os.path.lexists(path):
        return None
    if not path.is_dir():
        return "exists and is not a folder"
    marked = looks_like_basetemp(path)
    if marked:
        return None
    try:
        with os.scandir(_long(path)) as entries:
            empty = next(entries, None) is None
    except OSError:
        return "cannot be read"
    return None if empty else f"holds files and carries no {BASETEMP_MARKER} marker of this suite"


def basetemp_problem(basetemp: Path | str | None, root: Path = ROOT, parent: Path | str | None = None) -> str | None:
    """@brief Tell why a pytest ``--basetemp`` would leave folders piling up, or None when it is allowed.

    @param basetemp The ``--basetemp`` value, or None when not given.
    @param root The repository root.
    @param parent The base temp of the pytest run that started this one
        (`PARENT_BASETEMP_ENV`), or None for a top-level run.
    @return None when the base temp is not given (pytest's own folder, which
        keeps the last three runs), lies outside the repository (and outside
        the main repository of a worktree) and is new, empty or marked, is a
        slot of ``.venv/pytest-work``, or is a new path strictly below
        `parent` (a child run inside its parent's own folder, removed with
        it); otherwise an English message that says why (inside the
        repository it names the allowed slots).
    @note A folder below a slot is refused for a top-level run: a new name
        per run there would pile up exactly as before (review 2026-11-20).
    @note A base temp that is itself a link or junction is refused
        everywhere, first: pytest would empty the link's target (review
        2026-11-20, fourth and fifth rounds). "Inside the repository" and
        "slot" are decided on resolved folders (`_anchors`), so no spelling
        of a path (junction above the root, 8.3 name, subst, a `.venv` moved
        through a junction) switches the rule off.
    @note `parent` comes from the environment: it is trusted only when it is
        itself outside the repository, a slot or below one whose lock another
        process holds; a child below it must also be a path that does not
        exist yet (a child's base temp is always new; review 2026-11-21,
        H9-L3: a leaked variable naming a live slot opened every path below).
    @note Everywhere but in a slot, an existing base temp that holds files
        and carries no `BASETEMP_MARKER` is refused: pytest empties a base
        temp at start and would delete what is in it (review 2026-11-21,
        H9-M2). A slot is exempt: its lock and `empty_slot` protect it.
    """
    if basetemp is None or str(basetemp) == "":
        return None
    if _mapped_to_share(basetemp):
        # A clear reason (eighth round): the user did give a drive letter.
        return (f"--basetemp={basetemp}: drive {str(basetemp)[:2]} is mapped to a network share; this suite "
                "needs a local drive for its base temp: run from a local checkout, or give no --basetemp.")
    if not _plain_drive_path(basetemp):
        return (f"--basetemp={basetemp} is a device, volume or network spelling; give it as an ordinary "
                "drive path (X:\\...), or give no --basetemp.")
    if basetemp_is_link(basetemp):
        return (f"--basetemp={basetemp} is a link or junction; pytest empties a base temp and would "
                "delete the link's target. Use a real folder, or give no --basetemp.")
    if _contains_a_root(basetemp, root):
        return (f"--basetemp={basetemp} is the repository, its .venv or .venv/{WORK_DIR_NAME}, or a folder "
                "that contains one of them; pytest empties a base temp and would delete it.")
    inside = _inside(basetemp, root)
    if inside and slot_name(basetemp, root) is not None:
        return None
    if not inside:
        reason = _unmarked_contents(basetemp)
        if reason:
            return (f"--basetemp={basetemp} already exists and {reason}; pytest empties its base temp at "
                    "start and would delete everything in it. Give a new or empty folder, or give no "
                    "--basetemp.")
        return None
    if parent and _valid_parent(parent, root) and _canonical(parent) in _canonical(basetemp).parents:
        if os.path.lexists(os.path.abspath(_strip_long_prefix(str(basetemp)))):
            return (f"--basetemp={basetemp} is below the parent run's base temp but already exists; a "
                    "child run's base temp must be a new folder (pytest would empty it).")
        return None
    allowed = ", ".join(f".venv/{WORK_DIR_NAME}/{slot}" for slot in PUBLIC_SLOTS)
    return (f"--basetemp={basetemp} is inside the repository but not one of the fixed slots; "
            f"a new folder per run piles up on disk (1.1 TB on 2026-11-20). Use one of: {allowed}.")


# ── Walking without links ───────────────────────────────────────────────


def _is_link_entry(entry: os.DirEntry) -> bool:
    """True for a symbolic link or a Windows junction (never entered)."""
    try:
        return entry.is_symlink() or bool(getattr(entry, "is_junction", lambda: False)())
    except OSError:
        return True


def iter_files(path: Path):
    """@brief Yield the files under `path` as ``os.DirEntry``, never entering a link or a junction.

    @param path Folder to walk.
    @return A generator of the regular files' ``os.DirEntry``, in no set order.
    @note Unreadable folders are skipped silently.
    """
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if _is_link_entry(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            yield entry
                    except OSError:
                        continue
        except OSError:
            continue


def _long(path: Path) -> str:
    """Return `path` in the form Windows accepts beyond 260 characters."""
    text = os.path.abspath(str(path))
    if os.name == "nt" and not text.startswith("\\\\?\\"):
        return "\\\\?\\" + text
    return text


def folder_size(path: Path) -> int:
    """@brief Sum of the file sizes under `path`, in bytes, without following links.

    @param path Folder to measure.
    @return The size in bytes; unreadable entries count as 0.
    """
    total = 0
    for entry in iter_files(Path(_long(path))):
        try:
            total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def _is_link(path: Path) -> bool:
    """Return True for a symbolic link or a Windows junction (never followed)."""
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    return bool(is_junction and is_junction(path))


# ── What .venv holds ────────────────────────────────────────────────────


def looks_like_basetemp(folder: Path) -> bool | None:
    """@brief Whether `folder` is a pytest base temp of this suite, on positive evidence only.

    @param folder A sub-folder of the virtual environment.
    @return True when `BASETEMP_MARKER` is a regular file at its top (written
        by tests/conftest.py into every base temp it uses); False otherwise,
        an empty folder included; None when it cannot be read.
    @note Folders left before the marker existed are never recognised: they
        are reported as unknown and left alone. Deleting user data by mistake
        costs more than a folder left behind (review 2026-11-20).
    """
    try:
        with os.scandir(_long(folder)) as entries:
            for entry in entries:
                if entry.name == BASETEMP_MARKER:
                    return not _is_link_entry(entry) and entry.is_file(follow_symlinks=False)
    except OSError:
        return None
    return False


def write_marker(basetemp: Path) -> None:
    """@brief Mark `basetemp` as a pytest base temp of this suite (`BASETEMP_MARKER`).

    @param basetemp The base temp folder of the running session.
    @note Errors are ignored: an unmarked folder is only never deleted.
    """
    try:
        marker = Path(basetemp) / BASETEMP_MARKER
        if not marker.exists():
            marker.write_text("pytest base temp of the KiCadGen suite (tools/clean_test_temp.py)\n",
                              encoding="utf-8")
    except OSError:
        pass


@dataclass
class VenvInventory:
    """@brief The sub-folders of a virtual environment, sorted by what may be done with them."""

    #: Marked test work folders at the top of the environment, outside
    #: `WORK_DIR_NAME` (left by runs made before the slot rule; the guard
    #: no longer lets a run create one): deletable.
    work: list[Path] = field(default_factory=list)
    #: Folders without the marker: reported, never deleted.
    unknown: list[str] = field(default_factory=list)
    #: The `unknown` folders that hold a ``test_*`` sub-folder: probably runs
    #: made without this suite's harness (an old worktree, another tool).
    #: Shown by the end-of-run warning, still never deleted automatically.
    suspects: list[str] = field(default_factory=list)
    #: Folders that cannot be read (permissions): need an administrator.
    unreadable: list[str] = field(default_factory=list)
    #: Links at the top of the environment: never followed nor deleted.
    links: list[str] = field(default_factory=list)
    #: Entries of `WORK_DIR_NAME` that are neither a slot nor a slot's lock
    #: file (nor the lock of tools/run_test_halves.py), by name: every one,
    #: deletable or not.
    strays: list[str] = field(default_factory=list)
    #: The `strays` that are real folders carrying `BASETEMP_MARKER`:
    #: deletable without a lock (a stray is never a run's base temp under the
    #: rule; review 2026-11-21, H9-M1).
    stray_work: list[Path] = field(default_factory=list)
    #: The other `strays` (no marker, a file, a link, unreadable): listed
    #: for removal by hand, never deleted by the tool.
    stray_other: list[str] = field(default_factory=list)


def inspect(venv: Path = DEFAULT_VENV) -> VenvInventory:
    """@brief Sort the sub-folders of `venv` into work folders, unknown, unreadable, links and slot strays.

    @param venv The virtual environment folder.
    @return The inventory; protected folders are not listed at all.
    @throws NotAVirtualEnvironment When `venv` has no ``pyvenv.cfg``.
    """
    if not (venv / "pyvenv.cfg").is_file():
        raise NotAVirtualEnvironment(f"{venv} has no pyvenv.cfg: not a virtual environment, nothing done")
    inventory = VenvInventory()
    for folder in sorted((p for p in venv.iterdir() if p.is_dir()), key=lambda p: p.name.casefold()):
        if folder.name.casefold() in PROTECTED:
            continue
        if _is_link(folder):
            inventory.links.append(folder.name)
            continue
        if folder.name.casefold() == WORK_DIR_NAME.casefold():
            allowed = ({slot.casefold() for slot in SLOTS} | {f"{slot}.lock".casefold() for slot in SLOTS}
                       | {f"{BOTH_LOCK_NAME}.lock".casefold()})
            try:
                strays = sorted((e for e in folder.iterdir() if e.name.casefold() not in allowed),
                                key=lambda e: e.name.casefold())
            except OSError:
                inventory.unreadable.append(folder.name)
                continue
            for entry in strays:
                inventory.strays.append(entry.name)
                # A link is never followed, so never judged by its target's marker.
                if not _is_link(entry) and looks_like_basetemp(entry):
                    inventory.stray_work.append(entry)
                else:
                    inventory.stray_other.append(entry.name)
            continue
        shape = looks_like_basetemp(folder)
        if shape is None:
            inventory.unreadable.append(folder.name)
        elif shape:
            inventory.work.append(folder)
        else:
            inventory.unknown.append(folder.name)
            if _has_test_folder(folder):
                inventory.suspects.append(folder.name)
    return inventory


def _has_test_folder(folder: Path) -> bool:
    """True when `folder` holds a ``test_*`` sub-folder at its top (the shape of a pytest base temp)."""
    try:
        with os.scandir(_long(folder)) as entries:
            return any(entry.name.startswith("test_") and not _is_link_entry(entry)
                       and entry.is_dir(follow_symlinks=False) for entry in entries)
    except OSError:
        return False


# ── Slots: lock and emptying ────────────────────────────────────────────


class SlotLock:
    """@brief Exclusive lock of one slot, held by a pytest run for its whole session.

    The lock is a byte range lock on ``<slot>.lock`` next to the slot: the
    operating system releases it when the process ends, even when killed,
    so a crashed run never leaves a slot locked.
    @note The lock lives on a raw descriptor (an int from ``os.open``), not
        a Python file object: nothing in the interpreter closes it during
        shutdown, so a run that never calls `release` holds its slot until
        the process has really exited (review 2026-11-20, fourth round).
        ``os.open`` descriptors are not inherited by child processes.
    """

    def __init__(self, slot_dir: Path):
        """@brief Prepare the lock of `slot_dir` (nothing is locked yet).

        @param slot_dir The slot folder, ``.venv/pytest-work/<slot>``.
        """
        self.path = Path(slot_dir).parent / f"{Path(slot_dir).name}.lock"
        self._fd = None

    def acquire(self) -> None:
        """@brief Take the lock, trying again for at most `ACQUIRE_RETRY_S` while it is taken.

        @throws SlotBusy When another process still holds it after
            `ACQUIRE_RETRY_S`.
        @throws SlotError When the lock file cannot be created (no write
            permission on ``pytest-work``).
        @note The short retry exists because `is_held` probes a free lock by
            taking it for an instant: a single non-blocking attempt in that
            instant would report a free slot as busy (review 2026-11-21,
            R6-L4). A run holding the slot keeps it far longer, so a busy
            slot is still refused, only up to `ACQUIRE_RETRY_S` later.
        """
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        except OSError as error:
            raise SlotError(f"cannot create the lock file {self.path}: {error}") from error
        deadline = time.monotonic() + ACQUIRE_RETRY_S
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() < deadline:
                    time.sleep(_ACQUIRE_STEP_S)
                    continue
                os.close(fd)
                raise SlotBusy(f"{self.path.parent / self.path.stem} is in use by another pytest run") from error
        self._fd = fd

    def write_note(self, text: str) -> None:
        """@brief Store a short ASCII note in the lock file while the lock is held.

        @param text The note (tools/run_test_halves.py writes the token of
            its ``both`` run, see `BOTH_RUN_ENV`); it replaces any older note.
        @throws SlotError When the lock is not held by this object or the
            note cannot be written.
        @note Written past the locked byte (`_NOTE_OFFSET`), so other
            processes can read it with `read_note` while the lock is held.
        """
        if self._fd is None:
            raise SlotError(f"{self.path} is not held; a note is written only by its holder")
        data = text.encode("ascii")
        try:
            os.lseek(self._fd, _NOTE_OFFSET, os.SEEK_SET)
            os.write(self._fd, data)
            os.ftruncate(self._fd, _NOTE_OFFSET + len(data))
        except OSError as error:
            raise SlotError(f"cannot write the note of {self.path}: {error}") from error

    def read_note(self) -> str | None:
        """@brief The note stored by the holder (`write_note`), or None.

        @return The note, without surrounding blanks; None when there is no
            lock file, it cannot be read, or it holds no ASCII note.
        @note Reads past the locked byte only and creates nothing.
        """
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except OSError:
            return None
        try:
            os.lseek(fd, _NOTE_OFFSET, os.SEEK_SET)
            data = os.read(fd, _NOTE_MAX)
        except OSError:
            return None
        finally:
            os.close(fd)
        try:
            note = data.decode("ascii").strip()
        except UnicodeDecodeError:
            return None
        return note or None

    def is_held(self, *, expect_held: bool = False) -> bool:
        """@brief Whether a lock on this slot is held right now, without creating anything.

        @param expect_held True when the caller expects the lock to be held
            for a whole run and only checks that it still is (`_valid_parent`:
            every child pytest asks about the slot its parent holds): the
            first attempt that finds the lock taken answers True at once,
            without the `ACQUIRE_RETRY_S` retry. False (the default) keeps the
            retry, for callers that must not read a free lock as held.
        @return True when the lock file exists and its lock still cannot be
            taken after `ACQUIRE_RETRY_S` (another process, or another
            descriptor of this one, holds it), or at the first taken attempt
            with `expect_held`; False when there is no lock file (nobody ever
            took it), when it cannot be opened, or when the lock was free (it
            is given back at once).
        @note Unlike `acquire`, neither ``pytest-work`` nor the lock file is
            created: asking about a free slot leaves the disk as it was
            (review 2026-11-21, H9-L3).
        @note A taken lock is tried again for `ACQUIRE_RETRY_S`, as `acquire`
            does: another probe holds a free lock for an instant too, and two
            probes meeting there (``tools/clean_test_temp.py`` asking about
            the ``both`` lock while ``tools/run_test_halves.py`` asks about
            it or a slot) must not read a free lock as held (review
            2026-11-21, RK4-L1). A real holder keeps its lock for a whole
            run, so a held lock is still reported, only that much later.
        @note `expect_held` trades that guard for speed where the answer is
            almost always «held» (review 2026-11-21, RL4-L2: each child pytest
            paid the whole 0.2 s retry asking about its parent's slot). Its
            declared limit: a free lock that another probe holds in the very
            instant of the first attempt reads as held, so a stale parent
            slot could pass as alive for that one check.
        """
        try:
            fd = os.open(self.path, os.O_RDWR)
        except OSError:
            return False
        try:
            # With `expect_held` the first taken attempt is the answer: the
            # deadline is already past.
            deadline = time.monotonic() + (0.0 if expect_held else ACQUIRE_RETRY_S)
            while not self._try_lock_once(fd):
                if time.monotonic() >= deadline:
                    return True
                time.sleep(_ACQUIRE_STEP_S)
            # Taken: give it back at once, the probe only asked.
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        finally:
            os.close(fd)

    @staticmethod
    def _try_lock_once(fd: int) -> bool:
        """One non-blocking attempt to lock byte 0 of `fd`: True when taken, False when another descriptor holds it."""
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def release(self) -> None:
        """@brief Give the lock back (no effect when not held)."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def both_run_problem(basetemp: Path | str | None, root: Path = ROOT, run_token: str | None = None) -> str | None:
    """@brief Tell why a run must not use `basetemp` while a ``both`` run of tools/run_test_halves.py is going, or None.

    @param basetemp The ``--basetemp`` value, or None.
    @param root The repository root.
    @param run_token The value of `BOTH_RUN_ENV` in this run's environment,
        or None.
    @return None when `basetemp` is not full-1/full-2 (`FULL_SLOTS`), when
        no ``both`` holds the `BOTH_LOCK_NAME` lock next to it, or when
        `run_token` is ``<note>:<slot>`` with the note that ``both`` wrote in
        its lock file (the run is that ``both``'s own half in its own slot);
        otherwise an English refusal.
    @note Without it, a hand-run pytest, a lone half with an explicit base
        temp or ``PYTEST_ADDOPTS`` naming full-1 during a ``both``'s second
        half emptied the first half's evidence: the ``both`` lock was checked
        only by tools/run_test_halves.py (review 2026-11-21, R6-L3). Checked
        before the slot is locked or emptied; it creates nothing.
    """
    slot = slot_name(basetemp, root)
    if slot not in FULL_SLOTS:
        return None
    lock = SlotLock(Path(os.path.abspath(_strip_long_prefix(str(basetemp)))).parent / BOTH_LOCK_NAME)
    if not lock.is_held():
        return None
    note = lock.read_note()
    if note and run_token == f"{note}:{slot}":
        return None
    return (f"--basetemp={basetemp} is the slot {slot} of a running 'tools/run_test_halves.py both'; "
            "emptying it now would delete that run's files or the evidence of its first half. Wait for "
            "that run to end, or give no --basetemp.")


def _make_writable_and_retry(function, path, _error, errors: list | None = None) -> None:
    """Clear the read-only flag of `path` and retry the removal once (rmtree `onexc`); record a final failure in `errors`."""
    try:
        os.chmod(path, stat.S_IWRITE)
        function(path)
    except OSError as error:
        if errors is not None:
            errors.append(error)


def _is_access_denied(error: OSError) -> bool:
    """True when `error` is a permission refusal, not a file held open by another process."""
    winerror = getattr(error, "winerror", None)
    if winerror is not None:
        return winerror == _ERROR_ACCESS_DENIED
    import errno
    return error.errno in (errno.EACCES, errno.EPERM)


@dataclass
class SlotEmptying:
    """@brief What `empty_slot` could not remove, and why."""

    #: Paths still there afterwards, at most 5; empty when the slot is gone.
    left: list[str] = field(default_factory=list)
    #: True when a refusal was a permission error (a slot created by an
    #: elevated run or another user), not a file held open.
    access_denied: bool = False
    #: True when the slot itself is a link or junction: never emptied
    #: through it (review 2026-11-20, third round).
    is_link: bool = False


def empty_slot(slot_dir: Path) -> SlotEmptying:
    """@brief Remove `slot_dir` with everything in it, as pytest would at start, and say what could not go.

    @param slot_dir The slot folder (its lock must be held by the caller).
    @return The outcome: nothing left when the slot is gone or never existed;
        otherwise the paths still there and whether the cause is a
        permission refusal (needs an administrator) rather than a file held
        open by another process (review 2026-11-20).
    """
    if _is_link(Path(slot_dir)):
        return SlotEmptying(left=[str(slot_dir)], is_link=True)
    if not Path(slot_dir).exists():
        return SlotEmptying()
    errors: list[OSError] = []
    shutil.rmtree(_long(slot_dir),
                  onexc=lambda function, path, error: _make_writable_and_retry(function, path, error, errors))
    if not Path(slot_dir).exists():
        return SlotEmptying()
    left = [entry.path for _, entry in zip(range(5), iter_files(Path(_long(slot_dir))))] or [str(slot_dir)]
    sharing = any(getattr(error, "winerror", None) == _ERROR_SHARING_VIOLATION for error in errors)
    denied = any(_is_access_denied(error) for error in errors) and not sharing
    return SlotEmptying(left=left, access_denied=denied)


# ── Cleaning ────────────────────────────────────────────────────────────


@dataclass
class CleanReport:
    """@brief What a listing or a cleaning found and did.

    @note Sizes are in bytes; ``freed`` counts only folders actually gone.
    """

    #: Work folders found, by name.
    found: list[str] = field(default_factory=list)
    #: Total size of the work folders found, bytes.
    size: int = 0
    #: Folders removed (only with ``delete=True``).
    removed: list[str] = field(default_factory=list)
    #: Bytes of the removed folders.
    freed: int = 0
    #: Folders still there after a deletion attempt.
    left: list[str] = field(default_factory=list)
    #: Folders skipped because they are links.
    links: list[str] = field(default_factory=list)
    #: Folders not recognised as test work folders: never deleted.
    unknown: list[str] = field(default_factory=list)
    #: Folders that cannot be read: need an administrator.
    unreadable: list[str] = field(default_factory=list)
    #: Slots skipped because a run holds them.
    busy_slots: list[str] = field(default_factory=list)
    #: Marked folders of ``pytest-work`` that are not slots
    #: (``pytest-work/<name>``): part of ``found``, deleted by ``--yes``.
    strays_marked: list[str] = field(default_factory=list)
    #: Entries of ``pytest-work`` that are not slots and carry no marker
    #: (``pytest-work/<name>``): never deleted, to be removed by hand.
    strays_by_hand: list[str] = field(default_factory=list)


def clean(venv: Path = DEFAULT_VENV, delete: bool = False, measure: bool = True, out=None,
          include_slots: bool = False) -> CleanReport:
    """@brief List the test work folders of `venv` and, with `delete`, remove them.

    @param venv The virtual environment folder.
    @param delete True removes the folders; False only lists them.
    @param measure False skips the sizes (faster on a very large tree).
    @param out Stream for one progress line per removed folder, or None.
    @param include_slots True also empties the slots of ``pytest-work``
        that no run holds; a busy slot is never touched. While a ``both``
        holds `BOTH_LOCK_NAME`, every slot of `FULL_SLOTS` counts as busy,
        whatever its own lock says; that lock is checked again right before
        each full slot is taken and once more while the slot is held, so a
        ``both`` that starts during the clean keeps its slots (Q4-L8).
    @return The report of what was found and done.
    @throws NotAVirtualEnvironment When `venv` has no ``pyvenv.cfg``.
    @note The targets are the marked folders at the top of `venv` and the
        marked strays of ``pytest-work`` (always, no lock: a stray is not a
        slot), plus the idle slots with `include_slots`. Unmarked strays go
        to ``strays_by_hand`` (review 2026-11-21, H9-M1).
    """
    inventory = inspect(venv)
    report = CleanReport(links=list(inventory.links), unknown=list(inventory.unknown),
                         unreadable=list(inventory.unreadable),
                         strays_marked=[f"{WORK_DIR_NAME}/{folder.name}" for folder in inventory.stray_work],
                         strays_by_hand=[f"{WORK_DIR_NAME}/{name}" for name in inventory.stray_other])
    targets = [(folder.name, folder, None) for folder in inventory.work]
    targets += [(f"{WORK_DIR_NAME}/{folder.name}", folder, None) for folder in inventory.stray_work]
    work_dir = venv / WORK_DIR_NAME
    if include_slots and (_is_link(venv) or _is_link(work_dir)):
        # A linked .venv or pytest-work is reported as never followed: its
        # slots are not emptied through it either (sixth round).
        report.links.append(f"{WORK_DIR_NAME} (slots not emptied through a link)")
    elif include_slots:
        for slot in SLOTS:
            if _is_link(work_dir / slot):
                # Never measured nor emptied through the link (fifth round).
                report.links.append(f"{WORK_DIR_NAME}/{slot}")
            elif (work_dir / slot).is_dir():
                targets.append((f"{WORK_DIR_NAME}/{slot}", work_dir / slot, slot))
    # While a ``both`` holds its lock, full-1 and full-2 both belong to it,
    # also the half that is not running: between the halves, or during the
    # second one, full-1's own lock is free but its folder holds the first
    # half's evidence (review 2026-11-21, S3-F1). The lock is asked about
    # for EACH full slot, right before it is taken and again once it is
    # held, never once for the whole clean: a ``both`` started while the
    # earlier folders were measured or removed would otherwise lose its
    # first half's evidence (review 2026-11-21, Q4-L8).
    both_lock = SlotLock(work_dir / BOTH_LOCK_NAME)
    for name, folder, slot in targets:
        size = folder_size(folder) if measure else 0
        report.found.append(name)
        report.size += size
        if not delete:
            continue
        if slot in FULL_SLOTS and both_lock.is_held():
            report.busy_slots.append(name)
            continue
        lock = None
        if slot is not None:
            lock = SlotLock(folder)
            try:
                lock.acquire()
            except SlotError:
                report.busy_slots.append(name)
                continue
        # From here on the slot's lock (when there is one) is given back by
        # the ``finally`` whatever happens, also when the check of the
        # ``both`` lock below raises (review 2026-11-21, RK4-L1).
        try:
            if slot in FULL_SLOTS and both_lock.is_held():
                # A ``both`` took its lock between the check above and this
                # slot's lock: the slot is its own now, so it is left alone.
                # From here on a ``both`` that starts finds this slot held
                # and does not run in it (`run_test_halves.slot_problem`,
                # `SlotLock.acquire` in tests/conftest.py) until it is
                # given back.
                report.busy_slots.append(name)
                continue
            shutil.rmtree(_long(folder), onexc=_make_writable_and_retry)
        finally:
            if lock is not None:
                lock.release()
        if folder.exists():
            report.left.append(name)
        else:
            report.removed.append(name)
            report.freed += size
            if out is not None:
                print(f"  removed {name}", file=out, flush=True)
    return report


def _gb(size: int) -> str:
    """Format a byte count as gigabytes with one decimal."""
    return f"{size / 1024 ** 3:.1f} GB"


def main(argv: list[str] | None = None) -> int:
    """@brief Command line entry point.

    @param argv Arguments without the program name; None reads `sys.argv`.
    @return 0 when everything listed was removed (or only listed), 1 when
        some folder was left or a slot was busy, 2 when the folder is not a
        virtual environment. Unmarked strays of ``pytest-work`` are listed
        for removal by hand and do not change the status.
    """
    parser = argparse.ArgumentParser(description="List or delete the pytest work folders left inside .venv.")
    parser.add_argument("--yes", action="store_true", help="delete them (without it, list only)")
    parser.add_argument("--include-slots", action="store_true",
                        help="also empty the idle slots of .venv/pytest-work (a busy slot is skipped)")
    parser.add_argument("--venv", type=Path, default=DEFAULT_VENV, help="virtual environment folder")
    parser.add_argument("--no-size", action="store_true", help="do not measure the sizes")
    args = parser.parse_args(argv)
    try:
        report = clean(args.venv, delete=args.yes, measure=not args.no_size,
                       out=sys.stdout if args.yes else None, include_slots=args.include_slots)
    except NotAVirtualEnvironment as error:
        print(error, file=sys.stderr)
        return 2
    sized = "" if args.no_size else f", {_gb(report.size)}"
    print(f"Test work folders in {args.venv}: {len(report.found)}{sized}")
    print(f"Always kept: the environment's own folders, the slots of {WORK_DIR_NAME} (unless "
          f"--include-slots), and every folder without the suite's marker file {BASETEMP_MARKER}")
    for name in report.links:
        print(f"Link left alone (never followed): {name}")
    for name in report.unknown:
        print(f"Not a test work folder, left alone: {name}")
    for name in report.strays_marked:
        print(f"Not a slot, marked as a test work folder (--yes removes it): {name}")
    for name in report.strays_by_hand:
        print(f"Not a slot and without the marker, left alone (remove it by hand if it is not needed): {name}")
    if report.unreadable:
        print(f"{len(report.unreadable)} folders cannot be read (permissions); removing them needs "
              f"administrator rights: {', '.join(report.unreadable[:10])}{' ...' if len(report.unreadable) > 10 else ''}")
    if not args.yes:
        if report.found:
            print("Nothing deleted. Run again with --yes to delete them.")
        return 0
    freed = "" if args.no_size else f", {_gb(report.freed)} freed"
    print(f"Removed: {len(report.removed)}{freed}")
    for name in report.busy_slots:
        print(f"Slot in use by a running pytest, left alone: {name}")
    for name in report.left:
        print(f"Could not remove: {name}")
    return 1 if report.left or report.busy_slots else 0


if __name__ == "__main__":
    sys.exit(main())
