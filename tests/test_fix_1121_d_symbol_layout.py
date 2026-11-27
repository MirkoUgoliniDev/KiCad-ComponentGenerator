"""@brief Findings SY-L1, SY-L2, SY-L3 and G10-4 of the 2026-11-21 adversarial review of `generators/symbol.py`.

SY-L1: `row_stack_groups` read the groups of rows that do not lay out from
the stored keys, and a damaged row whose `symbol_side` held a list or a dict
raised `TypeError: unhashable type` instead of answering.

SY-L2: `place_added_pins` walked the left and right edges of a fixed body
from the top down, so on a body with headroom a new pin landed ABOVE the
existing run and the saved right side read 5, 3, 4, 6. A new pin now takes
the first free slot past the last pin of its side, then the slots before.

SY-L3: on an automatic body (no `symbol_body`) an automatic pin that fell on
the slot of a pin with an offset of its own was judged as a stack and
refused with «make the names equal»; it is now refused as a pin without
room (`NoRoomForPinError`, remedy «Ripristina disposizione»), as on a fixed
body, while pins the user really stacked are still judged as a stack.

G10-4: the growth bound of `place_added_pins` (`ADDED_PIN_GROWTH_LIMIT`) is
relative to the stored body; its consequence on the smallest bodies is
pinned here: the refusal names a new pin and carries the remedy.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""

from __future__ import annotations

import pytest

from kicadgen.generators import symbol as S
from kicadgen.generators.symbol import NoRoomForPinError, PinStackError, SymbolPin


def _layout(rows):
    """The layout the symbol editor draws for `rows` (its sides for rows without one)."""
    pins, body = S.symbol_inputs(S._editor_sides(rows))
    return S.layout_symbol(pins, body, names_hidden=S.symbol_pin_names_hidden(rows))


def _points(layout):
    """{pin number: (x, y, angle)} of a layout, mm rounded to 0.1 um."""
    return {p.pin.number: (round(p.x, 4), round(p.y, 4), p.angle) for p in layout.pins}


def _right_column_top_down(layout):
    """Pin numbers of the right column read from the top down (the symbol's Y axis points up)."""
    right = [p for p in layout.pins if S.pin_side(p) == 'right']
    return [p.pin.number for p in sorted(right, key=lambda p: -p.y)]


# --- SY-L1 ------------------------------------------------------------------


@pytest.mark.parametrize('damaged', [['left'], {'side': 'left'}])
def test_row_stack_groups_answers_for_an_unhashable_side(damaged):
    """A list or dict in `symbol_side` no longer raises: two rows with the SAME damaged side and offset are one group."""
    rows = [{'pin': '1', 'name': 'A', 'symbol_side': damaged, 'symbol_offset': 2.54},
            {'pin': '2', 'name': 'A', 'symbol_side': damaged, 'symbol_offset': 2.54},
            {'pin': '3', 'name': 'B'}]
    assert S.row_stack_groups(rows) == [('1', '2')]
    # The caller that settles stack flags reads the same groups.
    assert S.rows_without_orphan_stack_flags(rows, rows) is not None


def test_row_stack_groups_keeps_different_damaged_sides_apart():
    """Negative: a list and a dict side with the same offset are different stored keys, not a shared point."""
    rows = [{'pin': '1', 'name': 'A', 'symbol_side': ['left'], 'symbol_offset': 2.54},
            {'pin': '2', 'name': 'A', 'symbol_side': {'side': 'left'}, 'symbol_offset': 2.54}]
    assert S.row_stack_groups(rows) == []


# --- SY-L2 ------------------------------------------------------------------


def test_added_pins_continue_the_run_below_the_last_pin():
    """A fixed body with headroom: new pins 5 and 6 go below pin 4, the right side reads 3, 4, 5, 6; no old pin moves."""
    rows = [{'pin': str(i), 'name': f'P{i}', 'symbol_body': [15.24, 15.24]} for i in range(1, 5)]
    before = _points(_layout(rows))
    new = [dict(row) for row in rows] + [{'pin': '5', 'name': ''}, {'pin': '6', 'name': ''}]
    placed = S.place_added_pins(new, ['5', '6'], previous=rows)
    after = _layout(placed)
    assert _right_column_top_down(after) == ['3', '4', '5', '6']
    points = _points(after)
    assert all(points[number] == point for number, point in before.items())


def _pinned_right_side(offset_3, offset_4):
    """Rows of a 15.24 mm square body: 1, 2 on the left, 3 and 4 pinned on the right at the given offsets, 5 new."""
    body = [15.24, 15.24]
    rows = [{'pin': '1', 'name': 'P1', 'symbol_side': 'left', 'symbol_offset': 2.54, 'symbol_body': body},
            {'pin': '2', 'name': 'P2', 'symbol_side': 'left', 'symbol_offset': 0.0, 'symbol_body': body},
            {'pin': '3', 'name': 'P3', 'symbol_side': 'right', 'symbol_offset': offset_3, 'symbol_body': body},
            {'pin': '4', 'name': 'P4', 'symbol_side': 'right', 'symbol_offset': offset_4, 'symbol_body': body}]
    return rows, [dict(row) for row in rows] + [{'pin': '5', 'name': ''}]


def test_new_pin_takes_the_free_slot_past_the_run():
    """The run of the right side ends at -2.54 mm with -5.08 mm free: the new pin goes there, below the run."""
    previous, rows = _pinned_right_side(0.0, -2.54)
    placed = {row['pin']: row for row in S.place_added_pins(rows, ['5'], previous=previous)}
    assert (placed['5']['symbol_side'], placed['5']['symbol_offset']) == ('right', -5.08)
    assert _right_column_top_down(_layout(list(placed.values()))) == ['3', '4', '5']


def test_new_pin_uses_the_slot_above_when_the_run_reaches_the_edge():
    """Negative: the run already ends on the last slot (-5.08 mm), so the new pin takes the first free slot from the top."""
    previous, rows = _pinned_right_side(-5.08, -2.54)
    before = _points(_layout(previous))
    placed = S.place_added_pins(rows, ['5'], previous=previous)
    by_number = {row['pin']: row for row in placed}
    assert (by_number['5']['symbol_side'], by_number['5']['symbol_offset']) == ('right', 5.08)
    points = _points(_layout(placed))
    assert all(points[number] == point for number, point in before.items())


# --- SY-L3 ------------------------------------------------------------------


def test_automatic_pin_on_a_placed_pin_of_an_automatic_body_has_no_room():
    """No `symbol_body`: X, laid out automatically on the bottom slot of the hand-placed GND, is refused as a pin without room."""
    pins = [SymbolPin('1', 'GND', 'power_in', 'bottom', offset=0.0),
            SymbolPin('2', 'SIG', 'input', 'bottom')]
    with pytest.raises(NoRoomForPinError) as caught:
        S.layout_symbol(pins)
    assert caught.value.pin == '2'
    assert not isinstance(caught.value, PinStackError)
    # The message names the cause of an automatic body, not a fixed size,
    # and the same remedy as the fixed body's refusal.
    template = caught.value.text.template
    assert 'dimensioni fissate' not in template and 'Ripristina disposizione' in template


def test_automatic_pin_on_a_placed_pin_of_a_fixed_body_keeps_its_message():
    """The fixed-body refusal of the same coincidence still says that the body has a fixed size."""
    pins = [SymbolPin('1', 'GND', 'power_in', 'bottom', offset=0.0),
            SymbolPin('2', 'SIG', 'input', 'bottom')]
    with pytest.raises(NoRoomForPinError) as caught:
        S.layout_symbol(pins, (15.24, 15.24))
    assert caught.value.pin == '2'
    assert 'dimensioni fissate' in caught.value.text.template


def test_pins_the_user_stacked_on_an_automatic_body_are_still_judged_as_a_stack():
    """Negative: two PLACED pins on one point are a stack: legal with equal names and one visible, refused for the names otherwise."""
    legal = [SymbolPin('1', 'GND', 'power_in', 'bottom', offset=0.0),
             SymbolPin('2', 'GND', 'power_in', 'bottom', offset=0.0, hidden=True),
             SymbolPin('3', 'SIG', 'input', 'left')]
    assert len(S.pin_stacks(S.layout_symbol(legal).pins)) == 1
    renamed = [SymbolPin('1', 'GND', 'power_in', 'bottom', offset=0.0),
               SymbolPin('2', 'VSS', 'power_in', 'bottom', offset=0.0, hidden=True)]
    with pytest.raises(PinStackError) as caught:
        S.layout_symbol(renamed)
    assert not isinstance(caught.value, NoRoomForPinError)
    assert caught.value.problem == 'names'


def test_automatic_pin_on_its_own_slot_beside_a_placed_pin_lays_out():
    """Negative: when the automatic slot differs from the placed pin's, nothing is refused on an automatic body."""
    pins = [SymbolPin('1', 'GND', 'power_in', 'bottom', offset=2.54),
            SymbolPin('2', 'SIG', 'input', 'bottom')]
    points = _points(S.layout_symbol(pins))
    assert points['1'][0] != points['2'][0]


# --- G10-4 ------------------------------------------------------------------


def _added_to_two_pins(body, count):
    """Rows of a two-pin symbol on `body` plus `count` new pads, placed by `place_added_pins`."""
    rows = [{'pin': str(i), 'name': f'P{i}', 'symbol_body': list(body)} for i in (1, 2)]
    new = [dict(row) for row in rows] + [{'pin': str(i), 'name': ''} for i in range(3, 3 + count)]
    return S.place_added_pins(new, [str(i) for i in range(3, 3 + count)], previous=rows)


def test_smallest_body_refuses_past_its_relative_growth_and_names_a_new_pin():
    """A 10.16 mm square body can double its height only (left/right pins hold the width): 20 new pads do not fit, the refusal names a new pin."""
    placed = _added_to_two_pins((10.16, 10.16), 20)
    assert S.drawing_refused(placed)
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(placed)
    assert caught.value.pin not in ('1', '2')
    assert 'Ripristina disposizione' in caught.value.text.template
    # Nothing is half-placed, and the old pins kept their side.
    assert all(row.get('symbol_offset') is None for row in placed if row['pin'] not in ('1', '2'))


def test_taller_stored_body_takes_the_same_pads_within_its_growth():
    """Negative: the same 20 pads on a body stored 20.32 mm tall fit, because the bound is relative to the stored size."""
    placed = _added_to_two_pins((10.16, 20.32), 20)
    assert not S.drawing_refused(placed)
    layout = _layout(placed)
    assert len(layout.pins) == 22
    assert layout.height <= S.ADDED_PIN_GROWTH_LIMIT * 20.32 + 1e-6
    assert layout.width == pytest.approx(10.16)
