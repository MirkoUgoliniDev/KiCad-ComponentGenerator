"""@brief «Modello STEP» tab: footprint under the model, two-point measure, body panel (items 16 and 18 wired).

The viewer API (`Preview3DVtk.set_footprint_overlay`, `set_measure_mode`,
`measure()`, `part_summary`...) is wired into the window here. No VTK: the
Qt stand-in of tests/test_3d_view_tools_window.py, extended with that API;
a real pick or render crashes natively offscreen.

Each rule has a positive and a negative case that differ structurally:

- «Footprint sotto il modello» is an icon toggle remembered like the
  projection; checked, the overlay is built from the applied .kicad_mod
  when it exists (read with the anchor's model offset), else from the
  package; an empty scene gets none; an unreadable file removes it and
  says why; a project switch clears it;
- «Misura» drives the viewer's mode both ways (a second Escape unchecks the
  button) and «Aggancia ai vertici» only while measuring; the status line
  says «scegli il secondo punto» after one point and the distance, ΔX/ΔY/ΔZ
  and both heights (board top or seating plane) after two;
- «Proprietà elemento…» in a body's menu opens the side panel with its
  sizes, heights and provenance, an estimated height marked, the uid never
  shown; a body no longer on screen says so; a project switch closes it.
No AI, no network, no FreeCAD.
"""
import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")

from PyQt6.QtCore import pyqtSignal  # noqa: E402

from kicadgen.core.footprint_overlay import FootprintOverlay  # noqa: E402
from kicadgen.core.package_geometry import PackageGeometry  # noqa: E402
from kicadgen.generators.package import build_package  # noqa: E402
from test_footprint_pad_drag import PINS  # noqa: E402
from tests.test_3d_view_tools_window import BOARD, BODY, FakeViewer, _menus, _scene  # noqa: E402


class MeasureViewer(FakeViewer):
    """The view-tool stand-in plus the overlay, measure and part summary API of items 16 and 18."""

    measure_changed = pyqtSignal(object)
    measure_mode_changed = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.overlay = None
        self.overlay_visible = True
        self.measuring = False
        self.snap = False
        self.reading = None
        self.uids = {}

    def set_footprint_overlay(self, overlay):
        self.overlay = overlay

    def footprint_overlay(self):
        return self.overlay

    def set_footprint_overlay_visible(self, visible):
        self.overlay_visible = bool(visible)

    def is_footprint_overlay_visible(self):
        return self.overlay_visible

    def set_measure_mode(self, enabled):
        if bool(enabled) == self.measuring:
            return
        self.measuring = bool(enabled)
        if not enabled:
            self.clear_measure()
        self.measure_mode_changed.emit(self.measuring)

    def is_measure_mode(self):
        return self.measuring

    def set_measure_snap(self, enabled):
        self.snap = bool(enabled)

    def measure(self):
        return self.reading

    def clear_measure(self):
        had, self.reading = self.reading is not None, None
        if had:
            self.measure_changed.emit(None)

    def pick(self, *points, reference="board_top"):
        """Pretend the user picked `points` (model frame); heights above 1.6 mm on a board."""
        base = 1.6 if reference == "board_top" else 0.0
        reading = {"points": points, "parts": (None,) * len(points), "snapped": (False,) * len(points),
                   "heights_mm": tuple(p[2] - base for p in points), "z_reference": reference,
                   "z_reference_mm": base, "complete": len(points) == 2,
                   "distance_mm": None, "dx_mm": None, "dy_mm": None, "dz_mm": None}
        if len(points) == 2:
            delta = [b - a for a, b in zip(*points)]
            reading.update(distance_mm=sum(d * d for d in delta) ** 0.5, dx_mm=delta[0], dy_mm=delta[1],
                           dz_mm=delta[2])
        self.reading = reading
        self.measure_changed.emit(reading)

    def part_summary(self, key):
        if key not in self.parts:
            return None
        bounds = self.parts[key]
        summary = {"key": key, "names": (str(key),), "uid": self.uids.get(key), "visible": key not in self.hidden,
                   "opacity": self.opacity.get(key, 1.0), "provenance": self.part_provenance(key)}
        summary.update(bounds._asdict())
        return summary


@pytest.fixture
def viewer(window):  # noqa: F811
    """The window with the measuring stand-in installed in the 3D tab, and a four-pad package."""
    fake = MeasureViewer()
    window._install_preview_3d(fake)
    window.package_geometry = PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS))
    return fake


# ── Item 18: footprint under the model ───────────────────────────────────

def test_the_overlay_toggle_is_remembered_and_draws_the_package_without_a_file(window, viewer):
    button = window.chk_footprint_overlay_3d
    assert button.isCheckable() and not button.icon().isNull() and not button.isChecked()
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY})
    assert viewer.overlay is None, "off by default: nothing built"
    button.setChecked(True)
    assert window._config[window.FOOTPRINT_OVERLAY_KEY] is True and viewer.overlay_visible
    assert isinstance(viewer.overlay, FootprintOverlay) and len(viewer.overlay.pads) == len(PINS)
    button.setChecked(False)
    assert not viewer.overlay_visible and window._config[window.FOOTPRINT_OVERLAY_KEY] is False


def test_an_empty_scene_gets_no_overlay(window, viewer):
    """Negative: the toggle on, nothing on screen: no footprint drawn alone."""
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {})
    assert viewer.overlay is None


def test_the_applied_file_is_drawn_first_and_followed_when_rewritten(window, viewer):
    path = window._footprint_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    three = PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS)[:3])
    path.write_text(build_package(three).render(), encoding="utf-8")
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {0: BODY})
    assert window._footprint_overlay_source()[0] == "file"
    assert len(viewer.overlay.pads) == 3, "the file's pads, not the package's four"
    first = viewer.overlay
    window._refresh_3d_scene_info()
    assert viewer.overlay is first, "unchanged file: not rebuilt"
    path.write_text(build_package(window.package_geometry).render() + "\n", encoding="utf-8")
    window._refresh_3d_scene_info()
    assert len(viewer.overlay.pads) == 4


def test_an_unreadable_file_removes_the_overlay_and_says_why(window, viewer):
    """Negative: a .kicad_mod that is no footprint is never drawn from the package instead."""
    path = window._footprint_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not a footprint", encoding="utf-8")
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {0: BODY})
    assert viewer.overlay is None
    assert any("Footprint sotto il modello non disponibile" in str(line) for line in window._log_lines)


def test_a_project_switch_clears_overlay_measure_and_panel(window, viewer):
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {0: BODY})
    window.chk_measure_3d.setChecked(True)
    viewer.pick((0.0, 0.0, 2.0))
    window._show_3d_part_panel(0)
    # `isHidden`: the panel's own state (the 3D tab itself is not the current page here).
    assert viewer.overlay is not None and viewer.reading is not None and not window.part_panel_3d.isHidden()
    window._claim_3d_scene_owner()
    assert viewer.overlay is None and viewer.reading is None
    assert window.part_panel_3d.isHidden()


# ── Item 16: two-point measure ───────────────────────────────────────────

def test_the_measure_toggle_drives_the_viewer_both_ways(window, viewer):
    button, snap = window.chk_measure_3d, window.chk_measure_snap_3d
    assert not snap.isEnabledTo(snap.parentWidget()), "no snap without the measure"
    button.setChecked(True)
    assert viewer.measuring and snap.isEnabledTo(snap.parentWidget())
    assert "clic su un punto del modello" in window.label_3d_measure.text()
    snap.setChecked(True)
    assert viewer.snap
    viewer.set_measure_mode(False)        # the viewer's second Escape
    assert not button.isChecked() and window.label_3d_measure.isHidden()


def test_the_status_line_reads_one_point_then_the_distance(window, viewer):
    window.chk_measure_3d.setChecked(True)
    viewer.pick((0.0, 0.0, 2.6))
    text = window.label_3d_measure.text()
    assert "scegli il secondo punto" in text and "1.00 mm sopra la faccia superiore della scheda" in text
    viewer.pick((0.0, 0.0, 2.6), (3.0, 4.0, 2.6))
    text = window.label_3d_measure.text()
    assert "distanza 5.00 mm" in text and "ΔX 3.00" in text and "ΔY 4.00" in text and "ΔZ 0.00" in text
    assert "scegli il secondo punto" not in text
    # Negative of the reference: a model without board is measured from its seating plane.
    viewer.pick((0.0, 0.0, 1.0), (0.0, 0.0, 3.0), reference="seating_plane")
    assert "sopra il piano di appoggio" in window.label_3d_measure.text()


# ── Item 16: body panel ──────────────────────────────────────────────────

def test_the_body_menu_opens_the_panel_with_the_estimated_height_marked(window, viewer, monkeypatch):
    _scene(window, viewer, {"FR4_substrate": BOARD}, {"FR4_substrate": {"height_estimated": True,
                                                                        "height_source": "photo"}})
    viewer.uids["FR4_substrate"] = "f" * 32
    _menus(monkeypatch, choose="Proprietà elemento…")
    viewer.under_pointer = "FR4_substrate"
    window._show_part_menu("FR4_substrate", None)
    assert not window.part_panel_3d.isHidden()
    texts = [label.text() for label in window.part_panel_3d.findChildren(type(window.label_3d_status))]
    joined = " | ".join(texts)
    assert "30.00 × 20.00 × 1.60 mm" in joined and "stimata (photo)" in joined
    assert "f" * 32 not in joined, "the uid is never shown"
    # Negative: a declared height is not called an estimate.
    viewer.provenance["FR4_substrate"] = {"height_estimated": False}
    window._refresh_3d_part_panel()
    joined = " | ".join(label.text() for label in window.part_panel_3d.findChildren(type(window.label_3d_status)))
    assert "dichiarata" in joined and "stimata" not in joined


def test_a_body_gone_from_the_scene_is_said_and_close_hides(window, viewer):
    _scene(window, viewer, {0: BODY})
    window._show_3d_part_panel(0)
    _scene(window, viewer, {})
    joined = " | ".join(label.text() for label in window.part_panel_3d.findChildren(type(window.label_3d_status)))
    assert "non è più nel modello" in joined
    window._hide_3d_part_panel()
    assert window.part_panel_3d.isHidden()
