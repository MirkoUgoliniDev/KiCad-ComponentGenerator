"""@brief The user's own fields of the symbol (item 15, 2026-11-19): writer, rows, KLC checks, editor.

Every rule has a positive and a negative case that differ for a structural
reason: a field present or absent, a name KiCad reserves or not, a name
repeated or unique, a value empty or filled.
"""
import hashlib
import shutil
import subprocess

import pytest

from kicadgen.generators.symbol import (SYMBOL_FIELDS_KEY, SymbolError, SymbolField, SymbolMetadata, SymbolPin,
                                        custom_field_positions, field_name_problem, layout_symbol,
                                        serialize_symbol, symbol_fields, validate_symbol_fields)
from kicadgen.generators.symbol_glyphs import parse_sexpr
from kicadgen.services import klc_checks

PINS = [SymbolPin('1', 'VCC', 'power_in'), SymbolPin('2', 'GND', 'power_in', 'right'),
        SymbolPin('3', 'IO "x"', 'bidirectional', graphic_style='inverted'), SymbolPin('A10', '~', 'passive', 'top')]


def _texts(**extra):
    """The three symbols whose digest was pinned before fields existed."""
    return [
        serialize_symbol('Part', PINS, **extra),
        serialize_symbol('Part_2', PINS, footprint='Lib:Fp', metadata=SymbolMetadata(
            'K', 'A "quoted" desc', 'relay coil', 'https://x/y.pdf', 'Fp*'), **extra),
        serialize_symbol('P3', PINS, pin_names_hidden=True, properties={'Value': (0.0, 10.16)}, **extra),
    ]


#: SHA-256 of `_texts()` joined by NUL: a symbol without user fields stays
#: byte-identical to what the writer produced before the `fields` parameter.
#: CONTRACT CHANGED 2026-11-19 (review B): «P3» hides its pin names, and an
#: automatic body with hidden names is again the one of commit 841e03f
#: (20.32 x 10.16 mm here) instead of the pin counts' 10.16 x 10.16 mm. The
#: digest pinned before fields existed is still reproduced with that compact
#: body given explicitly (`DIGEST_BEFORE_REVIEW_B`, test below), so the only
#: change is the body of P3; the other two symbols are untouched.
DIGEST_WITHOUT_FIELDS = 'e688be540e122d5bec0906f34e021524c1c8a6aa680b2bbfeda74416453c4644'
#: The digest pinned on 2026-11-19 before the `fields` parameter existed,
#: when an automatic body with hidden names was sized from the pin counts.
DIGEST_BEFORE_REVIEW_B = '5214f89182bd006b08659137afa7932daaf8027e4c124eae9a984c613d7cd5c6'


def _digest(texts):
    return hashlib.sha256('\x00'.join(texts).encode('utf-8')).hexdigest()


def _properties(text):
    """[(name, value, hidden)] of the properties of the one symbol in `text`, in file order."""
    tree = parse_sexpr(text)
    library = next(form for form in tree if isinstance(form, list) and form[0] == 'kicad_symbol_lib')
    symbol = next(form for form in library if isinstance(form, list) and form and form[0] == 'symbol')
    result = []
    for item in symbol:
        if isinstance(item, list) and item and item[0] == 'property':
            hidden = any(isinstance(sub, list) and sub[:2] == ['hide', 'yes'] for sub in item)
            at = next(sub for sub in item if isinstance(sub, list) and sub and sub[0] == 'at')
            result.append((item[1], item[2], hidden, (float(at[1]), float(at[2]))))
    return result


# ── writer ───────────────────────────────────────────────────────────────────

def test_a_symbol_without_fields_is_byte_identical_to_before():
    assert _digest(_texts()) == DIGEST_WITHOUT_FIELDS
    assert _digest(_texts(fields=())) == DIGEST_WITHOUT_FIELDS
    assert _digest(_texts(fields=None)) == DIGEST_WITHOUT_FIELDS


def test_the_digest_changed_only_through_the_hidden_names_body():
    """Review B: with the compact body of the pin counts given EXPLICITLY to P3, the texts are the ones the
    old digest pinned; with the automatic body they are not (negative twin), so nothing else changed."""
    texts = _texts()
    compact = serialize_symbol('P3', PINS, pin_names_hidden=True, properties={'Value': (0.0, 10.16)},
                               body=[10.16, 10.16])
    assert _digest(texts[:2] + [compact]) == DIGEST_BEFORE_REVIEW_B
    assert _digest(texts) != DIGEST_BEFORE_REVIEW_B
    assert layout_symbol(PINS, names_hidden=True).width == 20.32


def test_fields_are_written_after_the_standard_ones_in_order_hidden_by_default():
    fields = [SymbolField('MPN', 'ABC-1'), SymbolField('Supplier PN', 'x "y" \\ z', True), SymbolField('LCSC', '')]
    text = serialize_symbol('Part', PINS, fields=fields)
    props = _properties(text)
    names = [name for name, *_rest in props]
    assert names[:5] == ['Reference', 'Value', 'Footprint', 'Datasheet', 'Description']
    assert names[5:] == ['MPN', 'Supplier PN', 'LCSC'], 'in the order given, after the standard ones'
    by_name = {name: (value, hidden, at) for name, value, hidden, at in props}
    assert by_name['MPN'][:2] == ('ABC-1', True)
    # Escaped like the other properties: quotes and backslashes survive the round trip.
    assert by_name['Supplier PN'][:2] == ('x "y" \\ z', False)
    assert by_name['LCSC'][:2] == ('', True)
    # Negative twin of the position: a hidden field sits at the origin, a
    # visible one above the Reference, on the 1.27 mm grid.
    assert by_name['MPN'][2] == (0.0, 0.0)
    layout = layout_symbol(PINS)
    reference_y = next(at for name, _v, _h, at in props if name == 'Reference')[1]
    assert by_name['Supplier PN'][2][1] > reference_y
    assert by_name['Supplier PN'][2] == custom_field_positions(layout, fields)[1]
    assert abs(by_name['Supplier PN'][2][1] / 1.27 - round(by_name['Supplier PN'][2][1] / 1.27)) < 1e-6


@pytest.mark.parametrize('name, problem', [
    ('', 'empty'), ('   ', 'empty'), ('Value', 'reserved'), ('value', 'reserved'), ('DATASHEET', 'reserved'),
    ('ki_keywords', 'reserved'), ('KI_custom', 'reserved'), ('${X}', 'variable'), ('A\tB', 'control'),
])
def test_illegal_names_are_refused_by_the_writer(name, problem):
    assert field_name_problem(name) == problem
    with pytest.raises(SymbolError):
        serialize_symbol('Part', PINS, fields=[SymbolField(name, 'v')])


@pytest.mark.parametrize('name', ['MPN', 'Supplier PN', 'A:B', '{X}', '$X', '100%', 'Valuex', 'kicad_note'])
def test_legal_names_kicad_keeps_are_written(name):
    """Negative twin: names kicad-cli 10 keeps as written (2026-11-19) are accepted."""
    assert field_name_problem(name) is None
    text = serialize_symbol('Part', PINS, fields=[SymbolField(name, 'v')])
    assert (name, 'v') in [(n, v) for n, v, *_rest in _properties(text)]


def test_a_repeated_name_is_refused_and_a_different_one_is_not():
    assert field_name_problem('mpn', ['MPN']) == 'duplicate'
    with pytest.raises(SymbolError):
        validate_symbol_fields([SymbolField('MPN', 'a'), SymbolField('mpn', 'b')])
    # Negative: two different names.
    assert len(validate_symbol_fields([SymbolField('MPN', 'a'), SymbolField('Manufacturer', 'b')])) == 2


def test_a_value_with_a_control_character_is_refused():
    with pytest.raises(SymbolError):
        serialize_symbol('Part', PINS, fields=[SymbolField('MPN', 'a\nb')])
    assert serialize_symbol('Part', PINS, fields=[SymbolField('MPN', 'a b')])


# ── rows ─────────────────────────────────────────────────────────────────────

def test_rows_carry_the_fields_and_a_row_without_the_key_does_not_cancel_them():
    stored = [{'name': 'MPN', 'value': 'X', 'visible': True}]
    rows = [{'pin': '1', SYMBOL_FIELDS_KEY: stored}, {'pin': '2'}]
    assert symbol_fields(rows) == (SymbolField('MPN', 'X', True),)
    assert symbol_fields([{'pin': '1'}]) == ()
    # Negative: two rows that disagree are refused, never merged.
    with pytest.raises(SymbolError):
        symbol_fields([{'pin': '1', SYMBOL_FIELDS_KEY: stored}, {'pin': '2', SYMBOL_FIELDS_KEY: []}])
    with pytest.raises(SymbolError):
        symbol_fields([{'pin': '1', SYMBOL_FIELDS_KEY: [{'name': 3}]}])


# ── KLC checks ───────────────────────────────────────────────────────────────

def test_klc_warns_on_an_empty_user_field_and_not_on_a_filled_one():
    empty = serialize_symbol('Part', PINS, fields=[SymbolField('MPN', '')])
    codes = [(f.code, f.severity) for f in klc_checks.check_symbol_text(empty)]
    assert ('field_empty', 'warning') in codes
    filled = serialize_symbol('Part', PINS, fields=[SymbolField('MPN', 'X')])
    assert 'field_empty' not in [f.code for f in klc_checks.check_symbol_text(filled)]
    # The standard properties left empty (Footprint, Datasheet) are the metadata checks' business.
    assert 'field_empty' not in [f.code for f in klc_checks.check_symbol_text(serialize_symbol('Part', PINS))]


def test_klc_reports_a_repeated_field_name_as_an_error():
    text = serialize_symbol('Part', PINS, fields=[SymbolField('MPN', 'a')])
    line = next(line for line in text.splitlines() if '(property "MPN"' in line)
    doubled = text.replace(line, line + '\n' + line.replace('"MPN"', '"mpn"'))
    findings = [(f.code, f.severity) for f in klc_checks.check_symbol_text(doubled)]
    assert ('field_duplicate', 'error') in findings
    assert 'field_duplicate' not in [f.code for f in klc_checks.check_symbol_text(text)]
    assert klc_checks.fix_hint('field_duplicate') and klc_checks.fix_hint('field_empty')


# ── KiCad itself, when installed ─────────────────────────────────────────────

def _kicad_cli():
    from kicadgen.services.system_dependencies import find_kicad_cli
    cli = find_kicad_cli()
    return str(cli) if cli else shutil.which('kicad-cli')


def test_kicad_cli_exports_a_symbol_with_fields_and_refuses_a_malformed_one(tmp_path):
    """Read-only check with kicad-cli; skipped where KiCad is not installed (GitHub runner)."""
    cli = _kicad_cli()
    if not cli:
        pytest.skip('kicad-cli not installed')
    fields = [SymbolField('MPN', 'ABC-1'), SymbolField('Supplier PN', 'x "y"', True), SymbolField('LCSC', '')]
    good = tmp_path / 'good.kicad_sym'
    good.write_text(serialize_symbol('Part', PINS, fields=fields), encoding='utf-8', newline='\n')
    run = subprocess.run([cli, 'sym', 'export', 'svg', str(good), '-o', str(tmp_path / 'good')],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    # Control: the same file with a property that lost its value token.
    bad = tmp_path / 'bad.kicad_sym'
    bad.write_text(good.read_text(encoding='utf-8').replace('(property "MPN" "ABC-1"', '(property "MPN"'),
                   encoding='utf-8', newline='\n')
    run = subprocess.run([cli, 'sym', 'export', 'svg', str(bad), '-o', str(tmp_path / 'bad')],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode != 0


# ── the editor («Campi») ─────────────────────────────────────────────────────

def _tab():
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    tab.resize(1200, 800)
    tab.set_data('Board', [{'pin': str(i), 'name': f'P{i}'} for i in range(1, 5)], pad_ids=['1', '2', '3', '4'])
    return tab


def test_each_field_action_is_one_undo_step_and_reaches_every_row(qapp):
    tab = _tab()
    try:
        editor = tab.fields_editor
        steps = tab._history_index
        editor.add_field('MPN')
        assert tab._history_index == steps + 1
        assert all(row[SYMBOL_FIELDS_KEY] == [{'name': 'MPN', 'value': '', 'visible': False}]
                   for row in tab.draft_rows())
        # A suggestion is a name only: never a value nobody typed.
        assert tab.symbol_fields() == (SymbolField('MPN', '', False),)
        editor.table.item(0, 1).setText('ABC-1')
        editor.add_field('Manufacturer')
        from PyQt6.QtCore import Qt
        editor.table.item(1, 2).setCheckState(Qt.CheckState.Checked)
        assert tab.symbol_fields() == (SymbolField('MPN', 'ABC-1'), SymbolField('Manufacturer', '', True))
        editor.table.selectRow(1)
        editor.move_selected(-1)
        assert [f.name for f in tab.symbol_fields()] == ['Manufacturer', 'MPN']
        assert tab._history_index == steps + 5, 'add, value, add, visible, move: five steps'
        editor.table.selectRow(0)
        editor.remove_selected()
        assert [f.name for f in tab.symbol_fields()] == ['MPN']
        tab.undo()
        assert [f.name for f in tab.symbol_fields()] == ['Manufacturer', 'MPN']
        assert editor.fields() == list(tab.symbol_fields()), 'the section follows undo'
        # Every field removed: the key goes, so the file is the one written before.
        editor.table.selectRow(0)
        editor.remove_selected()
        editor.table.selectRow(0)
        editor.remove_selected()
        assert all(SYMBOL_FIELDS_KEY not in row for row in tab.draft_rows())
    finally:
        tab.deleteLater()


def test_an_illegal_field_name_blocks_apply_with_its_reason_and_a_legal_one_does_not(qapp):
    tab = _tab()
    try:
        tab.fields_editor.add_field('')
        assert not tab.apply_button.defaultAction().isEnabled()
        assert '«Campi»' in tab.status.text()
        assert tab._symbol is not None, 'a field is no geometry: the symbol stays drawn'
        tab.fields_editor.table.item(0, 0).setText('Value')
        assert not tab.apply_button.defaultAction().isEnabled()
        # Negative: a legal name lets the draft be applied.
        tab.fields_editor.table.item(0, 0).setText('MPN')
        assert tab.apply_button.defaultAction().isEnabled()
    finally:
        tab.deleteLater()


def test_the_add_menu_offers_suggestions_and_greys_a_used_one(qapp):
    from kicadgen.generators.symbol import SUGGESTED_FIELD_NAMES
    tab = _tab()
    try:
        tab.fields_editor.add_field('LCSC')
        tab.fields_editor._fill_add_menu()
        actions = {action.text(): action.isEnabled() for action in tab.fields_editor.add_menu.actions()
                   if action.text()}
        assert all(name in actions for name in SUGGESTED_FIELD_NAMES)
        assert actions['LCSC'] is False and actions['MPN'] is True
    finally:
        tab.deleteLater()


# ── stored fields that are not one list (review finding 6) ───────────────────

def _loaded(rows):
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    tab.resize(1200, 800)
    tab.set_data('Board', rows, pad_ids=[row['pin'] for row in rows])
    return tab


def test_readable_symbol_fields_shows_the_first_list_and_names_the_problem():
    from kicadgen.generators.symbol import FIELDS_INCONSISTENT, FIELDS_MALFORMED, readable_symbol_fields
    first = [{'name': 'MPN', 'value': 'X', 'visible': False}]
    other = [{'name': 'MPN', 'value': 'Y', 'visible': False}]
    rows = [{'pin': '7'}, {'pin': '8', SYMBOL_FIELDS_KEY: first}, {'pin': '9', SYMBOL_FIELDS_KEY: other}]
    assert readable_symbol_fields(rows) == ((SymbolField('MPN', 'X'),), FIELDS_INCONSISTENT, '8')
    assert readable_symbol_fields([{'pin': '1', SYMBOL_FIELDS_KEY: [{'name': 3, 'value': None}, ['x']]}]) == (
        (SymbolField('3', ''),), FIELDS_MALFORMED, '1')
    # Negatives: consistent rows (a row without the key does not count) and no fields at all.
    assert readable_symbol_fields([{'pin': '1', SYMBOL_FIELDS_KEY: first}, {'pin': '2'}]) == (
        (SymbolField('MPN', 'X'),), None, '1')
    assert readable_symbol_fields([{'pin': '1'}]) == ((), None, '')


def test_rows_with_different_fields_show_the_first_list_and_name_the_remedy(qapp):
    first = [{'name': 'MPN', 'value': 'X', 'visible': False}]
    other = [{'name': 'MPN', 'value': 'Y', 'visible': False}]
    tab = _loaded([{'pin': '1', 'name': 'A', SYMBOL_FIELDS_KEY: first},
                   {'pin': '2', 'name': 'B', SYMBOL_FIELDS_KEY: other}])
    try:
        assert tab.fields_editor.fields() == [SymbolField('MPN', 'X')]
        status = tab.status.text()
        assert 'pin 1' in status and '«Campi»' in status and '«Applica»' in status
        assert not tab.apply_button.defaultAction().isEnabled()
        # Nothing is discarded by the program: the rows still hold both lists.
        rows = tab.draft_rows()
        assert rows[0][SYMBOL_FIELDS_KEY] == first and rows[1][SYMBOL_FIELDS_KEY] == other
        # The user's edit in «Campi» settles them, on every row.
        tab.fields_editor.table.item(0, 1).setText('Z')
        assert all(row[SYMBOL_FIELDS_KEY] == [{'name': 'MPN', 'value': 'Z', 'visible': False}]
                   for row in tab.draft_rows())
        assert 'pin 1' not in tab.status.text()
    finally:
        tab.deleteLater()


def test_rows_with_one_list_show_it_without_a_message(qapp):
    """Negative twin of the above: the same list on every row is no problem."""
    stored = [{'name': 'MPN', 'value': 'X', 'visible': False}]
    tab = _loaded([{'pin': '1', 'name': 'A', SYMBOL_FIELDS_KEY: stored},
                   {'pin': '2', 'name': 'B', SYMBOL_FIELDS_KEY: list(stored)}])
    try:
        assert tab.fields_editor.fields() == [SymbolField('MPN', 'X')]
        assert '«Campi»' not in tab.status.text()
    finally:
        tab.deleteLater()


# ── a symbol without pins (review finding 7) ─────────────────────────────────

def test_the_fields_section_is_disabled_without_pins_and_says_why(qapp):
    from kicadgen.gui.symbol_fields_editor import NO_PINS_TOOLTIP_SOURCE, TABLE_TOOLTIP_SOURCE
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    tab.set_data('Board', [], pad_ids=[])
    try:
        editor = tab.fields_editor
        assert not editor.body.isEnabled()
        assert editor.table.toolTip() == NO_PINS_TOOLTIP_SOURCE
        assert editor.add_button.toolTip() == NO_PINS_TOOLTIP_SOURCE
        assert editor.toggle.isEnabled(), 'the title still folds the section'
        editor.add_field('MPN')
        assert editor.fields() == [] and tab.symbol_fields() == ()
        assert tab.set_symbol_fields([SymbolField('MPN')]) is False
        # Negative twin: pins arrive, the section works again.
        tab.set_data('Board', [{'pin': '1', 'name': 'A'}], pad_ids=['1'])
        assert editor.body.isEnabled() and editor.table.toolTip() == TABLE_TOOLTIP_SOURCE
        editor.add_field('MPN')
        assert tab.symbol_fields() == (SymbolField('MPN'),)
    finally:
        tab.deleteLater()


# ── symbol-level keys across a new analysis (review finding 3, helper) ───────

def test_carry_symbol_level_keys_follows_the_symbol_not_the_pin_numbers():
    from kicadgen.generators.symbol import carry_symbol_level_keys
    stored = [{'name': 'MPN', 'value': 'ABC-1', 'visible': False}]
    previous = [{'pin': str(i), 'name': f'P{i}', SYMBOL_FIELDS_KEY: stored} for i in range(1, 5)]
    renumbered = [{'pin': f'A{i}', 'name': f'P{i}'} for i in range(1, 5)]
    carried = carry_symbol_level_keys(previous, renumbered)
    assert symbol_fields(carried) == (SymbolField('MPN', 'ABC-1'),)
    assert all(row[SYMBOL_FIELDS_KEY] == stored for row in carried)
    assert all(SYMBOL_FIELDS_KEY not in row for row in renumbered), 'pure: the input is not changed'
    carried[0][SYMBOL_FIELDS_KEY][0]['value'] = 'changed'
    assert previous[0][SYMBOL_FIELDS_KEY][0]['value'] == 'ABC-1', 'deep copies'
    # Negatives: new rows that carry their own fields keep them; previous rows without fields add nothing.
    own = [{'name': 'LCSC', 'value': 'C1', 'visible': False}]
    kept = carry_symbol_level_keys(previous, [{'pin': 'A1', SYMBOL_FIELDS_KEY: own}, {'pin': 'A2'}])
    assert symbol_fields(kept) == (SymbolField('LCSC', 'C1'),)
    assert carry_symbol_level_keys([{'pin': '1'}], renumbered) == renumbered
    assert carry_symbol_level_keys(previous, []) == []
