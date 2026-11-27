"""@brief Align a manufacturer's STEP model with the footprint's pads, from geometric evidence only.

Item 26 of the plan in HANDOFF.md («PIANO VOCE 26», work package WP1). Pure
Python: no FreeCAD, no Qt, no VTK. A FreeCAD child (WP3, not written yet)
opens the STEP and writes the EVIDENCE described below; this module reads it,
finds where the model's terminals are, and tells whether exactly one proper
placement puts one terminal on every pad.

Frames and units
----------------
- VENDOR frame: the coordinates of the manufacturer's STEP as FreeCAD imports
  it (OpenCASCADE converts the declared unit to mm). Every evidence value is
  in this frame, mm, mm2, mm3.
- MODEL frame: the frame of the published STEP, the one KiCad references
  (`core.footprint_overlay`): mm, X right, Y up, Z up, z = 0 the board top,
  origin the generator's footprint origin (body centre). The targets (pads)
  are given in it; the alignment's matrix maps VENDOR points into it.

Transform convention (`transform_matrix`, the ONE definition)
-------------------------------------------------------------
M = T(offset) . Rz(rz) . Ry(ry) . Rx(rx) . S(scale), acting on column
vectors: a point is scaled first, then turned about X, then Y, then Z (each
right-handed, counter-clockwise seen from the positive axis), then moved.
Angles in degrees, offset in mm. The matrix is baked into the published STEP
(plan, «CUOCERE»); it is NOT written to the footprint's `(model (rotate))`,
whose sign convention is KiCad's own and is not claimed here.

Evidence schema (version 1, `VendorEvidence.to_json`)
-----------------------------------------------------
::

    {"kind": "kicadgen.vendor_step_evidence", "version": 1, "units": "mm",
     "source_sha256": "<hex of the STEP file>",
     "declared_unit": {"unit": "mm", "mm_per_unit": 1.0, "source": "context",
                       "declarations": ["SI_UNIT(.MILLI.,.METRE.)"]} | null,
     "extreme_band_mm": 0.01,
     "solids": [{"index": 0, "bbox_min": [x, y, z], "bbox_max": [x, y, z],
                 "volume_mm3": v, "valid": true, "label": "<STEP name>"}],
     "sections": [{"axis": "z", "end": "min", "depth_mm": 0.05,
                   "coordinate_mm": c,
                   "loops": [{"solid": 0, "centroid": [x, y, z], "area_mm2": a,
                              "bbox_min": [...], "bbox_max": [...],
                              "max_radius_mm": r}]}],
     "faces": [{"axis": "z", "end": "min", "solid": 0, "plane_mm": c,
                "normal": [0, 0, -1], "area_mm2": a, "centroid": [...],
                "bbox_min": [...], "bbox_max": [...]}],
     "planes": [{"axis": "z", "coordinate_mm": c, "normal_sign": -1,
                 "area_mm2": a}]}

What the child must produce:

- `solids`: every solid of the shape, its axis-aligned box, volume and
  OpenCASCADE validity (`Shape.isValid()`); `label` is information only and
  NEVER used by a decision (no rule keyed on names).
- `sections`: for EACH axis x, y, z and EACH end min, max, the section of the
  whole shape by the plane perpendicular to the axis at
  ``coordinate = model_min + depth`` (end "min") or ``model_max - depth``
  (end "max"), for every depth of `section_depths(extent, ladder,
  steps)`: the absolute depths the parent sends (`section_ladder`, the
  dense `DEFAULT_LADDER_MM` divided by every scale that may be searched)
  plus `LADDER_EXTENT_STEPS` levels spread over the model's whole extent
  along that axis (a lead longer than the dense part is still crossed),
  plus the levels the child adds by bisecting a step between two
  neighbouring levels down to the width the parent sends
  (`seating_resolution`), so the seating plane is found where no planar
  face marks it. Every
  connected region of a section is one loop: its centroid and box (VENDOR
  frame, zero extent along the axis), its area (outer boundary minus inner
  holes) and `max_radius_mm`, the largest distance from the centroid to its
  outer boundary (discretised edges are fine within 1 um). The model extremes
  are the union of the solids' boxes.
- `faces`: the planar faces perpendicular to an axis lying within
  `extreme_band_mm` of that axis' end, with their OUTWARD normal (pointing
  away from the material), plane coordinate, area, centroid and box.
- `planes`: every planar face perpendicular to an axis anywhere in the
  model, reduced to (axis, plane coordinate, outward normal sign, area): it
  lets the seating plane be read exactly between two ladder levels.

Algorithm (structural criteria, never names, never pin-1 marks on the body)
--------------------------------------------------------------------------
1. Candidate rotations: the 24 proper rotations (6 «up» directions of the
   VENDOR frame that may become +Z, times 4 quarter turns), the in-plane
   angle being ``orientation_deg + k * 90`` (the footprint's declared package
   orientation). Mirrors are never candidates.
2. Terminals, per up direction, walking the section ladder from the bottom:
   - The SEATING level is the first level holding a region that fits through
     no hole of the footprint; every region below it protrudes and, at a
     candidate pose, must sit in a hole it fits through (a plated pad's hole
     or a non-plated hole: pegs) -- or on a surface pad, for a terminal that
     reaches the seating plane before the body does. A protrusion with no
     hole, a region too large for its hole (press-fit pads excepted) or two
     regions in one hole make the pose invalid.
   - Through-hole pads: the regions of the last level below the seating
     level; each plated pad (island) holds exactly one.
   - Surface pads: the regions of the seating level, or, when nothing
     protrudes, the planar faces on the lowest plane (the «face path», which
     separates terminals fused with the body into one solid) as an
     alternative to the lowest section. A region covering the centres of two
     or more pads is the body, not a terminal; an exposed pad's large face
     is matched to the large pad like any other. Each surface island holds
     exactly one region; a leftover region of the same section as the
     matched terminals is an unmatched terminal (invalid), any other
     leftover is a body contact resting on the board (reported).
3. Translation hypotheses: the leftmost (and lowest) terminal paired with
   every pad that can hold it (a band derived from the pad reaches), then a
   least-squares refinement on the pairs the pose produced; z puts the
   seating plane at 0. A hypothesis that provably cannot give a valid
   placement nor beat the best one found is skipped before it is judged
   (exact pruning, `_Reach`: same result as judging everything).
4. Decision: exactly one valid placement -> `STATUS_ALIGNED` when its
   seating plane is exact (a planar face, the model's bottom, or a step
   bisected by the child to `SEATING_RESOLUTION_MM`), else
   `STATUS_SEATING_UNCONFIRMED` (no transform: the height is confirmed by
   the user, never baked from the ladder's resolution); none -> when
   the caller asks, the mirror is tried (`STATUS_MIRROR_ONLY`, never
   applied), then the scales 25.4 and 1/25.4 (`STATUS_SCALE_PROPOSAL`,
   never applied), else `STATUS_NO_FIT` with the best candidate's per-pin
   table and a note for each search not asked; more than one ->
   `STATUS_AMBIGUOUS` with all of them (never picked). Whatever the
   status, a candidate whose seating plane is not exact carries no matrix
   and is not `bakeable` until the user confirms its height
   (`confirm_seating`, review D5-M1). The search can be
   stopped (`should_stop`, `AlignmentCancelled`).

Known limits (declared, see the report of the work package):
- A peg larger than every hole of the footprint is read as part of the
  seating level, and the seating plane is put at its tip. Over an EMPTY
  hole it is refused (too large for the hole); on bare board it is a body
  contact the part rests on: listed in `Candidate.rests_on` with
  `Candidate.body_gap_mm`, the height up to the body, but it does not
  invalidate the pose. Telling a long peg from a short standoff needs a
  fact the evidence does not hold (the designed seating plane): to be
  asked of the user, not guessed.
- Leftover regions at the seating level are told apart from extra terminals
  only by being congruent to the matched ones (`TWIN_*`, a declared
  heuristic).
- The ladder is a resolution: beyond its dense part two levels are up to
  1/`LADDER_EXTENT_STEPS` of the extent apart, so a body thinner than that
  share along the up axis may fall between two levels (the seating plane
  is then not found and the pose is refused, never invented).
- The seating plane between two levels is refined only where the child
  sees a step it can bisect without knowing the holes: the region count
  changes, or the regions are constant on both sides of the change (a
  prismatic lead meeting a wider shoulder). A body whose bottom is curved
  or drafted AND keeps the count of regions is not bisected: its pose is
  `STATUS_SEATING_UNCONFIRMED`, with the bracket's width.
- The search tries the leftmost and lowest terminals centred on their pads,
  then a least-squares refinement; a terminal set whose offsets from the pad
  centres differ by more than the pads allow is not found.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Optional

from ..core.footprint_overlay import (FootprintOverlay, OverlayHole, overlay_from_footprint_text,
                                      overlay_from_package, point_in_polygon)
from ..services.messages import tx

EVIDENCE_KIND = "kicadgen.vendor_step_evidence"
EVIDENCE_VERSION = 1
AXES = ("x", "y", "z")
ENDS = ("min", "max")

#: DENSE part of the section ladder, mm of the MODEL frame at scale 1, from
#: each end of each axis: fine near the end (terminal tips and contact
#: faces), coarser higher up. It is NOT the whole ladder: `section_ladder`
#: divides it by every scale that may be searched and `section_depths`
#: adds levels spread over the model's whole extent, so a lead longer than
#: its last value is still crossed (a TO-220's leads are about 13 mm).
DEFAULT_LADDER_MM = (0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0,
                     6.0, 8.0)

#: Levels spread evenly over the model's extent along an axis, besides the
#: dense part: ``extent * i / LADDER_EXTENT_STEPS`` for i = 1 .. steps - 1.
#: Beyond the dense part two levels are never farther apart than 1/16 of the
#: extent (about 1.8 mm on a 29 mm TO-220), so a body whose thickness along
#: the axis exceeds that share is crossed wherever it starts. Chosen as a
#: resolution against FreeCAD's time, not tuned on a part: body sections
#: cost up to 0.35 s each (measured 2026-11-21 on KiCad 10's DIP-8), and 32
#: steps doubled an inspection (31 s -> 67 s). The exact seating plane comes
#: from `planes` when a flat face lies there, or from the levels the child
#: adds by bisecting a step (`SEATING_RESOLUTION_MM`); otherwise the
#: candidate says `seating_exact` False and nothing is baked.
LADDER_EXTENT_STEPS = 16

#: Scales proposed (never applied) when the model fits only after one of
#: them: a model drawn in inches but declared in mm, or the reverse.
SCALE_PROPOSALS = (25.4, 1.0 / 25.4)

#: Width, MODEL mm, of the bracket within which the seating plane counts as
#: found when no planar face lies there: the FreeCAD child bisects two
#: neighbouring levels whose regions change by a step (`seating_resolution`)
#: down to this width. A resolution of the reading, of the order of the
#: tolerances a STEP model is drawn to, not a value tuned on a part; a pose
#: whose seating is known only to a wider bracket is never baked
#: (`STATUS_SEATING_UNCONFIRMED`).
SEATING_RESOLUTION_MM = 0.01


def seating_resolution(scales: Iterable[float] = (1.0,) + SCALE_PROPOSALS,
                       resolution_mm: float = SEATING_RESOLUTION_MM) -> float:
    """@brief The bisection width, VENDOR units, that gives `resolution_mm` MODEL mm at every scale searched.

    A model searched at scale ``s`` reads a VENDOR width ``w`` as ``w * s``
    MODEL mm: the child must bisect down to ``resolution_mm / s`` for the
    largest ``s`` above 1 (the rule of `section_ladder`); smaller scales are
    then resolved more finely still.

    @param scales Every scale the alignment may search.
    @param resolution_mm The width wanted in MODEL mm (`SEATING_RESOLUTION_MM`).
    @return ``resolution_mm / max(max(scales), 1)``.
    @throws ValueError When a scale or the width is not a finite positive number.
    """
    width = float(resolution_mm)
    if not math.isfinite(width) or width <= 0:
        raise ValueError(f"resolution {resolution_mm!r}")
    largest = 1.0
    for scale in scales:
        scale = float(scale)
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(f"scale {scale!r}")
        largest = max(largest, scale)
    return width / largest


def targets_have_holes(targets: "AlignmentTargets") -> bool:
    """@brief Whether the footprint has a drilled pad the alignment reads (plated, unplated or slot).

    The same pads `_Index` keeps (copper on the back side only is left out):
    without any hole the seating level is the model's bottom (`_Frame`, k = 0),
    no ladder level above it decides anything and a step between two levels is
    never looked for.

    @param targets The footprint's pads (`targets_from_*`).
    @return True when at least one kept pad has a hole.
    """
    return any(pad.hole is not None for pad in _front_pads(targets))


def seating_resolution_for(targets: Optional["AlignmentTargets"], *, scale_search: bool = False,
                           resolution_mm: float = SEATING_RESOLUTION_MM) -> float:
    """@brief The bisection width, VENDOR mm, an inspection should send for this footprint.

    Review D5-L1 (2026-11-21): the bisection cost +30-120 % of an inspection
    on every footprint, also where none of its levels can be read.

    @param targets The footprint's pads; None when not known yet (then the
        bisection runs, since holes cannot be ruled out).
    @param scale_search Whether the alignment will ALSO search the scales
        25.4 and 1/25.4 (`align(try_scales=True)`). False: the width gives
        `resolution_mm` at scale 1 only; a scaled placement is then read at
        25.4 times that width and is reported with its seating not exact --
        harmless, since a scale proposal is never applied by `align`.
    @param resolution_mm The width wanted in MODEL mm (`SEATING_RESOLUTION_MM`).
    @return 0 (no bisection) when the footprint has no hole
        (`targets_have_holes`): the seating plane is the model's bottom and
        exact without it; the price is that `Candidate.body_gap_mm`, a value
        only shown to the user, is read at the ladder's resolution. Otherwise
        `seating_resolution` over (1,) or (1,) + `SCALE_PROPOSALS`.
    @throws ValueError When the width is not a finite positive number.
    """
    if targets is not None and not targets_have_holes(targets):
        return 0.0
    return seating_resolution((1.0,) + SCALE_PROPOSALS if scale_search else (1.0,), resolution_mm)


def section_ladder(scales: Iterable[float] = (1.0,) + SCALE_PROPOSALS,
                   dense_mm: Iterable[float] = DEFAULT_LADDER_MM) -> tuple:
    """@brief The absolute section depths, VENDOR units, that make the dense ladder hold at every scale searched.

    A model searched at scale ``s`` reads a VENDOR depth ``d`` as ``d * s``
    MODEL mm. For ``s > 1`` (a model drawn 25.4 times too small) the dense
    depths must be ``dense_mm / s`` in the VENDOR frame, or its first level
    would lie 0.02 * 25.4 = 0.5 MODEL mm above the end and cut a small
    part's body instead of its terminals. For ``s <= 1`` the dense depths
    themselves already resolve the end at least as finely in MODEL mm
    (``dense_mm * s``), and what lies beyond them -- the leads of a model
    25.4 times too large, which the old fixed ladder never crossed -- is
    reached by the levels spread over the extent (`section_depths`), which
    do not depend on the scale; adding ``dense_mm / s`` there would only
    multiply the FreeCAD sections (each costs about 0.1 s).

    @param scales Every scale the alignment may search (1, plus the scales
        of `SCALE_PROPOSALS` when a proposal may be made).
    @param dense_mm The dense depths in MODEL mm (`DEFAULT_LADDER_MM`).
    @return Sorted distinct positive depths, VENDOR units (mm as imported):
        ``dense_mm / max(s, 1)`` for every scale s.
    @throws ValueError When a scale or depth is not a finite positive number.
    """
    found = set()
    for scale in scales:
        scale = float(scale)
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(f"scale {scale!r}")
        for depth in dense_mm:
            depth = float(depth)
            if not math.isfinite(depth) or depth <= 0:
                raise ValueError(f"depth {depth!r}")
            found.add(depth / max(scale, 1.0))
    return tuple(sorted(found))


def section_depths(extent_mm: float, ladder_mm: Iterable[float], extent_steps: int = LADDER_EXTENT_STEPS) -> tuple:
    """@brief The depths of the sections along one axis of a model: the ladder plus levels over the whole extent.

    The FreeCAD child (`freecad_vendor_step._section_depths`) applies this
    same formula, which it cannot import; a test compares the two.

    @param extent_mm The model's extent along the axis, VENDOR units.
    @param ladder_mm Absolute depths (`section_ladder`).
    @param extent_steps Number of equal parts of the extent whose inner
        boundaries are levels too (`LADDER_EXTENT_STEPS`); 0 or 1: none.
    @return Sorted depths strictly inside (0, extent): the ladder's values
        below the extent and ``extent * i / extent_steps``; values closer
        than 1e-9 of the extent to each other are one level.
    """
    extent = float(extent_mm)
    if not math.isfinite(extent) or extent <= 0:
        return ()
    values = [float(d) for d in ladder_mm if 0 < float(d) < extent]
    steps = int(extent_steps or 0)
    values += [extent * i / steps for i in range(1, steps)] if steps > 1 else []
    out = []
    for value in sorted(values):
        if not out or value - out[-1] > 1e-9 * extent:
            out.append(value)
    return tuple(out)

#: The six VENDOR directions that may become +Z (MODEL up), each with the
#: proper rotation that maps it there. Rows of the 3x3 matrix.
UP_ROTATIONS = {
    "+Z": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "-Z": ((1, 0, 0), (0, -1, 0), (0, 0, -1)),
    "+Y": ((1, 0, 0), (0, 0, -1), (0, 1, 0)),
    "-Y": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "+X": ((0, 0, -1), (0, 1, 0), (1, 0, 0)),
    "-X": ((0, 0, 1), (0, 1, 0), (-1, 0, 0)),
}

#: Float noise only, mm: a terminal exactly as large as its hole fits.
FIT_EPS_MM = 1e-6
#: Two valid placements with the same rotation whose translations differ by
#: less than this, mm, are one placement.
SAME_TRANSLATION_MM = 0.01
#: DECLARED HEURISTIC: a leftover region is an unmatched terminal when its
#: two sides and area are within this share (or TWIN_ABS_MM) of a matched
#: terminal's. Tuned on no part: it states «same section as the terminals».
TWIN_REL = 0.10
TWIN_ABS_MM = 0.02

STATUS_ALIGNED = "aligned"
STATUS_NO_FIT = "no_fit"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_MIRROR_ONLY = "mirror_only"
STATUS_SCALE_PROPOSAL = "scale_proposal"
#: Exactly one valid placement, but its seating plane is known only to the
#: ladder's resolution (no planar face, no step bisected down to
#: `SEATING_RESOLUTION_MM`): nothing is baked, the user confirms the height
#: (`Candidate.seating_bracket_mm` says how wide the doubt is).
STATUS_SEATING_UNCONFIRMED = "seating_unconfirmed"

V_NO_HOLE = "protrusion_without_hole"
V_TOO_LARGE = "lead_too_large_for_hole"
V_TWO_IN_HOLE = "two_leads_in_one_hole"
V_SEVERAL = "several_leads_on_pad"
V_MISSING = "pad_without_lead"
V_UNMATCHED = "unmatched_terminal"
V_NO_SEATING = "seating_plane_not_found"

NOTE_NO_NUMBERED_PADS = "no_numbered_pads"
NOTE_BACK_SIDE_PADS_IGNORED = "back_side_pads_ignored"
NOTE_INVALID_SOLIDS = "invalid_solids"
NOTE_RESTS_ON_CONTACTS = "rests_on_contacts"
#: Nothing proper fits and the mirror image was not searched (`align(try_mirror=True)` asks for it).
NOTE_MIRROR_NOT_TRIED = "mirror_not_tried"
#: Nothing proper fits and the scales 25.4 and 1/25.4 were not searched (`align(try_scales=True)`).
NOTE_SCALES_NOT_TRIED = "scales_not_tried"
#: The one valid placement's seating plane lies somewhere in a bracket wider
#: than `SEATING_RESOLUTION_MM` (`STATUS_SEATING_UNCONFIRMED`).
NOTE_SEATING_NOT_EXACT = "seating_not_exact"


class EvidenceError(ValueError):
    """@brief Evidence that does not follow the schema; nothing is aligned from it."""


class AlignmentCancelled(Exception):
    """@brief The alignment stopped because the caller's `should_stop` asked for it; nothing was decided.

    @note Recognised by its type, never by its text (translated). Not a
        ValueError: an interruption is not malformed input. A caller in the
        3D pipeline reports it like `step_generator.Cad3DCancelled`.
    """


def _bad(path: str) -> EvidenceError:
    """The error for a value out of the evidence contract at `path` (a JSON path, not translated)."""
    return EvidenceError(tx("Prove del modello STEP non valide: {field}.", field=path))


def _num(value, path, *, positive=False, nonneg=False) -> float:
    """A finite real number (bool refused) from the evidence."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad(path)
    try:
        # JSON integers are unbounded: one beyond the float range is refused,
        # never let through as OverflowError.
        value = float(value)
    except OverflowError as exc:
        raise _bad(path) from exc
    if not math.isfinite(value) or (positive and value <= 0) or (nonneg and value < 0):
        raise _bad(path)
    return value


def _array(value, path) -> list:
    """A JSON array of the evidence: missing (None) is empty; any other non-array value is refused.

    Checked before iterating, so a number, a boolean, a text or an object in
    place of an array raises EvidenceError, never TypeError, and is never
    read character by character or key by key.
    """
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise _bad(path)
    return list(value)


def _vec3(value, path) -> tuple:
    """Three finite numbers from the evidence."""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise _bad(path)
    return tuple(_num(v, f"{path}[{i}]") for i, v in enumerate(value))


def _box(data, path) -> tuple:
    """(bbox_min, bbox_max) of an evidence record, min <= max on each axis."""
    low, high = _vec3(data.get("bbox_min"), path + ".bbox_min"), _vec3(data.get("bbox_max"), path + ".bbox_max")
    if any(a > b for a, b in zip(low, high)):
        raise _bad(path + ".bbox")
    return low, high


def _choice(value, allowed, path) -> str:
    """A string among `allowed`."""
    if not isinstance(value, str) or value not in allowed:
        raise _bad(path)
    return value


# ── Declared unit ──────────────────────────────────────────────────────────

#: mm per unit of the SI prefixes a STEP length unit may carry ("$" = none: metre).
_SI_PREFIX_MM = {"$": 1000.0, ".KILO.": 1e6, ".DECI.": 100.0, ".CENTI.": 10.0, ".MILLI.": 1.0,
                 ".MICRO.": 1e-3, ".NANO.": 1e-6}
_SI_NAMES = {1000.0: "m", 1e6: "km", 100.0: "dm", 10.0: "cm", 1.0: "mm", 1e-3: "um", 1e-6: "nm"}
#: mm per unit of the named length units of CONVERSION_BASED_UNIT.
_CONVERSION_MM = {"INCH": 25.4, "FOOT": 304.8, "MIL": 0.0254, "THOU": 0.0254, "MILLIMETRE": 1.0,
                  "MILLIMETER": 1.0, "CENTIMETRE": 10.0, "CENTIMETER": 10.0, "METRE": 1000.0, "METER": 1000.0}
_SI_LENGTH = re.compile(r"SI_UNIT\s*\(\s*(\$|\.[A-Z]+\.)\s*,\s*\.METRE\.\s*\)", re.I)
_CONVERSION = re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'([^']*)'", re.I)
_CONTEXT = re.compile(r"GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(([^)]*)\)", re.I)


@dataclass(frozen=True)
class DeclaredUnit:
    """@brief The length unit a STEP file declares, as written; information, never a correction.

    @note `unit` is "mm", "inch", "m", ... , "unknown" (nothing found) or
        "mixed" (different declarations); `mm_per_unit` None for the last
        two. `source` is "context" (the units the geometric context assigns,
        GLOBAL_UNIT_ASSIGNED_CONTEXT), "fallback" (no context found: the
        unit entities of the file) or "none". OpenCASCADE converts a
        declared unit into mm on import: the evidence is in mm whatever is
        declared here; a model DRAWN in another unit than it declares is
        what `SCALE_PROPOSALS` detect.
    """

    unit: str
    mm_per_unit: Optional[float]
    source: str
    declarations: tuple = ()

    def to_json(self) -> dict:
        """@brief The JSON form of the declaration.

        @return {"unit", "mm_per_unit", "source", "declarations"}.
        """
        return {"unit": self.unit, "mm_per_unit": self.mm_per_unit, "source": self.source,
                "declarations": list(self.declarations)}

    @staticmethod
    def from_json(data) -> Optional["DeclaredUnit"]:
        """@brief Read a declaration back; None stays None.

        @param data The JSON form or None.
        @return The declaration, or None.
        @throws EvidenceError When the form is out of contract.
        """
        if data is None:
            return None
        if not isinstance(data, Mapping):
            raise _bad("declared_unit")
        unit, source = data.get("unit"), data.get("source")
        if not isinstance(unit, str) or not isinstance(source, str):
            raise _bad("declared_unit")
        factor = data.get("mm_per_unit")
        factor = None if factor is None else _num(factor, "declared_unit.mm_per_unit", positive=True)
        declarations = data.get("declarations", [])
        if not isinstance(declarations, list) or not all(isinstance(v, str) for v in declarations):
            raise _bad("declared_unit.declarations")
        return DeclaredUnit(unit, factor, source, tuple(declarations))


def _unit_of(entity: str) -> Optional[tuple]:
    """(name, mm per unit, matched text) of a LENGTH unit entity text, or None for another unit kind."""
    found = _CONVERSION.search(entity)
    if found:
        name = found.group(1).strip().upper()
        if name in _CONVERSION_MM:
            return ("inch" if name == "INCH" else name.lower(), _CONVERSION_MM[name], found.group(0) + ")")
        return None
    found = _SI_LENGTH.search(entity)
    if found:
        factor = _SI_PREFIX_MM.get(found.group(1).upper())
        if factor is not None:
            return (_SI_NAMES[factor], factor, found.group(0))
    return None


def declared_length_unit(step_text: str) -> DeclaredUnit:
    """@brief The length unit a STEP file declares (ISO 10303-21 text).

    @param step_text The STEP file's text, or its part up to the geometry
        (the unit entities come before it in every exporter seen).
    @return The declaration. The units the geometric context assigns
        (``GLOBAL_UNIT_ASSIGNED_CONTEXT((#a,#b,#c))``) are resolved through
        their entities, so an inch file -- whose CONVERSION_BASED_UNIT('INCH')
        refers to an SI millimetre for its factor -- reads «inch», not
        «mm». Without a context, every length unit entity of the file
        counts ("fallback").
    """
    text = str(step_text or "")
    found = []
    for context in _CONTEXT.finditer(text):
        for ref in re.findall(r"#(\d+)", context.group(1)):
            entity = re.search(r"#%s\s*=\s*(.*?);" % ref, text, re.S)
            unit = _unit_of(entity.group(1)) if entity else None
            if unit is not None:
                found.append(unit)
    source = "context"
    if not found:
        source = "fallback"
        conversions = [m for m in _CONVERSION.finditer(text) if m.group(1).strip().upper() in _CONVERSION_MM]
        if conversions:
            found = [_unit_of(m.group(0)) for m in conversions]
        else:
            found = [_unit_of(m.group(0)) for m in _SI_LENGTH.finditer(text)]
        found = [unit for unit in found if unit is not None]
    if not found:
        return DeclaredUnit("unknown", None, "none", ())
    names = {unit[0] for unit in found}
    declarations = tuple(dict.fromkeys(unit[2] for unit in found))
    if len(names) > 1:
        return DeclaredUnit("mixed", None, source, declarations)
    return DeclaredUnit(found[0][0], found[0][1], source, declarations)


# ── Evidence ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class SolidEvidence:
    """@brief One solid of the vendor shape: box (VENDOR frame, mm), volume (mm3), validity, label."""

    index: int
    bbox_min: tuple
    bbox_max: tuple
    volume_mm3: float
    valid: bool
    label: str = ""


@dataclass(frozen=True)
class SectionLoop:
    """@brief One connected region of a section: owning solid, centroid, area, box, largest radius (mm, mm2)."""

    solid: int
    centroid: tuple
    area_mm2: float
    bbox_min: tuple
    bbox_max: tuple
    max_radius_mm: float


@dataclass(frozen=True)
class Section:
    """@brief The section by the plane perpendicular to `axis` at `depth_mm` from its `end`.

    @note `coordinate_mm` is that plane's coordinate along the axis, VENDOR
        frame: model_min + depth (end "min") or model_max - depth ("max").
    """

    axis: str
    end: str
    depth_mm: float
    coordinate_mm: float
    loops: tuple


@dataclass(frozen=True)
class ExtremeFace:
    """@brief A planar face on the extreme plane of `axis` at `end`, with its outward unit normal."""

    axis: str
    end: str
    solid: int
    plane_mm: float
    normal: tuple
    area_mm2: float
    centroid: tuple
    bbox_min: tuple
    bbox_max: tuple


@dataclass(frozen=True)
class PlaneLevel:
    """@brief A planar face perpendicular to `axis`: plane coordinate (mm), outward normal sign (+1/-1), area (mm2)."""

    axis: str
    coordinate_mm: float
    normal_sign: int
    area_mm2: float


@dataclass(frozen=True)
class VendorEvidence:
    """@brief Everything the FreeCAD child measured on a vendor STEP (schema in the module text).

    @note Units mm, mm2, mm3; frame VENDOR. Built only through `from_json`
        (validated) or by a test; the matcher trusts what it receives.
    """

    solids: tuple
    sections: tuple
    faces: tuple = ()
    planes: tuple = ()
    declared_unit: Optional[DeclaredUnit] = None
    extreme_band_mm: float = 0.01
    source_sha256: str = ""
    version: int = EVIDENCE_VERSION

    def model_box(self) -> tuple:
        """@brief The union of the solids' boxes, VENDOR frame, mm.

        @return (min xyz, max xyz).
        @throws EvidenceError When the evidence holds no solid.
        """
        if not self.solids:
            raise _bad("solids")
        low = tuple(min(s.bbox_min[i] for s in self.solids) for i in range(3))
        high = tuple(max(s.bbox_max[i] for s in self.solids) for i in range(3))
        return low, high

    def to_json(self) -> dict:
        """@brief The JSON form of the evidence (schema version 1).

        @return A dict of lists, numbers and strings only.
        """
        def box(item):
            return {"bbox_min": list(item.bbox_min), "bbox_max": list(item.bbox_max)}

        return {
            "kind": EVIDENCE_KIND, "version": self.version, "units": "mm",
            "source_sha256": self.source_sha256,
            "declared_unit": None if self.declared_unit is None else self.declared_unit.to_json(),
            "extreme_band_mm": self.extreme_band_mm,
            "solids": [{"index": s.index, **box(s), "volume_mm3": s.volume_mm3, "valid": s.valid,
                        "label": s.label} for s in self.solids],
            "sections": [{"axis": c.axis, "end": c.end, "depth_mm": c.depth_mm, "coordinate_mm": c.coordinate_mm,
                          "loops": [{"solid": lp.solid, "centroid": list(lp.centroid), "area_mm2": lp.area_mm2,
                                     **box(lp), "max_radius_mm": lp.max_radius_mm} for lp in c.loops]}
                         for c in self.sections],
            "faces": [{"axis": f.axis, "end": f.end, "solid": f.solid, "plane_mm": f.plane_mm,
                       "normal": list(f.normal), "area_mm2": f.area_mm2, "centroid": list(f.centroid), **box(f)}
                      for f in self.faces],
            "planes": [{"axis": p.axis, "coordinate_mm": p.coordinate_mm, "normal_sign": p.normal_sign,
                        "area_mm2": p.area_mm2} for p in self.planes],
        }

    @staticmethod
    def from_json(data) -> "VendorEvidence":
        """@brief Read and validate evidence written by the FreeCAD child.

        @param data The JSON text or its parsed dict.
        @return The evidence.
        @throws EvidenceError When the kind, the version or any value is out
            of contract: unknown axis or end, a number that is not finite, a
            negative depth, a non-positive area, a box whose min exceeds its
            max, a solid index that does not exist, a normal that is not a
            unit vector along its axis, or a section plane that is not at
            its stated depth from the model's end. Every malformed input
            raises it, never another type: text that is not JSON (or nested
            too deep for the parser: RecursionError), a non-array where an
            array belongs (`"solids": 5`, `"faces": true`), an integer beyond
            the float range.
        """
        if isinstance(data, (str, bytes, bytearray)):
            try:
                data = json.loads(data)
            except (ValueError, RecursionError) as exc:
                # ValueError covers bad JSON, bad UTF-8 and over-long integer
                # literals; RecursionError a nesting deeper than the parser's
                # stack (a hostile or corrupted file, never the child's own).
                raise _bad("$") from exc
        if not isinstance(data, Mapping) or data.get("kind") != EVIDENCE_KIND:
            raise _bad("kind")
        if data.get("version") != EVIDENCE_VERSION or isinstance(data.get("version"), bool):
            raise _bad("version")
        if data.get("units", "mm") != "mm":
            raise _bad("units")
        solids = []
        for i, item in enumerate(_array(data.get("solids"), "solids")):
            path = f"solids[{i}]"
            if not isinstance(item, Mapping) or item.get("index") != i or not isinstance(item.get("valid"), bool):
                raise _bad(path)
            low, high = _box(item, path)
            label = item.get("label", "")
            if not isinstance(label, str):
                raise _bad(path + ".label")
            solids.append(SolidEvidence(i, low, high, _num(item.get("volume_mm3"), path + ".volume_mm3", nonneg=True),
                                        item["valid"], label))
        if not solids:
            raise _bad("solids")
        evidence = VendorEvidence(solids=tuple(solids), sections=())
        model_low, model_high = evidence.model_box()

        def solid_index(value, path):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < len(solids):
                raise _bad(path)
            return value

        sections = []
        for i, item in enumerate(_array(data.get("sections"), "sections")):
            path = f"sections[{i}]"
            if not isinstance(item, Mapping):
                raise _bad(path)
            axis = _choice(item.get("axis"), AXES, path + ".axis")
            end = _choice(item.get("end"), ENDS, path + ".end")
            depth = _num(item.get("depth_mm"), path + ".depth_mm", nonneg=True)
            coordinate = _num(item.get("coordinate_mm"), path + ".coordinate_mm")
            a = AXES.index(axis)
            expected = model_low[a] + depth if end == "min" else model_high[a] - depth
            if abs(coordinate - expected) > 1e-6 + 1e-9 * abs(expected):
                raise _bad(path + ".coordinate_mm")
            loops = []
            for j, loop in enumerate(_array(item.get("loops"), path + ".loops")):
                lpath = f"{path}.loops[{j}]"
                if not isinstance(loop, Mapping):
                    raise _bad(lpath)
                low, high = _box(loop, lpath)
                loops.append(SectionLoop(solid_index(loop.get("solid"), lpath + ".solid"),
                                         _vec3(loop.get("centroid"), lpath + ".centroid"),
                                         _num(loop.get("area_mm2"), lpath + ".area_mm2", positive=True),
                                         low, high,
                                         _num(loop.get("max_radius_mm"), lpath + ".max_radius_mm", positive=True)))
            sections.append(Section(axis, end, depth, coordinate, tuple(loops)))
        faces = []
        for i, item in enumerate(_array(data.get("faces"), "faces")):
            path = f"faces[{i}]"
            if not isinstance(item, Mapping):
                raise _bad(path)
            axis = _choice(item.get("axis"), AXES, path + ".axis")
            end = _choice(item.get("end"), ENDS, path + ".end")
            normal = _vec3(item.get("normal"), path + ".normal")
            a = AXES.index(axis)
            if abs(abs(normal[a]) - 1.0) > 1e-6 or any(abs(normal[b]) > 1e-6 for b in range(3) if b != a):
                raise _bad(path + ".normal")
            low, high = _box(item, path)
            faces.append(ExtremeFace(axis, end, solid_index(item.get("solid"), path + ".solid"),
                                     _num(item.get("plane_mm"), path + ".plane_mm"), normal,
                                     _num(item.get("area_mm2"), path + ".area_mm2", positive=True),
                                     _vec3(item.get("centroid"), path + ".centroid"), low, high))
        planes = []
        for i, item in enumerate(_array(data.get("planes"), "planes")):
            path = f"planes[{i}]"
            if not isinstance(item, Mapping) or item.get("normal_sign") not in (1, -1) \
                    or isinstance(item.get("normal_sign"), bool):
                raise _bad(path)
            planes.append(PlaneLevel(_choice(item.get("axis"), AXES, path + ".axis"),
                                     _num(item.get("coordinate_mm"), path + ".coordinate_mm"),
                                     int(item["normal_sign"]),
                                     _num(item.get("area_mm2"), path + ".area_mm2", positive=True)))
        band = _num(data.get("extreme_band_mm", 0.01), "extreme_band_mm", nonneg=True)
        sha = data.get("source_sha256", "")
        if not isinstance(sha, str):
            raise _bad("source_sha256")
        return VendorEvidence(solids=tuple(solids), sections=tuple(sections), faces=tuple(faces),
                              planes=tuple(planes), declared_unit=DeclaredUnit.from_json(data.get("declared_unit")),
                              extreme_band_mm=band, source_sha256=sha)


# ── Transform ──────────────────────────────────────────────────────────────

def _matmul(a, b) -> tuple:
    """Product of two square matrices given as row tuples."""
    n = len(a)
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(n)) for j in range(n)) for i in range(n))


def _rot_x(deg):
    """Right-handed rotation about X, 3x3."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))


def _rot_y(deg):
    """Right-handed rotation about Y, 3x3."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return ((c, 0.0, s), (0.0, 1.0, 0.0), (-s, 0.0, c))


def _rot_z(deg):
    """Right-handed rotation about Z, 3x3."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))


def _three(value, name, *, nonzero=False) -> tuple:
    """Three finite numbers (a single number repeated), else ValueError."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = (value, value, value)
    try:
        values = tuple(float(v) for v in value if not isinstance(v, bool))
    except (TypeError, ValueError) as exc:
        raise ValueError(tx("Trasformazione del modello STEP non valida: {field}.", field=name)) from exc
    if len(values) != 3 or len(tuple(value)) != 3 or not all(math.isfinite(v) for v in values) \
            or (nonzero and any(v == 0 for v in values)):
        raise ValueError(tx("Trasformazione del modello STEP non valida: {field}.", field=name))
    return values


def transform_matrix(offset=(0.0, 0.0, 0.0), rotate_deg=(0.0, 0.0, 0.0), scale=1.0) -> tuple:
    """@brief The 4x4 matrix T(offset) . Rz . Ry . Rx . S(scale) used for the preview AND the published file.

    @param offset (x, y, z) translation, mm, applied last.
    @param rotate_deg (rx, ry, rz), degrees, right-handed about the fixed
        X, then Y, then Z axes.
    @param scale One factor or (sx, sy, sz), applied first; a negative
        factor is a mirror (reported, never chosen by `align`).
    @return Four rows of four floats, acting on column vectors (x, y, z, 1).
    @throws ValueError When a value is not finite, a triple has another
        length, or a scale factor is 0.
    """
    tx_, ty_, tz_ = _three(offset, "offset")
    rx, ry, rz = _three(rotate_deg, "rotate_deg")
    sx, sy, sz = _three(scale, "scale", nonzero=True)
    rotation = _matmul(_rot_z(rz), _matmul(_rot_y(ry), _rot_x(rx)))
    linear = _matmul(rotation, ((sx, 0.0, 0.0), (0.0, sy, 0.0), (0.0, 0.0, sz)))
    return tuple(tuple(float(v) + 0.0 for v in row) + (t,) for row, t in zip(linear, (tx_, ty_, tz_))) \
        + ((0.0, 0.0, 0.0, 1.0),)


def apply_transform(matrix, points: Iterable) -> list:
    """@brief Apply a 4x4 matrix (as `transform_matrix` returns) to 3D points.

    @param matrix Four rows of four numbers.
    @param points Iterable of (x, y, z), mm.
    @return The moved points, list of (x, y, z), mm.
    """
    result = []
    for x, y, z in points:
        result.append(tuple(row[0] * x + row[1] * y + row[2] * z + row[3] for row in matrix[:3]))
    return result


def _normal_deg(angle: float) -> float:
    """An angle in degrees mapped to (-180, 180], without float noise or -0."""
    value = round(math.fmod(angle, 360.0), 9)
    if value <= -180.0:
        value += 360.0
    elif value > 180.0:
        value -= 360.0
    return value + 0.0


def rotation_to_euler_deg(rotation) -> tuple:
    """@brief The (rx, ry, rz), degrees, with Rz(rz) . Ry(ry) . Rx(rx) == `rotation`.

    @param rotation A proper rotation, 3x3 rows.
    @return Angles in (-180, 180]; at ry = +-90 (gimbal lock) rx is 0.
    """
    r = rotation
    sb = max(-1.0, min(1.0, -r[2][0]))
    ry = math.degrees(math.asin(sb))
    if math.sqrt(r[2][1] ** 2 + r[2][2] ** 2) > 1e-9:
        rx = math.degrees(math.atan2(r[2][1], r[2][2]))
        rz = math.degrees(math.atan2(r[1][0], r[0][0]))
    else:
        rx = 0.0
        rz = math.degrees(math.atan2(-r[0][1], r[1][1]))
    return (_normal_deg(rx), _normal_deg(ry), _normal_deg(rz))


# ── Targets ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class TargetPad:
    """@brief One pad the model's terminals are matched against, MODEL frame (mm, Y up).

    @note `centre` is the hole position (KiCad's `at`), `copper_centre` the
        copper's; `outlines` the copper polygons; `hole` None for a pad
        without a drill; `press_fit` exempts the pad from «the terminal
        fits through the hole» (`PinSpec.lead_fit`).
    """

    number: str
    pad_type: str
    side: str
    centre: tuple
    copper_centre: tuple
    outlines: tuple
    hole: Optional[OverlayHole]
    press_fit: bool = False


@dataclass(frozen=True)
class AlignmentTargets:
    """@brief The pads to match and the package's declared in-plane orientation (degrees, CCW seen from above)."""

    pads: tuple
    orientation_deg: float = 0.0


def targets_from_overlay(overlay: FootprintOverlay, orientation_deg: float = 0.0,
                         press_fit_numbers: Iterable = ()) -> AlignmentTargets:
    """@brief The alignment targets of a footprint overlay: the same polygons a viewer draws.

    @param overlay `core.footprint_overlay.FootprintOverlay`, MODEL frame.
    @param orientation_deg The package's declared orientation
        (`PackageGeometry.orientation_deg`), degrees; 0 when unknown (the
        quarter turns are tried anyway, only a non-right angle needs it).
    @param press_fit_numbers Numbers of pads whose terminal is pressed in.
    @return The targets.
    """
    pressed = {str(n) for n in press_fit_numbers}
    pads = tuple(TargetPad(pad.number, pad.pad_type, pad.side, pad.centre, pad.copper_centre, pad.outlines,
                           pad.hole, pad.number in pressed) for pad in overlay.pads)
    return AlignmentTargets(pads=pads, orientation_deg=float(orientation_deg))


def targets_from_package(geometry) -> AlignmentTargets:
    """@brief The targets of the footprint a `PackageGeometry` builds, MODEL frame.

    @param geometry `core.package_geometry.PackageGeometry`.
    @return Targets read from `overlay_from_package` (the built footprint's
        text), with the geometry's orientation and its press-fit pads.
    @throws ValueError When the geometry does not build a footprint.
    """
    pressed = [pin.number for pin in geometry.pins if getattr(pin, "lead_fit", None) == "press_fit"]
    return targets_from_overlay(overlay_from_package(geometry), float(geometry.orientation_deg), pressed)


def targets_from_footprint_text(text: str, model_offset=(0.0, 0.0, 0.0), orientation_deg: float = 0.0,
                                press_fit_numbers: Iterable = ()) -> AlignmentTargets:
    """@brief The targets of a .kicad_mod on disk, in the frame of the STEP it references.

    @param text The footprint's text.
    @param model_offset Its model offset, mm, KiCad 3D axes
        (`services.kicad_library.model_offset_for_anchor` of its anchor).
    @param orientation_deg The package's declared orientation, degrees (the
        file does not record it).
    @param press_fit_numbers Numbers of press-fit pads.
    @return The targets.
    @throws ValueError (`core.footprint_overlay.OverlayError`) When the text
        is not a readable footprint.
    """
    return targets_from_overlay(overlay_from_footprint_text(text, model_offset), orientation_deg,
                                press_fit_numbers)


# ── Result ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Violation:
    """@brief Why a placement is invalid: a V_* code, the section depth (mm, None for faces), the point (MODEL xy), the pad."""

    kind: str
    depth_mm: Optional[float]
    point: Optional[tuple]
    number: Optional[str] = None


@dataclass(frozen=True)
class PinFit:
    """@brief One numbered pad (island) of a placement: its terminal and the offset, MODEL frame, mm.

    @note `kind` "through" or "surface"; `status` "ok", "missing",
        "several" or "too_large"; `offset` = terminal centre - pad centre
        (hole centre for a through pad, copper centre for a surface pad).
    """

    number: str
    kind: str
    pad_centre: tuple
    lead_centre: Optional[tuple]
    offset: Optional[tuple]
    distance_mm: Optional[float]
    status: str


@dataclass(frozen=True)
class Candidate:
    """@brief One placement of the vendor model: rotation, translation, scale and its per-pin table.

    @note `matrix` maps VENDOR points to the MODEL frame and equals
        `transform_matrix(translation, euler_deg, scale_xyz)`; it is None
        when the seating plane is neither exact nor confirmed by the user
        (review D5-M1: an inexact placement of an AMBIGUOUS result, picked by
        the user, must not be baked at a height the evidence does not give;
        `confirm_seating` makes the matrix from a height the user confirmed).
        `bakeable` says whether the candidate may be baked at all.
        `rotation` is the proper part (no mirror, no scale). `seating_mm` is
        the coordinate, along the chosen up axis after rotation and scale,
        moved to z = 0; `seating_exact` False when it is only known to the
        ladder's resolution. `seating_bracket_mm` is the width, MODEL mm, of
        the bracket the seating plane was read in: 0 for a planar face or
        the model's bottom, at most `SEATING_RESOLUTION_MM` for a step the
        child bisected (still `seating_exact`, within that width), wider
        otherwise; None when no seating level was found. `rests_on` lists the MODEL xy of body contacts
        at the seating level; `body_gap_mm` the height from the seating
        plane to the first section holding the body (None without contacts or body):
        a short gap is a standoff, a long one a peg that found no hole --
        the evidence cannot tell them apart, the user is shown both values.
        `lead_source` "sections" or "faces". `seating_confirmed` True only
        for a candidate made by `confirm_seating` (its `seating_mm` is then
        the user's, `seating_exact` still says what the evidence gave).
    """

    up: str
    quarter_turns: int
    in_plane_deg: float
    scale: float
    mirrored: bool
    rotation: tuple
    translation: tuple
    euler_deg: tuple
    scale_xyz: tuple
    matrix: Optional[tuple]
    valid: bool
    pins: tuple
    violations: tuple
    rms_mm: Optional[float]
    worst_mm: Optional[float]
    worst_pin: Optional[str]
    seating_mm: Optional[float]
    seating_exact: bool
    lead_source: str
    rests_on: tuple = ()
    pin_one: Optional[PinFit] = None
    body_gap_mm: Optional[float] = None
    seating_bracket_mm: Optional[float] = None
    seating_confirmed: bool = False

    @property
    def bakeable(self) -> bool:
        """@brief Whether this placement may be baked into the published STEP.

        @return True for a valid proper placement (no mirror) whose seating
            plane is exact or confirmed by the user, and which carries its
            matrix; False otherwise (`vendor_step.build_vendor_step` refuses it).
        """
        return bool(self.valid and not self.mirrored and self.matrix is not None
                    and (self.seating_exact or self.seating_confirmed))


@dataclass(frozen=True)
class AlignmentResult:
    """@brief The decision: STATUS_* and the placements behind it. Only `STATUS_ALIGNED` carries a transform.

    @note `candidates`: the valid proper placements at scale 1 (one when
        aligned or when its seating is unconfirmed, several when
        ambiguous). `best`: the closest invalid one for
        `STATUS_NO_FIT` (its per-pin table says what is wrong). `mirrored`:
        valid placements of the mirror image (never applied).
        `proposed_scale` and `scaled`: the scale that alone makes the model
        fit and its valid placements (never applied). `mirror_tried` and
        `scales_tried`: whether those searches ran (only when asked and
        nothing proper fits); a NO_FIT without them carries
        `NOTE_MIRROR_NOT_TRIED` / `NOTE_SCALES_NOT_TRIED`, so «no mirror
        found» and «mirror not searched» are never confused.
    """

    status: str
    candidates: tuple = ()
    best: Optional[Candidate] = None
    mirrored: tuple = ()
    proposed_scale: Optional[float] = None
    scaled: tuple = ()
    declared_unit: Optional[DeclaredUnit] = None
    invalid_solids: tuple = ()
    notes: tuple = ()
    mirror_tried: bool = False
    scales_tried: bool = False

    @property
    def transform(self) -> Optional[tuple]:
        """@brief The 4x4 matrix to bake into the published STEP, or None unless aligned.

        @return The aligned candidate's matrix, None for every other status
            and for a candidate whose seating plane is not exact (`align`
            never makes such a result ALIGNED; checked again here because
            the matrix is what gets baked).
        """
        if self.status != STATUS_ALIGNED or not self.candidates or not self.candidates[0].bakeable:
            return None
        return self.candidates[0].matrix


# ── Target index ───────────────────────────────────────────────────────────

class _Grid:
    """Uniform grid of axis-aligned boxes for point and box queries."""

    def __init__(self, cell: float):
        """@brief An empty grid of square cells of side `cell`, mm (at least 1 um)."""
        self.cell = max(cell, 1e-3)
        self.cells: dict = {}
        self.items: list = []

    def _range(self, low, high):
        """Cell indices covering [low, high] on one axis."""
        c = self.cell
        return range(math.floor(low / c), math.floor(high / c) + 1)

    def add(self, box, item) -> None:
        """Register `item` in every cell its box (x0, y0, x1, y1) touches."""
        self.items.append(item)
        for ix in self._range(box[0], box[2]):
            for iy in self._range(box[1], box[3]):
                self.cells.setdefault((ix, iy), []).append(item)

    def at(self, x, y):
        """Items whose box may contain the point (x, y)."""
        return self.cells.get((math.floor(x / self.cell), math.floor(y / self.cell)), ())

    def within(self, box):
        """Items whose box may meet `box`, each once."""
        xs, ys = self._range(box[0], box[2]), self._range(box[1], box[3])
        # A box wider than the item list is cheaper to answer by the list.
        if len(xs) * len(ys) > len(self.items):
            return self.items
        seen = {}
        for ix in xs:
            for iy in ys:
                for item in self.cells.get((ix, iy), ()):
                    seen[id(item)] = item
        return seen.values()


def _poly_box(points) -> tuple:
    """(x0, y0, x1, y1) of a polygon."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _in_box(box, x, y) -> bool:
    """Whether (x, y) lies in a box, boundary included within float noise."""
    return box[0] - 1e-9 <= x <= box[2] + 1e-9 and box[1] - 1e-9 <= y <= box[3] + 1e-9


class _Receptacle:
    """A hole or a copper polygon that can hold a terminal; `island` None for optional ones."""

    __slots__ = ("kind", "island", "number", "polygon", "box", "centre", "size", "press_fit")

    def __init__(self, kind, island, number, polygon, centre, size=None, press_fit=False):
        """@brief A receptacle of `kind` ("island", "optional", "npth" holes; island kinds for coppers)."""
        self.kind, self.island, self.number = kind, island, number
        self.polygon, self.box, self.centre = polygon, _poly_box(polygon), centre
        self.size, self.press_fit = size, press_fit

    def holds(self, x, y) -> bool:
        """Whether the point lies inside the receptacle's polygon."""
        return _in_box(self.box, x, y) and point_in_polygon((x, y), self.polygon)


class _Island:
    """Pads sharing one number whose copper touches: one terminal goes there."""

    __slots__ = ("number", "kind", "centre", "reach", "order")

    def __init__(self, number, kind, centre, reach, order):
        """@brief An island: pad number, "through"/"surface", centre and reach (mm), position in the list."""
        self.number, self.kind, self.centre, self.reach, self.order = number, kind, centre, reach, order


def _front_pads(targets: AlignmentTargets) -> list:
    """The pads the alignment reads: every pad except copper on the back side only (SMD)."""
    return [pad for pad in targets.pads if not (pad.side == "back" and pad.pad_type in ("smd", "connect"))]


class _Index:
    """Targets prepared for the matcher: islands, holes and coppers with grids."""

    def __init__(self, targets: AlignmentTargets):
        """@brief Group the numbered copper pads into islands and index holes and coppers.

        @note Pads of one number whose copper boxes touch are one island
            (an exposed pad tiled in lands); the same number at distant
            places (mounting tabs) is one island per place. An island whose
            pads are all plated holes is "through", any other "surface".
            Copper on the back side only (SMD) is left out and noted.
        """
        self.notes = []
        # One rule for the kept pads (`_front_pads`), shared with
        # `targets_have_holes`, which decides whether an inspection bisects.
        pads = _front_pads(targets)
        if len(pads) != len(targets.pads):
            self.notes.append(NOTE_BACK_SIDE_PADS_IGNORED)
        sizes = [max(_poly_box(o)[2] - _poly_box(o)[0], _poly_box(o)[3] - _poly_box(o)[1])
                 for pad in pads for o in pad.outlines] or [1.0]
        sizes.sort()
        cell = max(sizes[len(sizes) // 2], 0.05)
        self.holes, self.coppers, self.islands = [], [], []
        self.hole_grid, self.copper_grid, self.centre_grid = _Grid(cell), _Grid(cell), _Grid(cell)
        numbered = [p for p in pads if p.pad_type != "np_thru_hole" and p.number.strip() and p.side != "none"]
        groups: dict = {}
        for pad in numbered:
            groups.setdefault(pad.number, []).append(pad)
        for number, members in groups.items():
            for component in _touching_components(members):
                kind = "through" if all(p.pad_type == "thru_hole" and p.hole is not None for p in component) \
                    else "surface"
                if kind == "through":
                    points = [p.hole.centre for p in component]
                else:
                    points = [p.copper_centre for p in component]
                centre = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
                if kind == "through":
                    reach = max(math.hypot(v[0] - centre[0], v[1] - centre[1])
                                for p in component for v in p.hole.outline)
                else:
                    reach = max(math.hypot(v[0] - centre[0], v[1] - centre[1])
                                for p in component for o in p.outlines for v in o)
                island = _Island(number, kind, centre, reach, len(self.islands))
                self.islands.append(island)
                self.centre_grid.add((centre[0], centre[1], centre[0], centre[1]), island)
                for pad in component:
                    self._add(pad, island)
        taken = {id(pad) for pad in numbered}
        for pad in pads:
            if id(pad) not in taken:
                self._add(pad, None)
        self.hole_sizes = sorted({tuple(sorted(h.size, reverse=True)) for h in self.holes})
        self.through = [i for i in self.islands if i.kind == "through"]
        self.surface = [i for i in self.islands if i.kind == "surface"]
        self.max_reach = max([i.reach for i in self.islands] or [0.0])
        # The receptacles that can give an island its terminal in `_evaluate`:
        # the holes of a through island, the coppers of a surface island.
        self.receptacles = {i.order: [] for i in self.islands}
        for hole in self.holes:
            if hole.island is not None and hole.island.kind == "through":
                self.receptacles[hole.island.order].append(hole)
        for copper in self.coppers:
            if copper.island is not None and copper.kind == "surface":
                self.receptacles[copper.island.order].append(copper)
        self.island_box = {order: (min(r.box[0] for r in recs), min(r.box[1] for r in recs),
                                   max(r.box[2] for r in recs), max(r.box[3] for r in recs))
                           for order, recs in self.receptacles.items() if recs}
        # Bound of the least-squares step of `_refined`: each pair moves the
        # translation by (pair centre - terminal), the terminal lying inside a
        # receptacle; the mean of such vectors is no longer than the longest.
        # Surface pairs use the island centre (its `reach`), through pairs the
        # hole's own centre (the hole's circumradius). 1 um covers the float
        # tolerance of `holds`.
        radii = [i.reach for i in self.surface]
        radii += [max(math.hypot(v[0] - h.centre[0], v[1] - h.centre[1]) for v in h.polygon)
                  for h in self.holes if h.island is not None and h.island.kind == "through"]
        self.shift_bound = max(radii or [0.0]) + 1e-6
        # Islands farthest from the pads' middle first: a wrong translation
        # usually misses the outer pads, so the bound of `_Reach` stops early.
        if self.islands:
            mx = sum(i.centre[0] for i in self.islands) / len(self.islands)
            my = sum(i.centre[1] for i in self.islands) / len(self.islands)
            self.bound_order = sorted(self.islands, key=lambda i: -math.hypot(i.centre[0] - mx, i.centre[1] - my))
        else:
            self.bound_order = []

    def _add(self, pad, island):
        """Index the hole and the front copper of one pad, owned by `island` (None: optional)."""
        if pad.hole is not None:
            kind = "npth" if pad.pad_type == "np_thru_hole" else ("island" if island is not None else "optional")
            hole = _Receptacle(kind, island, pad.number, pad.hole.outline, pad.hole.centre, pad.hole.size,
                               pad.press_fit)
            self.holes.append(hole)
            self.hole_grid.add(hole.box, hole)
        if pad.pad_type == "np_thru_hole" or pad.side == "none":
            return
        for outline in pad.outlines:
            kind = "optional" if island is None else island.kind
            copper = _Receptacle(kind, island, pad.number, outline, pad.copper_centre)
            self.coppers.append(copper)
            self.copper_grid.add(copper.box, copper)

    def hole_at(self, x, y):
        """The hole containing the point, or None (holes never overlap)."""
        for hole in self.hole_grid.at(x, y):
            if hole.holds(x, y):
                return hole
        return None

    def copper_at(self, x, y):
        """The front copper polygon containing the point, or None."""
        for copper in self.copper_grid.at(x, y):
            if copper.holds(x, y):
                return copper
        return None

    def covered_islands(self, corners) -> int:
        """Number of island centres inside a region's (rotated) rectangle."""
        box = _poly_box(corners)
        count = 0
        for island in self.centre_grid.within(box):
            if _in_box(box, *island.centre) and point_in_polygon(island.centre, corners):
                count += 1
        return count


def _touching_components(pads) -> list:
    """Pads of one number grouped into islands: copper boxes that touch are one island."""
    boxes = [_poly_box([v for o in pad.outlines for v in o]) for pad in pads]
    parent = list(range(len(pads)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(pads)):
        for j in range(i + 1, len(pads)):
            a, b = boxes[i], boxes[j]
            if a[0] <= b[2] + 1e-6 and b[0] <= a[2] + 1e-6 and a[1] <= b[3] + 1e-6 and b[1] <= a[3] + 1e-6:
                parent[root(i)] = root(j)
    groups: dict = {}
    for i, pad in enumerate(pads):
        groups.setdefault(root(i), []).append(pad)
    return list(groups.values())


# ── Frames of the search ───────────────────────────────────────────────────

class _Region:
    """A section loop or an extreme face after the up rotation and the scale (pre in-plane turn)."""

    __slots__ = ("cx", "cy", "corners", "max_r", "area", "ext", "kind", "depth")

    def __init__(self, cx, cy, corners, max_r, area, ext, kind, depth):
        """@brief A region: centroid, rectangle corners, largest radius, area, sorted sides, kind, depth (mm)."""
        self.cx, self.cy, self.corners, self.max_r = cx, cy, corners, max_r
        self.area, self.ext, self.kind, self.depth = area, ext, kind, depth


class _Placed:
    """A region turned by the in-plane angle: centroid and rectangle corners, MODEL xy before translation."""

    __slots__ = ("x", "y", "corners", "region")

    def __init__(self, x, y, corners, region):
        """@brief A placed region: turned centroid and corners (mm) and the region it comes from."""
        self.x, self.y, self.corners, self.region = x, y, corners, region


def _apply3(matrix, v) -> tuple:
    """3x3 matrix times vector."""
    return tuple(sum(matrix[i][k] * v[k] for k in range(3)) for i in range(3))


def _fits(region, size) -> bool:
    """Whether a region passes through a hole of sides `size` (round when equal): structural, no margin."""
    long_side, short_side = max(size), min(size)
    if 2 * region.max_r <= short_side + FIT_EPS_MM:
        return True
    if long_side == short_side:
        return False
    return region.ext[0] <= long_side + FIT_EPS_MM and region.ext[1] <= short_side + FIT_EPS_MM


class _Frame:
    """The evidence seen with one up direction, mirror and scale: ladder levels, faces, seating level."""

    def __init__(self, evidence: VendorEvidence, up: str, scale: float, index: _Index):
        """@brief Read the ladder from the bottom end of `up`, scaled, and find the seating level and plane.

        @note The seating plane is exact when a downward planar face lies
            between the last protruding level and the seating level, both
            included (`VendorEvidence.planes`): OpenCASCADE's section of a
            solid exactly at one of its own faces leaves that solid out, so
            a level landing on the body's bottom face shows only the leads
            and the face lies AT the last protruding level. Without such a
            face the seating level's own height is taken; it counts as
            exact when the two levels are at most `SEATING_RESOLUTION_MM`
            apart (a step the child bisected), else `seating_exact` is
            False and `seating_bracket` says how wide the doubt is.
        """
        self.up, self.scale = up, scale
        u = UP_ROTATIONS[up]
        self.rotation = u
        axis = {"X": "x", "Y": "y", "Z": "z"}[up[1]]
        end = "min" if up[0] == "+" else "max"
        a = AXES.index(axis)

        def region(centroid, low, high, max_r, area, kind, depth):
            c = _apply3(u, centroid)
            p, q = _apply3(u, low), _apply3(u, high)
            x0, x1 = sorted((p[0] * scale, q[0] * scale))
            y0, y1 = sorted((p[1] * scale, q[1] * scale))
            corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
            ext = tuple(sorted((x1 - x0, y1 - y0), reverse=True))
            return _Region(c[0] * scale, c[1] * scale, corners, max_r * scale, area * scale * scale, ext, kind,
                           depth * scale if depth is not None else None)

        sections = sorted((s for s in evidence.sections if s.axis == axis and s.end == end),
                          key=lambda s: s.depth_mm)
        self.levels = []
        self.level_z = []
        for section in sections:
            self.levels.append([region(lp.centroid, lp.bbox_min, lp.bbox_max, lp.max_radius_mm, lp.area_mm2,
                                       "section", section.depth_mm) for lp in section.loops])
            self.level_z.append(_apply3(u, _axis_point(a, section.coordinate_mm))[2] * scale)
        self.faces = []
        for face in evidence.faces:
            if face.axis != axis or face.end != end or _apply3(u, face.normal)[2] > -0.999:
                continue
            half_diag = math.dist(face.bbox_min, face.bbox_max) / 2
            self.faces.append(region(face.centroid, face.bbox_min, face.bbox_max, half_diag, face.area_mm2,
                                     "face", None))
        low, high = evidence.model_box()
        zs = [_apply3(u, corner)[2] * scale for corner in _box_corners(low, high)]
        self.bottom_z = min(zs)
        # Seating level: the first ladder level holding a region that fits
        # through no hole of the footprint (every level when it has none).
        if not index.hole_sizes:
            self.k = 0
        else:
            self.k = len(self.levels)
            for i, level in enumerate(self.levels):
                if any(not any(_fits(r, size) for size in index.hole_sizes) for r in level):
                    self.k = i
                    break
        # The level whose regions are the through-hole terminals: the last
        # one below the seating level that holds any. A level cut exactly
        # where separate lead solids meet the body's bottom face is empty
        # (OpenCASCADE leaves a solid out of a section at its own face).
        self.lead_k = self.k - 1
        while self.lead_k > 0 and not self.levels[self.lead_k]:
            self.lead_k -= 1
        self.seating_z, self.seating_exact, self.seating_bracket = None, False, None
        if self.k == 0:
            self.seating_z, self.seating_exact, self.seating_bracket = self.bottom_z, True, 0.0
        elif self.k < len(self.levels):
            below, above = self.level_z[self.k - 1], self.level_z[self.k]
            sign = 1.0 if end == "min" else -1.0
            downward = [p.coordinate_mm * sign * scale for p in evidence.planes
                        if p.axis == axis and p.normal_sign * sign < 0]
            # Both ends included, within float noise: a face exactly at the
            # last protruding level is the seating plane (see the note).
            between = [z for z in downward if below - FIT_EPS_MM <= z <= above + FIT_EPS_MM]
            if between:
                self.seating_z, self.seating_exact, self.seating_bracket = min(between), True, 0.0
            else:
                self.seating_z = above
                self.seating_bracket = above - below
                # A step bisected by the child down to the resolution
                # (relative slack: float noise of the scale product).
                self.seating_exact = self.seating_bracket <= SEATING_RESOLUTION_MM * (1.0 + 1e-6)


def _axis_point(a, value) -> tuple:
    """A point on axis `a` at `value` (others 0)."""
    point = [0.0, 0.0, 0.0]
    point[a] = value
    return tuple(point)


def _box_corners(low, high) -> list:
    """The eight corners of a box."""
    return [(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])]


class _Turned:
    """A frame turned by one in-plane angle: placed regions of every level, the faces and the surface options."""

    def __init__(self, frame: _Frame, angle_deg: float, index: _Index):
        """@brief Turn every region of `frame` by `angle_deg` (CCW seen from above) about the MODEL Z axis."""
        self.frame, self.angle = frame, angle_deg
        c, s = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))

        def place(region):
            corners = tuple((c * x - s * y, s * x + c * y) for x, y in region.corners)
            return _Placed(c * region.cx - s * region.cy, s * region.cx + c * region.cy, corners, region)

        self.levels = [[place(r) for r in level] for level in frame.levels]
        # The regions where the part meets the board: alternatives, the
        # best one at a pose is kept. The faces only when nothing protrudes
        # (they lie on the lowest plane); a through-hole-only footprint
        # still reads its seating level (pegs over holes, body contacts).
        self.options = []
        if frame.k == 0 and frame.faces and index.surface:
            self.options.append(("faces", [place(r) for r in frame.faces]))
        if frame.k < len(self.levels):
            seating = self.levels[frame.k]
            # A seating section identical, region by region, to the faces
            # gives every pose the same score as the faces, and a tie keeps
            # the faces (`_evaluate`): judging it again changes nothing, it is
            # left out (prismatic terminals: the common case).
            if not (self.options and _same_regions(self.options[0][1], seating)):
                self.options.append(("sections", seating))


def _same_regions(first, second) -> bool:
    """Whether two placed lists hold the same regions in the same order, for everything `_evaluate` reads.

    Position, rectangle, largest radius, sides and area: what the
    classification, the hole fit and the twin test use. The depth is not
    compared: it only labels the violations of the option kept on a tie,
    which is the first one.
    """
    if len(first) != len(second):
        return False
    for a, b in zip(first, second):
        ra, rb = a.region, b.region
        if (a.x, a.y, a.corners, ra.max_r, ra.ext, ra.area) != (b.x, b.y, b.corners, rb.max_r, rb.ext, rb.area):
            return False
    return True


class _Outcome:
    """What one pose produced: per-island terminals, violations, body contacts.

    `violations` holds plain (kind, depth, point, number) tuples, the fields
    of `Violation`: thousands of poses are judged and only a reported
    `Candidate` needs the objects (`_candidate` builds them).
    """

    __slots__ = ("hits", "violations", "rests_on", "source", "satisfied", "valid", "body_gap")

    def __init__(self):
        """@brief An empty outcome: no terminal, no violation, not valid."""
        self.hits, self.violations, self.rests_on = {}, [], []
        self.source, self.satisfied, self.valid = "sections", 0, False
        self.body_gap = None


def _twin(region, leads) -> bool:
    """DECLARED HEURISTIC: same two sides and area as one of the matched terminals (`TWIN_*`)."""
    for lead in leads:
        if all(abs(a - b) <= max(TWIN_ABS_MM, TWIN_REL * b) for a, b in zip(region.ext, lead.ext)) \
                and abs(region.area - lead.area) <= max(TWIN_ABS_MM ** 2, TWIN_REL * lead.area):
            return True
    return False


def _evaluate(turned: _Turned, index: _Index, t) -> _Outcome:
    """Classify every region at the pose (rotation of `turned`, translation `t`) and judge it."""
    tx_, ty_ = t
    frame = turned.frame
    out = _Outcome()
    found = out.violations
    all_hits = out.hits
    hole_at, copper_at = index.hole_at, index.copper_at
    k = frame.k
    if frame.seating_z is None:
        # Every ladder level fits through a hole: the body was never reached.
        found.append((V_NO_SEATING, None, None, None))
    # Below the seating level: everything protrudes and needs a hole.
    # The holes the terminals of the lead level occupy (an empty level cut
    # exactly at the body's face above it does not empty them).
    occupied = {}
    for li in range(min(k, len(turned.levels))):
        last = li == frame.lead_k
        if li <= frame.lead_k:
            occupied = {}
        for placed in turned.levels[li]:
            x, y = placed.x + tx_, placed.y + ty_
            hole = hole_at(x, y)
            if hole is not None:
                if id(hole) in occupied:
                    found.append((V_TWO_IN_HOLE, placed.region.depth, (x, y), hole.number))
                occupied[id(hole)] = placed
                if not hole.press_fit and not _fits(placed.region, hole.size):
                    found.append((V_TOO_LARGE, placed.region.depth, (x, y), hole.number))
                # Only a through island counts the terminals in its holes: a
                # via inside an exposed pad (a surface island) holds none.
                if last and hole.island is not None and hole.island.kind == "through":
                    all_hits.setdefault(hole.island.order, []).append((placed, hole.centre))
                continue
            copper = copper_at(x, y)
            if copper is not None and copper.kind in ("surface", "optional"):
                continue  # a surface terminal reaching the seating plane before the body
            found.append((V_NO_HOLE, placed.region.depth, (x, y), None))
    # Seating level (or lowest faces): surface terminals.
    best = None
    surface_count = len(index.surface)
    for source, placed_list in turned.options:
        hits, leftovers, violations_here = {}, [], []
        for placed in placed_list:
            x, y = placed.x + tx_, placed.y + ty_
            corners = [(cx + tx_, cy + ty_) for cx, cy in placed.corners]
            if index.covered_islands(corners) >= 2:
                continue  # the body: one region over several pads is no terminal
            hole = hole_at(x, y)
            if hole is not None:
                # Over a hole something went through: the pin's shoulder or
                # the peg's base. Over an EMPTY hole, a region too large to
                # enter it is a peg or pin that the hole cannot take.
                if id(hole) not in occupied and not hole.press_fit and not _fits(placed.region, hole.size):
                    violations_here.append((V_TOO_LARGE, placed.region.depth, (x, y), hole.number))
                continue
            copper = copper_at(x, y)
            if copper is not None:
                if copper.kind == "surface":
                    hits.setdefault(copper.island.order, []).append((placed, copper.island.centre))
                continue
            leftovers.append((placed, (x, y)))
        # `hits` holds surface islands only (a surface copper's island).
        matched = [p.region for pairs in hits.values() for p, _c in pairs]
        violations, rests = violations_here, []
        for placed, point in leftovers:
            if _twin(placed.region, matched):
                violations.append((V_UNMATCHED, placed.region.depth, point, None))
            else:
                rests.append(point)
        satisfied = sum(1 for pairs in hits.values() if len(pairs) == 1)
        score = (satisfied == surface_count and not violations, satisfied, -len(violations))
        if best is None or score > best[0]:
            best = (score, source, hits, violations, rests)
    if best is not None:
        _score, out.source, hits, violations, out.rests_on = best
        all_hits.update(hits)
        found.extend(violations)
        if out.rests_on and out.source == "sections":
            out.body_gap = _body_gap(turned, index, t)
    satisfied = 0
    for island in index.islands:
        pairs = all_hits.get(island.order)
        count = len(pairs) if pairs else 0
        if count == 1:
            satisfied += 1
        elif count == 0:
            found.append((V_MISSING, None, island.centre, island.number))
        else:
            found.append((V_SEVERAL, None, island.centre, island.number))
    out.satisfied = satisfied
    out.valid = not found
    return out


def _body_gap(turned: _Turned, index: _Index, t) -> Optional[float]:
    """Height, mm, from the seating plane up to the first level holding the body (a region over two pads).

    Reported with the body contacts the part rests on: a short gap is a
    standoff, a long one a peg that found no hole (see the module's limits).
    None when no level above shows the body.
    """
    frame = turned.frame
    if frame.seating_z is None:
        return None
    for li in range(frame.k, len(turned.levels)):
        for placed in turned.levels[li]:
            corners = [(cx + t[0], cy + t[1]) for cx, cy in placed.corners]
            if index.covered_islands(corners) >= 2:
                # From the seating plane (exact when a face marks it), not
                # from the seating level, which may lie a ladder step above.
                return frame.level_z[li] - frame.seating_z
    return None


def _refined(out: _Outcome, index: _Index, t) -> Optional[tuple]:
    """Least-squares translation from the pairs of a pose (terminal centre onto pad centre), or None."""
    pairs = [(placed, centre) for island in index.islands for placed, centre in out.hits.get(island.order, [])[:1]]
    if not pairs:
        return None
    dx = sum(centre[0] - (placed.x + t[0]) for placed, centre in pairs) / len(pairs)
    dy = sum(centre[1] - (placed.y + t[1]) for placed, centre in pairs) / len(pairs)
    return (t[0] + dx, t[1] + dy)


def _hypotheses(turned: _Turned, index: _Index) -> list:
    """Translations putting the leftmost (and lowest) terminal on each pad that can hold it."""
    frame = turned.frame
    references = []
    if index.through and 0 < frame.k <= len(turned.levels):
        centres = [hole.centre for hole in index.holes]
        mandatory = [i.centre for i in index.through]
        references.append((turned.levels[frame.lead_k], centres, mandatory))
    elif index.surface:
        centres = [i.centre for i in index.surface] + [c.centre for c in index.coppers if c.kind == "optional"]
        mandatory = [i.centre for i in index.surface]
        for _source, placed_list in turned.options:
            references.append((placed_list, centres, mandatory))
    result = []
    band = 2 * index.max_reach + 1e-6
    for placed_list, centres, mandatory in references:
        if not placed_list or not mandatory:
            continue
        for axis in (0, 1):
            extreme = min(placed_list, key=lambda p: (p.x, p.y) if axis == 0 else (p.y, p.x))
            point = (extreme.x, extreme.y)
            limit = min(c[axis] for c in mandatory) + band
            for centre in centres:
                if centre[axis] <= limit:
                    result.append((centre[0] - point[0], centre[1] - point[1]))
    return result


def _pin_table(out: _Outcome, index: _Index, t) -> tuple:
    """Per-island rows of a pose, in island order, with the offsets after translation `t`."""
    rows = []
    too_large = {v[3] for v in out.violations if v[0] == V_TOO_LARGE}
    for island in index.islands:
        hits = out.hits.get(island.order, [])
        if not hits:
            rows.append(PinFit(island.number, island.kind, island.centre, None, None, None, "missing"))
            continue
        placed, centre = hits[0]
        lead = (placed.x + t[0], placed.y + t[1])
        offset = (lead[0] - centre[0], lead[1] - centre[1])
        status = "several" if len(hits) > 1 else ("too_large" if island.number in too_large else "ok")
        rows.append(PinFit(island.number, island.kind, centre, lead, offset, math.hypot(*offset), status))
    return tuple(rows)


def _pose_matrix(rotation, scale_xyz, translation) -> tuple:
    """The 4x4 matrix of a pose: rotation . S(scale_xyz), then the translation (column vectors)."""
    linear = _matmul(rotation, ((scale_xyz[0], 0.0, 0.0), (0.0, scale_xyz[1], 0.0), (0.0, 0.0, scale_xyz[2])))
    return tuple(tuple(row) + (tr,) for row, tr in zip(linear, translation)) + ((0.0, 0.0, 0.0, 1.0),)


class SeatingConfirmationError(ValueError):
    """@brief A height the user confirmed cannot seat this candidate; the text is translated."""


def seating_interval(candidate: Candidate) -> Optional[tuple]:
    """@brief Where the evidence leaves the seating plane of a candidate: (low, high), MODEL mm along up.

    @param candidate A placement (`AlignmentResult.candidates`).
    @return (seating_mm - seating_bracket_mm, seating_mm) as `align` read
        them: the last level whose regions all fit a hole and the first one
        holding a region that fits none (equal for an exact seat); None when
        no seating level was found. Same coordinate as `Candidate.seating_mm`.
    @note Of a candidate made by `confirm_seating` it returns the confirmed
        point (its bracket is then 0): a confirmation is not re-confirmed
        somewhere else of the original interval.
    """
    if candidate.seating_mm is None or candidate.seating_bracket_mm is None:
        return None
    return (candidate.seating_mm - candidate.seating_bracket_mm, candidate.seating_mm)


def confirm_seating(candidate: Candidate, seating_mm: float) -> Candidate:
    """@brief The candidate seated at a height the user confirmed: the one way an inexact seat gets a matrix.

    Review D5-M1 (2026-11-21). The same confirmation serves a
    `STATUS_SEATING_UNCONFIRMED` result and an inexact candidate of a
    `STATUS_AMBIGUOUS` one the user picked: the window shows
    `seating_interval` and asks where in it the model rests.

    @param candidate The placement to seat (rotation and in-plane
        translation are kept).
    @param seating_mm The seating coordinate the user confirmed, same frame
        as `Candidate.seating_mm` (moved to z = 0), within `seating_interval`
        (float noise `FIT_EPS_MM` allowed): a height outside it contradicts
        the evidence -- above it a region that fits no hole would sink into
        the board, below it every region down there fits the holes.
    @return A copy with `seating_mm`, `translation` and `matrix` for that
        seat, `seating_bracket_mm` 0 and `seating_confirmed` True
        (`bakeable` when valid and proper).
    @throws SeatingConfirmationError When the value is not a finite number,
        the candidate has no seating interval, or the value lies outside it.
    @note It does not decide WHERE in the interval a gradual widening seats
        (an open question to the user, review D5-L2): the user says it.
    """
    from dataclasses import replace
    interval = seating_interval(candidate)
    if interval is None:
        raise SeatingConfirmationError(tx("Il modello STEP non ha un piano di appoggio da confermare."))
    # A number only (as `vendor_step.check_scale`): never a text or a bool.
    number = isinstance(seating_mm, (int, float)) and not isinstance(seating_mm, bool)
    value = float(seating_mm) if number else math.nan
    low, high = interval
    if not math.isfinite(value) or not low - FIT_EPS_MM <= value <= high + FIT_EPS_MM:
        raise SeatingConfirmationError(tx(
            "Altezza di appoggio del modello STEP non ammessa: {value}; le prove la pongono fra {low} e "
            "{high} mm.", value=seating_mm, low=f"{low:.3f}", high=f"{high:.3f}"))
    translation = (candidate.translation[0], candidate.translation[1], -value + 0.0)
    return replace(candidate, seating_mm=value, translation=translation, seating_bracket_mm=0.0,
                   seating_confirmed=True,
                   matrix=_pose_matrix(candidate.rotation, candidate.scale_xyz, translation))


def _candidate(turned: _Turned, quarter: int, mirrored: bool, index: _Index, t, out: _Outcome) -> Candidate:
    """The Candidate of a judged pose."""
    frame = turned.frame
    rotation = _matmul(_rot_z(turned.angle), tuple(tuple(float(v) for v in row) for row in frame.rotation))
    seat = frame.seating_z
    translation = (t[0] + 0.0, t[1] + 0.0, (-seat if seat is not None else 0.0) + 0.0)
    scale_xyz = ((-frame.scale if mirrored else frame.scale), frame.scale, frame.scale)
    # No matrix for a seat the evidence does not pin down (review D5-M1):
    # whatever status the result gets, nothing can bake it unconfirmed.
    matrix = _pose_matrix(rotation, scale_xyz, translation) if frame.seating_exact else None
    pins = _pin_table(out, index, t)
    distances = [p.distance_mm for p in pins if p.distance_mm is not None]
    rms = math.sqrt(sum(d * d for d in distances) / len(distances)) if distances else None
    worst = max(pins, key=lambda p: -1 if p.distance_mm is None else p.distance_mm, default=None)
    from ..core.silk import pin_one
    first = pin_one(island.number for island in index.islands)
    pin_one_row = next((p for p in pins if p.number == first), None) if first is not None else None
    return Candidate(up=frame.up, quarter_turns=quarter, in_plane_deg=_normal_deg(turned.angle),
                     scale=frame.scale, mirrored=mirrored, rotation=rotation, translation=translation,
                     euler_deg=rotation_to_euler_deg(rotation), scale_xyz=scale_xyz, matrix=matrix,
                     valid=out.valid, pins=pins, violations=tuple(Violation(*v) for v in out.violations),
                     rms_mm=rms,
                     worst_mm=None if worst is None or worst.distance_mm is None else worst.distance_mm,
                     worst_pin=None if worst is None or worst.distance_mm is None else worst.number,
                     seating_mm=seat, seating_exact=frame.seating_exact, lead_source=out.source,
                     rests_on=tuple(out.rests_on), pin_one=pin_one_row, body_gap_mm=out.body_gap,
                     seating_bracket_mm=frame.seating_bracket)


class _Reach:
    """Upper bound on the islands a pose can satisfy: the EXACT pruning of `_search`.

    An island is satisfied only by a terminal whose centre lies in one of its
    receptacles (`_Index.receptacles`): a surface island by a region of the
    seating options, a through island by a region of the last level below
    the seating level. Counting the islands that have at least one such
    candidate bounds `_Outcome.satisfied` from above, whatever the body
    test, the hole precedence or the option choice later remove.
    """

    def __init__(self, turned: _Turned, index: _Index):
        """@brief Index the candidate regions of one turned frame by position (pre-translation, mm)."""
        self.index = index
        cell = index.hole_grid.cell
        self.surface, self.through = _Grid(cell), _Grid(cell)
        for _source, placed_list in turned.options:
            for placed in placed_list:
                self.surface.add((placed.x, placed.y, placed.x, placed.y), placed)
        frame = turned.frame
        if index.through and 0 < frame.k <= len(turned.levels):
            for placed in turned.levels[frame.lead_k]:
                self.through.add((placed.x, placed.y, placed.x, placed.y), placed)

    def may_satisfy(self, t, slack: float, need: Optional[int]) -> bool:
        """@brief Whether a pose within `slack` of translation `t` can satisfy `need` islands.

        @param t Translation (x, y), mm.
        @param slack 0 for the pose `t` itself (exact receptacle test), or the
            bound of the least-squares step (`_Index.shift_bound`) to cover
            `t` AND its refinement (a box test widened by `slack`).
        @param need Islands a pose must satisfy to matter; None never prunes.
        @return False only when fewer than `need` islands have a candidate:
            the pose (and, with the slack, its refinement) is then neither
            valid nor better than the best already found.
        """
        if need is None:
            return True
        index = self.index
        allowed = len(index.islands) - need
        misses = 0
        pad = slack + 1e-6
        for island in index.bound_order:
            box = index.island_box.get(island.order)
            grid = self.through if island.kind == "through" else self.surface
            hit = False
            if box is not None and grid.items:
                query = (box[0] - pad - t[0], box[1] - pad - t[1], box[2] + pad - t[0], box[3] + pad - t[1])
                recs = index.receptacles[island.order]
                for placed in grid.within(query):
                    x, y = placed.x + t[0], placed.y + t[1]
                    if slack == 0.0:
                        if any(rec.holds(x, y) for rec in recs):
                            hit = True
                            break
                    elif any(r.box[0] - pad <= x <= r.box[2] + pad and r.box[1] - pad <= y <= r.box[3] + pad
                             for r in recs):
                        hit = True
                        break
            if not hit:
                misses += 1
                if misses > allowed:
                    return False
        return True


def _stop_if_asked(should_stop) -> None:
    """Raise AlignmentCancelled when the caller's `should_stop` says so."""
    if should_stop is not None and should_stop():
        raise AlignmentCancelled(tx("Allineamento del modello STEP interrotto."))


def _key(t) -> tuple:
    """The identity of a translation for deduplication: rounded to 0.1 um."""
    return (round(t[0], 4), round(t[1], 4))


def _search(evidence: VendorEvidence, index: _Index, orientation: float, scale: float, mirrored: bool, *,
            want_best: bool = True, should_stop=None, prune: bool = True) -> tuple:
    """Every valid placement (deduplicated) and the best invalid one, for one scale and mirror state.

    Per frame (up axis, quarter turn) each seed of `_hypotheses` is judged,
    then its least-squares refinement. Seeds are deduplicated among seeds;
    a pose already judged is not judged again (its outcome is reused when
    it comes back as a seed, so its refinement is still tried).

    Exact pruning (`prune`, see `_Reach`): a pose matters only when it can
    be valid (every island satisfied) or beat the best invalid pose so far
    (`want_best`, and no valid pose found yet: then the strictly better
    satisfied count decides). A seed is skipped when even a pose within
    `_Index.shift_bound` of it cannot reach that count -- which covers its
    refinement -- and a refinement when the pose itself cannot. A skipped
    pose therefore can neither be valid nor be the final best, and the
    poses that can are judged in the same order as without pruning: the
    result is the same (`tests/test_vendor_align.py`, seeded random cases).

    @throws AlignmentCancelled When `should_stop` returns True (checked per
        frame and per seed).
    """
    if mirrored:
        evidence = _mirrored(evidence)
    valid, best = [], None
    total = len(index.islands)
    shift = index.shift_bound

    def need() -> Optional[int]:
        # The satisfied count a pose must reach to matter; None: anything matters.
        if not want_best or valid:
            return total
        return None if best is None else best[0][1]

    for up in UP_ROTATIONS:
        _stop_if_asked(should_stop)
        frame = _Frame(evidence, up, scale, index)
        for quarter in range(4):
            _stop_if_asked(should_stop)
            turned = _Turned(frame, orientation + 90.0 * quarter, index)
            reach = _Reach(turned, index) if prune else None
            seeds, outcomes, skipped = set(), {}, set()

            def judge(t, out):
                # Record a freshly judged pose: a valid placement or the best invalid one.
                nonlocal best
                if out.valid:
                    # The same terminals on the same pads is one placement,
                    # however its translation was reached.
                    signature = (up, quarter, tuple(sorted(
                        (order, id(hits[0][0].region)) for order, hits in out.hits.items())))
                    valid.append((signature, _candidate(turned, quarter, mirrored, index, t, out)))
                    return
                score = (out.valid, out.satisfied, -len(out.violations))
                if best is None or score > best[0]:
                    best = (score, turned, quarter, t, out)

            for t0 in _hypotheses(turned, index):
                _stop_if_asked(should_stop)
                key0 = _key(t0)
                if key0 in seeds:
                    continue
                seeds.add(key0)
                if reach is not None and not reach.may_satisfy(t0, shift, need()):
                    continue
                out0 = outcomes.get(key0)
                if out0 is None:
                    out0 = _evaluate(turned, index, t0)
                    if key0 not in skipped:
                        judge(t0, out0)
                    outcomes[key0] = out0
                refined = _refined(out0, index, t0)
                if refined is None:
                    continue
                key1 = _key(refined)
                if key1 in outcomes or key1 in skipped:
                    continue
                if reach is not None and not reach.may_satisfy(refined, 0.0, need()):
                    skipped.add(key1)
                    continue
                out1 = _evaluate(turned, index, refined)
                outcomes[key1] = out1
                judge(refined, out1)
    return _distinct(valid), (None if best is None else _candidate(best[1], best[2], mirrored, index, best[3],
                                                                    best[4]))


def _distinct(found: list) -> tuple:
    """One candidate per placement (same rotation, same terminal on each pad), the lowest RMS kept.

    Two valid poses of one rotation pairing the same terminals with the same
    pads differ only by where the least squares settled; a second placement
    of the same rotation pairs them differently (a shift by a pitch), and
    stays. Translations closer than SAME_TRANSLATION_MM merge as well.
    """
    kept, signatures = [], set()
    for signature, candidate in sorted(found, key=lambda item: (item[1].rms_mm if item[1].rms_mm is not None
                                                                 else math.inf)):
        if signature in signatures or any(
                other.up == candidate.up and other.quarter_turns == candidate.quarter_turns
                and math.dist(other.translation[:2], candidate.translation[:2]) < SAME_TRANSLATION_MM
                for other in kept):
            continue
        signatures.add(signature)
        kept.append(candidate)
    kept.sort(key=lambda c: (list(UP_ROTATIONS).index(c.up), c.quarter_turns, c.translation))
    return tuple(kept)


def _mirrored(evidence: VendorEvidence) -> VendorEvidence:
    """The evidence of the mirror image across the VENDOR YZ plane (x -> -x)."""
    def flip(v):
        return (-v[0], v[1], v[2])

    def box(low, high):
        return ((-high[0], low[1], low[2]), (-low[0], high[1], high[2]))

    def end_of(axis, end):
        return end if axis != "x" else ("max" if end == "min" else "min")

    solids = tuple(SolidEvidence(s.index, *box(s.bbox_min, s.bbox_max), s.volume_mm3, s.valid, s.label)
                   for s in evidence.solids)
    sections = tuple(Section(c.axis, end_of(c.axis, c.end), c.depth_mm,
                             -c.coordinate_mm if c.axis == "x" else c.coordinate_mm,
                             tuple(SectionLoop(lp.solid, flip(lp.centroid), lp.area_mm2, *box(lp.bbox_min, lp.bbox_max),
                                               lp.max_radius_mm) for lp in c.loops))
                     for c in evidence.sections)
    faces = tuple(ExtremeFace(f.axis, end_of(f.axis, f.end), f.solid, -f.plane_mm if f.axis == "x" else f.plane_mm,
                              flip(f.normal), f.area_mm2, flip(f.centroid), *box(f.bbox_min, f.bbox_max))
                  for f in evidence.faces)
    planes = tuple(PlaneLevel(p.axis, -p.coordinate_mm if p.axis == "x" else p.coordinate_mm,
                              -p.normal_sign if p.axis == "x" else p.normal_sign, p.area_mm2)
                   for p in evidence.planes)
    return VendorEvidence(solids=solids, sections=sections, faces=faces, planes=planes,
                          declared_unit=evidence.declared_unit, extreme_band_mm=evidence.extreme_band_mm,
                          source_sha256=evidence.source_sha256)


def align(evidence: VendorEvidence, targets: AlignmentTargets, *, should_stop: Optional[Callable[[], bool]] = None,
          try_mirror: bool = False, try_scales: bool = False, exhaustive: bool = False) -> AlignmentResult:
    """@brief Decide where the vendor model goes: one valid proper placement, or why not.

    @param evidence What the FreeCAD child measured (VENDOR frame, mm).
    @param targets The footprint's pads in the MODEL frame
        (`targets_from_package` or `targets_from_footprint_text`).
    @param should_stop Called before every frame (up axis, quarter turn)
        and every translation hypothesis; True stops the search.
    @param try_mirror Also search the mirror image when no proper placement
        fits (one more full search). Off by default: the result then says
        it was not tried (`NOTE_MIRROR_NOT_TRIED`); pass True to ask.
    @param try_scales Also search the scales 25.4 and 1/25.4 when no proper
        placement fits (up to two more full searches). Off by default, said
        by `NOTE_SCALES_NOT_TRIED`; pass True to ask.
    @param exhaustive Judge every hypothesis, without the exact pruning of
        `_search`: the same result, slower. For verification only.
    @return The result: `STATUS_ALIGNED` with exactly one placement and its
        matrix; `STATUS_SEATING_UNCONFIRMED` with that one placement but no
        transform when its seating plane is not exact
        (`NOTE_SEATING_NOT_EXACT`); `STATUS_AMBIGUOUS` with every valid placement (symmetric
        packages: nothing is picked, the user chooses); otherwise nothing to
        apply: `STATUS_SCALE_PROPOSAL` when only 25.4 or 1/25.4 fits,
        `STATUS_MIRROR_ONLY` when only the mirror image fits, `STATUS_NO_FIT`
        with the closest placement's per-pin table.
    @throws AlignmentCancelled When `should_stop` returned True.
    @note The mirror and the scales are searched only when asked AND the
        proper placement at scale 1 finds nothing; their placements are
        reported, never applied, and never pre-empt an ambiguity.
    @note Time (pure Python, one core, measured 2026-11-19 on the
        developer's PC on a synthetic QFP: SMD pads of 1.5 x 0.3 mm at
        0.5 mm pitch, model terminals 1.0 x 0.2 mm): 100 pads, the 4-fold
        ambiguous model at the right pitch about 0.15 s; a model at 0.65 mm
        pitch that fits nowhere about 0.55 s (proper search only), 0.8 s
        with the mirror and both scales asked (7.2 s before the pruning,
        which always ran them); 116 pads at the wrong pitch about 1.3 s. A
        model that fits nowhere costs most: the best invalid pose prunes
        little. The work grows with (pads on one side) x (pads +
        terminals) per frame; under a memory tracer (tracemalloc) it is
        about ten times slower (the review's 75 s was measured so).
    """
    index = _Index(targets)
    notes = list(index.notes)
    invalid = tuple(s.index for s in evidence.solids if not s.valid)
    if invalid:
        notes.append(NOTE_INVALID_SOLIDS)
    common = {"declared_unit": evidence.declared_unit, "invalid_solids": invalid}
    if not index.islands:
        notes.append(NOTE_NO_NUMBERED_PADS)
        return AlignmentResult(STATUS_NO_FIT, notes=tuple(notes), **common)
    orientation = float(targets.orientation_deg)
    prune = not exhaustive
    valid, best = _search(evidence, index, orientation, 1.0, False, should_stop=should_stop, prune=prune)
    if len(valid) == 1:
        if valid[0].rests_on:
            # Resting on contacts that are not the body: a standoff, or a
            # peg that found no hole (see the module's limits): shown.
            notes.append(NOTE_RESTS_ON_CONTACTS)
        if not valid[0].seating_exact:
            # One placement, but its height is known only to a bracket wider
            # than the resolution: baking it could sink the model into the
            # board or float it; the user confirms the height first.
            notes.append(NOTE_SEATING_NOT_EXACT)
            return AlignmentResult(STATUS_SEATING_UNCONFIRMED, candidates=valid, notes=tuple(notes), **common)
        return AlignmentResult(STATUS_ALIGNED, candidates=valid, notes=tuple(notes), **common)
    if len(valid) > 1:
        return AlignmentResult(STATUS_AMBIGUOUS, candidates=valid, notes=tuple(notes), **common)
    mirrored = ()
    if try_mirror:
        mirrored, _best_mirror = _search(evidence, index, orientation, 1.0, True, want_best=False,
                                         should_stop=should_stop, prune=prune)
    else:
        notes.append(NOTE_MIRROR_NOT_TRIED)
    proposed, scaled = None, ()
    if try_scales:
        for factor in SCALE_PROPOSALS:
            found, _unused = _search(evidence, index, orientation, factor, False, want_best=False,
                                     should_stop=should_stop, prune=prune)
            if found:
                proposed, scaled = factor, found
                break
    else:
        notes.append(NOTE_SCALES_NOT_TRIED)
    status = STATUS_SCALE_PROPOSAL if proposed is not None else (STATUS_MIRROR_ONLY if mirrored else STATUS_NO_FIT)
    return AlignmentResult(status, best=best, mirrored=mirrored, proposed_scale=proposed, scaled=scaled,
                           notes=tuple(notes), mirror_tried=try_mirror, scales_tried=try_scales, **common)


__all__ = [
    "AlignmentCancelled", "AlignmentResult", "AlignmentTargets", "Candidate", "confirm_seating",
    "DEFAULT_LADDER_MM", "SeatingConfirmationError", "seating_interval", "seating_resolution_for",
    "targets_have_holes", "DeclaredUnit", "EVIDENCE_KIND",
    "EVIDENCE_VERSION", "EvidenceError", "ExtremeFace", "LADDER_EXTENT_STEPS", "PinFit", "PlaneLevel",
    "SCALE_PROPOSALS", "SEATING_RESOLUTION_MM", "Section", "section_depths", "section_ladder", "seating_resolution",
    "SectionLoop", "SolidEvidence", "STATUS_ALIGNED", "STATUS_AMBIGUOUS", "STATUS_MIRROR_ONLY", "STATUS_NO_FIT",
    "STATUS_SCALE_PROPOSAL", "STATUS_SEATING_UNCONFIRMED", "TargetPad", "UP_ROTATIONS", "VendorEvidence", "Violation", "align",
    "apply_transform", "declared_length_unit", "rotation_to_euler_deg", "targets_from_footprint_text",
    "targets_from_overlay", "targets_from_package", "transform_matrix",
]
