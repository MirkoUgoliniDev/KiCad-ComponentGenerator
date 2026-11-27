"""@brief Cross-probing pin <-> pad <-> STEP terminal (item 17).

Selecting a pin in the symbol editor outlines the footprint pads with the same
NUMBER and the STEP terminals that declare it; selecting a pad outlines the
symbol pins. The match is by number as text («A1», «1»), never by name. A
counterpart that does not exist is said in the status bar, never replaced by
another object. A highlight is a view state: the drafts, the undo histories
and the files stay as they were.

Each rule has a positive and a negative case that differ structurally (a
number the other view has / lacks; a scene that declares its terminals / one
that does not). No real VTK pick: the STEP viewer tests drive the public API
on a scene built from a preview file, as tests/test_preview_view_tools.py.
"""
import json
import os

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QPointF  # noqa: E402

from kicadgen.core.package_geometry import PackageGeometry  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.footprint_view import CROSS_PROBE_COLOR, PROBE_ITEM_ROLE  # noqa: E402
from kicadgen.gui.symbol_tab import SymbolTab  # noqa: E402
from test_footprint_pad_drag import PINS, PX, _show  # noqa: E402


@pytest.fixture
def probe(window, qapp, monkeypatch):
    """A SOIC-like package with pads 1-4 and a symbol whose pins are 1, 2, 3 and 9 (9 has no pad)."""
    window = _show(window, qapp, monkeypatch,
                   PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS)))
    rows = [{"pin": number, "name": f"N{number}"} for number in ("1", "2", "3", "9")]
    window.symbol_tab.set_data("SOIC", rows, pad_ids=["1", "2", "3", "4"])
    # CONTRACT CHANGED (review of the M12 fixes, finding 1): the STEP scene is
    # probed in the numbering it was generated with, recorded when its STEP is
    # written; the stand-in scene is declared generated from these pads.
    window._step_probe_keys = window._electrical_pad_keys(window.package_geometry.pins)
    window.messages = []
    monkeypatch.setattr(window.statusBar(), "showMessage", lambda text, *_a: window.messages.append(text))
    return window


def _probe_pads(window):
    """{pad number: scene centre} of the footprint probe outlines on screen."""
    return {item.data(PROBE_ITEM_ROLE): item.sceneBoundingRect().center()
            for item in window._fp_probe_items if item.scene() is window.preview_scene}


def _pad_centres(window):
    """{pad number: scene centre} of the package pads' copper items."""
    return {window.package_geometry.pins[index].number: item.sceneBoundingRect().center()
            for item, index in window._fp_drawn_pad_items}


def _drafts(window):
    """Everything a highlight must leave alone: both drafts and both histories."""
    return (window.symbol_tab.draft_rows(), list(window.symbol_tab._history), window.symbol_tab._history_index,
            window._footprint_edit_state(), len(window._fp_drawings_undo), len(window._fp_drawings_redo))


# ── Symbol -> footprint ────────────────────────────────────────────────────

def test_a_selected_pin_outlines_the_pad_with_its_number_on_the_pad(probe):
    window = probe
    window.symbol_tab._select_pins({"2"}, "2")
    outlines = _probe_pads(window)
    assert set(outlines) == {"2"}
    centre, pad = outlines["2"], _pad_centres(window)["2"]
    assert (round(centre.x(), 3), round(centre.y(), 3)) == (round(pad.x(), 3), round(pad.y(), 3)), \
        "the outline frames the pad of that number"
    assert window._fp_probe_items[0].pen().color().name() == CROSS_PROBE_COLOR
    assert window.messages and "pad 2" in window.messages[-1]


def test_a_pin_without_a_pad_is_said_and_no_other_pad_is_outlined(probe):
    window = probe
    window.symbol_tab._select_pins({"9"}, "9")
    assert _probe_pads(window) == {}, "pad 4 (or any other) is never outlined for pin 9"
    assert "nessun pad numerato 9" in window.messages[-1] and "Tabella pin/pad" in window.messages[-1]


def test_the_match_is_by_number_not_by_name(probe):
    window = probe
    # Pin 1 renamed «4»: selecting it must outline pad 1, never pad 4.
    window.symbol_tab.set_pin_name("1", "4")
    window.symbol_tab._select_pins({"1"}, "1")
    assert set(_probe_pads(window)) == {"1"}


def test_deselecting_the_pin_removes_the_outlines(probe):
    window = probe
    window.symbol_tab._select_pins({"1", "3"}, "1")
    assert set(_probe_pads(window)) == {"1", "3"}
    window.symbol_tab.clear_selection()
    assert _probe_pads(window) == {}


def test_a_highlight_changes_no_draft_no_history_and_no_framing(probe):
    window = probe
    before = _drafts(window)
    frame = window._preview_framing_rect()
    window.symbol_tab._select_pins({"2"}, "2")
    assert _probe_pads(window)
    assert window._preview_framing_rect() == frame, "the outlines are never framed"
    window._draw_preview()
    assert set(_probe_pads(window)) == {"2"}, "a redraw draws the probe again"
    after = _drafts(window)
    assert after[0] == before[0] and after[3:] == before[3:]
    assert after[1] == before[1] and after[2] == before[2]


def test_the_outline_is_no_pick_target(probe):
    window = probe
    window.symbol_tab._select_pins({"2"}, "2")
    point = window.preview_view.mapFromScene(QPointF(3.0 * PX, -2.0 * PX))
    target = window.preview_view.press_target(point)
    assert target is not None and target[0] == "pad", "the pad under the outline is still taken"


# ── Footprint -> symbol ────────────────────────────────────────────────────

def test_a_selected_pad_rings_the_pin_with_its_number(probe):
    window = probe
    window._select_footprint_pad(2)  # pad «3»
    assert window.symbol_tab.probed_pins() == ["3"]
    rings = [item.data(PROBE_ITEM_ROLE) for item in window.symbol_tab._probe_items]
    assert rings == ["3"]
    assert window.symbol_tab.selected_pin_numbers() == [], "the probe is not a selection"
    assert "pin 3" in window.messages[-1]


def test_a_pad_without_a_pin_is_said_and_no_pin_is_ringed(probe):
    window = probe
    # A pad added in the footprint draft (number 5) has no symbol pin yet.
    index = window._add_package_pad_at(0.0, 4.0, edit=False)
    window._select_footprint_pad(index)
    assert window.package_geometry.pins[index].number == "5"
    assert window.symbol_tab.probed_pins() == [] and window.symbol_tab._probe_items == []
    # The new pad is selected by the command itself, which then reports «Pad 5 aggiunto.».
    assert any("nessun pin numerato 5" in message for message in window.messages)


def test_a_selection_in_the_symbol_takes_over_the_pad_probe(probe):
    window = probe
    window._select_footprint_pad(0)
    assert window.symbol_tab.probed_pins() == ["1"]
    window.symbol_tab._select_pins({"2"}, "2")
    assert window.symbol_tab.probed_pins() == [], "the user's own selection drops the rings"
    assert set(_probe_pads(window)) == {"2"}


def test_a_project_switch_drops_the_probe(probe):
    window = probe
    window.symbol_tab._select_pins({"2"}, "2")
    window._clear_cross_probe()
    assert window._probe_state() == (None, ()) and _probe_pads(window) == {}


# ── The STEP viewer through the window ────────────────────────────────────

def test_the_viewer_is_asked_only_while_its_tab_is_shown(probe):
    window = probe
    asked = []
    window.preview_3d.probe_answer = lambda numbers: asked.append(("answer", tuple(numbers))) or {
        "found": list(numbers), "missing": [], "declared": True}
    window.preview_3d.set_probe_pins = lambda numbers: asked.append(("draw", tuple(numbers))) or {
        "found": list(numbers), "missing": [], "declared": True}
    window.symbol_tab._select_pins({"2"}, "2")
    assert asked == [("answer", ("2",))], "hidden tab: read only, nothing drawn"
    assert "terminali 2" in window.messages[-1]
    asked.clear()
    window.tabs.setCurrentIndex(gui.TAB_MODEL_3D)
    window._apply_3d_probe()
    assert ("draw", ("2",)) in asked


def test_a_scene_without_terminal_identity_is_said(probe):
    window = probe
    window.preview_3d.probe_answer = lambda numbers: {"found": [], "missing": list(numbers), "declared": False}
    window.symbol_tab._select_pins({"1"}, "1")
    assert "non dichiara il numero dei terminali" in window.messages[-1]


# ── SymbolTab on its own ───────────────────────────────────────────────────

def test_symbol_set_probe_pins_rings_existing_pins_only(qapp):
    tab = SymbolTab()
    try:
        tab.set_data("X", [{"pin": "A1", "name": "IN"}, {"pin": "1", "name": "OUT"}])
        found, missing = tab.set_probe_pins(["A1", "B7"])
        assert (found, missing) == (["A1"], ["B7"])
        assert [item.data(PROBE_ITEM_ROLE) for item in tab._probe_items] == ["A1"]
        history = list(tab._history)
        tab.set_probe_pins([])
        assert tab._probe_items == [] and tab._history == history
    finally:
        tab.close()
        tab.deleteLater()


def test_symbol_selection_signal_tells_changes_once(qapp):
    tab = SymbolTab()
    try:
        tab.set_data("X", [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}])
        told = []
        tab.pins_selection_changed.connect(told.append)
        tab._select_pins({"2"}, "2")
        tab._draw(tab._symbol)  # same selection: nothing told again
        tab.clear_selection()
        assert told == [["2"], []]
    finally:
        tab.close()
        tab.deleteLater()


# ── Preview3DVtk: terminals declared by the preview file ──────────────────

_BOX = [[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6], [0, 4, 5], [0, 5, 1],
        [1, 5, 6], [1, 6, 2], [2, 6, 7], [2, 7, 3], [3, 7, 4], [3, 4, 0]]


def _part(name, bounds, **fields):
    x0, x1, y0, y1, z0, z1 = bounds
    vertices = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]
    return dict(name=name, color="#808080", vertices=vertices, triangles=_BOX, **fields)


@pytest.fixture
def viewer(qapp):
    pytest.importorskip("pyvistaqt")
    from kicadgen.gui.preview_3d_vtk import Preview3DVtk
    view = Preview3DVtk()
    view.resize(400, 300)
    view.show()
    qapp.processEvents()
    yield view
    view.close()
    qapp.processEvents()


def _write(path, parts):
    from kicadgen.gui.preview_3d_vtk import PREVIEW_ROLES_FIELD
    path.write_text(json.dumps({"parts": parts, PREVIEW_ROLES_FIELD: True}), encoding="utf-8")
    return path


def test_viewer_outlines_the_declared_terminal_of_a_pin(viewer, tmp_path):
    path = _write(tmp_path / "part.preview.json", [
        _part("Body", (0, 4, 0, 4, 0, 2)),
        _part("Pin1", (0, 1, 0, 1, -3, 0), pin="1"),
        _part("PinA1", (3, 4, 3, 4, -3, 0), pin="A1")])
    viewer.render_mesh(path)
    answer = viewer.set_probe_pins(["A1", "7"])
    assert answer == {"found": ["A1"], "hidden": [], "missing": ["7"], "declared": True}
    assert len(viewer._probe_outlines) == 1
    x0, x1, y0, y1, _z0, _z1 = viewer._probe_outlines[0].GetBounds()
    assert x0 < 3 and x1 > 4 and y0 < 3 and y1 > 4, "the outline surrounds contact A1, not contact 1"
    # Kept across scenes: the same file written again is drawn again with the probe.
    os.utime(path, ns=(path.stat().st_mtime_ns + 10 ** 9,) * 2)
    viewer.render_mesh(path)
    assert viewer.probed_terminals() == ("A1", "7") and len(viewer._probe_outlines) == 1


def test_viewer_without_declared_terminals_highlights_nothing(viewer, tmp_path):
    viewer.render_mesh(_write(tmp_path / "board.preview.json", [
        _part("FR4_substrate", (0, 10, 0, 10, 0, 1.6), role="board"),
        _part("Cmp0_chip_R_0_0", (2, 4, 2, 3, 1.6, 2.2), source_row=0, component_index=0)]))
    answer = viewer.set_probe_pins(["1"])
    assert answer == {"found": [], "hidden": [], "missing": ["1"], "declared": False}
    assert viewer._probe_outlines == []


def test_viewer_answer_without_a_scene_is_none(viewer):
    assert viewer.probe_answer(["1"]) is None
