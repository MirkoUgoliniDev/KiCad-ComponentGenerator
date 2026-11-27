"""@brief Fixes of the 2026-11-21 review to the symbol tab's pin table (fixer B): sort after refill, view per project, CSV.

- C3-1: a view sorted by a column the layout writes (side, graphic style,
  hidden, rail, stack) is sorted on the NEW values after undo, redo and a
  reload; a plain edit still never re-sorts.
- C3-L3: the pin filter and the view sort belong to the project they were
  set on: another project clears them, a reload of the same keeps them.
- C3-L1: «Esporta CSV…» writes UTF-8 with its byte-order mark and says it
  is comma-separated; the export reads back.
- C3-L2: a UTF-16 file with its mark (Excel's «Testo Unicode») is read, one
  without the mark is refused with the «CSV UTF-8» remedy, and a record the
  reader cannot parse is told in the interface language, never with the
  `csv` module's English text.

Each rule has a positive case and a negative twin that differ structurally.
"""
from __future__ import annotations

import codecs

import pytest
from PyQt6.QtCore import Qt

from kicadgen.gui.symbol_pin_table import (COLUMN_HIDDEN, COLUMN_NAME, COLUMN_NUMBER, COLUMN_SIDE, CsvEncodingError,
                                           CsvFormatError, decode_csv_bytes, read_csv_text)
from kicadgen.gui.symbol_tab import (CSV_ENCODING_SOURCE, CSV_UNPARSABLE_RECORD_SOURCE, PIN_CSV_EXPORT_TOOLTIP_SOURCE,
                                     SymbolTab)


def _tab(name='Board', numbers=('1', '2', '3', '4'), names=None):
    """A symbol tab loaded with `numbers` as passive pins (confirmed types)."""
    tab = SymbolTab()
    tab.resize(1400, 800)
    names = names or [f'N{n}' for n in numbers]
    tab.set_data(name, [{'pin': n, 'name': label, 'electrical_type': 'passive', 'electrical_type_reviewed': True}
                        for n, label in zip(numbers, names)], pad_ids=list(numbers))
    return tab


def _row(tab, number):
    return next(r for r in tab.draft_rows() if r['pin'] == number)


def _visual_keys(tab, column):
    """The sort keys of `column` in the order the table shows its rows."""
    header = tab.table.verticalHeader()
    return [tab._pin_sort_key(header.logicalIndex(visual), column) for visual in range(tab.table.rowCount())]


def _hidden_shown(tab):
    """{number: hidden checkbox checked} as the cells show it."""
    return {tab.table.item(i, COLUMN_NUMBER).text(): tab.table.item(i, COLUMN_HIDDEN).checkState() == Qt.CheckState.Checked
            for i in range(tab.table.rowCount())}


# ── C3-1: the sort reads the layout-derived cells after a refill ─────────────

def test_a_view_sorted_by_hidden_follows_undo_and_redo(qapp):
    tab = _tab()
    try:
        assert tab.set_pin_attributes(['1', '2'], hidden=True)
        tab.sort_pin_table(COLUMN_HIDDEN)
        assert tab.pin_table_order() == ['3', '4', '1', '2']
        tab.undo()
        # No pin is hidden any more: every key is equal, the row order is kept.
        assert not any(_hidden_shown(tab).values())
        assert tab.pin_table_order() == ['1', '2', '3', '4']
        tab.redo()
        assert tab.pin_table_order() == ['3', '4', '1', '2'], 'sorted on the redone hidden flags'
        assert tab.table.horizontalHeader().isSortIndicatorShown()
    finally:
        tab.deleteLater()


def test_a_view_sorted_by_side_is_sorted_again_after_a_reload_with_more_pins(qapp):
    tab = _tab()
    try:
        tab.sort_pin_table(COLUMN_SIDE)
        keys = _visual_keys(tab, COLUMN_SIDE)
        assert keys == sorted(keys)
        # The same project with two more pins: the rows are rebuilt and the
        # two-column layout gives other sides to pins 3 and 4.
        tab.set_data('Board', [{'pin': str(n), 'name': f'N{n}'} for n in range(1, 7)],
                     pad_ids=[str(n) for n in range(1, 7)])
        keys = _visual_keys(tab, COLUMN_SIDE)
        assert keys == sorted(keys), 'sorted on the sides of the reloaded layout'
        assert len({key for key in keys}) == 2, 'both sides are present: the order is a real sort'
    finally:
        tab.deleteLater()


def test_a_plain_edit_does_not_re_sort_the_view(qapp):
    """Negative twin: an edit goes through `_commit_table_rows`, not a refill, so the edited row stays put."""
    tab = _tab()
    try:
        assert tab.set_pin_attributes(['1', '2'], hidden=True)
        tab.sort_pin_table(COLUMN_HIDDEN)
        assert tab.pin_table_order() == ['3', '4', '1', '2']
        assert tab.set_pin_attributes(['3'], hidden=True)
        assert _hidden_shown(tab)['3']
        assert tab.pin_table_order() == ['3', '4', '1', '2'], 'the edited row did not jump away'
    finally:
        tab.deleteLater()


# ── C3-L3: filter and sort per project ───────────────────────────────────────

def _filter_and_sort(tab):
    tab.pin_filter.setText('N1')
    tab.sort_pin_table(COLUMN_NAME, descending=True)
    assert any(tab.table.isRowHidden(i) for i in range(tab.table.rowCount()))


def test_another_component_clears_the_filter_and_the_sort(qapp):
    tab = _tab()
    try:
        _filter_and_sort(tab)
        tab.set_data('Other', [{'pin': n, 'name': f'P{n}'} for n in '123'], pad_ids=['1', '2', '3'])
        assert tab.pin_filter.text() == ''
        assert not any(tab.table.isRowHidden(i) for i in range(tab.table.rowCount()))
        assert tab._pin_sort is None and not tab.table.horizontalHeader().isSortIndicatorShown()
        assert tab.pin_table_order() == ['1', '2', '3']
    finally:
        tab.deleteLater()


def test_another_project_with_the_same_name_clears_them_at_its_recovery_path(qapp, tmp_path):
    tab = _tab()
    try:
        tab.set_recovery_path(tmp_path / 'a' / '.symbol-draft.json')
        _filter_and_sort(tab)
        # The same component name: `set_data` cannot tell yet ...
        tab.set_data('Board', [{'pin': n, 'name': f'N{n}'} for n in '1234'], pad_ids=list('1234'), force=True)
        assert tab.pin_filter.text() == 'N1'
        # ... the recovery file of another folder says it is another project.
        tab.set_recovery_path(tmp_path / 'b' / '.symbol-draft.json')
        assert tab.pin_filter.text() == '' and tab._pin_sort is None
        assert not any(tab.table.isRowHidden(i) for i in range(tab.table.rowCount()))
    finally:
        tab.deleteLater()


def test_a_reload_of_the_same_project_keeps_the_filter_and_the_sort(qapp, tmp_path):
    """Negative twin: same name and same recovery file, the user's view stays."""
    tab = _tab()
    try:
        path = tmp_path / 'a' / '.symbol-draft.json'
        tab.set_recovery_path(path)
        _filter_and_sort(tab)
        tab.set_data('Board', [{'pin': n, 'name': f'N{n}'} for n in '1234'], pad_ids=list('1234'), force=True)
        tab.set_recovery_path(path)
        assert tab.pin_filter.text() == 'N1'
        assert tab._pin_sort == (COLUMN_NAME, True) and tab.table.horizontalHeader().isSortIndicatorShown()
        assert [i for i in range(tab.table.rowCount()) if not tab.table.isRowHidden(i)] == [0]
    finally:
        tab.deleteLater()


# ── C3-L1: export with the byte-order mark ───────────────────────────────────

def test_the_export_writes_utf8_with_its_mark_and_reads_back(qapp, tmp_path):
    tab = _tab(names=['VCC_µA', 'RÉSET', 'Ω', 'N4'])
    try:
        path = tab.export_pin_csv(tmp_path / 'pins.csv')
        data = path.read_bytes()
        assert data.startswith(codecs.BOM_UTF8), 'Excel needs the mark to read UTF-8'
        assert data[len(codecs.BOM_UTF8):].decode('utf-8').splitlines()[0].startswith('pin,name,')
        for number in '123':
            tab.table.item(next(i for i in range(4) if tab.table.item(i, COLUMN_NUMBER).text() == number),
                           COLUMN_NAME).setText('X' + number)
        assert tab.import_pin_csv(path)
        assert [_row(tab, n)['name'] for n in '123'] == ['VCC_µA', 'RÉSET', 'Ω']
        assert 'Windows' not in tab.status.text(), 'read as UTF-8, no code-page note'
    finally:
        tab.deleteLater()


def test_the_clipboard_copy_carries_no_mark(qapp):
    """Negative twin: the clipboard goes to text targets, which would keep a mark as a character."""
    tab = _tab()
    try:
        tab.table.selectAll()
        text = tab.copy_pin_rows()
        assert text and '﻿' not in text
    finally:
        tab.deleteLater()


def test_the_export_button_says_the_file_is_comma_separated(qapp):
    tab = _tab()
    try:
        assert tab.export_csv_button.toolTip() == tab.tx(PIN_CSV_EXPORT_TOOLTIP_SOURCE)
        assert 'virgola' in PIN_CSV_EXPORT_TOOLTIP_SOURCE and 'UTF-8' in PIN_CSV_EXPORT_TOOLTIP_SOURCE
    finally:
        tab.deleteLater()


# ── C3-L2: UTF-16 and unparsable records ─────────────────────────────────────

EXCEL_UNICODE_TEXT = 'pin\tname\telectrical_type\r\n2\tOUT_µ\tUscita\r\n3\tRÉSET\tinput\r\n'


@pytest.mark.parametrize('codec', ['utf-16', 'utf-16-be', 'utf-32'])
def test_a_marked_unicode_file_is_decoded_by_its_mark(codec):
    data = EXCEL_UNICODE_TEXT.encode(codec)
    if codec == 'utf-16-be':
        data = codecs.BOM_UTF16_BE + data
    assert decode_csv_bytes(data, 'cp1252') == (EXCEL_UNICODE_TEXT, None)


def test_excel_unicode_text_is_imported(qapp, tmp_path):
    tab = _tab()
    try:
        path = tmp_path / 'unicode.txt'
        path.write_bytes(EXCEL_UNICODE_TEXT.encode('utf-16'))
        assert tab.import_pin_csv(path)
        assert (_row(tab, '2')['name'], _row(tab, '2')['electrical_type']) == ('OUT_µ', 'output')
        assert _row(tab, '3')['name'] == 'RÉSET'
    finally:
        tab.deleteLater()


def test_utf16_without_its_mark_is_refused_with_the_remedy(qapp, tmp_path):
    """Negative twin: the same text without the mark cannot be told from bytes; its NULs refuse it."""
    data = EXCEL_UNICODE_TEXT.encode('utf-16-le')
    with pytest.raises(CsvEncodingError):
        decode_csv_bytes(data, 'cp1252')
    tab = _tab()
    try:
        path = tmp_path / 'unmarked.txt'
        path.write_bytes(data)
        before = tab.draft_rows()
        assert not tab.import_pin_csv(path)
        assert tab.draft_rows() == before
        assert tab.status.text() == tab.tx(CSV_ENCODING_SOURCE)
    finally:
        tab.deleteLater()


def test_a_line_ended_by_a_lone_cr_is_a_line():
    assert read_csv_text('pin,name\r1,VCC\r2,GND\r') == [['pin', 'name'], ['1', 'VCC'], ['2', 'GND']]


def test_an_unparsable_record_is_told_with_its_line_never_in_english(qapp, tmp_path):
    import csv
    text = 'pin,name\n1,' + 'x' * (csv.field_size_limit() + 1) + '\n'
    with pytest.raises(CsvFormatError) as caught:
        read_csv_text(text)
    assert caught.value.line == 2 and isinstance(caught.value, csv.Error)
    tab = _tab()
    try:
        path = tmp_path / 'huge.csv'
        path.write_text(text, encoding='utf-8')
        assert not tab.import_pin_csv(path)
        status = tab.status.text()
        # CONTRACT CHANGED 2026-11-21 (S3-F3): CSV_MALFORMED_SOURCE now names
        # a quoting defect; an oversized cell keeps the earlier generic text.
        assert status == tab.tx(CSV_UNPARSABLE_RECORD_SOURCE).format(line=2)
        assert 'field' not in status and '«CSV UTF-8»' in status
    finally:
        tab.deleteLater()


def test_a_parsable_file_raises_nothing():
    """Negative twin: a record within the limit is read."""
    assert read_csv_text('pin,name\n1,' + 'x' * 100 + '\n')[1] == ['1', 'x' * 100]
