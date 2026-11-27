"""@brief Comparison of a generated footprint with a DECLARED KiCad library footprint (item 24).

@details Unit tests on hand-written footprints -- identical, one pad moved, a
constant origin offset, a quarter turn, a mirror, a missing pad, another
drill -- each with its negative twin, the resolution of ``Library:Name``
through hand-written library tables, and the component-check row. Then the
KiCad-backed goldens (skipped without KiCad's footprint library): footprints
built by the project's own generators for three standard packages, compared
with the official ones; the deltas are PRINTED as the test's report and only
what is structurally true is asserted (same numbering, same pitch, the
detected alignment), never the land sizes, which may differ on purpose.
"""

import math
from pathlib import Path

import pytest

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc
from kicadgen.services import library_footprints


def _pad(number, x, y, *, kind="smd", shape="rect", size=(1.0, 0.6), rotation=None,
         drill=None, layers=None):
    """One ``(pad ...)`` line of a hand-written footprint."""
    at = f"(at {x} {y}{'' if rotation is None else f' {rotation}'})"
    hole = ""
    if drill is not None:
        hole = (f" (drill oval {drill[0]} {drill[1]})" if isinstance(drill, tuple)
                else f" (drill {drill})")
    if layers is None:
        layers = '"*.Cu" "*.Mask"' if kind == "thru_hole" else '"F.Cu" "F.Paste" "F.Mask"'
    return (f'\t(pad "{number}" {kind} {shape} {at} (size {size[0]} {size[1]}){hole} '
            f'(layers {layers}))\n')


def _footprint(pads, courtyard=None, name="Test"):
    """A footprint text with the given pad lines and an optional F.CrtYd rectangle (x0, y0, x1, y1)."""
    text = f'(footprint "{name}"\n\t(version 20260206)\n\t(generator "test")\n\t(layer "F.Cu")\n'
    if courtyard is not None:
        x0, y0, x1, y1 = courtyard
        text += (f'\t(fp_rect (start {x0} {y0}) (end {x1} {y1}) (stroke (width 0.05) (type solid)) '
                 f'(fill no) (layer "F.CrtYd"))\n')
    return text + "".join(pads) + ")\n"


#: A four-pad SMD footprint: two rows of two, chiral numbering.
BASE = [("1", -2.0, -1.0), ("2", -2.0, 1.0), ("3", 2.0, 1.0), ("4", 2.0, -1.0)]


def _base(moves=None, offset=(0.0, 0.0), **extra):
    """BASE with per-pad moves {number: (dx, dy)} and a constant offset."""
    moves = moves or {}
    return _footprint([_pad(n, x + offset[0] + moves.get(n, (0, 0))[0],
                            y + offset[1] + moves.get(n, (0, 0))[1]) for n, x, y in BASE], **extra)


# ── identical, moved pad, origin offset ─────────────────────────────────

def test_identical_footprints_are_identical():
    """@brief Positive: the same text compares identical, every pad matched, no alignment."""
    result = lc.compare_footprints(_base(), _base())
    assert result.identical
    assert [pad.number for pad in result.pads] == ["1", "2", "3", "4"]
    assert result.rotation_deg == 0 and not result.mirrored and not result.origin_moved
    assert not result.only_generated and not result.only_reference


def test_one_moved_pad_is_a_pad_delta_not_an_origin_offset():
    """@brief Positive: one pad moved among four is that pad's centre delta; the median keeps
    the origin. Negative twin: the other three pads show no difference."""
    result = lc.compare_footprints(_base(), _base(moves={"3": (0.1, 0.0)}))
    assert not result.identical and not result.origin_moved
    assert [pad.number for pad in result.differing_pads] == ["3"]
    moved = result.differing_pads[0]
    assert moved.differences == ("centre",)
    assert moved.centre == pytest.approx((0.1, 0.0))


def test_a_constant_shift_of_every_pad_is_one_origin_offset():
    """@brief Positive: every pad shifted by the same vector is ONE origin offset and no pad
    delta. Negative twin (above): one pad moved is not an origin offset."""
    result = lc.compare_footprints(_base(), _base(offset=(1.27, -0.5)))
    assert result.origin_moved and result.origin_offset == pytest.approx((1.27, -0.5))
    assert not result.differing_pads
    assert not result.identical, "an origin offset is a difference, reported once"


def test_the_tolerance_separates_identical_from_different():
    """@brief Positive: 0.5 µm is a difference at the default tolerance (exact on lengths rounded
    to KiCad's 1 nm unit). Negative: within a declared 1 µm tolerance the same pair is identical.

    CONTRACT CHANGED 2026-11-21 (review L4-5): the default tolerance is 0 on lengths rounded as
    KiCad loads them, no longer one internal unit on unrounded lengths (two resolutions: 1 and
    1.000001 mm compared equal although KiCad loads them as different lengths)."""
    other = _base(moves={"2": (0.0005, 0.0)})
    assert not lc.compare_footprints(_base(), other).identical
    assert lc.compare_footprints(_base(), other, tolerance_mm=0.001).identical
    assert lc.DEFAULT_TOLERANCE_MM == 0.0 and lc.KICAD_INTERNAL_UNIT_MM == 1e-6
    for bad in (-1, math.nan, math.inf, True, "0.1"):
        with pytest.raises(ValueError):
            lc.compare_footprints(_base(), _base(), tolerance_mm=bad)


# ── turn and mirror ─────────────────────────────────────────────────────

def _turned(points, quarters):
    """Points turned the KiCad way (same convention as component_check._rotated)."""
    out = []
    for number, x, y in points:
        tx, ty = check._rotated(x, y, 90 * quarters)
        out.append((number, round(tx, 9), round(ty, 9)))
    return out


@pytest.mark.parametrize("quarters", [1, 2, 3])
def test_a_quarter_turn_is_detected_and_reported(quarters):
    """@brief Positive: the reference is the generated footprint turned by 90/180/270 degrees
    (pads turned with it): the turn is reported, no pad differs after it, and the
    comparison is not «identical»."""
    rect = (2.0, 0.6)
    generated = _footprint([_pad(n, x, y, size=rect) for n, x, y in BASE])
    reference = _footprint([_pad(n, x, y, size=rect, rotation=90 * quarters)
                            for n, x, y in _turned(BASE, quarters)])
    result = lc.compare_footprints(generated, reference)
    assert result.rotation_deg == 90 * quarters and not result.mirrored
    assert not result.differing_pads and not result.origin_moved
    assert not result.identical


def test_a_turned_pad_written_with_swapped_sides_is_the_same_pad():
    """@brief Positive: a 2×0.6 pad at 90 degrees and a 0.6×2 pad at 0 degrees are one pad.
    Negative twin: a pad that did NOT turn with the footprint is a size difference."""
    generated = _footprint([_pad(n, x, y, size=(2.0, 0.6)) for n, x, y in BASE])
    swapped = _footprint([_pad(n, x, y, size=(0.6, 2.0)) for n, x, y in _turned(BASE, 1)])
    assert not lc.compare_footprints(generated, swapped).differing_pads
    unturned = _footprint([_pad(n, x, y, size=(2.0, 0.6)) for n, x, y in _turned(BASE, 1)])
    result = lc.compare_footprints(generated, unturned)
    assert result.rotation_deg == 90
    assert {pad.differences for pad in result.differing_pads} == {("size",)}


#: A chiral layout: no turn maps it onto its mirror image.
CHIRAL = [("1", 0.0, 0.0), ("2", 2.0, 0.0), ("3", 0.0, 3.0)]


def test_a_mirrored_layout_is_reported_as_mirrored():
    """@brief Positive: the X-mirror of a chiral layout (a bottom view read as a top view) is
    `mirrored`. Negative twin: the same layout turned by 180 degrees is a turn, not a mirror."""
    generated = _footprint([_pad(n, x, y) for n, x, y in CHIRAL])
    mirrored = _footprint([_pad(n, -x, y) for n, x, y in CHIRAL])
    result = lc.compare_footprints(generated, mirrored)
    assert result.mirrored and result.rotation_deg == 0 and not result.differing_pads
    turned = _footprint([_pad(n, x, y) for n, x, y in _turned(CHIRAL, 2)])
    result = lc.compare_footprints(generated, turned)
    assert not result.mirrored and result.rotation_deg == 180


def test_a_single_row_prefers_the_turn_to_an_equivalent_mirror():
    """@brief Positive: a row of pads turned by 270 degrees, which a mirror plus a turn also
    fits, is reported as the plain turn. Negative: the same row unturned needs nothing."""
    row = [(str(i + 1), 2.54 * i, 0.0) for i in range(4)]
    circle = dict(kind="thru_hole", shape="circle", size=(1.7, 1.7), drill=1.0)
    generated = _footprint([_pad(n, x, y, **circle) for n, x, y in row])
    reference = _footprint([_pad(n, x, y, **circle) for n, x, y in _turned(row, 3)])
    result = lc.compare_footprints(generated, reference)
    assert result.rotation_deg == 270 and not result.mirrored
    plain = lc.compare_footprints(generated, generated)
    assert plain.rotation_deg == 0 and plain.identical


#: SOT-23-5 lands (KiCad's official positions): an ODD number of pads, the
#: case where a per-axis median made one anchor fit exactly under a wrong turn.
SOT23_5 = [("1", -1.1375, -0.95), ("2", -1.1375, 0.0), ("3", -1.1375, 0.95),
           ("4", 1.1375, 0.95), ("5", 1.1375, -0.95)]


def _placed(points, *, scale=1.0, quarters=0, mirrored=False, noise=None):
    """Points scaled, then placed so that the copy NEEDS (mirrored, quarters) to match the original."""
    out = []
    for index, (number, x, y) in enumerate(points):
        x, y = x * scale, y * scale
        if noise is not None:
            x, y = x + noise[index][0], y + noise[index][1]
        x, y = lc._turn(x, y, -quarters)
        out.append((number, -x if mirrored else x, y))
    return out


@pytest.mark.parametrize("scale", [1.01, 0.99, 1.03])
def test_a_scaled_copy_is_never_turned_or_mirrored(scale):
    """@brief Negative (M1): a copy scaled by 1-3 % about the origin has every pad slightly off and
    must stay unturned and unmirrored, also with an odd number of pads. Positive twin: the same
    scaled copy turned by 90 degrees IS reported as that turn."""
    reference = _footprint([_pad(n, x, y) for n, x, y in SOT23_5])
    scaled = _footprint([_pad(n, x, y) for n, x, y in _placed(SOT23_5, scale=scale)])
    result = lc.compare_footprints(scaled, reference)
    assert result.rotation_deg == 0 and not result.mirrored
    turned = _footprint([_pad(n, x, y) for n, x, y in _placed(SOT23_5, scale=scale, quarters=1)])
    result = lc.compare_footprints(turned, reference)
    assert result.rotation_deg == 90 and not result.mirrored


def test_per_pad_noise_is_never_a_turn_and_a_true_mirror_is_still_found():
    """@brief Negative (M1): ±0.02 mm of seeded noise on every pad is no turn or mirror. Positive
    twin: the same noisy copy mirrored is reported mirrored."""
    import random
    rng = random.Random(7)
    reference = _footprint([_pad(n, x, y) for n, x, y in SOT23_5])
    for _trial in range(20):
        noise = [(rng.uniform(-0.02, 0.02), rng.uniform(-0.02, 0.02)) for _ in SOT23_5]
        noisy = _footprint([_pad(n, x, y) for n, x, y in _placed(SOT23_5, noise=noise)])
        result = lc.compare_footprints(noisy, reference)
        assert result.rotation_deg == 0 and not result.mirrored
        mirrored = _footprint([_pad(n, x, y) for n, x, y in _placed(SOT23_5, noise=noise, mirrored=True)])
        result = lc.compare_footprints(mirrored, reference)
        assert result.mirrored and result.rotation_deg == 0


def test_a_turn_is_adopted_only_inside_half_the_layout_separation():
    """@brief Structural rule of `_choose_alignment`: two pads 2 mm apart, so the quarter turn is
    D = sqrt(2) mm away from no turn. Negative: reference pads that the quarter turn fits better
    than no turn (RMS 0.81 against 0.92 mm) but not inside D/2 = 0.71 mm keep the identity: the
    data do not decide. Positive twin: the turned places with 0.05 mm of error adopt the turn."""
    generated = [(-1.0, 0.0), (1.0, 0.0)]
    vague = [(-0.1, 0.2), (0.1, -0.2)]
    anchors = list(zip(generated, vague))
    assert lc._fit_rms(anchors, (False, 1)) < lc._fit_rms(anchors, (False, 0))
    assert lc._fit_rms(anchors, (False, 1)) == min(lc._fit_rms(anchors, a) for a in lc._ALIGNMENTS)
    assert lc._separation(anchors, (False, 0), (False, 1)) == pytest.approx(math.sqrt(2))
    assert lc._choose_alignment(anchors) == (False, 0)
    close = [(0.05, 1.0), (-0.05, -1.0)]
    assert lc._choose_alignment(list(zip(generated, close))) == (False, 1)


def test_a_layout_symmetric_under_the_change_keeps_the_plainer_alignment():
    """@brief Negative: a mirrored 1xN row along Y lands on the same places (separation 0), so it
    stays unmirrored; a mirrored two-pad chip is indistinguishable from a half turn and is reported
    as the plainer half turn. Positive twin: the chip turned by 90 degrees is that turn."""
    column = [(str(i + 1), 0.0, 2.54 * i) for i in range(5)]
    mirrored = _footprint([_pad(n, -x, y) for n, x, y in column])
    result = lc.compare_footprints(mirrored, _footprint([_pad(n, x, y) for n, x, y in column]))
    assert result.rotation_deg == 0 and not result.mirrored and result.identical
    chip = [("1", -0.8, 0.0), ("2", 0.8, 0.0)]
    reference = _footprint([_pad(n, x, y, size=(0.9, 0.95)) for n, x, y in chip])
    flipped = _footprint([_pad(n, -x, y, size=(0.9, 0.95)) for n, x, y in chip])
    result = lc.compare_footprints(flipped, reference)
    assert result.rotation_deg == 180 and not result.mirrored
    turned = _footprint([_pad(n, x, y, size=(0.95, 0.9)) for n, x, y in _placed(chip, quarters=1)])
    result = lc.compare_footprints(turned, reference)
    assert result.rotation_deg == 90 and not result.mirrored and not result.differing_pads


def _references(generated, alignment, noise):
    """Reference places of `generated` under `alignment` (mirrored, quarters) plus per-pad `noise`."""
    places = []
    for (gx, gy), (nx, ny) in zip(generated, noise):
        px, py = lc._place(gx, gy, *alignment)
        places.append((px + nx, py + ny))
    return places


def test_a_mirror_the_data_cannot_tell_from_the_plain_turn_is_not_adopted():
    """@brief Negative (L2): a near-collinear zig-zag row (±0.03 mm across a 2.54 mm pitch), turned
    by 90 degrees, with ±0.2 mm of error across the row: the mirror plus the same turn moves the
    pads only 0.059 mm (RMS) from the plain turn, so the data cannot tell the two apart -- yet the
    error happens to fit the mirror better (RMS 0.128 against 0.179 mm). Neither beats the other
    by half their separation, and the plainer turn is kept whichever of the two was the truth.
    Positive twin: the exact mirrored copy fits the mirror with RMS 0, below half the separation,
    and the mirror IS adopted."""
    generated = [(0.03 * (-1) ** j, 2.54 * j) for j in range(5)]
    across = [(0.0, 0.2), (0.0, -0.2), (0.0, 0.2), (0.0, -0.2), (0.0, 0.0)]
    for truth in ((False, 1), (True, 1)):
        anchors = list(zip(generated, _references(generated, truth, across)))
        separation = lc._separation(anchors, (False, 1), (True, 1))
        if truth == (False, 1):
            assert lc._fit_rms(anchors, (True, 1)) < lc._fit_rms(anchors, (False, 1))
        assert lc._fit_rms(anchors, (True, 1)) >= separation / 2
        assert lc._fit_rms(anchors, (False, 1)) >= separation / 2
        assert lc._choose_alignment(anchors) == (False, 1)
    exact = list(zip(generated, _references(generated, (True, 1), [(0.0, 0.0)] * 5)))
    assert lc._choose_alignment(exact) == (True, 1)


def _soic8(pitch, rows):
    """SOIC-8 pad centres: four per row, counter-clockwise numbering, `rows` mm between the rows."""
    left = [(-rows / 2, -1.5 * pitch + i * pitch) for i in range(4)]
    right = [(rows / 2, 1.5 * pitch - i * pitch) for i in range(4)]
    return left + right


@pytest.mark.parametrize("generated, true_places", [
    ([(-1.0, 1.0), (1.0, 1.0), (0.0, -1.0)], [(-0.95, 1.1), (0.95, 1.1), (0.0, -1.1)]),
    (_soic8(1.27, 5.4), _soic8(1.27, 5.2)),
    (_soic8(1.27, 5.4), _soic8(1.27, 4.0)),
    (_soic8(1.27, 5.4), _soic8(1.27, 3.0)),
    ([(-1.0, 0.0), (1.0, 0.0)], [(-0.9, 0.0), (0.9, 0.0)]),
    ([(-1.27, 0.0), (0.0, -0.5), (1.27, 0.0)], [(-1.27, 0.0), (0.0, 0.0), (1.27, 0.0)]),
], ids=["SOT-23", "SOIC-8 rows 5.2", "SOIC-8 rows 4.0", "SOIC-8 rows 3.0", "0805", "TO-92 bent"])
def test_real_parts_turned_with_their_dimension_errors_keep_the_plain_turn(generated, true_places):
    """@brief Positive (L2): real parts whose generated layout differs from the reference in size
    (SOT-23 pitch and rows, SOIC-8 rows 5.4 against 5.2/4.0/3.0, a 0805 spacing, a TO-92 bent
    lead against an inline one), placed by KiCad turned by 90 degrees, are still the plain quarter
    turn -- for the 0805 and the TO-92 also against the equivalent mirror plus 270 degrees, which
    fits exactly as well. Negative twin: the same parts unturned keep no turn."""
    turned = [lc._place(x, y, False, 1) for x, y in true_places]
    assert lc._choose_alignment(list(zip(generated, turned))) == (False, 1)
    assert lc._choose_alignment(list(zip(generated, true_places))) == (False, 0)


def _seeded_layouts(seed, count):
    """(truth, anchors) of seeded random layouts: grids, random clouds, near-collinear rows and
    diagonals, two close pads among others; a random alignment and origin shift, and per-pad noise
    of RMS below half the separation of the truth from no turn (the 2026-11-19 reviewer's generator).
    """
    import random
    rng = random.Random(seed)
    produced = 0
    while produced < count:
        kind = rng.choice(["grid", "random", "row", "diag", "twoclose"])
        if kind == "grid":
            columns, rows = rng.randint(1, 4), rng.randint(1, 6)
            points = [(i * 2.54, j * 1.27) for i in range(columns) for j in range(rows)]
        elif kind == "random":
            points = [(rng.uniform(-5, 5), rng.uniform(-5, 5)) for _ in range(rng.randint(2, 12))]
        elif kind == "row":
            points = [(rng.uniform(-0.05, 0.05), j * 2.54) for j in range(rng.randint(2, 8))]
        elif kind == "diag":
            points = [(k + rng.uniform(-0.2, 0.2), k + rng.uniform(-0.2, 0.2)) for k in range(rng.randint(2, 8))]
        else:
            points = [(0.0, 0.0), (rng.uniform(-0.3, 0.3), rng.uniform(-0.3, 0.3))] + \
                     [(rng.uniform(-4, 4), rng.uniform(-4, 4)) for _ in range(rng.randint(0, 3))]
        truth = rng.choice(lc._ALIGNMENTS)
        clean = [(point, lc._place(point[0], point[1], *truth)) for point in points]
        separation = lc._separation(clean, lc._ALIGNMENTS[0], truth)
        if separation < 1e-6:
            continue
        target = rng.uniform(0, 0.49) * separation
        noise = [(rng.gauss(0, 1), rng.gauss(0, 1)) for _ in points]
        mx = sum(a for a, _b in noise) / len(noise)
        my = sum(b for _a, b in noise) / len(noise)
        noise = [(a - mx, b - my) for a, b in noise]
        spread = math.sqrt(sum(a * a + b * b for a, b in noise) / len(noise)) or 1.0
        shift = (rng.uniform(-3, 3), rng.uniform(-3, 3))
        noise = [(a / spread * target + shift[0], b / spread * target + shift[1]) for a, b in noise]
        produced += 1
        yield truth, list(zip(points, _references(points, truth, noise)))


def test_property_the_choice_is_the_plainest_alignment_the_data_do_not_rule_out():
    """@brief Property (L2), 3000 seeded layouts of the reviewer's generator, where two candidates
    are often nearly indistinguishable (near-collinear rows and diagonals, two close pads). With
    «A beats B» meaning A's RMS is below half the separation of A and B:

    - positive: when the truth beats every candidate it is not equivalent to, it is chosen (or
      its plainest equivalent);
    - negative: the choice is never one the truth beats -- the data never refute it -- and every
      plainer alignment is beaten by some candidate, so noise never picks a mirror or a larger
      turn among alignments the data cannot tell apart (before the fix: 1,410 of 17,138 cases
      chose the less plain of an undecided pair with the reviewer's seed).

    The run must also contain undecided cases where the smallest RMS is NOT chosen, or it would
    not exercise the rule."""
    def beats(anchors, rms, winner, loser):
        """True when `winner` fits decidedly better than `loser` (RMS below half their separation)."""
        return rms[winner] + 1e-9 < lc._separation(anchors, winner, loser) / 2

    wrong, plain_kept = [], 0
    for truth, anchors in _seeded_layouts(7, 3000):
        rms = {alignment: lc._fit_rms(anchors, alignment) for alignment in lc._ALIGNMENTS}
        chosen = lc._choose_alignment(anchors)
        others = [a for a in lc._ALIGNMENTS if lc._separation(anchors, a, truth) > 1e-6]
        if all(beats(anchors, rms, truth, other) for other in others) and \
                lc._separation(anchors, chosen, truth) > 1e-6:
            wrong.append(("truth inside its radius missed", truth, chosen))
        if chosen != truth and beats(anchors, rms, truth, chosen):
            wrong.append(("choice refuted by the truth", truth, chosen))
        for plainer in lc._ALIGNMENTS[:lc._ALIGNMENTS.index(chosen)]:
            if not any(beats(anchors, rms, other, plainer) for other in lc._ALIGNMENTS if other != plainer):
                wrong.append(("an unbeaten plainer alignment skipped", plainer, chosen))
        if rms[chosen] > min(rms.values()) + 1e-9:
            plain_kept += 1
    assert not wrong
    assert plain_kept > 0


# ── origin offset versus positions that differ (L2) ─────────────────────

ROW_254 = [(str(i + 1), 0.0, 2.54 * i) for i in range(5)]


def test_a_pitch_error_is_pad_deltas_not_an_origin_offset():
    """@brief Negative (L2): a 1x5 row at pitch 2.50 instead of 2.54, pad 1 on the origin in both:
    the median offset (0.08 mm) would leave pad 1 worse off, so no origin offset is reported and
    the pads carry their deltas from the common origin (0, 0.04 ... 0.16). Positive twin: the same
    row also shifted by 5 mm is a common shift (every pad gets closer) reported once, with the
    pitch error left in the pad deltas."""
    reference = _footprint([_pad(n, x, y) for n, x, y in ROW_254])
    short = [(n, x, y * 2.50 / 2.54) for n, x, y in ROW_254]
    result = lc.compare_footprints(_footprint([_pad(n, x, y) for n, x, y in short]), reference)
    assert not result.origin_moved and result.origin_offset == (0.0, 0.0)
    assert [round(pad.centre[1], 6) for pad in result.pads] == [0.0, 0.04, 0.08, 0.12, 0.16]
    shifted = _footprint([_pad(n, x, y - 5.0) for n, x, y in short])
    result = lc.compare_footprints(shifted, reference)
    assert result.origin_moved and result.origin_offset == pytest.approx((0.0, 5.08))
    assert [round(pad.centre[1], 6) for pad in result.pads] == [-0.08, -0.04, 0.0, 0.04, 0.08]


def test_two_pads_with_one_moved_show_raw_deltas():
    """@brief Negative (L2): with two shared pads and one moved by 0.1 mm no common shift exists
    (the median would move the unmoved pad), so the moved pad carries the whole 0.1 mm. Positive
    twin: both moved by 0.1 mm is one origin offset."""
    reference = _footprint([_pad("1", 0, 0), _pad("2", 2.54, 0)])
    result = lc.compare_footprints(_footprint([_pad("1", 0, 0), _pad("2", 2.64, 0)]), reference)
    assert not result.origin_moved
    assert [pad.number for pad in result.moved_pads] == ["2"]
    assert result.moved_pads[0].centre == pytest.approx((-0.1, 0.0))
    result = lc.compare_footprints(_footprint([_pad("1", 0.1, 0), _pad("2", 2.64, 0)]), reference)
    assert result.origin_moved and not result.moved_pads


def test_the_row_says_positions_differ_instead_of_an_origin(monkeypatch, tmp_path):
    """@brief Negative (L2): a pitch error is worded «positions differ», never «origin». Positive
    twin: a constant shift is worded as the origin offset, without «positions differ»."""
    _declared(monkeypatch, tmp_path, _footprint([_pad(n, x, y) for n, x, y in ROW_254]))
    short = _footprint([_pad(n, x, y * 2.50 / 2.54) for n, x, y in ROW_254])
    (row,) = check.library_comparison_checks(short, "Lib:Ref")
    assert "Posizioni dei pad diverse" in row.detail and "Origine diversa" not in row.detail
    assert row.pins == ("2", "3", "4", "5")
    moved = _footprint([_pad(n, x + 1.0, y) for n, x, y in ROW_254])
    (row,) = check.library_comparison_checks(moved, "Lib:Ref")
    assert "Origine diversa" in row.detail and "Posizioni dei pad diverse" not in row.detail


def test_fewer_than_two_shared_positions_decide_no_alignment():
    """@brief Negative: with one pad number in common, no turn or origin offset is inferred
    (one pad cannot tell a moved pad from a moved origin); the pad delta is raw."""
    generated = _footprint([_pad("1", 0, 0), _pad("2", 2, 0)])
    reference = _footprint([_pad("1", 1, 0), _pad("9", 3, 0)])
    result = lc.compare_footprints(generated, reference)
    assert not result.transform_determined and result.origin_offset == (0.0, 0.0)
    assert result.differing_pads[0].centre == pytest.approx((1.0, 0.0))
    assert result.only_generated == ("2",) and result.only_reference == ("9",)


# ── pads on one side, drills, shapes, layers ────────────────────────────

def test_a_missing_pad_is_listed_on_its_side():
    """@brief Positive: a pad only in the reference, and one only in the generated footprint,
    are listed by number. Negative: the pads present on both sides are not."""
    three = _footprint([_pad(n, x, y) for n, x, y in BASE[:3]])
    result = lc.compare_footprints(three, _base())
    assert result.only_reference == ("4",) and not result.only_generated
    assert not result.differing_pads
    result = lc.compare_footprints(_base(), three)
    assert result.only_generated == ("4",) and not result.only_reference


def test_a_different_drill_is_a_drill_difference_only():
    """@brief Positive: one hole 0.8 instead of 1.0 is a «drill» difference of that pad.
    Negative: the pad with the same hole has none; an SMD pad has no drill to compare."""
    def tht(drill_2):
        return _footprint([_pad("1", 0, 0, kind="thru_hole", shape="circle", size=(1.7, 1.7), drill=1.0),
                           _pad("2", 2.54, 0, kind="thru_hole", shape="circle", size=(1.7, 1.7),
                                drill=drill_2)])
    result = lc.compare_footprints(tht(1.0), tht(0.8))
    assert [(pad.number, pad.differences) for pad in result.differing_pads] == [("2", ("drill",))]
    assert result.differing_pads[0].drill == ((1.0, 1.0), (0.8, 0.8))


def test_shape_type_and_layers_are_compared_with_kicad_wildcards():
    """@brief Positive: «*.Mask» equals «F.Mask B.Mask»; another shape or type differs.
    Negative: «*.Cu» (inner copper too) is NOT «F.Cu B.Cu»."""
    def one(**kw):
        return _footprint([_pad("1", 0, 0, **kw), _pad("2", 2.54, 0, **kw)])
    base = dict(kind="thru_hole", shape="circle", size=(1.7, 1.7), drill=1.0)
    same = dict(base, layers='"*.Cu" "F.Mask" "B.Mask"')
    assert lc.compare_footprints(one(**base), one(**same)).identical
    outer = dict(base, layers='"F.Cu" "B.Cu" "*.Mask"')
    assert {p.differences for p in lc.compare_footprints(one(**base), one(**outer)).pads} == {("layers",)}
    oval = dict(base, shape="oval")
    # CONTRACT CHANGED (review of 2026-11-21, M3-4): spoke angles are compared by their EFFECTIVE
    # values; neither pad writes one, and KiCad's default is 45 on a circle, 90 on an oval, so the
    # settings differ too («45 (predefinito) invece di 90 (predefinito)»). Before, two absent
    # angles were equal texts and the different thermal reliefs went unreported.
    pads = lc.compare_footprints(one(**base), one(**oval)).pads
    assert {p.differences for p in pads} == {("shape", "settings")}
    assert {p.settings for p in pads} == {(("thermal_bridge_angle", "45", "90"),)}
    rect = dict(base, shape="rect")
    assert {p.differences for p in lc.compare_footprints(one(**oval), one(**rect)).pads} == {("shape",)}


def test_repeated_numbers_are_paired_by_nearest_position():
    """@brief Positive: two «MP» tabs, one moved in the reference: only that tab differs, the
    pairing does not depend on the file order. Negative: unmoved tabs pair cleanly."""
    pads = [("1", 0, 0), ("2", 2, 0), ("MP", -5, 0), ("MP", 5, 0)]
    generated = _footprint([_pad(n, x, y) for n, x, y in pads])
    moved = _footprint([_pad("MP", 5, 0.2), _pad("1", 0, 0), _pad("2", 2, 0), _pad("MP", -5, 0)])
    result = lc.compare_footprints(generated, moved)
    assert [(p.number, p.differences) for p in result.differing_pads] == [("MP", ("centre",))]
    assert not result.only_generated and not result.only_reference
    assert not lc.compare_footprints(generated, generated).differing_pads


# ── courtyard and reading ───────────────────────────────────────────────

def test_courtyard_box_is_compared_whatever_graphics_draw_it():
    """@brief Positive: a courtyard drawn as four lines equals the same box as a rectangle.
    Negative: a box 0.1 mm wider differs on that side only."""
    lines = "".join(f'\t(fp_line (start {a}) (end {b}) (layer "F.CrtYd"))\n' for a, b in (
        ("-3 -2", "3 -2"), ("3 -2", "3 2"), ("3 2", "-3 2"), ("-3 2", "-3 -2")))
    drawn = _base().replace('\t(pad "1"', lines + '\t(pad "1"', 1)
    rect = _base(courtyard=(-3, -2, 3, 2))
    assert lc.compare_footprints(drawn, rect).identical
    wider = _base(courtyard=(-3, -2, 3.1, 2))
    result = lc.compare_footprints(rect, wider)
    (courtyard,) = result.courtyards
    assert courtyard.different and courtyard.delta == pytest.approx((0, 0, 0.1, 0))


@pytest.mark.parametrize("mid, box", [("0 -1", (-1, -1, 1, 0)), ("0 1", (-1, 0, 1, 1))])
def test_an_arc_courtyard_is_bounded_by_its_swept_side(mid, box):
    """@brief Positive and negative: the same end points with the middle point up or down
    bound opposite half-planes (the axis extremes of the swept side only)."""
    arc = f'\t(fp_arc (start -1 0) (mid {mid}) (end 1 0) (layer "F.CrtYd"))\n'
    record = lc.read_footprint_text(_base().replace('\t(pad "1"', arc + '\t(pad "1"', 1))
    assert record.courtyards["F.CrtYd"] == pytest.approx(box)


def test_unreadable_texts_are_refused_with_a_cause():
    """@brief Negative: not a footprint, unbalanced, a pad without size are refused, each with
    its declared code; positive: a bare-number pad («(pad 1 ...)», old files) reads as «1»."""
    with pytest.raises(lc.FootprintReadError) as error:
        lc.read_footprint_text('(symbol "x")')
    assert error.value.code == "not_footprint"
    with pytest.raises(lc.FootprintReadError) as error:
        lc.read_footprint_text('(footprint "x" (pad "1" smd rect (at 0 0)')
    assert error.value.code == "parse"
    with pytest.raises(lc.FootprintReadError) as error:
        lc.read_footprint_text('(footprint "x" (pad "1" smd rect (at 0 0) (layers "F.Cu")))')
    assert error.value.code == "pad"
    record = lc.read_footprint_text('(footprint "x" (pad 1 smd rect (at 0 0) (size 1 1) (layers "F.Cu")))')
    assert record.pads[0].number == "1"


# ── the declared reference ──────────────────────────────────────────────

def test_split_reference_accepts_only_library_colon_name():
    """@brief Positive: «Lib:Name» splits; negatives: no colon, an empty part, a path."""
    assert lc.split_reference("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm") == (
        "Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm")
    for bad in (None, "", "SOIC-8", ":x", "x:", "a:../b", "a:b/c", "..:x", "a:b\\c"):
        assert lc.split_reference(bad) is None, bad


def _library(root: Path, nickname: str, name: str = "Part") -> Path:
    """A ``<nickname>.pretty`` folder under `root` holding one footprint file."""
    pretty = root / f"{nickname}.pretty"
    pretty.mkdir(parents=True, exist_ok=True)
    (pretty / f"{name}.kicad_mod").write_text(_base(), encoding="utf-8")
    return pretty


def _table(path: Path, rows: str) -> Path:
    """An fp-lib-table with the given ``(lib ...)`` rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"(fp_lib_table\n\t(version 7)\n{rows})\n", encoding="utf-8")
    return path


def test_a_nested_kicad_table_resolves_the_installation_variable(tmp_path):
    """@brief Positive: the global table includes the table shipped in ``share/kicad/template``
    (a «Table» row, KiCad 10), whose ``${KICAD10_FOOTPRINT_DIR}`` is the ``footprints`` beside
    it. Negative: a footprint the library lacks is None, without falling back elsewhere."""
    share = tmp_path / "KiCad" / "share" / "kicad"
    pretty = _library(share / "footprints", "Package_SO")
    template = _table(share / "template" / "fp-lib-table",
                      '\t(lib (name "Package_SO")(type "KiCad")'
                      '(uri "${KICAD10_FOOTPRINT_DIR}/Package_SO.pretty")(options "")(descr ""))\n')
    glob = _table(tmp_path / "settings" / "10.0" / "fp-lib-table",
                  f'\t(lib (name "KiCad")(type "Table")(uri "{template.as_posix()}")(options "")(descr ""))\n')
    kwargs = dict(global_table=glob, footprint_root=tmp_path / "elsewhere", environ={})
    found = lc.reference_footprint_path("Package_SO", "Part", **kwargs)
    assert found == pretty / "Part.kicad_mod"
    _library(tmp_path / "elsewhere", "Package_SO", "Other")
    assert lc.reference_footprint_path("Package_SO", "Other", **kwargs) is None


def test_the_project_table_shadows_the_global_one(tmp_path):
    """@brief Positive: a nickname in the project's table (``${KIPRJMOD}``) wins over the global
    one. Negative: a disabled project row names the library but resolves nothing."""
    project = tmp_path / "project"
    mine = _library(project / "libs", "Lib")
    theirs = _library(tmp_path / "global", "Lib")
    glob = _table(tmp_path / "settings" / "fp-lib-table",
                  f'\t(lib (name "Lib")(type "KiCad")(uri "{theirs.as_posix()}"))\n')
    _table(project / "fp-lib-table",
           '\t(lib (name "Lib")(type "KiCad")(uri "${KIPRJMOD}/libs/Lib.pretty"))\n')
    kwargs = dict(global_table=glob, footprint_root=tmp_path / "none", environ={})
    assert lc.reference_footprint_path("Lib", "Part", project_dir=project, **kwargs) == mine / "Part.kicad_mod"
    assert lc.reference_footprint_path("Lib", "Part", **kwargs) == theirs / "Part.kicad_mod"
    _table(project / "fp-lib-table",
           '\t(lib (name "Lib")(type "KiCad")(uri "${KIPRJMOD}/libs/Lib.pretty")(disabled))\n')
    assert lc.reference_footprint_path("Lib", "Part", project_dir=project, **kwargs) is None


def test_variables_come_from_the_environment_then_configure_paths(tmp_path):
    """@brief Positive: a user variable stored in «Configure Paths» (``kicad_common.json`` beside
    the global table) resolves; the process environment overrides it. Negative: an unknown
    variable resolves nothing."""
    stored = _library(tmp_path / "stored", "Mine")
    env = _library(tmp_path / "env", "Mine")
    settings = tmp_path / "settings"
    glob = _table(settings / "fp-lib-table",
                  '\t(lib (name "Mine")(type "KiCad")(uri "${MY_LIBS}/Mine.pretty"))\n'
                  '\t(lib (name "Lost")(type "KiCad")(uri "${NOWHERE}/Lost.pretty"))\n')
    (settings / "kicad_common.json").write_text(
        '{"environment": {"vars": {"MY_LIBS": "%s"}}}' % (tmp_path / "stored").as_posix(),
        encoding="utf-8")
    kwargs = dict(global_table=glob, footprint_root=tmp_path / "none")
    assert lc.reference_footprint_path("Mine", "Part", environ={}, **kwargs) == stored / "Part.kicad_mod"
    assert lc.reference_footprint_path(
        "Mine", "Part", environ={"MY_LIBS": (tmp_path / "env").as_posix()}, **kwargs) == env / "Part.kicad_mod"
    _library(tmp_path / "none", "Lost")
    assert lc.reference_footprint_path("Lost", "Part", environ={}, **kwargs) is None
    lost = lc.resolve_reference_footprint("Lost", "Part", environ={}, **kwargs)
    assert lost.path is None and lost.unresolved == ("NOWHERE",)
    known = lc.resolve_reference_footprint("Mine", "Nope", environ={}, **kwargs)
    assert known.path is None and known.unresolved == (), "a missing footprint is not an unknown variable"


def test_without_a_table_row_the_official_layout_is_used(tmp_path):
    """@brief Positive: a nickname no table names is looked for as ``<nickname>.pretty`` in the
    footprint folder (KiCad's own layout). Negative: an unknown nickname or name is None."""
    pretty = _library(tmp_path / "footprints", "Package_DIP")
    kwargs = dict(global_table=tmp_path / "missing" / "fp-lib-table",
                  footprint_root=tmp_path / "footprints", environ={})
    assert lc.reference_footprint_path("Package_DIP", "Part", **kwargs) == pretty / "Part.kicad_mod"
    assert lc.reference_footprint_path("Package_XX", "Part", **kwargs) is None
    assert lc.reference_footprint_path("Package_DIP", "Nope", **kwargs) is None


def test_the_resolution_uses_the_stripped_parts_it_validated(tmp_path):
    """@brief Positive (L5): a nickname and a name with surrounding spaces -- accepted by
    `split_reference`, which strips them -- resolve as their stripped spellings, both through a
    table row (the row's name is compared with the stripped nickname) and through the official
    layout (the file path is built from the stripped parts). Negative: a stripped name the library
    lacks is still None, and a name that is only spaces is refused."""
    pretty = _library(tmp_path / "footprints", "Package_DIP")
    official = dict(global_table=tmp_path / "missing" / "fp-lib-table",
                    footprint_root=tmp_path / "footprints", environ={})
    assert lc.resolve_reference_footprint(" Package_DIP", "Part ", **official).path == pretty / "Part.kicad_mod"
    assert lc.resolve_reference_footprint(" Package_DIP ", " Nope", **official).path is None
    assert lc.resolve_reference_footprint("Package_DIP", "   ", **official).path is None
    mine = _library(tmp_path / "mine", "Lib")
    glob = _table(tmp_path / "settings" / "fp-lib-table",
                  f'\t(lib (name "Lib")(type "KiCad")(uri "{mine.as_posix()}"))\n')
    table = dict(global_table=glob, footprint_root=tmp_path / "none", environ={})
    assert lc.resolve_reference_footprint("  Lib", " Part", **table).path == mine / "Part.kicad_mod"


def test_kicad_built_in_third_party_default_resolves_a_pcm_library(tmp_path):
    """@brief Positive (L1): a global row ``${KICAD10_3RD_PARTY}/footprints/...`` resolves through
    KiCad's built-in default ``<Documents>/KiCad/10.0/3rdparty`` when neither the environment nor
    «Configure Paths» sets it; a nightly ``9.99`` folder reads the KICAD10 variables too. Negative:
    without that folder the footprint is unresolved, and the environment still wins over the default."""
    documents = tmp_path / "Documents"
    pretty = _library(documents / "KiCad" / "10.0" / "3rdparty" / "footprints" / "vendor", "Espressif")
    glob = _table(tmp_path / "settings" / "10.0" / "fp-lib-table",
                  '\t(lib (name "PCM_Espressif")(type "KiCad")'
                  '(uri "${KICAD10_3RD_PARTY}/footprints/vendor/Espressif.pretty"))\n')
    kwargs = dict(global_table=glob, footprint_root=tmp_path / "none")
    found = lc.reference_footprint_path("PCM_Espressif", "Part", environ={}, documents_dir=documents, **kwargs)
    assert found == pretty / "Part.kicad_mod"
    nightly = tmp_path / "Nightly"
    moved = _library(nightly / "KiCad" / "9.99" / "3rdparty" / "footprints" / "vendor", "Espressif")
    assert lc.reference_footprint_path("PCM_Espressif", "Part", environ={}, documents_dir=nightly,
                                       **kwargs) == moved / "Part.kicad_mod"
    empty = lc.resolve_reference_footprint("PCM_Espressif", "Part", environ={},
                                           documents_dir=tmp_path / "Empty", **kwargs)
    assert empty.path is None and empty.unresolved == ()
    other = _library(tmp_path / "env" / "footprints" / "vendor", "Espressif")
    assert lc.reference_footprint_path(
        "PCM_Espressif", "Part", environ={"KICAD10_3RD_PARTY": (tmp_path / "env").as_posix()},
        documents_dir=documents, **kwargs) == other / "Part.kicad_mod"


def test_kicad_install_variables_default_to_the_shipped_share_folder(tmp_path):
    """@brief Positive (L1): in the table shipped in ``share/kicad/template`` the symbol, 3D and
    template variables are the installation's sibling folders. Negative: a variable KiCad does not
    define stays unknown."""
    share = tmp_path / "KiCad" / "share" / "kicad"
    (share / "footprints").mkdir(parents=True)
    table = _table(share / "template" / "fp-lib-table", "")
    lookup = lc._variables(table, None, {}, None, lambda: None, lambda: [])
    assert lookup("KICAD10_SYMBOL_DIR") == (share / "symbols").as_posix()
    assert lookup("KICAD10_3DMODEL_DIR") == (share / "3dmodels").as_posix()
    assert lookup("KICAD9_TEMPLATE_DIR") == (share / "template").as_posix()
    assert lookup("KICAD10_FOOTPRINT_DIR") == (share / "footprints").as_posix()
    assert lookup("SOMETHING_ELSE") is None


def test_an_unresolved_variable_is_named_in_the_row(monkeypatch):
    """@brief Negative (L1): a library whose row needs an unknown variable is a SKIP that names
    the variable, never «not found». Positive twin: an unknown footprint with every variable known
    says «not found»."""
    # CONTRACT CHANGED 2026-11-19: the row passes `project_dir=` to the resolver.
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(None, ("MY_LIBS",)))
    (row,) = check.library_comparison_checks(_base(), "Lib:Ref")
    assert row.status == "SKIP" and "variabile MY_LIBS non risolta" in row.detail
    assert "non trovato" not in row.detail


def test_the_pads_are_listed_in_the_projects_one_natural_order():
    """@brief The comparison uses `core.pad_numbering.natural_key`: «A2» before «A10», as the pinout
    table and the pad numbering order them. Negative: the plain text order (the module's former own
    key compared non-decimal numbers as text) would put «A10» before «A2»."""
    from kicadgen.core import pad_numbering
    assert lc.natural_key is pad_numbering.natural_key, "one implementation, imported"
    numbers = ["A10", "A2", "A1", "10", "2", "EP"]
    pads = [_pad(number, 0.0, 2.0 * index) for index, number in enumerate(numbers)]
    result = lc.compare_footprints(_footprint(pads), _footprint(pads))
    assert [pad.number for pad in result.pads] == ["2", "10", "A1", "A2", "A10", "EP"]
    assert sorted(["A10", "A2"]) == ["A10", "A2"], "the text order the natural key corrects"


def test_the_row_resolves_through_the_given_project_folder(monkeypatch, tmp_path):
    """@brief Positive: `project_dir` reaches the resolver (a library registered only in the project's
    table resolves). Negative: without it the resolver gets None (global table and official layout)."""
    seen = []
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **options: seen.append(options.get("project_dir"))
                        or lc.ReferenceResolution(None))
    check.library_comparison_checks(_base(), "Lib:Ref", project_dir=tmp_path)
    check.library_comparison_checks(_base(), "Lib:Ref")
    assert seen == [tmp_path, None]


def test_suggestions_come_from_the_part_number_witness(tmp_path):
    """@brief Positive: a part-number witness becomes a «Library:Name» suggestion. Negative: an
    unrelated part number suggests nothing (the user still declares the reference)."""
    _library(tmp_path, "Relay_THT", "Relay_DPDT_Omron_G5V-2")
    assert lc.suggested_references("G5V-2-H1", tmp_path) == ["Relay_THT:Relay_DPDT_Omron_G5V-2"]
    assert lc.suggested_references("LM358", tmp_path) == []


# ── the component-check row ─────────────────────────────────────────────

def _declared(monkeypatch, tmp_path, text):
    """Declare a reference whose resolution gives a file holding `text`."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(text, encoding="utf-8")
    # CONTRACT CHANGED 2026-11-19: the row passes `project_dir=` to the resolver.
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))


def test_no_declared_reference_gives_no_row():
    """@brief Negative: without a declared reference there is no row at all."""
    assert check.library_comparison_checks(_base(), None) == []
    assert check.library_comparison_checks(_base(), "  ") == []


def test_the_row_is_ok_within_tolerance_and_warn_otherwise(monkeypatch, tmp_path):
    """@brief Positive: the same footprint is OK. Negative: a moved pad is a WARN that names the
    pad, carries the per-pad text and a remedy -- never an ERROR."""
    _declared(monkeypatch, tmp_path, _base())
    (row,) = check.library_comparison_checks(_base(), "Lib:Ref")
    assert (row.status, row.code, row.category) == ("OK", "library_compare", "final")
    (row,) = check.library_comparison_checks(_base(moves={"3": (0.1, 0)}), "Lib:Ref")
    assert row.status == "WARN" and row.pins == ("3",)
    # Reference minus generated: the GENERATED pad moved by +0.1 mm.
    assert "Pad 3" in row.detail and "(-0.1; 0)" in row.detail and row.remedy
    assert row.importance == check.IMPORTANCE_FINAL_REVIEW


def test_the_row_reports_turn_and_origin_once(monkeypatch, tmp_path):
    """@brief Positive: a turned and shifted reference says the turn and the origin offset once,
    with no pad line. Negative: a declared tolerance does not hide the turn."""
    rows = [_pad(n, x + 1, y) for n, x, y in _turned(BASE, 2)]
    _declared(monkeypatch, tmp_path, _footprint(rows))
    (row,) = check.library_comparison_checks(_base(), "Lib:Ref", tolerance_mm=0.01)
    assert row.status == "WARN" and "180°" in row.detail and "Pad " not in row.detail
    assert row.pins == ()


def test_a_reference_that_cannot_be_used_is_a_skip(monkeypatch, tmp_path):
    """@brief Negative: an invalid reference, one not found, an unreadable reference file or an
    unreadable component footprint give a SKIP row, never an ERROR."""
    (row,) = check.library_comparison_checks(_base(), "no-colon")
    assert row.status == "SKIP"
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(None))
    (row,) = check.library_comparison_checks(_base(), "Lib:Ref")
    assert row.status == "SKIP"
    assert "non trovato" in row.detail and "variabile" not in row.detail
    _declared(monkeypatch, tmp_path, "(not a footprint")
    (row,) = check.library_comparison_checks(_base(), "Lib:Ref")
    assert row.status == "SKIP"
    _declared(monkeypatch, tmp_path, _base())
    (row,) = check.library_comparison_checks(None, "Lib:Ref")
    assert row.status == "SKIP"


def _component(tmp_path):
    """A component folder with a footprint and no STEP."""
    pretty = tmp_path / "Demo" / "Demo.pretty"
    pretty.mkdir(parents=True)
    (pretty / "Demo.kicad_mod").write_text(_base(name="Demo"), encoding="utf-8")
    return tmp_path / "Demo"


ROWS = [{"pin": n, "name": f"P{n}", "electrical_type": "passive", "electrical_type_reviewed": True}
        for n, _x, _y in BASE]


def test_verify_component_adds_the_row_only_when_declared(monkeypatch, tmp_path):
    """@brief Positive: a declared reference adds one «library_compare» row after the footprint
    stage. Negative: no declaration, no row; and the row never blocks (no ERROR)."""
    monkeypatch.setattr(check, "find_kicad_cli", lambda: None)
    folder = _component(tmp_path)
    plain = check.verify_component(folder, "Demo", ROWS)
    assert not [row for row in plain if row.code == "library_compare"]
    _declared(monkeypatch, tmp_path, _base(moves={"1": (0.2, 0)}))
    rows = check.verify_component(folder, "Demo", ROWS, library_reference="Lib:Ref")
    codes = [row.code for row in rows]
    (row,) = [row for row in rows if row.code == "library_compare"]
    assert row.status == "WARN"
    assert codes.index("library_compare") > codes.index("footprint_file")
    assert codes.index("library_compare") < codes.index("pin_pad")
    assert "library_compare" not in check.BLOCKING_CHECKS


def test_the_row_is_recomposed_in_another_language(monkeypatch, tmp_path):
    """@brief Positive: every text of the row comes from `tx`, so `localized` can render it again."""
    _declared(monkeypatch, tmp_path, _base())
    (row,) = check.library_comparison_checks(_base(moves={"2": (0, 0.3)}), "Lib:Ref")
    assert set(row.texts) == {"title", "detail", "remedy"}
    assert check.localized(row).detail == row.detail


# ── KiCad-backed goldens: the project's generators against the official library ──

def _official(nickname, name):
    """The official footprint file, or skip when KiCad's footprint library is not installed."""
    root = library_footprints.footprints_root()
    if root is None:
        pytest.skip("KiCad footprint library not installed")
    path = lc.reference_footprint_path(nickname, name, footprint_root=root, environ={},
                                       global_table=Path(root) / "missing-global-table")
    if path is None:
        pytest.skip(f"{nickname}:{name} not in this KiCad")
    return path


def _report(capsys, label, result):
    """Print the measured deltas of one golden comparison (the test's report)."""
    with capsys.disabled():
        print(f"\n[library-compare] {label}: turn {result.rotation_deg} deg, "
              f"mirrored {result.mirrored}, origin offset {result.origin_offset}, "
              f"anchors {result.anchors}")
        for pad in result.pads:
            print(f"  pad {pad.number}: centre d{tuple(round(v, 6) for v in pad.centre)} "
                  f"size {pad.size[0]} vs {pad.size[1]} drill {pad.drill[0]} vs {pad.drill[1]} "
                  f"shape {pad.shape[0]} vs {pad.shape[1]} -> {pad.differences or 'same'}")
        for courtyard in result.courtyards:
            print(f"  {courtyard.layer}: generated "
                  f"{tuple(round(v, 4) for v in courtyard.generated or ())} reference "
                  f"{tuple(round(v, 4) for v in courtyard.reference or ())}")


def _pitches(record, chain):
    """Centre distances between consecutive pad numbers of `chain` in a FootprintRecord."""
    by_number = {pad.number: pad for pad in record.pads}
    return [math.dist((by_number[a].x, by_number[a].y), (by_number[b].x, by_number[b].y))
            for a, b in zip(chain, chain[1:])]


def _structural(generated_text, reference_path, chains):
    """The comparison plus the structural facts every golden asserts: same numbering, same pitch."""
    generated = lc.read_footprint_text(generated_text)
    reference = lc.read_footprint_file(reference_path)
    result = lc.compare_footprints(generated, reference)
    assert not result.only_generated and not result.only_reference
    assert sorted(p.number for p in generated.pads) == sorted(p.number for p in reference.pads)
    assert result.transform_determined and result.anchors == len(reference.pads)
    for chain in chains:
        assert _pitches(generated, chain) == pytest.approx(_pitches(reference, chain), abs=lc.DEFAULT_TOLERANCE_MM)
    return result


def test_golden_soic8_against_the_official_footprint(capsys):
    """@brief SOIC-8 3.9x4.9 P1.27 built by `build_package` from the values a user reads off a
    datasheet: pitch 1.27 (the official name and JEDEC MS-012AA of its description), lands from
    a typical recommended pattern (TI D0008A: 1.55 x 0.6 mm pads, 5.4 mm between row centres).
    Asserted: numbering, pitch, no turn, no mirror, no origin offset (both centre the body);
    the lands are REPORTED, not asserted (IPC lands of the library vs a datasheet pattern)."""
    from kicadgen.core.package_geometry import PackageGeometry, PinSpec
    from kicadgen.generators.package import build_package
    path = _official("Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm")
    pins = [PinSpec(str(i + 1), -2.7, -1.905 + 1.27 * i, 1.55, 0.6) for i in range(4)]
    pins += [PinSpec(str(i + 5), 2.7, 1.905 - 1.27 * i, 1.55, 0.6) for i in range(4)]
    geometry = PackageGeometry(name="SOIC8", family="soic", body_length_mm=3.9,
                               body_width_mm=4.9, pins=pins, lead_form="gull_wing")
    result = _structural(build_package(geometry).render(), path, [("1", "2", "3", "4"), ("5", "6", "7", "8")])
    _report(capsys, "SOIC-8 (build_package, TI D0008A lands)", result)
    assert result.rotation_deg == 0 and not result.mirrored and not result.origin_moved


def test_golden_dip8_against_the_official_footprint(capsys):
    """@brief DIP-8 W7.62 built by `build_pin_header` with a U pin map seen from the top: the
    values of the official description (row spacing 7.62 mm) and the DIP pitch 2.54 mm; pad and
    drill are the generator's defaults (no datasheet value typed). Asserted: numbering, pitch,
    no mirror; the turn and the origin offset are structural facts of the two conventions
    (pins along X from the grid origin vs pins along Y from pin 1) and are reported."""
    from kicadgen.generators.pin_header import PinHeaderParams, build_pin_header
    path = _official("Package_DIP", "DIP-8_W7.62mm")
    pin_map = {1: (1, 0), 2: (1, 1), 3: (1, 2), 4: (1, 3), 5: (0, 3), 6: (0, 2), 7: (0, 1), 8: (0, 0)}
    params = PinHeaderParams(name="DIP8", rows=2, cols=4, pitch=2.54, row_spacing=7.62, pin_map=pin_map)
    result = _structural(build_pin_header(params).render(), path,
                         [("1", "2", "3", "4"), ("5", "6", "7", "8"), ("4", "5")])
    _report(capsys, "DIP-8 (build_pin_header, generator default pads)", result)
    assert not result.mirrored
    assert not any("centre" in pad.differences for pad in result.pads)


def test_golden_pin_header_1x4_against_the_official_footprint(capsys):
    """@brief 1x4 pin header P2.54 built by `build_pin_header` (the official name's values; pad
    and drill are the generator's defaults). Asserted: numbering, pitch, no mirror, no pad
    centre difference after the reported turn (the generator lays a row along X, KiCad's
    vertical header along Y)."""
    from kicadgen.generators.pin_header import PinHeaderParams, build_pin_header
    path = _official("Connector_PinHeader_2.54mm", "PinHeader_1x04_P2.54mm_Vertical")
    result = _structural(build_pin_header(PinHeaderParams(rows=1, cols=4, pitch=2.54)).render(), path,
                         [("1", "2", "3", "4")])
    _report(capsys, "PinHeader 1x04 (build_pin_header defaults)", result)
    assert not result.mirrored and result.rotation_deg in (90, 270)
    assert not any("centre" in pad.differences for pad in result.pads)


# ── seeded property tests over the installed official footprints (M1) ──

#: Official libraries sampled: odd and even pad counts, symmetric and chiral
#: layouts, few and many pads (the classes the 2026-11-19 review probed).
PROPERTY_LIBRARIES = ("Package_SO", "Package_QFP", "Package_DFN_QFN", "Package_TO_SOT_SMD",
                      "Connector_PinHeader_2.54mm", "Package_DIP", "Capacitor_SMD", "Package_BGA")
#: Footprints per library and perturbation: a sampling budget for the suite's
#: time, the seed keeps the sample fixed.
PROPERTY_SAMPLE = 15


def _property_sample():
    """(library, FootprintRecord) of the seeded sample, or skip without KiCad's footprint library."""
    import random
    root = library_footprints.footprints_root()
    if root is None:
        pytest.skip("KiCad footprint library not installed")
    rng = random.Random(20261119)
    sample = []
    for library in PROPERTY_LIBRARIES:
        files = sorted((Path(root) / f"{library}.pretty").glob("*.kicad_mod"))
        rng.shuffle(files)
        picked = 0
        for path in files:
            record = lc.read_footprint_file(path)
            groups = lc._groups(record.pads)
            if len(lc._anchors(groups, groups)) < 2:
                continue
            sample.append((library, record))
            picked += 1
            if picked == PROPERTY_SAMPLE:
                break
    if not sample:
        pytest.skip("no official footprint with two numbered pads")
    return sample


def _copy(record, move):
    """The record with every pad position replaced by `move(x, y)`."""
    import dataclasses
    pads = []
    for pad in record.pads:
        x, y = move(pad.x, pad.y)
        pads.append(dataclasses.replace(pad, x=x, y=y))
    return dataclasses.replace(record, pads=tuple(pads))


def _needing(alignment):
    """A move that makes a copy NEED `alignment` (mirrored, quarters) to match the original."""
    mirrored, quarters = alignment

    def move(x, y):
        """Inverse turn, then the mirror (the inverse of `library_compare._place`)."""
        x, y = lc._turn(x, y, -quarters)
        return (-x if mirrored else x), y
    return move


def _anchor_list(generated, reference):
    """The shared anchors of two records, as the comparison builds them."""
    return lc._anchors(lc._groups(generated.pads), lc._groups(reference.pads))


@pytest.mark.parametrize("perturbation", ["scale_1pc", "scale_minus_1pc", "noise_0.02"])
def test_property_perturbed_official_footprints_are_never_turned_or_mirrored(perturbation):
    """@brief Negative (M1), seeded over the installed official footprints: a copy scaled by ±1 %
    or with ±0.02 mm of noise on every pad keeps no turn and no mirror -- whatever the pad count,
    the symmetry or the size of the layout. (Before the fix: 54/120 TO_SOT_SMD, 30/120 DFN_QFN,
    20/119 PinHeader false turns at 1 %; 105/120 DFN_QFN with noise.)"""
    import random
    rng = random.Random(perturbation)
    moves = {"scale_1pc": lambda x, y: (x * 1.01, y * 1.01),
             "scale_minus_1pc": lambda x, y: (x * 0.99, y * 0.99),
             "noise_0.02": lambda x, y: (x + rng.uniform(-0.02, 0.02), y + rng.uniform(-0.02, 0.02))}
    wrong = []
    for library, record in _property_sample():
        result = lc.compare_footprints(_copy(record, moves[perturbation]), record)
        if result.rotation_deg or result.mirrored:
            wrong.append((library, record.name, result.rotation_deg, result.mirrored))
    assert not wrong


@pytest.mark.parametrize("alignment", [(False, 1), (False, 2), (False, 3), (True, 0), (True, 1)])
@pytest.mark.parametrize("noise", [0.0, 0.02])
def test_property_true_turns_and_mirrors_of_official_footprints_are_found(alignment, noise):
    """@brief Positive (M1), seeded over the installed official footprints: a copy that truly needs
    a turn and/or a mirror (exact, or with ±0.02 mm noise) is reported with an alignment that
    places every shared pad where the true one does (within twice the noise residual, exactly
    without noise); when the layout tells that alignment apart from no turn beyond the noise,
    the report is never «no turn» (a symmetric layout -- a two-pad chip
    mirrored is a half turn, a 1xN column mirrored is unchanged -- gets the plainer equivalent)."""
    import random
    rng = random.Random(f"{alignment}{noise}")
    place = _needing(alignment)

    def move(x, y):
        """Noise first (on the original), then the placement that needs the alignment."""
        return place(x + rng.uniform(-noise, noise), y + rng.uniform(-noise, noise))
    wrong = []
    for library, record in _property_sample():
        copy = _copy(record, move)
        result = lc.compare_footprints(copy, record)
        detected = (result.mirrored, result.rotation_deg // 90)
        anchors = _anchor_list(copy, record)
        truth_rms = lc._fit_rms(anchors, alignment)
        # The detected alignment is never one the truth decidedly beats
        # (RMS below half their separation), so it places the pads where
        # the truth does within twice the truth's own residual: exactly the
        # same places without noise. A wrong turn would be off by the size
        # of the layout.
        if lc._separation(anchors, detected, alignment) > 2 * truth_rms + 1e-6:
            wrong.append((library, record.name, detected))
        # The truth inside half its separation from «no turn» must be found.
        elif (truth_rms < lc._separation(anchors, (False, 0), alignment) / 2 - 1e-6
              and detected == (False, 0)):
            wrong.append((library, record.name, "missed"))
    assert not wrong
