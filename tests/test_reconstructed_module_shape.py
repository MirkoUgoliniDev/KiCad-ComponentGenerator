"""@brief Shielded modules and shield cans with no library model: a shape reconstructed from the photo.

The matcher keeps the photo's colour and declares `reconstructed_shape`
instead of painting the magenta placeholder; the STEP builder draws a shield
can (alone or on a substrate) inside the measured envelope; the child prints a
reliable marking on it and declares the state in the preview part; the window
explains it. Each rule has its negative twin: other kinds and a type rated
«low» stay magenta, a marking neither typed by the user nor read with high
confidence is not printed, a flat envelope falls back to one solid.
"""
import ast
from pathlib import Path

import pytest

from kicadgen.cad3d import kicad_models as km
from kicadgen.gui import preview_3d_vtk
from kicadgen.gui.component_state import mark_kind_typed, mark_marking_typed
from test_3d_view_tools_window import BOARD, BODY, _component, _scene, viewer  # noqa: F401
from test_kicad_model_candidates_backend import library  # noqa: F401
from test_observed_terminals import cad  # noqa: F401

CHILD = Path(__file__).resolve().parents[1] / "kicadgen/cad3d/freecad_build_body.py"
PHOTO_COLOUR = "#d6d0ce"


def _body(kind, **updates):
    """A body the photo measured, with no package the library could hold."""
    row = dict(kind=kind, name="Corpo 1", package="", marking="", length_mm=22.0, width_mm=17.0,
               height_mm=2.5, bbox_basis="body", presence_confidence="high",
               class_confidence="high", color_hex=PHOTO_COLOUR, _color_source="photo_median")
    row.update(updates)
    return row


# ── matcher ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", km.RECONSTRUCTED_SHAPE_KINDS)
def test_an_unresolved_shield_keeps_the_photo_colour_and_declares_the_reconstruction(library, kind):  # noqa: F811
    root, _add, _measured = library
    row = _body(kind)
    km.attach_models([row], library=root)
    assert row["model_match"]["status"] == "unresolved", "premise: the library has no model"
    assert row["model_match"]["reconstructed_shape"] is True
    assert row["color_hex"] == PHOTO_COLOUR and row["_color_source"] == "photo_median"
    assert row["render_placeholder"] is False
    assert row["model_match"]["render_placeholder"] is False


@pytest.mark.parametrize("confidence", ["low", " LOW "])
@pytest.mark.parametrize("kind", km.RECONSTRUCTED_SHAPE_KINDS)
def test_a_module_type_rated_low_stays_the_magenta_placeholder(library, kind, confidence):  # noqa: F811
    """Negative on the SAME kind and size: a hypothesis with no model has nothing behind it."""
    root, _add, _measured = library
    row = _body(kind, class_confidence=confidence)
    km.attach_models([row], library=root)
    assert row["model_match"]["status"] == "unresolved", "premise"
    assert "reconstructed_shape" not in row["model_match"]
    assert row["color_hex"] == "#FF00FF" and row["render_placeholder"] is True


def test_a_type_the_user_declared_has_no_rating_and_is_reconstructed(library):  # noqa: F811
    root, _add, _measured = library
    row = _body("module")
    del row["class_confidence"]
    km.attach_models([row], library=root)
    assert row["model_match"].get("reconstructed_shape") is True


def test_a_type_the_user_typed_over_a_low_reading_is_reconstructed(library):  # noqa: F811
    """The rating belongs to the reading the user replaced (review round 2, finding 3)."""
    root, _add, _measured = library
    row = _body("module", class_confidence="low", _category_status="conflict")
    mark_kind_typed(row)
    km.attach_models([row], library=root)
    assert row["model_match"].get("reconstructed_shape") is True


@pytest.mark.parametrize("doubt", [
    {"_category_status": "conflict"}, {"_crop_class_status": "conflict"},
    {"_global_inventory_status": "invalid"},
    # A choice of the user that no longer resolves is an alarm, not a missing library model.
    {"model_selection": {"status": "confirmed", "path": "C:/gone/away.step"}},
    {"model_selection": {"status": "rejected"}},
])
def test_an_unresolved_module_for_another_cause_stays_the_magenta_placeholder(library, doubt):  # noqa: F811
    """Negative on the same kind, size and confidence: «unresolved» is not always «not in the library»."""
    root, _add, _measured = library
    row = _body("module", **doubt)
    km.attach_models([row], library=root)
    assert row["model_match"]["status"] == "unresolved", "premise"
    assert "reconstructed_shape" not in row["model_match"]
    assert row["color_hex"] == "#FF00FF" and row["render_placeholder"] is True


def test_the_search_declares_that_it_ran(library):  # noqa: F811
    root, _add, _measured = library
    searched, rejected = _body("module"), _body("module", model_selection={"status": "rejected"})
    km.attach_models([searched, rejected], library=root)
    assert searched["model_match"]["library_searched"] is True
    assert "library_searched" not in rejected["model_match"]


def test_the_reconstructed_kinds_are_the_module_family():
    assert set(km.RECONSTRUCTED_SHAPE_KINDS) == set(km.MODULE_KINDS)
    assert {"module", "shield_can"} <= set(km.RECONSTRUCTED_SHAPE_KINDS)


@pytest.mark.parametrize("kind", ["ic", "resistor", "connector"])
def test_an_unresolved_body_of_a_library_kind_stays_the_magenta_placeholder(library, kind):  # noqa: F811
    """Negative: for these kinds «not found» means a doubtful reading."""
    root, _add, _measured = library
    row = _body(kind)
    km.attach_models([row], library=root)
    assert row["model_match"]["status"] == "unresolved", "premise"
    assert "reconstructed_shape" not in row["model_match"]
    assert row["color_hex"] == "#FF00FF" and row["render_placeholder"] is True


def test_a_module_with_a_library_model_is_not_declared_reconstructed(library):  # noqa: F811
    """Negative on the same kind: the declaration is of the unresolved state only."""
    root, add, _measured = library
    add("espressif", "ESP32-S3-WROOM-1U", {"total": [19.2, 18.0, 3.2], "body": [19.2, 18.0, 3.2]})
    row = _body("module", marking="ESPRESSIF ESP32-S3-WROOM-1U", length_mm=19.2, width_mm=18.0,
                bbox_basis="total")
    assert km.attach_models([row], library=root) == 1
    assert "reconstructed_shape" not in row["model_match"]
    assert row["render_placeholder"] is False


# ── STEP builder ────────────────────────────────────────────────────────

def _envelope(boxes):
    """(x0, y0, z0, x1, y1, z1) of the recorded boxes."""
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes),
            max(b[0] + b[3] for b in boxes), max(b[1] + b[4] for b in boxes),
            max(b[2] + b[5] for b in boxes))


def test_every_reconstructed_kind_has_a_dedicated_builder(cad):  # noqa: F811
    """Both ways: the matcher's set and the kinds the builders draw as a shield are one set."""
    parts, _made = cad
    kinds = set(parts.BUILDERS) | set(parts.SHAPE_KIND_ALIASES)
    drawn = {kind for kind in kinds
             if parts._shape_builder(dict(kind=kind, shield=parts.SHIELD_PRESENT))
             in (parts._shielded_module, parts._shield_can)}
    assert drawn == set(km.RECONSTRUCTED_SHAPE_KINDS)
    # With no declared shield none of them is the generic box either: a shape of its own.
    assert all(parts._shape_builder(dict(kind=kind)) is not parts._generic for kind in drawn)
    # The aliases are drawn as a kind of the taxonomy and add nothing to it.
    assert not set(parts.SHAPE_KIND_ALIASES) & set(parts.BUILDERS)
    assert set(parts.SHAPE_KIND_ALIASES.values()) <= set(parts.BUILDERS)
    assert parts._builder_for("no such kind") is parts._generic


@pytest.mark.parametrize("length,width,height", [(30.7, 30.6, 2.5), (12.0, 8.0, 1.8), (50.0, 20.0, 4.0)])
def test_the_module_is_a_substrate_and_a_can_inside_the_measured_envelope(cad, length, width, height):  # noqa: F811
    parts, made = cad
    built = parts._shielded_module(5.0, -3.0, 1.6, length, width, height, PHOTO_COLOUR)
    assert len(built) == 3 and len(made) == 3
    assert _envelope(made) == pytest.approx(
        (5.0 - length / 2, -3.0 - width / 2, 1.6, 5.0 + length / 2, -3.0 + width / 2, 1.6 + height))
    substrate, rim, can = made
    # The substrate takes the whole plan, the can stands inside it and reaches the top.
    assert (substrate[3], substrate[4]) == pytest.approx((length, width))
    assert can[3] < rim[3] < length and can[4] < rim[4] < width
    assert substrate[2] + substrate[5] == pytest.approx(rim[2])
    assert rim[2] + rim[5] == pytest.approx(can[2])
    # The can keeps the photo's colour; the other two are shades of it, not new colours.
    colours = [colour for _shape, colour in built]
    assert colours[2] == PHOTO_COLOUR and len(set(colours)) == 3
    # The area reported for the marking lies on the can, clear of its fillets.
    flat = parts.flat_top_size(dict(kind="module", shield="present", length_mm=length,
                                    width_mm=width, height_mm=height))
    _rim_h, _lip, corner, top = parts._can_layout(rim[3], rim[4], rim[5] + can[5])
    assert flat[0] <= can[3] - 2 * top and flat[1] <= can[4] - 2 * top
    assert flat[0] <= can[3] - 0.58 * corner and flat[1] <= can[4] - 0.58 * corner
    assert min(flat) > 0.5 * min(can[3], can[4])


def test_the_shield_can_is_a_rim_and_a_can_inside_the_measured_envelope(cad):  # noqa: F811
    parts, made = cad
    built = parts._shield_can(0.0, 0.0, 0.0, 16.0, 10.0, 2.0, PHOTO_COLOUR)
    assert len(built) == 2
    assert _envelope(made) == pytest.approx((-8.0, -5.0, 0.0, 8.0, 5.0, 2.0))
    rim, can = made
    assert can[3] < rim[3] and can[2] == pytest.approx(rim[5])


def _payload(**updates):
    """A component payload as `build_component` receives it."""
    row = dict(name="U1", kind="module", x=0.0, y=0.0, length_mm=20.0, width_mm=15.0,
               height_mm=3.0, color_hex=PHOTO_COLOUR, rotation_deg=0)
    row.update(updates)
    return row


def test_a_module_is_drawn_with_a_can_only_when_the_shield_is_declared_present(cad):  # noqa: F811
    """The kind says «sub-board», not «shielded» (generality audit H1)."""
    from kicadgen.services.photo_global_inventory import SHIELD_VALUES
    parts, made = cad
    assert parts.SHIELD_PRESENT in SHIELD_VALUES
    assert len(parts.build_component(_payload(shield="present"), 1.6)) == 3
    assert len(parts.build_component(_payload(kind="rf_module", shield="present"), 1.6)) == 3
    # Negative: declared absent, not told, or a value nobody declared -> the neutral envelope.
    for shield in ("absent", None, "unknown", "yes", True):
        made.clear()
        assert len(parts.build_component(_payload(shield=shield), 1.6)) == 1, shield
        assert _envelope(made) == pytest.approx((-10.0, -7.5, 1.6, 10.0, 7.5, 4.6))
        # The marking area is then the face of that one rounded box, not the can's.
        radius = parts.SHIELD_BOX_RATIO * 3.0
        assert parts.flat_top_size(_payload(shield=shield)) == pytest.approx(
            (20.0 - 2 * radius, 15.0 - 2 * radius))
    assert parts.flat_top_size(_payload(shield="present"))[0] < 20.0 - 2 * radius
    # The kind «shield_can» is itself the declaration of a can.
    assert len(parts.build_component(_payload(kind="shield_can"), 1.6)) == 2


def test_the_inventory_keeps_only_a_declared_shield():
    from kicadgen.services import photo_global_inventory as inventory
    properties = inventory.inventory_tool()["function"]["parameters"]["properties"]
    row = properties["components"]["items"]["properties"]
    assert row["shield"]["enum"] == [*inventory.SHIELD_VALUES, "unknown"]
    assert "shield" in inventory.OPTIONAL_REFINEMENTS
    assert "shield says whether" in inventory.PROMPT


def test_the_flat_top_is_reported_only_for_the_shield_shapes(cad):  # noqa: F811
    parts, _made = cad
    size = dict(length_mm=16.0, width_mm=10.0, height_mm=2.0)
    can = parts.flat_top_size(dict(kind="shield_can", **size))
    module = parts.flat_top_size(dict(kind="module", shield="present", **size))
    # The module's can stands inside its substrate: a smaller face than the bare can's.
    assert module[0] < can[0] < 16.0 and module[1] < can[1] < 10.0
    # Negative: another kind has no such face.
    assert parts.flat_top_size(dict(kind="ic", **size)) is None
    # The one-solid fallback is a rounded box: its face is the envelope less its own radius.
    tiny = parts.flat_top_size(dict(kind="module", shield="present", length_mm=0.4,
                                    width_mm=0.4, height_mm=0.3))
    radius = parts.SHIELD_BOX_RATIO * 0.3
    assert tiny == pytest.approx((0.4 - 2 * radius, 0.4 - 2 * radius))


@pytest.mark.parametrize("length,width,height", [(30.0, 30.0, 0.2), (0.4, 0.4, 2.0)])
def test_an_envelope_too_flat_or_too_small_falls_back_to_one_solid(cad, length, width, height):  # noqa: F811
    """Negative: no part thinner than a solid is invented; the envelope is still the measured one."""
    parts, made = cad
    built = parts._shielded_module(0.0, 0.0, 0.0, length, width, height, PHOTO_COLOUR)
    assert len(built) == 1 and len(made) == 1
    assert _envelope(made) == pytest.approx(
        (-length / 2, -width / 2, 0.0, length / 2, width / 2, height))


# ── child: marking and declaration ──────────────────────────────────────

@pytest.fixture(scope="module")
def child():
    """The child's pure helpers and string constants (the module itself needs FreeCAD)."""
    wanted = ("_marking_to_print", "_marking_ink", "_is_reconstructed", "_component_identity",
              "_component_declarations")
    tree = ast.parse(CHILD.read_text(encoding="utf-8"))
    body = [node for node in tree.body
            if (isinstance(node, ast.FunctionDef) and node.name in wanted)
            or (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str))]
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), "<child>", "exec"), namespace)
    return namespace


RECONSTRUCTED = {"status": "unresolved", "reconstructed_shape": True}


def _typed(row):
    """`row` after the user typed its marking, through the GUI's own helper."""
    mark_marking_typed(row)
    return row


@pytest.mark.parametrize("row", [
    dict(marking=" MOD-42 X ", marking_confidence="high", model_match=RECONSTRUCTED),
    dict(marking=" MOD-42 X ", marking_confidence=" High ", model_match=RECONSTRUCTED),
    # Typed over a reading rated «low»: the rating goes with the reading.
    _typed(dict(marking=" MOD-42 X ", marking_confidence="low", model_match=RECONSTRUCTED)),
])
def test_a_reliable_marking_is_printed_on_a_reconstructed_body_without_the_consent(child, row):
    assert child["_marking_to_print"](row, {"show_markings_3d": False}) == "MOD-42 X"
    assert child["_marking_to_print"](row, {}) == "MOD-42 X"


def test_a_marking_the_user_typed_is_printed_as_typed(child):
    """«?» marks a doubtful character of a READING; in the user's own text it is a character."""
    row = _typed(dict(marking="REV?", model_match=RECONSTRUCTED))
    assert child["_marking_to_print"](row, {}) == "REV?"




def test_typing_a_marking_replaces_the_rating_of_the_reading():
    row = _typed(dict(marking="MOD-42", marking_confidence="low"))
    assert row["_marking_source"] == "user" and "marking_confidence" not in row


@pytest.mark.parametrize("row", [
    dict(marking="MOD-4? X", marking_confidence="high", model_match=RECONSTRUCTED),
    dict(marking="MOD-42 X", marking_confidence="low", model_match=RECONSTRUCTED),
    # Read once, or never rated: not a reliable reading.
    dict(marking="MOD-42 X", marking_confidence="medium", model_match=RECONSTRUCTED),
    dict(marking="MOD-42 X", model_match=RECONSTRUCTED),
    dict(marking="MOD-42 X", _marking_source="dedicated_crop_reading", model_match=RECONSTRUCTED),
    dict(marking="", marking_confidence="high", model_match=RECONSTRUCTED),
    dict(marking="MOD-42 X", marking_confidence="high", model_match={"status": "unresolved"}),
    dict(marking="MOD-42 X", marking_confidence="high",
         model_match={"status": "unresolved", "reconstructed_shape": "yes"}),
    dict(marking="MOD-42 X", marking_confidence="high", model_match=None),
])
def test_a_doubtful_marking_or_another_body_prints_nothing_without_the_consent(child, row):
    assert child["_marking_to_print"](row, {"show_markings_3d": False}) == ""


def test_the_explicit_consent_still_prints_whatever_was_read(child):
    """The older contract is unchanged: the consent is the user's own choice."""
    row = dict(marking="330?", marking_confidence="low")
    assert child["_marking_to_print"](row, {"show_markings_3d": True}) == "330?"


@pytest.mark.parametrize("row,ink", [
    ({"color_hex": "#d6d0ce"}, "#202020"),          # silver shield: dark ink
    ({"color_hex": "#202020"}, "#c8c8c0"),          # black package: light ink
    ({"color_hex": "#d6d0ce", "marking_color_hex": "#ff0000"}, "#ff0000"),
    ({"color_hex": "silver"}, "#c8c8c0"),           # unreadable colour: the former value
    ({"color_hex": "#+f+f+f"}, "#c8c8c0"),          # not six hexadecimal digits
    ({"color_hex": "#fff"}, "#c8c8c0"),
    ({"color_hex": None}, "#c8c8c0"),
    ({}, "#c8c8c0"),
])
def test_the_marking_ink_contrasts_with_the_body(child, row, ink):
    assert child["_marking_ink"](row) == ink


def _luminance(colour):
    """WCAG relative luminance of «#rrggbb», written apart from the child's own."""
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
              for v in (int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


@pytest.mark.parametrize("grey", range(0, 256, 5))
def test_the_ink_is_always_the_one_with_the_larger_contrast(child, grey):
    """No threshold: for every body grey the chosen ink is never the worse of the two."""
    body = "#{0:02x}{0:02x}{0:02x}".format(grey)

    def contrast(ink):
        high, low = sorted((_luminance(body), _luminance(ink)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    chosen = child["_marking_ink"]({"color_hex": body})
    other = "#c8c8c0" if chosen == "#202020" else "#202020"
    assert contrast(chosen) >= contrast(other)


def test_the_child_declares_the_reconstruction_only_when_the_matching_does(child):
    field = child["PART_RECONSTRUCTED_FIELD"]
    assert field == preview_3d_vtk.PART_RECONSTRUCTED_FIELD
    assert child["_component_declarations"]({"model_match": RECONSTRUCTED})[field] is True
    for match in ({"status": "unresolved"}, {"status": "unresolved", "reconstructed_shape": 1}, None):
        assert field not in child["_component_declarations"]({"model_match": match})


def test_the_viewer_reads_the_declaration_as_a_bool_or_nothing():
    field = preview_3d_vtk.PART_RECONSTRUCTED_FIELD
    assert preview_3d_vtk._part_info({field: True})["reconstructed"] is True
    assert preview_3d_vtk._part_info({field: "true"})["reconstructed"] is False
    assert preview_3d_vtk._part_info({})["reconstructed"] is False


# ── who typed the marking: the two editors ──────────────────────────────

def test_a_marking_typed_in_the_component_editor_is_the_users(qapp):
    from kicadgen.gui.component_editor_dialog import ComponentEditorDialog
    from kicadgen.services.datasheet_extractor import COMPONENT_KINDS
    rows = [dict(name=name, kind="module", x_mm=0.0, y_mm=0.0, length_mm=20.0, width_mm=15.0,
                 height_mm=2.0, rotation_deg=0.0, color_hex="#d0d0d0", marking="MOD-4?",
                 marking_confidence="low") for name in ("U1", "U2")]
    editor = ComponentEditorDialog(rows, COMPONENT_KINDS)
    editor.table.cellWidget(0, 9).setText("MOD-42")
    typed, untouched = editor.components()
    assert typed["marking"] == "MOD-42" and typed["_marking_source"] == "user"
    assert "marking_confidence" not in typed
    # Negative: a plain «Applica» leaves the reading and its rating as they were.
    assert untouched["marking_confidence"] == "low" and "_marking_source" not in untouched


def test_the_marking_readers_leave_the_users_text_alone():
    """Positive and negative on the same two agreeing readings (review round 2, finding 4)."""
    from kicadgen.services.photo_crop_reading import _choose_marking
    readings = ({"marking": "READ-1"}, {"marking": "READ-1"})
    typed = _typed(dict(marking="MOD-42"))
    read = dict(marking="MOD-42")
    _choose_marking(typed, *readings)
    _choose_marking(read, *readings)
    assert typed["marking"] == "MOD-42" and typed["_marking_source"] == "user"
    assert read["marking"] == "READ-1" and read["_marking_source"] == "crop_reading_agreed"


def test_copying_a_format_carries_the_declared_shield():
    from kicadgen.gui.component_state import set_shield_declared
    from kicadgen.services.component_format import copy_format, paste_format
    source = dict(kind="module", length_mm=20.0, width_mm=15.0, height_mm=3.0)
    set_shield_declared(source, "present")
    target = dict(kind="module", length_mm=10.0, width_mm=8.0, height_mm=2.0, x_mm=5.0, y_mm=1.0)
    pasted = paste_format(target, copy_format(source))
    pasted = target if pasted is None else pasted
    assert pasted["shield"] == "present" and pasted["_shield_source"] == "user"
    # Negative: a source with no declaration leaves none on the target.
    undeclared = dict(target, shield="absent", _shield_source="user")
    pasted = paste_format(undeclared, copy_format(dict(source, shield=None, _shield_source=None)))
    pasted = undeclared if pasted is None else pasted
    assert not pasted.get("shield") and not pasted.get("_shield_source")


# ── window ──────────────────────────────────────────────────────────────

NOTE = "Forma ricostruita dalla foto"


def test_a_reconstructed_body_is_explained_and_never_counted_as_magenta(window, viewer):  # noqa: F811
    window._set_photo_components([_component("U1", "unresolved"), _component("U2", "unresolved")])
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY, 1: BODY},
           provenance={0: {"model_status": "unresolved", "reconstructed": True},
                       1: {"model_status": "unresolved"}})
    assert window._magenta_cause(0) is None
    assert window._magenta_reason_text(0).startswith(NOTE)
    assert "misurat" not in window._magenta_reason_text(0)
    assert "Altezza stimata" not in window._magenta_reason_text(0)
    # Negative twin: the same status without the declaration is the magenta body.
    assert window._magenta_cause(1) == window.MAGENTA_NO_MODEL
    assert window._magenta_reason_text(1).startswith("Corpo magenta")
    text = window.label_3d_magenta_notice.text()
    assert "Corpi disegnati in magenta: 1." in text
    assert "forma ricostruita dalla foto, senza modello della libreria KiCad: 1 " in text


def test_the_note_says_when_the_project_calls_the_height_an_estimate(window, viewer):  # noqa: F811
    window._set_photo_components([_component("U1", "unresolved"), _component("U2", "unresolved")])
    _scene(window, viewer, {0: BODY, 1: BODY},
           provenance={0: {"model_status": "unresolved", "reconstructed": True,
                           "height_estimated": True},
                       1: {"model_status": "unresolved", "reconstructed": True,
                           "height_estimated": False}})
    assert window._magenta_reason_text(0).endswith("Altezza stimata.")
    assert "Altezza stimata" not in window._magenta_reason_text(1)


def test_a_reconstructed_body_whose_chosen_model_failed_to_import_is_magenta(window, viewer):  # noqa: F811
    """The viewer's own declaration of a failed import wins: that body IS drawn magenta."""
    window._set_photo_components([_component("U1", "unresolved")])
    _scene(window, viewer, {0: BODY},
           provenance={0: {"model_status": "unresolved", "reconstructed": True,
                           "model_import_failed": True}})
    assert window._magenta_cause(0) == window.MAGENTA_IMPORT_FAILED
    assert window._magenta_reason_text(0).startswith("Corpo magenta")


def test_reconstructed_bodies_alone_show_the_notice_without_naming_magenta(window, viewer):  # noqa: F811
    window._set_photo_components([_component("U1", "unresolved")])
    notice = window.label_3d_magenta_notice
    _scene(window, viewer, {0: BODY},
           provenance={0: {"model_status": "unresolved", "reconstructed": True}})
    assert not notice.isHidden()
    # No magenta named, and the remedy is the maker's STEP file, not «another» candidate.
    assert "magenta" not in notice.text() and "sceglierne un altro" not in notice.text()
    assert "«Scegli file STEP…»" in notice.text()
    # A library model chosen for it: nothing reconstructed is left on screen.
    _scene(window, viewer, {0: BODY},
           provenance={0: {"model_status": "auto_matched", "source": "kicad_library",
                           "reconstructed": True}})
    assert notice.isHidden() and window._magenta_reason_text(0) == ""


def test_an_older_preview_file_is_never_read_as_reconstructed_from_the_rows(window, viewer):  # noqa: F811
    """The scene of a file without the fields drew that body magenta: the note says so."""
    row = _component("U1", "unresolved")
    row["model_match"]["reconstructed_shape"] = True
    window._set_photo_components([row])
    _scene(window, viewer, {0: BODY})
    assert window._magenta_cause(0) == window.MAGENTA_NO_MODEL


def test_the_note_follows_the_language(window, viewer):  # noqa: F811
    window._set_photo_components([_component("U1", "unresolved")])
    _scene(window, viewer, {0: BODY},
           provenance={0: {"model_status": "unresolved", "reconstructed": True}})
    window._on_language_changed(window.language_combo.findData("en"))
    assert window._magenta_reason_text(0).startswith("Shape reconstructed from the photo")
    assert "reconstructed from the photo" in window.label_3d_magenta_notice.text()
