"""@brief A delivered STEP carries its component's identity, not FreeCAD's defaults.

Contract under test (`kicadgen.cad3d.step_identity.label_step` and its caller
`step_generator.label_step_file`): the root product and the header of an
exported STEP are named after the component, with empty author, organisation
and authorisation; a text whose structure is not the expected one is refused
and the file stays byte for byte as exported. One case is labelled differently:
when a piece already has the component's name (compared DECODED) the header
is rewritten, the root product takes a neutral name derived from the
component's (`assembly_name`) and a warning says so.

No test needs FreeCAD: the texts below are hand-written, shaped like the
files FreeCAD 1.x exports (header wrapped over two lines, an assembly whose
root holds the pieces through NEXT_ASSEMBLY_USAGE_OCCURRENCE).
"""

import functools
import re
import sys
from pathlib import Path

import pytest

from kicadgen import __version__, fsutil
from kicadgen.cad3d import step_generator
from kicadgen.cad3d.body_params import Body3DParams
from kicadgen.cad3d.step_generator import colorize_step
from kicadgen.cad3d.step_identity import (
    StepLabelError, assembly_name, description_has_line, label_step, step_string,
    step_string_readings,
)
from kicadgen.services.kicad_library import step_file_is_complete
from kicadgen.services.messages import tx
from tests.fake_step import FREECAD_STEP, freecad_step, product_names

HEADER = (
    "ISO-10303-21;\nHEADER;\n"
    "FILE_DESCRIPTION(('FreeCAD Model'),'2;1');\n"
    "FILE_NAME('Open CASCADE Shape Model','2026-11-18T18:29:18',('Author'),(\n"
    "    ''),'Open CASCADE STEP processor 7.8','FreeCAD','Unknown');\n"
    "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\n"
    "ENDSEC;\nDATA;\n"
)
TRAILER = "ENDSEC;\nEND-ISO-10303-21;\n"

#: The header after labelling as «RS485» by `_label`.
LABELLED_DESCRIPTION = "FILE_DESCRIPTION(('RS485','3D model'),'2;1');"


def _product(first, name, formation="PRODUCT_DEFINITION_FORMATION('','',#{product})",
             definition="PRODUCT_DEFINITION('design','',#{formation},#2)"):
    """@brief The product chain FreeCAD writes for one object, ids from `first`.

    @param name Product id and name, already written as the CONTENT of a
        string literal (escapes included).
    @param formation, definition Entity texts, to try other entity types.
    """
    return (
        f"#{first} = " + definition.format(formation=first + 1) + ";\n"
        f"#{first + 1} = " + formation.format(product=first + 2) + ";\n"
        f"#{first + 2} = PRODUCT('{name}','{name}','',(#3));\n"
    )


def _usage(number, name, parent, child, description="''"):
    """@brief One assembly usage: definition `child` placed inside `parent`."""
    return (f"#{900 + number} = NEXT_ASSEMBLY_USAGE_OCCURRENCE('{number}','{name}',"
            f"{description},#{parent},#{child},$);\n")


def _file(*entities):
    """@brief A complete STEP text holding `entities` in its data section."""
    return (HEADER + "#1 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) );\n" + "".join(entities)
            + "#990 = MANIFOLD_SOLID_BREP('Body',#991);\n" + TRAILER)


def _assembly(root="kicadgen_body", children=("Body", "Pin1"), root_first=True):
    """@brief A STEP whose root product holds `children`, in either file order."""
    blocks = [_product(10, root)]
    usages = []
    for index, child in enumerate(children):
        first = 20 + 10 * index
        blocks.append(_product(first, child))
        usages.append(_usage(index + 1, child, 10, first))
    if not root_first:
        blocks = blocks[1:] + blocks[:1]
    return _file(*blocks, *usages)


def _labelled(text, name="RS485"):
    """@brief The whole result of labelling `text`: (text, warnings)."""
    return label_step(text, name, "KiCadGen 9.9.9", [name, "3D model"])


def _label(text, name="RS485"):
    """@brief The labelled text, for the cases that must label without a warning."""
    result = _labelled(text, name)
    assert result.warnings == ()
    return result.text


_products = product_names


# -- string literal ----------------------------------------------------------

@pytest.mark.parametrize("value, literal", [
    ("RS485", "'RS485'"),
    ("O'Brien", "'O''Brien'"),
    ("a\\b", "'a\\\\b'"),
    ("Tür-Ω", "'T\\X2\\00FC\\X0\\r-\\X2\\03A9\\X0\\'"),
    ("è€", "'\\X2\\00E820AC\\X0\\'"),
    ("x\U0001F600y", "'x\\X4\\0001F600\\X0\\y'"),
    ("é\U0001F600", "'\\X2\\00E9\\X0\\\\X4\\0001F600\\X0\\'"),
])
def test_step_string_escapes_what_iso_10303_21_requires(value, literal):
    """Plain ASCII passes; an apostrophe and a backslash are doubled; every
    other character goes through a control directive, so the result is ASCII.
    Reading the literal back gives the text, and only the text."""
    assert step_string(value) == literal
    assert step_string(value).isascii()
    assert step_string_readings(literal) == {value}


@pytest.mark.parametrize("literal, readings", [
    # Raw high bytes that are valid UTF-8: both readings, the file does not
    # say which was meant.
    ("'T\xc3\xbcr'", {"T\xc3\xbcr", "Tür"}),
    # Raw high bytes that are NOT valid UTF-8: Latin-1 only.
    ("'T\xfcr'", {"Tür"}),
    # A surrogate pair in \X2\ is one character; \X\ is one ISO 8859-1 byte;
    # \S\ adds 128 to the next character; \PA\ selects a page, no text.
    ("'\\X2\\D83DDE00\\X0\\'", {"\U0001F600"}),
    ("'T\\X\\FCr'", {"Tür"}),
    ("'\\PA\\T\\S\\|r'", {"Tür"}),
    # A doubled backslash is a backslash: what follows is not a directive.
    ("'a\\\\X2\\00FC\\X0\\'", {"a\\X2\\00FC\\X0\\"}),
    # A directive that does not decode is kept as written.
    ("'\\X4\\7FFFFFFF\\X0\\'", {"\\X4\\7FFFFFFF\\X0\\"}),
    ("''", {""}),
], ids=["utf8-bytes", "latin1-bytes", "surrogate-pair", "x-byte", "s-and-page",
        "doubled-backslash", "undecodable", "empty"])
def test_a_literal_is_read_back_decoded(literal, readings):
    """The comparison of names rests on this: one name, however it is written."""
    assert step_string_readings(literal) == readings


# -- root product ------------------------------------------------------------

@pytest.mark.parametrize("root_first", [True, False], ids=["root-first", "root-last"])
def test_only_the_root_product_is_renamed(root_first):
    """Positive: in a multi-product file the product no usage places inside
    another takes the component's name; the pieces keep theirs. The root is
    found by structure: it is renamed wherever it stands in the file."""
    text = _assembly(root_first=root_first)
    labelled = _label(text)
    assert sorted(_products(labelled)) == sorted(
        [("'RS485'", "'RS485'"), ("'Body'", "'Body'"), ("'Pin1'", "'Pin1'")])
    assert "kicadgen_body" not in labelled
    # The usages still name the pieces, and no entity was added or removed.
    assert re.findall(r"#\d+ =", labelled) == re.findall(r"#\d+ =", text)
    assert labelled.count("NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','Body'") == 1


def test_root_is_not_recognised_by_the_freecad_name():
    """The same structure with another document name is labelled the same
    way: no rule depends on the text «kicadgen_body»."""
    labelled = _label(_assembly(root="Unnamed"))
    assert ("'RS485'", "'RS485'") in _products(labelled)
    assert "Unnamed" not in labelled


def test_single_product_without_assembly_is_the_root():
    """Geometry-only export (no assembly structure): its one product is renamed."""
    labelled = _label(_assembly(children=()))
    assert _products(labelled) == [("'RS485'", "'RS485'")]


def test_nested_assembly_renames_the_top_product_only():
    """Positive: a child of a child is placed too; only the product at the
    top of the chain is the component."""
    text = _file(_product(30, "Leaf"), _product(20, "Sub"), _product(10, "Top"),
                 _usage(1, "Sub", 10, 20), _usage(2, "Leaf", 20, 30))
    assert sorted(_products(_label(text))) == sorted(
        [("'RS485'", "'RS485'"), ("'Sub'", "'Sub'"), ("'Leaf'", "'Leaf'")])


def test_two_roots_are_refused():
    """Negative: two products that no usage relates -- nothing says which
    one is the component, so none is renamed."""
    text = _assembly(children=()).replace(TRAILER, _product(40, "Other") + TRAILER)
    with pytest.raises(StepLabelError, match="2 candidati"):
        _label(text)


def test_a_cycle_has_no_root_and_is_refused():
    """Negative: two products placed inside each other -- every product is
    somebody's piece, none is the component."""
    text = _file(_product(10, "A"), _product(20, "B"), _usage(1, "B", 10, 20),
                 _usage(2, "A", 20, 10))
    with pytest.raises(StepLabelError, match="0 candidati"):
        _label(text)


def test_file_without_products_is_refused():
    """Negative: a header alone is not enough, the text is never half rewritten."""
    with pytest.raises(StepLabelError):
        _label(HEADER + TRAILER)


def test_entities_wrapped_across_lines_are_read():
    """OpenCASCADE breaks a long entity where it likes. Positive on both
    entities: were the wrapped usage not read, its piece would be a second
    root and the file refused; were the wrapped product not read, nothing
    would be renamed."""
    text = _assembly(children=("Body",))
    text = text.replace("PRODUCT('kicadgen_body','kicadgen_body','',(#3));",
                        "PRODUCT(\n  'kicadgen_body',\n  'kicadgen_body','',(#3\n  ));")
    text = text.replace("NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','Body','',#10,#20,$);",
                        "NEXT_ASSEMBLY_USAGE_OCCURRENCE(\n  '1','Body','',#10,\n  #20,$\n  );")
    assert "PRODUCT(\n" in text and "OCCURRENCE(\n" in text
    labelled = _label(text)
    assert _products(labelled) == [("'RS485'", "'RS485'"), ("'Body'", "'Body'")]
    assert "PRODUCT(\n  'RS485',\n  'RS485','',(#3\n  ));" in labelled


def test_usage_with_an_unset_description_is_read():
    """A «$» where the usage's description goes is still a usage: its piece
    is placed, so the file has one root."""
    text = _file(_product(10, "Top"), _product(20, "Body"),
                 _usage(1, "Body", 10, 20, description="$"))
    assert "'Body',$,#10,#20" in text
    assert _products(_label(text)) == [("'RS485'", "'RS485'"), ("'Body'", "'Body'")]


def test_ap203_formation_with_specified_source_is_read():
    """AP203 writes the formation with its source: the chain from the usage
    to the product still resolves, for the root and for the piece."""
    formation = "PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE('','',#{product},.NOT_KNOWN.)"
    text = _file(_product(10, "Top", formation=formation),
                 _product(20, "Body", formation=formation), _usage(1, "Body", 10, 20))
    assert _products(_label(text)) == [("'RS485'", "'RS485'"), ("'Body'", "'Body'")]


def test_a_piece_defined_by_an_unread_entity_type_is_refused():
    """Negative: the usage places a definition this module does not read (a
    subtype), so nothing proves which product it is. The piece then counts
    as a second root and the file is refused, never guessed."""
    subtype = "PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS('design','',#{formation},#2,(#5))"
    text = _file(_product(10, "Top"), _product(20, "Body", definition=subtype),
                 _usage(1, "Body", 10, 20))
    with pytest.raises(StepLabelError, match="2 candidati"):
        _label(text)
    # The same file with the plain entity is labelled: the type decides.
    assert _label(text.replace("PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS('design','',#21,#2,(#5))",
                               "PRODUCT_DEFINITION('design','',#21,#2)"))


# -- a piece that already has the component's name ---------------------------

def test_a_piece_named_like_the_component_gives_the_root_a_neutral_name():
    """A product id is unique in a file: a component called like one of its
    pieces cannot name the root too. The header is never ambiguous, so it is
    rewritten; the root takes the neutral name derived from the component's,
    and the result says so."""
    result = _labelled(_assembly(), name="Body")
    assert result.root_neutral is True and len(result.warnings) == 1
    assert result.root_name == "Body_assembly" == assembly_name("Body")
    # Negative: a labelling that names the root after the component declares
    # no collision.
    plain = _labelled(_assembly(), name="RS485")
    assert plain.root_neutral is False and plain.root_name == "RS485"
    assert sorted(_products(result.text)) == sorted(
        [("'Body_assembly'", "'Body_assembly'"), ("'Body'", "'Body'"), ("'Pin1'", "'Pin1'")])
    assert "FILE_DESCRIPTION(('Body','3D model'),'2;1');" in result.text
    assert "FILE_NAME('Body.step'," in result.text and "'KiCadGen 9.9.9','');" in result.text
    # Idempotent in this case too: same text, same warning, the neutral name
    # recognised as the one of this component.
    assert _labelled(result.text, name="Body") == result
    # ... while a name that only CONTAINS a piece's name is fine.
    assert ("'Body2'", "'Body2'") in _products(_label(_assembly(), name="Body2"))


def test_a_rename_onto_a_piece_leaves_no_trace_of_the_previous_component():
    """Review finding L3: a file labelled «Free» is renamed after one of its
    pieces. The root must not go on carrying the previous component's name,
    nor FreeCAD's: the neutral name is a function of the new name alone."""
    as_free = _label(_assembly(children=("Body", "U1")), name="Free")
    assert ("'Free'", "'Free'") in _products(as_free)
    renamed = _labelled(as_free, name="U1")
    names = _products(renamed.text)
    assert ("'U1_assembly'", "'U1_assembly'") in names and renamed.root_neutral is True
    assert "'Free'" not in renamed.text and "kicadgen_body" not in renamed.text
    # The same result from the file as FreeCAD exported it: no history in it.
    assert _labelled(_assembly(children=("Body", "U1")), name="U1").text == renamed.text
    # Negative: renamed onto a name no piece has, the root simply takes it
    # and the neutral name of the earlier labelling is gone.
    back = _labelled(renamed.text, name="Free2")
    assert back.root_neutral is False and back.warnings == ()
    assert ("'Free2'", "'Free2'") in _products(back.text) and "_assembly" not in back.text


def test_the_neutral_name_is_unique_among_the_other_products():
    """`<name>_assembly` may itself be a piece (id or name, decoded): the
    next free numbered name is taken, and a second pass finds the same one."""
    text = _assembly(children=("U1", "U1_assembly"))
    result = _labelled(text, name="U1")
    assert result.root_name == "U1_assembly_2" and result.root_neutral is True
    assert ("'U1_assembly_2'", "'U1_assembly_2'") in _products(result.text)
    assert _labelled(result.text, name="U1") == result
    # A piece whose NAME alone (not its id) reads as the candidate counts too.
    by_name = text.replace("PRODUCT('U1_assembly','U1_assembly',",
                           "PRODUCT('P-9','U1_assembly',")
    assert _labelled(by_name, name="U1").root_name == "U1_assembly_2"
    assert assembly_name("U1", {"U1_assembly", "U1_assembly_2"}) == "U1_assembly_3"
    # Negative: a look-alike that is not the candidate leaves it free.
    assert assembly_name("U1", {"U1_assembly_", "u1_assembly"}) == "U1_assembly"


def test_a_root_that_already_carries_the_name_is_left_alone_without_a_warning():
    """The root reads as the component's name and so does a piece (a file
    from elsewhere): the file already says what is wanted, nothing is
    renamed and nothing is reported. Negative: a root that carries the name
    in ONE field only does not carry it, and gets the neutral name."""
    text = _assembly(root="U1", children=("Body", "U1"))
    result = _labelled(text, name="U1")
    assert result.warnings == () and result.root_neutral is False
    assert _products(result.text) == _products(text)
    half = text.replace("PRODUCT('U1','U1','',(#3));\n", "PRODUCT('X','U1','',(#3));\n", 1)
    assert half != text
    result = _labelled(half, name="U1")
    assert result.root_neutral is True and result.root_name == "U1_assembly"


@pytest.mark.parametrize("piece", [
    "T\xc3\xbcr d''\xc3\xa9t\xc3\xa9",                      # UTF-8 bytes, as OpenCASCADE writes
    "T\xfcr d''\xe9t\xe9",                                  # Latin-1 bytes
    "T\\X2\\00FC\\X0\\r d''\\X2\\00E9\\X0\\t\\X2\\00E9\\X0\\",   # control directives
], ids=["utf8", "latin1", "directives"])
def test_names_are_compared_decoded(piece):
    """Positive: the piece's name is «Tür d'été» however the exporter wrote
    it, and this module would write the root as a control directive; the
    literals differ, the names do not. Negative: a different name written in
    the same encoding is no collision."""
    text = _assembly(children=(piece,))
    result = _labelled(text, name="Tür d'été")
    assert result.warnings and result.root_name == "Tür d'été_assembly"
    assert step_string(result.root_name) in result.text
    other = _labelled(text, name="Tür d'êté")
    assert other.warnings == () and other.root_neutral is False


def test_a_piece_whose_name_alone_matches_is_a_collision_too():
    """The id and the name are both shown by a CAD: either one equal to the
    component's name gives the root the neutral name."""
    text = _assembly().replace("PRODUCT('Pin1','Pin1',", "PRODUCT('P-1','RS485',")
    assert _labelled(text).warnings
    assert _labelled(text.replace("'P-1','RS485'", "'P-1','RS-485'")).warnings == ()


def test_name_with_apostrophe_and_non_ascii_is_escaped_in_product_and_header():
    """A name is written as a valid string literal everywhere it goes, and the
    file stays ASCII."""
    labelled = _label(_assembly(), name="Tür d'été")
    literal = "'T\\X2\\00FC\\X0\\r d''\\X2\\00E9\\X0\\t\\X2\\00E9\\X0\\'"
    assert (literal, literal) in _products(labelled)
    assert f"FILE_DESCRIPTION(({literal},'3D model'),'2;1');" in labelled
    assert "FILE_NAME('T\\X2\\00FC\\X0\\r d''\\X2\\00E9\\X0\\t\\X2\\00E9\\X0\\.step'," in labelled
    assert labelled.isascii()


# -- header ------------------------------------------------------------------

def test_header_names_the_component_and_no_person():
    """Positive: description and originating system are the given ones;
    author, organisation and authorisation are empty; the time stamp, the
    implementation level, the preprocessor and the schema are kept."""
    labelled = _label(_assembly())
    assert LABELLED_DESCRIPTION in labelled
    assert ("FILE_NAME('RS485.step','2026-11-18T18:29:18',(''),(''),"
            "'Open CASCADE STEP processor 7.8','KiCadGen 9.9.9','');") in labelled
    for default in ("FreeCAD Model", "Open CASCADE Shape Model", "'Author'", "'Unknown'",
                    "'FreeCAD'"):
        assert default not in labelled
    assert "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));" in labelled


def test_header_strings_holding_punctuation_do_not_break_the_parse():
    """A «;», a bracket and a comma inside a string literal are text, not
    structure: the statement is still read with its seven attributes."""
    text = _assembly().replace("'Open CASCADE STEP processor 7.8'", "'proc; (7,8)) ''x'''")
    labelled = _label(text)
    assert "(''),(''),'proc; (7,8)) ''x''','KiCadGen 9.9.9','');" in labelled


@pytest.mark.parametrize("broken", [
    lambda text: text.replace("FILE_DESCRIPTION(('FreeCAD Model'),'2;1');\n", ""),
    lambda text: text.replace(",'FreeCAD','Unknown');", ",'FreeCAD');"),
    lambda text: text.replace("HEADER;\n", ""),
    lambda text: text.replace("ENDSEC;\nDATA;\n", ""),
    lambda text: text.replace("END-ISO-10303-21;", ""),
], ids=["no-description", "six-attributes", "no-header", "header-not-closed", "no-trailer"])
def test_unexpected_header_is_refused(broken):
    """Negative: a missing statement, a FILE_NAME without its seven
    attributes, a header that is not there or not closed, a missing trailer."""
    with pytest.raises(StepLabelError):
        _label(broken(_assembly()))


# -- trailer -----------------------------------------------------------------

@pytest.mark.parametrize("ending", ["END-ISO-10303-21;", "END-ISO-10303-21;\n",
                                    "END-ISO-10303-21;\r\n\r\n  \n\t", "END-ISO-10303-21;\n\x00\x00"],
                         ids=["bare", "lf", "crlf-and-blank-lines", "nul-padding"])
def test_trailer_followed_by_blanks_only_is_complete(ending):
    """Positive: the trailer is the END of the text; line ends, blank lines
    and NUL padding after it are what `step_file_is_complete` accepts too.
    They are kept as they are."""
    text = _assembly().replace("\n", "\r\n").replace("END-ISO-10303-21;\r\n", ending)
    labelled = _label(text)
    assert LABELLED_DESCRIPTION in labelled and labelled.endswith(ending)


@pytest.mark.parametrize("cut", [
    # The trailer's characters inside a product name, no trailer at the end.
    lambda text: text.replace("'Pin1','Pin1'", "'END-ISO-10303-21;','END-ISO-10303-21;'")
                     .replace("END-ISO-10303-21;\n", ""),
    # A complete structure with more data appended after it.
    lambda text: text + "ISO-10303-21;\nHEADER;\n",
    lambda text: text + "garbage",
], ids=["trailer-text-in-a-name", "second-structure-started", "garbage-after"])
def test_trailer_that_is_not_the_end_is_refused(cut):
    """Negative: the trailer merely PRESENT is not a closed file. The first
    case holds the very characters of the trailer, in a name."""
    text = cut(_assembly())
    assert "END-ISO-10303-21;" in text
    with pytest.raises(StepLabelError, match="terminatore"):
        _label(text)


def test_labelling_is_idempotent_and_keeps_line_endings():
    """A labelled text is returned unchanged; CRLF line endings survive."""
    once = _label(_assembly())
    assert _label(once) == once
    crlf = _assembly().replace("\n", "\r\n")
    assert _label(crlf) == once.replace("\n", "\r\n")


def test_colours_and_trailer_survive_in_either_order():
    """`colorize_step` and the trailer check depend on the file's structure:
    labelling before or after the colours gives the same complete file."""
    text = _assembly()
    coloured_then_labelled = _label(colorize_step(text, ["#112233"]))
    assert colorize_step(_label(text), ["#112233"]) == coloured_then_labelled
    assert "STYLED_ITEM" in coloured_then_labelled
    assert coloured_then_labelled.rstrip().endswith("END-ISO-10303-21;")


def test_the_shared_fake_export_is_labelled_like_a_real_one():
    """The stand-in every faked FreeCAD child writes (tests/fake_step.py) is
    accepted whole: were it refused, each of those tests would carry a
    warning a real run does not have."""
    labelled = _label(freecad_step(pieces=("Body", "Pin1")))
    assert _products(labelled) == [("'RS485'", "'RS485'"), ("'Body'", "'Body'"),
                                   ("'Pin1'", "'Pin1'")]


# -- file rewrite (step_generator) -------------------------------------------

def _write(tmp_path, text, name="RS485"):
    step = tmp_path / f"{name}.step"
    step.write_bytes(text.encode("latin-1"))
    return step, step_generator.staging_path(step)


def _says_left_as_it_was(warning, reason=""):
    """@brief Whether a warning is the «nothing was changed» sentence, in the current language.

    @param warning One warning of `label_step_file`.
    @param reason Text the sentence must end with (the failure's own words).
    @return True when `warning` is that sentence built around a reason: the
        same catalog entry the program uses, so the test does not pin a
        translated wording.
    """
    lead = tx("Modello STEP lasciato con i nomi predefiniti di FreeCAD: {exc}", exc="")
    return warning.startswith(lead) and warning.endswith(reason)


def _leftovers(tmp_path):
    """@brief Names of the staging files left in the folder."""
    return sorted(path.name for path in tmp_path.glob("*kicadgen-partial*"))


def test_published_file_takes_the_name_of_its_path_and_the_program_version(tmp_path):
    """Positive: the name comes from ``<name>.step`` (dots inside the name
    kept), the originating system from `kicadgen.__version__`; bytes the
    exporter wrote in another encoding are preserved."""
    text = _assembly().replace("'Pin1','Pin1'", "'Pin\xe9','Pin\xe9'")
    step, staged = _write(tmp_path, text, name="ESP32.module")
    assert step_generator.label_step_file(step, staged) == (True, [], False)
    data = step.read_bytes()
    assert b"PRODUCT('ESP32.module','ESP32.module'," in data
    assert b"FILE_NAME('ESP32.module.step'," in data
    assert f"'KiCadGen {__version__}','');".encode("ascii") in data
    assert b"FILE_DESCRIPTION(('ESP32.module','3D model for KiCad generated by KiCadGen')," in data
    assert b"PRODUCT('Pin\xe9','Pin\xe9'," in data
    assert step_file_is_complete(step) and _leftovers(tmp_path) == []


def test_a_moved_model_is_relabelled_after_its_new_name(tmp_path):
    """The public entry point for a rename: the staging file is the default
    one, the result says whether the file changed, a second call changes
    nothing."""
    step, _ = _write(tmp_path, _assembly(), name="OLD")
    assert step_generator.label_step_file(step) == (True, [], False)
    moved = step.with_name("NEW.step")
    step.rename(moved)
    assert step_generator.label_step_file(moved) == (True, [], False)
    data = moved.read_bytes()
    assert b"PRODUCT('NEW','NEW'," in data and b"FILE_NAME('NEW.step'," in data
    assert b"'OLD" not in data
    assert step_generator.label_step_file(moved) == (False, [], False)
    assert moved.read_bytes() == data and _leftovers(tmp_path) == []


def test_a_piece_named_like_the_file_gives_the_header_and_a_warning(tmp_path):
    """The collision on disk: the file IS rewritten (header, and the root
    under its neutral name) and the warning names that name; a second call
    finds nothing to change and still says what the root is called."""
    step, staged = _write(tmp_path, _assembly(), name="Body")
    changed, warnings, root_neutral = step_generator.label_step_file(step, staged)
    # Recognised by the declared fact, not by the sentence, which is
    # translated; the sentence is the collision's own, never the one of a
    # file left as it was (whose header would still be FreeCAD's).
    assert changed and root_neutral is True and len(warnings) == 1
    assert not _says_left_as_it_was(warnings[0]) and "Body_assembly" in warnings[0]
    data = step.read_bytes()
    assert b"FILE_NAME('Body.step'," in data
    assert b"PRODUCT('Body_assembly','Body_assembly'," in data and b"kicadgen_body" not in data
    assert step_generator.label_step_file(step, staged) == (False, warnings, True)
    assert step.read_bytes() == data and _leftovers(tmp_path) == []


def test_a_staging_file_the_call_did_not_write_is_left_alone(tmp_path, monkeypatch):
    """Review finding L4. Negative: the call fails BEFORE writing (the file
    is not labellable) -- a file already at the staging path belongs to
    another operation and keeps every byte. Positive: a call that did write
    its rewrite and then fails removes it (the pre-existing content was
    overwritten by this call, so what is there is this call's)."""
    text = _assembly().replace("FILE_NAME(", "FILE_NAMES(")
    step, staged = _write(tmp_path, text)
    staged.write_bytes(b"another operation's work")
    changed, warnings, _neutral = step_generator.label_step_file(step, staged)
    assert not changed and len(warnings) == 1
    assert staged.read_bytes() == b"another operation's work"
    # The read that never succeeds fails before the write too.
    staged.unlink()
    step, staged = _write(tmp_path, _assembly(), name="Held")
    staged.write_bytes(b"another operation's work")
    _refusing_read(monkeypatch, step, refusals=10 ** 6)
    assert step_generator.label_step_file(step, staged).changed is False
    monkeypatch.undo()
    assert staged.read_bytes() == b"another operation's work"
    # Positive: written by this call, then the rename fails -> removed.
    monkeypatch.setattr(step_generator, "replace_file",
                        lambda source, target: (_ for _ in ()).throw(PermissionError("locked")))
    assert step_generator.label_step_file(step, staged).changed is False
    assert not staged.exists()


def test_unrecognised_file_is_left_untouched_and_reported(tmp_path):
    """Negative: a complete STEP without the expected header keeps every
    byte, and the reason comes back as a warning instead of an exception."""
    text = _assembly().replace("FILE_NAME(", "FILE_NAMES(")
    step, staged = _write(tmp_path, text)
    changed, warnings, root_neutral =step_generator.label_step_file(step, staged)
    assert not changed and root_neutral is False
    assert len(warnings) == 1 and _says_left_as_it_was(warnings[0])
    assert step.read_bytes() == text.encode("latin-1")
    assert _leftovers(tmp_path) == []


def test_failed_rename_keeps_the_exported_file(tmp_path, monkeypatch):
    """A failure while publishing the rewrite (locked file) is a warning, the
    exported STEP keeps every byte and the staged rewrite is not left behind."""
    text = _assembly()
    step, staged = _write(tmp_path, text)

    def locked(source, target):
        assert Path(source).is_file(), "the rewrite was staged before the rename"
        raise PermissionError("locked")

    monkeypatch.setattr(step_generator, "replace_file", locked)
    changed, warnings, root_neutral =step_generator.label_step_file(step, staged)
    assert not changed and root_neutral is False
    assert len(warnings) == 1 and _says_left_as_it_was(warnings[0], "locked")
    assert step.read_bytes() == text.encode("latin-1") and step_file_is_complete(step)
    assert not staged.exists() and _leftovers(tmp_path) == []


def _refusing_read(monkeypatch, step, refusals):
    """@brief Make the first `refusals` reads of `step` fail as a held file does.

    @return (attempts, pauses): the reads tried on `step` and the pauses the
        retry policy asked for, which are recorded instead of slept.
    """
    attempts, pauses = [], []
    real_read = Path.read_bytes

    def read_bytes(self):
        if self == step:
            attempts.append(self)
            if len(attempts) <= refusals:
                raise PermissionError(13, "held by a scanner")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    # The real policy of the application, without its waits.
    monkeypatch.setattr(step_generator, "retry_transient",
                        functools.partial(fsutil.retry_transient, sleep=pauses.append))
    return attempts, pauses


def test_a_read_refused_for_an_instant_is_retried(tmp_path, monkeypatch):
    """Positive: a scanner holds the file right after it was published; the
    read is tried again and the model gets its name."""
    step, staged = _write(tmp_path, _assembly())
    attempts, pauses = _refusing_read(monkeypatch, step, refusals=1)
    assert step_generator.label_step_file(step, staged) == (True, [], False)
    assert len(attempts) == 2 and len(pauses) == 1
    monkeypatch.undo()
    assert b"PRODUCT('RS485','RS485'," in step.read_bytes()


def test_a_read_that_stays_refused_is_a_warning_and_the_file_is_intact(tmp_path, monkeypatch):
    """Negative: the refusal outlasts the bounded retry -- a warning with
    the reason, never an exception, and not one byte of the file changed."""
    text = _assembly()
    step, staged = _write(tmp_path, text)
    attempts, pauses = _refusing_read(monkeypatch, step, refusals=10 ** 6)
    changed, warnings, root_neutral =step_generator.label_step_file(step, staged)
    assert not changed and root_neutral is False and len(warnings) == 1
    assert _says_left_as_it_was(warnings[0]) and "held by a scanner" in warnings[0]
    assert len(attempts) == fsutil.REPLACE_ATTEMPTS and len(pauses) == fsutil.REPLACE_ATTEMPTS - 1
    monkeypatch.undo()
    assert step.read_bytes() == text.encode("latin-1") and _leftovers(tmp_path) == []


# -- the run (step_generator._launch_freecad) --------------------------------

#: Fake freecadcmd: publishes STEP as the real child does and reports it.
#: Written without newline translation, so the bytes are the text's.
_CHILD = """
import json, os, sys
data = json.load(open(sys.argv[-1], encoding="utf-8"))
staged = data["staging_paths"]["step"]
with open(staged, "w", encoding="latin-1", newline="") as fh:
    fh.write(STEP)
os.replace(staged, data["step_path"])
print("KICADGEN_STEP_OK:" + data["step_path"], flush=True)
"""


def _run(monkeypatch, tmp_path, step_text, name="Demo-1"):
    """@brief One `_run_freecad` whose child exports `step_text`; (result, STEP path)."""
    script = tmp_path / "fake_freecad.py"
    script.write_text(f"STEP = {step_text!r}\n" + _CHILD, encoding="utf-8")
    monkeypatch.setattr(step_generator, "_SCRIPT_PATH", script)
    out = tmp_path / "out"
    result = step_generator._run_freecad(name, [], Body3DParams(10.0, 8.0, 2.0), out,
                                         freecadcmd_path=sys.executable)
    return result, out / f"{name}.3dshapes" / f"{name}.step"


def test_a_run_delivers_the_step_named_after_its_component(monkeypatch, tmp_path):
    """Positive, through the launch path every generator uses: the file the
    child exported under FreeCAD's names is delivered under the component's.
    Without the call in `_launch_freecad` the file would still say
    «kicadgen_body» and «FreeCAD Model»."""
    result, step = _run(monkeypatch, tmp_path, FREECAD_STEP)
    assert result["step_path"] == step
    data = step.read_bytes()
    assert b"PRODUCT('Demo-1','Demo-1'," in data and b"kicadgen_body" not in data
    assert b"FILE_NAME('Demo-1.step'," in data and b"FreeCAD Model" not in data
    assert f"'KiCadGen {__version__}','');".encode("ascii") in data
    assert not any(_says_left_as_it_was(warning) for warning in result["warnings"])
    assert step_file_is_complete(step)
    assert _leftovers(step.parent) == []


def test_a_run_keeps_an_unrecognised_step_and_says_so(monkeypatch, tmp_path):
    """Negative, same path: an export with two unrelated products is
    delivered byte for byte as exported, the run succeeds and its warnings
    name the reason."""
    exported = FREECAD_STEP.replace("NEXT_ASSEMBLY_USAGE_OCCURRENCE", "SOMETHING_ELSE")
    result, step = _run(monkeypatch, tmp_path, exported)
    assert step.read_bytes() == exported.encode("latin-1")
    labelling = [warning for warning in result["warnings"] if _says_left_as_it_was(warning)]
    assert len(labelling) == 1 and "2 candidati" in labelling[0]
    assert _leftovers(step.parent) == []


# -- estimated dimensions stated in the header --------------------------------

_ESTIMATED = step_generator.STEP_ESTIMATED_DIMENSIONS_LINE.encode("ascii")


def _component_payload(**fields):
    """@brief One component payload as `component_payloads` writes it, reduced."""
    return {"name": "C1", "height_mm": 1.0, **fields}


@pytest.mark.parametrize("component, expected", [
    # Declared estimate, built as an approximate shape: stated.
    (_component_payload(height_provenance={"estimated": True, "source": "ai"}), True),
    # Declared measured: not stated.
    (_component_payload(height_provenance={"estimated": False, "source": "user"}), False),
    # Nothing declared (a row of an older project): not stated.
    (_component_payload(), False),
    # A truthy value that is no declaration: not stated.
    (_component_payload(height_provenance={"estimated": 1, "source": "ai"}), False),
    # Estimated, but the solid is the library model at its own height.
    (_component_payload(height_provenance={"estimated": True, "source": "ai"},
                        model_path="C:/lib/C.step"), False),
    # ... unless that import is blocked: the approximate shape is built.
    (_component_payload(height_provenance={"estimated": True, "source": "ai"},
                        model_path="C:/lib/C.step", model_import_blocked=True), True),
    # Estimated, but left out of the solid.
    (_component_payload(height_provenance={"estimated": True, "source": "ai"},
                        render_3d=False), False),
], ids=["estimated", "measured", "undeclared", "not-a-bool", "library-model",
        "blocked-import", "not-rendered"])
def test_estimates_are_read_from_the_declared_flag_only(component, expected):
    assert step_generator.payload_has_estimated_dimensions({"components": [component]}) is expected


@pytest.mark.parametrize("payload", [{}, {"components": None}, {"components": ["C1"]}, None])
def test_a_payload_without_declarations_states_no_estimate(payload):
    assert step_generator.payload_has_estimated_dimensions(payload) is False


def _preview_part(**fields):
    """@brief One part of a preview JSON as the child writes a component solid."""
    return {"name": "Cmp0_C1_0", "color": "#808080", "solids": 1, **fields}


@pytest.mark.parametrize("parts, expected", [
    # An approximate shape whose height is a declared estimate: stated.
    ([_preview_part(source="approximation", height_estimated=True)], True),
    # The same component delivered as a library model: its own height.
    ([_preview_part(source="kicad_library", height_estimated=True)], False),
    # Built from a measured height.
    ([_preview_part(source="approximation", height_estimated=False)], False),
    # A truthy value that is no declaration, and a part that declares nothing.
    ([_preview_part(source="approximation", height_estimated=1), _preview_part()], False),
    # A marking carries no origin: it states nothing, whatever else it says.
    ([{"name": "Cmp0_C1_mark", "height_estimated": True}], False),
    # No solid at all: the component was skipped, nothing is estimated.
    ([], False),
    ([_preview_part(source="approximation", height_estimated=False), "noise",
      _preview_part(source="approximation", height_estimated=True)], True),
], ids=["estimated-shape", "library-model", "measured", "not-a-bool", "marking", "no-parts",
        "one-of-many"])
def test_the_built_solids_say_whether_an_estimate_is_in_the_file(parts, expected):
    assert step_generator.preview_has_estimated_dimensions({"parts": parts}) is expected


@pytest.mark.parametrize("preview", [None, [], "x", {}, {"parts": None}, {"parts": {"a": 1}}])
def test_a_document_that_lists_no_parts_decides_nothing(preview):
    """None, not False: the caller then asks the payload."""
    assert step_generator.preview_has_estimated_dimensions(preview) is None


#: Fake freecadcmd that also publishes a preview JSON (PARTS) when PARTS is
#: not None, and reports it; MESH_TEXT, when given, is written instead (a
#: damaged file).
_CHILD_WITH_PREVIEW = _CHILD + """
if PREVIEW is not None:
    staged = data["staging_paths"]["mesh"]
    with open(staged, "w", encoding="utf-8") as fh:
        fh.write(PREVIEW)
    os.replace(staged, data["mesh_path"])
    print("KICADGEN_MESH_OK:" + data["mesh_path"], flush=True)
"""

#: A component the payload asks to build from an estimated height.
_ESTIMATED_COMPONENT = {"name": "C1", "height_mm": 1.0,
                        "height_provenance": {"estimated": True, "source": "ai"}}


def _run_with_preview(monkeypatch, tmp_path, preview, components):
    """@brief One `_run_freecad` whose child publishes `preview` beside the STEP.

    @param preview Text of the preview JSON, or None for a run without one.
    @param components `components` of the payload.
    @return The delivered STEP's bytes.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "fake_freecad.py"
    script.write_text(f"STEP = {FREECAD_STEP!r}\nPREVIEW = {preview!r}\n"
                      + _CHILD_WITH_PREVIEW, encoding="utf-8")
    monkeypatch.setattr(step_generator, "_SCRIPT_PATH", script)
    out = tmp_path / "out"
    step_generator._run_freecad("Demo-1", [], Body3DParams(10.0, 8.0, 2.0), out,
                                freecadcmd_path=sys.executable,
                                extra_payload={"components": components})
    return (out / "Demo-1.3dshapes" / "Demo-1.step").read_bytes()


def test_a_component_that_was_never_built_states_no_estimate(monkeypatch, tmp_path):
    """Review finding L5, through the real launch path. The payload asks for
    a body of estimated height, but the child built no solid for it (it is
    not among the published parts): the header must not name an estimate
    that is in no solid. Positive, same payload: the solid exists as an
    approximate shape and the line is written."""
    import json
    board = {"name": "Body", "color": "#112233", "solids": 1, "role": "board"}
    skipped = json.dumps({"parts": [board]})
    assert _ESTIMATED not in _run_with_preview(
        monkeypatch, tmp_path / "skipped", skipped, [_ESTIMATED_COMPONENT])
    built = json.dumps({"parts": [board, _preview_part(source="approximation",
                                                       height_estimated=True)]})
    assert _ESTIMATED in _run_with_preview(
        monkeypatch, tmp_path / "built", built, [_ESTIMATED_COMPONENT])


def test_a_failed_library_import_built_as_an_estimate_is_stated(monkeypatch, tmp_path):
    """The other direction: the payload carries a library model (so the
    payload rule says «no estimate»), the child fell back to the approximate
    shape at the estimated height and says so in its part."""
    import json
    component = dict(_ESTIMATED_COMPONENT, model_path="C:/lib/C.step")
    assert step_generator.payload_has_estimated_dimensions({"components": [component]}) is False
    built = json.dumps({"parts": [_preview_part(source="approximation", height_estimated=True,
                                                model_import_failed=True)]})
    assert _ESTIMATED in _run_with_preview(monkeypatch, tmp_path, built, [component])


@pytest.mark.parametrize("preview", [None, "not json", "[1, 2]"],
                         ids=["no-preview", "unreadable", "not-a-document"])
def test_without_a_readable_preview_the_payload_decides(monkeypatch, tmp_path, preview):
    """The declared fallback: no published preview, or one that lists no
    parts, and the header states what the job asked for -- positive with an
    estimated component, negative without."""
    assert _ESTIMATED in _run_with_preview(
        monkeypatch, tmp_path / "estimated", preview, [_ESTIMATED_COMPONENT])
    assert _ESTIMATED not in _run_with_preview(
        monkeypatch, tmp_path / "measured", preview,
        [dict(_ESTIMATED_COMPONENT, height_provenance={"estimated": False, "source": "user"})])


def test_the_header_states_estimates_only_when_told_and_keeps_what_it_states(tmp_path):
    """Positive and negative on the same file: the line is written with the
    flag True and absent with False; a later labelling by a caller that does
    not know (None: a rename) keeps either state and changes nothing."""
    step, staged = _write(tmp_path, _assembly())
    assert step_generator.label_step_file(step, staged, estimated_dimensions=False).changed
    assert _ESTIMATED not in step.read_bytes()
    assert step_generator.label_step_file(step, staged) == (False, [], False)
    assert step_generator.label_step_file(step, staged, estimated_dimensions=True).changed
    data = step.read_bytes()
    assert (b"FILE_DESCRIPTION(('RS485','3D model for KiCad generated by KiCadGen','"
            + _ESTIMATED + b"'),'2;1');") in data
    # Idempotent, with the flag and without it.
    assert step_generator.label_step_file(
        step, staged, estimated_dimensions=True) == (False, [], False)
    assert step_generator.label_step_file(step, staged) == (False, [], False)
    assert step.read_bytes() == data
    # A renamed model keeps the statement under its new name.
    moved = step.with_name("NEW.step")
    step.rename(moved)
    assert step_generator.label_step_file(moved).changed
    assert _ESTIMATED in moved.read_bytes() and b"FILE_NAME('NEW.step'," in moved.read_bytes()
    # The builder that knows better withdraws it.
    assert step_generator.label_step_file(moved, estimated_dimensions=False).changed
    assert _ESTIMATED not in moved.read_bytes() and _leftovers(tmp_path) == []


def test_the_estimate_line_is_recognised_in_the_description_only():
    """`description_has_line` reads the description list, decoded: the same
    words in a product name or in another header field state nothing."""
    line = step_generator.STEP_ESTIMATED_DIMENSIONS_LINE
    stated = label_step(_assembly(), "RS485", "KiCadGen 9.9.9", ["RS485", line]).text
    assert description_has_line(stated, line) is True
    assert description_has_line(_label(_assembly()), line) is False
    elsewhere = _assembly(children=(line, "Pin1"))
    assert line in elsewhere and description_has_line(elsewhere, line) is False
    # A text whose header cannot be read states nothing, without raising.
    assert description_has_line("not a STEP file", line) is False
