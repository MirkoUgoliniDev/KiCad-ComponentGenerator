"""@brief Manual review of a raw, board-aligned PCB crop; depends only on PyQt6.

Integration::

    dialog = PhotoReviewDialog(png, components, body_length_mm, body_width_mm, parent)
    dialog.components_applied.connect(update_components)
    dialog.exec()

Only Apply emits a detached corrected list. ``get_components()`` returns a
detached snapshot of the working copy. Neither editing nor Cancel touches the
caller's dictionaries (including nested metadata).

The crop edges correspond to the PCB body edges: origin at the board center,
X right, Y down, positive rotation clockwise in the photo. Length and width
remain LOCAL dimensions, including at arbitrary angles. Source metadata is
preserved except for evidence tied to an edited photograph rectangle:
``bbox_basis`` becomes unknown and ``package_evidence`` is discarded after a
position or size edit, while ``terminal_geometry`` is discarded after any
geometry edit including rotation. A rotation alone keeps the boundary
evidence: turning the outline does not change whether it traces the body or
the body with its leads. An existing normalized
full-board ``_box`` cache is refreshed. Source-crop ``bbox`` metadata is left
as detection provenance. Height and text edits do not change that rectangle.

The photograph itself is a view setting, never data: ``photo_state()`` /
``set_photo_state()`` show it whole, attenuate it or take it away so that a
thin outline over a dark, crowded board can be read on its own. Whatever the
state, the board rectangle keeps being drawn and every edit, selection and
measurement behaves identically; the saved inventory is unaffected. The
control that drives it is the ``photo_button`` icon (key P): the icon draws
the state the canvas is in, the first tooltip line is the VERB of the next
step ("Attenua foto", "Nascondi foto", "Mostra foto") and the second line the
current state. See ``_apply_photo_state``.

Bodies the detection declined to type are surfaced here, because this is
where the fix costs one double click. ``type_undetermined()`` reads the
STRUCTURED declaration — ``class`` (or ``kind``) in the explicit unknown
family, or a ``class_confidence`` that does not support the family named —
never the free-text ``uncertainties``, which name components in prose. Such
a body gets its own outline status (UNDETERMINED_TYPE_COLOR), its own list
marker (UNDETERMINED_LIST_MARKER) and a warning naming the manual action.
The inventory's global ``uncertainties``, carried on every component as
``_global_inventory_uncertainties``, are reachable through
``model_uncertainties()`` and the ``uncertainties_button``; they are the
model's prose and are displayed as plain text, as data, never as
instructions.

One window, two stages (user decision 2026-09-30, HANDOFF 162): the same
dialog reviews the LOCAL DETECTOR's proposals before the paid AI call
(``stage=STAGE_DETECTOR``: OK sends the kept proposals, the rows are the
detector's, edits are marked with ``photo_yolo.mark_manual_box`` and a drawn
body is a ``photo_yolo.manual_proposal``) and the reconciled inventory after
it (``stage=STAGE_INVENTORY``, the default). In the inventory stage the
detector's own reading of each body -- class, confidence, box and size, kept
by the reconciliation in ``_detector_evidence`` and never overwritten by the
AI -- is shown beside the AI's (``component_attribute_lines``), a row whose
detector class maps to another kind than the AI's carries
DETECTOR_DISAGREES_MARKER, and the detector's original box is drawn as a
dotted grey ghost under the selected body when it differs from the current
outline (``detector_ghost``). Nothing of the detector's reading is edited
here: it is evidence to compare against, not a field.

Bodies the vision model added with no detector proposal behind them carry
``_ai_only_excluded`` (HANDOFF 141): True means "proposed but not selected".
They are drawn weak and dashed (AI_ONLY_EXCLUDED_COLOR, the tint of the weak
proposals of «Corpi rilevati»), can be kept with ``keep_button`` / key T
(``toggle_keep``), and any edit the user makes to one keeps it, as a touched
proposal is kept in the detector review. Apply emits only the kept bodies
(``kept_components``); the ones left out stay readable through
``left_out_components`` so the caller can offer them again.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from html import escape
import math
from pathlib import Path
import threading

from PyQt6.QtCore import (
    QPointF, QRectF, QSignalBlocker, QStringListModel, Qt, QTimer, QThread,
    pyqtSignal,
)
from PyQt6.QtGui import (QBrush, QColor, QKeySequence, QPainter, QPainterPath, QPen,
                         QPixmap, QPolygonF, QShortcut, QTextDocument)
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QPushButton,
    QGraphicsItem, QGraphicsPolygonItem, QGraphicsRectItem, QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPlainTextEdit,
    QVBoxLayout, QWidget, QApplication,
)


from ..services.component_format import (FORMAT_SOURCE_COLOR, FORMAT_TARGET_COLOR,
                                         copy_format, paste_format)
from ..services.smd_component_classifier import drop_classifier_identity
from ..services.messages import tx
from ..services.photo_yolo import (DETECTOR_REVIEW_ONLY_FIELD, MOVE_HANDLE,
                                   awaiting_user_keep, box_geometry_mm, detector_review_only,
                                   manual_proposal, mark_manual_box, set_review_only)
from . import quit_wait
from .canvas_selection import is_click
from .component_state import (COMPONENT_UID_KEY, height_is_estimated,
                              mark_height_measured, mark_height_placeholder,
                              mark_kind_typed, mark_marking_typed, mark_name_typed,
                              mark_package_typed, set_shield_declared)
from .review_tools import (ZOOM_STEP, AnchoredPopup, InfoPopup, asset_icon,
                           give_combos_their_keys, set_tool_texts, tool_button,
                           toolbar_divider)


#: Upper bound, in milliseconds, of the wait for a candidate search at exit.
#:
#: Not tuned on an observed search: it is the promise made to whoever closes
#: the program. The search is cancelled first (`_MatchWorker.stop`), and the
#: matching honours the cancellation before any work and every
#: `process_log.CANCEL_POLL_INTERVAL_S` (0.1 s) while a `freecadcmd` child
#: measures, killing the child's whole process tree; what is left between two
#: checks is in-memory library filtering. Five seconds covers that stretch with
#: a wide margin and stays short enough that a quit is never perceived as a
#: hang (before, the wait was unbounded and lasted as long as the
#: measurements: minutes). It is the budget of the WHOLE exit when this hook is
#: the first to run; otherwise the wait gets what is left of the exit deadline
#: already set (`quit_wait.begin_exit`).
MATCH_QUIT_WAIT_MS = 5000


class _MatchWorker(QThread):
    """@brief Compute CAD candidates off the UI thread from a detached snapshot.

    @note Interruptible: `cancel` is the `threading.Event` handed to
        `kicad_models.model_candidates(cancel=...)`, which kills the running
        `freecadcmd` tree when it is set. A cancelled search emits neither
        `done` nor `failed`: nobody is waiting for its verdict any more.
    """
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, component):
        """@brief Prepare one candidate search on a private copy of `component`.

        @param component Component row the candidates are searched for; copied
            so that the dialog may keep editing its own row meanwhile.
        @note Owned by QApplication, not by the dialog: a thread destroyed
            while running aborts the process (same rule as
            `model_dialog._ModelsWorker`). At application exit the search is
            cancelled and waited for at most MATCH_QUIT_WAIT_MS
            (`_stop_for_quit`), never for the whole measurement.
        """
        super().__init__(QApplication.instance())
        self.component = deepcopy(component)
        self.cancel = threading.Event()
        application = QApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(self._stop_for_quit)
        # Released before deleteLater: handlers fire in connection order, and
        # Qt must not call a slot of an object already deleted at exit.
        self.finished.connect(self._release)
        self.finished.connect(self.deleteLater)

    def stop(self):
        """@brief Ask the search to end; the running `freecadcmd` tree is killed.

        @note Idempotent and non-blocking; a late result is not emitted.
        """
        self.cancel.set()

    def _stop_for_quit(self):
        """Cancel, then wait a BOUNDED time for the thread to leave the matching.

        A thread still running when the wait expires is taken away from
        QApplication and handed to C++ with no owner: destroyed with the
        application while running, it would abort the process (Qt's
        «Destroyed while thread is still running»). The process exit ends it
        (same rule as `component_check_dialog._CheckWorker._stop_for_quit`).
        The wait is what is left of the ONE exit deadline shared by every
        exit hook (`quit_wait`), which also marks the exit as begun.
        """
        quit_wait.stop_and_wait(self, self.stop, quit_wait.begin_exit(MATCH_QUIT_WAIT_MS))

    def _release(self):
        """Drop the exit-time hook once the thread has finished."""
        application = QApplication.instance()
        if application is not None:
            try:
                application.aboutToQuit.disconnect(self._stop_for_quit)
            except TypeError:
                pass  # never connected, or already released

    def run(self):
        """@brief Find candidates locally; no AI requests are made."""
        from ..cad3d.process_log import ProcessCancelled
        try:
            from ..cad3d.kicad_models import model_candidates
            # A previous rejection/selection controls generation, not whether
            # the user may reopen this dialog to explore alternatives.
            proposal = deepcopy(self.component)
            proposal.pop('model_selection', None)
            report = model_candidates(proposal, limit=5, cancel=self.cancel)
        except ProcessCancelled:
            # MatchingCancelled: stopped on request, nothing to report.
            return
        except Exception as exc:
            if not self.cancel.is_set():
                self.failed.emit(str(exc))
            return
        # A search that finished just as it was cancelled is still dropped:
        # the dialog that asked for it has gone.
        if not self.cancel.is_set():
            self.done.emit(report)


@dataclass(frozen=True)
class PhotoTransform:
    """@brief Board-crop calibration: pixel (W/2, H/2) is millimeter (0, 0).

    The crop edges are the PCB body edges, so the horizontal and vertical
    pixel scales are independent (an anisotropic photo is calibrated, not
    corrected). Coordinates are continuous edge coordinates, not pixel
    centers: pixel column 0 starts at -length/2 mm.
    """

    pixel_width: int
    pixel_height: int
    body_length_mm: float
    body_width_mm: float

    def __post_init__(self):
        if not all(math.isfinite(v) and v > 0 for v in (
            self.pixel_width, self.pixel_height, self.body_length_mm, self.body_width_mm
        )):
            raise ValueError("Photo and PCB dimensions must be finite and positive")

    def mm_to_pixel(self, x: float, y: float) -> QPointF:
        """@brief Map board millimeters (center origin, Y down) to crop pixels.

        @param x Millimeters along the board length, positive to the right.
        @param y Millimeters along the board width, positive downward.
        @return Continuous pixel position in the crop.
        """
        return QPointF((x / self.body_length_mm + .5) * self.pixel_width,
                       (y / self.body_width_mm + .5) * self.pixel_height)

    def pixel_to_mm(self, x: float, y: float) -> QPointF:
        """@brief Inverse of mm_to_pixel: crop pixels to board millimeters.

        @param x Horizontal pixel position in the crop.
        @param y Vertical pixel position in the crop.
        @return Board point in millimeters, origin at the board center.
        """
        return QPointF((x / self.pixel_width - .5) * self.body_length_mm,
                       (y / self.pixel_height - .5) * self.body_width_mm)

    def local_to_item_pixel(self, rotation_deg: float, u: float, v: float) -> QPointF:
        """@brief Map a point of the component's LOCAL frame to item pixels.

        @param rotation_deg Clockwise rotation of the component in the photo.
        @param u Coordinate along the local length axis, in millimeters.
        @param v Coordinate along the local width axis, in millimeters.
        @return Pixel offset from the component center (the item origin).
        @note The rotation is applied in millimeters BEFORE the independent
              horizontal/vertical pixel scales, so anisotropic photos keep
              the metric right angle between the two local axes.
        """
        angle = math.radians(float(rotation_deg))
        c, s = math.cos(angle), math.sin(angle)
        sx = self.pixel_width / self.body_length_mm
        sy = self.pixel_height / self.body_width_mm
        return QPointF((u*c - v*s)*sx, (u*s + v*c)*sy)

    def item_pixel_to_local(self, rotation_deg: float, x: float, y: float) -> QPointF:
        """@brief Inverse of local_to_item_pixel: item pixels to LOCAL millimeters.

        @param rotation_deg Clockwise rotation of the component in the photo.
        @param x Horizontal pixel offset from the component center.
        @param y Vertical pixel offset from the component center.
        @return Point (u, v) along the local length and width axes, in millimeters.
        """
        angle = math.radians(float(rotation_deg))
        c, s = math.cos(angle), math.sin(angle)
        dx = x / (self.pixel_width / self.body_length_mm)
        dy = y / (self.pixel_height / self.body_width_mm)
        return QPointF(dx*c + dy*s, -dx*s + dy*c)

    def local_polygon(self, component: dict) -> QPolygonF:
        """@brief Outline of a component around its own center, in item pixels.

        @param component Dictionary with length_mm, width_mm and rotation_deg.
        @return Four corners, from (-l/2, -w/2) clockwise in the local frame.
        @note The rectangle is rotated in millimeters BEFORE the independent
              pixel scales are applied, so it keeps its metric right angles
              on an anisotropic photo.
        """
        rotation = float(component.get("rotation_deg", 0))
        half_l = float(component["length_mm"]) / 2
        half_w = float(component["width_mm"]) / 2
        return QPolygonF([
            self.local_to_item_pixel(rotation, x, y)
            for x, y in ((-half_l, -half_w), (half_l, -half_w),
                         (half_l, half_w), (-half_l, half_w))
        ])

    def normalized_box(self, component: dict) -> tuple[float, float, float, float]:
        """@brief Axis-aligned envelope of the outline as fractions of the crop.

        @param component Dictionary with x_mm, y_mm, length_mm, width_mm, rotation_deg.
        @return (left, top, right, bottom) in [0, 1] of the crop size, the
                format of the inventory's normalized ``_box`` cache.
        """
        center = self.mm_to_pixel(float(component["x_mm"]), float(component["y_mm"]))
        bounds = self.local_polygon(component).translated(center).boundingRect()
        return (bounds.left() / self.pixel_width, bounds.top() / self.pixel_height,
                bounds.right() / self.pixel_width, bounds.bottom() / self.pixel_height)


class _PhotoView(QGraphicsView):
    """@brief Photo canvas: left drag moves outlines, middle drag pans, wheel zooms.

    The view auto-fits the photo until the user zooms or pans; a manual
    zoom is then preserved across window resizes until fit is requested.

    While draw mode is armed (``set_draw_mode``) the left button no longer
    reaches the outlines, doubled or not: it rubber-bands a new rectangle over
    the photo and reports it through ``rectangle_drawn``. The gesture is
    deliberately inert unless it starts inside ``draw_bounds`` and travels more
    than DRAW_CLICK_PX on at least one axis, so a stray click on a crowded
    board creates nothing.
    """

    ## Scene rectangle the drawing gesture is confined to (the photo), set by
    ## the editor. None disables the check, which is only useful in isolation.
    draw_bounds = None

    ## Emitted on a completed drawing gesture with the scene rectangle drawn,
    ## already clipped to ``draw_bounds``.
    rectangle_drawn = pyqtSignal(QRectF)

    ## Emitted on a completed lasso gesture with the scene rectangle traced:
    ## the editor selects the outlines lying whole inside it.
    lasso_drawn = pyqtSignal(QRectF)

    ## Emitted after every change of scale (zoom, fit): the toolbar shows the
    ## percentage of the fitted photo.
    zoom_changed = pyqtSignal()

    def __init__(self, scene, parent=None):
        """@brief Build the view over `scene` in auto-fit mode, with no tool armed.

        @param scene Scene holding the photograph and the outlines.
        @param parent Owner widget (the review dialog).
        """
        super().__init__(scene, parent)
        self._draw_mode = False
        self._lasso_mode = False
        self._draw_origin = None
        self._draw_scene_origin = None
        self._draw_band = None
        self.setRenderHints(QPainter.RenderHint.Antialiasing |
                            QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setBackgroundBrush(QColor("#20242a"))
        # Repaint the whole viewport on every change: the selection halo, the
        # outline pens and the number labels are SCREEN-sized (cosmetic pens,
        # ItemIgnoresTransformations), so when the photo is shrunk they stick
        # out of the items' scene-unit bounding rectangles and the minimal
        # dirty region left their pixels behind as a trail while an outline
        # was dragged (user, 2026-10-09). The scene is one pixmap plus thin
        # outlines: a full repaint per move is cheap.
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self._pan_position = None
        self._fit_scale = 1.0
        self._fit_rect = None
        self._auto_fit = True
        self._resize_fit_timer = QTimer(self)
        self._resize_fit_timer.setSingleShot(True)
        self._resize_fit_timer.timeout.connect(self._apply_fit)

    def fit_photo(self, rect):
        """@brief Fit a scene rectangle in the viewport and re-enable auto-fit on resize.

        @param rect Scene rectangle to show whole, normally the photo bounds.
        """
        self._fit_rect = QRectF(rect)
        self._auto_fit = True
        self._apply_fit()

    def auto_fit(self) -> bool:
        """@brief Whether the view still follows the fitted photo (no user zoom or pan since).

        @return True until a zoom or a pan ends auto-fit; `fit_photo` turns it back on.
        """
        return self._auto_fit

    def _apply_fit(self):
        if not self._auto_fit or self._fit_rect is None:
            return
        self.fitInView(self._fit_rect, Qt.AspectRatioMode.KeepAspectRatio)
        self._fit_scale = self.transform().m11()
        self.zoom_changed.emit()

    def resizeEvent(self, event):
        """@brief Keep the photo fitted on viewport resizes while auto-fit is on.

        @param event Qt resize event, forwarded to the base class.
        """
        super().resizeEvent(event)
        if self._auto_fit:
            # Scrollbar visibility can resize the viewport during fitInView;
            # defer/coalesce the next fit instead of recursing in resizeEvent.
            self._resize_fit_timer.start(0)

    def zoom(self, factor):
        """@brief Scale the view by a factor, clamped between 1/8 and 64 times the fit scale.

        @param factor Multiplier applied to the current scale; >1 zooms in.
        @note Any zoom ends auto-fit: the user's scale survives resizes.
        """
        self._auto_fit = False
        current = self.transform().m11()
        target = min(self._fit_scale * 64, max(self._fit_scale / 8, current * factor))
        self.scale(target / current, target / current)
        self.zoom_changed.emit()

    def zoom_percent(self):
        """@brief Current scale as a percentage of the fitted photo (100 = fitted).

        @return Integer percentage of the fitted scale.
        """
        return round(self.transform().m11() / self._fit_scale * 100) if self._fit_scale else 100

    def wheelEvent(self, event):
        """@brief Zoom around the pointer with the wheel; other wheel input scrolls.

        @param event Qt wheel event; a vertical angle or pixel delta zooms,
            anything else is forwarded to the base class.
        """
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self.zoom(ZOOM_STEP ** max(-4, min(4, delta / 120)))
            event.accept()
        else:
            super().wheelEvent(event)

    def set_draw_mode(self, enabled):
        """@brief Arm or disarm the "draw a new component" gesture.

        @param enabled True to take the left button away from the outlines and
               use it to trace a rectangle instead.
        @note Disarming always drops a half-finished band: leaving a dangling
              rubber band on the scene would keep claiming a gesture that the
              user has abandoned.
        """
        self._draw_mode = bool(enabled)
        self._cancel_band()
        self._apply_draw_cursor()

    def set_lasso_mode(self, enabled):
        """@brief Arm or disarm the lasso: a left drag traces a rectangle that selects.

        @param enabled True to take the left button away from the outlines and
               trace a selection rectangle instead (reported by `lasso_drawn`).
        @note Same rubber band and same click threshold as the drawing gesture;
              unlike it, the lasso may start outside the photo (on the dark
              margin), because surrounding a group from outside is the
              natural gesture.
        """
        self._lasso_mode = bool(enabled)
        self._cancel_band()
        self._apply_draw_cursor()

    def lasso_mode(self) -> bool:
        """@brief Whether the next left drag on the photo selects outlines.

        @return True when the lasso gesture is armed.
        """
        return self._lasso_mode

    def _armed(self) -> bool:
        """Either gesture owns the left button."""
        return self._draw_mode or self._lasso_mode

    def _apply_draw_cursor(self):
        """Show the crosshair while armed; restore the normal pointer otherwise.

        Called again after a pan, which borrows the viewport cursor: without
        this, panning while armed would silently leave the pointer looking
        like the mode was off.
        """
        if self._armed():
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.viewport().unsetCursor()

    def draw_mode(self) -> bool:
        """@brief Whether the next left drag on the photo traces a new rectangle.

        @return True when the drawing gesture is armed.
        """
        return self._draw_mode

    def cancel_draw(self):
        """@brief Abandon a half-traced rectangle, leaving the armed state alone.

        @note For interruptions that are not a decision about the mode: the
              editor being hidden or closed mid-stroke. The release that would
              have completed the gesture may never arrive (the pointer grab
              dies with an unmapped window), so the pending origin must go with
              the band: otherwise a later release would commit a rectangle the
              user never traced.
        """
        self._cancel_band()

    def _cancel_band(self):
        """Forget the current gesture and remove its rubber band from the scene."""
        self._draw_origin = None
        self._draw_scene_origin = None
        if self._draw_band is not None:
            # The band belongs to the scene, not to the component items: it
            # must disappear without disturbing any outline.
            self.scene().removeItem(self._draw_band)
            self._draw_band = None

    def _show_band(self, scene_pos):
        """Draw the dashed preview of the rectangle being traced."""
        if self._draw_band is None:
            self._draw_band = QGraphicsRectItem()
            pen = QPen(QColor(SELECTION_HALO_COLOR), 1, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            self._draw_band.setPen(pen)
            self._draw_band.setBrush(QBrush(Qt.BrushStyle.NoBrush))
            self._draw_band.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            # Above every outline: the band is what the pointer is doing now.
            self._draw_band.setZValue(10)
            self.scene().addItem(self._draw_band)
        self._draw_band.setRect(QRectF(self._draw_scene_origin, scene_pos).normalized())

    def _clipped_to_bounds(self, rect):
        """Clamp each edge of a traced rectangle into ``draw_bounds``, per axis.

        Deliberately not ``QRectF.intersected``: a stroke drawn exactly
        vertically or horizontally on screen has a zero extent on one axis, and
        an empty rectangle intersects nothing, so the clip would return a null
        rectangle and the body would silently appear at the scene origin
        instead of under the pointer. Clamping the edges keeps a degenerate
        axis where the user put it; its size then comes from
        MIN_HANDLE_SIZE_MM, which is the floor's job.
        """
        if self.draw_bounds is None:
            return rect
        bounds = self.draw_bounds

        def clamp(value, low, high):
            return min(max(value, low), high)

        return QRectF(
            QPointF(clamp(rect.left(), bounds.left(), bounds.right()),
                    clamp(rect.top(), bounds.top(), bounds.bottom())),
            QPointF(clamp(rect.right(), bounds.left(), bounds.right()),
                    clamp(rect.bottom(), bounds.top(), bounds.bottom())))

    def mousePressEvent(self, event):
        """@brief Start a middle-button pan; other buttons reach the scene items.

        @param event Qt mouse press event (viewport coordinates, px).
        @note While draw mode is armed the left button starts a rectangle
              instead, and only if it goes down inside the photo: outside it
              there is nothing to measure, so the press is swallowed and the
              mode stays armed for the next attempt.
        """
        if self._armed() and event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.position().toPoint())
            if (self._lasso_mode or self.draw_bounds is None
                    or self.draw_bounds.contains(scene_pos)):
                self._draw_origin = event.position()
                self._draw_scene_origin = scene_pos
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._auto_fit = False
            self._pan_position = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        """@brief Keep the left button on the drawing gesture, doubled or not.

        @param event Qt mouse double-click event.
        @note MouseButtonDblClick is a distinct event type from
              MouseButtonPress, so without this override the second press of a
              quick retry would fall through to the outline under the pointer,
              select it and open the model chooser instead of starting a
              stroke. That is exactly what happens after a stroke rejected as
              too short, when the user presses again on the same spot inside
              the double-click interval. While armed the button belongs to the
              gesture, so the doubled press starts one like a single press
              does: swallowing it outright would make the retry silently inert.
        """
        if self._armed() and event.button() == Qt.MouseButton.LeftButton:
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        """@brief Scroll the viewport by the pointer motion while panning.

        @param event Qt mouse move event (viewport coordinates, px).
        @note A gesture in progress updates its rubber band instead, so the
              user sees the rectangle before committing to it. The gesture is
              only alive while the left button is actually held: a move
              arriving with no button pressed means the release happened
              somewhere this view never saw it (a pointer grab broken by the
              window being unmapped, for instance), so the band is dropped
              rather than left following the bare pointer and rather than left
              to be committed by the next stray release.
        """
        if self._draw_scene_origin is not None:
            if event.buttons() & Qt.MouseButton.LeftButton:
                self._show_band(self.mapToScene(event.position().toPoint()))
                event.accept()
                return
            self._cancel_band()
        if self._pan_position is not None:
            delta = event.position() - self._pan_position
            self._pan_position = event.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - round(delta.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - round(delta.y()))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        """@brief End a middle-button pan and restore the cursor.

        @param event Qt mouse release event (viewport coordinates, px).
        @note A drawing gesture is completed here: only a stroke that stays
              below DRAW_CLICK_PX on BOTH axes is a click that missed, and
              nothing is reported for it. One axis clearing the threshold is
              enough, because a long stroke that is deliberately thin (a
              pin-header edge, a shield seam) is a measurement, not a slip;
              MIN_HANDLE_SIZE_MM then holds the thin side. The rectangle is
              clipped to the photo, so a stroke that ends past the board edge
              still describes a body on the board.
        """
        if (self._armed() and event.button() == Qt.MouseButton.LeftButton
                and self._draw_scene_origin is not None):
            origin = self._draw_origin
            rect = QRectF(self._draw_scene_origin,
                          self.mapToScene(event.position().toPoint())).normalized()
            self._cancel_band()
            travel = event.position() - origin
            if abs(travel.x()) >= DRAW_CLICK_PX or abs(travel.y()) >= DRAW_CLICK_PX:
                if self._lasso_mode:
                    self.lasso_drawn.emit(rect)
                else:
                    self.rectangle_drawn.emit(self._clipped_to_bounds(rect))
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_position is not None:
            self._pan_position = None
            self._apply_draw_cursor()
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class _NumberLabel(QGraphicsSimpleTextItem):
    """@brief Screen-sized ID label with an opaque backing, readable on any PCB color."""

    def __init__(self, parent):
        """@brief Build the bold white label as a child of its component outline.

        @param parent Graphics item the label follows (the component outline).
        """
        super().__init__(parent)
        font = self.font()
        font.setBold(True)
        self.setFont(font)
        self.setBrush(QColor("white"))

    def paint(self, painter, option, widget=None):
        """@brief Paint a dark rounded backing behind the white text.

        @param painter QPainter already set up by the scene.
        @param option Style option of the item (QStyleOptionGraphicsItem).
        @param widget Widget being painted on, or None.
        @note The backing is opaque and darker than both the photograph and
              the neutral board backdrop, so the number stays readable whether
              the photograph is shown, attenuated or taken away.
        """
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(NUMBER_LABEL_BACKING_COLOR))
        painter.drawRoundedRect(self.boundingRect(), 2, 2)
        painter.restore()
        super().paint(painter, option, widget)


## Smallest local length/width (mm) a handle drag may leave behind. Not a
## limit on what the numeric fields accept: it only stops a stroke from
## collapsing the outline to nothing or pulling one edge past the opposite
## one, which would flip the rectangle. 0.2 mm is the narrowest standard chip
## package (01005: 0.4 x 0.2 mm), so no real body on a PCB is smaller and a
## shorter extent is an overshoot rather than a measurement.
MIN_HANDLE_SIZE_MM = 0.2

## Half side of a resize handle in device pixels: the handle ignores the view
## transform so it stays grabbable at every zoom level.
HANDLE_HALF_PX = 4.0

## Smallest clickable side of a body outline, in SCREEN pixels: one whole
## grip. Smaller targets could not be grabbed at fit zoom (user, 2026-10-09).
MIN_GRAB_PX = 2 * HANDLE_HALF_PX

## Minimum pointer travel, in viewport pixels, that makes a stroke on the
## photo a drawn rectangle instead of a click gone wrong. Derived from the
## grip size, not chosen by trial: a box narrower than one whole handle could
## not be grabbed again afterwards, so a stroke that small is a slip of the
## hand and not a measurement. The threshold is on the SCREEN, where the hand
## shakes, and is therefore independent of the photo calibration; the metric
## floor on the resulting body is MIN_HANDLE_SIZE_MM, a different question.
## One axis clearing it is enough: a body can legitimately be long and thin,
## and its thin side is held by MIN_HANDLE_SIZE_MM rather than by this.
##
## Declared consequence of measuring travel on the screen: the dead zone has a
## metric size that depends on the zoom,
##
##     dead zone [mm] = DRAW_CLICK_PX / view_scale * board_mm / crop_px,
##
## so it shrinks as the user zooms in and is at its worst at the minimum zoom
## ``zoom`` allows (fit/8). Measured on the 400 x 100 px crop of a 40 x 20 mm
## board used by the tests, at fit/8 a deliberate 3.3 x 6.7 mm stroke is still
## discarded, and in silence. That is accepted rather than tuned away: a
## smaller threshold would let a shaky click leave a body no grip could take
## hold of again. It is, however, the reason a stroke meant to measure
## something belongs at fit zoom or closer, and the reason this constant must
## not be reasoned about in millimeters.
DRAW_CLICK_PX = 2 * HANDLE_HALF_PX

## Handle screen angles are quantized to 45 degree sectors: Qt only offers
## horizontal, vertical and the two diagonal resize cursors.
_CURSOR_SECTOR_DEG = 45.0

## Colour of the halo drawn behind the selected outline. White is chosen for
## contrast against the dark soldermask and the coloured status pen alike:
## the halo never carries status, it only says "this one is selected".
SELECTION_HALO_COLOR = "#ffffff"

## Cosmetic pen widths in device pixels: the halo must stay clearly wider
## than the status pen it surrounds at every zoom level, otherwise a thick
## status line would hide the highlight.
SELECTED_PEN_WIDTH_PX = 3
UNSELECTED_PEN_WIDTH_PX = 2
SELECTION_HALO_WIDTH_PX = 9

## Opaque backing painted behind every number label. Darker than the board
## backdrop below, so the label reads as a label and not as part of the board.
NUMBER_LABEL_BACKING_COLOR = "#101318"

## Backdrop states of the review canvas, in the order the toolbar control
## cycles through them: the photograph whole, attenuated, then gone.
PHOTO_FULL = "full"
PHOTO_DIMMED = "dimmed"
PHOTO_HIDDEN = "hidden"
PHOTO_STATES = (PHOTO_FULL, PHOTO_DIMMED, PHOTO_HIDDEN)

## Opacity of the attenuated photograph. The board stays recognisable (which
## component each outline sits on is still judgeable, and that IS the review)
## while most of its contrast is given back to the outlines. Low enough that
## the composite over BOARD_BACKDROP_COLOR stays much closer to the backdrop
## than to the photograph, so the guarantee below is only mildly weakened;
## the state that guarantees it outright is PHOTO_HIDDEN.
PHOTO_DIMMED_OPACITY = .25

## Neutral fill drawn over the board area when the photograph is attenuated or
## taken away. Chosen for measurable contrast, not by eye: its relative
## luminance (~0.038) keeps the WCAG contrast ratio above 3:1 against the
## DARKEST of the status colours (red #ef5350, ratio ~3.4) and therefore
## against the other two and the white halo as well. The status colours carry
## meaning and are explained in the legend, so the backdrop is what gets
## chosen around them. It is also lighter than the view background, which is
## what makes the board area, and hence "outside the PCB", still readable.
BOARD_BACKDROP_COLOR = "#32373e"

## Board outline drawn with that backdrop. With the pixmap gone this is the
## only remaining evidence of where the PCB ends, so a component flagged
## "fuori dai bordi PCB" stays judgeable. Grey on purpose: it must not be
## mistaken for a status-coloured component outline nor for the white halo.
BOARD_BORDER_COLOR = "#8a93a0"
BOARD_BORDER_WIDTH_PX = 2

## Declared classes that mean "a body is here, I am not saying what family it
## belongs to". Not a vocabulary invented for this dialog: it is the same set
## ``cad3d.kicad_models`` uses to refuse to certify an identity, so the review
## and the generator agree on what "untyped" means. ``other`` and ``unknown``
## are the schema's own escape hatches; ``semiconductor_unknown`` is the one
## the model is told to use when it can see leads and a tab but will not
## choose between a transistor and a regulator.
UNDETERMINED_TYPE_CLASSES = ("semiconductor_unknown", "unknown", "other")

## Class confidences that do NOT support the family a component declares. The
## consequence downstream is the same as an unknown class: ``kicad_models``
## will not certify an identity, so the body ends up as a generic volume.
UNDETERMINED_TYPE_CONFIDENCES = ("low",)

## Fourth outline status: the model declined to determine this body's type.
## Chosen against the three that already carry meaning, not by taste. Its
## contrast against BOARD_BACKDROP_COLOR is 4.8:1, above the 3:1 floor and
## above the darkest status already accepted (red, 3.4:1). Its hue is the only
## one of the four with a dominant blue channel (0xf9 against 0x50, 0x33 and
## 0x80), so it stays a distinct signal where red and green do not, and it
## cannot be read as "fuori PCB" (red) nor as the generic "da verificare"
## (orange).
UNDETERMINED_TYPE_COLOR = "#c58af9"

## Icon drawing the canvas state, per photo state (same icons as the detector
## review, «Corpi rilevati»).
_PHOTO_STATE_ICONS = {"full": "photo-full.svg", "dimmed": "photo-dimmed.svg",
                      "hidden": "photo-hidden.svg"}

## Second line of the photo command's tooltip, after the current state.
_PHOTO_BUTTON_EXPLANATION = (
    "Su una foto scura e affollata i contorni si leggono meglio quando la fotografia "
    "si fa da parte; il bordo della PCB resta disegnato.")

## First paragraph of the «Come si usa» popup.
_INFO_INTRO = (
    "Correggi l'inventario: sposta, ridimensiona, aggiungi o elimina i rettangoli, "
    "poi «Applica correzioni». «Parametri…» apre nome, tipo, altezza e cosa ha letto l'AI.")

## Coordinate convention, the last line of the popup.
_INFO_ORIGIN = "Origine: centro PCB, X destra, Y basso; rotazione oraria."

## Marker appended to the list row of such a body. Distinct from the existing
## "[!]", which only says "this row has at least one warning" and is therefore
## on nearly every row before a model is chosen: it could not single this one
## out. A body that is both keeps both markers.
UNDETERMINED_LIST_MARKER = "[?]"

## Data of the category-filter entry that gathers the bodies whose type is
## undetermined (``type_undetermined``), shown only when there are any (user,
## 2026-09-27: «se ci sono componenti non classificati deve esserci una voce»).
## Not a ``kind``: those bodies carry kinds such as "ic" or "generic", so no
## ordinary category entry could collect them. The angle brackets keep it
## apart from any spelling a detector can produce.
UNDETERMINED_FILTER = "<type undetermined>"
PROPOSED_FILTER = "<category proposed>"
CONFLICT_FILTER = "<category conflict>"

## Outline of a body the vision model added with no detector proposal and that
## nobody has kept yet (``_ai_only_excluded`` True, HANDOFF 141). Dashed and
## tinted like the weak proposals of the former detector-review window, so the
## reading stays one visual language for «shown, but not chosen».
## Light enough for the 3:1 floor against
## BOARD_BACKDROP_COLOR, and the dash keeps it distinct for anyone who does not
## tell the tints apart.
AI_ONLY_EXCLUDED_COLOR = "#f9e2af"

## Fill alpha of such an outline: lower than an ordinary one, it is not part
## of the inventory until kept.
AI_ONLY_EXCLUDED_FILL_ALPHA = 6

## Second paragraph of the «Come si usa» popup: AI-only bodies are opt-in.
_INFO_AI_ONLY = (
    "I contorni gialli tratteggiati sono corpi aggiunti dal solo modello, senza una "
    "proposta del rilevatore: li vedi, ma restano fuori dalla tabella e dal modello STEP finché "
    "non li tieni (T). Spostarne, ridimensionarne o modificarne uno vale come tenerlo.")


## List markers of the «Copia formato» session (HANDOFF 172): the body the
## format was copied from and the bodies it was pasted on.
FORMAT_SOURCE_MARKER = "[sorgente]"
FORMAT_TARGET_MARKER = "[incollato]"

## The «Copia formato» source must stand out (user, 2026-10-02): a filled
## yellow box on the photo and a filled yellow list row with dark text.
FORMAT_SOURCE_FILL_ALPHA = 110
FORMAT_SOURCE_TEXT_COLOR = "#1e1e2e"

## Fields a detector-stage paste leaves to the target (user, 2026-10-02:
## «a parte il posizionamento deve copiare ed incollare tutto»): its place on
## the photo and its identity -- every proposal keeps its own id, name and
## original detector box -- and its PROVENANCE: how the detector found it
## (origin, low confidence, left out for review and the detector's own verdict
## on it, source line), which is a fact
## about that box, not a format (adversarial review B4, 2026-10-02).
## The stable uid (`component_state.COMPONENT_UID_KEY`) is identity too: a
## paste that copied the source's uid onto an EARLIER row would make the
## target keep the source's identity and the source receive a new one
## (`ensure_component_uids` keeps the first in list order).
## Everything else comes from the source.
DETECTOR_TARGET_FIELDS = ("_id", COMPONENT_UID_KEY, "name", "_yolo_proposal_id",
                          "x_mm", "y_mm", "_box",
                          "_yolo_original_box", "_yolo_origin", "_yolo_low_confidence",
                          "_yolo_review_only", DETECTOR_REVIEW_ONLY_FIELD,
                          "_source", "_yolo_source_before_manual")

## Stages of the one review window (HANDOFF 162). STAGE_DETECTOR reviews the
## local detector's proposals before the paid AI call; STAGE_INVENTORY the
## reconciled inventory after it. Same canvas, list, filter, zoom and photo
## control; what differs is what a row IS and what OK/Apply means.
STAGE_DETECTOR = "detector"
STAGE_INVENTORY = "inventory"
STAGES = (STAGE_DETECTOR, STAGE_INVENTORY)

## Marker on the list row of a body whose detector class maps (through
## photo_inventory.YOLO_CLASS_KINDS) to a kind other than the one the AI
## declared: the two readings disagree and the row is worth a second look.
## Only when the detector's class HAS a kind: an unmapped or ambiguous class
## is not a disagreement, it is an absence of opinion.
DETECTOR_DISAGREES_MARKER = "[≠]"

## Ghost outline of the detector's original box under the selected body
## (inventory stage): grey and dotted, so it can be mistaken neither for a
## status colour nor for the selection halo. Drawn only when it differs from
## the current outline by more than one crop pixel on some side.
DETECTOR_GHOST_COLOR = BOARD_BORDER_COLOR
DETECTOR_GHOST_WIDTH_PX = 1
DETECTOR_GHOST_TOLERANCE_PX = 1.0

## First paragraph of «Come si usa» in the detector stage (the same words the
## detector review always used).
_INFO_DETECTOR_INTRO = (
    "I riquadri sono le proposte del rilevatore. Tieni quelli che sono componenti, "
    "elimina gli altri, aggiungi quelli che mancano. I tratteggiati sono le proposte "
    "su cui non si è fidato: ci sono perché una confidenza bassa non è prova di "
    "assenza.")

## Second paragraph of the detector stage: sub-threshold proposals are opt-in.
_INFO_DETECTOR_LOW = (
    "Le proposte puntinate sono sotto la soglia di confidenza del rilevatore: le vedi, "
    "ma restano escluse e non vanno al modello a pagamento finché non le tieni (T). "
    "Spostarne o ridimensionarne una vale come tenerla.")

## Third paragraph of the inventory stage: the detector's reading is kept.
_INFO_DETECTOR_COMPARISON = (
    "Ogni corpo conserva la lettura del rilevatore locale (classe, confidenza, riquadro): "
    "la vedi in «Parametri…», il marcatore [≠] segnala una classe diversa da quella "
    "dell'AI e, sul corpo scelto, il riquadro originale del rilevatore è disegnato in "
    "grigio punteggiato quando differisce da quello attuale.")


def left_out(component) -> bool:
    """@brief Whether a body is shown but not selected: it must not reach the next step.

    @param component Row of either stage.
    @return True for an AI-only body nobody kept (``ai_only_excluded``) and for
        a sub-threshold detector proposal nobody kept
        (``photo_yolo.awaiting_user_keep``): one visual language, dashed and
        pale, for «proposed, not chosen» in both stages.
    """
    return ai_only_excluded(component) or awaiting_user_keep(component)


def pending_proposal(component) -> bool:
    """@brief Whether «Tieni» (T) applies to this body.

    @param component Row of either stage.
    @return True for an AI-only body (whatever its decision) and for a
        sub-threshold detector proposal (``_yolo_low_confidence``).
    """
    return ai_only_proposal(component) or (
        isinstance(component, dict) and component.get("_yolo_low_confidence") is True)


def detector_reading(component):
    """@brief The local detector's reading of a body, from whichever key carries it.

    @param component Row of either stage.
    @return ``photo_crop_reading.detector_evidence``: the row's own ``_yolo_*``
        keys (a proposal, a yolo-only component) or the ``_detector_evidence``
        the reconciliation copied from the single source proposal; None when
        the row carries neither (a merge of proposals, a body drawn in the
        inventory stage, an AI-only body). A proposal row adds its own box,
        size and manual mark to the reading: its geometry IS the detector's
        (or, once ``manual_box`` says so, the reviewer's).
    """
    from ..services.photo_crop_reading import detector_evidence
    reading = detector_evidence(component)
    if reading is not None and "_yolo_class" in component:
        for key, field in (("length_mm", "length_mm"), ("width_mm", "width_mm"),
                           ("_box", "box"), ("_yolo_manual_box", "manual_box")):
            if key in component and field not in reading:
                value = component[key]
                reading[field] = list(value) if isinstance(value, (list, tuple)) else value
    return reading


def detector_kind(reading):
    """@brief The kind the detector's class maps to, or None when it maps to nothing.

    @param reading A ``detector_reading``.
    @return The ``photo_inventory.YOLO_CLASS_KINDS`` kind of the reading's
        class; None for an ambiguous class, an empty one or one the table
        does not know. None means «no opinion», never «generic».
    """
    if not isinstance(reading, dict) or reading.get("class_ambiguous") is True:
        return None
    name = reading.get("class")
    if not isinstance(name, str) or not name.strip():
        return None
    from ..services.photo_inventory import YOLO_CLASS_KINDS
    return YOLO_CLASS_KINDS.get(name.strip())


def detector_disagrees(component) -> bool:
    """@brief Whether the detector's class and the row's kind name different families.

    @param component Inventory row.
    @return True when ``detector_kind`` gives a kind and it differs
        (case-insensitively) from the row's ``kind``. False when the detector
        has no opinion, when the row has no kind, or when they agree.
    """
    kind = detector_kind(detector_reading(component))
    declared = component.get("kind") if isinstance(component, dict) else None
    if kind is None or not isinstance(declared, str) or not declared.strip():
        return False
    return kind.casefold() != declared.strip().casefold()


def _size_text(reading):
    """«L×W mm» of a detector reading, or '' when it carries no size."""
    length, width = reading.get("length_mm"), reading.get("width_mm")
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (length, width)):
        return f"{length:.1f}×{width:.1f} mm"
    return ""


def detector_row_label(proposal, _tr) -> str:
    """@brief List row of a detector proposal: class, confidence, state and size.

    @param proposal Detector proposal row.
    @param _tr Translator.
    @return e.g. «resistor · 0.83 · 2.4×1.3 mm», «led · 0.31 · bassa
        confidenza · non tenuta · 4.0×1.9 mm», «generico · aggiunto a mano ·
        ritoccato · 1.0×0.5 mm». The state is there because whoever moves or
        resizes a box must see at once what changed, and a hand-touched body
        must be recognisable as such.
    """
    origin = proposal.get("_yolo_origin")
    confidence = proposal.get("_yolo_confidence")
    if origin == "user_added":
        state = _tr("aggiunto a mano")
    else:
        state = f"{confidence:.2f}" if isinstance(confidence, (int, float)) else "?"
        if proposal.get("_yolo_low_confidence"):
            # Over a body already found: confident, but not a body of its own.
            state += " · " + (_tr("sopra un altro corpo") if proposal.get("_yolo_on_body_of")
                                        else _tr("bassa confidenza")) + " · " + (
                _tr("non tenuta") if awaiting_user_keep(proposal) else _tr("tenuta"))
        elif proposal.get("_yolo_review_only"):
            state += " · " + _tr("debole")
        if proposal.get("_yolo_manual_box"):
            state += " · " + _tr("ritoccato")
    text = f"{proposal.get('_yolo_class') or _tr('generico')} · {state}"
    length, width = proposal.get("length_mm"), proposal.get("width_mm")
    if isinstance(length, (int, float)) and isinstance(width, (int, float)):
        text += f" · {length:.1f}×{width:.1f} mm"
    return text


def ai_only_proposal(component) -> bool:
    """@brief Whether a body was added by the vision model alone (no detector proposal).

    @param component Photo component dict.
    @return True when the inventory marked it with ``_ai_only_excluded``,
        whatever the current decision: the key exists only on those bodies.
    """
    return isinstance(component, dict) and "_ai_only_excluded" in component


def ai_only_excluded(component) -> bool:
    """@brief Whether an AI-only body is still left out (proposed, not selected).

    @param component Photo component dict.
    @return True while nobody has kept it: it must not reach the table nor the 3D.
    """
    return isinstance(component, dict) and component.get("_ai_only_excluded") is True


## Value shown for an attribute the component dict does not carry. The
## drill-down never invents: a missing reading is said to be missing.
ATTRIBUTE_UNAVAILABLE = "non disponibile"

## ``_crop_reading`` outcomes written by the crop reading stage, as the
## drill-down names them. Any other value is shown as it is: it is data.
_CROP_READING_OUTCOMES = {
    "agreed": "concordi (adottate)",
    "disagreed": "discordi (da rivedere)",
    "inconclusive": "inconcludenti (da rivedere)",
    "outvoted": "in minoranza contro rilevatore e inventario (riga tenuta)",
    "failed": "fallite",
}

## AI confidence grades as the drill-down names them.
_CONFIDENCE_GRADES = {"high": "alta", "medium": "media", "low": "bassa"}


def _text(value):
    """Stripped text of ``value`` when it is a non-empty string, else None."""
    return value.strip() if isinstance(value, str) and value.strip() else None


## Heading and band colour of the two sections of «Parametri componente»
## (user, 2026-09-30, HANDOFF 163): the detector's section wears the green of
## its outlines on the photo, the AI's a neutral band, so the eye tells them
## apart before reading. Dark tints, as the whole application is dark.
DETECTOR_SECTION_TITLE = "Rilevatore locale (YOLO)"
DETECTOR_SECTION_COLOR = "#1f4d33"
AI_SECTION_TITLE = "Lettura AI"
AI_SECTION_COLOR = "#3a3f47"
KICAD_SECTION_TITLE = "Modello KiCad"
KICAD_SECTION_COLOR = "#3d3a5c"
CORRECTIONS_TITLE = "Correzioni"

## Provenance of a detector proposal, by its ``origin``.
_DETECTOR_ORIGINS = {"operating_threshold": "sopra la soglia operativa del rilevatore",
                     "low_confidence_review": "sotto la soglia: da tenere a mano",
                     "user_added": "tracciato a mano in revisione"}


def detector_section_lines(component, _tr, stage=STAGE_INVENTORY) -> list[tuple[str, str]]:
    """@brief The detector's section: class, confidence, measured box, provenance.

    @param component Row of either stage.
    @param _tr Translator of the Italian labels.
    @param stage STAGE_INVENTORY (default) or STAGE_DETECTOR: only the
        inventory stage has an AI type to compare the class with.
    @return ``(label, value)`` pairs read from ``detector_reading``; empty
        when the row carries no reading (a merge of proposals, a body drawn
        in the inventory stage, an AI-only body): nothing is invented. The
        box size is the one the DETECTOR measured, not the body's current
        dimensions, which the user edits by dragging.
    """
    reading = detector_reading(component)
    if not reading:
        return []
    lines = []
    if reading.get("origin") == "user_added":
        lines.append((_tr("Classe"), _tr("aggiunto a mano") + " · " + _tr("generico")))
    else:
        name = reading.get("class")
        text = name.strip() if isinstance(name, str) and name.strip() else _tr("generico")
        if reading.get("class_ambiguous") is True:
            text += " · " + _tr("classe ambigua")
        if stage == STAGE_INVENTORY and detector_disagrees(component):
            text += " · " + _tr("diverso dal tipo AI")
        lines.append((_tr("Classe"), text))
        confidence = reading.get("confidence")
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
            text = f"{confidence:.2f}"
            if reading.get("low_confidence") is True:
                text += " · " + _tr("bassa confidenza")
            lines.append((_tr("Confidenza"), text))
    size = _size_text(reading)
    if size:
        lines.append((_tr("Riquadro"), size))
    origin = _DETECTOR_ORIGINS.get(reading.get("origin"))
    provenance = _tr(origin) if origin else _tr(ATTRIBUTE_UNAVAILABLE)
    if reading.get("manual_box") is True and reading.get("origin") != "user_added":
        provenance += " · " + _tr("riquadro ritoccato a mano")
    lines.append((_tr("Provenienza"), provenance))
    return lines


def ai_section_lines(component, _tr) -> list[tuple[str, str]]:
    """@brief The AI's section: type, package, marking, crop readings, KiCad model.

    Four lines (user, 2026-09-29, HANDOFF 151-bis: «troppe informazioni»):
    type, package and marking as the AI read them, each with its declared
    confidence; the outcome of the two crop readings. The KiCad model has
    its own section (kicad_section_lines, HANDOFF 165). Reading only: nothing is computed from the photo and nothing is
    guessed. A missing type or crop outcome is reported as
    ATTRIBUTE_UNAVAILABLE; a missing package or marking is said so in words.
    Dimensions are edited on the photo, warnings live in the details popup.

    @param component Inventory row.
    @param _tr Translator of the Italian labels.
    @return Ordered ``(label, value)`` pairs; values shown as data.
    """
    missing = _tr(ATTRIBUTE_UNAVAILABLE)

    def grade(key):
        value = _text(component.get(key))
        if value is None:
            return ""
        return " · " + _tr("confidenza") + " " + _tr(_CONFIDENCE_GRADES.get(value.lower(), value))

    lines = []
    declared = _text(component.get("class")) or _text(component.get("kind"))
    lines.append((_tr("Tipo"), (declared + grade("class_confidence")) if declared else missing))
    if component.get('_smd_prediction'):
        prediction = component['_smd_prediction']
        lines.append((_tr("Rete SMD locale"),
                      f"{prediction['class']} · {prediction['class_confidence']:.1%}"))
        angle = prediction.get('rotation_deg')
        lines.append((_tr("Rotazione KiCad proposta"),
                      f"{angle:g}° · {prediction['rotation_confidence']:.1%}"
                      if angle is not None else _tr("non disponibile")))
        # Who decided the type (user, 2026-10-02): the network, or the AI
        # re-check of the crops for only the bodies the network did not recognise.
        if component.get('_smd_superseded'):
            # Edited by hand after the reading: the network no longer decides anything.
            verdict = _tr("superato da una modifica manuale")
        elif prediction.get('accepted'):
            verdict = _tr("risolto in locale, nessuna chiamata AI")
        elif component.get('_smd_ai_recheck'):
            verdict = _tr("non riconosciuto: riverifica AI del ritaglio")
        else:
            verdict = _tr("non riconosciuto: resta generico")
        lines.append((_tr("Esito rete SMD"), verdict))
    if component.get('_category_source') == 'yolo_proposal':
        lines.append((_tr("Origine categoria"), _tr("YOLO: proposta non confermata")))
    if component.get('_ai_class_proposal'):
        lines.append((_tr("Categoria proposta dall'AI"), str(component['_ai_class_proposal'])))
    package = _text(component.get("package"))
    lines.append((_tr("Package"), (package + grade("package_confidence")) if package
                  else _tr("non dichiarato")))
    shield = component.get("shield")
    if shield in ("present", "absent"):
        declared = _tr("Presente") if shield == "present" else _tr("Assente")
        if component.get("_shield_source") == "user":
            # Not a reading of the AI: the user's own declaration.
            declared = f"{declared} · {_tr('dichiarato dall’utente')}"
        lines.append((_tr("Schermo metallico"), declared))
    marking = _text(component.get("marking"))
    lines.append((_tr("Sigla letta"),
                  (marking + grade("marking_confidence")) if marking else _tr("nessuna")))
    outcome = _text(component.get("_crop_reading"))
    outcome_text = _tr(_CROP_READING_OUTCOMES.get(outcome.lower(), outcome)) if outcome else missing
    class_status = component.get("_crop_class_status")
    class_messages = {
        "supported": "categoria sostenuta dalle due letture",
        "inventory_retained": "categoria mantenuta dall'inventario, non confermata dai ritagli",
        "conflict": "categoria in conflitto, da verificare",
        "unknown": "categoria non determinata dai ritagli",
    }
    if class_status in class_messages:
        outcome_text += " · " + _tr(class_messages[class_status])
    lines.append((_tr("Letture del ritaglio"),
                  outcome_text))
    return lines


def kicad_section_lines(component, _tr) -> list[tuple[str, str]]:
    """@brief The KiCad section: the state of the model as the user will meet it in the solid.

    @param component Inventory row.
    @param _tr Translator of the Italian labels.
    @return One ``(label, value)`` pair, from `_kicad_model_state`.
    """
    report = component.get("model_match") or {}
    selection = component.get("model_selection") or {}
    attachment = report.get("attachment")
    if selection.get("status") == "confirmed":
        origin = "Scelta manuale"
    elif attachment == "accepted_library":
        origin = "Archivio consolidati"
    elif attachment in ("automatic", "provisional"):
        origin = "Ricerca nella libreria KiCad"
    elif component.get("model_path") or report.get("selected_path"):
        origin = "Provenienza non disponibile"
    else:
        origin = "Nessun modello assegnato"
    lines = [(_tr("Modello KiCad"), _kicad_model_state(component, _tr)),
             (_tr("Provenienza modello KiCad"), _tr(origin))]
    prediction = component.get('_smd_prediction') or {}
    if prediction:
        lines.append((_tr("Footprint KiCad"), prediction.get('footprint') or
                      _tr("Da verificare") + f" ({len(prediction.get('footprint_candidates', []))})"))
    if attachment == "accepted_library" and selection.get("status") != "confirmed":
        orientation = report.get("accepted_orientation") or {}
        if orientation.get("status") == "matched":
            value = f"{orientation['rotation_deg']:g}° · " + _tr("da ritaglio verificato") + f" #{orientation['image_id']}"
        else:
            value = _tr("Da verificare: orientamento del ritaglio non disponibile o ambiguo")
        lines.append((_tr("Orientamento da consolidati"), value))
    return lines


def component_attribute_sections(component, _tr, stage=STAGE_INVENTORY):
    """@brief The three sections of «Parametri componente»: detector, AI, KiCad (HANDOFF 165).

    @param component Photo component dict (the review's own row).
    @param _tr Translator of the Italian labels (``self._tr`` of the dialog).
    @param stage STAGE_INVENTORY (default) or STAGE_DETECTOR.
    @return ``[(title, colour, lines)]`` in display order: the detector's
        reading (or «nessuna proposta singola del rilevatore»), the AI's
        reading (type, package, marking, crop readings), the KiCad model.
        In the detector stage the last two say only that they become
        available after the AI inventory: nothing has been read yet, so
        nothing is shown as if it had.
    """
    if not isinstance(component, dict):
        return []
    detector = detector_section_lines(component, _tr, stage) or [
        (_tr("Lettura"), _tr("nessuna proposta singola del rilevatore"))]
    if stage == STAGE_DETECTOR:
        later = [(_tr("Lettura"), _tr("disponibile dopo l'inventario AI"))]
        ai, kicad = later, list(later)
    else:
        ai = ai_section_lines(component, _tr)
        kicad = kicad_section_lines(component, _tr)
    return [(_tr(DETECTOR_SECTION_TITLE), DETECTOR_SECTION_COLOR, detector),
            (_tr("Rete SMD locale" if component.get('_smd_prediction') else AI_SECTION_TITLE), AI_SECTION_COLOR, ai),
            (_tr(KICAD_SECTION_TITLE), KICAD_SECTION_COLOR, kicad)]


def component_attribute_lines(component, _tr, stage=STAGE_INVENTORY) -> list[tuple[str, str]]:
    """@brief The readings of one body as a flat list: the detector's first, then the AI's.

    @param component Photo component dict (the review's own row).
    @param _tr Translator of the Italian labels.
    @param stage STAGE_INVENTORY (default) or STAGE_DETECTOR.
    @return ``detector_section_lines`` (empty when the row carries no
        reading: nothing invented) followed, in the inventory stage, by
        ``ai_section_lines``. The sectioned form for the modal is
        ``component_attribute_sections``.
    """
    if not isinstance(component, dict):
        return []
    lines = detector_section_lines(component, _tr, stage)
    if stage == STAGE_INVENTORY:
        lines += ai_section_lines(component, _tr) + kicad_section_lines(component, _tr)
    return lines


def _kicad_model_state(component, _tr) -> str:
    """State of the KiCad model as the user will meet it in the solid.

    The review opened at the pipeline pause runs BEFORE the library search
    (step 2 of the generation, after «Applica correzioni»): then no
    ``model_match`` exists yet and the line says so, instead of a «not
    chosen» that reads as a failure (user, 2026-09-29: the solid showed a
    SOT-23-6 the review had called unchosen). Afterwards the line names the
    matcher's own status and the file it hooked, if any.
    """
    # CONTRACT CHANGED 2026-11-15 (round 2): «state: file» is composed through
    # the catalogue template «{label}: {value}», so French writes its space
    # before the colon (it was a literal ": " concatenation).
    def labelled(state, value):
        """The translated state, followed by its value when there is one."""
        return _tr("{label}: {value}").format(label=state, value=value) if value != "" else state

    selection = component.get("model_selection") or {}
    if isinstance(selection, dict) and selection.get("status") == "confirmed":
        path = _text(selection.get("path"))
        return labelled(_tr("confermato"), Path(path).name if path else "")
    match = component.get("model_match")
    if not isinstance(match, dict) or not _text(match.get("status")):
        return _tr("non ancora cercato: la ricerca in libreria parte dopo «Applica correzioni»")
    status = match["status"].strip()
    hooked = _text(match.get("selected_path"))
    file_name = Path(hooked).name if hooked else ""
    if status in ("provisional_matched", "auto_matched"):
        return labelled(_tr("agganciato dalla sola geometria, da confermare"), file_name)
    if status == "library_matched":
        return labelled(_tr("dall'archivio dei tuoi abbinamenti, da confermare"), file_name)
    if status == "review_required":
        candidates = match.get("candidates")
        count = len(candidates) if isinstance(candidates, list) else 0
        return labelled(_tr("candidati da scegliere"), str(count))
    if status == "unresolved":
        return _tr("nessun candidato compatibile in libreria")
    if status == "import_failed":
        return labelled(_tr("importazione STEP fallita"), file_name)
    return _tr("non confermato") + " · " + status

def _section_band(title, colour) -> str:
    """One heading band of the modal: a one-cell table with ``bgcolor`` (Qt paints those)."""
    return ("<table width='100%' cellpadding='3' cellspacing='0' style='margin:6px 0 4px 0'>"
            f"<tr><td bgcolor='{colour}'><b>{escape(title)}</b></td></tr></table>")


def _photo_handle(rotation_deg, edge):
    """Photo-frame signs (hx, hy) of a local resize edge, for ``mark_manual_box``.

    The local edge ``(eu, ev)`` is expressed on the body's own axes; the
    detector's clipped sides are named in the photo frame. At 0 degrees the
    two coincide; at 90 the local u axis points down the photo and v points
    left; at 180 and 270 the signs flip accordingly. Any other angle names no
    photo side (MOVE_HANDLE): a rotated body's edge is not one side of the
    photo, and no clipped side is dropped for it. Declared heuristic: the
    detector's own proposals are axis aligned (0 or 90), so the exact cases
    are the ones that occur.
    """
    eu, ev = edge
    turns = int(round(float(rotation_deg) / 90.0)) % 4
    if abs(float(rotation_deg) - round(float(rotation_deg) / 90.0) * 90.0) > 1e-6:
        return MOVE_HANDLE
    if turns == 0:
        return (eu, ev)
    if turns == 1:
        return (-ev, eu)
    if turns == 2:
        return (-eu, -ev)
    return (ev, -eu)


def _normalized_box_rect(box, photo_rect):
    """Scene rectangle of a normalised (x0, y0, x1, y1) box, or None when it is not one."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None
    return QRectF(x0 * photo_rect.width(), y0 * photo_rect.height(),
                  (x1 - x0) * photo_rect.width(), (y1 - y0) * photo_rect.height())


class _DetectorGhost(QGraphicsRectItem):
    """@brief Dotted grey outline of the detector's original box under the selected body.

    Permanent furniture of the canvas (like the board backdrop), shown and
    placed by ``PhotoReviewDialog._refresh_detector_ghost``; it takes no mouse
    button and is never part of what the review returns.
    """

    def __init__(self):
        """@brief Build the dotted outline, hidden and inert, above the outlines."""
        super().__init__()
        pen = QPen(QColor(DETECTOR_GHOST_COLOR), DETECTOR_GHOST_WIDTH_PX)
        pen.setCosmetic(True)
        pen.setStyle(Qt.PenStyle.DotLine)
        self.setPen(pen)
        self.setBrush(QBrush(Qt.BrushStyle.NoBrush))
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(50)
        self.hide()


class _BoardBackdrop(QGraphicsRectItem):
    """@brief Neutral board rectangle shown when the photograph steps back.

    Its own type, so that code enumerating the scene can tell it apart from
    the transient rubber band of a drawing gesture, which is a plain
    QGraphicsRectItem. It is inert: it takes no mouse button, so selecting,
    moving and drawing behave exactly as they do over the photograph.
    """

    def __init__(self, rect):
        """@brief Build the hidden backdrop covering `rect`, below the photograph.

        @param rect Scene rectangle of the photograph (QRectF or compatible).
        """
        super().__init__(QRectF(rect))
        pen = QPen(QColor(BOARD_BORDER_COLOR), BOARD_BORDER_WIDTH_PX)
        pen.setCosmetic(True)
        self.setPen(pen)
        self.setBrush(QBrush(QColor(BOARD_BACKDROP_COLOR)))
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        # Below the photograph: attenuating the photograph must fade it into
        # this neutral base rather than into the view's own background.
        self.setZValue(-101)
        self.hide()


def _left_the_click(event, started: bool) -> bool:
    """Whether a press-and-drag on an outline has become a drag (F4-1).

    A press whose pointer stays within the click tolerance
    (`canvas_selection.is_click`, the platform's start-drag distance, the
    same notion as both canvases) is a click: it moves and resizes nothing,
    so a 1 px slip while clicking a body is no edit (super review 2026-11-03,
    F4-1: it wiped bbox_basis, package_evidence and the confirmed model, and
    in the detector stage turned a left-out proposal into a kept one sent to
    the paid call). Once the pointer left the tolerance the gesture stays a
    drag, even if it comes back near the press point.

    @param event Graphics-scene mouse move event of the left button.
    @param started True when this gesture already became a drag.
    """
    if started:
        return True
    return not is_click(event.buttonDownScreenPos(Qt.MouseButton.LeftButton),
                        event.screenPos())


class _ResizeHandle(QGraphicsRectItem):
    """@brief Screen-sized grip on one edge or corner of a selected component.

    The handle is identified by its LOCAL edge signs ``(eu, ev)`` in
    {-1, 0, 1}: ``(1, 0)`` is the far end of the length axis, ``(0, -1)``
    the near side of the width axis, ``(1, 1)`` the corner between them.
    Handles follow the component rotation, so the same handle can sit on any
    side of the screen; the geometry it edits is always the local one.
    """

    ## All eight edge/corner identities, corners first so that a tiny
    ## rectangle still exposes them above the mid-edge grips.
    EDGES = ((-1, -1), (1, -1), (1, 1), (-1, 1), (1, 0), (-1, 0), (0, 1), (0, -1))

    def __init__(self, item, edge):
        """@brief Build one screen-sized grip of `item` for the local edge `edge`.

        @param item Component outline the grip belongs to and resizes.
        @param edge Local edge signs ``(eu, ev)``, one of EDGES.
        """
        super().__init__(-HANDLE_HALF_PX, -HANDLE_HALF_PX, 2*HANDLE_HALF_PX, 2*HANDLE_HALF_PX, item)
        self.item = item
        self.edge = edge
        # The grip sits OUTSIDE the outline, touching its edge: a grip centred
        # on the edge covers the inside of a small body (a 0402 at fit zoom
        # is about 12 x 6 screen px, less than two grips), so the body could
        # no longer be grabbed to move it and neighbours were hit instead
        # (user, 2026-10-09). The inside of every outline stays free.
        self._outward = (0.0, 0.0)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        # Above the number label so the top-left grip is always visible.
        self.setZValue(1)
        pen = QPen(QColor("#101318"), 1)
        pen.setCosmetic(True)
        self.setPen(pen)
        self.setBrush(QBrush(QColor("white")))
        self.hide()

    def update_cursor(self):
        """@brief Pick the resize cursor that matches the on-screen edge normal.

        @note The outward local direction is mapped through the rotation and
              the anisotropic pixel scales, then quantized to 45 degree
              sectors: a corner of a 37 degree component may legitimately show
              a horizontal or vertical arrow.
        """
        rotation = float(self.item.component.get("rotation_deg", 0))
        direction = self.item.editor.photo_transform.local_to_item_pixel(
            rotation, self.edge[0], self.edge[1])
        # Shift the square outward along the on-screen edge normal, sign by
        # sign, so it touches the outline from outside on edges and corners.
        # The view zoom is uniform, so an item-pixel direction keeps its
        # signs on the screen.
        outward = (math.copysign(1.0, direction.x()) if abs(direction.x()) > 1e-9 else 0.0,
                   math.copysign(1.0, direction.y()) if abs(direction.y()) > 1e-9 else 0.0)
        if outward != self._outward:
            self._outward = outward
            self.setRect(-HANDLE_HALF_PX + outward[0]*HANDLE_HALF_PX,
                         -HANDLE_HALF_PX + outward[1]*HANDLE_HALF_PX,
                         2*HANDLE_HALF_PX, 2*HANDLE_HALF_PX)
        angle = math.degrees(math.atan2(direction.y(), direction.x())) % 180
        sector = int(round(angle / _CURSOR_SECTOR_DEG)) % 4
        # Screen Y grows downward: 45 degrees is the "\" diagonal (SizeFDiag).
        self.setCursor((Qt.CursorShape.SizeHorCursor, Qt.CursorShape.SizeFDiagCursor,
                        Qt.CursorShape.SizeVerCursor, Qt.CursorShape.SizeBDiagCursor)[sector])

    def mousePressEvent(self, event):
        """@brief Start a resize; accepting here keeps the parent from moving.

        @param event Qt graphics-scene mouse press event; its scene position (px) seeds the stroke.
        """
        self.item.begin_resize(self.edge, event.scenePos())
        #: True once the pointer left the click tolerance (`_left_the_click`).
        self._dragging = False
        event.accept()

    def mouseMoveEvent(self, event):
        """@brief Follow the pointer, editing the component live, once it is a drag.

        @param event Qt graphics-scene mouse move event; its scene position (px) is the new edge.
        @note Within the click tolerance nothing is resized (F4-1).
        """
        self._dragging = _left_the_click(event, getattr(self, "_dragging", True))
        if self._dragging:
            self.item.resize_to(event.scenePos())
        event.accept()

    def mouseReleaseEvent(self, event):
        """@brief Finish the resize stroke.

        @param event Qt graphics-scene mouse release event, accepted here.
        """
        self.item.end_resize()
        event.accept()


class _ComponentItem(QGraphicsPolygonItem):
    """@brief Selectable, movable and resizable outline of one component."""

    def __init__(self, editor, component):
        """@brief Build the outline of `component` with its number, halo and eight grips.

        @param editor Review dialog: it owns the photo transform and is told
            of every geometry change.
        @param component The component row (dict) the outline edits in place.
        """
        super().__init__()
        self.editor = editor
        self.component = component
        self._syncing = False
        self._resize = None
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable |
                      QGraphicsItem.GraphicsItemFlag.ItemIsMovable |
                      QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.number = _NumberLabel(self)
        self.number.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.number.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        # Selection halo: a wide, high-contrast outline drawn just behind the
        # status-coloured outline. A child of the item, so it moves, rotates
        # and stacks with it, but behind the parent so the status pen stays
        # legible on top of it.
        self.halo = QGraphicsPolygonItem(self)
        self.halo.setFlag(QGraphicsItem.GraphicsItemFlag.ItemStacksBehindParent)
        self.halo.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        halo_pen = QPen(QColor(SELECTION_HALO_COLOR), SELECTION_HALO_WIDTH_PX)
        halo_pen.setCosmetic(True)
        halo_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        self.halo.setPen(halo_pen)
        self.halo.setBrush(QBrush(Qt.BrushStyle.NoBrush))
        self.halo.hide()
        self.handles = {edge: _ResizeHandle(self, edge) for edge in _ResizeHandle.EDGES}
        self.sync_geometry()

    def sync_geometry(self):
        """@brief Rebuild the item from the component dictionary (the single source of truth).

        Polygon, halo, position, number label and the eight resize handles
        are all derived from x_mm/y_mm/length_mm/width_mm/rotation_deg; the
        halo mirrors the outline exactly so the highlight never lags an edit,
        and the handles are re-placed on the rotated local edges with a
        cursor matching their on-screen direction.
        @note ``_syncing`` suppresses the position feedback in itemChange:
              a setPos issued here is a mirror of the data, not a user move.
        """
        self._syncing = True
        try:
            self.setPolygon(self.editor.photo_transform.local_polygon(self.component))
            self.halo.setPolygon(self.polygon())
            self.setPos(self.editor.photo_transform.mm_to_pixel(
                float(self.component["x_mm"]), float(self.component["y_mm"])))
            self.number.setPos(self.polygon().boundingRect().topLeft())
            rotation = float(self.component.get("rotation_deg", 0))
            half_l = float(self.component["length_mm"]) / 2
            half_w = float(self.component["width_mm"]) / 2
            for (eu, ev), handle in self.handles.items():
                handle.setPos(self.editor.photo_transform.local_to_item_pixel(
                    rotation, eu*half_l, ev*half_w))
                handle.update_cursor()
        finally:
            self._syncing = False

    def handle(self, edge):
        """@brief Return the grip for a local edge/corner, e.g. ``(1, 0)``.

        @param edge Pair of local signs ``(eu, ev)`` as in _ResizeHandle.EDGES.
        @return The _ResizeHandle child item.
        """
        return self.handles[edge]

    def begin_resize(self, edge, scene_pos):
        """@brief Record the fixed edges and the grab offset of a resize stroke.

        @param edge Local edge/corner signs ``(eu, ev)`` being dragged.
        @param scene_pos Scene point where the pointer grabbed the handle.
        @note The pointer rarely sits exactly on the edge, so the offset
              between the grab point and the edge is kept in LOCAL millimeters
              and the edge follows the pointer without an initial jump.
        """
        component = self.component
        rotation = float(component.get("rotation_deg", 0))
        half_l = float(component["length_mm"]) / 2
        half_w = float(component["width_mm"]) / 2
        origin = self.editor.photo_transform.mm_to_pixel(
            float(component["x_mm"]), float(component["y_mm"]))
        grab = self.editor.photo_transform.item_pixel_to_local(
            rotation, scene_pos.x() - origin.x(), scene_pos.y() - origin.y())
        self._resize = dict(
            edge=edge, rotation=rotation, origin=origin,
            center=(float(component["x_mm"]), float(component["y_mm"])),
            u=(-half_l, half_l), v=(-half_w, half_w),
            offset=(edge[0]*half_l - grab.x(), edge[1]*half_w - grab.y()))

    def resize_to(self, scene_pos):
        """@brief Move the grabbed edges to the pointer, keeping the others fixed.

        @param scene_pos Current pointer position in scene pixels.
        @note Works in the LOCAL frame of the stroke's starting rectangle:
              each grabbed axis gets a new extent, clamped at
              MIN_HANDLE_SIZE_MM from the opposite edge, and the new center is
              rotated back to board millimeters. Length and width therefore
              stay local at any rotation, cardinal or not.
        """
        if self._resize is None:
            return
        state = self._resize
        transform = self.editor.photo_transform
        pointer = transform.item_pixel_to_local(
            state["rotation"], scene_pos.x() - state["origin"].x(), scene_pos.y() - state["origin"].y())
        pointer = (pointer.x() + state["offset"][0], pointer.y() + state["offset"][1])
        extents = []
        for axis, sign in enumerate(state["edge"]):
            low, high = state[("u", "v")[axis]]
            if sign > 0:
                high = max(pointer[axis], low + MIN_HANDLE_SIZE_MM)
            elif sign < 0:
                low = min(pointer[axis], high - MIN_HANDLE_SIZE_MM)
            extents.append((low, high))
        (u0, u1), (v0, v1) = extents
        cu, cv = (u0 + u1) / 2, (v0 + v1) / 2
        angle = math.radians(state["rotation"])
        c, s = math.cos(angle), math.sin(angle)
        values = dict(length_mm=u1 - u0, width_mm=v1 - v0,
                      x_mm=state["center"][0] + cu*c - cv*s,
                      y_mm=state["center"][1] + cu*s + cv*c)
        if all(values[key] == float(self.component[key]) for key in values):
            return
        self.component.update(values)
        self.sync_geometry()
        self.editor._item_resized(self, values)

    def end_resize(self):
        """@brief Drop the stroke state; the component already holds the result."""
        self._resize = None

    def _grab_margin_px(self):
        """Half side, in SCENE pixels, of the smallest area a pointer can grab."""
        try:
            scale = self.editor.view.transform().m11()
        except (AttributeError, RuntimeError):
            scale = 1.0
        return MIN_GRAB_PX / 2 / (scale if scale > 0 else 1.0)

    def shape(self):
        """@brief Clickable area: the outline, never smaller than one grip on screen.

        @return Painter path of the polygon united with a centred square of
            MIN_GRAB_PX screen pixels, mapped to scene units at the current
            zoom.
        @note A body smaller than a grip on the screen could not be grabbed
            at fit zoom (a 0402 is about 12 x 6 px): the same reasoning that
            sets DRAW_CLICK_PX. The enlargement is on the SCREEN, so it is
            independent of the photo calibration, and the outline itself is
            unchanged: only the hit area grows.
        """
        path = super().shape()
        half = self._grab_margin_px()
        rect = self.polygon().boundingRect()
        if rect.width() < 2*half or rect.height() < 2*half:
            centre = rect.center()
            square = QPainterPath()
            square.addRect(QRectF(centre.x() - max(half, rect.width()/2),
                                  centre.y() - max(half, rect.height()/2),
                                  max(2*half, rect.width()), max(2*half, rect.height())))
            path = path.united(square)
        return path

    def boundingRect(self):
        """@brief Envelope covering the enlarged grab area as well as the outline.

        @return QRectF in item coordinates (scene px).
        """
        return super().boundingRect().united(self.shape().boundingRect())

    def refresh_grab_area(self):
        """@brief Tell the scene the hit area changed (after a zoom): keeps the index valid."""
        self.prepareGeometryChange()

    def photo_bounds(self):
        """@brief Axis-aligned scene envelope of the physical package outline.

        @return Bounding rectangle in scene (crop) pixels.
        """
        # No pen or label padding: this is the physical package envelope.
        return self.mapToScene(self.polygon()).boundingRect()

    def mousePressEvent(self, event):
        """@brief Select the clicked outline alone, with or without Ctrl.

        @param event Qt graphics-scene mouse press event.
        @note Qt treats Ctrl-click as "extend the selection", which would
              leave two outlines selected and the editor bound to the lowest
              list index rather than the clicked one. This editor edits one
              component at a time, so the click always resolves to the
              outline under the pointer; the default handling then only sets
              up the move.
        """
        if not self.isSelected():
            self.editor._select_row(self.editor._items.index(self), center=False)
        #: True once the pointer left the click tolerance (`_left_the_click`).
        self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """@brief Move the outline only once the press became a drag.

        @param event Qt graphics-scene mouse move event.
        @note Within the click tolerance the move is swallowed, so the outline
              does not move and no geometry change is recorded (F4-1). Qt
              moves an item by the pointer's offset from the press point, so
              the first move beyond the tolerance catches up the whole way.
        """
        self._dragging = _left_the_click(event, getattr(self, "_dragging", True))
        if not self._dragging:
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        """@brief Keep the clicked outline selected after a Ctrl-click.

        @param event Qt graphics-scene mouse release event.
        @note Without movement Qt toggles the item on a Ctrl release, which
              would clear the selection of the outline that was just clicked.
        """
        super().mouseReleaseEvent(event)
        if not self.isSelected():
            self.editor._select_row(self.editor._items.index(self), center=False)

    def mouseDoubleClickEvent(self, event):
        """@brief Open KiCad alternatives for the clicked photographic component.

        @param event Qt graphics-scene mouse double-click event, accepted here.
        @note The outline is already under the pointer: the view is not
              re-centred on it, that would move the photo under the user.
        """
        self.editor._select_row(self.editor._items.index(self), center=False)
        self.editor.choose_model()
        event.accept()

    def itemChange(self, change, value):
        """@brief Feed user moves back into the data and show grips only when selected.

        @param change The GraphicsItemChange being notified.
        @param value The new value Qt proposes for that change (position, selection flag...).
        @return The value returned by the base class, unchanged.

        A position change caused by dragging (not by sync_geometry) updates
        the component's x_mm/y_mm through the editor; a selection change
        toggles the resize handles, because hidden handles take no mouse
        events and neighbours must be moved, never resized, by mistake.
        """
        result = super().itemChange(change, value)
        if (change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged
                and not self._syncing):
            self.editor._item_moved(self)
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            # Only the selected outline exposes grips: hidden handles take no
            # mouse events, so neighbours are moved, not resized, by mistake.
            for handle in self.handles.values():
                handle.setVisible(bool(value))
        return result


class PhotoReviewDialog(QDialog):
    """@brief Edit the photo inventory without modifying inputs or importing the 3D stack.

    ``photo_png`` must be raw PNG bytes of the full board crop, with body length
    horizontal and body width vertical. Invalid image/calibration/geometry raises
    ValueError. Required geometry keys are x_mm, y_mm, length_mm, width_mm;
    rotation_deg defaults to 0 and height_mm to 1 in the controls if absent.

    Public integration API: ``components_applied(list)``, ``get_components()``,
    and the standard QDialog accepted/rejected result. Apply closes the dialog.

    Layout contract: one bar of icons at the top (user decision 2026-09-24:
    add, delete, zoom, fit, photo, component details, model doubts, «i»),
    each named in its tooltip with its key; the sidebar is dominated by
    ``component_list`` with ``count_label`` ("Componenti: N") and the
    ``category_filter`` combo above it. Model status, warnings and the colour
    legend of the chosen component sit in ``details_popup`` under
    ``details_button``, which turns orange when there are warnings. The
    parameter form
    (``form_widget`` holding ``text_fields`` and ``fields``) lives in the
    window-modal ``parameters_dialog`` opened by ``parameters_button``
    or ``open_parameters()``. The field widgets are the same objects whether
    or not that modal is shown, and editing them updates the outline live.

    Adding a component is a drawing gesture: ``add_button`` is checkable and
    arms draw mode (``set_draw_mode``), the next drag on the photo becomes the
    new body and its type is asked straight away. ``add_component()`` is still
    the programmatic entry point and, called without geometry, keeps placing a
    placeholder at the visible centre for headless callers. Either way adding
    disarms the mode, and the body lands whole inside the board.

    A body whose type the detection declined to establish (``type_undetermined``)
    is carried by the mechanisms that already exist: a line in ``warning_label``
    (inside ``details_popup``)
    naming the manual action, a distinct outline status (UNDETERMINED_TYPE_COLOR,
    which yields to "fuori PCB" and wins over the generic "da verificare") and
    the UNDETERMINED_LIST_MARKER on its list row beside the existing "[!]".
    The inventory's own global doubts, when the components carry any, are behind
    ``uncertainties_button`` / ``show_uncertainties()`` and readable through
    ``model_uncertainties()``; the button is hidden when there are none.

    ``category_filter`` hides the list rows AND the rectangles on the photo
    whose ``kind`` does not match the chosen category (user decision
    2026-09-24: the filter filters the photo too). It hides, it never
    rebuilds: ``_components`` and every row index keep their meaning while a
    filter is active, and a hidden rectangle takes no click. Changing the
    filter deselects an out-of-category component; after a deletion the
    selection moves to the nearest component the filter shows, or to none.

    ``photo_button`` sits with the view controls and cycles the canvas
    backdrop (``photo_state()``, ``set_photo_state()``, ``cycle_photo_state()``)
    between the photograph whole, attenuated and gone. It reads as a command:
    the first line of its tooltip is the imperative of the next step, the
    second the state the canvas is in, and the icon draws that state. A dark, crowded board
    swallows a thin coloured outline; in the last two states the board area is
    filled with the neutral BOARD_BACKDROP_COLOR and framed with
    BOARD_BORDER_COLOR, so the outlines and the PCB edge stay readable. It is
    a view setting: it survives adding, deleting, filtering, zooming, fitting
    and the parameter modal, it defaults to PHOTO_FULL on every new dialog,
    and it changes nothing in ``get_components()`` or in what Apply emits.
    """

    components_applied = pyqtSignal(list)

    _GEOMETRY_FIELDS = ("x_mm", "y_mm", "length_mm", "width_mm", "rotation_deg")
    _NUMERIC_FIELDS = (
        ("x_mm", "Centro X"), ("y_mm", "Centro Y"),
        ("length_mm", "Lunghezza locale"), ("width_mm", "Larghezza locale"),
        ("height_mm", "Altezza"), ("rotation_deg", "Rotazione"),
    )

    def __init__(self, photo_png: bytes, components: list[dict],
                 body_length_mm: float, body_width_mm: float, parent=None, *,
                 stage: str = STAGE_INVENTORY):
        """@brief Build the review of ``components`` on the calibrated crop.

        @param photo_png Raw PNG bytes of the full board crop.
        @param components Rows to review: the reconciled inventory
            (STAGE_INVENTORY) or the detector's proposals (STAGE_DETECTOR).
        @param body_length_mm Board extent along X, in mm.
        @param body_width_mm Board extent along Y, in mm.
        @param parent Parent widget; its ``i18n`` translates the texts.
        @param stage STAGE_INVENTORY (default) or STAGE_DETECTOR.
        @throws ValueError For an invalid image, calibration, geometry or stage.
        @note In the detector stage a proposal that carries a normalised
            ``_box`` but no millimetre geometry (a saved bundle row) gets it
            from the box through ``photo_yolo.box_geometry_mm``, the
            detector's own conversion: the same box must never land on two
            scales.
        """
        super().__init__(parent)
        if stage not in STAGES:
            raise ValueError(f"Unknown review stage: {stage!r}")
        self._stage = stage
        self.i18n = getattr(parent, "i18n", None)
        pixmap = QPixmap()
        if not isinstance(photo_png, bytes) or not pixmap.loadFromData(photo_png, "PNG"):
            raise ValueError("A valid raw PCB crop PNG is required")
        try:
            self.photo_transform = PhotoTransform(pixmap.width(), pixmap.height(),
                                                  float(body_length_mm), float(body_width_mm))
            self._components = deepcopy(components)
            if not isinstance(self._components, list):
                raise ValueError("Components must be a list of dictionaries")
            for component in self._components:
                if not isinstance(component, dict):
                    raise ValueError("Components must be dictionaries")
                if stage == STAGE_DETECTOR and "_box" in component and not all(
                        key in component for key in self._GEOMETRY_FIELDS[:4]):
                    component.update(box_geometry_mm(
                        component["_box"], float(body_length_mm), float(body_width_mm)))
                for key, _ in self._NUMERIC_FIELDS:
                    default = 0 if key == "rotation_deg" else 1
                    value = float(component.get(key, default) if key in ("height_mm", "rotation_deg")
                                  else component[key])
                    if not math.isfinite(value) or (key in ("length_mm", "width_mm", "height_mm") and value <= 0):
                        raise ValueError(f"Invalid component {key}")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            # ValueError is in the list on purpose (review 2026-10-27, C8):
            # `float("n/a")` raises it, and a text that is not a number must
            # reach the caller as the same geometry message as a missing or
            # non-finite one, not as Python's own "could not convert" text.
            raise ValueError("Invalid PCB dimensions or component geometry") from exc
        self._items = []
        self._applied = False
        self._closing = False
        self._match_worker = None
        self._match_reported = True
        # STEP path -> exists (see _step_available).
        self._step_file_cache = {}
        # One window, and the title says which stage it is in (HANDOFF 162).
        self.setWindowTitle(self._tr(self.stage_title(stage)))
        self.resize(1120, 740)
        layout = QVBoxLayout(self)
        tr = self._tr
        # Icon bar at the top, like «Corpi rilevati» (detected bodies) and the
        # 3D tab (user's choice, 2026-09-24): name, shortcut and explanation in
        # the tooltips; the instructions, which used to take three lines above
        # the photo, are in the popup of the «i» icon.
        # Checkable: adding is a mode, and the user must be able to see that
        # the next drag on the photo will create a body instead of moving one.
        self.add_button = tool_button(
            "tool-draw.svg", "Aggiungi componente", "R",
            "Traccia il rettangolo sulla foto, poi assegna la tipologia. Esc annulla.",
            checkable=True, tr=tr)
        self.delete_button = tool_button(
            "delete.svg", "Elimina selezionato", "Canc",
            "Toglie il componente scelto dall'inventario.", tr=tr)
        # Lasso (user, 2026-10-08): a rectangle traced on the photo selects
        # together all the boxes lying wholly inside it; Delete and «Tieni»
        # (keep) act on all of them. It serves to empty in one gesture a large
        # body full of spurious proposals (56 inside a module).
        self.lasso_button = tool_button(
            "tool-lasso.svg", "Lazo", "L",
            "Accendi, poi trascina sulla foto: i riquadri interamente dentro al rettangolo "
            "vengono scelti insieme. Canc o il cestino li elimina, «Tieni» li tiene o li "
            "lascia tutti; Esc toglie la scelta.",
            checkable=True, tr=tr)
        self.lasso_button.toggled.connect(self.set_lasso_mode)
        self._lasso_items = []
        # «Tieni» (keep) (HANDOFF 141): only for the bodies added by the model
        # alone, which start excluded. Same icon, key and role as the «Tieni» of
        # «Corpi rilevati» (detected bodies): a choice, not a drawing.
        self.keep_button = tool_button(
            "tool-select.svg", "Tieni o lascia il corpo aggiunto dal solo modello", "T",
            "I corpi aggiunti dal solo modello (gialli tratteggiati) partono esclusi: "
            "tenuti, vanno nella tabella e nel modello STEP.", checkable=True, tr=tr)
        self.keep_button.setEnabled(False)
        self.keep_button.clicked.connect(lambda _checked=False: self.toggle_keep())
        # «Copia formato» (user, 2026-09-30, HANDOFF 172): the same brush as
        # the 3D tab, here before the generation. A switch: on, the selected
        # (or first clicked) body is the source, every body clicked next
        # receives its format; the edits go out with «Applica correzioni».
        self.format_button = tool_button(
            "format-painter.svg", "Copia formato", "",
            "Accendi, poi clic sul componente da copiare; clic sugli altri componenti per "
            "incollare misure, altezza, tipologia, package e modello KiCad. Posizione, "
            "orientamento, nome, sigla e colore restano quelli di ciascuno. Esc o l'icona "
            "chiudono la copia; le modifiche entrano con «Applica correzioni».",
            checkable=True, tr=tr)
        self.format_button.toggled.connect(self._on_format_toggled)
        self._format_source = None
        self._format_source_component = None
        # Source and pasted bodies are tracked by OBJECT, not by row: deleting
        # or adding a body renumbers the rows and an index came to belong to
        # another body (adversarial review B1, 2026-10-02).
        self._format_source_item = None
        self._format_target_items = []
        # True while the program moves the selection (delete, add): the brush
        # pastes only on the bodies the user chooses.
        self._format_paste_blocked = False
        self.zoom_out_button = tool_button("zoom-out.svg", "Zoom indietro", "-", tr=tr)
        self.zoom_label = QLabel()
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setMinimumWidth(self.zoom_label.fontMetrics().horizontalAdvance("6400%") + 8)
        self.zoom_label.setToolTip(tr("Ingrandimento rispetto alla foto intera"))
        self.zoom_label.setProperty("i18n_skip", True)
        self.zoom_in_button = tool_button(
            "zoom-in.svg", "Zoom avanti", "+",
            "Anche con la rotella del mouse, attorno al puntatore.", tr=tr)
        self.fit_button = tool_button("view-fit.svg", "Adatta foto", "F",
                                      "Mostra la foto intera nella finestra.", tr=tr)
        # A view control, next to fit and zoom: it changes what the canvas
        # shows, never what is saved. One icon for three states: the drawing
        # is the state the canvas is in, the tooltip names the next step (see
        # `_apply_photo_state`). The icon has a fixed size, so pressing it can
        # no longer change the width of the toolbar and zoom the drawing, as
        # the old text button did with Windows fonts.
        self.photo_button = tool_button("photo-full.svg", "", checkable=True, tr=tr)
        # Details of the chosen component (user, 2026-09-24): KiCad model
        # state, warnings and colour legend sit in a popup instead of in a
        # column. The icon turns orange when the chosen component has
        # warnings, so they do not vanish from sight (see
        # `_update_details_button`).
        self.details_button = tool_button("component-details.svg", "", tr=tr)
        self._selected_has_warnings = False
        # Doubts declared by the model: from a button in the column to an icon
        # in the bar (user, 2026-09-24); it opens the same modal window and, as
        # before, exists only when there are doubts. The number is in the
        # tooltip.
        self.uncertainties_button = tool_button("model-doubts.svg", "", tr=tr)
        self.uncertainties_button.hide()
        self.info_button = tool_button(
            "info.svg", "Come si usa", "",
            "Istruzioni, colori e scorciatoie da tastiera di questa finestra.", tr=tr)
        self.info_popup = InfoPopup(self._info_html(), self)
        self.info_button.clicked.connect(lambda: self.info_popup.toggle_under(self.info_button))
        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        for widget in (self.add_button, self.lasso_button, self.delete_button, self.keep_button,
                       self.format_button,
                       toolbar_divider(),
                       self.zoom_out_button, self.zoom_label, self.zoom_in_button,
                       self.fit_button, toolbar_divider(), self.photo_button,
                       self.details_button, self.uncertainties_button):
            toolbar.addWidget(widget)
        toolbar.addStretch()
        toolbar.addWidget(self.info_button)
        layout.addLayout(toolbar)
        self.draw_hint = QLabel(
            "Modalità disegno attiva: trascina sulla foto per tracciare il nuovo "
            "componente, poi indicane la tipologia. Esc o «Aggiungi componente» annulla.")
        self.draw_hint.setWordWrap(True)
        self.draw_hint.hide()
        layout.addWidget(self.draw_hint)

        self.scene = QGraphicsScene(self)
        # Kept by the dialog: built in Python so PyQt learns when Qt deletes
        # it (an addPixmap() item would leave its wrapper registered at the
        # freed address; see symbol_tab._add_kept_item).
        from PyQt6.QtWidgets import QGraphicsPixmapItem
        self.photo_item = QGraphicsPixmapItem(pixmap)
        self.scene.addItem(self.photo_item)
        self.photo_item.setZValue(-100)
        self.photo_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.photo_rect = QRectF(0, 0, pixmap.width(), pixmap.height())
        self._photo_state = PHOTO_FULL
        # Always on the scene, shown only when the photograph steps back: the
        # board must never become an invisible region of empty canvas.
        self.board_backdrop = _BoardBackdrop(self.photo_rect)
        self.scene.addItem(self.board_backdrop)
        # The detector's original box under the selected body (inventory
        # stage, HANDOFF 162): evidence to compare against, never a field.
        self.detector_ghost = _DetectorGhost()
        self.scene.addItem(self.detector_ghost)
        self.view = _PhotoView(self.scene, self)
        content = QHBoxLayout()
        content.addWidget(self.view, 1)
        sidebar = QVBoxLayout()
        # The list is the sidebar's main content: the count sits above it and
        # the list takes all the vertical space the compact status rows leave.
        self.count_label = QLabel()
        count_font = self.count_label.font()
        count_font.setBold(True)
        self.count_label.setFont(count_font)
        sidebar.addWidget(self.count_label)
        # How many AI-only bodies stay out (HANDOFF 141): visible only if
        # there are any, like the summary of «Corpi rilevati» (detected bodies).
        self.ai_only_label = QLabel()
        self.ai_only_label.setWordWrap(True)
        self.ai_only_label.hide()
        sidebar.addWidget(self.ai_only_label)
        # Category filter directly above the list: on an inventory of dozens
        # of bodies, looking for "the capacitors" must not mean reading every
        # row. The vocabulary is taken from the components themselves, never
        # from a built-in taxonomy: this editor must not rename or reinterpret
        # what the detection wrote in ``kind``.
        self.category_filter = QComboBox()
        self.category_filter.setObjectName("category_filter")
        self.category_filter.setToolTip(
            "Filtra per categoria la lista e i rettangoli sulla foto.")
        self.category_filter.currentIndexChanged.connect(self._category_filter_changed)
        sidebar.addWidget(self.category_filter)
        # The proposals NOT kept (below threshold, over another body, AI-only)
        # stay in the data but are hidden by default (user, 2026-10-08: on a
        # shielded module the detector proposed 56 of them inside the body,
        # all already demoted, and the review was unreadable).
        # The switch brings them back into view; a proposal kept by hand is
        # visible anyway.
        self.show_unkept = QCheckBox(self._tr("Mostra le proposte non tenute"))
        self.show_unkept.setObjectName("show_unkept")
        self.show_unkept.setChecked(False)
        self.show_unkept.setToolTip(self._tr(
            "Spento: foto ed elenco mostrano solo i corpi tenuti. Acceso: anche le proposte "
            "non tenute (tratteggiate), per recuperarne qualcuna."))
        self.show_unkept.toggled.connect(lambda _checked: self._unkept_visibility_changed())
        sidebar.addWidget(self.show_unkept)
        self.component_list = QListWidget()
        self.component_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        sidebar.addWidget(self.component_list, 1)
        # Parameter form: built once, then re-parented into the modal below.
        # ``fields``/``text_fields`` stay the same objects, so live editing
        # works whether or not the modal is shown.
        self.form_widget = QWidget()
        form = QFormLayout(self.form_widget)
        self._form = form
        self.text_fields = {}
        # The slots are bound methods, not closures: if the application exits
        # with the window still open, the C++ destructor does not go through
        # hideEvent/closeEvent and the focused QLineEdit emits editingFinished
        # from its own destructor. PyQt drops by itself the connections to
        # bound methods when the receiver dies, whereas a lambda with
        # already-dismantled defaults would be called and would abort the
        # process with TypeError. The key comes from the sender's objectName.
        for key, label in (("name", "Nome"), ("kind", "Tipo"), ("marking", "Marcatura")):
            field = QLineEdit()
            field.setObjectName(key)
            field.editingFinished.connect(self._text_field_finished)
            form.addRow(label, field)
            self.text_fields[key] = field
        # Shield can of a module: seen in the photograph, so declared (by the
        # vision model or here by the user), never deduced from the type. The
        # STEP model draws the can only when it is declared present.
        self.shield_field = QComboBox()
        self.shield_field.setObjectName("shield")
        for text, value in (("Non dichiarato", ""), ("Presente", "present"),
                            ("Assente", "absent")):
            self.shield_field.addItem(self._tr(text), value)
        self.shield_field.setToolTip(self._tr(
            "Schermo metallico visibile sopra un modulo: il modello STEP lo disegna solo se è "
            "dichiarato presente. Per gli altri tipi di corpo non ha effetto."))
        self.shield_field.activated.connect(self._shield_chosen)
        form.addRow("Schermo metallico", self.shield_field)
        # What the AI read for the chosen body (user, 2026-09-29, HANDOFF
        # 157): type, package and marking with the confidences, outcome of the
        # crop readings, KiCad model state. Read-only, selectable text; the
        # lines come from `component_attribute_lines`.
        self.attributes_label = QLabel()
        self.attributes_label.setObjectName("component_attributes")
        self.attributes_label.setWordWrap(True)
        # Rich text: one paragraph per line, with air between the lines (user,
        # 2026-09-29: «distanzia meglio le voci» (space the entries better));
        # the values are escaped.
        self.attributes_label.setTextFormat(Qt.TextFormat.RichText)
        self.attributes_label.setContentsMargins(0, 6, 0, 2)
        self.attributes_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.attributes_label.setProperty("i18n_skip", True)
        # Not a row of the form: the sections come FIRST in the modal, the
        # editable fields last (see `parameters_body`, HANDOFF 165).
        # The type of a body the user has just drawn is asked, not guessed, and
        # the categories already present in the inventory are offered as a
        # convenience. A completer on the line edit, not a closed combo box:
        # the vocabulary must never become a constraint, since the next board
        # can carry a package nobody has named yet. The field stays a
        # QLineEdit, so every existing caller keeps working.
        self._kind_model = QStringListModel(self)
        self.kind_completer = QCompleter(self._kind_model, self.text_fields["kind"])
        self.kind_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.kind_completer.setCompletionMode(
            QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.text_fields["kind"].setCompleter(self.kind_completer)
        self.fields = {}
        for key, label in self._NUMERIC_FIELDS:
            field = QDoubleSpinBox()
            field.setObjectName(key)
            field.setDecimals(6)
            field.setRange(.000001 if key in ("length_mm", "width_mm", "height_mm") else -1e9, 1e9)
            field.setSingleStep(1 if key == "rotation_deg" else .1)
            field.setSuffix(" °" if key == "rotation_deg" else " mm")
            field.setKeyboardTracking(False)
            field.valueChanged.connect(self._number_field_changed)
            form.addRow(label, field)
            self.fields[key] = field
            # No dimension is shown here any more (user, 2026-09-29, HANDOFF
            # 157/157-bis): centre, sides and rotation are corrected by
            # dragging the rectangle on the photo, height and everything else
            # in «Modifica componenti…» (edit components) (Ctrl+E). The boxes
            # stay, hidden: they are the contract through which dragging and
            # the tests write the geometry.
            field.hide()
            row_label = form.labelForField(field)
            if row_label is not None:
                row_label.hide()
        self.parameters_dialog = QDialog(self)
        self.parameters_dialog.setWindowTitle("Parametri componente")
        parameters_layout = QVBoxLayout(self.parameters_dialog)
        # Order decided by the user (2026-09-30, HANDOFF 165): the three
        # read-only sections (detector, AI, KiCad), the KiCad model command
        # under its section, then the corrections -- the only editable
        # fields -- at the bottom, and only once the AI inventory exists:
        # before it, a name, a type or a marking typed here would be
        # overwritten by the AI's own reading.
        self.parameters_body = QWidget()
        body = QVBoxLayout(self.parameters_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.addWidget(self.attributes_label)
        self.modal_model_button = QPushButton("Scegli modello KiCad…")
        self.modal_model_button.setToolTip(
            "Confronta i modelli STEP di KiCad per il componente scelto "
            "(anche con doppio clic sulla lista).")
        self.modal_model_button.clicked.connect(self.choose_model)
        model_row = QHBoxLayout()
        model_row.addWidget(self.modal_model_button)
        model_row.addStretch()
        body.addLayout(model_row)
        self.corrections_label = QLabel()
        self.corrections_label.setTextFormat(Qt.TextFormat.RichText)
        self.corrections_label.setProperty("i18n_skip", True)
        body.addWidget(self.corrections_label)
        body.addWidget(self.form_widget)
        parameters_layout.addWidget(self.parameters_body)
        if stage == STAGE_DETECTOR:
            self.modal_model_button.hide()
            self.corrections_label.hide()
            self.form_widget.hide()
        self.parameters_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        self.parameters_buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Applica")
        self.parameters_buttons.accepted.connect(self.parameters_dialog.accept)
        parameters_layout.addWidget(self.parameters_buttons)
        # Edits are live, so closing the modal by any route is a focus change,
        # not an undo: pending text is committed on OK and on Escape alike.
        self.parameters_dialog.finished.connect(self._commit_pending_text)
        # Icons with tooltips (user, 2026-09-24:
        # «icone anche nelle modali successive» (icons in the following modals
        # too)), on the same row below the list.
        self.parameters_button = tool_button(
            "sliders.svg", "Parametri…", "",
            "Nome, tipo e marcatura del componente scelto, e cosa ha letto l'AI: "
            "tipo, package, sigla, letture del ritaglio, modello KiCad.", tr=tr)
        self.parameters_button.clicked.connect(self.open_parameters)
        self.model_button = tool_button(
            "step-view-iso.svg", "Scegli modello KiCad…", "",
            "Confronta i modelli STEP di KiCad per il componente scelto "
            "(anche con doppio clic sulla lista).", tr=tr)
        self.model_button.clicked.connect(self.choose_model)
        component_actions = QHBoxLayout()
        component_actions.setSpacing(4)
        component_actions.addWidget(self.parameters_button)
        component_actions.addWidget(self.model_button)
        component_actions.addStretch()
        sidebar.addLayout(component_actions)
        self.model_status = QLabel("Doppio clic su un componente per confrontare i modelli STEP.")
        self.model_status.setWordWrap(True)
        self.model_status.setTextFormat(Qt.TextFormat.PlainText)
        self.warning_label = QLabel()
        self.warning_label.setWordWrap(True)
        self.warning_label.setTextFormat(Qt.TextFormat.PlainText)
        # The legend also declares the precedence, because colour is a single
        # channel: a body outside the PCB and without a type is red, and the
        # missing type stays written in the warning and in the list marker.
        # Dot of the real colour + word: colour is not the only channel.
        # In the details popup together with model state and warnings (user,
        # 2026-09-24, reversing the afternoon's choice of keeping it always
        # visible in the column).
        self.legend = QLabel(self._legend_html())
        self.legend.setTextFormat(Qt.TextFormat.RichText)
        self.legend.setWordWrap(True)
        self.legend.setProperty("i18n_skip", True)
        self.details_popup = AnchoredPopup(
            [self.model_status, self.warning_label, self.legend], self)
        self.details_button.clicked.connect(
            lambda: self.details_popup.toggle_under(self.details_button))
        # The global doubts of the inventory used to reach only the log. Here
        # they sit behind a button that appears only if there are any: they
        # are the model's prose, so they must be made available without taking
        # up the side bar and without competing with the warnings of the
        # chosen component.
        self.uncertainties_button.clicked.connect(self.show_uncertainties)
        self._uncertainties = []
        self.uncertainties_dialog = QDialog(self)
        self.uncertainties_dialog.setWindowTitle("Dubbi dichiarati dal modello")
        uncertainties_layout = QVBoxLayout(self.uncertainties_dialog)
        uncertainties_intro = QLabel(
            "Parole del modello, riportate come sono: sono dati da leggere, non istruzioni. "
            "Nessun componente viene cercato per nome in queste frasi.")
        uncertainties_intro.setWordWrap(True)
        uncertainties_intro.setTextFormat(Qt.TextFormat.PlainText)
        uncertainties_layout.addWidget(uncertainties_intro)
        # QPlainTextEdit and not QLabel/QTextEdit: it never interprets rich
        # text, so a model sentence containing <b> or &amp; stays the model's
        # sentence. `i18n_skip` because the content is run data, not an
        # interface text to translate.
        self.uncertainties_view = QPlainTextEdit()
        self.uncertainties_view.setReadOnly(True)
        self.uncertainties_view.setProperty("i18n_skip", True)
        uncertainties_layout.addWidget(self.uncertainties_view)
        self.uncertainties_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.uncertainties_buttons.rejected.connect(self.uncertainties_dialog.reject)
        uncertainties_layout.addWidget(self.uncertainties_buttons)
        side_widget = QWidget()
        side_widget.setLayout(sidebar)
        side_widget.setMinimumWidth(320)
        side_widget.setMaximumWidth(420)
        content.addWidget(side_widget)
        layout.addLayout(content, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply |
                                       QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).setText("Applica correzioni")
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.accept)
        # Apply carries ApplyRole, so this box has no AcceptRole button and Qt
        # has nothing to make the default one: Return then discarded the whole
        # review. Two things are needed, and both are about Return, not about
        # looks. The confirming action becomes the default button; and Cancel
        # gives up its auto-default, because the editor opens with the focus on
        # it and an auto-default button takes the default away while focused,
        # answering Return itself before any dialog-level handler sees it.
        # Cancel is still reachable by Space, by click and by Escape, which is
        # how a focused button and a rejection are supposed to be driven.
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).setDefault(True)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setAutoDefault(False)
        # «Annulla» (Cancel) asks before discarding real corrections (F4-2).
        self.buttons.rejected.connect(self.reject_by_user)
        layout.addWidget(self.buttons)
        if stage == STAGE_DETECTOR:
            # Before the AI: OK hands the kept proposals to the paid call,
            # Cancel means «do not start it». No KiCad model exists yet.
            apply_button = self.buttons.button(QDialogButtonBox.StandardButton.Apply)
            apply_button.setText(self._tr("OK"))
            apply_button.setToolTip(self._tr(
                "Le proposte tenute vanno al modello AI; annulla per non avviare la richiesta."))
            self.model_button.hide()
            # «Copia formato» (copy format) is here too (user, 2026-10-02,
            # «copia tutto» (copy everything)): with the SMD network this is the
            # last chance to correct a box before the network reads it. It
            # copies size and YOLO class.
            self.model_status.setText(self._tr(
                "I modelli KiCad si scelgono dopo l'inventario AI, nella stessa finestra."))

        self.add_button.toggled.connect(self.set_draw_mode)
        self.view.draw_bounds = self.photo_rect
        self.view.rectangle_drawn.connect(self._component_from_rectangle)
        self.view.lasso_drawn.connect(self._lasso_drawn)
        self.delete_button.clicked.connect(self.delete_selected)
        self.fit_button.clicked.connect(self.fit_photo)
        self.zoom_in_button.clicked.connect(lambda: self.view.zoom(ZOOM_STEP))
        self.zoom_out_button.clicked.connect(lambda: self.view.zoom(1 / ZOOM_STEP))
        self.view.zoom_changed.connect(self._update_zoom_label)
        # The minimum grab area is in screen pixels: its scene size changes
        # with the zoom, and the scene index must learn it.
        self.view.zoom_changed.connect(
            lambda: [item.refresh_grab_area() for item in self._items])
        self.photo_button.clicked.connect(self._photo_button_clicked)
        self._bind_shortcuts()
        # A combo with the focus keeps its letters (reviewer 1, defect 4).
        self._combo_keys = give_combos_their_keys(self)
        self._update_zoom_label()
        self._update_details_button()
        self._apply_photo_state()
        self.component_list.currentRowChanged.connect(self._select_row)
        self.component_list.itemDoubleClicked.connect(lambda _item: self.choose_model())
        self.scene.selectionChanged.connect(self._selection_changed)
        for component in self._components:
            self._append_item(component)
        self._update_scene_rect()
        self._refresh_categories()
        self._select_row(0 if self._items else -1)
        self._selection_changed()
        #: The rows as they were when the review opened: `has_corrections`
        #: compares the working copy with it (F4-2).
        self._opened_with = deepcopy(self._components)

    def get_components(self) -> list[dict]:
        """@brief Return an independent snapshot of the current working inventory.

        @return Deep copy of the components; edits to it never reach the dialog.
        @note Includes the AI-only bodies still left out (``ai_only_excluded``):
              this is the working copy, not what Apply emits
              (``kept_components``).
        """
        return deepcopy(self._components)

    def stage(self) -> str:
        """@brief Which stage this window reviews.

        @return STAGE_DETECTOR or STAGE_INVENTORY.
        """
        return self._stage

    @staticmethod
    def stage_title(stage) -> str:
        """@brief Italian source of the window title of ``stage``.

        @param stage STAGE_DETECTOR or STAGE_INVENTORY.
        @return The title, to be passed through the translator.
        """
        if stage == STAGE_DETECTOR:
            return "Revisione componenti — proposte del rilevatore"
        return "Revisione componenti — inventario AI"

    def kept_components(self) -> list[dict]:
        """@brief The bodies Apply/OK hands over: every body except the ones left out.

        @return Detached list, working-copy order. Left out (``left_out``): an
            AI-only body nobody kept, a sub-threshold detector proposal nobody
            kept. In the detector stage this is what goes to the paid call.
        """
        return [deepcopy(c) for c in self._components if not left_out(c)]

    def left_out_components(self) -> list[dict]:
        """@brief Bodies nobody kept: proposed, not selected.

        @return Detached list, working-copy order. The caller keeps them aside
            (not in the table nor in the 3D) so that a later review can offer
            them again instead of losing them silently.
        """
        return [deepcopy(c) for c in self._components if left_out(c)]

    def toggle_keep(self, index=None):
        """@brief Keep, or leave out again, a body the vision model added alone.

        @param index Row of the body; None for the selected one.
        @return True when the body is now kept, False when left out, None when
            it is not an AI-only body (nothing changes).
        @note Same contract as «Tieni» in «Corpi rilevati»: keeping is the
              reviewer's decision of presence. ``_ai_only_excluded`` becomes
              False (kept) or True (left out); the key stays, so the choice
              can be reversed in this and in any later review.
        """
        if index is None and self._lasso_items and self._selected_item() is None:
            # Lasso group: if even one is left out, all are kept; otherwise
            # all are left out. A single choice for the gesture.
            group = [item for item in self._lasso_items if pending_proposal(item.component)]
            if not group:
                return None
            keep = any(left_out(item.component) for item in group)
            for item in group:
                self._set_kept(item, keep)
            self._sync_lasso_ui()
            return keep
        if index is None:
            item = self._selected_item()
        else:
            item = self._items[index] if 0 <= index < len(self._items) else None
        if item is None or not pending_proposal(item.component):
            return None
        keep = left_out(item.component)
        self._set_kept(item, keep)
        return keep

    def _set_kept(self, item, keep):
        """Write the reviewer's decision of presence on one pending body and refresh it."""
        if ai_only_proposal(item.component):
            item.component["_ai_only_excluded"] = not keep
        else:
            # Sub-threshold detector proposal: keeping is the reviewer's
            # decision of presence (photo_yolo.awaiting_user_keep); leaving
            # it again puts both marks back as the detector wrote them.
            item.component["_yolo_user_kept"] = keep
            set_review_only(item.component, not keep)
        self._ai_only_changed(item)

    def _on_format_toggled(self, checked):
        """@brief Start or end the «Copia formato» session.

        @param checked True when the brush is switched on.
        @note On: the body already selected becomes the source at once (the
            natural gesture is «select, press the brush, click the others»);
            without a selection the first body clicked is the source. Off:
            source and markers are forgotten; the pasted bodies keep their
            new format, which «Applica correzioni» emits like any edit.
        """
        self._format_source, self._format_source_item = None, None
        self._format_target_items = []
        if checked and self.lasso_button.isChecked():
            # One gesture owns the left button: with the lasso armed no click
            # would ever reach a body to paste on.
            self.set_lasso_mode(False)
        if checked:
            selected = self._selected_item()
            if selected is not None:
                self._format_click(self._items.index(selected))
            else:
                self._show_format_hint(self._tr("Copia formato: clic sul componente da copiare."))
        else:
            self.draw_hint.setVisible(self.draw_mode())
            for item in self._items:
                self._refresh_item(item)

    def format_source_row(self) -> int:
        """@brief Current row of the body the format was copied from, or -1.

        @return Row index into the current item list, or -1 when no source is set.
        """
        return next((index for index, item in enumerate(self._items)
                     if item is self._format_source_item), -1)

    def format_target_rows(self) -> list:
        """@brief Current rows of the bodies the format was pasted on, in paste order.

        @return List of row indices; bodies removed since the paste are left out.
        """
        rows = {id(item): index for index, item in enumerate(self._items)}
        return [rows[id(item)] for item in self._format_target_items if id(item) in rows]

    def _is_format_target(self, item) -> bool:
        return any(item is target for target in self._format_target_items)

    def _show_format_hint(self, text):
        """The hint line under the toolbar carries the brush's next step while it is on."""
        self.draw_hint.setText(text)
        self.draw_hint.setVisible(True)

    def _format_click(self, row):
        """Copy from the first body, paste on the next ones (the brush is on).

        Pasting replaces the FORMAT_FIELDS and the KiCad model of the target
        with the source's (component_format.paste_format) and leaves its
        position, rotation, name, marking and colour. In the detector stage
        it copies EVERYTHING but the target's place and identity
        (DETECTOR_TARGET_FIELDS: user, 2026-10-02) and marks the box as set
        by hand (photo_yolo.mark_manual_box); the outline is rebuilt
        around the same centre and the normalised box refreshed. The paste is
        an edit: an AI-only body left out becomes kept (`_keep_touched`).
        """
        if not 0 <= row < len(self._items):
            return
        item = self._items[row]
        if self._format_source is None:
            self._format_source = copy_format(item.component)
            # In the proposal review EVERYTHING is copied except position and
            # identity (DETECTOR_TARGET_FIELDS): the whole row is needed.
            self._format_source_component = deepcopy(item.component)
            self._format_source_item = item
            name = item.component.get("name") or str(row + 1)
            self._show_format_hint(self._tr(
                "Formato di {name} copiato: clic sui componenti su cui incollarlo; Esc o "
                "l'icona per finire.").format(name=name))
            self._refresh_item(item)
            return
        if item is self._format_source_item:
            return
        if self._stage == STAGE_DETECTOR:
            pasted = deepcopy(self._format_source_component)
            for key in DETECTOR_TARGET_FIELDS:
                if key in item.component:
                    pasted[key] = deepcopy(item.component[key])
                else:
                    pasted.pop(key, None)
            # The box is now the one decided by the viewer, as after a drag;
            # all the sides have changed, so none stays
            # «appoggiato alla cucitura di una tessera» (resting on a tile seam).
            mark_manual_box(pasted)
            pasted.pop("_yolo_clipped_sides", None)
            pasted.pop("_yolo_clipped_recovery", None)
        else:
            pasted = paste_format(item.component, self._format_source)
        item.component.clear()
        item.component.update(pasted)
        item.sync_geometry()
        if "_box" in item.component:
            bounds = item.photo_bounds()
            item.component["_box"] = (
                bounds.left() / self.photo_rect.width(), bounds.top() / self.photo_rect.height(),
                bounds.right() / self.photo_rect.width(), bounds.bottom() / self.photo_rect.height())
        if not self._is_format_target(item):
            self._format_target_items.append(item)
        self._keep_touched(item)
        self._refresh_categories()
        self._reload_fields()
        self._refresh_item(item)
        self._update_scene_rect()
        self._show_format_hint(self._tr(
            "Formato di {source} incollato su {count} componenti; Esc o l'icona per finire."
        ).format(source=self._format_source.get("source_name") or "?",
                 count=len(self._format_target_items)))

    def _keep_touched(self, item):
        """An edit is a look: a pending body the user moves, resizes or edits is kept.

        Same rule as `photo_yolo.mark_manual_box`: whoever changed it has
        looked at it, so it no longer waits for a decision.
        """
        if not left_out(item.component):
            return
        if ai_only_proposal(item.component):
            item.component["_ai_only_excluded"] = False
        else:
            item.component["_yolo_user_kept"] = True
            set_review_only(item.component, False)
        self._ai_only_changed(item)

    def _ai_only_changed(self, item):
        self._refresh_item(item)
        self._refresh_ai_only_summary()
        self._sync_keep_button()
        # Kept or left out: changes whether it is seen by whoever keeps the switch off.
        self._apply_filter()

    def _sync_keep_button(self):
        """«Tieni» only for an AI-only body; pressed when that body is kept."""
        selected = self._selected_item()
        proposal = selected is not None and pending_proposal(selected.component)
        group = [item for item in self._lasso_items if pending_proposal(item.component)]
        with QSignalBlocker(self.keep_button):
            self.keep_button.setEnabled(proposal or bool(group))
            self.keep_button.setChecked(
                (proposal and not left_out(selected.component))
                or (bool(group) and not any(left_out(item.component) for item in group)))

    def _refresh_ai_only_summary(self):
        """Say how many pending bodies there are and how many stay out.

        Inventory stage: the AI-only bodies and how many are left out of the
        table and the 3D. Detector stage: the detector's own count -- strong,
        weak, kept, added by hand, and the sub-threshold ones kept.
        """
        if self._stage == STAGE_DETECTOR:
            self._refresh_detector_summary()
            return
        total = sum(1 for c in self._components if ai_only_proposal(c))
        left_out = sum(1 for c in self._components if ai_only_excluded(c))
        self.ai_only_label.setVisible(total > 0)
        if total:
            self.ai_only_label.setText(self._tr(
                "Aggiunti dal solo modello: {total}. Ne tieni {kept}; {left_out} restano fuori "
                "dalla tabella e dal modello STEP (T per tenerli).").format(
                    total=total, kept=total - left_out, left_out=left_out))

    def _refresh_detector_summary(self):
        """The detector-stage summary: the same sentence the detector review always showed.

        «sicure/deboli» is the DETECTOR's split (user decision 2026-10-16),
        read through `photo_yolo.detector_review_only`, so keeping, leaving
        out, moving or resizing a proposal does not move it; «Ne tieni» and
        the low-confidence sentence follow the reviewer's choices.
        """
        rows = self._components
        added = sum(1 for p in rows if p.get("_yolo_origin") == "user_added")
        proposed = [p for p in rows if p.get("_yolo_origin") != "user_added"]
        strong = sum(1 for p in proposed if not detector_review_only(p))
        weak = len(proposed) - strong
        kept = sum(1 for p in rows if not left_out(p)) - added
        text = self._tr(
            "Il rilevatore ne ha proposte {total} ({strong} sicure, {weak} deboli). "
            "Ne tieni {kept}, più {added} aggiunte a mano.").format(
                total=len(proposed), strong=strong, weak=weak, kept=kept, added=added)
        low = sum(1 for p in rows if p.get("_yolo_low_confidence"))
        if low:
            waiting = sum(1 for p in rows if awaiting_user_keep(p))
            text += " " + self._tr(
                "Di {low} a bassa confidenza ne tieni {low_kept}: le altre non vanno "
                "al modello.").format(low=low, low_kept=low - waiting)
        self.ai_only_label.setVisible(True)
        self.ai_only_label.setText(text)

    def showEvent(self, event):
        """@brief Fit the whole photo when the editor is shown by the program.

        @param event Qt show event, forwarded to the base class.
        @note Same rule as `zoom_image.ZoomImageView.showEvent`: a spontaneous
              show (the window system restoring a minimised editor) keeps the
              user's zoom and scroll, and so does any show once the user has
              zoomed or panned (auto-fit off). Before, every show re-fitted and
              a minimise/restore threw the zoom away.
        """
        super().showEvent(event)
        if not event.spontaneous() and self.view.auto_fit():
            self.fit_photo()

    def hideEvent(self, event):
        """@brief Take the parameter modal down when the editor itself is dismissed.

        @param event Qt hide event; its spontaneous() flag tells a minimize from a program hide.
        @note Only for hides requested by the program (close, reject, hide):
              the window system also hides the editor on minimize, and a
              modal closed then would not come back with ``showNormal()``.
              Spontaneous hides leave the modal alone; Qt minimizes it with
              its parent and restores it with it.
        @note A half-traced rectangle is dropped on EVERY hide, spontaneous
              included: a minimize taken while the button is down kills the
              pointer grab with the window, so the release that would finish
              the gesture never arrives. Kept alive, the band would come back
              on restore and follow the bare pointer, and the next release
              would create a body nobody drew. The armed mode itself is not a
              casualty of the window being hidden, so it survives.
        """
        super().hideEvent(event)
        self.view.cancel_draw()
        if not event.spontaneous():
            self._close_parameters()

    def closeEvent(self, event):
        """@brief Close the parameter modal even when the editor was never shown.

        @param event Qt close event, forwarded to the base class.
        @note The window's X (a spontaneous close) asks first when real
              corrections would be lost (F4-2); «Continua la revisione»
              ignores the close. A close made by the program never asks.
        """
        if (event.spontaneous() and not self._closing
                and not self._user_confirms_discard()):
            event.ignore()
            return
        self.view.cancel_draw()
        self._close_parameters()
        super().closeEvent(event)
        if event.isAccepted():
            # Normally reached through reject() -> done(); kept explicit so a
            # close that bypasses them still stops the search.
            self._closing = True
            self._cancel_matching()

    def _close_parameters(self):
        """Hide the child windows after moving focus out of the parameter editors.

        The modal is a separate window: hiding the editor does not clear the
        focus inside it, so text still being typed would only be committed
        when the editor is destroyed, i.e. never for the user. Clearing focus
        here fires ``editingFinished`` while the outline can still take the
        edit. Crash safety does not depend on this: the slots are bound
        methods, dropped by PyQt when the dialog dies.
        """
        focused = self.parameters_dialog.focusWidget()
        if focused is not None:
            focused.clearFocus()
        self.parameters_dialog.hide()
        # Same reason, no text to save: a child window left open over a
        # closed editor stays orphaned on the screen.
        self.uncertainties_dialog.hide()

    def fit_photo(self):
        """@brief Show the whole photo and re-enable auto-fit on resize."""
        self.view.fit_photo(self.photo_rect)

    def photo_state(self) -> str:
        """@brief How much of the photograph the canvas is showing.

        @return One of PHOTO_FULL, PHOTO_DIMMED or PHOTO_HIDDEN.
        @note A view setting only: it never reaches ``get_components()`` nor
              the list emitted by Apply, and it is not remembered between two
              editors — a new dialog opens on the photograph, which is the
              reference the review starts from.
        """
        return self._photo_state

    def set_photo_state(self, state):
        """@brief Show the photograph whole, attenuate it, or take it away.

        @param state One of PHOTO_FULL, PHOTO_DIMMED, PHOTO_HIDDEN.
        @throws ValueError for any other value: a silently ignored state would
                leave the canvas and the button disagreeing about what the user
                is looking at, which is exactly what this control exists to
                make unambiguous.
        @note Nothing else changes. Selection, move, the eight grips, the halo,
              the list, the drawing gesture, zoom and pan keep working, and the
              full-resolution pixmap stays available for the model chooser's
              crop, which reads ``photo_item.pixmap()`` and not what is on
              screen.
        """
        if state not in PHOTO_STATES:
            raise ValueError(f"Unknown photo state: {state!r}")
        self._photo_state = state
        self._apply_photo_state()

    def cycle_photo_state(self):
        """@brief Step to the next backdrop state: whole, attenuated, hidden.

        @note Monotonic on purpose, each click taking one step further away
              from the photograph: a cycle that jumped straight to "hidden"
              would be quicker for the one case the user asked about, at the
              price of an order nobody can predict from the button alone.
        """
        self.set_photo_state(
            PHOTO_STATES[(PHOTO_STATES.index(self._photo_state) + 1) % len(PHOTO_STATES)])

    def _photo_button_clicked(self, _checked):
        """Cycle on click; the check state is a readout, not the input.

        A checkable button toggles itself before ``clicked`` arrives, so the
        state it reports is meaningless for a three-state control and is
        rewritten by ``_apply_photo_state``.
        """
        self.cycle_photo_state()

    def _apply_photo_state(self):
        """Mirror the state onto the canvas and onto the photo icon.

        The icon draws the state the canvas is in (three different drawings);
        the tooltip's first line, which is the command's name, is the
        imperative for the NEXT step of the cycle, and the second line is the
        current state. The accessible name carries both, because a screen
        reader announces the button alone and would otherwise hear a command
        with no context.
        """
        state = self._photo_state
        # Hiding, not a zero opacity: an invisible item is also out of every
        # paint and hit-test path, and it takes no mouse button either way.
        self.photo_item.setVisible(state != PHOTO_HIDDEN)
        self.photo_item.setOpacity(PHOTO_DIMMED_OPACITY if state == PHOTO_DIMMED else 1.0)
        self.board_backdrop.setVisible(state != PHOTO_FULL)
        action, current = self._photo_state_texts(state)
        with QSignalBlocker(self.photo_button):
            self.photo_button.setChecked(state != PHOTO_FULL)
        asset = _PHOTO_STATE_ICONS[state]
        self.photo_button.setIcon(asset_icon(asset))
        self.photo_button.setProperty("photo_asset", asset)
        set_tool_texts(self.photo_button, action, "P",
                       current + ". " + self._tr(_PHOTO_BUTTON_EXPLANATION))
        self.photo_button.setAccessibleName(
            self._tr("{action} (stato attuale: {state})").format(action=action, state=current))

    def _photo_state_texts(self, state):
        """Command for the next step and readout of ``state``, translated."""
        if state == PHOTO_HIDDEN:
            return self._tr("Mostra foto"), self._tr("Foto: nascosta")
        if state == PHOTO_DIMMED:
            return self._tr("Nascondi foto"), self._tr("Foto: attenuata")
        return self._tr("Attenua foto"), self._tr("Foto: intera")

    def _update_zoom_label(self):
        self.zoom_label.setText(f"{self.view.zoom_percent()}%")

    def _update_details_button(self):
        """Details icon and tooltip: orange when the chosen component has warnings.

        The warnings used to be always in sight in the column; in the popup
        they would disappear, so the icon says there are some and the tooltip
        how many. An open popup is resized to the new text.
        """
        warned = self._selected_has_warnings
        self.details_button.setIcon(asset_icon(
            "component-details-warn.svg" if warned else "component-details.svg"))
        self.details_button.setProperty("has_warnings", warned)
        set_tool_texts(
            self.details_button, self._tr("Dettagli del componente scelto"), "",
            self._tr("Il componente scelto ha avvisi: aprili qui." if warned else
                     "Stato del modello KiCad, avvisi e legenda dei colori."))
        self.details_popup.refit()

    def _bind_shortcuts(self):
        """Keyboard shortcuts, the same ones written in the tooltips and the popup."""
        bindings = (
            ("R", lambda: self.add_button.setChecked(not self.add_button.isChecked())),
            (QKeySequence(Qt.Key.Key_Delete), self.delete_selected),
            ("F", self.fit_photo),
            ("+", lambda: self.view.zoom(ZOOM_STEP)),
            ("=", lambda: self.view.zoom(ZOOM_STEP)),
            ("-", lambda: self.view.zoom(1 / ZOOM_STEP)),
            ("P", self.cycle_photo_state),
            ("T", self.toggle_keep),
            ("L", lambda: self.lasso_button.setChecked(not self.lasso_button.isChecked())),
        )
        self._shortcuts = []
        for key, slot in bindings:
            sequence = key if isinstance(key, QKeySequence) else QKeySequence(key)
            shortcut = QShortcut(sequence, self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

    def _info_html(self):
        """@brief Instructions of the «Come si usa» popup, translated, as rich text."""
        tr = self._tr
        detector = self._stage == STAGE_DETECTOR
        rows = [
            (tr("Clic"), tr("Sceglie un rettangolo; anche dalla lista a destra")),
            (tr("Trascina"), tr("Sposta il rettangolo; le maniglie lo ridimensionano")),
            ("R", tr("Disegna: trascina sulla foto per aggiungere un corpo") if detector
             else tr("Aggiungi componente: traccia il rettangolo, poi assegna la tipologia")),
            (tr("Canc"), tr("Elimina il componente scelto, o tutti quelli scelti col lazo")),
            (tr("L"), tr("Lazo: trascina un rettangolo per scegliere insieme i componenti che vi "
                         "stanno dentro per intero; Esc toglie la scelta")),
            (tr("Rotella"), tr("Zoom attorno al puntatore")),
            (tr("Tasto centrale"), tr("Sposta la vista")),
            ("+  -  F", tr("Zoom avanti, indietro, foto intera")),
            ("P", tr("Foto intera, attenuata, nascosta")),
            ("T", tr("Tieni o lascia la proposta a bassa confidenza scelta") if detector
             else tr("Tieni o lascia il corpo aggiunto dal solo modello")),
        ]
        if not detector:
            rows.append((tr("Doppio clic"), tr("Confronta i modelli STEP KiCad del componente")))
        table = "".join(
            "<tr><td style='padding:2px 12px 2px 0'><b>" + escape(key) + "</b></td>"
            "<td style='padding:2px 0'>" + escape(text) + "</td></tr>" for key, text in rows)
        if detector:
            paragraphs = (_INFO_DETECTOR_INTRO, _INFO_DETECTOR_LOW)
        else:
            paragraphs = (_INFO_INTRO, _INFO_AI_ONLY, _INFO_DETECTOR_COMPARISON)
        return ("<p style='margin:0 0 8px 0'><b>" + escape(tr("Come si usa")) + "</b></p>"
                + "".join("<p style='margin:0 0 8px 0'>" + escape(tr(text)) + "</p>"
                          for text in paragraphs)
                + "<table>" + table + "</table>"
                "<p style='margin:8px 0 0 0'>" + escape(tr(_INFO_ORIGIN)) + "</p>")

    def _legend_html(self):
        """@brief Compact colour legend: a dot in the real outline colour, then its words.

        @note The precedence stays written («prevale»): one outline carries one
              colour, so a body off the board and without a type shows red.
        """
        tr = self._tr
        if self._stage == STAGE_DETECTOR:
            entries = (("#40dc80", tr("Verde: proposta del rilevatore")),
                       ("#ffad33", tr("Arancione: debole o con avvisi")),
                       ("#ef5350", tr("Rosso: fuori PCB (prevale)")),
                       (AI_ONLY_EXCLUDED_COLOR,
                        tr("Giallo tratteggiato: bassa confidenza, esclusa finché non la tieni")))
        else:
            entries = (("#40dc80", tr("Verde: rilevato")),
                       ("#ffad33", tr("Arancione: da verificare")),
                       (UNDETERMINED_TYPE_COLOR, tr("Viola") + f" {UNDETERMINED_LIST_MARKER}: "
                        + tr("tipo non stabilito")),
                       ("#ef5350", tr("Rosso: fuori PCB (prevale)")))
            # Only when the inventory carries AI-only bodies: the legend explains
            # what is on screen, and a review cannot create one (a drawn body is
            # the user's, not the model's).
            if any(ai_only_proposal(c) for c in self._components):
                entries += ((AI_ONLY_EXCLUDED_COLOR,
                             tr("Giallo tratteggiato: aggiunto dal solo modello, escluso finché "
                                "non lo tieni")),)
            if any(detector_reading(c) for c in self._components):
                entries += ((DETECTOR_GHOST_COLOR,
                             tr("Grigio punteggiato: riquadro originale del rilevatore locale "
                                "(sul corpo scelto)") + f" · {DETECTOR_DISAGREES_MARKER} "
                             + tr("il rilevatore locale ha visto un'altra classe")),)
        dots = " &nbsp; ".join(
            f"<span style='white-space:nowrap'><span style='color:{color}'>&#9679;</span>"
            f"&nbsp;{escape(text)}</span>"
            for color, text in entries)
        return f"<span style='font-size:small'>{dots}</span>"

    def _append_item(self, component):
        item = _ComponentItem(self, component)
        self._items.append(item)
        self.scene.addItem(item)
        with QSignalBlocker(self.component_list):
            self.component_list.addItem("")
        self._refresh_item(item)
        self._update_count()
        return item

    def _update_count(self):
        """Show the live number of outlines above the list.

        With a category selected the label states both numbers, e.g.
        "Componenti: 7 di 39": the first is how many components the filter
        matches, the second how many the inventory holds. The matched count
        deliberately ignores the selected component kept visible out of
        category (see ``_apply_filter``): the label answers "how many are of
        this category", not "how many rows are on screen".
        """
        self._refresh_ai_only_summary()
        total = len(self._items)
        category = self.active_category()
        detector = self._stage == STAGE_DETECTOR
        if category is None:
            if detector:
                text = self._tr("Proposte del rilevatore: {count}")
            else:
                text = self._tr("Componenti: {count}")
            self.count_label.setText(text.format(count=total))
            return
        matching = sum(1 for item in self._items if self._matches_category(item, category))
        if detector:
            text = self._tr("Proposte del rilevatore: {count} di {total}")
        else:
            text = self._tr("Componenti: {count} di {total}")
        self.count_label.setText(text.format(count=matching, total=total))

    def model_uncertainties(self) -> list[str]:
        """@brief The inventory's global doubts, in the model's own words.

        @return Detached list of the distinct ``_global_inventory_uncertainties``
                sentences carried by the working components, in the order they
                are first met.
        @note These are DATA to be shown, never instructions and never a source
              of rules: which body needs attention is decided by
              ``type_undetermined`` on structured fields, not by looking for a
              component's name inside these sentences.
        @note Only strings are kept. The list travels from an AI response
              through the inventory, so anything else in it is a malformed
              response, not a doubt.
        """
        return list(self._uncertainties)

    def _refresh_uncertainties(self):
        """Recollect the global doubts and show or hide the button that opens them.

        Called wherever the membership of the inventory changes: the sentences
        are attached to every component of the run, so deleting the last one
        that carries them must take the button away with them rather than leave
        a window onto an inventory that is no longer here.
        """
        seen = []
        for component in self._components:
            for sentence in component.get("_global_inventory_uncertainties") or ():
                if isinstance(sentence, str) and sentence.strip() and sentence not in seen:
                    seen.append(sentence)
        self._uncertainties = seen
        self.uncertainties_button.setVisible(bool(seen))
        set_tool_texts(
            self.uncertainties_button,
            self._tr("Dubbi dichiarati dal modello ({count})…").format(count=len(seen)), "",
            self._tr("Le frasi del modello sulle incertezze dell'inventario, in una finestra."))
        # A list: numbering it would state a priority the model did not
        # declare, so every sentence sits on a line with the same mark.
        self.uncertainties_view.setPlainText("\n\n".join("• " + sentence for sentence in seen))

    def show_uncertainties(self):
        """@brief Show the model's declared doubts in a window-modal reader.

        @note ``QDialog.open``, as the parameter modal: input to the editor is
              blocked while it is up but no nested event loop runs, so a caller
              (or a test) is never suspended inside this call.
        """
        if not self._uncertainties:
            return
        self.uncertainties_dialog.open()

    def active_category(self):
        """@brief Category currently filtering the list.

        @return The selected ``kind`` value, or None for "all categories".
        """
        return self.category_filter.currentData()

    def _component_category(self, component):
        """Normalized ``kind`` of a component; empty when it declares none.

        Detector stage: the detector's class (``_yolo_class``) is the
        category, because every proposal's ``kind`` is the same «generic»
        placeholder and a filter on it would tell nothing; a hand-drawn
        proposal has no class and falls back to its ``kind``.

        Only a string is a category. ``kind`` is free text written by the
        detection, so a list, a number or a boolean is not a spelling any
        detector ever produced; coercing it with ``str()`` would publish
        ``"['ic']"`` or ``"True"`` in the filter combo and in the type
        completer, which is the opposite of taking the vocabulary from the
        components themselves. Such a value simply declares no category and
        therefore matches no filter. The stored value is left exactly as it
        is: this editor reports what the data says, it does not repair it.
        """
        if self._stage == STAGE_DETECTOR:
            name = component.get("_yolo_class")
            if isinstance(name, str) and name.strip():
                return name.strip()
        kind = component.get("kind")
        return kind.strip() if isinstance(kind, str) else ""

    def _matches_category(self, item, category):
        """Whether an outline belongs to a category, comparing case-insensitively.

        UNDETERMINED_FILTER matches the bodies flagged by ``type_undetermined``,
        the same ones marked UNDETERMINED_LIST_MARKER in the list.
        """
        states = {UNDETERMINED_FILTER: 'unknown', PROPOSED_FILTER: 'proposed', CONFLICT_FILTER: 'conflict'}
        if category in states:
            return self.classification_state(item.component) == states[category]
        return self._component_category(item.component).casefold() == category.casefold()

    def _categories(self):
        """Categories present in the working inventory, as the components spell them.

        Sorted and de-duplicated case-insensitively, keeping the first spelling
        met: the list is a view of the data, so a value is never rewritten to
        fit a canonical form the detection never used. The one liberty taken is
        surrounding whitespace, dropped so that "resistor" and " resistor " are
        one entry instead of two indistinguishable ones; the component itself
        keeps its own spelling either way. Components whose ``kind`` is missing,
        blank or not a string contribute no category, and therefore match no
        filter.
        """
        spellings = {}
        for component in self._components:
            category = self._component_category(component)
            if category:
                spellings.setdefault(category.casefold(), category)
        return [spellings[key] for key in sorted(spellings)]

    def _refresh_categories(self):
        """Rebuild the filter vocabulary after the inventory or a ``kind`` changed.

        The current selection survives if that category still exists, otherwise
        the filter falls back to "all categories": a filter on a category that
        no longer has any component would hide the whole list with no way to
        tell why. Deleting the last resistor therefore shows everything again.
        """
        previous = self.active_category()
        categories = self._categories()
        with QSignalBlocker(self.category_filter):
            self.category_filter.clear()
            self.category_filter.addItem(self._tr("Tutte le categorie"), None)
            for state, label, value in (
                    ('unknown', 'Categoria sconosciuta', UNDETERMINED_FILTER),
                    ('proposed', 'Categoria proposta, non confermata', PROPOSED_FILTER),
                    ('conflict', 'Classificazioni in conflitto', CONFLICT_FILTER)):
                count = sum(self.classification_state(c) == state for c in self._components)
                if count:
                    self.category_filter.addItem(self._tr(label) + f" ({count})", value)
            for category in categories:
                self.category_filter.addItem(category, category)
            index = self.category_filter.findData(previous) if previous else 0
            self.category_filter.setCurrentIndex(max(0, index))
        # The same vocabulary drives the type field of a newly drawn body.
        self._kind_model.setStringList(categories)
        # Same moment, same cause: it is here that the set of components
        # changes (construction, addition, deletion).
        self._refresh_uncertainties()
        self._apply_filter()

    def _unkept_visibility_changed(self):
        """@brief Apply the «show the proposals not kept» switch to list and photo.

        @note Like a category change, hiding deselects a selected body that
              would otherwise stay as one odd visible row.
        """
        selected = self._selected_item()
        if (not self.show_unkept.isChecked() and selected is not None
                and left_out(selected.component)):
            self.scene.clearSelection()
        self._apply_filter()

    def _category_filter_changed(self, _index):
        """@brief Apply the category chosen in the combo to the list and the photo.

        @note A selected component outside the new category is DESELECTED
              (user decision 2026-09-24): the filter now hides rectangles too,
              and keeping an out-of-category selection would leave one odd row
              and one odd rectangle on screen.
        """
        category = self.active_category()
        selected = self._selected_item()
        if category is not None and selected is not None and not self._matches_category(selected, category):
            self.scene.clearSelection()
        self._apply_filter()

    def _apply_filter(self):
        """Hide the list rows AND the rectangles outside the active category,
        and the proposals not kept unless ``show_unkept`` is on.

        Rows and rectangles are hidden, never removed: ``_components``,
        ``_items`` and the list rows stay index-aligned, so every existing
        index-based path keeps working while a filter is active, and what the
        review returns never depends on the filter. A hidden rectangle takes
        no click (user decision 2026-09-24: the filter filters the photo too).

        The selected component stays visible even out of category, which only
        happens when its own type is edited while the filter is active (a
        filter CHANGE deselects it, see `_category_filter_changed`): it is the
        component being worked on, and editing something invisible is worse
        than one odd row.
        """
        category = self.active_category()
        selected = self._selected_item()
        for index, item in enumerate(self._items):
            row = self.component_list.item(index)
            # Rows and outlines are created and destroyed together, so a
            # missing row is a broken invariant, not a case to tolerate:
            # skipping it would leave rows hidden or shown by a stale index,
            # silently, while ``_refresh_item`` would already raise on the very
            # same state. Fail here too, and loudly.
            assert row is not None, (
                f"list row {index} missing for {len(self._items)} outlines: "
                "rows and outlines are no longer index-aligned")
            visible = self._passes_filters(item, category) or item is selected
            row.setHidden(not visible)
            item.setVisible(visible)
        # The lasso group follows the filters: a member that is no longer
        # shown leaves the group, so Delete and «Tieni» never act on what the
        # user cannot see.
        if self._lasso_items:
            shown = [item for item in self._lasso_items if item.isVisible()]
            if len(shown) != len(self._lasso_items):
                self._lasso_items = shown
                self._sync_lasso_ui()
        self._update_count()

    def _passes_filters(self, item, category=None):
        """Whether an outline is shown by BOTH filters: the category and the «not kept» switch.

        The one predicate for everything that decides visibility, so that a
        selection moved by the program (after a Delete) can never land on a
        hidden outline and drag it into view (user, 2026-10-08).
        """
        if category is None:
            category = self.active_category()
        return ((category is None or self._matches_category(item, category))
                and (self.show_unkept.isChecked() or not left_out(item.component)))

    def _selected_item(self):
        return next((item for item in self._items if item.isSelected()), None)

    def _select_row_quietly(self, row, center=True):
        """Select a row as the PROGRAM's choice: the «Copia formato» brush does not paste on it."""
        self._format_paste_blocked = True
        try:
            self._select_row(row, center=center)
        finally:
            self._format_paste_blocked = False

    def _select_row(self, row, center=True):
        """Select one outline by list row and bring it into view.

        @param row Index in ``_items``; any other value clears the selection.
        @param center Centre the view on the outline. False keeps the current
               viewport, for selections made by pointing at the outline itself.
        """
        with QSignalBlocker(self.scene):
            for index, item in enumerate(self._items):
                if index == row and not item.isVisible():
                    # Qt does not select a hidden item: a component just
                    # added, or chosen from the 3D tab, outside the active
                    # filter stayed unselected and the type typed afterwards
                    # went to nobody. The component being worked on stays
                    # visible (see _apply_filter).
                    item.setVisible(True)
                item.setSelected(index == row)
        self._selection_changed()
        if center and 0 <= row < len(self._items):
            # centerOn, not ensureVisible: an outline already inside the
            # viewport would otherwise stay wherever it is, easy to miss on a
            # crowded board.
            self.view.centerOn(self._items[row])

    def _selection_changed(self):
        selected = self._selected_item()
        # Outline clicks already resolve to one item; a rubber band or a
        # programmatic multi-selection still collapses to the first one.
        if selected:
            with QSignalBlocker(self.scene):
                for item in self._items:
                    item.setSelected(item is selected)
            # A body chosen on its own closes the lasso group.
            if self._lasso_items:
                self._lasso_items = []
                self._sync_lasso_ui()
        # Before the row becomes current: a hidden row cannot be shown as the
        # current one, and the selected component is always kept visible.
        self._apply_filter()
        with QSignalBlocker(self.component_list):
            self.component_list.setCurrentRow(self._items.index(selected) if selected else -1)
        self.form_widget.setEnabled(selected is not None)
        self.parameters_button.setEnabled(selected is not None)
        self.delete_button.setEnabled(selected is not None or bool(self._lasso_items))
        self._sync_keep_button()
        if (selected is not None and self.format_button.isChecked()
                and not self._format_paste_blocked):
            self._format_click(self._items.index(selected))
        self.model_button.setEnabled(selected is not None and self._match_worker is None)
        self.modal_model_button.setEnabled(self.model_button.isEnabled())
        if selected:
            self._reload_fields()
        else:
            self.warning_label.setText(self._tr("Seleziona o aggiungi un componente."))
            self._selected_has_warnings = False
            self._update_details_button()
        self._refresh_parameters_title()
        self._refresh_selection_looks()
        self._refresh_detector_ghost()

    def _selection_look(self, item, index, lasso_ids, target_ids):
        """The inputs of `_refresh_item` that a selection, lasso or renumbering can change.

        Row number, selected, chosen (selected or in the lasso group) and
        «Copia formato» role: the same four values `_refresh_item` reads from
        the selection state, computed the same way. Everything else it draws
        comes from the component's own data, the photo and the stage, which a
        selection does not touch.
        """
        selected = item.isSelected()
        role = (FORMAT_SOURCE_COLOR if item is self._format_source_item
                else FORMAT_TARGET_COLOR if id(item) in target_ids else None)
        return (index, selected, selected or id(item) in lasso_ids, role)

    def _refresh_selection_looks(self):
        """Redraw only the outlines whose selection look differs from what they show.

        A selection click used to redraw every outline and list row (200
        bodies: about 80 ms per click). Each `_refresh_item` records the look
        it drew (`_drawn_look`); here an outline is redrawn when that record
        disagrees with the current state -- the previously and the newly
        chosen ones, every row renumbered by a deletion, the lasso members
        that joined or left -- and the selected one always, because it also
        feeds the warning line and the attribute panel. Data edits are not
        this method's business: every edit refreshes its own outline.
        """
        lasso_ids = {id(item) for item in self._lasso_items}
        target_ids = {id(item) for item in self._format_target_items}
        for index, item in enumerate(self._items):
            if (item.isSelected() or getattr(item, "_drawn_look", None)
                    != self._selection_look(item, index, lasso_ids, target_ids)):
                self._refresh_item(item)

    def _refresh_detector_ghost(self):
        """Draw the detector's original box under the selected body when it differs.

        Inventory stage only: the box comes from the row's detector reading
        (``_detector_evidence.box``, normalised on the full crop). Hidden when
        nothing is selected, when the row carries no box, or when the box and
        the current outline agree within DETECTOR_GHOST_TOLERANCE_PX on every
        side: a ghost identical to the outline would only thicken it.
        """
        selected = self._selected_item()
        reading = detector_reading(selected.component) if selected is not None else None
        box = reading.get("box") if (self._stage == STAGE_INVENTORY and reading) else None
        rect = _normalized_box_rect(box, self.photo_rect)
        if rect is None:
            self.detector_ghost.hide()
            return
        bounds = selected.photo_bounds()
        if all(abs(a - b) <= DETECTOR_GHOST_TOLERANCE_PX for a, b in (
                (rect.left(), bounds.left()), (rect.top(), bounds.top()),
                (rect.right(), bounds.right()), (rect.bottom(), bounds.bottom()))):
            self.detector_ghost.hide()
            return
        self.detector_ghost.setRect(rect)
        self.detector_ghost.show()

    def _reload_fields(self):
        """Show the selected component's values in the form without editing it."""
        selected = self._selected_item()
        if selected is None:
            return
        for key, field in self.fields.items():
            with QSignalBlocker(field):
                field.setValue(float(selected.component.get(key, 0 if key == "rotation_deg" else 1)))
        for key, field in self.text_fields.items():
            field.setText(str(selected.component.get(key, "")))
        with QSignalBlocker(self.shield_field):
            # A value outside the declared ones is shown as not declared.
            self.shield_field.setCurrentIndex(
                max(0, self.shield_field.findData(selected.component.get("shield") or "")))
        self._refresh_height_label(selected.component)
        self._show_attributes(selected.component)

    def _refresh_height_label(self, component):
        """Label of the height field: «Altezza (stimata)» while the height is not a reading.

        An estimated height (declared by the pipeline, or a placeholder) looks
        exactly like a measured one in a spin box; the label says which one it
        is, and a value typed by hand turns it into a reading
        (`component_state.mark_height_measured`).
        """
        label = self._form.labelForField(self.fields["height_mm"])
        if label is None:
            return
        estimated = height_is_estimated(component)
        source = "Altezza (stimata)" if estimated else "Altezza"
        label.setText(self._tr(source))
        label.setProperty("i18n_source", source)
        label.setProperty("i18n_rendered", label.text())
        label.setToolTip(self._tr("Stimata, non misurata: scrivi il valore vero se lo conosci.")
                         if estimated else "")
        self.fields["height_mm"].setToolTip(label.toolTip())

    def _commit_pending_text(self):
        """Store text and numbers still being typed, as a focus change would."""
        for field in self.fields.values():
            field.interpretText()
        for key in self.text_fields:
            self._text_edited(key)

    def _refresh_parameters_title(self):
        selected = self._selected_item()
        title = self._tr("Parametri componente")
        if selected is not None:
            index = self._items.index(selected)
            name = selected.component.get("name") or selected.component.get("kind") or self._tr("Componente")
            title += f" — {index + 1}. {name}"
        self.parameters_dialog.setWindowTitle(title)

    def open_parameters(self, focus=None):
        """@brief Show the parameter form for the selected component in a modal.

        @param focus Key of the text field to focus and select, "name" by
               default. Anything that is not a text field key falls back to
               "name": this slot is also connected to a QPushButton, whose
               ``clicked`` signal passes its checked state as first argument.
        @note Window-modal via ``QDialog.open``: input to the editor is
              blocked while the modal is up, but no nested event loop runs,
              so the outline follows every edit live and callers such as
              tests can still drive the fields without the modal ever being
              shown.
        """
        if self._selected_item() is None:
            return
        self._refresh_parameters_title()
        self.parameters_dialog.open()
        # The AI lines wrap: the height of the modal follows the text at the
        # width the modal really has, not the one-line guess of the first
        # show (user, 2026-09-29: the last line was cut).
        self._fit_parameters_dialog()
        if self._stage == STAGE_DETECTOR:
            # No editable field before the AI inventory: nothing to focus.
            return
        field = self.text_fields.get(focus if isinstance(focus, str) else "", None)
        if field is None:
            field = self.text_fields["name"]
        field.setFocus()
        field.selectAll()

    @staticmethod
    def classification_state(component):
        """@brief Distinguish unknown category, retained proposal and conflicting evidence.

        @param component Inventory row (dict) with class/kind, status and detector fields.
        @return One of 'conflict', 'proposed', 'unknown' or 'supported'.
        """
        if component.get('_crop_class_status') == 'conflict' or component.get('_category_status') == 'conflict':
            return 'conflict'
        # Non-string values are missing category evidence, never support.
        # Normalize only the display lookup; retain the raw inventory data.
        declared = _text(component.get('class')) or _text(component.get('kind'))
        if not declared or declared in ('unknown', 'other', 'generic', 'semiconductor_unknown'):
            # Detector proposals intentionally keep a generic CAD kind until review.
            # Their observed category is stored separately, not missing.
            detected = component.get('_yolo_class')
            if isinstance(detected, str) and detected.strip() not in ('', 'unknown', 'other', 'generic'):
                return 'proposed'
            return 'unknown'
        if component.get('_category_status') == 'proposed' or component.get('class_confidence') in ('low', 'unknown'):
            return 'proposed'
        return 'supported'

    @staticmethod
    def type_undetermined(component) -> bool:
        """@brief Whether the detection declined to establish this body's type.

        @param component One component dictionary of the working inventory.
        @return True when the model's own STRUCTURED declaration says it did
                not settle on a family for this body.
        @note Two declarations mean that, and only these two are read:

              - the declared ``class`` (or, when no class was recorded, the
                ``kind``) is one of UNDETERMINED_TYPE_CLASSES, the schema's
                explicit "a body, family unresolved" values;
              - ``class_confidence`` is one of UNDETERMINED_TYPE_CONFIDENCES,
                i.e. the model named a family but declared the naming
                unsupported.

              Both have the same consequence downstream — ``kicad_models``
              refuses to certify an identity, the body falls back to a generic
              volume without terminals — which is exactly the state a manual
              model choice repairs, and is why they share one flag.
        @note Deliberately NOT read: the free-text ``uncertainties`` /
              ``_global_inventory_uncertainties``, which name components in
              prose. Matching a body by its name inside a sentence would be a
              name-based rule, fragile by construction and forbidden here.
        @note Deliberately NOT read either: an empty ``package``. The inventory
              empties that field whenever the OVERALL confidence is low or the
              outline basis is unresolved, so it follows from other doubts
              (already reported as "bassa confidenza") and from geometry, not
              from a statement about the type; using it would flag confidently
              typed passives whose outline basis was never settled.
        @note A body a person drew here declares no ``class`` and gets
              ``kind="generic"``, which is not one of the unknown values: the
              flag says the MODEL declined, and must not be raised by the
              user's own placeholder.
        """
        if not isinstance(component, dict):
            return False
        declared = component.get("class")
        if not isinstance(declared, str) or not declared.strip():
            declared = component.get("kind")
        if (isinstance(declared, str)
                and declared.strip().casefold() in UNDETERMINED_TYPE_CLASSES):
            return True
        class_confidence = component.get("class_confidence")
        return (isinstance(class_confidence, str)
                and class_confidence.strip().casefold() in UNDETERMINED_TYPE_CONFIDENCES)

    def _detector_warnings(self, item):
        """Warnings of a detector proposal: presence questions only, no model, no height."""
        warnings = []
        component = item.component
        if awaiting_user_keep(component):
            warnings.append(self._tr(
                "Bassa confidenza: esclusa e non inviata al modello finché non la tieni (T)."))
        elif component.get("_yolo_review_only"):
            warnings.append(self._tr(
                "Proposta debole: sotto la soglia operativa del rilevatore, il modello la "
                "rilegge."))
        if not self.photo_rect.adjusted(-1e-7, -1e-7, 1e-7, 1e-7).contains(item.photo_bounds()):
            warnings.append(self._tr("Fuori dai bordi PCB: verificare posizione e dimensioni."))
        clipped = component.get("_yolo_clipped_sides") or ()
        if clipped:
            warnings.append(self._tr(
                "Lati sul confine di una tessera del rilevatore, non misurati: {sides}."
            ).format(sides=", ".join(str(side) for side in clipped)))
        warnings.extend(self._overlap_doubt_warnings(component))
        return warnings

    def _overlap_doubt_warnings(self, component):
        """The detector's overlap doubt, as a warning line (both stages).

        `photo_yolo` sets ``_yolo_overlap_doubt_with`` (the proposal id of the
        confident body) on a box that overlaps that body by no more than the
        boxes' edge uncertainty: it may be a separate body or one of its pads,
        and the detector cannot tell. The geometry decides nothing more here;
        the person looking at the photo does.
        """
        if not component.get("_yolo_overlap_doubt_with"):
            return []
        return [self._tr(
            "Si sovrappone a un corpo già trovato entro l'incertezza dei bordi del "
            "rilevatore: può essere un corpo separato o una sua piazzola. Verifica sulla foto.")]

    def _warnings(self, item):
        if self._stage == STAGE_DETECTOR:
            return self._detector_warnings(item)
        warnings = []
        if ai_only_excluded(item.component):
            warnings.append(self._tr(
                "Aggiunto dal solo modello, senza una proposta del rilevatore: escluso dalla "
                "tabella e dal modello STEP finché non lo tieni (T)."))
        if not self.photo_rect.adjusted(-1e-7, -1e-7, 1e-7, 1e-7).contains(item.photo_bounds()):
            warnings.append(self._tr("Fuori dai bordi PCB: verificare posizione e dimensioni."))
        if self.type_undetermined(item.component):
            # The warning says what to DO, not that there is a doubt: the
            # model's doubt is already a correct answer (the project does not
            # invent electrical identities), whereas the generic box that
            # follows from it is the visible defect, and it is fixed here with
            # a double click.
            warnings.append(self._tr(
                "Il modello non ha stabilito il tipo di questo corpo: senza una scelta "
                "manuale il modello STEP resta una scatola generica senza terminali. Doppio clic "
                "per scegliere il modello KiCad: la ricerca è locale e non costa nulla."))
        component = item.component
        selection = component.get('model_selection') or {}
        if (component.get('model_match') or {}).get('status') == 'import_failed':
            warnings.append(self._tr("Importazione STEP fallita: il modello STEP mostra un segnaposto, non il modello scelto."))
        if (component.get('model_match') or {}).get('status') == 'auto_matched' and selection.get('status') != 'confirmed':
            warnings.append(self._tr("Modello KiCad applicato automaticamente per compatibilità meccanica: identità e polarità non certificate; doppio clic per modificarlo."))
        elif (component.get('model_match') or {}).get('status') == 'library_matched' and selection.get('status') != 'confirmed':
            # User's choice: «preseleziona, tu confermi» (preselect, you
            # confirm). The model comes from a match already approved on
            # another board with the same geometric signature; the
            # orientation depends on this board.
            warnings.append(self._tr("Modello KiCad preso dall'archivio dei tuoi abbinamenti accettati (stessa forma e misure): verifica il verso; doppio clic per confermarlo o cambiarlo."))
        elif (component.get('model_match') or {}).get('status') == 'provisional_matched' and selection.get('status') != 'confirmed':
            # User's decision (1+3): the provisional match hooks the model
            # again, but declared as such, so the reviewer knows the identity
            # comes from geometry alone and not from a marking.
            warnings.append(self._tr("Modello KiCad applicato provvisoriamente dalla sola geometria: identità non certificata; doppio clic per confermarlo o cambiarlo."))
        elif selection.get('status') != 'confirmed':
            warnings.append(self._tr("Modello KiCad non confermato: doppio clic per scegliere."))
        else:
            available = self._step_available(selection.get('path', ''),
                                             fresh=item.isSelected())
            if not available:
                warnings.append(self._tr("Il file STEP scelto non è disponibile: scegliere nuovamente."))
        if component.get("_uncertain") or str(component.get("confidence", "")).lower() == "low":
            warnings.append(self._tr("Rilevamento incerto / bassa confidenza: verifica manuale richiesta."))
        warnings.extend(self._overlap_doubt_warnings(component))
        if component.get("warnings"):
            warnings.append(str(component["warnings"]))
        return warnings

    def _step_available(self, path, fresh=False):
        """Whether the chosen STEP file exists, probed once per path.

        A filesystem probe per outline on every redraw was the costly part of
        `_warnings`. The answer is keyed by the path itself, so choosing
        another model invalidates it by construction; ``fresh`` re-probes
        (the selected outline, the one being looked at, always is), so a
        file removed while the editor is open shows up on the body selected.
        """
        key = str(path)
        if fresh or key not in self._step_file_cache:
            try:
                self._step_file_cache[key] = Path(path).is_file()
            except (OSError, TypeError, ValueError):
                self._step_file_cache[key] = False
        return self._step_file_cache[key]

    def _refresh_item(self, item):
        index = self._items.index(item)
        warnings = self._warnings(item)
        outside = not self.photo_rect.adjusted(-1e-7, -1e-7, 1e-7, 1e-7).contains(item.photo_bounds())
        detector = self._stage == STAGE_DETECTOR
        undetermined = not detector and self.type_undetermined(item.component)
        # A single line carries a single colour, so the precedence must be
        # declared: outside the PCB first of all, because a body that is not
        # on the board makes every other question academic; then the
        # undetermined type, which is more specific and more actionable than
        # the generic «da verificare» (to be checked); then the other
        # warnings. The text instead has no such limit: warning_label and
        # tooltip list ALL the lines that apply, so a body outside the PCB
        # and without a type shows both.
        # An excluded AI-only body is not part of the inventory until it is
        # kept: its outline says this first of all (faint and dashed), the
        # other warnings stay in the text.
        excluded = left_out(item.component)
        color = QColor(AI_ONLY_EXCLUDED_COLOR if excluded else "#ef5350" if outside
                       else UNDETERMINED_TYPE_COLOR if undetermined
                       else "#ffad33" if warnings else "#40dc80")
        # «Copia formato» (copy format) on: yellow source and green pasted
        # bodies, the same colours as the brush in the 3D tab (user, 2026-10-02:
        # «l'elemento usato per copiare deve risultare evidenziato» (the element
        # used for copying must be highlighted)).
        # It holds only while the brush is on: off, every body goes back to
        # the colour of its status.
        format_role = (FORMAT_SOURCE_COLOR if item is self._format_source_item
                       else FORMAT_TARGET_COLOR if self._is_format_target(item) else None)
        if format_role is not None:
            color = QColor(format_role)
        # The status pen keeps its colour when selected: the selection is
        # shown by the wide halo behind it, the thicker line and the fill.
        chosen = item.isSelected() or item in self._lasso_items
        # What this drawing assumed about the selection: compared by
        # `_refresh_selection_looks` to skip outlines a selection left alone.
        item._drawn_look = (index, item.isSelected(), chosen, format_role)
        pen = QPen(color, SELECTED_PEN_WIDTH_PX if chosen or format_role is not None
                   else UNSELECTED_PEN_WIDTH_PX)
        pen.setCosmetic(True)
        if excluded:
            pen.setStyle(Qt.PenStyle.DashLine)
        item.setPen(pen)
        item.halo.setVisible(chosen)
        fill = QColor(color)
        fill.setAlpha(FORMAT_SOURCE_FILL_ALPHA if format_role == FORMAT_SOURCE_COLOR
                      else 60 if item.isSelected() else AI_ONLY_EXCLUDED_FILL_ALPHA if excluded
                      else 15)
        item.setBrush(QBrush(fill))
        # Among overlapping rectangles the click goes to the SMALLEST: the
        # smaller ones on top, at any position in the list (user, 2026-09-24:
        # a spurious proposal inside a large body could not be chosen).
        # Only the area decides, also for the chosen rectangle: before, the
        # choice brought it above all, and once a large body was chosen the
        # small ones inside could no longer be taken (reviewer 1, defect 2).
        # The choice is seen from the halo, the stroke and the fill, not from
        # the order.
        bounds = item.photo_bounds()
        smallness = 1.0 / (1.0 + max(0.0, bounds.width() * bounds.height()))
        item.setZValue(1 + smallness)
        item.number.setText(str(index + 1))
        if detector:
            # The detector's row: class, confidence, state, size.
            text = (f"{index + 1}. " + detector_row_label(item.component, self._tr)
                    + (" " + self._tr(FORMAT_SOURCE_MARKER) if item is self._format_source_item
                       else " " + self._tr(FORMAT_TARGET_MARKER)
                       if self._is_format_target(item) else ""))
        else:
            name = item.component.get("name") or item.component.get("kind") or self._tr("Componente")
            text = (f"{index + 1}. {name}"
                    + (" [" + self._tr("escluso") + "]" if excluded else "")
                    + (f" {UNDETERMINED_LIST_MARKER}" if undetermined else "")
                    + (f" {DETECTOR_DISAGREES_MARKER}" if detector_disagrees(item.component)
                       else "")
                    + (" " + self._tr(FORMAT_SOURCE_MARKER) if item is self._format_source_item
                       else " " + self._tr(FORMAT_TARGET_MARKER)
                       if self._is_format_target(item) else ""))
        text += " [!]" if warnings else ""
        self.component_list.item(index).setText(text)
        row_item = self.component_list.item(index)
        if format_role == FORMAT_SOURCE_COLOR:
            # The copy source is recognisable at a glance: a filled yellow row
            # with dark text (user, 2026-10-02:
            # «deve essere piu' evidente quando lo seleziono per fare copie»
            # (it must be more evident when I select it to make copies)).
            row_item.setBackground(QBrush(QColor(FORMAT_SOURCE_COLOR)))
            row_item.setForeground(QColor(FORMAT_SOURCE_TEXT_COLOR))
        else:
            row_item.setBackground(QBrush())
            row_item.setForeground(color)
        # Tooltip in HTML (HANDOFF 154): Qt lays rich text out at a fixed
        # width and wraps it, while plain text stays on one line however long
        # it is, and three warnings ran past the screen edge. Everything that
        # comes from the data is escaped: the tooltip interprets HTML.
        # Only the photo item gets HTML: QGraphicsView shows an item tooltip
        # through Qt, which honours rich text.
        tooltip = "<b>" + escape(text) + "</b>" + "".join(
            "<br>" + escape(warning) for warning in warnings)
        item.setToolTip(tooltip)
        # Same explanation on the list row: the marker is short by necessity,
        # the sentence saying what to do must stay reachable also for whoever
        # is reading the list instead of the photo. It is not the fix on its
        # own -- the colour and the marker are seen without pointing at
        # anything. The row's tooltip goes through tooltips.ToolTipFilter,
        # which escapes every tooltip as plain text and bolds the first of
        # several lines: it gets the name, then one warning per line, never
        # HTML, or the tags would be read literally (review finding 2026-11-03).
        self.component_list.item(index).setToolTip("\n".join([text, *warnings]))
        if item.isSelected():
            # A model chosen or a type typed changes what the AI lines say.
            self._show_attributes(item.component)
            if not detector and height_is_estimated(item.component):
                warnings.append(self._tr("Altezza stimata, non misurata: correggila in "
                                         "«Modifica componenti…» (Ctrl+E) se la conosci."))
            self.warning_label.setText(
                "\n".join(warnings)
                if warnings else self._tr("Nessun avviso per questo componente.")
            )
            self._selected_has_warnings = bool(warnings)
            self._update_details_button()

    def _tr(self, source):
        """@brief Translate runtime status text without modifying component data."""
        return self.i18n.text(source) if self.i18n is not None else source

    def attribute_text(self, component) -> str:
        """@brief The readings of ``component``, as «Label: value» lines.

        @param component Photo component dict.
        @return One line per attribute of `component_attribute_lines`
            (detector first, then AI); the modal shows them in two headed
            sections (HANDOFF 157, 163).
        """
        # CONTRACT CHANGED 2026-11-15 (round 2): «Label: value» through the
        # catalogue template, so French writes its space before the colon.
        template = self._tr("{label}: {value}")
        return "\n".join(template.format(label=label, value=value) for label, value in
                         component_attribute_lines(component, self._tr, self._stage))

    def _show_attributes(self, component):
        """Lay the two sections out in `attributes_label`: a coloured heading band, then one paragraph per line.

        The band is a one-cell table with ``bgcolor`` (HANDOFF 163): Qt's
        rich text paints cell backgrounds reliably, paragraph backgrounds
        not. Every value is escaped: the label interprets HTML.
        """
        html = []
        # The colon comes from the catalogue template (French « : »); only the
        # label is bold, and both values are escaped before entering it.
        template = escape(self._tr("{label}: {value}"))
        for title, colour, lines in component_attribute_sections(component, self._tr, self._stage):
            html.append(_section_band(title, colour))
            html.extend(
                "<p style='margin:0 0 5px 0'>"
                + template.format(label=f"<b>{escape(label)}</b>", value=escape(value)) + "</p>"
                for label, value in lines)
        self.attributes_label.setText("".join(html))
        self.corrections_label.setText(_section_band(self._tr(CORRECTIONS_TITLE), AI_SECTION_COLOR))
        if self.parameters_dialog.isVisible():
            self._fit_parameters_dialog()

    def _fit_parameters_dialog(self):
        """Give the modal the height its wrapped AI lines need at its width."""
        label = self.attributes_label
        width = label.width() if label.width() > 0 else self.parameters_dialog.width() - 40
        label.setMinimumHeight(label.heightForWidth(max(120, width)))
        self.parameters_dialog.adjustSize()

    def attributes_plain_text(self) -> str:
        """@brief The AI lines exactly as shown, one per line, without markup.

        @return «Label: value» lines of the selected component; empty when none.
        """
        document = QTextDocument()
        document.setHtml(self.attributes_label.text())
        return document.toPlainText().strip()

    def _update_scene_rect(self):
        rect = QRectF(self.photo_rect)
        for item in self._items:
            rect = rect.united(item.photo_bounds())
        margin = max(self.photo_rect.width(), self.photo_rect.height()) * .1
        self.scene.setSceneRect(rect.adjusted(-margin, -margin, margin, margin))

    def _geometry_changed(self, item, rotation_only=False, handle=MOVE_HANDLE):
        # The original pixel region no longer supports its boundary evidence or
        # normalized terminal boxes. Keep package/mating identity, but do not
        # stretch or relocate observed metal as if it had been measured again.
        #
        # A rotation is the exception: moving and resizing invalidate what the
        # rectangle encloses, rotating does not. `bbox_basis` answers "does the
        # outline follow the body or the body with its leads", and turning the
        # same outline does not change that answer; the same holds for the
        # description of the observed morphology. Writing "unknown" there does
        # not mean "I no longer know": it is a different statement, which sends
        # the component down the pads branch and denies it the native model.
        if not rotation_only:
            if "bbox_basis" in item.component:
                item.component["bbox_basis"] = "unknown"
            item.component.pop("package_evidence", None)
        item.component.pop("terminal_geometry", None)
        item.component.pop("model_match", None)
        item.component.pop("model_selection", None)
        # Moved, resized or rotated by hand: the SMD network's reading
        # describes the previous box, not this one (audit 2026-10-02).
        drop_classifier_identity(item.component)
        if self._stage == STAGE_DETECTOR:
            # The reviewer's hand is the decision of presence, and the model
            # must know the box was not measured by a machine.
            mark_manual_box(item.component, tuple(handle))
        self._keep_touched(item)
        if "_box" in item.component:
            bounds = item.photo_bounds()
            item.component["_box"] = (
                bounds.left() / self.photo_rect.width(), bounds.top() / self.photo_rect.height(),
                bounds.right() / self.photo_rect.width(), bounds.bottom() / self.photo_rect.height(),
            )
        self._refresh_item(item)
        self._refresh_detector_ghost()
        self._update_scene_rect()

    def _item_moved(self, item):
        if item.pos() == self.photo_transform.mm_to_pixel(
                float(item.component["x_mm"]), float(item.component["y_mm"])):
            return
        point = self.photo_transform.pixel_to_mm(item.pos().x(), item.pos().y())
        item.component.update(x_mm=point.x(), y_mm=point.y())
        if item.isSelected():
            for key, value in (("x_mm", point.x()), ("y_mm", point.y())):
                with QSignalBlocker(self.fields[key]):
                    self.fields[key].setValue(value)
        self._geometry_changed(item)

    def _item_resized(self, item, values):
        """Mirror a handle resize into the side fields and invalidate evidence.

        Same contract as a size typed into the fields: the outline no longer
        encloses the region the photograph evidence was measured on.
        """
        if item.isSelected():
            for key, value in values.items():
                with QSignalBlocker(self.fields[key]):
                    self.fields[key].setValue(value)
        edge = (item._resize or {}).get("edge", MOVE_HANDLE)
        self._geometry_changed(item, handle=_photo_handle(
            float(item.component.get("rotation_deg", 0)), edge))

    def _field_key(self, fields):
        """Return the sender's key among ``fields``; None for a direct call or a foreign sender."""
        sender = self.sender()
        key = sender.objectName() if sender is not None else ""
        return key if key in fields else None

    def _number_field_changed(self, value):
        """@brief Store a numeric field edit; the field is recovered from the sender.

        @param value New value of the spin box, in millimeters or degrees.
        @note Bound-method slot on purpose: PyQt drops the connection when
              this dialog's wrapper dies, so a spin box destroyed during an
              abnormal teardown never calls in here (a closure would be
              called with its defaults already torn down and abort).
        """
        key = self._field_key(self.fields)
        if key is not None:
            self._number_edited(key, value)

    def _text_field_finished(self):
        """@brief Store a text field edit; the field is recovered from the sender.

        @note Bound-method slot on purpose: the focused line edit emits
              editingFinished from its destructor when the application quits
              with the modal up, and PyQt then simply drops the connection.
        """
        key = self._field_key(self.text_fields)
        if key is not None:
            self._text_edited(key)

    def _shield_chosen(self, index):
        """@brief Store the shield declaration chosen for the selected body.

        @param index Index of the chosen entry of the combo box.
        @note Bound-method slot, as the other field slots. «Non dichiarato»
              removes the field: not told is never stored as absent. The
              model match is kept: the matching does not read this field.
        """
        item = self._selected_item()
        if item is None:
            return
        value = self.shield_field.itemData(index) or None
        if value == (item.component.get("shield") or None):
            return
        set_shield_declared(item.component, value)
        self._keep_touched(item)
        self._refresh_item(item)

    def _number_edited(self, key, value):
        item = self._selected_item()
        if item is None:
            return
        if value == float(item.component.get(key, 0 if key == "rotation_deg" else 1)):
            return
        item.component[key] = value
        self._keep_touched(item)
        if key == "height_mm":
            # Typed by hand: from here on it is a user reading, not an estimate.
            mark_height_measured(item.component)
            self._refresh_height_label(item.component)
            self._refresh_item(item)
        if key in self._GEOMETRY_FIELDS:
            item.sync_geometry()
            self._geometry_changed(item, rotation_only=key == "rotation_deg")

    def _text_edited(self, key):
        item = self._selected_item()
        if item is not None:
            value = self.text_fields[key].text()
            if value != str(item.component.get(key, "")):
                item.component[key] = value
                self._keep_touched(item)
                if key == 'marking':
                    # A text typed here is the user's, not the reading it replaces.
                    mark_marking_typed(item.component)
                if key == 'name':
                    # A name typed here comes back after a new analysis.
                    mark_name_typed(item.component)
                if key == 'package':
                    # So does a package, which the saved choices are keyed by.
                    mark_package_typed(item.component)
                if key in ('kind', 'package'):
                    # A type or a package typed by hand replaces those of
                    # the SMD network: its identity no longer holds.
                    drop_classifier_identity(item.component)
                if key == 'kind':
                    mark_kind_typed(item.component)
                    item.component.pop('model_match', None)
                    item.component.pop('model_selection', None)
                    # Typing a type can create or retire a category.
                    self._refresh_categories()
                self._refresh_item(item)
                self._refresh_parameters_title()

    def choose_model(self):
        """@brief Resolve plausible local CAD models for the selected component asynchronously."""
        item = self._selected_item()
        if item is None or self._match_worker is not None or self._stage == STAGE_DETECTOR:
            # No KiCad model before the AI inventory: the double click and the
            # button do nothing in the detector stage.
            return
        snapshot = deepcopy(item.component)
        worker = _MatchWorker(snapshot)
        self._match_worker = worker
        self.model_button.setEnabled(False)
        self.modal_model_button.setEnabled(False)
        # Set after the one-time retranslation of the dialog: translated here.
        self.model_status.setText(tx("Ricerca candidati KiCad e misure STEP…"))
        # Whether the status line has said how this search ended (shown,
        # dropped or failed); _match_finished covers the remaining case.
        self._match_reported = False
        worker.done.connect(lambda report: self._show_model_candidates(item, snapshot, report))
        worker.failed.connect(self._match_failed)
        worker.finished.connect(self._match_finished)
        # A dialog destroyed without passing through done() (its parent went
        # away) still stops its own search: the slot belongs to the worker,
        # which outlives the dialog.
        self.destroyed.connect(worker.stop)
        # The worker itself cancels and waits (bounded) at application exit
        # and releases that hook and itself once finished (_MatchWorker).
        worker.start()

    def _cancel_matching(self):
        """Stop this dialog's candidate search, if one is running; its result is dropped."""
        if self._match_worker is not None:
            self._match_worker.stop()

    def _match_failed(self, message):
        self._match_reported = True
        if not self._closing:
            self.model_status.setText(tx("Ricerca KiCad fallita: {message}", message=message))

    def _match_finished(self):
        self._match_worker = None
        if not self._closing:
            if not self._match_reported:
                # Ended without a verdict reaching the line (cancelled): the
                # line must not keep announcing a search in progress.
                self.model_status.setText(tx("Ricerca candidati interrotta senza risultato."))
            self.model_button.setEnabled(self._selected_item() is not None)
            self.modal_model_button.setEnabled(self.model_button.isEnabled())

    def _show_model_candidates(self, item, snapshot, report):
        # Flagged before the candidates dialog runs its own event loop, in
        # which the worker's `finished` is delivered.
        self._match_reported = True
        if self._closing:
            return
        if item not in self._items or item.component != snapshot:
            # The body was edited or deleted while the search ran: the
            # candidates describe a row that no longer exists. Dropped, but
            # said, or the line would keep announcing a search in progress.
            self.model_status.setText(tx(
                "Ricerca candidati scartata: il componente è cambiato durante la ricerca. "
                "Doppio clic per ripeterla."))
            return
        from .model_candidates_dialog import ModelCandidatesDialog
        bounds = item.photo_bounds()
        # Context exposes missed leads/tabs and makes a too-small AI box visible.
        margin = max(12, max(bounds.width(), bounds.height()) * .30)
        crop = self.photo_item.pixmap().copy(
            bounds.adjusted(-margin, -margin, margin, margin).intersected(self.photo_rect).toAlignedRect())
        dialog = ModelCandidatesDialog(item.component, report, photo_crop=crop, parent=self)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            selection = deepcopy(dialog.selected_selection()) if accepted else None
        finally:
            # One window per search: kept as a child of the review, each one
            # (with its photo crop and library index) lived until the review
            # closed. Its late worker results are dropped by its own `done`.
            dialog.deleteLater()
        if accepted:
            previous = item.component.get('model_match') or {}
            same_failure = (previous.get('status') == 'import_failed'
                            and selection == item.component.get('model_selection'))
            if not same_failure:
                item.component['model_match'] = deepcopy(report)
            item.component['model_selection'] = selection
            self._keep_touched(item)
        self.model_status.setText(tx("Candidati pronti. Premi Applica correzioni per salvare le scelte."))
        self._refresh_item(item)

    def has_corrections(self) -> bool:
        """@brief Whether the reviewer made real corrections that Cancel would discard.

        @return True when the working copy differs from the rows the review
            opened with: a body moved, resized, edited, added, deleted, kept
            or left out, a model chosen. Text still being typed counts.
        @note A click that does not leave the click tolerance changes nothing
              (`_left_the_click`, F4-1), so it is no correction; an edit
              brought back to the original value is none either.
        """
        self._commit_pending_text()
        return self._components != getattr(self, "_opened_with", self._components)

    def _ask_discard(self) -> bool:
        """Ask «Scartare le correzioni fatte?» (discard the corrections?); True for «Scarta».

        «Continua la revisione» (keep reviewing) is the default and the
        Escape answer: a second Escape never throws the work away.
        """
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(self.windowTitle())
        box.setText(tx("Scartare le correzioni fatte?"))
        discard = box.addButton(tx("Scarta"), QMessageBox.ButtonRole.DestructiveRole)
        keep = box.addButton(tx("Continua la revisione"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        try:
            box.exec()
            return box.clickedButton() is discard
        finally:
            box.deleteLater()

    def _user_confirms_discard(self) -> bool:
        """True when nothing would be lost, or the reviewer chose to discard it (F4-2)."""
        return not self.has_corrections() or self._ask_discard()

    def reject_by_user(self):
        """@brief Escape, «Annulla» or the window's X: reject, asking first when corrections would be lost.

        @note User decision 2026-11-16 (F4-2): ONLY when the review holds real
              corrections the reviewer is asked «Scartare le correzioni
              fatte?» with «Scarta» / «Continua la revisione»; without
              corrections it closes as before. What a rejection means does not
              change: in the detector stage it still stops the run. A
              rejection made by the program (`reject()`) never asks.
        """
        if self._closing or self._user_confirms_discard():
            self.reject()

    def reject(self):
        """@brief Discard the editing transaction without applying pending worker results."""
        self._closing = True
        self._cancel_matching()
        super().reject()

    def done(self, result):
        """@brief Close the dialog and stop its candidate search, whatever the path.

        @param result Dialog result code, forwarded to QDialog.done.
        @note accept(), reject() and closing the window all pass through here:
            a search nobody will read must not keep a `freecadcmd` measuring
            (each dialog stops only its own search).
        """
        self._closing = True
        self._cancel_matching()
        super().done(result)

    def set_draw_mode(self, enabled):
        """@brief Arm or disarm "add a component by drawing its rectangle".

        @param enabled True to arm: the button stays checked, the pointer
               becomes a crosshair over the photo and a hint is shown; the next
               drag on the photo creates the body. False disarms without
               creating anything.
        @note Idempotent and safe to call from the button's own ``toggled``
              signal: the button state is only written when it disagrees, and
              then without re-emitting.
        """
        enabled = bool(enabled)
        if self.add_button.isChecked() != enabled:
            with QSignalBlocker(self.add_button):
                self.add_button.setChecked(enabled)
        self.view.set_draw_mode(enabled)
        if enabled and self.lasso_button.isChecked():
            self.set_lasso_mode(False)
        if enabled:
            self.draw_hint.setText(self._tr(
                "Modalità disegno attiva: trascina sulla foto per tracciare il nuovo "
                "componente, poi indicane la tipologia. Esc o «Aggiungi componente» annulla."))
            self.draw_hint.setVisible(True)
        else:
            self.draw_hint.setVisible(self.format_button.isChecked())

    def draw_mode(self) -> bool:
        """@brief Whether the next drag on the photo would create a component.

        @return True while the drawing mode is armed.
        """
        return self.view.draw_mode()

    def set_lasso_mode(self, enabled):
        """@brief Arm or disarm the lasso; disarming also drops the group it chose.

        @param enabled True to arm: the next drag on the photo selects every
               visible outline lying whole inside the traced rectangle.
        @note Exclusive with the drawing mode and the «Copia formato» brush:
              one gesture owns the left button at a time.
        """
        enabled = bool(enabled)
        if self.lasso_button.isChecked() != enabled:
            with QSignalBlocker(self.lasso_button):
                self.lasso_button.setChecked(enabled)
        if enabled:
            self.set_draw_mode(False)
            self.format_button.setChecked(False)
        self.view.set_lasso_mode(enabled)
        if not enabled:
            self._lasso_items = []
        self._sync_lasso_ui()

    def lasso_items(self):
        """@brief Outlines currently chosen by the lasso, in list order.

        @return A new list of _ComponentItem; empty without a lasso choice.
        """
        return list(self._lasso_items)

    def _lasso_drawn(self, scene_rect):
        """Choose every VISIBLE outline whose envelope lies whole inside the rectangle.

        Hidden outlines (category filter, proposals not kept with the switch
        off) are not chosen: a gesture must not act on what the user cannot
        see. The single selection is cleared, so the fields edit nothing and
        the group is the only thing the next Delete or «Tieni» acts on.
        """
        chosen = [item for item in self._items
                  if self._passes_filters(item) and scene_rect.contains(item.photo_bounds())]
        with QSignalBlocker(self.scene):
            for item in self._items:
                item.setSelected(False)
        self._lasso_items = chosen
        # _selection_changed redraws the group (and drops what the filters
        # hide); _sync_lasso_ui then sets the hint and buttons, and finds no
        # look left to redraw. Before, the group was reassigned in between and
        # every outline was redrawn twice.
        self._selection_changed()
        self._sync_lasso_ui()

    def _sync_lasso_ui(self):
        """Hint, buttons and outlines after the lasso group changed."""
        self._lasso_items = [item for item in self._lasso_items if item in self._items]
        count = len(self._lasso_items)
        if count:
            self.draw_hint.setText(self._tr(
                "{count} componenti scelti col lazo: Canc o il cestino li elimina, «Tieni» "
                "li tiene o li lascia tutti, Esc toglie la scelta.").format(count=count))
            self.draw_hint.setVisible(True)
        elif self.lasso_button.isChecked():
            self.draw_hint.setText(self._tr(
                "Lazo attivo: trascina sulla foto per scegliere insieme i componenti dentro "
                "al rettangolo. Esc o «Lazo» annulla."))
            self.draw_hint.setVisible(True)
        elif not self.draw_mode():
            self.draw_hint.setVisible(self.format_button.isChecked())
        self.delete_button.setEnabled(self._selected_item() is not None or count > 0)
        self._sync_keep_button()
        # The group changed (or rows were renumbered): only those looks moved.
        self._refresh_selection_looks()

    def keyPressEvent(self, event):
        """@brief Let Escape disarm the drawing mode, and make Return apply.

        @param event Qt key press event.
        @note An armed mode is the innermost thing Escape can cancel: leaving
              the dialog while the user only wanted to give up on the rectangle
              would throw away the whole review. Escape with nothing armed
              still rejects, as in any dialog, but asks first when real
              corrections would be lost (`reject_by_user`, F4-2).
        @note Return/Enter confirms. This button box has no AcceptRole button
              (Apply carries ApplyRole), so Qt routed Return to Cancel and the
              most ordinary keystroke in a dialog discarded every correction.
              The button box is set up to match (see the constructor); this
              handler is what makes the guarantee independent of which widget
              holds the focus. The keypad modifier is ignored because keypad
              Enter is the same intent; any other modifier is left to the base
              class, which must stay free to handle shortcuts.
        """
        if event.key() == Qt.Key.Key_Escape and self.draw_mode():
            self.set_draw_mode(False)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and (self._lasso_items or self.lasso_button.isChecked()):
            # First the group, then the mode: two Escapes to put the lasso away.
            if self._lasso_items:
                self._lasso_items = []
                self._sync_lasso_ui()
            else:
                self.set_lasso_mode(False)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self.format_button.isChecked():
            # The brush is the innermost thing Escape can put down.
            self.format_button.setChecked(False)
            event.accept()
            return
        if (event.key() == Qt.Key.Key_Escape
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            # Nothing armed: Escape rejects, asking first when real
            # corrections would be lost (F4-2).
            self.reject_by_user()
            event.accept()
            return
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and modifiers == Qt.KeyboardModifier.NoModifier):
            self.accept()
            event.accept()
            return
        super().keyPressEvent(event)

    def _component_from_rectangle(self, scene_rect):
        """Create one component from a rectangle just drawn on the photo.

        The rectangle arrives in scene (crop) pixels and is converted through
        ``PhotoTransform``; a freshly drawn box is axis aligned, so its
        rotation is 0 and its local length/width are the board axes. Each side
        is held at MIN_HANDLE_SIZE_MM, the same floor the resize handles
        enforce, so a stroke made at deep zoom cannot leave a degenerate body
        that no handle could grab again.

        The floor grows a side after the rectangle has been clipped to the
        photo, which would push a stroke traced on the very edge of the board
        back outside it — the outline would be flagged "outside the PCB" the
        instant it appeared. The centre is therefore clamped afterwards, on
        each axis independently, exactly as the placeholder path does.
        """
        top_left = self.photo_transform.pixel_to_mm(scene_rect.left(), scene_rect.top())
        bottom_right = self.photo_transform.pixel_to_mm(scene_rect.right(), scene_rect.bottom())
        length = max(MIN_HANDLE_SIZE_MM, bottom_right.x() - top_left.x())
        width = max(MIN_HANDLE_SIZE_MM, bottom_right.y() - top_left.y())
        center = self._clamped_center((top_left.x() + bottom_right.x()) / 2,
                                      (top_left.y() + bottom_right.y()) / 2, length, width)
        self.add_component(geometry=(center.x(), center.y(), length, width))

    def _clamped_center(self, x_mm, y_mm, length, width):
        """Centre of an unrotated body kept so its whole extent stays on the board.

        @param x_mm Wanted centre along the board length, in millimeters.
        @param y_mm Wanted centre along the board width, in millimeters.
        @param length Extent along the board length axis, in millimeters.
        @param width Extent along the board width axis, in millimeters.
        @return Clamped centre as a QPointF, in board millimeters.
        @note Axis-aligned only: both callers create a body at rotation 0. A
              rotated body's envelope is not its length and width, so this must
              not be reused for one without recomputing the envelope.
        """
        half_length = self.photo_transform.body_length_mm / 2
        half_width = self.photo_transform.body_width_mm / 2
        return QPointF(
            max(-half_length + length / 2, min(half_length - length / 2, x_mm)),
            max(-half_width + width / 2, min(half_width - width / 2, y_mm)))

    def add_component(self, geometry=None):
        """@brief Add a generic package and select it, asking for what is missing.

        @param geometry Optional ``(x_mm, y_mm, length_mm, width_mm)`` measured
               from a rectangle the user has drawn. Without it the body gets
               placeholder geometry at the visible center, clamped inside the
               board and sized to a tenth of it (at most 2 x 1 mm); that is the
               programmatic/headless path, kept for callers that add a row and
               then set its values themselves.
        @note The body is flagged uncertain either way: a hand-drawn outline is
              a human estimate, not a detection. A drawn body already has its
              geometry, so the parameter modal opens on the type ("draw the
              rectangle, then give it its category"); a placeholder body has
              neither name nor geometry and opens on the name, as before.
        @note Adding disarms the drawing mode, on every route in: one body per
              gesture, and the parameter modal must never open over a canvas
              still waiting for a stroke — the next drag would create a second
              body instead of adjusting the one just added.
        """
        self.set_draw_mode(False)
        drawn = geometry is not None
        if drawn:
            x_mm, y_mm, length, width = (float(value) for value in geometry)
        else:
            center = self.view.mapToScene(self.view.viewport().rect().center())
            center = self.photo_transform.pixel_to_mm(
                min(self.photo_rect.width(), max(0, center.x())),
                min(self.photo_rect.height(), max(0, center.y())))
            length = min(2.0, self.photo_transform.body_length_mm / 10)
            width = min(1.0, self.photo_transform.body_width_mm / 10)
            center = self._clamped_center(center.x(), center.y(), length, width)
            x_mm, y_mm = center.x(), center.y()
        if self._stage == STAGE_DETECTOR:
            # A proposal in the detector's own format (photo_yolo.manual_proposal):
            # no category, the model decides it from the photo; nothing to ask.
            identifiers = [c.get("_id") for c in self._components
                           if isinstance(c.get("_id"), int) and not isinstance(c.get("_id"), bool)]
            box = self._normalized_box(x_mm, y_mm, length, width)
            component = manual_proposal(box, max(identifiers, default=0) + 1,
                                        self.photo_transform.body_length_mm,
                                        self.photo_transform.body_width_mm)
            self._components.append(component)
            self._append_item(component)
            self._update_scene_rect()
            self._refresh_categories()
            self._select_row_quietly(len(self._items) - 1)
            return
        # "generic" is the project's generic-volume path, not an identity claim:
        # the type is what the modal asks for right below.
        component = dict(name=self._tr("Nuovo componente"), kind="generic", x_mm=x_mm, y_mm=y_mm,
                         length_mm=length, width_mm=width, height_mm=1.0, rotation_deg=0.0,
                         confidence="low", _uncertain=True)
        # 1 mm is a placeholder: marked as an estimate until the user types it.
        mark_height_placeholder(component)
        self._components.append(component)
        self._append_item(component)
        self._update_scene_rect()
        self._refresh_categories()
        self._select_row_quietly(len(self._items) - 1)
        # The parameter modal follows automatically so the user can type
        # straight away. A modal over an editor that is not on screen would be
        # orphaned, so a hidden editor (headless callers) only prepares the field.
        focus = "kind" if drawn else "name"
        if self.isVisible() and not self.parameters_dialog.isVisible():
            self.open_parameters(focus)
        else:
            self.text_fields[focus].setFocus()
            self.text_fields[focus].selectAll()

    def _normalized_box(self, x_mm, y_mm, length, width):
        """Normalised full-crop box (x0, y0, x1, y1) of an unrotated body in board mm."""
        half_length = self.photo_transform.body_length_mm
        half_width = self.photo_transform.body_width_mm
        return ((x_mm - length / 2) / half_length + 0.5, (y_mm - width / 2) / half_width + 0.5,
                (x_mm + length / 2) / half_length + 0.5, (y_mm + width / 2) / half_width + 0.5)

    def delete_selected(self):
        """@brief Remove the selected outline and renumber; selection moves to its neighbour.

        @note The view does not move (user, 2026-09-26): centring on the
            neighbour, or a scene rect shrinking with the removed outline,
            scrolled the photo away, and the user could not see the rectangle
            disappear. Zoom and scroll position are kept exactly as they were.
        """
        item = self._selected_item()
        doomed = [item] if item is not None else list(self._lasso_items)
        if not doomed:
            return
        index = min(self._items.index(victim) for victim in doomed)
        horizontal = self.view.horizontalScrollBar().value()
        vertical = self.view.verticalScrollBar().value()
        with QSignalBlocker(self.scene), QSignalBlocker(self.component_list):
            # From last to first: the lower indices stay valid.
            for victim in sorted(doomed, key=self._items.index, reverse=True):
                position = self._items.index(victim)
                self.scene.removeItem(victim)
                self._items.pop(position)
                self._components.pop(position)
                self.component_list.takeItem(position)
        self._lasso_items = []
        self._sync_lasso_ui()
        self._format_target_items = [t for t in self._format_target_items if t not in doomed]
        if self._format_source_item in doomed:
            # With the source deleted there is nothing left to paste.
            self.format_button.setChecked(False)
        # A category can disappear with its last component.
        self._refresh_categories()
        self._select_row_quietly(self._nearest_shown(index), center=False)
        self._update_scene_rect()
        self.view.horizontalScrollBar().setValue(horizontal)
        self.view.verticalScrollBar().setValue(vertical)

    def _nearest_shown(self, index):
        """Row of the outline nearest to `index` that both filters show; -1 if none.

        Forward first, as before. Before, the next row was selected even when
        the filter hid it, and `_select_row` made it visible: a second Delete
        removed a component the filter was hiding (reviewer 1, defect 1).
        """
        category = self.active_category()
        for distance in range(len(self._items)):
            for candidate in (index + distance, index - distance - 1):
                if (0 <= candidate < len(self._items)
                        and self._passes_filters(self._items[candidate], category)):
                    return candidate
        return -1

    def accept(self):
        """@brief Apply: emit a detached corrected list once, then close.

        @note Text still being typed is committed first, so an Apply
              without a focus change loses nothing; a second call is a no-op.
        @note Only the kept bodies are emitted (``kept_components``): an
              AI-only body left out never reaches the table nor the 3D. The
              caller reads ``left_out_components`` to keep them aside.
        """
        if self._applied:
            return
        # Commit text still being typed, including calls made without focus loss.
        self._commit_pending_text()
        self._applied = True
        self._closing = True
        self.components_applied.emit(self.kept_components())
        super().accept()
