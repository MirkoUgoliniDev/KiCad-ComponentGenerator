"""@brief Review of the third round, 2026-11-21 (fixer J1), M3-L3 and M3-L4: the paste's index map and the pinout table's kept names.

1. M3-L3 -- a paste that adds pads hands the draft edit the same index map
   its pads were validated with (`append_index_map`), as every other single
   pad edit does; a paste of drawings only carries no pad change at all;
2. M3-L4 -- names an interrupted pinout table kept aside survive a later
   table closed with «Annulla» or Escape (they were forgotten when the table
   OPENED); a confirmed table spends them.

Each rule has a positive and a negative case that differ structurally. No
AI, no network, no FreeCAD.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QDialog  # noqa: E402

from kicadgen.gui.footprint_pad_dialogs import append_index_map  # noqa: E402
from test_fix_1120_h1 import automatic_symbol, fake_pinout_dialog  # noqa: E402,F401
from test_fix_1120_h3 import _stored_pinout  # noqa: E402
from test_fix_1121_a1_pins import _names, _record_messages, _table_that_changes_the_pinout_meanwhile  # noqa: E402
from test_footprint_pad_commands import fp  # noqa: E402,F401
from test_footprint_pad_drag import _with_line  # noqa: E402


# ── M3-L3: the paste's index map ────────────────────────────────────────────

def _captured_edits(window, monkeypatch) -> list:
    """Record the `changes` of every draft edit, then let it run."""
    seen = []
    original = window._edit_footprint_draft

    def capture(changes, *args, **kwargs):
        """The draft edit, its changes kept."""
        seen.append(dict(changes))
        return original(changes, *args, **kwargs)
    monkeypatch.setattr(window, "_edit_footprint_draft", capture)
    return seen


def test_a_pad_paste_passes_the_append_map(fp, monkeypatch):
    window = fp
    count = len(window.package_geometry.pins)
    window._fp_clipboard.copy([window._pad_clips([0])[0]])
    seen = _captured_edits(window, monkeypatch)
    assert window._paste_footprint_drawings()
    assert len(window.package_geometry.pins) == count + 1
    assert seen and seen[-1]["package_pin_map"] == append_index_map(count)


def test_a_drawing_paste_carries_no_pad_change(fp, monkeypatch):
    """Negative: drawings only, no pads: neither the pads nor a pad map reach the edit."""
    window = fp
    _with_line(window)
    window._fp_clipboard.copy([window.footprint_drawings[0]])
    seen = _captured_edits(window, monkeypatch)
    assert window._paste_footprint_drawings()
    assert all("package_pins" not in changes and "package_pin_map" not in changes for changes in seen)


# ── M3-L4: kept names survive a cancelled table ────────────────────────────

def _reconcile(target):
    """A pinout rewritten by someone else while the table is open: pin 2 named by the analysis."""
    target.pinout = [dict(row, name="ANALYSIS") if str(row["pin"]) == "2" else dict(row) for row in target.pinout]


def _interrupted_with_vcc(window, monkeypatch):
    """A table typing VCC on pin 1 while the pinout changes: VCC kept aside, nothing stored."""
    _table_that_changes_the_pinout_meanwhile(window, monkeypatch, {"1": "VCC"}, _reconcile)
    window._show_pinout_dialog()
    assert "1" in window._pinout_rows_interrupted
    assert _names(window.pinout)["1"] == ""


def test_a_cancelled_table_keeps_the_names_offered(automatic_symbol, monkeypatch):
    window = automatic_symbol
    _record_messages(monkeypatch)
    _interrupted_with_vcc(window, monkeypatch)
    offered = []
    fake_pinout_dialog(window, monkeypatch, {})
    import kicadgen.gui.main_window as main_window
    table = main_window.PinoutDialog

    def recording(rows, *args, **kwargs):
        """The stand-in table, the rows it was opened with recorded."""
        offered.append({str(row["pin"]): row.get("name", "") for row in rows})
        return table(rows, *args, **kwargs)
    monkeypatch.setattr(main_window, "PinoutDialog", recording)
    monkeypatch.setattr(type(window), "_run_modal", staticmethod(lambda _dialog: QDialog.DialogCode.Rejected))
    window._show_pinout_dialog()
    assert offered[-1]["1"] == "VCC", "the cancelled table showed the kept name"
    assert "1" in window._pinout_rows_interrupted, "Cancel keeps it for the next opening"
    # The next opening, confirmed, stores it and spends the store.
    monkeypatch.setattr(type(window), "_run_modal", staticmethod(lambda _dialog: QDialog.DialogCode.Accepted))
    window._show_pinout_dialog()
    assert offered[-1]["1"] == "VCC"
    assert _names(_stored_pinout(window))["1"] == "VCC"
    assert window._pinout_rows_interrupted == {}


def test_a_confirmed_table_spends_the_kept_names(automatic_symbol, monkeypatch):
    """Negative: an OK on the table that showed them forgets them, even when the user cleared the name."""
    window = automatic_symbol
    _record_messages(monkeypatch)
    _interrupted_with_vcc(window, monkeypatch)
    fake_pinout_dialog(window, monkeypatch, {"1": ""})
    window._show_pinout_dialog()
    assert window._pinout_rows_interrupted == {}
    assert _names(window._pinout_rows_for_dialog()).get("1", "") == ""
