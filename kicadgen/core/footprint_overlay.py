"""@brief Flat drawing of a footprint in the STEP model's frame: pads, holes, courtyard, pin-1 mark.

Shared by item 18 (footprint drawn under the STEP model in the 3D view) and
item 26 (alignment of a manufacturer's STEP model, `cad3d.vendor_align`).
Pure data: no Qt, no VTK, no FreeCAD. A viewer draws every polygon flat at
z = 0 (the board's top surface), slightly lifted to avoid z-fighting.

Frames (one definition, used by both items):

- FOOTPRINT frame: the coordinates written in a ``.kicad_mod``: mm, X right,
  Y DOWN, origin the footprint origin (the anchor the user chose).
- MODEL frame: the coordinates of the STEP file the footprint references:
  mm, X right, Y UP, Z up, z = 0 the board's top surface, origin the
  generator's footprint origin (the body centre). A generated model is
  built in this frame (`cad3d.freecad_build_body._flip_y`) and a
  manufacturer's model is moved into it by `cad3d.vendor_align`.
- KiCad places the model at MODEL point + ``(offset (xyz ox oy oz))``, read
  in its 3D axes (X right, Y up): a FOOTPRINT point (x, y) is therefore the
  MODEL point (x - ox, -y - oy) (`footprint_point_to_model`). With an
  unmoved anchor the offset is (0, 0, 0) and the conversion is the plain Y
  flip; after an anchor move it is `services.kicad_library.
  model_offset_for_anchor`, so a moved anchor changes nothing in the
  MODEL frame.

Angles: a KiCad pad angle is counter-clockwise as seen on screen with Y
down. Seen from above, the MODEL frame shows the same picture, so the same
number is a counter-clockwise angle in the usual Y-up sense: pad and hole
angles keep their value in the MODEL frame.

Curves are drawn as polygons whose chords stay within `CHORD_TOLERANCE_MM` of
the true outline (the polygon is inscribed: it never draws copper that is not
there).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Iterable, Mapping, Optional, Sequence

from ..services.messages import tx
from .footprint import KICAD_COORD_LIMIT_MM

#: Version of the overlay data contract; bump when a field changes meaning.
OVERLAY_VERSION = 1

#: Largest distance, mm, between an arc and the chord that replaces it
#: (sagitta). 5 um is below KiCad's display resolution of copper at any
#: useful zoom and keeps a 0.2 mm via at 12 sides.
CHORD_TOLERANCE_MM = 0.005

#: Fewest sides of a full circle, whatever its radius: a tiny circle stays round.
_MIN_CIRCLE_SIDES = 8

#: KiCad's default `roundrect_rratio` when a roundrect pad does not write one.
_KICAD_DEFAULT_RRATIO = 0.25

#: Courtyard layers read from a footprint.
COURTYARD_LAYERS = ("F.CrtYd", "B.CrtYd")

#: Notes an overlay may carry, as codes a viewer translates (no visible text here).
NOTE_CUSTOM_PRIMITIVE_SKIPPED = "custom_primitive_skipped"
NOTE_COURTYARD_ARC_WITHOUT_MID = "courtyard_arc_without_mid"
NOTE_BACK_SIDE_PAD = "back_side_pad"

Point = tuple


class OverlayError(ValueError):
    """@brief A footprint text that cannot be read into an overlay."""


@dataclass(frozen=True)
class OverlayHole:
    """@brief A drilled hole in the MODEL frame.

    @note `size` is (side along the pad's own X axis, side along its Y
        axis), mm; equal sides are a round hole of that diameter, different
        sides a slot (KiCad's ``(drill oval w h)``). `rotation_deg` is the
        pad angle (the slot turns with its pad). `outline` is the inscribed
        polygon, counter-clockwise in the MODEL frame.
    """

    centre: Point
    size: tuple
    rotation_deg: float
    outline: tuple

    @property
    def is_slot(self) -> bool:
        """@brief Whether the hole is an oval slot.

        @return True when the two sides differ.
        """
        return self.size[0] != self.size[1]


@dataclass(frozen=True)
class OverlayPad:
    """@brief One footprint pad in the MODEL frame, mm.

    @note `centre` is KiCad's `at`, the HOLE position of a drilled pad;
        `copper_centre` adds the pad-local drill offset (equal to `centre`
        without one). `outlines` are the copper polygons, counter-clockwise
        in the MODEL frame: one for every shape, more for a custom pad's
        primitives. A non-plated hole keeps its pad outline (KiCad's mask
        opening) and its `hole`. `side` is "front", "back" or "both" from
        the copper layers ("none" for a pad without copper). `status` is an
        opaque per-pad word a caller attaches (`FootprintOverlay.with_status`),
        None when nothing was attached.
    """

    number: str
    pad_type: str
    shape: str
    centre: Point
    copper_centre: Point
    size: tuple
    rotation_deg: float
    outlines: tuple
    hole: Optional[OverlayHole]
    layers: tuple
    side: str
    status: Optional[str] = None


@dataclass(frozen=True)
class OverlayPolyline:
    """@brief A courtyard stroke in the MODEL frame: its points, its layer, whether it closes."""

    layer: str
    points: tuple
    closed: bool


@dataclass(frozen=True)
class OverlayMarker:
    """@brief The pin-1 mark: the pad number and the copper centre to point at, MODEL frame, mm."""

    number: str
    centre: Point


@dataclass(frozen=True)
class FootprintOverlay:
    """@brief Everything a 3D viewer draws flat under the model, in the MODEL frame.

    @note Units mm, X right, Y up, z = 0 the board's top surface. Polygons are
        counter-clockwise and not closed (the last point is not repeated);
        a closed courtyard polyline does repeat its first point so a viewer
        can draw it as a plain line strip.
    @note `pin_one` follows the footprint's own rule (`core.silk.pin_one`):
        pad "1", or "A1" on a lettered grid; None when no pad is pin 1.
    @note `notes` are codes (NOTE_*), never visible text.
    """

    pads: tuple
    courtyard: tuple
    pin_one: Optional[OverlayMarker]
    chord_tolerance_mm: float = CHORD_TOLERANCE_MM
    notes: tuple = ()
    version: int = OVERLAY_VERSION
    frame: str = "model"

    def with_status(self, statuses: Mapping) -> "FootprintOverlay":
        """@brief A copy whose pads carry the status attached to their number.

        @param statuses {pad number: status word}; every pad of that number
            gets it, pads of other numbers get None.
        @return The new overlay; this one is unchanged.
        """
        table = {str(key): (None if value is None else str(value)) for key, value in dict(statuses).items()}
        return replace(self, pads=tuple(replace(pad, status=table.get(pad.number)) for pad in self.pads))

    def translated(self, dx: float, dy: float) -> "FootprintOverlay":
        """@brief The same overlay moved by (dx, dy) mm, e.g. into KiCad's board frame.

        @param dx Shift along X, mm.
        @param dy Shift along Y (Y up), mm.
        @return The moved copy. A viewer that shows the model where KiCad
            places it (MODEL point + model offset) passes the offset's x and
            y here; one that shows the STEP file as it is uses the overlay
            unchanged.
        """
        def move(point):
            return (point[0] + dx, point[1] + dy)

        def move_all(points):
            return tuple(move(p) for p in points)

        pads = []
        for pad in self.pads:
            hole = None if pad.hole is None else replace(pad.hole, centre=move(pad.hole.centre),
                                                        outline=move_all(pad.hole.outline))
            pads.append(replace(pad, centre=move(pad.centre), copper_centre=move(pad.copper_centre),
                                outlines=tuple(move_all(o) for o in pad.outlines), hole=hole))
        courtyard = tuple(replace(line, points=move_all(line.points)) for line in self.courtyard)
        marker = None if self.pin_one is None else replace(self.pin_one, centre=move(self.pin_one.centre))
        return replace(self, pads=tuple(pads), courtyard=courtyard, pin_one=marker)


# ── Frames ─────────────────────────────────────────────────────────────────

def _offset_xy(model_offset) -> tuple:
    """The x, y of a KiCad model offset as finite floats; raises OverlayError otherwise."""
    try:
        values = [float(v) for v in model_offset]
    except (TypeError, ValueError) as exc:
        raise OverlayError(tx("Spostamento del modello STEP non valido: {value}.", value=model_offset)) from exc
    if len(values) not in (2, 3) or not all(math.isfinite(v) for v in values):
        raise OverlayError(tx("Spostamento del modello STEP non valido: {value}.", value=model_offset))
    return values[0], values[1]


def footprint_point_to_model(x: float, y: float, model_offset=(0.0, 0.0, 0.0)) -> tuple:
    """@brief Convert a FOOTPRINT point (mm, Y down) into the MODEL frame (mm, Y up).

    @param x X written in the .kicad_mod, mm.
    @param y Y written in the .kicad_mod, mm, Y down.
    @param model_offset The footprint's ``(model (offset (xyz ox oy oz)))``,
        mm, KiCad 3D axes; `services.kicad_library.model_offset_for_anchor`
        of the anchor the file was written with. (0, 0, 0) for an unmoved
        anchor and for a footprint built in memory by a generator.
    @return (x - ox, -y - oy): the point of the STEP file KiCad puts at the
        footprint point. The ONE conversion between the two frames, used by
        the overlay and by the alignment targets alike.
    @throws OverlayError When the offset is not two or three finite numbers.
    """
    ox, oy = _offset_xy(model_offset)
    return (float(x) - ox + 0.0, -float(y) - oy + 0.0)


def model_point_to_footprint(x: float, y: float, model_offset=(0.0, 0.0, 0.0)) -> tuple:
    """@brief The inverse of `footprint_point_to_model`.

    @param x MODEL X, mm.
    @param y MODEL Y, mm, Y up.
    @param model_offset The footprint's model offset, mm, KiCad 3D axes.
    @return (x + ox, -(y + oy)), the .kicad_mod coordinates, mm, Y down.
    @throws OverlayError When the offset is not two or three finite numbers.
    """
    ox, oy = _offset_xy(model_offset)
    return (float(x) + ox + 0.0, -(float(y) + oy) + 0.0)


# ── Polygon helpers (footprint frame, Y down) ──────────────────────────────

def circle_sides(radius: float, tolerance: float = CHORD_TOLERANCE_MM) -> int:
    """@brief Sides of the inscribed polygon of a full circle whose chords stay within `tolerance`.

    @param radius Circle radius, mm.
    @param tolerance Largest sagitta allowed, mm (> 0).
    @return At least `_MIN_CIRCLE_SIDES`; the smallest n with
        radius * (1 - cos(pi / n)) <= tolerance, rounded up to a multiple of
        4 so the quarter arcs of rounded corners split evenly.
    @throws OverlayError When the radius or the tolerance is not finite, or
        the radius is so much larger than the tolerance that no polygon of a
        float-representable side count draws it (beyond KiCad's coordinate
        range in practice): never ZeroDivisionError or ValueError.
    """
    if not (math.isfinite(radius) and math.isfinite(tolerance)):
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    if radius <= tolerance or tolerance <= 0:
        return _MIN_CIRCLE_SIDES
    half_angle = math.acos(1.0 - tolerance / radius)
    if half_angle <= 0.0:
        # tolerance / radius below the float resolution of 1.0: no finite
        # polygon keeps that sagitta.
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    sides = math.ceil(math.pi / half_angle)
    sides = max(_MIN_CIRCLE_SIDES, sides)
    return sides + (-sides) % 4


def _arc(cx, cy, radius, start, sweep, tolerance) -> list:
    """Points of an arc from angle `start` sweeping `sweep` radians (both ends included)."""
    steps = max(1, math.ceil(circle_sides(radius, tolerance) * abs(sweep) / (2 * math.pi)))
    return [(cx + radius * math.cos(start + sweep * i / steps), cy + radius * math.sin(start + sweep * i / steps))
            for i in range(steps + 1)]


def _circle(cx, cy, radius, tolerance) -> list:
    """Inscribed polygon of a circle, not closed."""
    return _arc(cx, cy, radius, 0.0, 2 * math.pi, tolerance)[:-1]


def _stadium(width, height, tolerance) -> list:
    """Local outline of an oval (stadium) of the given sides, centred at the origin."""
    if math.isclose(width, height, rel_tol=0.0, abs_tol=1e-12):
        return _circle(0.0, 0.0, width / 2, tolerance)
    if width > height:
        r, d = height / 2, (width - height) / 2
        return _arc(d, 0.0, r, -math.pi / 2, math.pi, tolerance) + _arc(-d, 0.0, r, math.pi / 2, math.pi, tolerance)
    r, d = width / 2, (height - width) / 2
    return _arc(0.0, d, r, 0.0, math.pi, tolerance) + _arc(0.0, -d, r, math.pi, math.pi, tolerance)


#: Corners of a rectangle in KiCad's pad-local frame (Y down), in walking
#: order, with the KiCad chamfer keyword of each and the directions of the
#: two edges that meet there.
_CORNERS = (("top_left", -1, -1), ("top_right", 1, -1), ("bottom_right", 1, 1), ("bottom_left", -1, 1))


def _rounded_rect(width, height, radius, chamfer, chamfered, tolerance) -> list:
    """Local outline of a rectangle with rounded and/or chamfered corners (KiCad's roundrect/chamfer).

    A chamfered corner takes precedence over the rounding, as in KiCad's pad
    editor; `chamfer` is the cut length along each edge, mm.
    """
    hw, hh = width / 2, height / 2
    points = []
    for name, sx, sy in _CORNERS:
        cx, cy = sx * hw, sy * hh
        if name in chamfered and chamfer > 0:
            # Walking order: the previous edge arrives along the corner's
            # vertical (left corners) or horizontal edge; keep the cut ends
            # in walking order.
            first = (cx, cy - sy * chamfer) if sx == sy else (cx - sx * chamfer, cy)
            second = (cx - sx * chamfer, cy) if sx == sy else (cx, cy - sy * chamfer)
            points += [first, second]
        elif radius > 0:
            # Arc centre inside the corner; angles in the Y-down local frame.
            ax, ay = cx - sx * radius, cy - sy * radius
            start = {"top_left": math.pi, "top_right": 1.5 * math.pi,
                     "bottom_right": 0.0, "bottom_left": 0.5 * math.pi}[name]
            points += _arc(ax, ay, radius, start, math.pi / 2, tolerance)
        else:
            points.append((cx, cy))
    return points


def _trapezoid(width, height, delta) -> list:
    """Local outline of KiCad's trapezoid pad: `rect_delta` (dx, dy) shortens one side and lengthens the opposite.

    The corner formula is KiCad's PAD::BuildPadPolygon (pcbnew, Y down):
    with h = size / 2 and d = rect_delta / 2, the corners are
    (-hx - dy, hy + dx), (-hx + dy, -hy - dx), (hx - dy, -hy + dx),
    (hx + dy, hy - dx). Taken from KiCad's source, not measured here.
    """
    hx, hy = width / 2, height / 2
    dx, dy = delta[0] / 2, delta[1] / 2
    return [(-hx - dy, hy + dx), (-hx + dy, -hy - dx), (hx - dy, -hy + dx), (hx + dy, hy - dx)]


def _place(points, at, angle_deg, model_offset) -> tuple:
    """Turn local pad points by the KiCad angle, move them to `at` and convert to the MODEL frame, CCW."""
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    placed = []
    for lx, ly in points:
        # KiCad's rotation on screen, Y down (`package_geometry._rotate_kicad`).
        fx, fy = at[0] + lx * c + ly * s, at[1] - lx * s + ly * c
        placed.append(footprint_point_to_model(fx, fy, model_offset))
    return _counter_clockwise(placed)


def _counter_clockwise(points) -> tuple:
    """The polygon as a tuple, reversed when its signed area (Y up) is negative."""
    area = 0.0
    for i, (x0, y0) in enumerate(points):
        x1, y1 = points[(i + 1) % len(points)]
        area += x0 * y1 - x1 * y0
    return tuple(points if area >= 0 else list(reversed(points)))


def pad_outline_local(shape: str, size, tolerance: float = CHORD_TOLERANCE_MM, *, rratio=None,
                      chamfer_ratio: float = 0.0, chamfered: Iterable = (), rect_delta=None) -> list:
    """@brief Copper outline of a pad shape in its own frame (KiCad pad-local, Y down, centred), mm.

    @param shape "rect", "roundrect", "oval", "circle" or "trapezoid".
    @param size (side along local X, side along local Y), mm.
    @param tolerance Largest sagitta of the arcs, mm.
    @param rratio Corner radius / smaller side of a roundrect; None is
        KiCad's default 0.25.
    @param chamfer_ratio Chamfer length / smaller side (KiCad's `chamfer_ratio`).
    @param chamfered Chamfered corners, KiCad keywords (top_left, top_right,
        bottom_left, bottom_right).
    @param rect_delta KiCad's (dx, dy) of a trapezoid.
    @return The polygon, not closed. A "circle" uses the first side as its
        diameter, as KiCad does.
    @throws OverlayError For an unknown shape, a trapezoid without its delta,
        or sides that are not positive finite numbers.
    """
    try:
        width, height = (float(v) for v in size)
    except (TypeError, ValueError) as exc:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile.")) from exc
    if not (math.isfinite(width) and math.isfinite(height)) or width <= 0 or height <= 0:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    smaller = min(width, height)
    chamfered = set(chamfered or ())
    if shape == "circle":
        return _circle(0.0, 0.0, width / 2, tolerance)
    if shape == "oval":
        return _stadium(width, height, tolerance)
    if shape == "rect":
        return _rounded_rect(width, height, 0.0, chamfer_ratio * smaller, chamfered, tolerance)
    if shape == "roundrect":
        ratio = _KICAD_DEFAULT_RRATIO if rratio is None else min(max(float(rratio), 0.0), 0.5)
        return _rounded_rect(width, height, ratio * smaller, chamfer_ratio * smaller, chamfered, tolerance)
    if shape == "trapezoid" and rect_delta is not None:
        return _trapezoid(width, height, (float(rect_delta[0]), float(rect_delta[1])))
    raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))


def _side(layers) -> str:
    """The copper side of a pad from its layers: "front", "back", "both" or "none"."""
    names = [str(layer) for layer in layers]
    front = any(name in ("F.Cu", "*.Cu") or name.startswith("F&B") for name in names)
    back = any(name in ("B.Cu", "*.Cu") or name.startswith("F&B") for name in names)
    return "both" if front and back else "front" if front else "back" if back else "none"


def _pad_value_error(number, field: str) -> OverlayError:
    """The error naming the pad and the field whose value cannot describe it."""
    return OverlayError(tx("Il pad «{number}» del footprint ha un valore non valido in {field}.",
                           number=str(number), field=field))


def _pad_numbers(number, field: str, values, *, length: bool = True) -> tuple:
    """`values` as finite floats, each within KiCad's coordinate range when `length`; else the pad's OverlayError.

    The one finiteness rule of every number that shapes a pad (position,
    angle, sizes, drill, offsets, ratios, primitive points): a NaN or an
    infinity would draw a NaN outline or divide by zero further down, and a
    length beyond `KICAD_COORD_LIMIT_MM` (KiCad's signed 32-bit nanometres)
    is no pad KiCad could hold.
    """
    try:
        values = tuple(values)
        floats = tuple(float(v) for v in values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise _pad_value_error(number, field) from exc
    if any(isinstance(v, bool) for v in values) or not all(math.isfinite(v) for v in floats) \
            or (length and any(abs(v) > KICAD_COORD_LIMIT_MM for v in floats)):
        raise _pad_value_error(number, field)
    return floats


def _pair(number, field: str, value, *, exact: bool = True) -> tuple:
    """The two leading items of a pad's (x, y)-like value (exactly two when `exact`); else the pad's OverlayError."""
    try:
        items = tuple(value)
    except TypeError as exc:
        raise _pad_value_error(number, field) from exc
    if len(items) < 2 or (exact and len(items) != 2):
        raise _pad_value_error(number, field)
    return items[:2]


def make_pad(number: str, pad_type: str, shape: str, at, size, rotation_deg: float = 0.0, *,
             layers: Sequence = ("F.Cu",), drill=None, drill_offset=(0.0, 0.0), rratio=None,
             chamfer_ratio: float = 0.0, chamfered: Iterable = (), rect_delta=None,
             extra_local_outlines: Sequence = (), model_offset=(0.0, 0.0, 0.0),
             tolerance: float = CHORD_TOLERANCE_MM) -> OverlayPad:
    """@brief Build one `OverlayPad` from KiCad pad fields written in the FOOTPRINT frame.

    @param number Pad number, text ("" for a mechanical hole).
    @param pad_type smd, thru_hole, np_thru_hole or connect.
    @param shape KiCad pad shape (custom pads pass their anchor shape).
    @param at (x, y) of KiCad's `at`, mm, Y down: the hole position.
    @param size Pad sides along its own axes, mm.
    @param rotation_deg KiCad pad angle, degrees.
    @param layers The pad's layers.
    @param drill None, a round diameter, or (side x, side y) of a slot, mm.
    @param drill_offset Pad-local offset of the copper from the hole, mm.
    @param rratio Roundrect ratio (None: KiCad's default).
    @param chamfer_ratio Chamfer ratio.
    @param chamfered Chamfered corner keywords.
    @param rect_delta Trapezoid delta.
    @param extra_local_outlines Further local polygons (custom-pad primitives),
        pad-local mm, Y down, relative to the copper centre.
    @param model_offset The model offset (see `footprint_point_to_model`).
    @param tolerance Largest sagitta, mm.
    @return The pad in the MODEL frame.
    @throws OverlayError When the shape or a size cannot be drawn, or when a
        number of the position, angle, size, drill, drill offset, roundrect
        or chamfer ratio, trapezoid delta or primitive points is not finite
        (lengths also beyond KiCad's coordinate range): the message names
        the pad and the field.
    """
    at = _pad_numbers(number, "at", _pair(number, "at", at, exact=False))
    (rotation_deg,) = _pad_numbers(number, "at", (rotation_deg,), length=False)
    size = _pad_numbers(number, "size", _pair(number, "size", size))
    ox, oy = _pad_numbers(number, "drill offset", _pair(number, "drill offset", drill_offset))
    if drill is not None:
        drill = (_pad_numbers(number, "drill", _pair(number, "drill", drill)) if isinstance(drill, (tuple, list))
                 else _pad_numbers(number, "drill", (drill,))[0])
    if rratio is not None:
        (rratio,) = _pad_numbers(number, "roundrect_rratio", (rratio,), length=False)
    (chamfer_ratio,) = _pad_numbers(number, "chamfer_ratio", (chamfer_ratio,), length=False)
    if rect_delta is not None:
        rect_delta = _pad_numbers(number, "rect_delta", _pair(number, "rect_delta", rect_delta))
    extra_local_outlines = [[_pad_numbers(number, "primitives", _pair(number, "primitives", point))
                             for point in extra] for extra in extra_local_outlines]
    a = math.radians(rotation_deg)
    c, s = math.cos(a), math.sin(a)
    copper_at = (at[0] + ox * c + oy * s, at[1] - ox * s + oy * c)
    local = pad_outline_local(shape, size, tolerance, rratio=rratio, chamfer_ratio=chamfer_ratio,
                              chamfered=chamfered, rect_delta=rect_delta)
    outlines = [_place(local, copper_at, rotation_deg, model_offset)]
    outlines += [_place(list(extra), copper_at, rotation_deg, model_offset) for extra in extra_local_outlines]
    hole = None
    if drill is not None:
        sides = (float(drill), float(drill)) if not isinstance(drill, (tuple, list)) else (float(drill[0]),
                                                                                          float(drill[1]))
        hole_local = _stadium(sides[0], sides[1], tolerance)
        hole = OverlayHole(centre=footprint_point_to_model(at[0], at[1], model_offset), size=sides,
                           rotation_deg=float(rotation_deg) % 360.0,
                           outline=_place(hole_local, at, rotation_deg, model_offset))
    return OverlayPad(number=str(number), pad_type=str(pad_type), shape=str(shape),
                      centre=footprint_point_to_model(at[0], at[1], model_offset),
                      copper_centre=footprint_point_to_model(copper_at[0], copper_at[1], model_offset),
                      size=(float(size[0]), float(size[1])), rotation_deg=float(rotation_deg) % 360.0,
                      outlines=tuple(outlines), hole=hole, layers=tuple(str(v) for v in layers),
                      side=_side(layers))


# ── Reading a .kicad_mod ───────────────────────────────────────────────────

def _items(node, name) -> list:
    """Sub-forms of `node` named `name`."""
    return [item for item in node if isinstance(item, list) and item and item[0] == name]


def _one(node, name):
    """The first sub-form named `name`, or None."""
    found = _items(node, name)
    return found[0] if found else None


def _numbers(values, count=None) -> list:
    """The leading numeric atoms of `values` as finite floats; raises OverlayError when fewer than `count`."""
    result = []
    for value in values:
        if isinstance(value, float):
            result.append(value)
        elif isinstance(value, str):
            try:
                result.append(float(value))
            except ValueError:
                break
        else:
            break
    if count is not None:
        if len(result) < count or not all(math.isfinite(v) for v in result[:count]):
            raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
        result = result[:count]
    return result


def _xy(node, name) -> tuple:
    """(x, y) of the sub-form `name` of `node`."""
    found = _one(node, name)
    if found is None:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    x, y = _numbers(found[1:], 2)
    return (x, y)


def _number_text(value) -> str:
    """A pad number atom as text: an unquoted integral number read as a float is written without «.0»."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _pad_from_node(node, model_offset, tolerance, notes) -> OverlayPad:
    """One `(pad ...)` form as an OverlayPad."""
    if len(node) < 4:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    number, pad_type, shape = _number_text(node[1]), str(node[2]), str(node[3])
    at_node = _one(node, "at")
    if at_node is None:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    at_values = _numbers(at_node[1:])
    if len(at_values) < 2:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    at = (at_values[0], at_values[1])
    angle = at_values[2] if len(at_values) > 2 else 0.0
    # The numbers below are read as written, finite or not: `make_pad`
    # applies the one finiteness rule and names the pad in its error.
    size = _pad_field(node, "size", 2, number)
    layers_node = _one(node, "layers")
    layers = [str(v) for v in layers_node[1:]] if layers_node else []
    drill, offset = None, (0.0, 0.0)
    drill_node = _one(node, "drill")
    if drill_node is not None:
        if _one(drill_node, "offset") is not None:
            offset = _pad_field(drill_node, "offset", 2, number)
        atoms = [v for v in drill_node[1:] if not isinstance(v, list)]
        if atoms and atoms[0] == "oval":
            values = _numbers(atoms[1:])
            drill = (values[0], values[1] if len(values) > 1 else values[0]) if values else None
        else:
            values = _numbers(atoms)
            drill = values[0] if values else None
    rratio = _pad_field(node, "roundrect_rratio", 1, number)[0] if _one(node, "roundrect_rratio") else None
    chamfer_ratio = _pad_field(node, "chamfer_ratio", 1, number)[0] if _one(node, "chamfer_ratio") else 0.0
    corners_node = _one(node, "chamfer")
    chamfered = [str(v) for v in corners_node[1:]] if corners_node else []
    delta = _pad_field(node, "rect_delta", 2, number) if _one(node, "rect_delta") else None
    draw_shape, extras = shape, []
    if shape == "custom":
        options = _one(node, "options")
        anchor = _one(options, "anchor") if options else None
        draw_shape = "circle" if anchor is not None and len(anchor) > 1 and anchor[1] == "circle" else "rect"
        extras = _custom_primitives(_one(node, "primitives"), tolerance, notes, number)
    pad = make_pad(number, pad_type, draw_shape, at, size, angle, layers=layers, drill=drill,
                   drill_offset=offset, rratio=rratio, chamfer_ratio=chamfer_ratio, chamfered=chamfered,
                   rect_delta=delta, extra_local_outlines=extras, model_offset=model_offset,
                   tolerance=tolerance)
    return replace(pad, shape=shape)


def _pad_field(node, name, count, number) -> tuple:
    """The first `count` numbers of the sub-form `name` of a pad's `node`, as written (finite or not).

    Missing form or fewer numbers: the pad's OverlayError. Finiteness and
    range are judged once, by `make_pad`, which names the pad and the field.
    """
    found = node if name is None else _one(node, name)
    values = _numbers(found[1:]) if found is not None else []
    if len(values) < count:
        raise _pad_value_error(number, name or "primitives")
    return tuple(values[:count])


def _custom_primitives(primitives, tolerance, notes, number="") -> list:
    """Local polygons of a custom pad's filled primitives (gr_poly, gr_rect, gr_circle); others noted.

    The points are read as written: `make_pad` refuses a non-finite one
    naming the pad. A circle is checked here, before its polygon is drawn.
    """
    outlines = []
    for item in primitives or []:
        if not isinstance(item, list) or not item:
            continue
        kind = item[0]
        if kind == "gr_poly":
            pts = _one(item, "pts")
            points = [_pad_field(xy, None, 2, number) for xy in _items(pts or [], "xy")]
            if len(points) >= 3:
                outlines.append(points)
                continue
        elif kind == "gr_rect":
            (x0, y0), (x1, y1) = _pad_field(item, "start", 2, number), _pad_field(item, "end", 2, number)
            outlines.append([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
            continue
        elif kind == "gr_circle":
            centre, end = _pad_field(item, "center", 2, number), _pad_field(item, "end", 2, number)
            cx, cy = _pad_numbers(number, "primitives", centre)
            radius = math.hypot(end[0] - cx, end[1] - cy)
            _pad_numbers(number, "primitives", (*end, radius))
            outlines.append(_circle(cx, cy, radius, tolerance))
            continue
        if NOTE_CUSTOM_PRIMITIVE_SKIPPED not in notes:
            notes.append(NOTE_CUSTOM_PRIMITIVE_SKIPPED)
    return outlines


def _three_point_arc(start, mid, end, tolerance) -> list:
    """Points of the arc through start, mid and end (footprint frame); a straight line when collinear."""
    (x1, y1), (x2, y2), (x3, y3) = start, mid, end
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [start, end]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    radius = math.hypot(x1 - ux, y1 - uy)
    a1, a2, a3 = (math.atan2(p[1] - uy, p[0] - ux) for p in (start, mid, end))
    sweep = (a3 - a1) % (2 * math.pi)
    # Go the way that passes through mid.
    if (a2 - a1) % (2 * math.pi) > sweep:
        sweep -= 2 * math.pi
    return _arc(ux, uy, radius, a1, sweep, tolerance)


def _courtyard_from_node(node, model_offset, tolerance, notes) -> Optional[OverlayPolyline]:
    """One courtyard graphic as an OverlayPolyline, or None when it is on another layer."""
    layer_node = _one(node, "layer")
    layer = str(layer_node[1]) if layer_node and len(layer_node) > 1 else ""
    if layer not in COURTYARD_LAYERS:
        return None
    kind, closed = node[0], False
    if kind == "fp_line":
        points = [_xy(node, "start"), _xy(node, "end")]
    elif kind == "fp_rect":
        (x0, y0), (x1, y1) = _xy(node, "start"), _xy(node, "end")
        points, closed = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], True
    elif kind == "fp_circle":
        (cx, cy), (ex, ey) = _xy(node, "center"), _xy(node, "end")
        points, closed = _circle(cx, cy, math.hypot(ex - cx, ey - cy), tolerance), True
    elif kind == "fp_arc":
        if _one(node, "mid") is None:
            notes.append(NOTE_COURTYARD_ARC_WITHOUT_MID)
            return None
        points = _three_point_arc(_xy(node, "start"), _xy(node, "mid"), _xy(node, "end"), tolerance)
    elif kind == "fp_poly":
        points, closed = [], True
        for item in (_one(node, "pts") or [])[1:]:
            if isinstance(item, list) and item and item[0] == "xy":
                points.append(tuple(_numbers(item[1:], 2)))
            elif isinstance(item, list) and item and item[0] == "arc":
                arc = _three_point_arc(_xy(item, "start"), _xy(item, "mid"), _xy(item, "end"), tolerance)
                points += arc if not points or arc[0] != points[-1] else arc[1:]
    else:
        return None
    model = [footprint_point_to_model(x, y, model_offset) for x, y in points]
    if closed and model:
        model.append(model[0])
    return OverlayPolyline(layer=layer, points=tuple(model), closed=closed)


def _pin_one_marker(pads) -> Optional[OverlayMarker]:
    """The pin-1 marker by the footprint's own rule (`core.silk.pin_one`), at the first such pad's copper centre."""
    from .silk import pin_one
    numbered = [pad for pad in pads if pad.pad_type != "np_thru_hole" and pad.number.strip()]
    number = pin_one(pad.number for pad in numbered)
    if number is None:
        return None
    first = next(pad for pad in numbered if pad.number.strip() == number)
    return OverlayMarker(number=number, centre=first.copper_centre)


def overlay_from_footprint_text(text: str, model_offset=(0.0, 0.0, 0.0), *,
                                pad_status: Optional[Mapping] = None,
                                tolerance: float = CHORD_TOLERANCE_MM) -> FootprintOverlay:
    """@brief Read a .kicad_mod text into an overlay in the MODEL frame.

    @param text The footprint file's text (from disk, or rendered in memory).
    @param model_offset The model offset the file carries for its STEP model,
        mm, KiCad 3D axes (`services.kicad_library.model_offset_for_anchor`
        of the anchor the file was written with); (0, 0, 0) for an unmoved
        anchor.
    @param pad_status Optional {pad number: status word} attached to the pads.
    @param tolerance Largest sagitta of the curves, mm.
    @return The overlay: every pad (mechanical holes included), the
        courtyard strokes of F.CrtYd and B.CrtYd, the pin-1 marker.
    @throws OverlayError When the text is not a footprint s-expression or a
        pad cannot be read.
    @note The s-expression reader is the project's one
        (`generators.symbol_glyphs.parse_sexpr`, imported when called: core
        modules do not import generators at load time).
    """
    from ..generators.symbol_glyphs import parse_sexpr
    try:
        forms = parse_sexpr(text)
    except ValueError as exc:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile.")) from exc
    root = next((form for form in forms if isinstance(form, list) and form
                 and form[0] in ("footprint", "module")), None)
    if root is None:
        raise OverlayError(tx("Il testo non e' un footprint KiCad leggibile."))
    _offset_xy(model_offset)
    notes: list = []
    pads, courtyard = [], []
    for node in root:
        if not isinstance(node, list) or not node:
            continue
        if node[0] == "pad":
            pad = _pad_from_node(node, model_offset, tolerance, notes)
            if pad.side == "back" and NOTE_BACK_SIDE_PAD not in notes:
                notes.append(NOTE_BACK_SIDE_PAD)
            pads.append(pad)
        elif node[0] in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly"):
            line = _courtyard_from_node(node, model_offset, tolerance, notes)
            if line is not None:
                courtyard.append(line)
    overlay = FootprintOverlay(pads=tuple(pads), courtyard=tuple(courtyard), pin_one=_pin_one_marker(pads),
                               chord_tolerance_mm=float(tolerance), notes=tuple(dict.fromkeys(notes)))
    return overlay.with_status(pad_status) if pad_status else overlay


def overlay_from_package(geometry, *, pad_status: Optional[Mapping] = None,
                         tolerance: float = CHORD_TOLERANCE_MM) -> FootprintOverlay:
    """@brief The overlay of the footprint a `PackageGeometry` builds, in the MODEL frame.

    @param geometry `core.package_geometry.PackageGeometry`.
    @param pad_status Optional {pad number: status word}.
    @param tolerance Largest sagitta of the curves, mm.
    @return The overlay of `generators.package.build_package(geometry)`,
        read through `overlay_from_footprint_text`: one reader for the file
        and for the parameters, so they cannot drift apart.
    @throws ValueError When the geometry does not build a footprint
        (`build_package`), OverlayError when its text cannot be read.
    @note No model offset is taken: the generator writes the footprint in
        its own coordinates (anchor at the body centre), which are the
        MODEL frame flipped. A moved anchor shifts the file AND the model
        offset by the same amount, so the overlay of the file read with its
        offset equals this one (tests/test_footprint_overlay.py).
    """
    from ..generators.package import build_package
    return overlay_from_footprint_text(build_package(geometry).render(), (0.0, 0.0, 0.0),
                                       pad_status=pad_status, tolerance=tolerance)


def point_in_polygon(point, polygon: Sequence) -> bool:
    """@brief Whether a point lies inside a simple polygon (boundary counted as inside within float noise).

    @param point (x, y), mm.
    @param polygon Vertices, not closed, mm.
    @return True inside or on an edge.
    """
    x, y = point
    inside = False
    count = len(polygon)
    for i in range(count):
        x0, y0 = polygon[i]
        x1, y1 = polygon[(i + 1) % count]
        # On the edge (within float noise) counts as inside.
        dx, dy = x1 - x0, y1 - y0
        length2 = dx * dx + dy * dy
        if length2 > 0:
            t = max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / length2))
            if math.hypot(x - x0 - t * dx, y - y0 - t * dy) <= 1e-9:
                return True
        if (y0 > y) != (y1 > y):
            cross = x0 + (y - y0) * (x1 - x0) / (y1 - y0)
            if x < cross:
                inside = not inside
    return inside


__all__ = [
    "CHORD_TOLERANCE_MM", "COURTYARD_LAYERS", "FootprintOverlay", "OVERLAY_VERSION", "OverlayError",
    "OverlayHole", "OverlayMarker", "OverlayPad", "OverlayPolyline", "circle_sides",
    "footprint_point_to_model", "make_pad", "model_point_to_footprint", "overlay_from_footprint_text",
    "overlay_from_package", "pad_outline_local", "point_in_polygon",
]
