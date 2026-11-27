"""@brief A mounted component keeps one identity from its row to the 3D preview.

Contract under test:

- `gui.component_state.ensure_component_uids` is the one place a uid is born:
  a row without one gets it, a row with one keeps it through every edit, a
  copy gets another one;
- the hand editor carries the uid with the row and gives a new body a new one;
- «copia formato» never moves an identity from one body to another;
- a re-analysed body is a new body (an AI answer cannot supply a uid), unless
  the saved choices find it again unchanged on the same photo
  (`services.model_choices.restore_choices`), the one match that carries it;
- the uid and the declared provenance of the height travel in the FreeCAD
  payload and into the preview part, under field names the three modules
  (payload writer, FreeCAD child, viewer) share.

Each rule has a case it must accept and one it must refuse. No test launches
FreeCAD: the child's two pure functions are read from its source.
"""
import ast
import os
import re
from copy import deepcopy
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from kicadgen.cad3d import step_generator
from kicadgen.generators.castellated_module import ComponentBox
from kicadgen.gui.component_state import (
    COMPONENT_UID_KEY, COMPONENT_UID_PATTERN, component_box_provenance, component_uid,
    declared_height_estimated, ensure_component_uids, height_is_estimated, new_component_uid,
    valid_component_uid, with_component_uids,
)
from kicadgen.services.component_format import copy_format, paste_format
from kicadgen.services.model_choices import restore_choices, save_choices


def _row(**extra):
    """@brief One photo component row as the table stores it."""
    row = dict(name="chip_R_1", kind="resistor", _detected_kind="resistor", package="0603",
               x_mm=1.0, y_mm=2.0, length_mm=1.6, width_mm=0.8, height_mm=0.5,
               rotation_deg=90.0, bbox_basis="body")
    row.update(extra)
    return row


# -- the uid is born once ------------------------------------------------------

def test_a_row_without_uid_gets_one_and_keeps_it():
    rows = [_row(), _row(name="chip_C_2", x_mm=5.0)]
    assert ensure_component_uids(rows) is rows
    first = [component_uid(row) for row in rows]
    assert all(first) and first[0] != first[1]
    # Idempotent, and blind to every edit of the row.
    rows[0].update(name="U7", kind="ic", x_mm=9.0, length_mm=4.0, height_mm=2.0,
                   rotation_deg=45.0, model_selection={"status": "confirmed", "path": "a.step"})
    ensure_component_uids(rows)
    assert [component_uid(row) for row in rows] == first


def test_the_uid_says_nothing_about_the_row():
    """Two rows equal in every field get different uids, and the same row
    built twice gets two: nothing of the row is encoded in the token."""
    twins = ensure_component_uids([_row(), _row()])
    again = ensure_component_uids([_row()])
    uids = {component_uid(row) for row in twins + again}
    assert len(uids) == 3
    assert all(len(uid) == 32 and int(uid, 16) >= 0 for uid in uids)
    assert not any(text in uid for uid in uids for text in ("chip", "0603", "resistor"))


@pytest.mark.parametrize("damaged", [None, "", "   ", 7, True, ["a"], {"uid": "x"}])
def test_a_value_that_is_no_identity_is_replaced(damaged):
    rows = ensure_component_uids([_row(**{COMPONENT_UID_KEY: damaged})])
    assert isinstance(rows[0][COMPONENT_UID_KEY], str) and len(rows[0][COMPONENT_UID_KEY]) == 32


def test_a_copy_of_a_row_gets_its_own_uid_and_the_original_keeps_its():
    original = ensure_component_uids([_row()])[0]
    kept = component_uid(original)
    duplicate = deepcopy(original)
    rows = ensure_component_uids([original, duplicate, _row(name="other")])
    uids = [component_uid(row) for row in rows]
    assert uids[0] == kept and uids[1] != kept and len(set(uids)) == 3
    # Negative: two different valid uids are both kept as they are.
    assert [component_uid(row) for row in ensure_component_uids(rows)] == uids


def test_entries_that_are_not_rows_are_left_alone():
    rows = [_row(), "noise", None]
    ensure_component_uids(rows)
    assert rows[1:] == ["noise", None] and component_uid(rows[0])
    assert component_uid("noise") == "" and component_uid(None) == ""
    assert ensure_component_uids([]) == [] and ensure_component_uids(None) is None


def test_new_uids_do_not_repeat():
    assert len({new_component_uid() for _ in range(200)}) == 200


@pytest.mark.parametrize("malformed", [
    "ab12", "A" * 32, "0123456789ABCDEF0123456789abcdef", " " + "a" * 31,
    "a" * 31 + "\n", "a" * 33, "g" * 32, "a" * 10_000,
], ids=["short", "upper", "mixed-case", "padded", "newline", "too-long", "not-hex", "huge"])
def test_a_uid_has_one_form_and_any_other_is_absent(malformed):
    """L9: a uid is accepted only in the form the generator issues (32
    lowercase hexadecimal digits). Positive: every generated uid. Negative: a
    value of any other shape is read as NO uid -- never trimmed or repaired
    -- and a row carrying it is given a fresh one."""
    assert all(valid_component_uid(new_component_uid()) for _ in range(20))
    assert re.fullmatch(COMPONENT_UID_PATTERN, new_component_uid())
    assert valid_component_uid(malformed) == ""
    row = _row(**{COMPONENT_UID_KEY: malformed})
    assert component_uid(row) == ""
    assert component_box_provenance(row)["uid"] == ""
    assert valid_component_uid(ensure_component_uids([row])[0][COMPONENT_UID_KEY])


def test_the_same_row_object_listed_twice_keeps_one_identity():
    """L8: one dict at two positions is ONE row, not a row and its copy: it
    keeps its uid (no second identity overwrites the first). Negative: two
    distinct dicts with the same uid are a row and its copy, and the copy
    gets a new uid."""
    row = ensure_component_uids([_row()])[0]
    kept = component_uid(row)
    ensure_component_uids([row, row])
    assert component_uid(row) == kept
    fresh = _row()
    ensure_component_uids([fresh, fresh])
    assert valid_component_uid(fresh[COMPONENT_UID_KEY])
    copy = dict(row)
    ensure_component_uids([row, copy])
    assert component_uid(row) == kept and component_uid(copy) not in ("", kept)


def test_with_component_uids_leaves_the_rows_it_was_given_untouched():
    """The non-mutating form, for rows the caller does not own (the result
    of an analysis, the rows a dialog emitted): the input list and its dicts
    are not changed, the result is new dicts carrying uids by the same rule
    (own uid kept, copies and malformed values replaced)."""
    owned = ensure_component_uids([_row(name="kept")])[0]
    given = [_row(), owned, dict(owned), _row(**{COMPONENT_UID_KEY: "ab12"}), "noise"]
    snapshot = deepcopy(given)
    result = with_component_uids(given)
    assert given == snapshot
    assert all(result[i] is not given[i] for i in range(4)) and result[4] == "noise"
    uids = [component_uid(row) for row in result[:4]]
    assert all(uids) and len(set(uids)) == 4 and uids[1] == component_uid(owned)
    # Every other field is carried as it was.
    assert {k: v for k, v in result[0].items() if k != COMPONENT_UID_KEY} == given[0]
    # The same object listed twice becomes two rows, never one object twice.
    twice = with_component_uids([owned, owned])
    assert twice[0] is not twice[1] and component_uid(twice[0]) != component_uid(twice[1])
    assert with_component_uids(None) == []
    # Negative: the in-place form does change its argument.
    bare = _row()
    ensure_component_uids([bare])
    assert component_uid(bare)


# -- what a row hands to its CAD box -------------------------------------------

@pytest.mark.parametrize("fields, estimated, source", [
    (dict(_height_source="user", _height_estimated=False), False, "user"),
    (dict(_height_source="datasheet"), False, "datasheet"),
    (dict(_height_source="estimated_placeholder_not_measured"), True,
     "estimated_placeholder_not_measured"),
    # The declared flag wins over the source keyword.
    (dict(_height_source="user", _height_estimated=True), True, "user"),
    # The older spelling of the source is read by the SAME helper as the
    # current one (`declared_height_source`, L6), so it implies the same
    # verdict: an estimate when it is no measured source...
    (dict(height_source="ai_estimate"), True, "ai_estimate"),
    # ...and a reading when it is one. (Before L6 the old spelling was
    # carried as the source but stated nothing, so a row could show a
    # source without the verdict that source implies.)
    (dict(height_source="datasheet"), False, "datasheet"),
    # The current spelling wins when both are declared.
    (dict(_height_source="user", height_source="ai_estimate"), False, "user"),
    # A non-string current spelling is «not told»: the old one is consulted.
    (dict(_height_source=7, height_source="measured"), False, "measured"),
    # A height with no provenance: nothing is said, in either direction.
    (dict(), None, ""),
    (dict(_height_source=7, _height_estimated="yes"), None, ""),
    (dict(_height_source=["user"], height_source=3.0), None, ""),
], ids=["user", "datasheet", "placeholder", "flag-wins", "old-spelling",
        "old-spelling-measured", "current-wins", "non-string-current", "undeclared",
        "wrong-types", "both-wrong-types"])
def test_height_provenance_is_the_rows_own_declaration(fields, estimated, source):
    row = ensure_component_uids([_row(**fields)])[0]
    assert component_box_provenance(row) == {
        "uid": component_uid(row), "height_source": source, "height_estimated": estimated}
    # The editors' mark stays what it was: only a declared estimate is flagged.
    assert height_is_estimated(row) is (estimated is True)


def test_a_row_without_a_height_is_an_estimate_whatever_is_drawn():
    row = _row()
    del row["height_mm"]
    assert declared_height_estimated(row) is True and height_is_estimated(row) is True
    assert component_box_provenance(row)["uid"] == ""


def test_the_cad_box_takes_the_declaration_and_defaults_to_none():
    row = ensure_component_uids([_row(_height_source="user")])[0]
    box = ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5, **component_box_provenance(row))
    assert (box.uid, box.height_source, box.height_estimated) == (
        component_uid(row), "user", False)
    bare = ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5)
    assert (bare.uid, bare.height_source, bare.height_estimated) == ("", "", None)


# -- the hand editor -----------------------------------------------------------

@pytest.fixture
def editor(qapp):
    pytest.importorskip("PyQt6")
    from kicadgen.gui.component_editor_dialog import ComponentEditorDialog
    from kicadgen.services.datasheet_extractor import COMPONENT_KINDS
    rows = ensure_component_uids([_row(), _row(name="chip_C_2", x_mm=5.0, kind="capacitor"),
                                  _row(name="U1", x_mm=8.0, kind="ic")])
    dialog = ComponentEditorDialog(rows, COMPONENT_KINDS)
    yield dialog, [component_uid(row) for row in rows]
    dialog.deleteLater()


def test_every_edit_of_a_row_keeps_its_uid(editor):
    dialog, uids = editor
    dialog.table.cellWidget(0, 0).setText("R_power")            # name
    kind = dialog.table.cellWidget(0, 1)
    kind.setCurrentIndex(kind.findData("ic"))                   # type
    dialog.table.cellWidget(0, 2).setValue(3.0)                 # X
    dialog.table.cellWidget(1, 4).setValue(8.0)                 # length
    dialog.table.cellWidget(1, 6).setValue(2.5)                 # height
    rotation = dialog.table.cellWidget(2, 7)
    rotation.setCurrentIndex(rotation.findData(180.0))          # rotation
    edited = dialog.components()
    assert [component_uid(row) for row in edited] == uids
    # The edits did happen: the uid is not kept by an unchanged row.
    assert edited[0]["name"] == "R_power" and edited[0]["kind"] == "ic"
    assert edited[1]["length_mm"] == 8.0 and edited[2]["rotation_deg"] == 180.0


def test_a_removed_row_takes_its_uid_away_and_a_new_body_gets_a_new_one(editor):
    dialog, uids = editor
    dialog.table.setCurrentCell(0, 0)
    dialog._remove_selected()
    dialog._add_new_row()
    dialog._add_new_row()
    result = [component_uid(row) for row in dialog.components()]
    assert result[:2] == uids[1:]
    assert all(result[2:]) and result[2] != result[3]
    assert not set(result[2:]) & set(uids)
    # The table's single entry point leaves all of them as they are.
    rows = dialog.components()
    assert [component_uid(row) for row in ensure_component_uids(rows)] == result


# -- «copia formato» -------------------------------------------------------------

def test_a_pasted_format_changes_the_body_not_whose_body_it_is():
    source, target = ensure_component_uids([_row(length_mm=3.0, height_mm=1.2),
                                            _row(name="chip_R_9", x_mm=7.0)])
    pasted = paste_format(target, copy_format(source))
    assert pasted["length_mm"] == 3.0 and pasted["height_mm"] == 1.2
    assert component_uid(pasted) == component_uid(target) != component_uid(source)
    assert COMPONENT_UID_KEY not in copy_format(source)


# -- a new analysis --------------------------------------------------------------

@pytest.mark.parametrize("trusted", [False, True])
def test_an_analysis_answer_cannot_supply_a_uid(trusted):
    """A re-analysed body arrives without identity, whoever built the entry:
    the normaliser copies declared fields only, and the uid is not one."""
    from kicadgen.services.datasheet_extractor import _components_3d
    entry = _row(**{COMPONENT_UID_KEY: "0" * 32})
    normalised = _components_3d([entry], trusted=trusted)
    assert normalised and COMPONENT_UID_KEY not in normalised[0]


def test_the_saved_choices_give_an_unchanged_body_its_uid_back(tmp_path):
    saved = ensure_component_uids([_row(), _row(name="chip_C_2", x_mm=5.0)])
    save_choices(tmp_path, b"photo", saved)
    fresh = [_row(name="chip_C_9", x_mm=5.0), _row(name="chip_R_4")]    # other order, other names
    restored = restore_choices(tmp_path, b"photo", fresh)
    assert [component_uid(row) for row in restored] == [component_uid(saved[1]),
                                                        component_uid(saved[0])]
    # The input is not touched; no explicit model choice was needed.
    assert all(COMPONENT_UID_KEY not in row for row in fresh)
    assert all("model_selection" not in row for row in restored)


@pytest.mark.parametrize("change, photo", [
    (dict(x_mm=1.25), b"photo"),            # moved
    (dict(length_mm=2.0), b"photo"),        # resized
    (dict(rotation_deg=0.0), b"photo"),     # turned
    (dict(package="0805"), b"photo"),       # another package
    (dict(), b"another photo"),             # same geometry on another photo
], ids=["moved", "resized", "turned", "repackaged", "other-photo"])
def test_a_body_the_match_does_not_find_is_a_new_body(tmp_path, change, photo):
    save_choices(tmp_path, b"photo", ensure_component_uids([_row()]))
    restored = restore_choices(tmp_path, photo, [_row(**change)])
    assert component_uid(restored[0]) == ""


def test_bodies_of_identical_geometry_do_not_share_or_swap_an_identity(tmp_path):
    save_choices(tmp_path, b"photo", ensure_component_uids([_row()]))
    restored = restore_choices(tmp_path, b"photo", [_row(), _row()])
    assert [component_uid(row) for row in restored] == ["", ""]


def test_a_row_that_has_an_identity_keeps_it_and_none_is_given_twice(tmp_path):
    saved = ensure_component_uids([_row()])
    save_choices(tmp_path, b"photo", saved)
    own = ensure_component_uids([_row()])
    assert component_uid(restore_choices(tmp_path, b"photo", own)[0]) == component_uid(own[0])
    # The saved uid already belongs to another current row: not handed out again.
    holder = _row(name="elsewhere", x_mm=9.0, **{COMPONENT_UID_KEY: component_uid(saved[0])})
    restored = restore_choices(tmp_path, b"photo", [holder, _row()])
    assert [component_uid(row) for row in restored] == [component_uid(saved[0]), ""]


def test_choices_saved_before_uids_existed_restore_none(tmp_path):
    save_choices(tmp_path, b"photo", [_row()])
    assert component_uid(restore_choices(tmp_path, b"photo", [_row()])[0]) == ""


# -- the FreeCAD payload ---------------------------------------------------------

def _payload(box):
    payloads, _notes, _height_notes = step_generator.component_payloads([box], 20.0, 10.0, 0.0)
    return payloads[0]


#: A uid as the program issues it (`new_component_uid`).
_UID = new_component_uid()


def test_the_payload_carries_the_uid_and_the_declared_provenance():
    box = ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5, uid=_UID, height_source="user",
                       height_estimated=False)
    payload = _payload(box)
    assert payload[step_generator.PAYLOAD_UID_FIELD] == _UID
    assert payload[step_generator.PAYLOAD_HEIGHT_PROVENANCE_FIELD] == {
        "estimated": False, "source": "user"}
    assert payload["source_row"] == 0


def test_a_box_that_declares_nothing_adds_nothing_to_the_payload():
    payload = _payload(ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5))
    assert step_generator.PAYLOAD_UID_FIELD not in payload
    assert step_generator.PAYLOAD_HEIGHT_PROVENANCE_FIELD not in payload


@pytest.mark.parametrize("malformed", ["ab12", _UID.upper(), " " + _UID, _UID + "0", 7])
def test_a_malformed_uid_never_reaches_the_payload(malformed):
    """L9 on the payload writer: a box whose uid has another form is a body
    without identity; the provenance it declares still travels."""
    payload = _payload(ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5, uid=malformed,
                                    height_source="user", height_estimated=False))
    assert step_generator.PAYLOAD_UID_FIELD not in payload
    assert payload[step_generator.PAYLOAD_HEIGHT_PROVENANCE_FIELD]["source"] == "user"


def test_the_provenance_never_feeds_the_model_matching():
    """`kicad_models.declared_height` reads `height_source` from the payload
    as its own input: the provenance sent for the viewer must not become it,
    with or without a declaration."""
    from kicadgen.cad3d.kicad_models import declared_height
    for box in (ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5),
                ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5, uid=_UID, height_source="user",
                             height_estimated=False)):
        payload = _payload(box)
        assert "height_source" not in payload and "_height_source" not in payload
        assert declared_height(payload) is None


# -- the FreeCAD child and the viewer agree on the names -------------------------

def _child_namespace():
    """@brief The child's field constants and its two pure declaration helpers.

    @return A namespace built from the SOURCE of `freecad_build_body.py`,
        which cannot be imported outside FreeCAD: its string constants and
        the functions `_component_identity` and `_component_declarations`.
    """
    source = (Path(step_generator.__file__).with_name("freecad_build_body.py")
              .read_text(encoding="utf-8"))
    tree = ast.parse(source)
    wanted = [node for node in tree.body
              if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                  and isinstance(node.value.value, str))
              or (isinstance(node, ast.FunctionDef)
                  and node.name in ("_component_identity", "_component_declarations"))]
    namespace = {}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), "freecad_build_body", "exec"),
         namespace)
    return namespace, source


def test_the_three_modules_share_the_field_names():
    from kicadgen.gui import preview_3d_vtk
    child, _source = _child_namespace()
    assert child["PAYLOAD_UID_FIELD"] == step_generator.PAYLOAD_UID_FIELD
    assert (child["PAYLOAD_HEIGHT_PROVENANCE_FIELD"]
            == step_generator.PAYLOAD_HEIGHT_PROVENANCE_FIELD)
    for name in ("PART_UID_FIELD", "PART_HEIGHT_ESTIMATED_FIELD", "PART_HEIGHT_SOURCE_FIELD",
                 "PART_MODEL_STATUS_FIELD"):
        assert child[name] == getattr(preview_3d_vtk, name)
    # What the parent reads back from the preview to decide the STEP header's
    # estimate line (L5) is what the child writes.
    assert child["PART_HEIGHT_ESTIMATED_FIELD"] == (
        step_generator.PREVIEW_PART_HEIGHT_ESTIMATED_FIELD)
    assert child["PART_SOURCE_FIELD"] == step_generator.PREVIEW_PART_SOURCE_FIELD
    assert child["PART_SOURCE_APPROXIMATION"] == step_generator.PREVIEW_SOURCE_APPROXIMATION
    # The one form of a uid, repeated by the child that cannot import it.
    assert child["COMPONENT_UID_PATTERN"] == COMPONENT_UID_PATTERN


def test_the_child_writes_the_declarations_on_solids_and_the_uid_on_the_marking():
    """The two pure helpers on a payload built by the REAL payload writer.
    That the shape loop writes them on every solid and the identity on the
    marking is proved by executing the child's own loop:
    tests/test_terminal_render_contract.py,
    `test_the_child_writes_identity_and_provenance_on_every_solid_of_a_component`."""
    child, _source = _child_namespace()
    box = ComponentBox(1.0, 2.0, 1.6, 0.8, 0.5, uid=_UID,
                       height_source="estimated_placeholder_not_measured",
                       height_estimated=True)
    payload = dict(_payload(box), model_match={"status": "unresolved"})
    assert child["_component_declarations"](payload) == {
        "uid": _UID, "height_estimated": True,
        "height_source": "estimated_placeholder_not_measured", "model_status": "unresolved"}
    assert child["_component_identity"](payload) == {"uid": _UID}


@pytest.mark.parametrize("payload", [
    {},
    {"uid": "", "height_provenance": None, "model_match": None},
    {"uid": 7, "height_provenance": {"estimated": "yes", "source": 3},
     "model_match": {"status": ""}},
    {"height_provenance": {"estimated": None, "source": ""}, "model_match": "unresolved"},
    # L9: a uid of any other form than the generator's is absent.
    {"uid": "ab12"},
    {"uid": _UID.upper()},
    {"uid": _UID + "\n"},
], ids=["empty", "blank", "wrong-types", "undeclared", "short-uid", "upper-uid",
        "newline-uid"])
def test_the_child_writes_nothing_it_was_not_told(payload):
    child, _source = _child_namespace()
    assert child["_component_declarations"](payload) == {}
    assert child["_component_identity"](payload) == {}
