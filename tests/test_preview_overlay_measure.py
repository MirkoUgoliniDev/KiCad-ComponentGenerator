"""Footprint overlay under the STEP model (item 18), two-point measure and part summary (item 16).

Every rule is checked on a case it must accept and on one it must refuse,
on the scene kinds the viewer receives: a photo board (a module on its own
PCB, slabs declared as the board), a single part without a board, and the
parametric preview (drawn in the footprint frame).

No test triggers a real VTK pick: the pickers are replaced by stand-ins
that answer like VTK (pickable and visible flags) without touching OpenGL.
"""
import json
import math
import os
from collections import deque

import numpy as np
import pytest

pytest.importorskip("pyvistaqt")

from kicadgen.cad3d.body_params import Body3DParams
from kicadgen.core import footprint_overlay as fo
from kicadgen.generators.pin_header import PinHeaderParams
from kicadgen.gui import preview_3d_vtk as pv3d
from kicadgen.gui.component_state import new_component_uid
from kicadgen.gui.preview_3d_vtk import (
    OUTLINE_DASHED,
    OUTLINE_DOUBLE,
    OUTLINE_SOLID,
    OUTLINE_THICK,
    OVERLAY_SIDE_COLORS,
    OVERLAY_STATUS_STYLES,
    PREVIEW_ROLES_FIELD,
    ROLE_BOARD,
    Z_REFERENCE_BOARD_TOP,
    Z_REFERENCE_SEATING_PLANE,
    Preview3DVtk,
    overlay_pad_style,
)

_BOX_TRIANGLES = [[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6], [0, 4, 5], [0, 5, 1],
                  [1, 5, 6], [1, 6, 2], [2, 6, 7], [2, 7, 3], [3, 7, 4], [3, 4, 0]]


def _box(name, bounds, **fields):
    """One preview-JSON part: an axis-aligned box (x0, x1, y0, y1, z0, z1)."""
    x0, x1, y0, y1, z0, z1 = bounds
    vertices = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]
    return dict(name=name, color="#808080", vertices=vertices, triangles=_BOX_TRIANGLES, **fields)


def _component(row, name, bounds, **fields):
    """A mounted component solid named as `freecad_build_body.py` names it."""
    return _box(f"Cmp{row}_{name}_0", bounds, source_row=row, component_index=row,
                **{"source": "approximation", **fields})


#: A photo board: the module's own PCB from z = 0 to 1.6 mm, declared as the
#: board, and two components on its top face.
_U1_BOX = (2, 6, 2, 6, 1.6, 2.6)
_R1_BOX = (10, 12, 4, 5, 1.6, 2.1)


def _board_parts(**u1_fields):
    area = (0, 20, 0, 10)
    return [_box("Bottom_mask", (*area, 0.0, 0.02), role=ROLE_BOARD),
            _box("FR4_substrate", (*area, 0.02, 1.58), role=ROLE_BOARD),
            _box("Body", (*area, 1.58, 1.6), role=ROLE_BOARD),
            _component(0, "SOIC_8_0", _U1_BOX, **u1_fields), _component(1, "chip_R_1", _R1_BOX)]


def _write(path, parts):
    """Write a preview JSON and give it a new file identity."""
    previous = path.stat().st_mtime_ns if path.exists() else None
    path.write_text(json.dumps({"parts": parts, PREVIEW_ROLES_FIELD: True}), encoding="utf-8")
    if previous is not None and path.stat().st_mtime_ns <= previous:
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
    """A photo board: module PCB 0..1.6 mm declared as the board, rows 0 and 1."""
    path = _write(tmp_path / "board.preview.json", _board_parts())
    view.render_mesh(path)
    return view, path


@pytest.fixture
def single(view, tmp_path):
    """A single part: no board, the body above the seating plane, one lead through it."""
    path = _write(tmp_path / "part.preview.json", [
        _box("Body", (-3, 3, -2, 2, 0.5, 4.5)), _box("Pin1", (-0.3, 0.3, 2.5, 3.1, -3.0, 0.5), pin="1")])
    view.render_mesh(path)
    return view, path


def _signals(signal):
    seen = []
    signal.connect(lambda *args: seen.append(args))
    return seen


# ── Overlay data ─────────────────────────────────────────────────────

#: An SMD pad whose copper centre is the MODEL point (5, 3): written at
#: footprint (5, -3), Y down.
_SMD_MODEL_CENTRE = (5.0, 3.0)


def _smd(number="1", at=(5.0, -3.0), size=(2.0, 1.0), **kwargs):
    return fo.make_pad(number, "smd", "rect", at, size, 0.0, layers=("F.Cu",), **kwargs)


def _tht(number="2", at=(-5.0, -3.0)):
    return fo.make_pad(number, "thru_hole", "circle", at, (1.6, 1.6), 0.0,
                       layers=("*.Cu",), drill=0.8)


def _overlay(*pads, courtyard=None):
    """An overlay of `pads`, a closed F.CrtYd rectangle and the pin-1 marker of pad «1»."""
    lines = ()
    if courtyard is not None:
        x0, x1, y0, y1 = courtyard
        lines = (fo.OverlayPolyline("F.CrtYd", ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)), True),)
    first = next((pad for pad in pads if pad.number == "1"), None)
    marker = None if first is None else fo.OverlayMarker("1", first.copper_centre)
    return fo.FootprintOverlay(pads=tuple(pads), courtyard=lines, pin_one=marker)


def _layer_bounds(view, name):
    return view._overlay_actors[name].GetBounds()


_FRONT = OVERLAY_SIDE_COLORS["front"]
_BOTH = OVERLAY_SIDE_COLORS["both"]


# ── Item 18: overlay actors ──────────────────────────────────────────

def test_the_overlay_draws_copper_holes_courtyard_and_pin_one_and_is_removed(board):
    view, _path = board
    view.set_footprint_overlay(_overlay(_smd(), _tht(), courtyard=(-8, 8, -6, 6)))
    names = set(view._overlay_actors)
    assert {f"pads:{_FRONT}", f"pads:{_BOTH}", "holes:above", "holes:below",
            "courtyard:F.CrtYd", "pin_one"} <= names
    actors = list(view._overlay_actors.values())
    assert all(view.renderer.HasViewProp(actor) for actor in actors)
    view.set_footprint_overlay(None)
    assert view._overlay_actors == {} and view.footprint_overlay() is None
    assert not any(view.renderer.HasViewProp(actor) for actor in actors)


def test_an_overlay_without_holes_courtyard_or_pin_one_draws_none_of_them(board):
    """Negative: only what the overlay holds is drawn."""
    view, _path = board
    view.set_footprint_overlay(_overlay(_smd(number="5")))
    assert set(view._overlay_actors) == {f"pads:{_FRONT}"}


def test_only_a_footprint_overlay_in_the_model_frame_is_accepted(board):
    view, _path = board
    with pytest.raises(TypeError):
        view.set_footprint_overlay({"pads": ()})
    from dataclasses import replace
    with pytest.raises(ValueError):
        view.set_footprint_overlay(replace(_overlay(_smd()), frame="footprint"))
    with pytest.raises(ValueError):
        view.set_footprint_overlay(replace(_overlay(_smd()), version=fo.OVERLAY_VERSION + 1))
    assert view.footprint_overlay() is None and view._overlay_actors == {}


# ── Item 18: frame ───────────────────────────────────────────────────

def _assert_pad_lands_at_model_point(view, y_sign=1.0):
    x0, x1, y0, y1, z0, z1 = _layer_bounds(view, f"pads:{_FRONT}")
    cx, cy = _SMD_MODEL_CENTRE
    assert (x0, x1) == pytest.approx((cx - 1.0, cx + 1.0))
    assert sorted((y0, y1)) == pytest.approx(sorted((y_sign * (cy - 0.5), y_sign * (cy + 0.5))))
    # Flat, on the MODEL frame's plane z = 0, a hair on the host board's side.
    assert z0 == pytest.approx(z1) == pytest.approx(view._overlay_plane_z)
    assert -0.05 < view._overlay_plane_z < 0.0


def test_on_a_photo_board_the_footprint_lies_under_the_modules_board_not_on_its_top(board):
    view, _path = board
    view.set_footprint_overlay(_overlay(_smd()))
    _assert_pad_lands_at_model_point(view)
    # The module's own board is declared from z = 0 to its top face at 1.6:
    # the footprint is on the host board, under the module, not up there.
    slab = view.part_bounds("Bottom_mask")
    assert slab.z_reference_mm == pytest.approx(1.6)
    module_bottom = slab.z_min_mm + slab.z_reference_mm
    assert module_bottom == pytest.approx(0.0)
    assert module_bottom - 0.05 < view._overlay_plane_z < module_bottom


def test_on_a_single_part_the_footprint_lies_on_the_seating_plane(single):
    view, _path = single
    view.set_footprint_overlay(_overlay(_smd()))
    _assert_pad_lands_at_model_point(view)
    assert view.part_bounds("Body").z_reference == Z_REFERENCE_SEATING_PLANE


def test_the_parametric_preview_drawn_in_the_footprint_frame_gets_the_overlay_mirrored(view):
    view.set_footprint_overlay(_overlay(_smd()))
    view.render_params(PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5))
    # The parametric preview places its pins at the footprint's (x, y), Y
    # down: the MODEL point (5, 3) is drawn at (5, -3) there.
    _assert_pad_lands_at_model_point(view, y_sign=-1.0)


def test_holes_are_dark_discs_on_both_faces_of_the_copper(board):
    view, _path = board
    view.set_footprint_overlay(_overlay(_tht()))
    copper = _layer_bounds(view, f"pads:{_BOTH}")[4]
    above, below = _layer_bounds(view, "holes:above"), _layer_bounds(view, "holes:below")
    assert below[4] < copper < above[4] < 0.0
    # The hole is the drill, centred on the pad: 0.8 mm across at MODEL (-5, 3).
    assert (above[1] - above[0]) == pytest.approx(0.8, abs=fo.CHORD_TOLERANCE_MM * 2)
    assert ((above[0] + above[1]) / 2, (above[2] + above[3]) / 2) == pytest.approx((-5.0, 3.0))


def test_the_lift_grows_with_a_large_model_and_never_drops_below_its_floor(board, tmp_path):
    view, _path = board
    view.set_footprint_overlay(_overlay(_smd()))
    assert view._overlay_plane_z == pytest.approx(-pv3d._OVERLAY_LIFT_MIN_MM)
    path = _write(tmp_path / "large.preview.json", [_box("Body", (0, 500, 0, 300, 0.0, 2.0))])
    view.render_mesh(path)
    assert view._overlay_plane_z == pytest.approx(-pv3d._OVERLAY_LIFT_OF_EXTENT * 500)


# ── Item 18: not a part ──────────────────────────────────────────────

class _Picker:
    """Stand-in for vtkPropPicker: the first candidate VTK would take (pickable, visible)."""

    def __init__(self, candidates, obey_flags=True):
        self.candidates, self.obey_flags, self.actor = list(candidates), obey_flags, None

    def Pick(self, x, y, z, renderer):  # noqa: N802 - VTK name
        self.actor = next((actor for actor in self.candidates if not self.obey_flags
                           or (actor.GetPickable() and actor.GetVisibility())), None)
        return 1 if self.actor is not None else 0

    def GetActor(self):  # noqa: N802 - VTK name
        return self.actor


def test_the_overlay_is_no_part_for_keys_bounds_picking_and_states(board, monkeypatch):
    view, _path = board
    keys, envelope = view.part_keys(), view.model_bounds()
    view.set_footprint_overlay(_overlay(_smd(), _tht(), courtyard=(-30, 30, -20, 20)))
    assert view.part_keys() == keys and view.model_bounds() == envelope
    overlay_actor = view._overlay_actors[f"pads:{_FRONT}"]
    assert not overlay_actor.GetPickable()
    # A picker obeying the flags passes through it; one that ignored them
    # still names no part.
    for obey in (True, False):
        monkeypatch.setattr(Preview3DVtk, "_new_prop_picker",
                            staticmethod(lambda obey=obey: _Picker([overlay_actor], obey)))
        assert view.part_at(10, 10) is None
        assert view._component_row_at_widget_point(10, 10) is None
    # Part states do not reach it: isolating a part leaves the footprint shown.
    view.isolate_part(0)
    assert overlay_actor.GetVisibility()


def test_the_fit_counts_the_overlay_while_shown_and_alone_when_every_part_is_hidden(board):
    view, _path = board
    parts_only = view._visible_bounds()
    view.set_footprint_overlay(_overlay(_smd(), courtyard=(-30, 30, -20, 20)))
    framed = view._visible_bounds()
    assert framed[0] == pytest.approx(-30) and framed[1] == pytest.approx(30)
    view.set_footprint_overlay_visible(False)
    assert view._visible_bounds() == parts_only
    # Every part hidden: the shown overlay alone is framed; hidden too, nothing.
    for key in view.part_keys():
        view.set_part_visible(key, False)
    assert view._visible_bounds() is None
    view.set_footprint_overlay_visible(True)
    alone = view._visible_bounds()
    assert alone is not None and alone[4] < 0.0 and alone[2] == pytest.approx(-20)


def test_the_toggle_hides_the_overlay_and_is_kept_for_the_next_one(board):
    view, _path = board
    view.set_footprint_overlay_visible(False)
    view.set_footprint_overlay(_overlay(_smd()))
    assert not any(actor.GetVisibility() for actor in view._overlay_actors.values())
    assert view.is_footprint_overlay_visible() is False
    view.set_footprint_overlay_visible(True)
    assert all(actor.GetVisibility() for actor in view._overlay_actors.values())


# ── Item 18: lifetime ────────────────────────────────────────────────

def test_the_overlay_survives_a_re_render_of_the_same_scene(board):
    view, path = board
    overlay = _overlay(_smd())
    view.set_footprint_overlay(overlay)
    first = dict(view._overlay_actors)
    # The same unchanged file: nothing is rebuilt.
    view.render_mesh(path)
    assert view._overlay_actors == first
    # The model regenerated into the same file: a new scene, the overlay drawn on it.
    _write(path, _board_parts())
    view.render_mesh(path)
    assert view.footprint_overlay() is overlay
    assert set(view._overlay_actors) == set(first)
    assert all(view.renderer.HasViewProp(actor) for actor in view._overlay_actors.values())
    _assert_pad_lands_at_model_point(view)


def test_another_scene_owner_and_a_cleared_preview_drop_the_overlay(board):
    view, path = board
    view.set_footprint_overlay(_overlay(_smd()))
    view.set_scene_owner("another project")
    assert view.footprint_overlay() is None and view._overlay_actors == {}
    view.render_mesh(_write(path, _board_parts()))
    assert view._overlay_actors == {}
    view.set_footprint_overlay(_overlay(_smd()))
    view.set_footprint_overlay_visible(False)
    view.clear_preview()
    assert view.footprint_overlay() is None and view._overlay_actors == {}
    # The toggle is the user's and stays.
    assert view.is_footprint_overlay_visible() is False


def test_the_same_scene_owner_keeps_the_overlay(board):
    """Negative of the owner rule: the same token changes nothing."""
    view, _path = board
    view.set_scene_owner("project")
    overlay = _overlay(_smd())
    view.set_footprint_overlay(overlay)
    view.set_scene_owner("project")
    assert view.footprint_overlay() is overlay and view._overlay_actors


# ── Item 18: status palette ──────────────────────────────────────────

def _style_shape(style):
    """What tells a pad's style apart without its colour: hollow or filled, and the outline."""
    fill, outline, _colour = style
    return fill is None, outline


def test_every_pad_status_differs_by_shape_not_only_by_colour():
    from dataclasses import replace
    pad = _smd()
    statuses = [None, *OVERLAY_STATUS_STYLES, "a word the viewer does not know"]
    shapes = {status: _style_shape(overlay_pad_style(replace(pad, status=status))) for status in statuses}
    assert len(set(shapes.values())) == len(statuses)
    assert shapes[None] == (False, None)
    assert shapes["missing"] == (True, OUTLINE_DASHED)
    assert {shapes["ok"][1], shapes["several"][1], shapes["too_large"][1]} == {
        OUTLINE_SOLID, OUTLINE_DOUBLE, OUTLINE_THICK}
    # A status the viewer does not know keeps the side colour, never «ok»'s.
    unknown = overlay_pad_style(replace(pad, status="a word the viewer does not know"))
    assert unknown[0] == _FRONT and unknown[0] != OVERLAY_STATUS_STYLES["ok"][0]


def test_statuses_are_drawn_hollow_dashed_double_and_thick(board):
    view, _path = board
    pads = [_smd("1", (0, 0)), _smd("2", (0, -4)), _smd("3", (0, -8)), _smd("4", (0, -12))]
    overlay = _overlay(*pads).with_status({"1": "ok", "2": "missing", "3": "several", "4": "too_large"})
    view.set_footprint_overlay(overlay)
    layers = view._overlay_actors
    ok_fill, _s, ok_line = OVERLAY_STATUS_STYLES["ok"]
    _f, _s, missing_line = OVERLAY_STATUS_STYLES["missing"]
    several_fill, _s, several_line = OVERLAY_STATUS_STYLES["several"]
    large_fill, _s, large_line = OVERLAY_STATUS_STYLES["too_large"]
    assert {f"pads:{ok_fill}", f"pads:{several_fill}", f"pads:{large_fill}"} <= set(layers)
    # The missing pad is hollow: no copper fill anywhere at its place (y = 4).
    fills = [actor for name, actor in layers.items() if name.startswith("pads:")]
    assert not any(actor.GetBounds()[2] <= 4.0 <= actor.GetBounds()[3] for actor in fills)
    dashed = layers[f"outline:{OUTLINE_DASHED}:{missing_line}"].GetMapper().GetInput()
    assert dashed.n_lines == pv3d._OVERLAY_DASHES
    double = layers[f"outline:{OUTLINE_DOUBLE}:{several_line}"].GetMapper().GetInput()
    assert double.n_lines == 2
    thick = layers[f"outline:{OUTLINE_THICK}:{large_line}"]
    solid = layers[f"outline:{OUTLINE_SOLID}:{ok_line}"]
    assert thick.GetProperty().GetLineWidth() > solid.GetProperty().GetLineWidth()


def test_dashes_cover_half_of_the_outline_whatever_its_size():
    for side in (0.3, 5.0):
        ring = np.array([[0, 0, 0], [side, 0, 0], [side, side, 0], [0, side, 0]], dtype=float)
        dashes = pv3d._dash_segments(ring)
        drawn = sum(float(np.linalg.norm(np.diff(dash, axis=0), axis=1).sum()) for dash in dashes)
        assert len(dashes) == pv3d._OVERLAY_DASHES
        assert drawn == pytest.approx(2 * side)


def test_a_concave_pad_is_filled_as_drawn_not_as_its_convex_hull():
    # An L-shaped custom primitive: area 3, hull 3.5.
    ring = pv3d._overlay_ring([(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)], 1.0, 0.0)
    mesh = pv3d._polygon_mesh([ring])
    assert mesh.area == pytest.approx(3.0)


# ── Item 16: measure ─────────────────────────────────────────────────

class _SurfacePicker:
    """Stand-in for vtkCellPicker: one scripted answer per pick, taken like VTK.

    Each scripted answer lists (actor, world point, cell id) candidates from
    the nearest; the first pickable and visible one is taken (all of them,
    whatever their flags, with `obey_flags` False). An empty list is the
    background.
    """

    def __init__(self, script, obey_flags=True):
        self.script, self.obey_flags = script, obey_flags
        self.hit = None

    def Pick(self, x, y, z, renderer):  # noqa: N802 - VTK name
        candidates = self.script.popleft()
        self.hit = next((c for c in candidates if not self.obey_flags
                         or (c[0].GetPickable() and c[0].GetVisibility())), None)
        return 1 if self.hit is not None else 0

    def GetActor(self):  # noqa: N802 - VTK name
        return self.hit[0]

    def GetPickPosition(self):  # noqa: N802 - VTK name
        return self.hit[1]

    def GetCellId(self):  # noqa: N802 - VTK name
        return self.hit[2]


def _script(monkeypatch, *answers, obey_flags=True):
    script = deque(answers)
    monkeypatch.setattr(Preview3DVtk, "_new_surface_picker",
                        staticmethod(lambda: _SurfacePicker(script, obey_flags)))
    return script


def _forbid_pickers(monkeypatch):
    def reached():
        pytest.fail("a picker was reached")
    monkeypatch.setattr(Preview3DVtk, "_new_surface_picker", staticmethod(reached))
    monkeypatch.setattr(Preview3DVtk, "_new_prop_picker", staticmethod(reached))


def _actor(view, key):
    return view._part_actors[key][0]


_ON_U1 = (3.0, 3.0, 2.6)
_ON_R1 = (11.0, 4.5, 2.1)


def test_two_clicks_measure_the_distance_and_the_deltas(board, monkeypatch):
    view, _path = board
    seen = _signals(view.measure_changed)
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)], [(_actor(view, 1), _ON_R1, 0)])
    assert view._measure_click(50, 50) is True
    first = view.measure()
    assert first["complete"] is False and first["distance_mm"] is None
    assert first["points"] == (_ON_U1,) and first["parts"] == (0,)
    assert view._measure_click(80, 50) is True
    reading = view.measure()
    assert reading["complete"] is True and reading["parts"] == (0, 1)
    assert reading["distance_mm"] == pytest.approx(math.sqrt(8 ** 2 + 1.5 ** 2 + 0.5 ** 2))
    assert (reading["dx_mm"], reading["dy_mm"], reading["dz_mm"]) == pytest.approx((8.0, 1.5, -0.5))
    # Heights from the board's top face, like `part_bounds`.
    assert reading["z_reference"] == Z_REFERENCE_BOARD_TOP
    assert reading["heights_mm"] == pytest.approx((1.0, 0.5))
    assert [args[0] for args in seen] == [first, reading]
    # Markers, line and the label with the numbers.
    assert len(view._measure_actors) == 3
    label = view._measure_actors[-1].GetInput()
    assert "8.155 mm" in label and "ΔX +8.000" in label and "ΔZ -0.500" in label
    # The measure is no part and does not enlarge the frame.
    assert view.part_keys() == (("Bottom_mask", "FR4_substrate", "Body", 0, 1))
    assert not any(actor.GetPickable() for actor in view._measure_actors)


def test_a_click_on_the_background_picks_nothing(board, monkeypatch):
    view, _path = board
    view.set_measure_mode(True)
    seen = _signals(view.measure_changed)
    _script(monkeypatch, [])
    assert view._measure_click(5, 5) is False
    assert view.measure() is None and seen == []


def test_a_third_click_starts_a_new_measure_or_clears_on_the_background(board, monkeypatch):
    view, _path = board
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)], [(_actor(view, 1), _ON_R1, 0)],
            [(_actor(view, 1), _ON_R1, 0)], [(_actor(view, 0), _ON_U1, 0)], [])
    view._measure_click(1, 1)
    view._measure_click(2, 2)
    view._measure_click(3, 3)
    assert view.measure()["points"] == (_ON_R1,) and view.measure()["complete"] is False
    view._measure_click(4, 4)
    assert view.measure()["complete"] is True
    seen = _signals(view.measure_changed)
    assert view._measure_click(5, 5) is True
    assert view.measure() is None and seen == [(None,)] and view._measure_actors == []


def _key(app, view, key):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    app.sendEvent(view, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))


def test_escape_clears_the_measure_then_leaves_the_mode(board, monkeypatch, qapp):
    from PyQt6.QtCore import Qt
    view, _path = board
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    view._measure_click(1, 1)
    measures, modes = _signals(view.measure_changed), _signals(view.measure_mode_changed)
    _key(qapp, view, Qt.Key.Key_Escape)
    assert view.measure() is None and measures == [(None,)] and view.is_measure_mode()
    _key(qapp, view, Qt.Key.Key_Escape)
    assert not view.is_measure_mode() and modes == [(False,)]


def test_outside_the_measure_mode_a_click_measures_nothing(board, monkeypatch):
    """Negative: without the mode the picker is never reached."""
    view, _path = board
    _forbid_pickers(monkeypatch)
    assert view._measure_click(10, 10) is False and view.measure() is None


def test_a_hidden_part_is_not_measured_and_a_ghost_one_is(board, monkeypatch):
    view, _path = board
    view.set_measure_mode(True)
    view.set_part_visible(0, False)
    behind = (_actor(view, "Body"), (3.0, 3.0, 1.6), 0)
    # VTK skips the hidden body and takes the board behind it.
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0), behind])
    view._measure_click(1, 1)
    assert view.measure()["parts"] == ("Body",) and view.measure()["heights_mm"] == pytest.approx((0.0,))
    view.clear_measure()
    # A picker that ignored the flags still cannot hand back a hidden part.
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)], obey_flags=False)
    assert view._measure_click(1, 1) is False and view.measure() is None
    # A ghost part stays measurable.
    view.set_part_visible(0, True)
    view.set_part_opacity(0, 0.3)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    view._measure_click(1, 1)
    assert view.measure()["parts"] == (0,)


def test_the_overlay_and_decorations_are_not_measured(board, monkeypatch):
    view, _path = board
    view.set_footprint_overlay(_overlay(_smd()))
    view.set_measure_mode(True)
    _script(monkeypatch, [(view._overlay_actors[f"pads:{_FRONT}"], (5.0, 3.0, -0.01), 0)], obey_flags=False)
    assert view._measure_click(1, 1) is False and view.measure() is None


def _cell_with_vertex(actor, vertex):
    data = actor.GetMapper().GetInput()
    for cell in range(data.GetNumberOfCells()):
        ids = data.GetCell(cell).GetPointIds()
        points = [data.GetPoint(ids.GetId(i)) for i in range(ids.GetNumberOfIds())]
        if any(np.allclose(point, vertex) for point in points):
            return cell
    raise AssertionError("no cell holds the vertex")


def test_snapping_takes_a_vertex_close_on_screen_and_only_then(board, monkeypatch):
    view, _path = board
    view.set_measure_mode(True)
    view.set_measure_snap(True)
    u1 = _actor(view, 0)
    corner = (6.0, 6.0, 2.6)
    cell = _cell_with_vertex(u1, corner)
    near = (5.99, 5.99, 2.6)
    _script(monkeypatch, [(u1, near, cell)], [(u1, (4.5, 4.5, 2.6), cell)])
    view._measure_click(1, 1)
    first = view.measure()
    assert first["snapped"] == (True,) and first["points"][0] == pytest.approx(corner)
    # Far from every vertex of its triangle on screen: the picked point stays.
    view._measure_click(2, 2)
    assert view.measure()["snapped"] == (True, False)
    assert view.measure()["points"][1] == pytest.approx((4.5, 4.5, 2.6))
    # Snapping off: even a point next to the corner stays where it was picked.
    view.clear_measure()
    view.set_measure_snap(False)
    _script(monkeypatch, [(u1, near, cell)])
    view._measure_click(1, 1)
    assert view.measure()["snapped"] == (False,) and view.measure()["points"][0] == pytest.approx(near)


def test_the_parametric_preview_reports_model_frame_points(view, monkeypatch):
    view.render_params(PinHeaderParams(), Body3DParams(10.0, 2.5, 2.5))
    view.set_measure_mode(True)
    body = _actor(view, "Body")
    _script(monkeypatch, [(body, (1.0, 2.0, 3.0), 0)], [(body, (1.0, -1.0, 3.0), 0)])
    view._measure_click(1, 1)
    view._measure_click(2, 2)
    reading = view.measure()
    assert reading["points"] == ((1.0, -2.0, 3.0), (1.0, 1.0, 3.0))
    assert reading["dy_mm"] == pytest.approx(3.0)
    assert reading["z_reference"] == Z_REFERENCE_SEATING_PLANE


def test_a_new_scene_drops_the_measure_once_complete_and_the_same_file_keeps_it(board, monkeypatch):
    view, path = board
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    view._measure_click(1, 1)
    view.render_mesh(path)
    assert view.measure() is not None
    seen = []
    view.measure_changed.connect(lambda reading: seen.append((reading, view.is_showing(path))))
    view.render_mesh(_write(path, _board_parts()))
    assert view.measure() is None and seen == [(None, True)]
    assert view.is_measure_mode()


def test_another_scene_owner_clears_the_measure(board, monkeypatch):
    view, _path = board
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    view._measure_click(1, 1)
    seen = _signals(view.measure_changed)
    view.set_scene_owner("another project")
    assert view.measure() is None and seen == [(None,)]


def test_switching_the_mode_off_clears_and_the_signal_fires_on_a_change_only(board, monkeypatch):
    view, _path = board
    modes = _signals(view.measure_mode_changed)
    view.set_measure_mode(True)
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    view._measure_click(1, 1)
    view.set_measure_mode(False)
    assert modes == [(True,), (False,)] and view.measure() is None


def _left_click(app, view, start, end):
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    button = Qt.MouseButton.LeftButton
    for kind, point in ((QMouseEvent.Type.MouseButtonPress, start),
                        (QMouseEvent.Type.MouseButtonRelease, end)):
        point = QPointF(*point)
        app.sendEvent(view, QMouseEvent(kind, point, QPointF(view.mapToGlobal(point.toPoint())),
                                        button, button, Qt.KeyboardModifier.NoModifier))


def test_a_steady_left_click_measures_a_drag_turns_and_format_mode_gives_way(board, monkeypatch, qapp):
    view, _path = board
    view.format_painter_active = True
    view._component_row_at_widget_point = lambda x, y: 0
    clicked = _signals(view.component_clicked)
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    _left_click(qapp, view, (100, 100), (101, 100))
    assert view.measure()["points"] == (_ON_U1,) and clicked == []
    # A drag is a rotation: no pick at all (the script is empty, a pick would fail).
    _left_click(qapp, view, (100, 100), (160, 100))
    assert view.measure()["points"] == (_ON_U1,)


# ── Item 16: part summary ────────────────────────────────────────────

def test_part_summary_gathers_size_heights_state_provenance_and_uid(view, tmp_path):
    uid = new_component_uid()
    path = _write(tmp_path / "u.preview.json", _board_parts(uid=uid, model_status="confirmed"))
    view.render_mesh(path)
    view.set_part_opacity(0, 0.5)
    summary = view.part_summary(0)
    assert summary["key"] == 0 and summary["names"] == ("Cmp0_SOIC_8_0",)
    assert (summary["size_x_mm"], summary["size_y_mm"], summary["size_z_mm"]) == pytest.approx((4, 4, 1))
    assert (summary["z_min_mm"], summary["z_max_mm"]) == pytest.approx((0.0, 1.0))
    assert summary["z_reference"] == Z_REFERENCE_BOARD_TOP and summary["z_reference_mm"] == pytest.approx(1.6)
    assert summary["visible"] is True and summary["opacity"] == 0.5
    assert summary["provenance"] == view.part_provenance(0)
    assert summary["provenance"]["model_status"] == "confirmed"
    # Row 1 declares no uid: the scene identifies no component.
    assert summary["uid"] is None
    view.set_part_visible("FR4_substrate", False)
    slab = view.part_summary("FR4_substrate")
    assert slab["visible"] is False and slab["uid"] is None and slab["provenance"]["source"] is None
    assert view.part_summary(7) is None and view.part_summary(True) is None


def test_part_summary_names_the_uid_of_an_identified_component(view, tmp_path):
    uid0, uid1 = new_component_uid(), new_component_uid()
    parts = _board_parts(uid=uid0)
    parts[-1]["uid"] = uid1
    view.render_mesh(_write(tmp_path / "ids.preview.json", parts))
    assert view.part_summary(0)["uid"] == uid0 and view.part_summary(1)["uid"] == uid1


# ── A closed viewer ──────────────────────────────────────────────────

def test_a_closed_viewer_answers_nothing_and_never_picks(board, monkeypatch, qapp):
    view, _path = board
    view.set_footprint_overlay(_overlay(_smd()))
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    view._measure_click(1, 1)
    view.close()
    qapp.processEvents()
    _forbid_pickers(monkeypatch)
    measures, modes = _signals(view.measure_changed), _signals(view.measure_mode_changed)
    assert view._measure_click(10, 10) is False
    assert view._surface_pick_at(10, 10) is None
    assert view.measure() is None and view.is_measure_mode() is False
    assert view.part_summary(0) is None and view.footprint_overlay() is None
    assert view.is_footprint_overlay_visible() is False
    view.set_footprint_overlay(_overlay(_smd()))
    view.set_footprint_overlay(None)
    view.set_footprint_overlay_visible(False)
    view.set_measure_mode(False)
    view.set_measure_snap(True)
    view.clear_measure()
    view.set_scene_owner("another project")
    view.fit_view()
    assert measures == [] and modes == []
