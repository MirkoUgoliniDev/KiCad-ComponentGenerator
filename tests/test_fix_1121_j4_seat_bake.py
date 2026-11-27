"""@brief Review 2026-11-21 (round 4), findings D5-M1 and D5-L1: what may be baked, and when the child bisects.

D5-M1: only `AlignmentResult.transform` refused an inexact seat, and only for
an ALIGNED result; every candidate still carried a matrix, and
`build_vendor_step` baked «a candidate's matrix». An AMBIGUOUS result's
inexact candidate (a real TO-92 whose body face is not a planar face at a
level) picked by the user was baked at the ladder's height. Now a candidate
whose seat is neither exact nor confirmed has no matrix and is not
`bakeable`; `confirm_seating` is the one way to give it a matrix (a height
the user confirmed, inside the interval the evidence leaves), and
`build_vendor_step` re-checks what it is given.

D5-L1: the bisection always ran at 0.01 / 25.4 VENDOR mm, whatever the
footprint. Now an inspection sends 0 (no bisection) when the footprint has
no hole, and the scale-1 width unless a scale search is asked.
"""
from __future__ import annotations

import math
import sys

import pytest

from kicadgen.cad3d import vendor_align as va
from kicadgen.cad3d import vendor_step
from kicadgen.cad3d.vendor_step import ALLOWED_SCALES, VendorStepError
from tests.test_fix_1121_h5_seating import (PRODUCTION, separate_leads_model, tht_geometry, to92_align,
                                            to92_evidence)
from tests.test_vendor_align import RZ90, moved, read, sot23_geometry, sot23_model
from tests.test_vendor_step import NAME, FakeChild, _build, seed_generated, sot23_evidence, write_vendor


def _moved_face_to92():
    """@brief The real TO-92 evidence with its body face moved to z = 2.45, among the leads: AMBIGUOUS, inexact."""
    planes = [dict(p, coordinate_mm=2.45) if p["normal_sign"] < 0 and abs(p["coordinate_mm"] - 2.5) < 1e-9 else p
              for p in to92_evidence()["planes"]]
    result = to92_align(to92_evidence(planes))
    assert result.status == va.STATUS_AMBIGUOUS and len(result.candidates) > 1, result
    return result


def _assert_previous_kept(tmp_path, child, previous):
    """@brief The child never ran and every file of the previous model is byte for byte unchanged."""
    assert child.calls() == []
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())


# ── D5-M1: the candidate's own flag ────────────────────────────────────────

def test_an_inexact_candidate_of_an_ambiguous_result_has_no_matrix():
    """@brief Negative, real TO-92 with the face moved: every candidate valid, none bakeable, no matrix."""
    result = _moved_face_to92()
    for candidate in result.candidates:
        assert candidate.valid and not candidate.seating_exact
        assert candidate.matrix is None and not candidate.bakeable
    assert result.transform is None


def test_an_exact_candidate_of_an_ambiguous_result_is_bakeable():
    """@brief Positive, the real TO-92 as measured: every candidate seated on its face, bakeable with its matrix."""
    result = to92_align(to92_evidence())
    assert result.status == va.STATUS_AMBIGUOUS
    for candidate in result.candidates:
        assert candidate.seating_exact and candidate.bakeable
        assert candidate.matrix == va.transform_matrix(candidate.translation, candidate.euler_deg,
                                                       candidate.scale_xyz)
    # Ambiguous: still no transform of its own, the user picks.
    assert result.transform is None


def test_a_forged_matrix_does_not_make_an_inexact_candidate_bakeable():
    """@brief The flag reads the seat, not only the matrix: a matrix put on an inexact candidate is still refused."""
    from dataclasses import replace
    candidate = _moved_face_to92().candidates[0]
    forged = replace(candidate, matrix=va.transform_matrix(candidate.translation, candidate.euler_deg,
                                                           candidate.scale_xyz))
    assert not forged.bakeable
    with pytest.raises(VendorStepError):
        vendor_step.bake_matrix_of(forged)


# ── D5-M1: the user's confirmation ─────────────────────────────────────────

def test_a_height_confirmed_inside_the_interval_gives_a_bakeable_candidate():
    """@brief Positive: the user's seat inside the interval: matrix at that height, rotation and xy kept."""
    candidate = _moved_face_to92().candidates[0]
    low, high = va.seating_interval(candidate)
    assert high - low > va.SEATING_RESOLUTION_MM
    chosen = (low + high) / 2
    confirmed = va.confirm_seating(candidate, chosen)
    assert confirmed.bakeable and confirmed.seating_confirmed and not confirmed.seating_exact
    assert confirmed.translation[:2] == candidate.translation[:2]
    assert confirmed.translation[2] == pytest.approx(-chosen)
    assert confirmed.matrix == va.transform_matrix(confirmed.translation, candidate.euler_deg, candidate.scale_xyz)
    # Both ends of the interval are allowed.
    assert va.confirm_seating(candidate, low).bakeable and va.confirm_seating(candidate, high).bakeable


@pytest.mark.parametrize("value", ["above", "below", math.nan, math.inf, True, "2.7"])
def test_a_height_outside_the_interval_or_not_a_number_is_refused(value):
    """@brief Negative: a seat the evidence contradicts, or no number at all, gives no matrix."""
    candidate = _moved_face_to92().candidates[0]
    low, high = va.seating_interval(candidate)
    value = {"above": high + 0.05, "below": low - 0.05}.get(value, value) if isinstance(value, str) else value
    with pytest.raises(va.SeatingConfirmationError):
        va.confirm_seating(candidate, value)


def test_an_exact_seat_can_only_be_confirmed_where_it_is():
    """@brief The interval of an exact seat is one point: confirming it there changes nothing, elsewhere is refused."""
    candidate = to92_align(to92_evidence()).candidates[0]
    assert va.seating_interval(candidate) == (pytest.approx(2.5), pytest.approx(2.5))
    assert va.confirm_seating(candidate, candidate.seating_mm).matrix == candidate.matrix
    with pytest.raises(va.SeatingConfirmationError):
        va.confirm_seating(candidate, candidate.seating_mm + 0.1)


def test_a_seating_unconfirmed_result_is_confirmed_the_same_way():
    """@brief The single placement of STATUS_SEATING_UNCONFIRMED: no matrix, confirmed by the same call."""
    result = va.align(read(separate_leads_model(3.37, flat_bottom=False), seating_resolution=0.0, **PRODUCTION),
                      va.targets_from_package(tht_geometry()))
    assert result.status == va.STATUS_SEATING_UNCONFIRMED
    candidate = result.candidates[0]
    assert candidate.matrix is None and not candidate.bakeable
    low, high = va.seating_interval(candidate)
    # The body bottom (z = 0 of the model) lies inside the interval.
    assert low - 1e-9 <= 0.0 <= high + 1e-9
    assert va.confirm_seating(candidate, 0.0).bakeable


# ── D5-M1: the build re-checks ─────────────────────────────────────────────

def test_the_build_refuses_an_inexact_candidate_before_freecad_starts(monkeypatch, tmp_path):
    """@brief Negative: the picked inexact candidate is refused with its reason; FreeCAD never runs."""
    child = FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    candidate = _moved_face_to92().candidates[0]
    with pytest.raises(VendorStepError) as caught:
        _build(tmp_path, matrix=candidate)
    assert f"{candidate.seating_bracket_mm:.3f}" in str(caught.value)
    _assert_previous_kept(tmp_path, child, previous)


def test_the_build_bakes_a_confirmed_or_exact_candidate(monkeypatch, tmp_path):
    """@brief Positive: the confirmed candidate's matrix is what the child receives, as an exact one's."""
    child = FakeChild(monkeypatch, tmp_path)
    seed_generated(tmp_path / "project")
    candidate = _moved_face_to92().candidates[0]
    low, high = va.seating_interval(candidate)
    confirmed = va.confirm_seating(candidate, low)
    _out, _copied, build = _build(tmp_path, matrix=confirmed)
    assert child.calls()[-1]["matrix"] == [list(row) for row in confirmed.matrix]
    assert build.matrix == confirmed.matrix
    exact = to92_align(to92_evidence()).candidates[0]
    _out, _copied, build = _build(tmp_path, matrix=exact)
    assert child.calls()[-1]["matrix"] == [list(row) for row in exact.matrix]


def test_the_build_takes_an_aligned_result_and_refuses_an_unconfirmed_one(monkeypatch, tmp_path):
    """@brief An ALIGNED result bakes its transform; a SEATING_UNCONFIRMED one is refused with its candidate's reason."""
    child = FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    unconfirmed = va.align(read(separate_leads_model(3.37, flat_bottom=False), seating_resolution=0.0,
                                **PRODUCTION), va.targets_from_package(tht_geometry()))
    with pytest.raises(VendorStepError):
        _build(tmp_path, matrix=unconfirmed)
    _assert_previous_kept(tmp_path, child, previous)
    aligned = va.align(va.VendorEvidence.from_json(sot23_evidence()), va.targets_from_package(sot23_geometry()))
    assert aligned.status == va.STATUS_ALIGNED
    _out, _copied, build = _build(tmp_path, matrix=aligned)
    assert build.matrix == aligned.transform


def test_the_build_refuses_an_invalid_a_mirrored_and_a_missing_choice(monkeypatch, tmp_path):
    """@brief A NO_FIT pose, a mirror-image pose, an ambiguous result and None are each refused before FreeCAD."""
    child = FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    wrong = va.targets_from_package(tht_geometry())
    no_fit = va.align(va.VendorEvidence.from_json(sot23_evidence()), wrong)
    assert no_fit.status == va.STATUS_NO_FIT and no_fit.best is not None and not no_fit.best.valid
    exact = to92_align(to92_evidence()).candidates[0]
    from dataclasses import replace
    mirrored = replace(exact, mirrored=True)
    for choice in (no_fit.best, mirrored, to92_align(to92_evidence()), no_fit):
        with pytest.raises(VendorStepError):
            _build(tmp_path, matrix=choice)
    with pytest.raises(VendorStepError):
        vendor_step.build_vendor_step(write_vendor(tmp_path / "v"), None, tmp_path / "project", NAME,
                                      freecadcmd_path=sys.executable)
    _assert_previous_kept(tmp_path, child, previous)


def test_a_typed_transform_is_still_baked():
    """@brief The user's own transform (`manual_matrix`) is not a candidate: it passes as typed."""
    typed = vendor_step.manual_matrix((0.5, 0.0, -1.0), (0.0, 0.0, 30.0), 1.0)
    assert vendor_step.bake_matrix_of(typed) == typed


# ── D5-L1: the bisection width follows the footprint ───────────────────────

SMD_WITH_PEG = """(footprint "SMD_PEG" (layer "F.Cu")
  (pad "1" smd rect (at -0.95 1) (size 0.6 0.7) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "2" smd rect (at 0.95 1) (size 0.6 0.7) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "" np_thru_hole circle (at 0 0) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask"))
)"""


def test_a_footprint_without_holes_needs_no_bisection():
    """@brief SMD only: 0; plated holes, or an unplated peg hole beside SMD pads: the scale-1 width."""
    smd = va.targets_from_package(sot23_geometry())
    tht = va.targets_from_package(tht_geometry())
    peg = va.targets_from_footprint_text(SMD_WITH_PEG)
    assert not va.targets_have_holes(smd) and va.seating_resolution_for(smd) == 0.0
    assert va.targets_have_holes(tht) and va.targets_have_holes(peg)
    assert va.seating_resolution_for(tht) == pytest.approx(va.SEATING_RESOLUTION_MM)
    assert va.seating_resolution_for(peg) == pytest.approx(va.SEATING_RESOLUTION_MM)
    assert va.seating_resolution_for(tht, scale_search=True) == pytest.approx(va.seating_resolution(ALLOWED_SCALES))
    # Unknown footprint: holes cannot be ruled out.
    assert va.seating_resolution_for(None) == pytest.approx(va.SEATING_RESOLUTION_MM)
    # A scale search never turns the bisection on for a footprint without holes.
    assert va.seating_resolution_for(smd, scale_search=True) == 0.0


@pytest.mark.parametrize("geometry, scale_search, expected", [
    (sot23_geometry, False, 0.0),
    (tht_geometry, False, va.SEATING_RESOLUTION_MM),
    (tht_geometry, True, va.SEATING_RESOLUTION_MM / 25.4),
])
def test_the_inspection_sends_the_width_its_footprint_needs(monkeypatch, tmp_path, geometry, scale_search, expected):
    """@brief The parameter the child receives depends on the footprint and the scale search; explicit wins."""
    child = FakeChild(monkeypatch, tmp_path, evidence=sot23_evidence())
    source = write_vendor(tmp_path / "v")
    vendor_step.inspect_vendor_step(source, tmp_path / "log", freecadcmd_path=sys.executable,
                                    targets=va.targets_from_package(geometry()), scale_search=scale_search)
    assert child.calls()[-1]["seating_resolution_mm"] == pytest.approx(expected)
    vendor_step.inspect_vendor_step(source, tmp_path / "log", freecadcmd_path=sys.executable,
                                    targets=va.targets_from_package(geometry()), seating_resolution_mm=0.5)
    assert child.calls()[-1]["seating_resolution_mm"] == 0.5


def test_without_holes_the_bisected_levels_change_no_decision():
    """@brief SMD (seat = the model's bottom): the same status and matrix with or without the bisected levels."""
    model = moved(sot23_model(), RZ90, (5.0, -3.0, 2.0))
    targets = va.targets_from_package(sot23_geometry())
    plain = va.align(read(model, seating_resolution=0.0, **PRODUCTION), targets)
    bisected = va.align(read(model, seating_resolution=va.seating_resolution(ALLOWED_SCALES), **PRODUCTION), targets)
    assert plain.status == bisected.status == va.STATUS_ALIGNED
    assert plain.transform == bisected.transform


def test_with_holes_the_bisection_is_still_needed():
    """@brief Negative of the above: the THT body without a planar bottom is exact only with the bisected levels."""
    targets = va.targets_from_package(tht_geometry())
    model = separate_leads_model(3.37, flat_bottom=False)
    width = va.seating_resolution_for(targets)
    assert width > 0
    assert va.align(read(model, seating_resolution=width, **PRODUCTION), targets).status == va.STATUS_ALIGNED
    assert va.align(read(model, seating_resolution=0.0, **PRODUCTION), targets).status == \
        va.STATUS_SEATING_UNCONFIRMED
