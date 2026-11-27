---
name: run-test-suite
description: Run the pytest suite of this repository the way it is verified here — focused files first, then the full suite in two separate processes. Use it before reporting a change as done, before a commit and whenever CLAUDE.md or HANDOFF.md counts must be updated.
---

# Running the test suite

## 1. Focused tests first

Run the files that cover what you changed, always in the fixed slot
`focused` (pytest empties a reused base temp at start, so it never holds
files of a previous run):

```
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=.venv/pytest-work/focused tests/test_<area>.py
```

**Never invent a base temp name** (binding user rule, 2026-11-20: a new
`--basetemp` per run had piled up 1.1 TB in `.venv`). The only slots are
`.venv/pytest-work/full-1` and `full-2` (the splitter's halves), `focused` (the coordinator) and
`agent-1` .. `agent-8` (one per agent running tests in parallel, assigned in
its brief — two runs at the same time never share a slot: the second stops
with «is in use by another pytest run»: wait for that run to end, never take
another slot). `tests/conftest.py` refuses any
other base temp inside the repository, and outside the slots an existing
folder that holds files without the suite's marker (a slot is exempt: its
lock and the harness empty it). If a run stops with «cannot empty …
files still held open», an orphan process holds a file there: find and end
it, never switch to a new folder name. If the end of a run shows «test work
folders left in .venv outside the fixed slots», tell the user and
list them with `.venv/Scripts/python.exe tools/clean_test_temp.py`:
`--yes` deletes the marked ones (top of `.venv` and strays of
`pytest-work`), the unmarked ones are listed for removal by hand.

Always add `tests/test_documentation.py` when you touched production code,
tools, examples or `main.py`: it enforces the Doxygen `@brief` docstrings and
the English-only `#` comments.

## 2. Full suite: two halves, never one process

The single-process run can die at random with a native Qt/VTK fail-fast
(0xC0000409, no traceback; HANDOFF point 113). Use the splitter, which runs
each half in its own interpreter:

```
.venv/Scripts/python.exe tools/run_test_halves.py both            # uses .venv/pytest-work/full-1 and full-2 by itself
.venv/Scripts/python.exe tools/run_test_halves.py first --list     # see the partition
```

Never run a full suite and a focused run in the same slot at the same time.
Each half empties its slot when it starts, so a new `both` replaces the
previous run's evidence of failed tests in `full-1`/`full-2`: read it first.
`both` refuses a `--basetemp` after `--` or in `PYTEST_ADDOPTS`, and refuses
to start while `full-1`/`full-2` is in use or another `both` is running;
a lone `first`/`second` is refused (exit 2, it does not wait) while a `both`
runs when it would use the default slots or is given `full-1`/`full-2` (with
any other `--basetemp` it is left to `tests/conftest.py`), and so is any
pytest given `full-1`/`full-2` meanwhile (only the `both`'s own halves may
use them): wait for the `both` to end and start again. Meanwhile
`tools/clean_test_temp.py --yes --include-slots` leaves both `full-1` and
`full-2` alone, also the half that is not running.

The split is by file name at `test_photo_detector_ui.py`, computed at run
time, so a new test file always lands in exactly one half. The halves change
size as files are added: **the sum is what counts**. A full run takes
several minutes: start it in the background and wait for the notification.

## 3. Report the numbers exactly

Report per half and in total: passed, skipped, expected failures, subtests,
failed. Write them as in HANDOFF, e.g. `A 5760/10/19, B 3601/2, 0 falliti`.
A failure is reported with its output, never retried until green. A flaky
test is a defect to diagnose (find the root cause, as for point 113), not a
reason to rerun.

## 4. Extra checks by area

- KiCad packaging: `tests/test_kicad_library.py`, the four-language catalog
  tests (`tests/test_i18n.py`), KiCad CLI read-only export when installed.
- Installer or build: follow the `installer-change` skill.
- Canvas (symbol editor, footprint preview): the `test_canvas_*.py` unit
  tests and both `test_symbol_*_parity.py` / `test_footprint_*_parity.py`.

## 5. After a full green run

When the run precedes a commit, update the counts at the top of HANDOFF.md
and the baseline sentence in `.claude/CLAUDE.md` («is N passed, M skipped
and K subtests»), keeping the two aligned.
