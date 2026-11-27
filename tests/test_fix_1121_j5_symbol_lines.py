"""@brief Review 2026-11-21, S3-F5: two pin lines lying on each other are refused whatever placed the pins.

The slot check of `_layout_symbol` saw two pins on one line only when both
were placed by side and offset; a free-position pin (`symbol_position`)
over an automatic pin's line, without sharing its connection point, was
accepted and `drawing_refused` said False. Positive cases: an overlapping
free pin is refused (NoRoomForPinError naming the automatic pin, as the slot
check does), two overlapping free pins are refused with a message naming
both (Q4-L6 of the same review), a pin pointing the other way along the same
line is refused too. Negative cases, structurally different: lines that only
touch end to end, a parallel line one grid step away, the same line without
a common stretch, and a legal stack (shared connection point) still lay out.
"""
from __future__ import annotations

import pytest

from kicadgen.generators import symbol as S


def _lay(rows):
    """Lay out `rows` as the symbol editor does (strict layout, editor sides)."""
    pins, body = S.symbol_inputs(S._editor_sides(rows))
    return S.layout_symbol(pins, body, names_hidden=S.symbol_pin_names_hidden(rows))


def _base():
    """Four automatic passive pins: pin 1 at (-7.62, 2.54), angle 0, length 2.54 (line -7.62 .. -5.08).

    The sides are stored, so a fifth row does not redistribute them
    (`_editor_sides` only gives sides to rows without one).
    """
    return [{'pin': str(i), 'name': f'P{i}', 'electrical_type': 'passive',
             'symbol_side': 'left' if i <= 2 else 'right'} for i in range(1, 5)]


def _free(number, x, y, angle, length, name='Q'):
    """A pin placed at a free position with its own length."""
    return {'pin': number, 'name': name, 'electrical_type': 'passive', 'symbol_position': [x, y],
            'symbol_angle': angle, 'symbol_pin_length': length}


def test_the_automatic_pin_one_is_where_the_cases_assume():
    """The cases below rely on pin 1's line; if the automatic layout changes, they must be re-derived."""
    pin = {p.pin.number: p for p in _lay(_base()).pins}['1']
    assert (pin.x, pin.y, pin.angle, S.pin_length_of(pin.pin, 2.54)) == (-7.62, 2.54, 0, 2.54)


def test_a_free_pin_over_an_automatic_pin_line_is_refused():
    """Positive: line -10.16 .. -5.08 covers pin 1's line -7.62 .. -5.08 with another connection point."""
    rows = _base() + [_free('5', -10.16, 2.54, 0, 5.08)]
    with pytest.raises(S.NoRoomForPinError) as caught:
        _lay(rows)
    assert caught.value.pin == '1', "the pin without a place is the automatic one"
    assert S.drawing_refused(rows)


def test_a_free_pin_pointing_the_other_way_along_the_line_is_refused():
    """Positive: from -5.08 back to -7.62 (angle 180) lies on pin 1's line."""
    rows = _base() + [_free('5', -5.08, 2.54, 180, 2.54)]
    with pytest.raises(S.NoRoomForPinError):
        _lay(rows)
    assert S.drawing_refused(rows)


def test_two_free_pins_on_one_line_are_refused_as_one_position():
    """Positive: two placed pins (no automatic one involved) get the overlapping-lines refusal naming both."""
    rows = [_free('1', -10.16, 0.0, 0, 5.08, 'A'), _free('2', -7.62, 0.0, 0, 2.54, 'B')]
    with pytest.raises(S.SymbolError) as caught:
        _lay(rows)
    assert not isinstance(caught.value, S.NoRoomForPinError)
    # CONTRACT CHANGED (review of 2026-11-21, Q4-L6): the refusal said «same
    # position» and named no pin; it now names the two pins and says that
    # their lines overlap (`_overlapping_lines_error`).
    assert 'The lines of pins 1 and 2 overlap' in str(caught.value)
    assert S.drawing_refused(rows)


@pytest.mark.parametrize('extra', [
    # Ends at -7.62, pin 1's connection point: the lines touch, no stretch in common.
    _free('5', -10.16, 2.54, 0, 2.54),
    # A parallel line one grid step above pin 1's row.
    _free('5', -10.16, 5.08, 0, 5.08),
    # The same line, far to the left: no stretch in common.
    _free('5', -20.32, 2.54, 0, 2.54),
], ids=['touching', 'parallel', 'disjoint'])
def test_lines_that_do_not_lie_on_each_other_still_lay_out(extra):
    """Negative: no collinear stretch longer than zero, so nothing is refused and no earlier pin moves."""
    before = {p.pin.number: (p.x, p.y, p.angle) for p in _lay(_base()).pins}
    after = {p.pin.number: (p.x, p.y, p.angle) for p in _lay(_base() + [extra]).pins}
    assert {n: after[n] for n in before} == before
    assert not S.drawing_refused(_base() + [extra])


def test_a_legal_stack_sharing_the_connection_point_is_still_drawn():
    """Negative: same point, angle and length is the stack rule's business, not an overlap."""
    rows = [_free('1', -10.16, 0.0, 0, 2.54, 'GND'),
            dict(_free('2', -10.16, 0.0, 0, 2.54, 'GND'), symbol_pin_hidden=True)]
    rows[1]['electrical_type'] = rows[0]['electrical_type'] = 'power_in'
    assert len(_lay(rows).pins) == 2
    assert not S.drawing_refused(rows)
