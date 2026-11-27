"""@brief Give a STEP file written by FreeCAD the identity of the component it models.

FreeCAD's exporters leave their own defaults in every file: the root product
carries the FreeCAD document name, and the header reads «FreeCAD Model»,
«Open CASCADE Shape Model», author «Author», authorisation «Unknown». In a
mechanical CAD assembly every delivered part is then listed under the same
meaningless name. `label_step` rewrites those fields, and only those, in the
text of an exported file:

- the root product's id and name become the component's output name (the
  name of the footprint, symbol and model files, `core.output_names`);
- ``FILE_DESCRIPTION`` names the component;
- ``FILE_NAME`` carries the model's file name and the originating system
  given by the caller, with EMPTY author, organisation and authorisation:
  the program never writes a person's or a company's name on its own
  initiative.

It is a pure text function, so it is tested without FreeCAD. Everything it
does not recognise is refused with `StepLabelError` and the caller keeps the
file as exported: a wrong guess here would corrupt a model that is otherwise
complete. One case is labelled differently: when a piece of the model
already carries the component's name the header is still rewritten (it is
never ambiguous) and the root product, whose id must stay unique in the
file, takes a neutral name derived from the component's (`assembly_name`),
which the result says in its warnings.

@note The time stamp and the preprocessor version are kept as exported: both
    are true statements about the file (when and by which STEP processor it
    was written).
"""

from __future__ import annotations

import re
from typing import Iterable, Iterator, NamedTuple, Optional

from ..services.messages import tx

#: The last statement of an ISO 10303-21 exchange structure.
STEP_TRAILER = "END-ISO-10303-21;"

#: Appended to the component's name to name the root product when a piece of
#: the model already carries that name (`assembly_name`). File content,
#: English like every generated file.
ROOT_ASSEMBLY_SUFFIX = "_assembly"

#: Line of a published MANUFACTURER model's ``FILE_DESCRIPTION`` that says
#: what the file is (`vendor_step.vendor_description`, user decision
#: 2026-11-19, item 26 question 2). Defined here, below both writers, so
#: that relabelling a moved or renamed file (`step_generator.label_step_file`)
#: recognises a manufacturer's model and keeps its credits. File content,
#: English like every generated file.
VENDOR_MODEL_LINE = "Manufacturer 3D model placed for KiCad by KiCadGen"

#: What may follow the trailer in a complete file: blanks, line ends and the
#: NUL padding some writers leave. The same set as the file-level rule,
#: `kicad_library.step_file_is_complete`, so both accept the same files.
_TRAILING_BLANKS = " \t\r\n\x00"

#: One ISO 10303-21 string literal: apostrophes inside it are doubled.
_STRING = r"'(?:[^']|'')*'"

#: What is not plain text inside a string literal: a doubled apostrophe, a
#: doubled backslash and the control directives -- ``\X2\`` (UTF-16 units,
#: four hexadecimal digits each), ``\X4\`` (code points, eight digits), both
#: closed by ``\X0\``; ``\X\`` (one ISO 8859-1 byte); ``\S\`` (the next
#: character plus 128); ``\P.\`` (code page selector, no text of its own).
_LITERAL_TOKEN = re.compile(
    r"''|\\\\"
    r"|\\X2\\((?:[0-9A-Fa-f]{4})*)\\X0\\"
    r"|\\X4\\((?:[0-9A-Fa-f]{8})*)\\X0\\"
    r"|\\X\\([0-9A-Fa-f]{2})"
    r"|\\S\\(.)"
    r"|\\P[A-I]\\", re.DOTALL)

#: One ISO 10303-21 comment, from ``/*`` to the FIRST ``*/`` and never past
#: it (review D5-M3, 2026-11-21): the body is a run of characters that are
#: not «*», or of «*» not followed by «/», so the pattern has exactly one
#: way to match a text. The lazy ``/\*.*?\*/`` it replaces could stretch
#: across a ``*/`` when what followed failed, which made a repeated gap
#: backtrack exponentially (30 comments and no HEADER: minutes) and let
#: text between two comments pass as part of one.
_COMMENT = r"/\*(?:[^*]|\*+[^*/])*\*+/"

#: What can hide a «;» inside a header statement is a string literal or a
#: comment; `_statement_ends` scans for them by hand (review Q4-L7,
#: 2026-11-21). These are the characters that can start one of them, or
#: end a statement. Without a «/*»: used once the text is known to hold no
#: more «*/», when no comment can close any longer.
_STATEMENT_MARK = re.compile(r"'|/\*|;")
_STATEMENT_MARK_NO_COMMENT = re.compile(r"'|;")
#: One string literal, matched where `_statement_ends` met an apostrophe.
_STRING_AT = re.compile(_STRING, re.DOTALL)
#: What can hide a bracket or a comma inside a statement's arguments.
_ARGUMENT_TOKEN = re.compile(_STRING + r"|[(),]", re.DOTALL)

#: Comments in front of a header statement's keyword.
_LEADING_COMMENTS = re.compile(r"(?:\s*" + _COMMENT + r")+", re.DOTALL)

#: Blanks and comments, which ISO 10303-21 allows between any two tokens.
_GAP = r"(?:\s|" + _COMMENT + r")*"

#: The opening of a STEP file up to ``HEADER;``: an optional UTF-8 byte order
#: mark (as Latin-1 mapped bytes, the form `label_step` receives, or as the
#: decoded character), then ``ISO-10303-21;`` and ``HEADER;`` with blanks or
#: comments around them (a notice between the two is common in library
#: files). Matched, never rewritten: `label_step` replaces statements by
#: position, so the mark and the comments stay as they were.
_OPENING = re.compile(r"(?:\xef\xbb\xbf|﻿)?" + _GAP + r"ISO-10303-21" + _GAP + r";" + _GAP
                      + r"HEADER" + _GAP + r";", re.DOTALL)

#: ``KEYWORD(arguments)`` of one header statement, leading blanks apart.
_STATEMENT = re.compile(r"(\s*)([A-Z][A-Z0-9_]*)\s*\((.*)\)\s*\Z", re.DOTALL)

#: Data-section entities that say which product is the root of the assembly.
#: Anchored at the start of a line, where every exporter starts an instance:
#: a look-alike inside a string literal of another entity is not matched.
_PRODUCT = re.compile(
    r"^#(\d+)\s*=\s*PRODUCT\s*\(\s*(" + _STRING + r")\s*,\s*(" + _STRING + r")\s*,",
    re.MULTILINE)
_FORMATION = re.compile(
    r"^#(\d+)\s*=\s*PRODUCT_DEFINITION_FORMATION(?:_WITH_SPECIFIED_SOURCE)?\s*\(\s*"
    + _STRING + r"\s*,\s*" + _STRING + r"\s*,\s*#(\d+)", re.MULTILINE)
_DEFINITION = re.compile(
    r"^#(\d+)\s*=\s*PRODUCT_DEFINITION\s*\(\s*" + _STRING + r"\s*,\s*" + _STRING
    + r"\s*,\s*#(\d+)", re.MULTILINE)
_USAGE = re.compile(
    r"^#\d+\s*=\s*NEXT_ASSEMBLY_USAGE_OCCURRENCE\s*\(\s*" + _STRING + r"\s*,\s*" + _STRING
    + r"\s*,\s*(?:" + _STRING + r"|\$)\s*,\s*#(\d+)\s*,\s*#(\d+)", re.MULTILINE)


class StepLabelError(ValueError):
    """@brief The STEP text does not have the structure `label_step` can label safely.

    @note A `ValueError` whose text is already translated: the caller keeps
        the exported file and reports the reason as a warning.
    """


class LabelledStep(NamedTuple):
    """@brief What `label_step` returns: the rewritten text and what it left undone.

    @note `warnings` is empty when every field carries the component's name
        (or already did). Each entry is a translated reason, without the
        sentence around it: the caller says which file it is about.
    """

    #: The STEP text, every character outside the rewritten fields untouched.
    text: str
    #: Translated reasons why a field does not carry the component's name.
    warnings: tuple
    #: True when a piece of the model already carries the component's name
    #: and the root product was therefore given the neutral `assembly_name`:
    #: the header is the component's, the root product is `root_name`. The
    #: structural fact behind the warning, for callers that must tell this
    #: case from the others without reading a translated text.
    root_neutral: bool = False
    #: The id and name the root product has in `text`: the component's
    #: name, or the neutral name when `root_neutral` is True.
    root_name: str = ""


def step_string(value) -> str:
    """@brief Write a text as an ISO 10303-21 string literal, quotes included.

    @param value Text to encode; converted with `str`.
    @return The literal: an apostrophe and a backslash are doubled, printable
        ASCII is written as it is, every other character through the
        ``\\X2\\...\\X0\\`` (Basic Multilingual Plane, four hexadecimal digits
        each) or ``\\X4\\...\\X0\\`` (eight digits) control directive.
    @note The result is pure ASCII, so it can be inserted into a file of any
        encoding without changing how the rest of the file is read.
    """
    out = ["'"]
    #: Width of the directive currently open (4 or 8 hexadecimal digits), or 0.
    open_width = 0
    for char in str(value):
        code = ord(char)
        if 0x20 <= code <= 0x7E:
            if open_width:
                out.append("\\X0\\")
                open_width = 0
            out.append("''" if char == "'" else "\\\\" if char == "\\" else char)
            continue
        width = 4 if code <= 0xFFFF else 8
        if open_width != width:
            if open_width:
                out.append("\\X0\\")
            out.append("\\X2\\" if width == 4 else "\\X4\\")
            open_width = width
        out.append(f"{code:0{width}X}")
    if open_width:
        out.append("\\X0\\")
    out.append("'")
    return "".join(out)


def step_string_readings(literal: str) -> frozenset:
    """@brief The texts an ISO 10303-21 string literal can stand for.

    @param literal The literal as it stands in the file, quotes included,
        each byte of the file being one character (Latin-1 mapping).
    @return The decoded text: doubled apostrophes and backslashes single,
        control directives replaced by their characters, raw high bytes read
        as Latin-1. When those raw bytes are also valid UTF-8 -- what
        OpenCASCADE writes for a non-ASCII name -- the UTF-8 reading is
        returned as well: the file does not say which encoding was meant, so
        a comparison must hold for either.
    @note The inverse of `step_string` on its own output. A directive that
        does not decode (a code point out of range) is kept as written.
    """
    #: (raw, text) runs: only the raw ones can be bytes of another encoding.
    pieces = []
    inner = literal[1:-1]
    position = 0
    for token in _LITERAL_TOKEN.finditer(inner):
        if token.start() > position:
            pieces.append((True, inner[position:token.start()]))
        position = token.end()
        mark = token.group()
        try:
            if mark == "''":
                text = "'"
            elif mark == "\\\\":
                text = "\\"
            elif token.group(1) is not None:
                # UTF-16 units: a surrogate pair is one character.
                text = bytes.fromhex(token.group(1)).decode("utf-16-be", "surrogatepass")
            elif token.group(2) is not None:
                text = bytes.fromhex(token.group(2)).decode("utf-32-be")
            elif token.group(3) is not None:
                text = chr(int(token.group(3), 16))
            elif token.group(4) is not None:
                text = chr(ord(token.group(4)) + 128)
            else:
                text = ""
        except (ValueError, UnicodeDecodeError):
            text = mark
        pieces.append((False, text))
    if position < len(inner):
        pieces.append((True, inner[position:]))
    readings = {"".join(text for _, text in pieces)}
    try:
        readings.add("".join(text.encode("latin-1").decode("utf-8") if raw else text
                             for raw, text in pieces))
    except (UnicodeEncodeError, UnicodeDecodeError):
        # Not bytes (a caller's real Unicode text) or not UTF-8: one reading.
        pass
    return frozenset(readings)


def _statement_ends(text: str, start: int) -> Iterator[int]:
    """@brief The positions of the «;» that end a statement, from a position on.

    @param text Whole STEP text.
    @param start Index where the scan begins.
    @return The index of every «;» at or after `start` that lies neither
        inside a string literal (`_STRING`) nor inside a comment, in order.
    @note The same tokens as the regular expression ``_STRING|_COMMENT|;``
        scanned left to right, which this replaces (review Q4-L7,
        2026-11-21): a comment runs from «/*» to the FIRST «*/» after it
        (`_COMMENT`); a «/*» that no «*/» follows is no comment, its
        characters are plain text and a «;» after it still ends a
        statement; an apostrophe that no other one follows is plain text
        too. The expression tried each unclosed «/*» up to the end of the
        text again, so 20,000 of them took tens of seconds; here the end of
        a comment is looked up once with `str.find`, and the first lookup
        that fails stops every later one (no «*/» lies further on), so the
        scan is linear in the text's length.
    @note A string literal that fails to close can only be the last
        apostrophe of the text (any later one would close it), so its
        match runs to the end at most once.
    """
    marks = _STATEMENT_MARK
    position = start
    while True:
        found = marks.search(text, position)
        if not found:
            return
        at = found.start()
        mark = found.group()
        if mark == ";":
            yield at
            position = at + 1
        elif mark == "'":
            literal = _STRING_AT.match(text, at)
            # An unclosed apostrophe is plain text: the scan goes on after it.
            position = literal.end() if literal else at + 1
        else:
            close = text.find("*/", at + 2)
            if close < 0:
                # No «*/» from here on: neither this «/*» nor any later
                # one is a comment, so stop looking for them.
                marks = _STATEMENT_MARK_NO_COMMENT
                position = at + 2
            else:
                position = close + 2


def _header_statements(step_text: str) -> Iterator[tuple]:
    """@brief The statements of the header section, with their position in the text.

    @param step_text Whole STEP text.
    @return (start, end, body) of every statement between ``HEADER;`` and its
        ``ENDSEC;``: `body` is ``step_text[start:end]``, without the closing
        «;» and with the blanks that precede the keyword.
    @throws StepLabelError When the text does not open with a header section
        or that section is not closed before the text ends.
    """
    opening = _OPENING.match(step_text)
    if not opening:
        raise StepLabelError(tx("intestazione STEP non riconosciuta"))
    start = opening.end()
    for semicolon in _statement_ends(step_text, start):
        body = step_text[start:semicolon]
        # Comments in front of the keyword do not hide it (a notice before
        # ENDSEC is common in library files).
        leading = _LEADING_COMMENTS.match(body)
        bare = body[leading.end():] if leading else body
        if bare.strip() == "ENDSEC":
            return
        # The data section opened, or an entity instance met, before the
        # header closed: the ENDSEC found later would be the data section's.
        if bare.strip() == "DATA" or bare.lstrip().startswith("#"):
            break
        yield start, semicolon, body
        start = semicolon + 1
    raise StepLabelError(tx("intestazione STEP non riconosciuta"))


def _arguments(text: str) -> Optional[list]:
    """@brief Split the argument list of a header statement at its top-level commas.

    @param text What lies between the statement's outer brackets.
    @return The arguments, stripped, in order; None when the brackets do not
        balance (a statement this module must not rewrite).
    """
    arguments, depth, start = [], 0, 0
    for token in _ARGUMENT_TOKEN.finditer(text):
        mark = token.group()
        if mark == "(":
            depth += 1
        elif mark == ")":
            depth -= 1
            if depth < 0:
                return None
        elif mark == "," and depth == 0:
            arguments.append(text[start:token.start()].strip())
            start = token.end()
    if depth:
        return None
    arguments.append(text[start:].strip())
    return arguments


#: A parenthesised list of string literals, as ``FILE_NAME`` holds its authors
#: and organisations: the only form `label_step` copies from another file.
_STRING_LIST = re.compile(r"\(\s*(?:" + _STRING + r"(?:\s*,\s*" + _STRING + r")*)?\s*\)", re.DOTALL)

#: What `label_step` writes for an author or organisation it does not keep.
_EMPTY_STRING_LIST = "('')"


def is_string_list(text: str) -> bool:
    """@brief Whether a text is a parenthesised list of ISO 10303-21 string literals and nothing else.

    @param text Candidate attribute text, e.g. ``('Jane','ACME')``.
    @return True for such a list (the empty list included); False for any
        other text, so nothing but literals can be copied into a header.
    """
    return isinstance(text, str) and re.fullmatch(_STRING_LIST, text.strip()) is not None


def display_text(literal: str) -> str:
    """@brief One readable text for an ISO 10303-21 string literal, to show to the user.

    @param literal The literal as it stands in the file, quotes included.
    @return The shortest of `step_string_readings`: when raw high bytes are
        also valid UTF-8 their UTF-8 reading is shorter than the Latin-1
        one, so a name OpenCASCADE wrote in UTF-8 is shown as written.
        Ties are broken alphabetically, so the result is deterministic.
    """
    return min(step_string_readings(literal), key=lambda text: (len(text), text))


def _list_texts(text: str) -> tuple:
    """The decoded strings of a parenthesised list of literals, in order (empty strings dropped)."""
    inner = text.strip()[1:-1]
    literals = [item for item in (_arguments(inner) or []) if item]
    return tuple(t for t in (display_text(item) for item in literals
                             if re.fullmatch(_STRING, item, re.DOTALL)) if t)


class StepHeader(NamedTuple):
    """@brief What the header of a STEP file says, decoded for display, plus the raw lists `label_step` may copy.

    @note `author_literal` and `organization_literal` are the attribute texts
        exactly as written in the file (a parenthesised list of literals,
        checked by `is_string_list`), or ``('')`` when the file's are not of
        that form: copying the raw text keeps every byte of a name, whatever
        encoding the writer used. `products` are the decoded names of every
        ``PRODUCT`` of the data section, information only.
    """

    #: Decoded lines of ``FILE_DESCRIPTION``.
    description: tuple
    #: Decoded ``FILE_NAME`` name of the exchange structure.
    file_name: str
    #: Decoded authors (non-empty ones).
    author: tuple
    #: Decoded organisations (non-empty ones).
    organization: tuple
    #: Decoded preprocessor version.
    preprocessor_version: str
    #: Decoded originating system.
    originating_system: str
    #: Decoded authorisation.
    authorization: str
    #: The authors' attribute as written, for `label_step(author=...)`.
    author_literal: str = _EMPTY_STRING_LIST
    #: The organisations' attribute as written, for `label_step(organization=...)`.
    organization_literal: str = _EMPTY_STRING_LIST
    #: Decoded names of every product of the file, in file order.
    products: tuple = ()
    #: Texts of the comments of the header section (``/* ... */``, without
    #: the delimiters), in file order: where libraries put their copyright
    #: and licence notice.
    comments: tuple = ()



def read_step_header(step_text: str) -> StepHeader:
    """@brief Read the ``FILE_DESCRIPTION`` and ``FILE_NAME`` of a STEP text, decoded.

    @param step_text STEP text (a whole file, or at least its header and data
        section start), each byte one character (Latin-1 mapping).
    @return The header's fields (`StepHeader`), the header's comments
        included.
    @throws StepLabelError When the header or either statement cannot be read
        with the attributes ISO 10303-21 gives it (two and seven).
    @note Read only, with the statement parser of `label_step`. Like
        `label_step` (which keeps them), it accepts comments in front of a
        statement's keyword: libraries and manufacturers put their notices
        there (the KiCad 10 library does).
    """
    found = {}
    comments = []
    for _start, _end, body in _header_statements(step_text):
        leading = _LEADING_COMMENTS.match(body)
        if leading:
            comments += [text.strip() for text in re.findall(r"/\*(.*?)\*/", leading.group(), re.DOTALL)]
            body = body[leading.end():]
        statement = _STATEMENT.match(body)
        if not statement or statement.group(2) not in ("FILE_DESCRIPTION", "FILE_NAME"):
            continue
        arguments = _arguments(statement.group(3))
        expected = 2 if statement.group(2) == "FILE_DESCRIPTION" else 7
        if statement.group(2) in found or arguments is None or len(arguments) != expected:
            raise StepLabelError(tx("intestazione STEP non riconosciuta"))
        found[statement.group(2)] = arguments
    if len(found) != 2:
        raise StepLabelError(tx("intestazione STEP non riconosciuta"))

    def single(text):
        """A decoded single literal, '' for anything else ($, a list)."""
        text = text.strip()
        return display_text(text) if re.fullmatch(_STRING, text, re.DOTALL) else ""

    description = found["FILE_DESCRIPTION"][0]
    names = found["FILE_NAME"]
    author = names[2] if is_string_list(names[2]) else _EMPTY_STRING_LIST
    organization = names[3] if is_string_list(names[3]) else _EMPTY_STRING_LIST
    products = tuple(display_text(match.group(3)) for match in _PRODUCT.finditer(step_text))
    return StepHeader(
        description=_list_texts(description) if is_string_list(description) else (),
        file_name=single(names[0]), author=_list_texts(author), organization=_list_texts(organization),
        preprocessor_version=single(names[4]), originating_system=single(names[5]),
        authorization=single(names[6]), author_literal=author.strip(),
        organization_literal=organization.strip(), products=products, comments=tuple(comments))


def _header_edits(step_text: str, file_name: str, originating_system: str,
                  description: Iterable[str], author: Optional[str] = None,
                  organization: Optional[str] = None) -> list:
    """@brief The replacements that rewrite ``FILE_DESCRIPTION`` and ``FILE_NAME``.

    @param step_text Whole STEP text.
    @param file_name Name written as the exchange structure's name.
    @param originating_system Program that produced the model.
    @param description Lines of the file description.
    @param author Authors' attribute to write (a list of literals checked by
        the caller), or None for the empty list.
    @param organization Organisations' attribute, likewise.
    @return (start, end, replacement) spans of `step_text`.
    @throws StepLabelError When either statement is missing, repeated, or
        does not have the attributes ISO 10303-21 gives it (two and seven).
    @note Kept as exported: the implementation level, the time stamp and the
        preprocessor version. Emptied: the authorisation, and the author and
        organisation unless the caller gives them.
    @note Comments in front of a statement's keyword (a library's copyright
        or licence notice, as `read_step_header` reads them) are skipped
        and KEPT: the span replaced starts after them, so a manufacturer's
        model carried into a project can be labelled again (a rename)
        without losing its notice.
    """
    found = {}
    for start, end, body in _header_statements(step_text):
        leading = _LEADING_COMMENTS.match(body)
        if leading:
            # The replaced span begins after the comments, which stay.
            start += leading.end()
            body = body[leading.end():]
        statement = _STATEMENT.match(body)
        if not statement or statement.group(2) not in ("FILE_DESCRIPTION", "FILE_NAME"):
            continue
        keyword = statement.group(2)
        arguments = _arguments(statement.group(3))
        expected = 2 if keyword == "FILE_DESCRIPTION" else 7
        if keyword in found or arguments is None or len(arguments) != expected:
            raise StepLabelError(tx("intestazione STEP non riconosciuta"))
        found[keyword] = (start, end, statement.group(1), arguments)
    if len(found) != 2:
        raise StepLabelError(tx("intestazione STEP non riconosciuta"))

    start, end, blanks, arguments = found["FILE_DESCRIPTION"]
    lines = ",".join(step_string(line) for line in description)
    edits = [(start, end, f"{blanks}FILE_DESCRIPTION(({lines}),{arguments[1]})")]
    start, end, blanks, arguments = found["FILE_NAME"]
    edits.append((start, end, (
        f"{blanks}FILE_NAME({step_string(file_name)},{arguments[1]},"
        f"{author or _EMPTY_STRING_LIST},{organization or _EMPTY_STRING_LIST},"
        f"{arguments[4]},{step_string(originating_system)},'')")))
    return edits


def assembly_name(name: str, taken=()) -> str:
    """@brief The neutral name of a root product whose component name a piece already carries.

    @param name Component output name.
    @param taken Names the result must differ from: the decoded ids and
        names of every OTHER product of the file.
    @return ``<name>_assembly`` (`ROOT_ASSEMBLY_SUFFIX`) when no other
        product reads so; otherwise the first free of ``<name>_assembly_2``,
        ``<name>_assembly_3``, ... The search ends: a file has finitely many
        products.
    @note A function of the component's name and of the other products
        only, never of what the root is called now: labelling twice gives
        the same name, and neither the name of a previous component nor
        FreeCAD's document name can survive in it.
    """
    taken = set(taken)
    candidate = f"{name}{ROOT_ASSEMBLY_SUFFIX}"
    number = 1
    while candidate in taken:
        number += 1
        candidate = f"{name}{ROOT_ASSEMBLY_SUFFIX}_{number}"
    return candidate


def _root_product_edits(step_text: str, name: str) -> tuple:
    """@brief The replacements that give the root product the component's name.

    @param step_text Whole STEP text.
    @param name Component output name.
    @return (edits, root_name). `edits` are (start, end, replacement) spans
        of `step_text`: the id and the name of the one product that no
        assembly usage places inside another, both set to `root_name`.
        `root_name` is `name`, except when another product already carries
        the component's name while the root does not: a product id is
        unique in a file, so the root then takes the neutral
        `assembly_name` -- derived from the component's name, never the
        name it was exported with. A root that ALREADY reads as `name` in
        both fields keeps it, whatever the pieces are called: the file says
        what is wanted and nothing is renamed.
    @throws StepLabelError When the file has no product or more than one
        root (nothing says which of them is the component).
    @note The root is found by STRUCTURE, never by the name FreeCAD gave it:
        a product is a child when a ``NEXT_ASSEMBLY_USAGE_OCCURRENCE`` names
        one of its definitions as the related (placed) one. A usage whose
        placed definition is not a plain ``PRODUCT_DEFINITION`` marks no
        product as placed, so its piece counts as a second root and the
        file is refused instead of guessed.
    @note Names are compared DECODED (`step_string_readings`), id and name
        alike: the same name written raw by the exporter and through a
        control directive by this module is one name.
    """
    products = list(_PRODUCT.finditer(step_text))
    product_of_formation = {match.group(1): match.group(2)
                            for match in _FORMATION.finditer(step_text)}
    product_of_definition = {match.group(1): product_of_formation.get(match.group(2))
                             for match in _DEFINITION.finditer(step_text)}
    placed = {product_of_definition.get(match.group(2)) for match in _USAGE.finditer(step_text)}
    roots = [match for match in products if match.group(1) not in placed]
    if len(roots) != 1:
        raise StepLabelError(tx("prodotto radice dello STEP non identificabile "
                                "({count} candidati)", count=len(roots)))
    root = roots[0]
    wanted = str(name)
    #: Every text an id or a name of the OTHER products can stand for.
    others = set()
    for match in products:
        if match is not root:
            for field in (2, 3):
                others |= step_string_readings(match.group(field))
    root_named = all(wanted in step_string_readings(root.group(field)) for field in (2, 3))
    root_name = wanted if root_named or wanted not in others else assembly_name(wanted, others)
    literal = step_string(root_name)
    return ([(root.start(2), root.end(2), literal), (root.start(3), root.end(3), literal)],
            root_name)


def label_step(step_text: str, name: str, originating_system: str,
               description: Iterable[str], *, author: Optional[str] = None,
               organization: Optional[str] = None) -> LabelledStep:
    """@brief Name the root product and the header of a STEP text after its component.

    @param step_text Full text of a STEP file as FreeCAD exported it (AP214
        or AP203, with or without an assembly structure).
    @param name Component output name: the new id and name of the root
        product; ``<name>.step`` becomes the exchange structure's name.
    @param originating_system Text of the ``originating_system`` attribute,
        e.g. the program's name and version.
    @param description Lines of ``FILE_DESCRIPTION``; at least one.
    @param author None (default): the author list is written empty, as for
        every model the program builds. Otherwise the authors' attribute
        to KEEP, as another file wrote it (`StepHeader.author_literal` of a
        manufacturer's model: user decision 2026-11-19, item 26 question 2);
        it must be a list of string literals (`is_string_list`).
    @param organization The organisations' attribute, like `author`.
    @return The text with those fields rewritten and every other character,
        line ending included, exactly as it was, plus the warnings. When a
        piece of the model already has the component's name (compared
        decoded) and the root does not, the header is rewritten, the root
        product takes the neutral `assembly_name` and the warnings say so
        (`root_neutral`, `root_name`). Labelling an already labelled text
        returns it unchanged, in that case too.
    @throws StepLabelError When the header or the root product cannot be
        identified for a structural reason, or the text does not END with
        the ISO 10303-21 trailer (blanks and line ends may follow it,
        nothing else); nothing is returned then, so no caller can hold a
        half rewritten text.
    @throws ValueError When `description` is empty, or `author` or
        `organization` is not a list of string literals (a caller's
        mistake: nothing else may be copied into a header).
    """
    # The END of the text, as `kicad_library.step_file_is_complete` asks of a
    # file: the trailer's characters inside a name, or followed by more
    # data, are not a closed exchange structure.
    if not step_text.rstrip(_TRAILING_BLANKS).endswith(STEP_TRAILER):
        raise StepLabelError(tx("STEP senza terminatore"))
    description = [str(line) for line in description]
    if not description:
        raise ValueError("description must hold at least one line")
    for value in (author, organization):
        if value is not None and not is_string_list(value):
            raise ValueError("author and organization must be lists of STEP string literals")
    edits = _header_edits(step_text, f"{name}.step", originating_system, description,
                          None if author is None else author.strip(),
                          None if organization is None else organization.strip())
    product_edits, root_name = _root_product_edits(step_text, name)
    # Applied from the end of the text backwards, so no earlier span moves.
    for start, end, replacement in sorted(edits + product_edits, reverse=True):
        step_text = step_text[:start] + replacement + step_text[end:]
    neutral = root_name != str(name)
    warnings = ((tx("un pezzo del modello ha già il nome del componente: il prodotto "
                    "principale si chiama «{root}»", root=root_name),) if neutral else ())
    return LabelledStep(step_text, warnings, root_neutral=neutral, root_name=root_name)


def vendor_relabel_description(name: str, description: Iterable[str]) -> list:
    """@brief The description lines of a manufacturer's published model renamed to another component.

    @param name The new component output name.
    @param description The decoded lines the file carries
        (`StepHeader.description`).
    @return ``[name]`` followed by every line from `VENDOR_MODEL_LINE` on
        (what the file is, «Geometry from <original file>»), so a rename
        changes the component's name and nothing the publication stated.
    @throws StepLabelError When no line reads `VENDOR_MODEL_LINE`: the
        file is not a published manufacturer model and must not be
        relabelled as one.
    """
    lines = [str(line) for line in description]
    if VENDOR_MODEL_LINE not in lines:
        raise StepLabelError(tx("intestazione STEP non riconosciuta"))
    return [str(name)] + lines[lines.index(VENDOR_MODEL_LINE):]


def description_has_line(step_text: str, line: str) -> bool:
    """@brief Whether the ``FILE_DESCRIPTION`` of a STEP text holds a given line.

    @param step_text Whole STEP text.
    @param line The line looked for, compared DECODED
        (`step_string_readings`) with each string of the description list.
    @return True when one of them reads as `line`. False when it does not,
        and when the header or the statement cannot be read: a file this
        module would refuse to label states nothing. Comments in front of
        the keyword are skipped, as `label_step` skips them.
    """
    try:
        for _start, _end, body in _header_statements(step_text):
            # A notice in front of the keyword hides nothing (`_header_edits`).
            leading = _LEADING_COMMENTS.match(body)
            if leading:
                body = body[leading.end():]
            statement = _STATEMENT.match(body)
            if not statement or statement.group(2) != "FILE_DESCRIPTION":
                continue
            arguments = _arguments(statement.group(3))
            if not arguments:
                return False
            listed = arguments[0].strip()
            if not (listed.startswith("(") and listed.endswith(")")):
                return False
            literals = _arguments(listed[1:-1]) or []
            return any(re.fullmatch(_STRING, literal, re.DOTALL)
                       and str(line) in step_string_readings(literal)
                       for literal in literals)
    except StepLabelError:
        return False
    return False
