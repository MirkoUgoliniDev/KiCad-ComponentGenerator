"""@brief Finding N2-3 of the 2026-11-22 review (`generators/symbol.py`, `place_added_pins`).

The doomed-attempt shortcut of RL2-L1 (`_doomed_attempt_axes`) was asked only
once per attempt, before its first pin: one new pad of the other growth axis
among the first pins (a first row naming the top among left/right pads) made
it answer None and the whole doomed attempt was laid out pin by pin at every
growth (600 pads: 5.6 s instead of 0.3 s, same final body). The attempt now
asks again where the answer may have changed, with the pins still to place
against the occupancy of the pins placed so far: once the odd pin is placed
the rest of the doomed attempt is skipped. The outcome must stay the one of
the full algorithm, which the tests rebuild by switching the shortcut off.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""

from __future__ import annotations

from kicadgen.generators import symbol as S


def _side(number, side, offset, body):
    """A row placed on `side` at `offset` mm of a fixed body."""
    return {'pin': number, 'name': f'P{number}', 'symbol_side': side, 'symbol_offset': offset,
            'symbol_body': list(body)}


def _two_columns(body, sides):
    """Pins 1 (left) and 2 (right) of `body` and one new pad per entry of `sides` (None: no side named).

    @param body Stored body size [width, height], mm.
    @param sides The side each new pad's row names, in pad order.
    @return `(previous, rows, added)` for `place_added_pins`.
    """
    previous = [_side('1', 'left', 0.0, body), _side('2', 'right', 0.0, body)]
    added = [str(number) for number in range(3, 3 + len(sides))]
    rows = []
    for number, side in zip(added, sides):
        row = {'pin': number, 'name': ''}
        if side is not None:
            row['symbol_side'] = side
        rows.append(row)
    return previous, rows, added


def _placed_per_attempt(monkeypatch, previous, rows, added, *, shortcut=True):
    """`place_added_pins` on the case, with the number of new pins each attempt laid out on a slot.

    An attempt starts where `place_added_pins` reads the occupancy of the
    pins that stay (`_edge_occupancy`, once per attempt); a pin is laid out
    when `_free_slot` gives it a slot.

    @param monkeypatch The pytest fixture, used to count the calls.
    @param previous The earlier drawing (rows with their places).
    @param rows The new bare rows.
    @param added The numbers of the new rows.
    @param shortcut False switches `_doomed_attempt_axes` off (the full algorithm).
    @return `(result rows, [pins laid out by each attempt, in order])`.
    """
    counts = []
    real_occupancy = S._edge_occupancy
    real_free_slot = S._free_slot

    def occupancy(layout):
        """The real occupancy, opening the count of a new attempt."""
        counts.append(0)
        return real_occupancy(layout)

    def free_slot(*args, **kwargs):
        """The real free slot, counting the pins that got one."""
        offset = real_free_slot(*args, **kwargs)
        if offset is not None:
            counts[-1] += 1
        return offset
    with monkeypatch.context() as patch:
        patch.setattr(S, '_edge_occupancy', occupancy)
        patch.setattr(S, '_free_slot', free_slot)
        if not shortcut:
            patch.setattr(S, '_doomed_attempt_axes', lambda *_args: None)
        result = S.place_added_pins([dict(row) for row in previous] + [dict(row) for row in rows], added,
                                    previous=previous)
    return result, counts


def test_one_first_pad_of_the_other_axis_no_longer_plays_the_doomed_attempts(monkeypatch):
    """Positive: the first of 60 new pads names the top, the rest no side: every failing attempt lays out only that pad.

    The 59 bare pads all grow the height (left/right pads): once the top pad
    is placed, the pins still to place form one run of one axis and fewer
    slots remain than pins, so the attempt is skipped. The full algorithm
    lays each failing attempt out until a pad finds no slot; both end on the
    same rows (the body grown to the same height).
    """
    previous, rows, added = _two_columns([20.32, 50.8], ['top'] + [None] * 59)
    fast, fast_counts = _placed_per_attempt(monkeypatch, previous, rows, added)
    full, full_counts = _placed_per_attempt(monkeypatch, previous, rows, added, shortcut=False)
    assert fast == full
    assert fast[0]['symbol_body'] == [20.32, 66.04] and not S.drawing_refused(fast)
    assert len(fast_counts) == len(full_counts) > 1, "the same growths, one attempt per body size"
    # Each failing attempt lays out the odd top pad only; the last one places all 60.
    assert fast_counts[:-1] == [1] * (len(fast_counts) - 1) and fast_counts[-1] == 60
    assert all(count > 1 for count in full_counts[:-1]), "the full algorithm lays the doomed attempts out"


def test_the_pads_before_the_long_run_are_laid_out_then_the_rest_is_skipped(monkeypatch):
    """Positive: two bare pads, one top pad, then 57 bare pads: each failing attempt lays out the first three only."""
    previous, rows, added = _two_columns([20.32, 50.8], [None, None, 'top'] + [None] * 57)
    fast, fast_counts = _placed_per_attempt(monkeypatch, previous, rows, added)
    full, _full_counts = _placed_per_attempt(monkeypatch, previous, rows, added, shortcut=False)
    assert fast == full
    assert fast_counts[:-1] == [3] * (len(fast_counts) - 1) and fast_counts[-1] == 60


def test_pads_alternating_axes_are_still_played_out(monkeypatch):
    """Negative: pads alternating top and left (no run of two of one axis): every attempt is laid out as in full.

    The check can only skip the rest of an attempt when the failing pin is
    sure to lie in a run of one axis; with the axes changing at every pad no
    such run exists, so each attempt is played until a pad finds no slot,
    exactly as the full algorithm plays it (the same pads per attempt).
    """
    previous, rows, added = _two_columns([20.32, 50.8], ['top', 'left'] * 30)
    fast, fast_counts = _placed_per_attempt(monkeypatch, previous, rows, added)
    full, full_counts = _placed_per_attempt(monkeypatch, previous, rows, added, shortcut=False)
    assert fast == full
    assert len(fast_counts) > 1, "the body grows: there are failing attempts"
    assert fast_counts == full_counts


def test_a_given_capacity_settles_the_attempt_without_counting_the_slots(monkeypatch):
    """Positive: a capacity passed in is used as is. Negative: without it the slots are counted once.

    The capacity the attempt passes is an upper bound kept by subtraction;
    the check must not count the slots again, else asking before each pin
    would cost the slot count at every pin.
    """
    body = [10.16, 10.16]
    pins, body = S.symbol_inputs([_side('1', 'left', 0.0, body), _side('2', 'right', 0.0, body)])
    layout = S.layout_symbol(pins, body)
    occupancy = S._edge_occupancy(layout)
    left = S._SIDE_FALLBACK['left']
    eleven = [(left, S.PIN_GRID_MM)] * 11
    counted = []
    real_capacity = S._slot_capacity

    def capacity(*args):
        """The real slot count, recorded."""
        counted.append(args)
        return real_capacity(*args)
    monkeypatch.setattr(S, '_slot_capacity', capacity)
    assert S._doomed_attempt_axes(layout, occupancy, eleven, 4) == (1, 0)
    assert counted == []
    assert S._doomed_attempt_axes(layout, occupancy, eleven) == (1, 0)
    assert len(counted) == 1
    # A bound that leaves room for every pin settles nothing.
    assert S._doomed_attempt_axes(layout, occupancy, eleven, 11) is None
