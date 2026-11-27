"""@brief R3-L2 and R3-L5 of the 2026-11-21 re-review, in `kicadgen/generators/symbol.py`.

R3-L2: SY-L3 refused, on an AUTOMATIC body, also a legal pin stack made of
an automatic pin on a placed pin (same name and type, the other pins
hidden), which lays out before SY-L3; `drawing_refused` answered False for
every automatic body even where `layout_symbol` refused. Now on an
automatic body the coincidence is judged as a stack: legal, drawn; not
legal (or with different lengths, no shared point at all), the automatic
pin has no room. A FIXED body still refuses any automatic pin on a placed
one. `drawing_refused` answers what `layout_symbol` refuses on both kinds.

R3-L5: a damaged stored `symbol_body` (a mapping, ...) raised KeyError out
of `place_added_pins`, which no caller catches; it now leaves the rows
unchanged, so the layout's own refusal of the body is what is shown.
"""
import math

import pytest

from kicadgen.generators.symbol import (NoRoomForPinError, PinStackError, SymbolError, drawing_refused,
                                        layout_symbol, pin_stacks, place_added_pins, symbol_inputs,
                                        symbol_pin_names_hidden)


def _layout(rows):
    pins, body = symbol_inputs(rows)
    return layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))


def _automatic_on_placed(second_name='GND', second_hidden=True, second_type='power_in', **extra):
    """Pin 1 placed on the left at offset 0; pin 2 automatic, whose row on a two-pin side falls at offset 0 too."""
    return [{'pin': '1', 'name': 'GND', 'electrical_type': 'power_in', 'symbol_side': 'left',
             'symbol_offset': 0.0},
            dict({'pin': '2', 'name': second_name, 'electrical_type': second_type, 'symbol_side': 'left',
                  'symbol_pin_hidden': second_hidden}, **extra)]


# ── R3-L2: a legal stack on an automatic body is drawn ──────────────────────

def test_a_legal_stack_of_an_automatic_and_a_placed_pin_lays_out_on_an_automatic_body():
    rows = _automatic_on_placed()
    layout = _layout(rows)
    assert [tuple(p.pin.number for p in group) for group in pin_stacks(layout.pins)] == [('1', '2')]
    assert not drawing_refused(rows)


def test_an_illegal_coincidence_on_an_automatic_body_has_no_room():
    """Negative: another name (not one net) is no stack: the automatic pin has no room, worded for an automatic body."""
    rows = _automatic_on_placed(second_name='VCC')
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(rows)
    assert caught.value.pin == '2'
    assert 'dimensioni fissate' not in caught.value.text.template
    assert drawing_refused(rows), "drawing_refused answers what layout_symbol refuses"


@pytest.mark.parametrize('change', [{'second_hidden': False}, {'second_type': 'output'}])
def test_two_visible_pins_or_two_types_are_no_room_either(change):
    """Negative: the other stack conditions (one visible pin, one type) are judged too."""
    rows = _automatic_on_placed(**change)
    with pytest.raises(NoRoomForPinError):
        _layout(rows)
    assert drawing_refused(rows)


def test_different_lengths_share_no_point_and_have_no_room():
    """Negative: with another length the automatic pin's line overlaps the placed one without a shared point."""
    rows = _automatic_on_placed(symbol_pin_length=5.08)
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(rows)
    assert caught.value.pin == '2'


def test_a_fixed_body_still_refuses_the_same_legal_stack():
    """Negative: on a FIXED body an automatic pin on a placed pin is never a stack (SY-L3 kept)."""
    rows = [dict(row, symbol_body=[10.16, 10.16]) for row in _automatic_on_placed()]
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(rows)
    assert caught.value.pin == '2'
    assert 'dimensioni fissate' in caught.value.text.template
    assert drawing_refused(rows)


def test_two_placed_pins_stay_judged_as_a_stack():
    """Placed pins on one point are the user's stack: a PinStackError, never «no room»."""
    rows = [dict(row, symbol_offset=0.0) for row in _automatic_on_placed(second_name='VCC')]
    with pytest.raises(PinStackError) as caught:
        _layout(rows)
    assert not isinstance(caught.value, NoRoomForPinError)
    assert drawing_refused(rows)


def test_drawing_refused_on_an_automatic_body_that_lays_out_and_on_no_pin():
    assert not drawing_refused([{'pin': str(n), 'name': ''} for n in range(1, 41)])
    assert not drawing_refused([])
    assert drawing_refused([{'pin': '1', 'name': '', 'symbol_side': 'left', 'symbol_offset': 1.0}]), \
        "an offset off the grid is refused by the editor on an automatic body too"


# ── R3-L5: a damaged stored body never raises out of place_added_pins ────────

@pytest.mark.parametrize('body', [{}, {'a': 1}, {0: 10.16, 1: 10.16}, [10.16], 'ab', [math.nan, 10.16],
                                  [10.16, None]])
def test_a_damaged_body_leaves_the_rows_unchanged(body):
    rows = [{'pin': '1', 'name': 'A', 'symbol_side': 'left', 'symbol_offset': 0.0, 'symbol_body': body},
            {'pin': '2', 'name': '', 'symbol_body': body}]
    assert place_added_pins(rows, ['2']) == rows
    with pytest.raises(SymbolError):
        _layout(rows)


def test_a_body_stored_as_numeric_text_is_still_a_body():
    """Negative: text the layout reads as numbers is a size (the layout's own reading), so pins are placed the same."""
    def rows(body):
        return [{'pin': str(n), 'name': '', 'symbol_side': 'left', 'symbol_offset': 2.54 * (2 - n),
                 'symbol_body': body} for n in range(1, 4)] + [{'pin': '4', 'name': '', 'symbol_side': 'left', 'symbol_body': body}]
    numeric = place_added_pins(rows([10.16, 10.16]), ['4'])
    text = place_added_pins(rows(['10.16', '10.16']), ['4'])
    assert [{k: v for k, v in r.items() if k != 'symbol_body'} for r in text] == \
        [{k: v for k, v in r.items() if k != 'symbol_body'} for r in numeric]
    assert any('symbol_offset' in r for r in numeric if r['pin'] == '4'), "pin 4 got a place"
