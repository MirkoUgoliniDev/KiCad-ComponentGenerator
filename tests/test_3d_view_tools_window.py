"""@brief «Modello STEP» tab: the viewer's view tools wired into the window, and the magenta notice.

Orthographic view, hide / isolate / translucent from the right-click menu on
any part, «Mostra tutto», the envelope line, the scene owner on a project
switch, and the explanation of a magenta body (no KiCad library model found,
or the chosen model not importable).

No VTK here: a Qt stand-in with the viewer's public view-tool API replaces
the viewer, as the other 3D-tab tests do; a real pick or render crashes
natively offscreen.
"""
from collections import namedtuple

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt, pyqtSignal
from PyQt6.QtGui import QHelpEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication, QMenu, QToolTip, QWidget

from kicadgen.gui import main_window as gui

Bounds = namedtuple("Bounds", "size_x_mm size_y_mm size_z_mm z_min_mm z_max_mm "
                              "z_reference z_reference_mm")


class FakeViewer(QWidget):
    """Stand-in of `Preview3DVtk`: the view-tool API over plain dictionaries."""

    projection_changed = pyqtSignal(bool)
    part_states_changed = pyqtSignal()
    component_menu_requested = pyqtSignal(int, object)

    def __init__(self):
        super().__init__()
        self.events = []
        self.parallel = False
        self.parts = {}          # key -> Bounds
        self.provenance = {}     # key -> dict
        self.hidden = set()
        self.opacity = {}
        self.under_pointer = None
        self.reference = "board_top"
        self.serves_components = True

    # -- scene calls of the window ---------------------------------------
    def fit_view(self): pass

    def clear_preview(self):
        self.events.append("clear")

    def render_params(self, *args):
        self.events.append("render_params")

    def render_mesh(self, path):
        self.events.append("render_mesh")

    def set_pin_numbers(self, checked): pass

    # -- view tools --------------------------------------------------------
    def set_scene_owner(self, token):
        self.events.append(("owner", token))

    def is_parallel_projection(self):
        return self.parallel

    def set_parallel_projection(self, enabled):
        if bool(enabled) != self.parallel:
            self.parallel = bool(enabled)
            self.projection_changed.emit(self.parallel)

    def part_keys(self):
        return tuple(self.parts)

    def part_at(self, x, y):
        return self.under_pointer

    def is_part_visible(self, key):
        return key in self.parts and key not in self.hidden

    def hidden_parts(self):
        return tuple(key for key in self.parts if key in self.hidden)

    def set_part_visible(self, key, visible):
        if key not in self.parts:
            return False
        (self.hidden.discard if visible else self.hidden.add)(key)
        self.part_states_changed.emit()
        return True

    def isolate_part(self, key):
        if key not in self.parts:
            return False
        self.hidden = {other for other in self.parts if other != key}
        self.part_states_changed.emit()
        return True

    def part_opacity(self, key):
        return self.opacity.get(key, 1.0)

    def set_part_opacity(self, key, value):
        if key not in self.parts:
            return False
        self.opacity[key] = float(value)
        self.part_states_changed.emit()
        return True

    def reset_part_states(self):
        self.hidden.clear()
        self.opacity.clear()
        self.part_states_changed.emit()

    def part_bounds(self, key):
        return self.parts.get(key)

    def model_bounds(self):
        if not self.parts:
            return None
        return Bounds(30.0, 20.0, 6.6, -1.6, 5.0, self.reference, 1.6)

    def part_provenance(self, key):
        if key not in self.parts:
            return None
        return {"source": "approximation", "model_path": None, "model_import_failed": False,
                "model_import_error": None, **self.provenance.get(key, {})}

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt signature
        """As the real viewer: a right click on a component row asks for its menu."""
        if (event.button() == Qt.MouseButton.RightButton and self.serves_components
                and type(self.under_pointer) is int):
            self.component_menu_requested.emit(self.under_pointer, event.globalPosition().toPoint())


def _component(name, status=None):
    row = dict(name=name, kind="generic", x_mm=0.0, y_mm=0.0, length_mm=3.0, width_mm=2.0,
               height_mm=1.0, rotation_deg=0.0, color_hex="#404040", marking="")
    if status is not None:
        row["model_match"] = {"status": status, "candidates": [], "selected_path": None}
    return row


@pytest.fixture
def viewer(window):  # noqa: F811
    """The window with the fake viewer installed in the 3D tab."""
    fake = FakeViewer()
    window._install_preview_3d(fake)
    return fake


def _scene(window, viewer, parts, provenance=None):
    """Put `parts` on the fake screen and let the window read the new scene."""
    viewer.parts = dict(parts)
    viewer.provenance = dict(provenance or {})
    window._refresh_3d_scene_info()


BOARD = Bounds(30.0, 20.0, 1.6, -1.6, 0.0, "board_top", 1.6)
BODY = Bounds(3.0, 2.0, 1.0, 0.0, 1.0, "board_top", 1.6)


def _menus(monkeypatch, choose=None):
    """Capture every QMenu opened; trigger the action whose text is `choose`."""
    opened = []

    def fake_exec(menu, *args):
        entries = [(action.text(), action.isEnabled(), action.isCheckable() and action.isChecked())
                   for action in menu.actions() if not action.isSeparator()]
        opened.append(entries)
        if choose is not None:
            for action in menu.actions():
                if action.text() == choose and action.isEnabled():
                    action.trigger()
        return None

    monkeypatch.setattr(QMenu, "exec", fake_exec)
    return opened


def _right_click(viewer, moved=0):
    """A right press and release on the viewer, `moved` px apart, then the deferred work."""
    start, end = QPointF(40, 40), QPointF(40 + moved, 40)
    for kind, point in ((QEvent.Type.MouseButtonPress, start), (QEvent.Type.MouseButtonRelease, end)):
        QApplication.sendEvent(viewer, QMouseEvent(
            kind, point, viewer.mapToGlobal(point), Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier))
    QApplication.processEvents()


def _enabled(button):
    """The button's OWN enabled state: the 3D tab around it may be off without a model."""
    return button.isEnabledTo(button.parentWidget())


# ── A1: orthographic view ───────────────────────────────────────────────

def test_the_orthographic_button_is_an_icon_toggle_synced_both_ways(window, viewer):  # noqa: F811
    button = window.chk_ortho_3d
    assert button.isCheckable() and not button.icon().isNull() and button.text() == ""
    assert not button.isChecked() and not viewer.parallel
    button.setChecked(True)
    assert viewer.parallel is True
    assert window._config[window.PARALLEL_PROJECTION_KEY] is True
    # The other way: a change made in the viewer moves the button and is remembered.
    viewer.set_parallel_projection(False)
    assert not button.isChecked()
    assert window._config[window.PARALLEL_PROJECTION_KEY] is False


def test_the_remembered_projection_reaches_a_viewer_installed_later(window):  # noqa: F811
    """Positive: checked before the viewer exists, applied on entering the tab.

    Negative: an unchecked button asks the viewer for nothing.
    """
    window.chk_ortho_3d.setChecked(True)          # placeholder/stub in place: nothing to apply to
    first = FakeViewer()
    window._install_preview_3d(first)
    assert first.parallel is False                # never while the viewer is being installed
    window._apply_projection_choice()
    assert first.parallel is True
    window.chk_ortho_3d.setChecked(False)
    second = FakeViewer()
    changes = []
    second.projection_changed.connect(changes.append)
    window._install_preview_3d(second)
    window._apply_projection_choice()
    assert second.parallel is False and changes == []


def test_a_viewer_without_view_tools_is_left_alone(window):  # noqa: F811
    """The fixture's stub has none of the new methods: toggles and refreshes must not raise."""
    window.chk_ortho_3d.setChecked(True)
    window._show_all_3d_parts()
    window._refresh_3d_scene_info()
    assert not _enabled(window.btn_show_all_3d)
    assert window.label_3d_envelope.isHidden() and window.label_3d_magenta_notice.isHidden()


# ── A2/A3: part menus and «Mostra tutto» ────────────────────────────────

def test_show_all_follows_the_hidden_and_translucent_parts(window, viewer):  # noqa: F811
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY})
    button = window.btn_show_all_3d
    assert not _enabled(button)
    viewer.set_part_visible("FR4_substrate", False)
    assert _enabled(button)
    button.clicked.emit()
    assert viewer.hidden == set() and not _enabled(button)
    viewer.set_part_opacity(0, window.GHOST_OPACITY_3D)
    assert _enabled(button)                     # translucent counts too
    button.clicked.emit()
    assert viewer.opacity == {} and not _enabled(button)


def test_a_right_click_on_the_board_offers_the_view_entries(window, viewer, monkeypatch):  # noqa: F811
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY})
    viewer.under_pointer = "FR4_substrate"
    opened = _menus(monkeypatch, choose="Nascondi")
    _right_click(viewer)
    assert len(opened) == 1
    texts = [text for text, _, _ in opened[0]]
    assert texts[0] == "FR4_substrate"
    assert texts[-4:] == ["Nascondi", "Isola", "Trasparente", "Mostra tutto"]
    assert dict((text, enabled) for text, enabled, _ in opened[0])["Mostra tutto"] is False
    assert viewer.hidden == {"FR4_substrate"}
    assert _enabled(window.btn_show_all_3d)


def test_a_drag_with_the_right_button_opens_no_menu(window, viewer, monkeypatch):  # noqa: F811
    """Negative of the click: beyond the tolerance it is VTK's zoom."""
    _scene(window, viewer, {"FR4_substrate": BOARD})
    viewer.under_pointer = "FR4_substrate"
    opened = _menus(monkeypatch)
    _right_click(viewer, moved=gui.VIEWER_3D_CLICK_TOLERANCE_PX + 1)
    assert opened == []
    _right_click(viewer, moved=gui.VIEWER_3D_CLICK_TOLERANCE_PX)
    assert len(opened) == 1


def test_translucent_is_a_check_with_one_fixed_value(window, viewer, monkeypatch):  # noqa: F811
    _scene(window, viewer, {"Pin1": BODY})
    viewer.under_pointer = "Pin1"
    opened = _menus(monkeypatch, choose="Trasparente")
    _right_click(viewer)
    assert viewer.opacity == {"Pin1": window.GHOST_OPACITY_3D}
    assert 0.0 < window.GHOST_OPACITY_3D < 1.0
    _right_click(viewer)                           # now checked: choosing it again restores
    assert viewer.opacity == {"Pin1": 1.0}
    states = [dict((text, checked) for text, _, checked in menu)["Trasparente"] for menu in opened]
    assert states == [False, True]


def test_the_background_offers_show_all_only_when_something_is_altered(window, viewer, monkeypatch):  # noqa: F811
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY})
    viewer.under_pointer = None
    opened = _menus(monkeypatch, choose="Mostra tutto")
    _right_click(viewer)
    assert opened == []                            # as before: no menu on the background
    viewer.isolate_part(0)
    _right_click(viewer)
    assert opened == [[("Mostra tutto", True, False)]]
    assert viewer.hidden == set()


def test_the_component_menu_keeps_its_entries_and_gains_the_view_ones(window, viewer, monkeypatch):  # noqa: F811
    window._set_photo_components([_component("Q1")])
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY})
    viewer.under_pointer = 0
    opened = _menus(monkeypatch, choose="Isola")
    _right_click(viewer)
    # Served once, by the viewer's own request: the window's deferred look adds no second menu.
    assert len(opened) == 1
    texts = [text for text, _, _ in opened[0]]
    assert texts[0] == "Q1"
    assert texts[1] == "3.00 × 2.00 × 1.00 mm · da 0.00 a 1.00 mm dalla faccia superiore della scheda"
    kept = ["Elimina dal modello STEP (falso positivo)", "Ruota il solido",
            "Modifica componente...", "Cambia modello KiCad..."]
    assert texts[2:6] == kept
    assert texts[6:] == ["Nascondi", "Isola", "Trasparente", "Mostra tutto"]
    assert viewer.hidden == {"FR4_substrate"}


def test_a_component_the_viewer_did_not_announce_still_gets_its_menu(window, viewer, monkeypatch):  # noqa: F811
    window._set_photo_components([_component("Q1")])
    _scene(window, viewer, {0: BODY})
    viewer.under_pointer = 0
    viewer.serves_components = False
    opened = _menus(monkeypatch)
    _right_click(viewer)
    assert len(opened) == 1 and opened[0][0][0] == "Q1"


def test_a_body_the_table_does_not_hold_still_offers_the_view_entries(window, viewer, monkeypatch):  # noqa: F811
    """A scene drawn from other rows (an older preview file): body 5 has no row.

    Positive: the view entries are there and act on that body. Negative: no
    component command, which would have no row to act on.
    """
    window._set_photo_components([_component("Q1")])
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY, 5: BODY})
    opened = _menus(monkeypatch, choose="Nascondi")
    window._show_component_menu(5, QPoint(0, 0))
    assert len(opened) == 1
    texts = [text for text, _, _ in opened[0]]
    assert texts[0] == "?"
    assert texts[-4:] == ["Nascondi", "Isola", "Trasparente", "Mostra tutto"]
    assert "Modifica componente..." not in texts and "Cambia modello KiCad..." not in texts
    assert viewer.hidden == {5}
    # A body neither in the table nor in the scene opens nothing.
    window._show_component_menu(9, QPoint(0, 0))
    assert len(opened) == 1


def test_a_deferred_right_click_of_a_deleted_filter_does_nothing(qapp):
    """The deferred call is bound to the filter: deleted before the event loop runs it, it is dropped.

    Negative twin: the same click with the filter alive reaches the callback.
    """
    from PyQt6 import sip
    calls = []
    for delete in (False, True):
        target = QWidget()
        pointer_filter = gui._Viewer3DPointerFilter(
            lambda *args: calls.append(delete), lambda *args: False, lambda: 0, target)
        target.installEventFilter(pointer_filter)
        point = QPointF(5, 5)
        for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            QApplication.sendEvent(target, QMouseEvent(
                kind, point, target.mapToGlobal(point), Qt.MouseButton.RightButton,
                Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier))
        if delete:
            sip.delete(target)                 # the filter goes with its parent
        QApplication.processEvents()
        if not delete:
            target.deleteLater()
    QApplication.processEvents()
    assert calls == [False]


# ── A4: envelope line ───────────────────────────────────────────────────

def test_the_envelope_line_names_the_height_reference(window, viewer):  # noqa: F811
    label = window.label_3d_envelope
    assert label.isHidden()                        # no model, no line
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY})
    assert not label.isHidden()
    assert label.text() == ("Ingombro del modello: 30.00 × 20.00 × 6.60 mm · 5.00 mm sopra la "
                            "faccia superiore della scheda")
    viewer.reference = "seating_plane"             # a model without a board
    window._refresh_3d_scene_info()
    assert label.text().endswith("5.00 mm sopra il piano di appoggio")
    _scene(window, viewer, {})
    assert label.isHidden() and label.text() == ""


def test_scene_changes_and_language_changes_recompose_the_lines(window, viewer, monkeypatch):  # noqa: F811
    viewer.parts = {"FR4_substrate": BOARD}
    window._draw_preview_3d()                      # any scene drawn by the window
    assert not window.label_3d_envelope.isHidden()
    viewer.parts = {}
    window._invalidate_generated_mesh()            # the data changed: scene cleared
    assert window.label_3d_envelope.isHidden()
    # Language change: the composed texts go through the catalogue again.
    viewer.parts = {"FR4_substrate": BOARD}
    real = window.i18n.text
    monkeypatch.setattr(window.i18n, "text", lambda source, *a, **k: (
        "ENVELOPE {x} {y} {z} {h}" if source.startswith("Ingombro del modello") else real(source, *a, **k)))
    window._on_language_changed(window.language_combo.findData("en"))
    assert window.label_3d_envelope.text() == "ENVELOPE 30.00 20.00 6.60 5.00"


# ── A5: scene owner ─────────────────────────────────────────────────────

def test_the_scene_owner_is_set_before_the_first_scene_of_each_project(window, viewer, tmp_path):  # noqa: F811
    window.field_library_root.setText(str(tmp_path))
    owners = lambda: [event[1] for event in viewer.events if isinstance(event, tuple)]  # noqa: E731
    for name in ("Uno", "Due", ""):
        viewer.events.clear()
        window._switch_project(name, window._general_project_state)
        expected = str(tmp_path / name) if name else None
        assert owners() and set(owners()) == {expected}
        first_owner = next(i for i, event in enumerate(viewer.events) if isinstance(event, tuple))
        drawn = [i for i, event in enumerate(viewer.events) if event in ("render_mesh", "render_params")]
        assert all(index > first_owner for index in drawn)
    # Two projects never share a token; no project is None.
    assert str(tmp_path / "Uno") != str(tmp_path / "Due")


def test_the_scene_owner_follows_a_rename(window, viewer, tmp_path, monkeypatch):  # noqa: F811
    """The token is the folder: after a rename the old path is no longer this project's."""
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    window.field_library_root.setText(str(tmp_path))
    (tmp_path / "Uno").mkdir()
    window._switch_project("Uno", window._general_project_state)
    monkeypatch.setattr(window, "_flush_project_config", lambda: None)
    viewer.events.clear()
    assert window._apply_project_rename("Tre") == "Tre"
    owners = [event[1] for event in viewer.events if isinstance(event, tuple)]
    assert owners and owners[-1] == str(tmp_path / "Tre")
    # Negative: a rename that is refused (same name) announces no new owner.
    viewer.events.clear()
    assert window._apply_project_rename("Tre") == "Tre"
    assert not [event for event in viewer.events if isinstance(event, tuple)]


# ── B: magenta bodies ───────────────────────────────────────────────────

def test_the_notice_counts_both_causes_and_names_the_enabled_remedy(window, viewer):  # noqa: F811
    window._set_photo_components([_component("Q1", "unresolved"), _component("Q2", "auto_matched"),
                                  _component("Q3", "auto_matched"), _component("Q4", "unresolved")])
    notice = window.label_3d_magenta_notice
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY, 1: BODY, 2: BODY, 3: BODY},
           provenance={1: {"source": "kicad_library"},
                       2: {"model_import_failed": True, "model_import_error": "no solids"}})
    assert not notice.isHidden()
    text = notice.text()
    assert "Corpi disegnati in magenta: 3." in text
    assert "Nessun modello della libreria KiCad trovato: 2." in text
    assert "Modello KiCad scelto ma non importabile: 1." in text
    assert "«Cambia modello KiCad...»" in text and "modello STEP" in text


def test_the_notice_goes_when_no_such_body_remains(window, viewer):  # noqa: F811
    """Negative: matched bodies, a board and a text are never counted; only one cause is named alone."""
    window._set_photo_components([_component("Q1", "unresolved"), _component("Q2", "auto_matched")])
    notice = window.label_3d_magenta_notice
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY, 1: BODY})
    assert "Corpi disegnati in magenta: 1." in notice.text()
    assert "non importabile" not in notice.text()
    # A model was chosen and the STEP regenerated: the row is matched, the body a library model.
    window._photo_rows[0]["model_match"] = {"status": "auto_matched"}
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY, 1: BODY},
           provenance={0: {"source": "kicad_library"}})
    assert notice.isHidden() and notice.text() == ""
    # Rows that say «unresolved» while no component is on screen describe no magenta body.
    window._photo_rows[0]["model_match"] = {"status": "unresolved"}
    _scene(window, viewer, {"FR4_substrate": BOARD})
    assert notice.isHidden()


def test_the_magenta_cause_follows_the_scene_when_the_preview_file_declares_it(window, viewer):  # noqa: F811
    """A reopened project with an older preview file: the rows describe other bodies than the scene.

    Positive: the scene says «unresolved» for a row that is matched now, the
    body IS magenta. Negative: the scene says matched for a row that is
    «unresolved» now, the body is not magenta.
    """
    window._set_photo_components([_component("Q1", "auto_matched"), _component("Q2", "unresolved")])
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY, 1: BODY},
           provenance={0: {"model_status": "unresolved"}, 1: {"model_status": "auto_matched"}})
    assert window._magenta_cause(0) == window.MAGENTA_NO_MODEL
    assert window._magenta_cause(1) is None
    assert "Corpi disegnati in magenta: 1." in window.label_3d_magenta_notice.text()
    # A library model on screen is never «no model found», whatever was declared.
    _scene(window, viewer, {0: BODY},
           provenance={0: {"model_status": "unresolved", "source": "kicad_library"}})
    assert window._magenta_cause(0) is None
    # A failed import is the viewer's own declaration and wins over the status.
    _scene(window, viewer, {1: BODY},
           provenance={1: {"model_status": "auto_matched", "model_import_failed": True}})
    assert window._magenta_cause(1) == window.MAGENTA_IMPORT_FAILED


def test_the_magenta_cause_falls_back_to_the_row_for_an_older_preview_file(window, viewer):  # noqa: F811
    """A preview file written before `model_status` existed (None, «not told») reads the row."""
    window._set_photo_components([_component("Q1", "unresolved"), _component("Q2", "auto_matched")])
    _scene(window, viewer, {0: BODY, 1: BODY},
           provenance={0: {"model_status": None}, 1: {"model_status": None}})
    assert window._magenta_cause(0) == window.MAGENTA_NO_MODEL
    assert window._magenta_cause(1) is None
    # A body the rows do not know, from such a file, is no magenta body.
    _scene(window, viewer, {5: BODY})
    assert window._magenta_cause(5) is None


def test_the_menu_header_of_a_magenta_body_says_why(window, viewer, monkeypatch):  # noqa: F811
    window._set_photo_components([_component("Q1", "unresolved"), _component("Q2", "auto_matched")])
    _scene(window, viewer, {0: BODY, 1: BODY},
           provenance={1: {"model_import_failed": True, "model_import_error": "no solids"}})
    opened = _menus(monkeypatch)
    window._show_component_menu(0, QPoint(0, 0))
    window._show_component_menu(1, QPoint(0, 0))
    first, second = ([text for text, enabled, _ in menu if not enabled] for menu in opened)
    assert "Corpo magenta: nessun modello della libreria KiCad trovato per questo componente." in first
    assert "Corpo magenta: il modello KiCad scelto non è stato importato. (no solids)" in second
    # The remedy the notice names is there and enabled, for both.
    for menu in opened:
        assert ("Cambia modello KiCad...", True, False) in menu


def test_hovering_a_magenta_body_shows_the_reason_and_nothing_elsewhere(window, viewer, monkeypatch):  # noqa: F811
    window._set_photo_components([_component("Q1", "unresolved"), _component("Q2", "auto_matched")])
    _scene(window, viewer, {"FR4_substrate": BOARD, 0: BODY, 1: BODY},
           provenance={1: {"source": "kicad_library"}})
    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda position, text, *args: shown.append(text))

    def hover(key):
        viewer.under_pointer = key
        event = QHelpEvent(QEvent.Type.ToolTip, QPoint(10, 10), viewer.mapToGlobal(QPoint(10, 10)))
        QApplication.sendEvent(viewer, event)

    hover(0)
    assert shown == ["Corpo magenta: nessun modello della libreria KiCad trovato per questo componente."]
    for key in (1, "FR4_substrate", None):         # matched body, board, background
        hover(key)
    assert len(shown) == 1
