"""@brief Fixes of review R2 of 2026-11-19 (delta M9+M10a+M10b), module side, and the parameter history's source.

Each rule has a positive case and a negative twin that differ for a
structural reason:

- M1: the STEP viewer answers a terminal the user HID in `hidden`, never in
  `found` (nothing is outlined); a shown terminal of the same scene is
  `found` and outlined; a pin with one shown and one hidden terminal is
  `found` (something of it is outlined);
- L2: a pad renumbering (`SymbolTab.renumber_pins`) moves the selection to
  the new numbers WITHOUT telling a selection change and without taking the
  cross-probe; the user's own next selection after a takeover is still told;
- L5: a pin row with `pin: None` is a pin without a number for the table as
  for the comparison (never a pin numbered «None»); a numbered row is paired;
  `electrical_pad_numbers` leaves out an NPTH and keeps a plated pad;
- L6: `canvas_probe` owns the cross-probe role and colour; `footprint_view`
  re-exports the very same objects; `bounds_without_measures` leaves out a
  probe item and frames the same item untagged;
- L7: a permutation of pin numbers over the rows is «modifica pin», a change
  of NAME alone is «rinomina pin»;
- table 9 (user decision): every parameter change carries its source, the
  user by default, the analysis inside `attributed(SOURCE_ANALYSIS)`; the
  history dialog shows it in a «Fonte» column.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QRectF  # noqa: E402
from PyQt6.QtWidgets import QGraphicsRectItem, QGraphicsScene  # noqa: E402

from kicadgen.core.footprint import Pad  # noqa: E402
from kicadgen.gui import canvas_probe, footprint_view  # noqa: E402
from kicadgen.gui.canvas_measure import bounds_without_measures  # noqa: E402
from kicadgen.gui.edit_history import (SOURCE_ANALYSIS, SOURCE_USER, ParameterChange,  # noqa: E402
                                       ParameterHistory, ParameterHistoryDialog, symbol_step_name)
from kicadgen.gui.pin_pad_table import (STATUS_OK, STATUS_UNNUMBERED_PIN, electrical_pad_numbers,  # noqa: E402
                                        match_pins_to_pads, pin_number_text, pin_pad_match, pin_pad_rows)
from kicadgen.gui.symbol_tab import SymbolTab  # noqa: E402
from test_cross_probe import _part, _write  # noqa: E402


# ── M1: a hidden terminal is answered «hidden», never «found» ─────────────

@pytest.fixture
def viewer(qapp):
    """A shown STEP viewer (as tests/test_cross_probe.py)."""
    pytest.importorskip("pyvistaqt")
    from kicadgen.gui.preview_3d_vtk import Preview3DVtk
    view = Preview3DVtk()
    view.resize(400, 300)
    view.show()
    qapp.processEvents()
    yield view
    view.close()
    qapp.processEvents()


def test_a_hidden_terminal_is_hidden_not_found_and_a_shown_one_is_found(viewer, tmp_path):
    viewer.render_mesh(_write(tmp_path / "part.preview.json", [
        _part("Body", (0, 4, 0, 4, 0, 2)),
        _part("Pin1", (0, 1, 0, 1, -3, 0), pin="1"),
        _part("Pin2", (3, 4, 3, 4, -3, 0), pin="2")]))
    assert viewer.set_part_visible("Pin1", False)
    answer = viewer.set_probe_pins(["1", "2", "9"])
    assert answer == {"found": ["2"], "hidden": ["1"], "missing": ["9"], "declared": True}
    assert len(viewer._probe_outlines) == 1, "only the shown terminal is outlined"
    x0, _x1, _y0, _y1, _z0, _z1 = viewer._probe_outlines[0].GetBounds()
    assert x0 > 2, "the outline is terminal 2's"
    # Shown again: the same number is found and outlined.
    assert viewer.set_part_visible("Pin1", True)
    assert viewer.probe_answer(["1"]) == {"found": ["1"], "hidden": [], "missing": [], "declared": True}
    assert len(viewer._probe_outlines) == 2


def test_a_pin_with_one_shown_terminal_of_two_is_found(viewer, tmp_path):
    viewer.render_mesh(_write(tmp_path / "part.preview.json", [
        _part("Body", (0, 4, 0, 4, 0, 2)),
        _part("PinA", (0, 1, 0, 1, -3, 0), pin="1"),
        _part("PinB", (3, 4, 3, 4, -3, 0), pin="1")]))
    assert viewer.set_part_visible("PinA", False)
    answer = viewer.set_probe_pins(["1"])
    assert answer["found"] == ["1"] and answer["hidden"] == []
    assert len(viewer._probe_outlines) == 1


# ── L2: a renumbering is no announced selection change ────────────────────

def _tab(numbers=("1", "2", "3")):
    """A symbol tab with one pin per number."""
    tab = SymbolTab()
    tab.resize(1000, 700)
    tab.set_data("X", [{"pin": number, "name": f"N{number}"} for number in numbers])
    return tab


def _close(tab):
    tab.close()
    tab.deleteLater()


def test_a_renumbering_moves_the_selection_without_telling_it(qapp):
    tab = _tab()
    try:
        told = []
        tab.pins_selection_changed.connect(told.append)
        tab._select_pins({"2"}, "2")
        told.clear()
        assert tab.renumber_pins({"2": "5"})
        assert tab.selected_pin_numbers() == ["5"], "the same pin stays selected under its new number"
        assert told == [], "a program action announces nothing"
    finally:
        _close(tab)


def test_a_renumbering_after_a_takeover_leaves_the_probe_and_the_users_next_selection_takes_it(qapp):
    tab = _tab()
    try:
        told = []
        tab.pins_selection_changed.connect(told.append)
        tab._select_pins({"2"}, "2")
        tab.set_probe_pins(["1"])  # the footprint took the probe
        told.clear()
        assert tab.renumber_pins({"2": "5"})
        assert told == [], "the renumbering does not take the probe back"
        assert tab.probed_pins() == ["1"], "the footprint's rings stay"
        # Negative twin: the USER selects the same pin: told, the probe is taken back.
        tab._select_pins({"5"}, "5")
        assert told == [["5"]]
        assert tab.probed_pins() == []
    finally:
        _close(tab)


# ── L5: one reading of a pin number; the electrical pad numbers ───────────

def _pad(number, pad_type="smd"):
    """A footprint pad of `pad_type`; a hole type gets a 0.8 mm drill (required by `Pad`)."""
    return Pad(number=number, pad_type=pad_type, shape="rect", at=(0.0, 0.0), size=(1.2, 0.6),
               layers=["F.Cu", "F.Paste", "F.Mask"], drill=0.8 if "thru_hole" in pad_type else None)


def test_a_pin_none_row_is_unnumbered_for_the_table_as_for_the_comparison():
    rows = pin_pad_rows([{"pin": None, "name": "X"}, {"pin": "1", "name": "Y"}], [_pad("1")])
    assert [(row.number, row.status) for row in rows] == [("1", STATUS_OK), ("", STATUS_UNNUMBERED_PIN)]
    assert pin_pad_match([{"pin": None}, {"pin": "1"}], [_pad("1")]).unnumbered_pins == 1
    assert match_pins_to_pads([None, "1"], ["1"]).unnumbered_pins == 1
    assert pin_number_text(None) == "" and pin_number_text(" A1 ") == "A1"


def test_electrical_pad_numbers_leave_out_a_mechanical_hole_and_keep_a_split_land_once():
    pads = [_pad("1"), _pad("1"), _pad("2", "thru_hole"), _pad("MH", "np_thru_hole")]
    assert electrical_pad_numbers(pads) == ["1", "2"]


# ── L6: one owner of the probe role; one framing rule ─────────────────────

def test_the_probe_role_and_colour_are_owned_by_canvas_probe_and_re_exported():
    assert footprint_view.PROBE_ITEM_ROLE is canvas_probe.PROBE_ITEM_ROLE
    assert footprint_view.CROSS_PROBE_COLOR is canvas_probe.CROSS_PROBE_COLOR


def test_the_framing_rule_leaves_out_a_probe_item_and_frames_it_untagged(qapp):
    scene = QGraphicsScene()
    near = QGraphicsRectItem(QRectF(0, 0, 10, 10))
    far = QGraphicsRectItem(QRectF(100, 100, 5, 5))
    scene.addItem(near)
    scene.addItem(far)
    assert bounds_without_measures(scene).right() >= 105
    far.setData(canvas_probe.PROBE_ITEM_ROLE, "7")
    assert canvas_probe.is_probe_item(far) and not canvas_probe.is_probe_item(near)
    assert bounds_without_measures(scene) == near.sceneBoundingRect()
    near.setData(canvas_probe.PROBE_ITEM_ROLE, "1")
    assert bounds_without_measures(scene).isNull(), "only overlay items: nothing to frame"


# ── L7: a permutation of numbers is no rename ─────────────────────────────

ROWS = [{"pin": "1", "name": "VCC", "electrical_type": "power_in"},
        {"pin": "2", "name": "GND", "electrical_type": "power_in"},
        {"pin": "3", "name": "IO", "electrical_type": "input"}]


def test_a_swap_of_two_pin_numbers_is_an_edit_not_two_renames():
    swapped = [dict(ROWS[0], pin="2"), dict(ROWS[1], pin="1"), dict(ROWS[2])]
    assert symbol_step_name(ROWS, swapped) == ("modifica pin {pins}", {"pins": "1, 2"})


def test_a_change_of_name_alone_is_a_rename():
    renamed = [dict(ROWS[0], name="VDD"), dict(ROWS[1]), dict(ROWS[2])]
    assert symbol_step_name(ROWS, renamed) == ("rinomina pin {pins}", {"pins": "1"})


def test_the_same_rows_reordered_are_not_a_pin_edit():
    reordered = [dict(ROWS[1]), dict(ROWS[0]), dict(ROWS[2])]
    assert symbol_step_name(ROWS, reordered) == ("modifica simbolo", {})


# ── Table 9: every parameter change carries its source ────────────────────

def test_a_change_is_the_users_by_default_and_the_analysis_inside_its_block():
    history = ParameterHistory()
    history.rebase({"pitch": 2.54, "rows": 2})
    assert history.note("pitch", 2.0).source == SOURCE_USER
    with history.attributed(SOURCE_ANALYSIS):
        assert history.note("rows", 3).source == SOURCE_ANALYSIS
        # An explicit source wins over the block's.
        assert history.note("rows", 4, source=SOURCE_USER).source == SOURCE_USER
    assert history.note("pitch", 1.27).source == SOURCE_USER, "the block is closed"
    assert [e.source for e in history.entries()] == [SOURCE_USER, SOURCE_USER, SOURCE_ANALYSIS, SOURCE_USER]
    assert ParameterChange(0.0, "k", 1, 2).source == SOURCE_USER, "an older caller's record means the user"


def test_an_unknown_source_is_refused():
    history = ParameterHistory()
    history.rebase({"pitch": 2.54})
    with pytest.raises(ValueError):
        history.note("pitch", 2.0, source="ai")
    with pytest.raises(ValueError):
        with history.attributed("Analisi"):
            pass
    assert history.entries() == [] and history.current("pitch") == 2.54


def test_the_history_dialog_shows_the_source_column(qapp):
    history = ParameterHistory()
    history.rebase({"pitch": 2.54})
    with history.attributed(SOURCE_ANALYSIS):
        history.note("pitch", 2.0)
    history.note("pitch", 1.27)
    dialog = ParameterHistoryDialog(lambda text: f"<{text}>", history, label_of=str,
                                    format_value=lambda _key, value: str(value), restore=lambda _change: True)
    try:
        table = dialog.table
        column = ParameterHistoryDialog.COLUMN_SOURCES.index("Fonte")
        assert table.horizontalHeaderItem(column).text() == "<Fonte>"
        assert [table.item(row, column).text() for row in range(table.rowCount())] == ["<Utente>", "<Analisi>"]
    finally:
        dialog.dialog.deleteLater()
