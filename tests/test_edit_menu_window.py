"""@brief «Modifica» menu of the main window (item 20) and the one pin/pad table reached from the tabs (item 19).

- «Annulla»/«Ripeti» delegate to the undo history of the CURRENT tab
  (footprint preview, symbol editor) and name its step («Annulla: ruota pad
  3»); a tab without a history (Modello STEP, Progetto, KiCad) disables them
  with the reason as tooltip.
- «Storia dei parametri…» lists the project parameter changes with old -> new;
  «Ripristina» goes through the parameter's own setter; opening a project
  starts an empty history.
- «Tabella pin/pad» opens from the symbol and the footprint bars and hands
  its edits to the symbol editor's and the footprint preview's commands.

Each rule has a positive and a negative case that differ structurally.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PackageGeometry  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.edit_history import ParameterHistoryDialog  # noqa: E402
from kicadgen.gui.pin_pad_table import COLUMN_NAME, PinPadTableDialog  # noqa: E402
from test_footprint_pad_drag import PINS, _show  # noqa: E402


@pytest.fixture
def fp(window, qapp, monkeypatch):
    """Four package pads 1-4 shown in the footprint tab; the symbol editor loaded with pins 1-4."""
    window = _show(window, qapp, monkeypatch,
                   PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS)))
    window.symbol_tab.set_data("SOIC", [{"pin": n, "name": f"N{n}"} for n in "1234"],
                               pad_ids=["1", "2", "3", "4"])
    return window


def _menu_texts(window):
    window._refresh_edit_menu()
    return (window.action_edit_undo.text().split("\t")[0], window.action_edit_undo.isEnabled(),
            window.action_edit_redo.text().split("\t")[0], window.action_edit_redo.isEnabled())


# ── Undo / redo named after the current tab's step ────────────────────────

def test_the_footprint_step_is_named_and_undone_through_the_tab(fp):
    window = fp
    assert window.tabs.currentIndex() == gui.TAB_PREVIEW
    assert _menu_texts(window) == ("Annulla modifica", False, "Ripeti modifica", False)
    assert window.action_edit_undo.toolTip() == "Niente da annullare in questo tab."
    window._select_footprint_pad(2)
    assert window._turn_footprint_targets(False)
    assert _menu_texts(window)[:2] == ("Annulla: ruota pad 3", True)
    turned = window.package_geometry.pins[2].rotation_deg
    window.action_edit_undo.trigger()
    assert window.package_geometry.pins[2].rotation_deg != turned, "undone by the footprint's own undo"
    assert _menu_texts(window)[2:] == ("Ripeti: ruota pad 3", True)
    window.action_edit_redo.trigger()
    assert window.package_geometry.pins[2].rotation_deg == turned


def test_a_moved_pad_is_named_a_move_not_a_turn(fp):
    window = fp
    window._select_footprint_pad(0)
    assert window._nudge_footprint_targets(1, 0)
    assert _menu_texts(window)[0] == "Annulla: sposta pad 1"


def test_the_symbol_step_is_named_on_its_tab(fp, qapp):
    window = fp
    window.tabs.setCurrentIndex(gui.TAB_SYMBOL)
    qapp.processEvents()
    tab = window.symbol_tab
    tab.set_data("SOIC", [{"pin": n, "name": f"N{n}"} for n in "1234"], pad_ids=["1", "2", "3", "4"], force=True)
    # CONTRACT CHANGED 2026-11-19 (review of W5b, table 6): '' = the draft
    # holds the name; a refusal would return its reason.
    assert tab.set_pin_name("2", "SDA") == ""
    assert _menu_texts(window)[:2] == ("Annulla: rinomina pin 2", True)
    window.action_edit_undo.trigger()
    assert [row["name"] for row in tab.draft_rows()][1] == "N2"


def test_the_first_move_of_an_automatic_layout_names_only_the_moved_pin(qapp):
    """The first geometry edit writes every pin's position into its row: only pin 1 was drawn elsewhere."""
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    try:
        tab.set_data("SOIC", [{"pin": n, "name": f"N{n}"} for n in "1234"])
        assert tab.undo_step_name() is None and not tab.can_undo()
        tab.place_pin("1", -12.7, 7.62)
        assert tab.undo_step_name() == ("sposta pin {pins}", {"pins": "1"})
        tab.rotate_pin("3", 90)
        assert tab.undo_step_name() == ("ruota pin {pins}", {"pins": "3"})
        tab.undo()
        assert tab.redo_step_name() == ("ruota pin {pins}", {"pins": "3"}) and tab.can_redo()
    finally:
        tab.close()
        tab.deleteLater()


def test_a_tab_without_an_undo_history_disables_both_with_the_reason(fp, qapp):
    window = fp
    window._select_footprint_pad(0)
    window._turn_footprint_targets(False)
    window.tabs.setCurrentIndex(gui.TAB_MODEL_3D)
    qapp.processEvents()
    texts = _menu_texts(window)
    assert texts == ("Annulla modifica", False, "Ripeti modifica", False), \
        "the footprint's step is not offered from the STEP tab"
    assert "non ha una storia di annulla" in window.action_edit_undo.toolTip()


def test_the_menu_entries_have_no_shortcut_of_their_own(fp):
    window = fp
    # Ctrl+Z belongs to the canvases: a window shortcut on the same key would be ambiguous.
    assert window.action_edit_undo.shortcut().isEmpty() and window.action_edit_redo.shortcut().isEmpty()
    window._refresh_edit_menu()
    assert window.action_edit_undo.text().endswith("\tCtrl+Z"), "the key is shown as a hint"


# ── Parameter history ─────────────────────────────────────────────────────

def _package_with_a_solid(window) -> None:
    """Give the `fp` package its height: with the three body dimensions a STEP solid is built."""
    window._rebind_package(body_height_mm=2.0)
    window._rebase_parameter_history()


def test_a_parameter_change_is_listed_and_restored_through_its_setter(fp, monkeypatch):
    """CONTRACT CHANGED (review of 2026-11-21, GA-3): the field is one the package generator reads;
    `field_pitch`, used before, is a pin-header input that drives nothing in a package project, and is
    now left out of the history (see the negative test below).
    CONTRACT CHANGED again (re-review of 2026-11-21, R7-G2): the lead length used next reaches no
    payload of this SMD package (no lead cylinder; `fp` had no body height either, so no solid at all);
    the body colour of a package with its three body dimensions does reach FreeCAD."""
    window = fp
    _package_with_a_solid(window)
    old = window.field_body_color.text()
    window.field_body_color.setText("#12ab34")
    entries = window._listed_parameter_history().entries()
    assert [(e.key, e.old, e.new) for e in entries] == [("field_body_color", old, "#12ab34")]
    invalidated = []
    monkeypatch.setattr(window, "_invalidate_generated_mesh", lambda: invalidated.append(True))
    # The restore goes through the field's own setter: its listeners run as for a typed value.
    assert window._restore_parameter(entries[0])
    assert window.field_body_color.text() == old
    assert window._listed_parameter_history().entries()[0].new == old, "the restore is listed too"


def test_a_step_field_is_not_listed_without_a_solid(fp):
    """R7-G2, negative: the same body colour change in a package without its height builds no STEP
    (`_current_body_params` is None): recorded by the store, not listed."""
    window = fp
    window._rebase_parameter_history()
    window.field_body_color.setText("#12ab34")
    assert window._parameter_history_store().entries()[0].key == "field_body_color"
    assert window._listed_parameter_history().entries() == []


def test_a_field_the_package_does_not_read_is_neither_listed_nor_restored(fp):
    """GA-3, negative: in a package project the pin-header pitch is recorded by the store but not
    shown, and «Ripristina» refuses it: setting it would change a field and nothing in the files."""
    window = fp
    window._rebase_parameter_history()
    old = window.field_pitch.value()
    window.field_pitch.setValue(1.27)
    change = window._parameter_history_store().entries()[0]
    assert change.key == "field_pitch"
    assert window._listed_parameter_history().entries() == []
    assert not window._restore_parameter(change) and window.field_pitch.value() == 1.27 != old


def test_an_option_is_listed_through_its_setter(fp, monkeypatch):
    window = fp
    monkeypatch.setattr(window, "_save_config_safely", lambda: None)
    window._rebase_parameter_history()
    before = window._include_nc_pins()
    window._set_project_option("include_nc_pins", not before)
    change = window._parameter_history_store().entries()[0]
    assert (change.key, change.old, change.new) == ("option:include_nc_pins", before, not before)
    assert window._parameter_label(change.key) == "Includi i pin NC (Not Connected)"
    assert window._restore_parameter(change) and window._include_nc_pins() == before


def test_values_a_project_load_writes_are_the_baseline_not_changes(fp):
    window = fp
    window._rebase_parameter_history()
    window._restoring_project = True
    try:
        window.field_pitch.setValue(2.0)
    finally:
        window._restoring_project = False
    assert window._parameter_history_store().entries() == []
    window.field_pitch.setValue(2.54)
    assert window._parameter_history_store().entries()[0].old == 2.0


def test_the_history_dialog_lists_the_changes_and_restores_the_selected_one(fp, monkeypatch):
    window = fp
    # CONTRACT CHANGED (review of 2026-11-21, GA-3): a field of the package's
    # own inputs; `field_row_spacing` drives nothing in a package project.
    # CONTRACT CHANGED again (re-review of 2026-11-21, R7-G2): the body colour
    # of a package with a solid, the lead length reaching no payload of this
    # SMD package.
    _package_with_a_solid(window)
    before = window.field_body_color.text()
    window.field_body_color.setText("#12ab34")
    captured = []
    real_init = ParameterHistoryDialog.__init__

    def capture(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        captured.append(self)
    monkeypatch.setattr(ParameterHistoryDialog, "__init__", capture)
    monkeypatch.setattr(window, "_run_modal", lambda dialog: 0)
    window.action_parameter_history.trigger()
    history = captured[0]
    assert history.table.rowCount() == 1
    assert history.table.item(0, 1).text() == "Colore corpo"
    assert not history.restore_button.isEnabled()
    history.table.selectRow(0)
    assert history.restore_button.isEnabled() and history.restore_selected()
    assert window.field_body_color.text() == before
    history.dialog.deleteLater()


# ── The pin/pad table from the two tabs ───────────────────────────────────

def test_the_pin_pad_table_opens_from_both_bars_and_its_edits_reach_the_owners(fp, monkeypatch):
    window = fp
    opened = []

    def run(dialog):
        opened.append(dialog)
        return 0
    monkeypatch.setattr(window, "_run_modal", run)
    window.btn_pin_pad_table_2d.click()
    window.symbol_tab.pin_pad_table_button.defaultAction().trigger()
    assert len(opened) == 2 and all(isinstance(d, PinPadTableDialog) for d in opened)
    table = opened[0]
    assert [row.number for row in table.rows] == ["1", "2", "3", "4"]
    steps = len(window.symbol_tab._history)
    table.table.item(0, COLUMN_NAME).setText("VCC")
    assert window.symbol_tab.draft_rows()[0]["name"] == "VCC", "renamed by the symbol editor's own cell"
    assert len(window.symbol_tab._history) == steps + 1, "one undo step"
    edited = []
    monkeypatch.setattr(window, "_edit_package_pad", lambda index: edited.append(index))
    table.select_number("3")
    table.edit_pad_button.click()
    assert edited == [2], "the footprint's own pad editor, for the pad numbered 3"
    for dialog in opened:
        dialog.deleteLater()


def test_a_header_land_is_edited_by_number_and_a_castellated_pad_is_refused(fp, monkeypatch):
    window = fp
    assert window._pin_pad_edit_refusal("2") == ""
    monkeypatch.setattr(window, "_preview_params", lambda: object())
    assert "castellato" in window._pin_pad_edit_refusal("2")
