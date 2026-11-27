"""@brief The pin grid of the symbol tab: columns, sort keys, TSV/CSV text and the plan of a paste or import.

Qt-free except `ChoiceDelegate`. The symbol tab owns the table widget and the
draft; this module only says what each column holds, how a text pasted from a
spreadsheet or read from a CSV file maps onto the pins, and which cells are
refused, so the rules can be tested without a window.

Conventions (one for paste, CSV import, copy and CSV export):
- values travel as KiCad tokens (`power_in`, `inverted`, `positive`) and
  `yes`/`no` for the hidden flag, the same text in every interface
  language; a pasted or imported cell is also accepted as the label the
  combo shows (the Italian source or its translation), case-insensitive;
- an EMPTY cell leaves the value as it is (a sparse spreadsheet fills only
  what it has); the side and the stack are results of the layout and are
  never written from text;
- a line with an unrecognised value is refused as a whole and named, the
  other lines are applied;
- a cell a spreadsheet would run as a formula (first character in
  `FORMULA_TRIGGERS`) is written with a leading `'` by the CSV export, and
  that one `'` is taken off again by paste and import (`escape_cell`,
  `unescape_cell`): pin names may come from AI readings of untrusted PDFs.
  Copy puts the value itself on the clipboard (`clipboard_cell`, review H
  2026-11-19: a text target would keep the `'`);
- a cell holding a `"` or a line break travels CSV-quoted both ways
  (`records_text`, `split_tsv`, `read_csv_text`).
"""
from __future__ import annotations

import codecs
import csv
import io
import locale
import re
from dataclasses import dataclass, field
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox, QStyledItemDelegate

from ..generators.symbol import ELECTRICAL_TYPES, PIN_GRAPHIC_STYLES, PIN_RAILS, POWER_PIN_TYPES
from .pinout_dialog import pin_sort_key

#: Column indices of the pin grid, in display order.
(COLUMN_NUMBER, COLUMN_NAME, COLUMN_TYPE, COLUMN_STYLE, COLUMN_SIDE, COLUMN_HIDDEN, COLUMN_RAIL,
 COLUMN_STACK) = range(8)
#: Machine key of every column: the CSV header and the names a pasted header
#: row may use. English tokens, identical in every interface language.
COLUMN_KEYS = ('pin', 'name', 'electrical_type', 'graphic_style', 'side', 'hidden', 'rail', 'stack')
#: Italian source of every column header, shown translated.
COLUMN_SOURCES = ('Pin', 'Funzione', 'Tipo elettrico', 'Stile grafico', 'Lato', 'Nascosto',
                  'Polarità alimentazione', 'Pila')
#: Columns the user cannot type into: the pin number is the footprint pad,
#: the side and the stack are the result of the layout (drag the pin on the
#: canvas, «Impila i pin selezionati» (stack the selected pins)).
READ_ONLY_COLUMNS = frozenset({COLUMN_NUMBER, COLUMN_SIDE, COLUMN_STACK})
#: Keys a paste or an import may write, in column order.
WRITABLE_KEYS = ('name', 'electrical_type', 'graphic_style', 'hidden', 'rail')
#: Text written for «no declared rail»; accepted back, with the empty cell
#: meaning «leave it».
RAIL_NONE_TOKEN = 'none'
#: Texts accepted for the hidden flag (`yes`/`no` are what copy and export write).
HIDDEN_TRUE_TOKENS = ('yes', 'true', '1')
HIDDEN_FALSE_TOKENS = ('no', 'false', '0')
#: First characters that make a spreadsheet read a cell as a formula (OWASP
#: «CSV injection»): `=`, `+`, `-`, `@`, tab and carriage return.
FORMULA_TRIGGERS = ('=', '+', '-', '@', '\t', '\r')
#: The text marker a spreadsheet understands as «this cell is text».
TEXT_MARKER = "'"


def escape_cell(text) -> str:
    """@brief A cell as copy and export write it: a leading `'` when a spreadsheet would run it as a formula.

    @param text The cell value.
    @return The text, with `TEXT_MARKER` in front when it starts with one of
        `FORMULA_TRIGGERS`, or with `TEXT_MARKER` followed by a trigger or by
        another marker (so `unescape_cell` gives back exactly the value).
    @note A name such as «+5V» is therefore written «'+5V»: a spreadsheet
        opening the CSV may show the apostrophe; paste and import take it off.
    """
    text = str(text)
    if text[:1] in FORMULA_TRIGGERS or (text[:1] == TEXT_MARKER and text[1:2] in FORMULA_TRIGGERS + (TEXT_MARKER,)):
        return TEXT_MARKER + text
    return text


def clipboard_cell(text) -> str:
    """@brief A cell as Ctrl+C puts it on the clipboard: the value itself, formula triggers NOT escaped.

    @param text The cell value.
    @return The text unchanged, except a value that already starts with
        `TEXT_MARKER` followed by a trigger or another marker, which gets one
        more marker so that `unescape_cell` (run by every paste) gives back
        exactly the value.
    @note Trade-off chosen 2026-11-19 (review H): the clipboard goes to text
        targets (KiCad's pin grid, an editor, a chat), where «'+5V» is a wrong
        name, while a spreadsheet pasting a cell that starts with `=` is the
        user's own action on text they can see. The CSV FILE keeps
        `escape_cell`: opening a file runs no user review of its cells.
    """
    text = str(text)
    if text[:1] == TEXT_MARKER and text[1:2] and text[1:2] in FORMULA_TRIGGERS + (TEXT_MARKER,):
        return TEXT_MARKER + text
    return text


def unescape_cell(text) -> str:
    """@brief A pasted or imported cell without the one `'` that `escape_cell` adds.

    @param text The cell text.
    @return The text without its first character when that is `TEXT_MARKER`
        followed by one of `FORMULA_TRIGGERS` or by another marker; any
        other text unchanged (an apostrophe before a letter is kept).
    """
    text = str(text)
    if text[:1] == TEXT_MARKER and text[1:2] and text[1:2] in FORMULA_TRIGGERS + (TEXT_MARKER,):
        return text[1:]
    return text


def natural_key(text) -> tuple:
    """@brief Natural sort key of a cell text: «A2» before «A10», «2» before «10»; empty last.

    @param text The cell text.
    @return A key comparable with every other key of this function
        (`pinout_dialog.pin_sort_key`, the one rule of the pinout table).
    """
    return pin_sort_key({'pin': str(text)})


#: A line break of any convention, counted as ONE line (CRLF included).
_LINE_BREAK = re.compile(r'\r\n|\r|\n')


class _RecordError(Exception):
    """A record `_scan_records` cannot read; `line` is where the record STARTS, from 1.

    `quote` is True for a quoting defect (a quote left open, or text after a
    closing quote), False for a cell longer than the size limit.
    """

    def __init__(self, line: int, quote: bool):
        """@brief Keep the record's first line and the kind of defect.

        @param line Text line where the unreadable record starts, from 1.
        @param quote True for a quoting defect, False for an oversized cell.
        """
        super().__init__(line)
        self.line = line
        self.quote = quote


def _skip_break(text: str, index: int) -> int:
    """The index just past the line break that starts at `index` (CRLF is one break)."""
    return index + 2 if text.startswith('\r\n', index) else index + 1


def _scan_records(text: str, delimiter: str, size_limit: int | None = None):
    """Yield `(first_line, cells)` for each record of delimited text, read with RFC 4180 quoting.

    @param text The text; lines end with LF, CRLF or a lone CR.
    @param delimiter The cell separator (one character).
    @param size_limit Longest cell accepted, or None for no limit.
    @return A generator of `(first_line, cells)`: the text line, from 1,
        where the record starts, and its cells ([] for an empty line).
    @throws _RecordError At the first record that cannot be read: a quote
        left open (it would swallow the rest of the text), a closing quote
        followed by anything but blanks and then a delimiter or a line
        break (`"AB"C`), or a cell longer than `size_limit`.
    @note The same reading as `csv.reader(strict=True)` (an empty line is an
        empty record, a quote inside an unquoted cell is a character, a
        quoted cell may span lines and `""` is one quote), with ONE
        tolerance (review 2026-11-21, S3-F3): spaces and tabs (tabs only
        when they are not the delimiter) between a closing quote and the
        delimiter or the line end are dropped, so `1,"VCC" ,input` reads
        `VCC`, as a hand-edited file often has it. The standard reader
        cannot be told to accept them, hence this scanner.
    """
    length = len(text)
    blanks = ' \t'.replace(delimiter, '')
    stops = (delimiter, '\r', '\n')
    unquoted = re.compile('[^' + re.escape(delimiter) + '\r\n]*')
    index = 0
    line = 1
    while index < length:
        first = line
        cells = []
        if text[index] in '\r\n':
            # An empty line is an empty record, as `csv.reader` yields it.
            index = _skip_break(text, index)
            line += 1
            yield first, cells
            continue
        while True:
            if index < length and text[index] == '"':
                index += 1
                parts = []
                while True:
                    close = text.find('"', index)
                    if close < 0:
                        raise _RecordError(first, quote=True)
                    chunk = text[index:close]
                    line += len(_LINE_BREAK.findall(chunk))
                    parts.append(chunk)
                    if text.startswith('""', close):
                        parts.append('"')
                        index = close + 2
                        continue
                    index = close + 1
                    break
                cell = ''.join(parts)
                # The one tolerance: blanks after the closing quote.
                while index < length and text[index] in blanks:
                    index += 1
                if index < length and text[index] not in stops:
                    raise _RecordError(first, quote=True)
            else:
                end = unquoted.match(text, index).end()
                cell = text[index:end]
                index = end
            if size_limit is not None and len(cell) > size_limit:
                raise _RecordError(first, quote=False)
            cells.append(cell)
            if index < length and text[index] == delimiter:
                index += 1
                continue
            if index < length:
                index = _skip_break(text, index)
                line += 1
            break
        yield first, cells


def split_tsv_reading(text: str) -> tuple[list[list[str]], int | None]:
    """@brief The cells of pasted tab-separated text and the line from which it was read literally.

    @param text Clipboard text; lines end with LF, CRLF or CR, cells are
        separated by tabs, and a cell holding a `"`, a tab or a line break is
        quoted CSV-style (`"A""B"`), as Excel and `records_text` write it.
    @return (one list of cells per line, quoted cells unquoted, a quoted
        cell possibly spanning lines; the line of that list, from 1, from
        which the rest was read literally, or None when every record was CSV
        quoting). Lines are numbered as the refused-line messages of a paste
        number them (`plan_paste`): one per spreadsheet row, a quoted cell
        with line breaks counted once. Trailing lines whose cells are all
        blank are dropped, an empty line inside the text is one empty cell.
    @note A record that is NOT well-formed CSV quoting (a quote left open,
        such as `"VCC` copied from a plain editor, or text after a closing
        quote) and everything after it are read literally: tabs and line
        breaks split them and the quotes stay in the cells (R3-L3 of
        2026-11-21). The records BEFORE it keep their CSV reading (review
        2026-11-21, S3-F2: one bad line used to switch the whole paste to the
        literal reading, splitting well-quoted multi-line cells above it).
        The caller says it on the status line; a paste has no file to fix,
        so the text is never refused. Blanks after a closing quote are
        tolerated (`_scan_records`).
    """
    text = str(text).replace('\r\n', '\n').replace('\r', '\n')
    records = []
    literal_from = None
    try:
        for _first, cells in _scan_records(text, '\t'):
            records.append(cells)
    except _RecordError as exc:
        # From the failing record on, no quote has a meaning, so no line can
        # be swallowed and every cell is the text as copied.
        literal_from = len(records) + 1
        rest = text.split('\n')[exc.line - 1:]
        if text.endswith('\n'):
            rest.pop()
        records += [line.split('\t') for line in rest]
    lines = [line if line else [''] for line in records]
    while lines and not any(cell.strip() for cell in lines[-1]):
        lines.pop()
    return lines, literal_from


def split_tsv(text: str) -> list[list[str]]:
    """@brief The cells of tab-separated text, as a spreadsheet puts it on the clipboard.

    @param text Clipboard text (see `split_tsv_reading`).
    @return One list of cells per line (`split_tsv_reading` without the
        line from which the text was read literally).
    @note CONTRACT CHANGED 2026-11-19 (review D): the text used to be split
        on tabs and line breaks without reading the quotes, so Ctrl+C then
        Ctrl+V turned a name `A"B` into `"A""B"`.
    """
    return split_tsv_reading(text)[0]


def read_csv_text(text: str) -> list[list[str]]:
    """@brief The cells of a CSV file, with the delimiter a spreadsheet chose (comma, semicolon or tab).

    @param text File content (a UTF-8 BOM already removed by the reader).
    @return One list of cells per non-empty record.
    @throws CsvFormatError When the CSV reader cannot parse a record (the
        line is kept): the caller words it, never `csv.Error`'s English text.
    @note Spreadsheets in locales with a decimal comma write `;`, and
        Excel's «Testo Unicode» (UTF-16) writes tabs: the delimiter is
        sniffed from the first line among `,`, `;` and tab, and a comma is
        assumed when the sniffer cannot tell. The sniffer is a heuristic of
        the standard library: a header-less file whose first line holds a
        name with a comma between tab-separated cells may be read as
        comma-separated (the header line «Esporta CSV…» writes avoids it).
    @note A line ended by a lone CR (an old Mac file) is a line, not a
        «new-line character seen in unquoted field» error (review
        2026-11-21, C3-L2).
    @note Read STRICTLY (R3-L3 of 2026-11-21) by `_scan_records`: a quote
        left open or text after a closing quote raises `CsvFormatError`
        (`quote` True) with the line where that record STARTS, instead of
        one cell swallowing the rest of the file; a cell longer than
        `csv.field_size_limit()` raises it with `quote` False. A quoted cell
        spanning lines, as Excel writes a name with a line break, still
        reads, and blanks between a closing quote and the delimiter are
        dropped (`1,"VCC" ,input`, review 2026-11-21, S3-F3).
    """
    first = re.split(r'\r\n|\r|\n', text, maxsplit=1)[0]
    try:
        dialect = csv.Sniffer().sniff(first, delimiters=',;\t')
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ','
    # Strict: a quote left open, or text after a closing quote, is an error.
    # The lenient reader swallowed the rest of the file into one cell
    # (`1,"VCC` then every later line) and the import said it succeeded
    # with pin 1 renamed to several lines (R3-L3 of 2026-11-21). A
    # well-formed quoted cell spanning lines still reads, and blanks after a
    # closing quote are dropped (S3-F3). The error names the line the record
    # STARTS on: for a quote left open the end of the file is far from the
    # quote to fix. The standard reader's cell size limit is kept.
    records = []
    try:
        for _first, record in _scan_records(text, delimiter, csv.field_size_limit()):
            if any(c.strip() for c in record):
                records.append(record)
    except _RecordError as exc:
        raise CsvFormatError(exc.line, quote=exc.quote) from exc
    return records


class CsvFormatError(csv.Error):
    """@brief A CSV record the reader cannot parse; `line` is the file line where that record starts, from 1.

    @note A subclass of `csv.Error`, so a caller that caught that keeps
        catching it; the symbol tab recognises it by its type and shows its
        own translated message with the «CSV UTF-8» remedy (review
        2026-11-21, C3-L2: the English text of `csv.Error` reached the
        status line). `quote` tells a quoting defect (a quote left open or
        followed by text), which the message names (S3-F3), from a cell
        longer than the CSV size limit.
    """

    def __init__(self, line: int, quote: bool = True):
        """@brief Keep the line and the kind of defect.

        @param line File line where the unreadable record starts, from 1.
        @param quote True for a quoting defect, False for an oversized cell.
        """
        super().__init__(f'the CSV file cannot be parsed at line {line}')
        self.line = line
        self.quote = quote


class CsvEncodingError(ValueError):
    """@brief A CSV file that is neither UTF-8 nor in the fallback code page: the user must save it as «CSV UTF-8»."""


class CsvDamagedUtf8Error(CsvEncodingError):
    """@brief A CSV file written in UTF-8 that holds bytes UTF-8 cannot decode: refused, never read in a code page.

    @param line Line of the first undecodable byte, from 1.
    @param position Position of that byte in the file, from 1 (a BOM counted).
    """

    def __init__(self, line: int, position: int):
        """@brief Keep where the first bad byte is.

        @param line Line of the first undecodable byte, from 1.
        @param position Position of that byte in the file, from 1.
        """
        super().__init__(f'the CSV file is UTF-8 with an invalid byte at line {line}, byte {position}')
        self.line = line
        self.position = position


def system_ansi_encoding() -> str | None:
    """@brief The code page Windows programs use for «ANSI» text files, or None when it is UTF-8.

    @return The codec name (e.g. `cp1252` on a Western-European Windows), or
        None when the system encoding is UTF-8 (other systems, Python's UTF-8
        mode), where a fallback would decode nothing new.
    @note Excel's plain «CSV (delimitato dal separatore di elenco)» is written
        in this code page of the machine that saved it; «CSV UTF-8» is UTF-8.
    """
    try:
        encoding = locale.getencoding()
    except AttributeError:  # Python before 3.11
        encoding = locale.getpreferredencoding(False)
    try:
        return None if codecs.lookup(encoding).name == 'utf-8' else encoding
    except LookupError:
        return None


def _damaged_utf8(data: bytes) -> tuple[int, int] | None:
    """(line, position) from 1 of the first bad byte when `data` is UTF-8 text with some undecodable bytes, else None.

    Called only for bytes that strict UTF-8 refused. The criterion is
    structural: in a single-byte code page (Excel's ANSI «CSV») a
    non-ASCII letter is ONE byte followed by ASCII, which almost never
    forms a valid UTF-8 multi-byte sequence (a lead byte 0xC2-0xF4 followed
    by the right number of continuation bytes 0x80-0xBF), while a UTF-8
    file is made of them. So the bytes are counted after a lenient decode
    (`surrogateescape`: each undecodable byte becomes one marker): the file
    is UTF-8 with damage when it starts with the UTF-8 BOM, or when its
    valid multi-byte characters are at least as many as its undecodable
    bytes. The tie counts as damage on purpose: a refusal names its remedy
    («CSV UTF-8»), while reading UTF-8 in a code page silently turns every
    accented letter into two wrong ones. A code-page file with as many
    chance UTF-8 pairs (mojibake such as «Ã©») as genuine accented letters
    would be refused too, with the same remedy.
    """
    bom = data.startswith(codecs.BOM_UTF8)
    body = data[len(codecs.BOM_UTF8):] if bom else data
    text = body.decode('utf-8', errors='surrogateescape')
    invalid = sum(1 for char in text if '\udc80' <= char <= '\udcff')
    valid = sum(1 for char in text if char > '\x7f' and not '\udc80' <= char <= '\udcff')
    if not invalid or not (bom or valid >= invalid):
        return None
    try:
        body.decode('utf-8')
    except UnicodeDecodeError as exc:
        offset = exc.start + (len(codecs.BOM_UTF8) if bom else 0)
    else:  # pragma: no cover - `invalid` > 0 means strict decoding fails
        return None
    return data[:offset].count(b'\n') + 1, offset + 1


#: Byte-order marks of the Unicode encodings other than UTF-8 that a
#: spreadsheet or an editor writes, with the codec that decodes the file
#: (mark included): Excel's «Testo Unicode» (Unicode text) is UTF-16 LE
#: with its mark. UTF-32 LE comes before UTF-16 LE because its mark starts
#: with the UTF-16 LE one. The same table as `app_paths._ENV_BOMS` (the
#: .env reader); the UTF-8 mark is handled by the UTF-8 path, which also
#: tells a damaged UTF-8 file (`_damaged_utf8`).
_UNICODE_BOMS = (
    (codecs.BOM_UTF32_LE, 'utf-32'),
    (codecs.BOM_UTF32_BE, 'utf-32'),
    (codecs.BOM_UTF16_LE, 'utf-16'),
    (codecs.BOM_UTF16_BE, 'utf-16'),
)


def decode_csv_bytes(data: bytes, fallback: str | None) -> tuple[str, str | None]:
    """@brief The text of a CSV file: by its UTF-16/UTF-32 mark, else UTF-8 (BOM allowed), else the fallback code page.

    @param data The file content.
    @param fallback Codec tried when the bytes are not UTF-8 (`system_ansi_encoding`), or None.
    @return (text, encoding used when it was the fallback, else None).
    @throws CsvDamagedUtf8Error When the file is UTF-8 with some bytes that
        do not decode (`_damaged_utf8`): it is refused with the position of
        the first one, never read in the code page.
    @throws CsvEncodingError When neither decodes the bytes, when a file
        marked UTF-16/UTF-32 does not decode in that encoding, or when the
        decoded text holds a NUL character, which no CSV text contains: that
        is the shape of a UTF-16 file saved without its mark, whose ASCII
        would otherwise decode into cells full of NULs.
    @note A file with a UTF-16 or UTF-32 mark says what it is and is decoded
        so (review 2026-11-21, C3-L2: Excel's «Testo Unicode» was read in the
        code page and the CSV reader's English error reached the status
        line); it is Unicode, so no fallback is reported.
    @note UTF-8 is tried first among the unmarked files because a file that
        decodes as UTF-8 almost never is ANSI text by chance, while every
        code page decodes almost any bytes: the fallback is declared by the
        system, not guessed, and the caller tells the user it was used (a
        file saved on a machine with another code page would show wrong
        accented letters).
    @note CONTRACT CHANGED 2026-11-19 (review G): a UTF-8 file with one bad
        byte used to fall back to the code page, which turned every correct
        accented letter of the file into two wrong ones.
    """
    text, used = _decoded_csv_bytes(data, fallback)
    if '\x00' in text:
        raise CsvEncodingError('the CSV file holds NUL characters (UTF-16 saved without its mark?)')
    return text, used


def _decoded_csv_bytes(data: bytes, fallback: str | None) -> tuple[str, str | None]:
    """The decoding of `decode_csv_bytes` before its NUL check: (text, fallback used or None)."""
    for bom, codec in _UNICODE_BOMS:
        if data.startswith(bom):
            try:
                return data.decode(codec), None
            except UnicodeDecodeError as exc:
                raise CsvEncodingError(f'the CSV file is marked {codec} but does not decode ({exc.reason})') from exc
    try:
        return data.decode('utf-8-sig'), None
    except UnicodeDecodeError:
        pass
    damage = _damaged_utf8(data)
    if damage is not None:
        raise CsvDamagedUtf8Error(*damage)
    if fallback:
        try:
            return data.decode(fallback), fallback
        except (UnicodeDecodeError, LookupError):
            pass
    raise CsvEncodingError('the CSV file is not UTF-8' + (f' nor {fallback}' if fallback else ''))


def read_csv_file(path) -> tuple[list[list[str]], str | None]:
    """@brief The cells of a CSV file on disk, decoded by `decode_csv_bytes` with the system's ANSI fallback.

    @param path The file.
    @return (one list of cells per non-empty record, fallback encoding used or None).
    @throws OSError When the file cannot be read (missing, locked by another program).
    @throws CsvEncodingError When the bytes are neither marked UTF-16/UTF-32,
        UTF-8 nor the system code page, or hold NUL characters;
        `CsvDamagedUtf8Error` (a subclass) when they are UTF-8 with some
        bytes that do not decode.
    @throws CsvFormatError (a `csv.Error`) For a record the CSV reader
        cannot parse, with its line; never a bare `csv.Error`.
    """
    text, fallback = decode_csv_bytes(Path(path).read_bytes(), system_ansi_encoding())
    return read_csv_text(text), fallback


def records_text(records, *, delimiter: str, header: bool, escape=escape_cell) -> str:
    """@brief Rows of the grid as delimited text, the form copy and export write.

    @param records One sequence of cell texts per pin, in `COLUMN_KEYS` order.
    @param delimiter `\\t` for the clipboard, `,` for a CSV file.
    @param header True writes `COLUMN_KEYS` as the first line.
    @param escape Function applied to every cell: `escape_cell` (default, the
        CSV file: none is a live formula) or `clipboard_cell` (Ctrl+C).
    @return The text, lines ended by `\\n` (CSV quoting where a cell needs
        it: a `"`, the delimiter or a line break, read back by `split_tsv`
        and `read_csv_text`).
    """
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter, lineterminator='\n',
                        quoting=csv.QUOTE_MINIMAL)
    if header:
        writer.writerow(COLUMN_KEYS)
    for record in records:
        writer.writerow([escape(cell) for cell in record])
    return stream.getvalue()


def vocabulary(labels: dict, translate) -> dict:
    """@brief {casefolded accepted text: token} for one choice column.

    @param labels {token: Italian source label} of the column.
    @param translate Translation of a source label into the interface language.
    @return Every token, every source label and every translated label,
        casefolded and stripped, mapped to its token.
    """
    accepted = {}
    for token, source in labels.items():
        for text in (token, source, translate(source)):
            if isinstance(text, str) and text.strip():
                accepted.setdefault(text.strip().casefold(), token)
    return accepted


@dataclass
class PastePlan:
    """@brief What a paste or an import would change, and what it refuses.

    @param changes [(pin number, {key: value})] in the order of the lines;
        keys from `WRITABLE_KEYS`, values already validated (tokens, bool).
    @param refused [(line number from 1, pin number or '', column source,
        cell text)] of the lines refused as a whole.
    @param ignored Lines beyond the rows that could receive them.
    @param by_number True when the lines named their pins (a pin column
        found by its header, a paste starting in the pin column, lines in
        the full form copy writes, or an import).
    @param change_lines Line number (from 1) of each entry of `changes`, in
        the same order: what a caller names when it drops a change.
    """
    changes: list = field(default_factory=list)
    refused: list = field(default_factory=list)
    ignored: int = 0
    by_number: bool = False
    change_lines: list = field(default_factory=list)
    #: Header cells (as written) naming a column an earlier cell already
    #: named: their values were not used (`_header_columns`).
    duplicate_columns: list = field(default_factory=list)


def header_word(text: str) -> str:
    """@brief The comparable form of a header cell or a header word: one spelling for what reads the same.

    @param text A cell or a catalogue word.
    @return NFC-normalised, apostrophe variants folded to «'», trimmed and
        casefolded: an ASCII apostrophe, a typographic one or a macOS
        decomposed «ô» name the same column (review of 2026-11-20, finding 3).
    """
    import unicodedata
    normal = unicodedata.normalize('NFC', str(text))
    for variant in ('’', '‘', 'ʼ', '´', '`'):
        normal = normal.replace(variant, "'")
    return normal.strip().casefold()


def _header_columns(cells, header_names: dict) -> list | None:
    """The column keys of a header line, or None when the line is not a header.

    A line is a header when every non-empty cell is a column key or a
    column label (`header_names`, compared through `header_word`) and it
    names at least two columns: one word alone could be a pin name. A
    column named twice (e.g. «Name» and «Function», both the name column)
    keeps its FIRST cell; the later ones map to nothing and are reported
    by `PastePlan.duplicate_columns` (review of 2026-11-20: the last cell
    silently overwrote the pin names with a datasheet's description).
    """
    keys = []
    seen = set()
    for cell in cells:
        text = header_word(cell)
        if not text:
            keys.append(None)
            continue
        key = header_names.get(text)
        if key is None:
            return None
        if key in seen:
            keys.append(_DUPLICATE_COLUMN)
            continue
        seen.add(key)
        keys.append(key)
    return keys if sum(key not in (None, _DUPLICATE_COLUMN) for key in keys) >= 2 else None


#: Marker of a header cell naming a column an earlier cell already named.
_DUPLICATE_COLUMN = object()


def paste_names_pins(lines, start_column: int) -> bool:
    """@brief Whether headerless lines name their pins in their first cell, judged by the text's SHAPE only.

    @param lines Lists of cell texts, without a header line.
    @param start_column The column the paste starts in.
    @return True when the paste starts in the pin column (`COLUMN_NUMBER`)
        with lines of more than one cell (the first cell lands in the pin
        column, the others in the columns after it), or when EVERY line has
        exactly one cell per column of the grid (the form
        `SymbolTab.copy_pin_rows` writes, which cannot fit from any later
        column); False otherwise.
    @note The VALUES are never consulted: on a connector whose pins are
        named «1».. «4», a pasted column of names or types that happen to be
        pin numbers must not be taken for pin numbers. A single column
        pasted in the pin column goes to the names: the pin column is read
        only, so a single column there could write nothing (and a click on a
        pin-number cell, the usual way to pick a row, makes it current).
    """
    if not lines:
        return False
    if all(len(line) == len(COLUMN_KEYS) for line in lines):
        return True
    return start_column == COLUMN_NUMBER and max(len(line) for line in lines) > 1


def plan_paste(lines, numbers, targets, start_column: int, choices: dict, header_names: dict,
               types: dict, *, require_pin: bool = False) -> PastePlan:
    """@brief Map lines of cells onto pins and validate every cell.

    @param lines Lists of cell texts (`split_tsv`, `read_csv_text`); a cell
        is read through `unescape_cell` first.
    @param numbers Every pin number of the symbol (strings).
    @param targets Pin numbers that receive lines in order when the lines do
        not name their pins: the selected rows, or the visible rows from the
        current one down (the caller decides).
    @param start_column Column the paste starts in: the current column.
    @param choices {key: vocabulary} for `electrical_type`, `graphic_style`
        and `rail` (`vocabulary`).
    @param header_names {casefolded key or label: key} accepted in a header line.
    @param types {pin number: current electrical type}: a rail is accepted
        only for a power pin, after the type of the same line.
    @param require_pin True for a CSV import: every headerless line names
        its pin in its first cell, whatever its shape.
    @return The `PastePlan`.
    @note How the pins are found, decided by the STRUCTURE of the text,
        never by a name or by values that look like pin numbers: (1) a first
        line that is a header (every cell a column name) maps the columns by
        name, and a `pin` column names the pins; (2) otherwise, for an
        import or when `paste_names_pins` says so, the lines follow the
        grid's own column order and name their pins (a pin the symbol does
        not have is refused by line); (3) otherwise the cells start at
        `start_column` (at least `COLUMN_NAME`) and the lines go to
        `targets` in order. CONTRACT CHANGED 2026-11-19 (review finding 2):
        rule (2) used to fire whenever every first cell equalled a pin
        number, so names «2», «1»… pasted into the names of a connector
        whose pins are numbered alike were taken for pin numbers.
    """
    plan = PastePlan()
    known = {str(number).strip() for number in numbers}
    lines = [[unescape_cell(cell) for cell in line] for line in lines]
    first_line = 1
    columns = _header_columns(lines[0], header_names) if lines else None
    if columns is not None:
        plan.duplicate_columns = [lines[0][index].strip() for index, key in enumerate(columns)
                                  if key is _DUPLICATE_COLUMN]
        columns = [None if key is _DUPLICATE_COLUMN else key for key in columns]
        lines, first_line = lines[1:], 2
        plan.by_number = 'pin' in columns
    elif lines and (require_pin or paste_names_pins(lines, start_column)):
        columns, plan.by_number = list(COLUMN_KEYS), True
    else:
        columns = list(COLUMN_KEYS[max(COLUMN_NAME, start_column):])
    targets = list(targets)
    for offset, cells in enumerate(lines):
        line_number = first_line + offset
        mapped = {key: cells[index] for index, key in enumerate(columns) if key is not None and index < len(cells)}
        if plan.by_number:
            number = mapped.get('pin', '').strip()
            if number not in known:
                plan.refused.append((line_number, number, COLUMN_SOURCES[COLUMN_NUMBER], number))
                continue
        else:
            if offset >= len(targets):
                plan.ignored += 1
                continue
            number = str(targets[offset])
        values, refusal = {}, None
        kind = types.get(number)
        for key in WRITABLE_KEYS:
            text = mapped.get(key)
            if text is None or not text.strip():
                continue
            source = COLUMN_SOURCES[COLUMN_KEYS.index(key)]
            if key == 'name':
                values['name'] = text.strip()
            elif key == 'hidden':
                folded = text.strip().casefold()
                if folded in HIDDEN_TRUE_TOKENS or folded in HIDDEN_FALSE_TOKENS:
                    values['hidden'] = folded in HIDDEN_TRUE_TOKENS
                else:
                    refusal = (line_number, number, source, text.strip())
            else:
                token = choices[key].get(text.strip().casefold())
                if token is None:
                    refusal = (line_number, number, source, text.strip())
                elif key == 'electrical_type':
                    values[key] = kind = token
                elif key == 'rail':
                    if token == RAIL_NONE_TOKEN or token == '':
                        values['rail'] = ''
                    elif kind in POWER_PIN_TYPES:
                        values['rail'] = token
                    else:
                        # A rail means something only for a supply pin.
                        refusal = (line_number, number, source, text.strip())
                else:
                    values[key] = token
            if refusal is not None:
                break
        if refusal is not None:
            plan.refused.append(refusal)
            continue
        if values:
            plan.changes.append((number, values))
            plan.change_lines.append(line_number)
    return plan


def accepted_tokens() -> dict:
    """@brief The tokens each choice column accepts, for documentation and tests.

    @return {key: tuple of tokens}: KiCad's electrical types and graphic
        styles, the rails plus `RAIL_NONE_TOKEN`.
    """
    return {'electrical_type': ELECTRICAL_TYPES, 'graphic_style': PIN_GRAPHIC_STYLES,
            'rail': PIN_RAILS + (RAIL_NONE_TOKEN,)}


class ChoiceDelegate(QStyledItemDelegate):
    """@brief A combo editor for a cell holding a token in `Qt.ItemDataRole.UserRole`.

    @param choices Callable (row) -> [(label, token)] of the entries to offer.
    @param parent Qt parent (the table).
    @note A pick commits at once (no second click elsewhere): the table's
        `itemChanged` then carries the edit to the draft, one undo step.
    """

    def __init__(self, choices, parent=None):
        """@brief Keep the source of the entries.

        @param choices Callable (row) -> [(label, token)].
        @param parent Qt parent.
        """
        super().__init__(parent)
        self._choices = choices

    def createEditor(self, parent, option, index):
        """@brief A combo with the entries of the row, committing on the first pick.

        @param parent The editor's parent widget.
        @param option Style options (unused).
        @param index Model index of the cell.
        @return The combo editor.
        """
        combo = QComboBox(parent)
        for label, token in self._choices(index.row()):
            combo.addItem(label, token)
        combo.activated.connect(lambda _i, editor=combo: (self.commitData.emit(editor),
                                                           self.closeEditor.emit(editor)))
        return combo

    def setEditorData(self, editor, index):
        """@brief Select the entry of the cell's token.

        @param editor The combo.
        @param index Model index of the cell.
        """
        found = editor.findData(index.data(Qt.ItemDataRole.UserRole))
        editor.setCurrentIndex(max(0, found))

    def setModelData(self, editor, model, index):
        """@brief Store the chosen token in the cell (the display text follows the draft).

        @param editor The combo.
        @param model The table's model.
        @param index Model index of the cell.
        """
        token = editor.currentData()
        if token != index.data(Qt.ItemDataRole.UserRole):
            model.setData(index, token, Qt.ItemDataRole.UserRole)
