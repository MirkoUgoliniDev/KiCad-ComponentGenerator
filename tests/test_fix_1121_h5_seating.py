"""@brief Re-review 2026-11-21, findings R5-M1 and R5-M2: where a manufacturer's model seats, and when it is baked.

R5-M1: OpenCASCADE leaves a solid out of a section cut exactly at one of its
own faces. A ladder level landing on a TO-92's body bottom (a real KiCad 10
model, its FreeCAD evidence saved in ``tests/data``) shows only the leads,
so the body's downward face lies AT the last protruding level; the old rule
(``below < z``) discarded it and seated the model 0.51 mm too low. The fake
cut of `tests/test_vendor_align.py` now behaves like OpenCASCADE.

R5-M2: a seating plane known only to the ladder's resolution (no planar
face) could still be ALIGNED and baked. The child now bisects a step between
two levels down to `SEATING_RESOLUTION_MM` (its own `_step_levels`, run here
from its source), and a pose still not exact is `STATUS_SEATING_UNCONFIRMED`,
with no transform.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kicadgen.cad3d import vendor_align as va
from kicadgen.cad3d.vendor_step import ALLOWED_SCALES
from kicadgen.core.package_geometry import PackageGeometry, PinSpec
from tests.test_vendor_align import Box, Cyl, _cut, child_step_levels, read

DATA = Path(__file__).resolve().parent / "data" / "vendor_to92_inline_evidence.json"

#: The pads of KiCad 10's TO-92_Inline footprint (drill 0.75 mm, 1.27 mm pitch).
TO92_FOOTPRINT = """(footprint "TO-92_Inline" (layer "F.Cu")
  (pad "1" thru_hole rect (at 0 0) (size 1.05 1.5) (drill 0.75) (layers "*.Cu" "*.Mask"))
  (pad "2" thru_hole oval (at 1.27 0) (size 1.05 1.5) (drill 0.75) (layers "*.Cu" "*.Mask"))
  (pad "3" thru_hole oval (at 2.54 0) (size 1.05 1.5) (drill 0.75) (layers "*.Cu" "*.Mask"))
)"""

#: Ladder, levels over the extent and bisection width that production sends.
PRODUCTION = {"ladder": va.section_ladder(ALLOWED_SCALES), "extent_steps": va.LADDER_EXTENT_STEPS}
RESOLUTION = va.seating_resolution(ALLOWED_SCALES)


def to92_evidence(planes=None) -> dict:
    """@brief The saved evidence of KiCad 10's TO-92_Inline, optionally with other planes.

    Measured by FreeCAD 1.1 through `inspect_vendor_step` (re-review
    2026-11-21, before the bisection existed) and cut down to stay small:
    the z sections from the bottom end only (the up axis the KiCad model is
    drawn with), the z faces and planes, numbers rounded to 1e-7 mm.
    """
    data = json.loads(DATA.read_text(encoding="utf-8"))
    if planes is not None:
        data["planes"] = planes
    return data


def to92_align(data):
    """@brief Align the TO-92 evidence on its own footprint's pads."""
    return va.align(va.VendorEvidence.from_json(data), va.targets_from_footprint_text(TO92_FOOTPRINT))


# ── R5-M1: a face exactly at the last protruding level ─────────────────────

def test_the_real_to92_seats_on_its_body_face_found_at_a_ladder_level():
    """@brief Positive, real evidence: the body's bottom face (z = 2.5) lies on a level that shows only the leads."""
    data = to92_evidence()
    level = next(s for s in data["sections"] if abs(s["coordinate_mm"] - 2.5) < 1e-9)
    assert len(level["loops"]) == 3  # OpenCASCADE: the leads only, the body left out at its own face
    result = to92_align(data)
    assert result.status == va.STATUS_AMBIGUOUS  # the in-line TO-92 is symmetric: the user chooses
    for candidate in result.candidates:
        assert candidate.seating_exact and candidate.seating_mm == pytest.approx(2.5, abs=1e-9)
        assert candidate.translation[2] == pytest.approx(-2.5, abs=1e-9)
        assert candidate.seating_bracket_mm == 0.0


def test_a_downward_face_below_the_last_protruding_level_is_not_the_seating_plane():
    """@brief Negative: the same face moved to z = 2.45, among the leads, is not taken; the seat is not exact."""
    planes = [dict(p, coordinate_mm=2.45) if p["normal_sign"] < 0 and abs(p["coordinate_mm"] - 2.5) < 1e-9 else p
              for p in to92_evidence()["planes"]]
    result = to92_align(to92_evidence(planes))
    assert result.candidates
    for candidate in result.candidates:
        assert not candidate.seating_exact
        assert candidate.seating_mm == pytest.approx(3.0125, abs=1e-6)
        assert candidate.seating_bracket_mm > va.SEATING_RESOLUTION_MM


def test_the_fake_cut_leaves_out_a_solid_at_its_own_face_but_not_an_inner_joint():
    """@brief The fake behaves like OpenCASCADE: a body at its bottom face is out; a foot under its leg stays in."""
    body = Box(0, (-1.0, -1.0, 0.0), (1.0, 1.0, 2.0))
    assert _cut(body, 2, 0.0, [body]) is None and _cut(body, 2, 2.0, [body]) is None
    assert _cut(body, 2, 1.0, [body]) is not None
    foot, leg = Box(1, (-0.2, -0.2, 0.0), (0.2, 0.2, 0.1)), Box(1, (-0.1, -0.1, 0.1), (0.1, 0.1, 1.0))
    assert _cut(foot, 2, 0.1, [foot, leg]) is not None and _cut(leg, 2, 0.1, [foot, leg]) is not None
    # A lead of ANOTHER solid ending at the plane does not keep the body in.
    lead = Cyl(2, 2, (0.0, 0.0, 0.0), 0.3, -3.0, 0.0)
    assert _cut(body, 2, 0.0, [body, lead]) is None and _cut(lead, 2, 0.0, [body, lead]) is None


def tht_geometry():
    """@brief Three plated 1.0 mm holes in an isosceles triangle: one proper placement only."""
    pins = [PinSpec("1", -2.5, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0),
            PinSpec("2", 2.5, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0),
            PinSpec("3", 0.0, -2.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0)]
    return PackageGeometry(name="THT_TEST", family="custom", body_length_mm=8.0, body_width_mm=6.0,
                           body_height_mm=5.0, pins=pins)


LEADS = ((-2.5, 0.0), (2.5, 0.0), (0.0, 2.0))


def separate_leads_model(lead_mm, flat_bottom=True):
    """@brief A 5 mm body (z 0..5) and three separate 0.6 mm lead solids `lead_mm` long below it (MODEL frame)."""
    prims = [Box(0, (-4.0, -3.0, 0.0), (4.0, 3.0, 5.0), planar=flat_bottom)]
    for solid, (x, y) in enumerate(LEADS, start=1):
        prims.append(Cyl(solid, 2, (x, y, 0.0), 0.3, -lead_mm, 0.0))
    return prims


def test_a_dense_level_on_the_body_face_with_separate_lead_solids_still_aligns():
    """@brief 3 mm leads: the level at depth 3.0 is empty (body and leads both at their faces); seated at 0, exact."""
    result = va.align(read(separate_leads_model(3.0)), va.targets_from_package(tht_geometry()))
    assert result.status == va.STATUS_ALIGNED, result
    candidate = result.candidates[0]
    assert candidate.seating_exact and candidate.translation[2] == pytest.approx(0.0, abs=1e-9)
    assert result.transform is not None


# ── R5-M2: bisection in the child, nothing baked when still not exact ─────

def test_a_body_without_a_planar_bottom_is_seated_by_the_bisection():
    """@brief Positive: no plane marks the body (z = 0 is no ladder level); the count change is bisected to 0.01 mm."""
    targets = va.targets_from_package(tht_geometry())
    model = separate_leads_model(3.37, flat_bottom=False)
    result = va.align(read(model, seating_resolution=RESOLUTION, **PRODUCTION), targets)
    assert result.status == va.STATUS_ALIGNED, result
    candidate = result.candidates[0]
    assert candidate.seating_exact and 0 < candidate.seating_bracket_mm <= va.SEATING_RESOLUTION_MM
    assert candidate.translation[2] == pytest.approx(0.0, abs=va.SEATING_RESOLUTION_MM)
    assert result.transform == candidate.matrix


def test_the_same_body_without_the_bisection_is_not_baked():
    """@brief Negative: the same evidence without the bisected levels: one placement, its seat unconfirmed, no matrix."""
    targets = va.targets_from_package(tht_geometry())
    model = separate_leads_model(3.37, flat_bottom=False)
    result = va.align(read(model, seating_resolution=0.0, **PRODUCTION), targets)
    assert result.status == va.STATUS_SEATING_UNCONFIRMED, result
    assert result.transform is None and va.NOTE_SEATING_NOT_EXACT in result.notes
    candidate = result.candidates[0]
    assert candidate.valid and not candidate.seating_exact
    assert candidate.seating_bracket_mm > va.SEATING_RESOLUTION_MM


def shoulder_model(shoulder_long, shoulder_bottom=-1.0, lead_mm=8.37):
    """@brief A body on the board, three leads of ONE solid each: 0.5 mm square below, a wider shoulder up to the body.

    The shoulder's bottom has no planar face in the evidence (`planar=False`),
    as a KiCad TO-220's shoulders have none: only the sections tell it.
    """
    prims = [Box(0, (-4.0, -3.0, 0.0), (4.0, 3.0, 5.0))]
    for solid, (x, y) in enumerate(LEADS, start=1):
        prims.append(Box(solid, (x - 0.25, y - 0.25, -lead_mm), (x + 0.25, y + 0.25, shoulder_bottom)))
        prims.append(Box(solid, (x - shoulder_long / 2, y - 0.25, shoulder_bottom), (x + shoulder_long / 2, y + 0.25,
                                                                                      0.0), planar=False))
    return prims


def test_a_shoulder_wider_than_the_hole_is_found_by_its_constant_neighbours():
    """@brief Positive: same region count, prismatic on both sides: the step is bisected, seated on the shoulders."""
    targets = va.targets_from_package(tht_geometry())
    result = va.align(read(shoulder_model(1.4), seating_resolution=RESOLUTION, **PRODUCTION), targets)
    assert result.status == va.STATUS_ALIGNED, result
    candidate = result.candidates[0]
    assert candidate.seating_exact
    # The shoulders' bottom (z = -1) goes to the board top.
    assert candidate.translation[2] == pytest.approx(1.0, abs=va.SEATING_RESOLUTION_MM)


def test_a_gradual_widening_is_not_bisected_and_not_baked():
    """@brief Negative (declared limit): a lead widening gradually keeps its count; no step to find, seat unconfirmed."""
    targets = va.targets_from_package(tht_geometry())
    prims = [Box(0, (-4.0, -3.0, 0.0), (4.0, 3.0, 5.0))]
    for solid, (x, y) in enumerate(LEADS, start=1):
        prims.append(Box(solid, (x - 0.25, y - 0.25, -8.37), (x + 0.25, y + 0.25, 0.0)))
        # A horizontal cylinder fused with the lead: its section widens with z.
        prims.append(Cyl(solid, 0, (x, y, 0.0), 1.2, x - 0.25, x + 0.25))
    result = va.align(read(prims, seating_resolution=RESOLUTION, **PRODUCTION), targets)
    assert result.status == va.STATUS_SEATING_UNCONFIRMED, result
    assert result.transform is None
    assert not result.candidates[0].seating_exact
    assert result.candidates[0].seating_bracket_mm > va.SEATING_RESOLUTION_MM


def test_an_aligned_result_whose_seat_is_not_exact_gives_no_matrix():
    """@brief The baked matrix is guarded on its own: ALIGNED with an inexact candidate still returns None."""
    targets = va.targets_from_package(tht_geometry())
    candidate = va.align(read(separate_leads_model(3.37, flat_bottom=False), seating_resolution=0.0, **PRODUCTION),
                         targets).candidates[0]
    forged = va.AlignmentResult(va.STATUS_ALIGNED, candidates=(candidate,))
    assert forged.transform is None


# ── The child's bisection itself ───────────────────────────────────────────

def _square(size, solid=0, at=(0.0, 0.0)):
    """@brief A section loop record of a square region of side `size` (axis z), centred at `at`."""
    x, y = at
    return {"solid": solid, "centroid": [x, y, 0.0], "area_mm2": size * size,
            "bbox_min": [x - size / 2, y - size / 2, 0.0], "bbox_max": [x + size / 2, y + size / 2, 0.0],
            "max_radius_mm": size / 2 ** 0.5}


def test_the_child_bisects_a_new_region_down_to_the_resolution():
    """@brief Positive: a 3-lead level then a body level: the cuts converge on where the body appears (here 1.234)."""
    step_levels, tolerance = child_step_levels()
    leads = [_square(0.5, i, (i * 2.0, 0.0)) for i in range(3)]
    cut_calls = []

    def cut(depth):
        """The section at a depth: the body exists from 1.234 up."""
        cut_calls.append(depth)
        return leads + [_square(6.0, 9)] if depth >= 1.234 else list(leads)

    levels = [(0.5, list(leads)), (1.0, list(leads)), (2.0, leads + [_square(6.0, 9)])]
    extra = step_levels(levels, 2, cut, 0.001, tolerance)
    assert extra and [d for d, _l in extra] == cut_calls
    depths = sorted(d for d, _l in extra)
    below = max(d for d, loops in [*levels, *extra] if len(loops) == 3)
    above = min(d for d, loops in [*levels, *extra] if len(loops) == 4)
    assert below < 1.234 <= above and above - below <= 0.001
    assert all(1.0 < d < 2.0 for d in depths)


@pytest.mark.parametrize("case", ["smaller_above", "gradual", "no_resolution"])
def test_the_child_does_not_bisect_what_is_no_seating_step(case):
    """@brief Negative: regions that shrink (a peg ending), a gradual widening, or no width asked: no cut at all."""
    step_levels, tolerance = child_step_levels()
    calls = []

    def cut(depth):
        """Record the cut; any answer."""
        calls.append(depth)
        return [_square(1.0)]

    if case == "smaller_above":
        levels = [(1.0, [_square(2.0), _square(0.5, 1)]), (2.0, [_square(0.5, 1)])]
        resolution = 0.001
    elif case == "gradual":
        levels = [(0.0, [_square(0.5)]), (1.0, [_square(0.6)]), (2.0, [_square(0.7)]), (3.0, [_square(0.8)])]
        resolution = 0.001
    else:
        levels = [(1.0, [_square(0.5)]), (2.0, [_square(0.5), _square(6.0, 1)])]
        resolution = 0.0
    assert step_levels(levels, 2, cut, resolution, tolerance) == [] and calls == []


def test_the_parent_sends_a_width_that_holds_at_every_scale():
    """@brief 0.01 MODEL mm at 25.4 is 0.01/25.4 VENDOR mm; a smaller scale needs nothing finer."""
    assert va.seating_resolution(ALLOWED_SCALES) == pytest.approx(va.SEATING_RESOLUTION_MM / 25.4)
    assert va.seating_resolution((1.0, 1 / 25.4)) == pytest.approx(va.SEATING_RESOLUTION_MM)
    with pytest.raises(ValueError):
        va.seating_resolution((0.0,))
