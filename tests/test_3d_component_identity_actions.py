"""@brief The 3D tab acts on the component a body IS, by its uid, not on the row index of the scene.

Review finding 6 (2026-11-19): the component menu, the double click and the
«Copia formato» click trusted the row index the viewer announced. After a
project is reopened with a preview file older than the last component edit,
that index can name and EDIT another body. The preview file now declares a
uid per component part (`Preview3DVtk.part_uid` / `part_key_for_uid`); the
window resolves the table row by that uid:

- same uid at that row: the usual menu / action on that row;
- the uid lives at another row: the action changes THAT row;
- the uid is unknown to the rows: view entries only, and the 3D status line
  says the model on screen is older than the data;
- the scene declares no uid (an older preview file): the index, as before
  (declared fallback).

No VTK: the Qt stand-in of the viewer tests (`FakeViewer`) plus the two
identity readers and the signals of the double click and of the painter.
"""
import pytest
from PyQt6.QtCore import QPoint, pyqtSignal
from PyQt6.QtWidgets import QApplication

from kicadgen.gui.component_state import component_uid, new_component_uid
from tests.test_3d_view_tools_window import BODY, FakeViewer, _component, _menus

#: The component commands of the menu, which must act on a table row.
COMPONENT_COMMANDS = ("Elimina dal modello STEP (falso positivo)", "Ruota il solido",
                      "Modifica componente...", "Cambia modello KiCad...")


class IdentityViewer(FakeViewer):
    """`FakeViewer` with the identity readers, the double click and the painter's click."""

    component_requested = pyqtSignal(int)
    component_clicked = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.uids = {}         # scene key -> uid; {} is a scene from an older preview file
        self.outlined = []     # every highlight_format_rows call

    def part_uid(self, key):
        """As the viewer: only an int key of the scene, and only a scene that declares uids."""
        return self.uids.get(key) if type(key) is int and key in self.parts else None

    def part_key_for_uid(self, uid):
        """As the viewer: the scene key carrying `uid`, None for anything else."""
        if not isinstance(uid, str):
            return None
        return next((key for key, known in self.uids.items() if known == uid), None)

    def highlight_format_rows(self, source, targets=()):
        self.outlined.append((source, tuple(targets)))
        return 0

    def clear_format_outlines(self, render=True):
        pass


@pytest.fixture
def viewer(window):  # noqa: F811
    """The window with the identity-aware stand-in in the 3D tab and two rows, Q1 and Q2."""
    fake = IdentityViewer()
    window._install_preview_3d(fake)
    window._set_photo_components([_component("Q1"), _component("Q2")])
    fake.parts = {0: BODY, 1: BODY}
    window._refresh_3d_scene_info()
    return fake


def _uids(window):
    """The uids of the table rows, in row order."""
    uids = [component_uid(row) for row in window._photo_rows]
    assert all(uids) and len(set(uids)) == len(uids)
    return uids


def _statuses(window, monkeypatch):
    """Record the 3D status lines (text, level)."""
    seen = []
    monkeypatch.setattr(window, "_set_3d_status", lambda text, level="info": seen.append((text, level)))
    return seen


def test_the_same_uid_at_the_row_gives_the_usual_menu(window, viewer, monkeypatch):  # noqa: F811
    q1, q2 = _uids(window)
    viewer.uids = {0: q1, 1: q2}
    assert window._component_row_for_scene_key(0) == (0, window.SCENE_ROW_SAME)
    opened = _menus(monkeypatch)
    window._show_component_menu(0, QPoint(0, 0))
    texts = [text for text, _, _ in opened[0]]
    assert texts[0] == "Q1" and all(command in texts for command in COMPONENT_COMMANDS)


def test_a_uid_at_another_row_edits_that_row(window, viewer, monkeypatch):  # noqa: F811
    """Positive: scene body 0 is Q2 (the scene was written with the rows the other way round).

    The menu names Q2 and «Elimina dal modello STEP» changes row 1; row 0 (Q1, the index the
    scene announced) is untouched. Negative inside: the view entries act on scene body 0.
    """
    q1, q2 = _uids(window)
    viewer.uids = {0: q2, 1: q1}
    assert window._component_row_for_scene_key(0) == (1, window.SCENE_ROW_MOVED)
    opened = _menus(monkeypatch, choose="Elimina dal modello STEP (falso positivo)")
    window._show_component_menu(0, QPoint(0, 0))
    assert opened[0][0][0] == "Q2"
    assert window._photo_rows[1].get("render_3d_override") is False
    assert window._photo_rows[0].get("render_3d_override") is not False
    opened = _menus(monkeypatch, choose="Nascondi")
    window._show_component_menu(0, QPoint(0, 0))
    assert viewer.hidden == {0}, "the view entries hide the body on screen, not row 1's index"


def test_a_uid_unknown_to_the_rows_gets_the_view_entries_and_a_hint(window, viewer, monkeypatch):  # noqa: F811
    """A body the data no longer hold: no component command, the hint in the menu and the status line."""
    q1, _ = _uids(window)
    viewer.uids = {0: new_component_uid(), 1: q1}
    monkeypatch.setattr(window, "_regen_3d_command_enabled", lambda: True)
    statuses = _statuses(window, monkeypatch)
    assert window._component_row_for_scene_key(0) == (None, window.SCENE_ROW_UNKNOWN)
    before = [dict(row) for row in window._photo_rows]
    opened = _menus(monkeypatch)
    window._show_component_menu(0, QPoint(0, 0))
    texts = [text for text, _, _ in opened[0]]
    assert texts[0] == "?"
    assert not any(command in texts for command in COMPONENT_COMMANDS)
    assert texts[-4:] == ["Nascondi", "Isola", "Trasparente", "Mostra tutto"]
    hint = [text for text, enabled, _ in opened[0] if not enabled and "più tra i componenti" in text]
    assert len(hint) == 1 and "«Rigenera modello STEP con queste annotazioni»" in hint[0]
    assert statuses and statuses[-1][0] == hint[0] and statuses[-1][1] == "warning"
    assert window._photo_rows == before


def test_the_hint_never_names_a_disabled_regeneration(window, viewer, monkeypatch):  # noqa: F811
    """Negative twin of the hint: with the command off, no command is named."""
    viewer.uids = {0: new_component_uid(), 1: new_component_uid()}
    monkeypatch.setattr(window, "_regen_3d_command_enabled", lambda: False)
    statuses = _statuses(window, monkeypatch)
    _menus(monkeypatch)
    window._show_component_menu(0, QPoint(0, 0))
    assert statuses and "Rigenera" not in statuses[-1][0] and "va rigenerato" in statuses[-1][0]


def test_a_scene_without_uids_keeps_the_row_index(window, viewer, monkeypatch):  # noqa: F811
    """Declared fallback: an older preview file identifies nothing, so the index is trusted."""
    viewer.uids = {}
    assert window._component_row_for_scene_key(1) == (1, window.SCENE_ROW_FALLBACK)
    assert window._component_row_for_scene_key(5) == (None, window.SCENE_ROW_FALLBACK)
    assert window._scene_key_for_row(1) == 1
    opened = _menus(monkeypatch)
    window._show_component_menu(1, QPoint(0, 0))
    assert opened[0][0][0] == "Q2"


@pytest.mark.parametrize("scene, expected", [
    ("same", 0), ("moved", 1), ("unknown", None), ("fallback", 0)])
def test_the_double_click_opens_the_model_choice_of_the_resolved_row(window, viewer, monkeypatch,
                                                                     scene, expected):  # noqa: F811
    q1, q2 = _uids(window)
    viewer.uids = {"same": {0: q1, 1: q2}, "moved": {0: q2, 1: q1},
                   "unknown": {0: new_component_uid(), 1: q2}, "fallback": {}}[scene]
    opened = []
    monkeypatch.setattr(window, "_show_photo_comparison",
                        lambda *args, component_row=None: opened.append(component_row))
    statuses = _statuses(window, monkeypatch)
    viewer.component_requested.emit(0)
    QApplication.processEvents()
    assert opened == ([] if expected is None else [expected])
    assert bool(statuses) is (expected is None), "only the unknown body is announced"


def test_the_format_painter_copies_and_pastes_by_identity(window, viewer, monkeypatch):  # noqa: F811
    """Scene bodies 0 and 1 are Q2 and Q1. Clicking body 0 copies Q2, clicking body 1 pastes on Q1;
    the outlines go back to the SCENE keys of those rows. An unknown body is neither."""
    q1, q2 = _uids(window)
    viewer.uids = {0: q2, 1: q1}
    window._photo_rows[1]["length_mm"] = 7.0
    monkeypatch.setattr(window, "_apply_photo_review", lambda rows, **kwargs: None)
    window.btn_format_painter_3d.setChecked(True)
    try:
        viewer.component_clicked.emit(0)
        assert window._format_source_row == 1
        assert window._format_source.get("source_name") == "Q2"
        assert viewer.outlined[-1] == (0, ())
        viewer.component_clicked.emit(1)
        assert window._format_target_rows == [0]
        assert window._photo_rows[0]["length_mm"] == 7.0, "pasted on Q1, the row body 1 really is"
        assert viewer.outlined[-1] == (0, (1,))
        # Negative: a body no row carries changes nothing.
        before = [dict(row) for row in window._photo_rows]
        viewer.uids[1] = new_component_uid()
        _statuses(window, monkeypatch)
        viewer.component_clicked.emit(1)
        assert window._photo_rows == before and window._format_target_rows == [0]
        # Its row is no longer drawn: the outline of the pasted row is left out.
        window._show_format_outlines()
        assert viewer.outlined[-1] == (0, ())
    finally:
        window.btn_format_painter_3d.setChecked(False)
