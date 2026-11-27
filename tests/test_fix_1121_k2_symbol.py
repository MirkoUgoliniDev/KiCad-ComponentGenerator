"""@brief Findings Q4-L5 and Q4-L6 of the 2026-11-21 review of `generators/symbol.py`.

Q4-L5: the free-slot search of `place_added_pins` (`_edge_occupancy`,
`_free_slot`) did not know the overlapping-lines rule of the layout
(`_refuse_overlapping_lines`). A free pin lying on one slot's line, without
standing on the slot, let the search offer that slot; the layout refused it
and the whole placement gave up with «no room» although other slots were
free. A slot is now free only when the layout would accept a pin there, and
a line that blocks one slot blocks only that one.

Q4-L6: the overlapping-lines refusal said «Due pin non possono occupare la
stessa posizione» (two pins cannot occupy the same position), naming no pin
although the connection points differ. It now names both pins and says that
their lines overlap.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""

from __future__ import annotations

import pytest

from kicadgen.generators import symbol as S

#: Body of the Q4-L5 cases: 15.24 mm square, half 7.62 mm, so each edge has
#: the slots -5.08 .. 5.08 mm and a default pin on the right slot at -5.08 mm
#: draws the line x 7.62 .. 10.16 mm at y -5.08 mm.
_BODY = [15.24, 15.24]


def _layout(rows):
    """The layout the symbol editor draws for `rows` (its sides for rows without one)."""
    pins, body = S.symbol_inputs(S._editor_sides(rows))
    return S.layout_symbol(pins, body, names_hidden=S.symbol_pin_names_hidden(rows))


def _points(layout):
    """{pin number: (x, y, angle)} of a layout, mm rounded to 0.1 um."""
    return {p.pin.number: (round(p.x, 4), round(p.y, 4), p.angle) for p in layout.pins}


def _side(number, side, offset, body=_BODY):
    """A row placed on `side` at `offset` mm of a fixed body."""
    return {'pin': number, 'name': f'P{number}', 'symbol_side': side, 'symbol_offset': offset,
            'symbol_body': list(body)}


def _free(number, x, y, angle, length=None, body=_BODY):
    """A row placed at a free position (connection point x, y mm) with an optional own length."""
    row = {'pin': number, 'name': f'F{number}', 'symbol_position': [x, y], 'symbol_angle': angle,
           'symbol_body': list(body)}
    if length is not None:
        row['symbol_pin_length'] = length
    return row


def _right_run_with(extra):
    """Rows 1, 2 on the left, 3, 4 on the right (run ending at -2.54 mm), the free pin `extra`; then the same plus new pad 5."""
    previous = [_side('1', 'left', 2.54), _side('2', 'left', 0.0),
                _side('3', 'right', 0.0), _side('4', 'right', -2.54), extra]
    return previous, [dict(row) for row in previous] + [{'pin': '5', 'name': ''}]


# --- Q4-L5 ------------------------------------------------------------------


@pytest.mark.parametrize('extra', [
    # Connection point on the body edge, pointing away from the body: the
    # line x 7.62 .. 10.16 IS the slot's line, the connection point is not.
    _free('6', 7.62, -5.08, 0),
    # Coming from outside, 3.81 mm long: line x 8.89 .. 12.7 covers part of
    # the slot's line, without reaching the edge (so it stands on no slot).
    _free('6', 12.7, -5.08, 180, 3.81),
], ids=['outward-on-the-edge', 'reaching-in-from-outside'])
def test_slot_covered_by_a_free_pin_line_is_skipped_and_another_slot_taken(extra):
    """Positive: the slot past the run (-5.08 mm) is covered by pin 6's line, so pad 5 takes another free slot; nothing old moves."""
    previous, rows = _right_run_with(extra)
    before = _points(_layout(previous))
    placed = S.place_added_pins(rows, ['5'], previous=previous)
    assert not S.drawing_refused(placed)
    by_number = {row['pin']: row for row in placed}
    side, offset = by_number['5']['symbol_side'], by_number['5']['symbol_offset']
    assert (side, offset) != ('right', -5.08), 'the covered slot is not offered'
    # The walk goes on past the covered slot: from the start of the right
    # edge, whose first slot (5.08 mm) is free.
    assert (side, offset) == ('right', 5.08)
    after = _points(_layout(placed))
    assert all(after[number] == point for number, point in before.items())


def test_slot_on_the_same_line_but_clear_of_the_free_pin_is_still_taken():
    """Negative: pin 6 lies on the same grid line (y -5.08) but far outside (x 12.7 .. 15.24): no common stretch, the slot stays free."""
    previous, rows = _right_run_with(_free('6', 15.24, -5.08, 180))
    before = _points(_layout(previous))
    placed = S.place_added_pins(rows, ['5'], previous=previous)
    assert not S.drawing_refused(placed)
    by_number = {row['pin']: row for row in placed}
    assert (by_number['5']['symbol_side'], by_number['5']['symbol_offset']) == ('right', -5.08)
    after = _points(_layout(placed))
    assert all(after[number] == point for number, point in before.items())


def test_free_slot_reads_the_lines_of_the_layout():
    """`_free_slot` alone: the covered slot is skipped, and with the free pin removed it is the one chosen."""
    covered, _rows = _right_run_with(_free('6', 7.62, -5.08, 0))
    pins, body = S.symbol_inputs(S._editor_sides(covered))
    assert S._free_slot(S.layout_symbol(pins, body), 'right') == 5.08
    clear = covered[:-1]
    pins, body = S.symbol_inputs(S._editor_sides(clear))
    assert S._free_slot(S.layout_symbol(pins, body), 'right') == -5.08


def _small_body_rows():
    """A 10.16 mm square body whose every slot is taken: by a pin standing on it, or covered by a free pin's line.

    Pins stand on each of the four edges, so the body cannot grow without
    moving one of them; the slots left by the side pins (right -2.54, top
    and bottom -2.54 and 2.54) are each covered by a free pin pointing away
    from the body from the slot's edge point.
    """
    body = [10.16, 10.16]
    previous = [_side('1', 'left', 2.54, body), _side('2', 'left', 0.0, body), _side('3', 'left', -2.54, body),
                _side('4', 'right', 2.54, body), _side('5', 'right', 0.0, body),
                _side('6', 'top', 0.0, body), _side('7', 'bottom', 0.0, body),
                _free('8', 5.08, -2.54, 0, body=body),
                _free('9', -2.54, 5.08, 90, body=body), _free('10', 2.54, 5.08, 90, body=body),
                _free('11', -2.54, -5.08, 270, body=body), _free('12', 2.54, -5.08, 270, body=body)]
    return previous, [dict(row) for row in previous] + [{'pin': '13', 'name': ''}]


def test_no_free_slot_left_is_still_refused_naming_the_new_pin():
    """Negative: every slot is stood on or covered and the body cannot grow, so pad 13 is refused; no old pin moves."""
    previous, rows = _small_body_rows()
    before = _points(_layout(previous))
    placed = S.place_added_pins(rows, ['13'], previous=previous)
    assert S.drawing_refused(placed)
    with pytest.raises(S.NoRoomForPinError) as caught:
        _layout(placed)
    assert caught.value.pin == '13'
    by_number = {row['pin']: row for row in placed}
    assert by_number['13'].get('symbol_offset') is None, 'nothing is half-placed'
    # The old rows come back as they were.
    assert all(by_number[row['pin']] == row for row in previous)
    assert _points(_layout(previous)) == before


# --- Q4-L6 ------------------------------------------------------------------


def test_overlapping_free_pins_are_refused_naming_both_pins():
    """Positive: pins 10 and 9 lie on one line with different points; the message names both, in natural order, and says the lines overlap."""
    rows = [_free('10', -10.16, 0.0, 0, 5.08), _free('9', -7.62, 0.0, 0, 2.54)]
    with pytest.raises(S.SymbolError) as caught:
        _layout(rows)
    assert not isinstance(caught.value, S.NoRoomForPinError)
    text = caught.value.text
    assert text.values == {'first': '9', 'second': '10'}
    assert 'si sovrappongono' in text.template
    assert str(caught.value).startswith('The lines of pins 9 and 10 overlap')


def test_one_slot_with_two_lengths_is_refused_naming_both_pins():
    """Positive: the slot check of the layout (one slot, two lengths) gives the same refusal with both numbers."""
    pins = [S.SymbolPin('A1', 'X', 'passive', 'left', 0.0),
            S.SymbolPin('B2', 'Y', 'passive', 'left', 0.0, length=5.08)]
    with pytest.raises(S.SymbolError) as caught:
        S.layout_symbol(pins)
    assert 'A1' in str(caught.value) and 'B2' in str(caught.value)
    assert 'overlap' in str(caught.value)


@pytest.mark.parametrize('second', [
    # Parallel, one grid step above: never on the same line.
    _free('2', -10.16, 2.54, 0, 5.08),
    # Same line, touching end to end at -5.08: no stretch in common.
    _free('2', -5.08, 0.0, 0, 2.54),
], ids=['parallel', 'touching'])
def test_pins_whose_lines_do_not_overlap_are_not_refused(second):
    """Negative: no collinear stretch longer than zero, so the pair lays out as drawn."""
    rows = [_free('1', -10.16, 0.0, 0, 5.08), second]
    assert not S.drawing_refused(rows)
    assert set(_points(_layout(rows))) == {'1', '2'}
