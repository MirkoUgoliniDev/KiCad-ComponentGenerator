"""@brief Re-review of 2026-11-21 (fixer H1), R1-F5, R1-F6, R1-F9: what the «Pinout» table keeps of what the user typed.

1. R1-F5 -- a row typed for a pad only the footprint draft has is kept aside
   when it carries ANY value of the user (not only a name); the footprint's
   «Applica» folds the kept rows of the pads it applies unchanged into the
   pinout in its own project write, with a log line; the message says how
   long they wait;
2. R1-F6 -- a kept name the user clears in the table once its pad is applied
   is forgotten on the table's OK, never offered again;
3. R1-F9 -- names typed in a table whose pinout or pads changed while it was
   open are kept aside and offered again by the next opening for the pads
   that stayed the same; the pads that changed are named.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from test_fix_1120_h1 import automatic_symbol, fake_pinout_dialog  # noqa: E402,F401
from test_fix_1120_h3 import _stored_pinout  # noqa: E402
from test_fix_1121_a1_pins import _ARRAY, _names, _record_messages, _table_that_changes_the_pinout_meanwhile  # noqa: E402
from test_footprint_pad_commands import fp  # noqa: E402,F401


# ── R1-F5: any user value keeps the row; «Applica» folds it in ─────────────

def test_a_row_with_only_a_pin_type_is_kept_aside(automatic_symbol):
    window = automatic_symbol
    assert window._create_pad_array(3, _ARRAY)
    shown = window._pinout_rows_shown()[1]
    assert window._keep_draft_pin_rows([{"pin": "5", "name": "", "type": "power_in"}], shown) == ["5"]
    assert window._draft_pin_rows_pending["5"][1]["type"] == "power_in"
    # Negative: a row with nothing of the user's forgets what was kept.
    assert window._keep_draft_pin_rows([{"pin": "5", "name": "  "}], shown) == []
    assert "5" not in window._draft_pin_rows_pending


def test_the_footprint_apply_stores_the_names_kept_for_its_pads(automatic_symbol, monkeypatch):
    window = automatic_symbol
    assert window._create_pad_array(3, _ARRAY)
    seen = _record_messages(monkeypatch)
    fake_pinout_dialog(window, monkeypatch, {"5": "NEW"})
    window._show_pinout_dialog()
    assert "5" in window._draft_pin_rows_pending
    assert seen[-1][0] == "information" and "aperto su questo progetto" in seen[-1][1], "how long they wait"
    logged = []
    monkeypatch.setattr(window, "_append_log", lambda text, *args, **kwargs: logged.append(text))
    assert window.apply_footprint_draft()
    assert _names(_stored_pinout(window))["5"] == "NEW", "stored with the footprint's own project write"
    assert window._draft_pin_rows_pending == {}
    assert any("5" in line and "Applica" in line for line in logged)


def test_a_kept_name_is_not_folded_onto_other_copper(automatic_symbol, monkeypatch):
    """Negative: the draft discarded, a pad 5 made elsewhere and applied: other copper, no name."""
    window = automatic_symbol
    assert window._create_pad_array(3, _ARRAY)
    _record_messages(monkeypatch)
    fake_pinout_dialog(window, monkeypatch, {"5": "NEW"})
    window._show_pinout_dialog()
    window.discard_footprint_draft()
    index = window._add_package_pad_at(-6.0, -6.0, edit=False)
    assert window.package_geometry.pins[index].number == "5"
    assert window.apply_footprint_draft()
    assert _names(_stored_pinout(window)).get("5", "") == ""
    assert "5" in window._draft_pin_rows_pending, "kept for its own copper, should it come back"


# ── R1-F6: a kept name cleared after the pad is applied ─────────────────────

def _kept_name_on_applied_pad_1(window):
    """A name kept aside for number 1 with the identities of the APPLIED pad 1 (the store as GB2 leaves it)."""
    shown = window._pinout_rows_shown()[1]
    window._draft_pin_rows_pending = {"1": (window._identities_of(shown, "1"), {"pin": "1", "name": "KEPT"})}
    assert _names(window._pinout_rows_for_dialog())["1"] == "KEPT", "the table offers it"


def test_a_kept_name_the_user_clears_is_forgotten(automatic_symbol, monkeypatch):
    window = automatic_symbol
    _kept_name_on_applied_pad_1(window)
    fake_pinout_dialog(window, monkeypatch, {"1": ""})
    window._show_pinout_dialog()
    assert "1" not in window._draft_pin_rows_pending
    assert _names(window._pinout_rows_for_dialog()).get("1", "") == ""


def test_a_kept_name_survives_a_cancelled_table(automatic_symbol, monkeypatch):
    """Negative: only an OK spends it; a table closed with «Annulla» leaves it offered."""
    from PyQt6.QtWidgets import QDialog
    window = automatic_symbol
    _kept_name_on_applied_pad_1(window)
    fake_pinout_dialog(window, monkeypatch, {"1": ""})
    monkeypatch.setattr(type(window), "_run_modal", staticmethod(lambda _dialog: QDialog.DialogCode.Rejected))
    window._show_pinout_dialog()
    assert "1" in window._draft_pin_rows_pending


# ── R1-F9: names typed in an interrupted table come back ───────────────────

def _reconcile(target):
    """A pinout rewritten by someone else while the table is open: pin 2 named by the analysis."""
    target.pinout = [dict(row, name="ANALYSIS") if str(row["pin"]) == "2" else dict(row) for row in target.pinout]


def test_names_typed_in_an_interrupted_table_are_offered_again(automatic_symbol, monkeypatch):
    window = automatic_symbol
    seen = _record_messages(monkeypatch)
    _table_that_changes_the_pinout_meanwhile(window, monkeypatch, {"1": "VCC"}, _reconcile)
    window._show_pinout_dialog()
    assert _names(window.pinout)["1"] == "", "nothing stored from the interrupted table"
    assert seen[-1][0] == "warning" and "ripropone" in seen[-1][1] and "non vengono riproposti" not in seen[-1][1]
    # The next opening shows VCC again; its OK stores it beside the analysis's name.
    fake_pinout_dialog(window, monkeypatch, {})
    window._show_pinout_dialog()
    stored = _names(_stored_pinout(window))
    assert stored["1"] == "VCC" and stored["2"] == "ANALYSIS"
    assert window._pinout_rows_interrupted == {}


def test_names_of_pads_that_changed_are_named_and_not_offered(automatic_symbol, monkeypatch):
    """Negative: pad 1 moved while the table was open: its name is not offered to the moved copper, and the message says so."""
    window = automatic_symbol
    seen = _record_messages(monkeypatch)

    def move_pad_1(target):
        """An edit delivered during the modal: pad 1 moved by 1 mm."""
        pins = [replace(pin, x_mm=pin.x_mm + 1.0) if str(pin.number) == "1" else pin
                for pin in target.package_geometry.pins]
        target._rebind_package_pins(pins)
    _table_that_changes_the_pinout_meanwhile(window, monkeypatch, {"1": "VCC", "3": "OUT"}, move_pad_1)
    window._show_pinout_dialog()
    assert "pad 1 non vengono riproposti" in seen[-1][1]
    offered = _names(window._with_interrupted_pin_rows(window._pinout_rows_for_dialog(),
                                                       window._pinout_rows_shown()[1]))
    assert offered.get("1", "") == "" and offered["3"] == "OUT", "only the unchanged pad gets its name back"
