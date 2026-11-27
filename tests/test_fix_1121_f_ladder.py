"""@brief Review 2026-11-21, finding D4-1: the section ladder reaches every lead, at every scale searched.

The old ladder stopped at 8 mm (VENDOR units) and was sent unscaled: a
through-hole part with longer leads never reached its body (false
«seating plane not found»), and a model 25.4 times too large never got the
1/25.4 proposal. Each case below is built twice, with the old fixed ladder
(negative: the body is never crossed) and with the depths production sends
(positive), so the difference is the ladder's reach, not a number tuned on
a part. A short-lead part fits with both ladders: the rule is about leads
longer than the dense part, nothing else.
"""
from __future__ import annotations

import ast
import math
from pathlib import Path

import pytest

from kicadgen.cad3d import vendor_align as va
from kicadgen.cad3d.vendor_step import ALLOWED_SCALES
from kicadgen.core.package_geometry import PackageGeometry, PinSpec
from tests.test_vendor_align import IDENTITY, Box, Cyl, moved, read

CAD_DIR = Path(__file__).resolve().parents[1] / "kicadgen" / "cad3d"


def tht_geometry():
    """@brief Three plated 1.0 mm holes in an isosceles triangle: no proper rotation maps it onto itself."""
    pins = [PinSpec("1", -2.5, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0),
            PinSpec("2", 2.5, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0),
            PinSpec("3", 0.0, -2.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0)]
    return PackageGeometry(name="THT_TEST", family="custom", body_length_mm=8.0, body_width_mm=6.0,
                           body_height_mm=5.0, pins=pins)


def tht_model(lead_mm):
    """@brief A 5 mm body on the board plane and three 0.6 mm leads `lead_mm` long below it (MODEL frame)."""
    prims = [Box(0, (-4.0, -3.0, 0.0), (4.0, 3.0, 5.0))]
    for solid, (x, y) in enumerate(((-2.5, 0.0), (2.5, 0.0), (0.0, 2.0)), start=1):
        prims.append(Cyl(solid, 2, (x, y, 0.0), 0.3, -lead_mm, 0.0))
    return prims


def old_read(prims):
    """@brief Evidence with the ladder the parent sent before the fix: the dense depths, unscaled, nothing more."""
    return read(prims, ladder=va.DEFAULT_LADDER_MM, extent_steps=0)


def production_read(prims):
    """@brief Evidence with the depths `vendor_step.inspect_vendor_step` sends by default."""
    return read(prims, ladder=va.section_ladder(ALLOWED_SCALES), extent_steps=va.LADDER_EXTENT_STEPS,
                seating_resolution=va.seating_resolution(ALLOWED_SCALES))


def scaled(prims, factor):
    """@brief The primitives with every coordinate multiplied by `factor` (a model drawn in the wrong unit)."""
    return moved(prims, tuple(tuple(v * factor for v in row) for row in IDENTITY))


# ── The ladder itself ──────────────────────────────────────────────────────

def test_the_dense_ladder_is_divided_by_every_scale_above_one_and_kept_for_the_others():
    """@brief 25.4 adds depths 25.4 times finer; 1/25.4 adds none (the extent levels reach its leads)."""
    ladder = va.section_ladder(ALLOWED_SCALES)
    assert set(va.DEFAULT_LADDER_MM) <= set(ladder)
    assert {d / 25.4 for d in va.DEFAULT_LADDER_MM} <= set(ladder)
    assert len(ladder) == 2 * len(va.DEFAULT_LADDER_MM)
    assert va.section_ladder((1.0,)) == tuple(sorted(va.DEFAULT_LADDER_MM))
    assert va.section_ladder((1.0, 1.0 / 25.4)) == tuple(sorted(va.DEFAULT_LADDER_MM))
    with pytest.raises(ValueError):
        va.section_ladder((0.0,))


def test_the_depths_reach_the_whole_extent_with_a_bounded_gap():
    """@brief Beyond the dense part no two levels are farther apart than extent / steps; none at or past the extent."""
    extent = 30.0
    depths = va.section_depths(extent, va.DEFAULT_LADDER_MM, 16)
    assert depths == tuple(sorted(depths)) and all(0 < d < extent for d in depths)
    gaps = [b - a for a, b in zip((0.0,) + depths, depths + (extent,))]
    assert max(gaps) <= extent / 16 + 1e-9
    # Without the extent levels the old ladder stops at 8 mm: a gap of 22 mm.
    old = va.section_depths(extent, va.DEFAULT_LADDER_MM, 0)
    assert max(old) == 8.0 and extent - max(old) > extent / 16
    # Near-equal values are one level; a model thinner than the first depth has none of the ladder.
    assert va.section_depths(0.01, va.DEFAULT_LADDER_MM, 0) == ()
    assert va.section_depths(0.0, va.DEFAULT_LADDER_MM, 16) == ()


def _child_section_depths():
    """@brief The child's `_section_depths`, compiled alone from its source.

    The child runs `main()` when imported and needs FreeCAD: only the one
    function is taken from its syntax tree and run with `math`, the only
    name it uses.
    """
    source = (CAD_DIR / "freecad_vendor_step.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_section_depths")
    namespace = {"math": math}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "freecad_vendor_step.py", "exec"), namespace)
    return namespace["_section_depths"]


@pytest.mark.parametrize("extent", [0.05, 1.3, 28.525, 740.0])
def test_the_child_applies_the_same_depth_formula_as_the_parent(extent):
    """@brief `freecad_vendor_step._section_depths` (which cannot import the project) equals `section_depths`.

    CONTRACT CHANGED (2026-11-21, re-review R5-L3): besides the production
    ladder, near-duplicate values (closer than and farther than 1e-9 of
    the extent) and values at and past the extent, where a slip in the
    merge or the bounds would show.
    """
    child = _child_section_depths()
    ladders = [va.section_ladder(ALLOWED_SCALES),
               (0.5, 0.5 + 0.4e-9 * extent, 0.5 + 3e-9 * extent, extent, extent * 1.5, -1.0, 0.0),
               (extent / 16 * 3, extent / 16 * 3 * (1 + 1e-12), extent / 2)]
    for ladder in ladders:
        for steps in (0, 1, 2, va.LADDER_EXTENT_STEPS):
            assert child(extent, ladder, steps) == va.section_depths(extent, ladder, steps)


def _normalised_body(function: ast.FunctionDef) -> str:
    """@brief The syntax of a function's body without its docstring, its parameters renamed p0, p1, ..."""
    names = {arg.arg: f"p{i}" for i, arg in enumerate(function.args.args)}
    body = function.body[1:] if (function.body and isinstance(function.body[0], ast.Expr)
                                 and isinstance(function.body[0].value, ast.Constant)
                                 and isinstance(function.body[0].value.value, str)) else function.body

    class Rename(ast.NodeTransformer):
        """Rename the parameters wherever they are read or written."""

        def visit_Name(self, node):
            """@brief A parameter's name becomes its position."""
            if node.id in names:
                node.id = names[node.id]
            return node

    return ast.dump(ast.Module(body=[Rename().visit(statement) for statement in body], type_ignores=[]))


def test_the_child_and_the_parent_depth_functions_have_the_same_code():
    """@brief Same statements, docstrings and parameter names apart: no input left untested can tell them apart."""
    child_tree = ast.parse((CAD_DIR / "freecad_vendor_step.py").read_text(encoding="utf-8"))
    parent_tree = ast.parse((CAD_DIR / "vendor_align.py").read_text(encoding="utf-8"))
    child = next(n for n in child_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_section_depths")
    parent = next(n for n in parent_tree.body if isinstance(n, ast.FunctionDef) and n.name == "section_depths")
    assert len(child.args.args) == len(parent.args.args) == 3
    assert _normalised_body(child) == _normalised_body(parent)


# ── Leads longer than the dense ladder ─────────────────────────────────────

def test_a_through_hole_part_with_leads_longer_than_the_dense_ladder_is_aligned():
    """@brief 13 mm leads: the old ladder never reaches the body (no seating plane); the production one aligns."""
    targets = va.targets_from_package(tht_geometry())
    old = va.align(old_read(tht_model(13.0)), targets)
    assert old.status == va.STATUS_NO_FIT
    assert any(v.kind == va.V_NO_SEATING for v in old.best.violations)
    result = va.align(production_read(tht_model(13.0)), targets)
    assert result.status == va.STATUS_ALIGNED, result
    candidate = result.candidates[0]
    assert candidate.translation[2] == pytest.approx(0.0, abs=1e-6) and candidate.seating_exact
    assert candidate.euler_deg == pytest.approx((0.0, 0.0, 0.0), abs=1e-9)


def test_a_part_with_short_leads_is_aligned_by_both_ladders():
    """@brief Negative of the rule: 3 mm leads lie inside the dense part, so the old ladder already found them."""
    targets = va.targets_from_package(tht_geometry())
    assert va.align(old_read(tht_model(3.0)), targets).status == va.STATUS_ALIGNED
    assert va.align(production_read(tht_model(3.0)), targets).status == va.STATUS_ALIGNED


# ── Scale proposals in both directions ─────────────────────────────────────

def test_a_model_25_4_times_too_large_gets_the_1_over_25_4_proposal():
    """@brief Its leads are 76 VENDOR mm long: crossed only by the extent levels; never applied."""
    targets = va.targets_from_package(tht_geometry())
    large = scaled(tht_model(3.0), 25.4)
    old = va.align(old_read(large), targets, try_scales=True)
    assert old.status == va.STATUS_NO_FIT and old.proposed_scale is None
    result = va.align(production_read(large), targets, try_scales=True)
    assert result.status == va.STATUS_SCALE_PROPOSAL, result
    assert result.proposed_scale == pytest.approx(1 / 25.4)
    assert result.transform is None and not result.candidates


def test_a_model_25_4_times_too_small_gets_the_25_4_proposal():
    """@brief The other direction with the same production depths; a model at the right size gets none."""
    targets = va.targets_from_package(tht_geometry())
    result = va.align(production_read(scaled(tht_model(3.0), 1 / 25.4)), targets, try_scales=True)
    assert result.status == va.STATUS_SCALE_PROPOSAL and result.proposed_scale == pytest.approx(25.4)
    right = va.align(production_read(tht_model(3.0)), targets, try_scales=True)
    assert right.status == va.STATUS_ALIGNED and right.proposed_scale is None
