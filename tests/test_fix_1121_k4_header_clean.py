"""@brief Review 2026-11-21, findings Q4-L7 (linear STEP header scan) and Q4-L8 (both lock re-checked per full slot).

Q4-L7: the header statements were split by the regular expression
``_STRING|_COMMENT|;``; every «/*» that no «*/» follows was tried up to the
end of the text again, so 20,000 of them took tens of seconds (quadratic).
`step_identity._statement_ends` finds the same «;» in one pass. Positive
cases: 20,000 unclosed «/*» are scanned within a generous bound, and a
header that holds them is still read as before. Equivalence (negative)
cases: on hand-written and seeded random texts the new scan finds exactly
the «;» the old expression found -- a «;» inside a string literal or a
closed comment hides, a «;» after an unclosed «/*» or an unclosed
apostrophe does not.

Q4-L8: `clean_test_temp.clean(..., include_slots=True)` asked about the
lock of a ``both`` run once, before the loop; a ``both`` started later could
have its first half's slot emptied. Positive cases: a ``both`` lock that
appears while the earlier folders are measured, or between a full slot's
check and its lock, keeps full-1 and full-2. Negative case, structurally
different: a ``both`` lock taken and given back in the same moment (a run
that ended) leaves the idle full slots to be emptied. Every folder lives
under pytest's own ``tmp_path``, never in the real `.venv`.
"""
from __future__ import annotations

import random
import re
import sys
import time
from pathlib import Path

import pytest

from kicadgen.cad3d import step_identity as si
from kicadgen.cad3d.step_identity import StepLabelError, description_has_line, label_step, read_step_header

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import clean_test_temp as ct  # noqa: E402

#: Wall-clock bound, seconds, for texts the old scan needed about 20-45 s
#: for; generous for a slow runner, the linear scan takes milliseconds.
BOUND_S = 2.0

#: The expression the header scan used before Q4-L7, kept as the oracle of
#: the equivalence tests: same tokens, scanned left to right.
_OLD_HEADER_TOKEN = re.compile(si._STRING + r"|" + si._COMMENT + r"|;", re.DOTALL)

#: Number of unclosed «/*» of the reviewer's reproduction.
UNCLOSED = 20000


def _old_statement_ends(text: str, start: int = 0) -> list:
    """@brief The «;» positions the old expression found.

    @param text Text to scan.
    @param start Index where the scan begins.
    @return The start of every «;» token, in order.
    """
    return [token.start() for token in _OLD_HEADER_TOKEN.finditer(text, start) if token.group() == ";"]


def _step(header_body: str) -> str:
    """@brief A complete STEP text with one root product around a header body.

    @param header_body The statements between ``HEADER;`` and ``ENDSEC;``.
    @return The whole text, trailer included.
    """
    return ("ISO-10303-21;\nHEADER;\n" + header_body + "ENDSEC;\nDATA;\n"
            "#1=PRODUCT('Doc','Doc','',(#2));\nENDSEC;\nEND-ISO-10303-21;\n")


_DESCRIPTION = "FILE_DESCRIPTION(('d;/* not a comment */'),'2;1');\n"
_NAME = "FILE_NAME('n.step','2026-11-21T00:00:00',('a'),('o'),'p','s','');\n"


# ── Q4-L7: linear header scan ──────────────────────────────────────────


def test_twenty_thousand_unclosed_comments_are_scanned_fast_and_read_as_before():
    """@brief Positive: unclosed «/*» after a statement's bracket are plain text; the header is read, fast."""
    # FILE_SCHEMA's body ends in plain text after its bracket, so it is not
    # a statement this module reads and is skipped, as before the fix; no
    # «*/» follows anywhere, so none of the «/*» is a comment.
    text = _step(_DESCRIPTION + _NAME + "FILE_SCHEMA(('X')) " + "/* " * UNCLOSED + ";\n")
    assert "*/" not in text[text.index("FILE_SCHEMA"):]
    start = time.perf_counter()
    header = read_step_header(text)
    has_line = description_has_line(text, "d;/* not a comment */")
    labelled = label_step(text, "Part", "KiCadGen", ["Part"])
    elapsed = time.perf_counter() - start
    assert header.author == ("a",) and header.organization == ("o",)
    assert header.description == ("d;/* not a comment */",)
    assert has_line is True
    assert "FILE_NAME('Part.step'" in labelled.text and labelled.root_name == "Part"
    assert elapsed < BOUND_S, f"{UNCLOSED} unclosed comments took {elapsed:.2f} s"


@pytest.mark.parametrize("where", ["before_header", "inside_statement", "after_statements"])
def test_unclosed_comments_that_break_the_header_are_refused_fast(where):
    """@brief Unclosed «/*» where a keyword or the header end is expected: refused as before, fast."""
    flood = "/* " * UNCLOSED
    text = {
        # Not a gap between ISO-10303-21; and HEADER; (no «*/» closes it).
        "before_header": "ISO-10303-21;\n" + flood + "\nHEADER;\n" + _DESCRIPTION + _NAME + "ENDSEC;\n",
        # FILE_NAME hidden behind text that is not a comment: missing.
        "inside_statement": "ISO-10303-21;\nHEADER;\n" + _DESCRIPTION + flood + _NAME + "ENDSEC;\n",
        # No ENDSEC after them: the header never closes.
        "after_statements": "ISO-10303-21;\nHEADER;\n" + _DESCRIPTION + _NAME + flood,
    }[where] + "END-ISO-10303-21;\n"
    start = time.perf_counter()
    with pytest.raises(StepLabelError):
        read_step_header(text)
    # Timed only: `description_has_line` answers at the first FILE_DESCRIPTION
    # it meets, before the header's end is seen, which this fix leaves as
    # it was; the opening is refused in any case.
    description_has_line(text, "d;/* not a comment */")
    if where == "before_header":
        assert description_has_line(text, "d;/* not a comment */") is False
    assert time.perf_counter() - start < BOUND_S


@pytest.mark.parametrize("text", [
    # A «/*» inside a string literal opens nothing.
    "A('/*');B;",
    "A('x/*y');B('*/');C;",
    # A «;» or an apostrophe inside a closed comment is hidden.
    "A /* ; ' */ ;B;",
    # Nested-looking comments end at the FIRST «*/»: the «;» after it counts.
    "A /* x /* y */ ; */ ;",
    "/*/ ; */;",
    "/**/;/***/;/* * */;",
    # Comments between tokens.
    "FILE_NAME /* c */ ( 'n' /* ; */ , 'm' ) /* ' */ ;",
    # An unclosed comment is plain text: every later «;» counts.
    "A; /* B; C;",
    "A; /* x */ /* B; C;",
    # An unclosed apostrophe is plain text too, also with a «/*» after it.
    "A; 'B; /* C; */ D;",
    # A doubled apostrophe stays inside the literal.
    "A('it''s;');B;",
    # Nothing to find.
    "",
    "no statement end",
])
def test_the_scan_finds_the_same_statement_ends_as_the_old_expression(text):
    """@brief Equivalence: string literals and closed comments hide «;», unclosed ones do not."""
    assert list(si._statement_ends(text, 0)) == _old_statement_ends(text)


def test_the_scan_matches_the_old_expression_on_random_texts():
    """@brief Equivalence on seeded random texts of the characters that matter, from every start."""
    generator = random.Random(20261121)
    alphabet = "'/*; a\n"
    for _ in range(4000):
        text = "".join(generator.choice(alphabet) for _ in range(generator.randint(0, 24)))
        start = generator.randint(0, len(text))
        assert list(si._statement_ends(text, start)) == _old_statement_ends(text, start), repr((text, start))


def test_a_closed_comment_still_hides_the_statement_it_holds():
    """@brief Negative of the positive case: a closed comment around a FILE_NAME hides it, as before."""
    hidden = _step(_DESCRIPTION + "/* " + _NAME.strip() + " */\n")
    shown = _step(_DESCRIPTION + "/* note; 'x' */\n" + _NAME)
    with pytest.raises(StepLabelError):
        read_step_header(hidden)
    header = read_step_header(shown)
    assert header.comments == ("note; 'x'",) and header.file_name == "n.step"


# ── Q4-L8: both lock re-checked before each full slot ───────────────────


def _fake_venv(root: Path) -> tuple[Path, Path]:
    """@brief A fake virtual environment whose ``pytest-work`` holds full-1, full-2 and focused with evidence.

    @param root Folder to create it in (pytest's ``tmp_path``).
    @return (venv, pytest-work) paths.
    """
    venv = root / "venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = x\n")
    work = venv / ct.WORK_DIR_NAME
    for slot in ("full-1", "full-2", "focused"):
        evidence = work / slot / "test_failed0" / "kept.sqlite3"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("evidence")
    return venv, work


def test_a_both_started_while_folders_are_measured_keeps_its_slots(tmp_path, monkeypatch):
    """@brief Positive: the both lock appears after the clean began (while measuring): full slots kept."""
    venv, work = _fake_venv(tmp_path)
    both = ct.SlotLock(work / ct.BOTH_LOCK_NAME)
    real_size = ct.folder_size

    def size_then_start_both(folder):
        """Measure, and start the both while the first slot is measured."""
        if both._fd is None:
            both.acquire()
        return real_size(folder)

    monkeypatch.setattr(ct, "folder_size", size_then_start_both)
    try:
        assert not both.is_held()
        report = ct.clean(venv, delete=True, include_slots=True)
    finally:
        both.release()
    assert (work / "full-1" / "test_failed0" / "kept.sqlite3").is_file()
    assert (work / "full-2" / "test_failed0" / "kept.sqlite3").is_file()
    assert sorted(report.busy_slots) == ["pytest-work/full-1", "pytest-work/full-2"]
    # A slot that is not the both's is emptied as before.
    assert not (work / "focused").exists() and "pytest-work/focused" in report.removed


def test_a_both_started_between_the_check_and_the_slot_lock_keeps_its_slots(tmp_path, monkeypatch):
    """@brief Positive: the both lock appears right after full-1's own lock is taken: full-1 released and kept."""
    venv, work = _fake_venv(tmp_path)
    both = ct.SlotLock(work / ct.BOTH_LOCK_NAME)
    real_acquire = ct.SlotLock.acquire
    taken = []

    def acquire_then_start_both(self):
        """Take the lock; once full-1's is taken, a both starts."""
        real_acquire(self)
        if self.path.name == "full-1.lock" and both._fd is None:
            taken.append(self.path.name)
            real_acquire(both)

    monkeypatch.setattr(ct.SlotLock, "acquire", acquire_then_start_both)
    try:
        report = ct.clean(venv, delete=True, include_slots=True, measure=False)
        # full-1's lock was given back when the clean left the slot alone.
        assert not ct.SlotLock(work / "full-1").is_held()
    finally:
        both.release()
    assert taken == ["full-1.lock"]
    assert (work / "full-1" / "test_failed0" / "kept.sqlite3").is_file()
    assert (work / "full-2" / "test_failed0" / "kept.sqlite3").is_file()
    assert sorted(report.busy_slots) == ["pytest-work/full-1", "pytest-work/full-2"]


def test_a_both_that_ended_during_the_clean_leaves_the_idle_full_slots_to_go(tmp_path, monkeypatch):
    """@brief Negative: the both lock taken and given back meanwhile (an ended run): idle full slots emptied."""
    venv, work = _fake_venv(tmp_path)
    real_acquire = ct.SlotLock.acquire

    def acquire_after_an_ended_both(self):
        """Take the lock; a both took and gave back its lock just before."""
        if self.path.name != f"{ct.BOTH_LOCK_NAME}.lock":
            ended = ct.SlotLock(work / ct.BOTH_LOCK_NAME)
            real_acquire(ended)
            ended.release()
        real_acquire(self)

    monkeypatch.setattr(ct.SlotLock, "acquire", acquire_after_an_ended_both)
    report = ct.clean(venv, delete=True, include_slots=True, measure=False)
    assert (work / f"{ct.BOTH_LOCK_NAME}.lock").is_file()
    assert report.busy_slots == []
    assert not (work / "full-1").exists() and not (work / "full-2").exists()
    assert {"pytest-work/full-1", "pytest-work/full-2"} <= set(report.removed)
