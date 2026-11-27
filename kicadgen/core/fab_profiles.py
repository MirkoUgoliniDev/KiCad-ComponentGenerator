"""@brief Fabrication profiles: the drill and copper limits the through-hole estimates are built from.

A through-hole pad whose hole the drawing does not print is derived from the
terminal (`core.tht_estimates`): hole = largest lead section + an allowance,
rounded up to a drill step, and an estimated land around it. Those numbers
belong to the board house that drills the board, not to the component, so
they live here, in a named PROFILE, and every estimate says which profile it
was made with.

No number is invented. The only profile shipped with values is the program's
behaviour before profiles existed, «KiCadGen predefinito (euristica)» («KiCadGen
default (heuristic)»): its values are the former constants of
`core.tht_estimates`, with the same declared sources and the same caveats.
The other entries (IPC-2221/IPC-2222 producibility levels A/B/C) carry their
citation and None in every value a human has not yet transcribed from the
document: a profile with a None value cannot be selected
(`ProfileNotSelectable` says which values are missing), so it never produces
a hole from a guess.

Pure data and validation: no Qt, no I/O, no part or package name.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
import math
from typing import Optional

from ..services.messages import tx

#: Proposed key of the project file that stores the chosen profile's `name`
#: (a project without the key uses DEFAULT_PROFILE_NAME, the behaviour of
#: every project saved before profiles existed). The main window owns it.
PROJECT_KEY = "fab_profile"

#: Numeric fields of a FabProfile, in mm, in the order the API lists them.
NUMERIC_FIELDS = ("min_drill_mm", "drill_step_mm", "lead_hole_allowance_mm", "pad_annulus_mm",
                  "min_annular_ring_mm", "min_mask_web_mm")


class ProfileNotSelectable(ValueError):
    """@brief A fabrication profile cannot be used: some of its values are not transcribed yet."""

    def __init__(self, profile: "FabProfile") -> None:
        """@brief Build the error naming the profile, its missing values and its source.

        @param profile The incomplete profile.
        """
        #: The profile's stable name.
        self.name = profile.name
        #: The numeric fields still None, in NUMERIC_FIELDS order.
        self.missing = profile.missing_fields()
        super().__init__(tx("il profilo di fabbricazione «{name}» non è selezionabile: valori non ancora "
                            "trascritti dalla fonte ({fields}); fonte: {citation}",
                            name=profile.display_label(), fields=", ".join(self.missing),
                            citation=profile.citation))


class ProfileUnknown(ValueError):
    """@brief No fabrication profile of the registry has the requested name."""

    def __init__(self, name) -> None:
        """@brief Build the error naming the requested profile.

        @param name The name that matched no profile.
        """
        #: The requested name, as given.
        self.name = name
        super().__init__(tx("profilo di fabbricazione sconosciuto: {name}", name=name))


@dataclass(frozen=True)
class FabProfile:
    """@brief The limits of one board house (or one standard level) the THT estimates use, mm.

    Every numeric value is a length in mm, or None when it has not been
    transcribed from the profile's source yet. 0.0 is a real value: «the
    source states no minimum» (the program's former behaviour applies none),
    never «unknown».
    """
    #: Stable identifier, stored in the project file (PROJECT_KEY); ASCII,
    #: never translated.
    name: str
    #: Italian label shown to the user through `display_label` (translated
    #: by the catalog).
    label: str
    #: Smallest finished hole the profile drills, mm; an estimated hole below
    #: it is raised to it (then rounded up to the step).
    min_drill_mm: Optional[float]
    #: Step an ESTIMATED hole is rounded UP to, mm (> 0); a printed hole is
    #: never rounded.
    drill_step_mm: Optional[float]
    #: Added to the LARGEST lead section (diameter, or diagonal of a flat
    #: lead) to obtain an estimated hole, mm.
    lead_hole_allowance_mm: Optional[float]
    #: Copper added to an estimated hole DIAMETER for an estimated round pad,
    #: mm (half of it per side). Never smaller than 2 x min_annular_ring_mm:
    #: an estimated pad must pass the profile's own ring rule.
    pad_annulus_mm: Optional[float]
    #: Smallest copper ring per side around a plated hole, mm.
    min_annular_ring_mm: Optional[float]
    #: Smallest solder-mask web between two mask openings, mm (0.0: the
    #: source states none).
    min_mask_web_mm: Optional[float]
    #: Source of the profile: document, edition, section; or, for a declared
    #: heuristic, where its values come from and why they are not a standard.
    citation: str
    #: Per-value sources, ((field, text), ...), for the values whose origin
    #: differs from the overall citation. Empty when the citation covers all.
    field_citations: tuple = ()
    #: True when the values are a DECLARED HEURISTIC, not a published limit:
    #: findings built on them are warnings that say so.
    heuristic: bool = False

    def __post_init__(self) -> None:
        """@brief Validate the profile's own contract: names, citation and the ranges of the values.

        @throws ValueError When the name or the label is empty, the citation
            is empty, a value is not None and not a finite non-negative
            number (a boolean or a text included), the drill step is 0, or a
            complete pad annulus is below twice the minimum ring.
        @note Missing values (None) are allowed here: they make the profile
            unselectable (`missing_fields`), not invalid.
        """
        for key in ("name", "label", "citation"):
            value = getattr(self, key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(tx("profilo di fabbricazione {name}: {field} non valido",
                                    name=self.name, field=key))
        for key in NUMERIC_FIELDS:
            value = getattr(self, key)
            if value is None:
                continue
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(float(value)) or float(value) < 0
                    or (key == "drill_step_mm" and float(value) == 0)):
                raise ValueError(tx("profilo di fabbricazione {name}: {field} non valido",
                                    name=self.name, field=key))
            object.__setattr__(self, key, float(value))
        if not isinstance(self.heuristic, bool):
            raise ValueError(tx("profilo di fabbricazione {name}: {field} non valido",
                                name=self.name, field="heuristic"))
        if not isinstance(self.field_citations, tuple) or any(
                not isinstance(item, tuple) or len(item) != 2 or item[0] not in NUMERIC_FIELDS
                or not isinstance(item[1], str) for item in self.field_citations):
            raise ValueError(tx("profilo di fabbricazione {name}: {field} non valido",
                                name=self.name, field="field_citations"))
        annulus, ring = self.pad_annulus_mm, self.min_annular_ring_mm
        # Structural: the estimated land of this profile must pass this
        # profile's own ring rule, or every estimate would be a finding.
        if annulus is not None and ring is not None and annulus < 2 * ring - 1e-9:
            raise ValueError(tx("profilo di fabbricazione {name}: l'anello delle piazzole stimate "
                                "({annulus} mm) è sotto il doppio dell'anello minimo ({ring} mm)",
                                name=self.name, annulus=annulus, ring=ring))

    def missing_fields(self) -> tuple:
        """@brief The numeric values not transcribed yet.

        @return The names of the NUMERIC_FIELDS whose value is None, in that
            order; empty for a complete profile.
        """
        return tuple(key for key in NUMERIC_FIELDS if getattr(self, key) is None)

    def is_selectable(self) -> bool:
        """@brief Whether the profile can be used for an estimate or a check.

        @return True when every numeric value is known.
        """
        return not self.missing_fields()

    def require_selectable(self) -> "FabProfile":
        """@brief Return the profile itself, or refuse it when a value is missing.

        @return This profile.
        @throws ProfileNotSelectable When a numeric value is None.
        """
        if not self.is_selectable():
            raise ProfileNotSelectable(self)
        return self

    def display_label(self) -> str:
        """@brief The profile's label in the active language.

        @return `label` through the message catalog (`tx`).
        """
        return tx(self.label)

    def citation_of(self, key: str) -> str:
        """@brief The source of one value.

        @param key One of NUMERIC_FIELDS.
        @return Its entry of `field_citations` when it has one, else the
            overall `citation`.
        @throws ValueError When `key` is not a numeric field.
        """
        if key not in NUMERIC_FIELDS:
            raise ValueError(tx("profilo di fabbricazione {name}: {field} non valido",
                                name=self.name, field=key))
        for field_name, text in self.field_citations:
            if field_name == key:
                return text
        return self.citation


#: Name of the profile used when a project chooses none.
DEFAULT_PROFILE_NAME = "kicadgen-default"

#: The program's behaviour before profiles existed, value for value: the
#: former constants of `core.tht_estimates` and their declared sources. A
#: DECLARED HEURISTIC as a whole: no fabrication standard was checked for it.
DEFAULT_PROFILE = FabProfile(
    name=DEFAULT_PROFILE_NAME,
    label="KiCadGen predefinito (euristica)",
    # The former behaviour applies no minimum drill: 0.0 states exactly that.
    min_drill_mm=0.0,
    drill_step_mm=0.05,
    lead_hole_allowance_mm=0.25,
    pad_annulus_mm=0.8,
    min_annular_ring_mm=0.15,
    # The former mask checks expose the web and judge none (no threshold).
    min_mask_web_mm=0.0,
    citation=("DECLARED HEURISTIC of KiCadGen (the former constants of core.tht_estimates, "
              "unchanged): no fabrication standard was checked for these values; a board "
              "house's own limits make the profile superfluous."),
    field_citations=(
        ("min_drill_mm", "No minimum drill: the program applied none before profiles existed."),
        ("drill_step_mm", "DECLARED HEURISTIC: metric drill sets are commonly stocked in 0.05 mm "
                          "increments (no standard is cited); rounding UP never removes clearance."),
        ("lead_hole_allowance_mm", "The usual 0.2-0.3 mm of the project rules for through-hole parts "
                                   "(middle of the range, declared); the KiCad getting-started guide "
                                   "teaches largest pin dimension + 0.2 mm "
                                   "(docs/reference/kicad9-getting-started-notes.md), the low end."),
        ("pad_annulus_mm", "DECLARED HEURISTIC (review G8, 2026-11-03): a 0.4 mm ring per side, a "
                           "common through-hole design-rule choice; no standard is cited."),
        ("min_annular_ring_mm", "KiCad Getting Started guide (KiCad 9.0, chapter Creating New "
                                "Footprints, docs/reference/kicad9-getting-started-notes.md): at least "
                                "0.15 mm, preferably larger. A teaching value, NOT a KLC rule and NOT a "
                                "fabrication limit; no IPC clause was checked for it."),
        ("min_mask_web_mm", "No minimum: the mask checks expose the narrowest web and judge none."),
    ),
    heuristic=True,
)


def _untranscribed_level(level: str) -> FabProfile:
    """One producibility level of the IPC design standards, every value still to be transcribed."""
    return FabProfile(
        name=f"ipc-2222-level-{level.lower()}",
        label=f"IPC-2222 livello {level} (valori da trascrivere)",
        min_drill_mm=None, drill_step_mm=None, lead_hole_allowance_mm=None, pad_annulus_mm=None,
        min_annular_ring_mm=None, min_mask_web_mm=None,
        citation=(f"IPC-2221 / IPC-2222, producibility level {level}: edition, clauses and tables "
                  "NOT yet transcribed. A human fills every value in from a licensed copy, with the "
                  "edition and the clause or table number of each one in field_citations."),
    )


#: Every profile the program knows, the default first. A profile with a None
#: value is listed (so a dialog can show it greyed out, with its reason) but
#: cannot be selected.
_REGISTRY = (DEFAULT_PROFILE,) + tuple(_untranscribed_level(level) for level in ("A", "B", "C"))


def available_profiles() -> tuple:
    """@brief Every profile of the registry, the default first, selectable or not.

    @return A tuple of FabProfile; `is_selectable()` and `missing_fields()`
        tell which can be chosen and why not.
    """
    return _REGISTRY


def profile_by_name(name, *, selectable: bool = True) -> FabProfile:
    """@brief The registry's profile of a given name, refused when it cannot be used.

    @param name The profile's stable `name` (the value of PROJECT_KEY in a
        project file). None or "" means DEFAULT_PROFILE_NAME (a project saved
        before profiles existed).
    @param selectable True (the default) refuses a profile with a value still
        None; False returns it anyway, for a dialog that lists it.
    @return The FabProfile.
    @throws ProfileUnknown When no profile has that name (a text that is not
        a name, a removed profile).
    @throws ProfileNotSelectable When `selectable` is True and a value of the
        profile is not transcribed yet.
    """
    if name is None or name == "":
        name = DEFAULT_PROFILE_NAME
    for profile in _REGISTRY:
        if isinstance(name, str) and profile.name == name:
            return profile.require_selectable() if selectable else profile
    raise ProfileUnknown(name)


def resolved_profile(profile: Optional[FabProfile]) -> FabProfile:
    """@brief The profile an estimate is made with: the given one, or the default.

    @param profile A FabProfile, or None for DEFAULT_PROFILE.
    @return The profile, checked to be usable.
    @throws ProfileNotSelectable When the given profile has a value still None.
    @throws TypeError When `profile` is neither None nor a FabProfile.
    """
    if profile is None:
        return DEFAULT_PROFILE
    if not isinstance(profile, FabProfile):
        raise TypeError(f"profile must be a FabProfile, not {type(profile).__name__}")
    return profile.require_selectable()


#: Field names of FabProfile, for a caller that serialises one (tests, UI).
FIELD_NAMES = tuple(item.name for item in fields(FabProfile))
