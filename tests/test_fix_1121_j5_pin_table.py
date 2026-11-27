"""@brief Review 2026-11-21, S3-F2, S3-F3 and S3-F4: paste read literally only from the bad line, blanks after a quote, import filter.

S3-F2: one malformed line anywhere in a paste switched the WHOLE clipboard
to the literal reading. Positive: the well-quoted lines before it keep their
CSV reading, the bad line and the later ones are literal, and the status
line says from which line. Negative: a well-formed paste has no literal part
and no note.

S3-F3: `1,"VCC" ,input` was refused, and the message did not name the
quote. Positive: blanks after a closing quote are dropped (comma and tab
files). Negative: text after a closing quote (`"AB"C`) and a quote left open
are still refused, with the message that names the quote; an oversized cell
is refused with the generic message, not the quote one.

S3-F4: the import dialog preselected «CSV (*.csv)», hiding Excel's .txt.
Positive: the first (preselected) entry shows both; the other entries stay.
"""
from __future__ import annotations

import csv
import re

import pytest

from kicadgen.gui.symbol_pin_table import CsvFormatError, read_csv_text, split_tsv, split_tsv_reading
from kicadgen.gui.symbol_tab import (CSV_MALFORMED_SOURCE, CSV_UNPARSABLE_RECORD_SOURCE,
                                     PASTE_READ_LITERALLY_SOURCE, PIN_CSV_IMPORT_FILTER_SOURCE, SymbolTab)


def _tab(numbers=('1', '2', '3', '4')):
    """A symbol tab loaded with `numbers` as passive pins N1.. (confirmed types)."""
    tab = SymbolTab()
    tab.resize(1400, 800)
    rows = [{'pin': n, 'name': f'N{n}', 'electrical_type': 'passive', 'electrical_type_reviewed': True}
            for n in numbers]
    tab.set_data('Board', rows, pad_ids=list(numbers))
    return tab


def _names(tab):
    return [row['name'] for row in tab.draft_rows()]


# ── S3-F2: literal only from the failing line ───────────────────────────────

def test_lines_before_a_bad_line_keep_their_csv_reading():
    """Positive: a quoted multi-line cell and a doubled quote above an open quote are still unquoted."""
    text = 'pin\tname\n1\t"A\nB"\n2\t"G""ND"\n3\t"open\n4\tZ\n'
    lines, literal_from = split_tsv_reading(text)
    assert lines == [['pin', 'name'], ['1', 'A\nB'], ['2', 'G"ND'], ['3', '"open'], ['4', 'Z']]
    # Numbered as the spreadsheet rows (the multi-line cell is ONE line), as
    # the refused-line messages of a paste number them.
    assert literal_from == 4
    assert split_tsv(text) == lines


def test_a_bad_first_line_reads_everything_literally_as_before():
    """The earlier contract for a paste that is never CSV quoting holds: nothing swallowed, quotes kept."""
    assert split_tsv_reading('1\t"VCC\n2\tGND\n') == ([['1', '"VCC'], ['2', 'GND']], 1)


def test_a_well_formed_paste_has_no_literal_part():
    """Negative: correct quoting everywhere."""
    assert split_tsv_reading('1\t"A""B"\n2\t"x\ny"\n') == ([['1', 'A"B'], ['2', 'x\ny']], None)


def test_the_paste_says_from_which_line_it_was_read_literally(qapp):
    tab = _tab()
    try:
        assert tab.paste_pin_rows('pin\tname\n1\t"G""ND"\n2\t"open\n3\tC\n')
        assert _names(tab)[:3] == ['G"ND', '"open', 'C'], "line 2 unquoted, the rest literal"
        assert tab.tx(PASTE_READ_LITERALLY_SOURCE).format(line=3) in tab.status.text()
    finally:
        tab.deleteLater()


def test_a_well_formed_paste_carries_no_literal_note(qapp):
    """Negative: the note appears only when part of the text was read literally."""
    tab = _tab()
    try:
        assert tab.paste_pin_rows('pin\tname\n1\t"G""ND"\n2\tB\n')
        assert _names(tab)[:2] == ['G"ND', 'B']
        literal_head = tab.tx(PASTE_READ_LITERALLY_SOURCE).split('{line}')[0]
        assert literal_head not in tab.status.text()
    finally:
        tab.deleteLater()


# ── S3-F3: blanks after a closing quote ────────────────────────────────────

@pytest.mark.parametrize('text, expected', [
    ('1,"VCC" ,input\n', [['1', 'VCC', 'input']]),
    ('1,"VCC"  \n2,GND\n', [['1', 'VCC'], ['2', 'GND']]),
    ('pin\tname\n1\t"V,CC" \n', [['pin', 'name'], ['1', 'V,CC']]),
], ids=['before-comma', 'before-line-end', 'tab-file'])
def test_blanks_after_a_closing_quote_are_dropped(text, expected):
    assert read_csv_text(text) == expected


def test_blanks_after_a_closing_quote_are_dropped_in_a_paste_too():
    assert split_tsv_reading('1\t"VCC" \tinput\n') == ([['1', 'VCC', 'input']], None)


@pytest.mark.parametrize('text, line', [
    ('pin,name\n1,OK\n2,"AB"C\n', 3),
    ('pin,name\n1,"VCC" x\n', 2),
    ('pin,name\n1,"VCC\n2,GND\n', 2),
], ids=['text-after-quote', 'blank-then-text', 'quote-left-open'])
def test_a_real_quoting_defect_is_still_refused_and_named_as_such(qapp, tmp_path, text, line):
    """Negative: only blanks are tolerated; the message names the quote."""
    with pytest.raises(CsvFormatError) as caught:
        read_csv_text(text)
    assert caught.value.line == line and caught.value.quote
    tab = _tab()
    try:
        path = tmp_path / 'bad.csv'
        path.write_text(text, encoding='utf-8', newline='')
        assert not tab.import_pin_csv(path)
        assert tab.status.text() == tab.tx(CSV_MALFORMED_SOURCE).format(line=line)
        assert 'virgoletta' in CSV_MALFORMED_SOURCE
    finally:
        tab.deleteLater()


def test_an_oversized_cell_is_not_called_a_quote_defect(qapp, tmp_path):
    """Negative twin of the quote message: the generic one, with the «CSV UTF-8» remedy."""
    text = 'pin,name\n1,' + 'x' * (csv.field_size_limit() + 1) + '\n'
    with pytest.raises(CsvFormatError) as caught:
        read_csv_text(text)
    assert caught.value.line == 2 and not caught.value.quote
    tab = _tab()
    try:
        path = tmp_path / 'huge.csv'
        path.write_text(text, encoding='utf-8')
        assert not tab.import_pin_csv(path)
        assert tab.status.text() == tab.tx(CSV_UNPARSABLE_RECORD_SOURCE).format(line=2)
    finally:
        tab.deleteLater()


def test_the_scanner_reads_what_the_strict_csv_reader_reads_without_blanks():
    """Without the one tolerance, the reading is the standard strict reader's (cells and refusals)."""
    import io
    import random
    from kicadgen.gui.symbol_pin_table import _RecordError, _scan_records
    rng = random.Random(5)
    for delimiter in (',', ';', '\t'):
        alphabet = ['a', 'b', delimiter, '"', '\n', '\r\n', '\r', ',']
        for _ in range(3000):
            text = ''.join(rng.choice(alphabet) for _ in range(rng.randint(0, 14)))
            try:
                expected = list(csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True))
            except csv.Error:
                expected = 'refused'
            try:
                got = [cells for _line, cells in _scan_records(text, delimiter)]
            except _RecordError:
                got = 'refused'
            assert got == expected, repr(text)


# ── S3-F4: the preselected filter shows .csv and .txt ──────────────────────

def test_the_preselected_import_filter_shows_csv_and_text_files(qapp, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QFileDialog
    entries = PIN_CSV_IMPORT_FILTER_SOURCE.split(';;')
    assert re.findall(r'\(([^)]*)\)', PIN_CSV_IMPORT_FILTER_SOURCE) == ['*.csv *.txt', '*.csv', '*.txt', '*']
    assert entries[0].startswith('CSV / Testo')
    seen = []
    text_file = tmp_path / 'unicode.txt'
    text_file.write_bytes('pin\tname\r\n1\tVCC\r\n'.encode('utf-16'))

    def fake_open(parent, caption, directory, filters, *rest):
        # Without a selected filter, Qt preselects the FIRST entry.
        seen.append((filters, rest))
        return str(text_file), filters.split(';;')[0]
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', staticmethod(fake_open))
    tab = _tab()
    try:
        assert tab.import_pin_csv()
        assert seen == [(tab.tx(PIN_CSV_IMPORT_FILTER_SOURCE), ())]
        assert _names(tab)[0] == 'VCC'
    finally:
        tab.deleteLater()
