"""@brief The automatic symbol body grows only where drawn pin names really meet (review 2026-11-19, finding 1).

The automatic body is sized in two steps (`symbol.layout_symbol`): the
allowance of every earlier version (one text size per character), then a
growth only where two drawn names come closer than `NAME_CLEARANCE_MM` on
both axes, measured with KiCad's own advance of the texts. The contracts:

- an EXISTING automatic layout keeps its body unless its texts collided:
  over the frozen pin sets of `tests/data/symbol_layout_head_bodies.json`, a
  body that differs from the one commit 841e03f computed had a real overlap
  there, and a body that grew leaves none;
- «Disponi per funzione» (arrange by function) never leaves an overlap,
  top and bottom names included;
- real two-column pinouts keep their bodies to the float;
- wide letters alone do not widen a body: only a collision does;
- names that are not drawn (`symbol_pin_names_hidden`) keep the automatic
  body of commit 841e03f; only «Disponi per funzione» sizes them from the
  pin counts (review B, 2026-11-19).

Why a frozen table instead of `git show HEAD:...`: after the commit HEAD IS
the new code, and a comparison with itself would pass without checking
anything; the table keeps the sizing every existing project was laid out
with. It was generated once from commit 841e03f (seeded random sets, wide
and narrow alphabets, top/bottom edges, hidden pins and text sizes).

The overlap reader here is independent of the layout's own helpers: it
builds each drawn name's box from the placed pins (KiCad's advance along
the pin, the text size across, `PIN_NAME_OFFSET` from the inner end) and
compares boxes, as the drawn symbol shows them.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from kicadgen.core.kicad_text import kicad_advance_width
from kicadgen.generators.symbol import (NAME_CLEARANCE_MM, PIN_NAME_OFFSET, PIN_NAMES_HIDDEN_KEY, PIN_RAIL_KEY,
                                        SymbolPin, arrange_by_function, layout_symbol, serialize_symbol,
                                        symbol_inputs)

HEAD_TABLE = Path(__file__).parent / 'data' / 'symbol_layout_head_bodies.json'
#: Float tolerance of the box comparisons, mm.
EPS = 1e-6


def _boxes(layout):
    """(pin, x0, x1, y0, y1) of every drawn pin name inside the body, mm."""
    half_width, half_height = layout.width / 2, layout.height / 2
    boxes = []
    for placed in layout.pins:
        pin = placed.pin
        if pin.hidden or not pin.name:
            continue
        size = 1.27 if pin.text_size is None else pin.text_size
        extent = kicad_advance_width(pin.name, size)
        if placed.angle == 0:
            boxes.append((pin.number, -half_width + PIN_NAME_OFFSET, -half_width + PIN_NAME_OFFSET + extent,
                          placed.y - size / 2, placed.y + size / 2))
        elif placed.angle == 180:
            boxes.append((pin.number, half_width - PIN_NAME_OFFSET - extent, half_width - PIN_NAME_OFFSET,
                          placed.y - size / 2, placed.y + size / 2))
        elif placed.angle == 270:
            boxes.append((pin.number, placed.x - size / 2, placed.x + size / 2,
                          half_height - PIN_NAME_OFFSET - extent, half_height - PIN_NAME_OFFSET))
        else:
            boxes.append((pin.number, placed.x - size / 2, placed.x + size / 2,
                          -half_height + PIN_NAME_OFFSET, -half_height + PIN_NAME_OFFSET + extent))
    return boxes


def _overlaps(layout, clearance=NAME_CLEARANCE_MM):
    """The pairs of drawn names closer than `clearance` on both axes, and the names that come closer than
    `PIN_NAME_OFFSET` to the opposite body edge."""
    boxes = _boxes(layout)
    half_width, half_height = layout.width / 2, layout.height / 2
    hits = []
    for index, (number, x0, x1, y0, y1) in enumerate(boxes):
        if (x0 < -half_width + PIN_NAME_OFFSET - EPS or x1 > half_width - PIN_NAME_OFFSET + EPS
                or y0 < -half_height + PIN_NAME_OFFSET - EPS or y1 > half_height - PIN_NAME_OFFSET + EPS):
            hits.append((number, 'edge'))
        for other, a0, a1, b0, b1 in boxes[index + 1:]:
            if (x0 < a1 + clearance - EPS and a0 < x1 + clearance - EPS
                    and y0 < b1 + clearance - EPS and b0 < y1 + clearance - EPS):
                hits.append((number, other))
    return hits


def _pins(spec):
    """SymbolPin list from [number, name, side, hidden, text_size] items."""
    return [SymbolPin(number, name, 'passive', side, hidden=hidden, text_size=size)
            for number, name, side, hidden, size in spec]


def _body(layout):
    return round(layout.width, 4), round(layout.height, 4)


# ── existing automatic layouts ───────────────────────────────────────────────

def test_a_body_differs_from_the_frozen_one_only_where_its_names_overlapped():
    cases = json.loads(HEAD_TABLE.read_text(encoding='utf-8'))['cases']
    assert len(cases) == 400
    grown = unchanged = 0
    for case in cases:
        pins = _pins(case['pins'])
        head = tuple(case['body'])
        layout = layout_symbol(pins)
        # Every growth is a growth, never a shrink.
        assert layout.width >= head[0] - EPS and layout.height >= head[1] - EPS, case
        if _body(layout) == head:
            unchanged += 1
            continue
        grown += 1
        # The same pins in the frozen body: the auto-placed pins stand where
        # the old layout put them (their offsets depend on the counts only).
        before = layout_symbol(pins, body=list(head))
        assert _overlaps(before), ('a body changed although no name met another', case)
        assert not _overlaps(layout), ('the grown body still has an overlap', case)
    # Both outcomes are exercised, so the property above is not vacuous.
    assert grown >= 40 and unchanged >= 200, (grown, unchanged)


@pytest.mark.parametrize('names, body', [
    ('GND 3V3 EN SENSOR_VP SENSOR_VN IO34 IO35 IO32 IO33 IO25 IO26 IO27 IO14 IO12 GND IO13 SD2 SD3 CMD CLK SD0 SD1 '
     'IO15 IO2 IO0 IO4 IO16 IO17 IO5 IO18 IO19 NC IO21 RXD0 TXD0 IO22 IO23 GND', (25.4, 50.8)),
    ('RO RE DE DI GND A B VCC', (15.24, 15.24)),
    ('AC1 AC2 -VO +VO', (15.24, 10.16)),
    ('VBUS D- D+ ID GND TXD RXD RTS CTS DTR DSR DCD RI VCCIO GND RESET', (20.32, 25.4)),
    ('MOSI MISO SCK SS RST VCC GND GND GND GND', (15.24, 15.24)),
    ('PA0 PA1 PA2 PA3 PA4 PA5 PA6 PA7 VDD VSS NRST BOOT0 PB0 PB1 PB2 PB10 PB11 VDDA VSSA OSC_IN OSC_OUT SWDIO SWCLK',
     (20.32, 35.56)),
])
def test_real_two_column_pinouts_keep_their_bodies(names, body):
    """The default two columns of real pinouts (bodies of commit 841e03f): no name meets another, nothing grows."""
    names = names.split()
    pins = [SymbolPin(str(index + 1), name, 'passive', 'left' if index < (len(names) + 1) // 2 else 'right')
            for index, name in enumerate(names)]
    layout = layout_symbol(pins)
    assert _body(layout) == body
    assert not _overlaps(layout)


def test_a_vertical_name_that_crosses_no_row_name_adds_no_height():
    """Negative: top and bottom names clear of the side names keep the old body (25.4 x 20.32)."""
    pins = [SymbolPin('1', 'sensor_vp', 'passive', 'left'), SymbolPin('2', 'sensor_vn', 'passive', 'left'),
            SymbolPin('3', 'io34', 'passive', 'right'), SymbolPin('4', 'vcc3v3', 'passive', 'top'),
            SymbolPin('5', 'ground', 'passive', 'bottom')]
    layout = layout_symbol(pins)
    assert _body(layout) == (25.4, 20.32)
    assert not _overlaps(layout)


def test_a_vertical_name_that_crosses_a_row_name_makes_the_body_taller():
    """Positive twin: a top name above a long left name collides in the old 20.32 x 15.24 body; the body grows
    until it clears the row."""
    spec = [('left', 'PA0'), ('left', 'PA1'), ('left', 'NRST'), ('left', 'BOOT0'), ('right', 'PB0'),
            ('right', 'PB1'), ('right', 'SWDIO'), ('right', 'SWCLK'), ('top', 'VDD'), ('top', 'VDDA'),
            ('bottom', 'VSS'), ('bottom', 'VSSA')]
    pins = [SymbolPin(str(index + 1), name, 'passive', side) for index, (side, name) in enumerate(spec)]
    assert _overlaps(layout_symbol(pins, body=[20.32, 15.24]))
    layout = layout_symbol(pins)
    assert _body(layout) == (20.32, 20.32)
    assert not _overlaps(layout)


def test_wide_letters_alone_do_not_widen_the_body():
    """Negative: right-only names of wide letters meet nothing; the body is the old one (15.24 wide)."""
    pins = [SymbolPin('1', 'V', 'passive', 'right'), SymbolPin('2', '', 'passive', 'right'),
            SymbolPin('3', 'QR', 'passive', 'right'), SymbolPin('4', 'TCMODDBW', 'passive', 'right')]
    assert _body(layout_symbol(pins)) == (15.24, 15.24)
    # Nor do a top and a bottom name of wide letters that do not meet.
    pins = [SymbolPin('1', 'mZ', 'passive', 'bottom'), SymbolPin('2', 'ZS', 'passive', 'top')]
    assert _body(layout_symbol(pins)) == (10.16, 10.16)


def test_wide_letters_facing_each_other_on_one_row_widen_the_body():
    """Positive twin: a left and a right name of wide letters on the SAME row overlap in the width the
    character allowance gives (one text size per character); the body widens until they clear."""
    pins = [SymbolPin('1', 'mmmmmmmm', 'passive', 'left'), SymbolPin('2', 'mmmmmmmm', 'passive', 'right')]
    allowance = 25.4  # ceil((16 x 1.27 + 5.08) / 5.08) x 5.08
    assert _overlaps(layout_symbol(pins, body=[allowance, 10.16]))
    layout = layout_symbol(pins)
    assert layout.width > allowance
    assert not _overlaps(layout)
    # The same names on DIFFERENT rows meet nothing: no growth beyond the allowance.
    apart = [SymbolPin('1', 'mmmmmmmm', 'passive', 'left'), SymbolPin('2', 'x', 'passive', 'left'),
             SymbolPin('3', 'x', 'passive', 'right'), SymbolPin('4', 'mmmmmmmm', 'passive', 'right')]
    assert layout_symbol(apart).width == pytest.approx(allowance)


# ── «Disponi per funzione» never leaves an overlap ───────────────────────────

_TYPES = (('input', None), ('output', None), ('bidirectional', None), ('power_in', 'positive'),
          ('power_in', 'ground'), ('power_out', 'negative'), ('power_in', None), ('tri_state', None))


@pytest.mark.parametrize('seed', range(6))
def test_the_arranged_layout_never_leaves_an_overlap(seed):
    """Property over seeded random pinouts with every function and rail, wide and narrow alphabets and two
    text sizes: the arranged body clears every pair of drawn names, top and bottom ones included."""
    rng = random.Random(seed)
    for _ in range(60):
        alphabet = rng.choice(('ABCDEFGHIJKLMNOPQRSTUVWXYZMW+m', 'abcdefghijklnoprstuvxyz0123456789_'))
        rows = []
        for index in range(rng.randint(2, 24)):
            kind, rail = rng.choice(_TYPES)
            row = {'pin': str(index + 1),
                   'name': ''.join(rng.choice(alphabet) for _ in range(rng.randint(1, 12))),
                   'electrical_type': kind, 'electrical_type_reviewed': True}
            if rail:
                row[PIN_RAIL_KEY] = rail
            if rng.random() < 0.2:
                row['symbol_pin_text_size'] = 1.524
            rows.append(row)
        result = arrange_by_function(rows, layout_symbol(*symbol_inputs(rows)))
        layout = layout_symbol(*symbol_inputs(result.rows))
        assert not _overlaps(layout), rows


def test_the_overlap_reader_sees_an_arranged_pinout_squeezed_into_a_small_body():
    """Negative control of the property above: the same arranged pins in a body the pin counts allow but the
    names do not overlap, so an empty reading above comes from the sizing, not from a blind reader."""
    rows = [{'pin': str(index + 1), 'name': 'WWWWWWWWWW', 'electrical_type': kind, 'electrical_type_reviewed': True,
             **({PIN_RAIL_KEY: rail} if rail else {})}
            for index, (kind, rail) in enumerate(_TYPES[:6])]
    result = arrange_by_function(rows, layout_symbol(*symbol_inputs(rows)))
    pins, body = symbol_inputs(result.rows)
    assert not _overlaps(layout_symbol(pins, body))
    assert _overlaps(layout_symbol(pins, body=[15.24, 15.24]))


# ── hidden pin names: automatic body unchanged, compact only when arranged ──
#
# CONTRACT CHANGED 2026-11-19 (review B, coordinator's decision): the
# automatic body of a symbol with hidden pin names used to be sized from the
# pin counts alone, which shrank the body and moved the pins of EXISTING
# projects at their first opening. The automatic body (default layout,
# «Ripristina disposizione», rows without `symbol_body`) is now exactly the
# one of commit 841e03f, hidden names included; only «Disponi per funzione»
# (arrange by function), an explicit command that stores its body, leaves
# the undrawn names out.

def test_hidden_names_keep_the_frozen_automatic_body_and_symbol_text():
    """Over the frozen pin sets of commit 841e03f: with hidden names the automatic layout is the frozen body
    to the float, every pin where the frozen body puts it, and the written symbol is byte-identical to the
    one written with that body given explicitly."""
    cases = json.loads(HEAD_TABLE.read_text(encoding='utf-8'))['cases']
    for case in cases:
        pins = _pins(case['pins'])
        head = tuple(case['body'])
        automatic = layout_symbol(pins, names_hidden=True)
        assert _body(automatic) == head, case
        frozen = layout_symbol(pins, body=list(head))
        assert [(p.x, p.y, p.angle) for p in automatic.pins] == [(p.x, p.y, p.angle) for p in frozen.pins], case
        assert (serialize_symbol('X', pins, pin_names_hidden=True)
                == serialize_symbol('X', pins, body=list(head), pin_names_hidden=True)), case


def test_hidden_long_names_keep_a_wide_automatic_body():
    """The review's case: eight long hidden names, two columns. The automatic body stays 50.8 mm wide
    (commit 841e03f), it is not shrunk to the pin counts' 10.16 mm."""
    pins = [SymbolPin(str(i), f'LONG_SIGNAL_NAME_{i}', 'passive', 'left' if i <= 4 else 'right') for i in range(1, 9)]
    assert _body(layout_symbol(pins, names_hidden=True)) == (50.8, 15.24)
    assert layout_symbol(pins, names_hidden=True).pins == layout_symbol(pins).pins
    # An explicit body is the user's: the flag does not change it.
    assert _body(layout_symbol(pins, body=[30.48, 20.32], names_hidden=True)) == (30.48, 20.32)


def test_only_the_arrangement_sizes_hidden_names_from_the_pin_counts():
    """Positive: «Disponi per funzione» on rows with hidden names stores the pin counts' body (10.16 mm).
    Negative twin, structural: the same rows laid out AUTOMATICALLY keep the names' allowance; and the same
    rows with drawn names are arranged into a wider body."""
    rows = [{'pin': '1', 'name': 'COIL_POSITIVE_TERMINAL', 'electrical_type': 'input',
             'electrical_type_reviewed': True, PIN_NAMES_HIDDEN_KEY: True},
            {'pin': '2', 'name': 'COIL_NEGATIVE_TERMINAL', 'electrical_type': 'output',
             'electrical_type_reviewed': True, PIN_NAMES_HIDDEN_KEY: True}]
    automatic = layout_symbol(*symbol_inputs(rows), names_hidden=True)
    assert automatic.width > 10.16
    result = arrange_by_function(rows, automatic)
    assert result.rows[0]['symbol_body'] == [10.16, 10.16]
    drawn = [{k: v for k, v in row.items() if k != PIN_NAMES_HIDDEN_KEY} for row in rows]
    assert arrange_by_function(drawn, layout_symbol(*symbol_inputs(drawn))).rows[0]['symbol_body'][0] > 10.16
    # The written file of the arranged rows carries the stored compact body.
    pins, body = symbol_inputs(result.rows)
    assert '(rectangle (start -5.08 5.08) (end 5.08 -5.08)' in serialize_symbol('R', pins, body=body,
                                                                                  pin_names_hidden=True)
