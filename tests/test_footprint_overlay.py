"""@brief The footprint overlay drawn under a STEP model: shapes, rotation, Y flip, anchor offset."""
from __future__ import annotations

import math

import pytest

from kicadgen.core import footprint_overlay as fo
from kicadgen.core.package_geometry import PackageGeometry, PinSpec
from kicadgen.generators.package import build_package
from kicadgen.services.kicad_library import model_offset_for_anchor


def area(polygon):
    """@brief Signed area of a polygon (positive when counter-clockwise, Y up), mm2."""
    return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1])) / 2


def inscribed(polygon_area, true_area, curved_length):
    """@brief The polygon draws no copper that is not there and misses at most the chord segments' area.

    Each chord of length c and sagitta s <= tolerance cuts off less than
    c * s; their total is below the curved length times the tolerance.
    """
    deficit = true_area - polygon_area
    return -1e-12 <= deficit <= curved_length * fo.CHORD_TOLERANCE_MM


def pad(shape, size, rotation=0.0, at=(0.0, 0.0), **kwargs):
    """@brief One overlay pad built from KiCad fields."""
    return fo.make_pad("1", "smd", shape, at, size, rotation, **kwargs)


def test_rect_and_roundrect_outlines_have_the_copper_area():
    """@brief A rect is w*h; a roundrect loses (4 - pi) r^2 at its corners, r = ratio * smaller side."""
    rect = pad("rect", (2.0, 1.0)).outlines[0]
    assert area(list(rect)) == pytest.approx(2.0)
    rounded = pad("roundrect", (2.0, 1.0), rratio=0.25).outlines[0]
    r = 0.25
    assert inscribed(area(list(rounded)), 2.0 - (4 - math.pi) * r * r, 2 * math.pi * r)
    # KiCad's default ratio is used when the file writes none.
    assert pad("roundrect", (2.0, 1.0)).outlines[0] == rounded


def test_circles_stay_within_the_chord_tolerance():
    """@brief Vertices lie on the circle and every chord's midpoint within CHORD_TOLERANCE_MM of it."""
    outline = list(pad("circle", (1.6, 1.6)).outlines[0])
    for (x0, y0), (x1, y1) in zip(outline, outline[1:] + outline[:1]):
        assert math.hypot(x0, y0) == pytest.approx(0.8, abs=1e-12)
        assert 0.8 - math.hypot((x0 + x1) / 2, (y0 + y1) / 2) <= fo.CHORD_TOLERANCE_MM + 1e-12
    assert inscribed(area(outline), math.pi * 0.64, 2 * math.pi * 0.8)
    # A tighter tolerance draws more sides, a looser one fewer.
    assert fo.circle_sides(0.8, 0.001) > fo.circle_sides(0.8, 0.005) > fo.circle_sides(0.8, 0.05)


def test_oval_trapezoid_and_chamfer_outlines():
    """@brief A stadium's area, KiCad's trapezoid corners from rect_delta, chamfers cutting c^2/2 per corner."""
    oval = list(pad("oval", (3.0, 1.0)).outlines[0])
    assert inscribed(area(oval), 2.0 + math.pi * 0.25, math.pi * 1.0)
    assert max(x for x, _y in oval) == pytest.approx(1.5)
    trapezoid = pad("trapezoid", (2.0, 1.0), rect_delta=(0.4, 0.0)).outlines[0]
    assert area(list(trapezoid)) == pytest.approx(2.0)
    # dx > 0: the left side (x < 0) is 1.4 tall, the right side 0.6 (KiCad's rule).
    left = sorted(y for x, y in trapezoid if x < 0)
    right = sorted(y for x, y in trapezoid if x > 0)
    assert left[1] - left[0] == pytest.approx(1.4) and right[1] - right[0] == pytest.approx(0.6)
    chamfered = pad("rect", (2.0, 1.0), chamfer_ratio=0.2, chamfered=("top_left", "bottom_right")).outlines[0]
    assert area(list(chamfered)) == pytest.approx(2.0 - 2 * 0.2 ** 2 / 2)
    with pytest.raises(fo.OverlayError):
        pad("trapezoid", (2.0, 1.0))


def test_y_is_flipped_and_the_angle_keeps_its_value():
    """@brief Footprint (1, 2) is model (1, -2); a pad at 30 degrees has its long side along (cos30, sin30), Y up."""
    turned = pad("rect", (2.0, 0.2), 30.0, at=(1.0, 2.0))
    assert turned.centre == pytest.approx((1.0, -2.0))
    assert turned.rotation_deg == pytest.approx(30.0)
    points = turned.outlines[0]
    far = max(points, key=lambda p: (p[0] - 1.0) * math.cos(math.radians(30)) + (p[1] + 2.0) * math.sin(math.radians(30)))
    along = (far[0] - 1.0) * math.cos(math.radians(30)) + (far[1] + 2.0) * math.sin(math.radians(30))
    assert along == pytest.approx(1.0)
    assert area(list(points)) == pytest.approx(0.4)


def test_slot_turns_with_its_pad_and_a_drill_offset_moves_the_copper():
    """@brief (drill oval w h) follows the pad angle; the copper centre is `at` plus the turned offset."""
    slot = fo.make_pad("1", "thru_hole", "oval", (0.0, 0.0), (3.0, 1.6), 90.0, layers=("*.Cu",), drill=(2.0, 0.8))
    assert slot.hole.is_slot and slot.hole.size == (2.0, 0.8)
    xs = [x for x, _ in slot.hole.outline]
    ys = [y for _, y in slot.hole.outline]
    assert max(ys) - min(ys) == pytest.approx(2.0) and max(xs) - min(xs) == pytest.approx(0.8)
    offset = fo.make_pad("1", "thru_hole", "circle", (0.0, 0.0), (2.0, 2.0), 90.0, layers=("*.Cu",), drill=0.8,
                         drill_offset=(0.5, 0.0))
    # Local +X turned 90 degrees CCW on screen is screen up (-Y in the footprint), model +Y.
    assert offset.copper_centre == pytest.approx((0.0, 0.5))
    assert offset.hole.centre == pytest.approx((0.0, 0.0))
    assert offset.side == "both"


def geometry():
    """@brief A small package: SMD pads, one turned, a mechanical hole."""
    return PackageGeometry(name="OVERLAY_TEST", family="custom", body_length_mm=3.0, body_width_mm=1.4,
                           body_height_mm=1.0, pins=[
                               PinSpec("1", -0.95, 1.0, 0.6, 1.0), PinSpec("2", 0.95, 1.0, 0.6, 1.0),
                               PinSpec("3", 0.0, -1.0, 0.6, 1.0, rotation_deg=30.0),
                               PinSpec("", 2.5, 0.0, 1.0, 1.0, pad_type="np_thru_hole", shape="circle", drill_mm=1.0)])


def test_overlay_from_package_reads_pads_courtyard_and_pin_one():
    """@brief Every pad in the model frame, a closed F.CrtYd stroke, the pin-1 marker on pad 1."""
    overlay = fo.overlay_from_package(geometry())
    assert [p.number for p in overlay.pads] == ["1", "2", "3", ""]
    assert overlay.pads[0].centre == pytest.approx((-0.95, -1.0))
    assert overlay.pads[2].rotation_deg == pytest.approx(30.0)
    assert overlay.pads[3].hole is not None and overlay.pads[3].hole.size == (1.0, 1.0)
    courtyard = [line for line in overlay.courtyard if line.layer == "F.CrtYd"]
    assert courtyard and all(line.closed and line.points[0] == line.points[-1] for line in courtyard)
    # The courtyard surrounds every pad.
    xs = [x for line in courtyard for x, _y in line.points]
    ys = [y for line in courtyard for _x, y in line.points]
    for p in overlay.pads:
        for x, y in p.outlines[0]:
            assert min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys)
    assert overlay.pin_one == fo.OverlayMarker("1", pytest.approx((-0.95, -1.0)))
    assert overlay.frame == "model" and overlay.version == fo.OVERLAY_VERSION


def test_a_moved_anchor_read_with_its_offset_gives_the_same_overlay():
    """@brief The file of a moved anchor, read with model_offset_for_anchor, draws exactly what the package draws."""
    reference = fo.overlay_from_package(geometry())
    for anchor in ((1.7, -0.6), (-2.5, 3.25)):
        footprint = build_package(geometry())
        footprint.shift_origin(*anchor)
        moved = fo.overlay_from_footprint_text(footprint.render(), model_offset_for_anchor(*anchor))
        for a, b in zip(moved.pads, reference.pads):
            assert a.centre == pytest.approx(b.centre, abs=1e-9)
            for pa, pb in zip(a.outlines[0], b.outlines[0]):
                assert pa == pytest.approx(pb, abs=1e-9)
        for la, lb in zip(moved.courtyard, reference.courtyard):
            for pa, pb in zip(la.points, lb.points):
                assert pa == pytest.approx(pb, abs=1e-9)
        # Read WITHOUT the offset, the same file is shifted by the anchor: the offset matters.
        unshifted = fo.overlay_from_footprint_text(footprint.render())
        assert unshifted.pads[0].centre == pytest.approx((-0.95 - anchor[0], -1.0 + anchor[1]))


def test_frame_conversions_are_inverse_and_follow_the_kicad_offset():
    """@brief footprint -> model subtracts the offset after the Y flip; model -> footprint undoes it."""
    offset = model_offset_for_anchor(1.0, 2.0)
    assert fo.footprint_point_to_model(0.0, 0.0, offset) == pytest.approx((1.0, -2.0))
    for point in ((0.3, -4.0), (12.5, 7.25)):
        model = fo.footprint_point_to_model(*point, offset)
        assert fo.model_point_to_footprint(*model, offset) == pytest.approx(point)
    with pytest.raises(fo.OverlayError):
        fo.footprint_point_to_model(0.0, 0.0, (math.inf, 0.0, 0.0))


def test_custom_pads_status_and_translation():
    """@brief A custom pad draws its anchor and its polygon; statuses attach by number; translated moves all."""
    text = """(footprint "X" (layer "F.Cu")
      (pad "7" smd custom (at 1 1) (size 0.5 0.5) (layers "F.Cu")
        (options (clearance outline) (anchor rect))
        (primitives (gr_poly (pts (xy 0 0) (xy 2 0) (xy 2 1)) (width 0)) (gr_line (start 0 0) (end 1 1))))
      (fp_line (start -1 -1) (end 1 -1) (layer "F.CrtYd") (stroke (width 0.05) (type solid)))
      (fp_arc (start -1 0) (mid 0 1) (end 1 0) (layer "F.CrtYd") (stroke (width 0.05) (type solid))))"""
    overlay = fo.overlay_from_footprint_text(text, pad_status={"7": "ok"})
    custom = overlay.pads[0]
    assert custom.shape == "custom" and len(custom.outlines) == 2
    assert area(list(custom.outlines[1])) == pytest.approx(1.0)
    assert custom.status == "ok"
    assert fo.NOTE_CUSTOM_PRIMITIVE_SKIPPED in overlay.notes
    arc = overlay.courtyard[1]
    # The arc through (0, 1) in the footprint passes through (0, -1) in the model frame.
    assert min(y for _x, y in arc.points) == pytest.approx(-1.0, abs=fo.CHORD_TOLERANCE_MM)
    assert overlay.pin_one is None  # pad "7" is no pin 1
    moved = overlay.translated(2.0, -1.0)
    assert moved.pads[0].centre == pytest.approx((3.0, -2.0))
    assert moved.courtyard[0].points[0] == pytest.approx((1.0, 0.0))
    assert overlay.with_status({}).pads[0].status is None


@pytest.mark.parametrize("text", ["(not a footprint)", "(footprint \"X\" (pad \"1\" smd rect (size 1 1)))", "((("])
def test_unreadable_text_raises_overlay_error(text):
    """@brief A text that is not a footprint, or a pad without `at`, is refused."""
    with pytest.raises(fo.OverlayError):
        fo.overlay_from_footprint_text(text)


#: One readable pad per kind of field, written as the reviewer's probes (review 2026-11-19, L5).
_FINITE_PADS = {
    "at x": '(pad "9" smd rect (at {v} 0) (size 1 1) (layers "F.Cu"))',
    "at angle": '(pad "9" smd rect (at 0 0 {v}) (size 1 1) (layers "F.Cu"))',
    "drill": '(pad "9" thru_hole circle (at 0 0) (size 2 2) (drill "{v}") (layers "*.Cu"))',
    "oval drill": '(pad "9" thru_hole oval (at 0 0) (size 3 2) (drill oval 1 "{v}") (layers "*.Cu"))',
    "drill offset": '(pad "9" thru_hole circle (at 0 0) (size 2 2) (drill 1 (offset "{v}" 0)) (layers "*.Cu"))',
    "rratio": '(pad "9" smd roundrect (at 0 0) (size 2 1) (roundrect_rratio "{v}") (layers "F.Cu"))',
    "rect_delta": '(pad "9" smd trapezoid (at 0 0) (size 2 1) (rect_delta "{v}" 0) (layers "F.Cu"))',
    "primitive": ('(pad "9" smd custom (at 0 0) (size 1 1) (layers "F.Cu") (options (anchor rect)) '
                  '(primitives (gr_poly (pts (xy 0 0) (xy 1 0) (xy "{v}" 1)))))'),
}


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
@pytest.mark.parametrize("field", sorted(_FINITE_PADS))
def test_a_non_finite_pad_number_is_refused_naming_the_pad(field, value):
    """@brief NaN or infinity in any number that shapes a pad raises OverlayError naming pad 9 -- no NaN outline, no ZeroDivisionError."""
    text = '(footprint "X" (layer "F.Cu") ' + _FINITE_PADS[field].format(v=value) + ")"
    with pytest.raises(fo.OverlayError) as caught:
        fo.overlay_from_footprint_text(text)
    assert "9" in str(caught.value)


@pytest.mark.parametrize("field", sorted(_FINITE_PADS))
def test_the_same_pads_with_finite_numbers_are_read(field):
    """@brief Positive twin: the very same pads with a finite value draw finite outlines (the refusal is the value's)."""
    text = '(footprint "X" (layer "F.Cu") ' + _FINITE_PADS[field].format(v="0.2") + ")"
    overlay = fo.overlay_from_footprint_text(text)
    points = [p for outline in overlay.pads[0].outlines for p in outline]
    if overlay.pads[0].hole is not None:
        points += list(overlay.pads[0].hole.outline)
    assert points and all(math.isfinite(v) for point in points for v in point)


@pytest.mark.parametrize("kwargs", [dict(at=(math.nan, 0.0)), dict(rotation_deg=math.inf), dict(size=(1.0, math.nan)),
                                    dict(drill=math.inf), dict(drill=(1.0, math.nan)), dict(drill_offset=(math.nan, 0)),
                                    dict(rratio=math.nan), dict(chamfer_ratio=math.inf),
                                    dict(rect_delta=(math.nan, 0.0)), dict(at=(3000.0, 0.0)), dict(drill=1e9),
                                    dict(extra_local_outlines=[[(0, 0), (1, 0), (math.inf, 1)]])],
                         ids=["at", "angle", "size", "drill", "slot", "offset", "rratio", "chamfer", "delta",
                              "beyond KiCad", "huge drill", "primitive"])
def test_make_pad_refuses_values_that_describe_no_pad(kwargs):
    """@brief The builder itself applies the rule (non-finite, or a length beyond KiCad's 32-bit nanometres)."""
    args = dict(at=(0.0, 0.0), size=(2.0, 1.0), rotation_deg=0.0)
    args.update(kwargs)
    shape = "trapezoid" if "rect_delta" in kwargs else "roundrect"
    with pytest.raises(fo.OverlayError) as caught:
        fo.make_pad("P7", "thru_hole", shape, args.pop("at"), args.pop("size"), args.pop("rotation_deg"), **args)
    assert "P7" in str(caught.value)


@pytest.mark.parametrize("radius, tolerance", [(math.inf, 0.005), (math.nan, 0.005), (1.0, math.nan), (1e20, 0.005)])
def test_circle_sides_refuses_what_no_polygon_draws(radius, tolerance):
    """@brief An infinite, NaN or float-unresolvable radius raises OverlayError, never ZeroDivisionError."""
    with pytest.raises(fo.OverlayError):
        fo.circle_sides(radius, tolerance)
    # Positive twin: KiCad's largest coordinate still gets a finite polygon.
    assert fo.circle_sides(2147.0, 0.005) > fo.circle_sides(1.0, 0.005)
