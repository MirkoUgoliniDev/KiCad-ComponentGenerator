"""@brief Toleranced dimensions: a printed value with its minimum, nominal and maximum, never an assumed tolerance.

A mechanical drawing prints most package dimensions as a range (min / nom /
max columns, «5.0 ±0.1») and a few as basic (theoretically exact, «1.27
BSC»). A land-pattern calculation (IPC-7351, HANDOFF «PIANO VOCE 25») and the
estimated through-hole of a terminal at its largest section (item 23) need
the LIMITS, not the nominal. This module keeps them as read:

- `Toleranced` holds min, nominal and max of one dimension, each optional;
  `limits()` raises `ToleranceMissing` when a limit is not known -- a
  tolerance is NEVER assumed (no «±0.05 by default»);
- `TerminalDimensions` maps a dimension ROLE (DIMENSION_ROLES: what the value
  is, not the letter a drawing gives it, since JEDEC «L» and IPC «L» are
  different lengths) to its `Toleranced`.

All lengths are in mm, after the program's unit conversion. Pure data and
validation: no Qt, no I/O, no part or package name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Optional

from ..services.messages import tx
from .tht_estimates import SOURCE_WORDS

#: Dimension roles of a package's terminals and body, mm, in the order a
#: saved mapping lists them. Spans are lead tip to lead tip (or terminal
#: end to terminal end) along the source frame's X and Y axes -- the frame
#: of the pad coordinates as declared (`PackageGeometry.pins`), before view
#: mirroring and orientation; body_x/body_y the body's plan sizes on the
#: same axes; terminal_width (across a terminal, along its row) and
#: terminal_length (along a terminal, the foot/land length); pitch between
#: adjacent terminals of a row (never the row spacing); height_max the
#: seated height; standoff the body's clearance above the board; ep_x/ep_y
#: the exposed pad's sizes; pullback of a no-lead terminal from the body
#: edge; lead_diameter, lead_width, lead_thickness of a through-hole
#: terminal's section.
DIMENSION_ROLES = ("span_x", "span_y", "body_x", "body_y", "terminal_width", "terminal_length", "pitch",
                   "height_max", "standoff", "ep_x", "ep_y", "pullback", "lead_diameter", "lead_width",
                   "lead_thickness")

#: Keys a Toleranced mapping may carry. "tol_mm" is the half-width of a
#: symmetric printed tolerance («5.0 ±0.1»: nom_mm 5.0, tol_mm 0.1), turned
#: into min and max on reading and never written back.
_MAPPING_KEYS = ("min_mm", "nom_mm", "max_mm", "tol_mm", "basic", "source", "label", "nom_source")

#: KiCad's internal unit, mm (1 nm): limits computed from a printed
#: tolerance are rounded to it, and orders between values absorb half of it.
_KICAD_UNIT_MM = 1e-6


class ToleranceMissing(ValueError):
    """@brief A limit of a dimension is asked for and the document did not give it.

    Raised instead of assuming a tolerance: the caller asks the user, reads
    the document again, or says that its result cannot be computed.
    """

    def __init__(self, role: str, side: str) -> None:
        """@brief Build the error naming the dimension and the missing limit.

        @param role The dimension's role (DIMENSION_ROLES) or label.
        @param side "min", "max" or "both"; "absent" when the dimension
            itself is not declared.
        """
        #: The dimension's role or label.
        self.role = role
        #: Which limit is missing: "min", "max", "both" or "absent".
        self.side = side
        if side == "absent":
            text = tx("{role}: quota non dichiarata; il programma non la presume", role=role)
        elif side == "min":
            text = tx("{role}: valore minimo non noto; il programma non presume una tolleranza", role=role)
        elif side == "max":
            text = tx("{role}: valore massimo non noto; il programma non presume una tolleranza", role=role)
        else:
            text = tx("{role}: valori minimo e massimo non noti (solo il nominale); il programma non presume "
                      "una tolleranza", role=role)
        super().__init__(text)


def _length(value, role: str, key: str) -> Optional[float]:
    """Return `value` as a finite float >= 0, None for None; refuse booleans, texts and non-finite numbers."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(tx("{role}: {field} deve essere un numero finito non negativo", role=role, field=key))
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(tx("{role}: {field} deve essere un numero finito non negativo",
                            role=role, field=key)) from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(tx("{role}: {field} deve essere un numero finito non negativo", role=role, field=key))
    # -0.0 and 0.0 are one value: one written form.
    return number + 0.0


def _checked(min_mm, nom_mm, max_mm, basic, source, label, nom_source, role: str) -> tuple:
    """Validate the fields of one Toleranced and return them normalised (floats, "" for no nominal source)."""
    low, nominal, high = (_length(min_mm, role, "min_mm"), _length(nom_mm, role, "nom_mm"),
                          _length(max_mm, role, "max_mm"))
    if not isinstance(basic, bool):
        raise ValueError(tx("{role}: basic deve essere true o false", role=role))
    if not isinstance(source, str) or source not in SOURCE_WORDS:
        raise ValueError(tx("{role}: provenienza non valida: {word!r}", role=role, word=source))
    if not isinstance(nom_source, str) or (nom_source and nom_source not in SOURCE_WORDS):
        raise ValueError(tx("{role}: provenienza non valida: {word!r}", role=role, word=nom_source))
    if not isinstance(label, str):
        raise ValueError(tx("{role}: label deve essere un testo", role=role))
    if low is None and nominal is None and high is None:
        raise ValueError(tx("{role}: nessun valore dichiarato", role=role))
    if basic:
        # A basic dimension is theoretically exact (ASME Y14.5 / ISO 1101
        # «theoretically exact dimension»): its tolerance lives elsewhere
        # (position), so own limits contradict it.
        if nominal is None:
            raise ValueError(tx("{role}: una quota base (BSC) richiede il valore nominale", role=role))
        if low is not None or high is not None:
            raise ValueError(tx("{role}: una quota base (BSC) non ha limiti propri", role=role))
    tolerance = _KICAD_UNIT_MM / 2
    if low is not None and high is not None and low > high + tolerance:
        raise ValueError(tx("{role}: minimo {low} maggiore del massimo {high}", role=role, low=low, high=high))
    if nominal is not None and ((low is not None and nominal < low - tolerance)
                                or (high is not None and nominal > high + tolerance)):
        raise ValueError(tx("{role}: nominale {nominal} fuori dai limiti {low} - {high}", role=role,
                            nominal=nominal, low="-" if low is None else low, high="-" if high is None else high))
    # The nominal's own source only means something with a nominal.
    return low, nominal, high, basic, source, label, (nom_source if nominal is not None else "")


@dataclass(frozen=True)
class Toleranced:
    """@brief One dimension as printed: minimum, nominal and maximum, mm, each optional.

    At least one value is given. A dimension with only a nominal is legal
    (many drawings print only that) but has no limits: `limits()` raises
    `ToleranceMissing` instead of assuming a tolerance.
    """
    #: Smallest value, mm (>= 0), or None when not printed.
    min_mm: Optional[float]
    #: Nominal value, mm (>= 0), or None when not printed and not derivable.
    nom_mm: Optional[float]
    #: Largest value, mm (>= 0), or None when not printed (a «max» quote has
    #: only this).
    max_mm: Optional[float]
    #: True for a basic dimension (BSC, theoretically exact): nominal only,
    #: and `limits()` returns (nominal, nominal).
    basic: bool = False
    #: Provenance of the printed values, a word of
    #: `core.tht_estimates.SOURCE_WORDS` («read», «derived», «estimated»).
    source: str = "read"
    #: The letter or name the drawing gives the value («E1», «b»), for the
    #: user; never used to decide what the value is (the role does).
    label: str = ""
    #: Provenance of the nominal when it differs from `source`: «derived»
    #: when the program computed it as the middle of the printed limits.
    #: "" means «same as `source`».
    nom_source: str = ""

    def __post_init__(self) -> None:
        """@brief Validate and normalise the values (floats, -0.0 as 0.0).

        @throws ValueError When a value is not None and not a finite
            number >= 0 (booleans and texts included), no value is given,
            min > max, the nominal lies outside the limits, a basic
            dimension has limits or no nominal, or a provenance word or the
            label is out of contract.
        """
        values = _checked(self.min_mm, self.nom_mm, self.max_mm, self.basic, self.source, self.label,
                          self.nom_source, self.label or "?")
        for name, value in zip(("min_mm", "nom_mm", "max_mm", "basic", "source", "label", "nom_source"),
                               values):
            object.__setattr__(self, name, value)

    def minimum(self, role: str = "") -> float:
        """@brief The smallest value, mm.

        @param role Name of the dimension in the error; "" uses the label.
        @return `min_mm`; the nominal of a basic dimension.
        @throws ToleranceMissing When the minimum is not known.
        """
        if self.basic:
            return self.nom_mm
        if self.min_mm is None:
            raise ToleranceMissing(role or self.label or "?", "min")
        return self.min_mm

    def maximum(self, role: str = "") -> float:
        """@brief The largest value, mm.

        @param role Name of the dimension in the error; "" uses the label.
        @return `max_mm`; the nominal of a basic dimension.
        @throws ToleranceMissing When the maximum is not known.
        """
        if self.basic:
            return self.nom_mm
        if self.max_mm is None:
            raise ToleranceMissing(role or self.label or "?", "max")
        return self.max_mm

    def limits(self, role: str = "") -> tuple:
        """@brief Both limits, (min, max) in mm.

        @param role Name of the dimension in the error; "" uses the label.
        @return (min_mm, max_mm); (nominal, nominal) for a basic dimension.
        @throws ToleranceMissing When a limit is not known: side "both" when
            only the nominal exists, else the missing side. Never a guess.
        """
        if not self.basic and self.min_mm is None and self.max_mm is None:
            raise ToleranceMissing(role or self.label or "?", "both")
        return (self.minimum(role), self.maximum(role))

    def tolerance_mm(self, role: str = "") -> float:
        """@brief The total tolerance, max - min, mm (IPC-7351's «C» of a dimension).

        @param role Name of the dimension in the error; "" uses the label.
        @return max - min, rounded to KiCad's 1 nm; 0.0 for a basic dimension.
        @throws ToleranceMissing When a limit is not known.
        """
        low, high = self.limits(role)
        return round(high - low, 6) + 0.0

    def has_limits(self) -> bool:
        """@brief Whether both limits are known (or the dimension is basic).

        @return True when `limits()` would not raise.
        """
        return self.basic or (self.min_mm is not None and self.max_mm is not None)

    def to_dict(self) -> dict:
        """@brief The saved form, equal to `dataclasses.asdict(self)`.

        @return {"min_mm", "nom_mm", "max_mm", "basic", "source", "label",
            "nom_source"}; `from_mapping` reads it back unchanged.
        """
        return {"min_mm": self.min_mm, "nom_mm": self.nom_mm, "max_mm": self.max_mm, "basic": self.basic,
                "source": self.source, "label": self.label, "nom_source": self.nom_source}

    @classmethod
    def from_mapping(cls, raw, role: str = "") -> "Toleranced":
        """@brief Build a Toleranced from its saved form or from a printed reading.

        @param raw A Toleranced (returned as it is), or a mapping with any of
            "min_mm", "nom_mm", "max_mm" (numbers or null), "tol_mm" (the
            half-width of a symmetric printed tolerance, with "nom_mm" and
            without limits), "basic", "source", "label", "nom_source".
        @param role Name of the dimension in error messages.
        @return The validated Toleranced. «5.0 ±0.1» (nom 5.0, tol 0.1) gives
            min 4.9 and max 5.1 with the given source (default «read»: the
            tolerance is printed). Limits without a nominal give the middle
            of the two as nominal, with nom_source «derived».
        @throws ValueError When `raw` is not a mapping, carries an unknown
            key, a «tol_mm» without a nominal or together with a limit, a
            tolerance wider than the nominal (a negative minimum), or values
            out of contract (see `Toleranced.__post_init__`).
        """
        if isinstance(raw, Toleranced):
            return raw
        name = role or "?"
        if not isinstance(raw, dict):
            raise ValueError(tx("{role}: deve essere un oggetto", role=name))
        unknown = sorted(str(key) for key in raw if key not in _MAPPING_KEYS)
        if unknown:
            raise ValueError(tx("{role}: chiave non ammessa: {key}", role=name, key=", ".join(unknown)))
        low, nominal, high = raw.get("min_mm"), raw.get("nom_mm"), raw.get("max_mm")
        source = raw.get("source", "read")
        nom_source = raw.get("nom_source") or ""
        if raw.get("tol_mm") is not None:
            tol = _length(raw["tol_mm"], name, "tol_mm")
            nominal_value = _length(nominal, name, "nom_mm")
            if nominal_value is None or low is not None or high is not None:
                raise ValueError(tx("{role}: tolleranza ± da usare con il solo valore nominale", role=name))
            if nominal_value - tol < -_KICAD_UNIT_MM / 2:
                raise ValueError(tx("{role}: {field} deve essere un numero finito non negativo",
                                    role=name, field="min_mm"))
            # The limits are what the drawing printed (nominal and its ±):
            # they keep the given source; rounding to 1 nm drops float noise.
            low, high = max(round(nominal_value - tol, 6), 0.0), round(nominal_value + tol, 6)
        elif nominal is None and low is not None and high is not None:
            # Validate the limits before deriving anything from them.
            low_value, high_value = _length(low, name, "min_mm"), _length(high, name, "max_mm")
            if low_value <= high_value + _KICAD_UNIT_MM / 2:
                nominal = round((low_value + high_value) / 2, 6)
                nom_source = "derived"
        label = raw.get("label", "")
        if label is None:
            label = ""
        basic = raw.get("basic", False)
        if basic is None:
            basic = False
        values = _checked(low, nominal, high, basic, source, label, nom_source, name)
        return cls(*values)


@dataclass(frozen=True)
class TerminalDimensions:
    """@brief The toleranced dimensions of a package, by role (DIMENSION_ROLES), mm.

    Saved through `dataclasses.asdict` as {"roles": {role: Toleranced
    mapping}}, roles in DIMENSION_ROLES order; read back by `from_mapping`.
    """
    #: role -> Toleranced; a mapping value is converted, the order is
    #: normalised to DIMENSION_ROLES, the dict is a private copy.
    roles: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        """@brief Validate the roles and take a private, ordered copy.

        @throws ValueError When `roles` is not a mapping, a role is not in
            DIMENSION_ROLES, or a value is not a valid Toleranced or mapping.
        """
        if not isinstance(self.roles, dict):
            raise ValueError(tx("{role}: deve essere un oggetto", role="terminal_dimensions"))
        unknown = sorted(str(role) for role in self.roles if role not in DIMENSION_ROLES)
        if unknown:
            raise ValueError(tx("ruolo di quota sconosciuto: {role}", role=", ".join(unknown)))
        clean = {role: Toleranced.from_mapping(self.roles[role], role)
                 for role in DIMENSION_ROLES if role in self.roles}
        object.__setattr__(self, "roles", clean)

    def __hash__(self) -> int:
        """@brief Hash of the ordered (role, Toleranced) pairs.

        @return The hash; equal objects hash equally.
        """
        return hash(tuple(self.roles.items()))

    def get(self, role: str) -> Optional[Toleranced]:
        """@brief The dimension of one role.

        @param role One of DIMENSION_ROLES.
        @return Its Toleranced, or None when it is not declared.
        """
        return self.roles.get(role)

    def limits(self, role: str) -> tuple:
        """@brief The (min, max) of one role, mm.

        @param role One of DIMENSION_ROLES.
        @return `Toleranced.limits` of the role.
        @throws ToleranceMissing When the role is not declared (side
            "absent") or a limit is unknown.
        """
        value = self.roles.get(role)
        if value is None:
            raise ToleranceMissing(role, "absent")
        return value.limits(role)

    def to_dict(self) -> dict:
        """@brief The saved form, equal to `dataclasses.asdict(self)`.

        @return {"roles": {role: Toleranced.to_dict()}} in DIMENSION_ROLES order.
        """
        return {"roles": {role: value.to_dict() for role, value in self.roles.items()}}

    @classmethod
    def from_mapping(cls, raw) -> Optional["TerminalDimensions"]:
        """@brief Build the dimensions from their saved form or a plain role mapping.

        @param raw None; a TerminalDimensions (returned as it is); the saved
            form {"roles": {...}}; or a plain {role: mapping} (the shape a
            reading would give).
        @return None for None or for no role at all (one form for «nothing
            declared», so a geometry without dimensions saves and hashes as
            before they existed); else the validated object.
        @throws ValueError When `raw` is not a mapping or a role or value is
            out of contract (see `__post_init__`).
        """
        if raw is None or isinstance(raw, TerminalDimensions):
            return raw if (raw is None or raw.roles) else None
        if not isinstance(raw, dict):
            raise ValueError(tx("{role}: deve essere un oggetto", role="terminal_dimensions"))
        roles = raw["roles"] if set(raw) == {"roles"} else raw
        if roles is None:
            return None
        if not isinstance(roles, dict):
            raise ValueError(tx("{role}: deve essere un oggetto", role="terminal_dimensions"))
        result = cls(dict(roles))
        return result if result.roles else None
