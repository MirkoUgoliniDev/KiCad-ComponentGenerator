"""@brief Findings RL2-L1, RL2-L3 and RL4-L2 of the 2026-11-21 review (`generators/symbol.py`, `tools/clean_test_temp.py`).

RL2-L1: `place_added_pins` laid every new pin out again at each growth of the
body, a cost of growths x pins x slots (600 pads: about 5 s, paid again at
each editor load of a refused placement). An attempt that the free-slot count
proves cannot place every pin is now skipped, with the growth it would have
chosen (`_doomed_attempt_axes`): the outcome of every placement must be the
one of the full algorithm, which the tests rebuild by switching the shortcut
off.

RL2-L3: `_row_pin_length` read text ('3.81') and lengths off the 1.27 mm step
(3.0) that the layout refuses; it now shares the layout's own acceptance
(`_pin_length_accepted`).

RL4-L2: `_valid_parent` asked `SlotLock.is_held` about the slot its parent
always holds, so every child pytest paid the whole 0.2 s retry; with
`expect_held=True` the first taken attempt answers.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from kicadgen.generators import symbol as S

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import clean_test_temp as ct  # noqa: E402


def _side(number, side, offset, body, **extra):
    """A row placed on `side` at `offset` mm of a fixed body, with optional extra keys."""
    return dict({'pin': number, 'name': f'P{number}', 'symbol_side': side, 'symbol_offset': offset,
                 'symbol_body': list(body)}, **extra)


def _free(number, x, y, angle, body):
    """A row placed at a free position (connection point x, y mm) pointing along `angle`."""
    return {'pin': number, 'name': f'F{number}', 'symbol_position': [x, y], 'symbol_angle': angle,
            'symbol_body': list(body)}


def _bare(numbers, **extra):
    """Bare rows for the pads `numbers`, each with the optional extra keys."""
    return [dict({'pin': number, 'name': ''}, **extra) for number in numbers]


def _numbers(first, count):
    """Pin numbers `first` .. `first + count - 1` as text."""
    return [str(number) for number in range(first, first + count)]


def _case_two_columns(body, count):
    """Pins 1 left and 2 right of `body`, `count` new pads: the height grows (left/right pins exist)."""
    previous = [_side('1', 'left', 0.0, body), _side('2', 'right', 0.0, body)]
    added = _numbers(3, count)
    return previous, _bare(added), added


def _case_top_bottom(body, count):
    """Pins 1 top and 2 bottom of `body`, `count` new pads: only the width may grow."""
    previous = [_side('1', 'top', 0.0, body), _side('2', 'bottom', 0.0, body)]
    added = _numbers(3, count)
    return previous, _bare(added), added


def _case_mixed_sides(body, count):
    """New pads naming top, left, bottom, right, no side and a damaged side in turn: mixed growth axes."""
    previous, _rows, added = _case_two_columns(body, count)
    cycle = ('top', 'left', 'bottom', 'right', None, 'diagonal')
    rows = []
    for index, number in enumerate(added):
        row = {'pin': number, 'name': ''}
        if cycle[index % len(cycle)] is not None:
            row['symbol_side'] = cycle[index % len(cycle)]
        rows.append(row)
    return previous, rows, added


def _case_top_then_left(body, count):
    """The first half of the new pads names the top, the second half the left: the axes change mid-way."""
    previous, _rows, added = _case_two_columns(body, count)
    rows = [{'pin': number, 'name': '', 'symbol_side': 'top' if index < count // 2 else 'left'}
            for index, number in enumerate(added)]
    return previous, rows, added


def _case_lengths(body, count):
    """New pads with their own lengths (some the layout refuses): slots judged per length."""
    previous, _rows, added = _case_two_columns(body, count)
    lengths = (5.08, None, 7.62, 2.54, '3.81', 3.0)
    rows = []
    for index, number in enumerate(added):
        row = {'pin': number, 'name': ''}
        if lengths[index % len(lengths)] is not None:
            row['symbol_pin_length'] = lengths[index % len(lengths)]
        rows.append(row)
    return previous, rows, added


def _case_free_pin_on_a_slot_line(body, count):
    """A free pin lying on a left slot's line: that slot is blocked, the others are not."""
    previous, rows, added = _case_two_columns(body, count)
    return previous + [_free('99', -body[0] / 2 - 5.08, 2.54, 0, body)], rows, added


def _case_free_pin_above(body, count):
    """A free pin just above the body: the height cannot grow under it."""
    previous, rows, added = _case_two_columns(body, count)
    return previous + [_free('98', 0.0, body[1] / 2 + 2.54, 270, body)], rows, added


def _case_only_free_pins_mixed(body, count):
    """Only a free pin far to the left stays; the new pads alternate top and left: either axis may grow, so the axes matter.

    With pins standing on the left or right edges the width never grows and
    the axes of a failing pin change nothing; here both axes are free, and a
    shortcut that took the wrong pin's axes would grow the wrong one.
    """
    previous = [_free('1', -body[0] - 20.32, 0.0, 0, body)]
    added = _numbers(2, count)
    rows = [{'pin': number, 'name': '', 'symbol_side': 'top' if index % 3 == 0 else 'left'}
            for index, number in enumerate(added)]
    return previous, rows, added


def _case_only_free_pins_top_then_left(body, count):
    """Only a far free pin stays; the first new pads name the top, the rest the left: the failing pin's axes decide."""
    previous = [_free('1', -body[0] - 20.32, 0.0, 0, body)]
    added = _numbers(2, count)
    rows = [{'pin': number, 'name': '', 'symbol_side': 'top' if index < count // 3 else 'left'}
            for index, number in enumerate(added)]
    return previous, rows, added


#: (builder, body, new pad count): growth of the height, growth of the width,
#: refusal at the growth bound, mixed and changing axes, own lengths, free
#: pins that block one slot or the whole growth.
_CASES = [
    (_case_two_columns, [20.32, 50.8], 60),
    (_case_two_columns, [20.32, 101.6], 120),
    (_case_two_columns, [20.32, 101.6], 180),
    (_case_two_columns, [10.16, 10.16], 20),
    (_case_two_columns, [15.24, 20.32], 14),
    (_case_top_bottom, [20.32, 50.8], 60),
    (_case_top_bottom, [10.16, 10.16], 9),
    (_case_mixed_sides, [20.32, 50.8], 60),
    (_case_mixed_sides, [20.32, 101.6], 180),
    (_case_top_then_left, [20.32, 50.8], 60),
    (_case_top_then_left, [20.32, 101.6], 120),
    (_case_lengths, [20.32, 50.8], 40),
    (_case_lengths, [10.16, 10.16], 9),
    (_case_free_pin_on_a_slot_line, [20.32, 50.8], 60),
    (_case_free_pin_above, [20.32, 50.8], 60),
    (_case_free_pin_above, [30.48, 30.48], 40),
    (_case_only_free_pins_mixed, [20.32, 20.32], 40),
    (_case_only_free_pins_mixed, [15.24, 30.48], 30),
    (_case_only_free_pins_top_then_left, [20.32, 20.32], 40),
    (_case_only_free_pins_top_then_left, [15.24, 30.48], 30),
]


def _place(case):
    """`place_added_pins` on the rows of `case` (builder, body, count) with the earlier drawing as `previous`."""
    builder, body, count = case
    previous, new_rows, added = builder(body, count)
    rows = [dict(row) for row in previous] + [dict(row) for row in new_rows]
    return S.place_added_pins(rows, added, previous=previous)


# --- RL2-L1 -----------------------------------------------------------------


@pytest.mark.parametrize('case', _CASES, ids=lambda case: f'{case[0].__name__}-{case[1]}-{case[2]}')
def test_the_shortcut_never_changes_a_placement(case, monkeypatch):
    """Positive: with or without the doomed-attempt shortcut, every case gives the same rows (placed, grown or refused)."""
    fast = _place(case)
    monkeypatch.setattr(S, '_doomed_attempt_axes', lambda *_args: None)
    full = _place(case)
    assert fast == full


def test_the_cases_cover_growth_refusal_and_skipped_attempts(monkeypatch):
    """The equivalence above is not vacuous: some cases grow, some are refused, and attempts are really skipped."""
    real = S._doomed_attempt_axes
    skipped = []

    def counting(*args):
        """The real shortcut, recording each attempt it skips."""
        axes = real(*args)
        if axes is not None:
            skipped.append(axes)
        return axes
    monkeypatch.setattr(S, '_doomed_attempt_axes', counting)
    grown_height = _place(_CASES[0])
    assert grown_height[0]['symbol_body'] == [20.32, 66.04] and not S.drawing_refused(grown_height)
    assert (1, 0) in skipped, "the height growth of a two-column symbol skips attempts"
    skipped.clear()
    grown_width = _place(_CASES[5])
    assert grown_width[0]['symbol_body'] == [35.56, 50.8] and not S.drawing_refused(grown_width)
    assert skipped, "the width growth skips attempts too"
    assert S.drawing_refused(_place(_CASES[2])), "180 pads exceed the growth bound of a 101.6 mm side"


def _small_layout(extra=()):
    """The layout and occupancy of pins 1 (left, 0) and 2 (right, 0) on the smallest body, plus `extra` rows."""
    body = [10.16, 10.16]
    rows = [_side('1', 'left', 0.0, body), _side('2', 'right', 0.0, body), *extra]
    pins, body = S.symbol_inputs(rows)
    layout = S.layout_symbol(pins, body)
    return layout, S._edge_occupancy(layout)


def test_slot_capacity_counts_the_slots_free_for_some_length():
    """Positive: 12 slots minus the two taken leave 10. Negative: a free pin on one slot's point blocks it for that length only.

    The free pin connects at (-7.62, 2.54), the point a 2.54 mm pin on the
    left slot 2.54 would have, and points up (a vertical line, which no
    horizontal slot line meets): at the default length that slot is lost, but
    a 5.08 mm pin there connects at (-10.16, 2.54) and still fits.
    """
    layout, occupancy = _small_layout()
    assert S._slot_capacity(layout, occupancy, [S.PIN_GRID_MM]) == 10
    blocked_layout, blocked = _small_layout([_free('9', -7.62, 2.54, 90, [10.16, 10.16])])
    assert S._slot_capacity(blocked_layout, blocked, [S.PIN_GRID_MM]) == 9
    assert S._slot_capacity(blocked_layout, blocked, [S.PIN_GRID_MM, 5.08]) == 10


def test_a_doomed_attempt_gives_its_axes_only_when_every_candidate_agrees():
    """Positive: 11 left/right pins on 10 slots give the height axes. Negative: the same count with a top pin in range is played out."""
    layout, occupancy = _small_layout()
    left = S._SIDE_FALLBACK['left']
    top = S._SIDE_FALLBACK['top']
    eleven = [(left, S.PIN_GRID_MM)] * 11
    assert S._doomed_attempt_axes(layout, occupancy, eleven) == (1, 0)
    # The pin that fails is among the first 11 (capacity 10 + 1): a top pin
    # there could be the one, so the axes are not known without playing out.
    mixed = [(left, S.PIN_GRID_MM)] * 10 + [(top, S.PIN_GRID_MM)]
    assert S._doomed_attempt_axes(layout, occupancy, mixed) is None
    # Ten pins on ten slots may all fit: played out.
    assert S._doomed_attempt_axes(layout, occupancy, eleven[:10]) is None


def _placed_per_attempt(monkeypatch, previous, rows, added):
    """`place_added_pins` on the case, with the number of new pins each attempt laid out on a slot.

    The work is counted instead of timed (N2-4 of 2026-11-22: a wall-clock
    bound can fail on a loaded runner without any defect). An attempt starts
    where `place_added_pins` reads the occupancy of the pins that stay
    (`_edge_occupancy`, once per attempt); a pin is laid out when
    `_free_slot` gives it a slot.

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
    monkeypatch.setattr(S, '_edge_occupancy', occupancy)
    monkeypatch.setattr(S, '_free_slot', free_slot)
    result = S.place_added_pins([dict(row) for row in previous] + rows, added, previous=previous)
    return result, counts


def test_six_hundred_pads_lay_out_only_the_attempt_that_succeeds(monkeypatch):
    """Positive: 600 pads on a 406.4 mm two-column body grow it to 751.84 mm; only the last attempt lays pins out.

    Before RL2-L1 every growth laid the new pins out again until one found
    no slot (about 5 s); each of those attempts is now proved doomed by the
    slot count and skipped, so the attempts before the last lay out no pin.
    """
    previous, rows, added = _case_two_columns([20.32, 406.4], 600)
    placed, counts = _placed_per_attempt(monkeypatch, previous, rows, added)
    assert placed[0]['symbol_body'] == [20.32, 751.84] and not S.drawing_refused(placed)
    assert len(counts) > 1, "the body grows: there are skipped attempts"
    assert counts[:-1] == [0] * (len(counts) - 1) and counts[-1] == 600


def test_a_refused_placement_lays_out_no_pin():
    """Negative: 520 pads past the growth bound of a 304.8 mm side are refused, and no attempt lays a pin out.

    Every body up to the growth bound has fewer free slots than pins, so
    every attempt is skipped (3 s before RL2-L1, attempts played to failure).
    """
    previous, rows, added = _case_two_columns([20.32, 304.8], 520)
    with pytest.MonkeyPatch.context() as patch:
        placed, counts = _placed_per_attempt(patch, previous, rows, added)
    assert S.drawing_refused(placed)
    assert len(counts) > 1 and counts == [0] * len(counts)


# --- RL2-L3 -----------------------------------------------------------------


@pytest.mark.parametrize('value', [2.54, 3.81, 1.27, 12.7, 5, '3.81', 3.0, 0.0, -2.54, 13.97, float('inf'),
                                   float('nan'), True, None, [2.54]])
def test_the_row_length_and_the_layout_accept_the_same_values(value):
    """Positive: 3.81 (a number on the step) is read by both. Negative: '3.81' (text) and 3.0 (off the step) by neither."""
    try:
        S.normalize_pins([S.SymbolPin('1', 'A', 'passive', 'left', length=value)])
        layout_accepts = True
    except S.SymbolError:
        layout_accepts = False
    read = S._row_pin_length({'symbol_pin_length': value}, default=-1.0)
    if value is None:
        # No own length: the layout draws the default, the row reads it.
        assert layout_accepts and read == -1.0
    elif layout_accepts:
        assert read == pytest.approx(float(value))
    else:
        assert read == -1.0


# --- RL4-L2 -----------------------------------------------------------------


def _held_by_another_descriptor(tmp_path):
    """A slot under `tmp_path` whose lock another descriptor of this process holds (the caller releases it)."""
    slot = tmp_path / ct.WORK_DIR_NAME / 'agent-3'
    holder = ct.SlotLock(slot)
    holder.acquire()
    return slot, holder


def test_expecting_a_held_lock_answers_at_the_first_attempt(tmp_path, monkeypatch):
    """Positive: `expect_held` reads a held lock as held after ONE attempt. Negative: the default retries for ACQUIRE_RETRY_S."""
    slot, holder = _held_by_another_descriptor(tmp_path)
    real_try = ct.SlotLock._try_lock_once
    attempts = []

    def counting(fd):
        """The real attempt, counted."""
        attempts.append(fd)
        return real_try(fd)
    monkeypatch.setattr(ct.SlotLock, '_try_lock_once', staticmethod(counting))
    try:
        started = time.monotonic()
        assert ct.SlotLock(slot).is_held(expect_held=True) is True
        assert len(attempts) == 1 and time.monotonic() - started < ct.ACQUIRE_RETRY_S / 2
        attempts.clear()
        started = time.monotonic()
        assert ct.SlotLock(slot).is_held() is True
        assert len(attempts) >= 2 and time.monotonic() - started >= ct.ACQUIRE_RETRY_S * 0.9
    finally:
        holder.release()


def test_expecting_a_held_lock_still_reads_a_free_one_as_free(tmp_path):
    """Negative: a free lock (taken and given back) reads free with `expect_held`: the first attempt takes it."""
    slot, holder = _held_by_another_descriptor(tmp_path)
    holder.release()
    assert ct.SlotLock(slot).is_held(expect_held=True) is False
    assert ct.SlotLock(slot).is_held(expect_held=True) is False, "the probe gave the lock back"


def test_a_child_checks_its_parent_slot_without_the_retry(tmp_path):
    """Positive: below a held slot `_valid_parent` is True at once. Negative: once the slot is free it is False."""
    (tmp_path / '.venv').mkdir()
    slot, holder = _held_by_another_descriptor(tmp_path / '.venv')
    child = slot / 'test_child0'
    try:
        started = time.monotonic()
        assert ct._valid_parent(child, tmp_path) is True
        assert time.monotonic() - started < ct.ACQUIRE_RETRY_S / 2
    finally:
        holder.release()
    assert ct._valid_parent(child, tmp_path) is False
