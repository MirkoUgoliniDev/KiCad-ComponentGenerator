"""@brief Review 2026-11-21, finding D4-4: a 3D measure on a solid with estimated dimensions says it is an estimate.

The viewer knows from the preview file whether the project calls a part's
height an estimate (`height_estimated`) and where its solid comes from
(`source`). A distance with one end on such a part is an estimate, never a
measurement: the reading carries it per point and the label on screen reads
«≈ ... (stimato)». A KiCad library model has the library's own dimensions,
and a part the file says nothing about is «not told», never «estimated».
"""
from __future__ import annotations

import pytest

from kicadgen.services.messages import tx
from tests.test_preview_overlay_measure import (  # noqa: F401 - `view` is a fixture used by name
    _ON_R1, _ON_U1, _actor, _board_parts, _script, _write, view)


def _measure_u1_to_r1(view, monkeypatch, tmp_path, **u1_fields):
    """@brief Render the photo board with U1's declarations, measure from U1's top to R1's top."""
    view.render_mesh(_write(tmp_path / "board.preview.json", _board_parts(**u1_fields)))
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)], [(_actor(view, 1), _ON_R1, 0)])
    view._measure_click(50, 50)
    view._measure_click(80, 50)
    return view.measure(), view._measure_actors[-1].GetInput()


def test_a_point_on_a_part_with_an_estimated_height_makes_the_reading_an_estimate(view, monkeypatch, tmp_path):
    """@brief U1 declared estimated: the reading says so per point and the label starts with «≈ ... (stimato)»."""
    reading, label = _measure_u1_to_r1(view, monkeypatch, tmp_path, height_estimated=True)
    assert reading["estimated"] == (True, None) and reading["estimated_any"] is True
    assert reading["sources"] == ("approximation", "approximation")
    assert label.splitlines()[0] == tx("≈ {distance} mm (stimato)", distance="8.155")
    assert "ΔX +8.000" in label


def test_a_part_declared_measured_gives_a_plain_measurement(view, monkeypatch, tmp_path):
    """@brief Negative: U1 declared not estimated, R1 not told: no «≈», the plain number."""
    reading, label = _measure_u1_to_r1(view, monkeypatch, tmp_path, height_estimated=False)
    assert reading["estimated"] == (False, None) and reading["estimated_any"] is False
    assert label.splitlines()[0] == "8.155 mm" and "≈" not in label


def test_a_library_model_has_its_own_dimensions_whatever_the_project_estimated(view, monkeypatch, tmp_path):
    """@brief Negative: the project's estimate does not describe a KiCad library solid."""
    reading, label = _measure_u1_to_r1(view, monkeypatch, tmp_path, height_estimated=True, source="kicad_library")
    assert reading["estimated"] == (False, None) and reading["estimated_any"] is False
    assert "≈" not in label


def test_one_point_already_carries_its_estimate(view, monkeypatch, tmp_path):
    """@brief The first click alone: the status line can already call its height an estimate."""
    view.render_mesh(_write(tmp_path / "board.preview.json", _board_parts(height_estimated=True)))
    view.set_measure_mode(True)
    _script(monkeypatch, [(_actor(view, 0), _ON_U1, 0)])
    view._measure_click(50, 50)
    reading = view.measure()
    assert reading["complete"] is False and reading["estimated"] == (True,) and reading["estimated_any"] is True


def test_the_label_is_composed_again_on_request_and_kept_without_a_measure(view, monkeypatch, tmp_path):
    """@brief `refresh_measure_label` redraws the label in the language now active, same points; without a measure nothing.

    CONTRACT CHANGED (2026-11-21, re-review R5-L3): the language is switched
    between composing and refreshing, so a refresh that kept the old label
    fails (in one language a kept label and a recomposed one are equal).
    """
    from kicadgen.services.analysis_profiles import ProfileStore
    from kicadgen.services.i18n import I18n
    from kicadgen.services.messages import set_translator

    reading, label = _measure_u1_to_r1(view, monkeypatch, tmp_path, height_estimated=True)
    assert label.splitlines()[0] == "≈ 8.155 mm (stimato)"
    english = I18n(ProfileStore(tmp_path / "profiles.sqlite3"), "en")
    set_translator(english.raw)
    try:
        view.refresh_measure_label()
        refreshed = view._measure_actors[-1].GetInput()
    finally:
        set_translator(None)
    assert view.measure() == reading
    assert refreshed.splitlines()[0] == "≈ 8.155 mm (estimated)"
    assert refreshed.splitlines()[1:] == label.splitlines()[1:]
    view.clear_measure()
    view.refresh_measure_label()
    assert view._measure_actors == [] and view.measure() is None
    assert view.point_estimated("no such part") is None


@pytest.mark.parametrize("value", [1, "yes", None])
def test_only_a_boolean_declaration_counts(view, monkeypatch, tmp_path, value):
    """@brief 1, a word or nothing are no declaration: «not told», never an estimate."""
    reading, label = _measure_u1_to_r1(view, monkeypatch, tmp_path, height_estimated=value)
    assert reading["estimated"][0] is None and reading["estimated_any"] is False and "≈" not in label
