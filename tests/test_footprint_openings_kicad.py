"""@brief The mask and paste openings of the program, compared with the outlines kicad-cli plots.

Every test here plots footprints with kicad-cli 10 (`fp export svg` on
F.Mask and F.Paste, into the test's own temporary folder) and SKIPS where
KiCad is not installed (the GitHub runner): the offline contracts of the same
rules are in tests/test_footprint_local_overrides.py and
tests/test_footprint_checks_mask_paste.py, whose typed numbers these tests
back with KiCad's own plot.
"""
from __future__ import annotations

import pytest

from kicadgen.core.footprint import Footprint, LocalOverrides, Pad, mask_opening_size, paste_opening_size
from kicadgen.services import footprint_checks as fc
from local_overrides_fixtures import FOOTPRINT_MARGINS, SIZE_CASES, outline_mismatch, plot_layers

LAYERS = ["F.Cu", "F.Paste", "F.Mask"]

#: Tolerance, mm, of the on-arc test for a polygon KiCad INFLATES (the
#: positive mask of a trapezoid): its arc vertices lie up to KiCad's arc
#: error (0.005 mm) inside the arc (`outline_mismatch`).
INFLATED_ON_ARC = 0.006

#: (id, shape, size mm, rotation deg, rect_delta, roundrect ratio, pad
#: overrides, on-arc tolerance or None): every writable pad shape with a
#: positive and a negative margin, on the mask (equal margins on the two
#: axes) and on the paste (margins that differ by axis through the ratio).
SHAPE_CASES = [
    # rect: corners rounded by a POSITIVE X margin, sharp otherwise.
    ("rect_mask_pos", "rect", (2.0, 1.0), 0.0, None, None, {"solder_mask_margin_mm": 0.05}, None),
    ("rect_mask_neg", "rect", (2.0, 1.0), 0.0, None, None, {"solder_mask_margin_mm": -0.1}, None),
    ("rect_mask_rot30", "rect", (2.0, 1.0), 30.0, None, None, {"solder_mask_margin_mm": 0.1}, None),
    # Paste margins 0.1 / 0.2 on a 1 x 2 pad: arcs of the X margin, 0.1.
    ("rect_paste_both_pos", "rect", (1.0, 2.0), 0.0, None, None, {"solder_paste_margin_ratio": 0.1}, None),
    # 2 x 1 pad, margins +0.1 on X and -0.1 on Y: arcs of 0.1.
    ("rect_paste_x_pos", "rect", (2.0, 1.0), 0.0, None, None,
     {"solder_paste_margin_mm": -0.3, "solder_paste_margin_ratio": 0.2}, None),
    # 2 x 1 pad, margins -0.1 on X and +0.1 on Y: sharp.
    ("rect_paste_x_neg", "rect", (2.0, 1.0), 0.0, None, None,
     {"solder_paste_margin_mm": 0.3, "solder_paste_margin_ratio": -0.2}, None),
    # roundrect, equal margins: the copper offset, radius = copper's + margin.
    ("rr_mask_pos", "roundrect", (2.0, 1.0), 0.0, None, 0.25, {"solder_mask_margin_mm": 0.2}, None),
    ("rr_mask_neg", "roundrect", (2.0, 1.0), 0.0, None, 0.25, {"solder_mask_margin_mm": -0.2}, None),
    ("rr_mask_neg_sharp", "roundrect", (2.0, 1.0), 0.0, None, 0.25, {"solder_mask_margin_mm": -0.3}, None),
    ("rr_ratio01_mask_pos", "roundrect", (2.0, 1.0), 0.0, None, 0.1, {"solder_mask_margin_mm": 0.1}, None),
    ("rr_ratio05_mask_pos", "roundrect", (2.0, 1.0), 0.0, None, 0.5, {"solder_mask_margin_mm": 0.1}, None),
    ("rr_rot30_mask_pos", "roundrect", (2.0, 1.0), 30.0, None, 0.25, {"solder_mask_margin_mm": 0.1}, None),
    # roundrect, different margins: the corner RATIO kept on the new size.
    ("rr_paste_aniso_neg", "roundrect", (2.0, 1.0), 0.0, None, 0.25, {"solder_paste_margin_ratio": -0.2}, None),
    ("rr_paste_aniso_pos", "roundrect", (2.0, 1.0), 0.0, None, 0.25, {"solder_paste_margin_ratio": 0.1}, None),
    # The same ratio on a SQUARE pad gives equal margins: the offset rule
    # (radius 0.25 - 0.2 = 0.05), not the kept ratio (0.25 x 0.6 = 0.15).
    ("rr_square_paste_ratio", "roundrect", (1.0, 1.0), 0.0, None, 0.25, {"solder_paste_margin_ratio": -0.2},
     None),
    # oval and circle.
    ("oval_mask_pos", "oval", (2.0, 1.0), 0.0, None, None, {"solder_mask_margin_mm": 0.1}, None),
    ("oval_mask_neg", "oval", (2.0, 1.0), 0.0, None, None, {"solder_mask_margin_mm": -0.1}, None),
    ("oval_paste_aniso", "oval", (2.0, 1.0), 0.0, None, None, {"solder_paste_margin_ratio": -0.1}, None),
    ("circle_mask_pos", "circle", (1.0, 1.0), 0.0, None, None, {"solder_mask_margin_mm": 0.1}, None),
    ("circle_mask_neg", "circle", (1.0, 1.0), 0.0, None, None, {"solder_mask_margin_mm": -0.1}, None),
    # trapezoid: the polygon offset by the X margin alone.
    ("trap_mask_pos", "trapezoid", (2.0, 1.0), 0.0, (0.0, 0.4), None, {"solder_mask_margin_mm": 0.1},
     INFLATED_ON_ARC),
    ("trap_mask_neg", "trapezoid", (2.0, 1.0), 0.0, (0.0, 0.4), None, {"solder_mask_margin_mm": -0.1}, None),
    # Deflated until two sides close: a triangle.
    ("trap_mask_triangle", "trapezoid", (2.0, 1.0), 0.0, (0.0, 0.4), None, {"solder_mask_margin_mm": -0.45},
     None),
    ("trap_paste_aniso", "trapezoid", (2.0, 1.0), 0.0, (0.0, 0.4), None, {"solder_paste_margin_ratio": -0.1},
     None),
]


def _shape_pad(case) -> Pad:
    """The pad of one `SHAPE_CASES` entry, at the origin."""
    _id, shape, size, rotation, delta, ratio, overrides, _tolerance = case
    return Pad("1", "smd", shape, (0.0, 0.0), size, LAYERS, rotation=rotation, rect_delta=delta,
               roundrect_rratio=ratio, overrides=overrides)


def _footprint(name, pad, overrides=None) -> Footprint:
    """A footprint holding one pad."""
    footprint = Footprint(name=name, attr="smd", overrides=overrides)
    footprint.add_pad(pad)
    return footprint


@pytest.fixture(scope="module")
def plotted(tmp_path_factory):
    """@brief Every footprint of this module plotted once by kicad-cli on F.Mask and F.Paste.

    @return ({footprint name: Footprint}, {(name, layer): plotted shapes});
        skips without KiCad.
    """
    folder = tmp_path_factory.mktemp("openings")
    library = folder / "openings.pretty"
    footprints = {case[0]: _footprint(case[0], _shape_pad(case)) for case in SHAPE_CASES}
    for index, (overrides, _paste, _mask) in enumerate(SIZE_CASES):
        name = f"size_case_{index}"
        footprints[name] = _footprint(name, Pad("1", "smd", "rect", (0.0, 0.0), (2.0, 1.0), LAYERS,
                                                overrides=overrides), FOOTPRINT_MARGINS)
    for name, footprint in footprints.items():
        footprint.save(str(library / f"{name}.kicad_mod"))
    return footprints, plot_layers(library, folder)


def _plotted_box(shapes) -> tuple:
    """Width and height, mm, of the single plotted shape (a disc or a stadium grown by its radius)."""
    assert len(shapes) == 1, shapes
    _kind, points, radius = shapes[0]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (max(xs) - min(xs) + 2 * radius, max(ys) - min(ys) + 2 * radius)


@pytest.mark.parametrize("index", range(len(SIZE_CASES)))
def test_the_typed_opening_sizes_are_the_ones_kicad_plots(plotted, index):
    """@brief The numbers typed in `SIZE_CASES` (pinned offline) are KiCad's, and so is the outline.

    A sharp rectangle plots as 4 vertices and a rounded one as more, both
    with the same box: the box is the typed size, the outline is
    `pad_opening`'s.
    """
    footprints, shapes = plotted
    overrides, paste, mask = SIZE_CASES[index]
    footprint = footprints[f"size_case_{index}"]
    pad = footprint.pads[0]
    for layer, typed, expected in (("F.Paste", paste, fc.paste_opening(pad, footprint.overrides)),
                                   ("F.Mask", mask, fc.mask_opening(pad, footprint.overrides))):
        got = shapes[(footprint.name, layer)]
        assert _plotted_box(got) == pytest.approx(typed, abs=0.012), (layer, overrides)
        assert outline_mismatch(expected, got) == "", (layer, overrides)
    assert paste_opening_size(pad, footprint.overrides) == pytest.approx(paste)
    assert mask_opening_size(pad, footprint.overrides) == pytest.approx(mask)


@pytest.mark.parametrize("case", SHAPE_CASES, ids=[case[0] for case in SHAPE_CASES])
def test_every_shape_and_margin_sign_opens_as_kicad_plots_it(plotted, case):
    """@brief `mask_opening` and `paste_opening` are the outlines KiCad plots, layer by layer."""
    footprints, shapes = plotted
    footprint = footprints[case[0]]
    pad = footprint.pads[0]
    on_arc = case[7] or 0.002
    for layer, expected in (("F.Mask", fc.mask_opening(pad)), ("F.Paste", fc.paste_opening(pad))):
        assert outline_mismatch(expected, shapes[(case[0], layer)], on_arc=on_arc) == "", layer


def _sharp(opening) -> tuple:
    """The same box as a (core, radius) opening, with sharp corners (the rule before 2026-11-19)."""
    core, radius = opening
    xs, ys = [p[0] for p in core], [p[1] for p in core]
    x0, y0, x1, y1 = min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], 0.0


def test_the_comparison_tells_a_rounded_corner_from_a_sharp_one(plotted):
    """@brief Negative control: the same box with sharp corners does NOT match KiCad's positive rect mask.

    And a negative margin, whose opening KiCad plots sharp, does not match
    a rounded one: the comparison sees the corner, not only the box.
    """
    footprints, shapes = plotted
    rounded = fc.mask_opening(footprints["rect_mask_pos"].pads[0])
    assert rounded[1] == pytest.approx(0.05)
    assert outline_mismatch(_sharp(rounded), shapes[("rect_mask_pos", "F.Mask")]) != ""
    sharp = fc.mask_opening(footprints["rect_mask_neg"].pads[0])
    assert sharp[1] == 0.0
    # The sharp 1.8 x 0.8 box drawn instead as a 1.7 x 0.7 core grown by 0.05.
    shrunk = fc._box_shape(0.0, 0.0, 1.8, 0.8, 0.05, 0.0)
    assert outline_mismatch(shrunk, shapes[("rect_mask_neg", "F.Mask")]) != ""


def test_the_comparison_tells_the_anisotropic_roundrect_corner(plotted):
    """@brief Negative control: radius copper + min(margins) (0 here, the former rule) is NOT what KiCad plots."""
    footprints, shapes = plotted
    opening = fc.paste_opening(footprints["rr_paste_aniso_neg"].pads[0])
    assert opening[1] == pytest.approx(0.15)
    assert outline_mismatch(_sharp(opening), shapes[("rr_paste_aniso_neg", "F.Paste")]) != ""


def test_the_rotated_rect_mask_box_is_kicads(plotted):
    """@brief 2 x 1 rect at 30 degrees, margin 0.1: KiCad's box 2.430 x 2.064, not the sharp 2.505 x 2.139."""
    _footprints, shapes = plotted
    width, height = _plotted_box(shapes[("rect_mask_rot30", "F.Mask")])
    assert (width, height) == pytest.approx((2.430, 2.064), abs=0.004)
    opening = fc.mask_opening(_shape_pad(next(c for c in SHAPE_CASES if c[0] == "rect_mask_rot30")))
    x0, y0, x1, y1 = fc._shape_box(opening)
    assert (x1 - x0, y1 - y0) == pytest.approx((width, height), abs=0.012)
    assert (x1 - x0) < 2.5


def test_a_footprint_level_margin_is_plotted_like_the_pads_own(plotted):
    """@brief The SIZE_CASES footprint margin reaches the pad that sets none: 2.1 x 1.1 mask, 1.9 x 0.9 paste."""
    footprints, shapes = plotted
    footprint = footprints["size_case_0"]
    assert footprint.overrides == LocalOverrides(solder_mask_margin_mm=0.05, solder_paste_margin_mm=-0.05)
    assert _plotted_box(shapes[("size_case_0", "F.Mask")]) == pytest.approx((2.1, 1.1), abs=0.012)
