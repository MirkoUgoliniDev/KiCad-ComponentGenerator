"""@brief Pin grid clipboard and CSV fixes of the 2026-11-19 review (items D-I).

- D: Ctrl+C then Ctrl+V gives back a name holding `"` (the clipboard text is
  CSV-quoted both ways), and a quoted multi-line cell is one cell;
- E: a pasted rail is written only on a pin that is a power pin once every
  line is applied, whatever the order of the lines;
- F: two lines giving one pin or stack different types: the later is refused
  and named;
- G: a UTF-8 file with a bad byte is refused with its position, a code-page
  file still falls back;
- H: the clipboard carries the values, the CSV file the formula-safe cells;
- I: a failed export leaves the earlier file intact.
Each rule has a positive case and a negative twin that differ structurally.
"""
from __future__ import annotations

import pytest
from PyQt6.QtCore import QItemSelectionModel

from kicadgen.generators.symbol import PIN_RAIL_KEY
from kicadgen.gui.symbol_pin_table import (COLUMN_NAME, COLUMN_NUMBER, CsvDamagedUtf8Error, clipboard_cell,
                                           decode_csv_bytes, escape_cell, records_text, split_tsv, unescape_cell)
from kicadgen.gui.symbol_tab import SymbolTab
from tests.test_symbol_stack_invariant import _stacked


def _tab(numbers=('1', '2', '3'), names=None, types=None):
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
    from kicadgen.gui.symbol_pin_table import COLUMN_NUMBER as number_column
    return next(i for i in range(tab.table.rowCount()) if tab.table.item(i, number_column).text() == number)


def _select(tab, *numbers, column=COLUMN_NAME):
    tab.table.clearSelection()
    model = tab.table.selectionModel()
    for number in numbers:
        model.select(tab.table.model().index(_index(tab, number), 0),
                     QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    tab.table.setCurrentCell(_index(tab, numbers[0]), column, QItemSelectionModel.SelectionFlag.NoUpdate)


def _state(tab):
    """{pin: (type, rail)} of the draft."""
    return {r['pin']: (r['electrical_type'], r.get(PIN_RAIL_KEY)) for r in tab.draft_rows()}


# ── D: quoted cells ──────────────────────────────────────────────────────────

def test_split_tsv_reads_back_quoted_cells_and_multi_line_cells():
    record = ['1', 'A"B', 'two\nlines', '"lead', 'plain']
    text = records_text([record], delimiter='\t', header=False, escape=clipboard_cell)
    assert '"A""B"' in text, 'quoted as a spreadsheet writes it'
    assert split_tsv(text) == [record]
    # Excel's own clipboard form, CRLF between rows and LF inside a cell.
    assert split_tsv('"x\ny"\tZ\r\n2\tW\r\n') == [['x\ny', 'Z'], ['2', 'W']]
    # Negative twin: an unquoted `"` inside a cell is a plain character, and
    # an empty line inside the text is still one empty cell.
    assert split_tsv('A"B\tX\n\nC\n\t\n') == [['A"B', 'X'], [''], ['C']]


def test_copy_then_paste_keeps_a_name_with_a_double_quote(qapp):
    tab = _tab(names=['A"B', 'X', 'Y'])
    other = _tab(names=['Q', 'X', 'Y'])
    try:
        _select(tab, '1', '2')
        text = tab.copy_pin_rows()
        _select(other, '1')
        assert other.paste_pin_rows(text)
        assert _row(other, '1')['name'] == 'A"B'
    finally:
        tab.deleteLater()
        other.deleteLater()


# ── E and F: rails and types of pasted lines on a stack ──────────────────────
# `_stacked`: pins 1, 2, 3 named G, power_in, stacked on pin 1; 4 input, 5 output.

@pytest.mark.parametrize('text', ['1\t\tinput\n2\t\t\t\t\t\tpositive\n', '2\t\t\t\t\t\tpositive\n1\t\tinput\n'],
                         ids=['type-first', 'rail-first'])
def test_a_rail_on_a_pin_the_paste_makes_non_power_is_left_out_in_either_order(qapp, text):
    tab = _stacked()
    try:
        _select(tab, '1', column=COLUMN_NUMBER)
        assert tab.paste_pin_rows(text)
        assert {n: _state(tab)[n] for n in '123'} == {n: ('input', None) for n in '123'}
        status = tab.status.text()
        rail_line = '2' if text.startswith('1') else '1'
        assert f'Riga {rail_line} non applicata (pin 2)' in status and 'polarità' in status
    finally:
        tab.deleteLater()


def test_a_rail_on_a_pin_that_stays_power_is_written(qapp):
    """Negative twin: the stack's pasted type is a power type, so the rail line is applied."""
    tab = _stacked()
    try:
        _select(tab, '1', column=COLUMN_NUMBER)
        assert tab.paste_pin_rows('2\t\t\t\t\t\tpositive\n1\t\tpower_out\n')
        assert _state(tab)['2'] == ('power_out', 'positive')
        assert 'non applicata' not in tab.status.text()
    finally:
        tab.deleteLater()


def test_two_lines_giving_one_stack_different_types_keep_the_first(qapp):
    tab = _stacked()
    try:
        _select(tab, '1', column=COLUMN_NUMBER)
        assert tab.paste_pin_rows('1\t\tinput\n2\t\toutput\n')
        assert [_state(tab)[n][0] for n in '123'] == ['input'] * 3
        status = tab.status.text()
        assert 'Riga 2 non applicata (pin 2)' in status and 'la riga 1' in status
        # Negative twins: the same type twice is no conflict, and two types on
        # two LONE pins are two pins.
        assert tab.paste_pin_rows('1\t\toutput\n2\t\toutput\n4\t\tbidirectional\n5\t\tinput\n')
        assert [_state(tab)[n][0] for n in '12345'] == ['output'] * 3 + ['bidirectional', 'input']
        assert 'non applicata' not in tab.status.text()
    finally:
        tab.deleteLater()


# ── G: damaged UTF-8 ─────────────────────────────────────────────────────────

def test_a_utf8_file_with_one_bad_byte_is_refused_with_its_position():
    data = 'pin,name\n1,VCC_µA\n2,Ω_SENSE\n3,RÉSET\n'.encode('utf-8') + b'4,BAD\xff\n'
    with pytest.raises(CsvDamagedUtf8Error) as caught:
        decode_csv_bytes(data, 'cp1252')
    assert caught.value.line == 5 and caught.value.position == data.index(b'\xff') + 1
    # A BOM declares UTF-8 even without another non-ASCII letter.
    with pytest.raises(CsvDamagedUtf8Error):
        decode_csv_bytes(b'\xef\xbb\xbfpin,name\n1,BAD\xff\n', 'cp1252')


def test_a_code_page_file_still_falls_back():
    """Negative twin: single-byte accented letters form no UTF-8 sequence, so the file is the code page's."""
    data = 'pin,name\n1,VCC_µA\n2,RÉSET\n3,Ø\n'.encode('cp1252')
    assert decode_csv_bytes(data, 'cp1252') == (data.decode('cp1252'), 'cp1252')


def test_the_import_names_the_bad_byte_and_the_remedy(qapp, tmp_path):
    tab = _tab()
    try:
        path = tmp_path / 'pins.csv'
        path.write_bytes('pin,name\n1,µA\n'.encode('utf-8') + b'2,B\xffD\n')
        before = tab.draft_rows()
        assert not tab.import_pin_csv(path)
        assert tab.draft_rows() == before
        assert 'riga 3' in tab.status.text() and '«CSV UTF-8»' in tab.status.text()
    finally:
        tab.deleteLater()


# ── H: clipboard values, CSV formula-safe ────────────────────────────────────

@pytest.mark.parametrize('text', ['=1+1', '+5V', '-12V', '@SUM', "'", "'x", "''=", "'=", "'+3V3", 'plain', ''])
def test_clipboard_cells_give_back_every_value(text):
    assert unescape_cell(clipboard_cell(text)) == text


def test_the_clipboard_carries_the_values_and_the_csv_file_the_safe_cells(qapp, tmp_path):
    names = ['+5V', '-12V', "'+3V3"]
    tab = _tab(names=names, types=['power_in'] * 3)
    try:
        _select(tab, '1', '2', '3')
        text = tab.copy_pin_rows()
        assert [line.split('\t')[1] for line in text.splitlines()] == ['+5V', '-12V', "''+3V3"]
        assert tab.set_pin_attributes(['1', '2', '3'], electrical_type='passive')
        for number in '123':
            tab.table.item(_index(tab, number), COLUMN_NAME).setText('X' + number)
        assert tab.paste_pin_rows(text)
        assert [_row(tab, n)['name'] for n in '123'] == names
        # Negative twin: the CSV file keeps the formula apostrophe.
        path = tab.export_pin_csv(tmp_path / 'pins.csv')
        import csv as _csv
        records = list(_csv.reader(path.open(encoding='utf-8', newline='')))
        assert [records[i][1] for i in (1, 2)] == [escape_cell('+5V'), escape_cell('-12V')] == ["'+5V", "'-12V"]
    finally:
        tab.deleteLater()


# ── I: atomic export ─────────────────────────────────────────────────────────

def test_a_failed_export_leaves_the_earlier_file_intact(qapp, tmp_path, monkeypatch):
    from kicadgen import fsutil
    tab = _tab()
    try:
        path = tmp_path / 'pins.csv'
        path.write_bytes(b'earlier content\n')

        def refuse(*_args, **_kwargs):
            raise OSError('locked by a spreadsheet')
        monkeypatch.setattr(fsutil, 'replace_file', refuse)
        assert tab.export_pin_csv(path) is None
        assert path.read_bytes() == b'earlier content\n'
        assert tab.status.text().startswith('File CSV non salvato')
        assert [p.name for p in tmp_path.iterdir()] == ['pins.csv'], 'no temporary file left'
        # Negative twin: the same export without the failure replaces the file.
        monkeypatch.undo()
        assert tab.export_pin_csv(path) == path
        # CONTRACT CHANGED 2026-11-21 (review C3-L1): the file starts with the
        # UTF-8 byte-order mark, read with `utf-8-sig`.
        assert path.read_text(encoding='utf-8-sig').startswith('pin,name,')
    finally:
        tab.deleteLater()
