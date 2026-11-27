"""@brief Pin stacks (KLC S4.3) in the symbol generator, the KLC check and the symbol editor.

Each rule has a positive case and a negative twin that differ for a
structural reason:

- generator: pins sharing a connection point are accepted when they are a
  legal stack (one name, one angle and length, exactly one visible, hidden
  pins of the visible pin's type) and refused, with what makes them illegal
  and the pins named, for a different name, a second visible pin, no visible
  pin, a different type, a not-connected pin or a different angle;
- file: the hidden pins of a stack under a visible supply or output pin are
  written `passive` (as the libraries bundled with KiCad do), the others
  keep the declared type; every pin keeps its own number;
- KLC check: the same rule, so a stack the editor makes has no finding and
  a stack of different types has one;
- editor: «Impila i pin selezionati» acts only on pins that can form a
  stack and says why otherwise, «Separa i pin impilati» undoes it, each in
  one undo step; a stack is selected, moved and edited as a whole; the count
  drawn beside the number is a decoration that never reaches the file;
- pins and pads: everything that counts the pins still sees every pin.
"""

from __future__ import annotations

import subprocess

import pytest
from PyQt6.QtWidgets import QMenu

from kicadgen.generators.symbol import (SymbolError, SymbolPin, layout_symbol, pin_stack_problem, pin_stacks,
                                        serialize_symbol, stack_written_types, symbol_inputs)
from kicadgen.generators.symbol_pins import pinout_on_pads
from kicadgen.gui.symbol_tab import GRID_MM, SymbolTab, _STACK_REFUSAL_SOURCES
from kicadgen.services import klc_checks
from kicadgen.services.system_dependencies import find_kicad_cli

AT = [-10.16, 2.54]


def _stack(kind='power_in', hidden_kind=None, *, names=('GND', 'GND', 'GND'), hidden=(False, True, True),
           angles=(0, 0, 0)):
    """Three pins on one connection point plus a lone pin 9 elsewhere."""
    kinds = (kind, hidden_kind or kind, hidden_kind or kind)
    pins = [SymbolPin(str(i + 1), names[i], kinds[i], position=AT, angle=angles[i], hidden=hidden[i])
            for i in range(3)]
    return pins + [SymbolPin('9', 'A', 'input', position=[10.16, 2.54], angle=180)]


def _written(text):
    """{pin number: electrical type token} of a serialized symbol."""
    result = {}
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith('(pin '):
            number = lines[index + 2].split('"')[1]
            result[number] = line.split()[1]
    return result


# ── the rule ─────────────────────────────────────────────────────────────────

def test_a_legal_stack_lays_out_with_every_pin_on_the_shared_point():
    layout = layout_symbol(_stack())
    assert [(p.pin.number, p.x, p.y, p.angle) for p in layout.pins[:3]] == [
        ('1', -10.16, 2.54, 0), ('2', -10.16, 2.54, 0), ('3', -10.16, 2.54, 0)]
    assert [[p.pin.number for p in group] for group in pin_stacks(layout.pins)] == [['1', '2', '3']]


@pytest.mark.parametrize('pins, said', [
    (_stack(names=('GND', 'GND', 'AGND')), 'different names'),
    (_stack(hidden=(False, False, True)), 'exactly one pin is visible'),
    (_stack(hidden=(True, True, True)), 'exactly one pin is visible'),
    (_stack('input', 'output'), 'different electrical types'),
    (_stack('input', 'passive'), 'different electrical types'),
    (_stack('no_connect'), 'never stacked'),
    (_stack(angles=(0, 0, 180)), 'different angle or length'),
])
def test_an_illegal_coincidence_is_refused_with_its_reason_and_the_pins(pins, said):
    """Negative twins of the legal stack: one structural condition broken each."""
    with pytest.raises(SymbolError) as caught:
        layout_symbol(pins)
    assert said in str(caught.value)
    assert '1, 2, 3' in str(caught.value), 'the pins are named'
    assert '9' not in str(caught.value).split(':')[0], 'and only the ones concerned'


def test_the_rule_reads_names_as_the_definition_of_a_stack_not_as_meaning():
    """Any equal name stacks, any different name does not: no name is special."""
    for name in ('GND', 'X7', 'VCC', '~'):
        assert pin_stack_problem([(name, 'passive', False, 0, 2.54), (name, 'passive', True, 0, 2.54)]) is None
    assert pin_stack_problem([('GND', 'passive', False, 0, 2.54), ('VSS', 'passive', True, 0, 2.54)]) == 'names'


def test_side_placed_pins_on_one_slot_stack_and_different_lengths_do_not():
    one = [SymbolPin('1', 'G', 'passive', 'left', 0.0), SymbolPin('2', 'G', 'passive', 'left', 0.0, hidden=True)]
    layout = layout_symbol(one)
    assert (layout.pins[0].x, layout.pins[0].y) == (layout.pins[1].x, layout.pins[1].y)
    # Same slot, another length: the lines overlap but the connection points differ. No stack.
    longer = [one[0], SymbolPin('2', 'G', 'passive', 'left', 0.0, hidden=True, length=5.08)]
    # CONTRACT CHANGED (review of 2026-11-21, Q4-L6): the refusal names the
    # two pins and says that their lines overlap, instead of «same position».
    with pytest.raises(SymbolError, match='The lines of pins 1 and 2 overlap'):
        layout_symbol(longer)


# ── the file ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('kind', ['power_in', 'power_out', 'output'])
def test_hidden_pins_under_a_supply_or_output_pin_are_written_passive(kind):
    text = serialize_symbol('S', _stack(kind), body=[15.24, 15.24])
    assert _written(text) == {'1': kind, '2': 'passive', '3': 'passive', '9': 'input'}
    assert text.count('(hide yes)') >= 2


@pytest.mark.parametrize('kind', ['input', 'bidirectional', 'passive', 'tri_state', 'open_collector'])
def test_hidden_pins_of_the_other_types_keep_the_declared_type(kind):
    """Negative twin: only the types that conflict on one net get the passive stand-in."""
    assert _written(serialize_symbol('S', _stack(kind), body=[15.24, 15.24])) == {
        '1': kind, '2': kind, '3': kind, '9': 'input'}


def test_the_declared_types_stay_on_the_pins_and_a_lone_hidden_pin_is_not_rewritten():
    layout = layout_symbol(_stack('power_in'))
    assert [p.pin.electrical_type for p in layout.pins[:3]] == ['power_in'] * 3, 'the layout keeps what was declared'
    alone = [SymbolPin('1', 'G', 'power_in', hidden=True), SymbolPin('2', 'G', 'power_in', 'right')]
    assert stack_written_types(layout_symbol(alone).pins) == {'1': 'power_in', '2': 'power_in'}


def test_a_stack_keeps_one_pin_per_pad_and_never_uses_the_bracket_notation():
    text = serialize_symbol('S', _stack(), body=[15.24, 15.24])
    assert text.count('(pin ') == 4 and '[' not in text
    for number in ('1', '2', '3', '9'):
        assert f'(number "{number}"' in text


def test_the_klc_check_accepts_the_written_stack_and_refuses_mixed_types():
    assert klc_checks.check_symbol_text(serialize_symbol('S', _stack(), body=[15.24, 15.24])) == []
    assert klc_checks.check_symbol_text(serialize_symbol('S', _stack('input'), body=[15.24, 15.24])) == []
    pin = ('(pin {t} line (at -7.62 0 {a}) (length 2.54){h} (name "A" (effects (font (size 1.27 1.27)))) '
           '(number "{k}" (effects (font (size 1.27 1.27)))))')
    head = ('(kicad_symbol_lib (version 20251024) (generator "t") (symbol "S" (property "Reference" "U" (at 0 0 0)) '
            '(symbol "S_1_1" ')

    def codes(first, second):
        return [f.code for f in klc_checks.check_symbol_text(head + first + second + ')))')
                if f.code == 'pin_overlap']
    shown = pin.format(t='output', a=0, h='', k='1')
    assert codes(shown, pin.format(t='passive', a=0, h=' (hide yes)', k='2')) == []
    assert codes(shown, pin.format(t='output', a=0, h=' (hide yes)', k='2')) == []
    # Negative twins: another type under the visible pin, another angle.
    assert codes(shown, pin.format(t='input', a=0, h=' (hide yes)', k='2')) == ['pin_overlap']
    assert codes(shown, pin.format(t='passive', a=180, h=' (hide yes)', k='2')) == ['pin_overlap']


def test_kicad_cli_exports_a_stacked_symbol_when_kicad_is_installed(tmp_path):
    """Read-only check with the real KiCad; skipped where KiCad is not installed (the GitHub runner)."""
    # The project's own finder (override, PATH, the installation folders of
    # `installed_programs`), never a folder written here.
    cli = find_kicad_cli()
    if cli is None:
        pytest.skip('kicad-cli not installed')
    source = tmp_path / 'Stacked.kicad_sym'
    source.write_text(serialize_symbol('Stacked', _stack(), body=[15.24, 15.24]), encoding='utf-8', newline='\n')
    done = subprocess.run([cli, 'sym', 'export', 'svg', '-o', str(tmp_path / 'svg'), str(source)],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert list((tmp_path / 'svg').glob('*.svg'))


# ── the editor ───────────────────────────────────────────────────────────────

def _tab(types=('power_in', 'power_in', 'power_in', 'input'), names=('G', 'G', 'G', 'A')):
    """A symbol tab with four reviewed pins: by default three alike and one different."""
    tab = SymbolTab()
    tab.resize(1200, 800)
    tab.set_data('Board', [{'pin': str(i + 1), 'name': names[i], 'electrical_type': types[i],
                            'electrical_type_reviewed': True} for i in range(4)],
                 pad_ids=['1', '2', '3', '4'])
    return tab


def _at(tab):
    return {p.pin.number: (p.x, p.y, p.angle) for p in tab._symbol.pins}


def _hidden(tab):
    return {r['pin'] for r in tab.draft_rows() if r.get('symbol_pin_hidden')}


def test_stacking_puts_the_pins_on_the_anchor_hides_the_others_and_is_one_undo_step(qapp):
    tab = _tab()
    try:
        before, steps = tab.draft_rows(), tab._history_index
        places = _at(tab)
        tab._select_pins({'1', '2', '3'}, '2')
        assert tab.stack_refusal() == ''
        assert tab.stack_pins(anchor='2')
        assert _at(tab)['1'] == _at(tab)['3'] == _at(tab)['2'] == places['2'], 'on the pin the user chose'
        assert _hidden(tab) == {'1', '3'}
        assert _at(tab)['4'] == places['4'], 'the other pin is not touched'
        assert tab.stack_members('1') == ['1', '2', '3'] and tab.stack_members('4') == []
        assert tab._history_index == steps + 1, 'one undo step'
        # The pin table still shows every pin as a row, with its declared type.
        assert tab.table.rowCount() == 4
        assert [r['electrical_type'] for r in tab.draft_rows()] == ['power_in'] * 3 + ['input']
        tab.undo()
        assert tab.draft_rows() == before
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('chosen, types, names, reason', [
    ({'1', '4'}, ('power_in',) * 4, ('G', 'G', 'G', 'A'), 'names'),
    ({'1', '4'}, ('power_in', 'power_in', 'power_in', 'input'), ('G', 'G', 'G', 'G'), 'types'),
    ({'1', '4'}, ('no_connect',) * 4, ('G', 'G', 'G', 'G'), 'no_connect'),
    ({'1'}, ('power_in',) * 4, ('G', 'G', 'G', 'G'), 'count'),
])
def test_pins_that_cannot_form_a_stack_are_refused_with_the_reason_and_nothing_changes(qapp, chosen, types, names,
                                                                                         reason):
    """Negative twins of the stack command: one condition of KLC S4.3 broken each."""
    tab = _tab(types, names)
    try:
        before, steps = tab.draft_rows(), tab._history_index
        tab._select_pins(chosen, '1')
        assert tab.stack_refusal() == reason
        assert not tab.stack_pins()
        assert tab.draft_rows() == before and tab._history_index == steps
        menu = QMenu()
        stack, unstack = tab._stack_menu_actions(menu, '1')
        assert not stack.isEnabled() and stack.toolTip() == tab.tx(_STACK_REFUSAL_SOURCES[reason])
        assert not unstack.isEnabled() and unstack.toolTip()
        menu.deleteLater()
    finally:
        tab.deleteLater()


def test_the_menu_offers_stack_on_a_legal_selection_and_separate_on_a_stack(qapp):
    tab = _tab()
    try:
        tab._select_pins({'1', '2', '3'}, '1')
        menu = QMenu()
        stack, unstack = tab._stack_menu_actions(menu, '1')
        assert stack.isEnabled() and not unstack.isEnabled()
        stack.trigger()
        assert tab.stack_members('1') == ['1', '2', '3']
        stack, unstack = tab._stack_menu_actions(menu, '1')
        assert not stack.isEnabled() and stack.toolTip() == tab.tx(_STACK_REFUSAL_SOURCES['stacked'])
        assert unstack.isEnabled()
        menu.deleteLater()
    finally:
        tab.deleteLater()


def test_separating_shows_every_pin_on_its_own_free_point_in_one_undo_step(qapp):
    tab = _tab()
    try:
        tab.stack_pins({'1', '2', '3'}, anchor='1')
        stacked, steps = tab.draft_rows(), tab._history_index
        base = _at(tab)['1']
        assert tab.unstack_pins('1')
        places = _at(tab)
        assert places['1'] == base, 'the visible pin stays'
        assert len({places[n][:2] for n in ('1', '2', '3', '4')}) == 4, 'no two pins on one point'
        assert all(places[n][0] == base[0] and places[n][2] == base[2] for n in ('2', '3')), 'same side'
        assert all(abs(places[n][1] / GRID_MM - round(places[n][1] / GRID_MM)) < 1e-6 for n in places)
        assert _hidden(tab) == set()
        assert tab._history_index == steps + 1
        tab.undo()
        assert tab.draft_rows() == stacked
        # Negative twin: a pin that stands alone has nothing to separate.
        tab.undo()
        before = tab.draft_rows()
        assert not tab.unstack_pins('4') and tab.draft_rows() == before
    finally:
        tab.deleteLater()


def test_a_stack_is_selected_moved_and_edited_as_a_whole(qapp):
    tab = _tab()
    try:
        tab.stack_pins({'1', '2', '3'}, anchor='1')
        tab._select_pins({'4'}, '4')
        assert tab._selection_ids() == {'4'}, 'a lone pin selects itself'
        tab._select_pins({'1'}, '1')
        assert tab._selection_ids() == {'1', '2', '3'}, 'the visible pin selects the stack'
        x, y, angle = _at(tab)['1']
        tab._nudge_selected(0, 2)
        assert _at(tab)['1'] == _at(tab)['2'] == _at(tab)['3'] == (x, round(y + 2 * GRID_MM, 4), angle)
        # The pin dialog's position is the stack's position.
        assert tab.edit_pin('1', position=(x, y))
        assert _at(tab)['1'] == _at(tab)['2'] == _at(tab)['3'] == (x, y, angle)
        tab._toggle_selection('1')
        assert tab._selection_ids() == set(), 'and it leaves the selection as a whole'
    finally:
        tab.deleteLater()


def test_the_stack_count_is_an_editor_decoration_that_never_reaches_the_file(qapp):
    tab = _tab()
    try:
        def marks():
            return [item.data(2) for entry in tab._pin_items.values() for item in entry[1].childItems()
                    if item.data(1) == 'pin_stack_mark']
        assert marks() == [], 'no stack, no decoration'
        tab.stack_pins({'1', '2', '3'}, anchor='2')
        assert marks() == ['2 \u00d73']
        # The pins concealed under the visible one draw nothing of their own.
        assert [len(tab._pin_items[n][1].childItems()) for n in ('1', '3')] == [0, 0]
        assert tab._pin_items['2'][1].childItems()
        pins, body = symbol_inputs(tab.draft_rows())
        text = serialize_symbol('Board', pins, body=body)
        assert '\u00d7' not in text and text.count('(pin ') == 4
        assert klc_checks.check_symbol_text(text) == []
    finally:
        tab.deleteLater()


def test_restoring_the_layout_separates_a_stack_and_shows_its_pins(qapp):
    tab = _tab()
    try:
        tab.edit_pin('4', hidden=True)
        tab.stack_pins({'1', '2', '3'}, anchor='1')
        tab.reset_layout()
        assert tab._symbol is not None and tab.stack_members('1') == []
        assert _hidden(tab) == {'4'}, 'only the pin hidden outside the stack keeps its flag'
    finally:
        tab.deleteLater()


def test_everything_that_counts_pins_still_sees_the_hidden_stacked_ones(qapp):
    tab = _tab()
    try:
        tab.stack_pins({'1', '2', '3'}, anchor='1')
        rows = tab.draft_rows()
        pins, _body = symbol_inputs(rows)
        # What the pin-pad match of the component check compares with the pad numbers.
        assert {p.number for p in pins} == {'1', '2', '3', '4'}
        matched = pinout_on_pads(rows, ['1', '2', '3', '4'])
        assert [str(row['pin']) for row in matched.rows] == ['1', '2', '3', '4']
        assert tab.absent_pins() == []
    finally:
        tab.deleteLater()
