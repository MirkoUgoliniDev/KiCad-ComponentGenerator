"""@brief KiCad footprint (.kicad_mod) data model and writer.

Provides high-level classes (Pad, FpLine, FpRect, FpCircle, FpText, ...,
FpZone for keepout zones) that convert themselves into S-expressions through
core.sexpr, and the Footprint class that assembles them into the complete
file format accepted by KiCad (pcbnew) version 10.x. Every positioned item is
a `Movable`, so `Footprint.shift_origin` moves the footprint anchor; a text
on a back layer is written mirrored (`mirrored_justify`).

Minimal example:

    from kicadgen.core.footprint import Footprint, Pad

    fp = Footprint(name="MY_CONN", description="Test connector")
    fp.add_pad(Pad(number="1", pad_type="thru_hole", shape="circle",
                    at=(0, 0), size=(1.7, 1.7), drill=1.0,
                    layers=["*.Cu", "*.Mask"]))
    fp.save("MY_CONN.pretty/MY_CONN.kicad_mod")
"""

from __future__ import annotations

import copy
import math
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import ClassVar, Optional, Sequence, Tuple

from .draw_constraints import polygon_has_area
from .vertex_edit import STORED_POINT_RESOLUTION_MM, stored_key
from .drawing_transform import bounds_centre, mirror_points_x, rotate_points_90
from .footprint_layers import default_width, drawable_layers, is_back_layer, layer as draw_layer
from .kicad_text import (KICAD_PEN_CLAMP_RATIO, kicad_advance_units, kicad_centre_from_corner,
                         kicad_centre_to_corner, kicad_text_width)
from .sexpr import YES, SExpr, Symbol, bare, format_number, sx
from ..services.messages import tx

KICAD_VERSION = 20260206
GENERATOR_VERSION = "10.0"

#: Language of the text the generators write INTO KiCad files (footprint
#: `descr`, fixed notes). Deliberately fixed and independent of the interface
#: language: a library is shared and versioned, so its content must not change
#: with the GUI language of whoever regenerated it, and the pinned footprint
#: digests of the regression tests stay reproducible. These strings never go
#: through `tx()`; messages shown to the user do.
#: CONTRACT CHANGED 2026-11-15 (user decision): English, like the rest of a
#: KiCad library (KLC writes descriptions in English, and the analysis asks
#: the project's own description in English), for every generator family --
#: pin header, castellated module, package, symbol and the VRML comment.
#: Italian («it») before: an Italian note appended to an English description
#: reached the installed library. Nothing parses these notes back from a file
#: (checked 2026-11-15), so files generated before need no reader.
FOOTPRINT_TEXT_LANGUAGE = "en"

Point = Tuple[float, float]

PAD_TYPES = {"thru_hole", "smd", "np_thru_hole", "connect"}
# This writer has no custom-pad anchor/primitives representation. A
# trapezoid is accepted only together with its `rect_delta` (the two side
# lengths KiCad subtracts/adds to the rectangle); without it KiCad draws a
# plain rectangle, which is what a silent writer produced before (review
# 2026-10-27, G7), so `Pad` refuses the shape without the delta.
PAD_SHAPES = {"circle", "rect", "oval", "roundrect", "trapezoid"}

#: Footprint attribute flags KiCad writes after the mounting type in
#: `(attr ...)`, in KiCad's own order (pcb_io_kicad_sexpr): «Not in
#: schematic», «Exclude from position files», «Exclude from BOM», «Exempt
#: from courtyard requirement», «Do not populate». `Footprint.attributes`
#: holds a subset of them; an unknown flag is refused, not written.
FOOTPRINT_ATTRIBUTE_FLAGS = ("board_only", "exclude_from_pos_files", "exclude_from_bom",
                             "allow_missing_courtyard", "dnp")

#: Silkscreen stroke width, mm (KLC F5.1 recommends 0.12 mm).
SILK_WIDTH_MM = 0.12

#: Courtyard stroke width, mm (KLC F5.3: 0.05 mm), read from the layer
#: table `footprint_layers.LAYERS` so the generators and the table agree.
COURTYARD_WIDTH_MM = draw_layer("F.CrtYd").width_mm

#: Stroke width, mm, of a written dimension (KiCad's default dimension line).
USER_DIMENSION_WIDTH_MM = 0.1
#: Text height, mm, of a written dimension's value.
USER_DIMENSION_TEXT_MM = 1.0
#: Stroke thickness, mm, of a written dimension's value text.
DIMENSION_TEXT_THICKNESS_MM = 0.15
#: How far, mm, each extension line of a dimension runs BEYOND the dimension
#: line (KiCad's default `extension_height`, pcb_dimension.cpp). Written in
#: the style node and used by the ink of the checks and the preview, so the
#: three agree by construction.
DIMENSION_EXTENSION_HEIGHT_MM = 0.58642
#: Length, mm, of the arrowheads at the dimension line's ends (KiCad's
#: default `arrow_length`), drawn as two strokes at `DIMENSION_ARROW_ANGLE_DEG`.
DIMENSION_ARROW_LENGTH_MM = 1.27
#: Half opening angle, degrees, of a KiCad arrowhead (pcb_dimension.cpp `s_arrowAngle`).
DIMENSION_ARROW_ANGLE_DEG = 27.5

#: Fabrication-layer stroke width, mm (KLC F5.2 recommends 0.10 mm).
FAB_WIDTH_MM = 0.10

#: Distance, mm, of a silk body outline's centre line outside the F.Fab
#: body outline: half of each stroke (0.05 + 0.06), so the two lines just
#: meet and the silk is drawn outside the body, never over the assembly
#: outline. Shared by every generator that draws both.
SILK_OUTSIDE_FAB_MM = FAB_WIDTH_MM / 2 + SILK_WIDTH_MM / 2

#: Grid, mm, the courtyard corners are rounded OUTWARDS to (KLC F5.3: the
#: courtyard lies on a 0.01 mm grid). Rounding outwards keeps the clearance
#: at least the declared margin.
COURTYARD_GRID_MM = 0.01


def courtyard_round_out(low: float, high: float) -> tuple:
    """@brief Round a courtyard interval outwards to `COURTYARD_GRID_MM`.

    @param low Smaller coordinate of the interval, mm.
    @param high Larger coordinate of the interval, mm.
    @return (low', high') with low' <= low and high' >= high, both whole
        multiples of 0.01 mm; a value already on the grid (within float
        noise of 1e-6 mm) is kept.
    """
    steps = 1.0 / COURTYARD_GRID_MM
    return (round(math.floor(low * steps + 1e-6) / steps, 2) + 0.0,
            round(math.ceil(high * steps - 1e-6) / steps, 2) + 0.0)


def courtyard_corners(start: Point, end: Point) -> tuple:
    """@brief The corners of a courtyard rectangle rounded outwards to the 0.01 mm grid.

    @param start (x, y) of one corner, mm.
    @param end (x, y) of the opposite corner, mm.
    @return (start', end') with start' the lower-left and end' the
        upper-right corner, each coordinate rounded outwards
        (`courtyard_round_out`).
    """
    x0, x1 = courtyard_round_out(min(start[0], end[0]), max(start[0], end[0]))
    y0, y1 = courtyard_round_out(min(start[1], end[1]), max(start[1], end[1]))
    return (x0, y0), (x1, y1)


def normalised_attribute_flags(flags) -> Tuple[str, ...]:
    """@brief The footprint attribute flags in KiCad's order, each once.

    @param flags Iterable of flag names (see `FOOTPRINT_ATTRIBUTE_FLAGS`);
        None or an empty iterable gives ().
    @return The known flags present, ordered as KiCad writes them.
    @throws ValueError When a flag is not one KiCad knows: writing it would
        make the file unreadable, silently dropping it would lose a choice.
    """
    wanted = {str(flag) for flag in (flags or ())}
    unknown = sorted(wanted - set(FOOTPRINT_ATTRIBUTE_FLAGS))
    if unknown:
        raise ValueError(tx("Attributo del footprint sconosciuto: {flags}", flags=", ".join(unknown)))
    return tuple(flag for flag in FOOTPRINT_ATTRIBUTE_FLAGS if flag in wanted)


def same_kicad_length(first: float, second: float) -> bool:
    """@brief Whether two lengths are one value in a KiCad file.

    @param first A finite length, mm.
    @param second A finite length, mm.
    @return True when both are written as the same number by the file's
        formatter (`core.sexpr.format_number`: 6 decimals, KiCad's 1 nm
        internal unit). 1.7 and 1.7000000000000002 are the same length; 1.7
        and 1.700001 are not.
    @throws ValueError When a value is NaN or infinite.
    """
    return format_number(float(first)) == format_number(float(second))


def validate_pad_number(number) -> None:
    """@brief Refuse a pad number KiCad and the symbol would not read as the same text.

    @param number Pad number as it will be written (str; "" for a hole without a net).
    @throws ValueError When the number holds whitespace anywhere (leading,
        trailing or inner) or a control character.
    @note The same rule as the symbol's pin numbers (`generators.symbol`
        refuses control characters and inner blanks and strips the ends):
        a pad « 1», or «B3» followed by a newline, would be compared with
        a symbol pin «1» or «B3» and the pin-pad match would fail without
        a visible cause.
    """
    text = str(number)
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cs") for ch in text):
        raise ValueError(tx("Numero del pad «{number}»: spazi e caratteri di controllo non sono ammessi.",
                            number=text.strip()))


def _uuid() -> str:
    return str(uuid.uuid4())


def _at_node(at: Point, rotation: float = 0.0) -> SExpr:
    x, y = at
    if rotation:
        return sx("at", x, y, rotation)
    return sx("at", x, y)


def _stroke_node(width: float) -> SExpr:
    return sx("stroke", sx("width", width), sx("type", Symbol("solid")))


#: Text size (mm) of the Reference/Value properties the generator writes;
#: the footprint preview draws them at this size (capitals this tall).
PROPERTY_TEXT_SIZE = 1.0
#: Stroke thickness (mm) of the Reference/Value properties the generator
#: writes; with the size it fixes where KiCad centres them
#: (`property_corner_offset`).
PROPERTY_TEXT_THICKNESS = 0.15
#: Text of the Reference property of a library footprint, as KiCad shows it.
REFERENCE_TEXT = "REF**"


def property_corner_offset(text: str) -> Point:
    """@brief Offset, mm, from a centred Reference/Value property's anchor to the bottom-left anchor KiCad draws it at.

    @param text The text KiCad shows for the property («REF**», the
        footprint name for the Value).
    @return (dx, dy) mm (footprint axes, y down): minus half the width KiCad
        centres the text on, and 0.585 x size downwards, for the size and
        thickness `Footprint` writes (`PROPERTY_TEXT_SIZE`,
        `PROPERTY_TEXT_THICKNESS`).
    @note KiCad's stroke-font geometry measured with kicad-cli
        (`kicadgen.core.kicad_text`), not any desktop font: a text moved by
        this offset and written with ``(justify left bottom)`` stays where
        KiCad drew it centred, within 0.02 mm. The preview draws texts at
        KiCad's width (`kicadgen.gui.kicad_text_item`, 2026-10-16), so on
        screen it stays put too, apart from first/last glyph side bearings.
    """
    return kicad_centre_to_corner(text, PROPERTY_TEXT_SIZE, PROPERTY_TEXT_THICKNESS, y_down=True)


def _text_effects(size: float = 1.0, thickness: float = 0.15,
                  justify: Optional[Tuple[str, ...]] = None) -> SExpr:
    """Text ``effects`` node; ``justify`` adds ``(justify ...)`` after the font, as KiCad writes it."""
    node = sx("effects", sx("font", sx("size", size, size), sx("thickness", thickness)))
    if justify:
        node.add(sx("justify", *(Symbol(word) for word in justify)))
    return node


def mirrored_justify(layer: str, justify: Optional[Tuple[str, ...]] = None) -> Optional[Tuple[str, ...]]:
    """@brief The justify words KiCad writes for a text on `layer`: «mirror» added on a back layer.

    @param layer KiCad layer of the text.
    @param justify The text's own justify words, None for a centred text.
    @return `justify` unchanged on a front layer (the output written before
        back layers existed); on a back layer (`footprint_layers.is_back_layer`)
        the same words followed by «mirror», or ("mirror",) for a centred text.
    @note KiCad's drawing tool mirrors every text, text box and dimension it
        creates on a back layer (`m_Mirrored = IsBackLayer(layer)`,
        pcbnew/tools/drawing_tool.cpp) and its writer puts the flag last:
        ``(justify [left|right] [top|bottom] mirror)`` (EDA_TEXT::Format,
        common/eda_text.cpp, KiCad 10). The installed library writes
        ``(justify mirror)`` for its centred B.SilkS texts. Verified with
        kicad-cli 10.0 `fp export svg` (2026-11-09): a mirrored text is the
        front text reflected along its own reading direction about its
        anchor (a horizontal text grows LEFT of a left-justified anchor, a
        90-degree one grows DOWN), a text box's text is reflected about the
        box's centre line, a mirrored dimension value keeps its centre.
    """
    if not is_back_layer(layer):
        return justify
    return tuple(justify or ()) + ("mirror",)


# ── Local overrides: solder mask, solder paste, clearance, zone connection ──

#: Zone connection names of `LocalOverrides.zone_connect` and the integer
#: KiCad writes for each in `(zone_connect N)`: KiCad's ZONE_CONNECTION enum
#: (NONE 0, THERMAL 1, FULL 2, THT_THERMAL 3; INHERITED is -1 and is never
#: written -- the token is simply absent). Checked with kicad-cli 10.0
#: `fp upgrade --force` (2026-11-18): 0, 1, 2 and 3 are read and written
#: back unchanged, at pad and at footprint level, and `(zone_connect -1)` is
#: dropped. KiCad's own libraries hold 0, 1 and 2. In KiCad's dialogs:
#: «None», «Thermal reliefs», «Solid», «Thermal reliefs for PTH» (thermal
#: reliefs on through-hole pads, solid on the others).
ZONE_CONNECT_TOKENS = {"none": 0, "thermal_relief": 1, "solid": 2, "tht_thermal_relief": 3}

#: Field names of `LocalOverrides` in the order KiCad writes their tokens,
#: with the token of each. The order was read from a footprint that
#: kicad-cli 10.0 re-saved (`fp upgrade --force`, 2026-11-18) after being
#: given the tokens in the reverse order, for the pad and for the footprint.
LOCAL_OVERRIDE_TOKENS = (
    ("solder_mask_margin_mm", "solder_mask_margin"),
    ("solder_paste_margin_mm", "solder_paste_margin"),
    ("solder_paste_margin_ratio", "solder_paste_margin_ratio"),
    ("clearance_mm", "clearance"),
    ("zone_connect", "zone_connect"),
    ("thermal_bridge_width_mm", "thermal_bridge_width"),
    ("thermal_gap_mm", "thermal_gap"),
)

#: The fields a FOOTPRINT may not set: KiCad has the thermal spoke width
#: and gap on pads (and zones) only. kicad-cli 10.0 refuses a footprint-level
#: `(thermal_bridge_width ...)` and silently drops a footprint-level
#: `(thermal_gap ...)` (2026-11-18).
PAD_ONLY_OVERRIDES = ("thermal_bridge_width_mm", "thermal_gap_mm")

#: Levels a `LocalOverrides` may belong to.
OVERRIDE_LEVELS = ("pad", "footprint")

#: The fields that are LENGTHS in mm (the ratio is a pure number and the
#: zone connection a name).
OVERRIDE_LENGTHS = ("solder_mask_margin_mm", "solder_paste_margin_mm", "clearance_mm",
                    "thermal_bridge_width_mm", "thermal_gap_mm")

#: Largest magnitude, mm, a length override may have: beyond it KiCad does
#: not refuse the file, it silently saturates the value. Measured with
#: kicad-cli 10.0 `fp upgrade --force` (2026-11-19): `(solder_mask_margin
#: 2147.4)` is kept, while 2147.48364, 2147.483647, 3000 and 1e12 are all
#: re-saved as 2147.483637 (and -3000 as -2147.483637), for the clearance
#: and the thermal gap too. That is 10 nm INSIDE the coordinate limit
#: `KICAD_COORD_LIMIT_MM` of `require_kicad_reach` (declared further down),
#: so the measured bound is written out here instead of borrowing the
#: wider one.
KICAD_OVERRIDE_LIMIT_MM = 2147.483637

#: Token old files use for the FOOTPRINT-level paste ratio, with the name
#: KiCad saves today. Measured with kicad-cli 10.0 `fp upgrade --force`
#: (2026-11-19): a footprint-level `(solder_paste_ratio -0.15)` is re-saved
#: as `(solder_paste_margin_ratio -0.15)`; the same legacy token inside a
#: PAD makes KiCad refuse the whole file, so it has no pad-level meaning.
LEGACY_OVERRIDE_TOKENS = {"solder_paste_ratio": "solder_paste_margin_ratio"}


def _finite_number(value) -> bool:
    """Whether `value` is an int or a float (never a bool) that a float can hold and is finite.

    An integer too large for a float (a JSON 10**400) is NOT finite here:
    `math.isfinite` would raise OverflowError on it, where every other
    numeric field of the model answers with ValueError.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


@dataclass(frozen=True)
class LocalOverrides:
    """@brief KiCad's local overrides of one pad or of a whole footprint.

    Every field defaults to None, which means «not set: inherit» (the pad
    inherits from its footprint, the footprint from the board). Zero is a
    real value, never a stand-in for unset: `(solder_paste_margin 0)` on a
    pad cancels its footprint's margin. All values are the USER's
    declaration: no reading or estimate of the program fills them, so they
    carry no provenance entry (`PinSpec.sources`).

    @param solder_mask_margin_mm Expansion of the solder mask opening beyond
        the pad's copper, mm PER SIDE; negative shrinks the opening.
    @param solder_paste_margin_mm Expansion of the paste aperture beyond the
        copper, mm per side; negative (the usual case) shrinks it.
    @param solder_paste_margin_ratio Relative paste expansion as the FILE
        stores it: a fraction of the pad size on each axis, per side (-0.2
        is what KiCad's dialogs show as «-20 %»). It ADDS to the absolute
        margin, see `solder_paste_margins`.
    @param clearance_mm Local copper clearance, mm, >= 0.
    @param zone_connect How copper zones connect to the pad: a key of
        `ZONE_CONNECT_TOKENS`.
    @param thermal_bridge_width_mm Width of the thermal relief spokes, mm,
        > 0. Pads only (`PAD_ONLY_OVERRIDES`).
    @param thermal_gap_mm Gap between the pad and the zone in a thermal
        relief, mm, > 0. Pads only.
    @note The thermal values are accepted and written whatever
        `zone_connect` is, as KiCad does (a pad written with
        `(zone_connect 2) (thermal_bridge_width 0.3)` is re-saved with both,
        kicad-cli 10.0, 2026-11-18): the connection may be inherited as a
        thermal relief from the footprint or from the zone, which the
        footprint cannot know. With an explicit «none» or «solid» they are
        simply unused by KiCad.
    """

    solder_mask_margin_mm: Optional[float] = None
    solder_paste_margin_mm: Optional[float] = None
    solder_paste_margin_ratio: Optional[float] = None
    clearance_mm: Optional[float] = None
    zone_connect: Optional[str] = None
    thermal_bridge_width_mm: Optional[float] = None
    thermal_gap_mm: Optional[float] = None

    def __post_init__(self) -> None:
        """@brief Store every number as a float, a negative zero as zero.

        @note One value has ONE stored form: 0, 0.0 and -0.0 are equal, are
            written as the same token, and also give the same
            `dataclasses.asdict` (so the same JSON and the same recovery
            fingerprint). A value out of contract (a bool, a text, an
            integer no float can hold) is left as given for `validate`,
            which refuses it: construction never raises.
        """
        for name in OVERRIDE_LENGTHS + ("solder_paste_margin_ratio",):
            value = getattr(self, name)
            if value is not None and _finite_number(value):
                # `+ 0.0` turns -0.0 into 0.0.
                object.__setattr__(self, name, float(value) + 0.0)

    def is_empty(self) -> bool:
        """@brief Whether no override is set.

        @return True when every field is None: the object then writes
            nothing and means the same as no object at all.
        """
        return all(getattr(self, name) is None for name, _token in LOCAL_OVERRIDE_TOKENS)

    def validate(self, level: str = "pad", owner: str = "") -> None:
        """@brief Refuse values KiCad could not hold or that mean nothing.

        @param level "pad" or "footprint": a footprint may not set the
            fields of `PAD_ONLY_OVERRIDES`.
        @param owner Text naming what the overrides belong to in the error
            (a pad number); "" for the footprint.
        @throws ValueError When `level` is unknown, a numeric field is not a
            finite int/float (a bool or a numeric string is refused, never
            converted; an integer too large for a float too), a length is
            beyond `KICAD_OVERRIDE_LIMIT_MM` in magnitude once rounded to
            the file's resolution, the clearance is
            negative, a thermal value is not > 0 ONCE ROUNDED to the file's
            resolution, the zone connection is not a key of
            `ZONE_CONNECT_TOKENS`, or a footprint sets a pad-only field.
        @note The lengths are bounded by what KiCad can hold, not by what
            is sensible: beyond the bound KiCad saturates the value in
            silence (`KICAD_OVERRIDE_LIMIT_MM`). A thermal value is judged
            as the file will hold it (`core.sexpr.format_number`, the
            writer's own formatter): 4e-7 mm is written «0», which KiCad
            reads as zero. No bound is put on the ratio, nor a sensible
            one on the margins: a paste ratio of -0.5 or below removes all
            the paste and is a legitimate explicit choice (a pad soldered
            by hand, a test point);
            `services.footprint_checks.check_paste_opening` reports it so it
            is never silent.
        """
        if level not in OVERRIDE_LEVELS:
            raise ValueError(f"unknown override level {level!r}")
        where = None
        for name, token in LOCAL_OVERRIDE_TOKENS:
            value = getattr(self, name)
            if value is None:
                continue
            if where is None:
                # Composed only once a value is set: the effective margins
                # validate every pad on every check, mostly with nothing set.
                where = (tx("pad {number}", number=owner or "«»") if level == "pad" else tx("footprint"))
            if level == "footprint" and name in PAD_ONLY_OVERRIDES:
                raise ValueError(tx("{where}: {token} si imposta solo sui pad, non sul footprint.",
                                    where=where, token=token))
            if name == "zone_connect":
                if not isinstance(value, str) or value not in ZONE_CONNECT_TOKENS:
                    raise ValueError(tx("{where}: connessione alle zone non valida: {value!r} "
                                        "(ammesse: {allowed}).", where=where, value=value,
                                        allowed=", ".join(ZONE_CONNECT_TOKENS)))
                continue
            if not _finite_number(value):
                raise ValueError(tx("{where}: {token} deve essere un numero finito.",
                                    where=where, token=token))
            # Bounded as the FILE holds it too: a value that rounds to the
            # limit at the file's 6 decimals is the limit KiCad keeps.
            if name in OVERRIDE_LENGTHS and abs(float(format_number(float(value)))) > KICAD_OVERRIDE_LIMIT_MM:
                raise ValueError(tx("{where}: {token} supera i ±{limit:.0f} mm che KiCad sa rappresentare.",
                                    where=where, token=token, limit=KICAD_OVERRIDE_LIMIT_MM))
            if name == "clearance_mm" and value < 0:
                raise ValueError(tx("{where}: {token} deve essere >= 0.", where=where, token=token))
            # Judged as the FILE holds it: a positive value below the
            # resolution is written «0», the value KiCad would then read.
            if name in PAD_ONLY_OVERRIDES and (value <= 0 or format_number(float(value)) == "0"):
                raise ValueError(tx("{where}: {token} deve essere > 0.", where=where, token=token))

    def to_dict(self) -> dict:
        """@brief The overrides that are set, as a JSON-compatible mapping.

        @return {field name: value} for the fields that are not None, in
            KiCad's order; {} when nothing is set. The inverse is
            `from_mapping`.
        """
        return {name: getattr(self, name) for name, _token in LOCAL_OVERRIDE_TOKENS
                if getattr(self, name) is not None}

    @classmethod
    def from_mapping(cls, data) -> Optional["LocalOverrides"]:
        """@brief Build the overrides from a saved mapping; None when nothing is set.

        @param data None, a `LocalOverrides` (returned as it is, or None
            when empty), or a mapping of field names to values as `to_dict`
            or `dataclasses.asdict` write it (null values mean «not set»).
        @return The overrides, or None when `data` is None, empty or holds
            only nulls: «no override» has ONE representation, so two states
            that write the same file compare equal.
        @throws ValueError When `data` is not a mapping or names a field
            that does not exist (a typo would otherwise be dropped in
            silence). Values are NOT checked here: `validate` does, with
            the level it belongs to.
        """
        if data is None:
            return None
        if isinstance(data, cls):
            return None if data.is_empty() else data
        if not isinstance(data, dict):
            raise ValueError(tx("Override locali non validi: {value!r}.", value=data))
        known = {name for name, _token in LOCAL_OVERRIDE_TOKENS}
        unknown = sorted(str(key) for key in data if key not in known)
        if unknown:
            raise ValueError(tx("Override locali sconosciuti: {names}.", names=", ".join(unknown)))
        result = cls(**{name: data[name] for name in known if data.get(name) is not None})
        return None if result.is_empty() else result

    def nodes(self) -> list:
        """@brief The S-expression nodes of the overrides that are set, in KiCad's order.

        @return One node per set field (`LOCAL_OVERRIDE_TOKENS`); [] when
            nothing is set. `zone_connect` is written as its integer.
        @throws KeyError When `zone_connect` is not a known name (call
            `validate` first; the writers do).
        """
        result = []
        for name, token in LOCAL_OVERRIDE_TOKENS:
            value = getattr(self, name)
            if value is None:
                continue
            if name == "zone_connect":
                value = ZONE_CONNECT_TOKENS[value]
            result.append(sx(token, value))
        return result

    def signature(self) -> tuple:
        """@brief The overrides as the FILE states them: comparable (token, text) pairs.

        @return One (token, value text) pair per set field, in KiCad's
            order; () when nothing is set. A number is the text the writer
            puts in the file (`core.sexpr.format_number`: 0, 0.0 and -0.0
            are all "0"), the zone connection its integer as text. Equal to
            `overrides_signature_from_node` of the node `nodes()` writes.
        @throws KeyError When `zone_connect` is not a known name.
        @throws ValueError When a number is not finite.
        """
        result = []
        for name, token in LOCAL_OVERRIDE_TOKENS:
            value = getattr(self, name)
            if value is None:
                continue
            if name == "zone_connect":
                result.append((token, str(ZONE_CONNECT_TOKENS[value])))
            else:
                result.append((token, format_number(float(value))))
        return tuple(result)


def normalised_overrides(overrides, level: str = "pad", owner: str = "") -> Optional[LocalOverrides]:
    """@brief Validated local overrides in their one stored form.

    @param overrides None, a `LocalOverrides` or its mapping form.
    @param level "pad" or "footprint" (`LocalOverrides.validate`).
    @param owner Pad number named by an error; "" for the footprint.
    @return The `LocalOverrides`, or None when nothing is set.
    @throws ValueError When the mapping or a value is out of contract.
    """
    result = LocalOverrides.from_mapping(overrides)
    if result is not None:
        result.validate(level, owner)
    return result


def overrides_signature(overrides) -> tuple:
    """@brief Canonical, comparable value of the local overrides of a MODEL object.

    @param overrides `Pad.overrides` or `Footprint.overrides` (also
        `PinSpec.overrides`, `PackageGeometry.overrides`): None, a
        `LocalOverrides` or its mapping form.
    @return `LocalOverrides.signature()`: ((token, value text), ...) in
        KiCad's order, () when nothing is set. It equals
        `overrides_signature_from_node` of the pad or footprint node the
        writer produces from the same object, and differs as soon as one
        override is set, cleared or changed by at least the file's
        resolution (1e-6).
    @throws ValueError When the mapping names an unknown field or holds a
        value that cannot be written (not a finite int/float -- a bool or a
        numeric string is refused, never converted, as
        `LocalOverrides.validate` refuses it -- or an unknown zone
        connection).
    @note The level is not needed: the tokens are the same at both levels.
        Only what makes a value unwritable is judged here; the RANGES of the
        contract (clearance >= 0, thermal values > 0, KiCad's bound) are
        `LocalOverrides.validate`'s, which the model applies before a file
        is built. Pure: nothing is read but the argument.
    """
    result = LocalOverrides.from_mapping(overrides)
    if result is None:
        return ()
    # The writer formats each number with `format_number(float(value))`:
    # `float("0.2")` would quietly accept a text the model refuses, so a
    # signature could match a file no valid object writes.
    for name in OVERRIDE_LENGTHS + ("solder_paste_margin_ratio",):
        value = getattr(result, name)
        if value is not None and not _finite_number(value):
            raise ValueError(tx("Override locali non validi: {value!r}.", value=overrides))
    try:
        return result.signature()
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError(tx("Override locali non validi: {value!r}.", value=overrides)) from exc


def overrides_signature_from_node(node) -> tuple:
    """@brief Canonical, comparable value of the local overrides a parsed `.kicad_mod` node states.

    @param node The parsed S-expression of ONE `(pad ...)` or of the
        `(footprint ...)` root, as `generators.symbol_glyphs.parse_sexpr`
        returns it: a list whose first item is the node name and whose
        list items are its children (numbers as float). Only the DIRECT
        children are read, so the root gives the footprint-level overrides
        and never those of its pads.
    @return ((token, value text), ...) in KiCad's order
        (`LOCAL_OVERRIDE_TOKENS`), () when the node sets none: the same
        value `overrides_signature` gives for the object the node was
        written from. Numbers are compared as the file's formatter writes
        them (`core.sexpr.format_number`: `0`, `0.0` and `-0` are one
        value); at footprint level the legacy token `solder_paste_ratio`
        (`LEGACY_OVERRIDE_TOKENS`) is read as `solder_paste_margin_ratio`,
        as KiCad reads it (inside a pad KiCad refuses that token, so it is
        not an override there and is ignored like any unknown token);
        `(zone_connect -1)`, KiCad's «inherited», is the same as no token
        (KiCad drops it when it saves).
    @note Never raises on a foreign file: a token without a readable
        number is reported with the value text "?", which no value of the
        model can equal. Pure.
    """
    known = {token for _name, token in LOCAL_OVERRIDE_TOKENS}
    is_pad = isinstance(node, (list, tuple)) and bool(node) and node[0] == "pad"
    found = {}
    for child in node if isinstance(node, (list, tuple)) else ():
        if not isinstance(child, (list, tuple)) or not child or not isinstance(child[0], str):
            continue
        token = child[0] if is_pad else LEGACY_OVERRIDE_TOKENS.get(child[0], child[0])
        if token not in known:
            continue
        value = child[1] if len(child) > 1 else None
        if not _finite_number(value):
            found[token] = "?"
        elif token == "zone_connect" and float(value) == -1:
            continue
        else:
            found[token] = format_number(float(value))
    return tuple((token, found[token]) for _name, token in LOCAL_OVERRIDE_TOKENS if token in found)


def _layer_kinds(layers, suffix: str) -> frozenset:
    """Board sides («F», «B») on which a KiCad layer list names a layer ending in `suffix` (".Mask", ".Paste", ".Cu").

    «*.Mask» and the legacy «F&B.Cu» name both sides; inner copper layers
    («In1.Cu») name neither outer side and are reported as «I».
    """
    sides = set()
    for name in layers or ():
        text = str(name)
        if not text.endswith(suffix):
            continue
        prefix = text[:-len(suffix)]
        if prefix in ("*", "F&B"):
            sides.update("FB")
        elif prefix in ("F", "B"):
            sides.add(prefix)
        else:
            sides.add("I")
    return frozenset(sides)


def pad_mask_sides(pad) -> frozenset:
    """@brief The board sides on which a pad opens the solder mask.

    @param pad A `Pad` (anything with KiCad `layers`).
    @return A subset of {"F", "B"}: empty for a pad without a mask layer
        (a pad kept under the mask).
    """
    return _layer_kinds(pad.layers, ".Mask") & frozenset("FB")


def pad_paste_sides(pad) -> frozenset:
    """@brief The board sides on which a pad has a solder paste aperture.

    @param pad A `Pad` (anything with KiCad `layers`).
    @return A subset of {"F", "B"}: empty for a pad without a paste layer
        (every through-hole pad, an edge connector finger).
    """
    return _layer_kinds(pad.layers, ".Paste") & frozenset("FB")


def pad_takes_margins(pad) -> bool:
    """@brief Whether KiCad applies mask and paste margins to a pad at all.

    @param pad A `Pad` (anything with KiCad `layers`).
    @return False for a pad on no copper layer (a paste or mask APERTURE
        drawn as a pad): KiCad plots its shape as it is and ignores every
        margin, the pad's own included. True otherwise.
    @note Measured with kicad-cli 10.0 `fp export svg` (2026-11-18): a 2 x 1
        mm pad on «F.Paste» «F.Mask» only is plotted 2 x 1 mm on both layers
        with a footprint margin, and with its own
        `(solder_paste_margin -0.1) (solder_mask_margin 0.1)` too.
    """
    return bool(_layer_kinds(pad.layers, ".Cu"))


def _inherited(name: str, pad_overrides, footprint_overrides, board_default: float) -> float:
    """One override resolved along KiCad's chain: the pad's value, else the footprint's, else the board's.

    Each level may be a `LocalOverrides`, its mapping form or None, and is
    held to its contract first (`normalised_overrides`): a value assigned
    after construction that is not a finite number in KiCad's range raises
    ValueError here, like everywhere else a value enters, instead of a raw
    float() error or a NaN that every comparison would let through.
    """
    for kind, level in (("pad", pad_overrides), ("footprint", footprint_overrides)):
        level = normalised_overrides(level, kind)
        value = getattr(level, name, None) if level is not None else None
        if value is not None:
            return float(value)
    if not _finite_number(board_default):
        raise ValueError(tx("Override locali non validi: {value!r}.", value=board_default))
    return float(board_default)


def solder_mask_margin(pad, footprint_overrides: Optional[LocalOverrides] = None,
                       board_margin_mm: float = 0.0) -> float:
    """@brief The solder mask expansion KiCad applies to a pad, mm per side.

    @param pad A `Pad`; its `overrides` and `size` are read.
    @param footprint_overrides The footprint's overrides
        (`Footprint.overrides`), or None.
    @param board_margin_mm The board's own «solder mask expansion», used
        when neither the pad nor the footprint sets one. 0 by default: a
        library footprint does not know its board, and 0 is KiCad's default
        for a new board.
    @return The pad's margin when set, else the footprint's, else the
        board's; 0 for a pad on no copper layer (`pad_takes_margins`). A
        negative margin is limited to minus half the smaller pad side,
        where the opening vanishes.
    @note Precedence and clamp follow KiCad's PAD::GetSolderMaskExpansion
        (pcbnew/pad.cpp), and were measured with kicad-cli 10.0 `fp export
        svg` on F.Mask (2026-11-18): footprint margin 0.05 -> a 2 x 1 pad
        opens 2.1 x 1.1; the pad's own 0.1 -> 2.2 x 1.2; the pad's own 0
        -> 2 x 1 (zero overrides the footprint); -0.6 -> nothing is plotted.
    """
    if not pad_takes_margins(pad):
        return 0.0
    margin = _inherited("solder_mask_margin_mm", getattr(pad, "overrides", None), footprint_overrides,
                        board_margin_mm)
    return max(margin, -min(float(pad.size[0]), float(pad.size[1])) / 2)


def solder_paste_margins(pad, footprint_overrides: Optional[LocalOverrides] = None,
                         board_margin_mm: float = 0.0, board_ratio: float = 0.0) -> Tuple[float, float]:
    """@brief The solder paste expansion KiCad applies to a pad along its two axes, mm per side.

    @param pad A `Pad`; its `overrides` and `size` are read.
    @param footprint_overrides The footprint's overrides, or None.
    @param board_margin_mm The board's absolute paste clearance, used when
        neither the pad nor the footprint sets one (0, KiCad's default).
    @param board_ratio The board's relative paste clearance, likewise.
    @return (margin along the pad's local X, along its local Y): on each
        axis ``margin + ratio x pad size on that axis``, limited to minus
        half that size (where the aperture vanishes). (0, 0) for a pad on no
        copper layer (`pad_takes_margins`).
    @note The absolute margin and the ratio are inherited INDEPENDENTLY
        (each along pad -> footprint -> board) and then ADDED, as KiCad's
        PAD::GetSolderPasteMargin does (pcbnew/pad.cpp). Measured with
        kicad-cli 10.0 `fp export svg` on F.Paste, pads of 2 x 1 mm
        (2026-11-18): margin -0.1 -> 1.8 x 0.8; ratio -0.1 with the
        footprint's margin -0.05 -> 1.5 x 0.7; margin -0.1 and ratio -0.1 ->
        1.4 x 0.6; a footprint ratio -0.1 with a pad margin -0.1 -> 1.4 x
        0.6; a pad ratio 0 cancels the footprint's ratio; ratio -0.6 ->
        nothing is plotted.
    """
    if not pad_takes_margins(pad):
        return (0.0, 0.0)
    own = getattr(pad, "overrides", None)
    margin = _inherited("solder_paste_margin_mm", own, footprint_overrides, board_margin_mm)
    ratio = _inherited("solder_paste_margin_ratio", own, footprint_overrides, board_ratio)
    width, height = float(pad.size[0]), float(pad.size[1])
    return (max(margin + ratio * width, -width / 2), max(margin + ratio * height, -height / 2))


def mask_opening_size(pad, footprint_overrides: Optional[LocalOverrides] = None,
                      board_margin_mm: float = 0.0) -> Optional[Tuple[float, float]]:
    """@brief Size of a pad's solder mask opening along its local axes, mm.

    @param pad A `Pad`.
    @param footprint_overrides The footprint's overrides, or None.
    @param board_margin_mm The board's mask expansion (`solder_mask_margin`).
    @return (width, height) = pad size + 2 x `solder_mask_margin` on each
        axis, never negative; None for a pad without a mask layer
        (`pad_mask_sides`), which has no opening. A zero side means the
        opening vanished.
    @note This is the NOMINAL size: the enclosing box of the opening for a
        rect, roundrect, circle and oval pad. The outline itself (which
        corners KiCad rounds) and the opening of a trapezoid, which KiCad
        offsets as a polygon, are given by
        `services.footprint_checks.mask_opening`.
    """
    if not pad_mask_sides(pad):
        return None
    margin = solder_mask_margin(pad, footprint_overrides, board_margin_mm)
    return (max(float(pad.size[0]) + 2 * margin, 0.0), max(float(pad.size[1]) + 2 * margin, 0.0))


def paste_opening_size(pad, footprint_overrides: Optional[LocalOverrides] = None,
                       board_margin_mm: float = 0.0, board_ratio: float = 0.0) -> Optional[Tuple[float, float]]:
    """@brief Size of a pad's solder paste aperture along its local axes, mm.

    @param pad A `Pad`.
    @param footprint_overrides The footprint's overrides, or None.
    @param board_margin_mm The board's absolute paste clearance.
    @param board_ratio The board's relative paste clearance.
    @return (width, height) = pad size + 2 x `solder_paste_margins` on each
        axis, never negative; None for a pad without a paste layer
        (`pad_paste_sides`). A zero side means KiCad plots no paste for the
        pad.
    @note The NOMINAL size, as `mask_opening_size`: the outline, and the
        aperture of a trapezoid (offset by the X margin alone), are given
        by `services.footprint_checks.paste_opening`.
    """
    if not pad_paste_sides(pad):
        return None
    margin_x, margin_y = solder_paste_margins(pad, footprint_overrides, board_margin_mm, board_ratio)
    return (max(float(pad.size[0]) + 2 * margin_x, 0.0), max(float(pad.size[1]) + 2 * margin_y, 0.0))


class Movable:
    """@brief Mixin of every item the footprint writes at a position: pads and graphics.

    Each subclass names the fields that hold footprint coordinates, so one
    `translate` moves them all and `Footprint.shift_origin` cannot forget a
    point: `_POINT_FIELDS` hold one (x, y) each, `_POINT_LIST_FIELDS` a
    sequence of them. Sizes, radii, rotations, drill offsets (pad-local),
    dimension heights and leader lengths are relative and never listed.
    @note tests/test_footprint_back_anchor_zone.py enumerates every class of
        this module that writes itself (`to_sexpr`) and fails when one is
        not a `Movable` or when a field annotated as a point is not listed.
    """

    _POINT_FIELDS: ClassVar[Tuple[str, ...]] = ()
    _POINT_LIST_FIELDS: ClassVar[Tuple[str, ...]] = ()

    def translate(self, dx: float, dy: float) -> None:
        """@brief Move every coordinate of the item by (dx, dy) mm, in place.

        @param dx Shift along X, mm.
        @param dy Shift along Y (down), mm.
        """
        for name in self._POINT_FIELDS:
            x, y = getattr(self, name)
            setattr(self, name, (x + dx, y + dy))
        for name in self._POINT_LIST_FIELDS:
            setattr(self, name, [(x + dx, y + dy) for x, y in getattr(self, name)])

    def anchor_points(self) -> list:
        """@brief Every stored coordinate of the item, mm.

        @return The (x, y) of each point field, then of each point of the
            point-list fields, in declaration order.
        """
        points = [tuple(getattr(self, name)) for name in self._POINT_FIELDS]
        for name in self._POINT_LIST_FIELDS:
            points.extend(tuple(p) for p in getattr(self, name))
        return points


@dataclass
class Pad(Movable):
    """@brief Footprint pad: number, type, shape, position, size, layers and optional drill.

    - number: pin name/number (e.g. "1", "A2", "" for mechanical pads without a net)
    - pad_type: "thru_hole" | "smd" | "np_thru_hole"
    - shape: "circle" | "rect" | "oval" | "roundrect" | "trapezoid"; a
      "circle" with two different sizes is written as "oval" (KiCad would
      draw a disc of the first size only)
    - at: (x, y) position in mm relative to the footprint origin
    - size: (width, height) in mm
    - layers: list of KiCad layers, e.g. ["*.Cu", "*.Mask"] for THT or ["F.Cu", "F.Paste", "F.Mask"] for SMD
    - drill: round hole diameter in mm (a thru_hole/np_thru_hole pad needs
      `drill` or `drill_slot`, never both)
    - drill_slot: (width, height) in mm of an oval hole (a slot), written as
      KiCad's `(drill oval w h)`; the sides are along the pad's own axes and
      turn with its rotation. Equal sides are a round hole and are stored
      as `drill`. For a plated pad each side must stay below the pad side on
      its axis, as KiCad's DRC requires copper around the hole.
    - roundrect_rratio: rounding ratio for shape="roundrect" (0..0.5)
    - rect_delta: (dx, dy) in mm, KiCad's `rect_delta` of a trapezoid pad:
      exactly one of the two is non-zero and its magnitude is below the
      corresponding pad size, as KiCad's pad editor requires. Required for
      shape="trapezoid" and refused for every other shape.
    - lead, sources: metadata for the checks (the terminal's section and the
      provenance of hole, pad size and shape); NOT part of the file format.
    - overrides: KiCad's local overrides (`LocalOverrides`: solder mask and
      paste margins, clearance, zone connection, thermal relief), written to
      the file; None sets none. Out-of-contract values raise ValueError.
    - exposed_pad_role: (role, EP number) of a pad added for an exposed-pad
      treatment (paste window, thermal via, back copy of the land); metadata,
      NOT part of the file format.
    """

    number: str
    pad_type: str
    shape: str
    at: Point
    size: Tuple[float, float]
    layers: Sequence[str]
    rotation: float = 0.0
    drill: Optional[float] = None
    roundrect_rratio: Optional[float] = None
    rect_delta: Optional[Tuple[float, float]] = None
    drill_slot: Optional[Tuple[float, float]] = None
    #: METADATA, never written to the file (`to_sexpr` ignores both): the
    #: declared section of the terminal in the hole and the provenance of the
    #: pad's values, as `core.package_geometry.PinSpec` carries them (contract
    #: in `core.tht_estimates`). Read by `services.footprint_checks` and the
    #: preview. None states nothing.
    lead: Optional[dict] = None
    sources: Optional[dict] = None
    #: METADATA too (`PinSpec.lead_fit`): "press_fit" exempts the pad from
    #: the terminal-in-hole rule (`footprint_checks.check_hole_vs_lead`).
    lead_fit: Optional[str] = None
    #: WRITTEN to the file: KiCad's local overrides of this pad (solder mask
    #: and paste margins, clearance, zone connection, thermal relief), a
    #: `LocalOverrides` or its mapping form; None, the default, sets none
    #: and writes nothing. Validated and normalised by `__post_init__`
    #: (an empty object becomes None). The effective openings are computed
    #: by `mask_opening_size` and `paste_opening_size`.
    overrides: Optional[LocalOverrides] = None
    #: METADATA, never written to the file: (role, EP number) for a pad the
    #: package writer added for an exposed-pad treatment
    #: (`core.exposed_pad.ExposedPadTreatment`): role "paste_window",
    #: "thermal_via" or "bottom_land" (`core.exposed_pad.EXPOSED_PAD_ROLES`).
    #: None for every other pad. Lets the preview tell these pads, which no
    #: `PinSpec` describes, from the pins; the checks never read it (they
    #: judge the pads by their layers, so a footprint built elsewhere is
    #: judged the same way).
    exposed_pad_role: Optional[Tuple[str, str]] = None

    #: `at` is the hole; a drill offset is pad-local and moves with it.
    _POINT_FIELDS = ("at",)

    def __post_init__(self) -> None:
        # Refused here, like every other pad value out of contract: a pad
        # that exists can be written.
        self.overrides = normalised_overrides(self.overrides, "pad", str(self.number))
        if self.pad_type not in PAD_TYPES:
            raise ValueError(tx("pad_type non valido: {pad_type!r} (attesi: {PAD_TYPES})",
                                pad_type=self.pad_type,
                                PAD_TYPES=PAD_TYPES))
        if self.shape not in PAD_SHAPES:
            raise ValueError(tx("shape non valida: {shape!r} (attese: {PAD_SHAPES})",
                                shape=self.shape,
                                PAD_SHAPES=PAD_SHAPES))
        self._validate_drill_slot()
        if self.pad_type in ("thru_hole", "np_thru_hole") and self.drill is None and self.drill_slot is None:
            raise ValueError(tx("pad {number!r}: drill obbligatorio per pad_type={pad_type!r}",
                                number=self.number,
                                pad_type=self.pad_type))
        validate_pad_number(self.number)
        # KiCad draws a circle pad with the diameter of its FIRST size and
        # ignores the second: two different sides describe an oval, which
        # is written so the file holds the copper that was measured.
        if self.shape == "circle":
            try:
                first, second = (float(v) for v in self.size)
            except (TypeError, ValueError):
                first = second = None
            # Two sizes KiCad would write as the same number are one
            # diameter: float noise does not make a circle an oval.
            if first is not None and not (math.isfinite(first) and math.isfinite(second)
                                          and same_kicad_length(first, second)):
                self.shape = "oval"
        self._validate_rect_delta()

    def _validate_drill_slot(self) -> None:
        """Normalise and check the slot: one hole only, finite positive sides, copper around them.

        A slot and a round drill together would be two holes for one pad;
        equal sides describe a round hole and are stored as `drill`, so a
        file never holds `(drill oval d d)` where `(drill d)` is meant. A
        plated pad (thru_hole) keeps copper on both axes: each side of the
        slot must be below the pad side on that axis (KiCad's DRC refuses a
        hole that leaves no annular ring); a mechanical hole (np_thru_hole)
        may be as large as it needs, its "pad" is only the mask opening.
        """
        if self.drill_slot is None:
            return
        if self.drill is not None:
            raise ValueError(tx("pad {number!r}: foro tondo e asola insieme non sono ammessi",
                                number=self.number))
        try:
            width, height = (float(v) for v in self.drill_slot)
        except (TypeError, ValueError) as exc:
            raise ValueError(tx("pad {number!r}: asola non valida", number=self.number)) from exc
        if not (math.isfinite(width) and math.isfinite(height)) or width <= 0 or height <= 0:
            raise ValueError(tx("pad {number!r}: asola non valida", number=self.number))
        if self.pad_type not in ("thru_hole", "np_thru_hole"):
            raise ValueError(tx("pad {number!r}: asola ammessa solo per un pad forato",
                                number=self.number))
        if self.pad_type == "thru_hole":
            try:
                size_x, size_y = (float(v) for v in self.size)
            except (TypeError, ValueError) as exc:
                raise ValueError(tx("pad {number!r}: asola non valida", number=self.number)) from exc
            if width >= size_x or height >= size_y:
                raise ValueError(tx("pad {number!r}: ogni lato dell'asola deve essere minore del lato "
                                    "del pad sullo stesso asse", number=self.number))
        if width == height:
            self.drill = width
            self.drill_slot = None
        else:
            self.drill_slot = (width, height)

    def _validate_rect_delta(self) -> None:
        """Refuse a trapezoid without its delta and a delta on another shape.

        KiCad defines a trapezoid pad by `(rect_delta dx dy)`: one of the two
        is zero, the other shortens one side and lengthens the opposite one
        by half its value, so its magnitude must stay below the pad size on
        that axis or the sides would cross. A trapezoid written without the
        delta is loaded by KiCad as a plain rectangle, silently.
        """
        if self.shape == "trapezoid":
            if self.rect_delta is None:
                raise ValueError(tx("pad {number!r}: un pad trapezoidale richiede rect_delta",
                                    number=self.number))
            try:
                dx, dy = (float(v) for v in self.rect_delta)
            except (TypeError, ValueError) as exc:
                raise ValueError(tx("pad {number!r}: rect_delta non valido", number=self.number)) from exc
            width, height = (float(v) for v in self.size)
            if not (math.isfinite(dx) and math.isfinite(dy)) or (dx != 0.0) == (dy != 0.0)                     or abs(dx) >= width or abs(dy) >= height:
                raise ValueError(tx("pad {number!r}: rect_delta non valido", number=self.number))
            self.rect_delta = (dx, dy)
        elif self.rect_delta is not None:
            raise ValueError(tx("pad {number!r}: rect_delta ammesso solo per la forma trapezoid",
                                number=self.number))

    def override_nodes(self) -> list:
        """@brief The nodes of this pad's local overrides, in KiCad's order.

        @return [] without overrides; otherwise `LocalOverrides.nodes()` of
            the validated overrides. A subclass that writes its own pad node
            adds them after its shape options and before the uuid.
        @throws ValueError When `overrides` was assigned a value out of
            contract after construction.
        """
        overrides = normalised_overrides(self.overrides, "pad", str(self.number))
        return [] if overrides is None else overrides.nodes()

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this pad to a KiCad `(pad ...)` S-expression.

        @return The pad node; `at` is the pad position (for a drilled pad, the
            hole position: KiCad places the copper at `at` plus the drill offset).
            The local overrides, when set, follow the shape options
            (`override_nodes`); a pad without overrides is written exactly
            as before they existed.
        @throws ValueError When `overrides` is out of contract (`override_nodes`).
        """
        node = sx("pad", self.number, Symbol(self.pad_type), Symbol(self.shape))
        node.add(_at_node(self.at, self.rotation))
        node.add(sx("size", *self.size))
        if self.drill is not None:
            node.add(sx("drill", self.drill))
        elif self.drill_slot is not None:
            node.add(sx("drill", Symbol("oval"), *self.drill_slot))
        node.add(sx("layers", *self.layers))
        if self.shape == "roundrect" and self.roundrect_rratio is not None:
            node.add(sx("roundrect_rratio", self.roundrect_rratio))
        if self.shape == "trapezoid":
            # Always present for a trapezoid (`_validate_rect_delta`): it is
            # the geometry of the shape, not an option.
            node.add(sx("rect_delta", *self.rect_delta))
        if self.overrides is not None:
            # After the shape options and before the uuid, in KiCad's own
            # order (`LOCAL_OVERRIDE_TOKENS`), so a file re-saved by KiCad
            # keeps them where they are. Validated again: the field may
            # have been assigned after construction.
            for item in self.override_nodes():
                node.add(item)
        node.add(sx("uuid", _uuid()))
        return node


@dataclass
class FpLine(Movable):
    """@brief Graphic line segment on a footprint layer.

    Used for the silkscreen, fab and courtyard outlines, among others.
    """

    start: Point
    end: Point
    layer: str
    width: float = 0.12

    _POINT_FIELDS = ("start", "end")

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this line graphic to a KiCad S-expression.

        @return The `fp_line` node with start, end, stroke, layer and a fresh uuid.
        """
        node = sx("fp_line", sx("start", *self.start), sx("end", *self.end))
        node.add(_stroke_node(self.width))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        return node


@dataclass
class FpRect(Movable):
    """@brief Graphic rectangle on a footprint layer, optionally filled.

    Graphic rectangle (e.g. a silkscreen outline).
    """

    start: Point
    end: Point
    layer: str
    width: float = 0.12
    fill: bool = False

    _POINT_FIELDS = ("start", "end")

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this rectangle graphic to a KiCad S-expression.

        @return The `fp_rect` node with corners, stroke, fill, layer and a fresh uuid.
        """
        node = sx("fp_rect", sx("start", *self.start), sx("end", *self.end))
        node.add(_stroke_node(self.width))
        node.add(sx("fill", bare(self.fill)))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        return node


@dataclass
class FpCircle(Movable):
    """@brief Graphic circle on a footprint layer, optionally filled.

    Graphic circle (e.g. the pin 1 marker).
    """

    center: Point
    radius: float
    layer: str
    width: float = 0.12
    fill: bool = False

    _POINT_FIELDS = ("center",)

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this circle graphic to a KiCad S-expression.

        @return The `fp_circle` node (centre plus a point on the circumference,
            as KiCad writes it) with stroke, fill, layer and a fresh uuid.
        """
        end = (self.center[0] + self.radius, self.center[1])
        node = sx("fp_circle", sx("center", *self.center), sx("end", *end))
        node.add(_stroke_node(self.width))
        node.add(sx("fill", bare(self.fill)))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        return node


@dataclass
class FpPoly(Movable):
    """@brief Graphic polygon on a footprint layer (fp_poly): closed, optionally filled.

    @param points The corners in order, mm; the last side closes back to
        the first corner, which is not repeated (as KiCad writes `pts`).
    """

    points: Sequence[Point]
    layer: str
    width: float = 0.12
    fill: bool = False

    _POINT_LIST_FIELDS = ("points",)

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this polygon to a KiCad S-expression.

        @return The `fp_poly` node with its `pts`, stroke, fill, layer and a fresh uuid.
        @throws ValueError With fewer than three corners (no area to draw).
        """
        if len(self.points) < 3:
            raise ValueError(tx("Un poligono richiede almeno tre punti."))
        node = sx("fp_poly", sx("pts", *(sx("xy", x, y) for x, y in self.points)))
        node.add(_stroke_node(self.width))
        node.add(sx("fill", bare(self.fill)))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        return node


def dimension_normal(start: Point, end: Point) -> Point:
    """@brief Unit vector from the measured line towards a positive `height`, KiCad's convention.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @return (-dy, dx) / length: KiCad (`PCB_DIM_ALIGNED::updateGeometry`)
        puts the crossbar of an aligned dimension at the points plus this
        vector times `height`; a negative height goes the other way.
        (0, 0) for coincident points.
    """
    dx, dy = float(end[0]) - float(start[0]), float(end[1]) - float(start[1])
    length = math.hypot(dx, dy)
    if length <= 0.0:
        return (0.0, 0.0)
    return (-dy / length, dx / length)


def dimension_offset_direction(start: Point, end: Point, axis: str = "") -> Point:
    """@brief Unit vector along which `height` moves the dimension line.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param axis "" for an aligned dimension (`dimension_normal`), "x" for an
        orthogonal one measuring |dX| (its line is horizontal, moved along
        Y), "y" for one measuring |dY| (vertical line, moved along X).
    @return The unit vector; (0, 0) for coincident aligned points.
    """
    if axis == "x":
        return (0.0, 1.0)
    if axis == "y":
        return (1.0, 0.0)
    return dimension_normal(start, end)


def dimension_crossbar(start: Point, end: Point, height: float, axis: str = "") -> Tuple[Point, Point]:
    """@brief The two ends of a dimension line, mm, as KiCad draws them.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param height Signed distance of the crossbar from the measured points, mm.
    @param axis "" aligned; "x" / "y" orthogonal (see `dimension_offset_direction`).
    @return (crossbar start, crossbar end). An orthogonal crossbar lies at
        the first point's coordinate plus `height` along the perpendicular
        axis and spans the two points along the measured axis
        (PCB_DIM_ORTHOGONAL::updateGeometry).
    """
    h = float(height)
    sx_, sy_ = float(start[0]), float(start[1])
    ex_, ey_ = float(end[0]), float(end[1])
    if axis == "x":
        return ((sx_, sy_ + h), (ex_, sy_ + h))
    if axis == "y":
        return ((sx_ + h, sy_), (sx_ + h, ey_))
    nx, ny = dimension_normal(start, end)
    return ((sx_ + nx * h, sy_ + ny * h), (ex_ + nx * h, ey_ + ny * h))


def dimension_offset_from_crossbar(start: Point, end: Point, crossbar_start: Point, axis: str = "") -> float:
    """@brief The signed `height` that puts a dimension line through `crossbar_start`.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param crossbar_start Where the dimension line passes at the first point, mm.
    @param axis "" aligned; "x" / "y" orthogonal.
    @return The height, mm: the component of (crossbar_start - start) along
        `dimension_offset_direction`. The inverse of `dimension_crossbar`,
        used to carry a dimension through a turn or a mirror.
    """
    ux, uy = dimension_offset_direction(start, end, axis)
    return (float(crossbar_start[0]) - float(start[0])) * ux + (float(crossbar_start[1]) - float(start[1])) * uy


def dimension_value_mm(start: Point, end: Point, axis: str = "") -> float:
    """@brief What a dimension measures, mm: the distance, or |dX| / |dY| for an orthogonal one.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param axis "" aligned; "x" / "y" orthogonal.
    @return The measured value, mm.
    """
    dx, dy = float(end[0]) - float(start[0]), float(end[1]) - float(start[1])
    if axis == "x":
        return abs(dx)
    if axis == "y":
        return abs(dy)
    return math.hypot(dx, dy)


def dimension_text(start: Point, end: Point, axis: str = "") -> str:
    """@brief The value a dimension shows: millimetres with two decimals, as the preview labels.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param axis "" aligned; "x" / "y" orthogonal.
    @return «12.70 mm» style text (KiCad rewrites it from the points on
        load; the file still carries a sane value).
    """
    return f"{dimension_value_mm(start, end, axis):.2f} mm"


def dimension_ink_segments(start: Point, end: Point, height: float, axis: str = "") -> list:
    """@brief Every stroke KiCad draws for a dimension, mm: extension lines, crossbar, arrowheads.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param height Signed distance of the crossbar from the points, mm.
    @param axis "" aligned; "x" / "y" orthogonal.
    @return List of ((x0, y0), (x1, y1)) segments: each extension line from
        its measured point to `DIMENSION_EXTENSION_HEIGHT_MM` beyond the
        crossbar, the crossbar, and the two strokes of each arrowhead
        (`DIMENSION_ARROW_LENGTH_MM` long, `DIMENSION_ARROW_ANGLE_DEG` from
        the crossbar, pointing outward as KiCad's default `arrow_direction`).
        The silk-clearance check and the preview share it with the writer's
        style constants, so what is checked and shown is what is written.
    """
    (c1, c2) = dimension_crossbar(start, end, height, axis)
    ux, uy = dimension_offset_direction(start, end, axis)
    sign = 1.0 if float(height) >= 0 else -1.0
    over = DIMENSION_EXTENSION_HEIGHT_MM
    segments = [(tuple(map(float, start)), (c1[0] + ux * over * sign, c1[1] + uy * over * sign)),
                (tuple(map(float, end)), (c2[0] + ux * over * sign, c2[1] + uy * over * sign)),
                (c1, c2)]
    dx, dy = c2[0] - c1[0], c2[1] - c1[1]
    length = math.hypot(dx, dy)
    if length > 0:
        dx, dy = dx / length, dy / length
        angle = math.radians(DIMENSION_ARROW_ANGLE_DEG)
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        for (px, py), (tx_, ty_) in ((c1, (-dx, -dy)), (c2, (dx, dy))):
            # The two strokes of an outward arrowhead at this end: the
            # tangent turned by +angle and by -angle (s flips the sine).
            for s in (1.0, -1.0):
                ax = tx_ * cos_a - ty_ * s * sin_a
                ay = tx_ * s * sin_a + ty_ * cos_a
                segments.append(((px, py), (px - ax * DIMENSION_ARROW_LENGTH_MM, py - ay * DIMENSION_ARROW_LENGTH_MM)))
    return segments


def dimension_label_pose(start: Point, end: Point, height: float, text_size: float, axis: str = "",
                         thickness: float = DIMENSION_TEXT_THICKNESS_MM) -> tuple:
    """@brief Where KiCad puts an aligned/orthogonal dimension's value: beside the crossbar middle, upright.

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param height Signed distance of the crossbar from the points, mm.
    @param text_size Text height, mm.
    @param axis "" aligned; "x" / "y" orthogonal.
    @param thickness Written text stroke thickness, mm (its clamped pen is
        part of the offset).
    @return ((x, y), angle_deg): the text centre and the KiCad angle of the
        text (counter-clockwise, kept upright: read left to right or bottom
        to top), as KiCad recomputes them on load for `text_position_mode 0`
        (outside) with `keep_text_aligned` (`PCB_DIM_ALIGNED::updateText`,
        which the orthogonal type also ends in): the crossbar middle moved
        by text size + pen perpendicular to the crossbar, towards -y (up the
        page) for any non-vertical crossbar and towards -x for a vertical
        one, WHATEVER the sign of `height`: a positive height on a rightward
        line puts the text between the crossbar and the measured points.
    @note Verified with kicad-cli 10.0 `fp upgrade`, which rewrites the
        gr_text position (2026-11-08): (0,0)->(4,0) height 1 -> (2, -0.15);
        (0,0)->(0,4) height 1 -> (-2.15, 2); (0,0)->(3,4) height 2 ->
        (0.82, 2.51); orthogonal (1,4)->(0,0) along Y height 2 -> (1.85, 2).
    """
    (c1, c2) = dimension_crossbar(start, end, height, axis)
    hx, hy = (c2[0] - c1[0]) / 2.0, (c2[1] - c1[1]) / 2.0
    # KiCad turns the half crossbar a quarter turn (RotatePoint, Y down:
    # +90 maps (x, y) to (y, -x), -90 to (-y, x)): +90 when it runs right,
    # -90 when it runs left, and for a vertical one by the sign of -y.
    if hx == 0.0:
        quarter = 1.0 if hy < 0 else -1.0
    else:
        quarter = 1.0 if hx > 0 else -1.0
    px, py = (hy, -hx) if quarter > 0 else (-hy, hx)
    distance = float(text_size) + dimension_text_pen(text_size, thickness)
    norm = math.hypot(px, py)
    if norm > 0.0:
        px, py = px / norm * distance, py / norm * distance
    centre = (c1[0] + hx + px, c1[1] + hy + py)
    angle = math.degrees(math.atan2(-(c2[1] - c1[1]), c2[0] - c1[0])) % 360.0
    if 90.0 < angle <= 270.0:
        angle = (angle + 180.0) % 360.0
    return (centre, angle)


#: Dimension types a drawing record's ``dtype`` may name, as KiCad's
#: `(type ...)` tokens. A record without ``dtype`` is the type written before
#: the field existed: aligned, or orthogonal when it carries ``axis``.
DIMENSION_TYPES = ("aligned", "orthogonal", "radial", "center", "leader")
#: Default distance, mm, from the rim point of a radial dimension to its
#: knee: KiCad's own default (`PCB_DIM_RADIAL` constructor: three arrow lengths).
DIMENSION_RADIAL_LEADER_MM = 3 * DIMENSION_ARROW_LENGTH_MM
#: Length, mm, of the horizontal shelf a radial or leader dimension draws
#: from its knee to the edge of its text box. A placement default of the
#: drawing (KiCad takes the text position from a click; this program
#: derives it), chosen as one arrowhead length so the shelf reads as part of
#: the arrow; not a measurement.
DIMENSION_SHELF_MM = DIMENSION_ARROW_LENGTH_MM
#: Text frame of a leader, record value -> KiCad's `text_frame` number
#: (`DIM_TEXT_BORDER`: NONE 0, RECTANGLE 1, CIRCLE 2).
LEADER_FRAMES = {"none": 0, "rect": 1, "circle": 2}
#: Height factor of KiCad's stroke-font text box: `EDA_TEXT::GetTextBox`
#: (KiCad 10 eda_text.cpp) adds ``KiROUND(extents.y * 0.17)`` («fudgeFactor»)
#: to the height of a stroke-font text.
_STROKE_TEXT_BOX_HEIGHT_FACTOR = 1.17
#: Pen widths, in effective text pens, that KiCad's stroke font adds to both
#: extents of a one-line text box (`FONT::StringBoundaryLimits`). Measured
#: with kicad-cli 10.0 `fp export svg` on leader frames (2026-11-08): the box
#: is exactly (size + 3 x pen) x 1.17 high for sizes 0.5-2.0 mm and pens
#: 0.05-0.25 x size, any text, and its width carries the same 3 x pen.
_STROKE_TEXT_BOX_PENS = 3.0
#: Width, in text sizes, that a non-empty stroke text box lacks against the
#: summed glyph advances (the spacing after the last glyph is not ink).
#: Same kicad-cli 10.0 measurement, 32 texts from «.» to «R 2.50 mm» at
#: sizes 1 and 2 mm, residue below 0.0001 mm; an empty text has no glyph and
#: no such spacing (its box is 3 x pen wide).
_STROKE_TEXT_BOX_TRAIL = 0.2


def _unit(dx: float, dy: float) -> Optional[Point]:
    """Unit vector of (dx, dy), None for a null vector."""
    length = math.hypot(dx, dy)
    if length <= 0.0:
        return None
    return (dx / length, dy / length)


def _arrow_strokes(tip: Point, direction: Point) -> list:
    """The two strokes of a KiCad arrowhead at `tip`, running from it along `direction`.

    Each stroke is `DIMENSION_ARROW_LENGTH_MM` long and turned by
    +-`DIMENSION_ARROW_ANGLE_DEG` from `direction` (pcb_dimension.cpp
    `drawAnArrow`).
    """
    unit = _unit(float(direction[0]), float(direction[1]))
    if unit is None:
        return []
    ux, uy = unit
    angle = math.radians(DIMENSION_ARROW_ANGLE_DEG)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    x, y = float(tip[0]), float(tip[1])
    strokes = []
    for s in (1.0, -1.0):
        # `direction` turned by +angle and by -angle (s flips the sine).
        ax = ux * cos_a - uy * s * sin_a
        ay = ux * s * sin_a + uy * cos_a
        strokes.append(((x, y), (x + ax * DIMENSION_ARROW_LENGTH_MM, y + ay * DIMENSION_ARROW_LENGTH_MM)))
    return strokes


def dimension_text_half_box(text: str, text_size: float,
                            thickness: float = DIMENSION_TEXT_THICKNESS_MM) -> Point:
    """@brief Half width and half height, mm, of the box KiCad gives a one-line dimension text.

    @param text The text as KiCad shows it.
    @param text_size Text height, mm.
    @param thickness Text stroke thickness, mm.
    @return (half width, half height) of `EDA_TEXT::GetTextBox` for a stroke
        font: width = size x advances / 21 - `_STROKE_TEXT_BOX_TRAIL` x size
        (that term only for a non-empty text) + `_STROKE_TEXT_BOX_PENS` x pen;
        height = (size + `_STROKE_TEXT_BOX_PENS` x pen) x
        `_STROKE_TEXT_BOX_HEIGHT_FACTOR`; pen = `thickness` clamped to
        `KICAD_PEN_CLAMP_RATIO` x size, as KiCad draws it.
    @note Matches kicad-cli 10.0's own frames within 0.0001 mm on the
        measured range (see the constants); the preview, the checks and the
        writer share it.
    """
    size = float(text_size)
    pen = dimension_text_pen(size, thickness)
    width = _STROKE_TEXT_BOX_PENS * pen
    if text:
        width += size * kicad_advance_units(text) / 21.0 - _STROKE_TEXT_BOX_TRAIL * size
    height = (size + _STROKE_TEXT_BOX_PENS * pen) * _STROKE_TEXT_BOX_HEIGHT_FACTOR
    return (max(width, 0.0) / 2.0, height / 2.0)


def dimension_text_pen(text_size: float, thickness: float = DIMENSION_TEXT_THICKNESS_MM) -> float:
    """@brief The pen KiCad draws a dimension text with, mm (`GetEffectiveTextPenWidth`).

    @param text_size Text height, mm.
    @param thickness Written stroke thickness, mm.
    @return `thickness` clamped to `KICAD_PEN_CLAMP_RATIO` x `text_size`.
    """
    return min(float(thickness), KICAD_PEN_CLAMP_RATIO * float(text_size))


def _shelf_sign(a: Point, b: Point) -> float:
    """+1 when the shelf from `b` runs right (b right of or level with a), -1 when it runs left."""
    return -1.0 if float(b[0]) - float(a[0]) < 0 else 1.0


def radial_dimension_text(centre: Point, rim: Point) -> str:
    """@brief The value a radial dimension shows: «R» and the radius in millimetres with two decimals.

    @param centre Circle centre, mm.
    @param rim A point on the circle, mm.
    @return «R 1.50 mm» style text (prefix «R » as KiCad's default radial
        dimension, units mm with suffix, precision 2).
    """
    return f"R {math.hypot(float(rim[0]) - float(centre[0]), float(rim[1]) - float(centre[1])):.2f} mm"


def radial_dimension_knee(centre: Point, rim: Point, leader_length: float) -> Point:
    """@brief The knee of a radial dimension: the rim point moved outwards by the leader length.

    @param centre Circle centre, mm.
    @param rim A point on the circle, mm.
    @param leader_length Distance from the rim point to the knee, mm.
    @return (x, y) mm (`PCB_DIM_RADIAL::GetKnee`); the rim point itself
        when centre and rim coincide.
    """
    unit = _unit(float(rim[0]) - float(centre[0]), float(rim[1]) - float(centre[1])) or (0.0, 0.0)
    return (float(rim[0]) + unit[0] * float(leader_length), float(rim[1]) + unit[1] * float(leader_length))


def radial_dimension_label_pose(centre: Point, rim: Point, leader_length: float, text_size: float) -> tuple:
    """@brief Where a radial dimension's value is written: beyond a horizontal shelf from the knee.

    @param centre Circle centre, mm.
    @param rim A point on the circle, mm.
    @param leader_length Distance from the rim point to the knee, mm.
    @param text_size Text height, mm.
    @return ((x, y), 0.0): the text centre, on the knee's horizontal line,
        `DIMENSION_SHELF_MM` plus the text box reach away from the knee on
        the side the radius points to (right when it is vertical); the text
        is horizontal (KiCad keeps a radial text aligned with the shelf).
    @note KiCad clips the shelf at the text box inflated by half a text
        height on each side (`PCB_DIM_RADIAL::updateGeometry`), so the shelf
        it draws is `DIMENSION_SHELF_MM` long.
    """
    kx, ky = radial_dimension_knee(centre, rim, leader_length)
    half_w, _half_h = dimension_text_half_box(radial_dimension_text(centre, rim), text_size)
    reach = half_w + float(text_size) / 2.0
    sign = _shelf_sign(centre, rim)
    return ((kx + sign * (DIMENSION_SHELF_MM + reach), ky), 0.0)


def radial_dimension_ink(centre: Point, rim: Point, leader_length: float, text_size: float) -> list:
    """@brief Every stroke KiCad draws for a radial dimension, mm.

    @param centre Circle centre, mm.
    @param rim A point on the circle, mm.
    @param leader_length Distance from the rim point to the knee, mm.
    @param text_size Text height, mm (fixes nothing here but is kept in the
        signature of every dimension ink for symmetry with the label pose).
    @return ((x0, y0), (x1, y1)) segments: the centre cross (two axis-aligned
        strokes of +-`DIMENSION_ARROW_LENGTH_MM`), the leader from the rim
        point to the knee, the shelf to the text box, and the arrowhead at
        the rim point pointing at the circle (`PCB_DIM_RADIAL::updateGeometry`).
    """
    cx, cy = float(centre[0]), float(centre[1])
    arm = DIMENSION_ARROW_LENGTH_MM
    knee = radial_dimension_knee(centre, rim, leader_length)
    rim = (float(rim[0]), float(rim[1]))
    sign = _shelf_sign(centre, rim)
    segments = [((cx, cy - arm), (cx, cy + arm)), ((cx - arm, cy), (cx + arm, cy))]
    if knee != rim:
        segments.append((rim, knee))
    segments.append((knee, (knee[0] + sign * DIMENSION_SHELF_MM, knee[1])))
    segments.extend(_arrow_strokes(rim, (rim[0] - cx, rim[1] - cy)))
    return segments


def center_dimension_ink(centre: Point, end: Point) -> list:
    """@brief The two strokes of a centre mark, mm.

    @param centre Marked centre, mm.
    @param end End of one arm, mm: the arm length and its direction.
    @return Two segments through the centre: centre -+ arm and centre -+ the
        arm turned a quarter turn (`PCB_DIM_CENTER::updateGeometry`). A
        centre mark has no text.
    """
    cx, cy = float(centre[0]), float(centre[1])
    ax, ay = float(end[0]) - cx, float(end[1]) - cy
    return [((cx - ax, cy - ay), (cx + ax, cy + ay)), ((cx - ay, cy + ax), (cx + ay, cy - ax))]


def _leader_reach(text: str, text_size: float, frame: str) -> float:
    """Horizontal distance, mm, from a leader text's centre to where KiCad clips its shelf."""
    half_w, _half_h = dimension_text_half_box(text, text_size)
    # KiCad inflates the text box by half a text size across
    # (`PCB_DIM_LEADER::updateGeometry`); a circle frame's radius is that
    # half width minus half the text pen.
    frame_half_w = half_w + float(text_size) / 2.0
    if frame == "circle":
        return frame_half_w - dimension_text_pen(text_size) / 2.0
    return frame_half_w


def leader_dimension_label_pose(tip: Point, elbow: Point, text: str, text_size: float,
                                frame: str = "none") -> tuple:
    """@brief Where a leader's text is written: beyond a horizontal shelf from the elbow.

    @param tip Arrow tip, mm.
    @param elbow Elbow of the leader, mm.
    @param text The free text of the leader ("" shows nothing).
    @param text_size Text height, mm.
    @param frame "none", "rect" or "circle" (`LEADER_FRAMES`).
    @return ((x, y), 0.0): the text centre on the elbow's horizontal line,
        `DIMENSION_SHELF_MM` plus the frame reach away from the elbow, on the
        side away from the tip (right when the leader is vertical); the text
        is horizontal.
    """
    sign = _shelf_sign(tip, elbow)
    reach = _leader_reach(text, text_size, frame)
    return ((float(elbow[0]) + sign * (DIMENSION_SHELF_MM + reach), float(elbow[1])), 0.0)


def leader_dimension_frame_circle(tip: Point, elbow: Point, text: str, text_size: float,
                                  frame: str = "none") -> Optional[tuple]:
    """@brief The circle KiCad draws around a leader's text, or None.

    @param tip Arrow tip, mm.
    @param elbow Elbow of the leader, mm.
    @param text The free text of the leader.
    @param text_size Text height, mm.
    @param frame "none", "rect" or "circle".
    @return ((cx, cy), radius) mm for a circle frame around a non-empty text
        (radius: half the inflated text box width minus half the text stroke,
        `PCB_DIM_LEADER::updateGeometry`); None otherwise.
    """
    if frame != "circle" or not text:
        return None
    centre, _angle = leader_dimension_label_pose(tip, elbow, text, text_size, frame)
    return (centre, _leader_reach(text, text_size, frame))


def leader_dimension_ink(tip: Point, elbow: Point, text: str, text_size: float, frame: str = "none") -> list:
    """@brief Every straight stroke KiCad draws for a leader, mm.

    @param tip Arrow tip, mm.
    @param elbow Elbow of the leader, mm.
    @param text The free text of the leader.
    @param text_size Text height, mm.
    @param frame "none", "rect" or "circle".
    @return Segments: tip to elbow, the arrowhead at the tip pointing at it,
        the shelf from the elbow to the text frame, and the four sides of a
        rectangle frame (the text box inflated by half a text size across
        and by two text pens up and down, `PCB_DIM_LEADER::updateGeometry`)
        around a non-empty text. A
        circle frame is not a segment: `leader_dimension_frame_circle` gives it.
    """
    tip = (float(tip[0]), float(tip[1]))
    elbow = (float(elbow[0]), float(elbow[1]))
    sign = _shelf_sign(tip, elbow)
    segments = [(tip, elbow)]
    segments.extend(_arrow_strokes(tip, (elbow[0] - tip[0], elbow[1] - tip[1])))
    segments.append((elbow, (elbow[0] + sign * DIMENSION_SHELF_MM, elbow[1])))
    if frame == "rect" and text:
        (x, y), _angle = leader_dimension_label_pose(tip, elbow, text, text_size, frame)
        half_w, half_h = dimension_text_half_box(text, text_size)
        hw, hh = half_w + float(text_size) / 2.0, half_h + 2.0 * dimension_text_pen(text_size)
        corners = [(x - hw, y - hh), (x + hw, y - hh), (x + hw, y + hh), (x - hw, y + hh)]
        segments.extend((corners[i], corners[(i + 1) % 4]) for i in range(4))
    return segments


@dataclass
class FpDimension(Movable):
    """@brief Aligned dimension of a footprint (KiCad `dimension (type aligned)`, allowed in footprints since 7).

    @param start First measured point, mm.
    @param end Second measured point, mm.
    @param height Signed distance of the dimension line from the measured
        points, mm (`dimension_offset_direction` gives the side; verified
        against KiCad 10's own render with kicad-cli, 2026-11-06).
    @param layer KiCad layer of the dimension.
    @param width Line thickness, mm.
    @param text_size Height of the value text, mm.
    @param axis "" for an aligned dimension; "x" or "y" for an orthogonal
        one (`type orthogonal`, `orientation` 0 or 1) that measures |dX| or
        |dY| between the points, as a linear measure of the ruler does.
    @param dtype "" (default) for the aligned/orthogonal dimension chosen by
        `axis`, written exactly as before the field existed; "radial"
        (`start` = circle centre, `end` = a rim point), "center" (`start` =
        centre, `end` = end of one arm) or "leader" (`start` = arrow tip,
        `end` = elbow). "aligned" and "orthogonal" are accepted as synonyms
        of "" with the matching `axis`. `height` and `axis` apply only to
        aligned/orthogonal.
    @param leader_length Radial only: distance, mm, from the rim point to the knee.
    @param text Leader only: the free text shown ("" shows nothing).
    @param frame Leader only: "none", "rect" or "circle" (`LEADER_FRAMES`).
    """

    start: Point
    end: Point
    height: float
    layer: str
    width: float = USER_DIMENSION_WIDTH_MM
    text_size: float = USER_DIMENSION_TEXT_MM
    axis: str = ""
    dtype: str = ""
    leader_length: float = DIMENSION_RADIAL_LEADER_MM
    text: str = ""
    frame: str = "none"

    #: The height, the leader length and the label pose are relative to the
    #: two points (the label is recomputed from them), so only they move.
    _POINT_FIELDS = ("start", "end")

    def kind(self) -> str:
        """@brief The KiCad dimension type this item writes.

        @return One of `DIMENSION_TYPES`: "orthogonal" for a legacy item
            with an axis, "aligned" for one without, else `dtype`.
        """
        if self.dtype in ("", "aligned", "orthogonal"):
            return "orthogonal" if self.axis else "aligned"
        return self.dtype

    def ink_segments(self) -> list:
        """@brief Every straight stroke KiCad draws for this dimension, mm.

        @return The segments of the type's one geometry function
            (`dimension_ink_segments`, `radial_dimension_ink`,
            `center_dimension_ink`, `leader_dimension_ink`); a leader's
            circle frame comes from `frame_circle`.
        """
        kind = self.kind()
        start, end = tuple(self.start), tuple(self.end)
        if kind == "radial":
            return radial_dimension_ink(start, end, self.leader_length, self.text_size)
        if kind == "center":
            return center_dimension_ink(start, end)
        if kind == "leader":
            return leader_dimension_ink(start, end, self.text, self.text_size, self.frame)
        return dimension_ink_segments(start, end, self.height, self.axis)

    def frame_circle(self) -> Optional[tuple]:
        """@brief The circle around a leader's text, ((cx, cy), radius) mm, or None.

        @return `leader_dimension_frame_circle` for a leader; None for every other type.
        """
        if self.kind() != "leader":
            return None
        return leader_dimension_frame_circle(tuple(self.start), tuple(self.end), self.text,
                                             self.text_size, self.frame)

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this dimension to a KiCad S-expression.

        @return The `dimension` node: type (aligned, or orthogonal with its
            orientation), layer, uuid, pts, height, the value as gr_text
            placed as `dimension_label_pose` (KiCad recomputes it on load
            anyway), a millimetre format with two decimals and KiCad's
            default style (text outside the line, arrows and extension
            overshoot from the shared constants). Radial, centre and leader
            dimensions follow KiCad 10's writer
            (`PCB_IO_KICAD_SEXPR::format(PCB_DIMENSION_BASE*)`): pts,
            leader_length (radial), format (none for a centre mark), style,
            then the gr_text (none for a centre mark). On a back layer the
            value text is mirrored (`mirrored_justify`: ``(justify mirror)``).
        @throws ValueError For coincident points (no direction to draw), an
            unknown axis, type or leader frame.
        """
        if tuple(self.start) == tuple(self.end):
            raise ValueError(tx("Una quota richiede due punti distinti."))
        if self.dtype not in ("",) + DIMENSION_TYPES:
            raise ValueError(tx("Tipo di quota non valido: {dtype}", dtype=self.dtype))
        if self.dtype in ("radial", "center", "leader"):
            return self._typed_sexpr()
        if self.axis not in ("", "x", "y") or (self.dtype == "aligned" and self.axis) \
                or (self.dtype == "orthogonal" and not self.axis):
            raise ValueError(tx("Asse della quota non valido: {axis}", axis=self.axis))
        (tx_, ty_), angle = dimension_label_pose(self.start, self.end, self.height, self.text_size, self.axis)
        node = sx("dimension", sx("type", Symbol("orthogonal" if self.axis else "aligned")),
                  sx("layer", self.layer), sx("uuid", _uuid()))
        node.add(sx("pts", sx("xy", *self.start), sx("xy", *self.end)))
        node.add(sx("height", self.height))
        if self.axis:
            # KiCad: orientation 0 measures along X (horizontal line), 1 along Y.
            node.add(sx("orientation", 0 if self.axis == "x" else 1))
        text = sx("gr_text", dimension_text(self.start, self.end, self.axis))
        text.add(_at_node((round(tx_, 4), round(ty_, 4)), round(angle, 2)))
        text.add(sx("layer", self.layer))
        text.add(sx("uuid", _uuid()))
        text.add(_text_effects(self.text_size, DIMENSION_TEXT_THICKNESS_MM,
                               mirrored_justify(self.layer)))
        node.add(text)
        node.add(sx("format", sx("units", 2), sx("units_format", 1), sx("precision", 2)))
        node.add(sx("style", sx("thickness", self.width), sx("arrow_length", DIMENSION_ARROW_LENGTH_MM),
                    sx("text_position_mode", 0), sx("extension_height", DIMENSION_EXTENSION_HEIGHT_MM),
                    sx("extension_offset", 0), Symbol("keep_text_aligned")))
        return node

    def _typed_sexpr(self) -> SExpr:
        """The `dimension` node of a radial, centre or leader dimension, in KiCad 10's own order."""
        kind = self.dtype
        if kind == "radial" and not (math.isfinite(float(self.leader_length)) and float(self.leader_length) > 0):
            raise ValueError(tx("Lunghezza del richiamo della quota non valida."))
        if kind == "leader" and self.frame not in LEADER_FRAMES:
            raise ValueError(tx("Cornice del richiamo non valida: {frame}", frame=self.frame))
        start, end = tuple(self.start), tuple(self.end)
        node = sx("dimension", sx("type", Symbol(kind)), sx("layer", self.layer), sx("uuid", _uuid()))
        node.add(sx("pts", sx("xy", *start), sx("xy", *end)))
        if kind == "radial":
            node.add(sx("leader_length", self.leader_length))
        if kind == "radial":
            # Prefix «R », millimetres with the unit suffix: KiCad shows «R 1.50 mm».
            node.add(sx("format", sx("prefix", "R "), sx("suffix", ""), sx("units", 2),
                        sx("units_format", 1), sx("precision", 2)))
        elif kind == "leader":
            # The leader's text is KiCad's override value, shown without units.
            node.add(sx("format", sx("prefix", ""), sx("suffix", ""), sx("units", 2),
                        sx("units_format", 0), sx("precision", 2), sx("override_value", self.text)))
        style = sx("style", sx("thickness", self.width), sx("arrow_length", DIMENSION_ARROW_LENGTH_MM),
                   sx("text_position_mode", 0))
        if kind == "leader":
            style.add(sx("text_frame", LEADER_FRAMES[self.frame]))
        style.add(sx("extension_offset", 0))
        if kind == "radial":
            style.add(sx("keep_text_aligned", YES))
        node.add(style)
        if kind == "center":
            # A centre mark has no text (KiCad writes no format and no gr_text).
            return node
        if kind == "radial":
            (tx_, ty_), angle = radial_dimension_label_pose(start, end, self.leader_length, self.text_size)
            shown = radial_dimension_text(start, end)
        else:
            (tx_, ty_), angle = leader_dimension_label_pose(start, end, self.text, self.text_size, self.frame)
            shown = self.text
        text = sx("gr_text", shown)
        text.add(_at_node((round(tx_, 4), round(ty_, 4)), round(angle, 2)))
        text.add(sx("layer", self.layer))
        text.add(sx("uuid", _uuid()))
        text.add(_text_effects(self.text_size, DIMENSION_TEXT_THICKNESS_MM,
                               mirrored_justify(self.layer)))
        node.add(text)
        return node


def bezier_point(control: Sequence[Point], t: float) -> Point:
    """@brief A point of a cubic Bezier curve.

    @param control The four control points (start, c1, c2, end), mm.
    @param t Curve parameter, 0 at the start, 1 at the end.
    @return (x, y) mm.
    """
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = ((float(x), float(y)) for x, y in control)
    u = 1.0 - t
    a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
    return (a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3)


def bezier_points(control: Sequence[Point], segments: int) -> list:
    """@brief Points along a cubic Bezier curve at evenly spaced parameters.

    @param control The four control points, mm.
    @param segments Number of segments (at least 1).
    @return segments + 1 points from the start to the end.
    """
    count = max(1, int(segments))
    return [bezier_point(control, i / count) for i in range(count + 1)]


def bezier_bounds(control: Sequence[Point]) -> Tuple[float, float, float, float]:
    """@brief Exact axis-aligned bounding box, mm, of a cubic Bezier curve.

    @param control The four control points, mm.
    @return (x_min, y_min, x_max, y_max) of the drawn curve: its ends plus
        the points where dx/dt or dy/dt vanishes inside (0, 1), not the
        control polygon (which only bounds it from outside).
    """
    pts = [(float(x), float(y)) for x, y in control]
    params = [0.0, 1.0]
    for axis in (0, 1):
        p0, p1, p2, p3 = (p[axis] for p in pts)
        # dB/dt / 3 = A t^2 + B t + C with a = p1 - p0, b = p2 - p1, c = p3 - p2.
        a, b, c = p1 - p0, p2 - p1, p3 - p2
        qa, qb, qc = a - 2 * b + c, 2 * (b - a), a
        if abs(qa) < 1e-12:
            if abs(qb) > 1e-12:
                params.append(-qc / qb)
        else:
            disc = qb * qb - 4 * qa * qc
            if disc >= 0:
                root = math.sqrt(disc)
                params.extend(((-qb + root) / (2 * qa), (-qb - root) / (2 * qa)))
    points = [bezier_point(pts, t) for t in params if 0.0 <= t <= 1.0]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class FpCurve(Movable):
    """@brief Cubic Bezier curve on a footprint layer (fp_curve).

    @param points The four control points in order: start, first control,
        second control, end, mm (KiCad's `pts` of a BEZIER shape).
    """

    points: Sequence[Point]
    layer: str
    width: float = 0.12

    _POINT_LIST_FIELDS = ("points",)

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this curve to a KiCad S-expression.

        @return The `fp_curve` node with its four `pts`, stroke, layer and a
            fresh uuid, as KiCad 10 writes a footprint BEZIER shape (no fill).
        @throws ValueError Without exactly four control points.
        """
        if len(self.points) != 4:
            raise ValueError(tx("Una curva di Bézier richiede quattro punti."))
        node = sx("fp_curve", sx("pts", *(sx("xy", x, y) for x, y in self.points)))
        node.add(_stroke_node(self.width))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        return node


def textbox_margin(width: float, size: float) -> float:
    """@brief KiCad's default inner margin of a text box, mm.

    @param width Border stroke width, mm.
    @param size Text height, mm.
    @return Half the border stroke plus 0.75 text heights, rounded to 0.1 um
        (`PCB_TEXTBOX::GetLegacyTextMargin`, the default of a new text box).
    """
    return round(float(width) / 2.0 + float(size) * 0.75, 4) + 0.0


@dataclass
class FpTextBox(Movable):
    """@brief Text box on a footprint layer (fp_text_box): a rectangle with a text inside.

    @param start One corner of the box, mm.
    @param end The opposite corner, mm.
    @param text The text (may hold newlines: a KiCad text box is multi-line).
    @param layer KiCad layer.
    @param size Text height, mm.
    @param thickness Text stroke thickness, mm.
    @param width Border stroke width, mm.
    @param border True draws the rectangle's border, False only the text.
    @param angle 0 or 90, degrees counter-clockwise: the text's angle;
        written as ``(angle 90)`` only when non-zero, as KiCad does.
    """

    start: Point
    end: Point
    text: str
    layer: str
    size: float = 1.0
    thickness: float = 0.15
    width: float = 0.1
    border: bool = True
    angle: float = 0

    _POINT_FIELDS = ("start", "end")

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this text box to a KiCad S-expression.

        @return The `fp_text_box` node in KiCad 10's order
            (`PCB_IO_KICAD_SEXPR::format(PCB_TEXTBOX*)`): text, start, end,
            margins (`textbox_margin` on the four sides), optional angle,
            layer, uuid, effects (text justified left and top inside the
            box; ``(justify left top mirror)`` on a back layer,
            `mirrored_justify`), border, stroke, knockout no.
        """
        margin = textbox_margin(self.width, self.size)
        node = sx("fp_text_box", self.text, sx("start", *self.start), sx("end", *self.end))
        node.add(sx("margins", margin, margin, margin, margin))
        if self.angle:
            node.add(sx("angle", self.angle))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        node.add(_text_effects(self.size, self.thickness, mirrored_justify(self.layer, ("left", "top"))))
        node.add(sx("border", bare(bool(self.border))))
        node.add(_stroke_node(self.width))
        node.add(sx("knockout", bare(False)))
        return node


@dataclass
class FpArc(Movable):
    """@brief Graphic circular arc on a footprint layer, through three points.

    Graphic arc (fp_arc): start, mid point and end, the way KiCad writes it.
    """

    start: Point
    mid: Point
    end: Point
    layer: str
    width: float = 0.12

    _POINT_FIELDS = ("start", "mid", "end")

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this arc graphic to a KiCad S-expression.

        @return The `fp_arc` node with start, mid, end, stroke, layer and a fresh uuid.
        """
        node = sx("fp_arc", sx("start", *self.start), sx("mid", *self.mid),
                  sx("end", *self.end))
        node.add(_stroke_node(self.width))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        return node


@dataclass
class FpText(Movable):
    """@brief Graphic text item on a footprint layer.

    Graphic text (used for extra references, not the Reference/Value properties).

    @param justify KiCad justification words written as
        ``(justify <words>)`` inside ``effects`` (for example
        ``("left", "bottom")``: `at` is then the bottom-left corner of the
        text box); None (default) writes no justify node, so KiCad centres
        the text on `at`, and the output stays byte-identical to the one
        written before this option existed.
    @param angle Text rotation, degrees counter-clockwise as KiCad counts
        them (90 reads bottom-to-top); written as the third value of
        ``(at x y angle)`` only when non-zero, so a text without rotation
        is written byte-identical to the output before this option existed.
    """

    kind: str  # "user" | "reference" | "value"
    text: str
    at: Point
    layer: str
    size: float = 1.0
    thickness: float = 0.15
    justify: Optional[Tuple[str, ...]] = None
    angle: float = 0

    _POINT_FIELDS = ("at",)

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this text graphic to a KiCad S-expression.

        @return The `fp_text` node with kind, text, position (with the angle
            when non-zero), layer, a fresh uuid and the font effects (size,
            thickness, optional justify). On a back layer «mirror» is added
            to the justify words (`mirrored_justify`), as KiCad writes a
            text it created there; a front text is written as before.
        """
        node = sx("fp_text", Symbol(self.kind), self.text)
        node.add(_at_node(self.at, self.angle))
        node.add(sx("layer", self.layer))
        node.add(sx("uuid", _uuid()))
        node.add(_text_effects(self.size, self.thickness, mirrored_justify(self.layer, self.justify)))
        return node


#: Copper layer sets a keepout zone may name, in KiCad's order: the front,
#: the back, or both outer layers (written ``(layers "F.Cu" "B.Cu")``).
ZONE_LAYER_CHOICES = (("F.Cu",), ("B.Cu",), ("F.Cu", "B.Cu"))
#: What a keepout zone may forbid, in the order KiCad writes them inside
#: ``(keepout ...)``: tracks, vias, pads, copper pours (``copperpour``) and
#: footprints. A record flag True means ``not_allowed``.
ZONE_KEEPOUT_FLAGS = ("tracks", "vias", "pads", "copperpour", "footprints")
#: KiCad 10's defaults of a new rule area: the `ZONE_SETTINGS` constructor
#: (pcbnew/zone_settings.cpp, branch 10.0, read 2026-11-09) sets
#: SetDoNotAllowTracks(true), SetDoNotAllowVias(true), SetDoNotAllowPads(true),
#: SetDoNotAllowZoneFills(false), SetDoNotAllowFootprints(false), and the
#: rule-area tool starts from those board defaults (zone_create_helper.cpp).
ZONE_KEEPOUT_DEFAULTS = {"tracks": True, "vias": True, "pads": True, "copperpour": False, "footprints": False}
#: Border hatch pitch, mm, and its style: KiCad 10's defaults
#: (ZONE_BORDER_HATCH_DIST_MM 0.5, DIAGONAL_EDGE written «edge», pcbnew/zones.h).
ZONE_HATCH_PITCH_MM = 0.5
#: Minimum fill thickness, mm (ZONE_THICKNESS_MM 0.25, pcbnew/zones.h).
ZONE_MIN_THICKNESS_MM = 0.25
#: Thermal relief gap and spoke width, mm (ZONE_THERMAL_RELIEF_GAP_MM and
#: ZONE_THERMAL_RELIEF_COPPER_WIDTH_MM, 0.5 each, pcbnew/zones.h).
ZONE_THERMAL_MM = 0.5


@dataclass
class FpZone(Movable):
    """@brief Keepout zone (KiCad rule area) of a footprint: a closed polygon on copper layers.

    @param points The corners in order, mm; the last side closes back to the
        first corner, which is not repeated (as KiCad writes `pts`).
    @param layers One of `ZONE_LAYER_CHOICES`.
    @param keepout {flag: True for not allowed} over `ZONE_KEEPOUT_FLAGS`; a
        missing flag takes `ZONE_KEEPOUT_DEFAULTS`.
    @note A zone is neither ink nor body: it has no `layer` attribute, so the
        silkscreen, courtyard and envelope rules, which read one, skip it.
    """

    points: Sequence[Point]
    layers: Sequence[str]
    keepout: dict = field(default_factory=lambda: dict(ZONE_KEEPOUT_DEFAULTS))

    _POINT_LIST_FIELDS = ("points",)

    def forbids(self, flag: str) -> bool:
        """@brief Whether the zone forbids `flag` (one of `ZONE_KEEPOUT_FLAGS`).

        @param flag Keepout flag name.
        @return The zone's flag, or its KiCad default when not set.
        """
        return bool(self.keepout.get(flag, ZONE_KEEPOUT_DEFAULTS[flag]))

    def to_sexpr(self) -> SExpr:
        """@brief Serialize this keepout zone to a KiCad S-expression.

        @return The `zone` node in the form of KiCad 10's own library
            (Connector_PCBEdge.pretty/SODIMM-200_1.8V_Card_edge.kicad_mod for
            two layers, Button_Switch_SMD.pretty/SW_SPST_SKQG_WithoutStem
            .kicad_mod for one): ``layer`` or ``layers``, uuid, hatch edge,
            connect_pads clearance 0, min_thickness, keepout flags, placement
            disabled, fill thermal values, polygon pts. The numbers are KiCad
            10's zone defaults (`ZONE_HATCH_PITCH_MM`, `ZONE_MIN_THICKNESS_MM`,
            `ZONE_THERMAL_MM`).
        @throws ValueError With fewer than three corners, a layer set not in
            `ZONE_LAYER_CHOICES` or an unknown keepout flag.
        """
        if len(self.points) < 3:
            raise ValueError(tx("Una zona di esclusione richiede almeno tre punti."))
        layers = tuple(self.layers)
        if layers not in ZONE_LAYER_CHOICES:
            raise ValueError(tx("Layer della zona di esclusione non validi: {layers}", layers=", ".join(layers)))
        unknown = sorted(set(self.keepout) - set(ZONE_KEEPOUT_FLAGS))
        if unknown:
            raise ValueError(tx("Divieto della zona di esclusione sconosciuto: {flags}", flags=", ".join(unknown)))
        node = sx("zone", sx("layer", layers[0]) if len(layers) == 1 else sx("layers", *layers))
        node.add(sx("uuid", _uuid()))
        node.add(sx("hatch", Symbol("edge"), ZONE_HATCH_PITCH_MM))
        node.add(sx("connect_pads", sx("clearance", 0)))
        node.add(sx("min_thickness", ZONE_MIN_THICKNESS_MM))
        node.add(sx("keepout", *(sx(flag, Symbol("not_allowed" if self.forbids(flag) else "allowed"))
                                  for flag in ZONE_KEEPOUT_FLAGS)))
        node.add(sx("placement", sx("enabled", bare(False)), sx("sheetname", "")))
        node.add(sx("fill", sx("thermal_gap", ZONE_THERMAL_MM), sx("thermal_bridge_width", ZONE_THERMAL_MM),
                    sx("island_removal_mode", 0)))
        node.add(sx("polygon", sx("pts", *(sx("xy", x, y) for x, y in self.points))))
        return node


#: Largest and smallest height of the ``${REFERENCE}`` text on F.Fab, mm.
#: 1.0 mm is the KLC default for fabrication text (and what the castellated
#: generator always wrote); 0.5 mm is the floor the text is reduced to so it
#: stays legible on parts whose body is too small for 1.0 mm.
FAB_REFERENCE_MAX_MM = 1.0
FAB_REFERENCE_MIN_MM = 0.5
#: Share of the fabrication outline's smaller side the text may fill.
FAB_REFERENCE_FILL = 0.8


def fab_reference_text(center: Point, outline_size: Optional[Point] = None) -> "FpText":
    """@brief Build the ``${REFERENCE}`` text that KLC F5.2 asks for on F.Fab.

    @param center Anchor (text centre) in footprint mm: the centre of the
        fabrication outline, or of the pad field when there is none.
    @param outline_size (width, height) mm of that outline; None keeps the
        full FAB_REFERENCE_MAX_MM height.
    @return User text on F.Fab with height min(MAX, max(MIN, FILL x smaller
        side)) and stroke 15 % of the height (KLC thickness ratio).
    @throws ValueError When `center` is not finite or lies beyond
        KICAD_COORD_LIMIT_MM (KiCad cannot represent it). The tighter
        TEXT_POSITION_LIMIT_MM bounds the texts the USER moves, not generated
        geometry: a package far from the origin must still build.
    @note The silkscreen Reference is hidden under a mounted part; the F.Fab
        copy stays readable in assembly drawings, so every generator emits it.
    """
    x, y = (float(center[0]), float(center[1]))
    if not (math.isfinite(x) and math.isfinite(y)) or max(abs(x), abs(y)) > KICAD_COORD_LIMIT_MM:
        raise ValueError(f"fabrication reference: invalid position {center!r}")
    size = FAB_REFERENCE_MAX_MM
    if outline_size is not None:
        side = min(abs(float(outline_size[0])), abs(float(outline_size[1])))
        if math.isfinite(side):
            size = min(FAB_REFERENCE_MAX_MM, max(FAB_REFERENCE_MIN_MM, round(side * FAB_REFERENCE_FILL, 2)))
    return FpText(kind="user", text="${REFERENCE}", at=(x + 0.0, y + 0.0), layer="F.Fab",
                  size=size, thickness=round(size * 0.15, 4))


#: Visible footprint texts whose position the user may choose (the KiCad
#: properties drawn on the board), in the order they are written.
TEXT_KEYS = ("Reference", "Value")
#: Fallback positions for a footprint with no geometry at all (no pad and no
#: outline, see default_text_positions): the fixed places every footprint
#: used before decision D1 (user, 2026-10-14). A footprint with geometry
#: gets its texts above and below its envelope instead.
DEFAULT_TEXT_POSITIONS = {"Reference": (0.0, -2.0), "Value": (0.0, 2.0)}
#: Grid the default text anchors are snapped to, mm: the 2D preview's
#: default drawing grid (1 mm main step / fine divisor 10), anchored like it
#: on the first numbered pad, so a default text sits on a node the user can
#: also drag it back to.
TEXT_GRID_MM = 0.1
#: Layers whose graphics make up the footprint envelope for the default text
#: positions, with the pads: courtyard (keep-out), fabrication outline (body)
#: and silkscreen (pin-1 marker, outline pieces), so the texts clear them all.
TEXT_ENVELOPE_LAYERS = ("F.CrtYd", "F.Fab", "F.SilkS")
#: Bound of a chosen coordinate, mm: nothing on a footprint is farther.
TEXT_POSITION_LIMIT_MM = 500.0


def validate_text_positions(raw) -> dict:
    """@brief Keep the well-formed entries of a saved {key: [x, y]} mapping of text positions.

    @param raw Whatever the project file holds under `footprint_texts`.
    @return {key: (x, y)} for the keys of `TEXT_KEYS` whose value is a pair
        of finite numbers within `TEXT_POSITION_LIMIT_MM`; anything else is
        left out, like a malformed pad override.
    """
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key, value in raw.items():
        if key not in TEXT_KEYS or not isinstance(value, (list, tuple)) or len(value) != 2:
            continue
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                   and abs(v) <= TEXT_POSITION_LIMIT_MM for v in value):
            continue
        result[key] = (round(float(value[0]), 4), round(float(value[1]), 4))
    return result


#: Layers a user drawing of the footprint preview may live on: printed
#: silkscreen and assembly documentation of both sides, free comments and
#: user drawings, the drawable layers of `footprint_layers.LAYERS` in table
#: order. Copper and courtyard are deliberately excluded: they carry
#: electrical and DRC meaning the preview must not let a free sketch change
#: (a keepout ``zone`` names copper layers in its own ``layers`` field).
USER_DRAW_LAYERS = tuple(entry.name for entry in drawable_layers())
#: Drawing kinds a record may declare, with the exact point count each needs
#: (0 means "at least `USER_DRAW_MIN_POINTS`"). A "curve" is a cubic Bezier
#: (start, c1, c2, end); a "textbox" is two opposite corners; a "zone" is a
#: keepout polygon on copper layers.
USER_DRAW_KINDS = {"line": 0, "polygon": 0, "rectangle": 2, "circle": 2, "arc": 3, "text": 1,
                   "dimension": 2, "curve": 4, "textbox": 2, "zone": 0}
#: Default distance, mm, of the dimension line from the measured points when
#: a measure is exported as a dimension (the tool itself takes it from the
#: third click): a placement default of the drawing, not a measurement.
USER_DIMENSION_OFFSET_MM = 1.0
#: Fewest points of the open-ended kinds: a line is two points, a closed
#: polygon or zone three (its last side returns to the first point, not stored).
USER_DRAW_MIN_POINTS = {"line": 2, "polygon": 3, "zone": 3}
#: Kinds whose record may carry ``fill: true`` (written as KiCad's
#: ``(fill yes)``); absent means an outline, as every record saved before
#: 2026-11-06, so those files stay byte-identical.
USER_DRAW_FILLABLE = ("polygon", "rectangle", "circle")
#: Stroke width, mm, of a user drawing record saved without ``width`` (KiCad's
#: default silkscreen line). Kept under this name for the records and callers
#: written before the per-layer table; a NEW drawing takes its layer's
#: default from `user_draw_width`.
USER_DRAW_WIDTH_MM = 0.12


def user_draw_width(layer_name: str) -> float:
    """@brief Default stroke width, mm, of a new user drawing on a layer.

    @param layer_name KiCad layer name («F.Fab»).
    @return The layer's default from `footprint_layers.LAYERS`: 0.12 mm on
        F.SilkS (KLC F5.1), 0.10 mm on F.Fab (KLC F5.2) and on the user
        layers (KiCad's «Other layers» default); the silkscreen width for a
        layer not in the table.
    """
    return default_width(layer_name)
#: Default text height of a user text, mm (KiCad's footprint text default).
USER_DRAW_TEXT_MM = 1.0
#: Value of a text record's ``anchor`` field when its point is the
#: BOTTOM-LEFT corner of the text (user, 2026-10-14): left edge and baseline
#: (descenders below, as KiCad); the text grows right and up from it and the
#: .kicad_mod writes ``(justify left bottom)``. A
#: text record without the field is a record saved before that date, whose
#: point is the CENTRE of the text (KiCad's default justification).
USER_TEXT_ANCHOR = "left_bottom"
#: KiCad justification written for a text record anchored at `USER_TEXT_ANCHOR`.
USER_TEXT_JUSTIFY = ("left", "bottom")
#: Angles, degrees, a text record's optional ``angle`` field may hold: a
#: text is horizontal or turned a quarter turn to read bottom-to-top, as the
#: symbol editor's texts (rotation taken modulo 180; KiCad's "keep upright"
#: shows 180/270 as 0/90 anyway, plan decision C-M2). No field means 0.
USER_TEXT_ANGLES = (0, 90)
#: Field of the saved Reference/Value position mapping (``footprint_texts``
#: of the project, ``texts`` of the footprint recovery file) that marks its
#: points as BOTTOM-LEFT anchors (value `USER_TEXT_ANCHOR`, user,
#: 2026-10-16). A mapping without it was saved before that date and holds
#: the CENTRE of each text; it is converted once on load
#: (`migrate_centred_positions`). `validate_text_positions` ignores the
#: field, so a program older than the mark still reads the mapping.
TEXT_POSITIONS_ANCHOR_FIELD = "anchor"


#: Largest coordinate KiCad can hold, mm: its internal unit is the
#: nanometre stored in a signed 32-bit integer, so +-2147483647 nm. A point
#: (or an arc centre KiCad derives) beyond it cannot be represented at all.
KICAD_COORD_LIMIT_MM = 2147.483647


def require_kicad_reach(reach_mm: float, number: Optional[str] = None) -> None:
    """@brief Refuse geometry that reaches beyond the coordinates KiCad can represent.

    @param reach_mm Largest |x| or |y|, mm, the geometry reaches: a pad's
        centre plus its half extent, or a whole footprint's envelope
        (courtyard included).
    @param number Pad number when `reach_mm` is one pad's reach; None when it
        is the footprint's envelope.
    @throws ValueError When `reach_mm` is not finite or exceeds
        KICAD_COORD_LIMIT_MM: KiCad would not refuse the file, it would
        silently saturate the coordinate and move the copper (review
        2026-10-29, G3).
    @note Shared by the explicit-pad model (`PinSpec.validate`) and the
        parametric generators (pin header, castellated module), so every
        path refuses with the same bound and the same wording.
    """
    reach = float(reach_mm)
    if math.isfinite(reach) and reach <= KICAD_COORD_LIMIT_MM:
        return
    if number is not None:
        raise ValueError(tx("Il pad {number} arriva a {reach:.1f} mm dall'origine, oltre i ±{limit:.0f} mm "
                            "che KiCad sa rappresentare.",
                            number=number, reach=reach, limit=KICAD_COORD_LIMIT_MM))
    raise ValueError(tx("Il footprint arriva a {reach:.1f} mm dall'origine, oltre i ±{limit:.0f} mm "
                        "che KiCad sa rappresentare.", reach=reach, limit=KICAD_COORD_LIMIT_MM))


def _arc_centre(start: Point, mid: Point, end: Point) -> Optional[Point]:
    """@brief Centre, mm, of the circle through three points, or None when they are collinear.

    @param start First point of the arc, mm.
    @param mid Point the arc passes through, mm.
    @param end Last point of the arc, mm.
    @return (x, y) of the circumcentre in mm; None when the determinant of
        the three points is exactly zero (no circle passes through them).
    """
    (ax, ay), (bx, by), (cx, cy) = start, mid, end
    det = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if det == 0.0:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / det
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / det
    return ux, uy


def _arc_circumradius(start: Point, mid: Point, end: Point) -> Optional[float]:
    """@brief Radius, mm, of the circle through three points, or None when they are collinear.

    @param start First point of the arc, mm.
    @param mid Point the arc passes through, mm.
    @param end Last point of the arc, mm.
    @return The circumradius in mm; None when no circle passes through them.
    """
    centre = _arc_centre(start, mid, end)
    if centre is None:
        return None
    return math.hypot(start[0] - centre[0], start[1] - centre[1])


def arc_centre_representable(start: Point, mid: Point, end: Point) -> bool:
    """@brief Tell whether KiCad can hold the centre of the arc through three points.

    @param start First point of the arc, mm.
    @param mid Point the arc passes through, mm.
    @param end Last point of the arc, mm.
    @return True when the circumcentre exists (non-zero determinant) and both
        its coordinates are within `KICAD_COORD_LIMIT_MM`.
    @note This is the file format's own limit, not a plausibility bound: a
        very flat but real arc (0.1 mm of bow over a 20 mm chord, radius
        about 500 mm) is kept; collinear points, and nearly collinear ones
        whose centre lands outside KiCad's coordinate range, are refused.
    """
    centre = _arc_centre(start, mid, end)
    return centre is not None and all(
        math.isfinite(v) and abs(v) <= KICAD_COORD_LIMIT_MM for v in centre)


#: Coordinate resolution, mm, of a stored drawing point (4 decimals): the
#: one value of `vertex_edit.STORED_POINT_RESOLUTION_MM`.
_STORED_POINT_RESOLUTION_MM = STORED_POINT_RESOLUTION_MM


def _polygon_has_area(points) -> bool:
    """Whether polygon vertices enclose an area: the ONE shared rule, `draw_constraints.polygon_has_area`.

    Some vertex must lie farther than one stored rounding unit from the line
    through the two vertices farthest apart. A bow tie has area by this rule
    (KiCad accepts self-intersecting outlines). The symbol editor applies the
    same function, so both tabs refuse exactly the same polygons.
    """
    return polygon_has_area([(float(p[0]), float(p[1])) for p in points],
                            resolution=_STORED_POINT_RESOLUTION_MM)


def collapse_repeated_points(points, closed: bool) -> list:
    """@brief Drop every vertex equal to the one before it, as stored at `_STORED_POINT_RESOLUTION_MM`.

    @param points Vertices (x, y), mm, in drawing order; each keeps its own
        type (tuple or list) in the result.
    @param closed True for a polygon or zone, whose last side returns to the
        first vertex: a last vertex equal to the first is dropped too. False
        for an open polyline, whose ends may coincide (a closed outline
        drawn as a line).
    @return The vertices without consecutive repeats. Two vertices are equal
        when they round to the same stored coordinates (4 decimals), the
        resolution every saved record has: `vertex_edit.stored_key`, the
        same rule as `vertex_edit.same_point`.
    @note A repeated vertex draws nothing but a zero-length segment, which
        KiCad would write as a degenerate fp_line or polygon side. Records
        are cleaned by DROPPING the repeat, not refused, so a file saved by
        an older version with such a vertex keeps the drawing; a record left
        with too few vertices is then dropped by the count rule.
    """
    key = stored_key
    result = []
    for point in points:
        if not result or key(point) != key(result[-1]):
            result.append(point)
    while closed and len(result) > 1 and key(result[-1]) == key(result[0]):
        result.pop()
    return result


def _grid_units(point) -> Tuple[int, int]:
    """A point on the stored 1e-4 mm grid as two integers (`vertex_edit.stored_key`), so the crossing tests are exact."""
    return stored_key(point)


def _cross(o, a, b) -> int:
    """Exact orientation of o-a-b on the integer grid: > 0 left turn, < 0 right turn, 0 collinear."""
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _on_segment(a, b, p) -> bool:
    """Whether the collinear point `p` lies on the closed segment a-b."""
    return min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])


def _segments_meet(a, b, c, d) -> bool:
    """Whether the closed segments a-b and c-d share at least one point (exact, integer grid)."""
    d1, d2, d3, d4 = _cross(c, d, a), _cross(c, d, b), _cross(a, b, c), _cross(a, b, d)
    if ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4)):
        return True
    return ((d1 == 0 and _on_segment(c, d, a)) or (d2 == 0 and _on_segment(c, d, b))
            or (d3 == 0 and _on_segment(a, b, c)) or (d4 == 0 and _on_segment(a, b, d)))


def polygon_is_simple(points) -> bool:
    """@brief Whether a closed polygon's outline never crosses or touches itself.

    @param points Corners (x, y), mm, in order; the last side returns to the
        first corner, which is not repeated. Coordinates are compared on the
        stored grid (`_STORED_POINT_RESOLUTION_MM`) with integer arithmetic,
        so the answer is exact for every stored record.
    @return False when two non-adjacent sides share a point (a crossing, as
        in a bow tie, or a corner lying on another side), when two adjacent
        sides fold back over each other, or when a side has zero length;
        True otherwise. Fewer than three corners are not a polygon: False.
    @note Used to refuse self-intersecting keepout zones. KiCad 10 itself
        does not refuse drawing one (POLYGON_GEOM_MANAGER's
        m_intersectionsAllowed starts true and AllowIntersections() sets it
        true whatever its argument, common/preview_items/
        polygon_geom_manager.cpp and its header, branch 10.0, read
        2026-11-09), but such an outline has no single interior: its DRC
        deflates the rule area with Clipper2's ClipperOffset
        (pcbnew/pcbexpr_functions.cpp getDeflatedZoneOutline,
        SHAPE_POLY_SET::inflate2), whose result follows each lobe's
        orientation, and lobes of a crossed outline run opposite ways. What
        the zone forbids would then depend on that library detail rather
        than on what the user drew, so the program refuses the outline.
    """
    grid = [_grid_units(p) for p in points]
    count = len(grid)
    if count < 3:
        return False
    sides = [(grid[i], grid[(i + 1) % count]) for i in range(count)]
    if any(a == b for a, b in sides):
        return False
    for i in range(count):
        a, b = sides[i]
        for j in range(i + 1, count):
            c, d = sides[j]
            if j == i + 1 or (i == 0 and j == count - 1):
                # Adjacent sides share one corner; they fail only when they
                # run back over each other (collinear, the far end of one on
                # the other).
                shared, far_a, far_b = (b, a, d) if j == i + 1 else (a, b, c)
                if _cross(shared, far_a, far_b) == 0 and (
                        _on_segment(shared, far_a, far_b) or _on_segment(shared, far_b, far_a)):
                    return False
                continue
            if _segments_meet(a, b, c, d):
                return False
    return True


def validate_footprint_drawings(raw) -> list:
    """@brief Keep the well-formed records of saved footprint user drawings.

    @param raw Whatever the project file holds under `footprint_drawings`.
    @return List of {kind, points, layer, width[, text, size[, anchor][, angle]]}
        records whose kind and layer are known, whose points are pairs of
        finite numbers within `TEXT_POSITION_LIMIT_MM` in the count the kind
        requires, and whose text (text kind only) is one non-blank line of
        positive size; a text keeps ``anchor`` only when it is
        `USER_TEXT_ANCHOR` (point = bottom-left corner), no ``anchor`` means a
        legacy centred text, any other anchor value drops the record;
        a text's ``angle`` must be a finite number that is a whole multiple
        of 90; it is taken modulo 180 (180 -> 0, 270 and -90 -> 90, as the
        symbol editor's texts and KiCad's "keep upright") and stored as the
        int 90, or as no field for 0 (the default); any other angle value
        (45, a string, a bool, NaN) drops the record;
        ``angle`` on a shape is ignored;
        an arc must also have a circumcentre KiCad can represent
        (`arc_centre_representable`: collinear points, or nearly collinear
        ones whose centre falls outside `KICAD_COORD_LIMIT_MM`, are left
        out); anything else is left out, like a malformed pad override.
        A ``curve`` needs four points not all equal. A ``textbox`` needs two
        corners differing on both axes, a non-blank ``text`` (newlines
        allowed), ``size``, an optional bool ``border`` (stored only when
        False) and ``angle`` as a text's. A ``dimension`` may carry
        ``dtype`` (`DIMENSION_TYPES`): absent, "aligned" or "orthogonal"
        give the record saved before the field (dtype not stored, it must
        agree with ``axis``); "radial" stores ``leader_length``, "center"
        nothing more, "leader" ``text`` (may be empty) and ``frame`` when
        not "none". In a ``line``, ``polygon`` or ``zone`` a vertex equal to
        the one before it (after rounding to 4 decimals; for a polygon or
        zone also a last vertex equal to the first) is dropped
        (`collapse_repeated_points`) and the record then needs its minimum
        count (`USER_DRAW_MIN_POINTS`), so no zero-length segment is ever
        stored or written. A ``polygon`` must enclose an area
        (`_polygon_has_area`: all-collinear vertices drop it; a
        self-intersecting one is kept, KiCad draws it). A ``zone`` has no
        ``layer`` and no ``width``: it is
        {kind, layers, points, keepout} (`_clean_zone`): ``layers`` one of
        `ZONE_LAYER_CHOICES` (the two copper layers in either order, stored
        in KiCad's), three or more points enclosing an area (the polygon
        rule) along an outline that never crosses or touches itself
        (`polygon_is_simple`: a bow tie is dropped, see there why),
        ``keepout`` a dict of bools over `ZONE_KEEPOUT_FLAGS`, stored
        complete with `ZONE_KEEPOUT_DEFAULTS` for a missing flag; an unknown
        layer or flag, or a non-bool flag, drops it. A field of the wrong
        type (a list, a dict, a number where a name is expected) drops the
        record. Keys a kind does not use are dropped.
    @note Same contract style as `validate_text_positions`: loading never
        raises, it silently drops what it cannot trust.
    """
    if not isinstance(raw, (list, tuple)):
        return []
    result = []
    for record in raw:
        if not isinstance(record, dict):
            continue
        kind = record.get("kind")
        layer = record.get("layer")
        points = record.get("points")
        if kind == "zone":
            zone = _clean_zone(record)
            if zone is not None:
                result.append(zone)
            continue
        # A string check first: an unhashable value (a list, a dict) in a
        # dict membership test would raise instead of dropping the record.
        if not isinstance(kind, str) or not isinstance(layer, str):
            continue
        if kind not in USER_DRAW_KINDS or layer not in USER_DRAW_LAYERS:
            continue
        if not isinstance(points, (list, tuple)):
            continue
        count = USER_DRAW_KINDS[kind]
        if count and len(points) != count or not count and len(points) < USER_DRAW_MIN_POINTS[kind]:
            continue
        clean_points = []
        for point in points:
            if (not isinstance(point, (list, tuple)) or len(point) != 2
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                               and math.isfinite(v) and abs(v) <= TEXT_POSITION_LIMIT_MM
                               for v in point)):
                break
            clean_points.append((round(float(point[0]), 4), round(float(point[1]), 4)))
        if len(clean_points) != len(points):
            continue
        if kind in USER_DRAW_MIN_POINTS:
            # A vertex repeated once rounded to the stored resolution is no
            # vertex: it is dropped, and a record left with too few points
            # is dropped like any short one (see `collapse_repeated_points`).
            clean_points = collapse_repeated_points(clean_points, closed=kind != "line")
            if len(clean_points) < USER_DRAW_MIN_POINTS[kind]:
                continue
        width = record.get("width", USER_DRAW_WIDTH_MM)
        if (isinstance(width, bool) or not isinstance(width, (int, float))
                or not math.isfinite(width) or not 0 < width <= 10):
            continue
        clean = {"kind": kind, "layer": layer, "width": round(float(width), 4),
                 "points": [list(p) for p in clean_points]}
        fill = record.get("fill", False)
        if not isinstance(fill, bool):
            continue
        if fill and kind in USER_DRAW_FILLABLE:
            clean["fill"] = True
        if kind == "polygon" and not _polygon_has_area(clean_points):
            # Repeated or collinear vertices enclose no area: KiCad would
            # write a polygon that draws a line, or nothing.
            continue
        if kind == "dimension":
            if tuple(clean_points[0]) == tuple(clean_points[1]):
                continue
            dtype = record.get("dtype")
            if dtype is not None and (not isinstance(dtype, str) or dtype not in DIMENSION_TYPES):
                continue
            if dtype in ("radial", "center", "leader"):
                typed = _clean_typed_dimension(record, dtype)
                if typed is None:
                    continue
                clean.update(typed)
                result.append(clean)
                continue
            # Aligned/orthogonal: two distinct points and the signed distance
            # of the dimension line from them (`offset`, KiCad's `height`): 0
            # lies on the points. An explicit dtype must agree with `axis`
            # and is not stored, so the record stays the one saved before
            # the field existed.
            offset = record.get("offset", 0.0)
            if (isinstance(offset, bool) or not isinstance(offset, (int, float))
                    or not math.isfinite(offset) or abs(offset) > TEXT_POSITION_LIMIT_MM):
                continue
            clean["offset"] = round(float(offset), 4) + 0.0
            axis = record.get("axis", "")
            if not isinstance(axis, str) or axis not in ("", "x", "y"):
                continue
            if (dtype == "aligned" and axis) or (dtype == "orthogonal" and not axis):
                continue
            if axis:
                # Orthogonal: the measured coordinates must differ along the axis.
                if clean_points[0][0 if axis == "x" else 1] == clean_points[1][0 if axis == "x" else 1]:
                    continue
                clean["axis"] = axis
        if kind == "text":
            text = record.get("text")
            size = record.get("size", USER_DRAW_TEXT_MM)
            if (not isinstance(text, str) or not text.strip()
                    or "\n" in text or "\r" in text):
                continue
            if (isinstance(size, bool) or not isinstance(size, (int, float))
                    or not math.isfinite(size) or not 0 < size <= 50):
                continue
            anchor = record.get("anchor")
            if anchor is not None and (not isinstance(anchor, str) or anchor != USER_TEXT_ANCHOR):
                continue
            angle = record.get("angle")
            if angle is not None:
                if (isinstance(angle, bool) or not isinstance(angle, (int, float))
                        or not math.isfinite(angle) or angle % 90):
                    continue
                # A hand-edited 180/270 keeps the user's text instead of
                # dropping it: the same text, shown upright (plan C-M2).
                angle = int(angle) % 180
                if angle not in USER_TEXT_ANGLES:
                    continue
            clean["text"] = text.strip()
            clean["size"] = round(float(size), 4)
            if anchor is not None:
                clean["anchor"] = anchor
            if angle:
                # 0 is the default: not stored, so a text turned back and
                # forth is the same record as one never turned.
                clean["angle"] = int(angle)
        elif kind == "circle":
            # Second point on the rim: a zero radius draws nothing.
            if clean_points[0] == clean_points[1]:
                continue
        elif kind == "rectangle":
            if (clean_points[0][0] == clean_points[1][0]
                    or clean_points[0][1] == clean_points[1][1]):
                continue
        elif kind == "arc":
            if len(set(clean_points)) < 3:
                continue
            # KiCad derives the arc from its circumcentre: collinear points
            # have none, and a centre outside its 32-bit nanometre range
            # cannot be stored. A large radius alone is a legitimate flat arc.
            if not arc_centre_representable(*clean_points):
                continue
        elif kind == "curve":
            # Four control points that all coincide draw nothing.
            if len(set(clean_points)) < 2:
                continue
        elif kind == "textbox":
            box = _clean_textbox(record, clean_points)
            if box is None:
                continue
            clean.update(box)
        result.append(clean)
    return result


def _clean_points(points, minimum: int) -> Optional[list]:
    """The rounded [x, y] points of a record, or None unless there are `minimum`+ finite pairs within the limit."""
    if not isinstance(points, (list, tuple)) or len(points) < minimum:
        return None
    clean = []
    for point in points:
        if (not isinstance(point, (list, tuple)) or len(point) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           and math.isfinite(v) and abs(v) <= TEXT_POSITION_LIMIT_MM for v in point)):
            return None
        clean.append([round(float(point[0]), 4), round(float(point[1]), 4)])
    return clean


def _clean_zone(record: dict) -> Optional[dict]:
    """The clean form of a keepout zone record, or None to drop it (see `validate_footprint_drawings`).

    The copper layers are compared as a set so either order of the two is
    accepted and stored in KiCad's (`ZONE_LAYER_CHOICES`); repeated
    consecutive corners are collapsed (`collapse_repeated_points`); the
    polygon needs an area by the one shared rule (`_polygon_has_area`) and
    must not cross itself (`polygon_is_simple`); every flag is stored, a
    missing one with KiCad's default.
    """
    layers = record.get("layers")
    if not isinstance(layers, (list, tuple)) or not all(isinstance(name, str) for name in layers):
        return None
    chosen = next((choice for choice in ZONE_LAYER_CHOICES
                   if len(layers) == len(choice) and set(layers) == set(choice)), None)
    if chosen is None:
        return None
    points = _clean_points(record.get("points"), USER_DRAW_MIN_POINTS["zone"])
    if points is None:
        return None
    points = collapse_repeated_points(points, closed=True)
    if (len(points) < USER_DRAW_MIN_POINTS["zone"] or not _polygon_has_area(points)
            or not polygon_is_simple(points)):
        return None
    flags = record.get("keepout", {})
    if not isinstance(flags, dict) or not all(isinstance(key, str) for key in flags):
        return None
    if set(flags) - set(ZONE_KEEPOUT_FLAGS) or not all(isinstance(value, bool) for value in flags.values()):
        return None
    keepout = {flag: flags.get(flag, ZONE_KEEPOUT_DEFAULTS[flag]) for flag in ZONE_KEEPOUT_FLAGS}
    return {"kind": "zone", "layers": list(chosen), "points": points, "keepout": keepout}


def _clean_angle(raw) -> Optional[int]:
    """The 0/90 text angle of a record value, or None when it must drop the record (see `validate_footprint_drawings`)."""
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw % 90:
        return None
    angle = int(raw) % 180
    return angle if angle in USER_TEXT_ANGLES else None


def _clean_textbox(record: dict, points: list) -> Optional[dict]:
    """The text fields of a text box record (text, size, border, angle), or None to drop it.

    The corners must differ on both axes (a box with an area); the text is
    non-blank (judged without surrounding white space), may hold newlines
    but no carriage return, and is stored with only its trailing newlines
    removed, so an indented first line keeps its indentation; the size is in
    (0, 50] mm; ``border`` is a bool stored only when False (default True);
    ``angle`` follows the text record's rule (0/90, stored only when 90).
    """
    if points[0][0] == points[1][0] or points[0][1] == points[1][1]:
        return None
    text = record.get("text")
    if not isinstance(text, str) or not text.strip() or "\r" in text:
        return None
    size = record.get("size", USER_DRAW_TEXT_MM)
    if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or not 0 < size <= 50:
        return None
    border = record.get("border", True)
    if not isinstance(border, bool):
        return None
    angle = _clean_angle(record.get("angle"))
    if angle is None:
        return None
    clean = {"text": text.rstrip("\n"), "size": round(float(size), 4)}
    if not border:
        clean["border"] = False
    if angle:
        clean["angle"] = angle
    return clean


def _clean_typed_dimension(record: dict, dtype: str) -> Optional[dict]:
    """The fields of a radial, centre or leader dimension record, or None to drop it.

    radial: ``leader_length`` finite in (0, `TEXT_POSITION_LIMIT_MM`] mm,
    default `DIMENSION_RADIAL_LEADER_MM`, always stored; centre: no field;
    leader: ``text`` a string without line breaks (stripped, "" allowed:
    KiCad then shows nothing), always stored, and ``frame`` one of
    `LEADER_FRAMES`, stored only when not "none". ``offset`` and ``axis``
    belong to aligned/orthogonal dimensions and are dropped.
    """
    clean = {"dtype": dtype}
    if dtype == "radial":
        length = record.get("leader_length", DIMENSION_RADIAL_LEADER_MM)
        if (isinstance(length, bool) or not isinstance(length, (int, float)) or not math.isfinite(length)
                or not 0 < length <= TEXT_POSITION_LIMIT_MM):
            return None
        clean["leader_length"] = round(float(length), 4) + 0.0
    elif dtype == "leader":
        text = record.get("text", "")
        if not isinstance(text, str) or "\n" in text or "\r" in text:
            return None
        frame = record.get("frame", "none")
        if not isinstance(frame, str) or frame not in LEADER_FRAMES:
            return None
        clean["text"] = text.strip()
        if frame != "none":
            clean["frame"] = frame
    return clean


def drawing_is_degenerate(record: dict) -> bool:
    """@brief Whether a shape record draws nothing once its points are taken at the stored resolution.

    @param record A drawing record in the shape `validate_footprint_drawings`
        returns, possibly edited after its validation (a vertex dragged onto
        its neighbour, a dimension end moved onto the other).
    @return True when, comparing points by `vertex_edit.stored_key`: a
        ``line`` keeps fewer than two distinct vertices; a ``polygon`` or
        ``zone`` fewer than three, or encloses no area; a ``dimension`` or
        ``circle`` has its two points equal (an orthogonal dimension: equal
        along its axis); a ``rectangle`` or ``textbox`` corners that do not
        differ on both axes; a ``curve`` all four points equal; an ``arc``
        fewer than three distinct points or no centre KiCad can hold
        (`arc_centre_representable`). False for every other record, texts
        included.
    @note The rules are the ones `validate_footprint_drawings` applies when a
        project is loaded, so an edit that collapses a shape gives the same
        verdict as reloading the project would.
    """
    kind = record.get("kind")
    points = [tuple(p) for p in record.get("points", ())]
    keys = [stored_key(p) for p in points]
    if kind in ("line", "polygon", "zone"):
        collapsed = collapse_repeated_points(points, closed=kind != "line")
        if len(collapsed) < USER_DRAW_MIN_POINTS[kind]:
            return True
        return kind != "line" and not _polygon_has_area(collapsed)
    if kind in ("dimension", "circle"):
        if len(keys) < 2 or keys[0] == keys[1]:
            return True
        # An orthogonal dimension measures along its axis: equal coordinates
        # there measure nothing (the validator's rule).
        axis = record.get("axis", "") if kind == "dimension" else ""
        return axis in ("x", "y") and keys[0][0 if axis == "x" else 1] == keys[1][0 if axis == "x" else 1]
    if kind in ("rectangle", "textbox"):
        return len(keys) < 2 or keys[0][0] == keys[1][0] or keys[0][1] == keys[1][1]
    if kind == "curve":
        return len(set(keys)) <= 1
    if kind == "arc":
        return len(set(keys)) < 3 or not arc_centre_representable(*points)
    return False


def skipped_drawings_note(count: int) -> str:
    """@brief The user-facing line that reports drawings left out of a footprint because they collapsed.

    @param count Number of records `drawing_graphics` left out (its `skipped`).
    @return The localized sentence, or "" when nothing was left out.
    """
    if count <= 0:
        return ""
    return tx("{count} disegni del footprint ridotti a un punto o a una linea senza area non sono "
              "stati scritti nel file: correggili o eliminali nella scheda «Footprint».",
              count=count)


def drawing_graphics(records, skipped: Optional[list] = None) -> list:
    """@brief Convert validated user drawing records into footprint graphics.

    @param records Records in the shape `validate_footprint_drawings` returns
        (the caller validates; a malformed record here is a programming error).
    @param skipped Optional list that receives the index (in `records`) of
        every record left out because it collapsed (`drawing_is_degenerate`);
        the caller tells the user with `skipped_drawings_note`.
    @return Graphic items (FpLine/FpPoly/FpRect/FpCircle/FpArc/FpText/
        FpDimension/FpCurve/FpTextBox/FpZone) ready for
        `Footprint.add_graphic`, in record order; a line record yields one
        FpLine per segment, a zone record one FpZone (written after the pads
        by `Footprint.to_sexpr`). Points are absolute footprint mm, drawn as-is,
        except that consecutive repeated vertices of a line, polygon or zone
        are collapsed (`collapse_repeated_points`): no zero-length fp_line or
        side is ever written.
    @note CONTRACT CHANGED 2026-11-16 (review R11-8): a record that collapsed
        after its validation (a polygon edited down to two vertices, a
        dimension whose ends meet) is LEFT OUT instead of reaching a writer
        that raises: one degenerate user drawing used to block the whole
        footprint write. It draws nothing, so nothing of the footprint is
        lost; the index goes to `skipped` so the omission is never silent.
    @note A text, a text box or a dimension on a back layer is written
        mirrored by its own writer (`mirrored_justify`).
    @note A text anchored at `USER_TEXT_ANCHOR` is written with
        ``(justify left bottom)`` at its point; a legacy text (no anchor)
        keeps KiCad's default centred justification, exactly as before.
    @note A text's optional ``angle`` (90) is written as ``(at x y 90)``;
        a text without it, or with 0, is written exactly as before.
    """
    items = []
    for index, record in enumerate(records):
        if drawing_is_degenerate(record):
            if skipped is not None:
                skipped.append(index)
            continue
        # A zone has copper `layers`, not a drawing `layer`.
        kind, layer = record["kind"], record.get("layer")
        width = record.get("width", USER_DRAW_WIDTH_MM)
        points = [tuple(p) for p in record["points"]]
        fill = bool(record.get("fill", False))
        if kind in ("line", "polygon", "zone"):
            # Defence in depth: a caller may hold a record edited after its
            # validation (a vertex dragged onto its neighbour); a repeated
            # vertex must never become a zero-length fp_line or side.
            points = collapse_repeated_points(points, closed=kind != "line")
        if kind == "zone":
            items.append(FpZone(points=points, layers=tuple(record["layers"]),
                                keepout=dict(record.get("keepout", ZONE_KEEPOUT_DEFAULTS))))
        elif kind == "line":
            items.extend(FpLine(start=a, end=b, layer=layer, width=width)
                         for a, b in zip(points, points[1:]))
        elif kind == "polygon":
            items.append(FpPoly(points=points, layer=layer, width=width, fill=fill))
        elif kind == "dimension":
            items.append(FpDimension(start=points[0], end=points[1], height=record.get("offset", 0.0),
                                     layer=layer, width=width, axis=record.get("axis", ""),
                                     dtype=record.get("dtype", ""),
                                     leader_length=record.get("leader_length", DIMENSION_RADIAL_LEADER_MM),
                                     text=record.get("text", ""), frame=record.get("frame", "none")))
        elif kind == "curve":
            items.append(FpCurve(points=points, layer=layer, width=width))
        elif kind == "textbox":
            size = record.get("size", USER_DRAW_TEXT_MM)
            # Text stroke 15 % of the height, the KLC ratio of every default text.
            items.append(FpTextBox(start=points[0], end=points[1], text=record["text"], layer=layer,
                                   size=size, thickness=round(float(size) * 0.15, 4), width=width,
                                   border=record.get("border", True), angle=record.get("angle", 0)))
        elif kind == "rectangle":
            items.append(FpRect(start=points[0], end=points[1], layer=layer, width=width, fill=fill))
        elif kind == "circle":
            radius = math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1])
            items.append(FpCircle(center=points[0], radius=round(radius, 4),
                                  layer=layer, width=width, fill=fill))
        elif kind == "arc":
            start, mid, end = points
            items.append(FpArc(start=start, mid=mid, end=end, layer=layer, width=width))
        elif kind == "text":
            justify = USER_TEXT_JUSTIFY if record.get("anchor") == USER_TEXT_ANCHOR else None
            items.append(FpText(kind="user", text=record["text"], at=points[0],
                                layer=layer, size=record.get("size", USER_DRAW_TEXT_MM),
                                justify=justify, angle=record.get("angle", 0)))
    return items


def migrate_centred_text(record: dict, corner_offset: Point) -> dict:
    """@brief Move a legacy centred text record's point to the bottom-left corner of its drawn box.

    @param record A validated drawing record (any kind).
    @param corner_offset (dx, dy) mm from the record's centred point to the
        left edge and baseline of the text the preview draws for it (dx
        usually negative, dy positive: Y grows downwards). The caller
        measures it with the preview's own text metrics.
    @return A new record: for a text without ``anchor``, its point moved by
        `corner_offset` (rounded to 0.1 um) and ``anchor`` set to
        `USER_TEXT_ANCHOR`; the record unchanged (a copy) for any other kind,
        for a text already anchored (idempotent), or when the moved point
        would leave `TEXT_POSITION_LIMIT_MM` (it then stays a valid legacy
        centred text instead of being dropped).
    @note The conversion keeps the text where the user SEES it in the
        preview. KiCad's stroke font is not the preview's font: for a
        MIGRATED text the box KiCad draws may differ from the old centred
        placement by a fraction of a character. New texts are exact: a
        bottom-left anchor does not depend on the text width.
    """
    clean = dict(record)
    clean["points"] = [list(p) for p in record.get("points", ())]
    if record.get("kind") != "text" or record.get("anchor") is not None:
        return clean
    (x, y), (dx, dy) = record["points"][0], corner_offset
    moved = (round(float(x) + float(dx), 4), round(float(y) + float(dy), 4))
    if not all(math.isfinite(v) and abs(v) <= TEXT_POSITION_LIMIT_MM for v in moved):
        return clean
    clean["points"] = [list(moved)]
    clean["anchor"] = USER_TEXT_ANCHOR
    return clean


def record_dimension(record: dict) -> "FpDimension":
    """@brief The `FpDimension` a validated dimension record writes, for its geometry.

    @param record A validated ``dimension`` record.
    @return The item `drawing_graphics` builds for it; its `ink_segments`,
        `frame_circle` and the type's label pose are what the writer, the
        checks and the preview share.
    """
    points = [tuple(p) for p in record["points"]]
    return FpDimension(start=points[0], end=points[1], height=record.get("offset", 0.0),
                       layer=record["layer"], width=record.get("width", USER_DIMENSION_WIDTH_MM),
                       axis=record.get("axis", ""), dtype=record.get("dtype", ""),
                       leader_length=record.get("leader_length", DIMENSION_RADIAL_LEADER_MM),
                       text=record.get("text", ""), frame=record.get("frame", "none"))


def dimension_label(dimension: "FpDimension") -> Optional[tuple]:
    """@brief Text and pose of a dimension's value as written, for every type.

    @param dimension An `FpDimension`.
    @return (text, (x, y), angle_deg) with (x, y) the text centre; None for
        a centre mark (no text). The pose functions are the writer's own
        (`dimension_label_pose`, `radial_dimension_label_pose`,
        `leader_dimension_label_pose`).
    """
    kind = dimension.kind()
    start, end = tuple(dimension.start), tuple(dimension.end)
    if kind == "center":
        return None
    if kind == "radial":
        centre, angle = radial_dimension_label_pose(start, end, dimension.leader_length, dimension.text_size)
        return (radial_dimension_text(start, end), centre, angle)
    if kind == "leader":
        centre, angle = leader_dimension_label_pose(start, end, dimension.text, dimension.text_size,
                                                    dimension.frame)
        return (dimension.text, centre, angle)
    centre, angle = dimension_label_pose(start, end, dimension.height, dimension.text_size, dimension.axis)
    return (dimension_text(start, end, dimension.axis), centre, angle)


def drawing_bounds(record: dict) -> Tuple[float, float, float, float]:
    """@brief Axis-aligned bounding box, mm, of what a shape record draws.

    @param record A validated shape record (line, rectangle, circle, arc,
        polygon, zone, curve, text box or dimension).
    @return (x_min, y_min, x_max, y_max) mm, Y down: a line's, a
        rectangle's and a text box's points; a circle's centre +- radius; an arc's start and
        end plus every quarter point (0, 90, 180, 270 degrees on its circle)
        the arc passes through, so the box is the drawn arc's, not its three
        stored points'; a curve's exact box (`bezier_bounds`); an
        aligned/orthogonal dimension's points and crossbar; a radial, centre
        or leader dimension's points and every stroke of its ink (frame
        included, text excluded).
    @note A text has no drawn box here: its geometry depends on the font
        (its anchor is its stored point).
    """
    points = [(float(x), float(y)) for x, y in record["points"]]
    kind = record["kind"]
    if kind == "circle":
        (cx, cy), (rx, ry) = points
        radius = math.hypot(rx - cx, ry - cy)
        points = [(cx - radius, cy - radius), (cx + radius, cy + radius)]
    elif kind == "dimension" and record.get("dtype") in ("radial", "center", "leader"):
        # Everything KiCad draws but the text: crosses, leaders, shelves, frames.
        dimension = record_dimension(record)
        points = points + [p for segment in dimension.ink_segments() for p in segment]
        circle = dimension.frame_circle()
        if circle is not None:
            (cx, cy), radius = circle
            points += [(cx - radius, cy - radius), (cx + radius, cy + radius)]
    elif kind == "dimension":
        # The measured points and the dimension line beyond them.
        points = points + list(dimension_crossbar(points[0], points[1], record.get("offset", 0.0),
                                                  record.get("axis", "")))
    elif kind == "curve":
        x0, y0, x1, y1 = bezier_bounds(points)
        points = [(x0, y0), (x1, y1)]
    elif kind == "arc":
        start, mid, end = points
        centre = _arc_centre(start, mid, end)
        if centre is not None:
            cx, cy = centre
            radius = math.hypot(start[0] - cx, start[1] - cy)
            turn = 2.0 * math.pi
            a_start, a_mid, a_end = (math.atan2(y - cy, x - cx) % turn for x, y in (start, mid, end))
            # The arc runs from start to end the way that passes through mid.
            if (a_mid - a_start) % turn <= (a_end - a_start) % turn:
                low, sweep = a_start, (a_end - a_start) % turn
            else:
                low, sweep = a_end, (a_start - a_end) % turn
            points = [start, end]
            for quarter in range(4):
                angle = quarter * math.pi / 2.0
                if (angle - low) % turn <= sweep:
                    points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def drawing_centre(record: dict) -> Point:
    """@brief Centre, mm, a drawing record turns and mirrors about.

    @param record A validated drawing record.
    @return A shape's `drawing_bounds` centre (computed by the shared
        `drawing_transform.bounds_centre`); a text's anchor point; the
        circle centre of a radial dimension and the marked centre of a
        centre mark (the first point: they turn about what they mark); the
        centre of a leader's two stored points (its text side is derived
        from them, so its ink box is not a fixed frame to turn about).
    """
    if record["kind"] == "text" or (record["kind"] == "dimension"
                                    and record.get("dtype") in ("radial", "center")):
        x, y = record["points"][0]
        return (float(x), float(y))
    if record["kind"] == "dimension" and record.get("dtype") == "leader":
        return bounds_centre(record["points"])
    x0, y0, x1, y1 = drawing_bounds(record)
    return bounds_centre([(x0, y0), (x1, y1)])


def turn_drawing(record: dict, counter_clockwise_on_screen: bool) -> dict:
    """@brief A copy of a drawing record turned a quarter turn, as the user sees it.

    @param record A validated drawing record.
    @param counter_clockwise_on_screen True for «antiorario» on the Y-down screen.
    @return A new record. A shape: every point turned about the centre of its
        `drawing_bounds` (`drawing_transform.rotate_points_90`), so a
        rectangle stays axis aligned, a circle keeps its centre and an arc
        keeps its start/mid/end order. A text: its anchor stays and its
        ``angle`` toggles between 0 (no field) and 90, because a text is
        horizontal or vertical (`USER_TEXT_ANGLES`, taken modulo 180 as the
        symbol editor's texts); both senses give the same toggle. A text
        box: its corners turn about its centre (it stays axis aligned) and
        its ``angle`` toggles like a text's. A radial, centre or leader
        dimension: its two points turn about `drawing_centre`; its derived
        parts (knee, shelf, text) follow from them.
    @note The caller validates the result (`validate_footprint_drawings`): a
        turned shape may leave `TEXT_POSITION_LIMIT_MM`.
    """
    clean = dict(record)
    clean["points"] = [list(p) for p in record["points"]]
    if record["kind"] == "text":
        if record.get("angle", 0):
            clean.pop("angle", None)
        else:
            clean["angle"] = 90
        return clean
    clean["points"] = rotate_points_90(record["points"], drawing_centre(record), counter_clockwise_on_screen)
    if record["kind"] == "textbox":
        # The box turns about its centre and its text with it (0 <-> 90).
        if record.get("angle", 0):
            clean.pop("angle", None)
        else:
            clean["angle"] = 90
    if _is_linear_dimension(record):
        _carry_dimension_offset(record, clean, lambda pts: rotate_points_90(
            pts, drawing_centre(record), counter_clockwise_on_screen),
            swap_axis=True)
    return clean


def _is_linear_dimension(record: dict) -> bool:
    """True for an aligned/orthogonal dimension record, the ones carrying an ``offset``."""
    return record["kind"] == "dimension" and record.get("dtype") in (None, "", "aligned", "orthogonal")


def _carry_dimension_offset(record: dict, clean: dict, transform, swap_axis: bool = False) -> None:
    """Give `clean` (a transformed copy of the dimension `record`) the offset that keeps its line in place.

    The dimension line is carried as a point: the old crossbar start is
    transformed with the measured points and the new offset is read back
    from it (`dimension_offset_from_crossbar`), so a turn keeps the line
    where the user sees it and a mirror lands it on the mirrored side,
    whatever the kind of dimension. An orthogonal dimension swaps its axis
    under a quarter turn.
    """
    axis = record.get("axis", "")
    old_start, old_end = (tuple(p) for p in record["points"][:2])
    crossbar_start = dimension_crossbar(old_start, old_end, record.get("offset", 0.0), axis)[0]
    moved = transform([list(old_start), list(crossbar_start)])
    new_axis = {"x": "y", "y": "x"}.get(axis, axis) if swap_axis else axis
    new_start, new_end = (tuple(p) for p in clean["points"][:2])
    clean["offset"] = round(dimension_offset_from_crossbar(new_start, new_end, tuple(moved[1]), new_axis), 4) + 0.0
    if new_axis:
        clean["axis"] = new_axis


def mirror_drawing(record: dict) -> dict:
    """@brief A copy of a shape record mirrored left-right about its bounding-box centre.

    @param record A validated drawing record.
    @return A new record: a shape's points mirrored about the vertical line
        through the centre of its `drawing_bounds`
        (`drawing_transform.mirror_points_x`; an arc keeps its start/mid/end
        order, the mirrored three points define the mirrored arc); a text is
        returned unchanged (a copy): KiCad never mirrors text glyphs and its
        anchor is the mirror's own axis point (plan decision C-M1). A text
        box keeps its box (mirrored about its own centre) and its text
        unmirrored; a curve's control points are mirrored; a leader's shelf
        and text move to the side away from the mirrored tip.
    """
    clean = dict(record)
    clean["points"] = [list(p) for p in record["points"]]
    if record["kind"] == "text":
        return clean
    clean["points"] = mirror_points_x(record["points"], drawing_centre(record)[0])
    if _is_linear_dimension(record):
        # A reflection flips the handedness of `dimension_normal`: the line
        # is carried as a point, so it lands on the mirrored side.
        axis_x = drawing_centre(record)[0]
        _carry_dimension_offset(record, clean, lambda pts: mirror_points_x(pts, axis_x))
    return clean


def translate_drawing(record: dict, dx: float, dy: float) -> dict:
    """@brief A copy of a drawing record moved by (dx, dy) mm.

    @param record A drawing record (validated or not; only ``points`` is read).
    @param dx Shift along X, mm.
    @param dy Shift along Y (down), mm.
    @return A new record whose every point is moved and rounded to 0.1 um.
    """
    clean = dict(record)
    clean["points"] = [[round(float(x) + dx, 4) + 0.0, round(float(y) + dy, 4) + 0.0]
                       for x, y in record["points"]]
    return clean


def resize_drawing(record: dict, *, width: Optional[float] = None, height: Optional[float] = None,
                   radius: Optional[float] = None) -> dict:
    """@brief A copy of a rectangle or circle record with a new size, its centre kept.

    @param record A validated drawing record.
    @param width New rectangle width, mm (None keeps it).
    @param height New rectangle height, mm (None keeps it).
    @param radius New circle radius, mm (None keeps it).
    @return A new record. A rectangle or a text box keeps its centre and which corner is
        stored first; a circle keeps its centre and the direction of its rim
        point, and so do a radial dimension (radius = centre to rim) and a
        centre mark (radius = arm length). Any other kind, or a size that does not apply to the kind, is
        returned unchanged (a copy). A non-positive size gives a degenerate
        record the caller's validation refuses.
    """
    clean = dict(record)
    points = [[float(x), float(y)] for x, y in record["points"]]
    clean["points"] = [list(p) for p in record["points"]]
    radial = record["kind"] == "circle" or (record["kind"] == "dimension"
                                            and record.get("dtype") in ("radial", "center"))
    if record["kind"] in ("rectangle", "textbox") and (width is not None or height is not None):
        (x0, y0), (x1, y1) = points
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        half_w = abs(x1 - x0) / 2.0 if width is None else float(width) / 2.0
        half_h = abs(y1 - y0) / 2.0 if height is None else float(height) / 2.0
        sign_x = 1.0 if x0 >= x1 else -1.0
        sign_y = 1.0 if y0 >= y1 else -1.0
        clean["points"] = [[round(cx + sign_x * half_w, 4) + 0.0, round(cy + sign_y * half_h, 4) + 0.0],
                           [round(cx - sign_x * half_w, 4) + 0.0, round(cy - sign_y * half_h, 4) + 0.0]]
    elif radial and radius is not None:
        (cx, cy), (rx, ry) = points
        old = math.hypot(rx - cx, ry - cy)
        ux, uy = ((rx - cx) / old, (ry - cy) / old) if old > 0 else (1.0, 0.0)
        r = float(radius)
        clean["points"] = [list(record["points"][0]),
                           [round(cx + ux * r, 4) + 0.0, round(cy + uy * r, 4) + 0.0]]
    return clean


def text_positions_anchored(raw) -> bool:
    """@brief Tell whether a saved Reference/Value position mapping holds bottom-left anchors.

    @param raw Whatever the project or recovery file holds for the positions.
    @return True when it is a mapping marked with `TEXT_POSITIONS_ANCHOR_FIELD`
        = `USER_TEXT_ANCHOR`; False for an unmarked (legacy, centred) or
        malformed value.
    """
    return isinstance(raw, dict) and raw.get(TEXT_POSITIONS_ANCHOR_FIELD) == USER_TEXT_ANCHOR


def text_positions_json(positions) -> dict:
    """@brief JSON form of validated Reference/Value anchors, marked as bottom-left anchors.

    @param positions {key: (x, y)} mm, keys of `TEXT_KEYS` (bottom-left anchors).
    @return {key: [x, y]} plus `TEXT_POSITIONS_ANCHOR_FIELD` when at least
        one position is chosen; {} when none is (nothing to convert, and the
        file stays as it was before the mark existed).
    """
    data = {key: [float(value[0]), float(value[1])] for key, value in positions.items()}
    if data:
        data[TEXT_POSITIONS_ANCHOR_FIELD] = USER_TEXT_ANCHOR
    return data


def migrate_centred_positions(positions, corner_offsets) -> dict:
    """@brief Move legacy centred Reference/Value positions to the bottom-left corner of their text.

    @param positions {key: (x, y)} mm as `validate_text_positions` returns
        them from an UNMARKED mapping (each point the centre of its text).
    @param corner_offsets {key: (dx, dy)} mm from the centre to the
        bottom-left anchor of that key's text, `property_corner_offset` of
        the text KiCad shows; a key without an offset is left out of the
        result (it falls back to its default instead of being misread).
    @return {key: (x, y)} anchors rounded to 0.1 um; a coordinate pushed past
        `TEXT_POSITION_LIMIT_MM` is clamped to it (the text then moves by at
        most half its width instead of being lost).
    @note CONTRACT CHANGED 2026-10-16 (user: KiCad stays still in both
        tabs): with `property_corner_offset` the conversion keeps the text
        where KICAD drew it; the preview may show it shifted once by a few
        tenths of a mm (its font is not KiCad's). Before, the offsets came
        from the preview's metrics and KiCad moved the text instead.
    """
    limit = TEXT_POSITION_LIMIT_MM
    result = {}
    for key, (x, y) in positions.items():
        offset = corner_offsets.get(key)
        if offset is None:
            continue
        moved = [round(float(v) + float(d), 4) for v, d in zip((x, y), offset)]
        if not all(math.isfinite(v) for v in moved):
            continue
        result[key] = tuple(max(-limit, min(limit, v)) + 0.0 for v in moved)
    return result


#: Extension of a KiCad footprint file inside a ``.pretty`` library folder.
FOOTPRINT_FILE_SUFFIX = ".kicad_mod"


def footprint_file_name(name: str) -> str:
    """@brief Return the only file name KiCad accepts for footprint `name`.

    @param name Footprint name as written in ``(footprint "<name>" ...)``.
    @return ``<name>.kicad_mod``: KiCad resolves ``library:<name>`` through
        the file name, so the two must be identical, case included.
    """
    return f"{name}{FOOTPRINT_FILE_SUFFIX}"


@dataclass
class Footprint:
    """@brief Complete KiCad footprint that renders and saves as a .kicad_mod file.

    @param datasheet Datasheet URL or path; "" when unknown. It fills the
        hidden "Datasheet" property, as `description` fills "Description".
    """

    name: str
    description: str = ""
    tags: str = ""
    #: Datasheet URL or path, written to the "Datasheet" property; "" when unknown.
    datasheet: str = ""
    attr: Optional[str] = None  # "through_hole" | "smd" | None
    #: Attribute flags written after the mounting type in `(attr ...)`, a
    #: subset of `FOOTPRINT_ATTRIBUTE_FLAGS` in any order (written in KiCad's
    #: order, once each). Empty for an ordinary component. Validated by
    #: `to_sexpr`, so a flag typed wrong is refused before a file is written.
    attributes: Sequence[str] = ()
    reference_at: Point = (0.0, -2.0)
    value_at: Point = (0.0, 2.0)
    #: {key: justify words} of the Reference/Value texts placed by
    #: `place_texts` or `place_default_texts` (bottom-left anchors,
    #: ``("left", "bottom")``); a key without an entry keeps KiCad's centred
    #: text (a Footprint built directly, as before 2026-10-16).
    text_justify: dict = field(default_factory=dict)
    #: Footprint-level local overrides (`LocalOverrides` or its mapping
    #: form): solder mask margin, solder paste margin and ratio, clearance
    #: and zone connection, inherited by every pad that does not set its
    #: own. None, the default, sets none and writes nothing. The thermal
    #: fields are pad-only and refused here. Validated and normalised at
    #: construction (`__post_init__`, as `Pad` does) and again wherever the
    #: value is used (`to_sexpr`, the effective margins), since the field
    #: may be assigned later.
    overrides: Optional[LocalOverrides] = None

    pads: list = field(default_factory=list)
    #: Graphic items (`Movable`: FpLine, FpRect, FpCircle, FpArc, FpPoly,
    #: FpCurve, FpText, FpTextBox, FpDimension) and keepout zones (FpZone,
    #: written after the pads as KiCad does).
    graphics: list = field(default_factory=list)

    def __post_init__(self) -> None:
        """@brief Hold the footprint-level overrides to their contract and store their one form.

        @throws ValueError When `overrides` is out of contract
            (`LocalOverrides.validate`, level "footprint"): a footprint
            that exists can be checked and written.
        """
        self.overrides = normalised_overrides(self.overrides, "footprint")

    def place_default_texts(self, grid_origin: Optional[Point] = None) -> "Footprint":
        """@brief Move Reference and Value to their geometry-derived defaults.

        @param grid_origin Origin of the grid the 2D preview draws for this
            footprint (each generator passes its own, the one its drawer
            uses); None uses text_grid_origin.
        @return self, for chaining.
        @note Generators call this once their pads and outlines are complete
            and before any user choice (place_texts) or user drawing is
            added, so neither moves the default (decision D1, 2026-10-14).
        @note CONTRACT CHANGED 2026-10-17 (user: «Predefinito centrato»):
            the D1 centres (`default_text_positions`) are written as KiCad
            centred texts, with no ``justify``. A centred default stays
            centred under the pads whatever text KiCad shows in it: the
            board shows the schematic Value, not the footprint name, and a
            rename changes the name's width. From 2026-10-16 to this change
            the defaults were converted to ``(justify left bottom)``
            anchors, which kept the left edge and so lost the centring.
            Only a text the user places (`place_texts`) is anchored at its
            bottom-left corner.
        """
        centres = default_text_positions(self, grid_origin)
        self.reference_at = centres["Reference"]
        self.value_at = centres["Value"]
        self.text_justify = {}
        return self

    def property_texts(self) -> dict:
        """@brief The texts KiCad shows for the Reference and Value properties of this footprint.

        @return {"Reference": `REFERENCE_TEXT`, "Value": the footprint name},
            the texts `to_sexpr` writes, as KiCad shows them: unescaped
            (`kicad_text.kicad_unescape`, «{slash}» shown as «/»).
        """
        from .kicad_text import kicad_unescape
        return {"Reference": kicad_unescape(REFERENCE_TEXT), "Value": kicad_unescape(self.name)}

    def _text_points(self) -> dict:
        """{key: (point, bottom-left?)} of the Reference/Value properties as written."""
        return {"Reference": (self.reference_at, "Reference" in self.text_justify),
                "Value": (self.value_at, "Value" in self.text_justify)}

    def text_anchors(self) -> dict:
        """@brief Bottom-left anchors, mm, at which KiCad draws the Reference and Value texts.

        @return {key: (x, y)} for every key of `TEXT_KEYS`: the written point
            of a bottom-left text, the KiCad conversion of a centred one
            (`property_corner_offset`, rounded to 0.1 um and clamped like
            `migrate_centred_positions`).
        """
        texts = self.property_texts()
        result = {}
        for key, (point, corner) in self._text_points().items():
            if corner:
                result[key] = (float(point[0]) + 0.0, float(point[1]) + 0.0)
            else:
                result[key] = migrate_centred_positions(
                    {key: point}, {key: property_corner_offset(texts[key])})[key]
        return result

    def text_centres(self) -> dict:
        """@brief Points, mm, on which KiCad centres the Reference and Value texts as written.

        @return {key: (x, y)} for every key of `TEXT_KEYS`: the written point
            of a centred text, the inverse KiCad conversion of a bottom-left
            one (unrounded; within 0.1 um of the centre it was converted
            from, the rounding of the anchor).
        """
        texts = self.property_texts()
        result = {}
        for key, (point, corner) in self._text_points().items():
            if corner:
                result[key] = kicad_centre_from_corner(
                    texts[key], PROPERTY_TEXT_SIZE, point[0], point[1],
                    thickness=PROPERTY_TEXT_THICKNESS, y_down=True)
            else:
                result[key] = (float(point[0]), float(point[1]))
        return result

    def place_texts(self, positions) -> "Footprint":
        """@brief Put the Reference and Value texts where the user chose; the others keep their default.

        @param positions {key: (x, y)} mm in footprint coordinates (y down),
            keys of `TEXT_KEYS`; each point is the BOTTOM-LEFT corner of the
            text (left edge, baseline); None or {} changes nothing.
        @return self, for chaining.
        @throws ValueError On an unknown key or a position that does not validate.
        @note CONTRACT CHANGED 2026-10-16 (user: REF**/Value anchored like
            the drawn texts): a placed text is written with
            ``(justify left bottom)`` at its point, so it grows right and up
            from it; before, the point was the text centre. A text not placed
            here keeps its centred default (`place_default_texts`).
        """
        for key, value in (positions or {}).items():
            if key not in TEXT_KEYS:
                raise ValueError(f"footprint text: unknown key {key!r}")
            checked = validate_text_positions({key: value})
            if key not in checked:
                raise ValueError(f"footprint text {key}: needs [x, y] in mm")
            if key == "Reference":
                self.reference_at = checked[key]
            else:
                self.value_at = checked[key]
            self.text_justify[key] = USER_TEXT_JUSTIFY
        return self

    def add_pad(self, pad: Pad) -> "Footprint":
        """@brief Append a pad and return self for chaining.

        @param pad The Pad to add; not validated here.
        @return This footprint.
        """
        self.pads.append(pad)
        return self

    def add_graphic(self, item) -> "Footprint":
        """@brief Append a graphic item (line, rectangle, circle or text) and return self for chaining.

        @param item Any object with a `to_sexpr()` method (FpLine, FpRect,
            FpCircle, FpArc, FpText, ... FpZone); `shift_origin` also needs
            it to be a `Movable`.
        @return This footprint.
        """
        self.graphics.append(item)
        return self

    def shift_origin(self, ax: float, ay: float) -> "Footprint":
        """@brief Make the point (ax, ay) the footprint origin: move everything by (-ax, -ay) mm.

        @param ax X of the new origin in the current coordinates, mm.
        @param ay Y of the new origin (Y down), mm.
        @return self, for chaining.
        @throws ValueError When ax or ay is not a finite number (a bool is
            refused), or when the moved footprint would reach beyond the
            coordinates KiCad can hold (`require_kicad_reach`); the
            footprint is then left unchanged.
        @throws TypeError When a pad or graphic is not a `Movable` (it could
            not be moved, and writing it in place would detach it).
        @note Every pad (`at`, the hole: rotation, size, drill and the
            pad-local drill offset are unchanged), every graphic and zone
            (`Movable.translate`) and the Reference/Value positions move;
            their justification is kept. The hidden Datasheet/Description
            properties stay at (0, 0), where the writer always puts them.
        @note (0, 0) is an exact no-op: nothing is touched, so the written
            file is the one written without the call. Call it once, when the
            file is built (plan F2: stored drawings keep the generator's
            coordinates); a footprint also shown elsewhere should be copied
            first (`copy.deepcopy`).
        """
        for value in (ax, ay):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(tx("Ancora del footprint non valida: servono due numeri finiti in mm."))
        if ax == 0 and ay == 0:
            return self
        for item in (*self.pads, *self.graphics):
            if not isinstance(item, Movable):
                raise TypeError(f"footprint item {type(item).__name__} cannot be moved (not a Movable)")
        dx, dy = -float(ax), -float(ay)
        pads = copy.deepcopy(self.pads)
        graphics = copy.deepcopy(self.graphics)
        for item in (*pads, *graphics):
            item.translate(dx, dy)
        reference = (self.reference_at[0] + dx, self.reference_at[1] + dy)
        value = (self.value_at[0] + dx, self.value_at[1] + dy)
        reach = [abs(v) for v in (*reference, *value)]
        for pad in pads:
            reach.extend(abs(v) for v in _pad_box(pad))
        for item in graphics:
            reach.extend(abs(v) for point in (*item.anchor_points(), *_graphic_points(item)) for v in point)
        require_kicad_reach(max(reach))
        self.pads, self.graphics = pads, graphics
        self.reference_at, self.value_at = reference, value
        return self

    def _property_node(self, key: str, value: str, at: Point, layer: str, hide: bool = False) -> SExpr:
        """Property node; a key in `text_justify` gets its ``(justify ...)`` (bottom-left anchor)."""
        node = sx("property", key, value)
        node.add(_at_node(at))
        node.add(sx("unlocked", YES))
        node.add(sx("layer", layer))
        if hide:
            node.add(sx("hide", YES))
        node.add(sx("uuid", _uuid()))
        node.add(_text_effects(PROPERTY_TEXT_SIZE, PROPERTY_TEXT_THICKNESS,
                               justify=self.text_justify.get(key)))
        return node

    def to_sexpr(self) -> SExpr:
        """@brief Serialize the complete footprint to a KiCad S-expression.

        @return The root `footprint` node: header, properties (Reference,
            Value, hidden Datasheet and Description), local overrides when
            set, attribute, graphics, pads and keepout zones, in the order
            KiCad writes them.
        @throws ValueError When an attribute flag is unknown, or the
            footprint's or a pad's `overrides` are out of contract
            (`LocalOverrides.validate`).
        """
        root = sx("footprint", self.name)
        root.add(sx("version", KICAD_VERSION))
        root.add(sx("generator", "kicadgen_tool"))
        root.add(sx("generator_version", GENERATOR_VERSION))
        root.add(sx("layer", "F.Cu"))
        if self.description:
            root.add(sx("descr", self.description))
        if self.tags:
            root.add(sx("tags", self.tags))

        root.add(self._property_node("Reference", REFERENCE_TEXT, self.reference_at, "F.SilkS"))
        root.add(self._property_node("Value", self.name, self.value_at, "F.Fab"))
        # The hidden properties repeat descr/datasheet: KiCad's footprint
        # editor edits the properties, so an empty one looks like missing data.
        root.add(self._property_node("Datasheet", self.datasheet, (0, 0), "F.Fab", hide=True))
        root.add(self._property_node("Description", self.description, (0, 0), "F.Fab", hide=True))

        # KiCad writes the footprint's local overrides between the
        # properties and `(attr ...)` (kicad-cli 10.0 `fp upgrade --force`,
        # 2026-11-18; e.g. Package_DFN_QFN.pretty/Qorvo_DFN-8-1EP_2x2mm_
        # P0.5mm.kicad_mod of the installed library).
        overrides = normalised_overrides(self.overrides, "footprint")
        if overrides is not None:
            for item in overrides.nodes():
                root.add(item)

        flags = normalised_attribute_flags(self.attributes)
        if self.attr or flags:
            # KiCad accepts `(attr exclude_from_bom)` without a mounting type
            # (a logo, a mounting hole): the type is written first when known.
            root.add(sx("attr", *([Symbol(self.attr)] if self.attr else []),
                        *(Symbol(flag) for flag in flags)))

        for item in self.graphics:
            if not isinstance(item, FpZone):
                root.add(item.to_sexpr())
        for pad in self.pads:
            root.add(pad.to_sexpr())
        # KiCad writes a footprint's zones after its pads (library files,
        # e.g. Button_Switch_SMD.pretty/SW_SPST_SKQG_WithoutStem.kicad_mod).
        for item in self.graphics:
            if isinstance(item, FpZone):
                root.add(item.to_sexpr())

        return root

    def render(self) -> str:
        """@brief Return the complete .kicad_mod file text, newline-terminated.

        @return The rendered S-expression followed by a single newline.
        """
        return self.to_sexpr().render(0) + "\n"

    def save(self, path: str) -> None:
        """@brief Write the .kicad_mod file to `path` atomically, creating missing folders.

        @param path Destination .kicad_mod path; its file name must be
            ``<name>.kicad_mod``.
        @throws ValueError When the file name is not ``<name>.kicad_mod``, or
            the name holds a character KiCad mis-handles in a footprint name
            (`output_names.KICAD_UNSAFE_NAME_CHARACTERS`, «%»: kicad-cli 10
            crashes on every read of it; review 2026-11-16, R11-7); nothing
            is written.
        @throws OSError When the folder cannot be created or the file cannot
            be written or replaced; the previous file, if any, is left intact.
        @note The text is written to a temporary sibling and moved onto
            `path` with fsutil.replace_file: an interrupted write (full disk,
            killed process) never leaves a truncated footprint that KiCad or
            the library installer would pick up.
        @note KiCad identifies a library footprint by its file name
            (``library:<file stem>``) and reports a footprint whose internal
            name differs from it; every generator writes through this method,
            so the check here keeps the two identical on every path.
        """
        import os
        import tempfile

        from ..fsutil import replace_file

        from .output_names import kicad_unsafe_characters

        unsafe = kicad_unsafe_characters(self.name)
        if unsafe:
            # The same refusal and words as `output_names.validate_output_name`:
            # every generator validates its parameters with it, this guard
            # covers a Footprint built by hand and saved directly.
            raise ValueError(tx("Il nome del componente non può contenere «{characters}»: KiCad legge "
                                "questo carattere nei nomi di footprint e simboli come un codice di "
                                "formato e si chiude.", characters=" ".join(unsafe)))
        expected = footprint_file_name(self.name)
        if os.path.basename(path) != expected:
            raise ValueError(
                f"footprint file name {os.path.basename(path)!r} does not match "
                f"the footprint name {self.name!r} (expected {expected!r})")
        folder = os.path.dirname(path) or "."
        os.makedirs(folder, exist_ok=True)
        data = self.render().encode("utf-8")
        handle, temporary = tempfile.mkstemp(
            prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            replace_file(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


def pad_copper_centre(pad: Pad) -> Point:
    """@brief Centre of a pad's copper shape in footprint mm.

    @param pad Any pad; one carrying ``drill_offset`` (dx, dy) in pad-local
        axes, as the castellated OffsetDrillPad does, has its copper there.
    @return ``at`` plus the offset turned by the pad rotation, as KiCad's
        PAD::ShapePos does (RotatePoint: x' = x cos + y sin, y' = -x sin +
        y cos, counter-clockwise on the y-down board); ``at`` when there is no
        offset. In KiCad ``at`` is the HOLE and the offset moves the copper.
    """
    dx, dy = getattr(pad, "drill_offset", None) or (0.0, 0.0)
    if not (dx or dy):
        return (float(pad.at[0]), float(pad.at[1]))
    angle = math.radians(float(pad.rotation or 0.0))
    ca, sa = math.cos(angle), math.sin(angle)
    return (float(pad.at[0]) + dx * ca + dy * sa, float(pad.at[1]) - dx * sa + dy * ca)


def _pad_box(pad: Pad) -> Tuple[float, float, float, float]:
    """Axis-aligned box of a pad's copper (drill offset and rotation included), mm."""
    half_w, half_h = float(pad.size[0]) / 2, float(pad.size[1]) / 2
    angle = math.radians(float(pad.rotation or 0.0))
    ca, sa = abs(math.cos(angle)), abs(math.sin(angle))
    dx, dy = half_w * ca + half_h * sa, half_w * sa + half_h * ca
    cx, cy = pad_copper_centre(pad)
    return (cx - dx, cy - dy, cx + dx, cy + dy)


def text_grid_origin(footprint: "Footprint") -> Point:
    """@brief Generic origin of the text grid: the first numbered pad, mm.

    @param footprint Footprint whose pads are read.
    @return Position (``at``) of the first numbered pad, or (0, 0) without
        one. It is the grid origin of the pin-header preview and the fallback
        of default_text_positions; a generator whose preview anchors its grid
        elsewhere passes that origin explicitly (castellated: its first
        contact, see castellated_module.preview_grid_origin; package: its
        first numbered pin, see package.preview_grid_origin).
    @note The grid passes through a pad, not through the footprint origin
        (user choice: pads sit on grid lines). A part symmetric about its
        origin therefore gets mirror-image texts only when that pad lies a
        whole number of half grid steps from the centre; otherwise the two
        anchors differ from a mirror image by less than one TEXT_GRID_MM.
    """
    pad = next((pad for pad in footprint.pads if str(pad.number).strip()), None)
    return (0.0, 0.0) if pad is None else (float(pad.at[0]) + 0.0, float(pad.at[1]) + 0.0)


def _graphic_points(item) -> list:
    """Points bounding a footprint graphic (circles by their radius); [] for texts.

    A dimension is bounded by what KiCad draws for it, not by its two
    defining points: every ink stroke end (`FpDimension.ink_segments`), a
    leader's frame circle and the corners of its value's text box (turned by
    the text angle), so a Reference/Value placed from the envelope clears a
    radial knee, a leader's shelf and a label beside the crossbar.
    """
    if isinstance(item, FpText):
        return []
    if isinstance(item, FpDimension):
        points = [p for segment in item.ink_segments() for p in segment]
        circle = item.frame_circle()
        if circle is not None:
            (cx, cy), r = circle
            points += [(cx - r, cy - r), (cx + r, cy + r)]
        label = dimension_label(item)
        if label is not None and label[0]:
            text, (lx, ly), angle = label
            half_w, half_h = dimension_text_half_box(text, item.text_size)
            # KiCad angles turn counter-clockwise on a Y-down page.
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            for ex, ey in ((-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h)):
                points.append((lx + ex * c + ey * s, ly - ex * s + ey * c))
        return points
    if isinstance(item, FpCurve):
        x0, y0, x1, y1 = bezier_bounds(item.points)
        return [(x0, y0), (x1, y1)]
    if isinstance(item, FpCircle):
        (cx, cy), r = item.center, abs(float(item.radius))
        return [(cx - r, cy - r), (cx + r, cy + r)]
    return [p for p in (getattr(item, "start", None), getattr(item, "mid", None),
                        getattr(item, "end", None)) if p is not None]


def footprint_envelope(footprint: "Footprint") -> Optional[Tuple[float, float, float, float]]:
    """@brief Bounding box of a footprint's pads and outline graphics, mm.

    @param footprint Footprint whose pads and graphics are read.
    @return (min x, min y, max x, max y) of the pad copper (rotation and
        drill offset included) and of the graphics on TEXT_ENVELOPE_LAYERS (texts
        excluded; a dimension counts with its whole ink, frame and value
        text box); None when there is neither, or a value is not finite.
    @note Arcs are bounded by their three points, a slight underestimate
        that the text margin covers.
    """
    xs, ys = [], []
    for pad in footprint.pads:
        x0, y0, x1, y1 = _pad_box(pad)
        xs += [x0, x1]
        ys += [y0, y1]
    for item in footprint.graphics:
        if getattr(item, "layer", "") in TEXT_ENVELOPE_LAYERS:
            for x, y in _graphic_points(item):
                xs.append(float(x))
                ys.append(float(y))
    if not xs or not all(math.isfinite(v) for v in (*xs, *ys)):
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def default_text_positions(footprint: "Footprint", grid_origin: Optional[Point] = None) -> dict:
    """@brief Default Reference/Value anchors of a footprint, from its geometry.

    @param footprint Generated footprint (pads and outlines complete).
    @param grid_origin Origin of the preview grid of this footprint, mm;
        None uses text_grid_origin.
    @return {"Reference": (x, y), "Value": (x, y)} mm, the CENTRE of each
        text (KiCad's default justification): Reference centred
        above the envelope (footprint_envelope), Value centred below it,
        each clear of it by half the text box (size + stroke, 1.0 + 0.15 mm,
        the property text written by Footprint) plus SILK_PAD_CLEARANCE_MM,
        the silk-to-copper clearance of the silkscreen outlines. Anchors are
        snapped to TEXT_GRID_MM from `grid_origin` (the preview grid),
        outwards for y (never closer than the margin) and to the nearest node
        for x. Each coordinate beyond TEXT_POSITION_LIMIT_MM is clamped to
        the last grid node inside it, text by text (the other text keeps its
        place). DEFAULT_TEXT_POSITIONS only when the footprint has no geometry.
    @note Decision D1 (user, 2026-10-14): the old fixed (0, -2) put «REF**»
        on the pads of SOIC packages and on the pin-1 marker of pin headers
        (KiCad DRC silk_over_copper). The envelope is the larger of pads and
        body/courtyard, so a rotated or off-centre package uses its real extent.
    @note The default is a centre (the D1 contract); its bottom-left
        anchor depends on the text width, which `Footprint.place_default_texts`
        takes from KiCad's stroke-font geometry (`property_corner_offset`,
        2026-10-16), so every footprint, with or without the window, is
        written in the same ``(justify left bottom)`` form.
    """
    from .silk import SILK_PAD_CLEARANCE_MM

    envelope = footprint_envelope(footprint)
    if envelope is None:
        return dict(DEFAULT_TEXT_POSITIONS)
    x0, y0, x1, y1 = envelope
    margin = (1.0 + 0.15) / 2 + SILK_PAD_CLEARANCE_MM
    ox, oy = text_grid_origin(footprint) if grid_origin is None else (
        float(grid_origin[0]), float(grid_origin[1]))
    grid = TEXT_GRID_MM
    limit = TEXT_POSITION_LIMIT_MM

    def snap(value, origin, rounding):
        # Integer steps from the origin; the tiny tolerance keeps a value
        # already on a node there despite float noise. A value past the
        # limit is first brought to it, then to the last node inside it.
        if abs(value) > limit:
            value = math.copysign(limit, value)
            rounding = math.ceil if value < 0 else math.floor
        steps = (value - origin) / grid
        if rounding is math.floor:
            steps = math.floor(steps + 1e-9)
        elif rounding is math.ceil:
            steps = math.ceil(steps - 1e-9)
        else:
            steps = math.floor(steps + 0.5)
        return round(origin + steps * grid, 6) + 0.0

    x = snap((x0 + x1) / 2, ox, round)
    return {"Reference": (x, snap(y0 - margin, oy, math.floor)),
            "Value": (x, snap(y1 + margin, oy, math.ceil))}
