"""@brief Review of the third round, 2026-11-21 (fixer J1), M3-M2 (P3-M1 on the log side): each exposed-pad change kind said truly.

The service (`footprint_pad_dialogs.exposed_pads_following`, fixer J2) now
emits «dropped» only when no land of a treatment remains, and three kinds of
their own; `MainWindow._log_exposed_pad_changes` says each with its own text:

1. ("merged", old, target) -- the lands joined another treatment: both
   numbers named, never «removed» nor «no part left»;
2. ("split", number, numbers) -- the lands carry several numbers, none of
   them `number`: the text names the carrier (the first number) and the
   lands left untreated (CONTRACT CHANGED, review of 2026-11-21, Q4-M1 and
   Q4-L1: «the largest group keeps it» was false on a tie, and the «number
   kept» wording was dead code -- the service says that case as "detached");
3. ("not_smd", number, None) -- the lands became non-SMD pads: said as such,
   never «no part left»;
4. «dropped», «renamed», «joined», «detached» keep their texts; a kind the
   window does not know gets a neutral line, never a false one.

The change tuples are built directly (J2's tests cover their emission). The
window method runs over a stand-in carrying `_append_log` and an identity
`i18n`; no AI, no network, no FreeCAD.
"""
import types

import pytest

pytest.importorskip("PyQt6")

from kicadgen.gui.main_window import MainWindow  # noqa: E402

#: Words of the «dropped» text that claim the lands are gone.
GONE = "nessuna delle sue parti"


def _said(*changes) -> list:
    """The log lines `_log_exposed_pad_changes` writes for `changes`, in Italian (the catalog's source)."""
    lines = []
    fake = types.SimpleNamespace(_append_log=lambda text, *a, **kw: lines.append(text),
                                 i18n=types.SimpleNamespace(text=lambda source: source))
    MainWindow._log_exposed_pad_changes(fake, list(changes))
    return lines


def test_merged_names_both_treatments_and_never_says_the_lands_are_gone():
    lines = _said(("merged", "9", "10"))
    assert len(lines) == 1
    line = lines[0]
    assert "pad esposto 9" in line and "numerate 10" in line and "pad esposto 10" in line
    assert GONE not in line and "rimosso" not in line


def test_dropped_still_says_no_part_is_left():
    """Negative of the new kinds: when no land remains the «no part left» wording is the true one."""
    lines = _said(("dropped", "9", None))
    assert len(lines) == 1 and GONE in lines[0] and "pad esposto 9" in lines[0]


# CONTRACT CHANGED (review of 2026-11-21, Q4-L1): the test of a «split» that kept the number was removed
# with its dead branch: the service never emits it (lands that kept the number make "detached" changes).


def test_split_names_the_number_that_carries_the_treatment():
    """CONTRACT CHANGED (review of 2026-11-21, Q4-M1): the carrier is named (the tuple's first number), never
    «the most numerous group», false on a tie; no group is said to be numbered 9."""
    lines = _said(("split", "9", ("11", "12")))
    assert len(lines) == 1
    line = lines[0]
    assert "passa alle parti numerate 11" in line and "le parti numerate 12 restano" in line and "(11, 12)" in line
    assert "più numeroso" not in line and "numerate 9" not in line and GONE not in line


def test_not_smd_says_why_the_treatment_went():
    lines = _said(("not_smd", "9", None))
    assert len(lines) == 1
    assert "non sono più pad SMD" in lines[0] and "pad esposto 9" in lines[0]
    assert GONE not in lines[0], "the lands exist, through-hole now"


def test_the_kinds_kept_as_they_were():
    """«renamed», «detached», «joined» keep their own texts, one line each, in order."""
    lines = _said(("renamed", "9", "10"), ("detached", "9", "11"), ("joined", "9", 4))
    assert len(lines) == 3
    assert "segue il pad, ora numerato 10" in lines[0]
    assert "ora numerato 11 non fa più parte del pad esposto 9" in lines[1]
    assert "non fa parte del pad esposto 9" in lines[2] and "Pad esposto…" in lines[2]


def test_an_unknown_kind_gets_a_neutral_line():
    """A kind added later is never said with the «removed» wording."""
    lines = _said(("collided", "9", "10"))
    assert len(lines) == 1
    assert "è cambiato" in lines[0] and "Pad esposto…" in lines[0]
    assert GONE not in lines[0] and "rimosso" not in lines[0]


def test_no_change_says_nothing():
    """Negative: an edit that touched no treatment writes no exposed-pad line."""
    assert _said() == []
