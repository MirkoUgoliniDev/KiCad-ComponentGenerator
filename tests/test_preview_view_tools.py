"""View tools of the STEP model viewer: projection, per-part visibility and
opacity, bounding box readout, declared provenance and default key bindings.

Every rule is checked on a case it must accept and on one it must refuse,
on both kinds of scene the viewer receives: the mesh written by FreeCAD
(photo board with a PCB, single part without one) and the parametric preview.

No test triggers a real VTK pick: the picker is replaced by a stand-in.
"""
import ast
import json
import math
import os
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pyvistaqt")

from kicadgen.cad3d.body_params import Body3DParams
from kicadgen.generators.pin_header import PinHeaderParams, pin_positions
from kicadgen.gui import preview_3d_vtk
from kicadgen.gui.component_state import new_component_uid
from kicadgen.gui.preview_3d_vtk import (
    PREVIEW_ROLES_FIELD,
    ROLE_BOARD,
    Z_REFERENCE_BOARD_TOP,
    Z_REFERENCE_SEATING_PLANE,
    Preview3DVtk,
    _part_key,
)

_BOX_TRIANGLES = [[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6], [0, 4, 5], [0, 5, 1],
                  [1, 5, 6], [1, 6, 2], [2, 6, 7], [2, 7, 3], [3, 7, 4], [3, 4, 0]]


def _box(name, bounds, **fields):
    """One preview-JSON part: an axis-aligned box (x0, x1, y0, y1, z0, z1)."""
    x0, x1, y0, y1, z0, z1 = bounds
    vertices = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]
    return dict(name=name, color="#808080", vertices=vertices, triangles=_BOX_TRIANGLES,
                **fields)


def _board_parts(*components):
    """A photo board: three PCB slabs 1.6 mm thick, declared as the board, and the components."""
    area = (0, 20, 0, 10)
    return [_box("Bottom_mask", (*area, 0.0, 0.02), role=ROLE_BOARD),
            _box("FR4_substrate", (*area, 0.02, 1.58), role=ROLE_BOARD),
            _box("Body", (*area, 1.58, 1.6), role=ROLE_BOARD), *components]


def _component(row, name, bounds, piece=0, **fields):
    """A component solid named as `freecad_build_body.py` names it.

    `name` is the component's own name, «<class>_<id>» as the inventory
    gives it («chip_C_4», «SOT_23_6_23»): the object is
    «Cmp<payload index>_<class>_<id>_<piece>», the payload index being the
    row here (no excluded component before it).
    """
    return _box(f"Cmp{row}_{name}_{piece}", bounds, source_row=row, component_index=row,
                **{"source": "approximation", **fields})


#: Three bodies of a board, by the name the inventory gave them.
_U1, _U1_BOX = "SOIC_8_0", (2, 6, 2, 6, 1.6, 2.6)
_R1, _R1_BOX = "chip_R_1", (10, 12, 4, 5, 1.6, 2.1)
_C1, _C1_BOX = "chip_C_2", (14, 15, 7, 9, 1.6, 2.4)


def _write(path, parts, roles=True):
    """Write a preview JSON as the FreeCAD child does, and give it a new file identity."""
    data = {"parts": parts, "step_colors_exported": True}
    if roles:
        data[PREVIEW_ROLES_FIELD] = True
    previous = path.stat().st_mtime_ns if path.exists() else None
    path.write_text(json.dumps(data), encoding="utf-8")
    if previous is not None and path.stat().st_mtime_ns <= previous:
        # Same content within one timestamp tick: still a regenerated file.
        os.utime(path, ns=(previous + 10 ** 9, previous + 10 ** 9))
    return path


@pytest.fixture
def view(qapp):
    viewer = Preview3DVtk()
    viewer.resize(400, 300)
    viewer.show()
    qapp.processEvents()
    yield viewer
    viewer.close()
    qapp.processEvents()


@pytest.fixture
def board(view, tmp_path):
    """Viewer showing a board with two components, rows 0 (U1) and 1 (R1)."""
    path = _write(tmp_path / "board.preview.json",
                  _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX)))
    view.render_mesh(path)
    return view, path


@pytest.fixture
def three(view, tmp_path):
    """Viewer showing a board with three components, rows 0 (U1), 1 (R1) and 2 (C1)."""
    path = _write(tmp_path / "three.preview.json", _board_parts(
        _component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX), _component(2, _C1, _C1_BOX)))
    view.render_mesh(path)
    return view, path


def _signals(signal):
    seen = []
    signal.connect(lambda *args: seen.append(args))
    return seen


def _display(view, point):
    """Display coordinates, px, of a world point with the current camera."""
    renderer = view.renderer
    renderer.SetWorldPoint(*point, 1.0)
    renderer.WorldToDisplay()
    return np.asarray(renderer.GetDisplayPoint()[:2], dtype=float)


def _on_screen(view, point):
    width, height = view.ren_win.GetSize()
    x, y = _display(view, point)
    return 0 <= x <= width and 0 <= y <= height


def _camera_frame(camera):
    """Focal point, unit vector towards the camera and unit screen-up vector."""
    focal = np.asarray(camera.GetFocalPoint(), dtype=float)
    towards = np.asarray(camera.GetPosition(), dtype=float) - focal
    towards /= np.linalg.norm(towards)
    # The camera's view-up need not be perpendicular to the view axis.
    up = np.asarray(camera.GetViewUp(), dtype=float)
    up = up - np.dot(up, towards) * towards
    return focal, towards, up / np.linalg.norm(up)


class _Picker:
    """Stand-in for vtkPropPicker: answers like VTK without touching OpenGL.

    VTK's picker skips a prop that is not pickable or not visible; the
    stand-in applies the same two flags to `candidates`, listed from the one
    nearest the camera. With `obey_flags` False it answers the first
    candidate whatever its flags, as a picker that ignored them would.
    """

    def __init__(self, candidates, obey_flags=True):
        self.candidates, self.obey_flags = list(candidates), obey_flags
        self.calls, self.actor = [], None

    def Pick(self, x, y, z, renderer):  # noqa: N802 - VTK name
        self.calls.append((x, y, renderer))
        self.actor = next((actor for actor in self.candidates if not self.obey_flags
                           or (actor.GetPickable() and actor.GetVisibility())), None)
        return 1 if self.actor is not None else 0

    def GetActor(self):  # noqa: N802 - VTK name
        return self.actor


def _use_picker(monkeypatch, picker):
    monkeypatch.setattr(Preview3DVtk, "_new_prop_picker", staticmethod(lambda: picker))


def _forbid_picker(monkeypatch):
    def reached():
        pytest.fail("the picker was reached")
    monkeypatch.setattr(Preview3DVtk, "_new_prop_picker", staticmethod(reached))


# ── Projection ───────────────────────────────────────────────────────

def test_the_viewer_starts_in_perspective(view):
    assert view.is_parallel_projection() is False
    assert not view.camera.GetParallelProjection()


def test_orthographic_keeps_the_size_of_what_lies_at_the_focal_distance(board):
    view, _path = board
    camera = view.camera
    focal, towards, up = _camera_frame(camera)
    side = np.cross(up, towards)
    in_plane = focal + 4.0 * side + 2.0 * up
    nearer = in_plane + 0.5 * camera.GetDistance() * towards
    before_plane, before_near = _display(view, in_plane), _display(view, nearer)

    view.set_parallel_projection(True)
    assert camera.GetParallelProjection()
    # In the focal plane nothing moves; a point nearer the camera loses its
    # perspective enlargement, which is what the projection change is.
    assert _display(view, in_plane) == pytest.approx(before_plane, abs=0.5)
    assert np.linalg.norm(_display(view, nearer) - before_near) > 5.0

    view.set_parallel_projection(False)
    assert not camera.GetParallelProjection()
    assert _display(view, in_plane) == pytest.approx(before_plane, abs=0.5)
    assert _display(view, nearer) == pytest.approx(before_near, abs=0.5)


def test_going_back_to_perspective_follows_an_orthographic_zoom(board):
    view, _path = board
    view.set_parallel_projection(True)
    camera = view.camera
    focal, _towards, up = _camera_frame(camera)
    point = focal + 3.0 * up
    # An orthographic zoom changes the scale and leaves the distance alone.
    camera.SetParallelScale(camera.GetParallelScale() / 2.0)
    zoomed = _display(view, point)
    distance, angle = camera.GetDistance(), camera.GetViewAngle()
    view.set_parallel_projection(False)
    assert _display(view, point) == pytest.approx(zoomed, abs=0.5)
    # The camera is still outside the model: only the distance changed.
    assert camera.GetDistance() == pytest.approx(distance / 2.0, rel=1e-6)
    assert camera.GetViewAngle() == pytest.approx(angle)


def _corners_in_front_of_the_camera(view):
    """Signed distance, mm, of the nearest model corner in front of the camera."""
    camera = view.camera
    position = np.asarray(camera.GetPosition(), dtype=float)
    forward = np.asarray(camera.GetDirectionOfProjection(), dtype=float)
    corners = [(x, y, z) for x in (0, 20) for y in (0, 10) for z in (0, 2.6)]
    return min(float(np.dot(np.asarray(corner) - position, forward)) for corner in corners)


def test_a_deep_orthographic_zoom_does_not_land_the_camera_inside_the_model(board):
    view, _path = board
    view.set_parallel_projection(True)
    camera = view.camera
    focal, _towards, up = _camera_frame(camera)
    angle = camera.GetViewAngle()
    # 0.02 mm across the view: the distance that scale stands for is far
    # inside the 20 x 10 mm board.
    camera.SetParallelScale(0.01)
    assert 0.01 / math.tan(math.radians(angle) / 2.0) < 1.0
    point = focal + 0.004 * up
    zoomed = _display(view, point)
    view.set_parallel_projection(False)
    assert _corners_in_front_of_the_camera(view) > 0.0
    # Preserved: the size at the focal plane. Given up: the view angle.
    assert _display(view, point) == pytest.approx(zoomed, abs=0.5)
    assert camera.GetViewAngle() < angle
    # The near plane does not cut the model open either.
    assert camera.GetClippingRange()[0] <= _corners_in_front_of_the_camera(view)


def test_the_projection_signal_fires_on_a_change_only(view):
    seen = _signals(view.projection_changed)
    view.set_parallel_projection(False)
    assert seen == []
    view.set_parallel_projection(True)
    view.set_parallel_projection(True)
    assert seen == [(True,)]


@pytest.mark.parametrize("orthographic", [True, False])
def test_the_projection_survives_views_fit_and_a_new_scene(board, tmp_path, orthographic):
    view, path = board
    view.camera_animation_ms = 0
    view.set_parallel_projection(orthographic)

    def holds():
        return (bool(view.camera.GetParallelProjection()) is orthographic
                and view.is_parallel_projection() is orthographic)

    for name in ("top", "front", "left", "iso"):
        view.animate_to_view(name)
        assert holds(), name
    view.view_direction((1, 1, 1))
    view.fit_view()
    assert holds()
    # Regeneration rewrites the file: the scene is rebuilt from scratch.
    _write(path, _board_parts(_component(0, _U1, (2, 7, 2, 6, 1.6, 3.0))))
    view.render_mesh(path)
    assert holds()
    view.clear_preview()
    view.render_params(PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5))
    assert holds()


def test_an_orthographic_fit_frames_the_model(board):
    view, _path = board
    view.set_parallel_projection(True)
    view.show_view("top")
    corners = ((0, 0, 1.6), (20, 10, 1.6))
    assert all(_on_screen(view, corner) for corner in corners)
    # Zoomed onto the middle of the board, its corners leave the window...
    view.camera.SetParallelScale(1.0)
    assert not any(_on_screen(view, corner) for corner in corners)
    # ...and the fit brings them back.
    view.fit_view()
    assert all(_on_screen(view, corner) for corner in corners)


def test_switching_projection_during_a_view_animation_reaches_the_requested_view(board):
    view, _path = board
    view.show_view("iso")
    now = [0.0]
    view._camera_clock = lambda: now[0]
    view.camera_animation_ms = 250
    view.animate_to_view("top")
    assert view.is_camera_animating()
    # Not yet there: the camera still looks at the model from the side.
    assert abs(view.camera.GetDirectionOfProjection()[2]) < 0.9
    view.set_parallel_projection(True)
    assert not view.is_camera_animating()
    assert view.camera.GetDirectionOfProjection() == pytest.approx((0.0, 0.0, -1.0), abs=1e-6)
    assert view.camera.GetParallelProjection()


# ── Part identity ────────────────────────────────────────────────────

def test_part_keys_are_rows_for_components_and_object_names_for_the_rest(board):
    view, _path = board
    assert view.part_keys() == ("Bottom_mask", "FR4_substrate", "Body", 0, 1)


def test_colour_pieces_and_solids_of_one_object_share_its_key():
    assert _part_key({"name": "Pin3_color7"}) == _part_key({"name": "Pin3"}) == "Pin3"
    assert _part_key({"name": "Cmp4_conn_J_1_1", "source_row": 9}) == 9
    assert _part_key({"name": "Cmp4_conn_J_1_mark", "source_row": 9}) == 9
    # No row and no name: nothing to address the part by.
    assert _part_key({"name": ""}) is None
    assert _part_key({}) is None


@pytest.mark.parametrize("key", [True, False, 1.0, 0.0, [1], (1,), {"row": 1}, None, b"Body"])
def test_only_an_int_or_a_str_is_a_part_key(board, key):
    view, _path = board
    seen = _signals(view.part_states_changed)
    # True == 1 and 1.0 == 1 in Python: neither may reach row 1; a list is
    # unhashable and must be «unknown», not an exception.
    assert view.set_part_visible(key, False) is False
    assert view.isolate_part(key) is False
    assert view.set_part_opacity(key, 0.5) is False
    assert view.is_part_visible(key) is False
    assert view.part_opacity(key) == 1.0
    assert view.part_bounds(key) is None and view.part_provenance(key) is None
    assert view.hidden_parts() == () and seen == []
    assert view.is_part_visible(1) is True and view.is_part_visible(0) is True
    # The same value as a real key works.
    assert view.set_part_visible(1, False) is True and view.hidden_parts() == (1,)


# ── Visibility ───────────────────────────────────────────────────────

def _actors(view, key):
    return view._part_actors[key]


def test_a_hidden_part_is_neither_drawn_nor_pickable_and_a_shown_one_is(board):
    view, _path = board
    seen = _signals(view.part_states_changed)
    assert view.set_part_visible(1, False) is True
    assert view.is_part_visible(1) is False and view.is_part_visible(0) is True
    assert view.hidden_parts() == (1,)
    hidden, shown = _actors(view, 1)[0], _actors(view, 0)[0]
    assert (hidden.GetVisibility(), hidden.GetPickable()) == (0, 0)
    assert (shown.GetVisibility(), shown.GetPickable()) == (1, 1)
    assert len(seen) == 1

    assert view.set_part_visible(1, True) is True
    assert (hidden.GetVisibility(), hidden.GetPickable()) == (1, 1)
    assert view.hidden_parts() == ()
    assert len(seen) == 2


def test_the_mouse_reaches_what_lies_behind_a_hidden_part(board, monkeypatch):
    view, _path = board
    front, behind = _actors(view, 0)[0], _actors(view, "Body")[0]
    picker = _Picker([front, behind])
    _use_picker(monkeypatch, picker)
    # The whole path: Qt point -> display point -> picker -> actor -> part.
    assert view.part_at(50, 40) == 0
    assert view._component_row_at_widget_point(50, 40) == 0
    ratio = float(view.devicePixelRatioF())
    x, y, renderer = picker.calls[-1]
    assert (x, y) == pytest.approx((50 * ratio, (view.height() - 40) * ratio))
    assert renderer is view.renderer

    view.set_part_visible(0, False)
    # A picker that obeys the actor flags, as VTK's does, now answers the
    # board behind the hidden body: no row there, but a part.
    assert view.part_at(50, 40) == "Body"
    assert view._component_row_at_widget_point(50, 40) is None
    view.set_part_visible(0, True)
    assert view.part_at(50, 40) == 0


def test_a_hidden_part_is_not_found_even_by_a_picker_that_ignores_its_flags(board, monkeypatch):
    view, _path = board
    hidden, shown = _actors(view, 1)[0], _actors(view, 0)[0]
    view.set_part_visible(1, False)
    _use_picker(monkeypatch, _Picker([hidden], obey_flags=False))
    assert view.part_at(50, 40) is None
    assert view._component_row_at_widget_point(50, 40) is None
    _use_picker(monkeypatch, _Picker([shown], obey_flags=False))
    assert view.part_at(50, 40) == 0
    assert view._component_row_at_widget_point(50, 40) == 0


def test_an_unknown_part_changes_nothing(board):
    view, _path = board
    seen = _signals(view.part_states_changed)
    assert view.set_part_visible(7, False) is False
    assert view.set_part_visible("Pin1", False) is False
    assert view.isolate_part(7) is False
    assert view.set_part_opacity(7, 0.3) is False
    assert view.hidden_parts() == () and seen == []
    assert view.is_part_visible(7) is False


def test_isolate_hides_every_other_part_and_show_all_brings_them_back(board):
    view, _path = board
    view.set_part_visible(1, False)
    seen = _signals(view.part_states_changed)
    assert view.isolate_part(1) is True
    assert view.hidden_parts() == ("Bottom_mask", "FR4_substrate", "Body", 0)
    assert view.is_part_visible(1) is True
    assert len(seen) == 1
    view.show_all_parts()
    assert view.hidden_parts() == ()
    assert all(actor.GetVisibility() and actor.GetPickable()
               for key in view.part_keys() for actor in _actors(view, key))
    assert len(seen) == 2
    view.show_all_parts()
    assert len(seen) == 2


# ── States across re-renders ─────────────────────────────────────────
#
# Two contracts. FALLBACK (the tests right below, on preview files that
# declare no uid, as every file written before the uid existed): a row is an
# index and the object name starts with the payload index, so the viewer
# keeps the states only while every component is unchanged, and drops them
# ALL -- never some -- as soon as one row was removed, inserted, replaced or
# rebuilt. BY IDENTITY (further down, on files whose components declare
# their uid): a state follows its component through any of those changes.

def _all_shown(view):
    return view.hidden_parts() == () and all(
        actor.GetVisibility() and actor.GetPickable()
        and actor.GetProperty().GetOpacity() == pytest.approx(1.0)
        for key in view.part_keys() for actor in _actors(view, key))


def test_states_stay_on_their_parts_through_an_unchanged_regeneration(three):
    view, path = three
    view.isolate_part(1)
    view.set_part_opacity(1, 0.4)
    seen = _signals(view.part_states_changed)
    # The model is generated again and nothing about the components changed;
    # the board became thicker downwards, which is no component.
    parts = _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX),
                         _component(2, _C1, _C1_BOX))
    parts[0] = _box("Bottom_mask", (0, 20, 0, 10, -0.4, 0.02), role=ROLE_BOARD)
    _write(path, parts)
    view.render_mesh(path)
    assert view.hidden_parts() == ("Bottom_mask", "FR4_substrate", "Body", 0, 2)
    assert all(not actor.GetVisibility() and not actor.GetPickable()
               for key in view.hidden_parts() for actor in _actors(view, key))
    assert view.part_opacity(1) == pytest.approx(0.4)
    assert _actors(view, 1)[0].GetProperty().GetOpacity() == pytest.approx(0.4)
    assert seen == []
    # A cleared preview drawn again is the same scene too: the states come
    # back. While nothing is on screen the readers report no state, and on
    # the redrawn scene they report them again; each of the two changes of
    # what the readers say is announced once (`part_states_changed`
    # contract: a cleared preview is another scene on screen).
    view.clear_preview()
    assert view.hidden_parts() == () and len(seen) == 1
    view.render_mesh(path)
    assert view.hidden_parts() == ("Bottom_mask", "FR4_substrate", "Body", 0, 2)
    assert len(seen) == 2


def test_deleting_an_earlier_row_drops_every_state(three):
    view, path = three
    view.isolate_part(2)
    assert view.hidden_parts() == ("Bottom_mask", "FR4_substrate", "Body", 0, 1)
    seen = _signals(view.part_states_changed)
    # U1 (row 0) deleted: R1 and C1 move up one row and FreeCAD renames them
    # «Cmp0_chip_R_1_0» and «Cmp1_chip_C_2_0».
    _write(path, _board_parts(_component(0, _R1, _R1_BOX), _component(1, _C1, _C1_BOX)))
    view.render_mesh(path)
    assert view.part_keys() == ("Bottom_mask", "FR4_substrate", "Body", 0, 1)
    # Not half an isolation: the board is back with the components.
    assert _all_shown(view)
    assert len(seen) == 1


def test_deleting_a_later_row_drops_every_state_too(three):
    view, path = three
    view.set_part_visible(0, False)
    view.set_part_visible("Body", False)
    seen = _signals(view.part_states_changed)
    # C1 (row 2) deleted: rows 0 and 1 keep their names, but the set of
    # components changed and the viewer cannot tell a deletion from the rest.
    _write(path, _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX)))
    view.render_mesh(path)
    assert _all_shown(view) and len(seen) == 1


def test_inserting_a_row_drops_every_state(three):
    view, path = three
    view.set_part_visible(1, False)
    view.set_part_opacity(2, 0.3)
    seen = _signals(view.part_states_changed)
    # A new body inserted as row 1: R1 and C1 move down one row.
    _write(path, _board_parts(
        _component(0, _U1, _U1_BOX), _component(1, "SOT_23_3_7", (7, 9, 7, 9, 1.6, 2.7)),
        _component(2, _R1, _R1_BOX), _component(3, _C1, _C1_BOX)))
    view.render_mesh(path)
    assert view.part_keys() == ("Bottom_mask", "FR4_substrate", "Body", 0, 1, 2, 3)
    assert _all_shown(view) and len(seen) == 1


def test_another_body_at_the_same_row_under_the_same_name_drops_every_state(three):
    view, path = three
    view.set_part_visible(1, False)
    view.set_part_visible("FR4_substrate", False)
    seen = _signals(view.part_states_changed)
    # A new analysis: row 1 is again a resistor numbered 1, so the object is
    # again «Cmp1_chip_R_1_0» -- but it is another body, elsewhere on the board.
    _write(path, _board_parts(_component(0, _U1, _U1_BOX),
                              _component(1, _R1, (3, 5, 7.5, 8.5, 1.6, 2.1)),
                              _component(2, _C1, _C1_BOX)))
    view.render_mesh(path)
    assert view.part_keys() == ("Bottom_mask", "FR4_substrate", "Body", 0, 1, 2)
    assert _all_shown(view) and len(seen) == 1


def test_a_component_given_one_more_solid_drops_every_state(three):
    view, path = three
    view.set_part_visible(2, False)
    seen = _signals(view.part_states_changed)
    _write(path, _board_parts(
        _component(0, _U1, _U1_BOX), _component(0, _U1, (3, 4, 3, 4, 2.6, 2.8), piece=1),
        _component(1, _R1, _R1_BOX), _component(2, _C1, _C1_BOX)))
    view.render_mesh(path)
    assert _all_shown(view) and len(seen) == 1


def test_a_dropped_state_does_not_come_back_with_its_part(three):
    view, path = three
    view.set_part_visible(2, False)
    _write(path, _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX)))
    view.render_mesh(path)
    assert view.hidden_parts() == ()
    _write(path, _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX),
                              _component(2, _C1, _C1_BOX)))
    view.render_mesh(path)
    assert view.is_part_visible(2) is True and _all_shown(view)


# By identity: the same boards, their components declaring a uid. The uids
# come from the program's own generator, so they have the one form a uid has
# (`component_state.COMPONENT_UID_PATTERN`); nothing below depends on what
# they contain.

_UID_U1, _UID_R1, _UID_C1, _UID_NEW = (new_component_uid() for _ in range(4))


def _identified(row, name, bounds, uid, **fields):
    """A component solid whose preview part declares the component's uid."""
    return _component(row, name, bounds, uid=uid, **fields)


@pytest.fixture
def identified(view, tmp_path):
    """Viewer showing a board with three identified components: U1, R1, C1 at rows 0, 1, 2."""
    path = _write(tmp_path / "identified.preview.json", _board_parts(
        _identified(0, _U1, _U1_BOX, _UID_U1), _identified(1, _R1, _R1_BOX, _UID_R1),
        _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    return view, path


def test_a_component_is_addressed_by_its_uid_and_a_named_part_has_none(identified):
    view, _path = identified
    assert [view.part_uid(row) for row in (0, 1, 2)] == [_UID_U1, _UID_R1, _UID_C1]
    assert view.part_key_for_uid(_UID_C1) == 2
    # Negative: a board slab, an unknown row, a uid nobody carries, a non-string.
    assert view.part_uid("Body") is None and view.part_uid(7) is None
    assert view.part_key_for_uid("nobody") is None and view.part_key_for_uid(2) is None


def test_a_file_without_uids_identifies_no_component(board):
    view, _path = board
    assert view.part_uid(0) is None and view.part_uid(1) is None
    assert view.part_key_for_uid("") is None and view.part_key_for_uid(None) is None


def test_deleting_an_earlier_row_keeps_the_states_on_the_same_bodies(identified):
    view, path = identified
    view.set_part_visible(1, False)
    view.set_part_opacity(2, 0.3)
    view.set_part_visible("FR4_substrate", False)
    seen = _signals(view.part_states_changed)
    # U1 (row 0) deleted: R1 and C1 move up one row and are renamed by FreeCAD.
    _write(path, _board_parts(_identified(0, _R1, _R1_BOX, _UID_R1),
                              _identified(1, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.hidden_parts() == ("FR4_substrate", 0)
    assert view.part_uid(0) == _UID_R1 and not _actors(view, 0)[0].GetVisibility()
    assert view.part_opacity(1) == pytest.approx(0.3)
    assert _actors(view, 1)[0].GetProperty().GetOpacity() == pytest.approx(0.3)
    # The rows of the states changed: listeners are told.
    assert len(seen) == 1


def test_deleting_a_body_drops_its_own_state_only(identified):
    view, path = identified
    view.set_part_visible(0, False)
    view.set_part_visible(2, False)
    _write(path, _board_parts(_identified(0, _U1, _U1_BOX, _UID_U1),
                              _identified(1, _R1, _R1_BOX, _UID_R1)))
    view.render_mesh(path)
    assert view.hidden_parts() == (0,)
    # The deleted body's state does not wait for whatever takes its row: a
    # new body at row 2 is another uid and starts shown.
    _write(path, _board_parts(_identified(0, _U1, _U1_BOX, _UID_U1),
                              _identified(1, _R1, _R1_BOX, _UID_R1),
                              _identified(2, _C1, _C1_BOX, _UID_NEW)))
    view.render_mesh(path)
    assert view.hidden_parts() == (0,) and view.is_part_visible(2) is True


def test_inserting_a_row_keeps_the_states_on_the_same_bodies(identified):
    view, path = identified
    view.set_part_visible(1, False)
    view.set_part_opacity(2, 0.3)
    # A new body inserted as row 1: R1 and C1 move down one row.
    _write(path, _board_parts(
        _identified(0, _U1, _U1_BOX, _UID_U1),
        _identified(1, "SOT_23_3_7", (7, 9, 7, 9, 1.6, 2.7), _UID_NEW),
        _identified(2, _R1, _R1_BOX, _UID_R1), _identified(3, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.hidden_parts() == (2,) and view.part_uid(2) == _UID_R1
    assert view.is_part_visible(1) is True and view.part_opacity(1) == pytest.approx(1.0)
    assert view.part_opacity(3) == pytest.approx(0.3)


def test_another_body_at_the_same_row_and_name_does_not_inherit_the_state(identified):
    view, path = identified
    view.set_part_visible(1, False)
    view.set_part_visible(0, False)
    seen = _signals(view.part_states_changed)
    # A new analysis: row 1 is again «chip_R_1», same object name, same
    # place even -- but it is another body, which its new uid says.
    _write(path, _board_parts(_identified(0, _U1, _U1_BOX, _UID_U1),
                              _identified(1, _R1, _R1_BOX, _UID_NEW),
                              _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.hidden_parts() == (0,) and view.is_part_visible(1) is True
    assert len(seen) == 1


def test_the_same_uid_resized_moved_and_renamed_keeps_its_state(identified):
    view, path = identified
    view.set_part_visible(1, False)
    view.set_part_opacity(0, 0.5)
    seen = _signals(view.part_states_changed)
    # R1 edited: another size and place, another name, one more solid (a
    # library model took the place of the box). U1 untouched.
    _write(path, _board_parts(
        _identified(0, _U1, _U1_BOX, _UID_U1),
        _identified(1, "SOT_23_3_7", (3, 6, 7, 8.5, 1.6, 2.9), _UID_R1),
        _identified(1, "SOT_23_3_7", (3, 4, 7, 7.5, 2.9, 3.0), _UID_R1, piece=1),
        _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.hidden_parts() == (1,)
    assert all(not actor.GetVisibility() and not actor.GetPickable()
               for actor in _actors(view, 1))
    assert view.part_opacity(0) == pytest.approx(0.5)
    assert seen == []


@pytest.mark.parametrize("second", [
    # One row declares nothing: the scene is not identified.
    lambda: _component(1, _R1, _R1_BOX),
    # Two rows claim one uid: no row can be told from the other.
    lambda: _identified(1, _R1, _R1_BOX, _UID_U1),
], ids=["missing", "shared"])
def test_a_scene_that_does_not_identify_every_component_falls_back(view, tmp_path, second):
    path = _write(tmp_path / "partial.preview.json", _board_parts(
        _identified(0, _U1, _U1_BOX, _UID_U1), second(), _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.part_uid(0) is None and view.part_key_for_uid(_UID_U1) is None
    view.set_part_visible(2, False)
    # Unchanged: kept, as the fallback keeps it.
    _write(path, _board_parts(
        _identified(0, _U1, _U1_BOX, _UID_U1), second(), _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.hidden_parts() == (2,)
    # A row removed: every state dropped, never moved by the uids it has.
    _write(path, _board_parts(second(), _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert _all_shown(view)


def test_pieces_of_one_row_that_disagree_on_the_uid_identify_nothing(view, tmp_path):
    path = _write(tmp_path / "split.preview.json", _board_parts(
        _identified(0, _U1, _U1_BOX, _UID_U1),
        _identified(0, _U1, (3, 4, 3, 4, 2.6, 2.8), _UID_NEW, piece=1)))
    view.render_mesh(path)
    assert view.part_uid(0) is None


@pytest.mark.parametrize("malformed", [
    "f3a1",                     # a short token
    _UID_R1.upper(),            # the right digits in another case
    " " + _UID_R1,              # padded
    _UID_R1 + "0",              # one digit too many
    "g" * 32,                   # the right length, not hexadecimal
    7,                          # not a string
], ids=["short", "upper-case", "padded", "too-long", "not-hex", "number"])
def test_a_malformed_uid_is_an_absent_one(view, tmp_path, malformed):
    """Negative of the identity rules: a row whose part declares a uid in any
    form other than the one the program issues is a row WITHOUT identity --
    never trimmed or repaired -- so the scene identifies nothing and the
    states follow the all-or-nothing fallback. Positive counterpart, same
    edit with well-formed uids:
    `test_deleting_an_earlier_row_keeps_the_states_on_the_same_bodies`."""
    path = _write(tmp_path / "malformed.preview.json", _board_parts(
        _identified(0, _U1, _U1_BOX, _UID_U1), _identified(1, _R1, _R1_BOX, malformed),
        _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert [view.part_uid(row) for row in (0, 1, 2)] == [None, None, None]
    assert view.part_key_for_uid(_UID_U1) is None and view.part_key_for_uid(_UID_R1) is None
    view.set_part_visible(2, False)
    # U1 deleted: with identities C1's state would follow it to row 1; here
    # the rows cannot be followed, so every state is dropped.
    _write(path, _board_parts(_identified(0, _R1, _R1_BOX, malformed),
                              _identified(1, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert _all_shown(view)


def test_a_model_regenerated_with_uids_keeps_the_states_of_the_unchanged_old_file(three):
    """The first regeneration after uids exist: the old file identified
    nothing, so the fallback decides -- unchanged bodies keep their states --
    and from the next scene on the states follow the uids."""
    view, path = three
    view.set_part_visible(2, False)
    _write(path, _board_parts(_identified(0, _U1, _U1_BOX, _UID_U1),
                              _identified(1, _R1, _R1_BOX, _UID_R1),
                              _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.hidden_parts() == (2,)
    _write(path, _board_parts(_identified(0, _R1, _R1_BOX, _UID_R1),
                              _identified(1, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert view.hidden_parts() == (1,) and view.part_uid(1) == _UID_C1


def test_another_scene_owner_forgets_the_identities_the_states_belonged_to(identified):
    view, path = identified
    view.set_part_visible(1, False)
    view.set_scene_owner("another project")
    view.set_scene_owner(None)
    _write(path, _board_parts(_identified(0, _U1, _U1_BOX, _UID_U1),
                              _identified(1, _R1, _R1_BOX, _UID_R1),
                              _identified(2, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert _all_shown(view)


def test_another_mesh_file_starts_with_everything_shown(board, tmp_path):
    view, path = board
    view.set_part_visible(0, False)
    other = _write(tmp_path / "other.preview.json",
                   _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX)))
    view.render_mesh(other)
    # Another source never inherits a state, even with identical components.
    assert view.hidden_parts() == ()
    view.set_part_opacity(1, 0.5)
    # Back on the first file: its state was set aside per source (M1), not
    # consumed by the other file, and the other file's state stays its own.
    view.render_mesh(path)
    assert view.hidden_parts() == (0,) and view.part_opacity(1) == 1.0
    view.render_mesh(other)
    assert view.hidden_parts() == () and view.part_opacity(1) == pytest.approx(0.5)


def test_a_parametric_interlude_neither_consumes_nor_inherits_the_model_states(three):
    """M1: the window draws the parametric preview while the model is being
    regenerated. That scene is a source of its own: it starts with nothing
    hidden (the board slab «Body» and the parametric «Body» share a key, and
    still do not share a state), and the model regenerated unchanged comes
    back with ITS states -- the interlude did not rebind and drop them."""
    view, path = three
    view.set_part_visible(1, False)
    view.set_part_opacity(2, 0.3)
    params, body = PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5)
    view.render_params(params, body)
    assert view.hidden_parts() == () and view.part_opacity("Body") == 1.0
    view.set_part_visible("Body", False)
    _write(path, _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX),
                              _component(2, _C1, _C1_BOX)))
    view.render_mesh(path)
    assert view.hidden_parts() == (1,) and view.part_opacity(2) == pytest.approx(0.3)
    assert view.is_part_visible("Body") is True
    # And the reverse: the parametric preview gets its own state back.
    view.render_params(params, body)
    assert view.hidden_parts() == ("Body",)
    # Negative: another scene owner starts clean for EVERY source, the one
    # set aside included.
    view.set_scene_owner("another project")
    view.set_scene_owner(None)
    _write(path, _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX),
                              _component(2, _C1, _C1_BOX)))
    view.render_mesh(path)
    assert _all_shown(view)


def test_the_states_set_aside_are_bounded_oldest_first(view, tmp_path):
    """The sources set aside are at most `_PARKED_STATE_SOURCES`: showing one
    more drops the oldest (it then starts with everything shown, as a new
    source does) and keeps the more recent ones."""
    bound = preview_3d_vtk._PARKED_STATE_SOURCES
    paths = [_write(tmp_path / f"source{index}.preview.json",
                    _board_parts(_component(0, _U1, _U1_BOX), _component(1, _R1, _R1_BOX)))
             for index in range(bound + 2)]
    for path in paths:
        view.render_mesh(path)
        view.set_part_visible(0, False)
    # On screen: the last source; set aside: the `bound` before it, the
    # first one dropped when the last one came.
    view.render_mesh(paths[0])
    assert view.hidden_parts() == ()
    # Showing the first again set the last aside and so dropped the oldest
    # still kept (paths[1]); paths[2] is among the `bound` kept.
    view.render_mesh(paths[2])
    assert view.hidden_parts() == (0,)
    view.render_mesh(paths[1])
    assert view.hidden_parts() == ()


def test_listeners_are_told_once_the_scene_is_complete(identified, tmp_path):
    """L1: a slot of `part_states_changed` reads a scene that is finished --
    its parts, the states moved onto them, its identities, `is_showing` --
    on every render path, never one half built."""
    view, path = identified
    view.set_part_visible(1, False)
    seen = []
    view.part_states_changed.connect(lambda: seen.append((
        view.part_keys(), view.hidden_parts(), view.part_uid(0), view.is_showing(path))))
    # U1 deleted: R1's state moves from row 1 to row 0.
    _write(path, _board_parts(_identified(0, _R1, _R1_BOX, _UID_R1),
                              _identified(1, _C1, _C1_BOX, _UID_C1)))
    view.render_mesh(path)
    assert seen == [(("Bottom_mask", "FR4_substrate", "Body", 0, 1), (0,), _UID_R1, True)]
    # The parametric path and a cleared preview, the same way.
    params, body = PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5)
    view.render_params(params, body)
    view.set_part_visible("Pin1", False)
    view.clear_preview()
    del seen[:]
    view.render_params(params, body)
    assert len(seen) == 1 and seen[0][1] == ("Pin1",) and "Body" in seen[0][0]
    view.clear_preview()
    assert seen[1][:2] == ((), ())


def test_reset_part_states_shows_everything_as_drawn(board):
    view, _path = board
    view.set_part_visible(0, False)
    view.set_part_opacity(1, 0.2)
    seen = _signals(view.part_states_changed)
    view.reset_part_states()
    assert view.hidden_parts() == () and view.part_opacity(1) == 1.0
    assert _actors(view, 1)[0].GetProperty().GetOpacity() == pytest.approx(1.0)
    assert len(seen) == 1
    view.reset_part_states()
    assert len(seen) == 1


# ── Outlines, pin labels and framing follow the visible parts ────────

def _on_stage(view, actors):
    """Which of `actors` are still actors of the renderer."""
    staged = list(view.renderer.actors.values())
    return [any(actor is other for other in staged) for actor in actors]


def test_a_hidden_row_has_no_format_outline_and_gets_it_back_when_shown(board):
    view, _path = board
    assert view.highlight_format_rows(0, [1]) == 2
    first = list(view._format_outlines)
    view.set_part_visible(1, False)
    assert len(view._format_outlines) == 1
    assert _on_stage(view, first) == [False, False]
    assert _on_stage(view, view._format_outlines) == [True]
    # The highlight is still on: showing the row draws its outline again.
    view.set_part_visible(1, True)
    assert len(view._format_outlines) == 2
    assert _on_stage(view, view._format_outlines) == [True, True]
    # Highlighting while a row is hidden draws only the visible one.
    view.set_part_visible(0, False)
    assert view.highlight_format_rows(0, [1]) == 1
    # Once the highlight is cleared, showing a row brings nothing back.
    view.clear_format_outlines()
    view.set_part_visible(0, True)
    assert view._format_outlines == []


def _two_pin_part(tmp_path):
    """A single part 20 mm long with a contact near each end."""
    return _write(tmp_path / "part.preview.json", [
        _box("Body", (0, 20, 0, 6, 0, 3)),
        _box("Pin1", (2, 3, 2.5, 3.5, -3, 0), pin="1"),
        _box("Pin2", (17, 18, 2.5, 3.5, -3, 0), pin="2")])


def test_a_hidden_contact_has_no_pin_label(view, tmp_path):
    view.render_mesh(_two_pin_part(tmp_path))

    def label_span():
        bounds = view._label_actor.GetBounds()
        return bounds[0], bounds[1]

    left, right = label_span()
    assert left < 5.0 and right > 15.0  # a number at each contact
    view.set_part_visible("Pin1", False)
    left, right = label_span()
    assert left > 15.0 and right > 15.0  # only the number of Pin2 is left
    view.set_part_visible("Pin1", True)
    left, right = label_span()
    assert left < 5.0 and right > 15.0
    view.isolate_part("Body")
    assert view._label_actor is None
    # Pin functions rebuild the labels: still none for hidden contacts.
    view.set_pin_functions([{"pin": "1", "name": "VCC"}, {"pin": "2", "name": "GND"}])
    assert view._label_actor is None
    view.show_all_parts()
    left, right = label_span()
    assert left < 5.0 and right > 15.0


def test_the_fit_frames_the_visible_parts_only(board):
    view, _path = board
    view.set_parallel_projection(True)
    view.show_view("top")
    whole = view.camera.GetParallelScale()
    board_corner, body_corners = (0, 0, 1.6), ((10, 4, 2.1), (12, 5, 2.1))
    assert _on_screen(view, board_corner)

    view.highlight_format_rows(0, [1])
    view.isolate_part(1)
    view.fit_view()
    isolated = view.camera.GetParallelScale()
    # The 2 x 1 mm resistor fills the view; the hidden board, the hidden U1
    # and the outline around the resistor do not enlarge the frame.
    assert isolated < whole / 4.0
    assert all(_on_screen(view, corner) for corner in body_corners)
    assert not _on_screen(view, board_corner)
    view.clear_format_outlines()
    view.fit_view()
    assert view.camera.GetParallelScale() == pytest.approx(isolated)

    view.show_all_parts()
    view.fit_view()
    assert view.camera.GetParallelScale() == pytest.approx(whole)


def test_a_fit_with_everything_hidden_leaves_the_camera_alone(board):
    view, _path = board
    for key in view.part_keys():
        view.set_part_visible(key, False)
    before = view._camera_pose()
    view.fit_view()
    view.reset_camera()
    assert view._camera_pose() == before


def _direction(pose):
    """Unit vector from the focal point towards the camera of a `_camera_pose`."""
    vector = np.asarray(pose.position, dtype=float) - np.asarray(pose.focal, dtype=float)
    return vector / np.linalg.norm(vector)


def _distance(pose):
    return float(np.linalg.norm(np.asarray(pose.position, dtype=float)
                                - np.asarray(pose.focal, dtype=float)))


@pytest.mark.parametrize("name", ["top", "bottom", "front", "right", "iso"])
def test_a_standard_view_with_everything_hidden_turns_the_camera_only(board, name):
    """L2: with every part hidden there is nothing to frame, so a standard
    view changes the viewing DIRECTION only: focal point, distance and scale
    stay, and the parts shown later are still in front of the camera (the
    stock view would park the camera 1 mm from the origin). Negative: with
    a part visible the same view frames it, which moves the focal point."""
    view, _path = board
    view.show_view(name)
    wanted = _direction(view._camera_pose())
    view.show_view("left")
    # A camera pose no fit would give: farther, off-centre.
    view.camera.SetFocalPoint(30.0, -20.0, 5.0)
    view.camera.SetPosition(30.0, -20.0, 400.0)
    for key in view.part_keys():
        view.set_part_visible(key, False)
    held = view._camera_pose()
    view.show_view(name)
    turned = view._camera_pose()
    assert turned.focal == pytest.approx(held.focal)
    assert _distance(turned) == pytest.approx(_distance(held))
    assert turned.parallel_scale == pytest.approx(held.parallel_scale)
    assert _direction(turned) == pytest.approx(wanted, abs=1e-9)
    # Shown again: nothing was visible, so the view is framed once more --
    # the pose a fit gives (fitting again changes nothing), not the held one.
    view.show_all_parts()
    fitted = view._camera_pose()
    assert fitted.focal != pytest.approx(held.focal)
    view.fit_view()
    assert _distance(view._camera_pose()) == pytest.approx(_distance(fitted))
    assert view._camera_pose().focal == pytest.approx(fitted.focal)
    # Negative: the same standard view with parts visible frames them.
    view.camera.SetFocalPoint(30.0, -20.0, 5.0)
    view.camera.SetPosition(30.0, -20.0, 400.0)
    view.show_view(name)
    assert view._camera_pose().focal != pytest.approx((30.0, -20.0, 5.0))


def test_show_all_does_not_reframe_when_a_part_was_visible(board):
    """L2, negative of the re-fit: when some part stayed visible the user's
    camera is left where it is; only a view with nothing visible is framed
    again by `show_all_parts`."""
    view, _path = board
    view.set_part_visible(0, False)
    view.camera.SetFocalPoint(30.0, -20.0, 5.0)
    view.camera.SetPosition(30.0, -20.0, 400.0)
    held = view._camera_pose()
    view.show_all_parts()
    assert view.hidden_parts() == ()
    assert view._camera_pose() == held


# ── Opacity ──────────────────────────────────────────────────────────

def test_a_ghost_part_is_translucent_and_still_pickable(board):
    view, _path = board
    assert view.set_part_opacity(0, 0.25) is True
    actor = _actors(view, 0)[0]
    assert actor.GetProperty().GetOpacity() == pytest.approx(0.25)
    assert (actor.GetVisibility(), actor.GetPickable()) == (1, 1)
    assert view.part_opacity(0) == pytest.approx(0.25) and view.part_opacity(1) == 1.0
    assert _actors(view, 1)[0].GetProperty().GetOpacity() == pytest.approx(1.0)
    # Hiding keeps the ghost value for when the part is shown again.
    view.set_part_visible(0, False)
    view.set_part_visible(0, True)
    assert actor.GetProperty().GetOpacity() == pytest.approx(0.25)
    view.set_part_opacity(0, 1.0)
    assert actor.GetProperty().GetOpacity() == pytest.approx(1.0)


@pytest.mark.parametrize("value", [0, 0.0, -0.2, 1.01, math.nan, math.inf, True, "0.5", None])
def test_an_opacity_outside_the_open_closed_unit_interval_is_refused(board, value):
    view, _path = board
    with pytest.raises(ValueError):
        view.set_part_opacity(0, value)
    assert view.part_opacity(0) == 1.0


# ── Parametric preview, empty scene and scene owner ──────────────────

def test_the_parametric_preview_has_the_same_tools(view):
    params = PinHeaderParams()
    numbers = [number for number, _x, _y in pin_positions(params)]
    view.render_params(params, Body3DParams(10.0, 2.5, 2.5))
    assert view.part_keys() == ("Body", *(f"Pin{number}" for number in numbers))
    body = _actors(view, "Body")[0]
    drawn = body.GetProperty().GetOpacity()
    assert 0 < drawn < 1  # the approximate body is drawn translucent
    view.set_part_opacity("Body", 0.5)
    assert body.GetProperty().GetOpacity() == pytest.approx(drawn * 0.5)
    view.set_part_visible(f"Pin{numbers[0]}", False)

    # Editing a parameter redraws the scene: the states stay on their parts,
    # which the program names itself («Body», «Pin<number>»).
    taller = Body3DParams(10.0, 2.5, 2.5)
    taller.height_mm = taller.height_mm + 1.0
    view.render_params(params, taller)
    assert view.hidden_parts() == (f"Pin{numbers[0]}",)
    assert _actors(view, "Body")[0].GetProperty().GetOpacity() == pytest.approx(drawn * 0.5)
    view.set_part_opacity("Body", 1.0)
    assert _actors(view, "Body")[0].GetProperty().GetOpacity() == pytest.approx(drawn)
    assert view.part_provenance("Body")["source"] == "parametric_preview"

    size = view.part_bounds("Body")
    assert size.size_z_mm == pytest.approx(taller.height_mm)
    assert (size.z_min_mm, size.z_reference) == (pytest.approx(0.0), Z_REFERENCE_SEATING_PLANE)


def test_states_of_the_parametric_preview_do_not_reach_a_generated_mesh(view, tmp_path):
    view.render_params(PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5))
    view.set_part_visible("Body", False)
    path = _write(tmp_path / "part.preview.json", [_box("Body", (0, 5, 0, 5, 0, 3))])
    view.render_mesh(path)
    assert view.hidden_parts() == ()


def test_an_empty_scene_answers_nothing_about_parts(view):
    params, body = PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5)
    view.render_params(params, body)
    view.set_part_visible("Body", False)
    view.set_part_opacity("Pin1", 0.5)
    view.clear_preview()
    # Every getter agrees: no part is on screen.
    assert view.part_keys() == () and view.hidden_parts() == ()
    assert view.is_part_visible("Body") is False
    assert view.part_opacity("Pin1") == 1.0
    assert view.part_bounds("Body") is None and view.model_bounds() is None
    assert view.set_part_visible("Body", True) is False
    # Same owner, same parametric scene again: the states were waiting.
    view.render_params(params, body)
    assert view.hidden_parts() == ("Body",)
    assert view.part_opacity("Pin1") == pytest.approx(0.5)


@pytest.mark.parametrize("forget", ["show_all_parts", "reset_part_states"])
def test_show_all_and_reset_also_forget_the_states_waiting_for_the_next_scene(view, forget):
    params, body = PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5)
    view.render_params(params, body)
    view.set_part_visible("Body", False)
    view.set_part_opacity("Pin1", 0.5)
    view.clear_preview()
    seen = _signals(view.part_states_changed)
    getattr(view, forget)()
    assert len(seen) == 1
    getattr(view, forget)()
    assert len(seen) == 1
    view.render_params(params, body)
    assert view.hidden_parts() == ()
    # «Show all» leaves the opacities alone, «reset» forgets them too.
    assert view.part_opacity("Pin1") == pytest.approx(0.5 if forget == "show_all_parts" else 1.0)


def test_another_scene_owner_starts_clean(view):
    params, body = PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5)
    view.set_scene_owner("project A")
    view.render_params(params, body)
    view.set_part_visible("Body", False)
    seen = _signals(view.part_states_changed)
    # The same owner again changes nothing.
    view.set_scene_owner("project A")
    assert view.hidden_parts() == ("Body",) and seen == []
    # Another project: its parametric preview looks the same to the viewer.
    view.set_scene_owner("project B")
    assert len(seen) == 1
    assert view.hidden_parts() == () and _actors(view, "Body")[0].GetVisibility()
    view.clear_preview()
    view.render_params(params, body)
    assert view.hidden_parts() == ()
    # Back to the first project: nothing was parked for it.
    view.set_part_visible("Body", False)
    view.clear_preview()
    view.set_scene_owner("project A")
    view.render_params(params, body)
    assert view.hidden_parts() == ()


# ── Bounding box readout ─────────────────────────────────────────────

def test_heights_on_a_board_are_measured_from_its_top_face(board):
    view, _path = board
    u1 = view.part_bounds(0)
    assert (u1.size_x_mm, u1.size_y_mm, u1.size_z_mm) == pytest.approx((4.0, 4.0, 1.0))
    assert (u1.z_min_mm, u1.z_max_mm) == pytest.approx((0.0, 1.0))
    assert (u1.z_reference, u1.z_reference_mm) == (Z_REFERENCE_BOARD_TOP, pytest.approx(1.6))
    slab = view.part_bounds("FR4_substrate")
    assert (slab.z_min_mm, slab.z_max_mm) == pytest.approx((-1.58, -0.02))
    whole = view.model_bounds()
    assert (whole.size_x_mm, whole.size_y_mm, whole.size_z_mm) == pytest.approx((20, 10, 2.6))
    assert (whole.z_min_mm, whole.z_max_mm) == pytest.approx((-1.6, 1.0))
    # A hidden part is measured like a shown one, and stays in the envelope.
    view.isolate_part(1)
    assert view.part_bounds(0) == u1 and view.model_bounds() == whole


def test_the_board_is_what_the_file_declares_not_what_its_objects_are_called(view, tmp_path):
    # Declared board under other names: the reference is its top face.
    path = _write(tmp_path / "renamed.preview.json", [
        _box("Lower_skin", (0, 20, 0, 10, 0.0, 0.1), role=ROLE_BOARD),
        _box("Core", (0, 20, 0, 10, 0.1, 1.0), role=ROLE_BOARD),
        _component(0, _U1, (2, 6, 2, 6, 1.0, 2.0))])
    view.render_mesh(path)
    body = view.part_bounds(0)
    assert (body.z_reference, body.z_reference_mm) == (Z_REFERENCE_BOARD_TOP, pytest.approx(1.0))
    assert (body.z_min_mm, body.z_max_mm) == pytest.approx((0.0, 1.0))
    # A file that declares roles and gives none to objects with the board's
    # names: they are no board, whatever they are called.
    path = _write(tmp_path / "namesake.preview.json", [
        _box("Bottom_mask", (0, 20, 0, 10, 0.0, 0.02)),
        _box("FR4_substrate", (0, 20, 0, 10, 0.02, 1.58)),
        _box("Body", (0, 20, 0, 10, 1.58, 1.6))])
    view.render_mesh(path)
    slab = view.part_bounds("Body")
    assert (slab.z_reference, slab.z_reference_mm) == (Z_REFERENCE_SEATING_PLANE, 0.0)


def test_a_preview_file_written_before_roles_existed_still_has_its_board(view, tmp_path):
    def legacy(parts):
        return [{key: value for key, value in part.items() if key != "role"} for part in parts]

    # Declared fallback: without the roles field the board is the three
    # slabs the program used to name so.
    path = _write(tmp_path / "old.preview.json",
                  legacy(_board_parts(_component(0, _U1, _U1_BOX))), roles=False)
    view.render_mesh(path)
    body = view.part_bounds(0)
    assert (body.z_reference, body.z_reference_mm) == (Z_REFERENCE_BOARD_TOP, pytest.approx(1.6))
    # ...and an old single part, whose «Body» comes without the FR4 slab, has none.
    path = _write(tmp_path / "old_part.preview.json", [_box("Body", (0, 10, 0, 6, 0.5, 8.5))],
                  roles=False)
    view.render_mesh(path)
    assert view.part_bounds("Body").z_reference == Z_REFERENCE_SEATING_PLANE


def test_the_freecad_child_declares_the_roles_the_viewer_reads():
    source = (Path(preview_3d_vtk.__file__).parents[1] / "cad3d"
              / "freecad_build_body.py").read_text(encoding="utf-8")
    constants = {target.id: node.value.value for node in ast.parse(source).body
                 if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                 for target in node.targets if isinstance(target, ast.Name)}
    assert constants["PREVIEW_ROLE_BOARD"] == ROLE_BOARD
    assert constants["PREVIEW_ROLES_FIELD"] == PREVIEW_ROLES_FIELD
    # That the three slabs of the substrate branch get the role and the file
    # says roles are declared is proved on the child's own statements,
    # executed: tests/test_terminal_render_contract.py,
    # `test_the_child_declares_the_board_and_that_it_declares_roles`.


def test_a_part_of_several_solids_is_measured_as_one(view, tmp_path):
    path = _write(tmp_path / "m.preview.json", _board_parts(
        _component(0, "conn_J_1", (0, 4, 0, 2, 1.6, 2.0)),
        _component(0, "conn_J_1", (3, 9, 1, 5, 2.0, 4.6), piece=1)))
    view.render_mesh(path)
    size = view.part_bounds(0)
    assert (size.size_x_mm, size.size_y_mm, size.size_z_mm) == pytest.approx((9.0, 5.0, 3.0))


def test_without_a_board_heights_are_measured_from_the_seating_plane(view, tmp_path):
    # A single part: its «Body» is the component, not a board slab.
    path = _write(tmp_path / "relay.preview.json", [
        _box("Body", (0, 10, 0, 6, 0.5, 8.5)), _box("Pin1", (1, 2, 1, 2, -3.5, 0.5), pin="1")])
    view.render_mesh(path)
    body, pin = view.part_bounds("Body"), view.part_bounds("Pin1")
    assert (body.z_min_mm, body.z_max_mm) == pytest.approx((0.5, 8.5))
    assert (body.z_reference, body.z_reference_mm) == (Z_REFERENCE_SEATING_PLANE, 0.0)
    assert (pin.z_min_mm, pin.z_max_mm) == pytest.approx((-3.5, 0.5))
    whole = view.model_bounds()
    assert (whole.size_z_mm, whole.z_min_mm, whole.z_max_mm) == pytest.approx((12.0, -3.5, 8.5))


def test_no_part_no_bounds(view, board):
    assert view.part_bounds(5) is None and view.part_bounds("Pin1") is None
    view.clear_preview()
    assert view.part_bounds(0) is None and view.model_bounds() is None


# ── Provenance ───────────────────────────────────────────────────────

def test_provenance_is_what_the_preview_file_declares(view, tmp_path):
    path = _write(tmp_path / "m.preview.json", _board_parts(
        _component(0, _U1, _U1_BOX, source="kicad_library", model_path="C:/lib/U1.step",
                   height_estimated=False, height_source="user", model_status="confirmed"),
        # Nothing declared about height or match: a file written before
        # those fields existed.
        _component(1, _R1, _R1_BOX),
        _component(2, "conn_J_2", (14, 18, 2, 8, 1.6, 4.0), model_path="C:/lib/J2.step",
                   model_import_failed=True, model_import_error="no solids",
                   height_estimated=True, height_source="estimated_placeholder_not_measured",
                   model_status="unresolved"),
        # Values of the wrong type are no declaration.
        _component(3, _C1, _C1_BOX, height_estimated=1, height_source=7, model_status=""),
        # The marking declares only its row: it must not hide the origin.
        _box(f"Cmp1_{_R1}_mark", (10, 11, 4, 5, 2.1, 2.11), source_row=1)))
    view.render_mesh(path)
    assert view.part_provenance(0) == {
        "source": "kicad_library", "model_path": "C:/lib/U1.step",
        "model_import_failed": False, "model_import_error": None,
        "height_estimated": False, "height_source": "user", "model_status": "confirmed",
        "reconstructed": False}
    # Not told is None, never «measured» or «resolved».
    assert view.part_provenance(1) == {
        "source": "approximation", "model_path": None,
        "model_import_failed": False, "model_import_error": None,
        "height_estimated": None, "height_source": None, "model_status": None,
        "reconstructed": False}
    failed = view.part_provenance(2)
    assert failed["model_import_failed"] is True and failed["model_import_error"] == "no solids"
    assert (failed["height_estimated"], failed["height_source"], failed["model_status"]) == (
        True, "estimated_placeholder_not_measured", "unresolved")
    wrong = view.part_provenance(3)
    assert (wrong["height_estimated"], wrong["height_source"], wrong["model_status"]) == (
        None, None, None)
    board = view.part_provenance("Body")
    assert board["source"] is None and board["height_estimated"] is None
    assert view.part_provenance(9) is None


# ── A closed viewer ──────────────────────────────────────────────────

def test_an_open_viewer_does_reach_the_picker(board, monkeypatch):
    view, _path = board
    picker = _Picker([_actors(view, 1)[0]])
    _use_picker(monkeypatch, picker)
    assert view.part_at(10, 10) == 1 and len(picker.calls) == 1


def test_a_closed_viewer_never_reaches_the_picker_and_answers_nothing(board, monkeypatch, qapp):
    view, _path = board
    view.set_part_visible(0, False)
    view.set_part_opacity(1, 0.5)
    view.highlight_format_rows(0, [1])
    view.close()
    qapp.processEvents()
    # A pick on a released render window is a native access violation: the
    # guard must return before the picker exists.
    _forbid_picker(monkeypatch)
    assert view.part_at(10, 10) is None
    assert view._component_row_at_widget_point(10, 10) is None
    assert view._component_actor_at(10.0, 10.0) is None

    seen = _signals(view.part_states_changed)
    assert view.part_keys() == () and view.hidden_parts() == ()
    assert view.is_part_visible(1) is False and view.part_opacity(1) == 1.0
    assert view.set_part_visible(1, False) is False
    assert view.isolate_part(1) is False
    assert view.set_part_opacity(1, 0.3) is False
    assert view.part_bounds(1) is None and view.model_bounds() is None
    assert view.part_provenance(1) is None
    assert seen == []
    view.set_parallel_projection(True)
    assert view.is_parallel_projection() is False
    view.fit_view()
    view.reset_camera()
    view.show_all_parts()
    view.reset_part_states()
    view.set_scene_owner("another project")
    view._isometric_key_pressed()
    assert view._part_states == {}


# ── Default key bindings of the toolkits ─────────────────────────────

def _press(app, view, key, text=""):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        app.sendEvent(view, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, text))
    app.processEvents()


def _bound_keys(view):
    return {key for key, callbacks in view.iren._key_press_event_callbacks.items() if callbacks}


def test_a_new_viewer_binds_exactly_the_camera_keys(view):
    assert _bound_keys(view) == {"Down", "Up", "v"}


def test_typed_characters_no_longer_reach_vtk_but_key_presses_still_arrive(board, qapp):
    from PyQt6.QtCore import Qt
    view, _path = board
    actor = _actors(view, 0)[0]

    def scene():
        return (actor.GetProperty().GetRepresentation(), actor.GetProperty().GetLineWidth(),
                view.ren_win.GetStereoRender(), bool(view.iren.interactor.GetDone()))

    start = scene()
    for key, text in ((Qt.Key.Key_W, "w"), (Qt.Key.Key_3, "3"), (Qt.Key.Key_E, "e"),
                      (Qt.Key.Key_Q, "q"), (Qt.Key.Key_Plus, "+"), (Qt.Key.Key_C, "C")):
        _press(qapp, view, key, text)
        assert scene() == start, text
    assert not view.camera.GetParallelProjection()
    # The events do arrive: a binding that only moves the camera still works.
    angle = view.camera.GetViewAngle()
    _press(qapp, view, Qt.Key.Key_Up)
    assert view.camera.GetViewAngle() < angle


def test_the_point_picking_and_cell_selection_keys_are_dead(board, qapp):
    from PyQt6.QtCore import Qt
    view, _path = board
    observers = dict(view.iren._observers)
    def picking():
        state = view.picking
        return (state._picker_in_use, state._picking_left_clicking_observer,
                state._picking_right_clicking_observer)

    before = picking()
    # pyvista's «b» adds a left-press observer, its «C» swaps the component
    # picking for a cell selection: neither may happen.
    _press(qapp, view, Qt.Key.Key_B, "b")
    _press(qapp, view, Qt.Key.Key_C, "C")
    assert dict(view.iren._observers) == observers
    assert picking() == before
    assert not view.iren._key_press_event_callbacks.get("b")
    assert not view.iren._key_press_event_callbacks.get("C")


def test_resetting_the_bindings_does_not_bring_the_unsafe_ones_back(view):
    view.reset_key_events()
    assert _bound_keys(view) == {"Down", "Up", "v"}


def test_the_v_key_is_the_viewers_own_isometric_view(board):
    view, _path = board
    view.camera_animation_ms = 0
    view.show_view("iso")
    home = view._camera_pose()
    (pressed,) = view.iren._key_press_event_callbacks["v"]

    view.show_view("top")
    assert view._camera_pose() != home
    pressed()
    # Framed with the margin, exactly as the cube's home button does.
    for got, wanted in zip(view._camera_pose(), home):
        assert got == pytest.approx(wanted)

    # During a view animation the key replaces it: the last request wins,
    # and the animation's final frame does not overwrite the isometric view.
    now = [0.0]
    view._camera_clock = lambda: now[0]
    view.camera_animation_ms = 250
    view.animate_to_view("top")
    now[0] = 0.1
    view._on_camera_tick()
    assert view.is_camera_animating() and view._camera_pose() != home
    pressed()
    assert view.is_camera_animating()
    now[0] = 10.0
    view._on_camera_tick()
    assert not view.is_camera_animating()
    for got, wanted in zip(view._camera_pose(), home):
        assert got == pytest.approx(wanted)
