"""@brief Applying reviewed photo components never mutates the caller's rows, and saves the uid-bearing ones (2026-11-19).

`MainWindow._set_photo_components` gave every row its stable uid IN PLACE
(`ensure_component_uids`), so an analysis result handed to it changed under
the caller's feet. It now works on copies (`with_component_uids`) and
returns them; `_apply_photo_review` saves THOSE with the KiCad choices, so
the saved rows carry the same identities as the table, the AI-only rows set
aside included.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.gui.component_state import COMPONENT_UID_KEY, component_uid  # noqa: E402


def _row(name, **extra):
    return dict(name=name, kind="generic", x_mm=0.0, y_mm=0.0, length_mm=3.0, width_mm=2.0,
                height_mm=1.0, rotation_deg=0.0, color_hex="#404040", marking="", **extra)


def test_set_photo_components_leaves_the_input_alone_and_returns_the_uid_rows(window):
    rows = [_row("Q1"), _row("Q2", _ai_only_excluded=True)]
    frozen = [dict(row) for row in rows]
    returned = window._set_photo_components(rows)
    assert rows == frozen, "neither the list nor its rows are changed"
    assert len(returned) == 2 and all(component_uid(row) for row in returned)
    assert all(a is not b for a, b in zip(returned, rows))
    # The table and the set-aside list carry the returned identities.
    assert component_uid(window._photo_rows[0]) == component_uid(returned[0])
    assert component_uid(window._photo_excluded_rows[-1]) == component_uid(returned[1])


def test_the_saved_choices_carry_the_table_uids(window, monkeypatch):
    """Positive: the rows saved with the choices are the uid-bearing copies; negative: the input stays bare."""
    from kicadgen.services import model_choices
    saved = []
    monkeypatch.setattr(model_choices, "save_choices",
                        lambda folder, photo, components: saved.append(components) or "choices.json")
    window._photo_png = b"png"
    rows = [_row("Q1"), _row("Q2", _ai_only_excluded=True)]
    window._apply_photo_review(rows)
    assert len(saved) == 1
    uids = [component_uid(row) for row in saved[0]]
    assert all(uids) and len(set(uids)) == 2
    assert uids[0] == component_uid(window._photo_rows[0])
    assert uids[1] == component_uid(window._photo_excluded_rows[-1])
    assert all(COMPONENT_UID_KEY not in row for row in rows)
