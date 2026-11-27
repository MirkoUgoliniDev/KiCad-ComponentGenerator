---
paths:
  - "tests/**"
  - "tools/run_test_halves.py"
  - "tools/clean_test_temp.py"
  - "pytest.ini"
---

# Tests

Facts that every change here must keep. How to run the suite and report the
numbers: `run-test-suite` skill; a red GitHub run: `ci-green` skill.

- **A test that passes only on the observed case is not a verification**
  (binding user rule, `.claude/CLAUDE.md` «Correzioni»): each rule gets a
  positive and a negative case that the rule must tell apart for a structural
  reason, not by numeric coincidence.
- **When a change breaks a test, update the contract it expresses**, having
  understood why it changed; never loosen the assertion until it turns green.
- **A failure is reported with its output**, never retried until green. A
  flaky test is a defect to diagnose, not a reason to rerun.
- **No network, no paid call**: `tests/conftest.py` blocks non-loopback
  traffic unless a test is marked `allow_network`; AI calls are faked through
  the `call=` parameter.
- **No assumption about the machine**: the GitHub runner has no KiCad, no
  FreeCAD and no untracked model weights; a test fakes them or uses the
  suite's own fixtures (hand-written glyph library, faked FreeCAD window
  fixture).
- **Full suite in two processes** (`tools/run_test_halves.py both`): a
  single process can die with a native Qt/VTK fail-fast (HANDOFF point 113).
  The splitter uses the fixed slots `.venv/pytest-work/full-1` and `full-2`
  (one per half) by itself. Each slot is emptied when its half starts, so a
  new `both` replaces the previous run's evidence of failed tests: read it
  first. `both` refuses a base temp given after `--` or in `PYTEST_ADDOPTS`
  (the second half would empty the first one's), refuses to start while
  `full-1` or `full-2` is in use or another `both` runs (it holds
  `pytest-work/run-both.lock` for its whole run), and a lone `first`/`second`
  is refused (exit 2, it never waits) while a `both` runs when it would use
  the default slots or is given `full-1`/`full-2` (a lone half given any
  other base temp is left to `tests/conftest.py`); nothing is emptied
  before these checks. `both` takes that lock BEFORE checking `full-1` and
  `full-2` and gives it back when it refuses, so a clean cannot take
  `full-1` between its checks and its lock. While that lock is held,
  `tools/clean_test_temp.py --include-slots` treats both `full-1` and
  `full-2` as busy, also the half whose own lock is free (the first half's
  evidence stays during the second one). While that lock is held, `tests/conftest.py` lets only
  the `both`'s own halves use `full-1`/`full-2` (a random token written in the
  lock file and given to each half as `KICADGEN_TEST_BOTH_RUN=<token>:<slot>`,
  `both_run_problem`): a hand-run pytest, a lone half or `PYTEST_ADDOPTS`
  naming a full slot meanwhile stops with a usage error. A slot lock that is
  taken is retried for 0.2 s before «in use», both by `SlotLock.acquire` and
  by the probe `SlotLock.is_held` (which takes a free lock for an instant):
  a probe does not make a concurrent acquire or probe read a free lock as
  held unless the probe keeps it for more than those 0.2 s (a timing
  guarantee, not an absolute one). The parent-slot check of a child pytest
  (`_valid_parent`) asks `is_held(expect_held=True)`, which answers «held» at
  the first taken attempt without the retry: there a probe's instant can make
  a stale parent slot pass as alive for that one check (declared limit).
- **Base temp only in a fixed slot — binding user rule (2026-11-20, «carved
  in stone»).** A new `--basetemp` per run piled up 1.1 TB in `.venv`
  (about 4,900 folders, mostly per-test profile databases). Inside the
  repository a base temp lives only in `.venv/pytest-work/<slot>`: `full-1`
  and `full-2` (the splitter's halves), `focused` (the coordinator's focused runs), `agent-1` ..
  `agent-8` (one per agent running tests in parallel, assigned in its
  brief; two parallel runs never share a slot, since pytest empties a slot
  at start). Without an assigned slot, give no `--basetemp` at all (pytest's
  own folder, which keeps the last three runs). Never invent a new name:
  `tests/conftest.py` refuses it (`basetemp_problem` in
  `tools/clean_test_temp.py`; below a slot only the child pytest runs a test
  starts, through `KICADGEN_TEST_PARENT_BASETEMP`, only while the parent's
  slot is locked and only on a path that does not exist yet), locks the
  slot for the whole run (a second run in a busy slot stops with «wait for
  that run to end, or give no --basetemp»: never take another agent's slot),
  empties it itself (a file still held open stops the run naming that file),
  removes the databases of each PASSED test (a failed test keeps them as
  evidence) and warns at the end of a run about work folders outside the
  slots. `tools/clean_test_temp.py` lists them; `--yes` removes only folders
  carrying the suite's marker file (written into every base temp): the
  marked folders at the top of `.venv` and the marked strays of
  `pytest-work` (entries that are not slots); an unmarked stray is listed
  «remove it by hand» and never deleted; the slots only with
  `--include-slots` (and never a busy slot). `--collect-only` and `--help`
  never take nor empty a slot. The slot `suite-check` is suite-only: the
  busy-slot test of `tests/test_clean_test_temp.py` holds it; it is never
  assigned to a person or an agent and the refusal message does not offer
  it.
  Everywhere (inside the repository or not) the harness also refuses a base
  temp that is itself a link or junction, that is or contains the
  repository, its `.venv` or `pytest-work`, or that is not an ordinary local
  drive path (device, volume, UNC spellings, a drive mapped to a network
  share): pytest empties a base temp after resolving it. A checkout on a
  network drive therefore cannot use the slots: run from a local checkout,
  or give no `--basetemp`. Outside the slots it also refuses an existing
  folder that holds files and carries no marker (Git Bash turns
  `--basetemp=$EMPTY/` into `C:/Program Files/Git/`): a new path, an empty
  folder or a marked one is accepted.
  Known limit: the refusal lives in `tests/conftest.py`, so a run with
  `--noconftest`, or of test files outside `tests/` that do not load it, is
  not checked; no root-level conftest stub was added, since one that loads
  `tests/conftest.py` would register its hooks and fixtures twice for the
  files under `tests/`.
- **The full suite is valid only on code at rest**: nothing edited and no
  other pytest running meanwhile; a red test is reproduced alone.
- Dialogs are released after `exec()` and pooled work has a shutdown path: an
  object kept alive can crash a later test through the garbage collector.
