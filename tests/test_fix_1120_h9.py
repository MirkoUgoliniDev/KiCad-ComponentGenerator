"""@brief Review of H8 (2026-11-20, fixer H9): kept-aside pin rows survive a refused footprint apply and its remedy.

Coordinator principle of this round: «pins already in the symbol never move
when pads are added»; a growth the fixed body refuses stores nothing.

Findings covered:

1. names an undo kept aside (`_dropped_pin_rows`) were lost when their very
   pads came back in a footprint «Applica» the fixed body refused: the
   editor showed the pins unnamed, and the remedy the refusal offers
   («Ripristina disposizione», then the symbol's «Applica») stored them
   unnamed, after which `_returning_pin_rows` skipped them for good. The
   editor now gets the kept keys (`_load_symbol_tab`) and a store that adds
   those pins takes the kept rows back (`_take_back_stored_pin_rows`); a
   pad given the same number with OTHER copper gets no name;
2. the install-block reason embedding a failed symbol write read «..» (the
   error's own period plus the template's).

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
import pytest

pytest.importorskip("PyQt6")

from test_fix_1120_h1 import _add_pads_below, automatic_symbol, fake_pinout_dialog  # noqa: E402,F401
from test_fix_1120_h3 import _stored_pinout  # noqa: E402
from test_footprint_pad_commands import fp  # noqa: E402,F401


def _named_then_undone(window, monkeypatch):
    """Pads 5 and 6 added and applied, named FIVE/SIX in «Pinout», then deleted and applied: their rows go aside."""
    _add_pads_below(window, 2)
    fake_pinout_dialog(window, monkeypatch, {"5": "FIVE", "6": "SIX"})
    window._show_pinout_dialog()
    assert {row["pin"]: row.get("name") for row in _stored_pinout(window)}.get("5") == "FIVE"
    assert window._delete_package_pads([4, 5])
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab()
    assert [row["pin"] for row in window.pinout] == ["1", "2", "3", "4"]
    assert sorted(window._dropped_pin_rows) == ["5", "6"]


def _back_with_a_refused_growth(window, pitch):
    """Pads 5 and 6 created again below pad 4 at `pitch` mm, plus 39 more in the same draft: one «Applica» the body refuses."""
    first = {"rows": 3, "columns": 1, "pitch_x": 1.27, "pitch_y": pitch, "scheme": "rows", "start": 5, "prefix": ""}
    assert window._create_pad_array(3, first)
    more = {"rows": 40, "columns": 1, "pitch_x": 1.27, "pitch_y": 1.27, "scheme": "rows", "start": 7, "prefix": ""}
    assert window._create_pad_array(5, more)
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab()
    assert window._drawing_refused(window.symbol_tab.rows()), "the fixed body refuses the growth"
    assert [row["pin"] for row in window.pinout] == ["1", "2", "3", "4"], "nothing refused is stored"


def _follow_the_remedy(window):
    """«Ripristina disposizione», then the symbol's «Applica»: the remedy the refusal names."""
    window.symbol_tab.reset_layout()
    assert window.symbol_tab.can_apply(), window.symbol_tab.status.text()
    window.symbol_tab.apply()
    assert not window.symbol_tab.has_pending_edits(), window.symbol_tab.status.text()


def _shown_names(window, pins=("5", "6")):
    """{pin: name} the symbol editor shows for `pins`."""
    return {row["pin"]: row.get("name") for row in window.symbol_tab.rows() if row["pin"] in pins}


def test_kept_names_come_back_through_the_refusals_remedy(automatic_symbol, monkeypatch):
    """The reviewer's probe h8d: the same pads 5 and 6 back in a refused apply keep FIVE/SIX in the editor and in the store."""
    window = automatic_symbol
    _named_then_undone(window, monkeypatch)
    _back_with_a_refused_growth(window, 1.27)
    assert _shown_names(window) == {"5": "FIVE", "6": "SIX"}, "the editor shows the kept names"
    assert sorted(window._dropped_pin_rows) == ["5", "6"], "still aside: nothing was stored"
    logged = []
    monkeypatch.setattr(window, "_append_log", lambda message, **_kw: logged.append(str(message)))
    _follow_the_remedy(window)
    stored = {row["pin"]: row.get("name") for row in _stored_pinout(window)}
    assert len(stored) == 45
    assert (stored["5"], stored["6"]) == ("FIVE", "SIX")
    assert not window._dropped_pin_rows, "the kept rows are spent once stored"
    assert any("5, 6" in line for line in logged), logged


def test_other_copper_under_the_same_numbers_gets_no_kept_name(automatic_symbol, monkeypatch):
    """Negative twin: pads numbered 5 and 6 at another pitch are other copper: no name shown, stored or taken back."""
    window = automatic_symbol
    _named_then_undone(window, monkeypatch)
    _back_with_a_refused_growth(window, 2.54)
    assert _shown_names(window) == {"5": "", "6": ""}, "no name resurrected onto other copper"
    _follow_the_remedy(window)
    stored = {row["pin"]: row.get("name") for row in _stored_pinout(window)}
    assert (stored["5"], stored["6"]) == ("", "")
    assert sorted(window._dropped_pin_rows) == ["5", "6"], "rows of other copper stay aside"


def test_a_kept_name_the_editor_never_got_is_not_spent(automatic_symbol, monkeypatch):
    """Review of H9 (2026-11-21, finding 1): the editor was loaded with a pending footprint draft
    where pad 5 moved, so it showed pin 5 unnamed. Negative: after the remedy pin 5's kept row
    stays aside (FIVE is not lost) and the log does not claim it was taken back. Positive twin in
    the same run: pad 6, on the same copper in the draft too, gets SIX and its row is spent."""
    window = automatic_symbol
    _named_then_undone(window, monkeypatch)
    _back_with_a_refused_growth(window, 1.27)
    # A pending footprint draft moves pad 5 (index 4): other copper in the draft only.
    assert window._move_package_pads([4], 0.1, 0.0)
    assert window.has_pending_footprint_edits()
    window._refresh_symbol_tab()
    assert _shown_names(window) == {"5": "", "6": "SIX"}, "the editor got only pad 6's kept name"
    logged = []
    monkeypatch.setattr(window, "_append_log", lambda message, **_kw: logged.append(str(message)))
    _follow_the_remedy(window)
    stored = {row["pin"]: row.get("name") for row in _stored_pinout(window)}
    assert (stored["5"], stored["6"]) == ("", "SIX")
    assert sorted(window._dropped_pin_rows) == ["5"], "FIVE stays aside: it was never shown nor stored"
    assert not any("5, 6" in line for line in logged), logged
    assert any(line.rstrip(".").endswith(": 6") for line in logged), logged


# ── Side note: one period between the embedded error and the remedy ──────────

@pytest.mark.parametrize("error", ["Il disco è pieno.", "Il disco è pieno"])
def test_the_install_reason_of_a_failed_symbol_write_reads_one_period(window, error):
    """With (positive) or without (negative) its own final period, the embedded error is followed by exactly one."""
    window._note_symbol_save(window.SYMBOL_SKIP_ERROR, error)
    reason = window._symbol_not_rewritten_reason()
    assert "Il disco è pieno. " in reason, reason
    assert ".." not in reason, reason
