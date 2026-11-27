"""@brief The pin grid of the symbol tab (item 12, 2026-11-19): columns, view sort, bulk edit, clipboard, CSV, filter.

Each rule has a positive case and a negative twin that differ for a
structural reason: a row inside or outside the selection, a pin stacked or
alone, a value KiCad knows or not, text that names its pins or not.
"""
from __future__ import annotations

import time

import pytest
from PyQt6.QtCore import QItemSelectionModel, Qt

from kicadgen.generators.symbol import PIN_GRAPHIC_STYLE_KEY, PIN_RAIL_KEY
from kicadgen.gui.symbol_pin_table import (COLUMN_HIDDEN, COLUMN_NAME, COLUMN_NUMBER, COLUMN_RAIL, COLUMN_SIDE,
                                           COLUMN_STACK, COLUMN_STYLE, COLUMN_TYPE, natural_key, plan_paste,
                                           split_tsv)
from kicadgen.gui.symbol_tab import SymbolTab
from tests.test_symbol_stack_invariant import _stacked


def _tab(numbers=('1', '2', '10', 'A1', 'A10', 'A2'), names=None, types=None):
    tab = SymbolTab()
    tab.resize(1400, 800)
    names = names or [f'N{n}' for n in numbers]
    types = types or ['passive'] * len(numbers)
    tab.set_data('Board', [{'pin': n, 'name': name, 'electrical_type': kind}
                           for n, name, kind in zip(numbers, names, types)], pad_ids=list(numbers))
    return tab


def _row(tab, number):
    return next(r for r in tab.draft_rows() if r['pin'] == number)


def _index(tab, number):
    return next(i for i in range(tab.table.rowCount()) if tab.table.item(i, COLUMN_NUMBER).text() == number)


def _select(tab, *numbers, column=COLUMN_NAME):
    tab.table.clearSelection()
    model = tab.table.selectionModel()
    for number in numbers:
        model.select(tab.table.model().index(_index(tab, number), 0),
                     QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    tab.table.setCurrentCell(_index(tab, numbers[0]), column, QItemSelectionModel.SelectionFlag.NoUpdate)


# ── columns ──────────────────────────────────────────────────────────────────

def test_the_grid_shows_every_column_and_follows_a_canvas_edit(qapp):
    tab = _tab(('1', '2', '3'), types=['power_in', 'input', 'output'])
    try:
        assert tab.table.columnCount() == 8
        assert tab.table.item(0, COLUMN_SIDE).text() == 'Sinistra'
        assert tab.table.item(0, COLUMN_STYLE).data(Qt.ItemDataRole.UserRole) == 'line'
        # The rail is editable for a power pin only.
        assert tab.table.item(0, COLUMN_RAIL).flags() & Qt.ItemFlag.ItemIsEditable
        assert not tab.table.item(1, COLUMN_RAIL).flags() & Qt.ItemFlag.ItemIsEditable
        # Read-only columns: the number is the pad, side and stack come from the layout.
        for column in (COLUMN_NUMBER, COLUMN_SIDE, COLUMN_STACK):
            assert not tab.table.item(0, column).flags() & Qt.ItemFlag.ItemIsEditable
        assert tab.edit_pin('2', graphic_style='clock', hidden=True)
        assert tab.table.item(1, COLUMN_STYLE).data(Qt.ItemDataRole.UserRole) == 'clock'
        assert tab.table.item(1, COLUMN_HIDDEN).checkState() == Qt.CheckState.Checked
        assert tab.table.item(0, COLUMN_HIDDEN).checkState() == Qt.CheckState.Unchecked
    finally:
        tab.deleteLater()


def test_the_stack_column_names_the_stacked_pins_and_a_lone_pin_shows_none(qapp):
    tab = _stacked()
    try:
        assert tab.table.item(0, COLUMN_STACK).text() == '1, 2, 3'
        assert tab.table.item(3, COLUMN_STACK).text() == ''
    finally:
        tab.deleteLater()


# ── view sort ────────────────────────────────────────────────────────────────

def test_sorting_reorders_the_view_naturally_and_never_the_rows(qapp):
    tab = _tab()
    try:
        rows_before = [r['pin'] for r in tab.draft_rows()]
        tab.sort_pin_table(COLUMN_NUMBER)
        assert tab.pin_table_order() == ['1', '2', '10', 'A1', 'A2', 'A10']
        tab.sort_pin_table(COLUMN_NUMBER, descending=True)
        assert tab.pin_table_order() == ['A10', 'A2', 'A1', '10', '2', '1']
        # Negative: the draft, which «Disponi per funzione» and the default
        # layout read, keeps its row order; so do the logical rows.
        assert [r['pin'] for r in tab.draft_rows()] == rows_before
        assert tab.table.item(0, COLUMN_NUMBER).text() == rows_before[0]
        tab.sort_pin_table(None)
        assert tab.pin_table_order() == rows_before
    finally:
        tab.deleteLater()


def test_a_header_click_cycles_ascending_descending_and_the_row_order(qapp):
    tab = _tab(('1', '2', '3'), names=['B', 'C', 'A'])
    try:
        header = tab.table.horizontalHeader()
        header.sectionClicked.emit(COLUMN_NAME)
        assert tab.pin_table_order() == ['3', '1', '2']
        header.sectionClicked.emit(COLUMN_NAME)
        assert tab.pin_table_order() == ['2', '1', '3']
        header.sectionClicked.emit(COLUMN_NAME)
        assert tab.pin_table_order() == ['1', '2', '3']
        # The sort survives an undo (the table is filled again, in place).
        header.sectionClicked.emit(COLUMN_NAME)
        tab.table.item(0, COLUMN_NAME).setText('Z')
        tab.undo()
        assert tab.pin_table_order() == ['3', '1', '2']
    finally:
        tab.deleteLater()


def test_natural_key_orders_numbers_inside_text():
    assert sorted(['A10', 'A2', 'A1', '10', '2', '1'], key=natural_key) == ['1', '2', '10', 'A1', 'A2', 'A10']


# ── bulk edit ────────────────────────────────────────────────────────────────

def test_a_style_set_in_a_selected_row_goes_to_every_selected_row_in_one_step(qapp):
    tab = _tab(('1', '2', '3', '4'))
    try:
        _select(tab, '1', '2', '3')
        steps = tab._history_index
        tab.table.item(_index(tab, '2'), COLUMN_STYLE).setData(Qt.ItemDataRole.UserRole, 'inverted')
        assert [_row(tab, n).get(PIN_GRAPHIC_STYLE_KEY) for n in '1234'] == ['inverted'] * 3 + [None]
        assert tab._history_index == steps + 1, 'one undo step for the whole selection'
        tab.undo()
        assert all(PIN_GRAPHIC_STYLE_KEY not in r for r in tab.draft_rows())
        # Negative: a row OUTSIDE the selection is edited alone.
        _select(tab, '1', '2')
        tab.table.item(_index(tab, '4'), COLUMN_STYLE).setData(Qt.ItemDataRole.UserRole, 'clock')
        assert [_row(tab, n).get(PIN_GRAPHIC_STYLE_KEY) for n in '1234'] == [None, None, None, 'clock']
    finally:
        tab.deleteLater()


def test_a_filtered_row_is_not_part_of_a_bulk_edit(qapp):
    tab = _tab(('1', '2', '3'), names=['VCC', 'GND', 'VDD'])
    try:
        _select(tab, '1', '2', '3')
        tab.pin_filter.setText('V')
        assert tab.table.isRowHidden(_index(tab, '2'))
        tab.table.item(_index(tab, '1'), COLUMN_HIDDEN).setCheckState(Qt.CheckState.Checked)
        assert [bool(_row(tab, n).get('symbol_pin_hidden')) for n in '123'] == [True, False, True]
    finally:
        tab.deleteLater()


def test_a_type_set_on_one_stacked_pin_goes_to_the_whole_stack(qapp):
    tab = _stacked()
    try:
        steps = tab._history_index
        combo = tab.table.cellWidget(0, COLUMN_TYPE)
        combo.setCurrentIndex(combo.findData('power_out'))
        assert [_row(tab, n)['electrical_type'] for n in '123'] == ['power_out'] * 3
        assert tab._symbol is not None and tab.stack_members('1') == ['1', '2', '3']
        assert tab._history_index == steps + 1
        # Negative: a lone pin takes the type alone.
        combo = tab.table.cellWidget(3, COLUMN_TYPE)
        combo.setCurrentIndex(combo.findData('output'))
        assert [_row(tab, n)['electrical_type'] for n in '45'] == ['output', 'output']
        assert _row(tab, '1')['electrical_type'] == 'power_out'
    finally:
        tab.deleteLater()


def test_hiding_the_visible_pin_of_a_stack_is_refused_and_a_lone_pin_is_hidden(qapp):
    tab = _stacked()
    try:
        before = tab.draft_rows()
        steps = tab._history_index
        tab.table.item(0, COLUMN_HIDDEN).setCheckState(Qt.CheckState.Checked)
        assert tab.draft_rows() == before, 'refused: a stack keeps exactly one visible pin'
        assert tab._history_index == steps
        assert 'KLC S4.3' in tab.status.text()
        assert tab.table.item(0, COLUMN_HIDDEN).checkState() == Qt.CheckState.Unchecked, 'the cell is put back'
        # Negative: a pin outside any stack is hidden.
        tab.table.item(3, COLUMN_HIDDEN).setCheckState(Qt.CheckState.Checked)
        assert _row(tab, '4').get('symbol_pin_hidden') is True
    finally:
        tab.deleteLater()


def test_a_rail_goes_to_the_selected_power_pins_only_and_leaves_with_a_non_power_type(qapp):
    tab = _tab(('1', '2', '3'), types=['power_in', 'input', 'power_out'])
    try:
        _select(tab, '1', '2', '3')
        tab.table.item(0, COLUMN_RAIL).setData(Qt.ItemDataRole.UserRole, 'ground')
        assert [_row(tab, n).get(PIN_RAIL_KEY) for n in '123'] == ['ground', None, 'ground']
        assert tab.set_pin_attributes(['1', '3'], electrical_type='input')
        assert all(PIN_RAIL_KEY not in _row(tab, n) for n in '13')
    finally:
        tab.deleteLater()


# ── clipboard ────────────────────────────────────────────────────────────────

def test_paste_fills_the_selected_rows_in_view_order_and_refuses_an_unknown_type(qapp):
    tab = _tab(('1', '2', '3', '4'))
    try:
        tab.sort_pin_table(COLUMN_NUMBER, descending=True)
        _select(tab, '4', '3', '2')
        steps = tab._history_index
        assert tab.paste_pin_rows('VCC\tpower_in\nIN\tIngresso\nX\tbogus\n')
        # Shown top-down as 4, 3, 2: the lines go there in that order.
        assert (_row(tab, '4')['name'], _row(tab, '4')['electrical_type']) == ('VCC', 'power_in')
        assert (_row(tab, '3')['name'], _row(tab, '3')['electrical_type']) == ('IN', 'input')
        # The line with an unknown type is refused as a whole, and said.
        assert (_row(tab, '2')['name'], _row(tab, '2')['electrical_type']) == ('N2', 'passive')
        assert '«bogus»' in tab.status.text()
        assert tab._history_index == steps + 1, 'one undo step for the paste'
    finally:
        tab.deleteLater()


def test_paste_by_pin_number_when_it_starts_in_the_pin_column(qapp):
    """CONTRACT CHANGED 2026-11-19 (review finding 2): the pins are named by
    the paste's SHAPE (started in the pin column), never because the first
    cells happen to equal pin numbers."""
    tab = _tab(('1', '2', '3'))
    try:
        _select(tab, '1', column=COLUMN_NUMBER)
        assert tab.paste_pin_rows('3\tTHIRD\toutput\n1\tFIRST\n')
        assert [_row(tab, n)['name'] for n in '123'] == ['FIRST', 'N2', 'THIRD']
        assert _row(tab, '3')['electrical_type'] == 'output'
        # Negative twin: the same text pasted from the NAME column is
        # positional, so «3» and «1» are names and «THIRD» is no type.
        _select(tab, '1', column=COLUMN_NAME)
        assert tab.paste_pin_rows('3\tTHIRD\toutput\n1\tFIRST\n') is False
        assert '«THIRD»' in tab.status.text()
        assert tab.paste_pin_rows('9\n1\n')
        assert [_row(tab, n)['name'] for n in '12'] == ['9', '1']
    finally:
        tab.deleteLater()


def test_names_and_types_that_look_like_pin_numbers_are_pasted_by_position(qapp):
    """Review finding 2, first repro: a connector whose pins are named «1».. «4»."""
    tab = _tab(('1', '2', '3', '4'), names=['1', '2', '3', '4'])
    try:
        _select(tab, '1', column=COLUMN_NAME)
        assert tab.paste_pin_rows('2\tinput\n1\toutput\n4\tpower_in\n3\tpassive\n')
        assert [(_row(tab, n)['name'], _row(tab, n)['electrical_type']) for n in '1234'] == [
            ('2', 'input'), ('1', 'output'), ('4', 'power_in'), ('3', 'passive')]
        # Negative twin: the full form Ctrl+C writes names its pins wherever it is pasted.
        _select(tab, '1', '2', '3', '4')
        text = tab.copy_pin_rows()
        assert tab.set_pin_attributes(['1', '2', '3', '4'], electrical_type='bidirectional')
        _select(tab, '4', column=COLUMN_STYLE)
        assert tab.paste_pin_rows(text)
        assert [_row(tab, n)['electrical_type'] for n in '1234'] == ['input', 'output', 'power_in', 'passive']
    finally:
        tab.deleteLater()


def test_a_single_column_of_names_equal_to_pin_numbers_is_pasted_by_position(qapp):
    """Review finding 2, second repro: one column is a valid paste (one value per line)."""
    tab = _tab(('1', '2', '3', '4', '5'), names=['A', 'B', 'C', 'D', 'E'])
    try:
        _select(tab, '1', column=COLUMN_NAME)
        assert tab.paste_pin_rows('3\n4\n5\n')
        assert [_row(tab, n)['name'] for n in '12345'] == ['3', '4', '5', 'D', 'E']
        assert 'tabulazioni' not in tab.status.text()
        # Negative twin: a single column started in the read-only pin column
        # still goes to the names (it could write nothing there).
        _select(tab, '4', column=COLUMN_NUMBER)
        assert tab.paste_pin_rows('X\nY\n')
        assert [_row(tab, n)['name'] for n in '45'] == ['X', 'Y']
    finally:
        tab.deleteLater()


def test_a_paste_with_no_row_to_fill_names_both_ways_to_paste(qapp):
    tab = _tab(('1', '2'))
    try:
        tab.table.clearSelection()
        tab.table.setCurrentCell(-1, -1)
        before = tab.draft_rows()
        assert not tab.paste_pin_rows('2\tOUT\toutput\n')
        assert tab.draft_rows() == before
        assert 'Nessuna riga selezionata' in tab.status.text() and '«Pin»' in tab.status.text()
        # Negative twin: a row picked in the pin column receives it by number.
        _select(tab, '1', column=COLUMN_NUMBER)
        assert tab.paste_pin_rows('2\tOUT\toutput\n')
        assert (_row(tab, '2')['name'], _row(tab, '2')['electrical_type']) == ('OUT', 'output')
    finally:
        tab.deleteLater()


def test_paste_names_pins_decides_by_shape_only():
    from kicadgen.gui.symbol_pin_table import COLUMN_KEYS, paste_names_pins
    full = [['1'] + [''] * (len(COLUMN_KEYS) - 1)]
    assert paste_names_pins(full, COLUMN_NAME)
    assert paste_names_pins([['1', 'X']], COLUMN_NUMBER)
    # Negatives: the same two cells from another column, one cell from the pin column.
    assert not paste_names_pins([['1', 'X']], COLUMN_NAME)
    assert not paste_names_pins([['1'], ['2']], COLUMN_NUMBER)
    assert not paste_names_pins([], COLUMN_NUMBER)


def test_copy_then_paste_restores_the_rows(qapp):
    tab = _tab(('1', '2', '3'), types=['power_in', 'input', 'output'])
    try:
        assert tab.edit_pin('1', graphic_style='inverted', rail='positive')
        _select(tab, '1', '2', '3')
        text = tab.copy_pin_rows()
        assert text.splitlines()[0].split('\t')[:7] == ['1', 'N1', 'power_in', 'inverted', 'left', 'no', 'positive']
        assert tab.set_pin_attributes(['1', '2', '3'], graphic_style='clock', electrical_type='passive')
        assert tab.paste_pin_rows(text)
        assert [_row(tab, n)['electrical_type'] for n in '123'] == ['power_in', 'input', 'output']
        assert _row(tab, '1')[PIN_GRAPHIC_STYLE_KEY] == 'inverted' and _row(tab, '1')[PIN_RAIL_KEY] == 'positive'
        assert PIN_GRAPHIC_STYLE_KEY not in _row(tab, '2')
    finally:
        tab.deleteLater()


def test_plan_paste_maps_a_header_line_by_name():
    choices = {'electrical_type': {'input': 'input'}, 'graphic_style': {}, 'rail': {}}
    headers = {'pin': 'pin', 'name': 'name', 'electrical_type': 'electrical_type'}
    plan = plan_paste(split_tsv('electrical_type\tpin\ninput\t2\n'), ['1', '2'], [], 1, choices, headers,
                      {'1': 'passive', '2': 'passive'})
    assert plan.by_number and plan.changes == [('2', {'electrical_type': 'input'})]
    # Negative: one word alone is no header (it could be a pin name).
    plan = plan_paste(split_tsv('name\nX\n'), ['1', '2'], ['1', '2'], 1, choices, headers,
                      {'1': 'passive', '2': 'passive'})
    assert plan.changes == [('1', {'name': 'name'}), ('2', {'name': 'X'})]


# ── CSV ──────────────────────────────────────────────────────────────────────

def test_csv_export_then_import_restores_and_an_unknown_pin_is_refused(qapp, tmp_path):
    tab = _tab(('1', '2'), types=['power_in', 'input'])
    try:
        assert tab.edit_pin('1', rail='ground')
        path = tab.export_pin_csv(tmp_path / 'pins.csv')
        # CONTRACT CHANGED 2026-11-21 (review C3-L1): the export writes the
        # UTF-8 byte-order mark Excel needs; read with `utf-8-sig`.
        text = path.read_text(encoding='utf-8-sig')
        assert text.splitlines()[0] == 'pin,name,electrical_type,graphic_style,side,hidden,rail,stack'
        assert tab.set_pin_attributes(['1', '2'], electrical_type='passive')
        path.write_text(text + '99,GHOST,input,line,left,no,,\n', encoding='utf-8')
        assert tab.import_pin_csv(path)
        assert [_row(tab, n)['electrical_type'] for n in '12'] == ['power_in', 'input']
        assert _row(tab, '1')[PIN_RAIL_KEY] == 'ground'
        assert all(r['pin'] != '99' for r in tab.draft_rows())
        assert '99' in tab.status.text()
    finally:
        tab.deleteLater()


def test_a_semicolon_csv_from_a_spreadsheet_is_read(qapp, tmp_path):
    tab = _tab(('1', '2'))
    try:
        path = tmp_path / 'excel.csv'
        path.write_text('﻿pin;name;electrical_type\n2;OUT;Uscita\n', encoding='utf-8')
        assert tab.import_pin_csv(path)
        assert (_row(tab, '2')['name'], _row(tab, '2')['electrical_type']) == ('OUT', 'output')
    finally:
        tab.deleteLater()


# ── filter ───────────────────────────────────────────────────────────────────

def test_the_filter_matches_number_or_name(qapp):
    tab = _tab(('1', '2', '10'), names=['VCC', 'GND', 'IO'])
    try:
        tab.pin_filter.setText('1')
        assert [tab.table.isRowHidden(_index(tab, n)) for n in ('1', '2', '10')] == [False, True, False]
        tab.pin_filter.setText('gn')
        assert [tab.table.isRowHidden(_index(tab, n)) for n in ('1', '2', '10')] == [True, False, True]
        tab.pin_filter.setText('')
        assert not any(tab.table.isRowHidden(i) for i in range(3))
    finally:
        tab.deleteLater()


# ── 200 pins ─────────────────────────────────────────────────────────────────

def test_undo_on_200_pins_keeps_the_cells_and_the_combos(qapp):
    """Structural form of «no full rebuild»: an undo or a bulk edit refills the cells it has."""
    numbers = [str(n) for n in range(1, 201)]
    tab = _tab(tuple(numbers))
    try:
        combos = [tab.table.cellWidget(i, COLUMN_TYPE) for i in range(200)]
        start = time.perf_counter()
        tab.table.item(0, COLUMN_NAME).setText('RENAMED')
        rename = time.perf_counter() - start
        start = time.perf_counter()
        assert tab.set_pin_attributes(numbers, graphic_style='inverted')
        bulk = time.perf_counter() - start
        start = time.perf_counter()
        tab.undo()
        undo = time.perf_counter() - start
        assert [tab.table.cellWidget(i, COLUMN_TYPE) for i in range(200)] == combos
        assert all(PIN_GRAPHIC_STYLE_KEY not in r for r in tab.draft_rows())
        print(f'200 pins: rename {rename * 1000:.0f} ms, bulk style {bulk * 1000:.0f} ms, undo {undo * 1000:.0f} ms')
        # Negative: other pins are a rebuild (new combos).
        tab.set_data('Other', [{'pin': n, 'name': ''} for n in numbers[:10]], pad_ids=numbers[:10])
        assert tab.table.cellWidget(0, COLUMN_TYPE) is not combos[0]
    finally:
        tab.deleteLater()


def test_a_bulk_edit_flips_the_pending_draft_once_and_undo_flips_it_back(qapp):
    tab = _tab(('1', '2', '3'))
    try:
        flips = []
        tab.draft_pending_changed.connect(flips.append)
        assert tab.set_pin_attributes(['1', '2', '3'], hidden=True)
        # Pasted from the pin column: the first cell names the pin (finding 2).
        _select(tab, '1', column=COLUMN_NUMBER)
        assert tab.paste_pin_rows('1\tX\n')
        assert flips == [True], 'told once, on the flip; a second edit of a pending draft says nothing'
        tab.undo()
        tab.undo()
        assert flips == [True, False]
        # Negative: an edit that changes nothing tells nothing.
        assert tab.set_pin_attributes(['1'], graphic_style='line')
        assert flips == [True, False]
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('hidden', [True, False])
def test_a_batch_transform_judges_the_layout_with_the_rows_hidden_names_flag(monkeypatch, hidden):
    """`transform_selection` lays out with the same `names_hidden` as the editor and the writer."""
    from kicadgen.generators import symbol_edit
    seen = []
    real = symbol_edit.layout_symbol

    def spy(pins, body=None, *, names_hidden=False):
        seen.append(names_hidden)
        return real(pins, body, names_hidden=names_hidden)
    monkeypatch.setattr(symbol_edit, 'layout_symbol', spy)
    rows = [{'pin': str(i), 'name': 'LONG_NAME', 'symbol_position': [-7.62, 2.54 * i], 'symbol_angle': 0,
             'symbol_pin_names_hidden': hidden} for i in range(3)]
    symbol_edit.transform_selection(rows, {'1'}, '1', 'move', (2.54, 0))
    assert seen == [hidden]


@pytest.mark.parametrize('text', ['', '\n\n'])
def test_an_empty_paste_writes_nothing_and_says_so(qapp, text):
    tab = _tab(('1', '2'))
    try:
        before = tab.draft_rows()
        _select(tab, '1')
        assert not tab.paste_pin_rows(text)
        assert tab.draft_rows() == before
        assert tab.status.text()
    finally:
        tab.deleteLater()


# ── stacks: paste and grid follow one rule (review findings 4 and 5) ─────────
# `_stacked`: pins 1, 2, 3 named G, power_in, stacked on pin 1; 4 «A», 5 «B».

def test_a_pasted_type_goes_to_the_whole_stack_as_in_the_grid(qapp):
    tab = _stacked()
    try:
        _select(tab, '1', column=COLUMN_NUMBER)
        steps = tab._history_index
        assert tab.paste_pin_rows('2\tG\tinput\n4\tA2\n')
        assert [_row(tab, n)['electrical_type'] for n in '123'] == ['input'] * 3
        assert _row(tab, '4')['name'] == 'A2'
        assert tab._symbol is not None and tab.stack_members('1') == ['1', '2', '3']
        assert tab._history_index == steps + 1
        # Negative twin: a type pasted on a lone pin stays on it.
        assert tab.paste_pin_rows('4\tA2\toutput\n')
        assert _row(tab, '4')['electrical_type'] == 'output'
        assert _row(tab, '5')['electrical_type'] == 'output' and _row(tab, '1')['electrical_type'] == 'input'
    finally:
        tab.deleteLater()


def test_only_the_lines_that_break_a_stack_are_left_out_and_every_note_is_kept(qapp):
    tab = _stacked()
    try:
        _select(tab, '1', column=COLUMN_NUMBER)
        steps = tab._history_index
        assert tab.paste_pin_rows('4\tA_NEW\n2\tOTHER\n5\tB_NEW\n3\tG\tbogus\n')
        assert [_row(tab, n)['name'] for n in '12345'] == ['G', 'G', 'G', 'A_NEW', 'B_NEW']
        assert tab._symbol is not None and tab.stack_members('1') == ['1', '2', '3']
        status = tab.status.text()
        assert 'Riga 2 non applicata (pin 2)' in status and 'una pila di pin ha un solo nome' in status
        assert '«bogus»' in status, 'the refusal of another line is kept'
        assert 'Valori incollati su 2 pin' in status
        assert tab._history_index == steps + 1
        # Negative twin: a stack renamed by one line per pin is legal as a whole and applied.
        assert tab.paste_pin_rows('1\tVDD\n2\tVDD\n3\tVDD\n')
        assert [_row(tab, n)['name'] for n in '123'] == ['VDD'] * 3
        assert tab.stack_members('1') == ['1', '2', '3']
        assert 'non applicata' not in tab.status.text()
    finally:
        tab.deleteLater()


def test_renaming_one_stacked_pin_in_the_grid_is_refused_like_a_paste(qapp):
    tab = _stacked()
    try:
        before, steps = tab.draft_rows(), tab._history_index
        tab.table.item(_index(tab, '2'), COLUMN_NAME).setText('H')
        assert tab.draft_rows() == before
        assert tab._history_index == steps, 'no undo step for a refused edit'
        assert tab.table.item(_index(tab, '2'), COLUMN_NAME).text() == 'G', 'the cell is put back'
        assert 'una pila di pin ha un solo nome' in tab.status.text()
        assert tab._symbol is not None
        # The same rename by paste gives the same answer.
        _select(tab, '2', column=COLUMN_NUMBER)
        assert not tab.paste_pin_rows('2\tH\n')
        assert _row(tab, '2')['name'] == 'G'
        # Negative twin: a lone pin is renamed in one step.
        tab.table.item(_index(tab, '4'), COLUMN_NAME).setText('A_NEW')
        assert _row(tab, '4')['name'] == 'A_NEW'
        assert tab._history_index == steps + 1
    finally:
        tab.deleteLater()


# ── view sort on many pins (review finding 9) ────────────────────────────────

def test_a_sort_moves_the_rows_without_a_table_layout_per_row(qapp):
    """Structural form of «not quadratic»: the table is not told once per moved row.

    Measured 2026-11-19 (offscreen, this machine): 600 pins 0.40 s per sort
    click before, 0.006 s after; 1200 pins 1.6 s before, 0.012 s after.
    """
    numbers = tuple(str(n) for n in range(1, 301))
    tab = _tab(numbers, names=[f'N{n:03d}' for n in range(300, 0, -1)])
    try:
        tab.show()
        moved = []
        tab.table.verticalHeader().sectionMoved.connect(lambda *args: moved.append(args))
        start = time.perf_counter()
        tab.sort_pin_table(COLUMN_NAME)
        print(f'300 pins: sort {(time.perf_counter() - start) * 1000:.1f} ms')
        assert tab.pin_table_order() == list(reversed(numbers))
        assert moved == [], 'the moves are made with the header quiet, the table lays out once'
        # Negative twin of «quiet»: the view is still right, the type combos
        # sit on the rows they belong to.
        model = tab.table.model()
        for visual in range(3):
            logical = tab.table.verticalHeader().logicalIndex(visual)
            combo = tab.table.cellWidget(logical, COLUMN_TYPE)
            assert combo.geometry().top() == tab.table.visualRect(model.index(logical, COLUMN_TYPE)).top()
        tab.sort_pin_table(None)
        assert tab.pin_table_order() == list(numbers)
    finally:
        tab.close()
        tab.deleteLater()


# ── CSV: messages, encodings, formulas (review findings 8 and 10) ────────────

def test_export_and_import_failures_say_different_things(qapp, tmp_path):
    tab = _tab(('1', '2'))
    try:
        assert tab.export_pin_csv(tmp_path / 'missing' / 'pins.csv') is None
        assert tab.status.text().startswith('File CSV non salvato')
        assert 'esporta di nuovo' in tab.status.text()
        # Negative twin: a file that cannot be read is an import failure.
        assert not tab.import_pin_csv(tmp_path / 'missing.csv')
        assert tab.status.text().startswith('File CSV non leggibile')
        assert 'importalo di nuovo' in tab.status.text()
    finally:
        tab.deleteLater()


def test_an_import_words_its_outcome_as_an_import_and_a_paste_as_a_paste(qapp, tmp_path):
    tab = _tab(('1', '2'))
    try:
        path = tmp_path / 'pins.csv'
        path.write_text('pin,name,electrical_type\n1,X,bogus\n2,Y,input\n', encoding='utf-8')
        assert tab.import_pin_csv(path)
        status = tab.status.text()
        assert 'Valori importati su 1 pin' in status and 'Correggi il file CSV e importalo di nuovo' in status
        assert 'incolla' not in status
        _select(tab, '1', column=COLUMN_NAME)
        assert tab.paste_pin_rows('Z\n')
        assert 'Valori incollati su 1 pin' in tab.status.text()
    finally:
        tab.deleteLater()


def test_a_csv_in_the_windows_code_page_is_read_and_said(qapp, tmp_path, monkeypatch):
    from kicadgen.gui import symbol_pin_table
    tab = _tab(('1', '2'))
    try:
        path = tmp_path / 'excel.csv'
        path.write_bytes('pin;name\r\n1;µA\r\n'.encode('cp1252'))
        monkeypatch.setattr(symbol_pin_table, 'system_ansi_encoding', lambda: 'cp1252')
        assert tab.import_pin_csv(path)
        assert _row(tab, '1')['name'] == 'µA'
        assert 'cp1252' in tab.status.text() and '«CSV UTF-8»' in tab.status.text()
        # Negative twin: without a fallback code page the file is refused
        # with the remedy, never read as garbage.
        monkeypatch.setattr(symbol_pin_table, 'system_ansi_encoding', lambda: None)
        before = tab.draft_rows()
        assert not tab.import_pin_csv(path)
        assert tab.draft_rows() == before
        assert '«CSV UTF-8»' in tab.status.text() and 'codec' not in tab.status.text()
    finally:
        tab.deleteLater()


def test_decode_csv_bytes_prefers_utf8_and_uses_the_fallback_only_when_needed():
    from kicadgen.gui.symbol_pin_table import CsvEncodingError, decode_csv_bytes
    assert decode_csv_bytes('﻿pin\nµ'.encode('utf-8'), 'cp1252') == ('pin\nµ', None)
    assert decode_csv_bytes('µ'.encode('cp1252'), 'cp1252') == ('µ', 'cp1252')
    with pytest.raises(CsvEncodingError):
        decode_csv_bytes('µ'.encode('cp1252'), None)


def test_a_formula_like_pin_name_is_exported_as_text_and_imported_back(qapp, tmp_path):
    formula = '=HYPERLINK("http://x.invalid","a")'
    tab = _tab(('1', '2', '3'), names=[formula, "'apostrophe", '+5V'])
    try:
        assert tab._symbol is not None
        path = tab.export_pin_csv(tmp_path / 'pins.csv')
        import csv as _csv
        records = list(_csv.reader(path.open(encoding='utf-8', newline='')))
        assert records[1][1] == "'" + formula, 'never a live formula'
        assert records[3][1] == "'+5V"
        # Negative twin: an apostrophe before a letter is no formula marker.
        assert records[2][1] == "'apostrophe"
        assert tab.set_pin_attributes(['1'], electrical_type='input')
        tab.table.item(_index(tab, '1'), COLUMN_NAME).setText('CHANGED')
        assert tab.import_pin_csv(path)
        assert [_row(tab, n)['name'] for n in '123'] == [formula, "'apostrophe", '+5V']
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('text', ['=1+1', '+5V', '-12V', '@SUM', "'", "'x", "''=", "'=", '\tX', 'plain', ''])
def test_escape_and_unescape_give_back_every_value(text):
    from kicadgen.gui.symbol_pin_table import FORMULA_TRIGGERS, escape_cell, unescape_cell
    escaped = escape_cell(text)
    assert unescape_cell(escaped) == text
    assert escaped[:1] not in FORMULA_TRIGGERS
