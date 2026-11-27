"""@brief Fixes of the M8 review in the «Modello STEP» tab: body panel across a cleared scene, overlay of a file behind.

- finding 2: the body panel keeps its uid while the scene has nothing to
  judge (a parameter edit clears it, `clear_preview`) and shows its empty
  text; the same body coming back is shown again; it closes only when a
  scene WITH identities no longer has the uid (a scene without component
  rows included); a scene whose rows carry no uid keeps the row key;
- finding 3: a pin header (or castellated module) file behind the applied
  state is never read with the current anchor's offset: the applied
  footprint is rebuilt in memory, or no overlay is shown with the reason in
  the log; a rewrite in flight (flags consumed, worker not finished) counts
  as behind until the generation ends.
No VTK: the Qt stand-ins of tests/test_3d_overlay_measure_window.py and
tests/test_review_1119_w5a_step.py. No AI, no network, no FreeCAD.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")

from kicadgen.generators.pin_header import build_pin_header  # noqa: E402
from tests.test_3d_view_tools_window import BODY, BOARD, _scene  # noqa: E402
from tests.test_review_1119_w5a_step import OTHER_BODY, UidViewer, _log, step_window  # noqa: E402,F401


class ClearingViewer(UidViewer):
    """The identity stand-in whose `clear_preview` empties the scene, as the real viewer does."""

    def clear_preview(self):
        super().clear_preview()
        self.parts, self.uids = {}, {}


def _shown(window):
    return " | ".join(label.text() for label in window.part_panel_3d.findChildren(type(window.label_3d_status))
                      if label.isVisibleTo(window.part_panel_3d))


A, B = "a" * 32, "b" * 32


@pytest.fixture
def clearing(step_window):
    window, _old = step_window
    fake = ClearingViewer()
    window._install_preview_3d(fake)
    window._last_mesh_path = None
    fake.uids = {0: A, 1: B}
    _scene(window, fake, {0: BODY, 1: OTHER_BODY})
    window._show_3d_part_panel(1)
    assert "7.00 × 5.00 × 2.00 mm" in _shown(window)
    return window, fake


def test_a_parameter_edit_keeps_the_panel_on_its_body(clearing):
    window, viewer = clearing
    # A parameter edit redraws the parametric preview: the scene is cleared first.
    window._draw_preview_3d()
    assert "clear" in viewer.events and viewer.parts == {}
    assert not window.part_panel_3d.isHidden(), "nothing to judge: the panel stays"
    assert window._part_panel_3d_uid == B
    # CONTRACT CHANGED (review R1, L5): a cleared scene never says the body
    # is gone from it. CONTRACT CHANGED again (review R3, L3): with no STEP
    # job running it says nothing is shown either, never «in aggiornamento»
    # (updating), which only a running job may promise
    # (tests/test_review_r3_m12_1119.py).
    assert "Nessuna selezione" in _shown(window)
    assert "Modello STEP in aggiornamento" not in _shown(window)
    assert "Il corpo scelto non è più nel modello sullo schermo." not in _shown(window)
    assert "Il corpo scelto non è più nel modello sullo schermo." not in _log(window), "no closing note"
    # The same body comes back, at another row: shown again.
    viewer.uids = {0: B}
    _scene(window, viewer, {0: OTHER_BODY})
    assert not window.part_panel_3d.isHidden() and window._part_panel_3d_key == 0
    assert "7.00 × 5.00 × 2.00 mm" in _shown(window)


@pytest.mark.parametrize("parts, uids", [({0: BODY}, {0: A}), ({"Board": BOARD}, {})],
                         ids=["other component", "no component row"])
def test_a_scene_with_identities_without_the_uid_closes_the_panel(clearing, parts, uids):
    window, viewer = clearing
    window._draw_preview_3d()
    assert not window.part_panel_3d.isHidden()
    viewer.uids = dict(uids)
    _scene(window, viewer, parts)
    assert window.part_panel_3d.isHidden()
    assert "Il corpo scelto non è più nel modello sullo schermo." in _log(window)


def test_a_scene_without_uids_after_a_clear_keeps_the_row_key(clearing):
    """Negative (declared fallback): rows without identities cannot say the body is gone; the row key is used."""
    window, viewer = clearing
    window._draw_preview_3d()
    viewer.uids = {}
    _scene(window, viewer, {0: BODY, 1: OTHER_BODY})
    assert not window.part_panel_3d.isHidden() and window._part_panel_3d_key == 1
    assert "7.00 × 5.00 × 2.00 mm" in _shown(window)


# ── Finding 3: a header file behind ──────────────────────────────────────

@pytest.fixture
def header(step_window):
    """A pin header project (no package) with a .kicad_mod of ANOTHER pad count on disk."""
    window, viewer = step_window
    window.package_geometry = None
    params, host = window._footprint_inputs_now()
    applied = len(build_pin_header(host).pads)
    path = window._footprint_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    older = replace(host, cols=host.cols + 1)
    path.write_text(build_pin_header(older).render(), encoding="utf-8")
    on_disk = len(build_pin_header(older).pads)
    assert on_disk != applied
    window.chk_footprint_overlay_3d.setChecked(True)
    _scene(window, viewer, {0: BODY})
    return window, viewer, applied, on_disk


def test_a_header_file_behind_is_drawn_from_the_applied_footprint(header):
    window, viewer, applied, on_disk = header
    assert window._footprint_overlay_source()[0] == "file" and len(viewer.overlay.pads) == on_disk
    window._fp_rewrite_dirty = True
    try:
        assert window._footprint_overlay_source()[0] == "params"
        window._refresh_3d_scene_info()
        assert len(viewer.overlay.pads) == applied, "rebuilt in memory, never the old file"
    finally:
        window._fp_rewrite_dirty = False
    window._refresh_3d_scene_info()
    assert len(viewer.overlay.pads) == on_disk, "negative: the file once it is current"


def test_a_header_that_does_not_rebuild_shows_no_overlay_and_says_why(header, monkeypatch):
    window, viewer, _applied, _on_disk = header
    window._fp_rewrite_dirty = True

    def refused():
        raise ValueError("passo non valido")
    monkeypatch.setattr(window, "_footprint_inputs_now", refused)
    try:
        window._refresh_3d_scene_info()
        assert viewer.overlay is None, "never the file read with the current anchor"
        assert "non contiene ancora le ultime modifiche applicate" in _log(window)
        assert "passo non valido" in _log(window)
    finally:
        window._fp_rewrite_dirty = False


def test_a_rewrite_in_flight_counts_as_behind_until_the_generation_ends(header, monkeypatch):
    window, viewer, applied, on_disk = header
    monkeypatch.setattr(window, "_background_work_running", lambda: False)
    monkeypatch.setattr(window, "_pipeline_owns_output", lambda: False)
    monkeypatch.setattr(window, "_project_has_footprint", lambda: True)
    monkeypatch.setattr(window, "_generate", lambda **_kwargs: True)
    window._fp_rewrite_dirty = True
    window._flush_footprint_rewrite()
    assert not window._fp_rewrite_dirty and not window._fp_rewrite_pending, "the flags were consumed"
    assert window._fp_rewrite_in_flight and window._footprint_file_behind()
    window._refresh_3d_scene_info()
    assert len(viewer.overlay.pads) == applied
    # The worker finished: the file is the picture again.
    window._on_generation_finished()
    assert not window._fp_rewrite_in_flight and not window._footprint_file_behind()
    window._refresh_3d_scene_info()
    assert len(viewer.overlay.pads) == on_disk


def test_a_rewrite_that_did_not_start_is_not_in_flight(header, monkeypatch):
    """Negative: `_generate` refused -> no rewrite in flight (the stale-file flag says it instead)."""
    window, _viewer, _applied, _on_disk = header
    monkeypatch.setattr(window, "_background_work_running", lambda: False)
    monkeypatch.setattr(window, "_pipeline_owns_output", lambda: False)
    monkeypatch.setattr(window, "_project_has_footprint", lambda: True)
    monkeypatch.setattr(window, "_generate", lambda **_kwargs: False)
    window._fp_rewrite_dirty = True
    try:
        window._flush_footprint_rewrite()
        assert not window._fp_rewrite_in_flight and window._fp_file_stale
    finally:
        window._fp_file_stale = False
