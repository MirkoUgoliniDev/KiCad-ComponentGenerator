"""@brief Declared per-pin attributes of the symbol, the pending-draft signal and the keys that do not act on pins.

Each rule has a positive case and a negative twin that differ for a
structural reason:

- intake: a stored graphic style KiCad does not have is put back to the
  plain line when the rows enter the editor, the pins are named on the
  status line and in the log, the symbol can be edited again and the repair
  is a pending draft that «Applica» saves (a recovery file bound to the
  stored rows is still offered); a known style is kept and nothing is said;
  the generator itself stays strict;
- attributes and layout: `SYMBOL_PIN_ATTRIBUTE_KEYS` (style, hidden flag,
  text size) survive the composed relay symbol and «Ripristina
  disposizione» (restore the layout), the layout keys (the pin length among
  them) do not;
- `draft_pending_changed` is emitted when the «draft differs from the
  applied state» flag flips and only then;
- Delete, Ctrl+C, Ctrl+D and Ctrl+V with an empty clipboard say why they do
  nothing when only pins are selected, stay quiet with nothing selected,
  and act on the elements as before when elements are selected.
"""

from __future__ import annotations

import pytest
from PyQt6.QtGui import QKeySequence, QShortcut

from kicadgen.generators.symbol import (PIN_GRAPHIC_STYLE_KEY, PIN_GRAPHIC_STYLES, PROPERTIES_KEY,
                                        SYMBOL_PIN_ATTRIBUTE_KEYS,
                                        SymbolError, layout_symbol, normalize_pins, symbol_inputs)
from kicadgen.generators.symbol_relay import relay_symbol_rows
from kicadgen.gui.symbol_tab import SymbolTab

#: One value for every declared per-pin attribute. The keys are compared
#: with the production constant below, so a key added there without a value
#: here fails instead of going untested.
ATTRIBUTES = {PIN_GRAPHIC_STYLE_KEY: 'inverted', 'symbol_pin_hidden': True, 'symbol_pin_text_size': 1.0,
              'symbol_pin_rail': 'ground',
              # The user fields of the symbol (2026-11-19): declared data
              # carried with the attributes, never layout.
              'symbol_fields': [{'name': 'MPN', 'value': 'X-1', 'visible': False}]}


def _tab(rows=None):
    """A symbol tab holding four pins named A-D, or the given rows on pads 1-4."""
    tab = SymbolTab()
    tab.resize(1200, 800)
    tab.set_data('Board', rows or [{'pin': str(i), 'name': chr(64 + i)} for i in range(1, 5)],
                 pad_ids=['1', '2', '3', '4'])
    return tab


def _rows_with(pin, **extra):
    """Four plain rows, `extra` added to the row of `pin`."""
    rows = [{'pin': str(i), 'name': chr(64 + i)} for i in range(1, 5)]
    next(row for row in rows if row['pin'] == pin).update(extra)
    return rows


def _row(tab, number):
    return next(r for r in tab.draft_rows() if r['pin'] == number)


def _row_of(rows, number):
    return next(r for r in rows if r['pin'] == number)


def _logged(tab):
    """Collect the lines the tab sends to the log from now on."""
    lines = []
    tab.log_message.connect(lines.append)
    return lines


# ── the constant ─────────────────────────────────────────────────────────────

def test_the_attribute_keys_are_style_hidden_flag_text_size_and_rail_not_the_length():
    # CONTRACT CHANGED 2026-11-18: the declared supply rail of a power pin
    # (`symbol_pin_rail`, read by «Disponi per funzione») is an attribute too:
    # it says what the pin is, not where it stands.
    # CONTRACT CHANGED 2026-11-19: the user fields of the symbol
    # (`symbol_fields`) ride with the attributes, so that a new analysis, the
    # composed relay and «Ripristina disposizione» keep the values typed.
    assert SYMBOL_PIN_ATTRIBUTE_KEYS == frozenset({'symbol_pin_style', 'symbol_pin_hidden', 'symbol_pin_text_size',
                                                   'symbol_pin_rail', 'symbol_fields'})
    assert isinstance(SYMBOL_PIN_ATTRIBUTE_KEYS, frozenset)
    assert set(ATTRIBUTES) == SYMBOL_PIN_ATTRIBUTE_KEYS, 'every attribute key has a value in these tests'
    # The length places the connection point on the grid: it is layout.
    assert 'symbol_pin_length' not in SYMBOL_PIN_ATTRIBUTE_KEYS


# ── intake of stored rows ────────────────────────────────────────────────────

@pytest.mark.parametrize('stored', ['dot', 'LINE', 'line ', [], {}, 0, False])
def test_an_unknown_stored_style_becomes_the_line_and_the_pins_are_named(qapp, stored):
    tab = SymbolTab()
    try:
        tab.resize(1200, 800)
        lines = _logged(tab)
        flips = _flips(tab)
        rows = _rows_with('2', **{PIN_GRAPHIC_STYLE_KEY: stored})
        rows[3][PIN_GRAPHIC_STYLE_KEY] = stored
        tab.set_data('Board', rows, pad_ids=['1', '2', '3', '4'])
        assert tab._symbol is not None, 'the symbol is valid again'
        assert all(PIN_GRAPHIC_STYLE_KEY not in row for row in tab.draft_rows())
        assert [p.pin.graphic_style for p in tab._symbol.pins] == ['line'] * 4
        notice = tab._style_repair_notice(['2', '4'])
        assert 'pin: 2, 4' in notice and '«Applica»' in notice, 'the notice names the action that saves it'
        assert notice in tab.status.text().split('\n'), 'said on the status line'
        assert lines == [notice], 'and once in the log'
        # CONTRACT CHANGED 2026-11-19 (review finding 3): the repair is a
        # PENDING draft against the stored rows, not the applied state. Taken
        # as applied, the project file kept the bad value with nothing to
        # press, and the notice came back at every opening.
        assert tab.has_pending_edits()
        assert flips == [True], 'the owner is told that a draft is pending'
        assert tab.apply_button.defaultAction().isEnabled(), '«Applica» saves the correction'
        # The same rows loaded again (a project is loaded twice on opening)
        # log nothing more and are no «carried draft»: the repair is the
        # program's, made again by the reload, not an edit of the user's.
        tab.set_data('Board', rows, pad_ids=['1', '2', '3', '4'], force=True)
        assert lines == [notice] and tab.has_pending_edits()
        assert notice in tab.status.text().split('\n')
        assert 'Pinout aggiornato' not in tab.status.text() and tab._recoverable is None
        # The dead end is gone: the pin can be edited, the style chosen.
        assert tab.edit_pin('2', graphic_style='clock')
        assert _row(tab, '2')[PIN_GRAPHIC_STYLE_KEY] == 'clock'
        assert notice in tab.status.text().split('\n'), 'still said while the stored data is the old one'
        # A reload now carries the user's own edit onto the repaired rows:
        # the repair on both sides is no conflict.
        tab.set_data('Board', rows, pad_ids=['1', '2', '3', '4'], force=True)
        assert lines == [notice]
        assert _row(tab, '2')[PIN_GRAPHIC_STYLE_KEY] == 'clock' and tab._recoverable is None
        # Applying writes the plain line (no key) for the repaired pins, the
        # draft is clean and the notice goes.
        applied = []
        tab.edits_applied.connect(applied.append)
        tab.apply()
        tab.accept_apply()
        written = {row['pin']: row for row in applied[-1]}
        assert PIN_GRAPHIC_STYLE_KEY not in written['4'], 'the repaired pin is written as the plain line'
        assert all(row.get(PIN_GRAPHIC_STYLE_KEY) in (None, *PIN_GRAPHIC_STYLES) for row in written.values())
        assert not tab.has_pending_edits() and flips[-1] is False
        assert notice not in tab.status.text()
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('stored', ['clock', 'line', None])
def test_a_known_stored_style_is_kept_and_nothing_is_said(qapp, stored):
    """Negative twin: a value of KiCad's list (or None, the default) is not stored data to repair."""
    tab = SymbolTab()
    try:
        tab.resize(1200, 800)
        lines = _logged(tab)
        tab.set_data('Board', _rows_with('2', **{PIN_GRAPHIC_STYLE_KEY: stored}), pad_ids=['1', '2', '3', '4'])
        assert tab._symbol is not None
        assert _row(tab, '2')[PIN_GRAPHIC_STYLE_KEY] == stored
        assert tab._symbol.pins[1].pin.graphic_style == (stored or 'line')
        assert tab._style_repairs == [] and lines == []
        assert tab.status.text() == 'Simbolo pronto per la verifica e l’esportazione.'
    finally:
        tab.deleteLater()


def test_the_generator_still_refuses_the_value_the_editor_repairs():
    """The repair is the editor's intake only: the same row given to the generator is an error."""
    pins, body = symbol_inputs(_rows_with('2', **{PIN_GRAPHIC_STYLE_KEY: 'dot'}))
    with pytest.raises(SymbolError):
        normalize_pins(pins)
    with pytest.raises(SymbolError):
        layout_symbol(pins, body)


def test_the_notice_goes_once_the_repaired_rows_are_applied_and_with_other_data(qapp):
    tab = _tab(_rows_with('2', **{PIN_GRAPHIC_STYLE_KEY: 'dot'}))
    try:
        notice = tab._style_repair_notice(['2'])
        assert tab.edit_pin('2', graphic_style='clock')
        tab.apply()
        tab.accept_apply()
        # The stored rows are now the repaired ones: the next refresh says nothing.
        assert tab.edit_pin('1', graphic_style='inverted')
        assert notice not in tab.status.text()
        # Other data without the defect: nothing left from the previous load either.
        other = _tab(_rows_with('2', **{PIN_GRAPHIC_STYLE_KEY: 'dot'}))
        try:
            other.set_data('Other', _rows_with('2'), pad_ids=['1', '2', '3', '4'])
            assert other._style_repairs == [] and notice not in other.status.text()
        finally:
            other.deleteLater()
    finally:
        tab.deleteLater()


def test_a_recovered_draft_with_an_unknown_style_is_repaired_and_named_too(qapp):
    tab = _tab()
    try:
        lines = _logged(tab)
        draft = tab.draft_rows()
        draft[2]['name'] = 'RENAMED'
        draft[2][PIN_GRAPHIC_STYLE_KEY] = 'dot'
        tab._recoverable = draft
        tab.recover_draft()
        assert tab._symbol is not None and PIN_GRAPHIC_STYLE_KEY not in _row(tab, '3')
        assert _row(tab, '3')['name'] == 'RENAMED', 'the rest of the draft is recovered'
        notice = tab._style_repair_notice(['3'])
        assert lines == [notice] and notice in tab.status.text().split('\n')
        # Negative twin: a draft with a known style is recovered as it is, without a word.
        clean = _tab()
        try:
            said = _logged(clean)
            good = clean.draft_rows()
            good[2][PIN_GRAPHIC_STYLE_KEY] = 'clock'
            clean._recoverable = good
            clean.recover_draft()
            assert _row(clean, '3')[PIN_GRAPHIC_STYLE_KEY] == 'clock' and said == []
        finally:
            clean.deleteLater()
    finally:
        tab.deleteLater()


def test_a_recovery_file_bound_to_the_unrepaired_stored_rows_is_still_offered(qapp, tmp_path):
    """The applied baseline is what is STORED (the unknown value in place): a
    recovery file written on those rows is offered; one written on other
    stored rows (a pin renamed since) is not."""
    from kicadgen.services.symbol_draft import save_draft
    stored = _rows_with('2', **{PIN_GRAPHIC_STYLE_KEY: 'dot'})
    # The draft of an earlier session, written on the baseline that session had.
    first = _tab(stored)
    try:
        baseline = first._baseline
        assert _row_of(baseline, '2')[PIN_GRAPHIC_STYLE_KEY] == 'dot', 'the baseline is the stored rows'
        draft = first.draft_rows()
        draft[0]['name'] = 'RECOVERED'
    finally:
        first.deleteLater()
    path = tmp_path / '.symbol-draft.json'
    assert save_draft(path, baseline, draft)
    renamed = _rows_with('2', **{PIN_GRAPHIC_STYLE_KEY: 'dot'})
    renamed[2]['name'] = 'Z'
    for rows, offered in ((stored, True), (renamed, False)):
        tab = _tab(rows)
        try:
            tab.set_recovery_path(path)
            assert (tab._recoverable is not None) is offered
            if offered:
                tab.recover_draft()
                assert _row(tab, '1')['name'] == 'RECOVERED' and tab._symbol is not None
                assert PIN_GRAPHIC_STYLE_KEY not in _row(tab, '2'), 'recovered on the repaired rows'
        finally:
            tab.deleteLater()


# ── attributes survive what replaces the layout ──────────────────────────────

def _relay_rows():
    """A coil and a changeover contact, as the declared pin functions."""
    functions = [('1', 'coil'), ('5', 'coil'), ('4', 'common'), ('2', 'nc'), ('3', 'no')]
    return [{'pin': pin, 'name': 'X', 'function': function} for pin, function in functions]


def test_the_composed_relay_keeps_the_declared_attributes_and_replaces_the_layout():
    rows = _relay_rows()
    plain, reason = relay_symbol_rows(rows)
    assert reason == ()
    styled = _relay_rows()
    # Pin 4 carries every attribute and a hand-made layout.
    styled[2].update(ATTRIBUTES, symbol_pin_length=7.62, symbol_position=[99.06, 99.06], symbol_angle=90,
                     symbol_offset=5.08, symbol_side='top')
    composed, reason = relay_symbol_rows(styled)
    assert reason == ()
    by_pin = {row['pin']: row for row in composed}
    plain_by_pin = {row['pin']: row for row in plain}
    assert {key: by_pin['4'][key] for key in SYMBOL_PIN_ATTRIBUTE_KEYS} == ATTRIBUTES
    # The layout is the composed one, exactly as without the attributes.
    for key in ('symbol_position', 'symbol_angle', 'symbol_pin_length', 'symbol_body'):
        assert by_pin['4'][key] == plain_by_pin['4'][key]
    assert 'symbol_offset' not in by_pin['4'] and 'symbol_side' not in by_pin['4']
    # Negative twin: a pin that declared nothing gains nothing.
    assert not SYMBOL_PIN_ATTRIBUTE_KEYS & set(by_pin['1'])
    assert not any(SYMBOL_PIN_ATTRIBUTE_KEYS & set(row) for row in plain)
    # The kept attributes reach the pins of the composed symbol.
    pins, body = symbol_inputs(composed)
    placed = {p.pin.number: p.pin for p in layout_symbol(pins, body).pins}
    assert (placed['4'].graphic_style, placed['4'].hidden, placed['4'].text_size) == ('inverted', True, 1.0)
    assert (placed['1'].graphic_style, placed['1'].hidden, placed['1'].text_size) == ('line', False, None)


def test_restore_layout_keeps_the_attributes_and_removes_every_layout_key(qapp):
    tab = _tab()
    try:
        assert tab.edit_pin('1', graphic_style='inverted', hidden=True, text_size=1.0, rail='ground')
        # The user fields of the symbol (2026-11-19) survive the restore too.
        from kicadgen.generators.symbol import SymbolField
        assert tab.set_symbol_fields([SymbolField('MPN', 'X-1')])
        assert tab.edit_pin('1', position=(-12.7, 5.08), angle=0, length=1.27)
        assert tab.move_property('Value', 5.08, -12.7)
        before = _row(tab, '1')
        assert {'symbol_position', 'symbol_angle', 'symbol_body', 'symbol_pin_length', PROPERTIES_KEY} <= set(before)
        tab.reset_layout()
        rows = tab.draft_rows()
        after = _row(tab, '1')
        assert {key: after[key] for key in SYMBOL_PIN_ATTRIBUTE_KEYS} == ATTRIBUTES
        layout_keys = {'symbol_position', 'symbol_angle', 'symbol_body', 'symbol_offset', 'symbol_pin_length',
                       PROPERTIES_KEY}
        assert not any(layout_keys & set(row) for row in rows)
        # The 1.27 mm length suited the free position only: kept, the side
        # pin's connection point would leave the 2.54 mm grid and the reset
        # would give an invalid symbol (it did before the length went).
        assert tab._symbol is not None
        assert tab._symbol.pins[0].pin.graphic_style == 'inverted' and tab._symbol.pins[0].pin.hidden
        # Negative twin: a pin without attributes carries none after the reset
        # (the symbol's own fields are on every row by definition).
        from kicadgen.generators.symbol import SYMBOL_SHARED_DECLARED_KEYS
        assert not (SYMBOL_PIN_ATTRIBUTE_KEYS - SYMBOL_SHARED_DECLARED_KEYS) & set(_row(tab, '2'))
        assert _row(tab, '2')['symbol_fields'] == ATTRIBUTES['symbol_fields']
        # One user action, one undo step: the layout and the length come back.
        tab.undo()
        assert _row(tab, '1') == before
    finally:
        tab.deleteLater()


# ── draft_pending_changed ────────────────────────────────────────────────────

def _flips(tab):
    """Collect every value `draft_pending_changed` emits from now on."""
    flips = []
    tab.draft_pending_changed.connect(flips.append)
    return flips


def test_the_first_edit_emits_true_once_and_further_edits_emit_nothing(qapp):
    tab = _tab()
    try:
        flips = _flips(tab)
        assert tab.edit_pin('1', graphic_style='inverted')
        assert flips == [True] and tab.has_pending_edits()
        # Negative: the draft is already pending, more edits are no flip.
        assert tab.edit_pin('2', graphic_style='clock')
        assert tab.edit_pin('1', position=(-12.7, 5.08))
        tab.reset_layout()
        assert flips == [True]
    finally:
        tab.deleteLater()


def test_an_edit_that_changes_nothing_emits_nothing(qapp):
    """Negative: the current value committed again is no draft, so no flip."""
    tab = _tab()
    try:
        flips = _flips(tab)
        assert tab.edit_pin('1', graphic_style='line')
        tab.set_data('Board', [{'pin': str(i), 'name': chr(64 + i)} for i in range(1, 5)],
                     pad_ids=['1', '2', '3', '4'], force=True)
        assert flips == [] and not tab.has_pending_edits()
    finally:
        tab.deleteLater()


def test_undo_back_to_the_applied_state_emits_false_and_redo_true_again(qapp):
    tab = _tab()
    try:
        flips = _flips(tab)
        assert tab.edit_pin('1', graphic_style='inverted')
        assert tab.edit_pin('1', graphic_style='clock')
        tab.undo()
        assert flips == [True], 'one step back is still a pending draft'
        tab.undo()
        assert flips == [True, False] and not tab.has_pending_edits()
        tab.redo()
        assert flips == [True, False, True]
    finally:
        tab.deleteLater()


def test_apply_cancel_and_replaced_data_emit_false(qapp):
    tab = _tab()
    try:
        flips = _flips(tab)
        assert tab.edit_pin('1', graphic_style='inverted')
        tab.apply()
        assert flips == [True, False], 'applied: nothing pending'
        assert tab.edit_pin('1', graphic_style='clock')
        tab.discard_edits()
        assert flips == [True, False, True, False], '«Annulla» (cancel) drops the draft'
        assert tab.edit_pin('1', graphic_style='clock')
        # Another component replaces the data: its rows are the applied state.
        tab.set_data('Other', [{'pin': '1', 'name': 'Z'}], pad_ids=['1'])
        assert flips == [True, False, True, False, True, False]
    finally:
        tab.deleteLater()


def test_a_recovered_draft_emits_true(qapp):
    tab = _tab()
    try:
        flips = _flips(tab)
        draft = tab.draft_rows()
        draft[0]['name'] = 'RENAMED'
        tab._recoverable = draft
        tab.recover_draft()
        assert flips == [True] and tab.has_pending_edits()
    finally:
        tab.deleteLater()


# ── keys that do not act on pins ─────────────────────────────────────────────

def _press(tab, sequence):
    """Activate the view's shortcut bound to `sequence`, as the key would."""
    wanted = QKeySequence(sequence)
    shortcut = next(s for s in tab.view.findChildren(QShortcut) if s.key() == wanted)
    shortcut.activated.emit()


def _glyph_key():
    from kicadgen.generators.symbol_glyphs import catalogue
    return catalogue()[0].key


PINS_NOTICE = ('I pin non si eliminano, duplicano o copiano da tastiera. Il loro insieme viene dai pad del '
               'footprint: E apre il pin, le frecce spostano i pin selezionati, R e Maiusc+R li ruotano.')


@pytest.mark.parametrize('sequence', ['Delete', 'Ctrl+C', 'Ctrl+D', 'Ctrl+V'])
def test_a_key_that_does_not_act_on_pins_says_so_and_changes_nothing(qapp, sequence):
    tab = _tab()
    try:
        tab._select_pins({'1', '2'}, '1')
        before, steps = tab.draft_rows(), tab._history_index
        tab.set_status('')
        _press(tab, sequence)
        assert tab.status.text() == PINS_NOTICE
        assert tab.draft_rows() == before and tab._history_index == steps and not tab._clipboard
        assert tab._selection_ids() == {'1', '2'}, 'the selection is kept'
        # Negative: with nothing selected the key stays quiet.
        tab.clear_selection()
        tab.set_status('')
        _press(tab, sequence)
        assert tab.status.text() == ''
    finally:
        tab.deleteLater()


def test_what_the_notice_promises_works_on_the_same_selection(qapp, monkeypatch):
    """The text must be true: the arrows move the selected pins, R and Shift+R turn them, E opens the pin."""
    from PyQt6.QtWidgets import QDialog
    tab = _tab()
    try:
        tab._select_pins({'1', '2'}, '1')
        placed = {p.pin.number: (p.x, p.y, p.angle) for p in tab._symbol.pins}
        _press(tab, 'Up')
        moved = {p.pin.number: (p.x, p.y, p.angle) for p in tab._symbol.pins}
        assert all(moved[n][1] == pytest.approx(placed[n][1] + 2.54) for n in ('1', '2'))
        assert all(moved[n] == placed[n] for n in ('3', '4')), 'the other pins stay'
        tab.clear_selection()
        tab._select_pins({'1'}, '1')
        _press(tab, 'R')
        turned = next(p.angle for p in tab._symbol.pins if p.pin.number == '1')
        assert turned != moved['1'][2]
        _press(tab, 'Shift+R')
        assert next(p.angle for p in tab._symbol.pins if p.pin.number == '1') == moved['1'][2]
        opened = []
        monkeypatch.setattr(QDialog, 'exec', lambda dialog: opened.append(dialog.windowTitle()) or 0)
        _press(tab, 'E')
        assert len(opened) == 1, 'E opens the dialog of the selected pin'
    finally:
        tab.deleteLater()


def test_with_an_element_selected_the_keys_act_on_it_as_before(qapp):
    """Negative twin of the notice: Delete, copy, duplicate and paste do their work and do not mention pins."""
    tab = _tab()
    try:
        assert tab.place_glyph(_glyph_key(), 20, 20)
        assert tab.selected_graphics() == [0]
        _press(tab, 'Ctrl+C')
        assert len(tab._clipboard) == 1 and tab.status.text() != PINS_NOTICE
        _press(tab, 'Ctrl+D')
        assert len(tab.graphics()) == 2 and tab.status.text() != PINS_NOTICE
        _press(tab, 'Delete')
        assert len(tab.graphics()) == 1 and tab.status.text() != PINS_NOTICE
        # A filled clipboard is pasted whatever is selected, pins included.
        tab._select_pins({'1'}, '1')
        _press(tab, 'Ctrl+V')
        assert len(tab.graphics()) == 2 and tab.status.text() != PINS_NOTICE
    finally:
        tab.deleteLater()


def test_a_selection_of_pins_and_elements_is_acted_on_through_its_elements(qapp):
    """The interface never selects both; forced here, Delete removes the element and says nothing about pins."""
    tab = _tab()
    try:
        assert tab.place_glyph(_glyph_key(), 20, 20)
        tab._selected_pins, tab._selected_pin = {'1'}, '1'
        assert tab.selected_graphics() == [0] and tab._selection_ids() == {'1'}
        tab.set_status('')
        _press(tab, 'Delete')
        assert tab.graphics() == [] and tab.status.text() != PINS_NOTICE
        assert [row['pin'] for row in tab.draft_rows()] == ['1', '2', '3', '4']
    finally:
        tab.deleteLater()
