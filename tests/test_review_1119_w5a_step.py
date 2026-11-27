"""@brief Fixes of the W5a review in the «Modello STEP» tab: overlay source and memo, body panel.

- L4: the overlay is drawn from the APPLIED package while the .kicad_mod on
  disk is behind it (a rewrite pending or failed), from the file otherwise;
  a draft is never drawn;
- L10: the overlay memo is keyed on the file's content, so a rewrite of the
  same size within the drive's timestamp resolution is seen, and the same
  content is not rebuilt;
- L9: the body panel follows its body by uid after a regeneration that
  deleted or reordered rows, and closes with a note when the body is gone;
  a scene without uids keeps the row key (declared fallback).
No VTK: the Qt stand-in of tests/test_3d_overlay_measure_window.py with the
identity readers added. No AI, no network, no FreeCAD.
"""
import os

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")

from kicadgen.core.package_geometry import PackageGeometry  # noqa: E402
from kicadgen.generators.package import build_package  # noqa: E402
from test_footprint_pad_drag import PINS  # noqa: E402
from tests.test_3d_overlay_measure_window import MeasureViewer  # noqa: E402
from tests.test_3d_view_tools_window import BODY, Bounds, _scene  # noqa: E402


def _log(window):
    return " | ".join(str(line) for line in window._log_lines)


OTHER_BODY = Bounds(7.0, 5.0, 2.0, 0.0, 2.0, "board_top", 1.6)


class UidViewer(MeasureViewer):
    """The measuring stand-in plus the component identities of the scene (`part_uid`, `part_key_for_uid`)."""

    def part_uid(self, key):
        return self.uids.get(key) if type(key) is int else None

    def part_key_for_uid(self, uid):
        return next((key for key, known in self.uids.items() if known == uid), None)


@pytest.fixture
def step_window(window):
    fake = UidViewer()
    window._install_preview_3d(fake)
    window.package_geometry = PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS))
    return window, fake


def _write_three_pad_file(window):
    path = window._footprint_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    three = PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS)[:3])
    path.write_text(build_package(three).render(), encoding="utf-8")
    return path


@pytest.mark.parametrize("flag", ["_fp_file_stale", "_fp_rewrite_dirty", "_fp_rewrite_pending"])
def test_a_file_behind_the_applied_state_draws_the_applied_package(step_window, flag):
    window, viewer = step_window
    _write_three_pad_file(window)
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {0: BODY})
    assert window._footprint_overlay_source()[0] == "file" and len(viewer.overlay.pads) == 3
    setattr(window, flag, True)
    try:
        assert window._footprint_overlay_source()[0] == "package"
        window._refresh_3d_scene_info()
        assert len(viewer.overlay.pads) == len(PINS), "the applied package, not the stale file"
    finally:
        setattr(window, flag, False)
    window._refresh_3d_scene_info()
    assert len(viewer.overlay.pads) == 3, "negative: back to the file once it is current"


def test_a_stale_file_draws_the_applied_pads_never_the_draft(step_window):
    window, viewer = step_window
    _write_three_pad_file(window)
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {0: BODY})
    window._edit_footprint_draft({"package_pins": list(PINS)[:2]})      # a draft deleting two pads
    window._fp_file_stale = True
    window._refresh_3d_scene_info()
    assert len(viewer.overlay.pads) == len(PINS), "applied: four pads; the draft's two never drawn"


def test_the_overlay_memo_sees_a_same_size_rewrite_within_the_timestamp(step_window):
    window, viewer = step_window
    path = _write_three_pad_file(window)
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {0: BODY})
    first = viewer.overlay
    stat = path.stat()
    text = path.read_text(encoding="utf-8")
    at = text.index("(at ", text.index("(pad "))
    digit = next(i for i in range(at + 4, at + 30) if text[i].isdigit() and text[i] != "9")
    changed = text[:digit] + str(int(text[digit]) + 1) + text[digit + 1:]
    assert len(changed) == len(text)
    path.write_text(changed, encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))              # a coarse clock: same mtime
    window._refresh_3d_scene_info()
    assert viewer.overlay is not first, "same size, same mtime, other content: rebuilt"
    second = viewer.overlay
    path.write_text(changed, encoding="utf-8")                           # negative: same content again
    window._refresh_3d_scene_info()
    assert viewer.overlay is second


def test_the_body_panel_follows_its_uid_and_closes_when_the_body_is_gone(step_window):
    window, viewer = step_window
    a, b = "a" * 32, "b" * 32
    viewer.uids = {0: a, 1: b}
    _scene(window, viewer, {0: BODY, 1: OTHER_BODY})
    window._show_3d_part_panel(1)

    def shown():
        return " | ".join(label.text() for label in window.part_panel_3d.findChildren(type(window.label_3d_status)))
    assert "7.00 × 5.00 × 2.00 mm" in shown()
    # A regeneration deleted row 0: body b is now row 0, and row 1 does not exist.
    viewer.uids = {0: b}
    _scene(window, viewer, {0: OTHER_BODY})
    assert not window.part_panel_3d.isHidden() and "7.00 × 5.00 × 2.00 mm" in shown()
    assert window._part_panel_3d_key == 0
    # Reordered: row 1 is now ANOTHER body at the old key of b; the panel stays on b.
    viewer.uids = {0: b, 1: a}
    _scene(window, viewer, {0: OTHER_BODY, 1: BODY})
    assert "7.00 × 5.00 × 2.00 mm" in shown()
    # b gone: closed, with a note.
    viewer.uids = {0: a}
    _scene(window, viewer, {0: BODY})
    assert window.part_panel_3d.isHidden()
    assert "Il corpo scelto non è più nel modello sullo schermo." in _log(window)


def test_a_scene_without_uids_keeps_the_row_key(step_window):
    """Negative (declared fallback): no identities, the row key is all there is; the panel stays open."""
    window, viewer = step_window
    _scene(window, viewer, {0: BODY, 1: OTHER_BODY})
    window._show_3d_part_panel(1)
    _scene(window, viewer, {0: OTHER_BODY})
    assert not window.part_panel_3d.isHidden() and window._part_panel_3d_key == 1
