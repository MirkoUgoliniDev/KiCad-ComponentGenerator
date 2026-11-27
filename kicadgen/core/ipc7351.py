"""@brief IPC-7351 land-pattern calculation from toleranced terminal dimensions and transcribed tables.

HANDOFF «PIANO VOCE 25», wave B. Given the min/max of a package's terminal
dimensions (`core.tolerances.TerminalDimensions`, by ROLE, never by the
letter a drawing uses: JEDEC «L» is the foot length, IPC «L» the span) and
the IPC-7351 table values (`core.ipc7351_tables.Tables`), `calculate`
computes the outer span Z, the inner span G and the pad width X of one
pair of opposite terminal rows, rounds them as the tables say, and returns
an `IpcCalculation` that lists every input with its provenance, every table
value with its citation and every intermediate.

It refuses rather than guesses:

- a dimension printed without its limits raises `ToleranceMissing` naming
  the role (a tolerance is never assumed);
- a table value nobody has transcribed raises `IpcTableNotTranscribed`
  (the repository's tables are all None until a human fills them);
- dimensions that cannot describe a real package (opposite terminals that
  overlap, an inverted land, pads that merge along the row) raise
  `IpcInputRefused` with the reason.

Positions along the row and pad numbering stay those read from the
document: this module computes only the land across the row. The exposed
pad is NOT calculated (the record says so). Pure computation: no Qt, no
I/O, no part, brand or package name.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional

from ..services.messages import tx
from .ipc7351_tables import (CHIP_AT_BOUNDARY_KEY, CHIP_BOUNDARY_KEY, FABRICATION_KEY, LEAD_FORMS, LEVELS,
                             PITCH_BOUNDARY_KEY, PLACEMENT_KEY, ROUND_KINDS, IpcTableNotTranscribed, Tables,
                             courtyard_key, real_tables, round_to_increment)
from .tolerances import TerminalDimensions, ToleranceMissing, Toleranced

__all__ = ("AXES", "FORMULA_CHECKED_AGAINST_STANDARD", "InputValue", "IpcCalculation", "IpcInputRefused",
           "IpcTableNotTranscribed", "RECORD_KIND", "TableValue", "ToleranceMissing", "calculate")

#: Axes of the source frame a pair of opposite rows can face along: «x»
#: reads span_x, «y» reads span_y (`core.tolerances.DIMENSION_ROLES`).
AXES = ("x", "y")

#: False until a human has compared the formulas of `calculate` word for
#: word with the transcribed edition of the standard (HANDOFF «PIANO VOCE
#: 25»: «da verificare parola per parola sulla norma», to be checked word
#: for word). Every record and audit carries it.
FORMULA_CHECKED_AGAINST_STANDARD = False

#: Kind of the saved record (`IpcCalculation.as_record`).
RECORD_KIND = "ipc7351_land"
#: Version of the saved record's layout.
RECORD_SCHEMA = 1

#: Two lengths closer than this are equal, mm (below KiCad's 1 nm).
_EPSILON_MM = 1e-9

#: Formula of each intermediate, symbolic and language-neutral, for the audit.
_FORMULAS = {
    "CL": "Lmax - Lmin",
    "CT": "Tmax - Tmin",
    "CW": "Wmax - Wmin",
    "Smin_worst": "Lmin - 2*Tmax",
    "Smax_worst": "Lmax - 2*Tmin",
    "CS_worst": "Smax_worst - Smin_worst",
    "CS": "sqrt(CL^2 + 2*CT^2)",
    "Smin": "Smin_worst + (CS_worst - CS)/2",
    "Smax": "Smax_worst - (CS_worst - CS)/2",
    "RMS_Z": "sqrt(CL^2 + F^2 + P^2)",
    "RMS_G": "sqrt(CS^2 + F^2 + P^2)",
    "RMS_X": "sqrt(CW^2 + F^2 + P^2)",
    "Zmax": "Lmin + 2*Jt + RMS_Z",
    "Gmin": "Smax - 2*Jh - RMS_G",
    "Xmax": "Wmin + 2*Js + RMS_X",
    "Z": "round(Zmax)",
    "G": "round(Gmin)",
    "X": "round(Xmax)",
    "pad_length": "(Z - G)/2",
    "pad_centre": "(Z + G)/4",
}


class IpcInputRefused(ValueError):
    """@brief The calculation is refused: the inputs cannot describe a real package, or an attribute is unknown.

    `reason` is a stable code for the caller («inner_distance»,
    «land_inverted», «lands_merge», «land_width», «pads_overlap_along_row»,
    «pitch_conflict», «pullback_unknown»); the text is translated and never
    parsed.
    """

    def __init__(self, reason: str, message: str) -> None:
        """@brief Build the refusal.

        @param reason Stable reason code (see the class).
        @param message Translated text for the user.
        """
        #: Stable reason code.
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class InputValue:
    """@brief One dimension the calculation used, as read: role, label, limits, nominal, provenance."""
    #: Dimension role (`core.tolerances.DIMENSION_ROLES`).
    role: str
    #: Letter or name the drawing gives it, for the user only.
    label: str
    #: Smallest value, mm, or None.
    min_mm: Optional[float]
    #: Nominal value, mm, or None.
    nom_mm: Optional[float]
    #: Largest value, mm, or None.
    max_mm: Optional[float]
    #: Provenance word of the printed values («read», «derived», «estimated»).
    source: str
    #: True for a basic (theoretically exact) dimension.
    basic: bool

    @classmethod
    def of(cls, role: str, value: Toleranced) -> "InputValue":
        """@brief The audit form of one Toleranced.

        @param role The dimension's role.
        @param value The dimension.
        @return The InputValue.
        """
        return cls(role, value.label, value.min_mm, value.nom_mm, value.max_mm, value.source, value.basic)


@dataclass(frozen=True)
class TableValue:
    """@brief One table value the calculation used, with its citation."""
    #: Table key (`core.ipc7351_tables.REQUIRED_KEYS`).
    key: str
    #: The value: mm for a number, a word for a worded entry.
    value: object
    #: The citation on one line (`Citation.text`).
    citation: str


def _mm(value: Optional[float]) -> str:
    """Write a length for the audit: four decimals, «-» for None."""
    return "-" if value is None else f"{value:.4f}"


@dataclass(frozen=True)
class IpcCalculation:
    """@brief The land of one pair of opposite terminal rows, with every input, table value and intermediate.

    Lengths in mm. The pads of the two rows are centred at +pad_centre_mm
    and -pad_centre_mm along `axis`, pad_length_mm long along it and
    pad_width_mm wide across it; positions along the row are not computed.
    """
    #: One of LEAD_FORMS.
    lead_form: str
    #: Density level, one of LEVELS.
    level: str
    #: Axis of the source frame the rows face along, one of AXES.
    axis: str
    #: Fillet-table row used (`core.ipc7351_tables.TERMINAL_ROWS`).
    terminal_row: str
    #: Pitch along the row, mm, or None when not known (chips).
    pitch_mm: Optional[float]
    #: Every dimension used, in reading order.
    inputs: tuple
    #: Every table value used, in lookup order.
    table_values: tuple
    #: (name, value mm) of every intermediate, in computation order.
    intermediates: tuple
    #: Outer span of the land, rounded, mm.
    z_mm: float
    #: Inner span of the land, rounded, mm.
    g_mm: float
    #: Pad width, rounded, mm.
    x_mm: float
    #: Pad length along `axis`, (Z - G)/2, mm.
    pad_length_mm: float
    #: Pad width across `axis`, X, mm.
    pad_width_mm: float
    #: Distance of each pad centre from the land centre along `axis`, (Z + G)/4, mm.
    pad_centre_mm: float
    #: Courtyard excess of the lead form and level, mm.
    courtyard_excess_mm: float
    #: «not_calculated» when the package declares an exposed pad, else «absent».
    exposed_pad: str
    #: Whether pads were checked against the pitch along the row:
    #: «checked», «not_checked» (pitch unknown) or «not_applicable» (chip).
    row_overlap_check: str
    #: Provenance of the land: «derived» from read dimensions, «estimated»
    #: when any input was an estimate. Never «read».
    provenance: str
    #: Digest of the tables used (`Tables.digest`).
    tables_digest: str

    def intermediate(self, name: str) -> float:
        """@brief The value of one intermediate.

        @param name A name of the intermediates (e.g. «Zmax», «CS»).
        @return Its value, mm.
        @throws KeyError When the name is not an intermediate.
        """
        for key, value in self.intermediates:
            if key == name:
                return value
        raise KeyError(name)

    def audit_lines(self) -> list:
        """@brief Every step of the calculation, one line each, for the user to check.

        @return Lines: header, formula status, inputs with provenance, table
            values with citations, intermediates with their formulas,
            result, courtyard, row overlap check, exposed pad, provenance.
        """
        lines = [tx("IPC-7351 livello {level}, terminali {lead_form}, riga di tabella {row}, asse {axis}",
                    level=self.level, lead_form=self.lead_form, row=self.terminal_row, axis=self.axis)]
        if not FORMULA_CHECKED_AGAINST_STANDARD:
            lines.append(tx("Formule non ancora verificate parola per parola sul testo della norma"))
        for item in self.inputs:
            lines.append(tx("Ingresso {role} ({label}): min {min} / nom {nom} / max {max} mm, provenienza {source}",
                            role=item.role, label=item.label or "-", min=_mm(item.min_mm), nom=_mm(item.nom_mm),
                            max=_mm(item.max_mm), source=item.source))
        if self.pitch_mm is not None:
            lines.append(f"pitch = {_mm(self.pitch_mm)} mm")
        for item in self.table_values:
            value = _mm(item.value) if isinstance(item.value, float) else str(item.value)
            lines.append(tx("Tabella {key} = {value} ({citation})", key=item.key, value=value,
                            citation=item.citation))
        for name, value in self.intermediates:
            lines.append(f"{name} = {_FORMULAS.get(name, '?')} = {_mm(value)} mm")
        lines.append(tx("Risultato: Z {z} mm, G {g} mm, X {x} mm; piazzola {length} x {width} mm con centro a "
                        "±{centre} mm", z=_mm(self.z_mm), g=_mm(self.g_mm), x=_mm(self.x_mm),
                        length=_mm(self.pad_length_mm), width=_mm(self.pad_width_mm),
                        centre=_mm(self.pad_centre_mm)))
        lines.append(tx("Eccesso del courtyard: {value} mm", value=_mm(self.courtyard_excess_mm)))
        if self.row_overlap_check == "not_checked":
            lines.append(tx("Sovrapposizione delle piazzole lungo la fila non controllata: passo non noto"))
        if self.exposed_pad == "not_calculated":
            lines.append(tx("Pad esposto: non calcolato (fuori dal calcolo IPC-7351 di questo programma)"))
        lines.append(tx("Provenienza del risultato: {source}", source=self.provenance))
        return lines

    def as_record(self) -> dict:
        """@brief The JSON-able record of the calculation, for persistence.

        @return {"kind": RECORD_KIND, "schema", "formula_checked", the
            choices, "inputs" (by role), "table_values" (by key, with
            citation), "intermediates", the land, "courtyard_excess_mm",
            "exposed_pad", "row_overlap_check", "provenance", "tables_digest"}.
        """
        return {
            "kind": RECORD_KIND, "schema": RECORD_SCHEMA, "formula_checked": FORMULA_CHECKED_AGAINST_STANDARD,
            "lead_form": self.lead_form, "level": self.level, "axis": self.axis,
            "terminal_row": self.terminal_row, "pitch_mm": self.pitch_mm,
            "inputs": {item.role: {"label": item.label, "min_mm": item.min_mm, "nom_mm": item.nom_mm,
                                   "max_mm": item.max_mm, "source": item.source, "basic": item.basic}
                       for item in self.inputs},
            "table_values": {item.key: {"value": item.value, "citation": item.citation}
                             for item in self.table_values},
            "intermediates": {name: value for name, value in self.intermediates},
            "z_mm": self.z_mm, "g_mm": self.g_mm, "x_mm": self.x_mm, "pad_length_mm": self.pad_length_mm,
            "pad_width_mm": self.pad_width_mm, "pad_centre_mm": self.pad_centre_mm,
            "courtyard_excess_mm": self.courtyard_excess_mm, "exposed_pad": self.exposed_pad,
            "row_overlap_check": self.row_overlap_check, "provenance": self.provenance,
            "tables_digest": self.tables_digest,
        }


def _bad(name: str, value: object) -> ValueError:
    """Return the error for an argument outside its contract."""
    return ValueError(tx("IPC-7351: {name} non valido: {value!r}", name=name, value=value))


def _nominal(value: Toleranced, role: str) -> float:
    """Return a dimension's nominal, or the middle of its printed limits; never a guess beyond that."""
    if value.nom_mm is not None:
        return value.nom_mm
    low, high = value.limits(role)
    return (low + high) / 2


def _pitch(dimensions: TerminalDimensions, pitch_mm: Optional[float]) -> tuple:
    """Return (pitch mm or None, its Toleranced or None): the argument and the read pitch must agree."""
    if pitch_mm is not None and (isinstance(pitch_mm, bool) or not isinstance(pitch_mm, (int, float))
                                 or not math.isfinite(pitch_mm) or pitch_mm <= 0):
        raise _bad("pitch_mm", pitch_mm)
    read = dimensions.get("pitch")
    if read is None:
        return (None if pitch_mm is None else float(pitch_mm)), None
    read_value = _nominal(read, "pitch")
    if pitch_mm is not None and abs(read_value - pitch_mm) > 1e-6:
        raise IpcInputRefused("pitch_conflict", tx("IPC-7351: passo contraddittorio, {given} mm indicato e {read} "
                                                   "mm fra le quote", given=_mm(pitch_mm), read=_mm(read_value)))
    return read_value, read


def _pullback(dimensions: TerminalDimensions, has_pullback: Optional[bool]) -> bool:
    """Return whether flat no-lead terminals stop short of the body edge: given, or read from the pullback role."""
    if has_pullback is not None:
        if not isinstance(has_pullback, bool):
            raise _bad("has_pullback", has_pullback)
        return has_pullback
    read = dimensions.get("pullback")
    if read is not None:
        values = [value for value in (read.min_mm, read.nom_mm, read.max_mm) if value is not None]
        return any(value > _EPSILON_MM for value in values)
    raise IpcInputRefused("pullback_unknown", tx("IPC-7351: non è noto se i terminali senza piedino arretrano "
                                                 "dal bordo del corpo (pull-back); indicarlo prima del calcolo"))


def calculate(dimensions: Optional[TerminalDimensions], lead_form: str, level: str,
              pitch_mm: Optional[float] = None, *, axis: str = "x", has_pullback: Optional[bool] = None,
              tables: Optional[Tables] = None) -> IpcCalculation:
    """@brief Compute the IPC-7351 land of one pair of opposite terminal rows.

    Roles used (never letters): L = `span_<axis>` (terminal tip to terminal
    tip across the two rows), T = `terminal_length` (the foot or
    termination length along the axis), W = `terminal_width` (across the
    terminal, along its row); `pitch` or `pitch_mm` along the row.

    Formulas (HANDOFF «PIANO VOCE 25»; they MUST be checked word for word
    against the transcribed edition of the standard by its transcriber --
    see FORMULA_CHECKED_AGAINST_STANDARD):

    - CL = Lmax - Lmin, CT = Tmax - Tmin, CW = Wmax - Wmin;
    - S, the inner distance between opposite terminals, worst case
      Smin_worst = Lmin - 2 Tmax, Smax_worst = Lmax - 2 Tmin; its RMS
      tolerance CS = sqrt(CL^2 + 2 CT^2) (L and the two T as independent
      tolerances) replaces the worst-case CS_worst = CL + 2 CT, the range
      shrinking symmetrically: Smin = Smin_worst + (CS_worst - CS)/2,
      Smax = Smax_worst - (CS_worst - CS)/2;
    - Zmax = Lmin + 2 Jt + sqrt(CL^2 + F^2 + P^2);
    - Gmin = Smax - 2 Jh - sqrt(CS^2 + F^2 + P^2);
    - Xmax = Wmin + 2 Js + sqrt(CW^2 + F^2 + P^2);
    - Z, G, X rounded with the tables' increment and direction;
      pad length (Z - G)/2, pad centres at ±(Z + G)/4, pad width X.

    @param dimensions The package's toleranced dimensions by role.
    @param lead_form One of LEAD_FORMS: «gull_wing», «j_lead», «chip»,
        «flat_no_lead».
    @param level Density level, one of LEVELS.
    @param pitch_mm Pitch along the row, mm, when not among the dimensions
        (a read `pitch` and this must agree). Required for gull-wing leads
        (it chooses the table row); used by the other multi-terminal forms
        to check that adjacent pads do not merge; unused for chips.
    @param axis «x» or «y»: which span the two rows face across.
    @param has_pullback For flat no-lead terminals: whether they stop short
        of the body edge. None reads the `pullback` role (a positive value
        means yes, zero means no); with neither the calculation is refused.
    @param tables The table values; None for the repository's
        (`core.ipc7351_tables.REAL_TABLES`, untranscribed: always refused).
    @return The IpcCalculation, provenance «derived» or «estimated».
    @throws ToleranceMissing When a role is not declared or a limit it
        needs is unknown (a nominal alone is never widened by an assumed
        tolerance).
    @throws IpcTableNotTranscribed When a table value is not transcribed.
    @throws IpcInputRefused When the dimensions cannot describe a real
        package (opposite terminals overlap: S <= 0; G <= 0; G >= Z; pad
        width <= 0 or not below the pitch), the read and given pitches disagree, or
        the pull-back of flat no-lead terminals is unknown.
    @throws ValueError When an argument is outside its contract.
    @note The chip row is chosen on the span's nominal along the axis (the
        chip length), as the citation of the boundary asks the transcriber
        to confirm. The exposed pad is not calculated: `exposed_pad` says
        «not_calculated» when one is declared.
    """
    if lead_form not in LEAD_FORMS:
        raise _bad("lead_form", lead_form)
    if level not in LEVELS:
        raise _bad("level", level)
    if axis not in AXES:
        raise _bad("axis", axis)
    if tables is None:
        tables = real_tables()
    if not isinstance(tables, Tables):
        raise _bad("tables", tables)
    span_role = f"span_{axis}"
    if dimensions is None:
        raise ToleranceMissing(span_role, "absent")
    if not isinstance(dimensions, TerminalDimensions):
        raise _bad("dimensions", dimensions)

    # Inputs first: what the user can fix is reported before what the
    # repository lacks.
    l_min, l_max = dimensions.limits(span_role)
    t_min, t_max = dimensions.limits("terminal_length")
    w_min, w_max = dimensions.limits("terminal_width")
    used = [(span_role, dimensions.get(span_role)), ("terminal_length", dimensions.get("terminal_length")),
            ("terminal_width", dimensions.get("terminal_width"))]
    pitch, pitch_read = (None, None) if lead_form == "chip" else _pitch(dimensions, pitch_mm)
    if pitch_read is not None:
        used.append(("pitch", pitch_read))
    if lead_form == "gull_wing" and pitch is None:
        raise ToleranceMissing("pitch", "absent")
    pullback = _pullback(dimensions, has_pullback) if lead_form == "flat_no_lead" else None

    steps = []

    def step(name: str, value: float) -> float:
        """Record one intermediate, cleaned to 1e-9 mm, and return the unrounded value."""
        steps.append((name, round(value, 9) + 0.0))
        return value

    cl, ct, cw = step("CL", l_max - l_min), step("CT", t_max - t_min), step("CW", w_max - w_min)
    s_min_worst = step("Smin_worst", l_min - 2 * t_max)
    s_max_worst = step("Smax_worst", l_max - 2 * t_min)
    if s_min_worst <= _EPSILON_MM:
        # Opposite terminals would touch or overlap within the printed
        # limits: no real package; typically a foot length read as the span
        # or the span read as a foot length (JEDEC «L» against IPC «L»).
        raise IpcInputRefused("inner_distance", tx(
            "IPC-7351: distanza interna fra i terminali opposti non positiva (S min {s} mm): la campata "
            "({span}) e la lunghezza del terminale (terminal_length) non sono coerenti; la campata va da punta a "
            "punta dei terminali, la lunghezza del terminale è quella del solo piedino", s=_mm(s_min_worst),
            span=span_role))
    cs_worst = step("CS_worst", s_max_worst - s_min_worst)
    cs = step("CS", math.sqrt(cl ** 2 + 2 * ct ** 2))
    shrink = (cs_worst - cs) / 2
    # Smin is recorded for the audit only: G uses the maximum.
    step("Smin", s_min_worst + shrink)
    s_max = step("Smax", s_max_worst - shrink)

    # Tables: every value with its citation.
    table_values = []

    def cite(key: str, value) -> None:
        """Record one table value with its citation."""
        table_values.append(TableValue(key, value, tables.entry(key).citation.text()))

    chip_size = _nominal(dimensions.get(span_role), span_role) if lead_form == "chip" else None
    row = tables.terminal_row(lead_form, pitch_mm=pitch, chip_size_mm=chip_size, has_pullback=pullback)
    if lead_form == "gull_wing":
        cite(PITCH_BOUNDARY_KEY, tables.value(PITCH_BOUNDARY_KEY))
    elif lead_form == "chip":
        cite(CHIP_BOUNDARY_KEY, tables.value(CHIP_BOUNDARY_KEY))
        if abs(chip_size - tables.value(CHIP_BOUNDARY_KEY)) <= _EPSILON_MM:
            cite(CHIP_AT_BOUNDARY_KEY, tables.text(CHIP_AT_BOUNDARY_KEY))
    goals = tables.fillet_goals(row, level)
    for key, value in zip(goals.keys, (goals.jt, goals.jh, goals.js)):
        cite(key, value)
    fabrication, placement = tables.fabrication_tolerance(), tables.placement_tolerance()
    cite(FABRICATION_KEY, fabrication)
    cite(PLACEMENT_KEY, placement)
    round_offs = {}
    for kind in ROUND_KINDS:
        round_offs[kind] = tables.round_off(kind)
        cite(round_offs[kind].keys[0], round_offs[kind].increment_mm)
        cite(round_offs[kind].keys[1], round_offs[kind].direction)
    courtyard = tables.courtyard_excess(lead_form, level)
    cite(courtyard_key(lead_form, level), courtyard)

    rms_z = step("RMS_Z", math.sqrt(cl ** 2 + fabrication ** 2 + placement ** 2))
    rms_g = step("RMS_G", math.sqrt(cs ** 2 + fabrication ** 2 + placement ** 2))
    rms_x = step("RMS_X", math.sqrt(cw ** 2 + fabrication ** 2 + placement ** 2))
    z_max = step("Zmax", l_min + 2 * goals.jt + rms_z)
    g_min = step("Gmin", s_max - 2 * goals.jh - rms_g)
    x_max = step("Xmax", w_min + 2 * goals.js + rms_x)
    z = step("Z", round_to_increment(z_max, round_offs["Z"].increment_mm, round_offs["Z"].direction))
    g = step("G", round_to_increment(g_min, round_offs["G"].increment_mm, round_offs["G"].direction))
    x = step("X", round_to_increment(x_max, round_offs["X"].increment_mm, round_offs["X"].direction))
    if g >= z - _EPSILON_MM:
        raise IpcInputRefused("land_inverted", tx(
            "IPC-7351: G ({g} mm) non minore di Z ({z} mm): piazzola di lunghezza nulla o negativa; controllare "
            "le quote dei terminali", g=_mm(g), z=_mm(z)))
    if g <= _EPSILON_MM:
        raise IpcInputRefused("lands_merge", tx(
            "IPC-7351: G ({g} mm) non positivo: le piazzole delle file opposte si toccherebbero; controllare le "
            "quote dei terminali", g=_mm(g)))
    if x <= _EPSILON_MM:
        raise IpcInputRefused("land_width", tx(
            "IPC-7351: larghezza della piazzola X ({x} mm) non positiva; controllare le quote dei terminali",
            x=_mm(x)))
    if lead_form == "chip":
        overlap = "not_applicable"
    elif pitch is None:
        overlap = "not_checked"
    else:
        overlap = "checked"
        if x >= pitch - _EPSILON_MM:
            # The standard trims such pads to keep a clearance; that rule is
            # not transcribed, so the program refuses instead of trimming.
            raise IpcInputRefused("pads_overlap_along_row", tx(
                "IPC-7351: larghezza della piazzola X ({x} mm) non minore del passo ({pitch} mm): le piazzole "
                "vicine si unirebbero; la regola di riduzione della norma non è trascritta", x=_mm(x),
                pitch=_mm(pitch)))
    pad_length = step("pad_length", (z - g) / 2)
    pad_centre = step("pad_centre", (z + g) / 4)

    exposed = "not_calculated" if (dimensions.get("ep_x") is not None or dimensions.get("ep_y") is not None) \
        else "absent"
    provenance = "estimated" if any(value.source == "estimated" for _role, value in used) else "derived"
    return IpcCalculation(
        lead_form=lead_form, level=level, axis=axis, terminal_row=row, pitch_mm=pitch,
        inputs=tuple(InputValue.of(role, value) for role, value in used), table_values=tuple(table_values),
        intermediates=tuple(steps), z_mm=round(z, 6) + 0.0, g_mm=round(g, 6) + 0.0, x_mm=round(x, 6) + 0.0,
        pad_length_mm=round(pad_length, 6) + 0.0, pad_width_mm=round(x, 6) + 0.0,
        pad_centre_mm=round(pad_centre, 6) + 0.0, courtyard_excess_mm=courtyard, exposed_pad=exposed,
        row_overlap_check=overlap, provenance=provenance, tables_digest=tables.digest())
