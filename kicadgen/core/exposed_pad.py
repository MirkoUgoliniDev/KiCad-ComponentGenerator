"""@brief Exposed (thermal) pad treatment declared by the user: paste windows and thermal vias.

An exposed pad (EP) is a large SMD land under the body of a bottom-terminated
package (QFN, DFN, SON, power SO). Printing paste on all of it floats the part
and leaves voids, and the heat it carries needs vias to the inner planes. The
user declares, per EP number, a grid of paste windows, a grid of thermal vias
and an optional copy of the land on B.Cu (`ExposedPadTreatment`); the writer
(`generators.package.build_package`) turns them into pads, and
`services.footprint_checks.check_exposed_pad` judges any footprint that holds
such pads, generated or not.

KiCad library convention, read in KiCad 10's own
``share/kicad/footprints/Package_DFN_QFN.pretty`` (2026-11-19):

- The EP keeps copper and mask but loses its own paste:
  ``(pad "49" smd rect (at 0 0) (size 5.6 5.6) (layers "F.Cu" "F.Mask"))``
  (QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm).
- The paste is a grid of UNNUMBERED pads on F.Paste only:
  ``(pad "" smd roundrect (at -2.1 -2.1) (size 1.13 1.13) (layers "F.Paste")
  (roundrect_rratio 0.221239))`` (same footprint, 4 x 4 windows centred in
  equal cells of 1.4 mm). The window side is the cell side times the square
  root of the paste coverage, rounded to 0.01 mm: 1.4 x sqrt(0.65) = 1.1287
  -> 1.13 here, 0.85 x sqrt(0.65) = 0.6853 -> 0.69 on the 1.7 mm EP of
  QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm, 0.65 x 0.806 -> 0.52 and 1.1 x 0.806
  -> 0.89 on the 1.3 x 2.2 mm EP of DFN-10-1EP_2.6x2.6mm_P0.5mm_EP1.3x2.2mm.
  The corner radius is 25 % of the smaller side, capped at 0.25 mm
  (0.25 / 1.13 = 0.221239, 0.25 / 1.08 = 0.231481; 0.69 and 0.52 keep 0.25).
- Thermal vias are plated pads NUMBERED LIKE THE EP on every copper layer and
  no mask layer, i.e. tented on both sides:
  ``(pad "49" thru_hole circle (at -2.55 -2.55) (size 0.5 0.5) (drill 0.2)
  (layers "*.Cu") (remove_unused_layers no))``
  (QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm_ThermalVias). kicad-cli 10.0 re-saves
  a pad written without ``remove_unused_layers`` with ``(remove_unused_layers
  no)`` (`fp upgrade --force`, 2026-11-19): the default, so it is not written.
- The ThermalVias variants add a copy of the EP on B.Cu only:
  ``(pad "49" smd rect (at 0 0) (size 5.6 5.6) (layers "B.Cu"))``.
- With vias, the windows of QFN-48 shrink from 1.13 to 1.08 mm: 1.08 is the
  largest 0.01 mm size whose rounded corner keeps 0.05 mm from the 0.2 mm
  drill of the diagonal via (1.09 would keep 0.046 mm), hence
  `DEFAULT_VIA_PASTE_CLEARANCE_MM`. The library is NOT consistent about it:
  in DFN-10-1EP_2.6x2.6mm_P0.5mm_EP1.3x2.2mm_ThermalVias a 0.52 x 0.89 window
  passes 0.005 mm from the hole of the via at (0.4, 0). The clearance is
  therefore a declared, editable default, not a rule.
- Via protection: KiCad 10 accepts ``(tenting (front yes) (back yes))`` in a
  pad (kicad-cli 10.0 `fp upgrade`, 2026-11-19) but its plot ignores it (a pad
  on "*.Cu" "*.Mask" with ``(tenting (front no) (back yes))`` still opens
  B.Mask in `fp export svg`), and refuses ``plugging``, ``filling``,
  ``capping`` and ``covering`` inside a pad (exit code 2: they belong to board
  vias). So tenting is written as the library writes it -- through the mask
  layers -- and plugging or filling is recorded as a note of the footprint
  description only (`VIA_FILLS`).

Decision for an EP split into several lands sharing one number: the
treatment applies PER LAND (each land gets its own rows x columns grid inside
its own copper), never across the outline of the group, so no window can
straddle the gap between two lands and no via can fall in it.

Which lands a treatment treats (review 2026-11-21, F6-2): a number alone
does not name an exposed pad. KiCad's own
``Package_TO_SOT_SMD.pretty/SOT-223-3_TabPin2`` numbers the 2 x 3.8 mm tab
AND the 2 x 1.5 mm signal pin «2»; ``TO-263-2_TabPin1`` does the same with
«1». A treatment therefore names its lands by their ordinal among the SMD
pads carrying its number, in pin order (`ExposedPadTreatment.lands`,
`treated_land_indices`): the tab is «the second land numbered 2» whatever
else is added or deleted around it. A treatment saved before the field
existed names none; it applies to the LARGEST lands of its number
(`legacy_land_ordinals`, a declared heuristic).
"""
from __future__ import annotations

import collections
import math
import threading
from dataclasses import dataclass, fields, replace
from typing import Optional, Sequence, Tuple

from .footprint import KICAD_COORD_LIMIT_MM, validate_pad_number
from ..services.messages import tx

#: Grid, mm, of the window sizes the program computes from a coverage and of
#: the steps by which a window is reduced to fit: the 0.01 mm of the KiCad
#: library windows (module docstring: 1.1287 -> 1.13, 0.6853 -> 0.69).
PASTE_WINDOW_SIZE_GRID_MM = 0.01

#: Corner radius of a paste window as a fraction of its smaller side, and
#: its cap, mm: the KiCad library windows (roundrect_rratio 0.25 on 0.69 and
#: 0.52 mm windows, 0.221239 = 0.25 / 1.13 on 1.13 mm ones).
PASTE_WINDOW_CORNER_RATIO = 0.25
PASTE_WINDOW_CORNER_MAX_MM = 0.25

#: Default distance, mm, a coverage-sized window keeps from a thermal via's
#: HOLE: inferred from QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm_ThermalVias (see
#: the module docstring), contradicted by another library footprint, so a
#: declared default the user may change (`PasteWindows.via_clearance_mm`;
#: None keeps no distance and leaves the overlap to the check).
DEFAULT_VIA_PASTE_CLEARANCE_MM = 0.05

#: Mask treatment of the thermal vias -> the KiCad layers of the via pad.
#: "tented" is the library's (mask closed on both faces; on the front the
#: EP's own mask opening exposes the via anyway); "open" exposes the via
#: barrel on the back too.
VIA_MASK_LAYERS = {"tented": ("*.Cu",), "open": ("*.Cu", "*.Mask")}

#: Declared via fill -> the words of the description note
#: (`core.footprint.FOOTPRINT_TEXT_LANGUAGE`). Not writable in a footprint
#: pad (module docstring): recorded for the board house only. IPC-4761 calls
#: them type III (plugged), V (filled) and VII (filled and capped).
VIA_FILLS = {"plugged": "plugged", "filled": "filled", "filled_capped": "filled and capped"}

#: Metadata of the pads the writer adds for a treatment (`Pad.exposed_pad_role`).
EXPOSED_PAD_ROLES = ("paste_window", "thermal_via", "bottom_land")

#: Most rows or columns of one grid. A COMPUTATIONAL bound (the layout is
#: computed on every refresh of the preview), not a geometric one: 100 x 100
#: windows on one land is far beyond any land pattern, and the fit of each
#: window is tested against every via.
MAX_GRID_COUNT = 100

#: Float noise absorbed by the fit tests, mm: KiCad's 1 nm resolution. A via
#: flush with the EP edge, as the library places them (2.55 + 0.25 = 2.8 on a
#: 5.6 mm EP), fits.
FIT_EPS_MM = 1e-6

#: Least area ratio of a stencil aperture, IPC-7525 («Stencil Design
#: Guidelines», area ratio = aperture area / (aperture perimeter x stencil
#: thickness) >= 0.66 for a reliable paste release). ONE printability test
#: for every window (review 2026-11-21, R2-L2): a window at the asked size
#: is always written (the user's choice), and one the program REDUCES (to
#: fit the copper or keep the via clearance) is left out when its ratio
#: falls below min(this value, the asked window's own ratio) -- instead of
#: written as a sliver that does not print (F6-5: a 1.47 x 1.55 mm window
#: was written 0.095 x 0.1 mm). Why the asked ratio: a user who asks a
#: window below this value works, by that choice, with a thinner stencil
#: than `ASSUMED_STENCIL_THICKNESS_MM` (or accepts the risk), and on THAT
#: stencil the asked window is the printable limit; a smaller one is not
#: accepted on the user's behalf. Such asked windows are written and
#: counted (`ExposedPadLayout.asked_below_ratio_windows`) so the dialog
#: says they are below the assumed printable minimum.
STENCIL_AREA_RATIO_MIN = 0.66

#: Stencil thickness, mm, the area ratio is judged with. DECLARED
#: HEURISTIC, an ASSUMED TYPICAL VALUE, not the most lenient one: the
#: footprint does not know the stencil; 0.1 mm (4 mil) is a common
#: thickness for fine-pitch QFN/DFN boards, but 0.08 and 0.075 mm stencils
#: are routine for fine pitch too, and KiCad 10's own library ships 18
#: paste windows whose area ratio at 0.1 mm is below 0.66 (review
#: 2026-11-21, R7-G4, scan of share/kicad/footprints). Consequence: with a
#: thinner stencil some REDUCED windows this value leaves out would print
#: (a 0.1 mm stencil needs a square window of at least 2.64 x 0.1 = 0.264
#: mm, a 0.075 mm one 0.198 mm), so a treatment can lose windows, or be
#: refused for having none, that the board would print; the dialog names
#: the thickness assumed. What would make it superfluous: the board's
#: stencil thickness declared by the user.
ASSUMED_STENCIL_THICKNESS_MM = 0.1


def _count(value, name: str, owner: str) -> int:
    """A grid count: an int (never a bool) from 1 to MAX_GRID_COUNT, else ValueError naming the EP."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_GRID_COUNT:
        raise ValueError(tx("Pad esposto {number}: {name} deve essere un intero da 1 a {maximum}.",
                            number=owner, name=name, maximum=MAX_GRID_COUNT))
    return value


def _length(value, name: str, owner: str, *, zero: bool = False) -> float:
    """A length, mm: a finite int/float (never a bool), > 0 (>= 0 with `zero`), within KiCad's range."""
    ok = not isinstance(value, bool) and isinstance(value, (int, float))
    if ok:
        try:
            number = float(value)
        except OverflowError:
            ok = False
        else:
            ok = math.isfinite(number) and (number >= 0 if zero else number > 0) and number <= KICAD_COORD_LIMIT_MM
    if not ok:
        raise ValueError(tx("Pad esposto {number}: {name} deve essere un numero {bound} in mm.",
                            number=owner, name=name, bound=">= 0" if zero else "> 0"))
    return number


def _from_mapping(cls, data, owner: str):
    """An instance of the frozen dataclass `cls` from its saved mapping; the instance itself when given one.

    Unknown keys are refused (a typo would otherwise be dropped in silence);
    values are checked later by `validate`.
    """
    if isinstance(data, cls):
        return data
    if not isinstance(data, dict):
        raise ValueError(tx("Pad esposto {number}: dati non validi: {value!r}.", number=owner, value=data))
    known = {item.name for item in fields(cls)}
    unknown = sorted(str(key) for key in data if key not in known)
    if unknown:
        raise ValueError(tx("Pad esposto {number}: campi sconosciuti: {names}.",
                            number=owner, names=", ".join(unknown)))
    try:
        return cls(**{key: value for key, value in data.items()})
    except TypeError as exc:
        # A required field is missing: the same error as any other malformed mapping.
        raise ValueError(tx("Pad esposto {number}: dati non validi: {value!r}.", number=owner, value=data)) from exc


@dataclass(frozen=True)
class PasteWindows:
    """@brief A grid of paste windows replacing the EP's own paste, in the land's own frame.

    @param rows Windows along the land's local Y (its width, `pad_width_mm`).
    @param columns Windows along the land's local X (its length, `pad_length_mm`).
    @param coverage Paste area wanted, as a FRACTION of the land's copper
        area (0 < c <= 1; the interface shows it as a percentage). The land is
        split into equal cells and each window is the cell scaled by sqrt(c)
        on both axes, rounded to `PASTE_WINDOW_SIZE_GRID_MM`, as the KiCad
        library does. Exclusive with the explicit size.
    @param window_x_mm Explicit window size along the land's local X, mm.
    @param window_y_mm Explicit window size along the land's local Y, mm.
    @param gap_mm Space between two neighbouring windows, mm (>= 0); required
        with the explicit size (the grid is then centred on the land) and
        refused with a coverage (the cells fix it).
    @param via_clearance_mm Distance every window keeps from the HOLE of
        each thermal via of the same land, mm (>= 0): a window that comes
        closer is reduced. None keeps no distance (the check reports paste
        over a hole). `DEFAULT_VIA_PASTE_CLEARANCE_MM` by default.
    @note Whatever the mode, a window is reduced about its own centre,
        keeping its proportions, by `PASTE_WINDOW_SIZE_GRID_MM` steps of its
        longer side, only as far as it
        needs to lie inside the land's copper and keep `via_clearance_mm`;
        one that cannot keep a positive size, or whose REDUCED size falls
        below the IPC-7525 area ratio (`STENCIL_AREA_RATIO_MIN` at
        `ASSUMED_STENCIL_THICKNESS_MM`, or the asked window's own ratio
        when that is lower), is left out -- unless the window of exactly
        that ratio fits, which is then kept at that size (1 nm sides,
        `exposed_pad_layout`). A coverage whose
        window would round to 0 on either side leaves every window out
        (the writer then refuses the treatment). The achieved coverage is
        stated by `ExposedPadLayout.coverage`.
    """

    rows: int
    columns: int
    coverage: Optional[float] = None
    window_x_mm: Optional[float] = None
    window_y_mm: Optional[float] = None
    gap_mm: Optional[float] = None
    via_clearance_mm: Optional[float] = DEFAULT_VIA_PASTE_CLEARANCE_MM

    def validate(self, owner: str = "") -> None:
        """@brief Refuse a grid that describes no window.

        @param owner The EP number named by an error.
        @throws ValueError When a count is not an int from 1 to
            MAX_GRID_COUNT; when neither or both of the coverage and the
            explicit size are given, or only one side of the size; when the
            coverage is not in (0, 1]; when a size or the gap is not a
            positive (gap: non-negative) finite length; when the gap is given
            with a coverage or missing with an explicit size; when the via
            clearance is negative or not a number.
        """
        _count(self.rows, "rows", owner)
        _count(self.columns, "columns", owner)
        explicit = (self.window_x_mm, self.window_y_mm)
        if (self.coverage is None) == all(value is None for value in explicit) or (
                None in explicit and any(value is not None for value in explicit)):
            raise ValueError(tx("Pad esposto {number}: indica la copertura della pasta oppure entrambi i lati "
                                "della finestra, non tutti e due.", number=owner))
        if self.coverage is not None:
            value = self.coverage
            try:
                ok = (not isinstance(value, bool) and isinstance(value, (int, float))
                      and math.isfinite(float(value)) and 0 < float(value) <= 1)
            except OverflowError:
                # An integer no float can hold is out of range like any other.
                ok = False
            if not ok:
                raise ValueError(tx("Pad esposto {number}: la copertura della pasta deve essere compresa tra 0 "
                                    "(escluso) e 1 (100 %).", number=owner))
            if self.gap_mm is not None:
                raise ValueError(tx("Pad esposto {number}: con la copertura la distanza tra le finestre la "
                                    "decidono le celle; indica la distanza solo con la misura delle finestre.",
                                    number=owner))
        else:
            _length(self.window_x_mm, "window_x_mm", owner)
            _length(self.window_y_mm, "window_y_mm", owner)
            if self.gap_mm is None:
                raise ValueError(tx("Pad esposto {number}: con la misura delle finestre indica anche la distanza "
                                    "tra le finestre.", number=owner))
            _length(self.gap_mm, "gap_mm", owner, zero=True)
        if self.via_clearance_mm is not None:
            _length(self.via_clearance_mm, "via_clearance_mm", owner, zero=True)

    @classmethod
    def from_mapping(cls, data, owner: str = "") -> "PasteWindows":
        """@brief Build the windows from their saved mapping (`dataclasses.asdict`).

        @param data A mapping of the field names, or a `PasteWindows`.
        @param owner The EP number named by an error.
        @return The windows, NOT validated (`validate` does).
        @throws ValueError When `data` is not a mapping or names an unknown field.
        """
        return _from_mapping(cls, data, owner)


@dataclass(frozen=True)
class ThermalVias:
    """@brief A grid of plated vias inside the EP, numbered like it, in the land's own frame.

    @param rows Vias along the land's local Y.
    @param columns Vias along the land's local X.
    @param pitch_x_mm Distance, mm, between the centres of two vias along the
        land's local X (a via pitch: unrelated to the package pin pitch).
    @param pitch_y_mm Likewise along the land's local Y.
    @param drill_mm Finished hole diameter, mm.
    @param diameter_mm Copper diameter of the via pad, mm, larger than the
        drill (the ring is judged by `footprint_checks.check_annular_ring`).
    @param mask A key of `VIA_MASK_LAYERS`: "tented" (the library's) or "open".
    @param fill None, or a key of `VIA_FILLS`: written as a note of the
        footprint description only (KiCad refuses it in a pad).
    @note The grid is centred on the land; a via whose copper does not lie
        inside the land's copper is left out (`ExposedPadLayout.omitted_vias`).
    """

    rows: int
    columns: int
    pitch_x_mm: float
    pitch_y_mm: float
    drill_mm: float
    diameter_mm: float
    mask: str = "tented"
    fill: Optional[str] = None

    def validate(self, owner: str = "") -> None:
        """@brief Refuse a via grid that cannot be drilled.

        @param owner The EP number named by an error.
        @throws ValueError When a count is not an int from 1 to
            MAX_GRID_COUNT; a pitch, the drill or the diameter is not a
            positive finite length; the diameter is not larger than the drill
            (no copper ring); two neighbouring holes would merge (a pitch not
            larger than the drill along an axis with more than one via); the
            mask or the fill is not a known word.
        """
        _count(self.rows, "rows", owner)
        _count(self.columns, "columns", owner)
        pitch_x = _length(self.pitch_x_mm, "pitch_x_mm", owner)
        pitch_y = _length(self.pitch_y_mm, "pitch_y_mm", owner)
        drill = _length(self.drill_mm, "drill_mm", owner)
        diameter = _length(self.diameter_mm, "diameter_mm", owner)
        if diameter <= drill:
            raise ValueError(tx("Pad esposto {number}: il diametro delle via deve superare il foro.",
                                number=owner))
        if (self.columns > 1 and pitch_x <= drill) or (self.rows > 1 and pitch_y <= drill):
            raise ValueError(tx("Pad esposto {number}: con questo passo i fori delle via si toccano.",
                                number=owner))
        if self.mask not in VIA_MASK_LAYERS:
            raise ValueError(tx("Pad esposto {number}: maschera delle via non valida: {value!r}.",
                                number=owner, value=self.mask))
        if self.fill is not None and self.fill not in VIA_FILLS:
            raise ValueError(tx("Pad esposto {number}: riempimento delle via non valido: {value!r}.",
                                number=owner, value=self.fill))

    @classmethod
    def from_mapping(cls, data, owner: str = "") -> "ThermalVias":
        """@brief Build the vias from their saved mapping (`dataclasses.asdict`).

        @param data A mapping of the field names, or a `ThermalVias`.
        @param owner The EP number named by an error.
        @return The vias, NOT validated (`validate` does).
        @throws ValueError When `data` is not a mapping or names an unknown field.
        """
        return _from_mapping(cls, data, owner)


@dataclass(frozen=True)
class ExposedPadTreatment:
    """@brief The user's declaration for one exposed pad: paste windows, thermal vias, back copper.

    @param number The EP's pad number (text, as every pad number).
    @param paste The paste windows, or None to keep the land's own paste.
    @param vias The thermal vias, or None.
    @param bottom_land Whether a copy of each land is written on B.Cu, as the
        library's ThermalVias footprints do; it needs vias (without them it
        would be copper joined to the net by its number only).
    @param lands Which SMD pads carrying `number` are lands of the EP: their
        ordinals (0-based) among the SMD pads with that number, in pin
        order, strictly increasing (an EP split into several lands: each
        listed land gets its own grid, see the module docstring). None --
        every treatment saved before 2026-11-21 -- applies to the largest
        lands of the number (`legacy_land_ordinals`). The geometry checks
        that every ordinal names a land (`PackageGeometry.validate`).
    @note The USER's declaration, never a reading: no analysis answer may set
        it (`services.datasheet_extractor._USER_ONLY_KEYS`) and it stays out
        of the analysed mapping (`core.package_geometry.analysed_geometry_mapping`).
    @note CONTRACT CHANGED (review 2026-11-21, F6-2): the treatment applied
        to EVERY SMD pad of its number, so the signal pin sharing a tab's
        number lost its paste, got windows and a via, or made the footprint
        refused.
    """

    number: str
    paste: Optional[PasteWindows] = None
    vias: Optional[ThermalVias] = None
    bottom_land: bool = False
    lands: Optional[Tuple[int, ...]] = None

    def validate(self) -> None:
        """@brief Refuse a treatment out of contract.

        @throws ValueError When the number is empty or not a valid pad
            number (`core.footprint.validate_pad_number`); when neither paste
            windows nor vias are declared; when `bottom_land` is not a bool or
            is set without vias; when `lands` is neither None nor a non-empty
            tuple of strictly increasing non-negative ints; or when the
            windows or the vias do not validate.
        """
        number = self.number
        if not isinstance(number, str) or not number.strip():
            raise ValueError(tx("Pad esposto: manca il numero del pad."))
        validate_pad_number(number)
        if not isinstance(self.bottom_land, bool):
            raise ValueError(tx("Pad esposto {number}: bottom_land deve essere true o false.", number=number))
        if self.lands is not None:
            lands = self.lands
            ok = isinstance(lands, tuple) and bool(lands) and all(
                isinstance(item, int) and not isinstance(item, bool) and item >= 0 for item in lands)
            if not ok or any(later <= earlier for earlier, later in zip(lands, lands[1:])):
                raise ValueError(tx("Pad esposto {number}: parti del pad non valide: {value!r}.",
                                    number=number, value=lands))
        if self.paste is None and self.vias is None:
            raise ValueError(tx("Pad esposto {number}: indica le finestre di pasta, le via termiche o entrambe.",
                                number=number))
        if self.bottom_land and self.vias is None:
            raise ValueError(tx("Pad esposto {number}: il rame sul lato inferiore richiede le via termiche.",
                                number=number))
        if self.paste is not None:
            self.paste.validate(number)
        if self.vias is not None:
            self.vias.validate(number)

    @classmethod
    def from_mapping(cls, data) -> "ExposedPadTreatment":
        """@brief Build a treatment from its saved mapping (`dataclasses.asdict`).

        @param data A mapping with "number" and the optional "paste", "vias"
            (mappings or null), "bottom_land" and "lands" (a list of
            ordinals, or null/absent for a treatment saved before the field
            existed), or an `ExposedPadTreatment`.
        @return The treatment with its parts built, NOT validated; a saved
            list of lands becomes a tuple (JSON has no tuples).
        @throws ValueError When a mapping is not one or names an unknown field.
        """
        treatment = _from_mapping(cls, data, str(data.get("number", "")) if isinstance(data, dict) else "")
        owner = str(treatment.number)
        paste = None if treatment.paste is None else PasteWindows.from_mapping(treatment.paste, owner)
        vias = None if treatment.vias is None else ThermalVias.from_mapping(treatment.vias, owner)
        lands = tuple(treatment.lands) if isinstance(treatment.lands, list) else treatment.lands
        if paste is treatment.paste and vias is treatment.vias and lands is treatment.lands:
            return treatment
        return replace(treatment, paste=paste, vias=vias, lands=lands)


def land_copper_area(shape: str, length: float, width: float, corner_ratio: Optional[float] = None) -> float:
    """@brief The copper area of one land, mm2, as KiCad draws it.

    @param shape The pad shape ("rect", "roundrect", "oval", "circle").
    @param length Pad size along its local X, mm.
    @param width Pad size along its local Y, mm.
    @param corner_ratio A roundrect's corner ratio; None takes
        `core.package_geometry.ROUNDRECT_RRATIO`, the generated pads' one.
    @return The area of the `land_core` copper (a circle is a disc of
        diameter `length`).
    """
    if corner_ratio is None:
        from .package_geometry import ROUNDRECT_RRATIO
        corner_ratio = ROUNDRECT_RRATIO
    hx, hy, radius = land_core(shape, length, width, corner_ratio)
    return rounded_box_area(2 * (hx + radius), 2 * (hy + radius), radius)


def _number_lands(pins, number: str) -> list:
    """Indices in `pins` of the SMD pads carrying `number`, in pin order: what the ordinals count."""
    return [index for index, pin in enumerate(pins)
            if getattr(pin, "pad_type", None) == "smd" and str(pin.number) == number]


def legacy_land_ordinals(pins, number: str) -> Tuple[int, ...]:
    """@brief The lands a treatment WITHOUT `lands` applies to: the largest SMD pads of its number.

    @param pins The package pads (`PinSpec`, any frame: sizes do not turn).
    @param number The EP number.
    @return Ordinals among the SMD pads carrying `number` (pin order) of
        those whose copper area (`land_copper_area`) is the largest of the
        number; () when no SMD pad carries it. Lands all of one size are
        all returned (a split EP of equal parts). Sizes are compared at
        KiCad's resolution (`_kicad_size`, 1 nm): two lands that differ by
        less than a file can hold are one size (review 2026-11-21, R2-L5:
        a 1e-9 relative tolerance on the area told apart sizes 0.1 nm
        apart); the areas then differ only by float noise (`_AREA_NOISE`).
    @note DECLARED HEURISTIC, the migration of treatments saved before
        2026-11-21 (review F6-2), when a treatment named only a number: an
        exposed pad is the large land under the body that carries the heat,
        and a lead sharing its number is a smaller land (KiCad's
        SOT-223-3_TabPin2: tab 2 x 3.8 mm, pin «2» 2 x 1.5 mm; TO-263-2_TabPin1
        likewise). It fails for an EP split into UNEQUAL parts: the smaller
        part is left out (`legacy_lands_left_out` names it, so the interface
        can say so or ask). What makes it superfluous: the explicit `lands`
        every treatment declared through the dialog carries.
    """
    indices = _number_lands(pins, number)
    if not indices:
        return ()
    areas = [land_copper_area(pins[index].shape, _kicad_size(pins[index].pad_length_mm),
                              _kicad_size(pins[index].pad_width_mm))
             for index in indices]
    largest = max(areas)
    return tuple(ordinal for ordinal, area in enumerate(areas) if area >= largest * (1 - _AREA_NOISE))


#: Relative float noise of an area computed from sizes on KiCad's 1 nm
#: grid: lands of equal rounded sizes give bit-identical areas, and two
#: different products of equal value (1.5 x 4 and 2 x 3) differ by a few
#: ulps at most. Far below any difference of sizes one nm apart (1e-6 mm on
#: a side of at most 2 x KICAD_COORD_LIMIT_MM, about 4300 mm, changes the
#: area by a relative 2e-10 or more).
_AREA_NOISE = 1e-12


def _kicad_size(value) -> float:
    """A pad size, mm, at the 1 nm resolution of a KiCad file (what two lands can differ by)."""
    return round(float(value), 6)


def legacy_lands_left_out(pins, treatment: "ExposedPadTreatment") -> Tuple[int, ...]:
    """@brief The SMD lands of a treatment's number that the legacy rule leaves untreated.

    @param pins The package pads.
    @param treatment A validated treatment.
    @return Ordinals (pin order among the SMD pads of the number) that
        `legacy_land_ordinals` does not take; () for a treatment with
        explicit `lands` (the user chose) or whose lands are all one size.
    """
    if treatment.lands is not None:
        return ()
    chosen = set(legacy_land_ordinals(pins, treatment.number))
    return tuple(ordinal for ordinal in range(len(_number_lands(pins, treatment.number))) if ordinal not in chosen)


def treated_land_indices(pins, treatment: "ExposedPadTreatment") -> Tuple[int, ...]:
    """@brief The indices in `pins` of the lands a treatment treats.

    @param pins The package pads in their order (`PackageGeometry.pins`, or
        `pins_seen_from_top()`, which keeps that order).
    @param treatment A validated treatment.
    @return Increasing indices into `pins`: the SMD pads carrying the
        treatment's number named by its `lands` ordinals, or by
        `legacy_land_ordinals` when it names none. Ordinals beyond the lands
        present are skipped (the geometry refuses them: `PackageGeometry.validate`).
    @note The ONE resolution the writer, the interface layouts, the
        dialog's check and the following of pad edits use: a pad that merely
        shares the number is never treated.
    """
    indices = _number_lands(pins, treatment.number)
    ordinals = treatment.lands if treatment.lands is not None else legacy_land_ordinals(pins, treatment.number)
    return tuple(indices[ordinal] for ordinal in ordinals if 0 <= ordinal < len(indices))


def normalised_exposed_pads(value) -> Optional[Tuple[ExposedPadTreatment, ...]]:
    """@brief The declared treatments in their one stored form, validated.

    @param value None, or a list/tuple of `ExposedPadTreatment` or of their
        saved mappings.
    @return A tuple of validated treatments in the given order, or None when
        `value` is None or empty («nothing declared» has ONE form, so a
        geometry without treatments compares and saves as before the field
        existed).
    @throws ValueError When `value` is not a list, a treatment does not
        validate, or two treatments name the same EP number.
    """
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise ValueError(tx("Pad esposti non validi: {value!r}.", value=value))
    result = []
    seen = set()
    for item in value:
        treatment = ExposedPadTreatment.from_mapping(item)
        treatment.validate()
        if treatment.number in seen:
            raise ValueError(tx("Pad esposto {number} dichiarato due volte.", number=treatment.number))
        seen.add(treatment.number)
        result.append(treatment)
    return tuple(result) or None


# ── Layout in the land's own frame ─────────────────────────────────────────

def land_core(shape: str, length: float, width: float, corner_ratio: float) -> tuple:
    """@brief A land's copper in its own frame as (half core X, half core Y, radius), mm.

    @param shape The pad shape: "rect", "roundrect", "oval" or "circle".
    @param length Pad size along its local X, mm.
    @param width Pad size along its local Y, mm.
    @param corner_ratio Corner radius of a roundrect as a fraction of the
        smaller side (`core.package_geometry.ROUNDRECT_RRATIO` for the
        generated pads).
    @return (hx, hy, r): the copper is the axis-aligned rectangle of half
        sizes hx, hy (a segment or a point when one or both are 0) grown by
        r, centred on the origin -- the copper KiCad draws
        (`core.package_geometry.pad_copper_shape`). A circle is a disc of
        diameter `length`, as KiCad draws it.
    """
    length, width = float(length), float(width)
    if shape == "circle":
        return 0.0, 0.0, length / 2
    if shape == "oval":
        radius = min(length, width) / 2
    elif shape == "roundrect":
        radius = min(length, width) * float(corner_ratio)
    else:
        radius = 0.0
    return max(length / 2 - radius, 0.0), max(width / 2 - radius, 0.0), radius


def core_depth(x: float, y: float, core: tuple) -> float:
    """@brief How far a point lies inside a `land_core` copper, mm (negative outside).

    @param x Point X in the land's frame, mm.
    @param y Point Y in the land's frame, mm.
    @param core (hx, hy, r) of `land_core`.
    @return The distance from the point to the copper's edge: positive
        inside, zero on the edge, negative outside. A disc of radius d at
        the point lies inside the copper exactly when the depth is >= d.
    """
    hx, hy, radius = core
    ax, ay = abs(x), abs(y)
    if ax <= hx and ay <= hy:
        return radius + min(hx - ax, hy - ay)
    return radius - math.hypot(max(ax - hx, 0.0), max(ay - hy, 0.0))


def window_corner_radius(size_x: float, size_y: float) -> float:
    """@brief Corner radius of a paste window, mm: the KiCad library's rule.

    @param size_x Window size along the land's local X, mm.
    @param size_y Window size along the land's local Y, mm.
    @return PASTE_WINDOW_CORNER_RATIO times the smaller side, at most
        PASTE_WINDOW_CORNER_MAX_MM.
    """
    return min(PASTE_WINDOW_CORNER_RATIO * min(size_x, size_y), PASTE_WINDOW_CORNER_MAX_MM)


def rounded_box_area(size_x: float, size_y: float, radius: float) -> float:
    """@brief Area, mm2, of a size_x x size_y rectangle whose corners are rounded by `radius`.

    @param size_x Side along X, mm.
    @param size_y Side along Y, mm.
    @param radius Corner radius, mm (at most half the smaller side).
    @return size_x * size_y - (4 - pi) * radius^2.
    """
    return size_x * size_y - (4 - math.pi) * radius * radius


def window_area_ratio(size_x: float, size_y: float, thickness_mm: float = ASSUMED_STENCIL_THICKNESS_MM) -> float:
    """@brief The IPC-7525 area ratio of a paste window: its area over its walls' area.

    @param size_x Window side along X, mm.
    @param size_y Window side along Y, mm.
    @param thickness_mm Stencil thickness, mm.
    @return area / (perimeter x thickness) of the rounded window
        (`window_corner_radius`); 0 for a window without size.
    """
    radius = window_corner_radius(size_x, size_y)
    perimeter = 2 * (size_x + size_y) - (8 - 2 * math.pi) * radius
    if perimeter <= 0 or thickness_mm <= 0:
        return 0.0
    return rounded_box_area(size_x, size_y, radius) / (perimeter * thickness_mm)


#: Decimals an area ratio is shown with beside `STENCIL_AREA_RATIO_MIN`
#: (whose own value has two).
AREA_RATIO_DECIMALS = 2


def area_ratio_text(ratio: float) -> str:
    """@brief An area ratio as shown beside the IPC-7525 threshold: truncated DOWN to two decimals.

    @param ratio An IPC-7525 area ratio (`window_area_ratio`).
    @return The ratio floored to `AREA_RATIO_DECIMALS` decimals, written
        with exactly that many («0.65» for 0.6599 and for 0.655).
    @note Review of 2026-11-21, Q4-L2: rounded to nearest, a ratio in
        [0.655, 0.66) printed «0.66 below 0.66». Floored, a ratio below the
        threshold never prints equal to it, and one at or above it prints
        at least the threshold. The tolerance added before flooring is far
        below `FIT_EPS_MM` (the margin within which a ratio counts as
        reaching the threshold, `exposed_pad_layout`): it only absorbs the
        binary error of a decimal value (0.29 * 100 = 28.999999999999996),
        so 0.29 prints «0.29», while every ratio the layout calls below
        the threshold (more than `FIT_EPS_MM` under it) still floors below.
    """
    scale = 10 ** AREA_RATIO_DECIMALS
    floored = math.floor(float(ratio) * scale + 1e-9) / scale
    return f"{floored:.{AREA_RATIO_DECIMALS}f}"


@dataclass(frozen=True)
class PasteWindow:
    """@brief One paste window of a layout, in the land's own frame (mm).

    @param x Centre X along the land's local X, mm.
    @param y Centre Y along the land's local Y, mm.
    @param size_x Side along the land's local X, mm.
    @param size_y Side along the land's local Y, mm.
    """

    x: float
    y: float
    size_x: float
    size_y: float

    @property
    def corner_ratio(self) -> float:
        """@brief The KiCad `roundrect_rratio` of the window.

        @return `window_corner_radius` divided by the smaller side: 0.25 up
            to a 1 mm side, then 0.25 mm / side (0.221239 for 1.13 mm).
        """
        return window_corner_radius(self.size_x, self.size_y) / min(self.size_x, self.size_y)


@dataclass(frozen=True)
class ExposedPadLayout:
    """@brief Where the windows and vias of one land go, and what had to give way.

    @param windows The windows kept, in row-major order (rows along local Y).
    @param vias The centres of the vias kept, (x, y) in the land's frame, mm.
    @param asked_window The window size asked (from the coverage or typed),
        (x, y) mm; None without paste windows.
    @param reduced_windows Windows kept smaller than asked (to fit the
        copper or keep the via clearance).
    @param omitted_windows Windows left out: no positive size fits, or the
        size that fits is below the stencil's area ratio.
    @param omitted_vias Vias left out: their copper does not lie inside the land.
    @param land_area_mm2 The land's copper area, mm2.
    @param paste_area_mm2 The total area of the windows kept, mm2.
    @param unprintable_windows How many of `omitted_windows` a reduction
        made too small to print (`STENCIL_AREA_RATIO_MIN` at
        `ASSUMED_STENCIL_THICKNESS_MM`, or the asked window's ratio when
        lower) while some positive size of them does fit the copper and the
        via clearance. A window that fits at no size at all (a via hole at
        its centre) is omitted but not counted here (review 2026-11-21,
        R2-L1: the dialog called it «ridotta sotto il minimo stampabile»
        while the writer said no window fits).
    @param asked_below_ratio_windows How many of `windows` were kept at the
        asked size although their area ratio is below
        `STENCIL_AREA_RATIO_MIN` at `ASSUMED_STENCIL_THICKNESS_MM`: written
        as the user asked, flagged by the dialog (R2-L2).
    @param asked_ratio The IPC-7525 area ratio of the asked window at
        `ASSUMED_STENCIL_THICKNESS_MM`; None without paste windows.
    @param ratio_floor The least area ratio a REDUCED window of this land
        had to keep: min(`STENCIL_AREA_RATIO_MIN`, `asked_ratio`); None
        without paste windows. Stored per land so the dialog names the floor
        each land actually used (review 2026-11-21, P3-L2: it always said
        0.66, also when the floor was the asked window's lower ratio).
    """

    windows: Tuple[PasteWindow, ...] = ()
    vias: Tuple[Tuple[float, float], ...] = ()
    asked_window: Optional[Tuple[float, float]] = None
    reduced_windows: int = 0
    omitted_windows: int = 0
    omitted_vias: int = 0
    land_area_mm2: float = 0.0
    paste_area_mm2: float = 0.0
    unprintable_windows: int = 0
    asked_below_ratio_windows: int = 0
    asked_ratio: Optional[float] = None
    ratio_floor: Optional[float] = None

    @property
    def coverage(self) -> Optional[float]:
        """@brief The achieved paste coverage of the land.

        @return The windows' area over the land's copper area, a fraction
            (0.6241 for 4 x 4 windows of 1.13 mm on a 5.6 mm land); None when
            the treatment declares no paste windows.
        """
        if self.asked_window is None or self.land_area_mm2 <= 0:
            return None
        return self.paste_area_mm2 / self.land_area_mm2


def _centred(count: int, pitch: float) -> list:
    """Positions, mm, of `count` points `pitch` apart, centred on 0: exactly antisymmetric."""
    return [(index - (count - 1) / 2) * pitch for index in range(count)]


def _on_grid(value: float) -> float:
    """`value` rounded to PASTE_WINDOW_SIZE_GRID_MM, without float noise."""
    return round(round(value / PASTE_WINDOW_SIZE_GRID_MM) * PASTE_WINDOW_SIZE_GRID_MM, 9)


def _nm_up(value: float) -> float:
    """`value`, mm, rounded UP to KiCad's 1 nm (a size that must not fall below `value`), without float noise."""
    # The 1e-3 nm slack keeps a value already on the nm grid where it is.
    return round(math.ceil(value * 1e6 - 1e-3) / 1e6, 6)


def _window_fits(x: float, y: float, size_x: float, size_y: float, core: tuple, holes: Sequence,
                 hole_radius: float, clearance: Optional[float]) -> bool:
    """Whether a window lies inside the land's copper and keeps `clearance` from every hole.

    Exact: a convex window lies inside the convex copper exactly when the
    discs at its four corner centres do (`core_depth`), and its distance to a
    hole is the distance from the hole centre to its core rectangle minus
    both radii.
    """
    radius = window_corner_radius(size_x, size_y)
    hx, hy = size_x / 2 - radius, size_y / 2 - radius
    for cx in (x - hx, x + hx):
        for cy in (y - hy, y + hy):
            if core_depth(cx, cy, core) < radius - FIT_EPS_MM:
                return False
    if clearance is not None:
        for vx, vy in holes:
            gap = math.hypot(max(abs(vx - x) - hx, 0.0), max(abs(vy - y) - hy, 0.0)) - radius - hole_radius
            if gap < clearance - FIT_EPS_MM:
                return False
    return True


class _ViaBins:
    """The kept vias of a land in square bins, so a window is tested only against the vias within its reach.

    A via can constrain a window only when its hole comes within the
    clearance of the window at the ASKED size (every reduction is smaller):
    |dx| <= asked_x / 2 + hole radius + clearance, likewise along Y. Bins
    as wide as that reach hold every such via in the 3 x 3 bins around the
    window's centre (review 2026-11-21, F6-3: every window was tested against
    every via at every reduction step).
    """

    def __init__(self, vias: Sequence, reach_x: float, reach_y: float):
        """@brief Bin the vias for windows that reach a given distance from their centre.

        @param vias The kept vias, (x, y) mm in the land's frame.
        @param reach_x Farthest |dx|, mm, at which a via can constrain a window.
        @param reach_y Farthest |dy|, mm, likewise.
        """
        self.reach_x, self.reach_y = reach_x, reach_y
        # A bin at least as wide as the reach: the 3 x 3 neighbourhood covers it.
        self.cell = max(reach_x, reach_y, FIT_EPS_MM)
        self.bins: dict = {}
        for via in vias:
            self.bins.setdefault(self._key(via[0], via[1]), []).append(via)

    def _key(self, x: float, y: float) -> tuple:
        """The bin of a point."""
        return math.floor(x / self.cell), math.floor(y / self.cell)

    def near(self, x: float, y: float) -> list:
        """The vias that can constrain a window centred at (x, y), in no particular order."""
        ix, iy = self._key(x, y)
        found = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for via in self.bins.get((ix + dx, iy + dy), ()):
                    if abs(via[0] - x) <= self.reach_x and abs(via[1] - y) <= self.reach_y:
                        found.append(via)
        return found


def exposed_pad_layout(shape: str, length: float, width: float, treatment: ExposedPadTreatment,
                       corner_ratio: Optional[float] = None) -> ExposedPadLayout:
    """@brief Lay out the windows and vias of one land of an EP, in the land's own frame.

    @param shape The land's pad shape ("rect", "roundrect", "oval", "circle").
    @param length The land's size along its local X, mm.
    @param width The land's size along its local Y, mm.
    @param treatment The validated treatment of the EP.
    @param corner_ratio A roundrect land's corner ratio; None takes
        `core.package_geometry.ROUNDRECT_RRATIO`, the generated pads' one.
    @return The layout: positions centred on the land, symmetric about its
        centre (the grids are exactly antisymmetric and every fit test is
        symmetric), so it is right whatever the land's rotation or mirror.
    @note Vias first: a via is kept when its copper lies inside the land's
        copper (flush allowed, as the library places them). Windows then
        keep `via_clearance_mm` from the holes of the vias KEPT. Each window
        starts at the asked size and is reduced about its centre, keeping
        its proportions, by PASTE_WINDOW_SIZE_GRID_MM steps of its longer
        side until it fits; none is moved. A reduced window below the
        stencil area ratio (`STENCIL_AREA_RATIO_MIN`, or the asked window's
        own ratio when that is lower) is left out -- unless the window of
        EXACTLY that ratio (asked proportions, sides rounded up to KiCad's
        1 nm, so possibly off the 0.01 mm grid) fits: then that one is kept
        (review 2026-11-21, P3-L1: without it a land 0.01 mm larger could
        keep fewer windows). Pure.
    @note Checked against the KiCad library: a 5.6 mm square rect land with
        4 x 4 windows at 65 % gives 1.13 mm windows (as
        QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm); with the 5 x 5 vias of its
        ThermalVias variant (pitch 1.275, drill 0.2, pad 0.5) the four inner
        windows become 1.08 mm, as the library's -- while the library keeps
        1.08 mm on the outer windows too, over the holes of the edge vias,
        which the clearance here does not allow (they get smaller).
    @note Cost (review 2026-11-21, F6-3): the smallest reduction that fits
        is found by bisection, which gives the step a linear scan finds
        because fitting is monotone in the step (a smaller window, same
        centre, lies inside the larger one: inside the copper and farther
        from every hole); a window whose centre is outside the copper is
        left out at once (no window around it lies inside); each window is
        tested only against the vias within its reach (`_ViaBins`). The
        result is memoised on the arguments (all hashable and frozen), so
        the dialog's summary, its check and the writer share one layout;
        the memo is bounded in entries AND in windows plus vias held
        (`MEMO_MAX_ENTRIES`, `MEMO_MAX_ITEMS`; review 2026-11-21, R2-L4).
    @note A coverage whose window rounds to 0 mm on a side (a cell side
        times sqrt(coverage) below half PASTE_WINDOW_SIZE_GRID_MM) leaves
        every window out, never divides by a zero size (review 2026-11-21,
        F6-1: ZeroDivisionError in the dialog's slot ended the program).
    """
    if corner_ratio is None:
        from .package_geometry import ROUNDRECT_RRATIO
        corner_ratio = ROUNDRECT_RRATIO
    arguments = (str(shape), float(length), float(width), treatment, float(corner_ratio))
    try:
        hash(arguments)
    except TypeError:
        # A treatment holding an unhashable value (built by hand, not
        # validated): laid out without the memo.
        return _layout(*arguments)
    return _memo_layout(*arguments)


#: Most layouts the memo keeps. A COMPUTATIONAL bound, not a geometric one:
#: one dialog session needs the layouts of the lands of one EP for the
#: current fields (summary, check and writer share them), a footprint
#: refresh one per treated land.
MEMO_MAX_ENTRIES = 32

#: Most windows plus vias, summed over every layout the memo keeps. A
#: MEMORY bound (review 2026-11-21, R2-L4: `lru_cache(256)` could hold
#: hundreds of MB of 100 x 100 grids): a window or a via kept costs about
#: 160 bytes (tracemalloc on a 100 x 100 windows + 99 x 99 vias layout,
#: 3.2 MB for 19 801 items), so 50 000 items are about 8 MB -- two
#: layouts of the largest grids MAX_GRID_COUNT allows. A layout larger
#: than the whole budget is computed and returned, not kept.
MEMO_MAX_ITEMS = 50_000


class _LayoutMemo:
    """`_layout` memoised with least-recently-used eviction, bounded in entries and in items held.

    The layout is a pure function of hashable, frozen arguments and is
    itself frozen, so a kept layout can be handed out again as it is. The
    bookkeeping is under a lock (a generation worker and the GUI thread may
    lay out at once, as `functools.lru_cache` allowed); the layout itself is
    computed outside it, so two threads may compute the same one once each.
    """

    def __init__(self, max_entries: int, max_items: int):
        """@brief An empty memo.

        @param max_entries Most layouts kept.
        @param max_items Most windows plus vias summed over the layouts kept.
        """
        self.max_entries, self.max_items = max_entries, max_items
        self._entries: "collections.OrderedDict" = collections.OrderedDict()
        self._items = 0
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    @staticmethod
    def items_of(layout: ExposedPadLayout) -> int:
        """@brief The windows plus vias a layout holds: what the item budget counts.

        @param layout A layout.
        @return len(windows) + len(vias).
        """
        return len(layout.windows) + len(layout.vias)

    def __call__(self, *arguments) -> ExposedPadLayout:
        """@brief The layout of `arguments` (`_layout`'s), kept when it fits the budget.

        @param arguments shape, length, width, treatment, corner_ratio.
        @return The layout.
        """
        with self._lock:
            layout = self._entries.get(arguments)
            if layout is not None:
                self.hits += 1
                self._entries.move_to_end(arguments)
                return layout
            self.misses += 1
        layout = _layout(*arguments)
        size = self.items_of(layout)
        if size > self.max_items:
            return layout
        with self._lock:
            if arguments in self._entries:
                # Another thread kept the same layout meanwhile.
                return self._entries[arguments]
            self._entries[arguments] = layout
            self._items += size
            while len(self._entries) > self.max_entries or self._items > self.max_items:
                _key, dropped = self._entries.popitem(last=False)
                self._items -= self.items_of(dropped)
        return layout

    def cache_clear(self) -> None:
        """@brief Forget every kept layout (tests start from an empty memo)."""
        with self._lock:
            self._entries.clear()
            self._items = 0
            self.hits = self.misses = 0

    def cache_info(self) -> dict:
        """@brief What the memo holds now.

        @return {"entries", "items", "hits", "misses"}.
        """
        with self._lock:
            return {"entries": len(self._entries), "items": self._items, "hits": self.hits,
                    "misses": self.misses}


#: The one layout memo of the process (`exposed_pad_layout`).
_memo_layout = _LayoutMemo(MEMO_MAX_ENTRIES, MEMO_MAX_ITEMS)


def _layout(shape: str, length: float, width: float, treatment: ExposedPadTreatment,
            corner_ratio: float) -> ExposedPadLayout:
    """The body of `exposed_pad_layout`, without the memo."""
    core = land_core(shape, length, width, corner_ratio)
    land_area = rounded_box_area(2 * core[0] + 2 * core[2], 2 * core[1] + 2 * core[2], core[2])
    vias, omitted_vias, hole_radius = [], 0, 0.0
    if treatment.vias is not None:
        spec = treatment.vias
        hole_radius = float(spec.drill_mm) / 2
        reach = float(spec.diameter_mm) / 2
        for y in _centred(spec.rows, float(spec.pitch_y_mm)):
            for x in _centred(spec.columns, float(spec.pitch_x_mm)):
                if core_depth(x, y, core) >= reach - FIT_EPS_MM:
                    vias.append((x + 0.0, y + 0.0))
                else:
                    omitted_vias += 1
    if treatment.paste is None:
        return ExposedPadLayout(vias=tuple(vias), omitted_vias=omitted_vias, land_area_mm2=land_area)
    paste = treatment.paste
    cell_x, cell_y = length / paste.columns, width / paste.rows
    if paste.coverage is not None:
        scale = math.sqrt(float(paste.coverage))
        asked = (min(_on_grid(cell_x * scale), cell_x), min(_on_grid(cell_y * scale), cell_y))
        pitch = (cell_x, cell_y)
    else:
        asked = (float(paste.window_x_mm), float(paste.window_y_mm))
        pitch = (asked[0] + float(paste.gap_mm), asked[1] + float(paste.gap_mm))
    total = paste.rows * paste.columns
    # ONE printability floor for asked and reduced windows (R2-L2): the
    # IPC-7525 ratio, or the asked window's own when the user asked below it.
    # The asked window always passes it (step 0 is always usable).
    asked_ratio = window_area_ratio(*asked) if min(asked) > 0 else 0.0
    ratio_floor = min(STENCIL_AREA_RATIO_MIN, asked_ratio)
    if min(asked) <= FIT_EPS_MM:
        # No window can have a positive size: all are left out, and the
        # writer refuses the declaration (`generators.package.exposed_pad_pads`).
        return ExposedPadLayout(vias=tuple(vias), asked_window=asked, omitted_windows=total,
                                omitted_vias=omitted_vias, land_area_mm2=land_area, asked_ratio=asked_ratio,
                                ratio_floor=ratio_floor)
    clearance = None if paste.via_clearance_mm is None or not vias else float(paste.via_clearance_mm)
    bins = None
    if clearance is not None:
        slack = hole_radius + clearance + 2 * FIT_EPS_MM
        bins = _ViaBins(vias, asked[0] / 2 + slack, asked[1] / 2 + slack)
    longest = max(asked)
    # At this step the longer side reaches 0: no window, so the search ends there.
    last_step = int(math.ceil(longest / PASTE_WINDOW_SIZE_GRID_MM)) + 1

    def sizes(step: int) -> tuple:
        """The window reduced by `step` grid steps of its longer side, the other in proportion."""
        scale = (longest - step * PASTE_WINDOW_SIZE_GRID_MM) / longest
        return round(asked[0] * scale, 9), round(asked[1] * scale, 9)

    asked_below = asked_ratio < STENCIL_AREA_RATIO_MIN - FIT_EPS_MM

    def positive(size: tuple) -> bool:
        """Whether both sides of a window are larger than the fit noise."""
        return size[0] > FIT_EPS_MM and size[1] > FIT_EPS_MM

    def usable(size: tuple) -> bool:
        """Whether a window of this size may be written: a positive size whose ratio reaches the floor."""
        return positive(size) and window_area_ratio(*size) >= ratio_floor - FIT_EPS_MM

    # The last step whose window still has a positive size: the smallest
    # window there is, which fits whenever any positive size fits (fitting
    # only grows with the step).
    smallest_step = last_step
    while smallest_step > 0 and not positive(sizes(smallest_step)):
        smallest_step -= 1

    # The proportions of the floor window (P3-L1): with a coverage, the
    # CELL's -- the asked window is the cell scaled by sqrt(coverage) and
    # rounded to the 0.01 mm grid, so its proportions jump as the land
    # grows while the cell's stay those of the land; with an explicit size,
    # the size typed. ONE shape that does not change with the land size is
    # what keeps the count monotone: offering the asked window's
    # proportions as a second shape was measured to bring the jumps back
    # (6 in a sweep of 260 000 layouts, against 0 with the cell's alone).
    if paste.coverage is not None:
        scale = math.sqrt(float(paste.coverage))
        shape_x, shape_y = cell_x * scale, cell_y * scale
    else:
        shape_x, shape_y = asked

    def floor_window() -> Optional[tuple]:
        """The window of (shape_x, shape_y) proportions whose area ratio is the floor (P3-L1), or None.

        Used when the first fitting grid step falls below the floor: the
        exact floor size lies off the 0.01 mm grid. Found by bisection on
        the scale (the ratio grows with the scale), each side rounded UP to
        KiCad's 1 nm so the window keeps the floor. None when that window
        would be larger than the asked one on a side (it would not be a
        reduction). Independent of the window's place: computed once per
        layout. Without it the windows kept were not monotone in the land
        size: a land 0.01 mm larger could keep fewer windows, because the
        grid steps count from an asked size that itself jumps by 0.01 mm.
        """
        if shape_x <= 0 or shape_y <= 0:
            return None
        high_scale = min(asked[0] / shape_x, asked[1] / shape_y)
        if not usable((shape_x * high_scale, shape_y * high_scale)):
            return None
        low_scale = 0.0
        for _ in range(60):
            middle = (low_scale + high_scale) / 2
            if usable((shape_x * middle, shape_y * middle)):
                high_scale = middle
            else:
                low_scale = middle
        size = (min(_nm_up(shape_x * high_scale), asked[0]), min(_nm_up(shape_y * high_scale), asked[1]))
        return size if usable(size) else None

    # The floor window, computed on the first window that needs it.
    floor_memo: list = []

    windows, reduced, omitted, unprintable, area, asked_kept = [], 0, 0, 0, 0.0, 0
    for y in _centred(paste.rows, pitch[1]):
        for x in _centred(paste.columns, pitch[0]):
            if core_depth(x, y, core) < -FIT_EPS_MM:
                # The centre is outside the copper: so is every window around it.
                omitted += 1
                continue
            near = bins.near(x, y) if bins is not None else ()
            size = sizes(0)
            step = 0
            if not _window_fits(x, y, size[0], size[1], core, near, hole_radius, clearance):
                # The smallest step whose window fits or may not be written:
                # both only grow with the step, so bisection finds the
                # linear scan's step.
                low, high = 1, last_step
                while low < high:
                    middle = (low + high) // 2
                    size = sizes(middle)
                    if not usable(size) or _window_fits(x, y, size[0], size[1], core, near,
                                                        hole_radius, clearance):
                        high = middle
                    else:
                        low = middle + 1
                step, size = low, sizes(low)
                if not usable(size):
                    if not floor_memo:
                        floor_memo.append(floor_window())
                    exact = floor_memo[0]
                    if exact is not None and _window_fits(x, y, exact[0], exact[1], core, near, hole_radius,
                                                          clearance):
                        size = exact
                if not usable(size):
                    omitted += 1
                    # Unprintable only when a positive size does fit (R2-L1):
                    # the smallest window is the one to try. A window that
                    # fits at no size (a hole at its centre) is just omitted.
                    smallest = sizes(smallest_step)
                    unprintable += (smallest_step >= step and positive(smallest)
                                    and _window_fits(x, y, smallest[0], smallest[1], core, near, hole_radius,
                                                     clearance))
                    continue
            windows.append(PasteWindow(x + 0.0, y + 0.0, size[0], size[1]))
            area += rounded_box_area(size[0], size[1], window_corner_radius(size[0], size[1]))
            reduced += step > 0
            asked_kept += step == 0
    asked_below_kept = asked_kept if asked_below else 0
    return ExposedPadLayout(windows=tuple(windows), vias=tuple(vias), asked_window=asked, reduced_windows=reduced,
                            omitted_windows=omitted, omitted_vias=omitted_vias, land_area_mm2=land_area,
                            paste_area_mm2=area, unprintable_windows=unprintable,
                            asked_below_ratio_windows=asked_below_kept, asked_ratio=asked_ratio,
                            ratio_floor=ratio_floor)


def land_point(centre: Tuple[float, float], rotation_deg: float, x: float, y: float) -> Tuple[float, float]:
    """@brief A point of a land's own frame in the footprint frame, mm.

    @param centre The land's centre in the footprint frame, mm.
    @param rotation_deg The land's KiCad pad angle (counter-clockwise on
        screen, Y down), degrees.
    @param x Point X along the land's local X, mm.
    @param y Point Y along the land's local Y, mm.
    @return The point turned as KiCad turns the pad and moved to its centre,
        rounded to the file's 1 nm without a negative zero.
    """
    angle = math.radians(float(rotation_deg))
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    # KiCad's rotation of a pad (`package_geometry._rotate_kicad`).
    px, py = x * cos_a + y * sin_a, -x * sin_a + y * cos_a
    return (round(float(centre[0]) + px, 6) + 0.0, round(float(centre[1]) + py, 6) + 0.0)
