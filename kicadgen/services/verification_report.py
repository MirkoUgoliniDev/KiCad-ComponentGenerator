"""@brief Exportable verification report of one generated component: JSON, HTML and optional PDF.

@details A library gatekeeper needs an artefact to archive with a part: which
files were delivered (SHA-256 of each), what the last component check said,
where every pad value and body dimension came from, which documents were
read, with which tools and AI models. Before this module the only report was
the plain text of «Copia rapporto» in the check panel
(`gui/component_check_dialog.py`), and the per-pad provenance
(`PinSpec.sources`, `core.tht_estimates`) was never written anywhere a
reviewer could keep.

Three layers, kept apart on purpose:

- `build_report` is a PURE builder: it hashes the files it is given and
  copies the data it is handed; it never runs KiCad, FreeCAD or an AI model
  and never reads the clock unless no date is given.
- `detect_tool_versions` and `export_svg_images` are the only functions that
  look at the machine (installed programs, kicad-cli); each one degrades to
  «unknown» or to a note, never to an exception, so a missing KiCad never
  prevents the report.
- `to_json`, `to_html` and `to_pdf` render a built report.

@note Privacy contract: every path in the report is relative to the
    component's project folder (a file outside it is refused with
    `ReportPathError`); in every free text (check details, notes, SVG
    drawings) the project folder becomes «.» before a separator and
    «<progetto>» when named alone, the user's home folder «~» (given,
    resolved and 8.3 short spellings, separators single or doubled as a
    repr or JSON writes them, only where the folder name ends), and any
    other absolute path -- drive, UNC or POSIX -- becomes
    «<percorso esterno>» plus its last component; nothing names the
    machine, the user or an API key. The AI section copies only model
    identifiers, call counts and costs from ``ai-costs.json``.
@note Determinism contract: the same inputs give byte-identical JSON. The
    only time in the report is the explicit `date` field (injectable); the
    costs' ``run_started`` is data of the input, not the clock.
@note Honesty contract: a value is never presented as verified when its
    provenance says otherwise. Every provenance word is copied as given; the
    words that are not a reading (`TO_VERIFY_WORDS`) are listed in each
    entry's ``to_verify`` and flagged in the HTML; a value whose provenance
    nobody declared is shown as «non dichiarato», never as read, and is in
    ``to_verify`` as well. Pages of
    the documents are not recorded by the extraction: the report says
    «pagina non registrata» instead of inventing one.
@note The approval workflow is NOT built here: the report only carries a
    ``review`` field (`ReviewState`, «bozza» by default, reviewer and date
    empty) for a later workflow to fill.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import date as _date
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from . import messages as _messages
from ..core.tht_estimates import UNVERIFIED_SOURCE_WORDS

#: Version of the JSON layout; a reader refuses a higher one. Bumped on any
#: change of a key's meaning, never for an added optional key.
#: 2 (2026-11-19): ``to_verify`` of pads and body now also lists the values
#: whose provenance is null (nobody declared it, the pad position always) --
#: in schema 1 an empty list could mean «no provenance at all», which a v1
#: reader took for «all read»; and an image entry carries ``unit`` and
#: ``demorgan`` (several entries per kind for a multi-unit symbol).
SCHEMA_VERSION = 2
#: Marker of the JSON document, so an archived file says what it is.
REPORT_KIND = "kicadgen-verification-report"

#: Stable ids of the review states (user-visible through `to_html`, which
#: translates them): a fresh report is always a draft.
REVIEW_DRAFT = "bozza"
REVIEW_REVIEWED = "revisionato"
REVIEW_RELEASED = "rilasciato"
REVIEW_STATES = (REVIEW_DRAFT, REVIEW_REVIEWED, REVIEW_RELEASED)

#: Roles of the generated files, in report order.
FILE_ROLES = ("symbol", "footprint", "step", "wrl")
#: Drawings the report can embed (kicad-cli SVG exports).
IMAGE_KINDS = ("symbol", "footprint")

#: Provenance words that are NOT a reading: `core.tht_estimates`'s
#: unverified words (derived, estimated), the terminal's «contradicted» and
#: the extractor's «undeclared» (`datasheet_extractor.UNDECLARED_SOURCE`, a
#: value given without a provenance by the model). A value carrying one of
#: them is listed in ``to_verify``.
TO_VERIFY_WORDS = tuple(UNVERIFIED_SOURCE_WORDS) + ("contradicted", "undeclared")

#: Codes of the notes the report can carry (rendered by `_note_text`).
NOTE_NO_CHECK = "no_check"
NOTE_NO_PADS = "no_pads"
NOTE_NO_BODY = "no_body"
NOTE_POSITION_PROVENANCE = "position_provenance"
NOTE_PAGES_NOT_RECORDED = "pages_not_recorded"
NOTE_DOCUMENT_MISSING = "document_missing"
NOTE_NO_AI_RECORD = "no_ai_record"
NOTE_AI_STEPS_NOT_RECORDED = "ai_steps_not_recorded"
NOTE_IMAGES_NOT_MADE = "images_not_made"
NOTE_KICAD_MISSING = "kicad_missing"
NOTE_IMAGE_FAILED = "image_failed"
NOTE_FILE_MISSING = "file_missing"

#: Seconds a kicad-cli SVG export may take before it is abandoned. The same
#: order as the component check's reads (`component_check.CLI_READ_TIMEOUT_S`):
#: an export of one footprint or one symbol takes about a second.
SVG_EXPORT_TIMEOUT_S = 60.0


class ReportPathError(ValueError):
    """@brief A file given to the report lies outside the component's project folder.

    @note Refused rather than shortened to its name: an absolute path would
        reveal the user's folders, and a bare name would let two different
        files pass for one.
    """


@dataclass(frozen=True)
class ReviewState:
    """@brief The review field of a report: state, reviewer and review date.

    @param state One of `REVIEW_STATES`; «bozza» by default.
    @param reviewer Who reviewed it; empty until a review workflow fills it.
    @param date ISO date of the review; empty until then.
    @throws ValueError When `state` is not one of `REVIEW_STATES`.
    """
    state: str = REVIEW_DRAFT
    reviewer: str = ""
    date: str = ""

    def __post_init__(self) -> None:
        """@brief Refuse an unknown state.

        @throws ValueError When `state` is not one of `REVIEW_STATES`.
        """
        if self.state not in REVIEW_STATES:
            raise ValueError(f"unknown review state: {self.state!r}")


@dataclass(frozen=True)
class DocumentInput:
    """@brief One document the analysis read.

    @param path The document file (inside the project folder).
    @param roles Its declared roles (`document_roles.DocumentSet.selected`).
    @param page The page the values came from, or None: the extraction does
        not record pages today, so None is the normal case.
    """
    path: object
    roles: tuple = ()
    page: Optional[str] = None


@dataclass(frozen=True)
class ToolVersions:
    """@brief Versions of the programs that produced the component.

    @param kicadgen `kicadgen.__version__`.
    @param kicad The ``kicad-cli version`` text, None when unknown.
    @param freecad The FreeCAD version of the installation folder, None when unknown.
    """
    kicadgen: str
    kicad: Optional[str] = None
    freecad: Optional[str] = None


@dataclass(frozen=True)
class BodyInput:
    """@brief Body dimensions of the component with the provenance of each.

    @param length_mm Body length, mm, or None when no document gives it.
    @param width_mm Body width, mm, or None.
    @param height_mm Body height, mm, or None.
    @param sources {"length"|"width"|"height": provenance word}; a missing
        key means no provenance was declared.
    """
    length_mm: Optional[float] = None
    width_mm: Optional[float] = None
    height_mm: Optional[float] = None
    sources: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class ReportNote:
    """@brief One note of the report: a stable code and its values.

    @param code One of the ``NOTE_*`` codes.
    @param values ((name, text), ...) filled into the note's sentence.
    """
    code: str
    values: tuple = ()


@dataclass(frozen=True)
class SvgDrawing:
    """@brief One drawing of a multi-unit symbol: the SVG of one unit or of its De Morgan body style.

    @param svg The SVG text.
    @param unit The unit number (1 = «A»), or None for a drawing without units.
    @param demorgan True for the alternate (De Morgan) body style of `unit`.
    """
    svg: str
    unit: Optional[int] = None
    demorgan: bool = False


@dataclass(frozen=True)
class ImageExport:
    """@brief The drawings produced for the report and the notes of what was not produced.

    @param images {kind: SVG text, or a tuple of `SvgDrawing`} for the kinds
        of `IMAGE_KINDS` produced; a multi-unit symbol gives one drawing per
        unit (and per De Morgan body style), in unit order.
    @param notes `ReportNote`s: KiCad missing, an export that failed.
    """
    images: Mapping = field(default_factory=dict)
    notes: tuple = ()


@dataclass(frozen=True)
class VerificationReport:
    """@brief A built report: plain, JSON-ready values only.

    @param component Component name.
    @param date ISO date of the report.
    @param review `ReviewState`.
    @param files One dict per role of `FILE_ROLES` (path, present, sha256, size).
    @param checks Tuple of check dicts, or None when no check was recorded.
    @param pads Tuple of pad dicts, or None when no pad was given.
    @param body Body dict, or None.
    @param documents Tuple of document dicts.
    @param tools `ToolVersions`.
    @param ai AI dict, or None when the project records no model.
    @param images Tuple of image dicts (kind, unit, demorgan, sha256, svg).
    @param notes Tuple of `ReportNote`.
    """
    component: str
    date: str
    review: ReviewState
    files: tuple
    checks: Optional[tuple]
    pads: Optional[tuple]
    body: Optional[dict]
    documents: tuple
    tools: ToolVersions
    ai: Optional[dict]
    images: tuple
    notes: tuple


# ── Privacy helpers ─────────────────────────────────────────────────────


def _relative(path, project_dir: Path) -> str:
    """The path relative to the project folder, POSIX spelling; ReportPathError outside it.

    Both sides are resolved first, so «..» segments and links cannot lead out
    of the folder unnoticed.
    """
    target = Path(path)
    if not target.is_absolute():
        target = project_dir / target
    try:
        relative = target.resolve().relative_to(project_dir.resolve())
    except ValueError:
        raise ReportPathError(_messages.tx(
            "Il file «{name}» è fuori dalla cartella del progetto: il rapporto non lo include.",
            name=target.name)) from None
    return relative.as_posix() or "."


#: What may follow a folder for the text to name THAT folder, not the start
#: of a longer name («...\Relay» inside «...\Relay2\x», «C:\Users\mirko»
#: inside «C:\Users\mirko.old\x»): a separator; the end of the text; a
#: character no Windows name may hold (" < > | ? * :) or the «» quotes the
#: program's messages put around paths; or trailing punctuation followed by
#: the end or a space -- a space only when the next word does not run into a
#: separator, since a folder «Relay 2\...» goes on after its space.
_FOLDER_END = r"(?=$|[\\/]|[\"<>|?*:«»]|[.,;!?)\]'’]*(?:$|\s(?![^\s\\/]*[\\/])))"

#: One path separator as texts spell it: a RUN of one or more backslashes or
#: slashes. A path reaches a text doubled as often as single: ``str()`` of an
#: OSError writes the file name as a repr (``'C:\\Users\\x'``), JSON escapes
#: every backslash, a UNC share in a repr shows four. Matching one character
#: only stopped the scrubbers after ``C:\`` and let the rest of the path --
#: user name and customer folder -- reach the report.
_SEPARATOR = r"[\\/]+"
#: One component of an absolute path that is followed by a separator: any
#: character a name may hold, spaces included (``Acme Corp``).
_PATH_PART = r"[^\\/\r\n\t\"<>|?*:«»]"
#: The last component of an absolute path: as `_PATH_PART` without spaces,
#: so the sentence after the path is not taken for its name.
_PATH_LAST = r"[^\\/\s\"<>|?*:«»]"
#: An absolute path left in a free text after the project and home folders
#: were hidden: a drive letter (``D:\...``, ``D:/...``) not glued to a word
#: (``https://``), a UNC share (``\\server\...``, doubled in a repr), or a
#: POSIX path of at least two components starting after a space, a quote or
#: a bracket (a lone ``/`` of «mm/s» or ``</g>`` is not a path). Every
#: separator is a run (`_SEPARATOR`), so a UNC share must not continue a
#: name, a separator, nor the relative «.» or «~» the folder scrubbers leave:
#: the doubled separator of ``.\\x.step`` in a repr is not a share.
_ABSOLUTE_PATH = re.compile(
    rf"(?:(?<![A-Za-z0-9_])[A-Za-z]:{_SEPARATOR}"
    r"|(?<![\\/\w.~])\\{2,}(?=[^\\/\s])"
    r"|(?<![^\s\"'«(\[=])/+(?=[^/\s\"<>|?*:«»]+/))"
    rf"(?:{_PATH_PART}+{_SEPARATOR})*{_PATH_LAST}*")


def _short_spelling(folder) -> Optional[str]:
    """Windows' 8.3 short spelling of an existing folder (``C:\\Users\\MIRKOU~1``), None elsewhere.

    The short form names the same folder and reaches texts through programs
    that print it (a TEMP variable in short form, kicad-cli messages). A
    private ``WinDLL`` handle keeps the declared argument types from leaking
    into other users of ``ctypes.windll``. None off Windows, for a folder
    without a short name or when the call fails.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        function = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
        function.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        function.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        length = function(str(folder), buffer, len(buffer))
    except (OSError, AttributeError, ValueError, TypeError):
        return None
    return buffer.value if 0 < length < len(buffer) else None


def _folder_pattern(spelling: str) -> str:
    """The regex source of one folder spelling whose every separator is a run of either kind.

    Each component is escaped on its own and the components are joined with
    `_SEPARATOR`, so ``C:\\Users\\x`` also finds ``C:/Users/x``, the repr
    ``C:\\\\Users\\\\x`` and the JSON-escaped spelling; a leading separator
    (UNC ``\\\\server``, POSIX ``/home``) becomes a leading run.
    """
    return _SEPARATOR.join(re.escape(part) for part in re.split(_SEPARATOR, spelling))


def _scrubbers(project_dir: Path, home: Optional[Path], project_label: str = "") -> list:
    """(compiled pattern, stand-in before a separator, stand-in elsewhere) triples hiding the folders.

    The project folder followed by a separator becomes «.», so what follows
    stays a relative path (``.\\PART1.pretty``), the convention of the
    report's own file paths (`_relative`); the project folder standing alone
    becomes `project_label` (the translated «<progetto>»), because a bare «.»
    at the end of a sentence reads as punctuation, or with the sentence's
    full stop as «..», the parent folder. The home folder becomes «~» in both
    cases, a spelling that cannot be mistaken. Each folder is looked for in
    its given, resolved and 8.3 short spelling (`_short_spelling`), any
    separator spelt as a run of either kind (`_folder_pattern`),
    case-insensitive on Windows where paths are, and only where the folder
    ends (`_FOLDER_END`): ``...\\Relay`` never eats the start of
    ``...\\Relay2``. The longer folder is replaced first so the project
    inside the home folder is not half-replaced.
    """
    flags = re.IGNORECASE if os.name == "nt" else 0
    folders = []
    alone_project = project_label or "<project>"
    for folder, relative, alone in ((project_dir, ".", alone_project), (home, "~", "~")):
        if folder is None:
            continue
        spellings = {str(Path(folder)), str(Path(folder).resolve())}
        spellings.update(short for short in map(_short_spelling, list(spellings)) if short)
        for spelling in spellings:
            spelling = spelling.rstrip("\\/")
            if len(spelling) > 3:   # never a bare drive or root: it would eat every path
                folders.append((spelling, relative, alone))
    folders.sort(key=lambda item: len(item[0]), reverse=True)
    triples = []
    seen = set()
    for spelling, relative, alone in folders:
        source = _folder_pattern(spelling)
        if source in seen:  # the given and resolved spellings often coincide
            continue
        seen.add(source)
        triples.append((re.compile(source + _FOLDER_END, flags), relative, alone))
    return triples


def _external_label() -> str:
    """The translated stand-in of a folder outside the project and home folders."""
    return _messages.tx("<percorso esterno>")


def _project_label() -> str:
    """The translated stand-in of the project folder named alone, not followed by a path."""
    return _messages.tx("<progetto>")


def _scrub(text, scrubbers, *, external: str = "", xml: bool = False) -> str:
    """`text` as str with the project and home folders hidden, and every other absolute path cut.

    The folders of `_scrubbers` are replaced first, each by its stand-in
    before a separator or its stand-in elsewhere. Then any absolute path
    still in the text (`_ABSOLUTE_PATH`: drive letter, UNC share, POSIX,
    separators single or doubled) is rewritten to `external` plus its last
    component (``D:\\Clienti\\Acme\\Lib.pretty`` ->
    ``<percorso esterno>\\Lib.pretty``): a customer's or another user's
    folder never reaches the report. `xml` escapes the stand-ins for an SVG.
    """
    result = "" if text is None else str(text)

    def escaped(word: str) -> str:
        """A stand-in as it is written into the text: XML-escaped inside an SVG."""
        return html.escape(word, quote=False) if xml else word

    for pattern, relative, alone in scrubbers:
        before_separator, elsewhere = escaped(relative), escaped(alone)

        def standin(match, before_separator=before_separator, elsewhere=elsewhere) -> str:
            """«.»/«~» when a separator follows the folder, the stand-in for a lone folder otherwise."""
            following = match.string[match.end():match.end() + 1]
            return before_separator if following and following in "\\/" else elsewhere

        result = pattern.sub(standin, result)
    label = escaped(external or "<external path>")

    def cut(match) -> str:
        """The stand-in followed by the path's last component, in the path's own separator."""
        path = match.group(0)
        parts = [part for part in re.split(r"[\\/]", path) if part]
        last = parts[-1] if parts and not re.fullmatch(r"[A-Za-z]:", parts[-1]) else ""
        separator = "/" if path.startswith("/") else "\\"
        return label + (separator + last if last else "")

    return _ABSOLUTE_PATH.sub(cut, result)


def _sha256(path: Path) -> tuple:
    """(sha256 hex, size in bytes) of a file, or (None, None) when it cannot be read."""
    digest = hashlib.sha256()
    size = 0
    try:
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
                size += len(chunk)
    except OSError:
        return None, None
    return digest.hexdigest(), size


def _number(value) -> Optional[float]:
    """A finite float rounded to KiCad's 1 nm (6 decimals in mm), -0.0 as 0.0; None otherwise."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = round(float(value), 6)
    except (TypeError, ValueError, OverflowError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number + 0.0


def _word(value) -> Optional[str]:
    """A provenance word as stripped text, None for none."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# ── Builder ─────────────────────────────────────────────────────────────


def _file_entries(files: Mapping, project_dir: Path, notes: list,
                  file_bytes: Optional[Mapping] = None) -> tuple:
    """One entry per role of `FILE_ROLES`, hashed; a missing file gets a note.

    A role present in `file_bytes` is hashed from those bytes (None: the file
    was missing when they were read), never read again: the report then
    describes the one read its pads and drawings come from (review of
    2026-11-21, K7-1).
    """
    entries = []
    for role in FILE_ROLES:
        path = (files or {}).get(role)
        if path is None:
            entries.append({"role": role, "path": None, "present": False, "sha256": None, "size": None})
            continue
        relative = _relative(path, project_dir)
        target = Path(path) if Path(path).is_absolute() else project_dir / path
        if file_bytes is not None and role in file_bytes:
            payload = file_bytes[role]
            digest, size = ((hashlib.sha256(payload).hexdigest(), len(payload))
                            if payload is not None else (None, None))
        else:
            digest, size = _sha256(target) if target.is_file() else (None, None)
        entries.append({"role": role, "path": relative, "present": digest is not None,
                        "sha256": digest, "size": size})
        if digest is None:
            notes.append(ReportNote(NOTE_FILE_MISSING, (("path", relative),)))
    return tuple(entries)


def _check_entry(check, scrub: Callable) -> dict:
    """The fields of one `component_check.Check` a reviewer needs, folders scrubbed by `scrub`."""
    return {
        "code": str(getattr(check, "code", "") or ""),
        "status": str(getattr(check, "status", "") or ""),
        "category": str(getattr(check, "category", "") or ""),
        "importance": getattr(check, "importance", None),
        "title": scrub(getattr(check, "title", "")),
        "detail": scrub(getattr(check, "detail", "")),
        "remedy": scrub(getattr(check, "remedy", "")),
        "pins": [str(pin) for pin in (getattr(check, "pins", ()) or ())],
    }


def _to_verify(provenance: Mapping, valued: Mapping) -> list:
    """The keys of `provenance` whose value exists and is not a reading, in key order.

    A word of `TO_VERIFY_WORDS` (estimated, derived, contradicted,
    undeclared) and a provenance nobody declared (None) are both «to
    verify»: a JSON consumer must not read an empty list as «all read» when
    the data simply carry no provenance (schema 2). A key without a value
    (no hole, no terminal) has nothing to verify.
    """
    return [key for key, word in provenance.items()
            if valued.get(key) and (word is None or word in TO_VERIFY_WORDS)]


def _lead_entry(lead) -> Optional[dict]:
    """The declared terminal section as a plain dict with rounded sizes, None for none."""
    if not isinstance(lead, Mapping):
        return None
    entry = {"shape": str(lead.get("shape") or "")}
    for key in ("diameter_mm", "width_mm", "thickness_mm"):
        if key in lead:
            entry[key] = _number(lead.get(key))
    return entry


def _pad_entry(pad) -> dict:
    """One pad as a plain dict: a `core.footprint.Pad` (preferred) or a `PinSpec`.

    Position, size and rotation are what the footprint writes. Provenance
    comes from the pad's `sources` (`core.tht_estimates.SOURCE_KEYS`); the
    position has no provenance of its own in the data model, so it is always
    null (said once by `NOTE_POSITION_PROVENANCE`). Every valued key whose
    provenance is null or not a reading is in ``to_verify`` (`_to_verify`),
    the position included.
    """
    if hasattr(pad, "at"):
        x, y = pad.at
        length, width = pad.size
        rotation = pad.rotation
        if getattr(pad, "drill_slot", None):
            hole = tuple(pad.drill_slot)
        elif getattr(pad, "drill", None) is not None:
            hole = (pad.drill, pad.drill)
        else:
            hole = None
        name = ""
    else:
        x, y = pad.x_mm, pad.y_mm
        length, width = pad.pad_length_mm, pad.pad_width_mm
        rotation = pad.rotation_deg
        hole = pad.hole_sizes()
        name = str(pad.name or "")
    sources = getattr(pad, "sources", None) or {}
    provenance = {
        "position": None,
        "size": _word(sources.get("pad_size")),
        "shape": _word(sources.get("shape")),
        "drill": _word(sources.get("drill_mm")) if hole is not None else None,
        "lead": _word(sources.get("lead")),
    }
    lead = _lead_entry(getattr(pad, "lead", None))
    valued = {"position": True, "size": True, "shape": True, "drill": hole is not None,
              "lead": lead is not None}
    return {
        "number": str(pad.number),
        "name": name,
        "pad_type": str(pad.pad_type),
        "shape": str(pad.shape),
        "x_mm": _number(x),
        "y_mm": _number(y),
        "size_mm": [_number(length), _number(width)],
        "rotation_deg": _number(rotation),
        "drill_mm": None if hole is None else [_number(hole[0]), _number(hole[1])],
        "lead": lead,
        "provenance": provenance,
        "to_verify": _to_verify(provenance, valued),
    }


def _body_entry(body: BodyInput) -> dict:
    """The body dimensions with their provenance; a dimension without a value has none."""
    values = {"length": body.length_mm, "width": body.width_mm, "height": body.height_mm}
    sources = dict(body.sources or {})
    provenance = {key: (_word(sources.get(key)) if values[key] is not None else None)
                  for key in values}
    return {
        "length_mm": _number(body.length_mm),
        "width_mm": _number(body.width_mm),
        "height_mm": _number(body.height_mm),
        "provenance": provenance,
        "to_verify": _to_verify(provenance, {key: value is not None for key, value in values.items()}),
    }


def _document_entries(documents, project_dir: Path, notes: list) -> tuple:
    """One entry per document (relative path, hash, roles, page); pages are never invented."""
    entries = []
    for document in documents or ():
        if not isinstance(document, DocumentInput):
            document = DocumentInput(path=document)
        relative = _relative(document.path, project_dir)
        target = Path(document.path)
        target = target if target.is_absolute() else project_dir / target
        digest, size = _sha256(target) if target.is_file() else (None, None)
        if digest is None:
            notes.append(ReportNote(NOTE_DOCUMENT_MISSING, (("path", relative),)))
        page = None if document.page is None else (str(document.page).strip() or None)
        entries.append({"path": relative, "sha256": digest, "size": size,
                        "roles": sorted(str(role) for role in (document.roles or ())),
                        "page": page})
    if any(entry["page"] is None for entry in entries):
        notes.append(ReportNote(NOTE_PAGES_NOT_RECORDED))
    return tuple(entries)


def _step_order(field_name: str) -> tuple:
    """Sort key of a step field: the «Modello AI» table order, unknown fields after, by name."""
    from .prompt_models import STEPS
    fields = [step.field for step in STEPS]
    return (fields.index(field_name), "") if field_name in fields else (len(fields), field_name)


def _ai_entry(costs, step_models, default_model: str, notes: list) -> Optional[dict]:
    """The models of the project's last analysis (from its cost ledger) and the configured step models.

    `costs` is a `project_costs.ProjectCosts` (its ``run_by_model`` and
    ``run_cached_by_model``, NOT recomputed here); `step_models` the
    configuration of «Modello AI» when the report is built, which the
    analysis did not record: it is labelled as configuration, not as use.
    """
    models = []
    run = 0
    started = ""
    if costs is not None:
        run = int(getattr(costs, "run", 0) or 0)
        started = str(getattr(costs, "run_started", "") or "")
        paid = dict(getattr(costs, "run_by_model", None) or {})
        cached = dict(getattr(costs, "run_cached_by_model", None) or {})
        for model in sorted(set(paid) | set(cached)):
            total, calls, without = paid.get(model, (0.0, 0, 0))
            models.append({"model": str(model), "calls": int(calls),
                           "cost_usd": _number(total) if calls > without else None,
                           "calls_without_cost": int(without),
                           "cached_answers": int(cached.get(model, 0))})
    configured = [{"step": str(step), "model": str(model or "")}
                  for step, model in sorted((step_models or {}).items(),
                                            key=lambda item: _step_order(str(item[0])))]
    if not models and not configured:
        notes.append(ReportNote(NOTE_NO_AI_RECORD))
        return None
    if models:
        notes.append(ReportNote(NOTE_AI_STEPS_NOT_RECORDED))
    return {"analysis": run, "started": started, "models": models,
            "default_model": str(default_model or ""), "configured_steps": configured}


def build_report(*, name: str, project_dir, files: Mapping, checks=None, pads=None,
                 body: Optional[BodyInput] = None, documents: Sequence = (),
                 tools: Optional[ToolVersions] = None, ai_costs=None,
                 step_models: Optional[Mapping] = None, default_model: str = "",
                 images: Optional[ImageExport] = None, report_date=None,
                 review: Optional[ReviewState] = None, home=None,
                 file_bytes: Optional[Mapping] = None) -> VerificationReport:
    """@brief Build the verification report of one component from data already at hand.

    @param name Component name.
    @param project_dir The component's project folder: every path is made
        relative to it and refused outside it.
    @param files {role: path or None} for the roles of `FILE_ROLES`
        (symbol, footprint, step, wrl); each existing file is hashed (SHA-256).
    @param checks The `component_check.Check` rows of the last component
        check, or None when no check was recorded (a note says so).
    @param pads The pads of the delivered footprint: `FilePad`s read from
        the hashed file (`pads_from_footprint_text`), `core.footprint.Pad`s
        (with their `sources`) or `PinSpec`s; None or empty gives a note
        instead of a table.
    @param body `BodyInput`, or None when no body is known.
    @param documents `DocumentInput`s (or bare paths) of the documents read.
    @param tools `ToolVersions`; None records the KiCadGen version only.
    @param ai_costs `project_costs.ProjectCosts` of the project's analysis, or None.
    @param step_models {step field: model or ""} configured in «Modello AI», or None.
    @param default_model The default model («modello predefinito») used by steps without their own.
    @param images `ImageExport` from `export_svg_images`, or None when no
        drawing was asked for (a note says so).
    @param report_date The report date (`datetime.date` or ISO text); None
        is today. Injected by tests for byte-identical output.
    @param review `ReviewState`; None is a draft without reviewer.
    @param home The user's home folder to scrub from texts; None is `Path.home()`.
    @param file_bytes {role: bytes or None} of the files as read ONCE by the
        caller (`read_component_files`): a role given here is hashed from
        these bytes instead of being read again (None: missing when read).
        The window passes them so hashes, pads (`pads_from_footprint_text`)
        and drawings (`export_svg_images`) describe one and the same read.
    @return The `VerificationReport`.
    @throws ReportPathError When a file or document lies outside `project_dir`.
    @note Pure apart from reading the given files: no program is run, no
        network is used and no AI is asked.
    """
    project = Path(project_dir)
    if home is None:
        try:
            home = Path.home()
        except (RuntimeError, OSError):
            home = None
    scrubbers = _scrubbers(project, home, _project_label())
    external = _external_label()

    def scrub(text, xml: bool = False) -> str:
        """One free text with the folders hidden and other absolute paths cut (`_scrub`)."""
        return _scrub(text, scrubbers, external=external, xml=xml)

    notes: list = []
    file_entries = _file_entries(files, project, notes, file_bytes)
    if checks is None:
        check_entries = None
        notes.append(ReportNote(NOTE_NO_CHECK))
    else:
        check_entries = tuple(_check_entry(check, scrub) for check in checks)
    if pads:
        pad_entries = tuple(_pad_entry(pad) for pad in pads)
        notes.append(ReportNote(NOTE_POSITION_PROVENANCE))
    else:
        pad_entries = None
        notes.append(ReportNote(NOTE_NO_PADS))
    body_entry = _body_entry(body) if body is not None else None
    if body_entry is None:
        notes.append(ReportNote(NOTE_NO_BODY))
    document_entries = _document_entries(documents, project, notes)
    if tools is None:
        from .. import __version__
        tools = ToolVersions(kicadgen=str(__version__))
    ai_entry = _ai_entry(ai_costs, step_models, default_model, notes)
    image_entries = []
    if images is None:
        notes.append(ReportNote(NOTE_IMAGES_NOT_MADE))
    else:
        for kind in IMAGE_KINDS:
            drawings = (images.images or {}).get(kind)
            if isinstance(drawings, str):
                drawings = (SvgDrawing(drawings),)
            for drawing in drawings or ():
                if not drawing.svg:
                    continue
                svg = scrub(drawing.svg, xml=True)
                image_entries.append({"kind": kind, "unit": drawing.unit, "demorgan": bool(drawing.demorgan),
                                      "sha256": hashlib.sha256(svg.encode("utf-8")).hexdigest(),
                                      "svg": svg})
        notes.extend(images.notes or ())
    if report_date is None:
        report_date = _date.today()
    when = report_date.isoformat() if hasattr(report_date, "isoformat") else str(report_date)
    return VerificationReport(
        component=str(name), date=when, review=review or ReviewState(),
        files=file_entries, checks=check_entries, pads=pad_entries, body=body_entry,
        documents=document_entries, tools=tools, ai=ai_entry, images=tuple(image_entries),
        notes=tuple(ReportNote(note.code, tuple((str(k), scrub(v)) for k, v in note.values))
                    for note in notes))


def body_from_package(geometry, value_sources: Optional[Mapping] = None) -> Optional[BodyInput]:
    """@brief The `BodyInput` of a `PackageGeometry` with the extraction's provenance words.

    @param geometry A `core.package_geometry.PackageGeometry`, or None.
    @param value_sources `ExtractedParams.value_sources` (keys
        ``body_length_mm``, ``body_width_mm``, ``body_height_mm``), or None.
    @return The body, or None without a geometry or without any dimension.
    """
    if geometry is None:
        return None
    lengths = (geometry.body_length_mm, geometry.body_width_mm, geometry.body_height_mm)
    if all(value is None for value in lengths):
        return None
    sources = value_sources if isinstance(value_sources, Mapping) else {}
    words = {key: sources.get(f"body_{key}_mm") for key in ("length", "width", "height")}
    return BodyInput(*lengths, sources={key: word for key, word in words.items() if word})


def expected_component_files(project_dir, name: str) -> dict:
    """@brief The generated files of a component where the generators write them.

    @param project_dir The component's project folder.
    @param name Component name.
    @return {role: Path} for `FILE_ROLES`: ``<name>.kicad_sym``,
        ``<name>.pretty/<name>.kicad_mod``, ``<name>.3dshapes/<name>.step``
        and ``.wrl`` (the layout of `kicad_library.discover_component_artifacts`
        and of the window's symbol export); a file may not exist.
    """
    root = Path(project_dir)
    return {"symbol": root / f"{name}.kicad_sym",
            "footprint": root / f"{name}.pretty" / f"{name}.kicad_mod",
            "step": root / f"{name}.3dshapes" / f"{name}.step",
            "wrl": root / f"{name}.3dshapes" / f"{name}.wrl"}


#: Roles whose file can be large (a STEP model reaches tens of MB): the
#: window only takes their size and modification time on its thread
#: (`stat_component_files`), the report worker reads them
#: (`read_deferred_files`). The symbol and the footprint stay read on the
#: window's thread: the pads table comes from the footprint's bytes there.
DEFERRED_FILE_ROLES = ("step", "wrl")


class ComponentFileChanged(ValueError):
    """@brief A component file changed between the moment the report was asked and the moment its worker read it.

    @param path The file that changed.
    @note Recognised by its type (the window words the message); the
        report is not written, since its hash would describe a file the
        checks did not see.
    """

    def __init__(self, path) -> None:
        """@brief Keep the path of the file that changed."""
        super().__init__(str(path))
        self.path = Path(path)


def _file_stamp(path) -> Optional[tuple]:
    """(size in bytes, modification time in ns, file ID, ctime in ns) of a regular file, None when absent or unreadable.

    The size stays first: `read_deferred_files` compares it with the bytes
    read. The file ID (`st_ino`: the NTFS file index on Windows, the inode
    elsewhere) changes when the file is replaced (`os.replace` of a staged
    file, the way a publication writes), and `st_ctime_ns` (the creation time
    on Windows, the metadata change time elsewhere) changes with it, so a
    replacement of the same size written within the clock tick of the
    modification time is seen (review of the third round, 2026-11-21, M3-L2:
    NTFS stamps writes with the system clock, 1-16 ms, not 100 ns).
    """
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if not os.path.isfile(path):
        return None
    return (info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns)


def read_component_files(files: Mapping, roles: Optional[Sequence] = None) -> dict:
    """@brief Read the component's files ONCE, for a report that must describe one state of them.

    @param files {role: path or None} as `expected_component_files` gives.
    @param roles The roles to read; None reads every role of `FILE_ROLES`.
    @return {role: bytes, or None when the file is absent or unreadable} for
        every role read that has a path.
    @note Review of 2026-11-21, K7-1 and GA-1: the report hashed the files in
        its worker, read the pads from the parameters and exported the
        drawings from the disk, three reads that a rewrite in between
        («Applica ai file», a generation) could make disagree. The window
        reads the symbol and the footprint here, on its thread, at the moment
        the KiCad gate says they match the parameters; `build_report(file_bytes=...)`,
        `pads_from_footprint_text` and `export_svg_images(file_bytes=...)`
        then use these bytes only.
    @note CONTRACT CHANGED (re-review of 2026-11-21, R1-F4): the STEP and
        WRL models (`DEFERRED_FILE_ROLES`) are no longer read by the window,
        whose thread froze on a large model: it stamps them
        (`stat_component_files`) and the worker reads them
        (`read_deferred_files`), refusing a file whose stamp changed.
    """
    contents = {}
    for role in (FILE_ROLES if roles is None else roles):
        path = (files or {}).get(role)
        if path is None:
            continue
        try:
            contents[role] = Path(path).read_bytes()
        except OSError:
            contents[role] = None
    return contents


def stat_component_files(files: Mapping, roles: Sequence = DEFERRED_FILE_ROLES) -> dict:
    """@brief Stamp the component files a worker will read later: cheap enough for the GUI thread.

    @param files {role: path or None} as `expected_component_files` gives.
    @param roles The roles to stamp (`DEFERRED_FILE_ROLES` by default).
    @return {role: (size in bytes, modification time in ns, file ID,
        ctime in ns), or None when the file is absent or unreadable} for
        every role with a path (`_file_stamp`).
    """
    return {role: _file_stamp(files[role]) for role in roles if (files or {}).get(role) is not None}


def read_deferred_files(files: Mapping, stamps: Mapping) -> dict:
    """@brief Read, off the GUI thread, the files `stat_component_files` stamped, refusing any that changed since.

    @param files {role: path} as `expected_component_files` gives.
    @param stamps {role: stamp or None} of `stat_component_files`.
    @return {role: bytes or None}: None for a file that was absent when
        stamped (the report describes that moment; a file that appeared
        since is not taken).
    @throws ComponentFileChanged When a file's stamp (size, modification
        time, file ID, ctime) after the read differs from the one taken when
        the report was asked, when the bytes read are not that size, or when
        a stamped file can no longer be read: the bytes would describe
        another file than the one the checks and the KiCad gate judged.
    @note The stamp is taken again AFTER the read: a rewrite that started
        before the read or ran during it changes the stamp.
    @note CONTRACT CHANGED (review of the third round, 2026-11-21, M3-L2):
        the stamp was size and modification time only, and the docstring
        claimed NTFS's 100 ns resolution. NTFS stores 100 ns units but
        stamps a write with the system clock (1-16 ms), FAT keeps 2 s: a
        same-size rewrite within that tick went unseen about one time in
        three. The file ID and the ctime now catch a REPLACED file (a new
        file put in place, the way the program publishes a model) whatever
        the clock. Limit, stated: a rewrite IN PLACE of the same size,
        within the modification time's tick, keeps the same file ID and
        (on Windows, where `st_ctime` is the creation time) the same ctime,
        and still goes unseen; telling it would need the content hashed
        when the report is asked, the GUI-thread read R1-F4 removed. It
        needs the file's previous write to have fallen in that same tick
        too (1-16 ms on NTFS, 2 s on FAT) before the stamp: a model written
        earlier gets another modification time from any later write.
    """
    contents = {}
    for role, stamp in (stamps or {}).items():
        path = (files or {}).get(role)
        if path is None or stamp is None:
            contents[role] = None
            continue
        try:
            payload = Path(path).read_bytes()
        except OSError:
            raise ComponentFileChanged(path) from None
        if _file_stamp(path) != tuple(stamp) or len(payload) != stamp[0]:
            raise ComponentFileChanged(path)
        contents[role] = payload
    return contents


#: Largest difference, mm (degrees for a rotation), between a pad read from
#: the delivered .kicad_mod and a pad built from the applied parameters for
#: the two to be the same pad, so the file's pad takes the built pad's
#: provenance. The file holds 6 decimals (`core.sexpr`), a rounding of at
#: most 5e-7; any real edit (spin boxes step 0.01 mm) is far larger. The
#: same tolerance as the window's alignment gate (`PAD_COMPARE_TOLERANCE`).
PAD_MATCH_TOLERANCE_MM = 1e-4


@dataclass
class FilePad:
    """@brief One pad as the delivered .kicad_mod writes it (`pads_from_footprint_text`).

    @param number Pad number as KiCad text.
    @param pad_type «smd», «thru_hole», «np_thru_hole» or «connect».
    @param shape KiCad pad shape.
    @param at (x, y) mm in the footprint frame.
    @param size (width, height) mm.
    @param rotation Degrees.
    @param drill Round drill diameter, mm, or None.
    @param drill_slot (width, height) mm of an oval drill, or None.
    @param layers The pad's layers as written, or None when not read.
    @param roundrect_rratio Rounding ratio of a «roundrect» pad, or None.
    @param rect_delta (dx, dy) mm of a trapezoid, or None.
    @param drill_offset (x, y) mm of the copper from the hole, (0, 0) without one.
    @param lead Declared terminal of the matching applied pad, or None.
    @param sources Provenance of the matching applied pad, or None when no
        applied pad has this geometry (every value is then «to verify»).
    """
    number: str
    pad_type: str
    shape: str
    at: tuple
    size: tuple
    rotation: float = 0.0
    drill: Optional[float] = None
    drill_slot: Optional[tuple] = None
    layers: Optional[tuple] = None
    roundrect_rratio: Optional[float] = None
    rect_delta: Optional[tuple] = None
    drill_offset: tuple = (0.0, 0.0)
    lead: Optional[dict] = None
    sources: Optional[dict] = None


def _pad_hole(pad) -> tuple:
    """The hole of a pad as (width, height) mm, () without one: a round drill gives (d, d)."""
    slot = getattr(pad, "drill_slot", None)
    if slot:
        return (float(slot[0]), float(slot[1]))
    drill = getattr(pad, "drill", None)
    return () if drill is None else (float(drill), float(drill))


def _close(first, second) -> bool:
    """True when two optional number tuples are both absent or equal within `PAD_MATCH_TOLERANCE_MM`."""
    if first is None or second is None:
        return first is None and second is None
    first, second = tuple(first), tuple(second)
    return len(first) == len(second) and all(abs(float(a) - float(b)) <= PAD_MATCH_TOLERANCE_MM
                                             for a, b in zip(first, second))


def _offset_of(pad) -> tuple:
    """The (x, y) mm offset of a pad's copper from its hole; (0, 0) without one (a `core.footprint.Pad` has none)."""
    offset = getattr(pad, "drill_offset", None)
    return (0.0, 0.0) if not offset else (float(offset[0]), float(offset[1]))


def _rotation_period(pad) -> float:
    """@brief The smallest turn, degrees, that maps the pad's copper AND hole onto themselves; 0 for any turn.

    @param pad A `FilePad` or a `core.footprint.Pad`.
    @return 360 for a trapezoid or a pad whose copper is off its hole (a
        drill offset turns with the pad); otherwise 0 for a circle (equal
        sides) with a round hole or none, 90 for a square «rect» or
        «roundrect» with a round hole or none, 180 for every other centred
        shape (rect, oval, roundrect, an oval drill): each is symmetric
        about its centre. Structural, from the shapes KiCad draws.
    """
    if getattr(pad, "rect_delta", None) or _offset_of(pad) != (0.0, 0.0) or str(pad.shape) == "trapezoid":
        return 360.0
    width, height = (float(value) for value in tuple(pad.size)[:2])
    square = abs(width - height) <= PAD_MATCH_TOLERANCE_MM
    hole = _pad_hole(pad)
    round_hole = not hole or abs(hole[0] - hole[1]) <= PAD_MATCH_TOLERANCE_MM
    if square and round_hole and str(pad.shape) in ("circle", "oval"):
        return 0.0
    if square and round_hole and str(pad.shape) in ("rect", "roundrect"):
        return 90.0
    return 180.0


def _layers_of(pad) -> Optional[frozenset]:
    """The pad's layers as a set of names (their order carries no meaning), None when not known."""
    layers = getattr(pad, "layers", None)
    return None if layers is None else frozenset(str(layer) for layer in layers)


def _same_pad(first, second) -> bool:
    """@brief True when two pads (`FilePad` or `core.footprint.Pad`) are one copper: number, type, shape, place, size, hole, layers and turn.

    @param first A pad.
    @param second Another pad.
    @return True when the number, the pad type, the shape, the layers, the
        position, the size, the hole (round or oval), the rounding ratio of a
        «roundrect», the trapezoid's delta and the copper's offset from the
        hole are the same (lengths within `PAD_MATCH_TOLERANCE_MM`), and the
        rotations differ by a whole multiple of the copper's symmetry
        (`_rotation_period`: a centred oval turned 180 degrees is the same
        copper, a rectangle turned 90 degrees is not).
    @note CONTRACT CHANGED (re-review of 2026-11-21, R7-G5): the shape, the
        layers, the rounding ratio and the drill offset were not compared and
        the rotation was compared modulo 360, so a «rect» pad of a file took
        the provenance of an «oval» pad of the same size, while the same oval
        turned 180 degrees lost it. The size is compared as spelled (a 1 x 2
        pad turned 90 degrees and a 2 x 1 pad unturned are one copper but
        are not matched): a stated limit, which only leaves a pad without
        provenance (its values «to verify»), never lends a wrong one.
    """
    if str(first.number) != str(second.number) or str(first.pad_type) != str(second.pad_type):
        return False
    if str(first.shape) != str(second.shape) or _layers_of(first) != _layers_of(second):
        return False
    values = list(zip(tuple(first.at) + tuple(first.size), tuple(second.at) + tuple(second.size)))
    hole_a, hole_b = _pad_hole(first), _pad_hole(second)
    if len(hole_a) != len(hole_b) or not all(abs(float(a) - float(b)) <= PAD_MATCH_TOLERANCE_MM
                                             for a, b in values + list(zip(hole_a, hole_b))):
        return False
    ratio_a = getattr(first, "roundrect_rratio", None) if str(first.shape) == "roundrect" else None
    ratio_b = getattr(second, "roundrect_rratio", None) if str(second.shape) == "roundrect" else None
    if not _close(None if ratio_a is None else (ratio_a,), None if ratio_b is None else (ratio_b,)):
        return False
    if not _close(getattr(first, "rect_delta", None), getattr(second, "rect_delta", None)):
        return False
    if not _close(_offset_of(first), _offset_of(second)):
        return False
    period = _rotation_period(first)
    if period == 0.0:
        return True
    turn = abs(float(first.rotation or 0.0) - float(second.rotation or 0.0)) % period
    return min(turn, period - turn) <= PAD_MATCH_TOLERANCE_MM


def pads_from_footprint_text(text, applied_pads: Sequence = ()) -> Optional[list]:
    """@brief The pads of a delivered .kicad_mod, each with the provenance of the applied pad it is.

    @param text The .kicad_mod text (str or UTF-8 bytes), as read for the hash.
    @param applied_pads The pads built from the applied parameters
        (`core.footprint.Pad`, with `sources` and `lead`), in the frame the
        file is written in (anchor applied).
    @return One `FilePad` per pad of the file, in file order, or None when the
        text is not a footprint with pads. A file pad that is the same copper
        as an applied pad (`_same_pad`: number, type, shape, layers,
        position, size, hole, rounding, offset and rotation modulo the
        copper's symmetry) takes that pad's `sources` and `lead`;
        otherwise it has none, so the report lists all its values as to
        verify (`_to_verify`) rather than lending it another pad's provenance.
    @note Review of 2026-11-21, K7-1: the report took its pads from the
        parameters, so a file behind them was archived with pads it does not
        contain beside the hash of the file. The geometry now comes from the
        bytes that were hashed; only the provenance, which the file does not
        carry, comes from the parameters, and only where the pad is the same.
    """
    from ..generators.symbol_glyphs import parse_sexpr
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8-sig")
        except UnicodeDecodeError:
            return None
    try:
        forms = parse_sexpr(str(text))
    except (ValueError, TypeError, RecursionError):
        return None
    root = next((form for form in forms if isinstance(form, list) and form
                 and form[0] in ("footprint", "module")), None)
    if root is None:
        return None

    def child(form, name):
        """The first sub-form of `form` named `name`, or None."""
        return next((item for item in form if isinstance(item, list) and item and item[0] == name), None)

    def number_text(value) -> str:
        """A pad number as text, a bare integral number without «.0»."""
        if isinstance(value, float):
            return str(int(value)) if value.is_integer() else repr(value)
        return str(value)

    unmatched = list(applied_pads or ())
    pads = []
    try:
        for form in root:
            if not (isinstance(form, list) and form and form[0] == "pad"):
                continue
            at, size = child(form, "at"), child(form, "size")
            if len(form) < 4 or at is None or size is None or len(at) < 3 or len(size) < 3:
                return None
            drill_form = child(form, "drill")
            drill, slot, offset = None, None, (0.0, 0.0)
            if drill_form is not None:
                numbers = [float(value) for value in drill_form[1:] if isinstance(value, float)]
                if "oval" in drill_form[1:] and len(numbers) >= 2:
                    slot = (numbers[0], numbers[1])
                elif numbers:
                    drill = numbers[0]
                offset_form = child(drill_form, "offset")
                if offset_form is not None and len(offset_form) >= 3:
                    offset = (float(offset_form[1]), float(offset_form[2]))
            rotation = float(at[3]) if len(at) > 3 and isinstance(at[3], float) else 0.0
            # The copper identity `_same_pad` compares (R7-G5): layers,
            # rounding ratio and trapezoid delta as written.
            layers_form = child(form, "layers")
            ratio_form = child(form, "roundrect_rratio")
            delta_form = child(form, "rect_delta")
            pad = FilePad(number=number_text(form[1]), pad_type=str(form[2]), shape=str(form[3]),
                          at=(float(at[1]), float(at[2])), size=(float(size[1]), float(size[2])),
                          rotation=rotation, drill=drill, drill_slot=slot,
                          layers=None if layers_form is None else tuple(str(item) for item in layers_form[1:]),
                          roundrect_rratio=(float(ratio_form[1]) if ratio_form is not None and len(ratio_form) > 1
                                            else None),
                          rect_delta=(None if delta_form is None or len(delta_form) < 3
                                      else (float(delta_form[1]), float(delta_form[2]))),
                          drill_offset=offset)
            match = next((candidate for candidate in unmatched if _same_pad(pad, candidate)), None)
            if match is not None:
                # Each applied pad lends its provenance to one file pad only.
                unmatched.remove(match)
                sources = getattr(match, "sources", None)
                pad.sources = dict(sources) if isinstance(sources, Mapping) else None
                pad.lead = getattr(match, "lead", None)
            pads.append(pad)
    except (TypeError, ValueError):
        return None
    return pads or None


def report_inputs_from_window_state(window) -> dict:
    """@brief SIGNATURE ONLY: the keyword arguments of `build_report` gathered from the main window.

    @param window The `gui.main_window.MainWindow`.
    @return {argument name: value} for `build_report(**inputs)`.
    @throws NotImplementedError Always: the main window implements it (it
        owns the state; this service must not import the GUI).
    @note What it must pass, and where each value lives (main_window.py
        line numbers of 2026-11-19):
        - ``name``: ``window._component_name()`` (6290).
        - ``project_dir``: ``window._project_dir()`` (6312).
        - ``files``: `expected_component_files(project_dir, name)`.
        - ``checks``: ``window.kicad_check_panel.results``
          (gui/component_check_dialog.py 403, 645), None when the panel has
          no finished run of THIS component (a stale run must not be reported).
        - ``file_bytes``: `read_component_files(files, roles)` of the symbol
          and the footprint, read once; the STEP and WRL models are stamped
          (`stat_component_files`, passed to the window's worker as
          ``deferred_stamps``, never to `build_report`) and read by the
          worker with `read_deferred_files` (re-review 2026-11-21, R1-F4).
        - ``pads``: `pads_from_footprint_text` of the footprint's bytes in
          ``file_bytes``, with the provenance of the pads the applied inputs
          build (``_footprint_inputs_now()`` then ``_build_footprint(host)``,
          shifted by the applied anchor): positions are those of the
          written file (review 2026-11-21, K7-1).
        - ``body``: `body_from_package(window.package_geometry,
          getattr(window._last_params, "value_sources", None))`
          (package_geometry 11290/15513, _last_params 24501); for a
          castellated module the board size with its own provenance.
        - ``documents``: ``DocumentSet(window._docs_dir()).selected()``
          (7196, services/document_roles.py 533): one `DocumentInput(path,
          roles[path.name])` per path; ``page`` stays None.
        - ``tools``: `detect_tool_versions()` run OFF the GUI thread (it may
          run ``kicad-cli version``).
        - ``ai_costs``: ``load_project_costs(folder, account.shown_run(folder))``
          as at 6465 (services/project_costs.py 364).
        - ``step_models``: ``window._step_models()`` (3071);
          ``default_model``: the default model of «Modello AI...».
        @note Implemented by ``MainWindow._verification_report_inputs`` (the
            ``tools`` and ``images`` are made off the GUI thread by its
            report worker).
        - ``images``: `export_svg_images(files, name)` OFF the GUI thread.
        - ``report_date`` and ``review``: omitted (today, «bozza»).
    """
    raise NotImplementedError("implemented by the main window, see the docstring")


# ── Machine-facing helpers (never raise) ────────────────────────────────


#: A version line of ``kicad-cli version``: digits and dots, optionally a
#: build suffix («10.0.6», «10.99.0-123-g1234abcd»). Anything else is not
#: recorded, so an unexpected output never reaches the report.
_VERSION_LINE = re.compile(r"^v?\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.\-+]+)?$")


def detect_tool_versions(*, kicad_cli_finder: Optional[Callable] = None,
                         kicad_version_runner: Optional[Callable] = None,
                         freecad_finder: Optional[Callable] = None) -> ToolVersions:
    """@brief The versions of KiCadGen, KiCad and FreeCAD on this computer, as far as known.

    @param kicad_cli_finder Returns the kicad-cli path or None;
        `system_dependencies.find_kicad_cli` by default.
    @param kicad_version_runner Takes the kicad-cli Path and returns the
        ``kicad-cli version`` output or None;
        `kicad_library._run_kicad_cli_version` (cached) by default.
    @param freecad_finder Returns the freecadcmd path (raises when absent);
        `cad3d.step_generator.find_freecadcmd` by default.
    @return `ToolVersions`; None for a program not found or whose version
        cannot be read. Never raises, and never returns a path.
    @note May run ``kicad-cli version`` (bounded by its own timeout): call it
        off the GUI thread.
    """
    from .. import __version__
    kicad = freecad = None
    try:
        if kicad_cli_finder is None:
            from .system_dependencies import find_kicad_cli as kicad_cli_finder
        if kicad_version_runner is None:
            from .kicad_library import _run_kicad_cli_version as kicad_version_runner
        cli = kicad_cli_finder()
        if cli:
            for line in (kicad_version_runner(Path(cli)) or "").splitlines():
                if line.strip():
                    kicad = line.strip() if _VERSION_LINE.match(line.strip()) else None
                    break
    except Exception:  # noqa: BLE001 - an unknown version is a value, never a failed report
        kicad = None
    try:
        from ..cad3d.step_generator import freecad_folder_version
        if freecad_finder is None:
            from ..cad3d.step_generator import find_freecadcmd as freecad_finder
        freecad = freecad_folder_version(str(freecad_finder())) or None
    except Exception:  # noqa: BLE001 - FreeCAD absent or unreadable: unknown
        freecad = None
    return ToolVersions(kicadgen=str(__version__), kicad=kicad, freecad=freecad)


#: Elements of an SVG that carry creator metadata (kicad-cli writes the
#: output file path and the export date in ``<title>``): removed, so the
#: drawing names no folder and does not change with the clock.
_SVG_METADATA = re.compile(r"<(title|desc|metadata)\b[^>]*>.*?</\1\s*>|<(title|desc|metadata)\b[^>]*/>",
                           re.IGNORECASE | re.DOTALL)


def _clean_svg(text: str, scratch: Path) -> str:
    """The SVG without its metadata elements and without the scratch folder's path.

    The scratch folder is found as the report's scrubbers find a folder: any
    separator spelt as a run of either kind (`_folder_pattern`), only where
    its name ends (`_FOLDER_END`), case-insensitive on Windows.
    """
    text = _SVG_METADATA.sub("", text)
    flags = re.IGNORECASE if os.name == "nt" else 0
    for spelling in {str(scratch), str(scratch.resolve())}:
        spelling = spelling.rstrip("\\/")
        if len(spelling) > 3:   # never a bare drive or root: it would eat every path
            text = re.sub(_folder_pattern(spelling) + _FOLDER_END, ".", text, flags=flags)
    return text


def _single_svg(folder: Path, name: str) -> Optional[str]:
    """The text of the one SVG kicad-cli wrote in `folder` (the component's when several), or None."""
    found = sorted(folder.glob("*.svg"))
    if len(found) > 1:
        found = [path for path in found if path.stem.casefold() == name.casefold()] or \
                [path for path in found if name.casefold() in path.stem.casefold()]
    if len(found) != 1:
        return None
    return found[0].read_text(encoding="utf-8", errors="replace")


#: File stem kicad-cli gives each drawing of ``sym export svg``:
#: ``<symbol>_unit<N>`` and, for the De Morgan body style,
#: ``<symbol>_unit<N>_demorgan`` (KiCad 8-10; a single-unit symbol is
#: ``<symbol>_unit1``).
_UNIT_STEM = re.compile(r"^(?P<symbol>.+)_unit(?P<unit>\d+)(?P<demorgan>_demorgan)?$", re.IGNORECASE)


def _symbol_svgs(folder: Path, name: str):
    """The symbol drawings kicad-cli wrote in `folder`: one SVG text, a tuple of `SvgDrawing`, or None.

    One file gives its text (a single-unit symbol). Several files named
    per unit (`_UNIT_STEM`) give one `SvgDrawing` per unit in unit order,
    each unit's De Morgan body style right after it -- included and
    labelled, since it is part of what the delivered file draws. When the
    library holds several symbols the component's (`name`) is taken; with
    several symbols and none named so, nothing (never a guess).
    """
    found = sorted(folder.glob("*.svg"))
    if len(found) == 1:
        return found[0].read_text(encoding="utf-8", errors="replace")
    by_symbol: dict = {}
    for path in found:
        match = _UNIT_STEM.match(path.stem)
        if match:
            by_symbol.setdefault(match.group("symbol"), []).append(
                (int(match.group("unit")), bool(match.group("demorgan")), path))
    if not by_symbol:
        return _single_svg(folder, name)
    chosen = [units for symbol, units in by_symbol.items() if symbol.casefold() == name.casefold()]
    if not chosen and len(by_symbol) == 1:
        chosen = list(by_symbol.values())
    if len(chosen) != 1:
        return None
    return tuple(SvgDrawing(path.read_text(encoding="utf-8", errors="replace"), unit, demorgan)
                 for unit, demorgan, path in sorted(chosen[0], key=lambda item: (item[0], item[1])))


def export_svg_images(files: Mapping, name: str, *, cli=None, cli_finder: Optional[Callable] = None,
                      run: Optional[Callable] = None,
                      timeout: float = SVG_EXPORT_TIMEOUT_S,
                      file_bytes: Optional[Mapping] = None) -> ImageExport:
    """@brief Draw the symbol and the footprint with kicad-cli, for the report.

    @param files {role: path} as given to `build_report` (``symbol``, ``footprint`` used).
    @param name Component name (the footprint is exported by this name).
    @param cli The kicad-cli path; None asks `cli_finder`.
    @param cli_finder Returns the kicad-cli path or None;
        `system_dependencies.find_kicad_cli` by default.
    @param run Runs ``(command, timeout=, cwd=)`` like `subprocess.run` with
        text output; `kicad_library._run_contained` (process tree contained
        and killed on timeout) by default. Injected by tests.
    @param timeout Seconds per export.
    @param file_bytes {role: bytes or None} read once by the caller
        (`read_component_files`): a role given here is exported from these
        bytes, written into the scratch copy, never from the disk again
        (None: the file was missing when read, so no drawing). The drawings
        then show the very bytes the report hashes (review 2026-11-21, K7-1).
    @return `ImageExport` with the drawings produced and a note for each
        one not produced; a missing KiCad gives no drawing and one note. A
        multi-unit symbol gives a tuple of `SvgDrawing`, one per unit and
        per De Morgan body style (`_symbol_svgs`).
    @note Works on SCRATCH copies in a temporary folder, never on the
        project's files, as the component check does; read-only for the
        project. Never raises.
    @note Run it off the GUI thread: each export may take up to `timeout`.
    """
    try:
        if cli is None:
            if cli_finder is None:
                from .system_dependencies import find_kicad_cli as cli_finder
            cli = cli_finder()
    except Exception:  # noqa: BLE001 - a finder failure is «KiCad not found»
        cli = None
    if not cli:
        return ImageExport({}, (ReportNote(NOTE_KICAD_MISSING),))
    if run is None:
        from .kicad_library import _run_contained as run
    try:
        from .kicad_library import neutral_working_dir
        cwd = str(neutral_working_dir(cli))
    except Exception:  # noqa: BLE001 - the system temporary folder is as neutral
        cwd = None
    images, notes = {}, []
    scratch = Path(tempfile.mkdtemp(prefix="kicadgen-report-"))
    try:
        for kind in IMAGE_KINDS:
            source = (files or {}).get(kind)
            given = file_bytes is not None and kind in file_bytes
            payload = file_bytes.get(kind) if given else None
            svg = None
            try:
                if source is not None and (payload is not None if given else Path(source).is_file()):
                    work = scratch / kind
                    output = work / "out"
                    output.mkdir(parents=True)
                    if kind == "footprint":
                        pretty = work / f"{name}.pretty"
                        pretty.mkdir()
                        if given:
                            (pretty / f"{name}.kicad_mod").write_bytes(payload)
                        else:
                            shutil.copyfile(source, pretty / f"{name}.kicad_mod")
                        command = [str(cli), "fp", "export", "svg", "--footprint", name,
                                   "-o", str(output), str(pretty)]
                    else:
                        copy = work / f"{name}.kicad_sym"
                        if given:
                            copy.write_bytes(payload)
                        else:
                            shutil.copyfile(source, copy)
                        command = [str(cli), "sym", "export", "svg", "-o", str(output), str(copy)]
                    proc = run(command, timeout=timeout, cwd=cwd)
                    if getattr(proc, "returncode", 1) == 0:
                        svg = _symbol_svgs(output, name) if kind == "symbol" else _single_svg(output, name)
            except Exception:  # noqa: BLE001 - any failure of one export is a note, not a crash
                svg = None
            if isinstance(svg, tuple):
                images[kind] = tuple(SvgDrawing(_clean_svg(drawing.svg, scratch), drawing.unit,
                                                drawing.demorgan) for drawing in svg)
            elif svg:
                images[kind] = _clean_svg(svg, scratch)
            else:
                notes.append(ReportNote(NOTE_IMAGE_FAILED, (("kind", kind),)))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return ImageExport(images, tuple(notes))


# ── Writers ─────────────────────────────────────────────────────────────


def report_mapping(report: VerificationReport) -> dict:
    """@brief The report as an ordered, JSON-ready mapping (the layout of `to_json`).

    @param report A built `VerificationReport`.
    @return A dict whose key order is fixed by this function.
    """
    return {
        "schema": SCHEMA_VERSION,
        "kind": REPORT_KIND,
        "component": report.component,
        "date": report.date,
        "review": {"state": report.review.state, "reviewer": report.review.reviewer,
                   "date": report.review.date},
        "files": [dict(entry) for entry in report.files],
        "checks": None if report.checks is None else [dict(entry) for entry in report.checks],
        "pads": None if report.pads is None else [dict(entry) for entry in report.pads],
        "body": None if report.body is None else dict(report.body),
        "documents": [dict(entry) for entry in report.documents],
        "tools": {"kicadgen": report.tools.kicadgen, "kicad": report.tools.kicad,
                  "freecad": report.tools.freecad},
        "ai": None if report.ai is None else dict(report.ai),
        "images": [dict(entry) for entry in report.images],
        "notes": [{"code": note.code, "values": dict(note.values)} for note in report.notes],
    }


def to_json(report: VerificationReport) -> str:
    """@brief The report as JSON text: fixed key order, ``"schema"`` = `SCHEMA_VERSION`, newline at the end.

    @param report A built `VerificationReport`.
    @return UTF-8-ready text; the same report always gives the same bytes.
    """
    return json.dumps(report_mapping(report), ensure_ascii=False, indent=2) + "\n"


def note_sentence(note: ReportNote, tx) -> str:
    """@brief The sentence of one report note, as the report itself writes it.

    @param note A `ReportNote` (e.g. from `ImageExport.notes`).
    @param tx Translating formatter ``tx(template, **values)``; the window
        passes `messages.tx`, so the sentence follows a language change.
    @return The note's sentence; its code when the code is unknown.
    """
    return _note_text(note, tx)


def _note_text(note: ReportNote, tx) -> str:
    """The sentence of one note in the language of `tx`."""
    values = dict(note.values)
    code = note.code
    if code == NOTE_NO_CHECK:
        return tx("Nessuna verifica del componente registrata: i controlli non sono inclusi.")
    if code == NOTE_NO_PADS:
        return tx("Nessun pad disponibile: la tabella dei pad non è inclusa.")
    if code == NOTE_NO_BODY:
        return tx("Nessuna quota del corpo disponibile.")
    if code == NOTE_POSITION_PROVENANCE:
        return tx("La provenienza della posizione dei pad non è registrata.")
    if code == NOTE_PAGES_NOT_RECORDED:
        return tx("L'analisi non registra le pagine dei documenti: pagina non registrata.")
    if code == NOTE_DOCUMENT_MISSING:
        return tx("Documento non leggibile: {path}.", path=values.get("path", ""))
    if code == NOTE_FILE_MISSING:
        return tx("File mancante: {path}.", path=values.get("path", ""))
    if code == NOTE_NO_AI_RECORD:
        return tx("Il progetto non registra modelli AI.")
    if code == NOTE_AI_STEPS_NOT_RECORDED:
        return tx("Il progetto registra i modelli dell'ultima analisi ma non il passo in cui ciascuno "
                  "è stato usato.")
    if code == NOTE_IMAGES_NOT_MADE:
        return tx("Immagini di simbolo e footprint non richieste.")
    if code == NOTE_KICAD_MISSING:
        return tx("KiCad non trovato: le immagini di simbolo e footprint non sono incluse.")
    if code == NOTE_IMAGE_FAILED:
        kind = values.get("kind", "")
        return tx("Immagine non prodotta da kicad-cli: {kind}.", kind=_role_text(kind, tx))
    return code


def _role_text(role: str, tx) -> str:
    """The translated name of a file role or image kind."""
    if role == "symbol":
        return tx("Simbolo")
    if role == "footprint":
        return tx("Footprint")
    if role == "step":
        return tx("Modello STEP")
    if role == "wrl":
        return tx("Modello WRL")
    return role


def _image_label(image: Mapping, tx) -> str:
    """The caption of one drawing: its role, then the unit and the De Morgan body style when given."""
    role = _role_text(image.get("kind", ""), tx)
    unit = image.get("unit")
    if unit is None:
        return role
    if image.get("demorgan"):
        return tx("{role}, unità {unit} (De Morgan)", role=role, unit=unit)
    return tx("{role}, unità {unit}", role=role, unit=unit)


def _provenance_text(word: Optional[str], tx) -> str:
    """The translated provenance word; an unknown word is shown as written."""
    if word is None or word == "undeclared":
        return tx("non dichiarato")
    if word == "read":
        return tx("letto")
    if word == "derived":
        return tx("derivato")
    if word == "estimated":
        return tx("stimato")
    if word == "contradicted":
        return tx("contraddetto")
    if word == "measured":
        return tx("misurato sulla foto")
    if word == "user":
        return tx("scelto dall'utente")
    return word


def _status_text(status: str, tx) -> str:
    """The translated check status, the labels of «Copia rapporto»."""
    if status == "OK":
        return tx("Superato")
    if status == "ERROR":
        return tx("Errore")
    if status == "WARN":
        return tx("Avviso")
    if status == "SKIP":
        return tx("Non verificato")
    return status


def _review_text(state: str, tx) -> str:
    """The translated review state."""
    if state == REVIEW_DRAFT:
        return tx("bozza")
    if state == REVIEW_REVIEWED:
        return tx("revisionato")
    if state == REVIEW_RELEASED:
        return tx("rilasciato")
    return state


def _fmt(value) -> str:
    """A length or angle for the table: up to 4 decimals, no trailing zeros; «—» for none."""
    if value is None:
        return "—"
    text = f"{float(value):.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _esc(text) -> str:
    """HTML-escaped text with line breaks kept."""
    return html.escape("" if text is None else str(text)).replace("\n", "<br>")


def _valued(text: str, word: Optional[str], tx) -> str:
    """A table cell: the value, then its provenance; a word to verify is flagged with ⚠."""
    flagged = word in TO_VERIFY_WORDS
    css = "warn" if flagged else ("unknown" if word is None else "ok")
    mark = "⚠ " if flagged else ""
    return (f'{_esc(text)} <span class="src {css}">({mark}{_esc(_provenance_text(word, tx))})</span>')


_CSS = """
:root { color-scheme: light; }
body { font-family: "Segoe UI", Arial, sans-serif; font-size: 10pt; color: #111; background: #fff;
       margin: 16px; }
h1 { font-size: 16pt; margin: 0 0 8px 0; }
h2 { font-size: 12pt; margin: 18px 0 6px 0; border-bottom: 1px solid #999; }
table { border-collapse: collapse; width: 100%; margin: 4px 0; }
th, td { border: 1px solid #bbb; padding: 3px 5px; text-align: left; vertical-align: top; }
th { background: #eee; }
td.hash { font-family: Consolas, monospace; font-size: 8pt; word-break: break-all; }
.src { font-size: 8pt; }
.src.warn { color: #9a5b00; font-weight: bold; }
.src.unknown { color: #666; }
.status-ERROR { color: #b00020; font-weight: bold; }
.status-WARN { color: #9a5b00; font-weight: bold; }
.status-SKIP { color: #555; }
.status-OK { color: #1b6e20; }
.notes li { margin: 2px 0; }
img.drawing { max-width: 100%; border: 1px solid #ccc; margin: 4px 0; background: #fff; }
footer { margin-top: 18px; font-size: 8pt; color: #555; }
@media print { body { margin: 0; } h2 { page-break-after: avoid; } tr { page-break-inside: avoid; } }
"""


def to_html(report: VerificationReport, *, translate: Optional[Callable] = None,
            language: Optional[str] = None) -> str:
    """@brief The report as one self-contained, printable HTML page.

    @param report A built `VerificationReport`.
    @param translate `messages.tx`-like callable for headings and labels
        (Italian sources); None uses `messages.tx`, i.e. the interface
        language of the running application (Italian outside the GUI).
    @param language Language code for the page's ``lang`` attribute, or None.
    @return The page: inline CSS, drawings as ``data:`` URIs, no external
        resource and no script. Data (names, check texts, models) stay as
        recorded; estimated, derived or contradicted values are flagged ⚠.
    """
    tx = translate or _messages.tx
    out = []
    lang = f' lang="{html.escape(language)}"' if language else ""
    title = tx("Rapporto di verifica del componente")
    out.append(f"<!DOCTYPE html>\n<html{lang}>\n<head>\n<meta charset=\"utf-8\">\n"
               f"<title>{_esc(title)} — {_esc(report.component)}</title>\n"
               f"<style>{_CSS}</style>\n</head>\n<body>\n")
    out.append(f"<h1>{_esc(title)}</h1>\n<table>\n")
    out.append(f"<tr><th>{_esc(tx('Componente'))}</th><td>{_esc(report.component)}</td></tr>\n")
    out.append(f"<tr><th>{_esc(tx('Data'))}</th><td>{_esc(report.date)}</td></tr>\n")
    out.append(f"<tr><th>{_esc(tx('Stato del rapporto'))}</th>"
               f"<td>{_esc(_review_text(report.review.state, tx))}</td></tr>\n")
    out.append(f"<tr><th>{_esc(tx('Revisore'))}</th><td>{_esc(report.review.reviewer or '—')}</td></tr>\n")
    out.append(f"<tr><th>{_esc(tx('Data di revisione'))}</th>"
               f"<td>{_esc(report.review.date or '—')}</td></tr>\n</table>\n")

    # Generated files.
    out.append(f"<h2>{_esc(tx('File generati'))}</h2>\n<table>\n<tr><th>{_esc(tx('Ruolo'))}</th>"
               f"<th>{_esc(tx('File'))}</th><th>SHA-256</th><th>{_esc(tx('Dimensione (byte)'))}</th></tr>\n")
    for entry in report.files:
        digest = entry["sha256"] or (tx("File mancante") if entry["path"] else "—")
        out.append(f"<tr><td>{_esc(_role_text(entry['role'], tx))}</td><td>{_esc(entry['path'] or '—')}</td>"
                   f"<td class=\"hash\">{_esc(digest)}</td>"
                   f"<td>{_esc(entry['size'] if entry['size'] is not None else '—')}</td></tr>\n")
    out.append("</table>\n")

    # Checks of the last component check.
    out.append(f"<h2>{_esc(tx('Controlli dell’ultima verifica'))}</h2>\n")
    if report.checks is not None:
        out.append(f"<table>\n<tr><th>{_esc(tx('Esito'))}</th><th>{_esc(tx('Codice'))}</th>"
                   f"<th>{_esc(tx('Titolo'))}</th><th>{_esc(tx('Dettaglio'))}</th>"
                   f"<th>{_esc(tx('Rimedio'))}</th></tr>\n")
        for entry in report.checks:
            status = entry["status"]
            out.append(f"<tr><td class=\"status-{_esc(status)}\">{_esc(_status_text(status, tx))}</td>"
                       f"<td>{_esc(entry['code'])}</td><td>{_esc(entry['title'])}</td>"
                       f"<td>{_esc(entry['detail'])}</td><td>{_esc(entry['remedy'])}</td></tr>\n")
        out.append("</table>\n")

    # Pads with the provenance of each value.
    out.append(f"<h2>{_esc(tx('Pad del footprint'))}</h2>\n")
    if report.pads is not None:
        out.append(f"<table>\n<tr><th>{_esc(tx('Numero'))}</th><th>{_esc(tx('Tipo'))}</th>"
                   f"<th>{_esc(tx('Posizione X, Y (mm)'))}</th><th>{_esc(tx('Dimensioni (mm)'))}</th>"
                   f"<th>{_esc(tx('Forma'))}</th><th>{_esc(tx('Foro (mm)'))}</th>"
                   f"<th>{_esc(tx('Terminale (mm)'))}</th><th>{_esc(tx('Rotazione (°)'))}</th></tr>\n")
        for pad in report.pads:
            source = pad["provenance"]
            size = " × ".join(_fmt(value) for value in pad["size_mm"])
            hole = pad["drill_mm"]
            hole_text = "—" if hole is None else (_fmt(hole[0]) if hole[0] == hole[1]
                                                  else f"{_fmt(hole[0])} × {_fmt(hole[1])}")
            lead = pad["lead"]
            if lead is None:
                lead_cell = "—"
            else:
                if "diameter_mm" in lead:
                    lead_text = f"⌀ {_fmt(lead.get('diameter_mm'))}"
                else:
                    lead_text = f"{_fmt(lead.get('width_mm'))} × {_fmt(lead.get('thickness_mm'))}"
                lead_cell = _valued(lead_text, source["lead"], tx)
            number = pad["number"] + (f" ({pad['name']})" if pad["name"] else "")
            out.append(f"<tr><td>{_esc(number)}</td><td>{_esc(pad['pad_type'])}</td>"
                       f"<td>{_valued(_fmt(pad['x_mm']) + ', ' + _fmt(pad['y_mm']), source['position'], tx)}</td>"
                       f"<td>{_valued(size, source['size'], tx)}</td>"
                       f"<td>{_valued(pad['shape'], source['shape'], tx)}</td>"
                       f"<td>{_valued(hole_text, source['drill'], tx) if hole is not None else '—'}</td>"
                       f"<td>{lead_cell}</td><td>{_esc(_fmt(pad['rotation_deg']))}</td></tr>\n")
        out.append("</table>\n")

    # Body.
    out.append(f"<h2>{_esc(tx('Corpo'))}</h2>\n")
    if report.body is not None:
        body = report.body
        out.append("<table>\n")
        for key, label in (("length", tx("Lunghezza (mm)")), ("width", tx("Larghezza (mm)")),
                           ("height", tx("Altezza (mm)"))):
            value = body[f"{key}_mm"]
            cell = _valued(_fmt(value), body["provenance"][key], tx) if value is not None else "—"
            out.append(f"<tr><th>{_esc(label)}</th><td>{cell}</td></tr>\n")
        out.append("</table>\n")

    # Documents.
    out.append(f"<h2>{_esc(tx('Documenti usati'))}</h2>\n")
    if report.documents:
        out.append(f"<table>\n<tr><th>{_esc(tx('File'))}</th><th>{_esc(tx('Ruoli'))}</th>"
                   f"<th>{_esc(tx('Pagina'))}</th><th>SHA-256</th></tr>\n")
        for entry in report.documents:
            page = entry["page"] if entry["page"] is not None else tx("pagina non registrata")
            out.append(f"<tr><td>{_esc(entry['path'])}</td><td>{_esc(', '.join(entry['roles']) or '—')}</td>"
                       f"<td>{_esc(page)}</td><td class=\"hash\">{_esc(entry['sha256'] or '—')}</td></tr>\n")
        out.append("</table>\n")

    # Tool versions: program names are data, not translated.
    unknown = tx("non rilevata")
    out.append(f"<h2>{_esc(tx('Versioni degli strumenti'))}</h2>\n<table>\n")
    for program, version in (("KiCadGen", report.tools.kicadgen), ("KiCad", report.tools.kicad),
                             ("FreeCAD", report.tools.freecad)):
        out.append(f"<tr><th>{program}</th><td>{_esc(version or unknown)}</td></tr>\n")
    out.append("</table>\n")

    # AI models.
    out.append(f"<h2>{_esc(tx('Modelli AI'))}</h2>\n")
    if report.ai is not None:
        ai = report.ai
        if ai["models"]:
            out.append(f"<p>{_esc(tx('Analisi'))}: {_esc(ai['analysis'])}"
                       + (f" · {_esc(tx('Inizio (UTC)'))}: {_esc(ai['started'])}" if ai["started"] else "")
                       + "</p>\n")
            out.append(f"<table>\n<tr><th>{_esc(tx('Modello'))}</th><th>{_esc(tx('Chiamate'))}</th>"
                       f"<th>{_esc(tx('Costo (USD)'))}</th><th>{_esc(tx('Chiamate senza costo'))}</th>"
                       f"<th>{_esc(tx('Risposte dalla cache'))}</th></tr>\n")
            for model in ai["models"]:
                cost = "—" if model["cost_usd"] is None else f"{model['cost_usd']:.4f}"
                out.append(f"<tr><td>{_esc(model['model'])}</td><td>{model['calls']}</td><td>{cost}</td>"
                           f"<td>{model['calls_without_cost']}</td><td>{model['cached_answers']}</td></tr>\n")
            out.append("</table>\n")
        if ai["configured_steps"]:
            out.append(f"<p>{_esc(tx('Modelli scelti per i passi dell’analisi (configurazione al momento del '
                                      'rapporto, non registrata dall’analisi)'))}</p>\n")
            # «Passo» alone is «Pitch» in the catalogue: the analysis step has its own label.
            out.append(f"<table>\n<tr><th>{_esc(tx('Passo dell’analisi'))}</th>"
                       f"<th>{_esc(tx('Modello'))}</th></tr>\n")
            # The interface's own term for the model of every step without
            # one of its own («Modello AI...»): «modello predefinito».
            single = tx("modello predefinito")
            for entry in ai["configured_steps"]:
                model = entry["model"] or (f"{single} ({ai['default_model']})" if ai["default_model"] else single)
                out.append(f"<tr><td>{_esc(_step_title(entry['step'], tx))}</td><td>{_esc(model)}</td></tr>\n")
            out.append("</table>\n")

    # Drawings, embedded as data URIs: no external file, no script.
    if report.images:
        out.append(f"<h2>{_esc(tx('Immagini'))}</h2>\n")
        for image in report.images:
            data = base64.b64encode(image["svg"].encode("utf-8")).decode("ascii")
            label = _image_label(image, tx)
            out.append(f"<p>{_esc(label)}</p>\n"
                       f"<img class=\"drawing\" alt=\"{_esc(label)}\" "
                       f"src=\"data:image/svg+xml;base64,{data}\">\n")

    if report.notes:
        out.append(f"<h2>{_esc(tx('Note'))}</h2>\n<ul class=\"notes\">\n")
        for note in report.notes:
            out.append(f"<li>{_esc(_note_text(note, tx))}</li>\n")
        out.append("</ul>\n")
    out.append(f"<footer>{_esc(tx('Generato da KiCadGen {version}. I valori stimati, derivati o non dichiarati '
                                  'non sono verificati.', version=report.tools.kicadgen))}</footer>\n")
    out.append("</body>\n</html>\n")
    return "".join(out)


def _step_title(field_name: str, tx) -> str:
    """The translated title of an analysis step (`prompt_models.STEPS`), the field when unknown."""
    from .prompt_models import STEPS
    for step in STEPS:
        if step.field == field_name:
            return tx(step.title)
    return field_name


#: Pixels per SVG pixel of a drawing rendered for the PDF. A resolution
#: budget, not a measurement: Qt reads a kicad-cli SVG at about 96 pixels
#: per inch, so 4 gives about 380 dpi on paper -- sharp in print -- while a
#: footprint drawing stays a few megabytes in memory.
_PDF_IMAGE_SCALE = 4
#: Longest side, pixels, of a rendered drawing: a memory bound for a huge
#: SVG, applied before `_PDF_IMAGE_SCALE` would exceed it.
_PDF_IMAGE_MAX_SIDE = 6000

_SVG_DATA_URI = re.compile(r'src="data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)"')


def _pdf_page(page: str) -> tuple:
    """(page, [(resource name, QImage), ...]): the HTML with each SVG data URI replaced by a rendered QImage.

    Each drawing is read with QImageReader (Qt's SVG image plugin, the one
    QTextDocument would use itself) at `_PDF_IMAGE_SCALE` times its natural
    size, then shown at that natural size through ``width``/``height``. A
    drawing that cannot be rendered keeps its data URI (Qt's own loader
    then decides). QImage only: safe off the GUI thread.
    """
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
    from PyQt6.QtGui import QImageReader
    resources = []

    def render(match) -> str:
        """The ``src`` of one drawing, pointing at its rendered resource."""
        buffer = QBuffer()
        buffer.setData(QByteArray(base64.b64decode(match.group(1))))
        if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
            return match.group(0)
        reader = QImageReader(buffer, b"svg")
        size = reader.size()
        if not size.isValid() or size.isEmpty():
            return match.group(0)
        scale = min(_PDF_IMAGE_SCALE, _PDF_IMAGE_MAX_SIDE / max(size.width(), size.height()))
        reader.setScaledSize(size * max(scale, 1.0))
        image = reader.read()
        buffer.close()
        if image.isNull():
            return match.group(0)
        name = f"kicadgen-drawing-{len(resources)}"
        resources.append((name, image))
        return f'src="{name}" width="{size.width()}" height="{size.height()}"'

    return _SVG_DATA_URI.sub(render, page), resources


def to_pdf(report: VerificationReport, path, *, translate: Optional[Callable] = None,
           language: Optional[str] = None) -> Path:
    """@brief Print the HTML report to a PDF file with Qt (QTextDocument + QPdfWriter).

    @param report A built `VerificationReport`.
    @param path Target PDF file; written atomically (temporary sibling, then replace).
    @param translate As for `to_html`.
    @param language As for `to_html`.
    @return The written path.
    @throws RuntimeError When no QGuiApplication exists (Qt needs one for
        fonts; it works headless with ``QT_QPA_PLATFORM=offscreen``).
    @throws OSError When the file cannot be written; no partial file is left.
    @note No new dependency: PyQt6 is already the GUI toolkit. Qt's rich text
        supports a subset of CSS, so the PDF is plainer than the HTML page,
        with the same content.
    @note Usable off the GUI thread (a worker), once a QGuiApplication
        exists: the drawings are rendered here to QImage resources
        (`_pdf_page`) -- never a QPixmap, which only the GUI thread may
        create -- and QTextDocument, QPdfWriter and QImageReader are
        reentrant. `translate` must then be thread-safe too (`messages.tx`
        only reads the catalogue).
    """
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QGuiApplication, QPageSize, QPdfWriter, QTextDocument
    if QGuiApplication.instance() is None:
        raise RuntimeError("to_pdf needs a running QGuiApplication")
    target = Path(path)
    handle, temporary = tempfile.mkstemp(prefix=".report-", suffix=".pdf", dir=target.parent)
    os.close(handle)
    try:
        document = QTextDocument()
        page, resources = _pdf_page(to_html(report, translate=translate, language=language))
        for name, image in resources:
            document.addResource(QTextDocument.ResourceType.ImageResource.value, QUrl(name), image)
        document.setHtml(page)
        writer = QPdfWriter(temporary)
        writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        writer.setTitle(report.component)
        writer.setCreator(f"KiCadGen {report.tools.kicadgen}")
        document.print(writer)
        # The writer holds the file until it is destroyed (Windows refuses
        # to replace an open file).
        del writer
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


# ── The three report files as one set ───────────────────────────────────


@dataclass(frozen=True)
class ReportWriteOutcome:
    """@brief What `write_report_files` left on disk.

    @param written The files of THIS report, in the order JSON, HTML, PDF
        (the PDF only when it was made).
    @param pdf_error Why the PDF was not made ('' when it was, or when none
        was asked for).
    @param stale Report files of an EARLIER report left beside the new ones
        because this one could not replace them: the older PDF when the new
        PDF could not be made. Never silently presented as part of the set.
    """
    written: tuple
    pdf_error: str = ""
    stale: tuple = ()


def _temporary_beside(target: Path, suffix: str) -> Path:
    """A new empty hidden file in `target`'s folder (same volume: the final move is a rename)."""
    handle, name = tempfile.mkstemp(prefix=".report-", suffix=suffix, dir=Path(target).parent)
    os.close(handle)
    return Path(name)


def _write_durably(path: Path, payload: bytes) -> None:
    """Write `payload` into `path` and push it to the disk before it is moved into place."""
    with open(path, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def _unlink_quietly(path) -> None:
    """Remove a temporary or backup file; one already gone or held is left to the system."""
    try:
        os.unlink(path)
    except OSError:
        pass


def write_report_files(report: VerificationReport, targets: Mapping, *, language: Optional[str] = None,
                       translate: Optional[Callable] = None, pdf_writer: Optional[Callable] = None,
                       replace: Optional[Callable] = None) -> ReportWriteOutcome:
    """@brief Write the report's JSON, HTML and PDF so they replace the older files as ONE set.

    @param report A built `VerificationReport`.
    @param targets {"json": Path, "html": Path, "pdf": Path or absent}.
    @param language As for `to_html`.
    @param translate As for `to_html`.
    @param pdf_writer `(report, path, translate=, language=)` writing the PDF
        at `path`; `to_pdf` by default (injected by tests).
    @param replace `(source, target)` atomic move; `fsutil.replace_file` (with
        its retry of transient refusals) by default (injected by tests).
    @return `ReportWriteOutcome`.
    @throws OSError When a file of the set could not be replaced: then every
        older file is back in place and no new file is left, so the folder
        holds the earlier set unchanged. When even that rollback fails, the
        error says which files are in which state.
    @note Review of 2026-11-21, K7-5. The files were written one after the
        other, each atomically but not together: an HTML failure after the
        JSON left a new JSON beside an old HTML, and an older PDF open in a
        viewer stayed beside a new JSON and HTML while the message said only
        that the PDF was not created. Now every file is first written in full
        to a temporary sibling; then each existing target is moved aside, the
        new files moved in, and the moved-aside ones deleted. A PDF that
        cannot be MADE (Qt refuses) does not stop the JSON and the HTML, which
        are the report; an older PDF then left in place is returned in
        `stale`, so the caller says it does not describe this report.
    """
    from ..fsutil import replace_file
    move = replace or replace_file
    write_pdf = pdf_writer or to_pdf
    order = [key for key in ("json", "html", "pdf") if targets.get(key) is not None]
    final = {key: Path(targets[key]) for key in order}
    temporaries: dict = {}
    backups: dict = {}
    placed: list = []
    pdf_error = ""
    try:
        for key, text in (("json", to_json(report)),
                          ("html", to_html(report, translate=translate, language=language))):
            temporaries[key] = _temporary_beside(final[key], f".{key}")
            _write_durably(temporaries[key], text.encode("utf-8"))
        if "pdf" in final:
            temporaries["pdf"] = _temporary_beside(final["pdf"], ".pdf")
            try:
                write_pdf(report, temporaries["pdf"], translate=translate, language=language)
            except (OSError, RuntimeError) as exc:
                pdf_error = str(exc) or type(exc).__name__
                _unlink_quietly(temporaries.pop("pdf"))
        keys = [key for key in order if key in temporaries]
        try:
            # Phase 1: every older file moved aside, or none (a viewer holding
            # one refuses the move, and nothing has changed yet).
            for key in keys:
                if final[key].exists():
                    backup = final[key].with_name(f".{final[key].name}.{os.getpid()}-{id(backups)}.old")
                    move(final[key], backup)
                    backups[key] = backup
            # Phase 2: the new files moved in.
            for key in keys:
                move(temporaries[key], final[key])
                placed.append(key)
                del temporaries[key]
        except OSError as exc:
            stuck = []
            for key in placed:
                try:
                    os.unlink(final[key])
                except OSError:
                    stuck.append(final[key])
            for key, backup in backups.items():
                try:
                    move(backup, final[key])
                except OSError:
                    stuck.append(backup)
            backups.clear()
            if stuck:
                raise OSError(_messages.tx(
                    "{error}; ripristino dei file precedenti non riuscito, controlla a mano: {paths}",
                    error=str(exc) or type(exc).__name__,
                    paths=", ".join(str(path) for path in stuck))) from exc
            raise
    finally:
        for temporary in temporaries.values():
            _unlink_quietly(temporary)
        for backup in backups.values():
            _unlink_quietly(backup)
    stale = (final["pdf"],) if pdf_error and "pdf" in final and final["pdf"].exists() else ()
    return ReportWriteOutcome(tuple(final[key] for key in placed), pdf_error, stale)
