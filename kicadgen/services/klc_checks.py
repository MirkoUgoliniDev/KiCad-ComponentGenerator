"""@brief Read-only checks of a generated component against the KiCad Library Conventions.

The checks look at DATA only: the metadata the user typed, the text of the
generated `.kicad_sym` and `.kicad_mod` files. Nothing is deduced from the
name of a part or of a package. Each rule yields a `Finding` with a stable
code, a severity and a message in the interface language; a rule that
cannot be evaluated (no file text given) yields nothing instead of guessing.

Rules covered (KLC 2024 numbering in parentheses where one exists):
designator prefix (S6.1) and its convention for a declared kind (relay:
«K»), description and keywords (S6.2), datasheet and
footprint filters (S6.3), symbol pins on the 100 mil grid with 2.54 mm
length and 1.27 mm texts (S4.1, S4.2), body outline 0.254 mm with
background fill (S3.3), unique pin numbers and positions (S4.3), footprint
courtyard/fabrication layers (F5.3, F5.2), Reference/Value texts (F5.1),
footprint attribute and description (F5.4, F9.1) and file names without the
characters KiCad forbids.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import math
import re
import unicodedata

from ..generators.symbol import (RESERVED_FIELD_NAMES, RESERVED_FIELD_PREFIX, SYMBOL_NAME_ILLEGAL_CHARACTERS,
                                 pin_stack_problem)
from ..generators.symbol_glyphs import parse_sexpr
from .messages import tx

#: Oldest symbol library format with the KiCad 6+ s-expression syntax the
#: checks understand; older files are the legacy `.lib` text format.
MIN_SYMBOL_FORMAT = 20211014
#: Schematic grid the KLC requires for every pin connection point (mm).
PIN_GRID_MM = 2.54
#: Preferred pin length and text size of the KLC (mm).
PIN_LENGTH_MM = 2.54
#: KLC S4.1: longer pins are allowed in steps of 50 mil (mm).
PIN_LENGTH_STEP_MM = 1.27
#: KiCad's default pin name offset, the KLC value; omitted from files when default (mm).
PIN_NAME_OFFSET_MM = 0.508
TEXT_SIZE_MM = 1.27
#: Body outline width and fill the KLC requires for the main body (mm).
BODY_STROKE_MM = 0.254
BODY_FILL = "background"
#: Tolerance of the grid/size comparisons: KiCad writes at most 4-6 decimals.
TOLERANCE = 1e-4

#: Characters KiCad refuses in footprint names: the library separator and
#: the path separators (a footprint is one `.kicad_mod` file, so they would
#: break `Library:Name` references and file names). Control characters are
#: refused as well.
ILLEGAL_NAME_CHARACTERS = ':/\\'
#: Illegal characters per item kind. A symbol lives inside a library file,
#: so `/` is fine there, but KiCad refuses to load a symbol name with
#: `"`, `\\`, `<` or `>`; the set is the generator's own, so the export and
#: this check refuse exactly the same names.
ILLEGAL_NAME_CHARACTERS_BY_KIND = {
    'footprint': ILLEGAL_NAME_CHARACTERS,
    'symbol': SYMBOL_NAME_ILLEGAL_CHARACTERS,
}

SEVERITIES = ('error', 'warning')

#: Finding codes of the REQUIRED metadata fields left empty, mapped to the
#: field key the GUI uses (`MainWindow.METADATA_HELP_TITLES`). User decision
#: of 2026-10-15: designator, description, keywords and datasheet are
#: required, and while one of them is empty the component cannot be
#: installed (no «install anyway» override). Footprint filters stay optional:
#: their empty value is only a warning. The order is the form's row order, so
#: a list of missing fields reads like the form.
REQUIRED_FIELD_CODES = {
    'reference_empty': 'reference',
    'description_empty': 'description',
    'keywords_empty': 'keywords',
    'datasheet_empty': 'datasheet',
}


#: Error codes that stop «Applica ai file» (review 2026-10-15, R2-M1). Apply
#: writes the metadata VALUES into the files by regenerating them, so it must
#: refuse only a value it cannot write: an empty or non-alphabetic
#: designator (the symbol exporter rejects it), text with line breaks or
#: control characters, a filter with path separators, metadata that are not
#: a dictionary. Everything else is NOT here on purpose:
#: - empty description/keywords/datasheet are valid empty properties;
#: - file-level findings of the footprint (unreadable, no version, missing
#:   attribute…) are what the regeneration itself repairs, and their hint
#:   says «Applica ai file»: refusing them would make the remedy unreachable;
#: - symbol and name findings are the business of the install-time
#:   confirmation (`MainWindow._confirm_klc_errors`) and of their own
#:   remedies (symbol tab, project rename); since Apply is required before
#:   installing, refusing them here would turn that confirmation into a
#:   hard block.
#: Every code here has a hint that names a field of «Metadati del
#: componente», never «Applica ai file» (tests/test_klc_findings_ui.py).
WRITE_BLOCKING_CODES = frozenset({
    'metadata_type', 'reference_empty', 'reference_letters', 'description_multiline',
    'keywords_multiline', 'datasheet_format', 'fp_filters_format',
})


#: Field of «Metadati del componente» each metadata finding is about
#: (`MainWindow.METADATA_HELP_TITLES` keys). The GUI marks that field with
#: the finding's severity (user, 2026-10-17: «if it is empty, why not
#: highlight it instead of only writing it below?»). Every code
#: `check_metadata` can emit is here except `metadata_type`, which concerns
#: no single field (tests/test_klc_field_marks.py keeps the list complete).
METADATA_FIELD_OF_CODE = {
    'reference_empty': 'reference',
    'reference_letters': 'reference',
    'reference_convention': 'reference',
    'description_empty': 'description',
    'description_multiline': 'description',
    'keywords_empty': 'keywords',
    'keywords_multiline': 'keywords',
    'datasheet_empty': 'datasheet',
    'datasheet_format': 'datasheet',
    'datasheet_blanks': 'datasheet',
    'fp_filters_empty': 'fp_filters',
    'fp_filters_format': 'fp_filters',
}


def field_findings(findings) -> dict:
    """@brief The metadata findings grouped by the field they are about.

    @param findings Iterable of `Finding`, e.g. the result of `check_all`.
    @return {field key: (severity, [messages])}: 'error' when any finding of
        that field is an error, else 'warning'; messages in finding order.
        Fields without findings, and findings of no field (symbol, files,
        names), are left out.
    """
    grouped = {}
    for finding in findings:
        field = METADATA_FIELD_OF_CODE.get(finding.code)
        if field is None:
            continue
        severity, messages = grouped.get(field, ('warning', []))
        if finding.severity == 'error':
            severity = 'error'
        grouped[field] = (severity, messages + [finding.message])
    return grouped


def field_finding_list(findings) -> dict:
    """@brief The metadata findings themselves, grouped by the field they are about.

    @param findings Iterable of `Finding`, e.g. the result of `check_all`.
    @return {field key: [Finding, ...]}: errors first, then warnings, each
        group in finding order. Fields without findings, and findings of no
        field (symbol, files, names), are left out.
    @note The companion of `field_findings` for the mark beside a field: its
        window shows every finding with its remedy and offers the declared
        fix (`fix`, `fix_value`), which the plain messages do not carry.
    """
    grouped: dict = {}
    for finding in findings:
        field = METADATA_FIELD_OF_CODE.get(finding.code)
        if field is not None:
            grouped.setdefault(field, []).append(finding)
    return {field: sorted(items, key=lambda finding: finding.severity != 'error')
            for field, items in grouped.items()}


def missing_required_fields(findings) -> list[str]:
    """@brief The required metadata fields that the findings report as empty.

    @param findings Iterable of `Finding`, e.g. the result of `check_all`.
    @return Field keys (`reference`, `description`, `keywords`, `datasheet`)
        in form order, each at most once; empty when every required field
        has a value.
    @note Only the `*_empty` codes count: a filled but malformed value (e.g.
        a multi-line description) is a different error: «Applica ai file»
        refuses it (`WRITE_BLOCKING_CODES`), so it never reaches the files
        or the installation; it is not part of the required-field block.
    """
    codes = {finding.code for finding in findings}
    return [field for code, field in REQUIRED_FIELD_CODES.items() if code in codes]


# ── How to fix each finding (user decision of 2026-10-15, option 3) ─────────
#
# The message of a finding says WHAT is wrong; the user found the list
# unclear because it never said what to do about it. Each code therefore has
# a hint, an Italian catalogue source translated through `tx`, that says WHAT
# to change and WHERE in the program (field of «Metadati del componente»,
# tab, or command). The GUI only displays it, as the tooltip of the row.
# Several codes share one text when the remedy is the same, so a remedy is
# worded (and translated) once. tests/test_klc_findings_ui.py enumerates every
# code this module can produce and fails when one has no hint: a new rule
# without a remedy cannot be merged by accident.

_HINT_NAME_EMPTY = ('Il componente non ha nome: il nome è quello del progetto. '
                    'Dagli un nome con File › «Rinomina progetto...».')
_HINT_NAME_ILLEGAL = ('Rinomina il progetto con File › «Rinomina progetto...» togliendo i caratteri '
                      'indicati: il nome del progetto è il nome di footprint e simbolo.')
_HINT_NAME_SPACES = ('Facoltativo: rinomina il progetto con File › «Rinomina progetto...» '
                     'sostituendo gli spazi con «_» o «-».')
# The symbol remedies name commands that exist where the list is read (review
# 2026-11-15): the KLC list sits in the KiCad tab, which no longer has
# «Esporta simbolo KiCad…» (Export KiCad symbol). A file problem is repaired
# by «Applica ai file» (Apply to files), which regenerates the footprint and
# rewrites `<name>.kicad_sym` from the applied symbol even when nothing was
# edited; a pin problem is edited in the Symbol tab, whose «Applica» (Apply)
# rewrites the same file, so no second «re-export» step exists.
_HINT_SYMBOL_FILE = ('Il file .kicad_sym nella cartella del componente è vuoto, danneggiato o non è un '
                     'simbolo KiCad: riscrivilo con «Applica ai file» in «Metadati del componente» invece '
                     'di modificarlo a mano.')
_HINT_SYMBOL_GENERATED = ('Riscrivi il simbolo con «Applica ai file» in «Metadati del componente»: il '
                          'programma lo scrive secondo le convenzioni KLC, quindi un file modificato a mano '
                          'torna conforme.')
_HINT_PIN_LAYOUT = ('Nella scheda «Simbolo» ridisponi il pin indicato sulla griglia di 2,54 mm e '
                    'premi Applica: il file del simbolo viene riscritto.')
_HINT_FOOTPRINT_FILE = ('Il file .kicad_mod nella cartella del componente è vuoto, danneggiato o non è un '
                        'footprint: rigeneralo con «Applica ai file» in «Metadati del componente», invece '
                        'di modificarlo a mano.')
_HINT_FOOTPRINT_GENERATED = ('Rigenera il footprint con «Applica ai file» in «Metadati del componente»: il '
                             'programma lo scrive secondo le convenzioni KLC, quindi un file modificato a '
                             'mano torna conforme.')
_HINT_FOOTPRINT_OUTLINE = ('Rigenera il footprint con «Applica ai file» in «Metadati del componente»: '
                           'courtyard e contorno di fabbricazione vengono disegnati attorno a pad e corpo. '
                           'Se mancano ancora, controlla le dimensioni del corpo nella scheda '
                           '«Footprint».')

#: Code -> Italian source of the remedy shown as the tooltip of the finding.
FIX_HINTS = {
    'metadata_type': ('Errore interno: i metadati non sono un elenco di campi. Riapri il progetto; se si '
                      'ripete, segnala il problema dal menu «?».'),
    'reference_empty': ('Scrivi un prefisso di sole lettere (U, J, K…) nel campo «Designatore di '
                        'riferimento» di «Metadati del componente», in questa scheda.'),
    'reference_letters': ('Nel campo «Designatore di riferimento» di «Metadati del componente» lascia solo '
                          'lettere: togli cifre, spazi e «?», il numero lo aggiunge KiCad.'),
    'reference_convention': ('Facoltativo: scrivi il prefisso indicato nel campo «Designatore di '
                             'riferimento» di «Metadati del componente»; così com’è si installa lo stesso.'),
    'description_empty': ('Scrivi una riga che dica che cosa è il componente (funzione, package, dimensioni '
                          'principali) nel campo «Descrizione» di «Metadati del componente».'),
    'description_multiline': ('Nel campo «Descrizione» di «Metadati del componente» porta il testo su una '
                              'sola riga, senza a capo né tabulazioni.'),
    'keywords_empty': ('Scrivi alcune parole separate da spazi (famiglia, funzione, package) nel campo '
                       '«Parole chiave» di «Metadati del componente».'),
    'keywords_multiline': ('Nel campo «Parole chiave» di «Metadati del componente» togli a capo e '
                           'tabulazioni: solo parole separate da spazi.'),
    'datasheet_empty': ('Incolla l’URL del documento tecnico, o il percorso del file, nel campo «Datasheet '
                        '(URL o file)» di «Metadati del componente».'),
    'datasheet_format': ('Nel campo «Datasheet (URL o file)» di «Metadati del componente» togli a capo e '
                         'caratteri di controllo dall’URL o dal percorso.'),
    'datasheet_blanks': ('Facoltativo: nel campo «Datasheet (URL o file)» di «Metadati del componente» '
                         'preferisci un URL o un percorso senza spazi; così com’è si installa lo stesso.'),
    'fp_filters_empty': ('Facoltativo: nel campo «Filtri footprint» di «Metadati del componente» scrivi uno '
                         'schema come «Nome*», oppure lascia la proposta in grigio.'),
    'fp_filters_format': ('Nel campo «Filtri footprint» di «Metadati del componente» usa solo nomi con * e ?, '
                          'separati da spazi, senza separatori di percorso e con al più un «:».'),
    # The footprint and the symbol carry the component name, i.e. the
    # project name: the remedy is the same for both kinds.
    'footprint_name_empty': _HINT_NAME_EMPTY,
    'footprint_name_illegal': _HINT_NAME_ILLEGAL,
    'footprint_name_spaces': _HINT_NAME_SPACES,
    'symbol_name_empty': _HINT_NAME_EMPTY,
    'symbol_name_illegal': _HINT_NAME_ILLEGAL,
    'symbol_name_spaces': _HINT_NAME_SPACES,
    'symbol_unreadable': _HINT_SYMBOL_FILE,
    'symbol_format': _HINT_SYMBOL_FILE,
    'symbol_version': ('Il simbolo è scritto in un formato vecchio o senza versione: riscrivilo con '
                       '«Applica ai file» in «Metadati del componente», che usa il formato attuale.'),
    'pin_names_offset': _HINT_SYMBOL_GENERATED,
    # The program never writes a repeated field name (the symbol writer
    # refuses it), so a duplicate comes from a hand-edited file.
    'field_duplicate': _HINT_SYMBOL_GENERATED,
    'field_empty': ('Facoltativo: nella scheda «Simbolo», sezione «Campi», scrivi il valore del campo '
                    'o toglilo, poi premi Applica: il file del simbolo viene riscritto.'),
    'body_stroke': _HINT_SYMBOL_GENERATED,
    'body_fill': _HINT_SYMBOL_GENERATED,
    'pin_position': _HINT_PIN_LAYOUT,
    'pin_grid': _HINT_PIN_LAYOUT,
    'pin_length': ('Nella scheda «Simbolo» porta la lunghezza del pin a 2,54 mm o a un multiplo '
                   'di 1,27 mm e premi Applica: il file del simbolo viene riscritto.'),
    'pin_text_size': ('Nella scheda «Simbolo» porta i testi del pin a 1,27 mm e premi Applica: il '
                      'file del simbolo viene riscritto.'),
    'pin_duplicate': ('Nella scheda «Simbolo» correggi la numerazione confrontandola con il '
                      'pinout del documento: ogni pin ha un numero diverso. Poi premi Applica: il file del '
                      'simbolo viene riscritto.'),
    'pin_overlap': ('Nella scheda «Simbolo» separa i pin sovrapposti (o lascia visibile uno solo '
                    'dei pin con lo stesso nome) e premi Applica: il file del simbolo viene riscritto.'),
    'pin_number_spaces': ('Nella scheda «Simbolo» togli gli spazi dal numero del pin (deve essere '
                          'uguale al numero del pad del footprint) e premi Applica: il file del simbolo '
                          'viene riscritto.'),
    'pin_name_spaces': ('Facoltativo: nella scheda «Simbolo» sostituisci gli spazi del nome del pin '
                        'con «_», come fa KiCad al caricamento, e premi Applica: il file del simbolo viene '
                        'riscritto.'),
    'footprint_unreadable': _HINT_FOOTPRINT_FILE,
    'footprint_format': _HINT_FOOTPRINT_FILE,
    'footprint_version': _HINT_FOOTPRINT_FILE,
    'footprint_attr': _HINT_FOOTPRINT_GENERATED,
    'footprint_reference': _HINT_FOOTPRINT_GENERATED,
    'footprint_value': _HINT_FOOTPRINT_GENERATED,
    'footprint_pads': ('Il footprint non ha pad: controlla i contatti nella scheda «Footprint» (o '
                       'ripeti l’analisi nella scheda «Progetto»), poi rigenera con «Applica ai file».'),
    'footprint_descr': ('Compila «Descrizione» in «Metadati del componente» e premi «Applica ai file»: la '
                        'stessa riga va nel campo descr del footprint.'),
    'footprint_courtyard': _HINT_FOOTPRINT_OUTLINE,
    'footprint_fab': _HINT_FOOTPRINT_OUTLINE,
}


def fix_hint(code: str) -> str:
    """@brief The translated remedy of a finding code.

    @param code A finding code (`Finding.code`).
    @return What to change and where, in the interface language; '' for a
        code without a hint (only possible for codes made outside this
        module, e.g. in tests: every code of this module has one).
    """
    source = FIX_HINTS.get(code)
    return tx(source) if source else ''


@dataclass(frozen=True)
class Finding:
    """@brief One KLC check result.

    @param code Stable identifier of the rule (e.g. `pin_grid`), for tests
        and for filtering; never shown as the only text.
    @param severity `error` (KiCad or the KLC rejects it) or `warning`
        (the KLC discourages it, the file still loads).
    @param message Translated text for the user.
    @param hint Translated remedy (what to change and where); filled by the
        checks from `FIX_HINTS`, '' when built without one.
    @param fix Stable id of a SAFE automatic fix (see `FIX_IDS`), '' when
        the finding has none. Structured on purpose: the GUI offers its
        «Correggi» button from this id, never from the translated message.
    @param fix_value Value the fix applies (e.g. the proposed name of
        `name_spaces_to_underscore`), '' without a fix.
    """
    code: str
    severity: str
    message: str
    hint: str = ''
    fix: str = ''
    fix_value: str = ''

    def __post_init__(self) -> None:
        """@brief Refuse a severity outside `SEVERITIES`.

        @throws ValueError For an unknown severity.
        """
        if self.severity not in SEVERITIES:
            raise ValueError(f'severity: expected one of {SEVERITIES}')


def _error(code: str, message: str) -> Finding:
    """An error finding with the remedy of its code attached."""
    return Finding(code, 'error', message, fix_hint(code))


def _warning(code: str, message: str) -> Finding:
    """A warning finding with the remedy of its code attached."""
    return Finding(code, 'warning', message, fix_hint(code))


def _has_control(text: str) -> bool:
    return any(unicodedata.category(c) in ('Cc', 'Cs') for c in text)


def _string(metadata: dict, key: str) -> str:
    value = metadata.get(key, '')
    return value if isinstance(value, str) else ''


def name_findings(name: str, *, code: str, label: str, kind: str = 'footprint') -> list[Finding]:
    """@brief Check a symbol or footprint name for characters KiCad forbids or discourages.

    @param name Name to check (not a path).
    @param code Finding code prefix, e.g. `footprint_name`.
    @param label Translated label of the item, used in the messages.
    @param kind `footprint` (default) or `symbol`: selects the illegal set
        of `ILLEGAL_NAME_CHARACTERS_BY_KIND`.
    @return Error for empty name, a character of the kind's illegal set or
        control characters; warning for spaces (allowed by KiCad,
        discouraged by the KLC).
    @throws KeyError For an unknown `kind`.
    """
    illegal = ILLEGAL_NAME_CHARACTERS_BY_KIND[kind]
    findings = []
    if not name or not name.strip():
        return [_error(code + '_empty', tx('{label}: nome vuoto.', label=label))]
    if _has_control(name) or any(c in illegal for c in name):
        findings.append(_error(code + '_illegal', tx(
            '{label}: il nome «{name}» contiene caratteri vietati da KiCad ({characters} o di controllo).',
            label=label, name=name, characters=' '.join(illegal))))
    if any(c.isspace() for c in name):
        finding = _warning(code + '_spaces', tx(
            '{label}: il nome «{name}» contiene spazi, sconsigliati dalle convenzioni KiCad.',
            label=label, name=name))
        proposed = proposed_name_without_spaces(name)
        # The fix is offered only when it is SAFE: the proposed name must be
        # clean for this kind (no finding at all), so a click on «Correggi»
        # never trades one finding for another (e.g. a name that also holds
        # a forbidden character is left to the user).
        if proposed and not name_findings(proposed, code=code, label=label, kind=kind):
            finding = replace(finding, fix=FIX_NAME_SPACES, fix_value=proposed)
        findings.append(finding)
    return findings


#: Fix id of a name with spaces: rename it with `proposed_name_without_spaces`.
FIX_NAME_SPACES = 'name_spaces_to_underscore'
#: Fix id of a designator that is not the conventional prefix of the declared
#: kind: write the prefix (`fix_value`) in the reference designator field.
#: Safe because the value is the one the rule itself names
#: (`CONVENTIONAL_REFERENCE_BY_KIND`) and the field is only edited, as by
#: typing: nothing reaches the files before the user applies the metadata.
FIX_REFERENCE_CONVENTION = 'reference_conventional_prefix'
#: Every automatic fix id a finding can carry.
FIX_IDS = (FIX_NAME_SPACES, FIX_REFERENCE_CONVENTION)
#: The fix ids whose whole effect is to write `fix_value` in the metadata
#: field the finding is about (`METADATA_FIELD_OF_CODE`). The others act
#: elsewhere (a rename of the project) and are offered on the list row only.
FIELD_VALUE_FIXES = (FIX_REFERENCE_CONVENTION,)


def proposed_name_without_spaces(name: str) -> str:
    """@brief The component name with its blanks replaced by «_» (KLC: no spaces in names).

    @param name Name to fix.
    @return The name stripped at both ends, each run of blanks (together
        with the underscores touching it) replaced by ONE «_»; every other
        character is kept as written, so a name valid apart from its spaces
        stays valid. Underscore runs that touch no blank are kept unchanged.
        '' for a name made of blanks only.
    """
    return re.sub(r'_*\s[\s_]*', '_', str(name).strip())


#: Conventional designator prefix of a component kind the DATA declare
#: (review 2026-11-15: generated relays carried «U» or «RELE» and nothing
#: pointed to «K»). Sources: the class letter «K» (relay, contactor) of IEEE
#: Std 315-1975 / ASME Y14.44, the class K of IEC 81346-2, and KiCad's own
#: `Relay` symbol library, whose symbols all carry Reference «K». A kind is
#: here only when the analysis DECLARES it (`declared_kind`), never from a
#: part, package or file name; a new kind needs its own message in
#: `check_metadata` too.
CONVENTIONAL_REFERENCE_BY_KIND = {'relay': 'K'}

#: Every designator prefix a cited standard assigns to a declared kind: the
#: convention is met by ANY of them (the proposal above is the first one).
#: Relay, sources cited code by code:
#: - «K»: IEEE Std 315-1975 / ASME Y14.44 class letter for a relay (and the
#:   class letter of IEC 81346-2), and the Reference of every symbol of
#:   KiCad's `Relay` library;
#: - «KF»: IEC 81346-2 (2009 and 2019 editions), class K «processing signals
#:   or information», subclass KF «processing electrical signals», whose
#:   examples include the auxiliary relay and the time relay.
#: NOT accepted, on purpose: «QA» (IEC 81346-2 «switching electrical energy
#: circuits»: contactors, circuit breakers) names another kind of object, a
#: power switching device, not a signal relay; «KA», «KM», «KT» come from
#: national practices (GB/T, older DIN 40719) not cited here; and any other
#: prefix that merely starts with «K» («KEY», «KBD»). DECLARED LIMIT: the
#: two IEC codes were taken from the standard's published tables as known
#: when this was written, not re-read here; a code proved by the standard's
#: text is added to this table, not matched by a prefix rule.
ACCEPTED_REFERENCES_BY_KIND = {'relay': frozenset({'K', 'KF'})}

#: Declared pin functions of a switched contact (the closed set of
#: `generators.symbol_relay.RELAY_PIN_FUNCTIONS`, without `coil`/`other`).
_CONTACT_FUNCTIONS = frozenset({'common', 'nc', 'no'})


def declared_kind(pin_functions) -> str | None:
    """@brief The component kind that the DECLARED pin functions establish, or None.

    @param pin_functions Iterable of the `function` values the analysis
        declared for the pins (closed set `coil`, `common`, `nc`, `no`,
        `other`, compared case-insensitively; None and other values are
        ignored), or None when the functions are not known.
    @return 'relay' when at least one pin is declared `coil` AND at least
        one is a switched contact (`common`, `nc` or `no`): a coil that
        operates contacts is what a relay is, whatever the part is called.
        None otherwise: a coil alone (inductor, solenoid) or contacts alone
        (a switch) are not relays, and no declared function is no kind.
    @note Structural on purpose: the free-text pin NAMES («COIL», «A1»...)
        are never read, only the closed `function` attribute.
    @note Known limit, hence an advisory WARN only (`check_metadata`): a
        declared coil plus a declared contact does not prove that the coil
        operates those contacts. A solenoid valve with a position switch, or
        a circuit breaker with a shunt-trip coil and auxiliary contacts,
        declares the same functions and is not a relay; the attributes say
        nothing about which part actuates which. What would settle it is a
        declared actuation link (coil -> contacts), which the analysis does
        not ask for today.
    """
    if pin_functions is None:
        return None
    functions = {value.strip().lower() for value in pin_functions if isinstance(value, str)}
    if 'coil' in functions and functions & _CONTACT_FUNCTIONS:
        return 'relay'
    return None


def check_metadata(metadata: dict, footprint_name: str, *, pin_functions=None) -> list[Finding]:
    """@brief Check the library metadata of a component (KLC S6) and its footprint name.

    @param metadata Keys `reference`, `description`, `keywords`, `datasheet`,
        `fp_filters`; strings, each may be missing (treated as empty).
    @param footprint_name Footprint name the files will carry.
    @param pin_functions The declared `function` of every pin (see
        `declared_kind`), or None when unknown: then the designator is not
        compared with a conventional prefix (a rule that cannot be evaluated
        yields nothing).
    @return Findings in rule order; empty when everything complies.
    @note The designator prefix must be letters only (S6.1: `U`, `K`, `RV`,
        no digits, spaces or `?`): KiCad appends the number itself.
    @note A valid prefix that is none of the codes the cited standards give
        the declared kind (`ACCEPTED_REFERENCES_BY_KIND`) is a WARNING only: the
        convention is advice, the component installs and works the same.
    @note An empty required field (see `REQUIRED_FIELD_CODES`; blanks only
        count as empty) is an ERROR since 2026-10-15: it blocks the
        installation. Footprint filters stay optional (warning).
    """
    findings = []
    if not isinstance(metadata, dict):
        return [_error('metadata_type', tx('Metadati non validi: atteso un dizionario.'))]
    reference = _string(metadata, 'reference').strip()
    if not reference:
        findings.append(_error('reference_empty', tx(
            'Designatore vuoto: campo obbligatorio, serve un prefisso come U, K o J.')))
    elif not reference.isalpha():
        findings.append(_error('reference_letters', tx(
            'Designatore «{reference}»: solo lettere, senza cifre, spazi o «?».', reference=reference)))
    elif declared_kind(pin_functions) == 'relay':
        expected = CONVENTIONAL_REFERENCE_BY_KIND['relay']
        # CONTRACT CHANGED 2026-11-15 (round 2): the message cited IEC 81346
        # yet flagged its own two-letter codes (`!= 'K'`).
        # CONTRACT CHANGED 2026-11-15 (round 3): round 2 accepted ANY prefix
        # starting with «K», so «KEY» or «KBD» passed as a relay designator;
        # only the codes the cited standards assign are accepted now
        # (`ACCEPTED_REFERENCES_BY_KIND`), letter case aside as before.
        if reference.upper() not in ACCEPTED_REFERENCES_BY_KIND['relay']:
            # The fix is declared, never read back from the message: its
            # value is the prefix this very rule proposes (user, 2026-11-27).
            findings.append(replace(_warning('reference_convention', tx(
                'Designatore «{reference}»: i pin dichiarati (bobina e contatti) sono quelli di un relè, '
                'che per convenzione (IEEE 315, IEC 81346, libreria Relay di KiCad) si indica con '
                '«{expected}».', reference=reference, expected=expected)),
                fix=FIX_REFERENCE_CONVENTION, fix_value=expected))

    description = _string(metadata, 'description')
    if _has_control(description):
        findings.append(_error('description_multiline', tx(
            'Descrizione su più righe o con caratteri di controllo: deve stare su una riga.')))
    elif not description.strip():
        # Required field (user, 2026-10-15): an error, so it blocks installing.
        findings.append(_error('description_empty', tx(
            'Descrizione vuota: campo obbligatorio, l’installazione resta bloccata finché manca.')))

    keywords = _string(metadata, 'keywords')
    if _has_control(keywords):
        findings.append(_error('keywords_multiline', tx(
            'Parole chiave con caratteri di controllo: devono stare su una riga.')))
    elif not keywords.strip():
        findings.append(_error('keywords_empty', tx(
            'Parole chiave vuote: campo obbligatorio, l’installazione resta bloccata finché mancano.')))

    datasheet = _string(metadata, 'datasheet')
    if _has_control(datasheet):
        findings.append(_error('datasheet_format', tx(
            'Datasheet «{datasheet}»: deve essere un URL o un percorso senza spazi.', datasheet=datasheet)))
    elif any(c.isspace() for c in datasheet.strip()):
        # KiCad accepts blanks in the Datasheet property (it is a path); the
        # KLC asks for a link, which a path with blanks seldom is: advice only.
        findings.append(_warning('datasheet_blanks', tx(
            'Datasheet «{datasheet}»: deve essere un URL o un percorso senza spazi.', datasheet=datasheet)))
    elif not datasheet.strip():
        findings.append(_error('datasheet_empty', tx(
            'Datasheet vuoto: campo obbligatorio, indicare l’URL o il percorso del documento.')))

    fp_filters = _string(metadata, 'fp_filters')
    if _has_control(fp_filters):
        findings.append(_error('fp_filters_format', tx(
            'Filtri footprint con caratteri di controllo.')))
    elif not fp_filters.strip():
        findings.append(_warning('fp_filters_empty', tx(
            'Filtri footprint vuoti: un filtro come «{suggestion}» limita le scelte al footprint giusto.',
            suggestion=f'{footprint_name}*' if footprint_name else 'Nome*')))
    else:
        for pattern in fp_filters.split():
            # A filter may carry one library nickname before `:` (KiCad matches
            # «Lib:Name» when the pattern contains a colon); path separators never.
            if pattern.count(':') > 1 or any(c in '/\\' for c in pattern):
                findings.append(_error('fp_filters_format', tx(
                    'Filtro footprint «{pattern}»: ammessi solo nome, * e ?.', pattern=pattern)))

    findings.extend(name_findings(footprint_name, code='footprint_name', label=tx('Footprint')))
    return findings


# ── s-expression helpers (nested lists from symbol_glyphs.parse_sexpr) ──────

def _unit_pins(symbol) -> list[tuple[str, list]]:
    """(unit key, pin form) for every pin of a library symbol.

    Pins live in the sub-symbols `NAME_<unit>_<style>`; the unit key is the
    sub-symbol name, so two units never see each other's pins. A pin written
    directly in the parent symbol (older files) belongs to the unit ''.
    """
    pairs = []
    for item in symbol[2:] if len(symbol) > 2 else []:
        if not isinstance(item, list) or not item:
            continue
        if item[0] == 'pin':
            pairs.append(('', item))
        elif item[0] == 'symbol':
            unit = str(item[1]) if len(item) > 1 else ''
            pairs.extend((unit, pin) for pin in _forms(item, 'pin'))
    return pairs


def _pin_hidden(pin) -> bool:
    """True for a hidden pin: `hide` token (KiCad 6) or `(hide yes)` (KiCad 8+)."""
    for item in pin[1:]:
        if item == 'hide':
            return True
        if isinstance(item, list) and item and item[0] == 'hide':
            return len(item) < 2 or str(item[1]).lower() != 'no'
    return False


def _is_pin_stack(pins: list) -> bool:
    """True when pins at one position are a legal stack (KLC S4.3).

    `pins` holds (name, electrical type, hidden, angle, length) per pin.
    The rule is the generator's own (`symbol.pin_stack_problem`), so the
    editor and this check cannot disagree: the same name, at most one pin
    visible, the hidden pins of the visible pin's type (or `passive` under
    a supply or output pin), no not-connected pin, one angle and length.
    Before 2026-11-18 only the name and the visible count were compared,
    so a stack of different electrical types passed. A file with no visible
    pin in the stack is still tolerated here (the generator never writes one).
    """
    return pin_stack_problem(pins, require_visible=False) is None


def _field_findings(symbol, name: str) -> list[Finding]:
    """The findings on the properties (fields) of one library symbol.

    A property name written more than once, compared without regard to
    case, is an error (`field_duplicate`): kicad-cli 10 silently renames a
    second «MPN» to «MPN_1» and drops a «value» beside the mandatory Value
    (measured 2026-11-19, see `symbol.field_name_problem`). A user field
    (not one of `symbol.RESERVED_FIELD_NAMES`, not `ki_…`) with an empty
    value is a warning (`field_empty`): it reaches the schematic and the BOM
    as a blank column. The standard properties are left to the metadata
    checks, which already judge an empty datasheet or description.
    """
    findings = []
    counts: dict[str, list] = {}
    for item in symbol[2:] if len(symbol) > 2 else []:
        if not (isinstance(item, list) and len(item) > 2 and item[0] == 'property'):
            continue
        field, value = str(item[1]), str(item[2])
        counts.setdefault(field.casefold(), []).append(field)
        folded = field.casefold()
        standard = folded in {reserved.casefold() for reserved in RESERVED_FIELD_NAMES} or folded.startswith(
            RESERVED_FIELD_PREFIX)
        if not standard and not value.strip():
            findings.append(_warning('field_empty', tx(
                'Simbolo «{name}»: il campo «{field}» è vuoto.', name=name, field=field)))
    for spellings in counts.values():
        if len(spellings) > 1:
            findings.append(_error('field_duplicate', tx(
                'Simbolo «{name}»: il campo «{field}» compare {count} volte.',
                name=name, field=spellings[0], count=len(spellings))))
    return findings


def _forms(tree, name: str):
    """Every form named `name` at any depth, in document order."""
    found = []
    stack = [tree]
    while stack:
        node = stack.pop(0)
        if isinstance(node, list):
            if node and node[0] == name:
                found.append(node)
            stack[0:0] = [item for item in node if isinstance(item, list)]
    return found


def _child(form, name):
    for item in form:
        if isinstance(item, list) and item and item[0] == name:
            return item
    return None


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _on_grid(value: float) -> bool:
    return abs(value / PIN_GRID_MM - round(value / PIN_GRID_MM)) * PIN_GRID_MM <= TOLERANCE


def _font_size(form) -> tuple[float, float] | None:
    effects = _child(form, 'effects')
    font = _child(effects, 'font') if effects else None
    size = _child(font, 'size') if font else None
    if size is None or len(size) < 3:
        return None
    width, height = _number(size[1]), _number(size[2])
    return None if width is None or height is None else (width, height)


def _parse(text: str, code: str, label: str) -> tuple[list | None, list[Finding]]:
    if not isinstance(text, str) or not text.strip():
        return None, [_error(code, tx('{label}: file vuoto.', label=label))]
    try:
        return parse_sexpr(text), []
    except ValueError as exc:
        return None, [_error(code, tx('{label}: file non leggibile: {error}', label=label, error=exc))]


def _language_token() -> str:
    """@brief The code of the active message language, the cache key of the file checks.

    @return `I18n.language` of the registered translator (`messages.set_translator`
        receives its bound `raw` method), or "it", the language of the
        sources, when none is registered or it carries no language.
    @note The cached file checks below return translated messages, so their
        cache key includes the language. The CODE, not a translated sentence
        (review pass 3): two languages lacking an entry, or a catalogue edited
        so that two texts coincide, would otherwise share a key and serve
        findings cached in another language.
    """
    from . import messages
    translator = messages._translator  # noqa: SLF001 - the registered translator is module state
    owner = getattr(translator, "__self__", None)
    language = getattr(owner, "language", None)
    return language if isinstance(language, str) and language else "it"


@lru_cache(maxsize=8)
def _cached_symbol_findings(text: str, _language: str) -> tuple:
    """@brief `_check_symbol_text` memoised per text and message language."""
    return tuple(_check_symbol_text(text))


@lru_cache(maxsize=8)
def _cached_footprint_findings(text: str, _language: str) -> tuple:
    """@brief `_check_footprint_text` memoised per text and message language."""
    return tuple(_check_footprint_text(text))


def check_symbol_text(text: str) -> list[Finding]:
    """@brief Check a `.kicad_sym` text against the symbol rules of the KLC (cached).

    @param text Whole library text (one or more symbols).
    @return See `_check_symbol_text`; a new list on every call.
    @note The window re-checks the files on every metadata keystroke; the
        parse of a large library cost tens of milliseconds each time
        (review pass 2 of 2026-10-15, L2). Findings are immutable, so the
        cached tuple is safe to share; the cache follows the text and the
        message language.
    """
    return list(_cached_symbol_findings(text, _language_token()))


def check_footprint_text(text: str) -> list[Finding]:
    """@brief Check a `.kicad_mod` text against the footprint rules of the KLC (cached).

    @param text Whole footprint file text.
    @return See `_check_footprint_text`; a new list on every call.
    @note Cached like `check_symbol_text`, for the same reason.
    """
    return list(_cached_footprint_findings(text, _language_token()))


def _check_symbol_text(text: str) -> list[Finding]:
    """@brief Check a `.kicad_sym` text against the symbol rules of the KLC.

    @param text Whole library text (one or more symbols).
    @return Findings: format version (error), empty symbol name or one with
        a character KiCad refuses (error, `symbol_name_*`), pin off the 100 mil grid
        (error), duplicate pin number or two pins at one position (error),
        pin length other than 2.54 mm, pin texts other than 1.27 mm, body
        outline other than 0.254 mm/background fill, missing pin name
        offset (warnings); a property name repeated (error) or a user field
        left empty (warning), see `_field_findings`.
    @note The body is the largest rectangle of the symbol: that is what the
        KLC calls the outline, whatever the symbol is called.
    """
    tree, findings = _parse(text, 'symbol_unreadable', tx('Simbolo'))
    if tree is None:
        return findings
    library = next((form for form in tree if isinstance(form, list) and form and form[0] == 'kicad_symbol_lib'), None)
    if library is None:
        return [_error('symbol_format', tx('Simbolo: il file non è una libreria di simboli KiCad.'))]
    version = _child(library, 'version')
    number = _number(version[1]) if version and len(version) > 1 else None
    if number is None:
        findings.append(_error('symbol_version', tx('Simbolo: versione del formato mancante.')))
    elif number < MIN_SYMBOL_FORMAT:
        findings.append(_error('symbol_version', tx(
            'Simbolo: formato {version} troppo vecchio (minimo {minimum}).',
            version=int(number), minimum=MIN_SYMBOL_FORMAT)))

    for symbol in [form for form in library if isinstance(form, list) and form and form[0] == 'symbol']:
        name = str(symbol[1]) if len(symbol) > 1 else ''
        # Only the refusals: spaces are already advised on the footprint
        # name, which is the same component name.
        findings.extend(f for f in name_findings(name, code='symbol_name', label=tx('Simbolo'), kind='symbol')
                        if f.severity == 'error')
        pin_names = _child(symbol, 'pin_names')
        offset = _child(pin_names, 'offset') if pin_names else None
        offset_value = _number(offset[1]) if offset and len(offset) > 1 else None
        # KiCad omits (pin_names (offset ...)) when the offset is its default
        # 0.508 mm, which is the KLC value: only a different offset is advice.
        if offset_value is not None and abs(offset_value - PIN_NAME_OFFSET_MM) > TOLERANCE:
            findings.append(_warning('pin_names_offset', tx(
                'Simbolo «{name}»: offset dei nomi dei pin {offset} mm invece di 0,508 mm.',
                name=name, offset=offset_value)))
        findings.extend(_field_findings(symbol, name))
        numbers: dict[str, int] = {}
        # Positions are compared within one unit only (KLC S4: units are
        # separate drawings); `positions[unit][(x, y)]` lists what
        # `_is_pin_stack` compares for each pin there.
        positions: dict[str, dict[tuple[float, float], list]] = {}
        for unit, pin in _unit_pins(symbol):
            at = _child(pin, 'at')
            x = _number(at[1]) if at and len(at) > 2 else None
            y = _number(at[2]) if at and len(at) > 2 else None
            number_form = _child(pin, 'number')
            pin_number = str(number_form[1]) if number_form and len(number_form) > 1 else ''
            if x is None or y is None:
                findings.append(_error('pin_position', tx(
                    'Simbolo «{name}»: pin {pin} senza posizione.', name=name, pin=pin_number)))
                continue
            if not (_on_grid(x) and _on_grid(y)):
                findings.append(_error('pin_grid', tx(
                    'Simbolo «{name}»: pin {pin} fuori dalla griglia di 2,54 mm ({x}, {y}).',
                    name=name, pin=pin_number, x=x, y=y)))
            length = _child(pin, 'length')
            length_value = _number(length[1]) if length and len(length) > 1 else None
            if length_value is None or length_value < PIN_LENGTH_MM - TOLERANCE or abs(
                    length_value / PIN_LENGTH_STEP_MM - round(length_value / PIN_LENGTH_STEP_MM)) > 1e-4:
                findings.append(_warning('pin_length', tx(
                    'Simbolo «{name}»: pin {pin} lungo {length} mm invece di 2,54 mm.',
                    name=name, pin=pin_number, length=length_value)))
            for part in ('name', 'number'):
                size = _font_size(_child(pin, part) or [])
                if size is None or any(abs(v - TEXT_SIZE_MM) > TOLERANCE for v in size):
                    findings.append(_warning('pin_text_size', tx(
                        'Simbolo «{name}»: testo del pin {pin} non a 1,27 mm.', name=name, pin=pin_number)))
                    break
            numbers[pin_number] = numbers.get(pin_number, 0) + 1
            name_form = _child(pin, 'name')
            pin_name = str(name_form[1]) if name_form and len(name_form) > 1 else ''
            # KiCad rewrites a space of a pin number or name as «_» on load.
            # In the number that breaks the pin/pad pairing silently (the
            # footprint pad keeps its spelling): an error. In the name it
            # only changes a label: advice (review 2026-10-27, G2).
            if any(ch.isspace() for ch in pin_number):
                findings.append(_error('pin_number_spaces', tx(
                    'Simbolo «{name}»: il numero di pin «{pin}» contiene spazi; KiCad lo riscrive e non '
                    'corrisponde più al pad del footprint.', name=name, pin=pin_number)))
            if ' ' in pin_name:
                findings.append(_warning('pin_name_spaces', tx(
                    'Simbolo «{name}»: il nome del pin {pin} contiene spazi; KiCad li sostituisce con «_».',
                    name=name, pin=pin_number)))
            key = (round(x, 4), round(y, 4))
            # What the stack rule compares: name, electrical type (the token
            # after `pin`), hidden flag, angle and length.
            angle = _number(at[3]) if len(at) > 3 else None
            positions.setdefault(unit, {}).setdefault(key, []).append(
                (pin_name, str(pin[1]) if len(pin) > 1 else '', _pin_hidden(pin), angle, length_value))
        for pin_number, count in numbers.items():
            if count > 1:
                findings.append(_error('pin_duplicate', tx(
                    'Simbolo «{name}»: numero di pin {pin} ripetuto {count} volte.',
                    name=name, pin=pin_number, count=count)))
        for unit_positions in positions.values():
            for (x, y), stacked in unit_positions.items():
                if len(stacked) > 1 and not _is_pin_stack(stacked):
                    findings.append(_error('pin_overlap', tx(
                        'Simbolo «{name}»: {count} pin nella stessa posizione ({x}, {y}).',
                        name=name, count=len(stacked), x=x, y=y)))
        body = None
        for rectangle in _forms(symbol, 'rectangle'):
            start, end = _child(rectangle, 'start'), _child(rectangle, 'end')
            if not start or not end or len(start) < 3 or len(end) < 3:
                continue
            coords = [_number(v) for v in (start[1], start[2], end[1], end[2])]
            if any(v is None for v in coords):
                continue
            area = abs(coords[2] - coords[0]) * abs(coords[3] - coords[1])
            if body is None or area > body[0]:
                body = (area, rectangle)
        if body is not None:
            stroke = _child(body[1], 'stroke')
            width = _child(stroke, 'width') if stroke else None
            width_value = _number(width[1]) if width and len(width) > 1 else None
            fill = _child(body[1], 'fill')
            fill_type = _child(fill, 'type') if fill else None
            fill_value = fill_type[1] if fill_type and len(fill_type) > 1 else None
            if width_value is None or abs(width_value - BODY_STROKE_MM) > TOLERANCE:
                findings.append(_warning('body_stroke', tx(
                    'Simbolo «{name}»: bordo del corpo {width} mm invece di 0,254 mm.',
                    name=name, width=width_value)))
            if fill_value != BODY_FILL:
                findings.append(_warning('body_fill', tx(
                    'Simbolo «{name}»: il corpo non ha il riempimento «background».', name=name)))
    return findings


def _check_footprint_text(text: str) -> list[Finding]:
    """@brief Check a `.kicad_mod` text against the footprint rules of the KLC.

    @param text Whole footprint file text.
    @return Findings: format version missing or no pad (errors); attribute
        (smd/through_hole), Reference on F.SilkS as `REF**`, Value on F.Fab,
        missing F.CrtYd or F.Fab graphics, empty description (warnings).
    """
    tree, findings = _parse(text, 'footprint_unreadable', tx('Footprint'))
    if tree is None:
        return findings
    footprint = next((form for form in tree if isinstance(form, list) and form and form[0] == 'footprint'), None)
    if footprint is None:
        return [_error('footprint_format', tx('Footprint: il file non è un footprint KiCad.'))]
    name = str(footprint[1]) if len(footprint) > 1 else ''
    version = _child(footprint, 'version')
    if version is None or len(version) < 2 or _number(version[1]) is None:
        findings.append(_error('footprint_version', tx('Footprint: versione del formato mancante.')))
    attr = _child(footprint, 'attr')
    # The mounting type is one token among the flags of `(attr ...)`
    # (exclude_from_bom, dnp...): KiCad writes it first, but the rule is
    # «present», not «first».
    if attr is None or not any(token in ('smd', 'through_hole') for token in attr[1:]):
        findings.append(_warning('footprint_attr', tx(
            'Footprint «{name}»: attributo smd/through_hole assente.', name=name)))
    if not _forms(footprint, 'pad'):
        # Legal in KiCad (logos, mounting graphics); for a component it is
        # almost surely a generation gone wrong: advice, not a refusal.
        findings.append(_warning('footprint_pads', tx('Footprint «{name}»: nessun pad.', name=name)))
    descr = _child(footprint, 'descr')
    if descr is None or len(descr) < 2 or not str(descr[1]).strip():
        findings.append(_warning('footprint_descr', tx(
            'Footprint «{name}»: descrizione (descr) vuota.', name=name)))

    properties = {}
    for prop in [form for form in footprint if isinstance(form, list) and form and form[0] == 'property']:
        if len(prop) > 2:
            properties[str(prop[1])] = prop
    reference = properties.get('Reference')
    reference_layer = _child(reference, 'layer') if reference else None
    if (reference is None or str(reference[2]) != 'REF**'
            or not reference_layer or len(reference_layer) < 2 or reference_layer[1] != 'F.SilkS'):
        findings.append(_warning('footprint_reference', tx(
            'Footprint «{name}»: il riferimento deve essere «REF**» sul layer F.SilkS.', name=name)))
    value = properties.get('Value')
    value_layer = _child(value, 'layer') if value else None
    if value is None or not value_layer or len(value_layer) < 2 or value_layer[1] != 'F.Fab':
        findings.append(_warning('footprint_value', tx(
            'Footprint «{name}»: il valore deve stare sul layer F.Fab.', name=name)))

    # Only drawn items count as the courtyard/fabrication outline: the Value
    # property and the ${REFERENCE} fp_text sit on F.Fab too, and a text is
    # not an outline.
    layers = set()
    for graphic in [form for form in footprint if isinstance(form, list) and form
                    and str(form[0]).startswith('fp_') and str(form[0]) != 'fp_text']:
        layer = _child(graphic, 'layer')
        if layer and len(layer) > 1:
            layers.add(str(layer[1]))
    if 'F.CrtYd' not in layers:
        findings.append(_warning('footprint_courtyard', tx(
            'Footprint «{name}»: manca il courtyard (layer F.CrtYd).', name=name)))
    if 'F.Fab' not in layers:
        findings.append(_warning('footprint_fab', tx(
            'Footprint «{name}»: manca il contorno di fabbricazione (layer F.Fab).', name=name)))
    findings.extend(name_findings(name, code='footprint_name', label=tx('Footprint')))
    return findings


def check_all(metadata: dict, footprint_name: str, symbol_text: str | None = None,
              footprint_text: str | None = None, *, pin_functions=None) -> list[Finding]:
    """@brief Run every available check and return the findings, errors first.

    @param metadata See `check_metadata`.
    @param footprint_name See `check_metadata`.
    @param symbol_text `.kicad_sym` text, or None when not generated yet.
    @param footprint_text `.kicad_mod` text, or None when not generated yet.
    @param pin_functions See `check_metadata`; None skips the designator
        convention of a declared kind.
    @return Errors first, then warnings; within a severity the rule order of
        the single checks is kept. Duplicate findings are removed.
    """
    findings = list(check_metadata(metadata, footprint_name, pin_functions=pin_functions))
    if symbol_text is not None:
        findings.extend(check_symbol_text(symbol_text))
    if footprint_text is not None:
        findings.extend(check_footprint_text(footprint_text))
    unique = list(dict.fromkeys(findings))
    return ([f for f in unique if f.severity == 'error']
            + [f for f in unique if f.severity == 'warning'])
