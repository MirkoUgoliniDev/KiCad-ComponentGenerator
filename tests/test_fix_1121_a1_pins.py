"""@brief Review of 2026-11-21 (fixer A1), GUI findings GB1-GB6: pad numbers, the «Pinout» table, the drawing evidence.

1. GB1 -- a pad the program numbers never takes a number the pinout or the
   applied footprint still uses (a deleted pad's pin);
2. GB2 -- the «Pinout» table stores the rows of applied pads and keeps aside
   (and offers again) the names typed for pads only the footprint draft has;
3. GB3 -- a land override applied on a pin header (no package) keeps the
   places a field growth gave the pins;
4. GB4 -- deleting a pad the draft renumbered names its pin (applied number)
   as absent;
5. GB5 -- the drawing reset of a project never reaches the next one;
6. GB6 -- the «Pinout» table stores nothing when the pinout or the pads
   changed while it was open.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
import pytest

pytest.importorskip("PyQt6")

from test_fix_1120_h1 import _editor_points, automatic_symbol, fake_pinout_dialog  # noqa: E402,F401
from test_fix_1120_h3 import _stored_pinout  # noqa: E402
from test_fix_1120_h5 import _header, _moved  # noqa: E402
from test_footprint_pad_commands import fp, numbers  # noqa: E402,F401


def _names(rows):
    """{pin: name} of pinout rows."""
    return {str(row["pin"]): row.get("name", "") for row in rows or ()}


def _record_messages(monkeypatch):
    """Record the texts of QMessageBox.warning and .information as (kind, text)."""
    from PyQt6.QtWidgets import QMessageBox
    seen = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: seen.append(("warning", args[2])))
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: seen.append(("information", args[2])))
    return seen


# ── GB1: numbers the symbol still uses are taken ────────────────────────────

def _gnd_on_4_then_deleted(window, monkeypatch):
    """Pin 4 named GND in «Pinout», then its pad deleted (pin 4 now absent from the footprint)."""
    fake_pinout_dialog(window, monkeypatch, {"4": "GND"})
    window._show_pinout_dialog()
    assert _names(_stored_pinout(window))["4"] == "GND"
    index = numbers(window).index("4")
    assert window._delete_package_pads([index])
    assert "4" not in numbers(window)


def test_a_pad_added_after_a_delete_never_takes_the_deleted_pins_number(automatic_symbol, monkeypatch):
    """The reviewer's probe: the new pad took 4 and, after «Applica», pin 4's name GND on other copper."""
    window = automatic_symbol
    _gnd_on_4_then_deleted(window, monkeypatch)
    index = window._add_package_pad_at(6.0, 6.0, edit=False)
    new = window.package_geometry.pins[index].number
    assert new == "5"
    assert window.apply_footprint_draft()
    names = _names(_stored_pinout(window))
    assert names["4"] == "GND", "pin 4 stays the absent pin, with its name"
    assert names.get(new, "") == "", "the new pad is a new pin, without a name"


def test_copies_and_arrays_skip_the_number_too(automatic_symbol, monkeypatch):
    """Ctrl+D, Ctrl+V and «Crea serie…» (its default and its check) share the rule."""
    window = automatic_symbol
    _gnd_on_4_then_deleted(window, monkeypatch)
    assert window._duplicate_package_pads([0])
    assert "4" not in numbers(window)
    assert "4" in window._numbers_taken_for_new_pads()
    spec = {"rows": 1, "columns": 2, "pitch_x": 2.54, "pitch_y": 2.54, "scheme": "rows", "start": 4, "prefix": ""}
    reason = window._pad_array_refusal(0, spec)
    assert "4" in reason and "Rimuovi i pin assenti" in reason


def test_a_number_freed_by_the_symbol_is_given_again(automatic_symbol, monkeypatch):
    """Negative: once pin 4 left the pinout and the applied pads, nothing uses 4 and the next pad takes it."""
    window = automatic_symbol
    _gnd_on_4_then_deleted(window, monkeypatch)
    assert window.apply_footprint_draft()
    window.pinout = [row for row in window.pinout if str(row.get("pin")) != "4"]
    assert window._save_project_config(force=True)
    assert "4" not in window._numbers_taken_for_new_pads()
    index = window._add_package_pad_at(6.0, 6.0, edit=False)
    assert window.package_geometry.pins[index].number == "4"


# ── GB2: names of draft-only pads kept aside, the others stored ─────────────

_ARRAY = {"rows": 3, "columns": 1, "pitch_x": 1.27, "pitch_y": 1.27, "scheme": "rows", "start": 5, "prefix": ""}


def test_naming_a_draft_pad_stores_the_other_names_and_keeps_its_own(automatic_symbol, monkeypatch):
    """The reviewer's probe: naming pad 5 (draft only) refused the whole table and lost VCC and GND."""
    window = automatic_symbol
    assert window._create_pad_array(3, _ARRAY)
    seen = _record_messages(monkeypatch)
    fake_pinout_dialog(window, monkeypatch, {"1": "VCC", "2": "GND", "5": "NEW"})
    window._show_pinout_dialog()
    stored = _names(_stored_pinout(window))
    assert stored["1"] == "VCC" and stored["2"] == "GND"
    assert "5" not in stored, "a pad only the draft has never enters the stored pinout"
    assert [kind for kind, _text in seen] == ["information"] and "5" in seen[0][1]
    offered = _names(window._pinout_rows_for_dialog())
    assert offered["5"] == "NEW", "the table offers what was typed again"
    # After the footprint's «Applica» the table's OK stores it.
    assert window.apply_footprint_draft()
    fake_pinout_dialog(window, monkeypatch, {})
    window._show_pinout_dialog()
    assert _names(_stored_pinout(window))["5"] == "NEW"
    assert window._draft_pin_rows_pending == {}


def test_naming_applied_pads_only_says_nothing_and_keeps_nothing(automatic_symbol, monkeypatch):
    """Negative: with draft pads in the table but none of them named, the table stores as before, no message."""
    window = automatic_symbol
    assert window._create_pad_array(3, _ARRAY)
    seen = _record_messages(monkeypatch)
    fake_pinout_dialog(window, monkeypatch, {"1": "VCC"})
    window._show_pinout_dialog()
    assert _names(_stored_pinout(window))["1"] == "VCC"
    assert seen == [] and window._draft_pin_rows_pending == {}


def test_a_kept_name_is_not_offered_to_another_pad_with_that_number(automatic_symbol, monkeypatch):
    """Negative: the draft discarded and a pad 5 made elsewhere is other copper: its row comes back empty."""
    window = automatic_symbol
    assert window._create_pad_array(3, _ARRAY)
    _record_messages(monkeypatch)
    fake_pinout_dialog(window, monkeypatch, {"5": "NEW"})
    window._show_pinout_dialog()
    assert "5" in window._draft_pin_rows_pending
    window.discard_footprint_draft()
    index = window._add_package_pad_at(-6.0, -6.0, edit=False)
    assert window.package_geometry.pins[index].number == "5"
    assert _names(window._pinout_rows_for_dialog()).get("5", "") == ""


# ── GB3: a pin header's land override keeps the places of a growth ──────────

@pytest.mark.parametrize("steps", [(4,), (5,), (4, 6)])
def test_a_header_land_override_keeps_the_pins_a_growth_placed(window, qapp, monkeypatch, steps):
    """The reviewer's probe: 2 x 3 grown by its fields, then a land override applied moved and stored pins elsewhere."""
    window = _header(window, qapp, monkeypatch, (10.16, 15.24))
    for cols in steps:
        window.field_cols.setValue(cols)
        qapp.processEvents()
        window._refresh_symbol_tab(force=True)
    shown = _editor_points(window)
    assert window._edit_footprint_draft({"pad_overrides": {"1": {"shape": "rect", "size": 2.0}}})
    assert window.apply_footprint_draft()
    assert _moved(shown, _editor_points(window)) == {}
    assert window._pinout_drawn_pads is not None
    assert list(window._pinout_drawn_pads[0]) == list(window._symbol_pad_keys()), \
        "the stored rows are recorded as drawn for the header's own pads"


def test_an_automatic_header_body_is_not_pinned_by_the_override(window, qapp, monkeypatch):
    """Negative: without a stored body size the rows stay automatic: the apply stores no place."""
    window = _header(window, qapp, monkeypatch, None)
    window.field_cols.setValue(4)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)
    assert window._edit_footprint_draft({"pad_overrides": {"1": {"shape": "rect", "size": 2.0}}})
    assert window.apply_footprint_draft()
    assert not any(row.get("symbol_position") or row.get("symbol_body") for row in _stored_pinout(window))


# ── GB4: the delete message of a renumbered pad ─────────────────────────────

def test_deleting_a_renumbered_pad_names_its_pin_by_the_applied_number(automatic_symbol):
    """The reviewer's probe: pad 4 renumbered 7 then deleted made pin 4 absent; the status bar said nothing."""
    window = automatic_symbol
    index = numbers(window).index("4")
    assert window._set_package_pads_fields([index], {"number": "7"})
    assert window._fp_pad_renames() == {"4": "7"}
    assert window._delete_package_pads([index])
    message = window.statusBar().currentMessage()
    assert "assenti" in message and "4" in message.split("pin", 1)[1]


def test_deleting_a_pad_beside_a_renumbered_one_names_only_its_own_pin(automatic_symbol):
    """Negative: pad 4 renumbered 7 stays; deleting pad 3 names pin 3, never pin 4 (its pad is still there)."""
    window = automatic_symbol
    four = numbers(window).index("4")
    assert window._set_package_pads_fields([four], {"number": "7"})
    assert window._delete_package_pads([numbers(window).index("3")])
    message = window.statusBar().currentMessage()
    named = message.split("pin", 1)[1].split("come", 1)[0]
    assert "3" in named and "4" not in named and "7" not in named


# ── GB5: the drawing reset of a project stays with it ───────────────────────

def test_a_project_switch_forgets_the_drawing_reset(automatic_symbol):
    """An analysis («copper») or an undo («all») of the closed project must not judge the next one's drawing."""
    window = automatic_symbol
    window._symbol_drawing_reset = "all"
    window._draft_pin_rows_pending = {"9": ([("x",)], {"pin": "9", "name": "X"})}
    window._reset_project_runtime_state()
    assert window._symbol_drawing_reset is None
    assert window._draft_pin_rows_pending == {}


def test_only_a_load_that_draws_consumes_the_reset(automatic_symbol, monkeypatch):
    """Negative: a load with unreadable pads draws nothing and keeps the reset; the next load that draws spends it."""
    window = automatic_symbol
    window._symbol_drawing_reset = "copper"

    def unreadable():
        raise ValueError("pads unreadable")
    with monkeypatch.context() as patch:
        patch.setattr(window, "_symbol_pad_ids", unreadable)
        window._refresh_symbol_tab(force=True)
    assert window._symbol_drawing_reset == "copper"
    window._refresh_symbol_tab(force=True)
    assert window._symbol_drawing_reset is None


# ── GB6: the table refuses rows numbered for a pinout that changed ──────────

def _table_that_changes_the_pinout_meanwhile(window, monkeypatch, names, change):
    """`fake_pinout_dialog` whose modal, while open, lets `change(window)` run (a worker signal delivered)."""
    from PyQt6.QtWidgets import QDialog
    fake_pinout_dialog(window, monkeypatch, names)

    def modal(_dialog):
        """The modal loop: the change arrives, then the user presses OK."""
        change(window)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(type(window), "_run_modal", staticmethod(modal))


def test_rows_typed_while_the_pinout_changed_are_not_stored(automatic_symbol, monkeypatch):
    """A STEP run that ends during the modal reconciles the pinout: the table's rows are refused, the change stays."""
    window = automatic_symbol
    seen = _record_messages(monkeypatch)

    def reconcile(target):
        """A pinout rewritten by someone else: pin 2 named by the analysis."""
        target.pinout = [dict(row, name="ANALYSIS") if str(row["pin"]) == "2" else dict(row)
                         for row in target.pinout]
    _table_that_changes_the_pinout_meanwhile(window, monkeypatch, {"1": "VCC"}, reconcile)
    window._show_pinout_dialog()
    assert _names(window.pinout)["2"] == "ANALYSIS" and _names(window.pinout)["1"] == ""
    assert [kind for kind, _text in seen] == ["warning"] and "cambiati" in seen[0][1]


def test_rows_typed_on_an_unchanged_pinout_are_stored(automatic_symbol, monkeypatch):
    """Negative: nothing happens meanwhile: the table stores, no warning."""
    window = automatic_symbol
    seen = _record_messages(monkeypatch)
    _table_that_changes_the_pinout_meanwhile(window, monkeypatch, {"1": "VCC"}, lambda _target: None)
    window._show_pinout_dialog()
    assert _names(_stored_pinout(window))["1"] == "VCC"
    assert seen == []
