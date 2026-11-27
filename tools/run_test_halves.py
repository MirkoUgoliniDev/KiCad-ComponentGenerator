"""@brief Run the test suite in two separate pytest processes.

Usage::

    python tools/run_test_halves.py first|second|both [--list] [--timeout MINUTES] [-- <pytest args>]

The full suite in a single process can die at random with a native Qt/VTK
fail-fast (HANDOFF point 113): no traceback, the whole run is lost. Until that
is fixed at the root, CI and local verification run the suite in two halves,
each in its own interpreter. The split is by file name: the files that sort
before ``tests/test_photo_detector_ui.py`` form the first half, that file and
every later one the second. The partition is computed from the file system at
run time, so a new test file always lands in exactly one half.

@note The script works on every OS (plain ``pathlib`` and ``subprocess``), so
    the same command runs on the Windows CI runner and on a developer machine.
@note Without ``--basetemp`` after ``--`` each half uses its fixed slot,
    ``.venv/pytest-work/full-1`` and ``full-2`` (`with_default_basetemp`,
    rule of 2026-11-20). A slot is emptied when its half starts, so a new
    ``both`` replaces the files the previous run left there (the evidence
    of its failed tests): look at them before starting another run.
@note ``both`` refuses a base temp given after ``--`` or in
    ``PYTEST_ADDOPTS`` (the second half would reuse it and empty the first
    half's evidence) and refuses to start while full-1 or full-2 is in use
    or another ``both`` is running; a lone ``first``/``second`` refuses to
    start (exit 2, it never waits) while a ``both`` is running, also when it
    is given full-1 or full-2 as its base temp (`slot_problem`, review
    2026-11-21, H9-L2 and R6-L3). Nothing is emptied before these checks.
    A ``both`` takes its lock before checking full-1/full-2 and gives it back
    when it refuses (RK4-L1).
@note A ``both`` run writes a random token in its lock file and gives each
    half ``KICADGEN_TEST_BOTH_RUN=<token>:<slot>``: tests/conftest.py lets
    only that half use full-1/full-2 while the ``both`` lock is held, so a
    hand-run pytest there is refused too (``both_run_problem`` of
    tools/clean_test_temp.py, R6-L3).
@note ``--timeout MINUTES`` bounds each half: a half still running then has
    its whole process tree killed and counts as failed (exit HALF_TIMEOUT_EXIT).
    Without it a half runs as long as it takes; the per-test watchdog of
    tests/conftest.py already stops a single hung test (review 2026-11-16,
    R12-10).
"""
from __future__ import annotations

import os
import secrets
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: First file of the second half (HANDOFF point 113: the crash happens at the
#: passage from test_photo_detection_generality.py to this file).
SPLIT_AT = "test_photo_detector_ui.py"
#: Arguments always given to pytest, as in the documented command line.
BASE_ARGS = ("-q", "-p", "no:cacheprovider")
#: Exit status of a half stopped by --timeout (pytest itself uses 0-5).
HALF_TIMEOUT_EXIT = 124
#: Base temp of each half when the caller gives none: the fixed slots
#: «full-1» and «full-2» (rule of 2026-11-20, tools/clean_test_temp.py
#: SLOTS). Each half's slot is emptied at its own start, so a run never
#: leaves a new folder behind and the second half never wipes the first
#: one's evidence.
DEFAULT_BASETEMPS = {half: ROOT / ".venv" / "pytest-work" / f"full-{half}" for half in (1, 2)}


def with_default_basetemp(extra: list[str], half: int = 1) -> list[str]:
    """@brief Return the pytest arguments with ``--basetemp`` added when the caller gave none.

    @param extra The arguments after ``--``.
    @param half 1 for the first half, 2 for the second: picks its slot.
    @return `extra` unchanged when it names a base temp (``--basetemp X`` or
        ``--basetemp=X``), when ``PYTEST_ADDOPTS`` names one (an appended
        option would silently override it), or on GitHub Actions (a fresh
        checkout piles nothing up, and pytest's own temp folder keeps the
        paths shorter than one inside the checkout); else `extra` plus
        ``--basetemp=<DEFAULT_BASETEMPS[half]>``.
    @note A base temp the caller gives is still checked by tests/conftest.py,
        which refuses one inside the repository outside the fixed slots.
    """
    if any(arg == "--basetemp" or arg.startswith("--basetemp=") for arg in extra):
        return list(extra)
    if "--basetemp" in os.environ.get("PYTEST_ADDOPTS", "") or os.environ.get("GITHUB_ACTIONS"):
        return list(extra)
    return [*extra, f"--basetemp={DEFAULT_BASETEMPS[half]}"]


def _gives_basetemp(extra: list[str]) -> bool:
    """True when the caller names a base temp, after ``--`` or in ``PYTEST_ADDOPTS``."""
    return (any(arg == "--basetemp" or arg.startswith("--basetemp=") for arg in extra)
            or "--basetemp" in os.environ.get("PYTEST_ADDOPTS", ""))


def _basetemp_in(args: list[str]) -> str | None:
    """The last ``--basetemp`` value in `args` (``--basetemp X`` or ``--basetemp=X``), as pytest would take it, or None."""
    value = None
    for index, arg in enumerate(args):
        if arg == "--basetemp" and index + 1 < len(args):
            value = args[index + 1]
        elif arg.startswith("--basetemp="):
            value = arg[len("--basetemp="):]
    return value


def _given_basetemp(extra: list[str]) -> str | None:
    """The base temp the caller gives, after ``--`` first, else in ``PYTEST_ADDOPTS`` (split as pytest splits it), or None."""
    given = _basetemp_in(extra)
    if given is not None:
        return given
    try:
        return _basetemp_in(shlex.split(os.environ.get("PYTEST_ADDOPTS", "")))
    except ValueError:
        # An unbalanced quote: pytest itself will report it.
        return None


def _names_a_full_slot(basetemp: str) -> bool:
    """True when `basetemp` (relative to the repository root, where the halves run) is one of `DEFAULT_BASETEMPS`."""
    tool = _slot_tool()
    path = Path(basetemp)
    if not path.is_absolute():
        path = ROOT / path
    return tool._canonical(path) in {tool._canonical(slot) for slot in DEFAULT_BASETEMPS.values()}


def _slot_tool():
    """Load tools/clean_test_temp.py by path (the tools folder is not a package; tests load this module by path)."""
    import importlib.util
    name = "_kicadgen_clean_test_temp"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "clean_test_temp.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def both_lock():
    """@brief The lock a ``both`` run holds for its whole duration, next to the default slots.

    @return An unacquired ``SlotLock`` whose file is
        ``<pytest-work>/run-both.lock`` (``BOTH_LOCK_NAME`` of
        tools/clean_test_temp.py, which never lists it as a stray).
    @note Derived from `DEFAULT_BASETEMPS` at call time, so it always sits
        next to the slots it protects.
    """
    tool = _slot_tool()
    return tool.SlotLock(DEFAULT_BASETEMPS[1].parent / tool.BOTH_LOCK_NAME)


def slot_problem(mode: str, extra: list[str], holding_both_lock: bool = False) -> str | None:
    """@brief Tell why `mode` must not start now, before anything is emptied, or None.

    @param mode ``first``, ``second`` or ``both``.
    @param extra The arguments after ``--``.
    @param holding_both_lock True when the caller already holds `both_lock`
        (`main` takes it BEFORE these checks for a ``both`` on the default
        slots): the lock is then not asked about, since it would read as
        held by this very run. Review 2026-11-21, RK4-L1.
    @return An English message, or None. ``both`` with a base temp given by
        the caller is refused (both halves would share it, and the second
        would empty the first one's evidence). A lone half given full-1 or
        full-2 as its base temp is refused while another ``both`` holds
        `both_lock` (R6-L3); any other base temp it is given is left to
        tests/conftest.py. When the default slots are used
        (`with_default_basetemp` adds them), ``both`` is refused while
        full-1 or full-2 is in use (a running half would have its slot, or
        the evidence of the half just finished, emptied) and every mode is
        refused while another ``both`` holds `both_lock`. Review
        2026-11-21, H9-L2.
    @note A lone half in a busy slot is refused by tests/conftest.py itself
        (the slot's lock and ``both_run_problem``); the same refusal is
        given here before pytest starts. The checks create nothing
        (``SlotLock.is_held``).
    @note Asked with `holding_both_lock` False for a ``both``, the checks
        leave a gap before the lock is taken in which
        ``tools/clean_test_temp.py --include-slots`` could take full-1
        (RK4-L1); `main` therefore takes the lock first.
    """
    if mode == "both" and _gives_basetemp(extra):
        return ("'both' runs two halves: a base temp given after -- or in PYTEST_ADDOPTS would be used by "
                "both, and the second half would empty it, deleting the first half's evidence. Give none "
                "(the halves use .venv/pytest-work/full-1 and full-2), or run 'first' and 'second' "
                "separately, each with its own base temp.")
    given = _given_basetemp(extra)
    if given is not None:
        # The early return used to skip the 'both' lock even when the given
        # base temp IS full-1 or full-2 (R6-L3).
        if _names_a_full_slot(given) and both_lock().is_held():
            return (f"--basetemp={given} is a slot of another running 'run_test_halves.py both'; starting "
                    "now would empty it. Wait for that run to end.")
        return None
    if with_default_basetemp(extra, 1) == list(extra):
        return None
    if not holding_both_lock and both_lock().is_held():
        return ("another 'run_test_halves.py both' is running; starting now would empty a slot it uses. "
                "Wait for it to end.")
    if mode == "both":
        tool = _slot_tool()
        busy = [path.name for path in DEFAULT_BASETEMPS.values() if tool.SlotLock(path).is_held()]
        if busy:
            return (f"{', '.join(busy)} in use by another pytest run; 'both' would empty those slots. "
                    "Wait for that run to end.")
    return None


class SplitError(RuntimeError):
    """@brief The suite cannot be split as documented."""


def split_test_files(tests_dir: Path, split_at: str = SPLIT_AT) -> tuple[list[str], list[str]]:
    """@brief Partition the test modules of a directory into two halves.

    @param tests_dir Directory that holds the ``test_*.py`` modules.
    @param split_at File name of the first module of the second half.
    @return Two sorted lists of POSIX paths relative to the repository root
        (or absolute when ``tests_dir`` is outside it): before and from
        ``split_at``. Ordering is by code point, independent of the locale.
    @throws SplitError When ``split_at`` does not exist or a half is empty:
        running an empty half would report success without testing anything.
    """
    names = sorted(path.name for path in tests_dir.glob("test_*.py") if path.is_file())
    if split_at not in names:
        raise SplitError(f"{split_at} not found in {tests_dir}; update SPLIT_AT.")
    first = [name for name in names if name < split_at]
    second = [name for name in names if name >= split_at]
    if not first or not second:
        raise SplitError("One half of the suite would be empty.")
    try:
        base = tests_dir.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        base = tests_dir.resolve().as_posix()
    return [f"{base}/{name}" for name in first], [f"{base}/{name}" for name in second]


def kill_process_tree(process: subprocess.Popen) -> None:
    """@brief Stop a process and every process it started.

    @param process A process started by `run_half` (in its own process group
        on POSIX).
    @note Windows: ``taskkill /T /F`` ends the tree by parent links. POSIX:
        the whole process group is killed. Then the process is reaped.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, timeout=60)
        else:
            import signal
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass
    process.wait()


def run_half(command: list[str], timeout_s=None, env=None) -> int:
    """@brief Run one half and return its exit status, killing it after `timeout_s`.

    @param command The pytest command line.
    @param timeout_s Seconds before the half is stopped, or None for no bound.
    @param env The half's whole environment, or None to inherit this one
        (a ``both`` run adds ``KICADGEN_TEST_BOTH_RUN``, see `main`).
    @return The process exit status, or HALF_TIMEOUT_EXIT when it was stopped.
    @throws BaseException Whatever interrupts the wait (Ctrl-C included) is
        re-raised after the half's process tree has been killed.
    """
    kwargs = {"cwd": ROOT}
    if env is not None:
        kwargs["env"] = env
    if os.name != "nt":
        kwargs["start_new_session"] = True
    process = subprocess.Popen(command, **kwargs)
    try:
        return process.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_process_tree(process)
        print(f"error: the half did not finish within {timeout_s / 60:g} minutes; "
              "its process tree was killed.", file=sys.stderr, flush=True)
        return HALF_TIMEOUT_EXIT
    except BaseException:
        # Ctrl-C or any error here: never leave a pytest tree behind.
        kill_process_tree(process)
        raise


def _parse_timeout(argv: list[str]) -> tuple[list[str], float | None]:
    """Remove ``--timeout MINUTES`` from argv; return the rest and the bound in seconds.

    Raises ValueError for a missing, non-numeric or non-positive value.
    """
    if "--timeout" not in argv:
        return argv, None
    index = argv.index("--timeout")
    if index + 1 >= len(argv):
        raise ValueError("--timeout needs a number of minutes")
    minutes = float(argv[index + 1])
    # "not > 0" also refuses NaN; an infinite bound would overflow the wait.
    if not minutes > 0 or minutes == float("inf"):
        raise ValueError("--timeout must be a positive, finite number of minutes")
    return argv[:index] + argv[index + 2:], minutes * 60


def main(argv: list[str]) -> int:
    """@brief Command-line entry point.

    @param argv Arguments after the program name.
    @return The first non-zero pytest exit code (HALF_TIMEOUT_EXIT for a
        half stopped by ``--timeout``), 0 when every half passed, 2 on a
        usage error, when another ``both`` holds the lock, or when
        `slot_problem` refuses to start (nothing run, nothing emptied).
    @note A ``both`` on the default slots takes `both_lock` before
        `slot_problem` and keeps it through the checks, giving it back when
        they refuse (review 2026-11-21, RK4-L1).
    @note Both halves run even when the first fails, so a single CI run shows
        the state of the whole suite; the exit code still reports the failure.
    """
    extra: list[str] = []
    if "--" in argv:
        index = argv.index("--")
        argv, extra = argv[:index], argv[index + 1:]
    listing = "--list" in argv
    argv = [arg for arg in argv if arg != "--list"]
    try:
        argv, timeout_s = _parse_timeout(argv)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if len(argv) != 1 or argv[0] not in ("first", "second", "both"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        first, second = split_test_files(ROOT / "tests")
    except SplitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    halves = {"first": [(1, first)], "second": [(2, second)], "both": [(1, first), (2, second)]}[argv[0]]
    if listing:
        for _half, files in halves:
            print("\n".join(files))
        return 0
    lock = None
    token = None
    if argv[0] == "both" and with_default_basetemp(extra, 1) != list(extra):
        # Held for the whole run, so no second 'both' (nor a lone half, see
        # slot_problem, nor a hand-run pytest, see tests/conftest.py) empties
        # full-1 while this one is on its second half. Taken BEFORE the slot
        # checks: checked first, tools/clean_test_temp.py --include-slots
        # could take full-1 in the gap (finding the lock still free) and
        # the first half would stop at its slot lock (RK4-L1). Taking it
        # empties nothing; a refusal below gives it back.
        lock = both_lock()
        token = secrets.token_hex(16)
        try:
            lock.acquire()
            # Only a run that carries this token in its environment is one
            # of our halves (both_run_problem, R6-L3).
            lock.write_note(token)
        except _slot_tool().SlotError as error:
            lock.release()
            print(f"error: another 'run_test_halves.py both' is running, or its lock cannot be taken: {error}",
                  file=sys.stderr)
            return 2
    status = 0
    try:
        # Inside the try, so the 'both' lock is given back on a refusal and
        # on any error of the checks themselves.
        problem = slot_problem(argv[0], extra, holding_both_lock=lock is not None)
        if problem:
            print(f"error: {problem}", file=sys.stderr)
            return 2
        for half, files in halves:
            print(f"== pytest on {len(files)} files: {files[0]} .. {files[-1]}", flush=True)
            args = with_default_basetemp(extra, half)
            env = None
            if token is not None:
                env = {**os.environ, _slot_tool().BOTH_RUN_ENV: f"{token}:{DEFAULT_BASETEMPS[half].name}"}
            code = run_half([sys.executable, "-m", "pytest", *BASE_ARGS, *args, *files], timeout_s, env=env)
            if code != 0 and status == 0:
                status = code
    finally:
        if lock is not None:
            lock.release()
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
