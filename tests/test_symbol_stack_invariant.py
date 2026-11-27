"""@brief The pin-stack invariant of the symbol editor: a pin hidden only because it is a stack member never ends up alone.

Review of 2026-11-19, findings 1, 4, 5, 6 and 7. Each rule has a positive
case and a negative twin that differ for a structural reason:

- every multi-pin command (selection from the pin table plus the arrows,
  «Allinea», «Distribuisci») treats a stack as ONE item, while a lone pin
  is moved alone;
- a geometry edit never makes a stack by itself: bringing a hidden pin onto
  a visible pin of the same name and type is refused with its own message;
  a stack is made only by «Impila i pin selezionati»;
- «Ripristina disposizione» (restore the layout) on a draft that does NOT
  lay out (a stack member renamed) still shows the pins the stack had
  hidden, read from the rows; a pin the user had hidden stays hidden, also
  through «Separa i pin impilati»;
- `rows_without_orphan_stack_flags` (the pure function the main window calls
  where it drops or carries a layout) clears only the stack-caused hidden
  flags of pins left alone;
- a lone hidden supply pin is a WARNING review item, never a refusal and
  never a type rewrite; the same pin inside a stack is no item;
- an illegal stack edit shows the stack refusal (recognised by its type),
  an edit refused for another reason the generic message;
- the stack tooltip is worded again on a language change;
- a declared supply rail goes with a change to a non-power type and stays
  between power types, in the same undo step.
"""

from __future__ import annotations

from PyQt6.QtWidgets import QMenu

from kicadgen.generators.symbol import (PIN_RAIL_KEY, PIN_STACK_HIDDEN_KEY, layout_symbol, lone_hidden_power_pins, row_stack_groups,
                                        rows_without_orphan_stack_flags, symbol_inputs)
from kicadgen.gui.symbol_tab import GRID_MM, STACK_TOOLTIP_SOURCE, SymbolTab

#: Pins 1-3 stack (same name and type), pins 4 and 5 are other pins.
NAMES = ('G', 'G', 'G', 'A', 'B')
TYPES = ('power_in', 'power_in', 'power_in', 'input', 'output')
GENERIC = 'Posizione non valida: verifica griglia e punti di connessione.'
JOINED = 'Operazione annullata: i pin {pins} finirebbero sullo stesso punto di connessione.'


def _tab(names=NAMES, types=TYPES, tx=None):
    """A symbol tab with reviewed pins 1..n on pads of the same numbers."""
    tab = SymbolTab(tx=tx) if tx is not None else SymbolTab()
    tab.resize(1200, 800)
    count = len(names)
    tab.set_data('Board', [{'pin': str(i + 1), 'name': names[i], 'electrical_type': types[i],
                            'electrical_type_reviewed': True} for i in range(count)],
                 pad_ids=[str(i + 1) for i in range(count)])
    return tab


def _stacked(tx=None):
    """`_tab` with pins 1, 2, 3 stacked on pin 1 (pins 2 and 3 hidden by the stack)."""
    tab = _tab(tx=tx)
    assert tab.stack_pins({'1', '2', '3'}, anchor='1')
    return tab


def _at(tab):
    return {p.pin.number: (p.x, p.y, p.angle) for p in tab._symbol.pins}


def _hidden(tab):
    return {r['pin'] for r in tab.draft_rows() if r.get('symbol_pin_hidden')}


def _row(tab, number):
    return next(r for r in tab.draft_rows() if r['pin'] == number)


def _select_rows(tab, *indices):
    """Select table rows as the user does (the selection signal runs `_table_selection`)."""
    tab.table.clearSelection()
    model = tab.table.selectionModel()
    from PyQt6.QtCore import QItemSelectionModel
    for index in indices:
        model.select(tab.table.model().index(index, 0),
                     QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    tab.table.setCurrentCell(indices[0], 0, QItemSelectionModel.SelectionFlag.NoUpdate)


def _still_one_stack(tab):
    """The three stacked pins share one point, pins 2 and 3 hidden, no lone hidden supply pin."""
    at = _at(tab)
    assert at['1'] == at['2'] == at['3']
    assert tab.stack_members('1') == ['1', '2', '3']
    assert {'2', '3'} <= _hidden(tab)
    assert lone_hidden_power_pins(tab._symbol) == ()


# ── (a) selection from the pin table + arrows ────────────────────────────────

def test_a_stack_member_selected_in_the_table_moves_the_whole_stack_with_the_arrows(qapp):
    tab = _stacked()
    try:
        start = _at(tab)
        _select_rows(tab, 1)                    # the row of pin 2, a hidden member
        assert tab._selection_ids() == {'1', '2', '3'}
        tab._nudge_selected(0, 1)
        _still_one_stack(tab)
        assert _at(tab)['1'] == (start['1'][0], round(start['1'][1] + GRID_MM, 4), start['1'][2])
        # Two rows, one of them a member, one a lone pin: still one stack.
        _select_rows(tab, 2, 3)
        tab._nudge_selected(0, 1)
        _still_one_stack(tab)
    finally:
        tab.deleteLater()


def test_a_lone_pin_selected_in_the_table_moves_alone(qapp):
    """Negative twin: a pin outside any stack carries nobody with it."""
    tab = _stacked()
    try:
        start = _at(tab)
        _select_rows(tab, 3)                    # pin 4
        assert tab._selection_ids() == {'4'}
        tab._nudge_selected(0, 1)
        after = _at(tab)
        assert after['4'] == (start['4'][0], round(start['4'][1] + GRID_MM, 4), start['4'][2])
        assert all(after[n] == start[n] for n in ('1', '2', '3', '5'))
    finally:
        tab.deleteLater()


# ── (b) «Allinea» and «Distribuisci» ─────────────────────────────────────────

def test_distribute_counts_a_stack_as_one_item_and_keeps_it_together(qapp):
    tab = _stacked()
    try:
        # A hidden member and the two other pins: three ITEMS.
        tab._select_pins({'2', '4', '5'}, '4')
        tab._selected_pins = {'2', '4', '5'}    # as a band or a table could leave it
        assert tab._transform_selected('distribute_y')
        _still_one_stack(tab)
        # Align the stack on pin 4 (another column): it moves as one.
        tab._select_pins({'3', '4'}, '4')
        assert tab._transform_selected('align_y')
        _still_one_stack(tab)
        assert _at(tab)['1'][1] == _at(tab)['4'][1]
    finally:
        tab.deleteLater()


def test_two_pins_and_a_stack_are_too_few_items_to_distribute(qapp):
    """Negative twin: the stack counts once, so a stack and one pin are two items, not four."""
    tab = _stacked()
    try:
        before = tab.draft_rows()
        tab._select_pins({'1', '4'}, '4')
        assert not tab._transform_selected('distribute_y')
        assert tab.draft_rows() == before
    finally:
        tab.deleteLater()


def test_aligning_a_hidden_pin_onto_a_visible_twin_is_refused_not_made_a_stack(qapp):
    tab = _tab()
    try:
        # Pin 2 hidden by the user, then both pins on the left column.
        assert tab.edit_pin('2', hidden=True)
        x = _at(tab)['1'][0]
        assert _at(tab)['2'][0] == x, 'the default layout puts pins 1-3 on the left'
        before, steps = tab.draft_rows(), tab._history_index
        tab._select_pins({'1', '2'}, '1')
        assert not tab._transform_selected('align_y')
        assert tab.draft_rows() == before and tab._history_index == steps
        assert tab.status.text().startswith(JOINED.format(pins='1, 2'))
        assert '«Impila i pin selezionati»' in tab.status.text(), 'the message names the command that stacks'
        # The explicit command does make the stack.
        assert tab.stack_pins({'1', '2'}, anchor='1')
        assert tab.stack_members('1') == ['1', '2']
        # The user had hidden pin 2: no stack provenance is recorded for it.
        assert PIN_STACK_HIDDEN_KEY not in _row(tab, '2')
    finally:
        tab.deleteLater()


def test_aligning_two_pins_onto_free_points_is_accepted(qapp):
    """Negative twin: an alignment that brings no two pins onto one point is a plain edit."""
    tab = _tab()
    try:
        tab._select_pins({'1', '4'}, '1')       # left and right columns
        assert tab._transform_selected('align_y')
        assert _at(tab)['1'][1] == _at(tab)['4'][1]
        assert tab.stack_members('1') == []
    finally:
        tab.deleteLater()


# ── (c) «Ripristina disposizione» on an invalid draft ────────────────────────

def _rename(tab, index, name):
    """Rename the pin of row `index` in the STORED rows, reloaded as they are.

    CONTRACT CHANGED 2026-11-19 (pin-grid review finding 5): the grid's name
    column now refuses a name that makes a legal stack illegal, like a paste;
    an invalid stack still reaches the editor from stored data (a file edited
    by hand, rows of an older version), which is what this helper builds.
    """
    tab.apply()                                 # the stack is the applied data, no pending draft
    rows = tab.draft_rows()
    rows[index]['name'] = name
    tab.set_data('Board', rows, pad_ids=[row['pin'] for row in rows])


def test_restoring_the_layout_of_an_invalid_stack_shows_the_pins_the_stack_hid(qapp):
    tab = _stacked()
    try:
        _rename(tab, 1, 'OTHER')                # pin 2: the stored stack is no longer legal
        assert tab._symbol is None
        assert 'una pila di pin ha un solo nome' in tab.status.text(), 'the stack refusal, not the generic text'
        assert tab.layout_reset_button.defaultAction().isEnabled(), 'the remedy it names is enabled'
        tab.reset_layout()
        assert tab._symbol is not None
        assert _hidden(tab) == set()
        assert not any(PIN_STACK_HIDDEN_KEY in row for row in tab.draft_rows())
        assert lone_hidden_power_pins(tab._symbol) == ()
    finally:
        tab.deleteLater()


def test_restoring_or_separating_keeps_a_pin_the_user_had_hidden_before_stacking(qapp):
    """Finding 5, negative twin of the above: a hidden flag the stack did not set survives."""
    for separate in (False, True):
        tab = _tab()
        try:
            assert tab.edit_pin('3', hidden=True)
            assert tab.stack_pins({'1', '2', '3'}, anchor='1')
            assert PIN_STACK_HIDDEN_KEY in _row(tab, '2') and PIN_STACK_HIDDEN_KEY not in _row(tab, '3')
            if separate:
                assert tab.unstack_pins('1')
                assert '3' in tab.status.text().split(':')[-1], 'the status names the pin left hidden'
            else:
                tab.reset_layout()
            assert _hidden(tab) == {'3'}
        finally:
            tab.deleteLater()


# ── the pure function for the main window ────────────────────────────────────

def _rows():
    """Rows of a stack on pin 1: pin 2 hidden by the stack, pin 3 hidden by the user."""
    tab = _tab()
    try:
        assert tab.edit_pin('3', hidden=True)
        assert tab.stack_pins({'1', '2', '3'}, anchor='1')
        return tab.draft_rows()
    finally:
        tab.deleteLater()


def _strip_layout(rows, keep=()):
    """Rows with every `symbol_*` key dropped except the hidden flag and `keep`."""
    return [{k: v for k, v in row.items() if not k.startswith('symbol_') or k in ('symbol_pin_hidden', *keep)}
            for row in rows]


def test_dropping_the_layout_shows_only_the_pins_the_stack_had_hidden(qapp):
    previous = _rows()
    stripped = _strip_layout(previous)
    frozen = [dict(row) for row in stripped]
    settled = rows_without_orphan_stack_flags(previous, stripped)
    assert stripped == frozen, 'the input is not modified'
    hidden = {row['pin'] for row in settled if row.get('symbol_pin_hidden')}
    assert hidden == {'3'}, 'the user\'s own hidden pin stays hidden'
    assert not any(PIN_STACK_HIDDEN_KEY in row for row in settled)
    assert settled[0] is stripped[0], 'an untouched row is the same object'
    # Idempotent.
    assert rows_without_orphan_stack_flags(previous, settled) == settled


def test_rows_that_keep_the_stack_keep_its_hidden_flags_and_get_the_provenance_back(qapp):
    """Negative twin: the layout carried over, the stack still shares its point: nothing is shown."""
    previous = _rows()
    carried = [{k: v for k, v in row.items() if k != PIN_STACK_HIDDEN_KEY} for row in previous]
    assert row_stack_groups(carried) == [('1', '2', '3')]
    settled = rows_without_orphan_stack_flags(previous, carried)
    assert {row['pin'] for row in settled if row.get('symbol_pin_hidden')} == {'2', '3'}
    assert [row['pin'] for row in settled if row.get(PIN_STACK_HIDDEN_KEY)] == ['2']
    layout_symbol(*symbol_inputs(settled))


def test_without_previous_rows_or_marks_nothing_changes(qapp):
    rows = _strip_layout(_rows())
    rows = [{k: v for k, v in row.items() if k != PIN_STACK_HIDDEN_KEY} for row in rows]
    assert rows_without_orphan_stack_flags(rows, rows) == rows
    # A pin hidden by the user, with no stack provenance, is never shown.
    assert {row['pin'] for row in rows_without_orphan_stack_flags(rows, rows)
            if row.get('symbol_pin_hidden')} == {'2', '3'}


# ── the lone hidden supply pin ───────────────────────────────────────────────

def _kinds(tab):
    return [(kind, pins) for kind, _text, pins in tab.review_issue_items()]


def test_a_lone_hidden_supply_pin_is_a_warning_item_not_a_refusal(qapp):
    tab = _tab()
    try:
        assert tab.edit_pin('1', hidden=True)
        assert ('hidden_power_pin', ('1',)) in _kinds(tab)
        assert tab._symbol is not None and tab.can_apply(), 'never a refusal'
        assert _row(tab, '1')['electrical_type'] == 'power_in', 'never a type rewrite'
        text = next(text for kind, text, _pins in tab.review_issue_items() if kind == 'hidden_power_pin')
        assert '«Impila i pin selezionati»' in text and '«Pin nascosto»' in text, 'the remedies it names'
    finally:
        tab.deleteLater()


def test_a_hidden_stack_member_or_a_hidden_signal_pin_is_no_item(qapp):
    """Negative twins: hidden INSIDE a stack (it shares the visible pin's net), or not a supply pin."""
    tab = _stacked()
    try:
        assert not any(kind == 'hidden_power_pin' for kind, _pins in _kinds(tab))
        assert tab.edit_pin('4', hidden=True)
        assert not any(kind == 'hidden_power_pin' for kind, _pins in _kinds(tab))
    finally:
        tab.deleteLater()


# ── finding 4: the specific refusal ──────────────────────────────────────────

def test_showing_a_hidden_stack_member_says_why_with_the_stack_rule(qapp):
    tab = _stacked()
    try:
        before = tab.draft_rows()
        assert not tab.edit_pin('2', hidden=False)
        assert tab.draft_rows() == before
        assert 'in una pila di pin esattamente uno è visibile' in tab.status.text()
        assert GENERIC not in tab.status.text()
    finally:
        tab.deleteLater()


def test_an_edit_refused_for_another_reason_keeps_the_generic_message(qapp):
    """Negative twin: a refusal that is not about a stack is not worded as one."""
    tab = _stacked()
    try:
        assert not tab.edit_pin('4', position=(2000.0, 0.0))
        assert tab.status.text() == GENERIC
    finally:
        tab.deleteLater()


# ── finding 6: the stack tooltip follows the language ────────────────────────

def test_the_stack_tooltip_is_worded_again_on_a_language_change(qapp):
    language = {'code': 'it'}

    def tx(source):
        """A two-language stand-in for the catalogue: English is the source with a prefix."""
        return source if language['code'] == 'it' else 'EN ' + source

    tab = _stacked(tx=tx)
    try:
        def tips(number='1'):
            root = tab._pin_items[number][1]
            return {item.toolTip() for item in root.childItems() if item.toolTip()}
        italian = STACK_TOOLTIP_SOURCE.format(count=3, pins='1, 2, 3')
        assert tips() == {italian}
        language['code'] = 'en'
        tab.retranslate()
        assert tips() == {'EN ' + italian}
        language['code'] = 'it'
        tab.retranslate()
        assert tips() == {italian}
        # Negative twin: a lone pin's tooltip is its number in every language.
        assert tips('4') == {'4'}
    finally:
        tab.deleteLater()


# ── finding 7: the rail goes with a non-power type ───────────────────────────

def _set_type(tab, index, kind):
    combo = tab.table.cellWidget(index, 2)
    combo.setCurrentIndex(combo.findData(kind))


def test_a_declared_rail_goes_when_the_pin_stops_being_a_supply_in_one_undo_step(qapp):
    tab = _tab()
    try:
        assert tab.edit_pin('1', rail='positive')
        steps = tab._history_index
        _set_type(tab, 0, 'input')
        assert PIN_RAIL_KEY not in _row(tab, '1')
        assert tab._history_index == steps + 1, 'one undo step for type and rail'
        tab.undo()
        assert _row(tab, '1')[PIN_RAIL_KEY] == 'positive' and _row(tab, '1')['electrical_type'] == 'power_in'
    finally:
        tab.deleteLater()


def test_a_declared_rail_stays_between_two_supply_types(qapp):
    """Negative twin: power_in to power_out is still a supply pin, the rail keeps its meaning."""
    tab = _tab()
    try:
        assert tab.edit_pin('1', rail='ground')
        _set_type(tab, 0, 'power_out')
        assert _row(tab, '1')[PIN_RAIL_KEY] == 'ground'
    finally:
        tab.deleteLater()


def test_the_stack_menu_still_lists_both_entries(qapp):
    """The menu entries the warning text names exist on a stacked pin."""
    tab = _stacked()
    try:
        menu = QMenu()
        stack, unstack = tab._stack_menu_actions(menu, '1')
        assert stack.text() == 'Impila i pin selezionati' and unstack.isEnabled()
        menu.deleteLater()
    finally:
        tab.deleteLater()
