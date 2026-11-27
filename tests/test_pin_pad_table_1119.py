"""@brief Pin/pad table fixes of the review of W5b (items 19 and 20, table findings 1, 3, 4, 5 and 6).

Each rule has a positive case and a negative twin that differ for a
structural reason:

- table 1: a type chosen in the pin/pad table names ONE pin: it lands on
  that pin (and its stack) only, while the pin grid's own combo, edited on a
  row of a multi-row selection, still gives it to the whole selection;
- table 3: every command a remedy of the table quotes is a command of the
  editors; a command that does not exist is not found by the same check;
- table 4: ONE pin = pad rule: a number several pins carry and a pin without
  a number are rows of their own (never merged, never dropped) and make the
  pair refused, as the window's gate refuses it; distinct numbers that match
  every pad are accepted;
- table 5: a step name never hides part of the step: a renumbering is named
  so only when the number is the only thing that changed (pads and pins);
- table 6: a rename the stack rule refuses comes back to the table as a
  reason and is said in its summary; an accepted edit says nothing.
"""
import re

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtGui import QAction  # noqa: E402
from PyQt6.QtWidgets import QAbstractButton  # noqa: E402

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from kicadgen.gui import pin_pad_table  # noqa: E402
from kicadgen.gui.edit_history import footprint_step_name, symbol_step_name  # noqa: E402
from kicadgen.gui.pin_pad_table import (COLUMN_NAME, STATUS_DUPLICATE_PIN, STATUS_OK,  # noqa: E402
                                        STATUS_UNNUMBERED_PIN, PinPadTableDialog, match_pins_to_pads,
                                        pin_pad_match, pin_pad_rows)
from kicadgen.gui.symbol_pin_table import COLUMN_TYPE  # noqa: E402
from test_pin_pad_table import _pad  # noqa: E402
from test_symbol_stack_invariant import _row, _select_rows, _stacked, _tab  # noqa: E402


def _close(tab):
    tab.close()
    tab.deleteLater()


# ── Table 1: a type from the table names ONE pin ──────────────────────────

def test_a_type_chosen_in_the_pin_pad_table_lands_on_that_pin_only(qapp):
    tab = _tab()
    try:
        _select_rows(tab, 3, 4)  # pins 4 and 5 selected in the editor's grid
        assert tab.set_pin_type("5", "bidirectional") == ""
        assert _row(tab, "5")["electrical_type"] == "bidirectional"
        assert _row(tab, "4")["electrical_type"] == "input", "the editor's selection is not the table's subject"
    finally:
        _close(tab)


def test_the_grid_combo_on_a_selected_row_still_gives_the_type_to_the_selection(qapp):
    tab = _tab()
    try:
        _select_rows(tab, 3, 4)
        combo = tab.table.cellWidget(4, COLUMN_TYPE)
        combo.setCurrentIndex(combo.findData("bidirectional"))
        assert _row(tab, "4")["electrical_type"] == _row(tab, "5")["electrical_type"] == "bidirectional"
    finally:
        _close(tab)


def test_a_type_from_the_table_still_reaches_the_pins_stacked_with_it(qapp):
    tab = _stacked()
    try:
        assert tab.set_pin_type("1", "power_out") == ""
        assert {_row(tab, number)["electrical_type"] for number in ("1", "2", "3")} == {"power_out"}
        assert _row(tab, "4")["electrical_type"] == "input"
    finally:
        _close(tab)


# ── Table 3: remedies name commands that exist ────────────────────────────

def _editor_command_labels(tab):
    """Every label and tooltip of the symbol editor's buttons and actions (Italian sources)."""
    labels = set()
    for button in tab.findChildren(QAbstractButton):
        labels.update((button.text(), button.toolTip()))
        action = getattr(button, "defaultAction", lambda: None)()
        if action is not None:
            labels.update((action.text(), action.toolTip()))
    for action in tab.findChildren(QAction):
        labels.update((action.text(), action.toolTip()))
    return {label.replace("&", "").strip() for label in labels if label}


def _quoted(text):
    return re.findall(r"«([^»]+)»", text)


def test_every_command_a_table_remedy_quotes_is_a_command_of_the_symbol_editor(qapp):
    tab = _tab()
    try:
        labels = _editor_command_labels(tab)
        quoted = set(_quoted(pin_pad_table.PAD_WITHOUT_PIN_REMEDY) + _quoted(pin_pad_table.AMBIGUOUS_PIN_REASON))
        assert quoted >= {"Applica", "Annulla", "Rimuovi i pin assenti dal footprint"}
        assert quoted <= labels, quoted - labels
        # The same check finds no command the editor does not have: the
        # remedy the review found («aggiungilo nel tab Simbolo», a pin added
        # in the symbol) has no button.
        assert "Aggiungi pin" not in labels
    finally:
        _close(tab)


# ── Table 4: one pin = pad rule ───────────────────────────────────────────

def test_a_repeated_and_an_empty_pin_number_are_rows_of_their_own_and_refused():
    pins = [{"pin": "1", "name": "A"}, {"pin": "1", "name": "B"}, {"pin": " ", "name": "C"}, {"pin": "2"}]
    pads = [_pad("1"), _pad("2")]
    rows = pin_pad_rows(pins, pads)
    by_status = {row.status: row for row in rows}
    duplicate = by_status[STATUS_DUPLICATE_PIN]
    assert duplicate.number == "1" and [duplicate.pin["name"]] + [p["name"] for p in duplicate.duplicates] == \
        ["A", "B"], "both pins of number 1 are on the row, none merged away"
    assert by_status[STATUS_UNNUMBERED_PIN].pin["name"] == "C", "the pin without a number is not dropped"
    match = pin_pad_match(pins, pads)
    assert not match.matches and match.duplicate_pins == ("1",) and match.unnumbered_pins == 1
    assert not duplicate.editable_pin


def test_distinct_numbers_matching_every_pad_are_accepted_by_the_same_rule():
    pins = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}]
    rows = pin_pad_rows(pins, [_pad("1"), _pad("2")])
    assert [row.status for row in rows] == [STATUS_OK, STATUS_OK]
    assert pin_pad_match(pins, [_pad("1"), _pad("2")]).matches


@pytest.mark.parametrize("pins, pads", [
    (["1", "2"], ["1", "2"]),
    (["1", "1"], ["1"]),
    (["1", ""], ["1"]),
    (["1"], ["1", "2"]),
    (["1", "2"], ["1"]),
    ([], []),
    (["A1", "1"], ["1", "A1"]),
    ([" 3 "], ["3"]),
])
def test_the_rule_refuses_exactly_what_the_window_gate_refuses(pins, pads):
    # The gate of `MainWindow._symbol_pad_mismatch`, written out: unique
    # stripped numbers, the same set as the electrical pads, at least one pad.
    numbers = [number.strip() for number in pins]
    ids = list(dict.fromkeys(pad for pad in pads if pad.strip()))
    gate_refuses = len(set(numbers)) != len(numbers) or set(numbers) != set(ids) or not ids
    assert match_pins_to_pads(pins, pads).matches is not gate_refuses


# ── Table 5: the step name never hides part of the step ───────────────────

PADS = [PinSpec("1", -3.0, -2.0, 1.2, .6), PinSpec("2", 3.0, -2.0, 1.2, .6)]


def _fp(pads):
    return {"drawings": [], "texts": {}, "pad_overrides": {}, "package_pins": list(pads),
            "package_body": (10.0, 6.0), "anchor": (0.0, 0.0), "package_exposed_pads": None}


def test_a_pad_renumbering_alone_is_named_a_renumbering():
    swapped = [PinSpec("2", -3.0, -2.0, 1.2, .6), PinSpec("1", 3.0, -2.0, 1.2, .6)]
    assert footprint_step_name(_fp(PADS), _fp(swapped)) == ("rinumera pad {pads}", {"pads": "1, 2"})


def test_a_pad_renumbered_and_resized_in_one_step_is_an_edit():
    changed = [PinSpec("2", -3.0, -2.0, 2.0, .6), PinSpec("1", 3.0, -2.0, 1.2, .6)]
    assert footprint_step_name(_fp(PADS), _fp(changed)) == ("modifica pad {pads}", {"pads": "1, 2"})


ROWS = [{"pin": "1", "name": "VCC", "electrical_type": "power_in"},
        {"pin": "2", "name": "GND", "electrical_type": "power_in"}]


def test_a_pin_number_change_is_named_an_edit_of_that_pin():
    # CONTRACT CHANGED 2026-11-19 (review R2, L7): no command of the symbol
    # editor records a step that changes pin numbers (`renumber_pins` renames
    # the whole history without a step), so «rinumera pin» is no longer a
    # name; a number change between two stored snapshots is «modifica pin».
    renumbered = [dict(ROWS[0], pin="5"), dict(ROWS[1])]
    assert symbol_step_name(ROWS, renumbered) == ("modifica pin {pins}", {"pins": "1"})


def test_a_pin_renumbered_and_renamed_in_one_step_is_an_edit():
    changed = [dict(ROWS[0], pin="5", name="VDD"), dict(ROWS[1])]
    assert symbol_step_name(ROWS, changed) == ("modifica pin {pins}", {"pins": "1"})


# ── Table 6: a refused rename is said in the table ────────────────────────

def _dialog(tab, pads):
    return PinPadTableDialog(
        lambda text: text, lambda: (tab.draft_rows(), pads, tab.stack_members),
        type_choices=tab.electrical_type_choices, set_name=tab.set_pin_name, set_type=tab.set_pin_type,
        edit_pin=tab.open_pin_dialog, edit_pad=lambda _number: None, pad_edit_refusal=lambda _number: "")


def test_a_rename_the_stack_rule_refuses_is_said_in_the_table(qapp):
    tab = _stacked()
    dialog = _dialog(tab, [_pad(str(number)) for number in range(1, 6)])
    try:
        assert tab.set_pin_name("4", "Z") == "", "a lone pin's rename is accepted"
        reason = tab.set_pin_name("2", "X")
        assert reason, "a stacked pin renamed alone breaks its stack"
        assert _row(tab, "2")["name"] == "G"
        index = [row.number for row in dialog.rows].index("2")
        dialog.table.item(index, COLUMN_NAME).setText("X")
        assert dialog.refusal == ("2", reason)
        assert dialog.summary.text().endswith(f"Pin 2 non modificato: {reason}")
        assert dialog.rows[index].pin["name"] == "G", "the table reads the draft back"
    finally:
        dialog.deleteLater()
        _close(tab)


def test_an_accepted_rename_says_nothing_and_drops_an_earlier_refusal(qapp):
    tab = _stacked()
    dialog = _dialog(tab, [_pad(str(number)) for number in range(1, 6)])
    try:
        dialog.refusal = ("2", "earlier")
        index = [row.number for row in dialog.rows].index("4")
        dialog.table.item(index, COLUMN_NAME).setText("Z")
        assert dialog.refusal is None and "non modificato" not in dialog.summary.text()
        assert _row(tab, "4")["name"] == "Z"
    finally:
        dialog.deleteLater()
        _close(tab)


def test_a_number_no_pin_has_is_a_reason_not_an_exception(qapp):
    tab = _tab()
    try:
        assert "9" in tab.set_pin_name("9", "X")
        assert "9" in tab.set_pin_type("9", "input")
        assert tab.set_pin_name("4", "A") == "", "an unchanged name is accepted"
    finally:
        _close(tab)
