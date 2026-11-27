"""@brief Keys and citations of the IPC-7351 land-pattern tables, with NO value written from memory.

HANDOFF «PIANO VOCE 25»: the land-pattern calculator (`core.ipc7351`) needs
the values of the standard's tables -- solder fillet goals (toe Jt, heel Jh,
side Js) by terminal type and density level, the boundaries that choose a
table row, the fabrication (F) and placement (P) tolerances, the round-off
increments and directions, the courtyard excess, the naming rule and the
thermal-pad rule. None of them may be invented or recalled from memory
(binding user rule: no number without evidence). This module therefore
holds, for every value the calculator can ask for:

- its KEY (`REQUIRED_KEYS`, built from `TERMINAL_ROWS`, `LEVELS`, ...);
- its CITATION (`Citation`): document, edition, section, table, page and
  the row/column labels where a human finds it; the section, table, page
  and edition are left empty until the transcriber fills them;
- its VALUE, `None` meaning «not transcribed».

A lookup of an untranscribed value raises `IpcTableNotTranscribed`, and the
calculator refuses instead of computing. A value can be entered only with a
complete citation, the transcriber's name and the ISO date of the
transcription (`TableEntry.__post_init__`), and every change of the tables
changes `TABLES_DIGEST`, which the test suite recomputes: an edit of the
tables is always a deliberate one, and a calculation record carries the
digest of the tables it used.

`Tables` is the object the calculator receives, so tests inject clearly
fake tables; `REAL_TABLES` is the one built from this module. Pure data:
no Qt, no I/O, no part, brand or package name.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime
import hashlib
import json
import math
import string
from typing import Iterable, Optional

from ..services.messages import tx

#: Density levels of IPC-7351: A most material, B nominal, C least. Only
#: the letters are used here; what they mean is the standard's.
LEVELS = ("A", "B", "C")

#: Terminal forms the calculator handles (HANDOFF «PIANO VOCE 25», first
#: scope): two-terminal chips, gull-wing leads, J leads, flat no-lead
#: terminals. A structural attribute of the terminal, never a package name.
LEAD_FORMS = ("gull_wing", "j_lead", "chip", "flat_no_lead")

#: Rows of the fillet-goal table (T1): a lead form split by the attribute
#: that chooses the row -- the pitch for gull-wing leads (T2), the chip size
#: for chips (T3), the pull-back for flat no-lead terminals.
TERMINAL_ROWS = ("gull_wing_pitch_above", "gull_wing_pitch_at_or_below", "j_lead", "chip_above",
                 "chip_below", "flat_no_lead_pullback", "flat_no_lead_no_pullback")

#: Fillet goals of one row and level: toe, heel and side.
FILLETS = ("Jt", "Jh", "Js")

#: Land dimensions that are rounded off (T5): outer span Z, inner span G,
#: pad width X.
ROUND_KINDS = ("Z", "G", "X")

#: Round-off directions a transcribed table may declare.
ROUND_DIRECTIONS = ("up", "down", "nearest")

#: Value domains of a numeric entry: fillet goals may be negative (a goal
#: can ask for less land than terminal), tolerances and excesses are >= 0,
#: boundaries, increments and grids are > 0.
DOMAINS = ("signed", "non_negative", "positive")

#: Fields the naming rule (T7) may use in its main template.
NAME_FIELDS = ("family", "pitch", "span", "height", "pins", "level", "ep")
#: Fields the naming rule may use in its exposed-pad template.
EP_FIELDS = ("ep_x", "ep_y")
#: Name fields that are lengths in mm, written as integers after scaling.
SCALED_FIELDS = ("pitch", "span", "height", "ep_x", "ep_y")

#: Words of the thermal-pad rule entry (T8): whether the transcribed
#: edition gives a land rule for an exposed thermal pad.
THERMAL_PAD_WORDS = ("present", "absent")

#: Words of the chip-boundary entry: the row a chip exactly at the size
#: boundary belongs to, as the standard words it.
CHIP_BOUNDARY_WORDS = ("above", "below")

#: Name of the document every citation points to.
DOCUMENT = "IPC-7351"

#: Comparisons of lengths absorb this much float noise, mm (KiCad's 1 nm is
#: 1e-6; this is far below it).
_EPSILON_MM = 1e-9


class IpcTableNotTranscribed(LookupError):
    """@brief A value of the IPC-7351 tables is asked for and nobody has transcribed it yet.

    The calculator lets it propagate: no land is computed from a value
    that is not in the repository.
    """

    def __init__(self, key: str, citation: "Citation") -> None:
        """@brief Build the error naming the missing key and where to find its value.

        @param key The table key (one of REQUIRED_KEYS).
        @param citation Where a human finds the value in the standard.
        """
        #: The table key whose value is None.
        self.key = key
        #: Where the value is to be read in the standard.
        self.citation = citation
        super().__init__(tx("valori della norma IPC-7351 non ancora trascritti: {key} ({citation})",
                            key=key, citation=citation.text()))


@dataclass(frozen=True)
class Citation:
    """@brief Where a value lives in the standard: document, edition, section, table, page, row and column.

    Section, table, page and edition stay "" until a human transcribes the
    value from a licensed copy; row and column are the labels the
    transcriber looks for, and `what` says in words what the value is.
    """
    #: Document name, «IPC-7351».
    document: str = DOCUMENT
    #: Edition («B», year), "" until transcribed (HANDOFF Q2 open).
    edition: str = ""
    #: Section number, "" until transcribed.
    section: str = ""
    #: Table number or title, "" until transcribed.
    table: str = ""
    #: Page, "" until transcribed.
    page: str = ""
    #: Row label to look for (terminal type, boundary side...).
    row: str = ""
    #: Column label to look for (fillet, density level...).
    column: str = ""
    #: What the value is, in words, with its unit.
    what: str = ""

    def is_complete(self) -> bool:
        """@brief Whether the citation lets anyone find the value again.

        @return True when document, edition, page, row, column and either the
            section or the table are all filled.
        """
        filled = (self.document, self.edition, self.page, self.row, self.column)
        return all(part.strip() for part in filled) and bool(self.section.strip() or self.table.strip())

    def text(self) -> str:
        """@brief The citation on one line, «?» for every part not yet filled.

        @return E.g. «IPC-7351 ? §? table ? p. ?, row "J leads", column "Jt, level A"».
        """
        def part(value: str) -> str:
            """Return the value, or «?» when it is still empty."""
            return value.strip() or "?"
        return (f'{part(self.document)} {part(self.edition)} §{part(self.section)} table {part(self.table)} '
                f'p. {part(self.page)}, row "{part(self.row)}", column "{part(self.column)}"')

    def to_dict(self) -> dict:
        """@brief The citation as a plain mapping, for records and the digest.

        @return {"document", "edition", "section", "table", "page", "row",
            "column", "what"}.
        """
        return {"document": self.document, "edition": self.edition, "section": self.section,
                "table": self.table, "page": self.page, "row": self.row, "column": self.column,
                "what": self.what}


def _check_transcription(key: str, transcribed: bool, citation: Citation, transcribed_by: str,
                         transcribed_on: str) -> None:
    """Refuse a value entered without a complete citation, a transcriber and an ISO date.

    An untranscribed entry may leave them empty; a transcribed one must say
    where the value comes from, who copied it and when, or nobody can check it.
    """
    if not isinstance(citation, Citation):
        raise ValueError(tx("tabella IPC-7351, voce {key}: citazione mancante", key=key))
    if not transcribed:
        return
    valid_date = True
    try:
        datetime.date.fromisoformat(str(transcribed_on))
    except ValueError:
        valid_date = False
    if not (citation.is_complete() and str(transcribed_by).strip() and valid_date):
        raise ValueError(tx("tabella IPC-7351, voce {key}: valore trascritto senza citazione completa, "
                            "senza chi l'ha trascritto o senza la data (AAAA-MM-GG)", key=key))


@dataclass(frozen=True)
class TableEntry:
    """@brief One numeric value of the tables, mm, with its citation and transcription record.

    `value_mm` None means «not transcribed»: the lookup raises
    `IpcTableNotTranscribed`.
    """
    #: Table key, one of REQUIRED_KEYS.
    key: str
    #: The value, mm, or None until a human transcribes it.
    value_mm: Optional[float]
    #: Where the value lives in the standard.
    citation: Citation
    #: Who transcribed the value ("" while None).
    transcribed_by: str = ""
    #: ISO date of the transcription ("" while None).
    transcribed_on: str = ""
    #: Independent check of the value (second reader, other source), free text.
    cross_check: str = ""
    #: Value domain, one of DOMAINS.
    domain: str = "positive"

    def __post_init__(self) -> None:
        """@brief Validate the value against its domain and the transcription record.

        @throws ValueError When the domain is unknown, the value is not a
            finite number in its domain, or a value is given without a
            complete citation, transcriber and ISO date.
        """
        if self.domain not in DOMAINS:
            raise ValueError(tx("tabella IPC-7351, voce {key}: dominio sconosciuto {domain!r}",
                                key=self.key, domain=self.domain))
        if self.value_mm is not None:
            value = self.value_mm
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(tx("tabella IPC-7351, voce {key}: valore fuori dominio ({domain}): {value!r}",
                                    key=self.key, domain=self.domain, value=value))
            if (self.domain == "non_negative" and value < 0) or (self.domain == "positive" and value <= 0):
                raise ValueError(tx("tabella IPC-7351, voce {key}: valore fuori dominio ({domain}): {value!r}",
                                    key=self.key, domain=self.domain, value=value))
            object.__setattr__(self, "value_mm", float(value) + 0.0)
        _check_transcription(self.key, self.value_mm is not None, self.citation, self.transcribed_by,
                             self.transcribed_on)

    @property
    def transcribed(self) -> bool:
        """@brief Whether a human has entered the value.

        @return True when `value_mm` is not None.
        """
        return self.value_mm is not None

    def digest_form(self) -> dict:
        """@brief Everything of the entry that the digest covers.

        @return A JSON-able mapping: key, kind, value, domain, citation and
            transcription record.
        """
        return {"key": self.key, "kind": "number", "value": self.value_mm, "domain": self.domain,
                "citation": self.citation.to_dict(), "transcribed_by": self.transcribed_by,
                "transcribed_on": self.transcribed_on, "cross_check": self.cross_check}


@dataclass(frozen=True)
class TextEntry:
    """@brief One worded value of the tables (a round-off direction, a rule present or absent).

    `value` None means «not transcribed»; a transcribed value is one of
    `allowed`.
    """
    #: Table key, one of REQUIRED_KEYS.
    key: str
    #: The word, or None until a human transcribes it.
    value: Optional[str]
    #: Where the value lives in the standard.
    citation: Citation
    #: Who transcribed the value ("" while None).
    transcribed_by: str = ""
    #: ISO date of the transcription ("" while None).
    transcribed_on: str = ""
    #: Independent check of the value, free text.
    cross_check: str = ""
    #: The words the entry may take.
    allowed: tuple = ()

    def __post_init__(self) -> None:
        """@brief Validate the word and the transcription record.

        @throws ValueError When a value is not one of `allowed`, or is given
            without a complete citation, transcriber and ISO date.
        """
        object.__setattr__(self, "allowed", tuple(self.allowed))
        if self.value is not None and self.value not in self.allowed:
            raise ValueError(tx("tabella IPC-7351, voce {key}: valore {value!r} non ammesso (ammessi: {allowed})",
                                key=self.key, value=self.value, allowed=", ".join(self.allowed)))
        _check_transcription(self.key, self.value is not None, self.citation, self.transcribed_by,
                             self.transcribed_on)

    @property
    def transcribed(self) -> bool:
        """@brief Whether a human has entered the word.

        @return True when `value` is not None.
        """
        return self.value is not None

    def digest_form(self) -> dict:
        """@brief Everything of the entry that the digest covers.

        @return A JSON-able mapping: key, kind, value, allowed words, citation
            and transcription record.
        """
        return {"key": self.key, "kind": "text", "value": self.value, "allowed": list(self.allowed),
                "citation": self.citation.to_dict(), "transcribed_by": self.transcribed_by,
                "transcribed_on": self.transcribed_on, "cross_check": self.cross_check}


def template_fields(template: str) -> list:
    """@brief The field names of a `str.format` template, in order.

    @param template The template.
    @return The field names (repeats kept).
    @throws ValueError When the template is malformed (an unmatched brace).
    """
    names = []
    for _literal, name, _spec, _conversion in string.Formatter().parse(template):
        if name is not None:
            names.append(name)
    return names


@dataclass(frozen=True)
class NamingRule:
    """@brief The land-pattern naming rule (T7) as transcribed: templates, scales and level codes.

    `template` is a `str.format` template over NAME_FIELDS; length fields
    (SCALED_FIELDS) are written as integers after multiplying the length in
    mm by their scale and rounding in `rounding`'s direction (a format spec
    such as «{pitch:03d}» may pad them); `level_codes` maps a density level
    to the code the rule writes; `ep_template` writes the exposed pad and
    fills the «ep» field. Every part comes from the standard: nothing here
    has a default value of the rule.
    """
    #: Main template over NAME_FIELDS.
    template: str
    #: ((field, multiplier), ...) for the SCALED_FIELDS the templates use.
    scales: tuple = ()
    #: ((level, code), ...): the code written for each density level.
    level_codes: tuple = ()
    #: Template over EP_FIELDS for the exposed pad; "" when the rule has none.
    ep_template: str = ""
    #: Direction used to turn a scaled length into an integer.
    rounding: str = "nearest"

    def __post_init__(self) -> None:
        """@brief Validate the templates against the fields and scales they may use.

        @throws ValueError When a template is malformed or uses an unknown
            field, a used length field has no positive integer scale, a level
            code is not a text for a known level, or the rounding is unknown.
        """
        object.__setattr__(self, "scales", tuple(tuple(pair) for pair in self.scales))
        object.__setattr__(self, "level_codes", tuple(tuple(pair) for pair in self.level_codes))
        scales = dict(self.scales)
        for name, multiplier in scales.items():
            if (name not in SCALED_FIELDS or isinstance(multiplier, bool) or not isinstance(multiplier, int)
                    or multiplier <= 0):
                raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field=name))
        for code_level, code in self.level_codes:
            if code_level not in LEVELS or not isinstance(code, str):
                raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field=code_level))
        if self.rounding not in ROUND_DIRECTIONS:
            raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field="rounding"))
        for template, allowed in ((self.template, NAME_FIELDS), (self.ep_template, EP_FIELDS)):
            if not isinstance(template, str):
                raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field="template"))
            for name in template_fields(template):
                if name not in allowed or (name in SCALED_FIELDS and name not in scales):
                    raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field=name))
                if name == "level" and not self.level_codes:
                    raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field=name))
        if not self.template.strip():
            raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field="template"))
        # Format once with values of the right types (texts for family,
        # level and ep, integers for the rest) so that a format spec that
        # cannot take them («{family:03d}») is refused here, not when a
        # name is asked for.
        samples = {name: ("x" if name in ("family", "level", "ep") else 1) for name in NAME_FIELDS + EP_FIELDS}
        try:
            self.template.format(**{name: samples[name] for name in NAME_FIELDS})
            self.ep_template.format(**{name: samples[name] for name in EP_FIELDS})
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field="template")) from exc

    def to_dict(self) -> dict:
        """@brief The rule as a plain mapping, for the digest.

        @return {"template", "scales", "level_codes", "ep_template", "rounding"}.
        """
        return {"template": self.template, "scales": [list(pair) for pair in self.scales],
                "level_codes": [list(pair) for pair in self.level_codes], "ep_template": self.ep_template,
                "rounding": self.rounding}


@dataclass(frozen=True)
class NamingRuleEntry:
    """@brief The naming rule entry (T7): a `NamingRule`, or None until transcribed."""
    #: Table key, «naming.rule».
    key: str
    #: The transcribed rule, or None.
    rule: Optional[NamingRule]
    #: Where the rule lives in the standard.
    citation: Citation
    #: Who transcribed the rule ("" while None).
    transcribed_by: str = ""
    #: ISO date of the transcription ("" while None).
    transcribed_on: str = ""
    #: Independent check of the rule, free text.
    cross_check: str = ""

    def __post_init__(self) -> None:
        """@brief Validate the rule's type and the transcription record.

        @throws ValueError When the rule is not a NamingRule, or is given
            without a complete citation, transcriber and ISO date.
        """
        if self.rule is not None and not isinstance(self.rule, NamingRule):
            raise ValueError(tx("regola dei nomi IPC-7351 non valida: campo {field!r}", field="rule"))
        _check_transcription(self.key, self.rule is not None, self.citation, self.transcribed_by,
                             self.transcribed_on)

    @property
    def transcribed(self) -> bool:
        """@brief Whether a human has entered the rule.

        @return True when `rule` is not None.
        """
        return self.rule is not None

    def digest_form(self) -> dict:
        """@brief Everything of the entry that the digest covers.

        @return A JSON-able mapping: key, kind, rule, citation and
            transcription record.
        """
        return {"key": self.key, "kind": "naming_rule",
                "value": None if self.rule is None else self.rule.to_dict(),
                "citation": self.citation.to_dict(), "transcribed_by": self.transcribed_by,
                "transcribed_on": self.transcribed_on, "cross_check": self.cross_check}


@dataclass(frozen=True)
class FilletGoals:
    """@brief The toe, heel and side fillet goals of one table row and density level, mm."""
    #: Toe fillet goal, mm.
    jt: float
    #: Heel fillet goal, mm.
    jh: float
    #: Side fillet goal, mm.
    js: float
    #: The three table keys, in FILLETS order.
    keys: tuple


@dataclass(frozen=True)
class RoundOff:
    """@brief The round-off of one land dimension: increment, mm, and direction."""
    #: Increment, mm (> 0).
    increment_mm: float
    #: One of ROUND_DIRECTIONS.
    direction: str
    #: The two table keys (increment, direction).
    keys: tuple


def fillet_key(row: str, fillet: str, level: str) -> str:
    """@brief The key of one fillet goal (T1).

    @param row One of TERMINAL_ROWS.
    @param fillet One of FILLETS.
    @param level One of LEVELS.
    @return «fillet.<row>.<fillet>.<level>».
    """
    return f"fillet.{row}.{fillet}.{level}"


def courtyard_key(lead_form: str, level: str) -> str:
    """@brief The key of one courtyard excess (T6).

    @param lead_form One of LEAD_FORMS.
    @param level One of LEVELS.
    @return «courtyard.excess.<lead_form>.<level>».
    """
    return f"courtyard.excess.{lead_form}.{level}"


#: Key of the pitch boundary that splits the gull-wing rows (T2), mm.
PITCH_BOUNDARY_KEY = "boundary.pitch_mm"
#: Key of the chip size boundary that splits the chip rows (T3), mm.
CHIP_BOUNDARY_KEY = "boundary.chip_size_mm"
#: Key of the row of a chip exactly at the size boundary (T3), a word.
CHIP_AT_BOUNDARY_KEY = "boundary.chip_size.at_boundary"
#: Key of the fabrication tolerance F (T4), mm.
FABRICATION_KEY = "tolerance.fabrication_F"
#: Key of the placement tolerance P (T4), mm.
PLACEMENT_KEY = "tolerance.placement_P"
#: Key of the courtyard grid (T6), mm.
COURTYARD_GRID_KEY = "courtyard.grid_mm"
#: Key of the naming rule (T7).
NAMING_KEY = "naming.rule"
#: Key of the thermal-pad rule (T8), a word.
THERMAL_PAD_KEY = "thermal_pad.rule"


def round_increment_key(kind: str) -> str:
    """@brief The key of the round-off increment of one land dimension (T5).

    @param kind One of ROUND_KINDS.
    @return «round_off.<kind>.increment_mm».
    """
    return f"round_off.{kind}.increment_mm"


def round_direction_key(kind: str) -> str:
    """@brief The key of the round-off direction of one land dimension (T5).

    @param kind One of ROUND_KINDS.
    @return «round_off.<kind>.direction».
    """
    return f"round_off.{kind}.direction"


#: Every key a `Tables` object must carry, in a fixed order.
REQUIRED_KEYS = tuple(
    [fillet_key(row, fillet, level) for row in TERMINAL_ROWS for fillet in FILLETS for level in LEVELS]
    + [PITCH_BOUNDARY_KEY, CHIP_BOUNDARY_KEY, CHIP_AT_BOUNDARY_KEY, FABRICATION_KEY, PLACEMENT_KEY]
    + [key for kind in ROUND_KINDS for key in (round_increment_key(kind), round_direction_key(kind))]
    + [courtyard_key(form, level) for form in LEAD_FORMS for level in LEVELS]
    + [COURTYARD_GRID_KEY, NAMING_KEY, THERMAL_PAD_KEY])

#: Entry class each key must use.
_TEXT_KEYS = frozenset([CHIP_AT_BOUNDARY_KEY, THERMAL_PAD_KEY] + [round_direction_key(kind) for kind in ROUND_KINDS])


def round_to_increment(value: float, increment: float, direction: str) -> float:
    """@brief Round a length to a multiple of an increment in a declared direction.

    @param value Length, mm.
    @param increment Increment, mm (> 0).
    @param direction «up» (ceiling), «down» (floor) or «nearest» (half up).
    @return The rounded length, mm, cleaned to KiCad's 1 nm.
    @throws ValueError When the direction is unknown or the increment is
        not a positive finite number.
    @note The quotient is first rounded to 1e-9 so that a value already on
        the grid (2.4 / 0.05 = 47.99999...) is not pushed one step away by
        float noise.
    """
    if direction not in ROUND_DIRECTIONS:
        raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="direction", value=direction))
    if isinstance(increment, bool) or not isinstance(increment, (int, float)) or not math.isfinite(increment) \
            or increment <= 0:
        raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="increment", value=increment))
    steps = round(value / increment, 9)
    if direction == "up":
        count = math.ceil(steps)
    elif direction == "down":
        count = math.floor(steps)
    else:
        count = math.floor(steps + 0.5)
    return round(count * increment, 6) + 0.0


class Tables:
    """@brief The IPC-7351 table values the calculator reads, by key, with lookups that refuse untranscribed values.

    Built from one entry per REQUIRED_KEYS key. `REAL_TABLES` is built from
    this module; tests build fake ones.
    """

    def __init__(self, entries: Iterable) -> None:
        """@brief Index the entries and check that the key set is exactly REQUIRED_KEYS.

        @param entries TableEntry, TextEntry and NamingRuleEntry objects.
        @throws ValueError When a key repeats, a key is missing or unknown,
            or a key uses the wrong entry class.
        """
        index = {}
        for entry in entries:
            if entry.key in index:
                raise ValueError(tx("tabella IPC-7351: voce duplicata: {key}", key=entry.key))
            index[entry.key] = entry
        wrong = sorted(set(index) ^ set(REQUIRED_KEYS))
        for key in REQUIRED_KEYS:
            if key not in index:
                continue
            expected = (NamingRuleEntry if key == NAMING_KEY else TextEntry if key in _TEXT_KEYS else TableEntry)
            if not isinstance(index[key], expected):
                wrong.append(key)
        if wrong:
            raise ValueError(tx("tabella IPC-7351: voci mancanti, sconosciute o del tipo sbagliato: {keys}",
                                keys=", ".join(wrong)))
        self._entries = {key: index[key] for key in REQUIRED_KEYS}
        self._digest = hashlib.sha256(json.dumps([entry.digest_form() for entry in self._entries.values()],
                                                 sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=True).encode("ascii")).hexdigest()

    def entries(self) -> tuple:
        """@brief Every entry, in REQUIRED_KEYS order.

        @return The tuple of entries.
        """
        return tuple(self._entries.values())

    def entry(self, key: str):
        """@brief The entry of one key, transcribed or not.

        @param key One of REQUIRED_KEYS.
        @return The entry object.
        @throws KeyError When the key is unknown.
        """
        return self._entries[key]

    def digest(self) -> str:
        """@brief SHA-256 of every entry (values, citations, transcription records).

        @return 64 hexadecimal digits.
        """
        return self._digest

    def transcribed_count(self) -> int:
        """@brief How many entries carry a value.

        @return The count; 0 while nothing is transcribed.
        """
        return sum(1 for entry in self._entries.values() if entry.transcribed)

    def value(self, key: str) -> float:
        """@brief The numeric value of one key, mm.

        @param key A numeric key of REQUIRED_KEYS.
        @return The transcribed value.
        @throws IpcTableNotTranscribed When the value is None.
        @throws KeyError When the key is unknown.
        """
        entry = self._entries[key]
        if entry.value_mm is None:
            raise IpcTableNotTranscribed(key, entry.citation)
        return entry.value_mm

    def text(self, key: str) -> str:
        """@brief The word of one worded key.

        @param key A worded key of REQUIRED_KEYS.
        @return The transcribed word.
        @throws IpcTableNotTranscribed When the word is None.
        @throws KeyError When the key is unknown.
        """
        entry = self._entries[key]
        if entry.value is None:
            raise IpcTableNotTranscribed(key, entry.citation)
        return entry.value

    def fillet_goals(self, terminal_type: str, level: str) -> FilletGoals:
        """@brief The toe, heel and side fillet goals of one table row and density level (T1).

        @param terminal_type One of TERMINAL_ROWS (see `terminal_row`).
        @param level One of LEVELS.
        @return The three goals, mm.
        @throws ValueError When the row or level is unknown.
        @throws IpcTableNotTranscribed When a goal is not transcribed.
        """
        if terminal_type not in TERMINAL_ROWS:
            raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="terminal_type", value=terminal_type))
        if level not in LEVELS:
            raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="level", value=level))
        keys = tuple(fillet_key(terminal_type, fillet, level) for fillet in FILLETS)
        jt, jh, js = (self.value(key) for key in keys)
        return FilletGoals(jt, jh, js, keys)

    def terminal_row(self, lead_form: str, *, pitch_mm: Optional[float] = None,
                     chip_size_mm: Optional[float] = None, has_pullback: Optional[bool] = None) -> str:
        """@brief The fillet-table row of a terminal, chosen by the attribute the tables split on (T2, T3).

        @param lead_form One of LEAD_FORMS.
        @param pitch_mm Pitch of the terminals along their row, mm; needed
            for gull-wing leads, compared with the pitch boundary (a pitch
            equal to the boundary is «at or below»).
        @param chip_size_mm Chip length along its terminal axis, mm; needed
            for chips, compared with the chip size boundary; a chip exactly
            at the boundary takes the row the transcribed
            CHIP_AT_BOUNDARY_KEY names.
        @param has_pullback Whether flat no-lead terminals stop short of the
            body edge; needed for flat no-lead terminals.
        @return One of TERMINAL_ROWS.
        @throws ValueError When the lead form is unknown or the attribute it
            needs is not given.
        @throws IpcTableNotTranscribed When a boundary is not transcribed.
        """
        if lead_form == "j_lead":
            return "j_lead"
        if lead_form == "gull_wing":
            if pitch_mm is None:
                raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="pitch_mm", value=pitch_mm))
            boundary = self.value(PITCH_BOUNDARY_KEY)
            return "gull_wing_pitch_above" if pitch_mm > boundary + _EPSILON_MM else "gull_wing_pitch_at_or_below"
        if lead_form == "chip":
            if chip_size_mm is None:
                raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="chip_size_mm",
                                    value=chip_size_mm))
            boundary = self.value(CHIP_BOUNDARY_KEY)
            if abs(chip_size_mm - boundary) <= _EPSILON_MM:
                return "chip_" + self.text(CHIP_AT_BOUNDARY_KEY)
            return "chip_above" if chip_size_mm > boundary else "chip_below"
        if lead_form == "flat_no_lead":
            if not isinstance(has_pullback, bool):
                raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="has_pullback",
                                    value=has_pullback))
            return "flat_no_lead_pullback" if has_pullback else "flat_no_lead_no_pullback"
        raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="lead_form", value=lead_form))

    def fabrication_tolerance(self) -> float:
        """@brief The fabrication tolerance F (T4), mm.

        @return The transcribed value.
        @throws IpcTableNotTranscribed When it is not transcribed.
        """
        return self.value(FABRICATION_KEY)

    def placement_tolerance(self) -> float:
        """@brief The placement tolerance P (T4), mm.

        @return The transcribed value.
        @throws IpcTableNotTranscribed When it is not transcribed.
        """
        return self.value(PLACEMENT_KEY)

    def round_off(self, kind: str) -> RoundOff:
        """@brief The round-off increment and direction of one land dimension (T5).

        @param kind One of ROUND_KINDS.
        @return The increment, mm, and the direction.
        @throws ValueError When the kind is unknown.
        @throws IpcTableNotTranscribed When either part is not transcribed.
        """
        if kind not in ROUND_KINDS:
            raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="kind", value=kind))
        keys = (round_increment_key(kind), round_direction_key(kind))
        return RoundOff(self.value(keys[0]), self.text(keys[1]), keys)

    def courtyard_excess(self, terminal_type: str, level: str) -> float:
        """@brief The courtyard excess of one lead form and density level (T6), mm.

        @param terminal_type One of LEAD_FORMS (the courtyard keys follow the
            lead form; if the transcribed edition splits finer, the keys must
            be extended, never a value repeated by guess).
        @param level One of LEVELS.
        @return The transcribed value.
        @throws ValueError When the lead form or level is unknown.
        @throws IpcTableNotTranscribed When it is not transcribed.
        """
        if terminal_type not in LEAD_FORMS:
            raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="lead_form", value=terminal_type))
        if level not in LEVELS:
            raise ValueError(tx("IPC-7351: {name} non valido: {value!r}", name="level", value=level))
        return self.value(courtyard_key(terminal_type, level))

    def courtyard_grid(self) -> float:
        """@brief The grid the courtyard is rounded to (T6), mm.

        @return The transcribed value.
        @throws IpcTableNotTranscribed When it is not transcribed.
        """
        return self.value(COURTYARD_GRID_KEY)

    def naming_rule(self) -> NamingRule:
        """@brief The land-pattern naming rule (T7).

        @return The transcribed rule.
        @throws IpcTableNotTranscribed When it is not transcribed.
        """
        entry = self._entries[NAMING_KEY]
        if entry.rule is None:
            raise IpcTableNotTranscribed(NAMING_KEY, entry.citation)
        return entry.rule

    def thermal_pad_rule(self) -> str:
        """@brief Whether the transcribed edition gives a land rule for an exposed thermal pad (T8).

        @return «present» or «absent».
        @throws IpcTableNotTranscribed When it is not transcribed.
        """
        return self.text(THERMAL_PAD_KEY)


def density_order_violations(tables: Tables) -> tuple:
    """@brief The fillet goals and courtyard excesses that break the order A >= B >= C.

    Level A asks for the most land, C for the least: within one row and one
    fillet (or one lead form for the courtyard) the value cannot grow from
    A to C. A structural check of a transcription, not a value of the
    standard.

    @param tables The tables to check.
    @return (violations, checked): the keys «<key without level>» whose
        three transcribed values break the order, and how many triplets
        were fully transcribed and checked. Triplets with a None are
        skipped (nothing to compare yet).
    """
    triplets = [[fillet_key(row, fillet, level) for level in LEVELS] for row in TERMINAL_ROWS for fillet in FILLETS]
    triplets += [[courtyard_key(form, level) for level in LEVELS] for form in LEAD_FORMS]
    violations, checked = [], 0
    for keys in triplets:
        values = [tables.entry(key).value_mm for key in keys]
        if any(value is None for value in values):
            continue
        checked += 1
        if not (values[0] >= values[1] - _EPSILON_MM and values[1] >= values[2] - _EPSILON_MM):
            violations.append(keys[0].rsplit(".", 1)[0])
    return tuple(violations), checked


# ── The repository's tables: keys and citations, every value None ──────────
#
# The row and column labels below say what a transcriber looks for; the
# section, table, page and edition are deliberately empty (HANDOFF «PIANO
# VOCE 25», Q1 and Q2 open). They are NOT values of the standard.

#: Row labels of TERMINAL_ROWS, as a transcriber looks them up.
_ROW_LABELS = {
    "gull_wing_pitch_above": "gull-wing leads, pitch above the pitch boundary",
    "gull_wing_pitch_at_or_below": "gull-wing leads, pitch at or below the pitch boundary",
    "j_lead": "J leads",
    "chip_above": "rectangular or square-end chip terminals, size above the chip size boundary",
    "chip_below": "rectangular or square-end chip terminals, size below the chip size boundary",
    "flat_no_lead_pullback": "flat no-lead terminals with pull-back from the body edge",
    "flat_no_lead_no_pullback": "flat no-lead terminals without pull-back",
}

#: Words of each fillet goal for its citation.
_FILLET_WORDS = {"Jt": "toe fillet goal", "Jh": "heel fillet goal", "Js": "side fillet goal"}

#: Lead-form labels of the courtyard rows.
_FORM_LABELS = {"gull_wing": "gull-wing leads", "j_lead": "J leads", "chip": "chip terminals",
                "flat_no_lead": "flat no-lead terminals"}


def _pending(key: str, row: str, column: str, what: str, domain: str = "positive") -> TableEntry:
    """Return an untranscribed numeric entry with the labels a transcriber looks for."""
    return TableEntry(key, None, Citation(row=row, column=column, what=what), domain=domain)


def _pending_text(key: str, row: str, column: str, what: str, allowed: tuple) -> TextEntry:
    """Return an untranscribed worded entry with the labels a transcriber looks for."""
    return TextEntry(key, None, Citation(row=row, column=column, what=what), allowed=allowed)


def _real_entries() -> list:
    """Build the repository's entries: one per REQUIRED_KEYS key, every value None."""
    entries = []
    for row in TERMINAL_ROWS:
        for fillet in FILLETS:
            for level in LEVELS:
                entries.append(_pending(fillet_key(row, fillet, level), _ROW_LABELS[row],
                                        f"{fillet}, density level {level}",
                                        f"{_FILLET_WORDS[fillet]}, mm (T1)", domain="signed"))
    entries.append(_pending(PITCH_BOUNDARY_KEY, "gull-wing leads", "pitch boundary between the two gull-wing rows",
                            "pitch at which the gull-wing fillet rows switch, mm (T2)"))
    entries.append(_pending(CHIP_BOUNDARY_KEY, "chip terminals", "size boundary between the two chip rows",
                            "chip length along its terminal axis at which the chip rows switch, mm; the "
                            "transcriber also confirms that the length (not the width) is compared (T3)"))
    entries.append(_pending_text(CHIP_AT_BOUNDARY_KEY, "chip terminals", "row of a chip exactly at the boundary",
                                 "whether a chip at the boundary size belongs to the row above or below (T3)",
                                 CHIP_BOUNDARY_WORDS))
    entries.append(_pending(FABRICATION_KEY, "fabrication tolerance", "F",
                            "land fabrication tolerance F, mm (T4)", domain="non_negative"))
    entries.append(_pending(PLACEMENT_KEY, "placement tolerance", "P",
                            "component placement tolerance P, mm (T4)", domain="non_negative"))
    for kind in ROUND_KINDS:
        entries.append(_pending(round_increment_key(kind), f"round-off of {kind}", "increment",
                                f"round-off increment of {kind}, mm (T5)"))
        entries.append(_pending_text(round_direction_key(kind), f"round-off of {kind}", "direction",
                                     f"round-off direction of {kind}: up, down or nearest (T5)", ROUND_DIRECTIONS))
    for form in LEAD_FORMS:
        for level in LEVELS:
            entries.append(_pending(courtyard_key(form, level), _FORM_LABELS[form],
                                    f"courtyard excess, density level {level}",
                                    "courtyard excess around body and lands, mm (T6)", domain="non_negative"))
    entries.append(_pending(COURTYARD_GRID_KEY, "courtyard", "round-off grid",
                            "grid the courtyard outline is rounded to, mm (T6)"))
    entries.append(NamingRuleEntry(NAMING_KEY, None, Citation(
        row="land pattern naming convention", column="template, length scales, density level codes",
        what="naming rule: field order, how lengths are written, level suffix, exposed pad (T7)")))
    entries.append(_pending_text(THERMAL_PAD_KEY, "exposed thermal pad", "land rule",
                                 "whether the edition gives a land rule for an exposed thermal pad (T8)",
                                 THERMAL_PAD_WORDS))
    return entries


#: The tables of this repository. Every value is None until a human
#: transcribes it from a licensed copy (HANDOFF «PIANO VOCE 25», Q1).
REAL_TABLES = Tables(_real_entries())

#: Digest of REAL_TABLES. A transcription changes it; update it in the same
#: change (tests/test_ipc7351_tables.py recomputes it), so that no table
#: edit goes unnoticed and every calculation record names its tables.
TABLES_DIGEST = "d345d6cebb97f207be039f9c33baaabe663ca29ad211938ed341ddb263196299"


def tables_digest(tables: Optional[Tables] = None) -> str:
    """@brief The digest of a set of tables, the repository's by default.

    @param tables The tables; None for REAL_TABLES.
    @return 64 hexadecimal digits.
    """
    return (tables or REAL_TABLES).digest()


def fillet_goals(terminal_type: str, level: str) -> FilletGoals:
    """@brief The repository's fillet goals of one row and level (see `Tables.fillet_goals`).

    @param terminal_type One of TERMINAL_ROWS.
    @param level One of LEVELS.
    @return The three goals, mm.
    @throws ValueError When the row or level is unknown.
    @throws IpcTableNotTranscribed When a goal is not transcribed.
    """
    return REAL_TABLES.fillet_goals(terminal_type, level)


def fabrication_tolerance() -> float:
    """@brief The repository's fabrication tolerance F, mm.

    @return The transcribed value.
    @throws IpcTableNotTranscribed When it is not transcribed.
    """
    return REAL_TABLES.fabrication_tolerance()


def placement_tolerance() -> float:
    """@brief The repository's placement tolerance P, mm.

    @return The transcribed value.
    @throws IpcTableNotTranscribed When it is not transcribed.
    """
    return REAL_TABLES.placement_tolerance()


def round_off(kind: str) -> RoundOff:
    """@brief The repository's round-off of one land dimension (see `Tables.round_off`).

    @param kind One of ROUND_KINDS.
    @return The increment, mm, and the direction.
    @throws ValueError When the kind is unknown.
    @throws IpcTableNotTranscribed When either part is not transcribed.
    """
    return REAL_TABLES.round_off(kind)


def courtyard_excess(terminal_type: str, level: str) -> float:
    """@brief The repository's courtyard excess of one lead form and level, mm.

    @param terminal_type One of LEAD_FORMS.
    @param level One of LEVELS.
    @return The transcribed value.
    @throws ValueError When the lead form or level is unknown.
    @throws IpcTableNotTranscribed When it is not transcribed.
    """
    return REAL_TABLES.courtyard_excess(terminal_type, level)


def naming_rule() -> NamingRule:
    """@brief The repository's naming rule (T7).

    @return The transcribed rule.
    @throws IpcTableNotTranscribed When it is not transcribed.
    """
    return REAL_TABLES.naming_rule()


def real_tables() -> Tables:
    """@brief The repository's tables, the default of the calculator.

    @return REAL_TABLES.
    """
    return REAL_TABLES
