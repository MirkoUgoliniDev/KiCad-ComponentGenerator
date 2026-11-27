"""@brief Findings RK2-M1 and RK2-L1 of the 2026-11-21 review of `place_added_pins` (`generators/symbol.py`).

RK2-M1: when every edge was full the body grew, but the pins placed earlier
in the SAME call on a top or bottom edge moved outward with the growing edge
without being checked against the free pins: their new connection point could
be a free pin's, the final layout refused the stack and the whole placement
gave up with «no room» although the grown body had room. After a growth every
pin of the call is now laid out again on the grown body; the pins that existed
before the call never move.

RK2-L1: the free-slot search judged every new pin at the default length,
while the layout draws a row that carries its own `symbol_pin_length` with
that length: the search offered a slot whose real connection point (or line)
met another pin and the layout refused it. The slot is now judged with the
row's own length.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""

from __future__ import annotations

import pytest

from kicadgen.generators import symbol as S

#: Smallest body the layout accepts (10.16 mm square): each edge has three
#: slots, -2.54, 0 and 2.54 mm, so six pins fill the left and right edges.
_SMALL = [10.16, 10.16]
#: Body of the RK2-L1 cases: 15.24 mm square, half 7.62 mm, each edge has the
#: slots -5.08 .. 5.08 mm.
_BODY = [15.24, 15.24]
#: The pads added in the RK2-M1 cases: seven, two more than the five slots
#: the top and bottom edges of the small body offer.
_NEW = [str(number) for number in range(7, 14)]


def _layout(rows):
    """The layout the symbol editor draws for `rows` (its sides for rows without one)."""
    pins, body = S.symbol_inputs(S._editor_sides(rows))
    return S.layout_symbol(pins, body, names_hidden=S.symbol_pin_names_hidden(rows))


def _points(layout):
    """{pin number: (x, y, angle)} of a layout, mm rounded to 0.1 um."""
    return {p.pin.number: (round(p.x, 4), round(p.y, 4), p.angle) for p in layout.pins}


def _side(number, side, offset, body):
    """A row placed on `side` at `offset` mm of a fixed body."""
    return {'pin': number, 'name': f'P{number}', 'symbol_side': side, 'symbol_offset': offset,
            'symbol_body': list(body)}


def _free(number, x, y, angle, body, length=None):
    """A row placed at a free position (connection point x, y mm) with an optional own length."""
    row = {'pin': number, 'name': f'F{number}', 'symbol_position': [x, y], 'symbol_angle': angle,
           'symbol_body': list(body)}
    if length is not None:
        row['symbol_pin_length'] = length
    return row


def _two_full_columns(body, extra=()):
    """Pins 1-3 on the left and 4-6 on the right of `body` (both edges full on the small body), plus `extra` rows."""
    return [_side('1', 'left', 2.54, body), _side('2', 'left', 0.0, body), _side('3', 'left', -2.54, body),
            _side('4', 'right', 2.54, body), _side('5', 'right', 0.0, body), _side('6', 'right', -2.54, body),
            *extra]


def _with_new_pads(previous, numbers):
    """The rows the editor loads: copies of `previous` plus a bare row for each new pad number."""
    return [dict(row) for row in previous] + [{'pin': number, 'name': ''} for number in numbers]


# --- RK2-M1 -----------------------------------------------------------------


def test_pins_placed_before_a_growth_are_laid_out_again_on_the_grown_body():
    """Positive: once the body grows, the top slot 0 connects at pin 20's point; all seven pads are placed, nothing old moves.

    Pin 20 (2.54 mm, pointing down from (0, 10.16)) ends at y 7.62, clear of
    the small body. The small body offers five free slots for seven pads, so
    the height grows to 15.24 mm: its top edge reaches y 7.62 and a pin on
    the top slot 0 would connect at (0, 10.16), pin 20's own point. A pin put
    there before the growth used to follow the edge and make the final layout
    refuse everything; laid out again on the grown body, no new pin goes there.
    """
    previous = _two_full_columns(_SMALL, [_free('20', 0.0, 10.16, 270, _SMALL)])
    before = _points(_layout(previous))
    placed = S.place_added_pins(_with_new_pads(previous, _NEW), _NEW, previous=previous)
    assert not S.drawing_refused(placed)
    by_number = {row['pin']: row for row in placed}
    assert all(by_number[number].get('symbol_side') and by_number[number].get('symbol_offset') is not None
               for number in _NEW)
    assert placed[0]['symbol_body'] == [10.16, 15.24]
    after = _points(_layout(placed))
    assert {number: after[number] for number in before} == before
    # No new pin shares pin 20's connection point.
    assert all(after[number][:2] != (0.0, 10.16) for number in _NEW)


def test_new_pins_after_a_growth_stand_where_a_placement_on_the_final_body_puts_them():
    """Positive (contract): the new pins after a growth are those of a placement made directly on the grown body."""
    previous = _two_full_columns(_SMALL, [_free('20', 0.0, 10.16, 270, _SMALL)])
    grown = S.place_added_pins(_with_new_pads(previous, _NEW), _NEW, previous=previous)
    final_body = grown[0]['symbol_body']
    assert final_body != _SMALL
    direct_previous = _two_full_columns(final_body, [_free('20', 0.0, 10.16, 270, final_body)])
    direct = S.place_added_pins(_with_new_pads(direct_previous, _NEW), _NEW, previous=direct_previous)

    def slots(rows):
        """{number: (side, offset)} of the new pins."""
        return {row['pin']: (row['symbol_side'], row['symbol_offset']) for row in rows if row['pin'] in _NEW}
    assert slots(grown) == slots(direct)


@pytest.mark.parametrize('previous, numbers', [
    # Pin 20 is 5.08 mm long: its inner end stands on the top edge, so a
    # taller body would swallow it, and the left and right pins forbid a
    # wider one. Five free slots, seven pads, no growth possible.
    (_two_full_columns(_SMALL, [_free('20', 0.0, 10.16, 270, _SMALL, 5.08)]), _NEW),
    # No free pin at all, but far more pads than the growth bound admits
    # (the height at most doubles, the width is held by the side pins).
    (_two_full_columns(_SMALL), [str(number) for number in range(7, 40)]),
], ids=['growth-would-swallow-a-free-pin', 'past-the-growth-bound'])
def test_no_room_on_any_allowed_body_is_refused_cleanly_with_old_rows_unchanged(previous, numbers):
    """Negative: when no allowed body has room the call raises nothing, places nothing and moves no old row."""
    placed = S.place_added_pins(_with_new_pads(previous, numbers), numbers, previous=previous)
    assert S.drawing_refused(placed)
    by_number = {row['pin']: row for row in placed}
    for row in previous:
        assert by_number[row['pin']] == row
    assert all(not S._has_place(by_number[number]) for number in numbers)
    with pytest.raises(S.NoRoomForPinError):
        _layout(placed)


# --- RK2-L1 -----------------------------------------------------------------


def _right_run(extra=()):
    """Pins 1, 2 left and 3, 4 right on the 15.24 mm body (right run ending at -2.54 mm), plus `extra` rows."""
    return [_side('1', 'left', 2.54, _BODY), _side('2', 'left', 0.0, _BODY),
            _side('3', 'right', 0.0, _BODY), _side('4', 'right', -2.54, _BODY), *extra]


@pytest.mark.parametrize('blocker', [
    # Connection point (12.7, -5.08): where a 5.08 mm pin on the right slot
    # -5.08 connects; a 2.54 mm pin there would only touch its inner end.
    _free('6', 12.7, -5.08, 180, _BODY),
    # Line x 11.43 .. 15.24: it covers the outer part of a 5.08 mm pin's line
    # (7.62 .. 12.7) and is clear of a 2.54 mm pin's (7.62 .. 10.16).
    _free('6', 15.24, -5.08, 180, _BODY, 3.81),
], ids=['own-length-point-taken', 'own-length-line-covered'])
def test_new_row_with_its_own_length_is_judged_with_that_length(blocker):
    """Positive: pad 5 is 5.08 mm long, so the slot past the run (-5.08 mm) meets pin 6 and another slot is taken."""
    previous = _right_run([blocker])
    before = _points(_layout(previous))
    rows = [dict(row) for row in previous] + [{'pin': '5', 'name': '', 'symbol_pin_length': 5.08}]
    placed = S.place_added_pins(rows, ['5'], previous=previous)
    assert not S.drawing_refused(placed)
    row = next(item for item in placed if item['pin'] == '5')
    assert (row['symbol_side'], row['symbol_offset']) != ('right', -5.08)
    after = _points(_layout(placed))
    assert {number: after[number] for number in before} == before


@pytest.mark.parametrize('extra, length', [
    # Same 5.08 mm pad, no pin 6: the slot past the run is free.
    ((), 5.08),
    # Pin 6 still there, but the pad has the default length: its point and
    # line stop at x 10.16 and only touch pin 6's line end to end.
    ((_free('6', 12.7, -5.08, 180, _BODY),), None),
], ids=['no-neighbour', 'default-length'])
def test_slot_past_the_run_is_taken_when_the_row_length_meets_no_pin(extra, length):
    """Negative: without a pin where the pad's own length reaches, pad 5 takes the slot past the run."""
    previous = _right_run(extra)
    new_row = {'pin': '5', 'name': ''}
    if length is not None:
        new_row['symbol_pin_length'] = length
    placed = S.place_added_pins([dict(row) for row in previous] + [new_row], ['5'], previous=previous)
    assert not S.drawing_refused(placed)
    row = next(item for item in placed if item['pin'] == '5')
    assert (row['symbol_side'], row['symbol_offset']) == ('right', -5.08)
    reach = 7.62 + (length or S.PIN_GRID_MM)
    assert _points(_layout(placed))['5'] == (round(reach, 4), -5.08, 180)


# CONTRACT CHANGED (review of 2026-11-21, RL2-L3): `_row_pin_length` now accepts
# exactly what the layout (`normalize_pins`) accepts. Text ('3.81') and numbers off
# the 1.27 mm step (3.0) or past 12.7 mm used to be read as lengths although the
# layout refuses them; they now fall back to the default, like any refused value.
@pytest.mark.parametrize('row, expected', [
    ({'symbol_pin_length': 5.08}, 5.08),
    ({'symbol_pin_length': 3.81}, 3.81),
    ({'symbol_pin_length': 12.7}, 12.7),
    ({'symbol_pin_length': '3.81'}, S.PIN_GRID_MM),
    ({'symbol_pin_length': 3.0}, S.PIN_GRID_MM),
    ({'symbol_pin_length': 15.24}, S.PIN_GRID_MM),
    ({}, S.PIN_GRID_MM),
    ({'symbol_pin_length': None}, S.PIN_GRID_MM),
    ({'symbol_pin_length': 'long'}, S.PIN_GRID_MM),
    ({'symbol_pin_length': -2.54}, S.PIN_GRID_MM),
    ({'symbol_pin_length': float('nan')}, S.PIN_GRID_MM),
    ({'symbol_pin_length': True}, S.PIN_GRID_MM),
])
def test_row_pin_length_reads_the_own_length_or_the_default(row, expected):
    """`_row_pin_length`: an own length the layout accepts is used, anything else falls back to the default."""
    assert S._row_pin_length(row) == pytest.approx(expected)
