"""@brief Comparison of a generated footprint with a footprint of the official KiCad library (item 24).

The user DECLARES which library footprint the component corresponds to
(``Library:Name``, e.g. ``Package_SO:SOIC-8_3.9x4.9mm_P1.27mm``); this module
resolves that name through KiCad's own library tables and compares the two
``.kicad_mod`` files pad by pad. It never chooses the reference: the
part-number witnesses of `library_footprints` are offered only as
suggestions (`suggested_references`).

What is compared, all lengths in mm:

- pads matched BY NUMBER: centre, size, drill, drill offset, shape, type,
  layers, rotation and roundrect corner radius; chamfered corners and ratio,
  trapezoid deltas, custom-pad primitives (canonical geometry), and every
  other pad sub-form -- mask and paste margins, clearance, zone connection,
  custom-pad options, padstack -- by canonical text (added 2026-11-21,
  review K7-2: none of these was read, so pads with different copper
  compared «the same»); the fabrication property is read apart
  (`PadRecord.fabrication`, below);
- pads of the SAME number (an exposed pad with its thermal vias and its
  back copper, tiled paste) paired by cost -- distance first, then how many
  aspects differ, exactly equal pads first -- so the file order never
  decides the pairing (`_pair_group`, review L4-1);
- every length rounded as KiCad loads it (whole nanometres, KiROUND) and
  compared exactly by default, so «identical» means identical at the
  resolution of KiCad's files (`DEFAULT_TOLERANCE_MM`, review L4-5);
- pads present on one side only;
- the courtyard bounding box of each courtyard layer;
- the footprint-level mask, paste, clearance, zone and jumper settings, and
  the graphics drawn on copper, mask, paste or ``Edge.Cuts`` layers and the
  zones BY GEOMETRY, after the same alignment as the pads (a line either way
  round, a polygon from any vertex in either winding, a zone by its layer
  set, rules and outline); an item whose geometry cannot be read is
  compared by text when no alignment is needed, else named as not compared,
  never called equal (2026-11-21, review E-R2/E-R4/E-R5);
- every spelling KiCad itself loads as the same pad or footprint counts as
  the same (`_DEFAULT_PAD_FORMS`, `_effective_pad_shape`,
  `LEGACY_OVERRIDE_TOKENS`: measured with ``kicad-cli fp upgrade``, review
  E-R3); a pad's FABRICATION property (``(property pad_prop_bga)``) is kept
  apart from its copper (`PadRecord.fabrication`, review E-R1);
- the footprint origin: a constant offset of every pad is ONE origin offset,
  the per-axis median of the pad offsets, never N pad errors; offsets that
  are no common shift (a pitch error) are pad deltas, never an origin;
- a quarter turn (90/180/270 degrees) or a mirror of the whole footprint,
  detected from the pad numbering by the least-squares residual, adopted
  only when the layout tells it apart from no turn (`_choose_alignment`),
  REPORTED and never silently compensated:
  the per-pad deltas are given after the alignment, and the comparison is
  never «identical» while a turn, a mirror or an origin offset remains.

Pure: no Qt and no visible text. The component check turns a
`FootprintComparison` into a translated row (`component_check`).

@note Every delta is «reference minus aligned generated». The alignment is
    the detected mirror, then the detected turn, then the origin offset.
"""
from __future__ import annotations

import math
import os
import re
import statistics
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Union

# The ONE natural pad order of the project (pinout table, symbol pin table,
# pad numbering): «2» before «10», «A2» before «A10», non-ASCII digits as text.
from ..core.pad_numbering import natural_key
# The footprint-level legacy token KiCad reads under its current name.
from ..core.footprint import LEGACY_OVERRIDE_TOKENS

#: KiCad's internal length unit, mm: pcbnew stores every length as an integer
#: number of nanometres (``pcbIUScale.IU_PER_MM`` = 1e6), and the .kicad_mod
#: writer prints mm with at most six decimals (so does this project's
#: serializer, `core.sexpr`). Two lengths closer than one internal unit are
#: the same length once KiCad loads them.
KICAD_INTERNAL_UNIT_MM = 1e-6

#: Significant digits KiCad writes a PURE number with (a ratio, an angle in
#: degrees): measured with kicad-cli 10.0 ``fp upgrade --force``
#: (2026-11-21): ``(solder_paste_margin_ratio -0.123456789012)`` is re-saved
#: as ``-0.123456789``, ``0.12345678949`` as ``0.1234567895`` and
#: ``(thermal_bridge_angle 90.0000000004)`` as ``90`` -- ten significant
#: digits, rounded. Two pure numbers equal at ten significant digits are
#: one value once KiCad has saved them (review E-R7: before, ratios were
#: rounded to six decimals in the settings and compared at 1e-9 in the
#: chamfer, two resolutions for one kind of number).
KICAD_PURE_NUMBER_DIGITS = 10

#: Sub-forms whose numbers are PURE numbers (ratios, angles), canonicalised
#: at `KICAD_PURE_NUMBER_DIGITS`; every other number of a footprint is a
#: length, canonicalised to KiCad's internal unit (`_kicad_length`).
_PURE_NUMBER_FORMS = frozenset({"solder_paste_margin_ratio", "solder_paste_ratio", "roundrect_rratio",
                                "chamfer_ratio", "thermal_bridge_angle"})


def _kicad_length(value: float) -> float:
    """A length in mm as KiCad stores it: KiROUND to whole nanometres, half away from zero.

    KiCad's parser multiplies the mm by 1e6 and rounds with ``KiROUND``
    (half away from zero, measured: ``0.0000005`` -> ``0.000001``,
    ``-0.0000005`` -> ``-0.000001``, ``0.0000015`` -> ``0.000002``); Python's
    ``round`` rounds half to even and gives 0 for the first.
    """
    units = math.floor(abs(value) * 1e6 + 0.5)
    result = math.copysign(units, value) / 1e6
    return 0.0 if result == 0 else result


def _pure_number(value: float) -> float:
    """A ratio or an angle as KiCad writes it: `KICAD_PURE_NUMBER_DIGITS` significant digits."""
    result = float(f"{value:.{KICAD_PURE_NUMBER_DIGITS}g}")
    return 0.0 if result == 0 else result


def _kiround(value: float) -> int:
    """KiCad's ``KiROUND`` of a double to an integer: half away from zero (``int(v +- 0.5)``)."""
    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def _kicad_point(point: tuple) -> tuple:
    """A point in mm with both coordinates rounded as KiCad loads them (`_kicad_length`)."""
    return (_kicad_length(point[0]), _kicad_length(point[1]))


def _rotate_units(x: int, y: int, degrees: float) -> tuple:
    """KiCad's ``RotatePoint`` of an integer vector (nm) by an angle in degrees, the result KiROUNDed.

    Same arithmetic as pcbnew: the angle is normalised to [0, 360); 0, 90,
    180 and 270 degrees are exact swaps; any other angle is
    ``x' = KiROUND(y sin + x cos)``, ``y' = KiROUND(y cos - x sin)`` with the
    angle in radians as ``degrees * (pi / 180)``. Used to rebuild the
    points KiCad itself computes from a legacy arc (`_legacy_arc_points`).
    """
    angle = degrees % 360.0
    if angle == 0.0:
        return x, y
    if angle == 90.0:
        return y, -x
    if angle == 180.0:
        return -x, -y
    if angle == 270.0:
        return -y, x
    radians = angle * (math.pi / 180.0)
    sine, cosine = math.sin(radians), math.cos(radians)
    return _kiround(y * sine + x * cosine), _kiround(y * cosine - x * sine)


def _vector_degrees(x: float, y: float) -> float:
    """KiCad's ``EDA_ANGLE( VECTOR2D )`` in degrees: exact on the axes and diagonals, else ``atan2``."""
    if x == 0.0 and y == 0.0:
        return 0.0
    if y == 0.0:
        return 0.0 if x >= 0 else -180.0
    if x == 0.0:
        return 90.0 if y >= 0 else -90.0
    if x == y:
        return 45.0 if x >= 0 else -135.0
    if x == -y:
        return -45.0 if x >= 0 else 135.0
    return math.atan2(y, x) * (180.0 / math.pi)


def _legacy_arc_points(centre: tuple, start: tuple, angle: float) -> tuple:
    """(start, mid, end) in mm of a KiCad 5 arc ``(start <centre>) (end <first point>) (angle <sweep>)``.

    Rebuilt with pcbnew's own integer arithmetic (review L4-8: before, such
    an arc read as raw text, so a KiCad 5 footprint differed from its own
    re-save on ``Edge.Cuts`` and copper): the centre and first point are
    loaded to nm; the end is the first point turned about the centre by
    the NEGATED sweep (``EDA_SHAPE::SetArcAngleAndEnd``, sweep kept in
    (-360, 360]); a negative sweep swaps start and end; the mid point is
    the start turned by minus half the arc angle measured back from the
    integer points (``GetArcMid``, ``CalcArcAngles``). Measured against
    kicad-cli 10.0 ``fp upgrade`` (``(angle 90)`` from (2, 0) about (0, 0)
    is re-saved start (2, 0), mid (1.414214, 1.414214), end (0, 2)).
    @note A declared limit: the points are KiCad's to within its own
        floating-point trigonometry; a replica can disagree by 1 nm on a
        rounding tie, which reads as a difference, never hides one.
    """
    cx, cy = _kiround(centre[0] * 1e6), _kiround(centre[1] * 1e6)
    sx, sy = _kiround(start[0] * 1e6), _kiround(start[1] * 1e6)
    sweep = angle
    while sweep < -360.0:
        sweep += 360.0
    while sweep > 360.0:
        sweep -= 360.0
    ex, ey = _rotate_units(sx - cx, sy - cy, -sweep)
    first, last = (sx, sy), (ex + cx, ey + cy)
    if angle < 0:
        first, last = last, first
    start_angle = _vector_degrees(first[0] - cx, first[1] - cy)
    end_angle = _vector_degrees(last[0] - cx, last[1] - cy)
    if end_angle == start_angle:
        end_angle = start_angle + 360.0
    while end_angle < start_angle:
        end_angle += 360.0
    mx, my = _rotate_units(first[0] - cx, first[1] - cy, -(end_angle - start_angle) / 2.0)
    return tuple((x / 1e6, y / 1e6) for x, y in (first, (mx + cx, my + cy), last))


def _arc_triplet(form) -> Optional[tuple]:
    """(start, mid, end) of an arc form: ``(start)(mid)(end)``, or a KiCad 5 ``(start c)(end p)(angle a)``.

    None when the points cannot be read. A KiCad 5 arc is rebuilt as pcbnew
    loads it (`_legacy_arc_points`); the form is told by its structure
    (an ``angle`` and no ``mid``), never by the file's version.
    """
    start, mid, end = _point(form, "start"), _point(form, "mid"), _point(form, "end")
    if mid is None:
        angle = _child(form, "angle")
        if start is None or end is None or angle is None or len(angle) < 2:
            return None
        try:
            sweep = float(angle[1])
        except (TypeError, ValueError):
            return None
        if not math.isfinite(sweep):
            return None
        return _legacy_arc_points(start, end, sweep)
    if None in (start, end):
        return None
    return (start, mid, end)

#: Default tolerance of `compare_footprints`, mm: 0, an EXACT comparison of
#: lengths that are first rounded as KiCad loads them (`_kicad_length`,
#: whole nanometres). Deliberately NOT a manufacturing tolerance -- no
#: published figure says how far a land may differ from the official
#: library and still be «the same footprint», and the official library may
#: differ ON PURPOSE (IPC-7351 lands against a datasheet's recommended
#: pattern, hand-soldering variants). It only separates «identical for
#: KiCad» from «different»; the deltas are always reported so the user
#: judges them. CONTRACT CHANGED 2026-11-21 (review L4-5): it was one
#: internal unit (1 nm) on UNROUNDED geometry while the pad settings were
#: rounded and exact -- two resolutions: 1 and 1.000001 mm compared equal
#: and so did 1.0000005 and 1.0000015, which KiCad loads as 1000001 and
#: 1000002 nm. A tolerance is applied only when the caller declares one.
DEFAULT_TOLERANCE_MM = 0.0

#: Float noise allowed on top of a tolerance, mm: the subtraction of two
#: six-decimal lengths of a few hundred mm is exact to ~1e-13 mm.
_FLOAT_NOISE_MM = 1e-9

#: Depth limit of nested library tables (KiCad 10 lets a table row of type
#: «Table» include another table): a runtime guard against a cycle the
#: `seen` set would miss through links, not a property of KiCad.
_MAX_TABLE_DEPTH = 8

#: Pad shapes that look the same after a half turn: their rotation is
#: compared modulo 180 degrees and a quarter turn swaps their sides. A pad of
#: one of these shapes with a chamfer is NOT symmetric (`_half_turn_symmetric`):
#: its cut corners move with a half turn.
_HALF_TURN_SYMMETRIC = frozenset({"circle", "rect", "oval", "roundrect"})


def _half_turn_symmetric(pad: "PadRecord") -> bool:
    """Whether a pad looks the same after a half turn: a symmetric shape without a chamfer or primitives.

    A trapezoid and a custom pad are never symmetric (their shapes are not
    in `_HALF_TURN_SYMMETRIC`); a chamfered rectangle or roundrect is not
    either, even when its cut corners happen to be opposite (a declared
    simplification: the rotation is then compared modulo 360, which can
    only report a difference, never hide one).
    """
    return pad.shape in _HALF_TURN_SYMMETRIC and pad.chamfer is None and not pad.primitives

#: Courtyard layers whose bounding boxes are compared.
COURTYARD_LAYERS = ("F.CrtYd", "B.CrtYd")


class FootprintReadError(ValueError):
    """@brief A footprint text that cannot be compared: not one ``(footprint ...)`` or a malformed pad.

    @param code Stable id of the cause: «not_footprint», «parse», «pad».
    @param detail Untranslated technical detail (a pad number, the parser's
        message), for logs only.
    """

    def __init__(self, code: str, detail: str = ""):
        """@brief Keep the cause code and the technical detail.

        @param code See the class.
        @param detail See the class.
        """
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PadRecord:
    """@brief One pad of a .kicad_mod as the comparison reads it, footprint frame, mm.

    @note ``x, y`` is the pad position (the hole of a drilled pad);
        ``rotation`` is in degrees, KiCad's convention (counter-clockwise on
        a y-down board); ``width``/``height`` are the pad's own X/Y sizes
        before that rotation; ``drill`` is (X, Y) of the hole in the pad's
        frame, a round hole repeating its diameter, None without a drill;
        ``drill_offset`` moves the copper relative to the hole, pad frame;
        ``corner_radius`` is the roundrect ratio times the smaller side,
        None for other shapes.
    @note Added 2026-11-21 (review K7-2): ``chamfer`` is (ratio or None,
        frozenset of KiCad corner tokens) of a chamfered pad, None without
        an effective chamfer; ``rect_delta`` is the trapezoid's (dx, dy) in
        the pad frame, (0, 0) for other shapes; ``primitives`` the custom
        pad's primitives as canonical geometry (`_primitive_record`), pad
        frame; ``settings`` every OTHER sub-form of the pad (mask, paste,
        clearance, zone connection, custom-pad options, padstack, ...) as
        (name, canonical text) pairs sorted, KiCad's written defaults
        dropped (`_DEFAULT_PAD_FORMS`); the fabrication property is NOT
        among them (``fabrication``, below). Before, the comparison read
        none of them and called pads with different copper «the same».
    @note CONTRACT CHANGED 2026-11-21 (review L4-5, L4-6): every length
        (position, size, drill, copper offset, trapezoid delta, corner
        radius, primitive points) is rounded as KiCad loads it
        (`_kicad_length`, whole nanometres); ``rotation`` is the angle at
        KiCad's written resolution (`_pure_number`) modulo 360; the
        roundrect ratio behind ``corner_radius`` is clamped to [0, 0.5]
        as KiCad clamps it on load (measured: ``(roundrect_rratio 0.7)``
        is re-saved 0.5).
    @note Added 2026-11-21 (review E-R1/E-R3): ``shape`` is the shape KiCad
        LOADS (`_effective_pad_shape`: a non-custom pad that lists chamfered
        corners is KiCad's chamfered rectangle, a «roundrect»);
        ``fabrication`` holds the pad's fabrication properties
        (``(property pad_prop_bga)``, KiCad's «Fabrication property» field)
        as sorted tokens, kept OUT of ``settings``: they change no copper,
        mask or paste, so they never make the copper differ
        (`PadDelta.fabrication`). CONTRACT CHANGED 2026-11-21 (review
        RK3-F7): read as KiCad 10 loads it (`_pad_fabrication`), so at most
        one token -- the last one KiCad keeps -- and none for a token KiCad
        drops.
    @note Added 2026-11-21 (review LIB4-F3): in a legacy file (no version,
        or version up to `_LAST_LEGACY_SPOKE_VERSION`) the ABSENT spoke
        angle of a custom pad with a circular anchor is KiCad's old default,
        90 degrees, and is recorded in ``settings`` as the explicit
        ``thermal_bridge_angle`` KiCad 10 writes on re-save.
    @note Added 2026-11-22 (review of the RN3 fix): ``inherited_zone_connect``
        is the canonical text of the footprint-level ``zone_connect`` the
        pad inherits because it writes none of its own (KiCad's pad
        «inherited» zone connection), None when the footprint sets none or
        the pad overrides it; `_can_have_spokes` reads it.
    """

    number: str
    pad_type: str
    shape: str
    x: float
    y: float
    rotation: float
    width: float
    height: float
    drill: Optional[tuple]
    drill_offset: tuple
    layers: frozenset
    corner_radius: Optional[float]
    chamfer: Optional[tuple] = None
    rect_delta: tuple = (0.0, 0.0)
    primitives: tuple = ()
    settings: tuple = ()
    fabrication: tuple = ()
    inherited_zone_connect: Optional[str] = None


@dataclass(frozen=True)
class FootprintRecord:
    """@brief The parts of one footprint the comparison reads.

    @param name The ``(footprint "...")`` name.
    @param pads Every pad, in file order.
    @param courtyards {layer: (x0, y0, x1, y1)} bounding box of the graphics
        on each courtyard layer (`COURTYARD_LAYERS`) that has some, mm, line
        centres (the stroke width is not counted).
    @param settings Footprint-level forms that change copper, mask or paste
        (`FOOTPRINT_SETTING_FORMS`), as (name, canonical text) pairs sorted.
    @param graphics {aspect: tuple of records} of the graphics drawn on a
        copper, mask, paste or ``Edge.Cuts`` layer (aspect = the layer name;
        records of `_graphic_record`: canonical geometry, or («raw», text)
        when it cannot be read) and of the footprint's zones (aspect «zone»,
        records of `_zone_record`), footprint frame. CONTRACT CHANGED
        2026-11-21 (review E-R2/E-R4/E-R5): geometry records instead of
        canonical texts, ``Edge.Cuts`` added.
    """

    name: str
    pads: tuple
    courtyards: Mapping
    settings: tuple = ()
    graphics: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class PadDelta:
    """@brief The comparison of one generated pad with the reference pad of the same number.

    @param number Pad number («» for an unnumbered pad).
    @param pad_type The reference pad's type (to name an unnumbered pad).
    @param centre (dx, dy) reference minus aligned generated centre, mm,
        after the origin offset.
    @param size ((w, h) generated, (w, h) reference) in the board frame of
        the reference, mm.
    @param drill (generated (w, h) or None, reference (w, h) or None).
    @param drill_offset (generated (dx, dy), reference (dx, dy)), board frame.
    @param shape (generated, reference) KiCad shape tokens.
    @param pad_type_pair (generated, reference) pad types.
    @param layers (generated, reference) sorted layer tuples.
    @param rotation (generated, reference) degrees after the alignment,
        normalised by the shape's symmetry. CONTRACT CHANGED 2026-11-22
        (review RN3-F3): for two round pads (`_rotation_free`, normalised
        to 0) whose rotations turn their thermal spokes apart, «rotation»
        is in `differences` and this pair holds their aligned rotations
        in [0, 360) (`_spoke_delta`); otherwise it stays (0, 0) for them.
    @param corner_radius (generated, reference) mm or None.
    @param differences Names of the aspects that differ beyond the
        tolerance, in a fixed order: «centre», «size», «drill»,
        «drill_offset», «shape», «type», «layers», «rotation»,
        «corner_radius», «chamfer», «rect_delta», «primitives»,
        «settings». Empty when the pads are the same.
    @param chamfer (generated, reference) `PadRecord.chamfer`, the
        generated one mirrored with the footprint (left and right corners
        swapped), both with their corners brought to the pad's rotation
        in [0, 90) (`_board_pad`, review E-R8).
    @param rect_delta (generated, reference) trapezoid deltas, pad frame,
        the generated one mirrored with the footprint.
    @param primitives (generated count, reference count) of custom-pad
        primitives; «primitives» in `differences` when the two sets of
        canonical geometries do not match one to one (`_primitives_match`).
    @param settings ((name, generated text or None, reference text or None),
        ...) the other pad sub-forms that differ (`PadRecord.settings`).
        CONTRACT CHANGED 2026-11-21 (review RK3-F8): an absent
        ``thermal_bridge_angle`` is KiCad's default for that pad, a
        `DefaultValue` («45» or «90»), never None. CONTRACT CHANGED
        2026-11-22 (review RN3-F2/F3): the spoke angle is listed only when
        the spokes point another way modulo 90 degrees (`_spoke_delta`), a
        mirrored generated angle off the 45-degree grid written negated
        («-30»), the direction it has in the reference's frame.
    @param fabrication (generated, reference) `PadRecord.fabrication`
        tokens. NEVER part of `differences` (review E-R1): a fabrication
        property changes no copper; the row reports it apart.
    @param uncompared Pad settings left uncompared when the two pads'
        own frames differ: the settings given in the pad's own frame
        (`_PAD_FRAME_SETTINGS`, a padstack's per-layer shapes, sizes and
        offsets, the thermal spoke angle) under a mirror (review E-R9), or
        when the quarter-turn normalisation of `_board_pad` dropped a
        different number of quarters on the two pads (review L4-3: their
        main sizes are swapped to compare, the padstack's are not); empty
        when both pads share one frame. CONTRACT CHANGED 2026-11-22
        (review N3-3, then RN3-F2/F3): the spoke angle is compared in
        every frame whenever both effective angles are numbers
        (`_spoke_delta`: the four spokes repeat every quarter turn and a
        mirror negates their direction, measured with kicad-cli); it is
        left out only when an angle cannot be read as one number.
    @param position (x, y) mm of the GENERATED pad in its own footprint's
        frame (before any alignment), as the component's footprint shows
        it; None from an older caller. Added 2026-11-21 (review LIB4-F4):
        it names one pad among several of the same number.
    """

    number: str
    pad_type: str
    centre: tuple
    size: tuple
    drill: tuple
    drill_offset: tuple
    shape: tuple
    pad_type_pair: tuple
    layers: tuple
    rotation: tuple
    corner_radius: tuple
    differences: tuple
    chamfer: tuple = (None, None)
    rect_delta: tuple = ((0.0, 0.0), (0.0, 0.0))
    primitives: tuple = (0, 0)
    settings: tuple = ()
    fabrication: tuple = ((), ())
    uncompared: tuple = ()
    position: Optional[tuple] = None


@dataclass(frozen=True)
class CourtyardDelta:
    """@brief The courtyard bounding box of one layer on both sides, after the alignment.

    @param layer «F.CrtYd» or «B.CrtYd».
    @param generated (x0, y0, x1, y1) of the aligned generated footprint, or
        None when it draws no courtyard on that layer.
    @param reference (x0, y0, x1, y1) of the reference, or None.
    @param delta (dx0, dy0, dx1, dy1) reference minus generated, None when
        one side has no box.
    @param different True when one side has no box or a side of the box
        moved beyond the tolerance.
    """

    layer: str
    generated: Optional[tuple]
    reference: Optional[tuple]
    delta: Optional[tuple]
    different: bool


@dataclass(frozen=True)
class FootprintComparison:
    """@brief Result of `compare_footprints`.

    @param generated_name Name of the generated footprint.
    @param reference_name Name of the reference footprint.
    @param tolerance_mm The tolerance used.
    @param rotation_deg Quarter turn, KiCad's convention, that the generated
        footprint (after `mirrored`) needs to match the reference: 0, 90,
        180 or 270.
    @param mirrored True when the generated footprint matches only mirrored
        (X negated): typically a bottom view read as a top view.
    @param transform_determined False when fewer than two pad positions are
        shared by number: then no turn, mirror or origin offset is looked
        for (one pad cannot tell them apart from a moved pad).
    @param origin_offset (ox, oy) mm: where the generated footprint's origin
        falls in the reference's frame after the turn -- the per-axis median
        of the pad offsets when it is a shift common to every pad
        (`_common_offset`), else (0, 0) and the pads carry their own deltas.
    @param pads One `PadDelta` per pad matched by number, natural number order.
    @param only_generated Numbers of generated pads with no reference pad of
        the same number (one entry per unmatched pad).
    @param only_reference Numbers of reference pads with no generated pad.
    @param courtyards One `CourtyardDelta` per courtyard layer either side draws.
    @param anchors How many pad positions decided the alignment.
    @param footprint_differences ((aspect, generated text or None, reference
        text or None), ...) footprint-level settings (`FOOTPRINT_SETTING_FORMS`)
        and graphics on copper, mask, paste or ``Edge.Cuts`` layers or zones
        that differ; for a graphic aspect (a layer name, or «zone») the
        texts are how many of its items found NO partner on the other side
        (`_unmatched`), compared by geometry after the same alignment as the
        pads (CONTRACT CHANGED 2026-11-21, review E-R2/E-R4/E-R5: before,
        canonical texts compared only without an alignment, and the item
        counts).
    @param uncompared Aspects present on either side that could not be
        compared: a layer or «zone» whose items include one with unreadable
        geometry while the footprints needed a turn, a mirror or an origin
        offset; «pad:<setting>» for a pad setting given in the pad's frame
        under a mirror or a different number of quarters dropped
        (`PadDelta.uncompared`). Never empty while they exist, so the row
        names them. The spoke angle is named here exactly when it is not
        compared: its effective values (KiCad's default when absent) are
        compared in every frame as spoke directions modulo 90 degrees
        whenever both read as numbers (review N3-3, RN3-F2/F3,
        `_spoke_delta`), so a frame change never hides a difference.
    @param zone_aspects Names of what differs between the zones left
        without a partner, paired as closely as possible (`_zone_aspects`):
        «layers», «outline», or a zone setting's KiCad token
        («keepout», «connect_pads», «fill», «min_thickness»...); empty when
        every zone has its partner or one side has none left.
    @param only_generated_positions (x, y) mm of each `only_generated` pad
        in the generated footprint's frame, same order; empty from an older
        caller. Added 2026-11-21 (review LIB4-F4).
    @param only_reference_positions (x, y) mm of each `only_reference` pad
        in the reference footprint's frame, same order; empty from an older
        caller (review LIB4-F4).
    @param only_generated_indices Index of each `only_generated` pad in the
        compared generated `FootprintRecord.pads`, same order; empty from an
        older caller. Added 2026-11-22 (review N3-5): it lets the caller
        compare the unmatched pads apart without guessing a pad from its
        number and position (two stacked lands share both).
    @param only_reference_indices Index of each `only_reference` pad in the
        reference `FootprintRecord.pads`, same order; empty from an older
        caller (review N3-5).
    """

    generated_name: str
    reference_name: str
    tolerance_mm: float
    rotation_deg: int
    mirrored: bool
    transform_determined: bool
    origin_offset: tuple
    pads: tuple
    only_generated: tuple
    only_reference: tuple
    courtyards: tuple
    anchors: int
    footprint_differences: tuple = ()
    uncompared: tuple = ()
    zone_aspects: tuple = ()
    only_generated_positions: tuple = ()
    only_reference_positions: tuple = ()
    only_generated_indices: tuple = ()
    only_reference_indices: tuple = ()

    @property
    def fabrication_pads(self) -> tuple:
        """@brief The matched pads whose fabrication properties differ (review E-R1).

        @return The `PadDelta` entries whose two `fabrication` token tuples
            differ, in `pads` order. They never make the comparison not
            `identical`: a fabrication property changes no copper.
        """
        return tuple(pad for pad in self.pads if pad.fabrication[0] != pad.fabrication[1])

    @property
    def output_fabrication_pads(self) -> tuple:
        """@brief The matched pads whose fabrication properties differ in a way that changes DRC or outputs (review L4-4).

        @return The `fabrication_pads` entries for which
            `fabrication_changes_outputs` is True (a castellated, fiducial,
            test-point or press-fit property, or any property not declared
            informational), in `pads` order. They still leave `identical`
            True -- the copper is the same -- but the component check makes
            its row a WARN.
        """
        return tuple(pad for pad in self.fabrication_pads if fabrication_changes_outputs(pad.fabrication))

    @property
    def origin_moved(self) -> bool:
        """@brief Tell whether the origin offset exceeds the tolerance on either axis.

        @return True when |ox| or |oy| is beyond the tolerance.
        """
        return any(abs(value) > self.tolerance_mm + _FLOAT_NOISE_MM for value in self.origin_offset)

    @property
    def differing_pads(self) -> tuple:
        """@brief The matched pads that differ.

        @return The `PadDelta` entries with at least one difference, in `pads` order.
        """
        return tuple(pad for pad in self.pads if pad.differences)

    @property
    def moved_pads(self) -> tuple:
        """@brief The matched pads whose centre differs after the alignment.

        @return The `PadDelta` entries with a «centre» difference, in `pads` order.
        """
        return tuple(pad for pad in self.pads if "centre" in pad.differences)

    @property
    def identical(self) -> bool:
        """@brief True when nothing differs beyond the tolerance and no alignment was needed.

        @return False with a turn, a mirror, an origin offset, a pad on one
            side only, a differing pad (any of its aspects, chamfers,
            trapezoid deltas, custom primitives and pad settings included),
            a differing courtyard, a differing footprint-level setting or
            copper/mask/paste/Edge.Cuts graphic or zone, or an aspect left
            uncompared. Differing fabrication properties alone keep it
            True (`fabrication_pads`, review E-R1): the copper is the same.
        """
        return (self.rotation_deg == 0 and not self.mirrored and not self.origin_moved
                and not self.only_generated and not self.only_reference
                and not self.differing_pads
                and not any(courtyard.different for courtyard in self.courtyards)
                and not self.footprint_differences and not self.uncompared)


# ── reading ─────────────────────────────────────────────────────────────

def _number_text(value) -> str:
    """A pad number as KiCad text: a bare number read as a float gives «1», never «1.0»."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value).strip()


def _child(form, name):
    """First direct sub-form of `form` named `name`, or None."""
    return next((item for item in form if isinstance(item, list) and item and item[0] == name), None)


def _children(form, name):
    """Every direct sub-form of `form` named `name`."""
    return [item for item in form if isinstance(item, list) and item and item[0] == name]


def _finite(values, count, what: str) -> list:
    """The first `count` values as finite floats; FootprintReadError «pad» otherwise."""
    try:
        numbers = [float(value) for value in values[:count]]
    except (TypeError, ValueError):
        raise FootprintReadError("pad", what) from None
    if len(numbers) != count or not all(math.isfinite(value) for value in numbers):
        raise FootprintReadError("pad", what)
    return numbers


#: KiCad's layer wildcards on the two outer sides (``*.Mask`` = front and
#: back mask). ``*.Cu`` is NOT expanded: it also means the inner copper
#: layers, which an explicit «F.Cu B.Cu» does not.
_SIDE_WILDCARDS = re.compile(r"^\*\.(?!Cu$)(.+)$")


def _layers(names) -> frozenset:
    """Canonical layer set of a pad: «*.Mask» as «F.Mask» + «B.Mask», «F&B.Cu» as «F.Cu» + «B.Cu»."""
    found = set()
    for name in names:
        text = str(name)
        wildcard = _SIDE_WILDCARDS.match(text)
        if wildcard:
            found.update({f"F.{wildcard.group(1)}", f"B.{wildcard.group(1)}"})
        elif text.startswith("F&B."):
            found.update({f"F.{text[4:]}", f"B.{text[4:]}"})
        else:
            found.add(text)
    return frozenset(found)


#: Sub-forms of a pad read structurally by `_pad_record` (geometry), so not
#: compared again as settings.
_STRUCTURAL_PAD_FORMS = frozenset({"at", "size", "drill", "layers", "roundrect_rratio",
                                   "chamfer_ratio", "chamfer", "rect_delta", "primitives"})

#: Sub-forms of a pad that are no property of the land: identifiers and the
#: netlist attributes a board assigns (a library footprint carries none).
_IGNORED_PAD_FORMS = frozenset({"uuid", "tstamp", "net", "pinfunction", "pintype"})

#: Pad sub-forms KiCad writes with the value it also assumes when the form
#: is absent, or reads as «not set»: an explicit «(remove_unused_layers no)»
#: -- written on 110 307 pads of the KiCad 10 library, counted 2026-11-21 --
#: is the same pad as one without the form. Measured with kicad-cli 10.0
#: ``fp upgrade --force`` (2026-11-21, review E-R3): «(zone_connect -1)»
#: (KiCad's «inherited», the rule of `core.footprint`), «(die_length 0)» and
#: «(die_delay 0)» are dropped on save. The thermal spoke angle's default
#: depends on the shape (`_default_spoke_angle`).
_DEFAULT_PAD_FORMS = frozenset({("remove_unused_layers", "no"), ("keep_end_layers", "no"),
                                ("zone_connect", "-1"), ("die_length", "0"), ("die_delay", "0")})

#: Pad sub-form holding a fabrication property (``(property pad_prop_bga)``,
#: KiCad's pad «Fabrication property»): read into `PadRecord.fabrication`,
#: never into the copper settings (review E-R1).
_FABRICATION_PAD_FORM = "property"

#: Fabrication properties that are INFORMATION only (review L4-4, user
#: decision of 2026-11-21): ``pad_prop_bga`` and ``pad_prop_heatsink``
#: (73 761 and 6 563 pads of the KiCad 10 library, never written by the
#: generators) only label the land. Every OTHER token -- castellated,
#: fiducial (global or local), test point, press-fit, mechanical, and any
#: token a later KiCad adds -- is taken as one that MAY change KiCad's DRC
#: or its assembly and fabrication outputs (castellated pads may cross the
#: board edge in DRC, fiducials and test points are listed in the position
#: and test files): fail-safe, a difference in one makes the comparison
#: row a WARN. ``pad_prop_mechanical`` is in that set by the fail-safe
#: rule, NOT by a measured effect: a kicad-cli 10 test on a minimal board
#: (2026-11-21) showed no effect of «meccanico» (mechanical) on DRC,
#: IPC-D-356, position or drill files, so the row says such properties
#: «possono cambiare» (may change) them (user decision of 2026-11-21,
#: review RK3-F5), never that they do. Keeping it a WARN is a declared
#: choice, CONFIRMED by the user on 2026-11-21 (review LIB4-F1, option b:
#: 264 pads of 75 library connectors -- USB, Molex, SATA, coaxial -- carry
#: it). Since no generator of KiCadGen writes any pad fabrication property,
#: the row names each differing property by its own label and says it can
#: be set only in KiCad's footprint editor
#: (`component_check._fabrication_remedy`).
INFORMATION_FABRICATION_PROPERTIES = frozenset({"pad_prop_bga", "pad_prop_heatsink"})

#: The pad fabrication property tokens KiCad 10's loader knows (review
#: RK3-F7, measured with kicad-cli 10.0 ``fp upgrade --force``, 2026-11-21:
#: each is kept on a re-save, an unknown or upper-case token is dropped).
KICAD_FABRICATION_PROPERTIES = frozenset({
    "pad_prop_bga", "pad_prop_fiducial_glob", "pad_prop_fiducial_loc", "pad_prop_testpoint",
    "pad_prop_heatsink", "pad_prop_castellated", "pad_prop_mechanical", "pad_prop_pressfit"})

#: A token spelled like KiCad's own fabrication property keywords
#: (lowercase, case-sensitive like KiCad's lexer): one KiCad 10 does not
#: know is kept as a property a later KiCad may add (`_pad_fabrication`,
#: declared fail-safe).
_FUTURE_FABRICATION_TOKEN = re.compile(r"^pad_prop_[a-z0-9_]+$")


def fabrication_changes_outputs(pair) -> bool:
    """@brief Whether a pad's two fabrication property sets differ in a property that changes DRC or outputs.

    @param pair (generated tokens, reference tokens), `PadDelta.fabrication`.
    @return True when a token present on ONE side only is not in
        `INFORMATION_FABRICATION_PROPERTIES` (review L4-4); False for equal
        sets or a difference of informational tokens only.
    """
    mine, theirs = (frozenset(str(token) for token in side) for side in pair)
    return any(token not in INFORMATION_FABRICATION_PROPERTIES for token in mine ^ theirs)

#: Pad settings given in the pad's OWN frame whose meaning a mirror changes
#: (a padstack's per-layer shapes, sizes and offsets; the spoke angle of
#: the thermal relief): under a mirrored alignment they are named as not
#: compared, never compared unmirrored (review E-R9); so they are when the
#: two pads' frames differ by the quarter turns `_board_pad` drops (L4-3).
#: The spoke angle leaves this set whenever both angles are numbers: it is
#: then compared as a board direction modulo 90 degrees (`_spoke_delta`,
#: review RN3-F2/F3); only an unreadable angle stays uncompared here.
_PAD_FRAME_SETTINGS = frozenset({"padstack", "thermal_bridge_angle"})

#: KiCad's default chamfer ratio and corner-radius ratio of a pad that lists
#: chamfered corners without them. Measured with kicad-cli 10.0 ``fp
#: upgrade --force`` (2026-11-21): «rect ... (chamfer top_left)» is re-saved
#: «roundrect ... (roundrect_rratio 0.25) (chamfer_ratio 0.2) (chamfer
#: top_left)», and so are a circle, an oval and a trapezoid listing corners
#: (pcbnew turns any of them into its chamfered rectangle, whose corners
#: are also rounded by the pad's corner ratio, 0.25 by default).
_DEFAULT_CHAMFER_RATIO = 0.2
_DEFAULT_ROUNDRECT_RATIO = 0.25

#: The largest roundrect corner ratio KiCad keeps: a larger one is clamped
#: on load (measured with kicad-cli 10.0 ``fp upgrade --force``, 2026-11-21:
#: ``(roundrect_rratio 0.7)`` re-saved ``0.5``; review L4-6). The chamfer
#: ratio is NOT clamped on save (``(chamfer_ratio 0.8)`` kept as written).
_MAX_ROUNDRECT_RATIO = 0.5

#: Footprint-level forms that change the copper, mask or paste of every pad
#: that does not override them (KiCad's footprint «Clearance overrides and
#: settings»), and the net-tie and jumper groups that change which pads are
#: joined (``jumper_pad_groups`` and ``duplicate_pad_numbers_are_jumpers``,
#: KiCad 9+, added 2026-11-21, review E-R10).
FOOTPRINT_SETTING_FORMS = frozenset({"solder_mask_margin", "solder_paste_margin",
                                     "solder_paste_margin_ratio", "solder_paste_ratio",
                                     "clearance", "zone_connect", "thermal_width", "thermal_gap",
                                     "net_tie_pad_groups", "jumper_pad_groups",
                                     "duplicate_pad_numbers_are_jumpers"})

#: Footprint-level forms written with the value KiCad assumes without them
#: (measured with kicad-cli 10.0, 2026-11-21: «(zone_connect -1)» dropped,
#: «(duplicate_pad_numbers_are_jumpers no)» added on every save).
_DEFAULT_FOOTPRINT_FORMS = frozenset({("zone_connect", "-1"), ("duplicate_pad_numbers_are_jumpers", "no")})

#: Layers whose graphics are copper, mask or paste (``F.Cu``, ``In1.Cu``,
#: ``B.Mask``, ``F.Paste``...): compared as the copper they draw.
_PROCESS_LAYER = re.compile(r"^(?:[A-Za-z0-9&*]+\.)?(?:Cu|Mask|Paste)$")

#: The board outline layer: graphics on it cut the board (a slot, a notch,
#: a module's own outline), compared by geometry like copper (review E-R4:
#: before, removing 23 of its items still read «Uguale»). Its line width
#: and fill are NOT compared: KiCad cuts along the line's centre.
_EDGE_LAYER = "Edge.Cuts"

#: Every copper layer KiCad expands ``*.Cu`` into in a ZONE's layer list
#: (measured with kicad-cli 10.0, 2026-11-21: «(layers "*.Cu")» re-saved as
#: F.Cu, B.Cu, In1.Cu ... In30.Cu). Pads keep ``*.Cu`` as written (`_layers`).
_ALL_COPPER = ("F.Cu", "B.Cu", *(f"In{index}.Cu" for index in range(1, 31)))

#: Zone sub-forms that are no property of the copper or of the rule area:
#: identifiers, the board's net, the zone's display name, the outline's
#: hatch drawing in the editor, and fill RESULTS (recomputed by KiCad).
_IGNORED_ZONE_FORMS = frozenset({"uuid", "tstamp", "net", "net_name", "name", "hatch",
                                 "filled_polygon", "fill_segments", "polygon", "layer", "layers"})

#: Zone sub-forms written with the value KiCad assumes without them,
#: measured with kicad-cli 10.0 ``fp upgrade --force`` on the 63 library
#: footprints whose zones changed on a re-save (2026-11-21, review E-R2):
#: «(filled_areas_thickness no)» and «(priority 0)» dropped,
#: «(island_removal_mode 0)» added inside «fill», «(placement (enabled no)
#: (sheetname ""))» added to a rule area.
_DEFAULT_ZONE_FORMS = frozenset({("filled_areas_thickness", "no"), ("priority", "0")})

#: KiCad chamfer corner tokens and their partner across the pad's local
#: Y axis: a mirrored footprint (X negated) swaps left and right.
_CHAMFER_MIRROR = {"top_left": "top_right", "top_right": "top_left",
                   "bottom_left": "bottom_right", "bottom_right": "bottom_left"}

#: Where each chamfered corner of a pad goes when ONE quarter turn moves
#: from the pad's rotation into its frame (rotation r, size (w, h) -> the
#: same copper as rotation r - 90, size (h, w)): a local point p becomes
#: `_turn`(p, 1) = (py, -px), so top-left (-, -) becomes bottom-left (-, +).
#: Used to bring every rectangle-like pad to a rotation in [0, 90) (review
#: E-R8: before, a chamfered pad turned by 90 or 180 degrees read as a
#: different pad).
_CHAMFER_QUARTER = {"top_left": "bottom_left", "top_right": "top_left",
                    "bottom_right": "top_right", "bottom_left": "bottom_right"}


def _canonical(item, pure: bool = False):
    """A parsed S-expression item as a hashable canonical value, identifiers dropped.

    Lists become tuples without their ``uuid``/``tstamp`` sub-forms;
    numbers are canonicalised as KiCad stores them: a length to whole
    nanometres with KiROUND (`_kicad_length`, KiCad's internal unit, see
    `KICAD_INTERNAL_UNIT_MM`), the numbers of a pure-number form (a ratio,
    an angle, `_PURE_NUMBER_FORMS`) to `KICAD_PURE_NUMBER_DIGITS`
    significant digits (`_pure_number`), so «0.05» and «0.050000» are one
    value; text stays text.
    """
    if isinstance(item, list):
        inner = pure or (bool(item) and isinstance(item[0], str) and item[0] in _PURE_NUMBER_FORMS)
        return tuple(_canonical(child, inner) for child in item
                     if not (isinstance(child, list) and child and child[0] in ("uuid", "tstamp")))
    if isinstance(item, float):
        return _pure_number(item) if pure else _kicad_length(item)
    return str(item)


def _canonical_text(value) -> str:
    """A canonical value as compact S-expression text, for the row and for ordering."""
    if isinstance(value, tuple):
        return "(" + " ".join(_canonical_text(child) for child in value) + ")"
    if isinstance(value, float):
        # The shortest text that reads back as the same float, in plain
        # notation (never «1e-06»): the text is also what two settings are
        # compared by, so it must never merge distinct canonical values.
        text = format(Decimal(repr(value)), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return "0" if text in ("", "-0") else text
    return str(value)


def _stroke_width(form) -> float:
    """Line width of a graphic primitive: ``(width w)`` or ``(stroke (width w))``, 0 when absent."""
    width = _child(form, "width")
    if width is None:
        stroke = _child(form, "stroke")
        width = None if stroke is None else _child(stroke, "width")
    try:
        return _kicad_length(float(width[1])) if width is not None and len(width) > 1 else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


#: The line width KiCad gives an UNFILLED graphic or custom-pad primitive
#: written with width 0 (or none), mm. Measured with kicad-cli 10.0 ``fp
#: upgrade --force`` (2026-11-21, review RK3-F3): a line, arc, curve, and an
#: unfilled rectangle, circle or polygon of width 0 are re-saved
#: ``(width 0.1)``, on every layer tried (F.Cu, B.Cu, F.Mask, F.Paste,
#: F.SilkS, Edge.Cuts) and at every file version tried (none, 20211014,
#: 20260206); a FILLED shape keeps width 0.
_ZERO_WIDTH_OUTLINE_MM = 0.1

#: Primitive kinds KiCad fills when the file gives no ``(fill ...)``
#: (`_filled`): a polygon always, a rectangle and a circle only with width
#: 0. Measured (review RK3-F3, see `_filled`).
_FILLED_WITHOUT_TOKEN = frozenset({"gr_poly"})
_FILLED_AT_ZERO_WIDTH = frozenset({"gr_rect", "gr_circle"})

#: Primitive kinds whose unfilled outline KiCad widens to
#: `_ZERO_WIDTH_OUTLINE_MM` when the file gives width 0 or a negative width
#: (measured for each, review M3-6: ``(width -0.2)`` on an unfilled line,
#: arc, rectangle, circle or polygon is re-saved ``(width 0.1)``).
_OUTLINE_KINDS = frozenset({"gr_line", "gr_arc", "gr_curve", "gr_rect", "gr_circle", "gr_poly"})

#: The hatched fill tokens of KiCad 10 graphics. Measured with kicad-cli
#: 10.0 ``fp upgrade --force`` (2026-11-22, review M3-6): on a footprint
#: graphic (``fp_rect``, ``fp_circle``, ``fp_poly``) each is kept as
#: written with its width (0 stays 0, never widened), so it is a fill state
#: of its own, neither filled nor an outline; on a custom-pad primitive it
#: is re-saved ``(fill no)`` with the width as written, and that file is
#: re-saved ``(width 0.1)`` when the width was 0 (a second ``fp upgrade``).
#: Declared choice where KiCad's first save is not idempotent: the record
#: follows the file KiCad WRITES (here an unfilled primitive, widened like
#: any other), so a file and its own re-save always compare equal.
_HATCH_FILLS = frozenset({"hatch", "reverse_hatch", "cross_hatch"})

#: Primitive kinds KiCad never writes a fill for (measured, review M3-6: a
#: line or an arc given ``(fill yes)`` and width -0.2 is re-saved without
#: the token -- width -0.2 on a footprint, 0 in a pad -- and that file
#: then loads unfilled and 0.1 mm wide). Their fill token is ignored, by
#: the declared choice of `_HATCH_FILLS`.
_NEVER_FILLED = frozenset({"gr_line", "gr_arc", "gr_curve"})


def _fill_token(form) -> Optional[str]:
    """The ``(fill ...)`` token of a graphic primitive as written, casefolded; None without one."""
    fill = _child(form, "fill")
    return str(fill[1]).casefold() if fill is not None and len(fill) > 1 else None


def _filled(form, kind: Optional[str] = None, width: float = 0.0, in_pad: bool = False):
    """Whether a graphic primitive is filled AS KICAD LOADS IT (review RK3-F3, M3-6).

    An explicit ``(fill yes)`` or ``(fill solid)`` fills, ``(fill no)`` or
    ``(fill none)`` does not (KiCad 6-10 spellings). Without the token,
    measured with kicad-cli 10.0 ``fp upgrade --force`` (2026-11-21) at the
    file versions none (KiCad 5 ``module``), 20211014, 20211015, 20221018,
    20240108 and 20260206, alike: a polygon (``gr_poly`` pad primitive,
    ``fp_poly`` on a copper, mask, paste or silk layer) is re-saved
    ``(fill yes)`` whatever its width; a rectangle or a circle is filled
    when its width is EXACTLY 0 (a negative width is re-saved ``(fill no)``,
    measured 2026-11-22) and not otherwise; a line, an arc and a curve never.
    A hatched fill (`_HATCH_FILLS`) is returned as its own token on a
    footprint graphic and as False on a custom-pad primitive; a line, an
    arc or a curve is never filled, whatever its token (`_NEVER_FILLED`;
    measured, review M3-6). Before, every primitive without the token read
    unfilled, so a KiCad 5 custom pad and its KiCad 10 re-save compared
    different.
    @param form The primitive's parsed form.
    @param kind Its ``gr_*`` kind (``fp_*`` already renamed), None for
        the explicit token only.
    @param width Its line width, mm (`_stroke_width`).
    @param in_pad True for a custom-pad primitive, False for a footprint
        graphic (they load a hatched fill differently).
    @return True (solid), False (unfilled) or the hatch token of a
        footprint graphic («hatch», «reverse_hatch», «cross_hatch»).
    """
    if kind in _NEVER_FILLED:
        return False
    token = _fill_token(form)
    if token is not None:
        if token in _HATCH_FILLS:
            return False if in_pad else token
        return token in ("yes", "solid", "true")
    if kind in _FILLED_WITHOUT_TOKEN:
        return True
    return kind in _FILLED_AT_ZERO_WIDTH and width == 0


def _poly_points(pts) -> Optional[list]:
    """The points of a ``(pts ...)`` form in order; an ``(arc start mid end)`` entry gives its three points."""
    points = []
    for item in pts[1:]:
        if not isinstance(item, list) or not item:
            continue
        if item[0] == "xy":
            point = _xy(item)
            if point is None:
                return None
            points.append(point)
        elif item[0] == "arc":
            for name in ("start", "mid", "end"):
                point = _point(item, name)
                if point is None:
                    return None
                points.append(point)
        else:
            return None
    return points


def _rect_radius(form) -> float:
    """The corner radius of a rectangle graphic, ``(radius r)`` (KiCad 10), mm as KiCad loads it; 0 without one."""
    radius = _child(form, "radius")
    try:
        value = float(radius[1]) if radius is not None and len(radius) > 1 else 0.0
    except (TypeError, ValueError):
        return 0.0
    return max(_kicad_length(value), 0.0) if math.isfinite(value) else 0.0


def _primitive_record(form, in_pad: bool = False) -> tuple:
    """One custom-pad primitive or footprint graphic as canonical geometry (kind, width, filled, points, radius), mm.

    Kinds: «line» (start, end), «rect»/«bbox» (two corners), «circle»
    (centre, a point on it), «arc» (start, mid, end; a KiCad 5 arc rebuilt
    as pcbnew loads it, `_arc_triplet`), «poly» (every vertex) and «curve»
    (four control points). Every length is rounded as KiCad loads it
    (`_kicad_length`). ``radius`` is the corner radius of a rectangle
    (``(radius r)``, KiCad 10 draws it as rounded copper or outline), 0 for
    every other kind. A primitive of another kind, or one whose points
    cannot be read, is kept as («raw», canonical text): then it is compared
    by its text only (`_primitives_match`). A footprint graphic
    (``fp_line``, ``fp_poly``...) reads as the primitive of the same name
    (``gr_line``, ``gr_poly``...), in the footprint frame.
    @note CONTRACT CHANGED 2026-11-21 (review L4-2, L4-8): a fifth field,
        the rectangle's corner radius (before, a rounded rectangle compared
        equal to a sharp one); a KiCad 5 arc is geometry, no longer raw.
    @note CONTRACT CHANGED 2026-11-21 (review RK3-F3): ``filled`` and
        ``width`` are what KiCad loads (`_filled`: a polygon without a fill
        token is filled, a rectangle or circle of width 0 too; an unfilled
        primitive of width 0 is `_ZERO_WIDTH_OUTLINE_MM` wide), so a file
        and its KiCad 10 re-save give the same record.
    @note CONTRACT CHANGED 2026-11-22 (review M3-6, measured with kicad-cli
        10.0 ``fp upgrade --force``): `in_pad` tells a custom-pad primitive
        from a footprint graphic. ``filled`` may be a hatch token
        (`_HATCH_FILLS`) on a footprint graphic, kept with its width as
        written; a hatched pad primitive is unfilled, as KiCad re-saves it;
        a line, arc or curve is never filled (`_NEVER_FILLED`). An unfilled
        primitive of width 0 OR NEGATIVE is `_ZERO_WIDTH_OUTLINE_MM` wide;
        a filled PAD primitive of negative width is re-saved with width 0,
        a filled footprint graphic keeps it. A ``gr_bbox`` (the custom
        pad's bounding-box annotation, no copper) is re-saved without its
        width and with a fill KiCad derives: both are dropped (width 0,
        unfilled).
    @param form The primitive's parsed form.
    @param in_pad True for a custom-pad primitive (``(primitives ...)``),
        False for a footprint graphic.
    @return (kind, width mm, filled, points, corner radius mm), or
        («raw», 0, False, (canonical text,), 0) when unreadable.
    """
    kind = str(form[0])
    if kind.startswith("fp_"):
        kind = "gr_" + kind[3:]
    width = _stroke_width(form)
    # Review RK3-F3: the fill and the width KiCad LOADS -- a polygon without
    # a fill token is filled, a rectangle or circle of width 0 too, and an
    # unfilled primitive of width 0 is drawn 0.1 mm wide (measured).
    filled = _filled(form, kind, width, in_pad)
    if kind == "gr_bbox":
        # Review M3-6: the bounding box draws no copper; KiCad drops its
        # width and rewrites its fill, so neither is compared.
        width, filled = 0.0, False
    elif filled is True:
        if in_pad and width < 0:
            # Measured: a filled pad primitive of negative width is
            # re-saved with width 0 (a footprint graphic keeps it).
            width = 0.0
    elif filled is False and width <= 0 and kind in _OUTLINE_KINDS:
        # Measured: width 0 or negative on an unfilled outline is drawn and
        # re-saved 0.1 mm wide; a hatched pad primitive is re-saved
        # unfilled and then widened the same way (review M3-6, the declared
        # choice of `_HATCH_FILLS`).
        width = _kicad_length(_ZERO_WIDTH_OUTLINE_MM)
    names = {"gr_line": ("line", ("start", "end")), "gr_rect": ("rect", ("start", "end")),
             "gr_bbox": ("bbox", ("start", "end")), "gr_circle": ("circle", ("center", "end"))}
    points = None
    radius = 0.0
    if kind in names:
        label, fields = names[kind]
        found = [_point(form, name) for name in fields]
        points = None if None in found else found
        if kind == "gr_rect":
            radius = _rect_radius(form)
    elif kind == "gr_arc":
        label = "arc"
        triplet = _arc_triplet(form)
        points = None if triplet is None else list(triplet)
    elif kind in ("gr_poly", "gr_curve"):
        label = "poly" if kind == "gr_poly" else "curve"
        pts = _child(form, "pts")
        points = None if pts is None else _poly_points(pts)
    if points is None:
        return ("raw", 0.0, False, (_canonical_text(_with_explicit_angles(_canonical(form))),), 0.0)
    return (label, width, filled, tuple(_kicad_point((float(x), float(y))) for x, y in points), radius)


def _with_explicit_angles(value):
    """A canonical value whose ``(at x y)`` sub-forms all carry their angle, 0 when the file omits it.

    KiCad writes an omitted angle back as 0 (measured with kicad-cli 10.0,
    2026-11-21: ``(fp_text user "X" (at 0 0) ...)`` re-saved ``(at 0 0 0)``),
    so the two spellings are one item when compared by text.
    """
    if not isinstance(value, tuple):
        return value
    if len(value) == 3 and value[0] == "at" and all(isinstance(v, float) for v in value[1:]):
        return value + (0.0,)
    return tuple(_with_explicit_angles(child) for child in value)


def _chamfer(form, number: str) -> Optional[tuple]:
    """(ratio or None, frozenset of corners) of a chamfered pad, None without an effective chamfer.

    KiCad chamfers a pad only on the corners its ``(chamfer ...)`` lists; a
    ratio of 0 cuts nothing, so both «no corners» and «ratio 0» are no
    chamfer. Corners without a ratio are cut at KiCad's default ratio
    (`_DEFAULT_CHAMFER_RATIO`, measured); the ratio is a pure number
    (`_pure_number`), compared exactly at KiCad's written resolution.
    """
    corners = _chamfer_corners(form)
    ratio_form = _child(form, "chamfer_ratio")
    ratio = (_finite(ratio_form[1:], 1, f"pad {number}: chamfer_ratio")[0] if ratio_form
             else _DEFAULT_CHAMFER_RATIO)
    ratio = _pure_number(ratio)
    if not corners or ratio == 0:
        return None
    return (ratio, corners)


def _chamfer_corners(form) -> frozenset:
    """The KiCad corner tokens a pad's ``(chamfer ...)`` lists (empty without the form)."""
    corners_form = _child(form, "chamfer")
    return frozenset(str(value) for value in (corners_form[1:] if corners_form else ())
                     if not isinstance(value, list))


def _effective_pad_shape(form) -> str:
    """The pad shape KiCad LOADS from a ``(pad ...)`` form (review E-R3).

    A pad that lists chamfered corners becomes pcbnew's chamfered rectangle,
    written back «roundrect» whatever shape token the file had (measured
    with kicad-cli 10.0 for rect, circle, oval and trapezoid, 2026-11-21);
    custom pads are left as they are (KiCad never writes a chamfer on one).
    Every other pad keeps its token.
    """
    shape = str(form[3])
    return "roundrect" if shape != "custom" and _chamfer_corners(form) else shape


#: KiCad 10's custom-pad options when the file leaves them out (review
#: M3-5). Measured with kicad-cli 10.0 ``fp upgrade --force`` (2026-11-22)
#: at the file versions none (KiCad 5 ``module``), 20211014 and 20260206: a
#: custom pad without ``(options ...)``, with an empty one, or with one
#: lacking ``anchor`` is re-saved ``(options (clearance outline) (anchor
#: circle))`` -- a circular anchor, with its spoke-angle defaults --, and
#: one lacking ``clearance`` gets ``(clearance outline)``. A NON-custom pad
#: loses its ``options`` form on a re-save.
_DEFAULT_CUSTOM_CLEARANCE = "outline"
_DEFAULT_CUSTOM_ANCHOR = "circle"


def _custom_options(form) -> tuple:
    """(clearance, anchor) tokens of a custom pad's ``(options ...)`` as KiCad loads them, defaults filled in."""
    options = _child(form, "options")
    found = {}
    for name, default in (("clearance", _DEFAULT_CUSTOM_CLEARANCE), ("anchor", _DEFAULT_CUSTOM_ANCHOR)):
        item = _child(options, name) if options is not None else None
        found[name] = str(item[1]) if item is not None and len(item) > 1 else default
    return found["clearance"], found["anchor"]


def _options_setting_text(shape: str, form) -> Optional[str]:
    """The canonical text of a pad's ``options`` setting, None when KiCad would not keep it (review M3-5).

    Only a custom pad keeps ``options``; its text is «(clearance X) (anchor
    Y)» with KiCad's defaults filled in (`_custom_options`), None when both
    are the defaults, so a pad that leaves them out and its re-save compare
    equal.
    """
    if shape != "custom":
        return None
    clearance, anchor = _custom_options(form)
    if (clearance, anchor) == (_DEFAULT_CUSTOM_CLEARANCE, _DEFAULT_CUSTOM_ANCHOR):
        return None
    return f"(clearance {clearance}) (anchor {anchor})"


def _custom_circular_anchor(shape: str, form) -> bool:
    """True for a custom pad whose anchor is circular as KiCad loads it: ``(anchor circle)`` or no anchor at all.

    CONTRACT CHANGED 2026-11-22 (review M3-5): a custom pad without
    ``options`` or without ``anchor`` has a circular anchor in KiCad 10
    (measured, `_DEFAULT_CUSTOM_ANCHOR`); before, only the written text
    «circle» counted, so its default spoke angle read 90 instead of 45.
    """
    return shape == "custom" and _custom_options(form)[1] != "rect"


def _default_spoke_angle(shape: str, form) -> str:
    """KiCad's default thermal spoke angle of a pad, degrees as canonical text.

    Measured with kicad-cli 10.0 ``fp upgrade --force`` (2026-11-21): 45 is
    dropped on a circle and on a custom pad with a circular anchor, 90 on
    every other shape (rect, roundrect, oval, trapezoid, custom with a
    rectangular anchor, chamfered rectangle); the other value is kept.
    This is the default of a CURRENT file; a legacy file's absent angle is
    `_legacy_spoke_angle`.
    """
    circular = shape == "circle" or _custom_circular_anchor(shape, form)
    return "45" if circular else "90"


#: The last footprint file version whose ABSENT thermal spoke angle KiCad
#: reads with the old default (review LIB4-F3). Measured with kicad-cli
#: 10.0 ``fp upgrade --force`` (2026-11-21) on a custom pad with a circular
#: anchor and no ``thermal_bridge_angle``: files without a version (KiCad 5
#: ``(module ...)`` and a ``(footprint ...)`` without the token) and files
#: of version 20171130 .. 20211014 are re-saved with an explicit
#: ``(thermal_bridge_angle 90)``; from 20211015 on, the same pad is re-saved
#: without it (the current default, 45). A circle pad, a custom pad with a
#: rectangular anchor and an oval pad are re-saved without the form at
#: every version (their legacy default equals the current one), and an
#: explicit angle in a legacy file is kept as written.
_LAST_LEGACY_SPOKE_VERSION = 20211014


def _legacy_spoke_file(root) -> bool:
    """True when a footprint file reads an absent spoke angle with the old default (`_LAST_LEGACY_SPOKE_VERSION`).

    No ``(version ...)`` token is a legacy file (measured, see the
    constant); a version that is not a number is no evidence of the old
    format, so the current defaults apply.
    """
    version = _child(root, "version")
    if version is None or len(version) < 2:
        return True
    try:
        number = float(version[1])
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number <= _LAST_LEGACY_SPOKE_VERSION


def _legacy_spoke_angle(shape: str, form) -> str:
    """The spoke angle, degrees as canonical text, KiCad gives a pad WITHOUT the form in a legacy file.

    90 on a custom pad with a circular anchor (where the current default
    is 45), else the current default (`_default_spoke_angle`); measured,
    see `_LAST_LEGACY_SPOKE_VERSION`.
    """
    return "90" if _custom_circular_anchor(shape, form) else _default_spoke_angle(shape, form)


def _pad_settings(form, shape: Optional[str] = None, legacy_spoke: bool = False) -> tuple:
    """Every non-structural, non-ignored sub-form of a pad as sorted (name, canonical text) pairs.

    KiCad's written defaults (`_DEFAULT_PAD_FORMS`, the shape's default
    spoke angle `_default_spoke_angle`) are dropped, so a pad that spells a
    default and one that leaves it out compare equal. The fabrication
    property is no setting (`_pad_fabrication`). `shape` is the effective
    shape (`_effective_pad_shape`), read from the form when None.
    `legacy_spoke` is True for a pad of a legacy file (`_legacy_spoke_file`):
    an ABSENT spoke angle is then the old default (`_legacy_spoke_angle`)
    and is recorded when it differs from the current one, so a KiCad 5
    custom pad and its KiCad 10 re-save compare equal (review LIB4-F3).
    @note CONTRACT CHANGED 2026-11-22 (review M3-5): ``options`` is read as
        KiCad loads it (`_options_setting_text`): only on a custom pad, as
        «(clearance X) (anchor Y)» with the defaults filled in, absent when
        both are the defaults; before, its written text was compared, so a
        custom pad without ``options`` differed from its own re-save.
    """
    shape = _effective_pad_shape(form) if shape is None else shape
    found = []
    # Review M3-5: the custom-pad options as KiCad loads them, defaults
    # filled in and dropped when both are defaults; a non-custom pad's
    # options are dropped by KiCad (measured), so never compared.
    options = _options_setting_text(shape, form)
    if options is not None:
        found.append(("options", options))
    if legacy_spoke and _child(form, "thermal_bridge_angle") is None:
        legacy = _legacy_spoke_angle(shape, form)
        if legacy != _default_spoke_angle(shape, form):
            found.append(("thermal_bridge_angle", legacy))
    for item in form[4:]:
        if not (isinstance(item, list) and item):
            continue
        name = str(item[0])
        if (name in _STRUCTURAL_PAD_FORMS or name in _IGNORED_PAD_FORMS
                or name == _FABRICATION_PAD_FORM or name == "options"):
            continue
        value = _canonical(item)
        text = " ".join(_canonical_text(child) for child in value[1:])
        if len(value) == 2 and (name, text) in _DEFAULT_PAD_FORMS:
            continue
        if name == "thermal_bridge_angle" and text == _default_spoke_angle(shape, form):
            continue
        found.append((name, text))
    return tuple(sorted(found))


def _pad_fabrication(form) -> tuple:
    """The fabrication property of a pad AS KICAD 10 LOADS IT, as a tuple of at most one token (review E-R1, RK3-F7).

    A KiCad pad holds ONE fabrication property. Measured with kicad-cli
    10.0 ``fp upgrade --force`` (2026-11-21): the atoms of every
    ``(property ...)`` form are read in file order and each token KiCad
    knows (`KICAD_FABRICATION_PROPERTIES`) replaces the previous one --
    ``(property pad_prop_bga) (property pad_prop_heatsink)`` and
    ``(property pad_prop_bga pad_prop_heatsink)`` are re-saved
    ``pad_prop_heatsink`` --, ``none`` clears it, and every other atom is
    dropped without changing it: an upper- or mixed-case spelling
    (``PAD_PROP_BGA``), ``pad_prop_none``, an unknown token. Declared
    choice (fail-safe, `INFORMATION_FABRICATION_PROPERTIES`): a token
    spelled like KiCad's own (``pad_prop_`` and lowercase letters, digits
    or underscores, `_FUTURE_FABRICATION_TOKEN`) that KiCad 10 does not
    know is KEPT as a property a later KiCad may honour, so it is named
    and never hidden; every token that no KiCad would read (KiCad's
    keywords are lowercase and case-sensitive) is dropped like KiCad drops
    it, so it never makes a difference. Declared limits: a quoted token
    (``(property "pad_prop_bga")``), which KiCad drops, reads like a bare
    one (the reader removes quotes); atoms inside a nested list are not
    read.
    """
    value = None
    for item in _children(form, _FABRICATION_PAD_FORM):
        for atom in item[1:]:
            if isinstance(atom, list):
                continue
            token = _number_text(atom)
            if token == "none":
                value = None
            elif token in KICAD_FABRICATION_PROPERTIES or (
                    _FUTURE_FABRICATION_TOKEN.match(token) and token != "pad_prop_none"):
                value = token
    return () if value is None else (value,)


def _pad_record(form, legacy_spoke: bool = False) -> PadRecord:
    """One `(pad ...)` form as a PadRecord; FootprintReadError «pad» when a field is missing or invalid.

    `legacy_spoke` is True when the file reads an absent spoke angle with
    the old default (`_legacy_spoke_file`, review LIB4-F3).
    """
    if len(form) < 4:
        raise FootprintReadError("pad", "incomplete pad")
    number = _number_text(form[1])
    pad_type, shape = str(form[2]), _effective_pad_shape(form)
    at, size = _child(form, "at"), _child(form, "size")
    if at is None or size is None:
        raise FootprintReadError("pad", f"pad {number}: no at/size")
    # Review L4-5: every length is taken as KiCad loads it (whole
    # nanometres, KiROUND), the angle at KiCad's written resolution, so the
    # default exact comparison is exact at the resolution of KiCad's files.
    x, y = (_kicad_length(value) for value in _finite(at[1:], 2, f"pad {number}: at"))
    rotation = _pure_number(_finite(at[3:], 1, f"pad {number}: angle")[0]) if len(at) > 3 else 0.0
    width, height = (_kicad_length(value) for value in _finite(size[1:], 2, f"pad {number}: size"))
    if width <= 0 or height <= 0:
        raise FootprintReadError("pad", f"pad {number}: size not positive")
    drill, offset = None, (0.0, 0.0)
    drill_form = _child(form, "drill")
    if drill_form is not None:
        values = [value for value in drill_form[1:] if not isinstance(value, list)]
        oval = bool(values) and values[0] == "oval"
        if values:
            numbers = [_kicad_length(value) for value in
                       _finite(values[1:] if oval else values, 2 if oval else 1, f"pad {number}: drill")]
            drill = (numbers[0], numbers[1]) if oval else (numbers[0], numbers[0])
        # else: a «(drill (offset dx dy))» without a size (an SMD pad whose
        # copper is offset): no hole, only the offset below.
        offset_form = _child(drill_form, "offset")
        if offset_form is not None:
            offset = tuple(_kicad_length(value)
                           for value in _finite(offset_form[1:], 2, f"pad {number}: drill offset"))
    layers_form = _child(form, "layers")
    layers = _layers(layers_form[1:] if layers_form is not None else ())
    corner = None
    if shape == "roundrect":
        ratio_form = _child(form, "roundrect_rratio")
        # KiCad's default ratio for a roundrect without the field is 0.25
        # (PAD's default in pcbnew); written explicitly by KiCad 6 and later,
        # also for a chamfered pad read from another shape token (measured,
        # `_DEFAULT_ROUNDRECT_RATIO`). The ratio is a pure number, taken at
        # KiCad's written resolution.
        ratio = (_finite(ratio_form[1:], 1, f"pad {number}: rratio")[0] if ratio_form
                 else _DEFAULT_ROUNDRECT_RATIO)
        # Review L4-6: KiCad clamps the ratio to [0, 0.5] on load (measured
        # with kicad-cli 10.0 ``fp upgrade``: 0.7 is re-saved 0.5); the
        # radius is KiCad's own, rounded to whole nanometres.
        ratio = min(max(_pure_number(ratio), 0.0), _MAX_ROUNDRECT_RATIO)
        corner = _kicad_length(ratio * min(width, height))
    # The trapezoid's deltas are its geometry (KiCad uses them for that
    # shape only); a chamfer is read whatever the shape token, since KiCad
    # cuts the listed corners of any rectangle-like pad.
    delta = (0.0, 0.0)
    if shape == "trapezoid":
        delta_form = _child(form, "rect_delta")
        if delta_form is not None:
            delta = tuple(_kicad_length(value) for value in _finite(delta_form[1:], 2, f"pad {number}: rect_delta"))
    primitives_form = _child(form, "primitives")
    primitives = tuple(_primitive_record(item, in_pad=True)
                       for item in (primitives_form[1:] if primitives_form else ())
                       if isinstance(item, list) and item)
    return PadRecord(number, pad_type, shape, x, y, rotation % 360.0, width, height, drill,
                     (float(offset[0]), float(offset[1])), layers, corner,
                     chamfer=_chamfer(form, number), rect_delta=(float(delta[0]), float(delta[1])),
                     primitives=primitives, settings=_pad_settings(form, shape, legacy_spoke),
                     fabrication=_pad_fabrication(form))


def _point(form, name) -> Optional[tuple]:
    """(x, y) of the direct sub-form `name` of a graphic, None when absent or not finite."""
    found = _child(form, name)
    if found is None or len(found) < 3:
        return None
    try:
        x, y = float(found[1]), float(found[2])
    except (TypeError, ValueError):
        return None
    return (x, y) if math.isfinite(x) and math.isfinite(y) else None


def _arc_points(start, mid, end) -> list:
    """Points whose bounding box is the exact bounding box of the arc start -> mid -> end.

    The three points, plus each axis extreme of the arc's circle that lies
    on the swept part; three collinear points are a segment.
    """
    (ax, ay), (bx, by), (cx, cy) = start, mid, end
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    points = [start, mid, end]
    if abs(d) < 1e-12:
        return points
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay)
          + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx)
          + (cx * cx + cy * cy) * (bx - ax)) / d
    radius = math.hypot(ax - ux, ay - uy)

    def angle(px, py):
        """Angle of a point around the centre, [0, 2*pi)."""
        return math.atan2(py - uy, px - ux) % (2 * math.pi)

    a0, am, a1 = angle(ax, ay), angle(bx, by), angle(cx, cy)
    # The sweep from a0 to a1 that passes through am, counted increasing.
    span = (a1 - a0) % (2 * math.pi)
    if (am - a0) % (2 * math.pi) > span:
        a0, span = a1, (2 * math.pi) - span
    for quarter in range(4):
        extreme = quarter * math.pi / 2
        if (extreme - a0) % (2 * math.pi) <= span:
            points.append((ux + radius * math.cos(extreme), uy + radius * math.sin(extreme)))
    return points


def _graphic_points(form) -> list:
    """The points whose bounding box bounds one fp_* graphic, line centres.

    @note A Bezier curve (``fp_curve``) is bounded by its control points:
        an over-estimate when the curve bulges less than its controls, a
        declared limit (no official courtyard uses one).
    """
    kind = form[0]
    if kind in ("fp_line", "fp_rect"):
        start, end = _point(form, "start"), _point(form, "end")
        if start is None or end is None:
            return []
        return [start, end] if kind == "fp_line" else [start, end, (start[0], end[1]), (end[0], start[1])]
    if kind == "fp_circle":
        centre, end = _point(form, "center"), _point(form, "end")
        if centre is None or end is None:
            return []
        radius = math.dist(centre, end)
        return [(centre[0] - radius, centre[1] - radius), (centre[0] + radius, centre[1] + radius)]
    if kind == "fp_arc":
        # A KiCad 5 arc (centre, first point, sweep) is rebuilt as pcbnew
        # loads it (`_arc_triplet`, review L4-8).
        triplet = _arc_triplet(form)
        return [] if triplet is None else _arc_points(*triplet)
    if kind in ("fp_poly", "fp_curve"):
        pts = _child(form, "pts")
        if pts is None:
            return []
        return [point for point in (_xy(xy) for xy in _children(pts, "xy")) if point is not None]
    return []


def _xy(form) -> Optional[tuple]:
    """(x, y) of one ``(xy x y)`` form, None when not finite."""
    try:
        x, y = float(form[1]), float(form[2])
    except (TypeError, ValueError, IndexError):
        return None
    return (x, y) if math.isfinite(x) and math.isfinite(y) else None


def _box(points: Iterable) -> Optional[tuple]:
    """(x0, y0, x1, y1) of the points, None for none, each side rounded to whole nanometres (review L4-5).

    KiCad's own bounding boxes are integers of its internal unit; an arc's
    extremes computed here in floating point are brought to the same grid,
    so the courtyard is compared at the resolution of the files.
    """
    points = list(points)
    if not points:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return tuple(_kicad_length(value) for value in (min(xs), min(ys), max(xs), max(ys)))


def read_footprint_text(text: str) -> FootprintRecord:
    """@brief Read the pads and courtyards of one .kicad_mod text.

    @param text The file's text (a leading UTF-8 BOM is accepted).
    @return The FootprintRecord.
    @throws FootprintReadError «parse» for an unbalanced text, «not_footprint»
        when the text is not exactly one ``(footprint ...)`` (or the legacy
        ``(module ...)``), «pad» for a pad without a finite position, a
        positive size or a readable drill.
    @note Parsed with the project's S-expression reader
        (`generators.symbol_glyphs.parse_sexpr`, also used by the main window
        for .kicad_mod files): quoted atoms stay text, bare numbers become
        floats.
    """
    from ..generators.symbol_glyphs import parse_sexpr
    try:
        roots = parse_sexpr(str(text).lstrip("﻿"))
    except ValueError as exc:
        raise FootprintReadError("parse", str(exc)) from None
    if (len(roots) != 1 or not isinstance(roots[0], list) or not roots[0]
            or roots[0][0] not in ("footprint", "module")):
        raise FootprintReadError("not_footprint")
    root = roots[0]
    name = _number_text(root[1]) if len(root) > 1 and not isinstance(root[1], list) else ""
    # Review LIB4-F3: a legacy file gives an absent spoke angle its old
    # default (`_LAST_LEGACY_SPOKE_VERSION`, measured with kicad-cli).
    legacy_spoke = _legacy_spoke_file(root)
    pads = tuple(_pad_record(form, legacy_spoke) for form in _children(root, "pad"))
    courtyards = {}
    graphics: dict = {}
    settings = []
    for form in root:
        if not (isinstance(form, list) and form):
            continue
        kind = str(form[0])
        # A legacy footprint-level token is the setting KiCad reads it as
        # (`core.footprint.LEGACY_OVERRIDE_TOKENS`, review E-R3).
        kind = LEGACY_OVERRIDE_TOKENS.get(kind, kind)
        if kind in FOOTPRINT_SETTING_FORMS:
            setting = _footprint_setting(kind, form)
            if setting is not None:
                settings.append(setting)
            continue
        if kind == "zone":
            graphics.setdefault("zone", []).append(_zone_record(form))
            continue
        if not kind.startswith("fp_"):
            continue
        layer = _child(form, "layer")
        if layer is None or len(layer) < 2:
            continue
        if str(layer[1]) in COURTYARD_LAYERS:
            courtyards.setdefault(str(layer[1]), []).extend(_graphic_points(form))
        elif _PROCESS_LAYER.match(str(layer[1])) or str(layer[1]) == _EDGE_LAYER:
            # Copper, mask or paste drawn by a graphic, or the board outline:
            # compared by geometry (`_graphic_record`), footprint frame.
            graphics.setdefault(str(layer[1]), []).append(_graphic_record(form, str(layer[1])))
    boxes = {layer: box for layer, points in courtyards.items() if (box := _box(points))}
    # A pad without its own zone connection inherits the footprint's
    # (KiCad's «inherited» pad setting): recorded on the pad, so that
    # `_can_have_spokes` knows a footprint-level solid or no connection.
    inherited = dict(settings).get("zone_connect")
    if inherited is not None:
        pads = tuple(pad if any(name == "zone_connect" for name, _text in pad.settings)
                     else replace(pad, inherited_zone_connect=inherited) for pad in pads)
    return FootprintRecord(name, pads, boxes, tuple(sorted(settings)),
                           {aspect: tuple(records) for aspect, records in graphics.items()})


def _footprint_setting(name: str, form) -> Optional[tuple]:
    """(name, canonical text) of one footprint-level setting, None for a written default.

    `name` is the setting KiCad reads the form as (a legacy token already
    renamed). The pad groups are sets: ``jumper_pad_groups`` (lists of pad
    numbers) and ``net_tie_pad_groups`` (texts «1, 2») are read with each
    group's numbers and the groups themselves in natural order, so two
    spellings of the same grouping are one value.
    """
    value = _canonical(form)
    if name == "jumper_pad_groups":
        groups = sorted((sorted((str(number) for number in group), key=natural_key)
                         for group in value[1:] if isinstance(group, tuple)),
                        key=lambda group: [natural_key(number) for number in group])
        return (name, " ".join("(" + " ".join(group) + ")" for group in groups))
    if name == "net_tie_pad_groups":
        groups = sorted((", ".join(sorted((part.strip() for part in str(group).split(",") if part.strip()),
                                          key=natural_key))
                         for group in value[1:] if not isinstance(group, tuple)))
        return (name, " ".join(groups))
    text = " ".join(_canonical_text(child) for child in value[1:])
    return None if (name, text) in _DEFAULT_FOOTPRINT_FORMS else (name, text)


def _graphic_record(form, layer: str) -> tuple:
    """One footprint graphic as canonical geometry (`_primitive_record`), footprint frame.

    On ``Edge.Cuts`` the width and the fill are dropped: the board is cut
    along the line's centre whatever the stroke (`_EDGE_LAYER`).
    """
    record = _primitive_record(form)
    if layer == _EDGE_LAYER and record[0] != "raw":
        # The corner radius stays: KiCad cuts a rounded rectangle (L4-2).
        record = (record[0], 0.0, False, record[3], record[4])
    return record


def _zone_layers(form) -> frozenset:
    """The layer set of a zone: ``(layer X)`` or ``(layers ...)``, ``*.Cu`` as every copper layer.

    ``*.Cu`` is KiCad's 32 copper layers in a zone (`_ALL_COPPER`, measured);
    the other side wildcards and ``F&B.Cu`` read as for a pad (`_layers`).
    """
    names = []
    for item in (*_children(form, "layer"), *_children(form, "layers")):
        names.extend(str(value) for value in item[1:] if not isinstance(value, list))
    found = set()
    for name in names:
        if name == "*.Cu":
            found.update(_ALL_COPPER)
        else:
            found.update(_layers([name]))
    return frozenset(found)


def _zone_settings(form) -> tuple:
    """The settings of a zone as sorted (KiCad token, canonical text) pairs, KiCad's written defaults dropped.

    ``keepout`` reads as the set of rules it forbids: a rule not written is
    allowed (measured: a KiCad 5 keepout without «pads» and «footprints» is
    re-saved with both «allowed»); ``placement`` disabled is no setting;
    ``fill`` without its default «(island_removal_mode 0)»
    (`_DEFAULT_ZONE_FORMS`, measured on the library's re-save). Identifiers,
    the board's net, the name, the outline hatch and fill results are
    ignored (`_IGNORED_ZONE_FORMS`); layers and outline are read apart.
    """
    found = []
    for item in form[1:]:
        if not (isinstance(item, list) and item):
            continue
        name = str(item[0])
        if name in _IGNORED_ZONE_FORMS:
            continue
        value = _canonical(item)
        if name == "keepout":
            forbidden = sorted(str(rule[0]) for rule in value[1:]
                               if isinstance(rule, tuple) and len(rule) > 1 and rule[1] == "not_allowed")
            found.append((name, " ".join(forbidden)))
            continue
        if name == "placement":
            enabled = next((rule for rule in value[1:] if isinstance(rule, tuple) and rule
                            and rule[0] == "enabled"), None)
            if enabled is None or (len(enabled) > 1 and enabled[1] == "no"):
                continue
        if name == "fill":
            value = tuple(child for child in value
                          if not (isinstance(child, tuple) and child == ("island_removal_mode", 0.0)))
        text = " ".join(_canonical_text(child) for child in value[1:])
        if (name, text) in _DEFAULT_ZONE_FORMS:
            continue
        found.append((name, text))
    return tuple(sorted(found))


def _zone_record(form) -> tuple:
    """One footprint zone as (layers, outlines, settings, raw text), footprint frame (review E-R2).

    ``outlines`` is a tuple of polygons (each a tuple of (x, y) points, an
    ``(arc ...)`` vertex as its three points), None when a polygon cannot
    be read: then the zone is compared by its canonical text only, and not
    at all under an alignment (`_footprint_level`). Before, every zone was
    compared by raw text: a KiCad re-save (``(layers F.Cu)`` -> ``(layer
    F.Cu)``, ``(net 0)`` dropped...) made 63 of 3812 library footprints
    differ from themselves.
    """
    outlines = []
    for polygon in _children(form, "polygon"):
        pts = _child(polygon, "pts")
        points = None if pts is None else _poly_points(pts)
        if points is None:
            outlines = None
            break
        outlines.append(tuple(_kicad_point((float(x), float(y))) for x, y in points))
    return (_zone_layers(form), None if outlines is None else tuple(outlines), _zone_settings(form),
            _canonical_text(_canonical(form)))


def read_footprint_file(path: Union[str, os.PathLike]) -> FootprintRecord:
    """@brief Read one .kicad_mod file (read-only) with `read_footprint_text`.

    @param path The file.
    @return The FootprintRecord.
    @throws OSError When the file cannot be read.
    @throws FootprintReadError See `read_footprint_text`; «parse» also for a
        file that is not UTF-8.
    """
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FootprintReadError("parse", str(exc)) from None
    return read_footprint_text(text)


# ── alignment ───────────────────────────────────────────────────────────

def _turn(x: float, y: float, quarters: int) -> tuple:
    """(x, y) turned by `quarters` x 90 degrees the KiCad way, exactly (no trigonometry).

    Same convention as `component_check._rotated`: x' = x cos a + y sin a,
    y' = -x sin a + y cos a (counter-clockwise on a y-down board).
    """
    quarters %= 4
    if quarters == 0:
        return x, y
    if quarters == 1:
        return y, -x
    if quarters == 2:
        return -x, -y
    return -y, x


def _place(x: float, y: float, mirrored: bool, quarters: int) -> tuple:
    """A generated point mirrored (X negated) when asked, then turned."""
    return _turn(-x if mirrored else x, y, quarters)


def to_generated_frame(point: tuple, mirrored: bool, quarters: int, offset: tuple) -> tuple:
    """@brief A point of the REFERENCE footprint's frame brought into the generated footprint's frame (review RK3-F4).

    @param point (x, y) mm in the reference frame.
    @param mirrored The alignment's mirror (`FootprintComparison.mirrored`).
    @param quarters The alignment's quarter turns (`rotation_deg` // 90).
    @param offset The alignment's origin offset, mm (`origin_offset`).
    @return (x, y) mm in the generated frame, whole nanometres: the inverse
        of the alignment that places a generated point in the reference
        frame (mirror, turn, then shift), so a library-only pad is named
        where it would lie on the component's own footprint.
    """
    x, y = _turn(point[0] - offset[0], point[1] - offset[1], -quarters)
    return (_kicad_length(-x if mirrored else x), _kicad_length(y))


#: The candidate alignments in order of preference, plainest first: no
#: mirror before a mirror, a smaller turn before a larger one. The chosen one
#: is the plainest that no other candidate decidedly beats (see
#: `_choose_alignment`), so a layout that fits several equally (a single row
#: of pads, which a mirror plus a turn also fits) or that the data cannot
#: tell apart gets the plainest one.
_ALIGNMENTS = tuple((mirrored, quarters) for mirrored in (False, True) for quarters in range(4))


def _groups(pads) -> dict:
    """{number: [PadRecord, ...]} in file order."""
    groups = {}
    for pad in pads:
        groups.setdefault(pad.number, []).append(pad)
    return groups


def _anchors(generated: dict, reference: dict) -> list:
    """((gx, gy), (rx, ry)) per number present on both sides with as many pads on each.

    A number repeated (a tiled exposed pad, mounting tabs) stands for the
    mean of its pads on each side; unnumbered pads are no anchor.
    """
    anchors = []
    for number, pads in generated.items():
        others = reference.get(number)
        if not number or not others or len(others) != len(pads):
            continue
        anchors.append(((sum(p.x for p in pads) / len(pads), sum(p.y for p in pads) / len(pads)),
                        (sum(p.x for p in others) / len(others), sum(p.y for p in others) / len(others))))
    return anchors


def _offsets(anchors: list, alignment: tuple) -> list:
    """(dx, dy) per anchor: reference minus the generated position placed by `alignment` (mirrored, quarters)."""
    mirrored, quarters = alignment
    offsets = []
    for (gx, gy), (rx, ry) in anchors:
        px, py = _place(gx, gy, mirrored, quarters)
        offsets.append((rx - px, ry - py))
    return offsets


def _rms_about_mean(vectors: list) -> float:
    """Root mean square distance of 2D vectors from their mean, mm.

    For the anchor offsets of one alignment this is the residual left by the
    least-squares origin offset (the mean minimises the sum of squares), so
    no single anchor can make a fit look exact, unlike a median.
    """
    count = len(vectors)
    mx = sum(dx for dx, _dy in vectors) / count
    my = sum(dy for _dx, dy in vectors) / count
    return math.sqrt(sum((dx - mx) ** 2 + (dy - my) ** 2 for dx, dy in vectors) / count)


def _fit_rms(anchors: list, alignment: tuple) -> float:
    """RMS residual of one alignment after its least-squares origin offset, mm."""
    return _rms_about_mean(_offsets(anchors, alignment))


def _separation(anchors: list, first: tuple, second: tuple) -> float:
    """How far the generated layout itself tells two alignments apart, mm.

    The RMS, over the generated anchors centred on their mean, of the
    distance between their positions placed by `first` and by `second`. It
    is exactly the difference of the two fits' residual vectors (each after
    its least-squares origin): 0 when the layout is symmetric under the
    change (a single row and the reflection along it), large when the change
    moves pads onto other numbers' places.
    """
    count = len(anchors)
    mx = sum(g[0] for g, _r in anchors) / count
    my = sum(g[1] for g, _r in anchors) / count
    total = 0.0
    for (gx, gy), _reference in anchors:
        ax, ay = _place(gx - mx, gy - my, *first)
        bx, by = _place(gx - mx, gy - my, *second)
        total += (ax - bx) ** 2 + (ay - by) ** 2
    return math.sqrt(total / count)


def _choose_alignment(anchors: list) -> tuple:
    """(mirrored, quarters) that fits the anchors: the plainest one the data do not rule out.

    Ranking: the RMS residual after the least-squares origin offset
    (`_fit_rms`). One alignment B decidedly beats another A when B's RMS is
    below HALF the separation the layout provides between them
    (`_separation`, D); the chosen alignment is the first of `_ALIGNMENTS`
    (plainest first) that no other candidate decidedly beats. The rule is
    applied to EVERY pair, not only against the identity: two candidates
    that the data cannot tell apart (a near-collinear layout where a mirror
    moves pads by hundredths of a millimetre) never let the noise pick the
    mirror or the larger turn.

    - Derivation (triangle inequality on the two residual vectors, whose
      difference has RMS exactly D): RMS_A + RMS_B >= D. If B decidedly
      beats A, A's RMS exceeds D/2 and therefore B's own: B fits strictly
      better, and A cannot beat B back. If the truth T has per-pad errors
      of RMS s below half its separation from every candidate it is not
      equivalent to, T beats each of them and none beats T (each has RMS
      >= D - s > D/2): T, or the plainest alignment equivalent to it, is
      chosen. The decision is unambiguous inside that radius, a
      minimum-distance argument with no tuned number.
    - Outside it the data cannot tell some candidates apart; every
      candidate left unbeaten is consistent with the data and the plainest
      of them is kept (no turn, no mirror before a turn or a mirror): a
      scaled or noisy copy never gets a false turn or mirror, and a layout
      symmetric under a change (D = 0) never adopts it, since nothing beats
      across a zero separation.
    - The candidate with the smallest RMS is never beaten (beating requires
      a strictly smaller RMS), so a choice always exists.

    Exact positions (RMS 0) are detected whenever the layout distinguishes
    the alignment at all (D > 0). No threshold of its own: the margin is
    the layout's own geometry; `_FLOAT_NOISE_MM` only absorbs rounding.
    """
    rms = {alignment: _fit_rms(anchors, alignment) for alignment in _ALIGNMENTS}

    def beaten(loser: tuple) -> bool:
        """True when some other candidate fits decidedly better than `loser` (RMS below D/2)."""
        return any(rms[winner] + _FLOAT_NOISE_MM < _separation(anchors, winner, loser) / 2
                   for winner in _ALIGNMENTS if winner != loser)

    for alignment in _ALIGNMENTS:
        if not beaten(alignment):
            return alignment
    return min(_ALIGNMENTS, key=rms.__getitem__)  # unreachable: the smallest RMS is never beaten


def _common_offset(offsets: list, tolerance: float) -> tuple:
    """The origin offset (ox, oy) shared by every anchor, or (0, 0) when the offsets are no common shift.

    Candidate: the per-axis median of the offsets (a few moved pads leave
    it alone). It is reported only when it brings EVERY anchor closer to
    its reference pad than no offset at all: |d - o| < |d|, or the anchor
    agrees within the tolerance after it. Geometrically each anchor's
    offset must project onto the shift's direction beyond half the shift,
    i.e. the residual spread is below the shift itself. A pitch error
    (1x5 header at 2.50 instead of 2.54: offsets 0, 0.04 ... 0.16) fails at
    the pad that already matched, so it is reported as positions that
    differ, pad by pad, never as an origin offset; a true common shift with
    small per-pad errors passes. Declared limit: one pad moved back against
    a shift by more than half of it withdraws the offset too (then every
    pad shows its raw delta, which is still the truth).
    """
    ox = statistics.median(dx for dx, _dy in offsets)
    oy = statistics.median(dy for _dx, dy in offsets)
    if math.hypot(ox, oy) <= tolerance + _FLOAT_NOISE_MM:
        return (ox, oy)
    for dx, dy in offsets:
        residual = math.hypot(dx - ox, dy - oy)
        if residual > tolerance + _FLOAT_NOISE_MM and residual >= math.hypot(dx, dy) - _FLOAT_NOISE_MM:
            return (0.0, 0.0)
    return (ox, oy)


# ── pad comparison ──────────────────────────────────────────────────────

def _board_pad(pad: PadRecord, mirrored: bool = False, quarters: int = 0,
               offset: tuple = (0.0, 0.0)) -> dict:
    """A pad's geometry in the target frame: position, normalised size/rotation, drill, copper offset.

    The pad's own rotation follows the footprint: a mirror negates it, a
    turn adds 90 degrees per quarter. A round pad with a round hole (or
    none) looks the same at every rotation (`_rotation_free`): its rotation
    is 0. Every other circle, rect, oval or roundrect without primitives --
    chamfered or not, a circle with a SLOT included -- is brought to a
    rotation in [0, 90) one quarter turn at a time, swapping its sides and
    its drill's and moving its chamfered corners (`_CHAMFER_QUARTER`) for
    every quarter it drops: the same copper and hole spelled another way
    compare equal, and a slot turned by a quarter shows as a drill
    difference (review R7-G1: before, a circle was the same at every
    rotation whatever its hole; review E-R8: chamfered pads were never
    normalised). The pad-frame shape data -- ``chamfer``, ``rect_delta``,
    ``primitives`` -- follow the mirror (left and right swapped) before
    that; ``mirrored`` is returned so `_pad_delta` can leave the pad-frame
    settings out under a mirror (`_PAD_FRAME_SETTINGS`), and so is
    ``quarters_dropped``, how many quarter turns the normalisation took off
    (review L4-3): the main size is swapped for each, a padstack's
    per-layer sizes and offsets are not, so two pads whose counts differ
    (modulo 4) have their pad-frame settings named as uncompared.
    ``turned_rotation`` is the pad's rotation after the mirror and the
    turn, in [0, 360), before the normalisation (review RN3-F3: a round
    pad's rotation still turns its thermal spokes, `_spoke_delta`).
    """
    x, y = _place(pad.x, pad.y, mirrored, quarters)
    rotation = ((-pad.rotation if mirrored else pad.rotation) + 90.0 * quarters) % 360.0
    # Review RN3-F3: the rotation after the mirror and the turn, before any
    # normalisation, kept for the spokes of a round pad (`_spoke_delta`):
    # the copper of such a pad ignores its rotation, its spokes do not.
    turned_rotation = rotation
    size = (pad.width, pad.height)
    drill = pad.drill
    # The copper offset in the board frame: turned with the pad, then with
    # the footprint (`_place` of the pad-frame vector turned by the pad).
    ox, oy = pad.drill_offset
    angle = math.radians(pad.rotation)
    vx = ox * math.cos(angle) + oy * math.sin(angle)
    vy = -ox * math.sin(angle) + oy * math.cos(angle)
    copper = _place(vx, vy, mirrored, quarters)
    # The pad-frame shape data follow the mirror first (a turn of the whole
    # footprint is carried by the pad's own rotation): X negated in the pad
    # frame swaps left and right corners and negates the trapezoid's dx.
    chamfer = pad.chamfer
    delta = pad.rect_delta
    primitives = pad.primitives
    if mirrored:
        if chamfer is not None:
            chamfer = (chamfer[0], frozenset(_CHAMFER_MIRROR.get(c, c) for c in chamfer[1]))
        delta = (-delta[0], delta[1])
        primitives = tuple(
            primitive if primitive[0] == "raw" else
            (primitive[0], primitive[1], primitive[2], tuple((-px, py) for px, py in primitive[3]),
             *primitive[4:])
            for primitive in primitives)
    dropped = 0
    if _rotation_free(pad):
        rotation = 0.0
    elif pad.shape in _HALF_TURN_SYMMETRIC and not pad.primitives:
        while rotation >= 90.0 - 1e-9:
            rotation -= 90.0
            dropped += 1
            size = (size[1], size[0])
            drill = None if drill is None else (drill[1], drill[0])
            if chamfer is not None:
                chamfer = (chamfer[0], frozenset(_CHAMFER_QUARTER.get(c, c) for c in chamfer[1]))
        rotation = max(rotation, 0.0)
    return {"x": x + offset[0], "y": y + offset[1], "rotation": rotation, "size": size,
            "drill": drill, "copper": copper, "chamfer": chamfer, "rect_delta": delta,
            "primitives": primitives, "mirrored": mirrored, "quarters_dropped": dropped,
            "turned_rotation": turned_rotation}


def _rotation_free(pad: PadRecord) -> bool:
    """Whether a pad looks the same at every rotation: a plain circle whose hole is round or absent.

    Symmetry is copper AND hole (review R7-G1): a circle with an oval drill
    repeats only every half turn, so it is normalised like an oval
    (`_board_pad`). A round hole is one whose two sizes agree within the
    float noise; a copper offset is carried in the board frame anyway.
    """
    if pad.shape != "circle" or not _half_turn_symmetric(pad):
        return False
    return pad.drill is None or abs(pad.drill[0] - pad.drill[1]) <= _FLOAT_NOISE_MM


def _close(first, second, tolerance: float) -> bool:
    """True when two numbers, or two equal-length tuples of numbers, agree within the tolerance."""
    if isinstance(first, tuple):
        return len(first) == len(second) and all(
            abs(a - b) <= tolerance + _FLOAT_NOISE_MM for a, b in zip(first, second))
    return abs(first - second) <= tolerance + _FLOAT_NOISE_MM


def _rotation_shift_mm(first: float, second: float, size: tuple, symmetric: bool) -> float:
    """How far a pad corner moves between two rotations of the same pad, mm.

    The rotation difference is judged as a length (the corner's chord,
    2 R sin(da/2), R the half diagonal) so that ONE tolerance in mm decides
    both lengths and angles, without an angular threshold of its own.
    """
    period = 180.0 if symmetric else 360.0
    delta = (second - first) % period
    delta = min(delta, period - delta)
    radius = math.hypot(size[0], size[1]) / 2
    return 2 * radius * math.sin(math.radians(delta) / 2)


def _points_close(first, second, tolerance: float) -> bool:
    """Whether two point sequences agree point by point within the tolerance."""
    return len(first) == len(second) and all(_close(a, b, tolerance) for a, b in zip(first, second))


def _geometry_equal(first: tuple, second: tuple, tolerance: float) -> bool:
    """Whether two canonical primitives (`_primitive_record`) draw the same thing.

    Same kind, filled flag, width and rectangle corner radius (review
    L4-2); then the points, read by what the
    kind means rather than by how a file spells it: a line or an arc
    either way round, a rectangle by its normalised corners, a polygon from
    any start vertex in either winding (a mirror reverses it), a curve
    either way round; a «raw» primitive by its text only.
    """
    if first[0] != second[0] or first[2] != second[2]:
        return False
    if first[0] == "raw":
        return first[3] == second[3]
    if not _close(first[1], second[1], tolerance):
        return False
    # The rectangle's corner radius (review L4-2); a record without the
    # field (an older caller, a zone outline) has none.
    if not _close(first[4] if len(first) > 4 else 0.0, second[4] if len(second) > 4 else 0.0, tolerance):
        return False
    a, b = list(first[3]), list(second[3])
    if first[0] in ("rect", "bbox"):
        def corners(points):
            """Normalised (min, max) corners of a rectangle given by two opposite corners."""
            (x0, y0), (x1, y1) = points
            return [(min(x0, x1), min(y0, y1)), (max(x0, x1), max(y0, y1))]
        return _points_close(corners(a), corners(b), tolerance)
    if first[0] == "circle":
        return (_close(a[0], b[0], tolerance)
                and _close(math.dist(*a), math.dist(*b), tolerance))
    if first[0] == "poly":
        if len(a) != len(b):
            return False
        for candidate in (b, b[::-1]):
            for shift in range(len(candidate)):
                if _points_close(a, candidate[shift:] + candidate[:shift], tolerance):
                    return True
        return not a
    return _points_close(a, b, tolerance) or _points_close(a, b[::-1], tolerance)


def _primitives_match(first: tuple, second: tuple, tolerance: float) -> bool:
    """Whether two custom-pad primitive sets match one to one (`_geometry_equal`), in any order."""
    if len(first) != len(second):
        return False
    free = list(second)
    for primitive in first:
        partner = next((index for index, other in enumerate(free)
                        if _geometry_equal(primitive, other, tolerance)), None)
        if partner is None:
            return False
        free.pop(partner)
    return True


class DefaultValue(str):
    """@brief A pad setting's value that the file leaves out and KiCad takes by default (review RK3-F8).

    @note A `str` (the canonical text of the value, e.g. «45») so every
        consumer that compares or shows texts is unaffected; its type tells
        the row to say «45 (predefinito)» instead of «non impostato»: an
        absent form is not «no value» to KiCad, it is the default.
    """


def _record_default_spoke_angle(pad: PadRecord) -> str:
    """KiCad's default spoke angle of a READ pad, as `_default_spoke_angle` gives it for the pad's form.

    The anchor of a custom pad is read back from its ``options`` setting
    text (`_options_setting_text`): the setting is absent when the options
    are KiCad's defaults (a circular anchor), and names «(anchor rect)»
    otherwise when the anchor is rectangular. CONTRACT CHANGED 2026-11-22
    (review M3-5): a custom pad without the text «(anchor circle)» read as
    rectangular, against KiCad 10's own default.
    """
    circular = pad.shape == "circle" or (pad.shape == "custom" and not any(
        name == "options" and "(anchor rect)" in text for name, text in pad.settings))
    return "45" if circular else "90"


#: The pad setting whose absent value is a per-pad default the comparison
#: knows (`_record_default_spoke_angle`).
_SPOKE_ANGLE_SETTING = "thermal_bridge_angle"


def _can_have_spokes(pad: PadRecord) -> bool:
    """Whether a zone can ever join a pad with thermal spokes: a copper pad (some ``*.Cu`` layer) that is not NPTH.

    Review N3-4: KiCad's zone filler draws spokes only between a zone and
    a pad of the zone's net; an NPTH hole can carry no net and a pad on no
    copper layer (a paste-only or mask-only aperture) meets no zone, so
    neither has a spoke angle to compare -- before, their absent angles
    still read «45 (predefinito) invece di 90 (predefinito)».
    @note CONTRACT CHANGED 2026-11-22 (review of the RN3 fix): a pad whose
        zone connection -- its own ``zone_connect``, else the footprint's
        (`PadRecord.inherited_zone_connect`) -- is KiCad's «none» (0) or
        «solid» (2), or «thermal for through-hole only» (3) on a pad that
        is not ``thru_hole``, never gets spokes, whatever the zone says (a
        pad or footprint override wins over the zone). These are KiCad's
        declared ZONE_CONNECTION values, and kicad-cli 10.0 confirmed them
        (2026-11-22): a round pad at rotation 30 and 0 gives the same zone
        fill with pad-level 0, 2, SMD 3 and footprint-level 2, and
        different spokes with 1 and through-hole 3. Without any written
        connection the zone decides, which the footprint cannot know, so
        spokes stay possible.
    """
    if pad.pad_type == "np_thru_hole" or not any(layer.endswith(".Cu") for layer in pad.layers):
        return False
    connection = next((text for name, text in pad.settings if name == "zone_connect"),
                      pad.inherited_zone_connect)
    value = None if connection is None else _spoke_number(connection)
    if value in (_ZONE_CONNECT_NONE, _ZONE_CONNECT_SOLID):
        return False
    return not (value == _ZONE_CONNECT_THT_THERMAL and pad.pad_type != "thru_hole")


#: KiCad's ZONE_CONNECTION values as written in ``(zone_connect N)``: 0 no
#: connection, 2 solid, 3 thermal on through-hole pads only (solid on the
#: others); 1 thermal and -1 inherited (KiCad's default, dropped from the
#: settings) leave spokes possible.
_ZONE_CONNECT_NONE = 0.0
_ZONE_CONNECT_SOLID = 2.0
_ZONE_CONNECT_THT_THERMAL = 3.0


def _effective_spoke_angle(settings: tuple, pad: PadRecord) -> tuple:
    """(text or None, is default) of one pad's effective spoke angle (review M3-4, N3-4).

    The written value when the record keeps one; else KiCad's default for
    the pad (`_record_default_spoke_angle`) when the pad can have spokes
    (`_can_have_spokes`); else (None, False): no angle at all.
    """
    written = [text for name, text in settings if name == _SPOKE_ANGLE_SETTING]
    if written:
        return ", ".join(written), False
    if not _can_have_spokes(pad):
        return None, False
    return _record_default_spoke_angle(pad), True


def _spoke_angle_difference(mine_settings: tuple, their_settings: tuple, generated: PadRecord,
                            reference: PadRecord) -> tuple:
    """The spoke-angle setting difference of two pads compared by their EFFECTIVE angles (review M3-4), or ().

    Each side's angle is its written value when the record keeps one,
    else KiCad's default for that pad (`_record_default_spoke_angle`: 45 on
    a circle or a custom pad with a circular anchor, 90 otherwise). A
    record drops a written angle equal to its shape's default (as KiCad
    does on save), so comparing the texts alone said «45 (predefinito)
    invece di 45» for an explicit 45 on a circle against one on a
    rectangle, and nothing for two absent angles of different defaults (45
    against 90). Returns ((name, generated, reference),) when the effective
    angles differ, a side without a written angle given as a `DefaultValue`
    so the row says «(predefinito)»; () when they agree.
    @note CONTRACT CHANGED 2026-11-22 (review N3-4): a pad that cannot
        have spokes (`_can_have_spokes`: NPTH, no copper layer) and writes
        no angle has none: two such pads, or one against a KiCad default,
        give (); a written angle against it still differs, the missing
        side read «non impostato» (None).
    """
    mine, mine_default = _effective_spoke_angle(mine_settings, generated)
    theirs, theirs_default = _effective_spoke_angle(their_settings, reference)
    if mine == theirs:
        return ()
    if (mine is None and theirs_default) or (theirs is None and mine_default):
        # A default on one side and no possible spoke on the other: the
        # pad type or layers difference already tells it.
        return ()
    return ((_SPOKE_ANGLE_SETTING, DefaultValue(mine) if mine_default else mine,
             DefaultValue(theirs) if theirs_default else theirs),)


#: The period of a pad's thermal spokes, degrees (review RN3-F2). KiCad's
#: zone filler draws FOUR spokes a quarter turn apart, so a spoke angle θ
#: and θ + 90 give the same copper. Measured with kicad-cli 10.0 (``pcb
#: export gerbers --check-zones``, 2026-11-22) on a GND zone around circle,
#: rect, square, oval, roundrect and trapezoid pads: the zone fill
#: rasterised at 1 µm differs by edge pixels only for θ against θ + 90,
#: θ + 180 and θ - 90 (0/90, 30/120, 45/135, 15/105, -60/30, 45/225), and
#: where KiCad writes a different number of vertices (45 against 135 on a
#: rect, the open case of the review) every extra vertex lies within 1 nm
#: of the other outline -- collinear points of the same copper; 30
#: against 60 and 0 against 45 differ by spokes moved (> 50 000 µm²).
_SPOKE_PERIOD_DEG = 90.0


def _spoke_number(text) -> Optional[float]:
    """One effective spoke angle as a finite number of degrees; None when the text is not one number.

    An angle a file repeats (texts joined by «, ») or a non-numeric token
    is not one number: such a pad keeps the comparison by text.
    """
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _spoke_shift_mm(first: float, second: float, size: tuple) -> float:
    """How far a spoke moves at the pad's half diagonal between two spoke directions, mm.

    The directions are compared modulo `_SPOKE_PERIOD_DEG` and the angle
    is judged as a length -- the chord 2 R sin(da/2) at R the pad's half
    diagonal, the same measure as `_rotation_shift_mm` -- so ONE tolerance
    in mm decides lengths and angles.
    @note Declared limit: the spoke runs on beyond the pad by the zone's
        thermal gap, which the footprint does not know, so this chord is a
        LOWER bound of how far the spoke's copper moves. Under a tolerance
        above 0 a spoke turn can therefore pass as equal while its copper
        outside the pad moved more than the tolerance. With the default
        exact tolerance (`DEFAULT_TOLERANCE_MM`, the only one production
        callers use) only the float noise is allowed and the bound changes
        nothing; a spoke length from the board's zone would remove the
        limit, and no threshold of its own stands in for it.
    """
    delta = (second - first) % _SPOKE_PERIOD_DEG
    delta = min(delta, _SPOKE_PERIOD_DEG - delta)
    radius = math.hypot(size[0], size[1]) / 2
    return 2 * radius * math.sin(math.radians(delta) / 2)


def _mirror_invariant_spoke(angle: float) -> bool:
    """Whether a mirror leaves a spoke angle's set of directions unchanged: a multiple of 45 degrees.

    A mirror maps the direction θ to -θ (measured, see `_spoke_delta`);
    -θ and θ are one set of four spokes exactly when 2θ is a multiple of
    `_SPOKE_PERIOD_DEG`. The tolerance only absorbs the float noise of a
    division, it decides no measured value.
    """
    return math.isclose(angle / 45.0, round(angle / 45.0), abs_tol=1e-9)


def _spoke_delta(generated: PadRecord, aligned: dict, reference: PadRecord, round_pad: bool,
                 tolerance: float) -> Optional[tuple]:
    """(setting differences, rotations or None) of two pads' thermal spokes compared by direction (RN3-F2/F3).

    The spokes are compared by what the copper is: their direction on the
    board modulo `_SPOKE_PERIOD_DEG`, in the reference's frame. Each pad's
    angle is its effective one (`_effective_spoke_angle`: written, else
    KiCad's default). The generated angle follows the alignment: a mirror
    negates it, a quarter turn of the footprint or a quarter dropped by
    `_board_pad` changes nothing modulo 90. Measured with kicad-cli 10.0
    (2026-11-22, see `_SPOKE_PERIOD_DEG`): a pad with rotation r and angle
    θ mirrored (rotation -r, angle -θ) gives the mirror image of its zone
    fill (circle r 20 θ 50 against r -20 θ -50, rect r 30 θ 20 against
    r -30 θ -20, rect r 30 θ 45 against r -30 θ -45); unmirrored, those
    pairs differ.

    For a pair of round pads (`round_pad`, both `_rotation_free`) the
    rotation is not compared as copper, but it turns the spokes: their
    board direction is (rotation + θ) modulo 90. Measured: a circle at
    rotation 30 with θ 0 equals one at rotation 0 with θ 30, at rotation
    30 with θ 45 equals rotation 0 with θ 75, at rotation 30 with θ 15
    equals rotation 0 with θ 45; rotation 30 θ 0 against rotation 0 θ 60,
    and rotation 110 θ 0 against rotation 0 θ 30, differ. Every other pair
    has its rotation compared on its own (`_pad_delta`), so its spokes are
    compared in the pad's frame, θ alone.

    @return None when an angle is not one number (`_spoke_number`): the
        caller keeps the comparison by text. Else (settings, rotations):
        settings is () when the directions agree within the tolerance,
        else ((«thermal_bridge_angle», generated text, reference text),)
        when the angles themselves point apart (a `DefaultValue` for
        KiCad's default; a mirrored generated angle off the 45-degree grid
        written negated, «-30», its direction in the reference's frame)
        -- empty when only the rotations of two round pads do; rotations
        is (generated aligned rotation, reference rotation) in [0, 360)
        when two round pads' rotations turn their spokes apart, else
        None. When either pad can have no spokes (`_can_have_spokes`: NPTH,
        no copper, a zone connection of none, solid or through-hole-only
        thermal on another pad type) there is no direction to compare: the
        written angles are compared as texts (`_spoke_angle_difference`,
        review N3-4) and a round pad's rotation is never a difference.
    @note The angle and the rotation of two round pads are each judged
        against the tolerance; when the directions differ beyond it only
        through the sum of two parts each within it, every part that moved
        at all is named, so a difference is never reported without a cause.
    """
    mine, mine_default = _effective_spoke_angle(generated.settings, generated)
    theirs, theirs_default = _effective_spoke_angle(reference.settings, reference)
    if not (_can_have_spokes(generated) and _can_have_spokes(reference)):
        # No spoke possible on a side: the written-or-nothing comparison
        # of review N3-4 (an angle on an NPTH hole is still reported), and
        # no rotation folding -- without spokes a round pad's rotation
        # changes no copper (measured with kicad-cli, `_can_have_spokes`).
        return _spoke_angle_difference(generated.settings, reference.settings, generated, reference), None
    first, second = _spoke_number(mine), _spoke_number(theirs)
    if first is None or second is None:
        return None
    mirrored = bool(aligned.get("mirrored"))
    turned = -first if mirrored else first
    size = (reference.width, reference.height)
    rotations = None
    if round_pad:
        # An older caller's dict has no turned rotation: the mirrored file
        # rotation stands in (a quarter turn is nothing modulo 90).
        fallback = (-generated.rotation if mirrored else generated.rotation) % 360.0
        rotations = (aligned.get("turned_rotation", fallback), reference.rotation % 360.0)
        total = _spoke_shift_mm(rotations[0] + turned, rotations[1] + second, size)
    else:
        total = _spoke_shift_mm(turned, second, size)
    if total <= tolerance + _FLOAT_NOISE_MM:
        return (), None
    angle_shift = _spoke_shift_mm(turned, second, size)
    rotation_shift = 0.0 if rotations is None else _spoke_shift_mm(rotations[0], rotations[1], size)
    angle_moved = angle_shift > tolerance + _FLOAT_NOISE_MM
    rotation_moved = rotation_shift > tolerance + _FLOAT_NOISE_MM
    if not (angle_moved or rotation_moved):
        # Only the sum of two parts, each within the tolerance, moved the
        # spokes beyond it: name every part that moved at all.
        angle_moved = angle_shift > _FLOAT_NOISE_MM
        rotation_moved = rotation_shift > _FLOAT_NOISE_MM
    settings = ()
    if angle_moved or not rotation_moved:
        if mirrored and not _mirror_invariant_spoke(first):
            text = _canonical_text(_pure_number(-first))
        else:
            # On the 45-degree grid (KiCad's defaults always are) the
            # written text names the mirrored direction too.
            text = DefaultValue(mine) if mine_default else mine
        settings = ((_SPOKE_ANGLE_SETTING, text, DefaultValue(theirs) if theirs_default else theirs),)
    return settings, (rotations if rotation_moved else None)


def _settings_with_spoke_angle(mine_settings: tuple, their_settings: tuple, generated: PadRecord,
                               reference: PadRecord) -> tuple:
    """Every setting difference of two pads, the spoke angle compared by effective value (review RK3-F8, M3-4).

    The other settings are compared by text (`_settings_differences`); the
    spoke angle by `_spoke_angle_difference`, in its sorted place.
    """
    others = _settings_differences(
        tuple(item for item in mine_settings if item[0] != _SPOKE_ANGLE_SETTING),
        tuple(item for item in their_settings if item[0] != _SPOKE_ANGLE_SETTING))
    return tuple(sorted(others + _spoke_angle_difference(mine_settings, their_settings, generated, reference),
                        key=lambda item: item[0]))


def _settings_differences(first: tuple, second: tuple) -> tuple:
    """((name, first text or None, second text or None), ...) of the setting names whose values differ.

    `first` and `second` are sorted (name, text) pairs; a name repeated
    (a sub-form a file writes twice) is compared as the sorted list of its
    texts, joined by «, ». Fabrication properties are never among them
    (`PadRecord.fabrication`).
    """
    def grouped(pairs):
        """{name: «text, text»} of sorted pairs."""
        groups: dict = {}
        for name, text in pairs:
            groups.setdefault(name, []).append(text)
        return {name: ", ".join(texts) for name, texts in groups.items()}

    mine, theirs = grouped(first), grouped(second)
    return tuple((name, mine.get(name), theirs.get(name))
                 for name in sorted(set(mine) | set(theirs)) if mine.get(name) != theirs.get(name))


def _pad_delta(generated: PadRecord, aligned: dict, reference: PadRecord, tolerance: float) -> PadDelta:
    """The PadDelta of one matched pair; `aligned` is the generated pad in the reference frame.

    `aligned` may be a dict of an older caller without the shape data
    (``chamfer``, ``rect_delta``, ``primitives``): the generated pad's own
    values, unmirrored, stand in for them.
    """
    target = _board_pad(reference)
    differences = []
    centre = (reference.x - aligned["x"], reference.y - aligned["y"])
    if not _close(centre, (0.0, 0.0), tolerance):
        differences.append("centre")
    if not _close(aligned["size"], target["size"], tolerance):
        differences.append("size")
    drills = (aligned["drill"], target["drill"])
    if (drills[0] is None) != (drills[1] is None) or (
            drills[0] is not None and not _close(drills[0], drills[1], tolerance)):
        differences.append("drill")
    if not _close(aligned["copper"], target["copper"], tolerance):
        differences.append("drill_offset")
    if generated.shape != reference.shape:
        differences.append("shape")
    if generated.pad_type != reference.pad_type:
        differences.append("type")
    if generated.layers != reference.layers:
        differences.append("layers")
    symmetric = _half_turn_symmetric(reference) and _half_turn_symmetric(generated)
    round_pad = _rotation_free(reference) and _rotation_free(generated)
    # Review RN3-F2/F3: the thermal spokes compared by board direction
    # modulo a quarter turn; for two round pads that folds in their
    # rotations, which the copper alone ignores (`_spoke_delta`).
    spoke = _spoke_delta(generated, aligned, reference, round_pad, tolerance)
    rotation = (aligned["rotation"], target["rotation"])
    if not round_pad and _rotation_shift_mm(
            aligned["rotation"], target["rotation"], target["size"], symmetric) > tolerance + _FLOAT_NOISE_MM:
        differences.append("rotation")
    elif round_pad and spoke is not None and spoke[1] is not None:
        # Two round pads whose rotations turn their spokes apart: the
        # rotation is a difference, told with the aligned rotations.
        differences.append("rotation")
        rotation = spoke[1]
    corners = (generated.corner_radius, reference.corner_radius)
    if None not in corners and not _close(corners[0], corners[1], tolerance):
        differences.append("corner_radius")
    chamfers = (aligned.get("chamfer", generated.chamfer), target["chamfer"])
    if chamfers[0] != chamfers[1]:
        # The ratio is a pure number (a fraction of the smaller side), read
        # at KiCad's written resolution (`_pure_number`, review E-R7) and
        # compared exactly, never against the length tolerance; the corners
        # were brought to one rotation by `_board_pad`.
        differences.append("chamfer")
    deltas = (aligned.get("rect_delta", generated.rect_delta), target["rect_delta"])
    if not _close(deltas[0], deltas[1], tolerance):
        differences.append("rect_delta")
    primitives = (aligned.get("primitives", generated.primitives), target["primitives"])
    if not _primitives_match(primitives[0], primitives[1], tolerance):
        differences.append("primitives")
    mine_settings, their_settings, uncompared = generated.settings, reference.settings, ()
    other_frame = (aligned.get("quarters_dropped", 0) - target["quarters_dropped"]) % 4 != 0
    frame_settings_compared = not (aligned.get("mirrored") or other_frame)
    # Review N3-3, then RN3-F2/F3: the spoke angle is compared in every
    # frame when both angles are numbers (`_spoke_delta` brings them into
    # the reference's frame); an unreadable angle is compared by text in
    # one frame and named uncompared across frames.
    spoke_compared = frame_settings_compared or spoke is not None
    if not frame_settings_compared:
        # Settings in the pad's own frame are neither mirrored nor turned
        # by the normalisation: named as not compared rather than compared
        # in two different frames (review E-R9 for a mirror, L4-3 for a
        # different number of quarters dropped).
        left_out = _PAD_FRAME_SETTINGS - ({_SPOKE_ANGLE_SETTING} if spoke_compared else set())
        uncompared = tuple(sorted({name for name, _text in (*mine_settings, *their_settings)
                                   if name in left_out}))
        mine_settings = tuple(item for item in mine_settings if item[0] not in left_out)
        their_settings = tuple(item for item in their_settings if item[0] not in left_out)
    # Review RK3-F8: an absent spoke angle is KiCad's default, said as such;
    # review M3-4: the angles are compared by their effective values. In
    # two different pad frames an unreadable angle is not compared at all
    # (above, named uncompared).
    if spoke is not None:
        others = _settings_differences(
            tuple(item for item in mine_settings if item[0] != _SPOKE_ANGLE_SETTING),
            tuple(item for item in their_settings if item[0] != _SPOKE_ANGLE_SETTING))
        settings = tuple(sorted(others + spoke[0], key=lambda item: item[0]))
    elif spoke_compared:
        settings = _settings_with_spoke_angle(mine_settings, their_settings, generated, reference)
    else:
        settings = _settings_differences(mine_settings, their_settings)
    if settings:
        differences.append("settings")
    return PadDelta(
        number=reference.number, pad_type=reference.pad_type, centre=centre,
        size=(aligned["size"], target["size"]), drill=drills,
        drill_offset=(aligned["copper"], target["copper"]),
        shape=(generated.shape, reference.shape),
        pad_type_pair=(generated.pad_type, reference.pad_type),
        layers=(tuple(sorted(generated.layers)), tuple(sorted(reference.layers))),
        rotation=rotation, corner_radius=corners,
        differences=tuple(differences), chamfer=chamfers, rect_delta=deltas,
        primitives=(len(primitives[0]), len(primitives[1])), settings=settings,
        fabrication=(generated.fabrication, reference.fabrication), uncompared=uncompared,
        position=(generated.x, generated.y))


def _pad_key(pad: PadRecord) -> str:
    """A text that orders pads by their CONTENT alone, never by their place in the file.

    Two pads with the same key are interchangeable for the comparison
    (every field the comparison reads is in it), so which of them a tie
    picks changes nothing in the result. Sets are spelled sorted. The
    number is part of it (review of 2026-11-22, N3-1): pads compared apart
    (`component_check._apart_pair_lines`) mix numbers in one group, so two
    pads differing only by number are not interchangeable there.
    """
    chamfer = None if pad.chamfer is None else (pad.chamfer[0], tuple(sorted(pad.chamfer[1])))
    return repr((str(pad.number), pad.pad_type, pad.shape, pad.x, pad.y, pad.rotation, pad.width, pad.height,
                 pad.drill, pad.drill_offset, tuple(sorted(pad.layers)), pad.corner_radius, chamfer,
                 pad.rect_delta, pad.primitives, pad.settings, pad.fabrication, pad.inherited_zone_connect))


def _pair_group(generated: list, aligned: list, reference: list,
                tolerance: float = DEFAULT_TOLERANCE_MM) -> tuple:
    """Pairs (index in generated, index in reference) of one number by cost; then the leftovers.

    Review L4-1: pads of one number often share a centre (an exposed pad on
    F.Cu, its thermal via at the centre, its copy on B.Cu, a paste window);
    paired by distance alone, the file order decided which pad met which,
    and a re-save or a shuffled file read «Pad 49: dimensioni 5.6 invece di
    0.5». Now, independent of the file order:

    1. exactly equal pads (no physical difference at all, `_pad_delta`, and
       the same number) are paired one to one first;
    2. the rest by a lexicographic cost: the distance of the centres (in
       whole nanometres, `_kicad_length`, so float noise never decides),
       then how many PHYSICAL aspects differ (type, shape, layers, size,
       drill, settings...), then whether the number differs; ties of equal
       cost are broken by the pads' content (`_pad_key`, number included),
       and pads with equal content are interchangeable.

    @note CONTRACT CHANGED 2026-11-22 (review N3-1): the number counts in
        the cost. Pads paired by number (`compare_footprints`) share it, so
        nothing changes there; pads compared apart
        (`component_check._apart_pair_lines`: blank against «MP» lands,
        copperless pads) mix numbers, and a front land «MP» and a back land
        without number stacked at one centre, each resized against the
        library's, were paired across the sides on a cost tie (one size
        difference each way) and read «numero MP invece di nessun numero;
        layer F.Cu … invece di B.Cu …». A number difference is still
        reported when the positions or the other aspects say the pads
        belong together (distance comes first).
    @note CONTRACT CHANGED 2026-11-22 (review O3-F1): the number is a
        separate, LATER key of the cost, not one more aspect summed with the
        physical ones. Summed, identical stacked lands with swapped
        numbering (blank on F.Cu and «MP» on B.Cu, the library the other
        way) tied front-to-front (number) with front-to-back (layers), and
        the content order paired them across the sides. Physical first, the
        lands pair by side and the row names the number difference; a pair
        that differs physically in fewer aspects always wins over a better
        number match at the same distance.

    Each step takes the cheapest pair whose two pads are still free (a
    greedy assignment on the sorted costs). Declared limit: greedy, not a
    minimum-sum assignment -- with a declared tolerance, «equal» is not
    transitive and a different choice could pair one more pad; at the
    default exact comparison step 1 is a maximum matching.
    @param tolerance The comparison's tolerance, mm (`compare_footprints`).
    """
    slack = tolerance + _FLOAT_NOISE_MM
    gen_keys = [_pad_key(pad) for pad in generated]
    ref_keys = [_pad_key(pad) for pad in reference]
    distance = {(i, j): _kicad_length(math.hypot(aligned[i]["x"] - reference[j].x,
                                                 aligned[i]["y"] - reference[j].y))
                for i in range(len(generated)) for j in range(len(reference))}
    counts: dict = {}

    def differing(i: int, j: int) -> tuple:
        """(physical aspects that differ, 1 when the number differs else 0), computed once per pair.

        Compared as a tuple, so the number only breaks ties of the physical
        count (review O3-F1); `(0, 0)` means exactly equal.
        """
        if (i, j) not in counts:
            renumbered = int(str(generated[i].number) != str(reference[j].number))
            physical = len(_pad_delta(generated[i], aligned[i], reference[j], tolerance).differences)
            counts[(i, j)] = (physical, renumbered)
        return counts[(i, j)]

    used_g, used_r, pairs = set(), set(), []

    def take(candidates) -> None:
        """Pair each candidate (..., i, j) in order when both pads are still free."""
        for *_cost, i, j in candidates:
            if i not in used_g and j not in used_r:
                used_g.add(i)
                used_r.add(j)
                pairs.append((i, j))

    take(sorted((gen_keys[i], ref_keys[j], i, j) for (i, j), value in distance.items()
                if value <= slack and differing(i, j) == (0, 0)))
    rest = sorted((value, i, j) for (i, j), value in distance.items() if i not in used_g and j not in used_r)
    start = 0
    while start < len(rest):
        end = start
        while end < len(rest) and rest[end][0] == rest[start][0]:
            end += 1
        # One block of equal distance: the pairs still free, fewest
        # physical differences first, then a number difference, content as
        # the tie-break.
        take(sorted((differing(i, j), gen_keys[i], ref_keys[j], i, j) for _value, i, j in rest[start:end]
                    if i not in used_g and j not in used_r))
        start = end
    left_g = [i for i in range(len(generated)) if i not in used_g]
    left_r = [j for j in range(len(reference)) if j not in used_r]
    return pairs, left_g, left_r


def _courtyard_delta(layer: str, generated: Optional[tuple], reference: Optional[tuple],
                     mirrored: bool, quarters: int, offset: tuple, tolerance: float) -> CourtyardDelta:
    """The CourtyardDelta of one layer; the generated box is aligned corner by corner.

    A quarter turn and a mirror map an axis-aligned box onto an axis-aligned
    box, so aligning its four corners is exact.
    """
    aligned = None
    if generated is not None:
        x0, y0, x1, y1 = generated
        corners = [_place(x, y, mirrored, quarters) for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
        box = _box(corners)
        aligned = (box[0] + offset[0], box[1] + offset[1], box[2] + offset[0], box[3] + offset[1])
    if aligned is None or reference is None:
        return CourtyardDelta(layer, aligned, reference, None, True)
    delta = tuple(r - g for r, g in zip(reference, aligned))
    return CourtyardDelta(layer, aligned, reference, delta, not _close(delta, (0.0,) * 4, tolerance))


def compare_footprints(generated: Union[str, FootprintRecord], reference: Union[str, FootprintRecord],
                       tolerance_mm: float = DEFAULT_TOLERANCE_MM) -> FootprintComparison:
    """@brief Compare a generated footprint with a reference footprint, pads matched by number.

    @param generated The generated footprint: its .kicad_mod text or a
        FootprintRecord.
    @param reference The reference footprint (the declared library one),
        text or FootprintRecord.
    @param tolerance_mm Largest difference, mm, still called «the same»; a
        finite number >= 0. Default `DEFAULT_TOLERANCE_MM` (0: exact, on
        lengths rounded as KiCad loads them, review L4-5):
        identical-or-different, the deltas left to the user.
    @return The FootprintComparison.
    @throws FootprintReadError When a text cannot be read (`read_footprint_text`).
    @throws ValueError When the tolerance is not a finite number >= 0.
    @note Alignment, structural: among no mirror / mirror and the four
        quarter turns, ranked by the RMS residual of the pad positions
        shared BY NUMBER after a least-squares origin; a turn or a mirror
        is adopted only when that residual is below half the separation the
        layout itself gives it from no turn (`_choose_alignment`), so a
        scaled or noisy copy is never reported turned or mirrored. It needs
        two shared positions; with fewer the footprints are compared as
        they are.
    @note Origin: the per-axis median of the pad offsets, reported only
        when it is a shift common to every pad (`_common_offset`): a single
        pad moved among three or more is a pad delta, an equal shift of all
        is the origin, a pitch error is pad deltas measured from the
        footprints' own origins. With exactly two shared positions and one
        moved pad, no common shift exists and both pads show their raw
        deltas.
    @note Rotation, mirror and origin offset are REPORTED (`rotation_deg`,
        `mirrored`, `origin_offset`) and keep the comparison from being
        `identical`; the per-pad deltas are measured after them so that one
        turn does not show up as N moved pads.
    """
    if (isinstance(tolerance_mm, bool) or not isinstance(tolerance_mm, (int, float))
            or not math.isfinite(tolerance_mm) or tolerance_mm < 0):
        raise ValueError("tolerance_mm must be a finite number >= 0")
    tolerance = float(tolerance_mm)
    gen = generated if isinstance(generated, FootprintRecord) else read_footprint_text(generated)
    ref = reference if isinstance(reference, FootprintRecord) else read_footprint_text(reference)
    gen_groups, ref_groups = _groups(gen.pads), _groups(ref.pads)
    anchors = _anchors(gen_groups, ref_groups)
    determined = len(anchors) >= 2
    if determined:
        mirrored, quarters = _choose_alignment(anchors)
        offset = _common_offset(_offsets(anchors, (mirrored, quarters)), tolerance)
    else:
        mirrored, quarters, offset = False, 0, (0.0, 0.0)
    deltas, only_gen, only_ref = [], [], []
    # Review LIB4-F4: where each unmatched pad lies (its own footprint's
    # frame), to tell apart pads of one number in the row.
    only_gen_at, only_ref_at = [], []
    # Review N3-5: where each unmatched pad sits in its record's pad list,
    # so the caller can compare unmatched pads apart.
    gen_index = {id(pad): index for index, pad in enumerate(gen.pads)}
    ref_index = {id(pad): index for index, pad in enumerate(ref.pads)}
    only_gen_index, only_ref_index = [], []
    for number in sorted(set(gen_groups) | set(ref_groups), key=natural_key):
        mine, theirs = gen_groups.get(number, []), ref_groups.get(number, [])
        aligned = [_board_pad(pad, mirrored, quarters, offset) for pad in mine]
        pairs, left_g, left_r = _pair_group(mine, aligned, theirs, tolerance)
        # Pads of one number listed by content, so a shuffled file gives the
        # same list (review L4-1).
        for i, j in sorted(pairs, key=lambda pair: (_pad_key(theirs[pair[1]]), _pad_key(mine[pair[0]]))):
            deltas.append(_pad_delta(mine[i], aligned[i], theirs[j], tolerance))
        only_gen.extend(mine[i].number for i in left_g)
        only_ref.extend(theirs[j].number for j in left_r)
        only_gen_at.extend((mine[i].x, mine[i].y) for i in left_g)
        only_ref_at.extend((theirs[j].x, theirs[j].y) for j in left_r)
        only_gen_index.extend(gen_index[id(mine[i])] for i in left_g)
        only_ref_index.extend(ref_index[id(theirs[j])] for j in left_r)
    courtyards = tuple(
        _courtyard_delta(layer, gen.courtyards.get(layer), ref.courtyards.get(layer),
                         mirrored, quarters, offset, tolerance)
        for layer in COURTYARD_LAYERS if layer in gen.courtyards or layer in ref.courtyards)
    footprint_differences, uncompared, zone_aspects = _footprint_level(
        gen, ref, mirrored, quarters, offset, tolerance)
    pad_uncompared = sorted({name for delta in deltas for name in delta.uncompared})
    return FootprintComparison(
        generated_name=gen.name, reference_name=ref.name, tolerance_mm=tolerance,
        rotation_deg=90 * quarters, mirrored=mirrored, transform_determined=determined,
        origin_offset=(float(offset[0]), float(offset[1])), pads=tuple(deltas),
        only_generated=tuple(only_gen), only_reference=tuple(only_ref),
        courtyards=courtyards, anchors=len(anchors),
        footprint_differences=footprint_differences,
        uncompared=uncompared + tuple(f"pad:{name}" for name in pad_uncompared),
        zone_aspects=zone_aspects, only_generated_positions=tuple(only_gen_at),
        only_reference_positions=tuple(only_ref_at), only_generated_indices=tuple(only_gen_index),
        only_reference_indices=tuple(only_ref_index))


def _place_points(points, mirrored: bool, quarters: int, offset: tuple) -> tuple:
    """Footprint-frame points placed by an alignment: mirrored, turned (`_place`), then shifted."""
    return tuple((px + offset[0], py + offset[1])
                 for px, py in (_place(x, y, mirrored, quarters) for x, y in points))


def _placed_graphic(record: tuple, mirrored: bool, quarters: int, offset: tuple) -> tuple:
    """A graphic record (`_graphic_record`) placed by an alignment; a «raw» record is returned as it is."""
    if record[0] == "raw":
        return record
    return (record[0], record[1], record[2], _place_points(record[3], mirrored, quarters, offset),
            *record[4:])


def _unmatched(first: list, second: list, same: Callable[[tuple, tuple], bool]) -> tuple:
    """(first left over, second left over): the items of each list with no partner under `same`, one to one.

    Greedy in list order: the geometric equality used here is an equality
    up to the tolerance, so a first partner found is a right one.
    """
    free = list(second)
    left = []
    for item in first:
        partner = next((index for index, other in enumerate(free) if same(item, other)), None)
        if partner is None:
            left.append(item)
        else:
            free.pop(partner)
    return left, free


def _outlines_match(first: tuple, second: tuple, tolerance: float) -> bool:
    """Whether two zones' polygon lists match one to one, each from any vertex in either winding."""
    def same(a, b):
        """One polygon against another (`_geometry_equal` of two «poly» records)."""
        return _geometry_equal(("poly", 0.0, False, a), ("poly", 0.0, False, b), tolerance)
    left, free = _unmatched(list(first), list(second), same)
    return not left and not free


def _zone_aspect_names(first: tuple, second: tuple, tolerance: float) -> list:
    """What differs between two zone records: «layers», «outline», then each differing setting token."""
    names = []
    if first[0] != second[0]:
        names.append("layers")
    if first[1] is None or second[1] is None:
        if first[3] != second[3]:
            names.append("outline")
    elif not _outlines_match(first[1], second[1], tolerance):
        names.append("outline")
    names.extend(name for name, _mine, _theirs in _settings_differences(first[2], second[2]))
    return names


def _footprint_level(gen: FootprintRecord, ref: FootprintRecord, mirrored: bool = False,
                     quarters: int = 0, offset: tuple = (0.0, 0.0),
                     tolerance: float = DEFAULT_TOLERANCE_MM) -> tuple:
    """(differences, uncompared, zone aspects) of the footprint-level settings, graphics and zones.

    The settings carry no coordinates and are always compared. The graphics
    (copper, mask, paste, ``Edge.Cuts``) and the zones are compared BY
    GEOMETRY after the alignment the pads use (the generated item mirrored,
    turned and shifted into the reference's frame): one to one, a line or
    arc either way round, a polygon from any vertex in either winding, a
    zone by its layer set, its settings and its outline (review E-R2, E-R4,
    E-R5). A graphic aspect's difference is (layer or «zone», generated
    items without a partner, reference items without a partner). An item
    whose geometry cannot be read («raw») is compared by its canonical text
    when the alignment changes nothing (`plain`); otherwise it is left out
    and its aspect returned as uncompared, so the row names it instead of
    calling it equal or different. `zone aspects` are the names of what
    differs between the leftover zones paired as closely as possible
    (`_zone_aspect_names`).
    """
    plain = (quarters % 4 == 0 and not mirrored
             and all(abs(value) <= tolerance + _FLOAT_NOISE_MM for value in offset))
    differences = list(_settings_differences(gen.settings, ref.settings))
    uncompared = []
    zone_aspects: list = []
    mine, theirs = gen.graphics or {}, ref.graphics or {}
    for aspect in sorted(set(mine) | set(theirs)):
        if aspect == "zone":
            # A zone record: (layers, outlines or None, settings, raw text).
            generated = [(z[0], None if z[1] is None else tuple(
                _place_points(polygon, mirrored, quarters, offset) for polygon in z[1]), z[2], z[3])
                for z in mine.get(aspect, ())]
            reference = list(theirs.get(aspect, ()))
            if not plain and any(z[1] is None for z in (*generated, *reference)):
                uncompared.append(aspect)
                generated = [z for z in generated if z[1] is not None]
                reference = [z for z in reference if z[1] is not None]
            left, free = _unmatched(generated, reference,
                                    lambda a, b: not _zone_aspect_names(a, b, tolerance))
            if left or free:
                differences.append((aspect, str(len(left)), str(len(free))))
                pool = list(free)
                for zone in left:
                    if not pool:
                        break
                    names = [_zone_aspect_names(zone, other, tolerance) for other in pool]
                    best = min(range(len(pool)), key=lambda index: len(names[index]))
                    zone_aspects.extend(name for name in names[best] if name not in zone_aspects)
                    pool.pop(best)
            continue
        generated = [_placed_graphic(record, mirrored, quarters, offset) for record in mine.get(aspect, ())]
        reference = list(theirs.get(aspect, ()))
        if not plain and any(record[0] == "raw" for record in (*generated, *reference)):
            uncompared.append(aspect)
            generated = [record for record in generated if record[0] != "raw"]
            reference = [record for record in reference if record[0] != "raw"]
        left, free = _unmatched(generated, reference, lambda a, b: _geometry_equal(a, b, tolerance))
        if left or free:
            differences.append((aspect, str(len(left)), str(len(free))))
    order = {"layers": 0, "outline": 1}
    return (tuple(differences), tuple(uncompared),
            tuple(sorted(zone_aspects, key=lambda name: (order.get(name, 2), name))))


# ── the declared reference ──────────────────────────────────────────────

def split_reference(reference: str) -> Optional[tuple]:
    """@brief («Library», «Name») of a declared ``Library:Name``, None when it is not one.

    @param reference The declared reference, as KiCad writes a footprint
        field (``LIB_ID``: nickname, colon, footprint name).
    @return (nickname, footprint name), both stripped; None when either is
        empty, or a part holds a path separator, a «..» or a control
        character (the parts become a file path in `reference_footprint_path`).
    """
    if not isinstance(reference, str) or ":" not in reference:
        return None
    nickname, name = (part.strip() for part in reference.split(":", 1))
    for part in (nickname, name):
        if (not part or part in (".", "..") or any(c in part for c in "/\\:")
                or any(ord(c) < 32 for c in part)):
            return None
    return nickname, name


def format_reference(nickname: str, footprint_name: str) -> str:
    """@brief The ``Library:Name`` text of a reference (the inverse of `split_reference`).

    @param nickname Library nickname.
    @param footprint_name Footprint name.
    @return ``f"{nickname}:{footprint_name}"``.
    """
    return f"{nickname}:{footprint_name}"


def suggested_references(part_number: str, root: Optional[Path] = None) -> list:
    """@brief ``Library:Name`` SUGGESTIONS for a part number, from the library_footprints witness search.

    @param part_number The part number typed by the user.
    @param root Footprint folder; None for the installed KiCad's.
    @return The candidates of `library_footprints.suggestion_footprints`
        (series codes first, then family names such as ``SRD_Series`` as a
        fallback), each named by its ``.pretty`` folder stem and file stem.
    @note Suggestions only: the user DECLARES the reference. The folder stem
        is the nickname KiCad's own table gives each official library
        (``${KICADn_FOOTPRINT_DIR}/<nickname>.pretty``); a user who
        registered a library under another nickname picks it by hand.
    @note Family names never reach the geometry witness
        (`library_footprints.find_footprints` ignores them): they only
        widen what the user is offered here (review of 2026-11-20).
    """
    from . import library_footprints
    return [format_reference(path.parent.stem, path.stem)
            for path in library_footprints.suggestion_footprints(part_number, root)]


_VARIABLE = re.compile(r"\$\{([^}]+)\}|\$\(([^)]+)\)")

#: KiCad's own path variables whose default is a folder of the INSTALLATION
#: (``share/kicad/<sub-folder>``), one per major version: KiCad defines them
#: itself when neither the environment nor «Configure Paths» sets them
#: (pcbnew/eeschema ``PATHS::GetStockEDALibraryPath`` and friends).
_INSTALL_DIR_VARIABLES = (
    (re.compile(r"KICAD(\d+)_FOOTPRINT_DIR", re.IGNORECASE), "footprints"),
    (re.compile(r"KICAD(\d+)_SYMBOL_DIR", re.IGNORECASE), "symbols"),
    (re.compile(r"KICAD(\d+)_3DMODEL_DIR", re.IGNORECASE), "3dmodels"),
    (re.compile(r"KICAD(\d+)_TEMPLATE_DIR", re.IGNORECASE), "template"),
)
#: KiCad's 3rd-party folder of one major (where the Plugin and Content
#: Manager installs libraries). KiCad's built-in default, used when nothing
#: sets it: ``<Documents>/KiCad/<major>.<minor>/3rdparty``
#: (``PATHS::GetDefault3rdPartyPath``).
_THIRD_PARTY_VARIABLE = re.compile(r"KICAD(\d+)_3RD_PARTY", re.IGNORECASE)
#: The user's template folder; KiCad's default is
#: ``<Documents>/KiCad/<major>.<minor>/template`` of the running version.
_USER_TEMPLATE_VARIABLE = "KICAD_USER_TEMPLATE_DIR"


def _expand(uri: str, lookup: Callable[[str], Optional[str]]) -> tuple:
    """(expanded `uri`, ()) with every ``${NAME}`` / ``$(NAME)`` replaced through `lookup`.

    (None, (names...)) when a variable is unknown: the names that stayed
    unresolved, in order, without repetitions.
    """
    missing = []

    def replace(match):
        """The value of one variable, or the match itself (recorded as missing)."""
        name = match.group(1) or match.group(2)
        value = lookup(name)
        if value is None:
            missing.append(name)
            return match.group(0)
        return str(value)

    expanded = _VARIABLE.sub(replace, uri)
    return (None, tuple(dict.fromkeys(missing))) if missing else (expanded, ())


def _documents_candidates(documents_dir) -> list:
    """The Documents folders KiCad may use: the one given, else Windows' declared one and the home default."""
    if documents_dir is not None:
        return [Path(documents_dir)]
    from ..cad3d import kicad_models
    try:
        return list(kicad_models._documents_folders())
    except (OSError, RuntimeError, ValueError):
        # No resolvable home folder: no Documents default.
        return []


def _third_party_default(major: int, documents: list) -> Optional[str]:
    """KiCad's default ``KICAD<major>_3RD_PARTY``: ``<Documents>/KiCad/<version>/3rdparty``.

    Among the version folders of ``<Documents>/KiCad`` that read the
    variables of `major` (``10.0``, or the nightly ``9.99`` that becomes
    10), the newest whose ``3rdparty`` exists; without one, ``<major>.0``
    of the first Documents folder (KiCad's own default, even before the
    Plugin and Content Manager has created it).
    """
    from ..cad3d import kicad_models
    for folder in documents:
        found = []
        for version, child in kicad_models._version_folders(Path(folder) / "KiCad"):
            if version and kicad_models._series_of(version) == major and (child / "3rdparty").is_dir():
                found.append((tuple(version), child / "3rdparty"))
        if found:
            return max(found, key=lambda item: item[0])[1].as_posix()
    if not documents:
        return None
    return (Path(documents[0]) / "KiCad" / f"{major}.0" / "3rdparty").as_posix()


def _kicad_installations() -> list:
    """(version or None, ``share/kicad`` folder) of every KiCad installation found, read-only.

    Under every declared program root and in the «Uninstall» registry
    (`cad3d.kicad_models`); a version that cannot be read is None (falsy).
    [] when the finder fails.
    """
    try:
        from ..cad3d import kicad_models
        found = []
        for base in kicad_models._install_bases():
            found.extend((version or None, folder / "share" / "kicad")
                         for version, folder in kicad_models._version_folders(base))
        found.extend((version or None, models.parent)
                     for version, models in kicad_models._registered_model_roots())
    except (ImportError, OSError, RuntimeError, ValueError):
        return []
    return found


def unversioned_kicad_shares() -> list:
    """@brief The ``share/kicad`` folders of the KiCad installations whose version cannot be read.

    @return Existing folders, without repetitions, in the finder's order.
        `installed_kicad_shares` leaves these installations out (which
        ``KICAD<N>_*`` they define is unknown); the comparison row names
        them as the reason a ``KICAD<N>_*_DIR`` variable stayed unresolved
        (review E-R11).
    """
    shares = []
    for version, share in _kicad_installations():
        try:
            if not version and share.is_dir() and share not in shares:
                shares.append(share)
        except OSError:
            continue
    return shares


def installed_kicad_shares() -> dict:
    """@brief {KiCad major: its ``share/kicad`` folder} of every KiCad installation found, newest per major.

    @return The installations under every declared program root and those
        of the «Uninstall» registry (read-only, through
        `cad3d.kicad_models`, the finder of the 3D and footprint libraries),
        keyed by the major whose path variables each reads
        (`kicad_models._series_of`: ``10.0.1`` -> 10, nightly ``9.99`` ->
        10); among several of one major, the newest whose ``share/kicad``
        exists. {} when none is found.
    @note An installation whose version cannot be read (a folder without a
        numeric name and no declared version, the unversioned Unix/macOS
        layout) is left out: which ``KICAD<N>_*`` it defines is unknown, so
        it never stands for a major it might not be (review K7-6). Such
        installations are listed by `unversioned_kicad_shares`, so the row
        can say why a variable stayed unresolved (review E-R11).
    """
    found = [(version, share) for version, share in _kicad_installations() if version]
    if not found:
        return {}
    from ..cad3d import kicad_models
    shares: dict = {}
    for version, share in sorted(found, key=lambda item: kicad_models._version_key(item[0]), reverse=True):
        major = kicad_models._series_of(version)
        try:
            if major not in shares and share.is_dir():
                shares[major] = share
        except OSError:
            continue
    return shares


def _variables(table: Path, project_dir: Optional[Path], environ: Mapping,
               settings_folder: Optional[Path], installations: Callable[[], Optional[Mapping]],
               documents: Callable[[], list]):
    """The variable lookup of one table, KiCad's precedence.

    ``KIPRJMOD`` is the project folder; then the process environment; then
    the paths stored in «Configure Paths» (``kicad_common.json`` of the
    settings folder); then KiCad's BUILT-IN defaults of the variables it
    defines itself:

    - ``KICAD<N>_FOOTPRINT_DIR`` / ``_SYMBOL_DIR`` / ``_3DMODEL_DIR`` /
      ``_TEMPLATE_DIR``: the installation's ``share/kicad/<sub-folder>``.
      The installation is the one holding the table when the table is the
      one shipped in ``share/kicad/template``; else the installation of
      KiCad major N (`installations()`: {major: share/kicad folder}, see
      `installed_kicad_shares`); with no installation of that major the
      variable stays unknown -- a KiCad 10 table never expands into a
      KiCad 9 installation (review K7-6; before, every N resolved through
      the newest footprint folder found);
    - ``KICAD<N>_3RD_PARTY``: ``<Documents>/KiCad/<N>.x/3rdparty``
      (`_third_party_default`);
    - ``KICAD_USER_TEMPLATE_DIR``: ``<Documents>/KiCad/<version>/template``,
      the version being the settings folder's name (``10.0``); unknown
      without a settings folder.

    Any other variable not set anywhere stays unknown (None).
    """
    stored = {}
    if settings_folder is not None:
        from ..cad3d import kicad_models
        stored = kicad_models._settings_path_variables(settings_folder)

    def shipped_table() -> bool:
        """True when the table is the one shipped in an installation's ``share/kicad/template``."""
        return table.parent.name == "template" and (table.parent.parent / "footprints").is_dir()

    def lookup(name: str) -> Optional[str]:
        """The value of one variable, None when unknown."""
        if name == "KIPRJMOD":
            return None if project_dir is None else Path(project_dir).as_posix()
        for source in (environ, stored):
            value = next((v for k, v in source.items() if k.upper() == name.upper()
                          and isinstance(v, str) and v.strip()), None)
            if value is not None:
                return value.strip()
        for pattern, sub_folder in _INSTALL_DIR_VARIABLES:
            match = pattern.fullmatch(name)
            if match:
                if shipped_table():
                    return (table.parent.parent / sub_folder).as_posix()
                share = (installations() or {}).get(int(match.group(1)))
                return None if share is None else (Path(share) / sub_folder).as_posix()
        third_party = _THIRD_PARTY_VARIABLE.fullmatch(name)
        if third_party:
            return _third_party_default(int(third_party.group(1)), documents())
        if name.upper() == _USER_TEMPLATE_VARIABLE and settings_folder is not None:
            folders = documents()
            if folders:
                return (Path(folders[0]) / "KiCad" / Path(settings_folder).name / "template").as_posix()
        return None
    return lookup


def _library_folder(table: Path, nickname: str, variables, depth: int, seen: set,
                    skipped: list) -> tuple:
    """(found, folder, unresolved) of `nickname` in one table and the tables it includes.

    ``found`` is True when a row names the nickname (its folder may still be
    None: a disabled row, a library of another type, an unresolved
    variable); False when no row of this table tree names it.
    ``unresolved`` names the variables of that row's URI that stayed
    unknown (empty otherwise). A nested table (type «Table», KiCad 10)
    whose URI cannot be expanded is skipped and its unknown variables are
    appended to `skipped`: the nickname may live there. Rows are read in
    file order, a nested table where its row stands.
    """
    from .kicad_library import FP_TABLE_ROOT, KiCadLibraryError, _library_entries, _read_utf8
    try:
        key = os.path.normcase(str(table.resolve()))
    except (OSError, RuntimeError):
        key = os.path.normcase(str(table))
    if depth > _MAX_TABLE_DEPTH or key in seen:
        return False, None, ()
    seen.add(key)
    try:
        if not table.is_file():
            return False, None, ()
        text = _read_utf8(table)
    except (OSError, KiCadLibraryError):
        return False, None, ()
    if not text.lstrip().startswith(f"({FP_TABLE_ROOT}"):
        return False, None, ()
    lookup = variables(table)
    try:
        entries = [entry for _start, _end, entry in _library_entries(text)]
    except (KiCadLibraryError, ValueError):
        return False, None, ()
    for entry in entries:
        kind = (entry.library_type or "").strip().casefold()
        if kind == "table":
            if entry.disabled or not entry.uri:
                continue
            nested, missing = _expand(entry.uri, lookup)
            if nested is None:
                skipped.extend(missing)
                continue
            found = _library_folder(Path(nested), nickname, variables, depth + 1, seen, skipped)
            if found[0]:
                return found
        elif entry.name == nickname:
            if entry.disabled or kind not in ("kicad", "") or not entry.uri:
                return True, None, ()
            expanded, missing = _expand(entry.uri, lookup)
            return True, (None if expanded is None else Path(expanded)), missing
    return False, None, ()


@dataclass(frozen=True)
class ReferenceResolution:
    """@brief Outcome of resolving a declared ``Library:Name`` (`resolve_reference_footprint`).

    @param path The ``.kicad_mod`` file, or None when it was not resolved.
    @param unresolved Names of the path variables that stayed unknown on
        the way (the URI of the row naming the library, or of a nested
        table that could hold it), in order; empty when every variable was
        known. A non-empty tuple with ``path`` None means «variable not
        resolved», not «footprint not found».
    @param unversioned_installation True when one of `unresolved` is a
        ``KICAD<N>_*_DIR`` of KiCad's own installation folders AND a KiCad
        installation whose version cannot be read was found: that
        installation may well define it, but which N it reads is unknown
        (`installed_kicad_shares`), so the row says why the variable stayed
        unresolved (review E-R11).
    """

    path: Optional[Path]
    unresolved: tuple = ()
    unversioned_installation: bool = False


def reference_footprint_path(lib_nickname: str, footprint_name: str, **options) -> Optional[Path]:
    """@brief The ``.kicad_mod`` file of a declared library footprint, resolved as KiCad resolves it.

    @param lib_nickname Library nickname (``Package_SO``).
    @param footprint_name Footprint name.
    @param options The keyword options of `resolve_reference_footprint`.
    @return `resolve_reference_footprint(...).path`: the file, or None.
    """
    return resolve_reference_footprint(lib_nickname, footprint_name, **options).path


def resolve_reference_footprint(lib_nickname: str, footprint_name: str, *,
                                project_dir: Optional[Union[str, os.PathLike]] = None,
                                global_table: Optional[Union[str, os.PathLike]] = None,
                                footprint_root: Optional[Union[str, os.PathLike]] = None,
                                environ: Optional[Mapping] = None,
                                documents_dir: Optional[Union[str, os.PathLike]] = None,
                                installations: Optional[Mapping] = None,
                                unversioned: Optional[Iterable] = None
                                ) -> ReferenceResolution:
    """@brief Resolve a declared library footprint as KiCad does, saying which variable stayed unknown.

    @param lib_nickname Library nickname (``Package_SO``).
    @param footprint_name Footprint name (``SOIC-8_3.9x4.9mm_P1.27mm``).
    @param project_dir The user's KiCad project folder: its ``fp-lib-table``
        is read first and stands for ``${KIPRJMOD}``; None for none.
    @param global_table KiCad's per-user global ``fp-lib-table``; None finds
        it with `kicad_library.resolve_global_fp_lib_table` for the
        kicad-cli found (`system_dependencies.find_kicad_cli`; it runs
        ``kicad-cli version``, read-only). A path that does not exist means
        no global table.
    @param footprint_root KiCad's footprint folder of the official layout,
        tried when no table names the library; None for the one the
        project's finder locates (`library_footprints.footprints_root`).
    @param environ Environment used instead of ``os.environ`` (tests).
    @param documents_dir The user's Documents folder, for KiCad's built-in
        defaults of ``KICAD<N>_3RD_PARTY`` and ``KICAD_USER_TEMPLATE_DIR``;
        None for the one Windows declares, then ``~/Documents`` (tests pass
        their own).
    @param installations {KiCad major: its ``share/kicad`` folder}, the
        installations whose folders KiCad's own ``KICAD<N>_FOOTPRINT_DIR``,
        ``_SYMBOL_DIR``, ``_3DMODEL_DIR`` and ``_TEMPLATE_DIR`` default to in
        a table not shipped with KiCad; None for `installed_kicad_shares`
        (looked up once, only when such a variable needs it; tests pass
        their own).
    @param unversioned The ``share/kicad`` folders of installations whose
        version cannot be read; None for `unversioned_kicad_shares` when
        `installations` is None too, else none (tests pass their own).
        Looked up only when a ``KICAD<N>_*_DIR`` stayed unresolved, to set
        `ReferenceResolution.unversioned_installation`.
    @return `ReferenceResolution`: the file, or None when the nickname
        resolves to no readable KiCad library or the library has no such
        footprint; with the variables that stayed unknown on the way.
    @note Resolution, read-only: the project table, then the global table,
        each with the tables it includes (rows of type «Table», KiCad 10:
        the global table includes the one shipped in
        ``share/kicad/template``); variables as KiCad expands them,
        KiCad's built-in defaults included (`_variables`). A row that names
        the nickname decides, even when its library lacks the footprint.
        Only when NO table names it, the official layout is tried:
        ``<footprint folder>/<nickname>.pretty``, the folder KiCad's own
        table gives every official library -- a resolution of the DECLARED
        name, never a search by similarity.
    @note Case, as KiCad: library nicknames and footprint names are
        case-sensitive (the table row's name, the footprint's file stem), so
        the file name -- and, in the official layout, the ``.pretty`` folder
        name -- must match the declared spelling exactly in the folder's
        listing (`_exact_entry`); a case-insensitive file system (Windows)
        no longer resolves «package_so:soic-8...» that KiCad would not load
        (review K7-3). The folder a table row's URI names is opened by the
        operating system, as KiCad does.
    @note CONTRACT CHANGED 2026-11-21 (review K7-6): `installations` added;
        ``KICAD<N>_*_DIR`` of a table not shipped with KiCad resolves into
        the installation of major N only (unknown without one), no longer
        into the footprint folder found whatever N.
    """
    parts = split_reference(format_reference(str(lib_nickname or ""), str(footprint_name or "")))
    if not parts:
        return ReferenceResolution(None)
    # Resolve the very parts that were validated: the stripped nickname and
    # name, so «␠Package_SO» is the library «Package_SO» in the table lookup
    # and in every file path, never a different, unstripped spelling.
    lib_nickname, footprint_name = parts
    values = os.environ if environ is None else environ
    documents_cache: list = []

    def root() -> Optional[Path]:
        """The footprint folder: the one given, else the project's finder."""
        if footprint_root is not None:
            return Path(footprint_root)
        from . import library_footprints
        return library_footprints.footprints_root()

    def documents() -> list:
        """The Documents folders, looked up once and only when a default needs them."""
        if not documents_cache:
            documents_cache.append(_documents_candidates(documents_dir))
        return documents_cache[0]

    shares_cache: list = []

    def shares() -> Mapping:
        """The KiCad installations by major: the ones given, else looked up once when a variable needs them."""
        if installations is not None:
            return {int(major): Path(share) for major, share in installations.items()}
        if not shares_cache:
            shares_cache.append(installed_kicad_shares())
        return shares_cache[0]

    tables = []
    project = None if project_dir is None else Path(project_dir)
    if project is not None:
        tables.append((project / "fp-lib-table", None))
    if global_table is None:
        try:
            from .kicad_library import resolve_global_fp_lib_table
            from .system_dependencies import find_kicad_cli
            cli = find_kicad_cli()
            global_path = resolve_global_fp_lib_table(cli).path if cli else None
        except Exception:  # noqa: BLE001 - no global table found is a resolution without it
            global_path = None
    else:
        global_path = Path(global_table)
    if global_path is not None:
        tables.append((global_path, global_path.parent))
    def unresolved_result(names) -> ReferenceResolution:
        """A failed resolution naming `names`, flagged when an unversioned installation explains one."""
        names = tuple(names)
        install_variable = any(pattern.fullmatch(name) for name in names
                               for pattern, _sub in _INSTALL_DIR_VARIABLES)
        flagged = False
        if install_variable:
            if unversioned is not None:
                flagged = bool(list(unversioned))
            elif installations is None:
                flagged = bool(unversioned_kicad_shares())
        return ReferenceResolution(None, names, flagged)

    skipped: list = []
    for table, settings in tables:
        def variables(current, settings=settings):
            """The variable lookup of one table of this tree (the settings folder of its root)."""
            return _variables(current, project, values, settings, shares, documents)
        found, folder, missing = _library_folder(table, lib_nickname, variables, 0, set(), skipped)
        if found:
            candidate = None if folder is None else _exact_entry(folder, footprint_name, ".kicad_mod")
            if candidate is not None:
                return ReferenceResolution(candidate)
            return unresolved_result(missing)
    # No table names the library: a nested table that could not be opened
    # because of an unknown variable is the likelier cause of a miss.
    unresolved = tuple(dict.fromkeys(skipped))
    base = root()
    if base is None:
        return unresolved_result(unresolved)
    library = _exact_entry(Path(base), lib_nickname, ".pretty", directory=True)
    candidate = None if library is None else _exact_entry(library, footprint_name, ".kicad_mod")
    return ReferenceResolution(candidate) if candidate is not None else unresolved_result(unresolved)


def _exact_entry(folder: Path, stem: str, suffix: str, directory: bool = False) -> Optional[Path]:
    """The entry of `folder` named `stem` + `suffix` with the stem spelled EXACTLY, or None.

    Read from the folder's listing, so a case-insensitive file system
    (Windows, macOS) does not turn «soic-8» into «SOIC-8»: KiCad keys a
    library by its case-sensitive nickname and a footprint by its file
    stem. The suffix is compared without case (KiCad lists ``*.kicad_mod``
    with a wildcard the operating system matches). `directory` asks for a
    folder (a ``.pretty`` library), else a file. None when the folder
    cannot be listed.
    """
    wanted = suffix.casefold()
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = entry.name
                if (len(name) == len(stem) + len(suffix) and name[:len(stem)] == stem
                        and name[len(stem):].casefold() == wanted):
                    if entry.is_dir() if directory else entry.is_file():
                        return Path(folder) / name
    except OSError:
        return None
    return None
