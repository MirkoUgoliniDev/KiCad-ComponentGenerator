"""@brief Package pads added, deleted, duplicated, pasted, arrayed, renumbered and edited together (items 8-9).

Footprint editor, 2026-11-19. Before, the pad set was whatever the analysis
produced: a pad could be moved, turned and edited in its dialog, nothing else.
Now, for a PACKAGE footprint:

- «Aggiungi pad», Ctrl+D, Ctrl+C / Ctrl+V and «Crea serie…» add pads with
  numbers no pad carries (never reused, never twice), one undo step each;
- Delete removes the selected pads, one undo step; the symbol shows the pins
  left without a pad as absent (its own remedy), never a silent mismatch;
- the pad number is editable; two pads share a number only when the user
  confirms it, and never with different pin names (the package's rule);
- «Rinumera pad…» numbers the clicked pads in order, the whole session one
  undo step; a renumbered pad carries its symbol pin with it;
- with several pads selected the «Proprietà» panel shows their shared values
  and «(vari)» for the others, and an edit reaches every pad in one undo step,
  local overrides included, which then reach the written .kicad_mod;
- where the pads are generated from parameters (pin header, castellated
  module, a part on a strip header) every command refuses with the reason.

Each rule has a positive and a negative case that differ structurally.
"""
import re

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QDialog  # noqa: E402

from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from test_footprint_pad_drag import CTRL, PINS, _show, _with_line, click, top, vp  # noqa: E402


def _package(pins, **fields):
    return PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(pins), **fields)


@pytest.fixture
def fp(window, qapp, monkeypatch):
    """Four 1.2 x 0.6 mm SMD pads at (±3, ±2) mm, grid hidden; toasts recorded as (title, body)."""
    window = _show(window, qapp, monkeypatch, _package(PINS))
    window.toasts = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: window.toasts.append((title, body)))
    return window


def numbers(window):
    return [pin.number for pin in window.package_geometry.pins]


def undo_steps(window):
    return len(window._fp_drawings_undo)


def key(window, which, modifier=Qt.KeyboardModifier.NoModifier):
    window.preview_view.setFocus()
    QTest.keyClick(window.preview_view, which, modifier)


# ── «Aggiungi pad» ──────────────────────────────────────────────────────

def test_a_pad_is_added_at_the_point_with_the_next_free_number_as_one_undo_step(fp):
    window = fp
    window._select_footprint_pad(1)
    undo = undo_steps(window)
    index = window._add_package_pad_at(0.0, 4.0, edit=False)
    assert index == 4 and numbers(window) == ["1", "2", "3", "4", "5"]
    added = window.package_geometry.pins[4]
    assert top(window)["5"] == (0.0, 4.0)
    assert (added.pad_length_mm, added.pad_width_mm, added.shape) == (1.2, 0.6, PINS[1].shape)
    assert added.sources == {"pad_size": "read", "shape": "read"}, "the user's own values, not estimates"
    assert added.name == "" and added.lead is None, "the template's pin name and terminal are not copied"
    assert undo_steps(window) == undo + 1 and window._fp_selected_pads() == [4]
    window._undo_footprint_drawing()
    assert numbers(window) == ["1", "2", "3", "4"]


def test_a_number_freed_by_a_delete_is_never_reused_by_the_program(fp):
    """Negative of the numbering: the gap 3 is the user's to fill by typing, the program goes on."""
    window = fp
    window._delete_package_pads([2])
    assert numbers(window) == ["1", "2", "4"]
    window._add_package_pad_at(0.0, 4.0, edit=False)
    assert numbers(window) == ["1", "2", "4", "5"]


def test_the_add_tool_places_the_pad_where_clicked_and_opens_its_dialog(fp, qapp, monkeypatch):
    window = fp
    opened = []
    monkeypatch.setattr(window, "_edit_package_pad", opened.append)
    window._arm_footprint_pad_tool()
    assert window.btn_fp_add_pad.isChecked()
    click(window, vp(window, 0, 4))
    qapp.processEvents()
    assert numbers(window)[-1] == "5" and opened == [4]
    assert not window.btn_fp_add_pad.isChecked(), "one click, one pad: the tool ends"
    x, y = top(window)["5"]
    assert abs(x) < 0.05 and abs(y - 4.0) < 0.05


def test_an_added_pad_the_package_refuses_changes_nothing_and_says_why(fp):
    window = fp
    undo = undo_steps(window)
    assert window._add_package_pad_at(-3.0, -2.0, edit=False) is None, "on top of pad 1: overlapping copper"
    assert numbers(window) == ["1", "2", "3", "4"] and undo_steps(window) == undo
    assert len(window.toasts) == 1 and window.toasts[0][1]


# ── Delete ──────────────────────────────────────────────────────────────

def test_delete_removes_the_selected_pads_as_one_undo_step_and_undo_puts_them_back(fp):
    window = fp
    window._select_footprint_pad(0)
    window._select_footprint_pad(2, additive=True)
    undo = undo_steps(window)
    key(window, Qt.Key.Key_Delete)
    assert numbers(window) == ["2", "4"] and undo_steps(window) == undo + 1
    assert window._fp_selected_pads() == [], "the selection is cleared, as for the drawings"
    window._undo_footprint_drawing()
    assert numbers(window) == ["1", "2", "3", "4"], "undo restores pads of other numbers too"
    window._redo_footprint_drawing()
    assert numbers(window) == ["2", "4"]


def test_the_last_pads_cannot_all_be_deleted(fp):
    """Negative: a package without pads is refused by its validation, with the reason."""
    window = fp
    undo = undo_steps(window)
    assert not window._delete_package_pads([0, 1, 2, 3])
    assert numbers(window) == ["1", "2", "3", "4"] and undo_steps(window) == undo
    assert len(window.toasts) == 1


# ── Ctrl+D, Ctrl+C / Ctrl+V ─────────────────────────────────────────────

def test_ctrl_d_copies_the_pads_one_step_away_with_new_numbers(fp):
    window = fp
    window._select_footprint_pad(0)
    window._select_footprint_pad(1, additive=True)
    undo = undo_steps(window)
    key(window, Qt.Key.Key_D, CTRL)
    assert numbers(window) == ["1", "2", "3", "4", "5", "6"] and undo_steps(window) == undo + 1
    step = window._footprint_paste_step()[0]
    assert top(window)["5"] == (round(-3.0 + step, 3), round(-2.0 + step, 3))
    assert window._fp_selected_pads() == [4, 5], "the copies become the selection"


def test_pasted_pads_take_new_numbers_at_every_paste(fp):
    window = fp
    window._select_footprint_pad(3)
    key(window, Qt.Key.Key_C, CTRL)
    assert len(window._fp_clipboard) == 1
    key(window, Qt.Key.Key_V, CTRL)
    key(window, Qt.Key.Key_V, CTRL)
    assert numbers(window) == ["1", "2", "3", "4", "5", "6"], "never a number a pad carries"
    step = window._footprint_paste_step()[0]
    assert top(window)["6"] == (round(-3.0 + 2 * step, 3), round(2.0 + 2 * step, 3)), "each paste one step further"


def test_a_clipboard_with_drawings_and_pads_pastes_both_in_one_undo_step(fp):
    window = fp
    _with_line(window)
    line = window.footprint_drawings[0]
    clip = window._pad_clips([0])[0]
    window._fp_clipboard.copy([line, clip])
    undo = undo_steps(window)
    assert window._paste_footprint_drawings()
    assert len(window.footprint_drawings) == 2 and numbers(window)[-1] == "5"
    assert undo_steps(window) == undo + 1
    window._undo_footprint_drawing()
    assert len(window.footprint_drawings) == 1 and numbers(window) == ["1", "2", "3", "4"]
    # Negative: a clipboard of drawings only still pastes as before (no pad, no pad number).
    window._fp_clipboard.copy([line])
    assert window._paste_footprint_drawings()
    assert numbers(window) == ["1", "2", "3", "4"] and len(window.footprint_drawings) == 2


# ── «Crea serie…» ───────────────────────────────────────────────────────

def _spec(**changes):
    spec = {"rows": 1, "columns": 3, "pitch_x": 1.27, "pitch_y": 1.27, "scheme": "rows", "start": 5, "prefix": ""}
    spec.update(changes)
    return spec


def test_an_array_adds_the_cells_with_their_numbers_as_one_undo_step(fp):
    window = fp
    undo = undo_steps(window)
    assert window._create_pad_array(3, _spec())
    assert numbers(window) == ["1", "2", "3", "4", "5", "6"] and undo_steps(window) == undo + 1
    assert top(window)["5"] == (-1.73, 2.0) and top(window)["6"] == (-0.46, 2.0)
    window._undo_footprint_drawing()
    assert numbers(window) == ["1", "2", "3", "4"]


def test_an_array_whose_numbers_are_taken_is_refused_and_named(fp):
    window = fp
    undo = undo_steps(window)
    assert not window._create_pad_array(3, _spec(start=2))
    assert numbers(window) == ["1", "2", "3", "4"] and undo_steps(window) == undo
    assert "2" in window.toasts[0][1] and "3" in window.toasts[0][1]


def test_an_array_whose_pads_overlap_is_refused_by_the_package_validation(fp):
    """Negative of the pitch: closer than a pad length, the copper of the cells overlaps."""
    window = fp
    assert not window._create_pad_array(3, _spec(pitch_x=0.5))
    assert numbers(window) == ["1", "2", "3", "4"]
    assert window.toasts and window.toasts[0][1]


def test_the_array_dialog_shows_the_numbers_and_refuses_taken_ones(fp):
    from kicadgen.gui.footprint_pad_dialogs import PadArrayDialog
    window = fp
    dialog = PadArrayDialog(window, window.i18n.text, "4", numbers(window), (1.27, 1.27),
                            check=lambda spec: window._pad_array_refusal(3, spec))
    try:
        dialog.rows.setValue(2)
        dialog.columns.setValue(2)
        dialog.pitch_y.setValue(-1.27)          # upwards: clear of pad 3 on the right
        dialog.scheme.setCurrentIndex(dialog.scheme.findData("serpentine"))
        assert dialog.start.value() == 5, "the first free number"
        assert [n for _r, _c, n in dialog.numbering()] == ["4", "5", "6", "7"]
        # Serpentine: down the first column, up the second; rows listed top first (pitch Y < 0).
        assert dialog.preview_text().split() == ["5", "6", "[4]", "7"]
        dialog.start.setValue(1)
        assert dialog.collisions() == ["1", "2", "3"] and "1, 2, 3" in dialog.message.text()
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted, "a taken number keeps the dialog open"
        dialog.start.setValue(5)
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


# ── «Rinumera pad…» ─────────────────────────────────────────────────────

def test_renumber_numbers_the_clicked_pads_in_order_as_one_undo_step(fp, qapp):
    window = fp
    undo = undo_steps(window)
    assert window._arm_pad_renumber(11, "A")
    click(window, vp(window, 3, 2))           # pad 3
    click(window, vp(window, 0, 0))           # background: no pad, no number used
    click(window, vp(window, -3, -2))         # pad 1
    assert numbers(window) == ["A12", "2", "A11", "4"]
    assert "A13" in window.fp_hint_label.text(), "the hint names the next number"
    key(window, Qt.Key.Key_Escape)
    assert window._fp_renumber is None
    assert undo_steps(window) == undo + 1, "the whole session is one undo step"
    window._undo_footprint_drawing()
    assert numbers(window) == ["1", "2", "3", "4"]


def test_renumber_says_which_numbers_it_left_on_several_pads(fp):
    window = fp
    window._arm_pad_renumber(2)
    click(window, vp(window, -3, -2))         # pad 1 becomes 2, while pad 2 is still 2
    key(window, Qt.Key.Key_Escape)
    assert numbers(window) == ["2", "2", "3", "4"]
    assert len(window.toasts) == 1 and "2" in window.toasts[0][1]
    # Negative: a session that leaves every number on one pad says nothing.
    window.toasts.clear()
    window._undo_footprint_drawing()
    window._arm_pad_renumber(7)
    click(window, vp(window, -3, -2))
    key(window, Qt.Key.Key_Escape)
    assert numbers(window) == ["7", "2", "3", "4"] and window.toasts == []


# ── Pad numbers ─────────────────────────────────────────────────────────

NAMED = [PinSpec("1", -3.0, -2.0, 1.2, .6, name="VCC"), PinSpec("2", 3.0, -2.0, 1.2, .6, name="GND"),
         PinSpec("9", -1.0, 2.0, 1.0, 1.0), PinSpec("10", 1.0, 2.0, 1.0, 1.0)]


@pytest.fixture
def named(window, qapp, monkeypatch):
    window = _show(window, qapp, monkeypatch, _package(NAMED))
    window.toasts = []
    window.asked = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: window.toasts.append((title, body)))
    monkeypatch.setattr(window, "_confirm_shared_pad_number", lambda number: window.asked.append(number) or True)
    return window


def test_the_number_typed_in_the_panel_renames_the_pad_as_one_undo_step(named):
    window = named
    window._select_footprint_pad(0)
    _subject, specs, _title = window._fp_properties_fields()
    assert {spec.key: spec.kind for spec in specs}["number"] == "text", "editable (it was read-only)"
    undo = undo_steps(window)
    window._fp_property_committed("number", " 5 ")
    assert numbers(window) == ["5", "2", "9", "10"] and undo_steps(window) == undo + 1
    assert window._fp_selected_pads() == [0], "the renumbered pad stays selected"
    assert window.asked == [], "a free number asks nothing"


def test_a_shared_number_is_allowed_for_unnamed_lands_after_asking(named):
    """Positive: the lands of an exposed pad (no pin names) may share a number, as KiCad allows."""
    window = named
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "9")
    assert numbers(window) == ["1", "2", "9", "9"] and window.asked == ["9"]


def test_a_shared_number_of_differently_named_pads_is_refused_with_the_reason(named):
    """Negative: VCC and GND on one number is the package's «pin duplicato», refused before any question."""
    window = named
    window._select_footprint_pad(1)
    undo = undo_steps(window)
    window._fp_property_committed("number", "1")
    assert numbers(window) == ["1", "2", "9", "10"] and undo_steps(window) == undo
    assert window.asked == [] and len(window.toasts) == 1 and "1" in window.toasts[0][1]


def test_a_declined_shared_number_changes_nothing(named, monkeypatch):
    window = named
    monkeypatch.setattr(window, "_confirm_shared_pad_number", lambda number: False)
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "9")
    assert numbers(window) == ["1", "2", "9", "10"]


def test_a_number_with_blanks_is_refused(named):
    window = named
    window._select_footprint_pad(0)
    window._fp_property_committed("number", "1 a")
    assert numbers(window)[0] == "1" and len(window.toasts) == 1


def test_the_pad_dialog_renumbers_the_pad(named):
    window = named
    pin = window.package_geometry.pins[2]
    assert window._apply_package_pad_dialog(2, "rect", pin.pad_length_mm, pin.pad_width_mm, None, (0.0, 0.0),
                                            number="EP")
    assert numbers(window) == ["1", "2", "EP", "10"]


# ── Several pads in the panel and in the E dialog ───────────────────────

def test_the_panel_shows_shared_values_and_mixed_ones_for_several_pads(fp):
    window = fp
    for index in range(4):
        window._select_footprint_pad(index, additive=bool(index))
    _subject, specs, _title = window._fp_properties_fields()
    by_key = {spec.key: spec for spec in specs}
    assert "number" not in by_key and by_key["numbers"].kind == "readonly"
    assert not by_key["size_x"].mixed and by_key["size_x"].value == 1.2, "shared value"
    assert by_key["x"].mixed and by_key["y"].mixed, "the pads differ: «(vari)»"
    window._refresh_fp_properties()
    box = window.fp_properties_panel.field_widget("x")
    assert box.lineEdit().text() == "" and box.lineEdit().placeholderText() == window.i18n.text("(vari)")


def test_an_edit_of_the_panel_reaches_every_selected_pad_in_one_undo_step(fp):
    window = fp
    window._select_footprint_pad(0)
    window._select_footprint_pad(2, additive=True)
    undo = undo_steps(window)
    window._fp_property_committed("size_x", 1.0)
    sizes = [pin.pad_length_mm for pin in window.package_geometry.pins]
    assert sizes == [1.0, 1.2, 1.0, 1.2], "the two selected pads only"
    assert undo_steps(window) == undo + 1
    assert window._fp_selected_pads() == [0, 2]
    window._undo_footprint_drawing()
    assert [pin.pad_length_mm for pin in window.package_geometry.pins] == [1.2] * 4


def test_e_with_several_pads_opens_one_dialog_of_their_fields(fp, monkeypatch):
    from kicadgen.gui.footprint_pad_dialogs import PadFieldsDialog
    window = fp
    window._select_footprint_pad(1)
    window._select_footprint_pad(3, additive=True)
    seen = []

    def answer(dialog):
        if isinstance(dialog, PadFieldsDialog):
            seen.append(dialog.panel.field_keys())
            dialog.changes = {"rotation": 90.0}
            return QDialog.DialogCode.Accepted
        raise AssertionError("only the multi-pad dialog may open")
    monkeypatch.setattr(window, "_run_modal", answer)
    monkeypatch.setattr(window, "_edit_package_pad", lambda index: pytest.fail("not the first pad's dialog"))
    undo = undo_steps(window)
    assert window._edit_footprint_target_properties()
    assert seen and "rotation" in seen[0]
    angles = [pin.rotation_deg for pin in window.package_geometry.pins_seen_from_top()]
    assert angles == [0.0, 90.0, 0.0, 90.0] and undo_steps(window) == undo + 1


# ── Local overrides from the panel reach the file ───────────────────────

def _written(window) -> str:
    from kicadgen.generators.package import build_package
    return re.sub(r'\(uuid "[^"]*"\)', "(uuid)", build_package(window.package_geometry).render())


def test_overrides_typed_in_the_panel_reach_the_kicad_mod_and_clearing_them_gives_the_same_file(fp):
    window = fp
    original = _written(window)
    window._select_footprint_pad(0)
    window._select_footprint_pad(1, additive=True)
    undo = undo_steps(window)
    window._fp_property_committed("solder_mask_margin_mm", "0,05")
    window._fp_property_committed("solder_paste_margin_ratio", "-20")
    pins = window.package_geometry.pins
    assert pins[0].overrides.solder_mask_margin_mm == 0.05 and pins[1].overrides.solder_paste_margin_ratio == -0.2
    assert pins[2].overrides is None, "only the selected pads"
    assert undo_steps(window) == undo + 2, "one undo step per field edit"
    text = _written(window)
    assert text.count("(solder_mask_margin 0.05)") == 2 and text.count("(solder_paste_margin_ratio -0.2)") == 2
    _subject, specs, _title = window._fp_properties_fields()
    assert {s.key: s.value for s in specs}["solder_paste_margin_ratio"] == "-20", "shown in percent"
    # Cleared: inherited again, and the file is byte for byte the one without overrides.
    window._fp_property_committed("solder_mask_margin_mm", "")
    window._fp_property_committed("solder_paste_margin_ratio", "")
    assert all(pin.overrides is None for pin in window.package_geometry.pins)
    assert _written(window) == original


def test_an_override_that_is_not_a_number_is_refused(fp):
    window = fp
    window._select_footprint_pad(0)
    undo = undo_steps(window)
    window._fp_property_committed("clearance_mm", "abc")
    assert window.package_geometry.pins[0].overrides is None and undo_steps(window) == undo
    assert len(window.toasts) == 1
    # Negative: a negative clearance is a number, refused by the package's own rule.
    window._fp_property_committed("clearance_mm", "-0.1")
    assert window.package_geometry.pins[0].overrides is None and len(window.toasts) == 2


# ── Footprints whose pads are generated from parameters ─────────────────

def test_a_part_on_a_strip_header_refuses_every_pad_command_and_says_why(fp, monkeypatch):
    window = fp
    monkeypatch.setattr(window, "_package_pads_movable", lambda: False)
    reason = window._pad_edit_refusal()
    assert "Footprint sulla scheda ospitante" in reason
    for command in (lambda: window._delete_package_pads([0]), lambda: window._duplicate_package_pads([0]),
                    lambda: window._copy_package_pads([0]), lambda: window._add_package_pad_at(0, 4, edit=False),
                    lambda: window._create_pad_array(0, _spec()), lambda: window._arm_pad_renumber(1)):
        command()
    assert numbers(window) == ["1", "2", "3", "4"] and not window._fp_clipboard
    assert [body for _title, body in window.toasts] == [reason] * 6
    window._select_footprint_pad(0)
    _subject, specs, _title = window._fp_properties_fields()
    assert {spec.kind for spec in specs} == {"readonly"}, "the panel says why instead of editing"
    # Negative: the same part with its own pads takes the commands.
    monkeypatch.setattr(window, "_package_pads_movable", lambda: True)
    assert window._delete_package_pads([0]) and numbers(window) == ["2", "3", "4"]


def test_a_footprint_without_a_package_refuses_with_its_own_reason(fp):
    window = fp
    package = window.package_geometry
    window.package_geometry = None
    try:
        reason = window._pad_edit_refusal()
        assert reason and "strip header" not in reason
        assert window._add_package_pad_at(0, 0, edit=False) is None
        assert not window._arm_pad_renumber(1)
        assert [body for _title, body in window.toasts] == [reason, reason]
    finally:
        window.package_geometry = package


# ── The symbol follows the pads ─────────────────────────────────────────

@pytest.fixture
def symbol(fp, monkeypatch):
    """The four unnamed pads with a pinout that names them A..D, the symbol editor loaded from it."""
    window = fp
    monkeypatch.setattr(window, "_confirm_shared_pad_number", lambda number: True)
    window.pinout = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"},
                     {"pin": "3", "name": "C"}, {"pin": "4", "name": "D"}]
    window._refresh_symbol_tab(force=True)
    return window


def symbol_names(window):
    return {str(row["pin"]): row["name"] for row in window.symbol_tab.rows()}


def test_a_renumbered_pad_carries_its_symbol_pin(symbol):
    window = symbol
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "11")
    window._refresh_symbol_tab()
    assert symbol_names(window) == {"1": "A", "2": "B", "3": "C", "11": "D"}
    assert window.symbol_tab.absent_pins() == [] and window._symbol_pad_mismatch() == ""
    # «Applica» of the footprint moves the pin in the project's pinout too.
    assert window.apply_footprint_draft()
    assert [row["pin"] for row in window.pinout] == ["1", "2", "3", "11"]
    window._refresh_symbol_tab()
    assert symbol_names(window)["11"] == "D" and window._symbol_pad_mismatch() == ""


def test_a_pad_renumbered_and_moved_is_not_guessed_the_symbol_shows_the_absent_pin(symbol):
    """Negative: another place AND another number is not the same pad; the existing absent-pin flow says so."""
    window = symbol
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "11")
    window._fp_property_committed("x", 5.0)
    window._refresh_symbol_tab()
    assert window.symbol_tab.absent_pins() == ["4"]
    assert window._symbol_pad_mismatch(), "never a silent mismatch"


def test_a_swap_of_two_numbers_swaps_the_pins(symbol):
    window = symbol
    window._arm_pad_renumber(2)
    click(window, vp(window, -3, -2))
    window._arm_pad_renumber(1)
    click(window, vp(window, 3, -2))
    key(window, Qt.Key.Key_Escape)
    assert numbers(window) == ["2", "1", "3", "4"]
    window._refresh_symbol_tab()
    assert symbol_names(window) == {"1": "B", "2": "A", "3": "C", "4": "D"}


def test_renumbering_onto_a_pad_of_another_name_is_refused_with_the_way_through(named):
    window = named
    window._arm_pad_renumber(2)
    click(window, vp(window, -3, -2))          # VCC would take GND's number
    assert numbers(window) == ["1", "2", "9", "10"]
    assert len(window.toasts) == 1 and "11" in window.toasts[0][1], "names a free start"
    key(window, Qt.Key.Key_Escape)


def test_a_deleted_pad_leaves_an_absent_pin_with_its_remedy(symbol):
    window = symbol
    window._select_footprint_pad(1)
    key(window, Qt.Key.Key_Delete)
    assert "Rimuovi i pin assenti dal footprint" in window.statusBar().currentMessage()
    window._refresh_symbol_tab()
    assert window.symbol_tab.absent_pins() == ["2"]
    # CONTRACT CHANGED (review 2026-11-19, M1): the files gate judges the
    # pair on disk, the applied footprint and the symbol rows with its
    # numbers; while the delete is unapplied the footprint file still has
    # pad 2, so the symbol file is NOT out of date yet (the editor already
    # shows the absent pin and its remedy). Applied, it is, and says so.
    assert window._symbol_pad_mismatch() == "", "the files on disk still pair"
    assert window.apply_footprint_draft()
    assert window._symbol_pad_mismatch(), "the symbol is out of date, and says so"
    window.symbol_tab.remove_absent_pins()
    assert window.symbol_tab.absent_pins() == []
    # Negative: a deleted pad no pinout row names leaves no absent pin and nothing to say.
    window.statusBar().clearMessage()
    window._undo_footprint_drawing()
    window._add_package_pad_at(0.0, 4.0, edit=False)
    window._select_footprint_pad(4)
    key(window, Qt.Key.Key_Delete)
    assert "Rimuovi" not in window.statusBar().currentMessage()
