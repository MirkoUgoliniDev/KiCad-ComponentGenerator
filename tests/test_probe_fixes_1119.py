"""@brief Cross-probe fixes of the review of W5b (item 17), symbol and STEP viewer sides.

Each rule has a positive case and a negative twin that differ for a
structural reason:

- probe 4: after ANOTHER view took the probe over (a non-empty
  `set_probe_pins`), re-selecting the pin already selected in the symbol is
  told again and takes the probe back; without a takeover, the same
  selection is told once; an empty request arms nothing;
- probe 6: the symbol keeps the REQUESTED numbers and decides the rings at
  draw time, so a pin that appears later is ringed, a number that never
  becomes a pin is not, and no drawn symbol answers None;
- probe 7: the STEP viewer probes only the terminals the preview file
  DECLARES (`pin` field); a contact known only by its «Pin<n>» object name
  keeps its label but is never highlighted;
- probe 8: `canvas_measure.bounds_without_measures` skips the probe items,
  so the scene rect of a drag that changed nothing is not grown by the rings,
  while an ordinary item of the same place is framed.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QRectF  # noqa: E402
from PyQt6.QtWidgets import QGraphicsRectItem, QGraphicsScene  # noqa: E402

from kicadgen.gui.canvas_measure import bounds_without_measures  # noqa: E402
from kicadgen.gui.footprint_view import PROBE_ITEM_ROLE  # noqa: E402
from kicadgen.gui.preview_3d_vtk import _declared_pin_number, _part_pin_number  # noqa: E402
from kicadgen.gui.symbol_tab import SymbolTab  # noqa: E402
from test_cross_probe import _part, _write, probe  # noqa: E402,F401 - `probe` is a fixture


def _tab(numbers=("1", "2")):
    """A symbol tab with one pin per number."""
    tab = SymbolTab()
    tab.resize(1000, 700)
    tab.set_data("X", [{"pin": number, "name": f"N{number}"} for number in numbers])
    return tab


def _close(tab):
    tab.close()
    tab.deleteLater()


# ── Probe 4: re-selecting the same pin takes the probe back ───────────────

def test_after_another_view_took_the_probe_the_same_pin_is_told_again(qapp):
    tab = _tab()
    try:
        told = []
        tab.pins_selection_changed.connect(told.append)
        tab._select_pins({"2"}, "2")
        tab.set_probe_pins(["1"])  # the footprint selected pad 1: its probe now
        tab._draw(tab._symbol)  # a redraw is no user action: nothing told
        assert told == [["2"]]
        tab._select_pins({"2"}, "2")
        assert told == [["2"], ["2"]], "the same pin, selected again, takes the probe back"
        assert tab.probed_pins() == [], "the user's own selection drops the rings"
    finally:
        _close(tab)


def test_without_a_takeover_the_same_selection_is_told_once(qapp):
    tab = _tab()
    try:
        told = []
        tab.pins_selection_changed.connect(told.append)
        tab._select_pins({"2"}, "2")
        # An empty request is no takeover: the probe dropped, or this editor's own.
        tab.set_probe_pins([])
        tab._select_pins({"2"}, "2")
        assert told == [["2"]]
    finally:
        _close(tab)


def test_window_reselecting_the_pin_after_a_pad_probe_makes_the_symbol_the_source(probe):
    window = probe
    window.symbol_tab._select_pins({"2"}, "2")
    assert window._probe_state()[0] == "symbol"
    window._select_footprint_pad(2)  # pad «3»
    assert window._probe_state() == ("footprint", ("3",))
    window.symbol_tab._select_pins({"2"}, "2")
    assert window._probe_state() == ("symbol", ("2",)), "the symbol took the probe back"


# ── Probe 6: requested numbers kept, rings decided at draw time ───────────

def test_a_pin_that_appears_after_the_request_gets_its_ring(qapp):
    tab = _tab(("1", "2"))
    try:
        assert tab.set_probe_pins(["3"]) == ([], ["3"])
        assert tab._probe_items == []
        tab.set_data("X", [{"pin": number, "name": f"N{number}"} for number in ("1", "2", "3")])
        assert tab.probed_pins() == ["3"]
        assert [item.data(PROBE_ITEM_ROLE) for item in tab._probe_items] == ["3"]
    finally:
        _close(tab)


def test_a_number_that_never_becomes_a_pin_is_never_ringed(qapp):
    tab = _tab(("1", "2"))
    try:
        tab.set_probe_pins(["4"])
        tab.set_data("X", [{"pin": number, "name": f"N{number}"} for number in ("1", "2", "3")])
        assert tab.probed_pins() == [] and tab._probe_items == []
        assert tab._probe_split() == ([], ["4"])
    finally:
        _close(tab)


def test_without_a_drawn_symbol_nothing_is_found_nor_missing(qapp):
    tab = SymbolTab()
    try:
        assert tab.set_probe_pins(["1"]) is None
        assert tab.probed_pins() == []
    finally:
        _close(tab)


# ── Probe 7: only declared terminals are probed ───────────────────────────

def test_a_declared_pin_field_is_the_identity_and_an_object_name_is_not():
    assert _declared_pin_number({"name": "Pin001", "pin": "1"}) == "1"
    assert _declared_pin_number({"name": "Pin001"}) is None, "FreeCAD's suffix of a duplicate «Pin1»"
    assert _declared_pin_number({"name": "Pin1", "pin": True}) is None, "a bool is no number"
    # The labels keep the declared fallback; only the probe refuses it.
    assert _part_pin_number({"name": "Pin001"}) == "001"


@pytest.fixture
def viewer(qapp):
    """A shown STEP viewer (as tests/test_cross_probe.py)."""
    pytest.importorskip("pyvistaqt")
    from kicadgen.gui.preview_3d_vtk import Preview3DVtk
    view = Preview3DVtk()
    view.resize(400, 300)
    view.show()
    qapp.processEvents()
    yield view
    view.close()
    qapp.processEvents()


def test_a_contact_known_only_by_its_name_is_labelled_but_never_probed(viewer, tmp_path):
    viewer.render_mesh(_write(tmp_path / "part.preview.json", [
        _part("Body", (0, 4, 0, 4, 0, 2)),
        _part("Pin1", (0, 1, 0, 1, -3, 0), pin="1"),
        _part("Pin3", (3, 4, 3, 4, -3, 0))]))
    assert {str(anchor[0]) for anchor in viewer._pin_label_anchors} == {"1", "3"}, "both labelled"
    answer = viewer.set_probe_pins(["3", "1"])
    assert answer == {"found": ["1"], "hidden": [], "missing": ["3"], "declared": True}
    assert len(viewer._probe_outlines) == 1
    x0, x1, _y0, _y1, _z0, _z1 = viewer._probe_outlines[0].GetBounds()
    assert x1 < 3, "the outline is contact 1's, never the name-only contact 3"


# ── Probe 8: probe items never frame ──────────────────────────────────────

def test_bounds_skip_a_probe_item_but_frame_an_ordinary_one(qapp):
    scene = QGraphicsScene()
    near = QGraphicsRectItem(QRectF(0, 0, 10, 10))
    scene.addItem(near)
    far = QGraphicsRectItem(QRectF(100, 100, 5, 5))
    scene.addItem(far)
    assert bounds_without_measures(scene).right() >= 105, "an ordinary item is framed"
    far.setData(PROBE_ITEM_ROLE, "7")
    assert bounds_without_measures(scene) == near.sceneBoundingRect(), \
        "the same item as a probe highlight is not"


def test_a_drag_that_changed_nothing_does_not_grow_the_scene_by_the_rings(qapp):
    tab = _tab(("1", "2"))
    try:
        scene = tab.view.scene()
        tab.set_probe_pins(["1"])
        assert tab._probe_items, "pin 1 is ringed"
        rect = scene.sceneRect()
        ring = tab._probe_items[0].sceneBoundingRect()
        assert not rect.adjusted(35, 35, -35, -35).contains(ring), \
            "the ring reaches past the symbol's own bounds (what made the rect grow)"
        tab._settle_after_gesture()  # the end of a drag that moved nothing
        assert scene.sceneRect() == rect
    finally:
        _close(tab)
