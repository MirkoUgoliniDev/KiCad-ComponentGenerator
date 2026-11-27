"""@brief A pin stack always keeps exactly one visible pin, and every hidden flag the stack changed is given back.

Review of 2026-11-19, findings 2 and 4. Each rule has a positive case and a
negative twin that differ for a structural reason:

- removing the VISIBLE pin of a stack of three or more (for example with
  «Rimuovi i pin assenti dal footprint») shows the first pin the stack had
  hidden, so the stack stays legal; removing a hidden member changes nothing
  else (the stack still has its visible pin);
- when no member was hidden by the stack (all hidden by the user) the first
  member is shown and marked, and taking the stack apart hides it again;
- «Impila i pin selezionati» on a right-clicked pin the user had hidden
  makes the first VISIBLE pin the anchor, so the user's hidden pin stays
  hidden; only when every pin is hidden is a hidden anchor shown, recorded,
  said on the status line and hidden again by «Separa i pin impilati».
"""

from __future__ import annotations

from kicadgen.generators.symbol import (PIN_STACK_HIDDEN_KEY, PIN_STACK_SHOWN_KEY, layout_symbol,
                                        rows_without_orphan_stack_flags, symbol_inputs)
from kicadgen.gui.symbol_tab import SymbolTab

BODY = [20.32, 20.32]


def _row(pin, hidden=False, key=None, at=(-12.7, 0.0)):
    """A power pin «GND» placed at `at`, pointing right (left edge)."""
    row = {'pin': pin, 'name': 'GND', 'electrical_type': 'power_in', 'symbol_position': list(at),
           'symbol_angle': 0, 'symbol_body': list(BODY), 'symbol_side': 'left'}
    if hidden:
        row['symbol_pin_hidden'] = True
    if key:
        row[key] = True
    return row


def _other():
    return {'pin': '4', 'name': 'OUT', 'electrical_type': 'output', 'symbol_position': [12.7, 0.0],
            'symbol_angle': 180, 'symbol_body': list(BODY), 'symbol_side': 'right'}


def _visible(rows):
    return [row['pin'] for row in rows if not row.get('symbol_pin_hidden')]


def _valid(rows):
    layout_symbol(*symbol_inputs(rows))
    return True


# ── the pure function: a stack left without its visible pin ──────────────────

def test_removing_the_visible_pin_shows_the_first_pin_the_stack_hid():
    full = [_row('1'), _row('2', True, PIN_STACK_HIDDEN_KEY), _row('3', True, PIN_STACK_HIDDEN_KEY), _other()]
    assert _valid(full)
    after = [row for row in full if row['pin'] != '1']
    settled = rows_without_orphan_stack_flags(after, after)
    assert _visible(settled) == ['2', '4']
    two, three = settled[0], settled[1]
    assert PIN_STACK_HIDDEN_KEY not in two, 'shown as it was before stacking'
    assert three.get(PIN_STACK_HIDDEN_KEY) and three.get('symbol_pin_hidden'), 'still hidden under pin 2'
    assert _valid(settled)
    assert rows_without_orphan_stack_flags(after, settled) == settled, 'idempotent'


def test_removing_a_hidden_member_leaves_the_visible_pin_and_the_others_alone():
    """Negative twin: the stack keeps its visible pin, so nobody is shown."""
    full = [_row('1'), _row('2', True, PIN_STACK_HIDDEN_KEY), _row('3', True, PIN_STACK_HIDDEN_KEY), _other()]
    after = [row for row in full if row['pin'] != '2']
    settled = rows_without_orphan_stack_flags(after, after)
    assert settled == after and all(a is b for a, b in zip(settled, after))
    assert _visible(settled) == ['1', '4']


def test_a_stack_of_user_hidden_pins_left_without_its_visible_pin_shows_the_first_one_marked():
    """No member was hidden BY the stack: the first is shown and marked, and hidden again once alone."""
    full = [_row('1'), _row('2', True), _row('3', True), _other()]
    after = [row for row in full if row['pin'] != '1']
    settled = rows_without_orphan_stack_flags(after, after)
    assert _visible(settled) == ['2', '4'] and settled[0].get(PIN_STACK_SHOWN_KEY)
    assert _valid(settled)
    assert rows_without_orphan_stack_flags(after, settled) == settled, 'idempotent'
    # The layout dropped (as «Ripristina disposizione» does): pin 2 is alone and hidden again.
    stripped = [{k: v for k, v in row.items() if k not in ('symbol_position', 'symbol_angle', 'symbol_body',
                                                         PIN_STACK_SHOWN_KEY)} for row in settled]
    alone = rows_without_orphan_stack_flags(settled, stripped)
    assert _visible(alone) == ['4'] and not any(PIN_STACK_SHOWN_KEY in row for row in alone)


# ── the editor: «Rimuovi i pin assenti dal footprint» ────────────────────────

def _tab(pads, hidden=()):
    """Pins 1-3 «G» power inputs, 4 and 5 other pins; `pads` are the footprint pads; `hidden` hidden by the user."""
    tab = SymbolTab()
    tab.resize(1200, 800)
    names, types = ('G', 'G', 'G', 'A', 'B'), ('power_in', 'power_in', 'power_in', 'input', 'output')
    tab.set_data('Board', [{'pin': str(i + 1), 'name': names[i], 'electrical_type': types[i],
                            'electrical_type_reviewed': True} for i in range(5)], pad_ids=list(pads))
    for number in hidden:
        assert tab.edit_pin(number, hidden=True)
    return tab


def _hidden(tab):
    return {str(row['pin']) for row in tab.draft_rows() if row.get('symbol_pin_hidden')}


def test_removing_the_absent_visible_pin_of_a_stack_keeps_a_valid_symbol(qapp):
    tab = _tab(['2', '3', '4', '5'])
    try:
        assert tab.stack_pins({'1', '2', '3'}, anchor='1')
        tab.remove_absent_pins()
        assert tab._symbol is not None, tab.status.text()
        assert tab.stack_members('2') == ['2', '3'] and _hidden(tab) == {'3'}
    finally:
        tab.deleteLater()


def test_removing_an_absent_hidden_member_keeps_the_visible_pin(qapp):
    """Negative twin: the absent pin is a hidden member; the visible pin 1 still stands for the stack."""
    tab = _tab(['1', '2', '4', '5'])
    try:
        assert tab.stack_pins({'1', '2', '3'}, anchor='1')
        tab.remove_absent_pins()
        assert tab._symbol is not None
        assert tab.stack_members('1') == ['1', '2'] and _hidden(tab) == {'2'}
    finally:
        tab.deleteLater()


# ── the editor: the anchor of «Impila i pin selezionati» ──────────────────────

def test_a_user_hidden_anchor_gives_way_to_the_first_visible_pin(qapp):
    tab = _tab(['1', '2', '3', '4', '5'], hidden=('1',))
    try:
        assert tab.stack_pins({'1', '2', '3'}, anchor='1')
        rows = {str(row['pin']): row for row in tab.draft_rows()}
        assert _hidden(tab) == {'1', '3'}, 'pin 2 stands for the stack, the user\'s pin 1 stays hidden'
        assert not rows['1'].get(PIN_STACK_HIDDEN_KEY) and not rows['1'].get(PIN_STACK_SHOWN_KEY)
        assert rows['3'].get(PIN_STACK_HIDDEN_KEY)
        assert tab.unstack_pins('2')
        assert _hidden(tab) == {'1'}, 'separated: the stack\'s pin 3 shown, the user\'s pin 1 still hidden'
    finally:
        tab.deleteLater()


def test_a_visible_anchor_is_kept(qapp):
    """Negative twin: the right-clicked pin is visible, so it is the anchor, with no mark."""
    tab = _tab(['1', '2', '3', '4', '5'], hidden=('2',))
    try:
        assert tab.stack_pins({'1', '2', '3'}, anchor='3')
        rows = {str(row['pin']): row for row in tab.draft_rows()}
        assert _hidden(tab) == {'1', '2'}
        assert not any(row.get(PIN_STACK_SHOWN_KEY) for row in rows.values())
        assert rows['1'].get(PIN_STACK_HIDDEN_KEY) and not rows['2'].get(PIN_STACK_HIDDEN_KEY)
    finally:
        tab.deleteLater()


def test_when_every_pin_is_hidden_the_anchor_is_shown_and_hidden_again_on_separation(qapp):
    tab = _tab(['1', '2', '3', '4', '5'], hidden=('1', '2', '3'))
    try:
        assert tab.stack_pins({'1', '2', '3'}, anchor='1')
        rows = {str(row['pin']): row for row in tab.draft_rows()}
        assert _hidden(tab) == {'2', '3'} and rows['1'].get(PIN_STACK_SHOWN_KEY)
        assert tab.tx('Il pin {pin} era nascosto: è visibile perché una pila ne mostra uno, e '
                      '«Separa i pin impilati» lo nasconde di nuovo.').format(pin='1') in tab.status.text()
        assert tab.unstack_pins('1')
        assert _hidden(tab) == {'1', '2', '3'}, 'every pin back as the user had it'
        assert not any(row.get(PIN_STACK_SHOWN_KEY) for row in tab.draft_rows())
    finally:
        tab.deleteLater()
