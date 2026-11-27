"""@brief «Disponi per funzione»: the pins of a box symbol arranged by their declared electrical function (KLC S4.2).

Each rule has a positive case and a negative twin that differ for a
structural reason:

- placement reads DECLARED attributes only: the electrical type and, for a
  power pin, the declared supply rail; the same pins with misleading names
  land in the same places;
- rail declared against rail not declared: with it a supply goes to the top
  or the bottom, without it the pin stays on a side and is counted;
- type confirmed against type never confirmed: the first is placed, the
  second keeps its side and is counted;
- the command is explicit: a project opens with the layout it had, and the
  default layout is not changed by the command existing;
- the result is a valid symbol (grid, no coincidence, body large enough, no
  KLC finding) that keeps every declared attribute, drawn element and stack;
- the command is one undo step and is disabled, with the reason, for a
  composed functional symbol and without pins.
"""

from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QComboBox, QDialog, QDialogButtonBox

from kicadgen.generators.symbol import (PIN_GRID_MM, PIN_RAIL_KEY, PIN_RAILS, PROPERTIES_KEY, arrange_by_function,
                                        layout_symbol, pin_rail_of, serialize_symbol, symbol_inputs)
from kicadgen.gui.symbol_tab import ARRANGE_SOURCE, SymbolTab, _RAIL_LABELS
from kicadgen.services import klc_checks

SIDE = {0: 'left', 180: 'right', 270: 'top', 90: 'bottom'}


def _rows(spec, names=None):
    """Rows from (type, rail) pairs, numbered 1.., in the default two columns, every type confirmed."""
    rows = []
    for index, (kind, rail) in enumerate(spec):
        row = {'pin': str(index + 1), 'name': (names or {}).get(index + 1, f'P{index + 1}'),
               'electrical_type': kind, 'electrical_type_reviewed': True,
               'symbol_side': 'left' if index < (len(spec) + 1) // 2 else 'right'}
        if rail:
            row[PIN_RAIL_KEY] = rail
        rows.append(row)
    return rows


def _arrange(rows, unconfirmed=()):
    return arrange_by_function(rows, layout_symbol(*symbol_inputs(rows)), unconfirmed)


def _sides(rows):
    """{pin number: side} of the laid-out rows, read from the pin angles, plus the layout."""
    layout = layout_symbol(*symbol_inputs(rows))
    return {p.pin.number: SIDE[p.angle] for p in layout.pins}, layout


SPEC = [('output', None), ('power_in', 'ground'), ('input', None), ('power_in', 'positive'),
        ('tri_state', None), ('open_collector', None), ('open_emitter', None), ('power_out', 'negative'),
        ('input', None)]


def test_declared_types_and_rails_decide_the_sides():
    result = _arrange(_rows(SPEC))
    sides, layout = _sides(result.rows)
    assert sides == {'1': 'right', '2': 'bottom', '3': 'left', '4': 'top', '5': 'right', '6': 'right',
                     '7': 'right', '8': 'bottom', '9': 'left'}
    assert result.power_without_rail == () and result.unconfirmed == ()
    # Row order is kept inside a side: top to bottom on the right, as the rows come.
    right = sorted((p for p in layout.pins if SIDE[p.angle] == 'right'), key=lambda p: -p.y)
    assert [p.pin.number for p in right] == ['1', '5', '6', '7']


def test_the_pin_names_play_no_part():
    """The same types under names that suggest the opposite: the same placement."""
    misleading = {1: 'GND', 2: 'VCC', 3: 'OUT', 4: 'GND', 5: 'IN', 6: 'RX', 7: 'VDD', 8: '+5V', 9: 'TX'}
    plain = _sides(_arrange(_rows(SPEC)).rows)[0]
    assert _sides(_arrange(_rows(SPEC, misleading)).rows)[0] == plain


@pytest.mark.parametrize('kind, side', [('power_in', 'left'), ('power_out', 'right')])
def test_a_power_pin_without_a_declared_rail_stays_on_a_side_first_and_is_counted(kind, side):
    spec = [('input', None), ('output', None), (kind, None), ('input', None), ('output', None)]
    result = _arrange(_rows(spec, {3: 'GND'}))
    sides, layout = _sides(result.rows)
    assert sides['3'] == side and result.power_without_rail == ('3',)
    same_side = [p for p in layout.pins if SIDE[p.angle] == side]
    assert max(same_side, key=lambda p: p.y).pin.number == '3', 'grouped first on its side'
    # Positive twin: the same pin with its rail declared leaves the side and is not counted.
    spec[2] = (kind, 'ground')
    declared = _arrange(_rows(spec, {3: 'GND'}))
    assert _sides(declared.rows)[0]['3'] == 'bottom' and declared.power_without_rail == ()


def test_an_unknown_stored_rail_reads_as_not_declared():
    assert [pin_rail_of({PIN_RAIL_KEY: rail}) for rail in PIN_RAILS] == list(PIN_RAILS)
    assert [pin_rail_of(row) for row in ({}, {PIN_RAIL_KEY: 'GND'}, {PIN_RAIL_KEY: 1}, {PIN_RAIL_KEY: None})] == [None] * 4
    rows = _rows([('power_in', None), ('input', None)])
    rows[0][PIN_RAIL_KEY] = 'top'
    assert _arrange(rows).power_without_rail == ('1',)


def test_a_pin_whose_type_nobody_confirmed_keeps_its_side_and_is_counted():
    spec = [('output', None), ('input', None), ('input', None), ('output', None)]
    rows = _rows(spec)
    # Pin 4 is typed output and stands on the right; pin 3 is typed input and stands on the right too.
    before = _sides(rows)[0]
    assert before == {'1': 'left', '2': 'left', '3': 'right', '4': 'right'}
    result = _arrange(rows, unconfirmed={'1', '3'})
    sides = _sides(result.rows)[0]
    assert sides['1'] == 'left' and sides['3'] == 'right', 'unconfirmed: they stay where they are'
    assert sides['2'] == 'left' and sides['4'] == 'right'
    assert result.unconfirmed == ('1', '3')
    # Positive twin: the same pins confirmed are placed by their type.
    confirmed = _arrange(rows)
    assert _sides(confirmed.rows)[0] == {'1': 'right', '2': 'left', '3': 'left', '4': 'right'}
    assert confirmed.unconfirmed == ()


@pytest.mark.parametrize('kind', ['passive', 'unspecified', 'free', 'no_connect'])
def test_a_type_that_says_no_side_keeps_the_pin_on_its_side(kind):
    rows = _rows([('output', None), (kind, None), ('input', None), (kind, None)])
    sides = _sides(_arrange(rows).rows)[0]
    assert sides == {'1': 'right', '2': 'left', '3': 'left', '4': 'right'}


def test_bidirectional_pins_balance_the_sides_and_nothing_else():
    # Room on the lighter side: the whole group goes there.
    fits = _rows([('input', None)] * 3 + [('bidirectional', None)] * 2 + [('output', None)])
    assert [_sides(_arrange(fits).rows)[0][n] for n in ('4', '5')] == ['right', 'right']
    mirrored = _rows([('output', None)] * 3 + [('bidirectional', None)] * 2 + [('input', None)])
    assert [_sides(_arrange(mirrored).rows)[0][n] for n in ('4', '5')] == ['left', 'left']
    # No room: split in row order so the sides end level.
    alone = _rows([('bidirectional', None)] * 6)
    sides = _sides(_arrange(alone).rows)[0]
    assert [sides[str(n)] for n in range(1, 7)] == ['left'] * 3 + ['right'] * 3


def test_the_result_is_a_valid_symbol_with_groups_apart_and_no_klc_finding():
    rows = _rows(SPEC + [('bidirectional', None), ('passive', None), ('power_in', None)])
    result = _arrange(rows)
    sides, layout = _sides(result.rows)
    points = [(p.x, p.y) for p in layout.pins]
    assert len(points) == len(set(points)), 'no two pins on one point'
    assert all(abs(v / PIN_GRID_MM - round(v / PIN_GRID_MM)) < 1e-6 for point in points for v in point)
    for p in layout.pins:
        # Every pin ends on its body edge: the body is large enough.
        inner = {'left': -layout.width / 2, 'right': layout.width / 2}.get(SIDE[p.angle])
        if inner is not None:
            assert abs(p.y) < layout.height / 2 and abs(abs(p.x) - abs(inner)) == pytest.approx(PIN_GRID_MM)
        else:
            assert abs(p.x) < layout.width / 2 and abs(abs(p.y) - layout.height / 2) == pytest.approx(PIN_GRID_MM)
    # The no-rail supply (12) leads the left side, one empty step before the inputs.
    left = sorted((p for p in layout.pins if SIDE[p.angle] == 'left'), key=lambda p: -p.y)
    assert left[0].pin.number == '12' and left[0].y - left[1].y == pytest.approx(2 * PIN_GRID_MM)
    assert left[1].y - left[2].y == pytest.approx(PIN_GRID_MM), 'pins of one group adjacent'
    pins, body = symbol_inputs(result.rows)
    assert klc_checks.check_symbol_text(serialize_symbol('S', pins, body=body)) == []


def test_attributes_elements_and_stacks_are_kept_and_the_layout_is_computed_again():
    rows = _rows([('power_in', 'ground'), ('power_in', 'ground'), ('input', None), ('output', None)],
                 {1: 'G', 2: 'G'})
    graphics = [{'kind': 'placeholder'}]
    for row in rows:
        row.update(symbol_position=[-10.16, 2.54 * int(row['pin'])], symbol_angle=0, symbol_body=[15.24, 20.32],
                   symbol_graphics=graphics, **{PROPERTIES_KEY: {'Value': [0, 20]}})
    rows[1].update(symbol_position=[-10.16, 2.54], symbol_pin_hidden=True)      # stacked under pin 1
    rows[2].update(symbol_pin_style='clock', symbol_pin_text_size=1.0, symbol_pin_length=5.08)
    layout = layout_symbol(*symbol_inputs([{k: v for k, v in r.items() if k != 'symbol_graphics'} for r in rows]))
    result = arrange_by_function(rows, layout)
    by_pin = {row['pin']: row for row in result.rows}
    assert by_pin['3']['symbol_pin_style'] == 'clock' and by_pin['3']['symbol_pin_text_size'] == 1.0
    assert by_pin['2']['symbol_pin_hidden'] is True and by_pin['1'][PIN_RAIL_KEY] == 'ground'
    assert all(row['symbol_graphics'] == graphics for row in result.rows)
    for row in result.rows:
        assert not {'symbol_position', 'symbol_angle', 'symbol_pin_length', PROPERTIES_KEY} & set(row)
    arranged = layout_symbol(*symbol_inputs([{k: v for k, v in r.items() if k != 'symbol_graphics'}
                                             for r in result.rows]))
    at = {p.pin.number: (p.x, p.y, p.angle) for p in arranged.pins}
    assert at['1'] == at['2'] and at['1'][2] == 90, 'the stack went to the bottom as one pin'
    assert rows[0]['symbol_position'] == [-10.16, 2.54], 'the given rows are not modified'


# ── the editor ───────────────────────────────────────────────────────────────

def _tab(rows):
    tab = SymbolTab()
    tab.resize(1200, 800)
    tab.set_data('Board', rows, pad_ids=[row['pin'] for row in rows])
    return tab


def _plain(spec):
    """Rows as a project stores them before any layout: no symbol key at all."""
    return [{k: v for k, v in row.items() if k != 'symbol_side'} for row in _rows(spec)]


def test_a_project_opens_with_its_layout_and_the_command_is_what_arranges(qapp):
    spec = [('output', None), ('input', None), ('power_in', 'positive'), ('input', None)]
    tab = _tab(_plain(spec))
    try:
        opened = {p.pin.number: SIDE[p.angle] for p in tab._symbol.pins}
        assert opened == {'1': 'left', '2': 'left', '3': 'right', '4': 'right'}, 'the default two columns, untouched'
        assert not tab.has_pending_edits()
        action = tab.arrange_button.defaultAction()
        assert action.isEnabled() and action.toolTip() == tab.tx(ARRANGE_SOURCE)
        before, steps = tab.draft_rows(), tab._history_index
        action.trigger()
        assert {p.pin.number: SIDE[p.angle] for p in tab._symbol.pins} == {
            '1': 'right', '2': 'left', '3': 'top', '4': 'left'}
        assert tab._history_index == steps + 1, 'one undo step'
        assert tab.status.text() == tab.tx('Pin disposti per funzione.')
        tab.undo()
        assert tab.draft_rows() == before
    finally:
        tab.deleteLater()


def test_the_result_message_counts_what_could_not_be_placed_and_says_where_to_declare_it(qapp):
    rows = _plain([('power_in', None), ('power_in', None), ('input', None), ('passive', None)])
    del rows[3]['electrical_type_reviewed']
    tab = _tab(rows)
    try:
        assert tab.arrange_by_function()
        lines = tab.status.text().split('\n')
        assert len(lines) == 3
        assert lines[1].startswith('2 ') and '«Polarità alimentazione»' in lines[1]
        assert lines[2].startswith('1 ') and '«Tipo elettrico»' in lines[2]
        # Positive twin: with the rails declared and the type confirmed nothing is left to say.
        tab.edit_pin('1', rail='positive')
        tab.edit_pin('2', rail='ground')
        tab.table.cellWidget(3, 2).activated.emit(0)
        assert tab.arrange_by_function()
        assert tab.status.text() == tab.tx('Pin disposti per funzione.')
        assert {p.pin.number: SIDE[p.angle] for p in tab._symbol.pins}['1'] == 'top'
    finally:
        tab.deleteLater()


def test_the_command_is_disabled_with_its_reason_for_a_composed_symbol_and_without_pins(qapp):
    tab = _tab([])
    try:
        action = tab.arrange_button.defaultAction()
        assert not action.isEnabled() and action.toolTip() == tab.arrange_refusal() != tab.tx(ARRANGE_SOURCE)
        assert not tab.arrange_by_function()
        rows = _plain([('passive', None), ('passive', None)])
        for row in rows:
            row['symbol_composed'] = True
        tab.set_data('Relay', rows, pad_ids=['1', '2'], force=True)
        assert tab._symbol is not None
        assert not action.isEnabled() and '«Simbolo funzionale»' in action.toolTip()
        before = tab.draft_rows()
        assert not tab.arrange_by_function() and tab.draft_rows() == before
        # Negative twin: the same pins without the composed mark can be arranged.
        for row in rows:
            del row['symbol_composed']
        tab.set_data('Box', rows, pad_ids=['1', '2'], force=True)
        assert action.isEnabled() and tab.arrange_by_function()
    finally:
        tab.deleteLater()


def test_the_rail_is_declared_in_the_pin_dialog_only_for_power_pins(qapp, monkeypatch):
    tab = _tab(_plain([('power_in', None), ('input', None)]))
    try:
        seen = {}

        def run(number, choose):
            def script(dialog):
                combo = dialog.findChild(QComboBox, 'pin_rail')
                seen[number] = (combo.isEnabled(), [combo.itemData(i) for i in range(combo.count())],
                                combo.currentData(), combo.toolTip())
                if choose is not None:
                    combo.setCurrentIndex(combo.findData(choose))
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
            tab._select_pins({number}, number)
            monkeypatch.setattr(QDialog, 'exec', script)
            tab._edit_selected_pin()

        steps = tab._history_index
        run('1', 'ground')
        assert seen['1'][:3] == (True, ['', *PIN_RAILS], '')
        assert set(_RAIL_LABELS) == {'', *PIN_RAILS}
        assert next(r for r in tab.draft_rows() if r['pin'] == '1')[PIN_RAIL_KEY] == 'ground'
        assert tab._history_index == steps + 1
        # Negative twin: for another type the field is disabled and says which types it is for.
        run('2', None)
        assert seen['2'][0] is False and '«Tipo elettrico»' in seen['2'][3]
        assert PIN_RAIL_KEY not in next(r for r in tab.draft_rows() if r['pin'] == '2')
        # '' clears a declared rail; an unknown value is refused and nothing is written.
        assert not tab.edit_pin('1', rail='GND')
        assert tab.edit_pin('1', rail='')
        assert PIN_RAIL_KEY not in next(r for r in tab.draft_rows() if r['pin'] == '1')
    finally:
        tab.deleteLater()


# ── no pin texts overlap in the arranged symbol (review 2026-11-19, finding 2) ─

def _sized_rows(counts, length, char):
    """Rows of `counts` = (inputs, outputs, positive supplies, grounds), each name `length` characters of `char`.

    The pin number ends every name, so the names differ; `char` sets how wide
    the glyphs are in KiCad's stroke font (`A` a capital of average width,
    `W`, `M` and `m` the widest).
    """
    rows, number = [], 1
    for (kind, rail), count in zip((('input', None), ('output', None), ('power_in', 'positive'),
                                    ('power_in', 'ground')), counts):
        for _ in range(count):
            row = {'pin': str(number), 'name': (char * length)[:max(0, length - len(str(number)))] + str(number),
                   'electrical_type': kind, 'electrical_type_reviewed': True}
            if rail:
                row[PIN_RAIL_KEY] = rail
            rows.append(row)
            number += 1
    return rows


def _overlaps(tab):
    return [pins for kind, _text, pins in tab.review_issue_items() if kind == 'text_overlap']


@pytest.mark.parametrize('counts', [(1, 1, 1, 1), (3, 2, 1, 1), (8, 7, 2, 4), (0, 0, 1, 1), (0, 2, 5, 4),
                                    (3, 0, 5, 0), (8, 0, 0, 4)])
@pytest.mark.parametrize('length, char', [(2, 'A'), (8, 'A'), (12, 'W'), (16, 'M'), (6, 'm')])
def test_the_arranged_symbol_has_no_overlapping_pin_texts(qapp, counts, length, char):
    """Property over pin counts on every edge and name lengths and widths: the
    body is sized from the same text extent the editor draws (KiCad's
    advance), so no name meets another, top and bottom names included."""
    tab = _tab(_sized_rows(counts, length, char))
    try:
        assert tab.arrange_by_function()
        assert _overlaps(tab) == []
        assert tab.status.text() == tab.tx('Pin disposti per funzione.'), 'no overlap left to report'
    finally:
        tab.deleteLater()


def test_a_body_that_ignores_the_names_overlaps(qapp):
    """Negative control: the same arranged pins in a body fixed at a size the
    pin counts allow, regardless of the names, do overlap, and the check sees
    it: what clears the overlaps above is the sizing, not the check."""
    rows = _sized_rows((3, 2, 2, 2), 12, 'W')
    tab = _tab(rows)
    try:
        assert tab.arrange_by_function()
        arranged = tab.draft_rows()
        assert _overlaps(tab) == []
        assert arranged[0]['symbol_body'][0] > 20.32, 'the arranged body was widened for the names'
        # The arranged pins with the body squeezed to a size the pin COUNTS
        # allow but the names do not: they no longer fit.
        squeezed = [dict(row, symbol_body=[20.32, 15.24]) for row in arranged]
        other = _tab(squeezed)
        try:
            assert other._symbol is not None, 'still a valid symbol: only the texts collide'
            assert _overlaps(other), 'the overlap check sees colliding names'
        finally:
            other.deleteLater()
    finally:
        tab.deleteLater()


def test_the_status_line_counts_overlaps_the_arrangement_could_not_clear(qapp, monkeypatch):
    """When an overlap remains (forced here by one extra text area on top of
    another), the success line says how many and which handle clears them."""
    tab = _tab(_sized_rows((2, 2, 0, 0), 4, 'A'))
    try:
        original = SymbolTab.review_issue_items

        def with_overlap(self):
            return [*original(self), ('text_overlap', 'x', ('1', '2'))]
        monkeypatch.setattr(SymbolTab, 'review_issue_items', with_overlap)
        assert tab.arrange_by_function()
        lines = tab.status.text().split('\n')
        assert lines[-1] == tab.tx('{count} coppie di testi dei pin si sovrappongono ancora: allarga il corpo '
                                   'trascinando una maniglia del riquadro, oppure sposta i pin.').format(count=1)
    finally:
        tab.deleteLater()
