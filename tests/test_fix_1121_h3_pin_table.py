"""@brief R3-L3, R3-L4 and R3-L6 of the 2026-11-21 re-review: CSV strictness, the import filter, the pin view's identity.

R3-L3: a CSV file with a quote left open was read by the lenient reader as
one cell holding the rest of the file; pin 1 was renamed with line breaks
and the status said the import succeeded. The file reader is strict now
(`CsvFormatError` with the line where the record starts); a paste of text
that is not CSV quoting is read literally instead of swallowing lines.

R3-L4: the import dialog listed only *.csv, while Excel saves its «Testo
Unicode» as .txt.

R3-L6: `set_data` decided the pin table's filter and sort by the component
NAME; the identity is the recovery file whenever there is one, so the same
project under a new name keeps them and another project still clears them.
"""
from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QDialog

from kicadgen.gui.symbol_pin_table import COLUMN_NAME, CsvFormatError, read_csv_text, split_tsv
from kicadgen.gui.symbol_tab import (CSV_MALFORMED_SOURCE, PIN_CSV_IMPORT_FILTER_SOURCE, SymbolTab)


def _tab(name='Board', numbers=('1', '2', '3', '4')):
    """A symbol tab loaded with `numbers` as passive pins N1.. (confirmed types)."""
    tab = SymbolTab()
    tab.resize(1400, 800)
    tab.set_data(name, _rows(numbers), pad_ids=list(numbers))
    return tab


def _rows(numbers=('1', '2', '3', '4'), prefix='N'):
    return [{'pin': n, 'name': f'{prefix}{n}', 'electrical_type': 'passive', 'electrical_type_reviewed': True}
            for n in numbers]


def _names(tab):
    return [row['name'] for row in tab.draft_rows()]


# ── R3-L3: strict CSV ────────────────────────────────────────────────────────

def test_a_quote_left_open_is_refused_with_the_line_it_starts_on(qapp, tmp_path):
    text = 'pin,name\n1,"VCC\n2,GND\n3,OUT\n4,IN\n'
    with pytest.raises(CsvFormatError) as caught:
        read_csv_text(text)
    assert caught.value.line == 2
    tab = _tab()
    try:
        path = tmp_path / 'open.csv'
        path.write_text(text, encoding='utf-8', newline='')
        assert not tab.import_pin_csv(path)
        assert _names(tab) == ['N1', 'N2', 'N3', 'N4'], "nothing is renamed"
        assert tab.status.text() == tab.tx(CSV_MALFORMED_SOURCE).format(line=2)
    finally:
        tab.deleteLater()


def test_text_after_a_closing_quote_is_refused():
    with pytest.raises(CsvFormatError) as caught:
        read_csv_text('pin,name\n1,OK\n2,"AB"C\n')
    assert caught.value.line == 3


def test_well_formed_quoting_still_reads_across_lines_and_doubled_quotes(qapp, tmp_path):
    """Negative: a quoted cell holding a line break, a delimiter or a doubled quote is CSV, not an error."""
    assert read_csv_text('pin,name,x\n1,"A\nB",y\n2,"C,D",z\n3,"E""F",w\n') == [
        ['pin', 'name', 'x'], ['1', 'A\nB', 'y'], ['2', 'C,D', 'z'], ['3', 'E"F', 'w']]
    tab = _tab()
    try:
        path = tmp_path / 'quoted.csv'
        path.write_text('pin,name\n1,"V,CC"\n2,"G""ND"\n', encoding='utf-8', newline='')
        assert tab.import_pin_csv(path)
        assert _names(tab)[:2] == ['V,CC', 'G"ND']
    finally:
        tab.deleteLater()


def test_a_paste_that_is_not_csv_quoting_is_read_literally():
    """The clipboard has no line to name: an open quote stays a character and swallows nothing."""
    assert split_tsv('1\t"VCC\n2\tGND\n') == [['1', '"VCC'], ['2', 'GND']]


def test_a_well_quoted_paste_is_still_unquoted():
    """Negative: Excel's quoting of a cell with a line break or a quote is read as before."""
    assert split_tsv('1\t"A""B"\n2\t"x\ny"\n') == [['1', 'A"B'], ['2', 'x\ny']]


# ── R3-L4: the import dialog lists .txt files ────────────────────────────────

def test_the_import_dialog_lists_csv_text_and_every_file(qapp, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QFileDialog
    seen = []
    text_file = tmp_path / 'unicode.txt'
    text_file.write_bytes('pin\tname\r\n1\tVCC\r\n'.encode('utf-16'))

    def fake_open(parent, caption, directory, filters):
        seen.append(filters)
        return str(text_file), filters.split(';;')[1]
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', staticmethod(fake_open))
    tab = _tab()
    try:
        assert tab.import_pin_csv()
        assert seen == [tab.tx(PIN_CSV_IMPORT_FILTER_SOURCE)]
        # CONTRACT CHANGED 2026-11-21 (S3-F4): a first entry «CSV / Testo»
        # showing both kinds is preselected; the three entries follow it.
        assert [part.split('(')[1] for part in PIN_CSV_IMPORT_FILTER_SOURCE.split(';;')] == \
            ['*.csv *.txt)', '*.csv)', '*.txt)', '*)']
        assert _names(tab)[0] == 'VCC', "Excel's «Testo Unicode» .txt is read by the same reader"
    finally:
        tab.deleteLater()


def test_the_export_dialog_still_writes_csv_only(qapp, monkeypatch, tmp_path):
    """Negative: the export writes a CSV file; its filter is not widened."""
    from PyQt6.QtWidgets import QFileDialog
    seen = []

    def fake_save(parent, caption, name, filters):
        seen.append(filters)
        return str(tmp_path / 'out.csv'), filters
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', staticmethod(fake_save))
    tab = _tab()
    try:
        assert tab.export_pin_csv() is not None
        assert seen == ['CSV (*.csv)']
    finally:
        tab.deleteLater()


# ── R3-L6: the pin view belongs to the project the recovery file names ───────

def _filter_and_sort(tab):
    tab.pin_filter.setText('N1')
    tab.sort_pin_table(COLUMN_NAME, descending=True)
    assert any(tab.table.isRowHidden(i) for i in range(tab.table.rowCount()))


def _kept(tab):
    return tab.pin_filter.text() == 'N1' and tab._pin_sort == (COLUMN_NAME, True)


def _cleared(tab):
    return (tab.pin_filter.text() == '' and tab._pin_sort is None
            and not any(tab.table.isRowHidden(i) for i in range(tab.table.rowCount())))


def test_a_new_name_with_the_same_recovery_file_keeps_the_view(qapp, tmp_path):
    tab = _tab()
    try:
        path = tmp_path / 'p' / '.symbol-draft.json'
        tab.set_recovery_path(path)
        _filter_and_sort(tab)
        tab.set_data('Renamed', _rows())
        assert _kept(tab), "set_data leaves the view to the recovery file"
        tab.set_recovery_path(path)
        assert _kept(tab)
    finally:
        tab.deleteLater()


def test_a_renamed_folder_with_its_project_id_keeps_the_view(qapp, tmp_path):
    """The folder moved with the rename: the project id beside the recovery file says it is the same project."""
    old = tmp_path / 'Alpha' / '.symbol-draft.json'
    old.parent.mkdir()
    SymbolTab.project_id_path(old).write_text('a' * 32, encoding='utf-8')
    tab = _tab('Alpha')
    try:
        tab.set_recovery_path(old)
        _filter_and_sort(tab)
        (tmp_path / 'Alpha').rename(tmp_path / 'Beta')
        tab.set_data('Beta', _rows())
        tab.set_recovery_path(tmp_path / 'Beta' / '.symbol-draft.json')
        assert _kept(tab)
    finally:
        tab.deleteLater()


def test_another_project_with_another_name_clears_the_view(qapp, tmp_path):
    """Negative: another folder, another name: cleared once its recovery file is bound."""
    tab = _tab()
    try:
        tab.set_recovery_path(tmp_path / 'a' / '.symbol-draft.json')
        _filter_and_sort(tab)
        tab.set_data('Other', _rows(('1', '2', '3'), prefix='P'))
        tab.set_recovery_path(tmp_path / 'b' / '.symbol-draft.json')
        assert _cleared(tab)
        assert tab.pin_table_order() == ['1', '2', '3']
    finally:
        tab.deleteLater()


def test_a_copied_folder_is_another_project(qapp, tmp_path):
    """Negative: both locations hold the same id (a copy, not a move): another project, the view is cleared."""
    first = tmp_path / 'Alpha' / '.symbol-draft.json'
    second = tmp_path / 'Beta' / '.symbol-draft.json'
    for path in (first, second):
        path.parent.mkdir()
        SymbolTab.project_id_path(path).write_text('b' * 32, encoding='utf-8')
    tab = _tab('Alpha')
    try:
        tab.set_recovery_path(first)
        _filter_and_sort(tab)
        tab.set_data('Beta', _rows())
        tab.set_recovery_path(second)
        assert _cleared(tab)
    finally:
        tab.deleteLater()


def test_another_project_with_the_same_name_clears_the_view(qapp, tmp_path):
    """Negative: the same component name in another folder is another project."""
    tab = _tab()
    try:
        tab.set_recovery_path(tmp_path / 'a' / '.symbol-draft.json')
        _filter_and_sort(tab)
        tab.set_data('Board', _rows(), force=True)
        assert _kept(tab)
        tab.set_recovery_path(tmp_path / 'b' / '.symbol-draft.json')
        assert _cleared(tab)
    finally:
        tab.deleteLater()


def test_a_new_name_bound_to_no_recovery_file_clears_the_view(qapp, tmp_path):
    """Negative: nothing confirms the identity (no file bound): the name decides, as without any file."""
    tab = _tab()
    try:
        tab.set_recovery_path(tmp_path / 'a' / '.symbol-draft.json')
        _filter_and_sort(tab)
        tab.set_data('Other', _rows())
        tab.set_recovery_path(None)
        assert _cleared(tab)
    finally:
        tab.deleteLater()


def test_a_new_name_without_any_recovery_file_clears_the_view_at_once(qapp):
    """Without a recovery file ever bound the name is the whole identity (C3-L3 kept)."""
    tab = _tab()
    try:
        _filter_and_sort(tab)
        tab.set_data('Other', _rows())
        assert _cleared(tab)
    finally:
        tab.deleteLater()


def test_renaming_the_open_project_keeps_the_pin_view(window, monkeypatch):
    """«Rinomina progetto…» in the window: the filter typed in the pin table survives the rename."""
    from kicadgen.gui import main_window as gui
    from kicadgen.gui.project_dialogs import OpenProjectDialog
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    (window._library_root() / "AlphaBoard").mkdir(parents=True)
    monkeypatch.setattr(OpenProjectDialog, "selected_name", lambda self: "AlphaBoard")
    monkeypatch.setattr(OpenProjectDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    window._open_project()
    monkeypatch.setattr(window, "_flush_project_config", lambda: None)
    window.pinout = [{"pin": str(n), "name": f"S{n}"} for n in range(1, 6)]
    window._refresh_symbol_tab()
    tab = window.symbol_tab
    tab.pin_filter.setText("S1")
    assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    assert tab.pin_filter.text() == "S1"
    assert tab._recovery_path == window._library_root() / "BetaBoard" / ".symbol-draft.json"


def test_the_import_filter_has_four_translations_with_the_same_patterns():
    """The filter is visible text: one catalog entry, the file patterns unchanged in every language.

    Red until the coordinator adds the entry to `i18n.DEFAULT_TRANSLATIONS`
    (fixers never edit the catalog).
    """
    import re
    from kicadgen.services.i18n import DEFAULT_TRANSLATIONS
    entry = DEFAULT_TRANSLATIONS.get('ui:' + PIN_CSV_IMPORT_FILTER_SOURCE)
    assert entry is not None and set(entry) >= {'it', 'en', 'fr', 'de'}
    patterns = re.findall(r'\(([^)]*)\)', PIN_CSV_IMPORT_FILTER_SOURCE)
    for language in ('it', 'en', 'fr', 'de'):
        assert re.findall(r'\(([^)]*)\)', entry[language]) == patterns
        # CONTRACT CHANGED 2026-11-21 (S3-F4): four entries, three separators.
        assert entry[language].count(';;') == 3
