"""@brief Alignment of a manufacturer's STEP model from synthetic evidence (no FreeCAD).

The evidence a FreeCAD child would write is computed here from boxes and
cylinders: sections by the ladder of planes on every axis, planar faces on
the extreme planes, and the levels of every planar face. Each rule gets a
positive and a negative case that differ structurally: an asymmetric part
fits once, a symmetric one twice (refused), pegs with holes fit and pegs
without holes do not, a mirrored part fits only mirrored, a model drawn in
inches fits only after 25.4, fused terminals fit only through their faces.
"""
from __future__ import annotations

import ast
import math
from pathlib import Path

import pytest

from kicadgen.cad3d import vendor_align as va
from kicadgen.core.package_geometry import PackageGeometry, PinSpec


# ── Synthetic geometry ─────────────────────────────────────────────────────

class Box:
    """@brief An axis-aligned box of one solid, mm.

    `planar` False: its faces are not reported as planar faces (`planes`,
    `faces`), as for a bottom OpenCASCADE does not see as one plane (domed,
    chamfered): only the sections tell where it is.
    """

    def __init__(self, solid, lo, hi, planar=True):
        self.solid, self.lo, self.hi, self.planar = solid, tuple(lo), tuple(hi), planar


class Cyl:
    """@brief A cylinder of one solid along `axis` (0, 1, 2) through point `p`, from `lo` to `hi` on that axis."""

    def __init__(self, solid, axis, p, radius, lo, hi):
        self.solid, self.axis, self.p, self.radius, self.lo, self.hi = solid, axis, tuple(p), radius, lo, hi


def _mat(m, v):
    """3x3 times vector."""
    return tuple(sum(m[i][k] * v[k] for k in range(3)) for i in range(3))


def moved(prims, matrix, offset=(0.0, 0.0, 0.0)):
    """@brief The primitives under x -> matrix . x + offset (matrix: axis permutation with signs, times a scale)."""
    out = []
    for p in prims:
        if isinstance(p, Box):
            a, b = _mat(matrix, p.lo), _mat(matrix, p.hi)
            lo = tuple(min(a[i], b[i]) + offset[i] for i in range(3))
            hi = tuple(max(a[i], b[i]) + offset[i] for i in range(3))
            out.append(Box(p.solid, lo, hi, p.planar))
        else:
            column = [matrix[i][p.axis] for i in range(3)]
            axis = next(i for i in range(3) if column[i] != 0)
            factor = column[axis]
            point = tuple(v + o for v, o in zip(_mat(matrix, p.p), offset))
            ends = sorted((factor * p.lo + offset[axis], factor * p.hi + offset[axis]))
            scale = math.sqrt(sum(matrix[i][0] ** 2 for i in range(3)))
            out.append(Cyl(p.solid, axis, point, p.radius * scale, ends[0], ends[1]))
    return out


def _bounds(p):
    """Box of a primitive."""
    if isinstance(p, Box):
        return p.lo, p.hi
    lo, hi = [p.p[i] - p.radius for i in range(3)], [p.p[i] + p.radius for i in range(3)]
    lo[p.axis], hi[p.axis] = p.lo, p.hi
    return tuple(lo), tuple(hi)


#: Distance, mm, within which a cutting plane lies ON a primitive's face.
FACE_EPS = 1e-9


def _continues(p, a, c, prims):
    """@brief Whether p's solid has material on the other side of p's face at a = c, over p's face.

    Another primitive of the same solid that reaches across the plane (or
    starts at it on the other side) and overlaps p in the plane: the plane
    then crosses the solid's interior, not its boundary.
    """
    lo, hi = _bounds(p)
    others = [i for i in range(3) if i != a]
    at_top = abs(c - hi[a]) <= FACE_EPS
    for q in prims:
        if q is p or q.solid != p.solid:
            continue
        qlo, qhi = _bounds(q)
        across = qlo[a] < c - FACE_EPS and qhi[a] > c + FACE_EPS
        beyond = (qhi[a] > c + FACE_EPS) if at_top else (qlo[a] < c - FACE_EPS)
        touching = qlo[a] <= c + FACE_EPS and qhi[a] >= c - FACE_EPS
        overlap = all(qlo[i] < hi[i] and lo[i] < qhi[i] for i in others)
        if overlap and touching and (across or beyond):
            return True
    return False


def _cut(p, a, c, prims=()):
    """@brief (lo, hi, area) of the section of primitive p by the plane axis a = c, or None.

    Like OpenCASCADE: a plane exactly on one of the solid's own faces (a box
    cut at its bottom, a lead cut at its tip) leaves that solid out of the
    section, unless the same solid continues on the other side (`_continues`:
    a foot under its leg is one solid, the plane between them is interior).
    CONTRACT CHANGED (2026-11-21, review R5-M1): the fake used to include a
    box cut at its own face, which OpenCASCADE does not; the seating rule
    built on the fake missed the real TO-92 case.
    """
    lo, hi = _bounds(p)
    if not lo[a] - FACE_EPS <= c <= hi[a] + FACE_EPS:
        return None
    on_face = abs(c - lo[a]) <= FACE_EPS or abs(c - hi[a]) <= FACE_EPS
    if on_face and not _continues(p, a, c, prims):
        return None
    lo, hi = list(lo), list(hi)
    lo[a] = hi[a] = c
    others = [i for i in range(3) if i != a]
    if isinstance(p, Box):
        return tuple(lo), tuple(hi), (hi[others[0]] - lo[others[0]]) * (hi[others[1]] - lo[others[1]])
    if p.axis == a:
        return tuple(lo), tuple(hi), math.pi * p.radius ** 2
    d = c - p.p[a]
    half = math.sqrt(max(p.radius ** 2 - d * d, 0.0))
    third = next(i for i in others if i != p.axis)
    lo[third], hi[third] = p.p[third] - half, p.p[third] + half
    return tuple(lo), tuple(hi), 2 * half * (p.hi - p.lo)


def _touch(a, b):
    """Whether two boxes touch or overlap."""
    return all(a[0][i] <= b[1][i] + 1e-9 and b[0][i] <= a[1][i] + 1e-9 for i in range(3))


def _section_loops(prims, a, c):
    """Loops of the section: the cuts of one solid that touch are fused into one region."""
    cuts = []
    for p in prims:
        cut = _cut(p, a, c, prims)
        if cut is not None:
            lo, hi, area = cut
            centre = tuple((lo[i] + hi[i]) / 2 for i in range(3))
            radius = p.radius if isinstance(p, Cyl) and p.axis == a else math.dist(lo, hi) / 2
            cuts.append([p.solid, lo, hi, area, centre, radius])
    merged = True
    while merged:
        merged = False
        for i in range(len(cuts)):
            for j in range(i + 1, len(cuts)):
                x, y = cuts[i], cuts[j]
                if x[0] == y[0] and _touch((x[1], x[2]), (y[1], y[2])):
                    lo = tuple(min(x[1][k], y[1][k]) for k in range(3))
                    hi = tuple(max(x[2][k], y[2][k]) for k in range(3))
                    area = x[3] + y[3]
                    centre = tuple((x[4][k] * x[3] + y[4][k] * y[3]) / area for k in range(3))
                    corners = [(u, v, w) for u in (lo[0], hi[0]) for v in (lo[1], hi[1]) for w in (lo[2], hi[2])]
                    radius = max(math.dist(centre, q) for q in corners)
                    cuts[i] = [x[0], lo, hi, area, centre, radius]
                    del cuts[j]
                    merged = True
                    break
            if merged:
                break
    return [{"solid": s, "centroid": list(cen), "area_mm2": area, "bbox_min": list(lo), "bbox_max": list(hi),
             "max_radius_mm": r} for s, lo, hi, area, cen, r in cuts]


#: The FreeCAD child's source: some of its pure functions are run here.
CHILD_SOURCE = Path(__file__).resolve().parents[1] / "kicadgen" / "cad3d" / "freecad_vendor_step.py"


def child_names(*names):
    """@brief Functions and constants of the FreeCAD child, compiled alone from its source.

    The child imports FreeCAD and runs `main()` when imported: only the named
    top-level definitions (functions or assignments) are taken from its
    syntax tree, in source order, and run with `math`, the only module they use.

    @return {name: object} of the named definitions.
    """
    tree = ast.parse(CHILD_SOURCE.read_text(encoding="utf-8"))
    wanted = set(names)
    body = [node for node in tree.body
            if (isinstance(node, ast.FunctionDef) and node.name in wanted)
            or (isinstance(node, ast.Assign) and any(getattr(t, "id", None) in wanted for t in node.targets))]
    namespace = {"math": math}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(CHILD_SOURCE), "exec"), namespace)
    missing = wanted - set(namespace)
    assert not missing, missing
    return {name: namespace[name] for name in names}


def child_step_levels():
    """@brief The child's `_step_levels` and the tolerance it is called with (`_REGION_TOLERANCE_MM`)."""
    found = child_names("_DISCRETISE_DEFLECTION_MM", "_REGION_TOLERANCE_MM", "_region_sides", "_same_regions",
                        "_undominated", "_step_levels")
    return found["_step_levels"], found["_REGION_TOLERANCE_MM"]


def evidence(prims, *, faces=True, declared=None, ladder=va.DEFAULT_LADDER_MM, extent_steps=0,
             seating_resolution=0.0):
    """@brief The evidence dict of a set of primitives, as the FreeCAD child would write it.

    `ladder` and `extent_steps` are what the parent sends; the depths of each
    axis follow `va.section_depths`, the formula the child applies. The
    defaults (dense ladder, no levels over the extent) keep the synthetic
    cases small; `production_evidence` sends what `inspect_vendor_step` sends.
    `seating_resolution` > 0 adds the levels the child bisects at a step,
    with the child's own `_step_levels` (taken from its source).
    """
    solids = sorted({p.solid for p in prims})
    boxes = {s: [_bounds(p) for p in prims if p.solid == s] for s in solids}
    solid_rows = []
    for s in solids:
        lo = [min(b[0][i] for b in boxes[s]) for i in range(3)]
        hi = [max(b[1][i] for b in boxes[s]) for i in range(3)]
        solid_rows.append({"index": s, "bbox_min": lo, "bbox_max": hi, "volume_mm3": 1.0, "valid": True,
                           "label": f"part {s}"})
    low = [min(r["bbox_min"][i] for r in solid_rows) for i in range(3)]
    high = [max(r["bbox_max"][i] for r in solid_rows) for i in range(3)]
    sections, face_rows, planes = [], [], []
    for a, axis in enumerate("xyz"):
        for end in ("min", "max"):
            def at(depth, a=a, end=end):
                """The coordinate of a depth from this end of the axis."""
                return low[a] + depth if end == "min" else high[a] - depth

            levels = [(depth, _section_loops(prims, a, at(depth)))
                      for depth in va.section_depths(high[a] - low[a], ladder, extent_steps)]
            if seating_resolution:
                step_levels, tolerance = child_step_levels()
                levels += step_levels(levels, a, lambda depth, a=a, at=at: _section_loops(prims, a, at(depth)),
                                      seating_resolution, tolerance)
            for depth, loops in sorted(levels, key=lambda level: level[0]):
                sections.append({"axis": axis, "end": end, "depth_mm": depth, "coordinate_mm": at(depth),
                                 "loops": loops})
        for p in prims:
            lo, hi = _bounds(p)
            others = [i for i in range(3) if i != a]
            if isinstance(p, Box) and not p.planar:
                continue
            if isinstance(p, Box):
                area = (hi[others[0]] - lo[others[0]]) * (hi[others[1]] - lo[others[1]])
            elif p.axis == a:
                area = math.pi * p.radius ** 2
            else:
                continue
            for end, coord, sign in (("min", lo[a], -1), ("max", hi[a], 1)):
                planes.append({"axis": axis, "coordinate_mm": coord, "normal_sign": sign, "area_mm2": area})
                extreme = low[a] if end == "min" else high[a]
                if faces and abs(coord - extreme) <= 0.01:
                    flo, fhi = list(lo), list(hi)
                    flo[a] = fhi[a] = coord
                    normal = [0, 0, 0]
                    normal[a] = sign
                    face_rows.append({"axis": axis, "end": end, "solid": p.solid, "plane_mm": coord,
                                      "normal": normal, "area_mm2": area,
                                      "centroid": [(flo[i] + fhi[i]) / 2 for i in range(3)],
                                      "bbox_min": flo, "bbox_max": fhi})
    return {"kind": va.EVIDENCE_KIND, "version": va.EVIDENCE_VERSION, "units": "mm", "source_sha256": "0" * 64,
            "declared_unit": declared, "extreme_band_mm": 0.01, "solids": solid_rows, "sections": sections,
            "faces": face_rows, "planes": planes}


def read(prims, **kwargs):
    """@brief The validated evidence of the primitives."""
    return va.VendorEvidence.from_json(evidence(prims, **kwargs))


def production_read(prims, **kwargs):
    """@brief The evidence of the primitives with the ladder `vendor_step.inspect_vendor_step` sends by default."""
    from kicadgen.cad3d.vendor_step import ALLOWED_SCALES
    return read(prims, ladder=va.section_ladder(ALLOWED_SCALES), extent_steps=va.LADDER_EXTENT_STEPS,
                seating_resolution=va.seating_resolution(ALLOWED_SCALES), **kwargs)


IDENTITY = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
RZ90 = ((0, -1, 0), (1, 0, 0), (0, 0, 1))
MIRROR_X = ((-1, 0, 0), (0, 1, 0), (0, 0, 1))


def _transpose(m):
    """Transpose of a 3x3."""
    return tuple(tuple(m[j][i] for j in range(3)) for i in range(3))


# ── Parts (drawn in the MODEL frame: footprint (x, y) is model (x, -y)) ────

def sot23_geometry(orientation=0.0):
    """@brief A SOT-23-like part: three SMD pads in an isosceles triangle (no rotation maps it onto itself)."""
    pins = [PinSpec("1", -0.95, 1.0, 0.6, 1.0, shape="rect"), PinSpec("2", 0.95, 1.0, 0.6, 1.0, shape="rect"),
            PinSpec("3", 0.0, -1.0, 0.6, 1.0, shape="rect")]
    return PackageGeometry(name="SOT23_TEST", family="custom", body_length_mm=2.9, body_width_mm=1.3,
                           body_height_mm=1.0, orientation_deg=orientation, pins=pins)


#: Foot centres of the SOT-23 model, MODEL frame (x, y), on the pad centres.
SOT23_FEET = {"1": (-0.95, -1.0), "2": (0.95, -1.0), "3": (0.0, 1.0)}


def sot23_model(feet=None):
    """@brief Body on a 0.1 mm standoff, three gull-wing leads whose feet rest on z = 0."""
    prims = [Box(0, (-1.45, -0.65, 0.1), (1.45, 0.65, 1.0))]
    for solid, (x, y) in enumerate((feet or SOT23_FEET).values(), start=1):
        sign = 1 if y > 0 else -1
        prims.append(Box(solid, (x - 0.2, y - 0.25, 0.0), (x + 0.2, y + 0.25, 0.1)))
        prims.append(Box(solid, (x - 0.2, min(sign * 0.65, y), 0.1), (x + 0.2, max(sign * 0.65, y), 0.3)))
    return prims


def check_feet_on_pads(result_matrix, vendor_matrix, vendor_offset, feet, tolerance=0.15):
    """@brief Every foot, taken through the vendor frame and back by the found matrix, lands at its place with z = 0."""
    for number, (x, y) in feet.items():
        vendor_point = tuple(v + o for v, o in zip(_mat(vendor_matrix, (x, y, 0.0)), vendor_offset))
        back = va.apply_transform(result_matrix, [vendor_point])[0]
        assert math.isclose(back[0], x, abs_tol=1e-6) and math.isclose(back[1], y, abs_tol=1e-6), number
        assert math.isclose(back[2], 0.0, abs_tol=1e-6), number


# ── Transform ──────────────────────────────────────────────────────────────

def test_transform_matrix_scales_then_turns_x_y_z_then_moves():
    """@brief T . Rz . Ry . Rx . S on a column vector, in that order."""
    m = va.transform_matrix((1.0, 2.0, 3.0), (0.0, 0.0, 90.0), (2.0, 1.0, 1.0))
    point = va.apply_transform(m, [(1.0, 0.0, 0.0)])[0]
    assert point == pytest.approx((1.0, 4.0, 3.0))
    # Rx first, then Rz: (0, 1, 0) -> Rx90 -> (0, 0, 1) -> Rz90 -> (0, 0, 1).
    m = va.transform_matrix(rotate_deg=(90.0, 0.0, 90.0))
    assert va.apply_transform(m, [(0.0, 1.0, 0.0)])[0] == pytest.approx((0.0, 0.0, 1.0))
    # The other order would give (-1, 0, 0): Rz90 first sends Y to -X.
    assert va.apply_transform(m, [(1.0, 0.0, 0.0)])[0] == pytest.approx((0.0, 1.0, 0.0))


@pytest.mark.parametrize("bad", [dict(scale=0.0), dict(offset=(1.0, 2.0)), dict(rotate_deg=(math.nan, 0, 0)),
                                 dict(scale=(1.0, True, 1.0))])
def test_transform_matrix_refuses_values_out_of_contract(bad):
    """@brief A zero scale, a pair, a NaN or a boolean is refused, never turned into a matrix."""
    with pytest.raises(ValueError):
        va.transform_matrix(**bad)


@pytest.mark.parametrize("angles", [(10.0, 20.0, 30.0), (0.0, 90.0, 45.0), (-170.0, -40.0, 120.0), (0.0, -90.0, 0.0)])
def test_euler_decomposition_rebuilds_the_rotation(angles):
    """@brief rotation_to_euler_deg gives angles that rebuild the same matrix (gimbal lock included)."""
    m = va.transform_matrix(rotate_deg=angles)
    rotation = tuple(row[:3] for row in m[:3])
    again = va.transform_matrix(rotate_deg=va.rotation_to_euler_deg(rotation))
    for row_a, row_b in zip(m, again):
        assert row_a == pytest.approx(row_b, abs=1e-9)


# ── Evidence schema ────────────────────────────────────────────────────────

def test_evidence_round_trips_through_json():
    """@brief to_json and from_json keep every value."""
    first = read(sot23_model())
    second = va.VendorEvidence.from_json(first.to_json())
    assert second == first


@pytest.mark.parametrize("damage", ["axis", "coordinate", "area", "solid", "normal", "kind", "version", "box"])
def test_evidence_out_of_contract_is_refused(damage):
    """@brief Each kind of damage raises EvidenceError: unknown axis, plane off its depth, area 0, missing solid..."""
    data = evidence(sot23_model())
    section = next(s for s in data["sections"] if s["loops"])
    if damage == "axis":
        section["axis"] = "w"
    elif damage == "coordinate":
        section["coordinate_mm"] += 0.01
    elif damage == "area":
        section["loops"][0]["area_mm2"] = 0.0
    elif damage == "solid":
        section["loops"][0]["solid"] = 99
    elif damage == "normal":
        data["faces"][0]["normal"] = [0, 0.6, -0.8]
    elif damage == "kind":
        data["kind"] = "something else"
    elif damage == "version":
        data["version"] = 2
    elif damage == "box":
        data["solids"][0]["bbox_min"][0] = 99.0
    with pytest.raises(va.EvidenceError):
        va.VendorEvidence.from_json(data)


def _minimal_evidence(**changes):
    """@brief The smallest valid evidence dict (one solid), with `changes` applied at the top level."""
    data = {"kind": va.EVIDENCE_KIND, "version": va.EVIDENCE_VERSION,
            "solids": [{"index": 0, "bbox_min": [0, 0, 0], "bbox_max": [1, 1, 1], "volume_mm3": 1, "valid": True}]}
    data.update(changes)
    return data


_SECTION = {"axis": "z", "end": "min", "depth_mm": 0.1, "coordinate_mm": 0.1}


@pytest.mark.parametrize("data", [
    _minimal_evidence(solids=5), _minimal_evidence(solids="abc"), _minimal_evidence(sections=3),
    _minimal_evidence(sections={"axis": "z"}), _minimal_evidence(sections=[dict(_SECTION, loops=7)]),
    _minimal_evidence(sections=[dict(_SECTION, loops=True)]), _minimal_evidence(faces=True),
    _minimal_evidence(faces=0), _minimal_evidence(planes=1.5), _minimal_evidence(declared_unit="mm"),
    _minimal_evidence(declared_unit={"unit": 5}),
    _minimal_evidence(solids=[{"index": 0, "bbox_min": [0, 0, 0], "bbox_max": [1, 1, 1], "volume_mm3": 10 ** 400,
                               "valid": True}]),
    "[" * 200000 + "]" * 200000, "{\"kind\": ", b"\xff\xfe", "1" * 5000,
], ids=["solids int", "solids text", "sections int", "sections object", "loops int", "loops bool", "faces true",
        "faces zero", "planes float", "unit text", "unit field", "huge int", "deep nesting", "truncated",
        "bad utf8", "over-long int literal"])
def test_every_malformed_evidence_raises_evidence_error(data):
    """@brief Wrong types, absurd numbers and broken JSON all raise EvidenceError, never TypeError or RecursionError."""
    with pytest.raises(va.EvidenceError):
        va.VendorEvidence.from_json(data)


def test_missing_or_null_arrays_are_empty_but_the_solids_are_required():
    """@brief Positive twin: absent or null sections/faces/planes read as none; no solid at all is still refused."""
    evidence = va.VendorEvidence.from_json(_minimal_evidence(sections=None, faces=None))
    assert evidence.sections == () and evidence.faces == () and evidence.planes == ()
    with pytest.raises(va.EvidenceError):
        va.VendorEvidence.from_json(_minimal_evidence(solids=None))


# ── Declared unit ──────────────────────────────────────────────────────────

MM_STEP = """ISO-10303-21;
DATA;
#10 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#11 = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );
#12 = ( NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT() );
#13 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNIT_ASSIGNED_CONTEXT((#10,#11,#12)) REPRESENTATION_CONTEXT('','') );
ENDSEC;
"""

INCH_STEP = """ISO-10303-21;
DATA;
#20 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#21 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#20);
#22 = ( CONVERSION_BASED_UNIT('INCH',#21) LENGTH_UNIT() NAMED_UNIT(#23) );
#23 = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);
#24 = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );
#25 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNIT_ASSIGNED_CONTEXT((#22,#24)) REPRESENTATION_CONTEXT('','') );
ENDSEC;
"""


def test_declared_unit_reads_the_context_not_the_factor_entity():
    """@brief An inch file also holds an SI millimetre (the conversion factor): the context decides «inch»."""
    inch = va.declared_length_unit(INCH_STEP)
    assert (inch.unit, inch.mm_per_unit, inch.source) == ("inch", 25.4, "context")
    mm = va.declared_length_unit(MM_STEP)
    assert (mm.unit, mm.mm_per_unit, mm.source) == ("mm", 1.0, "context")


def test_declared_unit_without_context_falls_back_and_says_so():
    """@brief No context: the length unit entities count (fallback); none at all: unknown; two: mixed."""
    no_context = MM_STEP.replace("GLOBAL_UNIT_ASSIGNED_CONTEXT((#10,#11,#12))", "")
    assert va.declared_length_unit(no_context).source == "fallback"
    assert va.declared_length_unit(no_context).unit == "mm"
    assert va.declared_length_unit("ISO-10303-21;").unit == "unknown"
    mixed = MM_STEP.replace("((#10,#11,#12))", "((#10,#11,#12))") + INCH_STEP.replace("#2", "#9")
    assert va.declared_length_unit(mixed).unit == "mixed"


# ── Alignment ──────────────────────────────────────────────────────────────

def test_sot23_drawn_elsewhere_fits_exactly_once():
    """@brief Turned 90 degrees and moved in its own frame, the model is found and brought back onto the pads."""
    offset = (5.0, -3.0, 2.0)
    result = va.align(read(moved(sot23_model(), RZ90, offset)), va.targets_from_package(sot23_geometry()))
    assert result.status == va.STATUS_ALIGNED, result
    candidate = result.candidates[0]
    assert candidate.up == "+Z" and candidate.seating_exact
    assert all(pin.status == "ok" for pin in candidate.pins)
    assert candidate.pin_one is not None and candidate.pin_one.number == "1"
    assert candidate.worst_mm == pytest.approx(0.0, abs=1e-6)
    check_feet_on_pads(result.transform, RZ90, offset, SOT23_FEET)
    # The matrix is the one transform_matrix builds from the reported parts.
    rebuilt = va.transform_matrix(candidate.translation, candidate.euler_deg, candidate.scale_xyz)
    for row_a, row_b in zip(rebuilt, candidate.matrix):
        assert row_a == pytest.approx(row_b, abs=1e-9)


def test_the_translation_is_the_least_squares_one():
    """@brief Feet 0.1 mm outward of their pads: the residuals sum to zero and the worst is reported."""
    feet = {"1": (-0.95, -1.1), "2": (0.95, -1.1), "3": (0.0, 1.1)}
    result = va.align(read(sot23_model(feet)), va.targets_from_package(sot23_geometry()))
    assert result.status == va.STATUS_ALIGNED
    pins = result.candidates[0].pins
    assert sum(p.offset[0] for p in pins) == pytest.approx(0.0, abs=1e-9)
    assert sum(p.offset[1] for p in pins) == pytest.approx(0.0, abs=1e-9)
    assert result.candidates[0].worst_mm == pytest.approx(0.2 * 2 / 3, abs=1e-9)
    assert result.candidates[0].worst_pin == "3"


def test_y_up_and_z_up_vendor_frames_both_fit():
    """@brief The same part drawn Y-up (KiCad VRML habit) or Z-up is found with the matching up axis."""
    targets = va.targets_from_package(sot23_geometry())
    z_up = va.align(read(sot23_model()), targets)
    to_y_up = _transpose(va.UP_ROTATIONS["+Y"])
    y_up = va.align(read(moved(sot23_model(), to_y_up)), targets)
    assert z_up.status == y_up.status == va.STATUS_ALIGNED
    assert z_up.candidates[0].up == "+Z"
    assert y_up.candidates[0].up == "+Y"
    check_feet_on_pads(y_up.transform, to_y_up, (0.0, 0.0, 0.0), SOT23_FEET)


def test_a_footprint_turned_30_degrees_is_matched_at_30_degrees():
    """@brief The declared orientation sets the in-plane angle; a right angle alone would not fit."""
    result = va.align(read(sot23_model()), va.targets_from_package(sot23_geometry(30.0)))
    assert result.status == va.STATUS_ALIGNED
    assert result.candidates[0].in_plane_deg == pytest.approx(30.0)
    # The same footprint matched as if unturned finds nothing.
    unturned = va.align(read(sot23_model()), va.AlignmentTargets(
        va.targets_from_package(sot23_geometry(30.0)).pads, 0.0))
    assert unturned.status != va.STATUS_ALIGNED


def dip8():
    """@brief DIP-8 footprint and model: pins through 0.8 mm holes, shoulders wider than the hole at z 0..0.5."""
    pins = []
    for i in range(4):
        y = -3.81 + 2.54 * i
        pins.append(PinSpec(str(i + 1), -3.81, y, 1.6, 1.6, pad_type="thru_hole", shape="circle", drill_mm=0.8))
        pins.append(PinSpec(str(8 - i), 3.81, y, 1.6, 1.6, pad_type="thru_hole", shape="circle", drill_mm=0.8))
    geometry = PackageGeometry(name="DIP8_TEST", family="dip", body_length_mm=9.8, body_width_mm=6.35,
                               body_height_mm=3.8, pins=pins)
    prims = [Box(0, (-3.2, -4.9, 0.5), (3.2, 4.9, 3.8))]
    for n, pin in enumerate(pins, start=1):
        x, y = pin.x_mm, -pin.y_mm
        prims.append(Box(n, (x - 0.25, y - 0.125, -3.0), (x + 0.25, y + 0.125, 0.5)))
        prims.append(Box(n, (x - 0.75, y - 0.125, 0.0), (x + 0.75, y + 0.125, 0.5)))
    return geometry, prims


def test_dip8_fits_twice_and_is_refused():
    """@brief 0 and 180 degrees both put one pin in every hole: ambiguous, nothing applied, both reported."""
    geometry, prims = dip8()
    result = va.align(read(prims), va.targets_from_package(geometry))
    assert result.status == va.STATUS_AMBIGUOUS
    assert result.transform is None
    assert sorted(c.quarter_turns for c in result.candidates) == [0, 2]
    assert all(c.seating_mm == pytest.approx(0.0) and c.seating_exact for c in result.candidates)


def peg_part(with_peg_holes, peg_diameter=0.9):
    """@brief Two pins in 1.0 mm holes and one plastic peg below the body; the footprint may drill the peg hole."""
    pins = [PinSpec("1", -2.5, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0),
            PinSpec("2", 2.5, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0)]
    if with_peg_holes:
        pins.append(PinSpec("", 0.0, -2.0, 1.2, 1.2, pad_type="np_thru_hole", shape="circle", drill_mm=1.2))
    geometry = PackageGeometry(name="PEG_TEST", family="custom", body_length_mm=8.0, body_width_mm=6.0,
                               body_height_mm=5.0, pins=pins)
    prims = [Box(0, (-4.0, -3.0, 0.0), (4.0, 3.0, 5.0)),
             Cyl(0, 2, (0.0, 2.0, 0.0), peg_diameter / 2, -1.5, 0.0),
             Cyl(1, 2, (-2.5, 0.0, 0.0), 0.3, -3.0, 0.0),
             Cyl(2, 2, (2.5, 0.0, 0.0), 0.3, -3.0, 0.0)]
    return geometry, prims


def test_pegs_in_non_plated_holes_fit():
    """@brief A peg protruding into a drilled non-plated hole is allowed: one placement, the peg's side fixed."""
    geometry, prims = peg_part(with_peg_holes=True)
    result = va.align(read(prims), va.targets_from_package(geometry))
    assert result.status == va.STATUS_ALIGNED, result
    assert result.candidates[0].quarter_turns == 0


def test_pegs_without_holes_do_not_fit():
    """@brief The same model on a footprint without the peg hole: the peg protrudes with no hole, nothing fits."""
    geometry, prims = peg_part(with_peg_holes=False)
    result = va.align(read(prims), va.targets_from_package(geometry))
    assert result.status == va.STATUS_NO_FIT
    assert result.transform is None
    assert any(v.kind == va.V_NO_HOLE for v in result.best.violations)


def _two_peg_holes(drill):
    """@brief The peg footprint with a non-plated hole on each side, so 0 and 180 degrees both meet a hole."""
    geometry, _prims = peg_part(with_peg_holes=False)
    holes = [PinSpec("", 0.0, y, drill, drill, pad_type="np_thru_hole", shape="circle", drill_mm=drill)
             for y in (-2.0, 2.0)]
    return PackageGeometry(name="PEG_TEST", family="custom", body_length_mm=8.0, body_width_mm=6.0,
                           body_height_mm=5.0, pins=[*geometry.pins, *holes])


def test_a_peg_too_large_for_its_hole_does_not_fit():
    """@brief A 1.1 mm peg enters 1.2 mm holes; holes of 1.05 mm, smaller than the peg, refuse every placement."""
    _geometry, prims = peg_part(with_peg_holes=True, peg_diameter=1.1)
    fits = va.align(read(prims), va.targets_from_package(_two_peg_holes(1.2)))
    # One peg, a hole on each side: 0 and 180 degrees both fit.
    assert fits.status == va.STATUS_AMBIGUOUS
    result = va.align(read(prims), va.targets_from_package(_two_peg_holes(1.05)))
    assert result.status == va.STATUS_NO_FIT
    assert any(v.kind == va.V_TOO_LARGE for v in result.best.violations)


def test_a_peg_larger_than_every_hole_on_bare_board_is_reported_as_a_contact():
    """@brief DECLARED LIMIT: the part then rests on the peg; the contact and its height under the body are reported."""
    geometry, prims = peg_part(with_peg_holes=False, peg_diameter=1.5)
    result = va.align(read(prims), va.targets_from_package(geometry))
    candidate = result.candidates[0] if result.candidates else result.best
    assert candidate.rests_on and candidate.rests_on[0] == pytest.approx((0.0, 2.0) if candidate.quarter_turns == 0
                                                                          else (0.0, -2.0), abs=1e-6)
    assert candidate.body_gap_mm == pytest.approx(1.5, abs=0.3)


def scalene_geometry():
    """@brief Three SMD pads on a scalene triangle: its mirror image is no rotation of it."""
    pins = [PinSpec("1", 0.0, 0.0, 0.6, 0.6, shape="rect"), PinSpec("2", 2.0, 0.0, 0.6, 0.6, shape="rect"),
            PinSpec("3", 0.0, -1.4, 0.6, 0.6, shape="rect")]
    return PackageGeometry(name="SCALENE_TEST", family="custom", body_length_mm=3.0, body_width_mm=2.5,
                           body_height_mm=1.0, pins=pins)


def scalene_model():
    """@brief Feet on z = 0 under the three pads, a body on a standoff."""
    prims = [Box(0, (-0.5, -0.5, 0.2), (2.5, 1.9, 1.0))]
    for solid, (x, y) in enumerate(((0.0, 0.0), (2.0, 0.0), (0.0, 1.4)), start=1):
        prims.append(Box(solid, (x - 0.2, y - 0.2, 0.0), (x + 0.2, y + 0.2, 0.2)))
    return prims


def test_a_mirrored_model_is_reported_never_applied():
    """@brief The unmirrored model fits; its mirror image fits only mirrored: reported as such, no transform."""
    targets = va.targets_from_package(scalene_geometry())
    assert va.align(read(scalene_model()), targets).status == va.STATUS_ALIGNED
    result = va.align(read(moved(scalene_model(), MIRROR_X)), targets, try_mirror=True)
    assert result.status == va.STATUS_MIRROR_ONLY and result.mirror_tried
    assert va.NOTE_MIRROR_NOT_TRIED not in result.notes
    assert result.transform is None and not result.candidates
    assert len(result.mirrored) == 1 and result.mirrored[0].mirrored
    assert result.mirrored[0].scale_xyz[0] < 0


def test_a_model_drawn_in_inches_gets_a_proposal_not_a_correction():
    """@brief Numbers 25.4 times too small (inches written as mm) fit only at 25.4: proposed, never applied.

    CONTRACT CHANGED (2026-11-21, review D4-1): the evidence used to be
    built with a ladder multiplied or divided by 25.4 that production never
    sent; it now carries exactly the depths `inspect_vendor_step` asks for
    by default (`production_read`), so the proposal in both directions is
    proved on what the child really computes.
    """
    declared = {"unit": "inch", "mm_per_unit": 25.4, "source": "context", "declarations": ["CONVERSION_BASED_UNIT('INCH')"]}
    small = moved(sot23_model(), tuple(tuple(v / 25.4 for v in row) for row in IDENTITY))
    result = va.align(production_read(small, declared=declared),
                      va.targets_from_package(sot23_geometry()), try_scales=True)
    assert result.status == va.STATUS_SCALE_PROPOSAL and result.scales_tried
    assert result.proposed_scale == pytest.approx(25.4)
    assert result.transform is None and not result.candidates
    assert result.declared_unit.unit == "inch"
    large = moved(sot23_model(), tuple(tuple(v * 25.4 for v in row) for row in IDENTITY))
    result = va.align(production_read(large), va.targets_from_package(sot23_geometry()), try_scales=True)
    assert result.status == va.STATUS_SCALE_PROPOSAL
    assert result.proposed_scale == pytest.approx(1 / 25.4)


def qfn_geometry():
    """@brief A QFN-like part, three pads on the left, two on the right (middle left out), an exposed pad."""
    pins = [PinSpec("1", -1.4, -0.5, 0.8, 0.3, shape="rect"), PinSpec("2", -1.4, 0.0, 0.8, 0.3, shape="rect"),
            PinSpec("3", -1.4, 0.5, 0.8, 0.3, shape="rect"), PinSpec("4", 1.4, 0.5, 0.8, 0.3, shape="rect"),
            PinSpec("5", 1.4, -0.5, 0.8, 0.3, shape="rect"), PinSpec("6", 0.0, 0.0, 1.4, 1.4, shape="rect")]
    return PackageGeometry(name="QFN_TEST", family="qfn", body_length_mm=3.0, body_width_mm=3.0,
                           body_height_mm=0.9, pins=pins)


def qfn_fused_model():
    """@brief Body, terminals and exposed pad in ONE solid, all bottoms on z = 0 (fused in every section)."""
    prims = [Box(0, (-1.5, -1.5, 0.0), (1.5, 1.5, 0.9)), Box(0, (-0.6, -0.6, 0.0), (0.6, 0.6, 0.2))]
    for x, y in ((-1.25, 0.5), (-1.25, 0.0), (-1.25, -0.5), (1.25, -0.5), (1.25, 0.5)):
        prims.append(Box(0, (x - 0.25, y - 0.125, 0.0), (x + 0.25, y + 0.125, 0.2)))
    return prims


def test_fused_terminals_are_found_through_their_faces():
    """@brief Every section is one region (body), but the bottom faces separate terminals and exposed pad."""
    result = va.align(read(qfn_fused_model()), va.targets_from_package(qfn_geometry()))
    assert result.status == va.STATUS_ALIGNED
    assert result.candidates[0].lead_source == "faces"
    assert {p.number for p in result.candidates[0].pins if p.status == "ok"} == {"1", "2", "3", "4", "5", "6"}


def test_fused_terminals_without_faces_do_not_fit():
    """@brief The same model with no face evidence: sections alone cannot separate fused terminals."""
    result = va.align(read(qfn_fused_model(), faces=False), va.targets_from_package(qfn_geometry()))
    assert result.status == va.STATUS_NO_FIT
    assert any(v.kind == va.V_MISSING for v in result.best.violations)


def test_an_extra_terminal_is_not_a_body_contact():
    """@brief A sixth terminal (where the footprint has no pad) is congruent to the matched ones: invalid."""
    prims = qfn_fused_model() + [Box(0, (1.0, -0.125, 0.0), (1.5, 0.125, 0.2))]
    result = va.align(read(prims), va.targets_from_package(qfn_geometry()))
    assert result.status == va.STATUS_NO_FIT
    assert any(v.kind == va.V_UNMATCHED for v in result.best.violations)


def test_moved_anchor_targets_give_the_same_placement():
    """@brief Targets read from the file of a moved anchor, with its model offset, give the package's placement."""
    from kicadgen.generators.package import build_package
    from kicadgen.services.kicad_library import model_offset_for_anchor
    geometry = sot23_geometry()
    footprint = build_package(geometry)
    footprint.shift_origin(1.7, -0.6)
    from_file = va.targets_from_footprint_text(footprint.render(), model_offset_for_anchor(1.7, -0.6))
    from_package = va.targets_from_package(geometry)
    for a, b in zip(from_file.pads, from_package.pads):
        assert a.centre == pytest.approx(b.centre, abs=1e-9)
    ev = read(moved(sot23_model(), RZ90, (5.0, -3.0, 2.0)))
    first, second = va.align(ev, from_file), va.align(ev, from_package)
    assert first.status == second.status == va.STATUS_ALIGNED
    for row_a, row_b in zip(first.transform, second.transform):
        assert row_a == pytest.approx(row_b, abs=1e-9)


# ── Search: pruning, optional searches, cancellation (review 2026-11-19, M2) ─

ROTATIONS = (IDENTITY, RZ90, _transpose(va.UP_ROTATIONS["+Y"]), _transpose(va.UP_ROTATIONS["-X"]),
             _transpose(va.UP_ROTATIONS["-Z"]))


def random_case(seed):
    """@brief A random footprint (SMD or THT pads on a lattice) and a model built from it, perturbed or not.

    The model may match exactly, be jittered within its pads, be drawn at
    another pitch, miss a terminal, carry an extra one, be mirrored, and is
    turned into a random VENDOR frame: every status of `align` appears
    over a few dozen seeds.
    """
    import random
    rng = random.Random(seed)
    tht = rng.random() < 0.4
    pitch = rng.choice([0.8, 1.27, 2.54])
    cols, rows = rng.randint(3, 4), rng.randint(1, 3)
    lattice = [(c * pitch, r * pitch) for c in range(cols) for r in range(rows)]
    places = rng.sample(lattice, rng.randint(3, min(8, len(lattice))))
    pins = []
    for number, (x, y) in enumerate(places, start=1):
        if tht:
            drill = round(rng.uniform(0.35, 0.6) * pitch, 2)
            pins.append(PinSpec(str(number), x, y, drill + 0.3, drill + 0.3, pad_type="thru_hole", shape="circle",
                                drill_mm=drill))
        else:
            pins.append(PinSpec(str(number), x, y, round(rng.uniform(0.4, 0.8) * pitch, 2),
                                round(rng.uniform(0.4, 0.8) * pitch, 2), shape="rect"))
    xs, ys = [p[0] for p in places], [p[1] for p in places]
    geometry = PackageGeometry(name="RANDOM_TEST", family="custom", body_length_mm=max(xs) - min(xs) + 2,
                               body_width_mm=max(ys) - min(ys) + 2, body_height_mm=1.0, pins=pins)
    model_pitch = rng.choice([1.0, 1.0, 1.0, 1.15])
    jitter = rng.choice([0.0, 0.0, 0.05])
    feet = [(x * model_pitch + rng.uniform(-jitter, jitter), -y * model_pitch + rng.uniform(-jitter, jitter))
            for x, y in places]
    if rng.random() < 0.2:
        feet.pop(rng.randrange(len(feet)))
    if rng.random() < 0.2:
        feet.append((max(xs) + pitch, -min(ys)))
    mx, my = [f[0] for f in feet], [f[1] for f in feet]
    lo_x, hi_x, lo_y, hi_y = min(mx) - 0.6, max(mx) + 0.6, min(my) - 0.6, max(my) + 0.6
    if tht:
        prims = [Box(0, (lo_x, lo_y, 0.0), (hi_x, hi_y, 2.0))]
        radius = rng.choice([0.12, 0.15, 0.2]) * pitch
        prims += [Cyl(i, 2, (x, y, 0.0), radius, -2.5, 0.0) for i, (x, y) in enumerate(feet, start=1)]
    else:
        prims = [Box(0, (lo_x, lo_y, 0.15), (hi_x, hi_y, 1.0))]
        half = 0.12 * pitch
        prims += [Box(i, (x - half, y - half, 0.0), (x + half, y + half, 0.15)) for i, (x, y) in enumerate(feet, start=1)]
    if rng.random() < 0.15:
        prims = moved(prims, MIRROR_X)
    prims = moved(prims, rng.choice(ROTATIONS), (rng.uniform(-5, 5), rng.uniform(-5, 5), rng.uniform(-2, 2)))
    return read(prims), va.targets_from_package(geometry)


def test_the_pruned_search_finds_what_the_exhaustive_one_finds(monkeypatch):
    """@brief Seeded random parts: pruned and exhaustive searches return EQUAL results (status, every placement,
    the best invalid one, mirror and scale findings), while the pruned one judges fewer poses."""
    calls = {"count": 0}
    evaluate = va._evaluate

    def counted(*args):
        calls["count"] += 1
        return evaluate(*args)

    monkeypatch.setattr(va, "_evaluate", counted)
    statuses, judged = set(), {True: 0, False: 0}
    for seed in range(40):
        evidence, targets = random_case(seed)
        extra = dict(try_mirror=True, try_scales=True) if seed % 3 == 0 else {}
        results = {}
        for exhaustive in (True, False):
            calls["count"] = 0
            results[exhaustive] = va.align(evidence, targets, exhaustive=exhaustive, **extra)
            judged[exhaustive] += calls["count"]
        assert results[False] == results[True], seed
        statuses.add(results[True].status)
    # Not vacuous: the seeds reach every main status, and pruning did prune.
    assert {va.STATUS_ALIGNED, va.STATUS_AMBIGUOUS, va.STATUS_NO_FIT} <= statuses, statuses
    assert judged[False] < judged[True], judged


def test_mirror_and_scales_are_searched_only_when_asked():
    """@brief By default a mirrored model is NO_FIT with both «not tried» notes; asked, it is MIRROR_ONLY."""
    targets = va.targets_from_package(scalene_geometry())
    evidence = read(moved(scalene_model(), MIRROR_X))
    default = va.align(evidence, targets)
    assert default.status == va.STATUS_NO_FIT and default.best is not None and not default.mirrored
    assert va.NOTE_MIRROR_NOT_TRIED in default.notes and va.NOTE_SCALES_NOT_TRIED in default.notes
    assert not default.mirror_tried and not default.scales_tried
    asked = va.align(evidence, targets, try_mirror=True, try_scales=True)
    assert asked.status == va.STATUS_MIRROR_ONLY and asked.mirror_tried and asked.scales_tried
    assert va.NOTE_MIRROR_NOT_TRIED not in asked.notes and va.NOTE_SCALES_NOT_TRIED not in asked.notes
    # A model that fits needs no optional search: no note either way.
    fits = va.align(read(scalene_model()), targets)
    assert fits.status == va.STATUS_ALIGNED and not fits.notes


def test_should_stop_cancels_the_search_and_false_changes_nothing():
    """@brief True stops with AlignmentCancelled (by type) after few checks; a never-true callback gives the same result."""
    targets = va.targets_from_package(sot23_geometry())
    evidence = read(moved(sot23_model(), RZ90, (5.0, -3.0, 2.0)))
    asked = []

    def stop_at_third():
        asked.append(1)
        return len(asked) >= 3

    with pytest.raises(va.AlignmentCancelled):
        va.align(evidence, targets, should_stop=stop_at_third)
    assert len(asked) == 3
    assert not issubclass(va.AlignmentCancelled, ValueError)
    calls = []
    kept = va.align(evidence, targets, should_stop=lambda: calls.append(1) or False)
    assert kept == va.align(evidence, targets) and kept.status == va.STATUS_ALIGNED
    # Checked per frame (24) and per hypothesis, so more often than the frames.
    assert len(calls) > 24


def test_no_numbered_pad_gives_no_fit_with_a_note():
    """@brief A footprint of mechanical holes only has nothing to match."""
    targets = va.AlignmentTargets(pads=tuple(p for p in va.targets_from_package(peg_part(True)[0]).pads
                                             if p.pad_type == "np_thru_hole"))
    result = va.align(read(sot23_model()), targets)
    assert result.status == va.STATUS_NO_FIT and va.NOTE_NO_NUMBERED_PADS in result.notes
