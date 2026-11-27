"""@brief One chrome for the Footprint, Simbolo and Modello STEP tabs (item 6).

Before, the three bars had their own icon sizes (symbol 20 px, footprint and
STEP 22 px) and grouping order, the side panels their own widths (symbol
200 px, footprint and STEP 250 px) and title styles (bold label or
collapsible group), and the status line put the pointer readout on the left
in the symbol editor and on the right in the footprint preview. The
footprint preview's chrome was chosen for all three (`footprint_view`
constants `TOOL_ICON_PX`, `SIDE_PANEL_WIDTH_PX`):

- same icon size in the three bars;
- same grouping order: view, measure, undo/redo, the draft (Annulla, Applica,
  Recupera bozza), the tables, then the tab's own commands;
- same fixed side-panel width, «Proprietà» as a collapsible group;
- one status line: the message on the left, the pointer readout (or the
  STEP envelope) on the right.

Behaviour is not under test here (every button keeps its object and slot),
only placement and style.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QSize  # noqa: E402

from kicadgen.gui.collapsible_group import CollapsibleGroupBox  # noqa: E402
from kicadgen.gui.footprint_view import SIDE_PANEL_WIDTH_PX, TOOL_ICON_PX  # noqa: E402
from kicadgen.gui.symbol_tab import SymbolTab  # noqa: E402


def _row_widgets(layout):
    return [layout.itemAt(i).widget() for i in range(layout.count()) if layout.itemAt(i).widget() is not None]


def test_the_three_bars_use_one_icon_size(window):
    icon = QSize(TOOL_ICON_PX, TOOL_ICON_PX)
    symbol = [button.iconSize() for button, _text in window.symbol_tab._icon_buttons]
    footprint = [window.btn_fp_undo.iconSize(), window.btn_fp_measure.iconSize(),
                 window.btn_pinout_2d.iconSize(), window.btn_pin_pad_table_2d.iconSize()]
    step = [window.chk_ortho_3d.iconSize(), window.chk_pin_numbers.iconSize(), window.btn_pinout_3d.iconSize()]
    assert set(symbol) == set(footprint) == set(step) == {icon}


def test_the_three_side_panels_have_one_fixed_width(window):
    for panel in (window.fp_side_panel, window.symbol_tab.side_panel, window.part_panel_3d):
        assert panel.minimumWidth() == panel.maximumWidth() == SIDE_PANEL_WIDTH_PX
    # The symbol's pin table at the left is no side panel: it stays resizable.
    assert window.symbol_tab.table_panel.minimumWidth() != window.symbol_tab.table_panel.maximumWidth()


def test_properties_is_a_collapsible_group_in_the_three_panels(window):
    groups = (window.fp_properties_group, window.symbol_tab.properties_title, window.part_panel_3d_group)
    assert all(isinstance(group, CollapsibleGroupBox) for group in groups)
    assert window.symbol_tab.properties_title.isExpanded(), "open, as the symbol's panel always was"
    assert not window.fp_properties_group.isExpanded(), "the footprint's starts collapsed, as before"


def test_the_symbol_bar_follows_the_footprint_grouping_order(qapp):
    tab = SymbolTab()
    try:
        order = [button for button, _text in tab._icon_buttons]
        index = order.index
        assert index(tab.grid_check) < index(tab.measure_button) < index(tab.undo_button) < index(tab.redo_button) \
            < index(tab.cancel_button) < index(tab.apply_button) < index(tab.recovery_button) \
            < index(tab.table_toggle) < index(tab.pin_pad_table_button) < index(tab.layout_reset_button)
        # The draft group is contiguous: nothing between Annulla, Applica and Recupera bozza.
        assert index(tab.recovery_button) - index(tab.cancel_button) == 2
    finally:
        tab.close()
        tab.deleteLater()


def test_the_footprint_and_step_bars_share_the_order_view_measure_tables(window):
    header = next(layout for layout in _layouts(window.btn_fp_undo.parentWidget().layout())
                  if layout.indexOf(window.btn_fp_undo) >= 0)
    row = _row_widgets(header)
    index = row.index
    assert index(window.btn_fp_measure) < index(window.btn_fp_undo) < index(window.btn_fp_cancel) \
        < index(window.btn_fp_apply) < index(window.btn_fp_recover) < index(window.btn_pinout_2d) \
        < index(window.btn_pin_pad_table_2d) < index(window.chk_grid)
    bar = _row_widgets(window.model_3d_action_bar.layout())
    view, measure, table = bar.index(window.chk_ortho_3d), bar.index(window.chk_measure_3d), bar.index(window.btn_pinout_3d)
    assert view < measure < table < bar.index(window.btn_open_3dshapes) < bar.index(window.toolbar_3d_divider)
    assert bar.index(window.chk_pin_numbers) < measure, "pin numbers are a view toggle, before the measure"


def test_one_status_line_message_left_readout_right(window):
    symbol = window.symbol_tab
    row = symbol.status_row
    assert row.indexOf(symbol.status) == 0 and row.indexOf(symbol.readout) == 1
    assert symbol.layout().indexOf(symbol.readout) == -1, "no longer a line of its own above the status"
    footprint_row = window.preview_readout.parentWidget().layout()
    footprint = _row_widgets(next(layout for layout in _layouts(footprint_row)
                                  if layout.indexOf(window.preview_readout) >= 0))
    assert footprint[0] is window.fp_hint_label and footprint[-1] is window.preview_readout
    step_row = next(layout for layout in _layouts(window.label_3d_status.parentWidget().layout())
                    if layout.indexOf(window.label_3d_status) >= 0)
    widgets = _row_widgets(step_row)
    assert widgets[0] is window.label_3d_status and widgets[-1] is window.label_3d_envelope


def _layouts(layout):
    """Every layout nested in `layout`, itself included."""
    found = [layout]
    for i in range(layout.count()):
        child = layout.itemAt(i).layout()
        if child is not None:
            found.extend(_layouts(child))
    return found
