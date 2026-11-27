"""@brief Geometric checks on the EFFECTIVE solder mask and paste openings.

Each rule has a case it reports and a case it must not, differing for a
structural reason (a layer the pad lacks, a number the pads share, an
opening that stays inside its copper), never by a tuned number.
"""
from __future__ import annotations

import pytest

from kicadgen.core.footprint import Footprint, FpCircle, FpLine, LocalOverrides, Pad
from kicadgen.services import footprint_checks as fc
from local_overrides_fixtures import reference_footprints

SMD = ["F.Cu", "F.Paste", "F.Mask"]
NEW_CODES = {"paste_opening", "paste_oversize", "mask_opening", "mask_bridge"}


def _smd(number, x, overrides=None, layers=SMD, size=(1.0, 2.0), shape="rect") -> Pad:
    """An SMD pad 1 mm wide along X at (x, 0)."""
    return Pad(number, "smd", shape, (x, 0.0), size, layers, overrides=overrides,
               roundrect_rratio=0.25 if shape == "roundrect" else None)


def _footprint(*pads, overrides=None) -> Footprint:
    """A footprint holding these pads and nothing else."""
    footprint = Footprint(name="CHK", attr="smd", overrides=overrides)
    for pad in pads:
        footprint.add_pad(pad)
    return footprint


def _codes(findings) -> list:
    """The rule codes of the findings, in order."""
    return [finding.code for finding in findings]


@pytest.mark.parametrize("name", ["package", "header", "direct"])
def test_a_footprint_without_overrides_gets_none_of_the_new_findings(name):
    """@brief Opening = copper everywhere: nothing vanishes, nothing is oversize, nothing bridges."""
    footprint = reference_footprints()[name]
    assert not NEW_CODES & set(_codes(fc.check_footprint_geometry(footprint)))


# ── Paste ──────────────────────────────────────────────────────────────────

def test_a_ratio_that_removes_the_paste_is_reported_on_the_pads_that_have_a_paste_layer():
    """@brief Same footprint-level ratio: the SMD pad loses its paste, the pad without a paste layer has none to lose."""
    through = Pad("3", "thru_hole", "circle", (5.0, 0.0), (1.7, 1.7), ["*.Cu", "*.Mask"], drill=1.0)
    finger = _smd("4", 8.0, layers=["F.Cu", "F.Mask"])
    footprint = _footprint(_smd("1", 0.0), _smd("2", 2.0, {"solder_paste_margin_ratio": 0.0}), through, finger,
                           overrides={"solder_paste_margin_ratio": -0.5})
    findings = fc.check_paste_opening(footprint)
    assert _codes(findings) == ["paste_opening"]
    # Pad 2 cancels the ratio with its own zero; pads 3 and 4 have no paste layer.
    assert findings[0].pads == (0,) and findings[0].severity == "warning"
    assert findings[0].hint


def test_a_reduced_paste_that_still_exists_is_not_a_finding():
    """@brief A usual exposed-pad reduction: smaller than the copper, still an aperture."""
    footprint = _footprint(_smd("1", 0.0, {"solder_paste_margin_ratio": -0.2, "solder_paste_margin_mm": -0.05}))
    assert fc.check_paste_opening(footprint) == []


def test_paste_larger_than_the_copper_is_a_warning_and_paste_equal_to_it_is_not():
    """@brief A positive effective margin on an axis; a ratio that cancels the margin leaves copper size."""
    oversize = _smd("1", 0.0, {"solder_paste_margin_mm": 0.05})
    # +0.1 mm margin and -0.1 x 1 mm on X: equal to the copper on X, smaller on Y.
    exact = _smd("2", 3.0, {"solder_paste_margin_mm": 0.1, "solder_paste_margin_ratio": -0.1})
    findings = fc.check_paste_opening(_footprint(oversize, exact))
    assert _codes(findings) == ["paste_oversize"]
    assert findings[0].pads == (0,)


def test_a_paste_only_aperture_pad_is_never_judged_by_its_margins():
    """@brief No copper: KiCad ignores the margin, so the aperture neither vanishes nor grows."""
    aperture = _smd("", 0.0, {"solder_paste_margin_ratio": -0.9}, layers=["F.Paste"])
    grown = _smd("", 3.0, {"solder_paste_margin_mm": 0.3}, layers=["F.Paste"])
    assert fc.check_paste_opening(_footprint(aperture, grown)) == []


# ── Mask ───────────────────────────────────────────────────────────────────

def test_a_negative_margin_of_half_the_pad_closes_the_mask_and_a_smaller_one_does_not():
    """@brief Pad 1 mm wide: -0.5 leaves no opening, -0.05 (solder-mask-defined pad) leaves one."""
    closed = _smd("1", 0.0, {"solder_mask_margin_mm": -0.5})
    defined = _smd("2", 3.0, {"solder_mask_margin_mm": -0.05})
    findings = fc.check_mask_opening(_footprint(closed, defined))
    assert _codes(findings) == ["mask_opening"]
    assert findings[0].pads == (0,)


def _pair(gap: float, margin, numbers=("1", "2"), layers=(SMD, SMD)) -> Footprint:
    """Two 1 x 2 mm pads whose copper is `gap` mm apart along X, both with the mask `margin`."""
    overrides = None if margin is None else {"solder_mask_margin_mm": margin}
    return _footprint(_smd(numbers[0], 0.0, overrides, layers=layers[0]),
                      _smd(numbers[1], 1.0 + gap, overrides, layers=layers[1]))


def test_openings_that_merge_between_two_pins_are_a_bridge():
    """@brief Copper 0.2 mm apart, each opening grown by 0.1 mm: the two openings touch."""
    findings = fc.check_mask_opening(_pair(0.2, 0.1))
    assert _codes(findings) == ["mask_bridge"]
    assert findings[0].pads == (0, 1) and findings[0].severity == "warning"


@pytest.mark.parametrize("footprint", [
    # The same geometry and margin, but the two pads are one pin (a split exposed pad).
    _pair(0.2, 0.1, numbers=("EP", "EP")),
    # The same margin on opposite sides of the board: the openings never meet.
    _pair(0.2, 0.1, layers=(SMD, ["B.Cu", "B.Paste", "B.Mask"])),
    # One pad kept under the mask: there is one opening, nothing to merge with.
    _pair(0.2, 0.1, layers=(SMD, ["F.Cu", "F.Paste"])),
    # A pad without a number belongs to no net.
    _pair(0.2, 0.1, numbers=("1", "")),
    # A web remains: this is a value, not a finding.
    _pair(0.2, 0.05),
    # No margin at all.
    _pair(0.2, None),
], ids=["same pin", "opposite sides", "no mask layer", "no number", "web remains", "no margin"])
def test_openings_that_cannot_join_two_nets_are_not_a_bridge(footprint):
    """@brief Each case removes one structural condition of the bridge."""
    assert "mask_bridge" not in _codes(fc.check_mask_opening(footprint))


@pytest.mark.parametrize("margin, bridged", [(0.11, True), (0.05, False)])
def test_kicads_drc_agrees_on_merged_and_separate_openings(tmp_path, margin, bridged):
    """@brief kicad-cli `pcb drc` reports «solder_mask_bridge» exactly where this check does (skips without KiCad).

    The exactly touching case (0.10 mm) is left out on purpose: this check
    reports it, KiCad does not (see `check_mask_opening`).
    """
    from test_footprint_checks_back_zone import _kicad_drc
    footprint = _pair(0.2, margin)
    kinds = {violation["type"] for violation in _kicad_drc(footprint, tmp_path)}
    assert ("solder_mask_bridge" in kinds) is bridged
    assert ("mask_bridge" in _codes(fc.check_mask_opening(footprint))) is bridged


def test_touching_copper_is_the_overlap_error_not_a_second_mask_finding():
    """@brief Openings merged because the copper itself touches: one cause, one finding."""
    footprint = _pair(0.0, 0.1)
    codes = _codes(fc.check_footprint_geometry(footprint))
    assert "pads_overlap" in codes and "mask_bridge" not in codes


def test_the_footprint_level_margin_bridges_like_the_pads_own():
    """@brief Inherited from the footprint, the margin has the same effect; a pad's own zero undoes it."""
    inherited = _pair(0.2, None)
    inherited.overrides = LocalOverrides(solder_mask_margin_mm=0.1)
    assert _codes(fc.check_mask_opening(inherited)) == ["mask_bridge"]
    inherited.pads[0].overrides = LocalOverrides(solder_mask_margin_mm=0.0)
    inherited.pads[1].overrides = LocalOverrides(solder_mask_margin_mm=0.0)
    assert fc.check_mask_opening(inherited) == []


# ── The web as a value ─────────────────────────────────────────────────────

def test_the_mask_web_is_the_copper_gap_less_the_two_margins():
    """@brief 0.3 mm of copper gap, 0.05 mm of expansion on each pad: 0.2 mm of mask remain."""
    footprint = _pair(0.3, 0.05)
    assert fc.mask_web(footprint.pads[0], footprint.pads[1]) == pytest.approx(0.2)
    assert fc.mask_webs(footprint) == [(pytest.approx(0.2), 0, 1)]
    plain = _pair(0.3, None)
    assert fc.mask_web(plain.pads[0], plain.pads[1]) == pytest.approx(0.3)
    # The board's own expansion reaches the pads that inherit it.
    assert fc.mask_webs(plain, board_margin_mm=0.1) == [(pytest.approx(0.1), 0, 1)]


def test_the_web_list_names_each_pads_nearest_neighbour_and_starts_with_the_narrowest():
    """@brief Three pads in a row with gaps 0.5 and 0.2 mm: two pairs, the 0.2 one first."""
    footprint = _footprint(_smd("1", 0.0), _smd("2", 1.5), _smd("3", 2.7))
    assert fc.mask_webs(footprint) == [(pytest.approx(0.2), 1, 2), (pytest.approx(0.5), 0, 1)]


def test_pads_with_no_common_mask_side_have_no_web():
    """@brief Front and back openings are on different faces: no web exists between them."""
    footprint = _pair(0.3, 0.05, layers=(SMD, ["B.Cu", "B.Paste", "B.Mask"]))
    assert fc.mask_web(footprint.pads[0], footprint.pads[1]) is None
    assert fc.mask_webs(footprint) == []


def test_a_round_opening_grows_as_a_disc():
    """@brief Two discs 1 mm wide, centres 1.4 mm apart, 0.1 mm of expansion each: 0.2 mm of web."""
    footprint = _footprint(_smd("1", 0.0, {"solder_mask_margin_mm": 0.1}, size=(1.0, 1.0), shape="circle"),
                           _smd("2", 1.4, {"solder_mask_margin_mm": 0.1}, size=(1.0, 1.0), shape="circle"))
    assert fc.mask_web(footprint.pads[0], footprint.pads[1]) == pytest.approx(0.2)
    core, radius = fc.mask_opening(footprint.pads[0])
    assert len(core) == 1 and radius == pytest.approx(0.6)


def test_an_opening_without_margin_is_the_copper():
    """@brief For every shape, margin 0 gives back `pad_copper`."""
    for shape in ("rect", "roundrect", "oval", "circle"):
        size = (1.0, 1.0) if shape == "circle" else (1.0, 2.0)
        pad = _smd("1", 0.0, size=size, shape=shape)
        core, radius = fc.pad_opening(pad, 0.0, 0.0)
        copper_core, copper_radius = fc.pad_copper(pad)
        assert radius == pytest.approx(copper_radius)
        assert [v for point in core for v in point] == pytest.approx([v for point in copper_core for v in point])


# ── Silkscreen against a mask opening wider than the copper ────────────────

def _fiducial(margin) -> Footprint:
    """A 1 mm copper dot with a silkscreen ring of 1.6 mm diameter around it (0.3 mm from the copper)."""
    overrides = None if margin is None else {"solder_mask_margin_mm": margin}
    footprint = Footprint(name="FID", attr="smd")
    footprint.add_pad(Pad("", "smd", "circle", (0.0, 0.0), (1.0, 1.0), ["F.Cu", "F.Mask"], overrides=overrides))
    footprint.add_graphic(FpCircle(center=(0.0, 0.0), radius=0.8, layer="F.SilkS", width=0.12))
    return footprint


def test_silk_inside_a_mask_opening_wider_than_the_klc_clearance_is_reported():
    """@brief The ring keeps 0.24 mm from the copper, but a 0.5 mm mask expansion opens the mask under it."""
    findings = fc.check_silk_clearance(_fiducial(0.5))
    assert _codes(findings) == ["silk_clearance"]
    assert findings[0].pads == (0,) and findings[0].graphics == (0,)


@pytest.mark.parametrize("margin", [None, 0.0, 0.1])
def test_the_same_silk_outside_the_opening_is_not_reported(margin):
    """@brief Without a margin, or with one that stops short of the ink, the mask covers the ring's ground."""
    assert fc.check_silk_clearance(_fiducial(margin)) == []


def test_silk_on_the_back_is_not_clipped_by_a_front_mask_opening():
    """@brief The opening is on the front mask: ink on the other face is untouched."""
    footprint = _fiducial(0.5)
    footprint.graphics[0].layer = "B.SilkS"
    assert fc.check_silk_clearance(footprint) == []


def _square_with_silk(start, end) -> Footprint:
    """A 1 x 1 mm rect pad at the origin with a 0.5 mm mask expansion and a short 0.1 mm silk line."""
    footprint = Footprint(name="SQ", attr="smd")
    footprint.add_pad(Pad("1", "smd", "rect", (0.0, 0.0), (1.0, 1.0), ["F.Cu", "F.Mask"],
                          overrides={"solder_mask_margin_mm": 0.5}))
    footprint.add_graphic(FpLine(start=start, end=end, layer="F.SilkS", width=0.1))
    return footprint


def test_silk_inside_the_rounded_mask_opening_of_a_rect_is_reported_and_beyond_its_corner_is_not():
    """@brief KiCad rounds the corners of a positive rect opening: what counts is the distance from the copper.

    Beside a side the ink is 0.35 mm from the copper, inside the 0.5 mm
    opening; beyond the corner it is 0.52 mm from the copper, outside the
    rounded opening although inside the sharp box the opening was before.
    """
    beside = _square_with_silk((0.0, 0.9), (0.01, 0.9))
    assert _codes(fc.check_silk_clearance(beside)) == ["silk_clearance"]
    corner = _square_with_silk((0.9, 0.9), (0.91, 0.91))
    assert fc.check_silk_clearance(corner) == []


# ── Opening shapes measured on KiCad's plots (findings M1 and L4) ───────────

@pytest.mark.parametrize("margin, radius", [(0.05, 0.05), (0.2, 0.2), (0.0, 0.0), (-0.1, 0.0)])
def test_a_rect_mask_opening_has_corners_rounded_by_a_positive_margin_only(margin, radius):
    """@brief Positive margin: arcs of the margin; zero or negative: sharp (kicad-cli 10 `fp export svg`)."""
    core, got = fc.mask_opening(_smd("1", 0.0, {"solder_mask_margin_mm": margin}))
    assert got == pytest.approx(radius)
    box = fc._shape_box((core, got))
    assert (box[2] - box[0], box[3] - box[1]) == pytest.approx((1.0 + 2 * margin, 2.0 + 2 * margin))


def test_a_rotated_rect_mask_opening_has_kicads_box_not_the_sharp_one():
    """@brief 2 x 1 rect at 30 degrees, margin 0.1: box 2.432 x 2.066 (KiCad plots 2.430 x 2.064 in chords)."""
    pad = Pad("1", "smd", "rect", (0.0, 0.0), (2.0, 1.0), SMD, rotation=30.0,
              overrides={"solder_mask_margin_mm": 0.1})
    x0, y0, x1, y1 = fc._shape_box(fc.mask_opening(pad))
    assert (x1 - x0, y1 - y0) == pytest.approx((2.432, 2.066), abs=0.001)


def test_a_rect_paste_aperture_rounds_by_the_x_margin_whatever_the_y_margin():
    """@brief 2 x 1 pad: X +0.1 / Y -0.1 gives arcs of 0.1; X -0.1 / Y +0.1 gives sharp corners."""
    pad = _smd("1", 0.0, size=(2.0, 1.0))
    assert fc.pad_opening(pad, 0.1, -0.1)[1] == pytest.approx(0.1)
    assert fc.pad_opening(pad, -0.1, 0.1)[1] == 0.0


def test_an_anisotropic_roundrect_paste_keeps_the_corner_ratio_and_an_isotropic_one_offsets():
    """@brief 2 x 1, ratio 0.25: paste ratio -0.2 -> 1.2 x 0.6, radius 0.15; margin -0.2 -> radius 0.05.

    Different margins on the two axes keep the RATIO on the new size; equal
    margins offset the copper (radius = copper's + margin). Both measured
    with kicad-cli 10 `fp export svg` (tests/test_footprint_openings_kicad.py).
    """
    pad = _smd("1", 0.0, size=(2.0, 1.0), shape="roundrect")
    aniso = fc.paste_opening(Pad("1", "smd", "roundrect", (0, 0), (2.0, 1.0), SMD, roundrect_rratio=0.25,
                                 overrides={"solder_paste_margin_ratio": -0.2}))
    assert aniso[1] == pytest.approx(0.15)
    box = fc._shape_box(aniso)
    assert (box[2] - box[0], box[3] - box[1]) == pytest.approx((1.2, 0.6))
    assert fc.pad_opening(pad, -0.2, -0.2)[1] == pytest.approx(0.05)
    assert fc.pad_opening(pad, -0.3, -0.3)[1] == 0.0


# ── Corner to corner (finding M1) ──────────────────────────────────────────

def _diagonal(margin) -> Footprint:
    """Two 1 x 1 mm rect pads at (0, 0) and (1.15, 1.15), corners 0.212 mm apart, both with the mask `margin`."""
    overrides = {"solder_mask_margin_mm": margin}
    return _footprint(_smd("1", 0.0, overrides, size=(1.0, 1.0)),
                      Pad("2", "smd", "rect", (1.15, 1.15), (1.0, 1.0), SMD, overrides=overrides))


def test_corner_to_corner_the_rounded_openings_keep_a_web_that_sharp_ones_would_not():
    """@brief Margin 0.08: 0.212 - 2 x 0.08 = 0.052 mm of mask (sharp corners would have merged); 0.11 merges."""
    kept = _diagonal(0.08)
    assert fc.mask_web(kept.pads[0], kept.pads[1]) == pytest.approx(0.15 * 2 ** 0.5 - 0.16)
    assert "mask_bridge" not in _codes(fc.check_mask_opening(kept))
    merged = _diagonal(0.11)
    assert fc.mask_web(merged.pads[0], merged.pads[1]) < 0
    assert _codes(fc.check_mask_opening(merged)) == ["mask_bridge"]


@pytest.mark.parametrize("margin, bridged", [(0.11, True), (0.08, False)])
def test_kicads_drc_agrees_corner_to_corner(tmp_path, margin, bridged):
    """@brief kicad-cli `pcb drc` and this check agree on the diagonal pair (skips without KiCad)."""
    from test_footprint_checks_back_zone import _kicad_drc
    footprint = _diagonal(margin)
    kinds = {violation["type"] for violation in _kicad_drc(footprint, tmp_path)}
    assert ("solder_mask_bridge" in kinds) is bridged
    assert ("mask_bridge" in _codes(fc.check_mask_opening(footprint))) is bridged


# ── The narrowest web, cheap ───────────────────────────────────────────────

def _grid(rows, cols, pitch, margin, size=0.6) -> Footprint:
    """A rows x cols grid of square pads at `pitch` mm, all with the mask `margin`."""
    overrides = None if margin is None else {"solder_mask_margin_mm": margin}
    footprint = Footprint(name="GRID", attr="smd")
    for row in range(rows):
        for col in range(cols):
            footprint.add_pad(Pad(str(row * cols + col + 1), "smd", "rect", (col * pitch, row * pitch * 1.5),
                                  (size, size), SMD, overrides=overrides))
    return footprint


@pytest.mark.parametrize("rows, cols, margin", [(1, 2, 0.05), (4, 5, 0.1), (6, 3, None), (5, 5, -0.05)])
def test_the_narrowest_web_is_the_first_of_the_full_list(rows, cols, margin):
    """@brief The sweep finds the same smallest web as the exhaustive `mask_webs`."""
    footprint = _grid(rows, cols, 1.0, margin)
    narrowest = fc.narrowest_mask_web(footprint)
    assert narrowest[0] == pytest.approx(fc.mask_webs(footprint)[0][0])
    assert narrowest[1] < narrowest[2]


def test_the_narrowest_web_finds_one_close_pair_hidden_in_a_wide_field():
    """@brief One pad moved next to another: that pair, not the pitch gap, is the narrowest."""
    footprint = _grid(4, 4, 2.0, 0.05)
    footprint.pads[10].at = (footprint.pads[9].at[0] + 0.8, footprint.pads[9].at[1])
    web, first, second = fc.narrowest_mask_web(footprint)
    assert (first, second) == (9, 10) and web == pytest.approx(0.8 - 0.6 - 0.1)
    assert web == pytest.approx(fc.mask_webs(footprint)[0][0])


@pytest.mark.parametrize("footprint", [
    _footprint(_smd("1", 0.0)),
    _footprint(_smd("EP", 0.0), _smd("EP", 1.5)),
    _footprint(_smd("1", 0.0), _smd("2", 1.5, layers=["B.Cu", "B.Mask"])),
], ids=["one pad", "one pin", "opposite faces"])
def test_the_narrowest_web_is_none_when_no_two_pins_share_a_mask_face(footprint):
    """@brief Same pairing rules as `mask_webs`: nothing to measure gives None."""
    assert fc.narrowest_mask_web(footprint) is None
    assert fc.mask_webs(footprint) == []
