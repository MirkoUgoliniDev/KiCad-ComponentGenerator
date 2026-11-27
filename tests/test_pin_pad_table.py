"""@brief The one pin/pad table (item 19, `kicadgen/gui/pin_pad_table.py`).

The invariant is «symbol pins = footprint pads». The table pairs them by
NUMBER (text, never by name), flags a pin without a pad and a pad without a
pin, and leaves out the pads that are no pin (mechanical, or added for an
exposed-pad treatment). Its edits are handed to the owners' commands; the
dialog never writes a value itself, and reads both lists again after each
edit.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.footprint import Pad  # noqa: E402
from kicadgen.gui.pin_pad_table import (STATUS_OK, STATUS_PAD_WITHOUT_PIN, STATUS_PIN_WITHOUT_PAD,  # noqa: E402
                                        COLUMN_NAME, COLUMN_STATUS, COLUMN_TYPE, PinPadTableDialog,
                                        electrical_pads, mismatch_counts, pin_pad_rows)


def _pad(number, x=0.0, y=0.0, **fields):
    return Pad(number=number, pad_type=fields.pop("pad_type", "smd"), shape=fields.pop("shape", "rect"),
               at=(x, y), size=fields.pop("size", (1.2, 0.6)), layers=["F.Cu", "F.Paste", "F.Mask"], **fields)


ROWS = [{"pin": "1", "name": "VCC", "electrical_type": "power_in"},
        {"pin": "2", "name": "GND", "electrical_type": "power_in"},
        {"pin": "10", "name": "IO", "electrical_type": "bidirectional"}]


def test_pins_and_pads_are_paired_by_number_in_natural_order():
    rows = pin_pad_rows(ROWS, [_pad("10", 1.0), _pad("2"), _pad("1")])
    assert [row.number for row in rows] == ["1", "2", "10"], "«2» before «10»"
    assert all(row.status == STATUS_OK for row in rows)
    assert rows[2].pin["name"] == "IO" and rows[2].pads[0].at == (1.0, 0.0)
    assert mismatch_counts(rows) == (0, 0)


def test_a_pin_without_a_pad_and_a_pad_without_a_pin_are_flagged():
    rows = pin_pad_rows(ROWS, [_pad("1"), _pad("2"), _pad("3")])
    status = {row.number: row.status for row in rows}
    assert status == {"1": STATUS_OK, "2": STATUS_OK, "3": STATUS_PAD_WITHOUT_PIN, "10": STATUS_PIN_WITHOUT_PAD}
    assert mismatch_counts(rows) == (1, 1)


def test_numbers_are_compared_as_text_never_by_name():
    # A pad «A1» is not the pin «1», even with a name that reads «A1».
    rows = pin_pad_rows([{"pin": "1", "name": "A1"}], [_pad("A1")])
    assert {row.number: row.status for row in rows} == {"1": STATUS_PIN_WITHOUT_PAD, "A1": STATUS_PAD_WITHOUT_PIN}


def test_mechanical_and_exposed_pad_helper_pads_are_no_pins():
    window = _pad("5", exposed_pad_role=("paste_window", "5"))
    mechanical = _pad("", pad_type="np_thru_hole", shape="circle", size=(1.0, 1.0), drill=1.0)
    land = _pad("5")
    assert electrical_pads([window, mechanical, land]) == [land]
    rows = pin_pad_rows([{"pin": "5"}], [window, mechanical, land])
    assert len(rows) == 1 and rows[0].status == STATUS_OK and len(rows[0].pads) == 1


def test_two_pads_of_one_number_are_one_pin():
    rows = pin_pad_rows([{"pin": "1"}], [_pad("1", -1.0), _pad("1", 1.0)])
    assert len(rows) == 1 and len(rows[0].pads) == 2 and rows[0].status == STATUS_OK


def test_the_stack_column_lists_the_stacked_pins_only_for_a_real_stack():
    stacks = {"1": ["1", "2"], "2": ["1", "2"]}
    rows = pin_pad_rows(ROWS, [], stacks=lambda number: stacks.get(number, []))
    assert rows[0].stack == ("1", "2") and rows[2].stack == ()


# ── The dialog hands its edits to the owners ──────────────────────────────

class _Owner:
    """The symbol editor and the footprint preview, as callables recording what the table asks."""

    def __init__(self):
        self.rows = [dict(row) for row in ROWS]
        self.pads = [_pad("1"), _pad("2"), _pad("3")]
        self.calls = []

    def lists(self):
        return [dict(row) for row in self.rows], list(self.pads), None

    def set_name(self, number, name):
        self.calls.append(("name", number, name))
        next(row for row in self.rows if row["pin"] == number)["name"] = name
        # CONTRACT CHANGED 2026-11-19 (review of W5b, table 6): '' = accepted, else the reason.
        return ""

    def set_type(self, number, kind):
        self.calls.append(("type", number, kind))
        next(row for row in self.rows if row["pin"] == number)["electrical_type"] = kind
        return ""

    def edit_pin(self, number):
        self.calls.append(("pin_dialog", number))

    def edit_pad(self, number):
        self.calls.append(("pad_dialog", number))

    def refusal(self, number):
        return "" if number != "2" else "castellated: by the sides"


@pytest.fixture
def table(qapp):
    owner = _Owner()
    dialog = PinPadTableDialog(
        lambda text: text, owner.lists,
        type_choices=lambda: [("Passivo", "passive"), ("Alimentazione", "power_in"),
                              ("Bidirezionale", "bidirectional")],
        set_name=owner.set_name, set_type=owner.set_type, edit_pin=owner.edit_pin,
        edit_pad=owner.edit_pad, pad_edit_refusal=owner.refusal)
    yield dialog, owner
    dialog.deleteLater()
    qapp.processEvents()


def test_flagged_rows_say_it_in_words_and_the_summary_counts_them(table):
    dialog, _owner = table
    statuses = [dialog.table.item(i, COLUMN_STATUS).text() for i in range(dialog.table.rowCount())]
    assert statuses == ["Pin e pad", "Pin e pad", "Pad senza pin", "Pin senza pad"]
    assert dialog.summary.text().startswith("1 pin senza pad e 1 pad senza pin")


def test_a_typed_name_goes_through_the_symbol_rename_and_the_table_reads_it_back(table):
    dialog, owner = table
    dialog.table.item(0, COLUMN_NAME).setText("VDD")
    assert owner.calls == [("name", "1", "VDD")]
    assert dialog.rows[0].pin["name"] == "VDD", "read again from the owner"


def test_a_pad_without_pin_has_no_editable_name_nor_type(table):
    dialog, owner = table
    from PyQt6.QtCore import Qt
    index = [row.number for row in dialog.rows].index("3")
    editable = Qt.ItemFlag.ItemIsEditable
    assert dialog.table.item(0, COLUMN_NAME).flags() & editable, "a pin row's name is editable"
    assert not dialog.table.item(index, COLUMN_NAME).flags() & editable
    assert dialog.table.cellWidget(index, COLUMN_TYPE) is None
    dialog.table.item(index, COLUMN_NAME).setText("X")
    assert owner.calls == [], "a pad alone has no pin to rename"


def test_a_type_chosen_goes_through_the_symbol_type_command(table):
    dialog, owner = table
    combo = dialog.table.cellWidget(0, COLUMN_TYPE)
    combo.setCurrentIndex(combo.findData("passive"))
    combo.activated.emit(combo.currentIndex())
    assert owner.calls == [("type", "1", "passive")]
    assert dialog.rows[0].pin["electrical_type"] == "passive"


def test_the_pad_and_pin_buttons_open_the_owners_editors_or_say_why_not(table):
    dialog, owner = table
    dialog.select_number("1")
    assert dialog.edit_pin_button.isEnabled() and dialog.edit_pad_button.isEnabled()
    dialog.edit_pad_button.click()
    dialog.edit_pin_button.click()
    assert owner.calls == [("pad_dialog", "1"), ("pin_dialog", "1")]
    dialog.select_number("2")
    assert not dialog.edit_pad_button.isEnabled()
    assert dialog.edit_pad_button.toolTip() == "castellated: by the sides", "the owner's reason"
    dialog.select_number("10")
    assert not dialog.edit_pad_button.isEnabled() and "Nessun pad" in dialog.edit_pad_button.toolTip()
    dialog.select_number("3")
    assert not dialog.edit_pin_button.isEnabled() and "Nessun pin" in dialog.edit_pin_button.toolTip()
