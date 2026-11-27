"""@brief Through-hole lead sections, the hole and pad ESTIMATED from them, and their provenance words.

A drawing of a through-hole part usually quotes its terminals (a round pin
of a given diameter, a flat blade of a given width and thickness), not the
holes of the board. When no hole is printed, the program derives hole and pad
from the terminal with the ONE rule of this module, so the same drawing gives
the same pads at every run, and every value obtained this way is marked per
pad (`sources`) instead of passing for a measure.

Data contract of one pin mapping (`package_geometry["pins"][i]`), all
lengths in mm:

    "lead":    {"shape": "round", "diameter_mm": d}
            or {"shape": "flat", "width_mm": w, "thickness_mm": t}
               each dimension "<x>_mm" may carry its printed limits
               "<x>_min_mm" and/or "<x>_max_mm" (2026-11-19, optional):
               {"shape": "round", "diameter_mm": 0.5, "diameter_max_mm": 0.55}
    "sources": {"drill_mm": s, "pad_size": s, "shape": s, "lead": s}
               with s in "read" | "derived" | "estimated"; any key may be missing.

All are optional: a mapping without them (a project saved before
2026-11-10, a lead without limits saved before 2026-11-19) behaves exactly
as before, with no mark and no finding.

The hole estimated from a terminal is made from its MAXIMUM section when the
drawing prints it (a lead at the top of its tolerance must still pass), and
from the nominal otherwise -- then the estimate says that the maximum is
unknown (`hole_estimate`). The allowance, the drill step and the estimated
land come from a FABRICATION PROFILE (`core.fab_profiles`), the program's
former constants being the default profile.

Everything here is pure geometry on declared sections: no part name, no
package family, no threshold tuned to a component.
"""

from __future__ import annotations

import math
from typing import NamedTuple, Optional

from ..services.messages import tx
from .fab_profiles import DEFAULT_PROFILE, FabProfile, resolved_profile

# The four former constants are the DEFAULT profile's values, kept under
# their names for the callers that read them (the extraction's notes and the
# footprint checks). Their sources and caveats now live in one place,
# `core.fab_profiles.DEFAULT_PROFILE.field_citations`; in short:
#: Allowance, mm, added to the largest lead section for an estimated hole
#: (default profile, `lead_hole_allowance_mm`): the usual 0.2-0.3 mm of the
#: project rules (middle of the range, declared); the KiCad getting-started
#: guide teaches «largest pin dimension + 0.2 mm», the low end of the range.
LEAD_TO_HOLE_CLEARANCE_MM = DEFAULT_PROFILE.lead_hole_allowance_mm
#: Copper, mm, added to an estimated hole DIAMETER for an estimated pad (a
#: 0.4 mm ring per side; default profile, `pad_annulus_mm`). DECLARED
#: HEURISTIC (review G8): no standard is cited for it; it is only ever
#: applied to values already marked ESTIMATED or DERIVED, and a land printed
#: in the drawing or the manufacturer's land pattern makes it superfluous.
HOLE_TO_PAD_ANNULUS_MM = DEFAULT_PROFILE.pad_annulus_mm
#: Smallest copper ring per side, mm, around a plated hole (default profile,
#: `min_annular_ring_mm`): the KiCad «Getting Started» guide's 0.15 mm, a
#: teaching value, NOT a KLC rule and NOT a fabrication limit (no IPC clause
#: was checked). Used by the extraction and by
#: `footprint_checks.check_annular_ring`; a finding built on it is a warning
#: that names the guide, never an error.
MIN_ANNULAR_RING_MM = DEFAULT_PROFILE.min_annular_ring_mm
#: Step, mm, an ESTIMATED hole is rounded UP to (default profile,
#: `drill_step_mm`). DECLARED HEURISTIC: metric drill sets are commonly
#: stocked in 0.05 mm increments (no standard is cited); rounding UP never
#: removes clearance. Never applied to a hole read from the drawing.
ESTIMATED_DRILL_STEP_MM = DEFAULT_PROFILE.drill_step_mm

#: Lead section shapes of the data contract.
LEAD_SHAPES = ("round", "flat")
#: Dimension keys each lead shape requires, in mm.
LEAD_FIELDS = {"round": ("diameter_mm",), "flat": ("width_mm", "thickness_mm")}
#: Suffixes of the optional printed limits of a lead dimension: "diameter_mm"
#: may carry "diameter_min_mm" and "diameter_max_mm". No other key is accepted.
LEAD_LIMIT_SUFFIXES = ("_min_mm", "_max_mm")


def lead_limit_key(key: str, side: str) -> str:
    """@brief The key of one printed limit of a lead dimension.

    @param key A dimension key of LEAD_FIELDS, e.g. "width_mm".
    @param side "min" or "max".
    @return E.g. "width_max_mm".
    @throws ValueError When `side` is neither "min" nor "max" or `key` does
        not end with "_mm".
    """
    if side not in ("min", "max") or not key.endswith("_mm"):
        raise ValueError(f"no limit key for {key!r}, {side!r}")
    return f"{key[:-3]}_{side}_mm"


def _lead_keys(shape: str) -> tuple:
    """Every key a lead of `shape` may carry, in the order a clean copy writes them."""
    keys = []
    for key in LEAD_FIELDS[shape]:
        keys += [key, lead_limit_key(key, "min"), lead_limit_key(key, "max")]
    return tuple(keys)

#: Per-pad values whose provenance `sources` may state.
SOURCE_KEYS = ("drill_mm", "pad_size", "shape", "lead")
#: Provenance words: «read» is printed in the document (or typed by the
#: user), «derived» is computed by the program from read values (a hole from
#: a read lead), «estimated» is a guess with no printed basis.
SOURCE_WORDS = ("read", "derived", "estimated")
#: Provenance words of the terminal only: the SOURCE_WORDS plus
#: «contradicted», a lead reading the user's chosen hole contradicts (the
#: printed diameter was the hole, so the terminal read is the doubtful value;
#: night4 real run, 2026-11-14). The component check warns, never blocks, on it.
LEAD_SOURCE_WORDS = SOURCE_WORDS + ("contradicted",)
#: The words that are not a reading: the values carrying them must be
#: verified on the drawing or the manufacturer's land pattern.
UNVERIFIED_SOURCE_WORDS = ("derived", "estimated")

#: KiCad's internal unit, mm (1 nm): two lengths closer than half of it are
#: written as the same number, so a comparison absorbs that much float noise.
_KICAD_UNIT_MM = 1e-6


def _positive(value, name: str, number: str) -> float:
    """Return `value` as a finite float > 0, refusing booleans, strings and non-finite numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(tx("pin {number}: {name} deve essere un numero maggiore di zero",
                            number=number, name=name))
    try:
        value = float(value)
    except OverflowError as exc:
        raise ValueError(tx("pin {number}: {name} deve essere un numero maggiore di zero",
                            number=number, name=name)) from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(tx("pin {number}: {name} deve essere un numero maggiore di zero",
                            number=number, name=name))
    return value


def normalised_lead(raw, number: str = "") -> Optional[dict]:
    """@brief Validate a declared lead section and return a clean copy.

    @param raw None, or a mapping {"shape": "round", "diameter_mm": d} or
        {"shape": "flat", "width_mm": w, "thickness_mm": t}, lengths in mm;
        each dimension may add its printed limits "<x>_min_mm" and/or
        "<x>_max_mm" (`lead_limit_key`).
    @param number Pin number named in the error message.
    @return None for None (no lead declared); otherwise a new dict with the
        shape, the dimension keys of that shape and the limits given, as
        floats, each limit right after its dimension. A lead without limits
        is exactly the mapping of the program before they existed.
    @throws ValueError When `raw` is not a mapping, the shape is unknown, a
        required dimension is missing or is not a finite number > 0, a limit
        given is not a finite number > 0, a minimum exceeds the nominal or a
        maximum is below it, or a key outside the contract is present (a
        typo such as "diametre_mm" must not be dropped in silence: the lead
        would lose its size).
    @note A flat lead keeps width and thickness as declared: no order between
        them is imposed, and `lead_passes` tries both orientations.
    @note A limit is never assumed: a dimension without "<x>_max_mm" has no
        known maximum (`maximum_lead`), it does not get one from a default
        tolerance.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(tx("pin {number}: lead deve essere un oggetto", number=number))
    shape = raw.get("shape")
    if not isinstance(shape, str) or shape not in LEAD_SHAPES:
        raise ValueError(tx("pin {number}: forma del terminale non valida: {shape!r}",
                            number=number, shape=shape))
    allowed = _lead_keys(shape)
    unknown = sorted(str(key) for key in raw if key != "shape" and key not in allowed)
    if unknown:
        raise ValueError(tx("pin {number}: chiave non ammessa in {name}: {key}",
                            number=number, name="lead", key=", ".join(unknown)))
    clean = {"shape": shape}
    for key in LEAD_FIELDS[shape]:
        nominal = _positive(raw.get(key), f"lead.{key}", number)
        clean[key] = nominal
        low_key, high_key = lead_limit_key(key, "min"), lead_limit_key(key, "max")
        # A null limit states nothing, like an absent one (a saved form may
        # carry it); only a given value is checked and kept.
        low = None if raw.get(low_key) is None else _positive(raw[low_key], f"lead.{low_key}", number)
        high = None if raw.get(high_key) is None else _positive(raw[high_key], f"lead.{high_key}", number)
        # Structural: a printed limit on the wrong side of its own nominal is
        # a misread value (or a swapped pair), never a tolerance; the half
        # KiCad unit absorbs float noise only.
        if ((low is not None and low > nominal + _KICAD_UNIT_MM / 2)
                or (high is not None and high < nominal - _KICAD_UNIT_MM / 2)):
            raise ValueError(tx("pin {number}: limiti di {name} incoerenti con il nominale: "
                                "{low} / {nominal} / {high}", number=number, name=f"lead.{key}",
                                low="-" if low is None else low, nominal=nominal,
                                high="-" if high is None else high))
        if low is not None:
            clean[low_key] = low
        if high is not None:
            clean[high_key] = high
    return clean


def maximum_lead(lead: dict) -> tuple:
    """@brief The lead at the top of its printed tolerance, and the dimensions whose maximum is unknown.

    @param lead A lead mapping of the data contract (validated here).
    @return (section, unknown): `section` a lead mapping of the contract
        WITHOUT limits whose every dimension is its "<x>_max_mm" when given
        and its nominal otherwise; `unknown` the tuple of dimension keys
        (LEAD_FIELDS order) that had no maximum -- empty when the whole
        section is at its maximum.
    @throws ValueError When the lead is None or out of contract.
    @note `lead_passes(maximum_lead(lead)[0], ...)` is the worst case a hole
        must clear; with `unknown` not empty that worst case is not known
        and must be said so, never filled with an assumed tolerance.
    """
    clean = normalised_lead(lead)
    if clean is None:
        raise ValueError(tx("pin {number}: lead deve essere un oggetto", number=""))
    section = {"shape": clean["shape"]}
    unknown = []
    for key in LEAD_FIELDS[clean["shape"]]:
        high = clean.get(lead_limit_key(key, "max"))
        if high is None:
            unknown.append(key)
            section[key] = clean[key]
        else:
            section[key] = high
    return section, tuple(unknown)


def normalised_sources(raw, number: str = "") -> Optional[dict]:
    """@brief Validate the per-pad provenance words and return a clean copy.

    @param raw None, or a mapping with any of the keys SOURCE_KEYS, each one
        of SOURCE_WORDS («lead» also LEAD_SOURCE_WORDS).
    @param number Pin number named in the error message.
    @return None for None or an empty mapping (nothing is stated: the same as
        a project saved before the provenance existed); otherwise a new dict
        holding the given keys in SOURCE_KEYS order.
    @throws ValueError When `raw` is not a mapping, a key is not in
        SOURCE_KEYS or a word is not in SOURCE_WORDS: an unknown word would
        otherwise read as «not estimated» and hide an estimate.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(tx("pin {number}: sources deve essere un oggetto", number=number))
    unknown = sorted(str(key) for key in raw if key not in SOURCE_KEYS)
    if unknown:
        raise ValueError(tx("pin {number}: chiave non ammessa in {name}: {key}",
                            number=number, name="sources", key=", ".join(unknown)))
    clean = {}
    for key in SOURCE_KEYS:
        if key not in raw:
            continue
        word = raw[key]
        allowed = LEAD_SOURCE_WORDS if key == "lead" else SOURCE_WORDS
        if not isinstance(word, str) or word not in allowed:
            raise ValueError(tx("pin {number}: provenienza non valida per {key}: {word!r}",
                                number=number, key=key, word=word))
        clean[key] = word
    return clean or None


def unverified_values(sources) -> tuple:
    """@brief The pad values a provenance mapping marks as derived or estimated.

    @param sources A validated `sources` mapping, or None.
    @return The keys among "drill_mm", "pad_size" and "shape" (in that
        order) whose word is in UNVERIFIED_SOURCE_WORDS; empty for None. The
        "lead" key is not a pad value: an estimated lead is not listed here.
    """
    if not sources:
        return ()
    return tuple(key for key in ("drill_mm", "pad_size", "shape")
                 if sources.get(key) in UNVERIFIED_SOURCE_WORDS)


def lead_circumscribed_diameter(lead: dict) -> float:
    """@brief Diameter, mm, of the smallest circle a lead section fits in.

    @param lead A lead mapping of the data contract (validated here).
    @return The diameter of a round lead; the diagonal sqrt(w^2 + t^2) of a
        flat one: a rectangular section turns freely in a round hole only
        when the hole clears its diagonal, not its width.
    @throws ValueError When the lead is None or out of contract.
    """
    clean = normalised_lead(lead)
    if clean is None:
        raise ValueError(tx("pin {number}: lead deve essere un oggetto", number=""))
    if clean["shape"] == "round":
        return clean["diameter_mm"]
    return math.hypot(clean["width_mm"], clean["thickness_mm"])


#: Code of the note of a hole estimated from a lead section whose maximum is
#: not printed (`HoleEstimate.note_codes`); its values are "number" (pin
#: number), "keys" (the dimension keys taken at the nominal) and "profile"
#: (the profile's label, catalog SOURCE text, translated when shown).
NOTE_HOLE_FROM_NOMINAL = "hole_from_nominal_section"


class HoleEstimate(NamedTuple):
    """@brief A round hole estimated for one lead, mm, and what it was made from.

    @note The notes are kept as codes with their values and translated only
        when shown (`notes_text`, or the `notes` property in the active
        language), so a note built before a language change is shown in the
        new language (review 2026-11-19, L8).
    """
    #: Round hole diameter, mm.
    drill_mm: float
    #: True when every dimension of the lead was taken at its printed
    #: maximum; False when at least one was taken at its nominal.
    from_maximum: bool
    #: Dimension keys (LEAD_FIELDS) taken at the nominal because their
    #: maximum is not printed; empty when `from_maximum`.
    unknown_maximum: tuple
    #: The profile's stable name (`core.fab_profiles.FabProfile.name`).
    profile: str
    #: The notes as ((code, ((key, value), ...)), ...): one
    #: NOTE_HOLE_FROM_NOMINAL when a maximum is unknown, none otherwise.
    #: Language-free: plain codes, numbers' text and catalog source texts.
    note_codes: tuple = ()

    @property
    def notes(self) -> tuple:
        """@brief The notes for the user in the active language, translated now.

        @return `notes_text()`: one text when a maximum is unknown, none
            otherwise.
        """
        return self.notes_text()

    def notes_text(self, translate=tx) -> tuple:
        """@brief The notes translated by `translate` at the moment of the call.

        @param translate The catalog function, `tx(source, **values)`; the
            active language by default.
        @return One text per note code, in order. An unknown code (a newer
            program's note) is left out, never shown as a raw code.
        """
        texts = []
        for code, values in self.note_codes:
            fields = dict(values)
            if code == NOTE_HOLE_FROM_NOMINAL:
                texts.append(translate(
                    "pin {number}: foro stimato dalla sezione NOMINALE del terminale ({keys}): il massimo "
                    "non è stampato, quindi il foro non copre la tolleranza del terminale (profilo «{profile}»).",
                    number=fields.get("number", ""), keys=", ".join(fields.get("keys", ())),
                    profile=translate(fields.get("profile", ""))))
        return tuple(texts)


def hole_estimate(lead: dict, profile: Optional[FabProfile] = None, number: str = "") -> HoleEstimate:
    """@brief Round hole, mm, ESTIMATED for a lead whose hole the drawing does not print, with its basis.

    @param lead A lead mapping of the data contract.
    @param profile The fabrication profile (`core.fab_profiles`); None is
        the default profile, the program's former constants.
    @param number Pin number named in the note and in an error message.
    @return HoleEstimate: the circumscribed diameter of the lead at its
        MAXIMUM (`maximum_lead`: the diameter, or the diagonal of a flat
        lead with both sides at their maximum) plus the profile's
        `lead_hole_allowance_mm`, raised to its `min_drill_mm`, rounded UP
        to its `drill_step_mm` (a value already on the step within one KiCad
        unit is kept, not lifted by float noise). A dimension whose maximum
        is not printed is taken at its nominal and the note says so.
    @throws ValueError When the lead is out of contract.
    @throws ProfileNotSelectable When the profile has a value still None
        (`core.fab_profiles`): no hole is made from a guess.
    @throws TypeError When `profile` is neither None nor a FabProfile.
    @note An estimate: the caller marks the pad's "drill_mm" source as
        «derived» (the lead was read) or «estimated» (the lead was not); the
        provenance does not change with the maximum, the note does.
    @note With the default profile and a lead without limits the value is
        the one of the program before profiles existed, to the bit.
    """
    chosen = resolved_profile(profile)
    section, unknown = maximum_lead(lead)
    raw = max(lead_circumscribed_diameter(section) + chosen.lead_hole_allowance_mm, chosen.min_drill_mm)
    step = chosen.drill_step_mm
    steps = math.ceil((raw - _KICAD_UNIT_MM / 2) / step)
    codes = ()
    if unknown:
        # Codes, not text: translated when shown (`HoleEstimate.notes_text`).
        codes = ((NOTE_HOLE_FROM_NOMINAL, (("number", str(number)), ("keys", tuple(unknown)),
                                           ("profile", chosen.label))),)
    return HoleEstimate(round(steps * step, 6), not unknown, unknown, chosen.name, codes)


def estimated_hole(lead: dict, profile: Optional[FabProfile] = None) -> float:
    """@brief Round hole diameter, mm, ESTIMATED for a lead whose hole the drawing does not print.

    @param lead A lead mapping of the data contract.
    @param profile The fabrication profile; None is the default profile.
    @return `hole_estimate(lead, profile).drill_mm`: the lead's maximum
        section (its nominal where no maximum is printed) plus the profile's
        allowance, rounded UP to its drill step.
    @throws ValueError When the lead is out of contract.
    @throws ProfileNotSelectable When the profile has a value still None.
    @throws TypeError When `profile` is neither None nor a FabProfile.
    @note A caller that shows notes uses `hole_estimate`, which says when
        the maximum is unknown.
    """
    return hole_estimate(lead, profile).drill_mm


def estimated_pad_diameter(hole_mm: float, profile: Optional[FabProfile] = None) -> float:
    """@brief Round pad diameter, mm, ESTIMATED for a hole when the drawing prints no land.

    @param hole_mm Hole diameter, mm (finite, > 0).
    @param profile The fabrication profile; None is the default profile.
    @return `hole_mm` plus the profile's `pad_annulus_mm` (default profile:
        0.8 mm, a declared heuristic of a 0.4 mm ring per side), rounded to
        KiCad's 1 nm resolution.
    @throws ValueError When the hole is not a finite number > 0.
    @throws ProfileNotSelectable When the profile has a value still None.
    @throws TypeError When `profile` is neither None nor a FabProfile.
    """
    chosen = resolved_profile(profile)
    return round(_positive(hole_mm, "drill_mm", "") + chosen.pad_annulus_mm, 6)


class EstimatedPad(NamedTuple):
    """@brief The round hole and round pad estimated for one lead, mm."""
    #: Round hole diameter, mm (`estimated_hole`).
    drill_mm: float
    #: Round pad diameter, mm (`estimated_pad_diameter`).
    pad_diameter_mm: float


class RoundPadEstimate(NamedTuple):
    """@brief The round hole and round pad estimated for one lead, mm, with the basis of the hole."""
    #: Round hole diameter, mm (`hole_estimate`).
    drill_mm: float
    #: Round pad diameter, mm (`estimated_pad_diameter`).
    pad_diameter_mm: float
    #: The hole estimate itself: maximum known or not, profile, notes.
    hole: HoleEstimate


def round_pad_estimate(lead: dict, profile: Optional[FabProfile] = None,
                       number: str = "") -> RoundPadEstimate:
    """@brief The round hole and round pad ESTIMATED for a lead with a profile, and the hole's basis.

    @param lead A lead mapping of the data contract.
    @param profile The fabrication profile; None is the default profile.
    @param number Pin number named in the notes.
    @return RoundPadEstimate(drill_mm, pad_diameter_mm, hole): the values of
        `estimated_round_pad` and the `HoleEstimate` (notes included).
    @throws ValueError When the lead is out of contract.
    @throws ProfileNotSelectable When the profile has a value still None.
    @throws TypeError When `profile` is neither None nor a FabProfile.
    """
    hole = hole_estimate(lead, profile, number)
    return RoundPadEstimate(hole.drill_mm, estimated_pad_diameter(hole.drill_mm, profile), hole)


def estimated_round_pad(lead: dict, profile: Optional[FabProfile] = None) -> EstimatedPad:
    """@brief The round hole and the round pad ESTIMATED for a lead, by the one rule of every run.

    @param lead A lead mapping of the data contract.
    @param profile The fabrication profile; None is the default profile.
    @return EstimatedPad(drill_mm, pad_diameter_mm): `estimated_hole(lead)`
        and `estimated_pad_diameter` of that hole. The pad is a circle of
        that diameter (`pad_length_mm` = `pad_width_mm` = pad_diameter_mm).
    @throws ValueError When the lead is out of contract.
    @throws ProfileNotSelectable When the profile has a value still None.
    @throws TypeError When `profile` is neither None nor a FabProfile.
    @note The pad is round also for a flat blade: a round hole on its
        diagonal is the one hole every fabricator drills, while a slot is a
        choice (cost, minimum slot width) the data cannot make. A slot or a
        land printed in the drawing replaces the estimate.
    """
    hole = estimated_hole(lead, profile)
    return EstimatedPad(hole, estimated_pad_diameter(hole, profile))


def _rectangle_fits_stadium(along: float, across: float, length: float, width: float) -> bool:
    """Whether a centred `along` x `across` rectangle lies strictly inside a stadium `length` x `width`.

    The stadium (a slot) has straight sides `width` apart and round ends of
    radius width / 2; `along` is the rectangle side on the slot's long axis.
    """
    tolerance = _KICAD_UNIT_MM / 2
    if across >= width - tolerance or along >= length - tolerance:
        return False
    # The rectangle's corner must be inside the round end: within the
    # straight part it only needs to be between the two sides.
    reach = along / 2 - (length - width) / 2
    if reach <= 0:
        return True
    return math.hypot(reach, across / 2) < width / 2 - tolerance / 2


def lead_passes(lead: dict, drill_mm: float, drill_length_mm: Optional[float] = None) -> bool:
    """@brief Whether a lead section can pass through a hole: a structural fact, not a threshold.

    @param lead A lead mapping of the data contract.
    @param drill_mm Hole diameter, mm; for a slot, its side along the pad's
        LENGTH axis (`PinSpec.pad_length_mm`, `Pad.size[0]`, `Pad.drill_slot[0]`).
    @param drill_length_mm Second side of a slot, mm, along the pad's WIDTH
        axis (`PinSpec.pad_width_mm`, `Pad.size[1]`, `Pad.drill_slot[1]`):
        despite its name it does NOT run along the pad length, the
        convention of `PinSpec.drill_length_mm`. None, or equal to
        `drill_mm`, is a round hole.
    @return Round hole: True when the hole is larger than the lead's
        circumscribed diameter (a hole equal to the lead does not let it
        through). Slot (a stadium: two straight sides and two round ends): a
        round lead passes when its diameter is below the slot's SHORTER
        side; a flat lead when its rectangle lies inside the stadium with
        its width along either slot axis -- so it is smaller than the slot
        on each of the slot's own axes, and its corners clear the round ends.
        Equality counts as not passing, within half a KiCad unit (0.5 nm).
    @throws ValueError When the lead is out of contract or a hole side is
        not a finite number > 0.
    @note The contract does not say how a flat lead is turned relative to
        the pad, so both orientations are tried and the hole is refused only
        when NEITHER fits: a blade drawn across its slot is not detected. A
        declared lead angle in the schema would close this.
    @note No clearance is asked here: «passes» means «is not impossible».
        Whether the play is comfortable is the fabrication profile's
        business (`lead_hole_allowance_mm`), applied only to estimates.
    @note The lead's NOMINAL section is judged, as before the limits
        existed; the worst case at the top of the tolerance is
        `lead_passes(maximum_lead(lead)[0], ...)`, whose second element
        names the dimensions whose maximum is unknown.
    """
    clean = normalised_lead(lead)
    if clean is None:
        raise ValueError(tx("pin {number}: lead deve essere un oggetto", number=""))
    first = _positive(drill_mm, "drill_mm", "")
    second = first if drill_length_mm is None else _positive(drill_length_mm, "drill_length_mm", "")
    tolerance = _KICAD_UNIT_MM / 2
    if clean["shape"] == "round":
        return clean["diameter_mm"] < min(first, second) - tolerance
    width, thickness = clean["width_mm"], clean["thickness_mm"]
    # The stadium's long axis is its larger side, whichever pad axis it is on.
    long_side, short_side = max(first, second), min(first, second)
    return (_rectangle_fits_stadium(width, thickness, long_side, short_side)
            or _rectangle_fits_stadium(thickness, width, long_side, short_side))
