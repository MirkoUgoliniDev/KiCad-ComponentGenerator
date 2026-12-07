"""@brief Interactive 3D preview based on VTK/PyVista with a real z-buffer.

3D preview with VTK/PyVista: a renderer with a real, interactive z-buffer.

It replaces the matplotlib preview (kicadgen.gui.preview_3d), which uses
the painter's algorithm sorting the polygons by centroid: on flush
geometries -- the silkscreen texts lying on the body surface -- that order
goes wrong and "eats" pieces of the text. VTK does hidden-surface removal
per pixel, so the problem does not arise, and the view also turns with the
mouse.

If pyvista/pyvistaqt are not installed, main_window falls back to the
matplotlib version: the preview is a convenience, it must not be a hard
requirement.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple, Optional
from ..services.messages import tx

os.environ.setdefault("QT_API", "pyqt6")

import numpy as np
from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, pyqtSignal
from pyvistaqt import QtInteractor

from ..cad3d.body_params import Body3DParams
from ..generators.pin_header import PinHeaderParams, pin_positions
from .component_state import valid_component_uid

#: Maximum movement, in pixels, for a right press to still count as a click
#: and not as the start of a drag zoom. It is the steady-hand tolerance,
#: not a threshold tied to any particular content.
_CLICK_TOLERANCE_PX = 4

_BG_COLOR = "#1e1e2e"
_APPROX_BODY_COLOR = "#89b4fa"
_APPROX_PIN_COLOR = "#f9e2af"
_LABEL_COLOR = "#f9e2af"


def _component_index(name):
    """Parse only FreeCAD component names; board bodies and pins are not rows."""
    match = re.fullmatch(r'Cmp([0-9]+)_.+', name) if isinstance(name, str) else None
    if match is None:
        return None
    try:
        index = int(match.group(1))
        return index if index <= 2_147_483_647 else None
    except ValueError:
        return None


def _component_row(part):
    """Prefer original photo rows over filtered CAD indices and legacy names.

    Only nonnegative JSON integers fitting the Qt int signal are accepted;
    booleans, numeric strings and floats are not row identifiers. Invalid or
    absent metadata falls back to the next source, never to render order.
    """
    for field in ('source_row', 'component_index'):
        value = part.get(field)
        if type(value) is int and 0 <= value <= 2_147_483_647:
            return value
    return _component_index(part.get('name'))


#: Prepared scenes kept in memory, least recently used dropped first. The
#: window shows one generated model at a time; two entries also cover going
#: back and forth between two files. The real 13 MB preview of a module (171
#: parts, 287k triangles) takes ~27 MB once prepared, so the cache stays small.
_MESH_CACHE_SIZE = 2


class _PreparedPart(NamedTuple):
    """One drawable part: normals already computed, row for picking.

    `key` is the identity the view tools address the part by (`_part_key`),
    `label` its object name without the piece suffixes (`_part_label`) and
    `info` what the preview JSON declares about where the solid comes from.
    `role` is the part's declared role (`ROLE_BOARD` for a slab of the board),
    None when the file declares none for it.
    """
    mesh: object
    color: object
    row: Optional[int]
    key: object = None
    label: str = ""
    info: Optional[dict] = None
    role: Optional[str] = None


class PartBounds(NamedTuple):
    """@brief Size and height span of one part, or of the whole model, in mm.

    @note `z_min_mm` and `z_max_mm` are measured from `z_reference_mm`, the
        model-frame Z of the plane named by `z_reference`: «board_top» when the
        model holds a board (parts declared `ROLE_BOARD`), «seating_plane» (the
        model's Z=0, where the leads meet the host board) when it holds none.
    """
    size_x_mm: float
    size_y_mm: float
    size_z_mm: float
    z_min_mm: float
    z_max_mm: float
    z_reference: str
    z_reference_mm: float


#: `PartBounds.z_reference` values.
Z_REFERENCE_BOARD_TOP = "board_top"
Z_REFERENCE_SEATING_PLANE = "seating_plane"


class _PreparedScene(NamedTuple):
    """Everything render_mesh needs from a preview JSON, ready to draw.

    `anchor_keys` runs parallel to `anchors`: the part key (`_part_key`) of
    the contact each pin label belongs to, so the label of a hidden contact
    is not drawn. `roles_declared` says the file states the role of its
    parts (`PREVIEW_ROLES_FIELD`): the board is then the parts declared so,
    and no object name is consulted. `anchor_declared` runs parallel to
    `anchors` too: True when the contact's number is its DECLARED `pin`
    field (`_declared_pin_number`), False when only its object name gave it
    (a label may use it, the cross-probe never does).
    """
    parts: tuple
    anchors: tuple
    anchor_keys: tuple = ()
    roles_declared: bool = False
    anchor_declared: tuple = ()


def _mesh_file_key(mesh_path) -> tuple:
    """@brief Identity of a preview file: resolved path, device, inode, size, mtime.

    @param mesh_path Path of the preview JSON.
    @return Hashable key; a rewritten file gets a new one.
    @throws OSError when the file cannot be inspected.
    @note Content is not hashed (hashing 13 MB at every tab switch is what we
        want to avoid). A rewrite that keeps size, inode and mtime_ns would go
        unnoticed; with nanosecond mtimes that needs a same-size rewrite within
        the filesystem timestamp resolution (2 s on FAT) -- regenerating a model
        takes much longer than that.
    """
    resolved = Path(mesh_path).resolve()
    stat = resolved.stat()
    return (str(resolved), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


#: Second and later pieces of one FreeCAD object exported with another colour
#: (`freecad_build_body.py`: «<name>_color<n>»): the first piece carries the label.
_COLOUR_PIECE = re.compile(r"_color\d+$")


#: Last piece of a component's object name: «<base>_<n>» for its n-th solid,
#: «<base>_mark» for its printed marking (`freecad_build_body.py`).
_COMPONENT_PIECE = re.compile(r"_(?:\d+|mark)$")

#: `role` of a preview part that is a slab of the board, as the FreeCAD child
#: writes it (`freecad_build_body.py`, the «substrate» branch).
ROLE_BOARD = "board"
#: Top-level field of a preview JSON whose writer declares the role of its
#: parts: when true, a part without `role` is positively not a board.
PREVIEW_ROLES_FIELD = "roles_declared"

#: Fields of a preview part that is (a piece of) a mounted component, as the
#: FreeCAD child writes them (`freecad_build_body._component_declarations`):
#: the component's stable identity in its project, whether the project calls
#: its height an estimate, the declared source of that height, and the
#: declared status of its library model match. A file written before they
#: existed has none of them.
PART_UID_FIELD = "uid"
PART_HEIGHT_ESTIMATED_FIELD = "height_estimated"
PART_HEIGHT_SOURCE_FIELD = "height_source"
PART_MODEL_STATUS_FIELD = "model_status"
#: Field of a part whose shape is reconstructed from the photograph instead
#: of being a magenta placeholder (`freecad_build_body.PART_RECONSTRUCTED_FIELD`).
PART_RECONSTRUCTED_FIELD = "reconstructed_shape"

#: Object names of a board in a preview JSON written BEFORE the child declared
#: roles (files of projects already on disk): the FR4 slab exists only when
#: the model holds a real board, and then the board is these three slabs,
#: «Body» being the top one.
#: FALLBACK, declared: such a file carries no role, so its board is recognised
#: by the names the program itself gave its objects, never by a component's
#: name. It is consulted only when the file lacks `PREVIEW_ROLES_FIELD`;
#: regenerating the model rewrites the file with roles and makes it
#: superfluous. Without the FR4 slab a «Body» is a component body, not a
#: board, and heights are measured from the model's Z=0.
_LEGACY_BOARD_SLAB_OBJECT = "FR4_substrate"
_LEGACY_BOARD_OBJECTS = ("Bottom_mask", _LEGACY_BOARD_SLAB_OBJECT, "Body")


def _legacy_board_names(names) -> frozenset:
    """Object names that make the board of a preview file without roles.

    @param names Object names (colour suffix removed) of every part of the file.
    @return The legacy board objects when the FR4 slab is among `names`,
        an empty set otherwise (a single part: its «Body» is no board).
    """
    names = set(names)
    if _LEGACY_BOARD_SLAB_OBJECT not in names:
        return frozenset()
    return frozenset(name for name in _LEGACY_BOARD_OBJECTS if name in names)


def _part_label(name) -> str:
    """Object name of a preview part without the colour-piece suffix, or ''."""
    return _COLOUR_PIECE.sub("", name) if isinstance(name, str) else ""


def _part_key(part):
    """@brief Identity the view tools address a preview part by.

    @param part One entry of the preview JSON's `parts`.
    @return The component's table row (int) for every piece of a mounted
        component; otherwise the object name (str) shared by the colour pieces
        of one object (board slab, contact, silkscreen text); None for a part
        with neither, which the view tools then cannot address.
    """
    row = _component_row(part)
    if row is not None:
        return row
    return _part_label(part.get("name")) or None


def _part_info(part) -> dict:
    """@brief What the preview JSON declares about the origin of a part's solid.

    @param part One entry of the preview JSON's `parts`.
    @return `source` («kicad_library», «approximation» or None when the part
        is no mounted component), `model_path` (str or None),
        `model_import_failed` (bool), `model_import_error` (str or None),
        and what the project declares about the component, each None when
        the file does not carry it (a file written before these fields, a
        part that is no component): `uid` (str, only in the form the program
        issues -- `component_state.valid_component_uid`; any other value is
        an absent uid), `height_estimated` (bool), `height_source` (str) and
        `model_status` (str); `reconstructed` (bool) is True only when the
        file declares the shape reconstructed from the photograph.
    """
    source = part.get("source")
    path = part.get("model_path")
    error = part.get("model_import_error")
    uid = part.get(PART_UID_FIELD)
    estimated = part.get(PART_HEIGHT_ESTIMATED_FIELD)
    height_source = part.get(PART_HEIGHT_SOURCE_FIELD)
    status = part.get(PART_MODEL_STATUS_FIELD)
    return {
        "source": source if isinstance(source, str) and source else None,
        "model_path": path if isinstance(path, str) and path else None,
        "model_import_failed": part.get("model_import_failed") is True,
        "model_import_error": error if isinstance(error, str) and error else None,
        # Only the form the program issues: a malformed uid is an absent one.
        "uid": valid_component_uid(uid) or None,
        # A bool or nothing: 0, 1 or a word would not be a declaration.
        "height_estimated": estimated if isinstance(estimated, bool) else None,
        "height_source": (height_source if isinstance(height_source, str) and height_source
                          else None),
        "model_status": status if isinstance(status, str) and status else None,
        "reconstructed": part.get(PART_RECONSTRUCTED_FIELD) is True,
    }


def _merged_bounds(actors):
    """World bounds (x0, x1, y0, y1, z0, z1) enclosing every actor, or None."""
    merged = None
    for actor in actors or ():
        bounds = actor.GetBounds()
        if bounds is None or len(bounds) != 6:
            continue
        if merged is None:
            merged = list(bounds)
        else:
            for axis in range(3):
                merged[2 * axis] = min(merged[2 * axis], bounds[2 * axis])
                merged[2 * axis + 1] = max(merged[2 * axis + 1], bounds[2 * axis + 1])
    return tuple(merged) if merged else None


def _declared_pin_number(part) -> Optional[str]:
    """@brief The pin number a preview part DECLARES it is the contact of (its `pin` field), or None.

    @param part One entry of the preview JSON's `parts`.
    @return The stripped text of a `pin` field that is a non-empty text or
        an integer (never a bool); None otherwise, whatever the object name.
    @note The only identity the cross-probe trusts (review of W5b, probe 7):
        the FreeCAD child writes the field from the contact it built, while
        an object name «Pin001» may be FreeCAD's suffix for a duplicate «Pin1».
    """
    declared = part.get("pin")
    if isinstance(declared, (str, int)) and not isinstance(declared, bool):
        text = str(declared).strip()
        if text:
            return text
    return None


def _part_pin_number(part) -> Optional[str]:
    """@brief The pin number a preview part is the contact of, as text, or None.

    @param part One entry of the preview JSON's `parts`.
    @return The declared number when the part carries a `pin` field; else the
        text after «Pin» in its object name; None for a part that is no contact.
    @note Pin numbers are text end to end (A1, EP, 001): the number is never
        turned into an integer, so «A1» gets its label and «001» is not
        shown as «1» (super review 2026-11-16, R4-2).
    @note FALLBACK, declared: the object name is what FreeCAD made of the
        requested «Pin<number>». FreeCAD rewrites a name that is no valid
        identifier («PinA-1» -> «PinA_1») and suffixes a duplicate
        («Pin1» -> «Pin001»), so a name can mislabel a pin. Only a `pin`
        field written by the FreeCAD child from the contact it built
        removes that; it is read first whenever present. The cross-probe
        never uses the fallback (`_declared_pin_number`): a label may be
        approximate, a highlighted contact must not be.
    """
    declared = _declared_pin_number(part)
    if declared is not None:
        return declared
    name = str(part.get("name", ""))
    if not name.startswith("Pin") or len(name) <= 3 or _COLOUR_PIECE.search(name):
        return None
    return name[3:]


def _prepare_mesh_scene(mesh_path) -> _PreparedScene:
    """@brief Read a FreeCAD preview JSON and build the meshes to draw.

    @param mesh_path Path of the preview JSON (parts with vertices/triangles).
    @return Prepared scene: one entry per part with triangles, pin label anchors.
    @throws ValueError when the file has no parts or no triangles.
    @note Pure data work, nothing touches the render window: a failure leaves
        the scene on screen as it was.
    """
    import pyvista as pv

    with open(mesh_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    parts = data.get("parts")
    if not parts:
        raise ValueError("mesh vuota")

    roles_declared = data.get(PREVIEW_ROLES_FIELD) is True
    # A file written before roles existed: the board by its object names.
    legacy_board = frozenset() if roles_declared else _legacy_board_names(
        _part_label(part.get("name")) for part in parts if isinstance(part, dict))

    prepared = []
    anchors = []
    anchor_keys = []
    anchor_declared = []
    for part in parts:
        vertices = np.asarray(part["vertices"], dtype=float)
        triangles = np.asarray(part.get("triangles", []), dtype=int)
        if len(vertices) == 0 or len(triangles) == 0:
            continue

        # The lead pieces are the contacts (see freecad_build_body.py):
        # their pin number labels them, anchored to the tip of the pin.
        pin = _part_pin_number(part)
        if pin is not None:
            label = part.get("label")
            if label:
                # Point chosen by whoever built the piece (e.g. beside the
                # half-hole of a module, not over it): the number does not cover the metal.
                point = _spaced_label(label, vertices)
                anchors.append((pin, *point))
            else:
                centre = vertices.mean(axis=0)
                anchors.append(
                    (pin, float(centre[0]), float(centre[1]),
                     float(vertices[:, 2].min()))
                )
            anchor_keys.append(_part_key(part))
            anchor_declared.append(_declared_pin_number(part) is not None)
        # PyVista wants the faces as [n_points, i, j, k, n_points, ...]
        faces = np.hstack([np.full((len(triangles), 1), 3), triangles]).ravel()
        mesh = pv.PolyData(vertices, faces)
        # Normals with a feature angle: sharp edges stay crisp, while fillets
        # and pin cylinders are smoothed and read as curved (with flat
        # shading the small fillets vanished into the black).
        mesh = mesh.compute_normals(
            feature_angle=30, split_vertices=True, consistent_normals=True,
        )
        label_name = _part_label(part.get("name"))
        if roles_declared:
            role = part.get("role")
            role = role if isinstance(role, str) and role else None
        else:
            role = ROLE_BOARD if label_name in legacy_board else None
        prepared.append(_PreparedPart(mesh, part.get("color", _APPROX_BODY_COLOR),
                                      _component_row(part), _part_key(part),
                                      label_name, _part_info(part), role))

    if not prepared:
        raise ValueError(tx("mesh senza triangoli"))
    return _PreparedScene(tuple(prepared), tuple(anchors), tuple(anchor_keys), roles_declared,
                          tuple(anchor_declared))


class _MeshJobSignals(QObject):
    """@brief Carrier of a mesh preparation result from the pool thread to the viewer.

    @note Created on the GUI thread, so the viewer's bound slot receives the
        emission queued on the GUI thread: the pool thread never touches the
        widget.
    """
    #: (token, file key, prepared scene or None, error text or "").
    finished = pyqtSignal(int, object, object, str)


class _MeshPrepareJob(QRunnable):
    """@brief Parse a preview JSON and compute normals off the GUI thread."""

    def __init__(self, token: int, key: tuple, mesh_path):
        """@brief Snapshot one preparation request.

        @param token Request number; the viewer applies only its latest one.
        @param key File identity (`_mesh_file_key`) taken when the request was made.
        @param mesh_path Path of the preview JSON.
        """
        super().__init__()
        self.signals = _MeshJobSignals()
        self.token, self.key, self.mesh_path = token, key, mesh_path

    def run(self) -> None:
        """@brief QRunnable override: prepare the scene and report it, or the error, once."""
        try:
            scene, error = _prepare_mesh_scene(self.mesh_path), ""
        except BaseException as exc:  # noqa: BLE001 - see below
            # Reported to the viewer like every read error. BaseException:
            # an exception escaping a QRunnable terminates the process, and
            # without an answer the loading indicator would stay on.
            scene, error = None, str(exc) or type(exc).__name__
        self.signals.finished.emit(self.token, self.key, scene, error)


#: Pin label height, mm. The former fixed height (0.65) was tuned on the
#: 2.54 mm pin header: the fraction keeps that ratio, so headers draw as
#: before and sparser parts (a relay with pins 6 mm apart, unreadable at
#: 0.65; user, 2026-11-04) scale up with the room between their anchors.
#: Floor and cap are heuristics, declared: below the floor nothing is
#: legible, above the cap the label looks like a marking of the part.
_LABEL_HEIGHT_MIN_MM = 0.65
_LABEL_HEIGHT_MAX_MM = 2.0
_LABEL_HEIGHT_OF_GAP = _LABEL_HEIGHT_MIN_MM / 2.54


def _pin_label_height(points) -> float:
    """@brief Pin label height, mm, from the room between the nearest two anchors.

    @param points Anchor positions (N x 3, mm).
    @return `_LABEL_HEIGHT_OF_GAP` times the smallest anchor distance,
        clamped to [_LABEL_HEIGHT_MIN_MM, _LABEL_HEIGHT_MAX_MM]; the floor
        alone with fewer than two anchors.
    @note A view-only size: the label must stay readable on a sparse part
        (a relay) without touching its neighbour on a dense one (a header, a
        fine-pitch grid, which keeps the former fixed height).
    """
    nearest = _nearest_anchor_gap(points)
    if not np.isfinite(nearest):
        return _LABEL_HEIGHT_MIN_MM
    return min(_LABEL_HEIGHT_MAX_MM, max(_LABEL_HEIGHT_MIN_MM, _LABEL_HEIGHT_OF_GAP * nearest))


def _nearest_anchor_gap(points) -> float:
    """Smallest XY distance between two distinct label anchors, mm; inf with fewer than two.

    Coincident anchors (the same pin read twice, e.g. a FreeCAD duplicate
    renamed «Pin001») are ignored: a zero room would draw every label at
    scale 0 (review 2026-11-14, 3).
    """
    if len(points) < 2:
        return float("inf")
    xy = np.asarray(points, dtype=float)[:, :2]
    deltas = xy[:, None, :] - xy[None, :, :]
    distances = np.sqrt((deltas ** 2).sum(axis=2))
    distances[distances <= 1e-6] = np.inf
    return float(distances.min())


#: Bound on the lines one pin label may wrap onto. Not the rule: the lines
#: stop as soon as one more line no longer raises the label's scale (the room
#: between neighbouring pins makes extra lines cost more than they give).
#: The bound only limits the work on an absurdly long name.
_LABEL_MAX_LINES = 8
#: Share of the room between two neighbouring anchors that one label block may
#: fill along the row, so stacked lines never touch the next pin's label.
#: Heuristic, declared: it only keeps a visible gap; it is not a measure.
_LABEL_ROW_FILL = 0.8
#: Reference string for the glyph height: digits, capitals, a descender and a
#: bracket, the tallest a pin name can draw. Every label is scaled by this
#: one height, so «GND» and «1 (GND)» get the same glyph size (`height=` of
#: Text3D scales each label to its OWN box: «GND» drew 30% larger).
_LABEL_REFERENCE = "Ag(1"
#: Characters vtkVectorText cannot draw, written with ASCII it can: they used
#: to vanish («IN−» drew as «IN») or leave an empty mesh that crashed the view.
_LABEL_ASCII = {"−": "-", "–": "-", "—": "-", "µ": "u", "μ": "u", "Ω": "Ohm", "°": "deg",
                "±": "+/-", "×": "x", "’": "'", "‘": "'", "“": '"', "”": '"'}


def _ascii_label(label):
    """A pin label as vtkVectorText can draw it: printable ASCII on one line.

    Known symbols are spelled out (`_LABEL_ASCII`), accents dropped (é -> e),
    any other character removed; line breaks, tabs and runs of spaces become
    one space, since the layout decides the lines (review 2026-11-14, 4 and 7).
    """
    import unicodedata
    spelled = "".join(_LABEL_ASCII.get(char, char) for char in str(label))
    plain = unicodedata.normalize("NFKD", spelled).encode("ascii", "ignore").decode("ascii")
    return " ".join("".join(char if " " <= char <= "~" else " " for char in plain).split())


#: Text3D width probes, natural units: one entry per probe string, kept for
#: the session. Labels are ASCII (`_ascii_label`), so at most three probes per
#: printable character: a few hundred floats in all.
_TEXT_WIDTHS = {}


def _probe_width(text):
    """Drawn width of `text` in natural Text3D units, measured once."""
    if text not in _TEXT_WIDTHS:
        import pyvista as pv
        points = pv.Text3D(text, depth=0).points
        _TEXT_WIDTHS[text] = float(np.ptp(points[:, 0])) if len(points) else 0.0
    return _TEXT_WIDTHS[text]


def _text_width(line):
    """Drawn width of one line in natural Text3D units.

    vtkVectorText draws printable ASCII with fixed advances and no kerning,
    so a line's width is the sum of its characters' advances, measured once
    each between two «I» (the bearings cancel): exact against Text3D, without
    a mesh per candidate line (the wrapping tries hundreds; one Text3D each
    took 0.9 s on 44 names). Any other character is measured on the line.
    """
    line = line.strip()
    if len(line) < 2 or any(not (" " <= char <= "~") for char in line):
        return _probe_width(line) if line else 0.0
    bar, pair = _probe_width("I"), _probe_width("II")
    middle = sum(_probe_width("I" + char + "I") - pair for char in line[1:-1])
    return ((_probe_width(line[0] + "I") - bar) + middle
            + (_probe_width("I" + line[-1]) - bar) - (pair - 2 * bar))


def _label_tokens(label):
    """Break points of a pin name: after «/», before « (» and at spaces (kept in the pieces)."""
    pieces, current = [], ""
    for index, char in enumerate(label):
        if char == " " and current:
            pieces.append(current)
            current = char
            continue
        current += char
        if char == "/" and index + 1 < len(label):
            pieces.append(current)
            current = ""
    if current:
        pieces.append(current)
    return pieces


def _balanced_lines(pieces, count, width):
    """Join `pieces` into `count` lines (fewer when there are fewer pieces) with the narrowest widest line.

    @param pieces Break-point pieces of one name (`_label_tokens`).
    @param count Number of lines wanted.
    @param width Callable giving the drawn width of one line.
    @return (widest line width, lines), the lines stripped of edge spaces.
    """
    pieces = tuple(pieces)
    total = len(pieces)
    memo = {}

    def best(first, lines):
        key = (first, lines)
        if key not in memo:
            if lines == 1:
                line = "".join(pieces[first:]).strip()
                memo[key] = (width(line), (line,))
            else:
                choice = None
                for cut in range(first + 1, total - lines + 2):
                    line = "".join(pieces[first:cut]).strip()
                    rest = best(cut, lines - 1)
                    candidate = (max(width(line), rest[0]), (line,) + rest[1])
                    if choice is None or candidate[0] < choice[0]:
                        choice = candidate
                memo[key] = choice
        return memo[key]

    return best(0, max(1, min(count, total)))


_LINE_ADVANCE = []


def _line_advance():
    """Distance between two baselines of vtkVectorText, natural units (measured once)."""
    if not _LINE_ADVANCE:
        import pyvista as pv
        _LINE_ADVANCE.append(float(np.ptp(pv.Text3D("A\nA", depth=0).points[:, 1]))
                             - float(np.ptp(pv.Text3D("A", depth=0).points[:, 1])))
    return _LINE_ADVANCE[0]


def _block_mesh(lines, right=False):
    """One label block in natural units: its lines stacked, flush left or flush right.

    vtkVectorText aligns a multi-line string on the left only; each line is
    drawn alone and placed, so a block can be flush on the side of its own
    pin strip (review 2026-11-14, 6). Empty lines draw nothing.
    """
    import pyvista as pv
    from vtkmodules.vtkRenderingFreeType import vtkVectorText
    drawn = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        # The raw glyphs sit on their baseline (y = 0); Text3D would centre
        # each line on its own box, and a line without brackets or
        # descenders would then leave its baseline row.
        source = vtkVectorText()
        source.SetText(line)
        source.Update()
        mesh = pv.wrap(source.GetOutput()).copy()
        if not mesh.n_points:
            continue
        coords = mesh.points.copy()
        coords[:, 1] -= index * _line_advance()
        mesh.points = coords
        drawn.append(mesh)
    if not drawn:
        return pv.PolyData()
    edge = (max(float(mesh.points[:, 0].max()) for mesh in drawn) if right
            else min(float(mesh.points[:, 0].min()) for mesh in drawn))
    for mesh in drawn:
        coords = mesh.points.copy()
        coords[:, 0] += edge - (coords[:, 0].max() if right else coords[:, 0].min())
        mesh.points = coords
    return pv.merge(drawn, merge_points=False) if len(drawn) > 1 else drawn[0]


def _pin_label_geometry(points):
    """Reading frame of the pin labels: (along_x, across, across_axis, middle, gap, max_width).

    `max_width` is the room one label has across the board, mm: 42% of the
    distance between the outer anchors, less the gap to the strip.
    """
    span = np.ptp(points[:, :2], axis=0)
    along_x = span[0] >= span[1]
    across = span[1] if along_x else span[0]
    across_axis = 1 if along_x else 0
    middle = (points[:, across_axis].min() + points[:, across_axis].max()) / 2
    gap = min(.8, across * .08)
    return along_x, across, across_axis, middle, gap, max(1.0, across * .42 - gap)


def _pin_label_layout(points, labels):
    """Lines and the one shared scale of the pin labels.

    One glyph size for every label (user, 2026-11-14: «uniformiamo la
    dimensione delle scritte, badando che ci stiano»). Each name may wrap,
    at its own break points, onto balanced lines; for each number of lines
    the largest scale is the one at which the widest line fits the room
    across the board AND the block fits the room between neighbouring pins.
    The shared scale is the smallest of the names' best scales, so every
    label fits; each name then uses the fewest lines that reach it. Before,
    each label was shrunk alone, so long names became unreadable next to
    large short ones (0.13 against 0.65 mm on the ESP32 module).
    @note Fitting comes first: there is no legibility floor, because a floor
        would let labels overlap. One very tight pair of pins shrinks every
        label; the user can then read the names in the symbol or zoom in.

    @return dict: ``height`` (nominal glyph height, mm), ``fraction`` (shared
        scale, <= 1), ``scale`` (natural Text3D units -> mm), ``blocks``
        (lines of each label), ``texts`` (natural block meshes, flush left),
        ``max_width``, ``room`` and ``advance`` (mm).
    """
    import pyvista as pv
    height = _pin_label_height(points)
    max_width = _pin_label_geometry(points)[5]
    # Natural Text3D units -> mm, from the one reference height.
    unit = height / max(1e-9, float(np.ptp(pv.Text3D(_LABEL_REFERENCE, depth=0).points[:, 1])))
    # A block of n lines is (n - 1) line advances plus one glyph height along
    # the row (vtkVectorText advance measured, not assumed).
    advance = unit * _line_advance()
    room = _LABEL_ROW_FILL * _nearest_anchor_gap(points)

    def options(label):
        """(largest scale <= 1, lines) for 1, 2, ... lines, until one more line stops helping."""
        pieces = _label_tokens(label) or [label]
        found = []
        for count in range(1, min(_LABEL_MAX_LINES, len(pieces)) + 1):
            widest, lines = _balanced_lines(pieces, count, _text_width)
            by_width = min(1.0, max_width / (widest * unit)) if widest > 0 else 1.0
            by_height = min(1.0, room / ((len(lines) - 1) * advance + height))
            fit = min(by_width, by_height)
            if found and fit <= found[-1][0]:
                break
            found.append((fit, lines))
        return found

    choices = [options(_ascii_label(label)) for label in labels]
    shared = min((max(fit for fit, _lines in found) for found in choices), default=1.0)
    # Each name: the fewest lines that reach the shared scale.
    blocks = [next(lines for fit, lines in found if fit >= shared - 1e-9) for found in choices]
    texts = [_block_mesh(block) for block in blocks]
    # Final check on the real blocks, width AND height: the widths that chose
    # the breaks are a model (`_text_width`); the drawn block must fit.
    shown = [text for text in texts if text.n_points]
    drawn_width = max((float(np.ptp(text.points[:, 0])) for text in shown), default=0.0)
    drawn_height = max((float(np.ptp(text.points[:, 1])) for text in shown), default=0.0)
    if drawn_width > 0:
        shared = min(shared, max_width / (drawn_width * unit))
    if drawn_height > 0 and np.isfinite(room):
        shared = min(shared, room / (drawn_height * unit))
    return dict(height=height, fraction=shared, scale=unit * shared, blocks=blocks, texts=texts,
                max_width=max_width, room=room, advance=advance)


def _pin_text_mesh(points, labels):
    """View-only planar text, with one shared reading direction on the pin face.

    Sizes and lines come from `_pin_label_layout`: one glyph size for every
    label, each one fitting; a block is flush on the side of its own strip.
    """
    import pyvista as pv
    layout = _pin_label_layout(points, labels)
    along_x, across, across_axis, middle, gap, _max_width = _pin_label_geometry(points)
    # Text normal faces -Z, so names read correctly from the underside.
    horizontal = np.array([0., -1., 0.] if along_x else [1., 0., 0.])
    vertical = np.array([-1., 0., 0.] if along_x else [0., -1., 0.])
    scale = layout["scale"]
    pieces = []
    for point, block in zip(points, layout["blocks"]):
        inward = (1 if point[across_axis] < middle else -1) if across > 1e-6 else 0
        # Flush on the strip side: the text's right end points outward when
        # the reading direction runs from the middle towards this strip.
        text = _block_mesh(block, right=inward != 0 and horizontal[across_axis] * -inward > 0)
        if not text.n_points:
            # Nothing drawable (an empty name): no piece, never an empty mesh.
            continue
        coords = text.points.copy() * scale
        coords -= (coords.min(axis=0) + coords.max(axis=0)) / 2
        # Anchors already include an inward clearance. Bring the text 3 mm
        # closer to the strip without changing its size or reading direction.
        origin = point.copy()
        if inward:
            outward_adjustment = min(3.0, across * .225)
            origin[across_axis] += inward * (
                np.ptp(coords[:, 0]) / 2 + gap - outward_adjustment)
        text.points = (origin + coords[:, 0, None] * horizontal
                       + coords[:, 1, None] * vertical)
        pieces.append(text)
    if not pieces:
        return pv.PolyData()
    return pv.merge(pieces, merge_points=False)


def _spaced_label(label, vertices):
    """Keep legacy mesh labels away from the contact, without changing CAD."""
    point = np.asarray(label, dtype=float).copy()
    centre = (vertices.min(axis=0) + vertices.max(axis=0)) / 2
    direction = point[:2] - centre[:2]
    distance = np.linalg.norm(direction)
    if distance > 1e-6:
        point[:2] += 3.2 * direction / distance
    return point


#: Colours of the «copia formato» outlines (HANDOFF 158): the body whose
#: format was copied, and the bodies it was pasted on. The bodies keep their
#: own colours: a wire box around them says which is which without hiding
#: the colour the format carries.
from ..services.component_format import FORMAT_SOURCE_COLOR, FORMAT_TARGET_COLOR  # noqa: E402
#: Gap between a body and its outline, as a fraction of its largest extent,
#: with a floor so a tiny chip still shows a box and not a smear.
FORMAT_OUTLINE_GAP = 0.06
FORMAT_OUTLINE_MIN_GAP_MM = 0.2


# ── Footprint overlay (item 18): the footprint drawn flat under the model ──

#: Copper colour of a pad without a status, by its copper side
#: (`OverlayPad.side`): KiCad's default F.Cu, B.Cu and plated-hole colours,
#: grey for a pad without copper (a mechanical hole's mask opening).
OVERLAY_SIDE_COLORS = {"front": "#c83434", "back": "#4d7fc4", "both": "#e3b72e", "none": "#7f849c"}
#: Drilled holes: a dark disc on each face of the copper.
OVERLAY_HOLE_COLOR = "#11111b"
#: Courtyard strokes, KiCad's default F.CrtYd and B.CrtYd colours.
OVERLAY_COURTYARD_COLORS = {"F.CrtYd": "#ff26e2", "B.CrtYd": "#26e9ff"}
#: Pin-1 ring.
OVERLAY_PIN_ONE_COLOR = "#f9e2af"

#: Outline styles of a pad with a status. Every status differs from the
#: others by its SHAPE, not only by its colour (no legend, colour-blind
#: users): filled or hollow, and a solid, thick, dashed or double outline.
OUTLINE_SOLID = "solid"
OUTLINE_THICK = "thick"
OUTLINE_DASHED = "dashed"
OUTLINE_DOUBLE = "double"

#: How a pad is drawn by the status `cad3d.vendor_align.PinFit` gives it:
#: status -> (fill colour, None for a hollow pad; outline style; outline
#: colour). «ok» a terminal on the pad; «missing» no terminal (hollow: there
#: is nothing on the pad); «several» more than one terminal; «too_large» a
#: lead too large for its hole.
OVERLAY_STATUS_STYLES = {
    "ok": ("#40a02b", OUTLINE_SOLID, "#a6e3a1"),
    "missing": (None, OUTLINE_DASHED, "#f38ba8"),
    "several": ("#ea76cb", OUTLINE_DOUBLE, "#f5c2e7"),
    "too_large": ("#fe640b", OUTLINE_THICK, "#fab387"),
}
#: A status word the viewer does not know (the status is an opaque word of
#: the caller): the side colour, filled, with a dashed outline -- flagged,
#: never mistaken for «ok» or for no status at all. `None` fill = side colour.
_OVERLAY_UNKNOWN_STATUS_STYLE = (None, OUTLINE_DASHED, "#cdd6f4")

#: Line widths, px, of the overlay strokes.
_OVERLAY_LINE_PX = 2.0
_OVERLAY_THICK_LINE_PX = 5.0
_OVERLAY_PIN_ONE_LINE_PX = 3.0
#: Dashes drawn on every dashed outline, whatever its size: a 0.3 mm pad and
#: a 5 mm one both read as dashed.
_OVERLAY_DASHES = 8
#: Gap of the second outline of a «double» one, as a fraction of the pad's
#: smaller side.
_OVERLAY_DOUBLE_GAP = 0.18
#: Clearance of the pin-1 ring around its pad, as a fraction of the pad's
#: smaller side, and the ring's radius without a pad to measure.
_OVERLAY_PIN_ONE_GAP = 0.25
_OVERLAY_PIN_ONE_DEFAULT_RADIUS_MM = 0.5
_OVERLAY_PIN_ONE_SIDES = 48

#: Distance of the overlay below the MODEL frame's z = 0, mm: the copper is
#: drawn a hair on the host board's side of the plane the model sits on, so
#: a face of the model lying ON that plane (the bottom of a module's board,
#: the seat of a body, the foot of a lead) never fights it for the same
#: depth. HEURISTIC, declared: the floor is 10 um, far below anything the
#: user measures; the fraction of the model's extent keeps the separation
#: above the depth-buffer resolution when a large model is framed from far
#: (24-bit depth over a clipping range of a few model sizes). What would
#: make it superfluous: drawing the overlay in its own renderer layer.
_OVERLAY_LIFT_MIN_MM = 0.01
_OVERLAY_LIFT_OF_EXTENT = 2e-4


def _overlay_ring(points, flip_y, z) -> np.ndarray:
    """A 2D MODEL-frame polygon or polyline as world points (n x 3) on the plane `z`.

    `flip_y` -1 for a scene drawn in the footprint frame (Y down: the
    parametric preview), 1 for a scene in the MODEL frame.
    """
    array = np.asarray(points, dtype=float).reshape(-1, 2)
    return np.column_stack([array[:, 0], flip_y * array[:, 1], np.full(len(array), float(z))])


def _polygon_mesh(rings):
    """Filled polygons (each an n x 3 ring, not closed) as one triangulated mesh.

    Triangulated by VTK's ear clipping (`triangulate`): a concave custom-pad
    primitive is drawn as it is, not as its convex fan.
    """
    import pyvista as pv
    rings = [ring for ring in rings if len(ring) >= 3]
    if not rings:
        return None
    points = np.vstack(rings)
    faces, start = [], 0
    for ring in rings:
        faces.append([len(ring), *range(start, start + len(ring))])
        start += len(ring)
    return pv.PolyData(points, np.hstack(faces)).triangulate()


def _polyline_mesh(lines):
    """Polylines (each an n x 3 array of at least two points) as one line mesh."""
    import pyvista as pv
    lines = [line for line in lines if len(line) >= 2]
    if not lines:
        return None
    points = np.vstack(lines)
    cells, start = [], 0
    for line in lines:
        cells.append([len(line), *range(start, start + len(line))])
        start += len(line)
    return pv.PolyData(points, lines=np.hstack(cells))


def _closed(ring) -> np.ndarray:
    """The ring with its first point repeated at the end."""
    return np.vstack([ring, ring[:1]])


def _dash_segments(ring, count=_OVERLAY_DASHES) -> list:
    """`count` dashes along a closed ring, each half of its step: a dashed outline as geometry.

    Line stipple does not exist in VTK's OpenGL 3 pipeline; the dashes are
    pieces of the outline, sampled at its vertices so a corner stays sharp.
    """
    path = _closed(np.asarray(ring, dtype=float))
    steps = np.linalg.norm(np.diff(path, axis=0), axis=1)
    lengths = np.concatenate([[0.0], np.cumsum(steps)])
    total = float(lengths[-1])
    if total <= 0:
        return []
    step = total / count
    dashes = []
    for index in range(count):
        start, end = index * step, index * step + step / 2
        inside = lengths[(lengths > start) & (lengths < end)]
        stations = np.concatenate([[start], inside, [end]])
        dashes.append(np.column_stack([np.interp(stations, lengths, path[:, axis]) for axis in range(3)]))
    return dashes


def _grown_ring(ring, centre, gap) -> np.ndarray:
    """The ring scaled about `centre` (x, y) so its nearest vertex moves out by `gap`, mm."""
    ring = np.asarray(ring, dtype=float)
    offsets = ring[:, :2] - np.asarray(centre, dtype=float)[:2]
    nearest = float(np.min(np.linalg.norm(offsets, axis=1)))
    if nearest <= 0:
        return ring
    grown = ring.copy()
    grown[:, :2] = np.asarray(centre, dtype=float)[:2] + offsets * (1.0 + gap / nearest)
    return grown


def overlay_pad_style(pad) -> tuple:
    """@brief How the overlay draws one pad: fill colour, outline style, outline colour.

    @param pad `core.footprint_overlay.OverlayPad`.
    @return (fill colour or None for a hollow pad, outline style or None for
        no outline, outline colour or None). A pad without a status is
        filled with the colour of its copper side (`OVERLAY_SIDE_COLORS`) and
        has no outline; a pad with a status takes `OVERLAY_STATUS_STYLES`, an
        unknown status word the side colour with a dashed outline.
    """
    side_color = OVERLAY_SIDE_COLORS.get(pad.side, OVERLAY_SIDE_COLORS["none"])
    if pad.status is None:
        return side_color, None, None
    if pad.status in OVERLAY_STATUS_STYLES:
        return OVERLAY_STATUS_STYLES[pad.status]
    _fill, style, outline = _OVERLAY_UNKNOWN_STATUS_STYLE
    return side_color, style, outline


# ── Measure (item 16): two points on the model surface ─────────────────────

#: Largest distance, px on screen, between a picked point and a vertex of the
#: picked triangle for the measure to take the vertex instead (when snapping
#: is on). The steady-hand tolerance of a pointer, like `_CLICK_TOLERANCE_PX`,
#: not a size of any model.
_SNAP_TOLERANCE_PX = 8
_MEASURE_COLOR = "#89dceb"
_MEASURE_LINE_PX = 3.0
_MEASURE_POINT_PX = 10.0


class MeasurePoint(NamedTuple):
    """@brief One picked point of a measure.

    @note `point` is in the frame of the scene on screen (world, mm);
        `model_point` in the MODEL frame (mm, Y up), the same point for a
        generated model, Y mirrored for the parametric preview, which is
        drawn in the footprint frame. `key` is the part the point lies on
        (see `Preview3DVtk.part_keys`); `snapped` says it is a vertex of the
        mesh taken instead of the picked point.
    """
    key: object
    point: tuple
    model_point: tuple
    snapped: bool


#: Scene source of part states that belong to no scene yet (a fresh viewer, a
#: new scene owner): different from every real source, None included.
_NO_SCENE = object()

#: Sources of one scene owner whose part states are kept while ANOTHER source
#: is on screen, the oldest dropped first. An owner (one project) normally
#: has two sources -- its parametric preview and its generated model file --
#: and a third and fourth only after its model was published under another
#: path (a rename): 4 covers that with room, and the bound exists so that
#: sources never shown again do not pile up for as long as the owner lives.
#: A dropped source merely starts with everything shown, as a new one does.
_PARKED_STATE_SOURCES = 4

#: Rounding, in decimals of a millimetre, of the solid bounds that enter the
#: component signature: far below any real difference between two bodies and
#: above the float noise of two tessellations of the same solid.
_SIGNATURE_DECIMALS = 4


class Preview3DVtk(QtInteractor):
    """@brief Interactive 3D view: the real generated mesh or the parametric approximation."""

    component_requested = pyqtSignal(int)
    #: Steady left click on a component while «copia formato» (format painter)
    #: is on (`format_painter_active`): the component's row.
    component_clicked = pyqtSignal(int)
    #: Right press on a component: row index and global point where to open
    #: the menu. The view does not know what can be done on a component --
    #: the window builds the entries, since it has the table and the models.
    component_menu_requested = pyqtSignal(int, object)
    #: Request token of `prepare_mesh`: the scene of that file is ready, and
    #: `render_mesh` on it now only builds actors (no parsing, no normals).
    mesh_prepared = pyqtSignal(int)
    #: Request token of `prepare_mesh` and the error text: the file could not
    #: be read or holds nothing drawable. The scene on screen is untouched.
    mesh_prepare_failed = pyqtSignal(int, str)
    #: Internal: immediate answers of `prepare_mesh` (file already prepared
    #: or not inspectable) take the same queued path as the pool results, so
    #: the caller always hears back after `prepare_mesh` has returned.
    _mesh_answer = pyqtSignal(int, object, object, str)
    #: The projection changed: True for orthographic, False for perspective.
    projection_changed = pyqtSignal(bool)
    #: Visibility or opacity of some part changed -- by a call, or because
    #: the states were dropped: a re-render with other components, a named
    #: part that is gone, another scene owner (`set_scene_owner`) -- or
    #: because another scene, with other states, is on screen (another
    #: source, a cleared preview). A render path emits it LAST, on the
    #: complete scene (`_announce_part_states`), never while building it.
    part_states_changed = pyqtSignal()
    #: The two-point measure changed (item 16): the reading `measure()`
    #: returns -- one point picked, or both with distance and deltas -- or
    #: None when the measure was cleared (Escape, a third click on the
    #: background, another scene, another scene owner, the mode switched off).
    measure_changed = pyqtSignal(object)
    #: The measure mode was switched on or off -- by `set_measure_mode` or by
    #: the second Escape -- so the window keeps its toggle in step.
    measure_mode_changed = pyqtSignal(bool)

    #: Duration of the animated view change asked by the navigation cube, in
    #: ms; 0 or less jumps at once. 250 ms is the usual slicer/CAD feel.
    camera_animation_ms = 250
    #: Frame period of the animation (about 60 frames per second).
    CAMERA_FRAME_MS = 16

    def __init__(self, parent=None):
        """@brief Initialize the viewport and optional component picking.

        @param parent Optional Qt parent widget.
        """
        self._component_actors = {}
        #: Actors of every part of a component, by table row: the reverse of
        #: `_component_actors`, for the «copia formato» outlines (HANDOFF 158).
        self._row_actors = {}
        #: Outline actors of the «copia formato» mode now on screen.
        self._format_outlines = []
        # View tools. Scene side, rebuilt with every scene: actors, labels
        # and declared origin of each addressable part (`_part_key`), the
        # opacity each actor was drawn with, the actors now hidden, the actors
        # declared as the board and the model-frame Z of the board's top face
        # (None: no board).
        self._part_actors = {}
        self._part_labels = {}
        self._part_info = {}
        self._part_by_actor = {}
        self._base_opacity = {}
        self._hidden_actors = set()
        self._board_actors = []
        self._board_top_z = None
        # Identity of the mounted components of the scene: what each piece of
        # a row declared as its uid (None for a piece declaring none), and
        # the resulting row -> uid map, None when the scene does not identify
        # every component (`_scene_uids`).
        self._part_uid_claims = {}
        self._part_uids = None
        # Part key of the contact each pin label anchor belongs to, parallel
        # to `_pin_label_anchors` / `_mesh_anchors`.
        self._pin_label_keys = ()
        self._mesh_anchor_keys = ()
        # Parallel to them too: whether each contact's number is DECLARED
        # (`_PreparedScene.anchor_declared`; every pin of the parametric
        # preview, which the program built itself). The cross-probe uses
        # only those (`_terminal_keys`).
        self._pin_label_declared = ()
        self._mesh_anchor_declared = ()
        # Hidden contacts the pin labels on screen were built without.
        self._labels_hidden_keys = frozenset()
        #: Current «copia formato» request (source row, target rows), None
        #: when no highlight is active: the outlines are redrawn from it when
        #: a row is hidden or shown again.
        self._format_highlight = None
        # User side, kept across re-renders: the hidden/ghost state of each
        # part, the scene the states belong to -- its owner (`set_scene_owner`)
        # and source (resolved mesh path, None for the parametric preview) --
        # the signature of that scene's components (`_component_signature`),
        # that scene's row -> uid map (None when it identified no component:
        # see `_scene_built`), and the projection.
        self._part_states = {}
        self._scene_owner = None
        self._part_state_source = _NO_SCENE
        self._part_state_signature = None
        self._part_state_uids = None
        # States of the owner's OTHER sources, set aside while another
        # source is on screen: source -> (states, signature, uids), oldest
        # first, at most `_PARKED_STATE_SOURCES` (see `_scene_built`).
        self._parked_part_states = OrderedDict()
        # A scene build dropped or moved states: announced by the render
        # path once the scene is complete (`_announce_part_states`).
        self._part_states_dropped = False
        self._parallel_projection = False
        self._right_press = None
        #: «copia formato» (format painter) mode (user, 2026-09-27): a steady
        #: left click on a component emits `component_clicked`; when off, the
        #: click stays only the start of a rotation, as always.
        self.format_painter_active = False
        self._left_press = None
        self._menu_served = False
        # Scene shown and scenes already prepared, by identity key of the file.
        self._mesh_cache = OrderedDict()
        self._shown_mesh_key = None
        self._mesh_anchors = ()
        # Preparation off the GUI thread (`prepare_mesh`): number of the
        # latest request, jobs in flight (they keep their signals alive until
        # the answer is delivered), viewer closed.
        self._prepare_token = 0
        self._prepare_jobs = {}
        #: Preparations in flight by file identity: a second request for the
        #: same file waits for the running job instead of parsing it again.
        self._prepare_in_flight = {}
        #: File identity of the latest request (see prepare_mesh).
        self._latest_mesh_key = None
        #: Set by closeEvent. NOT pyvista's `_closed`: pyvistaqt's close()
        #: returns early when that flag is already set, and the render window
        #: would never be released (block D review, 131).
        self._viewer_closed = False
        # Camera animation (navigation cube).
        self._camera_animation = None
        self._camera_timer = None
        self._camera_clock = time.monotonic
        # Footprint overlay (item 18): the overlay data, kept across the
        # re-renders of the scene owner's scenes; whether it is shown (the
        # user's toggle, kept like the projection); its actors, by layer name,
        # rebuilt with every scene; whether the scene on screen is drawn in
        # the footprint frame (Y down: the parametric preview) rather than
        # the MODEL frame; the world Z of the copper plane drawn.
        self._footprint_overlay = None
        self._overlay_visible = True
        self._overlay_actors = {}
        self._scene_y_down = False
        self._overlay_plane_z = None
        # Measure (item 16): mode, vertex snapping, picked points
        # (`MeasurePoint`), their actors, and a measure dropped by a scene
        # build, announced when the scene is complete.
        self._measure_active = False
        self._measure_snap = False
        self._measure_points = []
        self._measure_actors = []
        self._measure_dropped = False
        # Cross-probe (item 17): the pin numbers another view selected, kept
        # across scenes (each scene draws them again), and the outline actors
        # of the scene on screen.
        self._probe_numbers = ()
        self._probe_outlines = []
        super().__init__(parent)
        self._camera_timer = QTimer(self)
        self._camera_timer.setInterval(self.CAMERA_FRAME_MS)
        self._camera_timer.timeout.connect(self._on_camera_tick)
        self._mesh_answer.connect(self._on_mesh_job_finished, Qt.ConnectionType.QueuedConnection)
        self.setToolTip('Doppio clic su un componente: scegli modello KiCad e ruota il modello.\n'
                        'Tasto destro: elimina, ruota o cambia il modello.')
        self._configure_component_picking()
        try:
            self._silence_vtk_char_keys()
        except (AttributeError, RuntimeError):
            pass  # No interactor: there are no key events to silence either.
        self.set_background(_BG_COLOR)
        self.show_pin_numbers = True
        try:
            # Three-point lighting: it gives relief to the dark parts, where
            # the single frontal light flattens everything.
            self.enable_lightkit()
        except Exception:  # noqa: BLE001 - default lighting
            pass
        self._label_actor = None
        # Navigation cube at the top right (in place of the row of «Vista»
        # (view) buttons). It is a convenience: if VTK lacks the annotation
        # module the view works anyway, it is rotated with the mouse.
        self.view_cube = None
        self._cube_press = False
        try:
            from .view_cube import ViewCube
            self.view_cube = ViewCube(self.ren_win, self.renderer)
            self.view_cube.layout(self.width(), self.height())
        except Exception:  # noqa: BLE001 - the cube is an accessory
            self.view_cube = None
        # The labels update also when the user rotates with the mouse, not
        # only when pressing the view buttons.
        try:
            self.iren.add_observer("EndInteractionEvent", self._on_interaction_end)
        except Exception:  # noqa: BLE001 - without an interactor the labels stay static
            pass

    def _on_interaction_end(self, *_args) -> None:
        self._update_label_visibility()

    # ── Keyboard: the toolkits' default bindings ────────────────────

    #: pyvista key bindings removed from this embedded view: «q» renders a
    #: screenshot and a depth image for a window that is not closing, «b»
    #: adds a left-press observer that leaves a point-picking state behind,
    #: «C» replaces the component picking with pyvista's cell selection,
    #: «plus»/«minus» thicken every line and point of the scene. None has a
    #: counterpart in the interface to undo it. The arrow keys (zoom) only
    #: move the camera and stay; «v» stays too, rebound to the viewer's own
    #: isometric view (see `reset_key_events`).
    _UNSAFE_PYVISTA_KEYS = ("q", "b", "C", "plus", "minus")

    def reset_key_events(self) -> None:
        """@brief pyvista override: its default key bindings, minus the unsafe ones.

        @note Called by pyvista while the interactor is set up, and by anyone
            resetting the bindings later: the unsafe keys never come back.
        @note «v» is rebound from pyvista's own isometric view to the one the
            navigation cube's home button gives (`animate_to_view("iso")`):
            framed with the margin, pin labels updated, and a running view
            animation replaced instead of overwriting it on its next frame.
        """
        super().reset_key_events()
        if self.iren is None:
            return
        for key in self._UNSAFE_PYVISTA_KEYS:
            self.iren.clear_events_for_key(key)
        self.iren.clear_events_for_key("v")
        self.add_key_event("v", self._isometric_key_pressed)

    def _isometric_key_pressed(self) -> None:
        """«v»: the home view of the navigation cube; nothing on a closed viewer."""
        if not self._is_closed():
            self.animate_to_view("iso")

    def is_closed(self) -> bool:
        """@brief Whether the viewer was closed (render window released): its view tools answer nothing from now on.

        @return True after `closeEvent` (ours or pyvista's close); False
            for an open viewer and for a stand-in built without __init__.
        @note Public for the window's body panel (review R3, L3): a closed
            viewer will show no scene again, so the panel closes instead
            of waiting for one.
        """
        return self._is_closed()

    def _is_closed(self) -> bool:
        """Whether the render window was released (ours or pyvista's close).

        Tolerant of a view built without __init__ (the stand-ins of the
        tests): a missing flag means «not closed».
        """
        return bool(getattr(self, "_viewer_closed", False) or getattr(self, "_closed", False))

    def _silence_vtk_char_keys(self) -> None:
        """Keep VTK's interactor style from acting on typed characters.

        The style answers CharEvent on its own, whatever pyvista binds: «w»
        and «s» switch every actor to wireframe or surface, «3» turns stereo
        rendering on, «e» and «q» end the interactor, «p» picks and draws a
        highlight box, «f» flies to the point under the cursor, «r» refits
        without the margin, «j»/«t»/«c»/«a» change the mouse mode. An
        observer with a priority above the style's aborts the event, so none
        of them runs; KeyPressEvent, which pyvista's bindings use, is untouched.
        """
        interactor = self.iren.interactor
        tags = []

        def swallow(_caller, _event):
            interactor.GetCommand(tags[0]).AbortFlagOn()

        tags.append(interactor.AddObserver("CharEvent", swallow, 10.0))

    def _configure_component_picking(self):
        # Actor callbacks identify all subparts without replacing shaders or
        # adding a highlighted mesh. Left-button camera rotation stays enabled.
        try:
            self.enable_mesh_picking(callback=self._component_picked, use_actor=True,
                                     left_clicking=False, show=False, show_message=False)
        except (AttributeError, RuntimeError, ImportError):
            pass  # Optional interaction must not prevent rendering a model.

    def _component_actor_at(self, x, y):
        """@brief Actor under a point already expressed in VTK display coordinates.

        @param x Display X, px.
        @param y Display Y, px (from the bottom).
        @return The picked actor; None over the background, and None on a
            closed viewer or one without renderer or render window.
        @note The single entry point of every pick (`part_at`, the row
            lookups of menu, click and double click). The closed-viewer
            guard must stay BEFORE the picker: `vtkPropPicker.Pick` on a
            released render window is a native access violation, which no
            `except` catches.
        """
        picker = Preview3DVtk._picked(self, lambda: Preview3DVtk._new_prop_picker(), x, y)
        if picker is None:
            return None
        try:
            return picker.GetActor()
        except (AttributeError, RuntimeError):
            return None

    def _picked(self, make_picker, x, y):
        """Run one pick at a display point: the picker after a hit, None otherwise.

        @param make_picker Callable returning a fresh VTK picker (looked up
            on the class at call time, so a test can replace it).
        @param x Display X, px.
        @param y Display Y, px (from the bottom).
        @note The ONE guarded pick of the viewer, shared by the part lookups
            (`_component_actor_at`) and the measure (`_surface_pick_at`):
            the closed-viewer test comes BEFORE the picker exists, since a
            pick on a released render window is a native access violation.
        """
        if Preview3DVtk._is_closed(self):
            return None
        try:
            renderer = self.renderer
            if renderer is None or self.ren_win is None:
                return None
            picker = make_picker()
            if not picker.Pick(x, y, 0, renderer):
                return None
            return picker
        except (AttributeError, RuntimeError, ImportError):
            return None

    @staticmethod
    def _new_prop_picker():
        """A fresh vtkPropPicker (one place, so a test can prove it is not reached)."""
        from vtkmodules.vtkRenderingCore import vtkPropPicker
        return vtkPropPicker()

    @staticmethod
    def _new_surface_picker():
        """A fresh vtkCellPicker for the measure: the picked point, its actor and triangle.

        One place, so a test injects its own answer and no real pick runs.
        A cell picker casts a ray against the geometry (no z-buffer read):
        it answers the same in every projection and skips actors that are
        not pickable or not visible, as the prop picker does.
        """
        from vtkmodules.vtkRenderingCore import vtkCellPicker
        picker = vtkCellPicker()
        picker.SetTolerance(0.0005)
        return picker

    def _component_row_at_widget_point(self, x, y):
        """@brief Table row under a point in Qt coordinates.

        @param x Logical widget X, px.
        @param y Logical widget Y, px (from the top).
        @return The component row index under the point, or None when no
            component actor is there.
        @note The Y axis must be flipped: Qt counts from the top, VTK from the
            bottom. The scale ratio is needed on high-density monitors, where
            Qt's logical pixels are not those of the framebuffer.
        """
        try:
            ratio = float(self.devicePixelRatioF())
        except (AttributeError, TypeError, ValueError):
            ratio = 1.0
        actor = self._component_actor_at(x * ratio, (self.height() - y) * ratio)
        if actor is None:
            return None
        address = actor.GetAddressAsString('')
        # A hidden part is not there for the mouse, whatever the picker says
        # (tolerant of a view built without __init__, as the picking tests).
        if address in (getattr(self, "_hidden_actors", None) or ()):
            return None
        return self._component_actors.get(address)

    def part_at(self, x, y):
        """@brief Identity of the visible part under a point in Qt coordinates.

        @param x Logical widget X, px.
        @param y Logical widget Y, px (from the top).
        @return The part key (see `part_keys`) of the nearest visible part
            under the point -- a component row, or the object name of a board
            slab, contact or silkscreen text -- or None over the background.
        @note Unlike the row lookup of the component menu, this also answers
            for parts that are no table row; a hidden part is never returned.
            None on a closed viewer.
        """
        try:
            ratio = float(self.devicePixelRatioF())
        except (AttributeError, TypeError, ValueError):
            ratio = 1.0
        actor = self._component_actor_at(x * ratio, (self.height() - y) * ratio)
        if actor is None:
            return None
        address = actor.GetAddressAsString('')
        if address in self._hidden_actors:
            return None
        return self._part_by_actor.get(address)

    def _request_component_menu(self, position, global_position) -> bool:
        """@brief Emit the menu request, if there is a component under the point.

        @param position Cursor position in widget coordinates (QPoint).
        @param global_position Cursor position in screen coordinates, where
            the menu is to be opened.
        @return True when the request was emitted, so the caller knows it has
                already served this click and does not serve it a second time.
        """
        index = self._component_row_at_widget_point(position.x(), position.y())
        if index is None:
            return False
        self._menu_served = True
        self.component_menu_requested.emit(index, global_position)
        return True

    # ── Navigation cube ─────────────────────────────────────────────

    def set_view_cube_labels(self, labels: dict) -> None:
        """@brief Translate the face labels of the navigation cube.

        @param labels Mapping view name (top, bottom, front, back, right, left) -> text.
        """
        if self.view_cube is not None:
            self.view_cube.set_labels(labels)
            self.render()

    def view_direction(self, direction) -> None:
        """@brief Look at the model from a direction (edge or corner of the cube), at once.

        @param direction Vector pointing from the model towards the camera.
        @note Stops a running camera animation: the last request wins.
        """
        self.stop_camera_animation()
        norm = float(np.linalg.norm(direction))
        if norm <= 0:
            return
        unit = np.asarray(direction, dtype=float) / norm
        focal = np.asarray(self.camera.focal_point, dtype=float)
        distance = float(np.linalg.norm(np.asarray(self.camera.position) - focal)) or 1.0
        # With the camera almost vertical, up cannot be Z.
        up = (0.0, 0.0, 1.0) if abs(unit[2]) < 0.99 else (0.0, 1.0, 0.0)
        self.camera_position = [tuple(focal + unit * distance), tuple(focal), up]
        self.fit_view()

    def _cube_clicked(self, target) -> None:
        """Apply what a click on the cube selected: home, a face or a diagonal."""
        from .view_cube import FIT, ROLL_CCW, ROLL_CW, view_for_direction
        if target == "home":
            self.animate_to_view("iso")
            return
        if target == FIT:
            self.stop_camera_animation()
            self.fit_view()
            return
        if target in (ROLL_CW, ROLL_CCW):
            self.roll_view(clockwise=target == ROLL_CW)
            return
        view = view_for_direction(target)
        if view is not None:
            self.animate_to_view(view)
        else:
            self.animate_to_direction(target)

    def roll_view(self, clockwise: bool) -> None:
        """@brief Turn the view by 90 degrees about the viewing axis, animated.

        @param clockwise True to turn the image clockwise on screen.
        @note The target view-up is computed once, at the click: the last
            animation frame applies that absolute value, so it never rolls a
            second time from a camera that is already turned.
        """
        from .view_cube import rolled_up
        camera = self.camera
        position, focal = tuple(camera.GetPosition()), tuple(camera.GetFocalPoint())
        target = rolled_up(position, focal, tuple(camera.GetViewUp()), clockwise)

        def apply():
            camera.SetPosition(*position)
            camera.SetFocalPoint(*focal)
            camera.SetViewUp(*target)
            self.renderer.ResetCameraClippingRange()
            self._update_label_visibility()
            self.render()
        self._animate_camera(apply)

    # ── Camera animation ─────────────────────────────────────

    def animate_to_view(self, view: str) -> None:
        """@brief Turn the camera smoothly to a standard view.

        @param view Name accepted by show_view (iso, top, bottom, front, ...).
        @note The last frame is show_view(view) itself, so the final camera
            is exactly the one the immediate call gives, framing included.
        """
        self._animate_camera(lambda: self.show_view(view))

    def animate_to_direction(self, direction) -> None:
        """@brief Turn the camera smoothly to look from a direction.

        @param direction Vector pointing from the model towards the camera.
        @note The last frame is view_direction(direction) itself.
        """
        self._animate_camera(lambda: self.view_direction(direction))

    def is_camera_animating(self) -> bool:
        """@brief Whether an animated view change is in progress.

        @return True between `_animate_camera` and the last frame (or a stop).
        """
        return self._camera_animation is not None

    def stop_camera_animation(self) -> None:
        """@brief Stop an animated view change where it is (no jump to its end).

        @note Safe on a half-built widget: clear() can run before __init__ ends.
        """
        timer = getattr(self, "_camera_timer", None)
        if timer is not None:
            timer.stop()
        self._camera_animation = None

    def _camera_pose(self):
        from .view_cube import CameraPose
        camera = self.camera
        return CameraPose(tuple(camera.GetPosition()), tuple(camera.GetFocalPoint()),
                          tuple(camera.GetViewUp()), float(camera.GetParallelScale()),
                          float(camera.GetViewAngle()))

    def _set_camera_pose(self, pose) -> None:
        camera = self.camera
        camera.SetFocalPoint(*pose.focal)
        camera.SetPosition(*pose.position)
        camera.SetViewUp(*pose.up)
        camera.SetParallelScale(pose.parallel_scale)
        camera.SetViewAngle(pose.view_angle)
        self.renderer.ResetCameraClippingRange()

    @contextmanager
    def _rendering_suppressed(self):
        """Batch scene or camera changes into one final render."""
        previous = self.suppress_rendering
        self.suppress_rendering = True
        try:
            yield
        finally:
            self.suppress_rendering = previous

    def _pose_after(self, apply):
        """Camera pose that `apply` would produce, without showing it.

        The camera, the "camera already set" flag and the pin label
        visibility are restored afterwards; nothing is rendered meanwhile.
        """
        from vtkmodules.vtkRenderingCore import vtkCamera
        saved = vtkCamera()
        saved.DeepCopy(self.camera)
        camera_set = self.renderer.camera_set
        labels = self._label_actor.GetVisibility() if self._label_actor is not None else None
        try:
            with self._rendering_suppressed():
                apply()
            return self._camera_pose()
        finally:
            self.camera.DeepCopy(saved)
            self.renderer.camera_set = camera_set
            if labels is not None:
                self._label_actor.SetVisibility(labels)

    def _animate_camera(self, apply) -> None:
        """Start (or restart, from the current camera) an animation towards `apply`'s view."""
        self.stop_camera_animation()
        duration = float(self.camera_animation_ms or 0) / 1000.0
        if duration <= 0 or self._camera_timer is None:
            apply()
            return
        start = self._camera_pose()
        end = self._pose_after(apply)
        if all(np.allclose(a, b, rtol=1e-9, atol=1e-9) for a, b in zip(start, end)):
            apply()  # already there: nothing to animate, only the final framing
            return
        self._camera_animation = (start, end, apply, self._camera_clock(), duration)
        self._camera_timer.start()

    def _on_camera_tick(self) -> None:
        """One animation frame; the last one applies the exact target view."""
        from .view_cube import ease_in_out, interpolate_pose
        animation = self._camera_animation
        if animation is None or getattr(self, "_viewer_closed", False):
            self.stop_camera_animation()
            return
        start, end, apply, started, duration = animation
        progress = (self._camera_clock() - started) / duration
        if progress >= 1.0:
            self.stop_camera_animation()
            apply()
            return
        self._set_camera_pose(interpolate_pose(start, end, ease_in_out(progress)))
        if self._label_actor is not None:
            self._label_actor.SetVisibility(self.show_pin_numbers and self._viewing_from_below())
        self.render()

    def _on_cube(self, event) -> bool:
        """True when a mouse event falls on the cube or on the house."""
        if self.view_cube is None:
            return False
        point = event.position()
        return self.view_cube.contains(point.x(), point.y())

    def resizeEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Keep the cube in the top-right corner at a fixed pixel size.

        @param event Qt resize event.
        """
        super().resizeEvent(event)
        if self.view_cube is not None:
            self.view_cube.layout(self.width(), self.height())

    def closeEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Stop the camera animation before the render window goes away.

        @param event Qt close event.
        @note Mesh preparations still running in the pool finish on their own;
            their results are dropped (`_on_mesh_job_finished`), never drawn
            on a finalized render window.
        @note From here on the view tools answer «nothing» (no part, no
            bounds, no pick) and change nothing on screen: see `_is_closed`.
        """
        self._viewer_closed = True
        self.stop_camera_animation()
        super().closeEvent(event)

    def wheelEvent(self, event):  # noqa: N802 - Qt signature
        """@brief A wheel zoom takes over the camera: stop a running view animation.

        @param event Qt wheel event, forwarded to VTK after the stop.
        """
        self.stop_camera_animation()
        super().wheelEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Pointing-hand cursor over the cube and its buttons, with their tooltip.

        @param event Qt mouse move event, forwarded to VTK afterwards.
        """
        from PyQt6.QtWidgets import QToolTip
        if self._on_cube(event):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            point = event.position()
            text = self.view_cube.tooltip_at(point.x(), point.y())
            if text:
                QToolTip.showText(event.globalPosition().toPoint(), text, self)
            else:
                QToolTip.hideText()
        else:
            if self.format_painter_active:
                self.setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.unsetCursor()
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def set_view_cube_tooltips(self, tooltips: dict) -> None:
        """@brief Translate the tooltips of the buttons next to the navigation cube.

        @param tooltips Mapping "home", "fit", "roll_cw", "roll_ccw" -> text.
        """
        if self.view_cube is not None:
            self.view_cube.set_tooltips(tooltips)

    def mouseDoubleClickEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Open the component under the cursor; on the cube, nothing more.

        @param event Qt mouse double-click event.
        @note Served here, from the Qt event, not by a VTK observer: the Qt
            interactor of VTK forwards a double click as a second
            LeftButtonPressEvent with repeat count 1 and never fires
            LeftButtonDoubleClickEvent (checked on VTK 9.7), so the observer
            used before was never called. Outside components the double click
            keeps its VTK meaning.
        """
        if self._on_cube(event):
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and getattr(self, "_measure_active", False):
            # Two quick clicks on one spot while measuring: the second press
            # arrives as a double click; it is a measure click like any other
            # (served on its release), never the component dialog.
            self._left_press = event.pos()
            super().mouseDoubleClickEvent(event)
            return
        if (event.button() == Qt.MouseButton.LeftButton and not self.format_painter_active
                and self._serve_double_click(event.position())):
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _serve_double_click(self, point) -> bool:
        """@brief Emit component_requested for the component under a Qt point.

        @param point Cursor position in widget coordinates (QPointF).
        @return True when a component was under the point and was requested.
        """
        index = self._component_row_at_widget_point(point.x(), point.y())
        if index is None:
            return False
        self.component_requested.emit(index)
        return True

    def mousePressEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Serve clicks on the cube; remember where a right press starts.

        @param event Qt mouse press event.
        @note A left click on the cube never reaches VTK: it would also start
            a camera rotation, and the view would turn under the cursor.
            Outside the cube's hit area (and in the empty corners of its
            square) the mouse keeps its usual meaning, and any press there
            stops a running view animation.
        """
        if event.button() == Qt.MouseButton.LeftButton and self._on_cube(event):
            point = event.position()
            target = self.view_cube.hit(point.x(), point.y())
            if target is not None:
                self._cube_press = True
                event.accept()
                self._cube_clicked(target)
                return
        # Any other gesture takes the camera in hand: the cube animation
        # must not keep moving it under the mouse.
        self.stop_camera_animation()
        if event.button() == Qt.MouseButton.RightButton:
            self._right_press = event.pos()
            self._menu_served = False
        if event.button() == Qt.MouseButton.LeftButton:
            # A steady left click means something in «copia formato» and in
            # the measure mode; otherwise the press is only a rotation.
            self._left_press = (event.pos() if self.format_painter_active
                                or getattr(self, "_measure_active", False) else None)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Open the menu on a still right click over a component.

        @param event Qt mouse release event.
        @note Qt synthesises `contextMenuEvent` from the system message, and
            over the native window VTK creates for itself it is not certain to
            arrive; the button release instead always passes through here,
            because VTK's Qt interactor is an ordinary QWidget that forwards
            it. The click is therefore served here, and `contextMenuEvent`
            remains for the keyboard menu key.
        @note VTK's right button is also the drag zoom: the menu opens only if
            the mouse did not move (within _CLICK_TOLERANCE_PX), otherwise a
            zoom was asked for and the menu would be a nuisance. A still left
            click emits `component_clicked` with the same tolerance.
        """
        if getattr(self, "_cube_press", False) and event.button() == Qt.MouseButton.LeftButton:
            # The click on the cube was already served on press: VTK did not
            # see the press and must not see the release either.
            self._cube_press = False
            event.accept()
            return
        left_start = getattr(self, "_left_press", None)
        self._left_press = None
        start = getattr(self, "_right_press", None)
        self._right_press = None
        super().mouseReleaseEvent(event)
        if (event.button() == Qt.MouseButton.LeftButton and left_start is not None
                and (event.pos() - left_start).manhattanLength() <= _CLICK_TOLERANCE_PX):
            # A steady click, not a rotation: the same tolerance as the menu.
            if getattr(self, "_measure_active", False):
                # The measure takes the click before «copia formato»: one
                # click, one meaning.
                self._measure_click(event.pos().x(), event.pos().y())
                return
            index = self._component_row_at_widget_point(event.pos().x(), event.pos().y())
            if index is not None:
                self.component_clicked.emit(index)
            return
        if event.button() != Qt.MouseButton.RightButton or start is None:
            return
        if (event.pos() - start).manhattanLength() > _CLICK_TOLERANCE_PX:
            return
        self._request_component_menu(event.pos(), event.globalPosition().toPoint())

    def contextMenuEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Alternative route to the menu (dedicated key, or platforms that
        deliver this event instead of the button release).

        @param event Qt context menu event; accepted when the menu was already
            served by the release or is served here, forwarded to VTK otherwise.
        """
        if getattr(self, "_menu_served", False):
            # The click was already served by the release: a second menu
            # for the same gesture would only be a duplicate.
            self._menu_served = False
            event.accept()
            return
        if self._request_component_menu(event.pos(), event.globalPos()):
            event.accept()
            return
        # Outside the components the right button stays VTK's.
        super().contextMenuEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt signature
        """@brief Escape in the measure mode: first clear the measure, then leave the mode.

        @param event Qt key event; accepted when the measure served it,
            forwarded to VTK otherwise (every other key, Escape outside the
            measure mode, a closed viewer).
        @note Two steps, as Escape in the Properties panel: a measure on
            screen is cleared (`measure_changed(None)`); with none, the mode
            is switched off (`measure_mode_changed(False)`).
        """
        if (event.key() == Qt.Key.Key_Escape and getattr(self, "_measure_active", False)
                and not self._is_closed()):
            if self._measure_points:
                self.clear_measure()
            else:
                self.set_measure_mode(False)
            event.accept()
            return
        super().keyPressEvent(event)

    def _component_picked(self, actor):
        if actor is None:
            return
        index = self._component_actors.get(actor.GetAddressAsString(''))
        if index is not None:
            self.component_requested.emit(index)

    def clear(self) -> None:
        """@brief Clear actors and invalidate component picking for the old mesh.

        @note Also forgets which mesh file is shown (is_showing becomes False)
            and stops a camera animation; the prepared-mesh cache is kept, so
            showing the same file again does not re-read it.
        """
        self._component_actors.clear()
        self._row_actors = {}
        # The scene side of the view tools goes with the actors; the user's
        # hidden/ghost states and the projection stay for the next scene.
        self._part_actors = {}
        self._part_labels = {}
        self._part_info = {}
        self._part_by_actor = {}
        self._base_opacity = {}
        self._hidden_actors = set()
        self._board_actors = []
        self._board_top_z = None
        self._part_uid_claims = {}
        self._part_uids = None
        # The outline actors go with every other actor of the old mesh, and
        # so does the request they were drawn from: the window highlights
        # again on the new scene.
        self._format_outlines = []
        self._format_highlight = None
        # The cross-probe outlines go with the actors; the probed numbers stay
        # and `_finish` draws them on the next scene (item 17).
        self._probe_outlines = []
        self._shown_mesh_key = None
        self._mesh_anchors = ()
        self._mesh_anchor_keys = ()
        self._mesh_anchor_declared = ()
        self.stop_camera_animation()
        self._pin_label_anchors = ()
        self._pin_label_keys = ()
        self._pin_label_declared = ()
        self._labels_hidden_keys = frozenset()
        self._label_actor = None
        # The footprint overlay's actors go with the scene; its data stays
        # and the render paths draw it again on the new scene (`_finish`).
        # `clear_preview` and another scene owner drop the data too.
        self._overlay_actors = {}
        self._overlay_plane_z = None
        self._scene_y_down = False
        # A measure belongs to the geometry it was picked on: another scene
        # drops it. Announced by the render path once the scene is complete
        # (`_announce_part_states`), never while it is being built.
        if getattr(self, "_measure_points", None):
            self._measure_dropped = True
        self._measure_points = []
        self._measure_actors = []
        super().clear()

    # -- «Copia formato»: which body was copied, which ones were pasted -----

    def highlight_format_rows(self, source_row, target_rows=()) -> int:
        """@brief Outline the copied body in yellow and the pasted ones in green.

        @param source_row Table row of the body whose format was copied, or
            None for none.
        @param target_rows Table rows the format was pasted on, in order.
        @return Number of outlines drawn; a row with no actor on screen (not
            in this mesh) or hidden (`set_part_visible`) draws nothing and is
            not an error.
        @note Replaces the outlines of the previous call: the set on screen is
            always exactly the current source and targets that are visible.
            Bodies keep their colours; the outline is a wire box slightly
            larger than the body (FORMAT_OUTLINE_GAP), so it reads around any
            colour, the magenta of a generic box included.
        @note The request is remembered until `clear_format_outlines` or the
            next scene: hiding a row removes its outline, showing it again
            draws it back.
        """
        import pyvista as pv
        target_rows = tuple(target_rows)
        self.clear_format_outlines(render=False)
        self._format_highlight = (source_row, target_rows)
        wanted = [(source_row, FORMAT_SOURCE_COLOR)] if source_row is not None else []
        wanted += [(row, FORMAT_TARGET_COLOR) for row in target_rows]
        # Tolerant of a view built without __init__ (the highlight tests).
        states = getattr(self, "_part_states", None) or {}
        drawn = 0
        for row, color in wanted:
            state = states.get(row) if type(row) is int else None
            if state and state["hidden"]:
                # A box around nothing: a hidden body has no outline.
                continue
            bounds = self._row_bounds(row)
            if bounds is None:
                continue
            x0, x1, y0, y1, z0, z1 = bounds
            gap = max(FORMAT_OUTLINE_MIN_GAP_MM,
                      FORMAT_OUTLINE_GAP * max(x1 - x0, y1 - y0, z1 - z0))
            box = pv.Box((x0 - gap, x1 + gap, y0 - gap, y1 + gap, z0 - gap, z1 + gap)).outline()
            actor = self.add_mesh(box, color=color, line_width=3, reset_camera=False,
                                  render=False, pickable=False)
            self._format_outlines.append(actor)
            drawn += 1
        self.render()
        return drawn

    def clear_format_outlines(self, render=True) -> None:
        """@brief Remove every «copia formato» outline; the bodies are untouched.

        @param render Repaint now; False when the caller repaints itself.
        @note Also ends the remembered highlight request: no outline comes
            back when a hidden row is shown again.
        """
        for actor in getattr(self, "_format_outlines", None) or []:
            self.remove_actor(actor, render=False)
        self._format_outlines = []
        self._format_highlight = None
        if render:
            self.render()

    def _row_bounds(self, row):
        """World bounds (x0, x1, y0, y1, z0, z1) of every part of ``row``, or None."""
        return _merged_bounds((getattr(self, "_row_actors", None) or {}).get(row))

    # -- Cross-probing (item 17): the terminals of the pins another view selected --

    def _terminal_keys(self) -> dict:
        """{pin number: [part keys]} of the contacts the scene DECLARES, from the pin label anchors.

        A contact is a part the preview file DECLARES as the terminal of a
        pin (its `pin` field, `_declared_pin_number`), or a pin the
        parametric preview built itself. A contact known by its «Pin<number>»
        object name only is left out: the labels may show that fallback, the
        cross-probe never highlights through it (review of W5b, probe 7: a
        «Pin001» FreeCAD made of a duplicate «Pin1» would be probed as «001»).
        A key that is a component row (int) is no terminal: a row stands for
        a whole body.
        """
        anchors = tuple(getattr(self, "_pin_label_anchors", ()) or ())
        keys = tuple(getattr(self, "_pin_label_keys", ()) or ())
        declared = tuple(getattr(self, "_pin_label_declared", ()) or ())
        parts = getattr(self, "_part_actors", None) or {}
        terminals = {}
        if not len(keys) == len(anchors) == len(declared):
            return terminals
        for anchor, key, is_declared in zip(anchors, keys, declared):
            if is_declared and type(key) is str and key in parts:
                terminals.setdefault(str(anchor[0]).strip(), []).append(key)
        return terminals

    def _outlined_terminal_keys(self, number, terminals=None) -> list:
        """The part keys of pin `number` that get a cross-probe outline: its declared terminals shown and with bounds.

        ONE predicate for the answer (`probe_answer`) and the drawing
        (`_draw_probe_outlines`), so a number is never called found while
        nothing of it is outlined (review R2 of 2026-11-19, M1).
        """
        if terminals is None:
            terminals = self._terminal_keys()
        states = getattr(self, "_part_states", None) or {}
        parts = getattr(self, "_part_actors", None) or {}
        return [key for key in terminals.get(number, ())
                if not (states.get(key) or {}).get("hidden") and _merged_bounds(parts.get(key)) is not None]

    def probe_answer(self, numbers) -> Optional[dict]:
        """@brief Which of these pin numbers the scene on screen outlines a terminal of; nothing is drawn.

        @param numbers Pin numbers (text, as end to end: «A1», «1»).
        @return {"found": [...], "hidden": [...], "missing": [...],
            "declared": bool}, numbers in the order given, each in exactly
            one list: `found` the numbers with at least one declared
            terminal outlined (shown); `hidden` those whose declared
            terminals WITH geometry are all hidden by the user
            (`set_part_visible`), so nothing of them is outlined; `missing`
            those with no declared terminal in the scene, or none with
            geometry. `declared` is False when the scene names
            no terminal at all (then every number is missing: nothing can be
            highlighted without inventing which contact is which). None when
            no scene is shown or the viewer is closed.
        @note CONTRACT CHANGED 2026-11-19 (review R2, M1): a number whose
            terminals are all hidden was listed in `found` though no outline
            was drawn, so the window said «terminals highlighted» for nothing
            on screen. It is now in `hidden`, never in `found`.
        @note CONTRACT CHANGED (review R3, L5): `hidden` is judged on the
            terminals that have geometry only. A number with one hidden
            terminal and a shown one without geometry was `missing`,
            though the user hid what could be outlined; `missing` is now
            kept for a number with no declared terminal having geometry.
        @note Pure data: callable while the tab is hidden, no render.
        """
        if self._is_closed() or not (getattr(self, "_part_actors", None) or {}):
            return None
        wanted = [str(number).strip() for number in numbers or () if str(number).strip()]
        terminals = self._terminal_keys()
        states = getattr(self, "_part_states", None) or {}
        parts = getattr(self, "_part_actors", None) or {}
        found, hidden, missing = [], [], []
        for number in wanted:
            if self._outlined_terminal_keys(number, terminals):
                found.append(number)
            elif any(_merged_bounds(parts.get(key)) is not None for key in terminals.get(number, ())):
                # Nothing outlined although a declared terminal has geometry:
                # every terminal that could be outlined is hidden by the user
                # (review R3, L5). Terminals without geometry never decide it.
                hidden.append(number)
            else:
                # No declared terminal, or none with any geometry to outline.
                missing.append(number)
        return {"found": found, "hidden": hidden, "missing": missing, "declared": bool(terminals)}

    def set_probe_pins(self, numbers) -> Optional[dict]:
        """@brief Outline the terminals of these pins because another view selected the pins or pads.

        @param numbers Pin numbers; empty or None removes the outlines.
        @return `probe_answer(numbers)`.
        @note A VIEW state: nothing of the scene, the part states or a file
            changes. The numbers are kept and drawn again on every scene
            this viewer builds (`_finish`), so a regenerated model shows the
            same probe. A hidden contact gets no outline (a number whose
            contacts are all hidden is answered in `hidden`, never in
            `found`); a number with no declared terminal gets none either
            (never a wrong contact).
        @note Review of W5b, probe 9: clearing a probe that draws nothing
            (no numbers, no outline) is a no-op without a render, and a
            hidden viewer (another tab on screen) never renders: the outlines
            are rebuilt without a frame and the widget's next paint, when it
            is shown, draws them.
        """
        wanted = tuple(str(number).strip() for number in numbers or () if str(number).strip())
        if not wanted and not getattr(self, "_probe_numbers", ()) and not getattr(self, "_probe_outlines", None):
            return None if self._is_closed() else self.probe_answer(())
        self._probe_numbers = wanted
        if self._is_closed():
            return None
        self._draw_probe_outlines()
        if self.isVisible():
            self.render()
        return self.probe_answer(self._probe_numbers)

    def probed_terminals(self) -> tuple:
        """@brief The pin numbers the viewer outlines (`set_probe_pins`).

        @return The numbers, in the order given.
        """
        return tuple(getattr(self, "_probe_numbers", ()) or ())

    def _draw_probe_outlines(self) -> int:
        """Replace the cross-probe outlines by one wire box per visible declared terminal of the probed pins; no render.

        @return Number of outlines drawn.
        """
        import pyvista as pv
        from .canvas_probe import CROSS_PROBE_COLOR
        for actor in getattr(self, "_probe_outlines", None) or []:
            self.remove_actor(actor, reset_camera=False, render=False)
        self._probe_outlines = []
        numbers = getattr(self, "_probe_numbers", ()) or ()
        if not numbers or self._is_closed():
            return 0
        terminals = self._terminal_keys()
        drawn = 0
        for number in numbers:
            # The same predicate as the answer: what is called found is what is drawn.
            for key in self._outlined_terminal_keys(number, terminals):
                x0, x1, y0, y1, z0, z1 = _merged_bounds(self._part_actors.get(key))
                gap = max(FORMAT_OUTLINE_MIN_GAP_MM, FORMAT_OUTLINE_GAP * max(x1 - x0, y1 - y0, z1 - z0))
                box = pv.Box((x0 - gap, x1 + gap, y0 - gap, y1 + gap, z0 - gap, z1 + gap)).outline()
                actor = self.add_mesh(box, color=CROSS_PROBE_COLOR, line_width=3, reset_camera=False,
                                      render=False, pickable=False)
                self._probe_outlines.append(actor)
                drawn += 1
        return drawn

    # -- View tools: projection, per-part visibility and opacity, sizes -----

    def is_parallel_projection(self) -> bool:
        """@brief Whether the view is orthographic.

        @return True for the orthographic (parallel) projection, False for the
            perspective one the viewer starts with.
        """
        return self._parallel_projection

    def set_parallel_projection(self, enabled: bool) -> None:
        """@brief Switch between the orthographic and the perspective projection.

        @param enabled True for orthographic, False for perspective.
        @note The model keeps its apparent size: what lies at the focal
            distance covers the same pixels before and after. Going to
            orthographic the parallel scale is taken from the camera distance
            and view angle; going back the camera is moved along its view axis
            to the distance that scale stands for (in orthographic a zoom
            changes the scale, not the distance).
        @note Going back after a deep orthographic zoom, that distance would
            put the camera inside the model, which the near plane then cuts
            open. The camera stops just outside the visible parts along the
            view axis and the view angle is narrowed for the remainder: the
            size at the focal plane and the view direction are preserved
            exactly, the view angle (the strength of the perspective) is not.
        @note The choice survives `clear_preview`, `render_mesh` and
            `render_params`: every new scene is framed in the chosen
            projection. A running view animation is brought to its end first,
            so the view that was asked for is the one that changes projection.
        @note Emits `projection_changed` only on an actual change. Does
            nothing on a closed viewer.
        """
        enabled = bool(enabled)
        if enabled == self._parallel_projection or self._is_closed():
            return
        animation = self._camera_animation
        self.stop_camera_animation()
        if animation is not None:
            # The requested view, not the frame the animation happened to be at.
            animation[2]()
        self._parallel_projection = enabled
        camera = self.camera
        half_angle = np.radians(float(camera.GetViewAngle())) / 2.0
        tangent = float(np.tan(half_angle))
        if enabled:
            camera.SetParallelScale(float(camera.GetDistance()) * tangent)
            camera.SetParallelProjection(True)
        else:
            focal = np.asarray(camera.GetFocalPoint(), dtype=float)
            offset = np.asarray(camera.GetPosition(), dtype=float) - focal
            length = float(np.linalg.norm(offset))
            scale = float(camera.GetParallelScale())
            if length > 0 and tangent > 0 and scale > 0:
                axis = offset / length
                distance = scale / tangent
                outside = self._distance_outside_model(focal, axis)
                if outside is not None and distance < outside:
                    distance = outside
                    camera.SetViewAngle(float(np.degrees(2.0 * np.arctan(scale / distance))))
                camera.SetPosition(*(focal + axis * distance))
            camera.SetParallelProjection(False)
        self.renderer.ResetCameraClippingRange()
        self.projection_changed.emit(enabled)
        self.render()

    def _distance_outside_model(self, focal, axis) -> Optional[float]:
        """Smallest camera distance from `focal` along `axis` that clears the visible parts.

        @param focal Focal point, model frame, mm.
        @param axis Unit vector from the focal point towards the camera.
        @return Distance, mm, at which the camera is in front of every
            visible part with room for the near clipping plane; None when
            nothing visible has bounds.
        @note The room is derived, not tuned: VTK never puts the near plane
            closer than `tolerance` times the far one, so a camera at a gap g
            in front of a model of depth D sees it whole when
            g >= tolerance * (g + D). The tolerance is the renderer's own
            (0 there means VTK's default, at most 0.01); the gap is doubled
            against rounding.
        """
        bounds = self._visible_bounds()
        if bounds is None:
            return None
        corners = np.array([[bounds[i], bounds[2 + j], bounds[4 + k]]
                            for i in (0, 1) for j in (0, 1) for k in (0, 1)], dtype=float)
        along = (corners - np.asarray(focal, dtype=float)) @ np.asarray(axis, dtype=float)
        nearest, depth = float(along.max()), float(along.max() - along.min())
        tolerance = float(self.renderer.GetNearClippingPlaneTolerance()) or 0.01
        return nearest + 2.0 * depth * tolerance / (1.0 - tolerance)

    def _visible_part_actors(self) -> list:
        """Actors of the parts now shown (hidden parts left out)."""
        hidden = getattr(self, "_hidden_actors", None) or ()
        return [actor for group in (getattr(self, "_part_actors", None) or {}).values()
                for actor in group if actor.GetAddressAsString('') not in hidden]

    def _visible_bounds(self):
        """World bounds of what the camera should frame, or None for nothing.

        The visible parts, the pin labels when shown (labels of hidden
        contacts are not built) and the footprint overlay when shown: the
        user asked to see it, and its pads and courtyard reach beyond the
        body. With every part hidden and the overlay shown, the overlay alone
        is framed. «Copia formato» outlines and the measure are decoration
        and never enlarge the frame. A scene with no addressable part (none
        registered) falls back to every visible prop of the renderer.
        """
        parts = getattr(self, "_part_actors", None)
        if not parts:
            bounds = self.renderer.ComputeVisiblePropBounds()
            # VTK's «no visible prop» answer is an inverted box.
            return tuple(bounds) if bounds[0] <= bounds[1] else None
        actors = self._visible_part_actors() + self._shown_overlay_actors()
        if not actors:
            return None
        label = self._label_actor
        if label is not None and label.GetVisibility():
            actors.append(label)
        return _merged_bounds(actors)

    def reset_camera(self, *args, **kwargs) -> None:
        """@brief pyvista override: frame what is visible, not every actor of the scene.

        @param args Positional arguments of pyvista's `reset_camera` (`render`, `bounds`).
        @param kwargs Keyword arguments of pyvista's `reset_camera`.
        @note Without explicit bounds the camera frames the visible parts
            (`set_part_visible`, `isolate_part`) with their pin labels;
            hidden parts, «copia formato» outlines and the measure do not
            count, the footprint overlay counts while it is shown
            (`_visible_bounds`). With every part hidden and no overlay shown
            there is nothing to frame and the camera stays where it is.
            Explicit bounds are passed through unchanged.
        """
        if self._is_closed():
            return
        if len(args) < 2 and kwargs.get("bounds") is None and self._part_actors:
            bounds = self._visible_bounds()
            if bounds is None:
                return
            kwargs["bounds"] = bounds
        super().reset_camera(*args, **kwargs)

    def _apply_projection(self) -> None:
        """Put the chosen projection back on the camera of a newly built scene."""
        self.camera.SetParallelProjection(bool(self._parallel_projection))

    def _register_part(self, key, label, actor, info=None, role=None) -> None:
        """Record one drawn actor under the part the view tools address it by.

        `key` None (a part with no row and no name) leaves the actor out: it
        is drawn, but cannot be hidden, ghosted or measured on its own.
        `role` `ROLE_BOARD` marks a slab of the board, whose top face is the
        height reference of `PartBounds`.
        """
        if role == ROLE_BOARD:
            self._board_actors.append(actor)
        if key is None:
            return
        address = actor.GetAddressAsString('')
        self._part_actors.setdefault(key, []).append(actor)
        self._part_labels.setdefault(key, set()).add(_COMPONENT_PIECE.sub("", label)
                                                     if isinstance(key, int) else label)
        self._part_by_actor[address] = key
        if isinstance(key, int):
            # Every piece of a row says who the row is (or says nothing):
            # `_scene_uids` accepts the row only when they all agree.
            self._part_uid_claims.setdefault(key, set()).add((info or {}).get("uid"))
        # The first piece that declares an origin speaks for the part; the
        # marking of a component declares none.
        if info and (key not in self._part_info or self._part_info[key].get("source") is None):
            self._part_info[key] = dict(info)
        # The opacity the scene gave the actor (the parametric body is drawn
        # translucent): a ghost value multiplies it and 1.0 restores it.
        self._base_opacity[address] = float(actor.GetProperty().GetOpacity())

    def _component_signature(self) -> tuple:
        """What the mounted components of the scene on screen are, as far as the viewer can tell.

        @return One entry per component row, in drawing order: the row, its
            object names and the bounds of each of its solids
            (`_SIGNATURE_DECIMALS`). Empty for a scene without components.
        @note FALLBACK, declared: used only for a scene whose components do
            not all declare a uid (`_scene_uids` None) -- a preview file
            written before `ComponentBox.uid` existed, or rows no uid was
            given to. There `source_row` is the index in the list and the
            object name starts with the payload index, so the viewer cannot
            follow ONE component through a deletion, an insertion or a
            re-analysis. It can only tell whether the components are, row by
            row and solid by solid, the ones the states were set on: this
            signature is that comparison, and nothing in it is read as an
            identity. Regenerating the model of a project whose rows have
            uids makes it superfluous.
        """
        signature = []
        for key, actors in self._part_actors.items():
            if type(key) is not int:
                continue
            solids = tuple(tuple(round(float(value), _SIGNATURE_DECIMALS)
                                 for value in actor.GetBounds()) for actor in actors)
            signature.append((key, tuple(sorted(self._part_labels.get(key, ()))), solids))
        return tuple(signature)

    def _scene_built(self, source) -> None:
        """Bind the user's part states to the scene whose actors were just added.

        @param source Resolved path of the mesh file shown, None for the
            parametric preview.
        @note Nothing is kept across another owner (`set_scene_owner`), and
            the states of one source never reach another source. They are
            kept PER SOURCE: when another source of the same owner comes on
            screen (the parametric preview drawn while the model is being
            regenerated, another model file) the states of the one that
            leaves are set aside, and taken up again when that source is
            shown next -- so an interlude neither consumes nor inherits
            them. At most `_PARKED_STATE_SOURCES` sources are set aside, the
            oldest dropped first. Within the same source there are two rules.
        @note Does not emit: a dropped or moved state is recorded and
            `part_states_changed` is emitted by the render path when the
            scene is complete (`_announce_part_states`), so no slot ever
            sees a half-built scene.
        @note BY IDENTITY, when every mounted component of this scene AND of
            the scene the states were set on declares a uid (`_scene_uids`):
            the state of a component follows its uid to the row that uid has
            now. A row deleted or inserted before it, a new size, position,
            name or model of the same uid leave its state on it; a uid that
            is gone drops its own state only; a new uid starts shown and
            opaque. The state of a named part (board slab, contact) stays
            while that name exists.
        @note ALL OR NOTHING, the fallback for scenes without uids (preview
            files written before the uid existed): the states are kept only
            when the components are unchanged (`_component_signature`); any
            change of them -- a row removed, inserted, replaced or rebuilt
            with another solid -- drops EVERY state, named parts included:
            without an identity the viewer cannot tell which states still
            belong where, and keeping some would leave a misleading picture
            (half an isolation). Also applied between a scene with uids and
            one without: the two cannot be matched row by row.
        """
        self._board_top_z = None
        bounds = _merged_bounds(self._board_actors)
        if bounds is not None:
            self._board_top_z = float(bounds[5])
        current = self._part_state_source
        if not (source is current or source == current):
            # Another source of the same owner: what belongs to the one that
            # leaves is set aside, what was set aside for this one comes back.
            self._park_part_states()
            (self._part_states, self._part_state_signature,
             self._part_state_uids) = self._parked_part_states.pop(source, ({}, None, None))
            self._part_state_source = source
        previous = self._part_states
        previous_uids = self._part_state_uids
        signature = self._component_signature()
        uids = self._part_uids = self._scene_uids()
        kept = {}
        if uids is not None and previous_uids is not None:
            rows = {uid: row for row, uid in uids.items()}
            for key, state in previous.items():
                if type(key) is int:
                    # The row this component has now, None when it is gone.
                    key = rows.get(previous_uids.get(key))
                if key is not None and key in self._part_actors:
                    kept[key] = state
        elif signature == self._part_state_signature:
            kept = {key: state for key, state in previous.items() if key in self._part_actors}
        self._part_states = kept
        self._part_state_signature = signature
        self._part_state_uids = uids
        for key in kept:
            self._apply_part_state(key)
        # Compared whole, not by count: a state that moved to another row is
        # a change for whoever lists the hidden rows.
        if kept != previous:
            self._part_states_dropped = True

    def _park_part_states(self) -> None:
        """Set the states of the bound source aside, for when that source is shown again.

        A source with no state leaves nothing behind (and loses what was set
        aside for it earlier: it has none now). The oldest sources beyond
        `_PARKED_STATE_SOURCES` are dropped.
        """
        source = self._part_state_source
        if source is _NO_SCENE:
            return
        parked = self._parked_part_states
        parked.pop(source, None)
        if self._part_states:
            parked[source] = (self._part_states, self._part_state_signature,
                              self._part_state_uids)
            while len(parked) > _PARKED_STATE_SOURCES:
                parked.popitem(last=False)

    def _exposed_part_states(self) -> dict:
        """The states the public readers report now: those of parts on screen.

        `hidden_parts`, `is_part_visible` and `part_opacity` answer from
        these; a state waiting for a scene (cleared preview) is not among
        them.
        """
        return {key: dict(state) for key, state in self._part_states.items()
                if key in self._part_actors}

    def _announce_part_states(self, before) -> None:
        """Emit `part_states_changed` once a render path has finished its scene.

        @param before `_exposed_part_states()` taken before the path touched
            the scene.
        @note Emitted when what the readers report differs from `before`
            (parts gone with their states, states back on a redrawn scene)
            or when the build dropped or moved a state (`_scene_built`).
            Called last by `render_mesh`, `render_params` and
            `clear_preview`: the slot finds the scene complete -- actors,
            labels, camera, `is_showing` -- never one being built.
        """
        dropped, self._part_states_dropped = self._part_states_dropped, False
        if dropped or self._exposed_part_states() != before:
            self.part_states_changed.emit()
        # A measure dropped with the old scene (`clear`), told on the
        # complete new one.
        if getattr(self, "_measure_dropped", False):
            self._measure_dropped = False
            self.measure_changed.emit(None)

    def _scene_uids(self) -> Optional[dict]:
        """The row -> uid map of the scene on screen, or None when it identifies nothing.

        @return A dict (empty for a scene without mounted components) when
            every component row declares exactly one uid, the same on all its
            pieces, and no two rows share one. None otherwise: one row
            without a uid, or an ambiguous one, and no state can be followed
            by identity (see `_scene_built`).
        """
        uids = {}
        for key in self._part_actors:
            if type(key) is not int:
                continue
            claims = self._part_uid_claims.get(key) or {None}
            uid = next(iter(claims)) if len(claims) == 1 else None
            if uid is None:
                return None
            uids[key] = uid
        if len(set(uids.values())) != len(uids):
            return None
        return uids

    def part_uid(self, key) -> Optional[str]:
        """@brief The stable identity of the mounted component at a row.

        @param key Part key (see `part_keys`); only an int row can have one.
        @return The uid the project gave the component (`ComponentBox.uid`),
            as the preview file declares it; None for a named part, an
            unknown key, a closed viewer and a scene that does not identify
            its components (`_scene_uids`: an older preview file).
        """
        if type(key) is not int or not self._known_key(key) or self._part_uids is None:
            return None
        return self._part_uids.get(key)

    def part_key_for_uid(self, uid) -> Optional[int]:
        """@brief The row a component identity has in the scene on screen.

        @param uid A component uid (see `part_uid`).
        @return The int part key of that component; None when `uid` is not a
            string, no component of the scene carries it, the scene does not
            identify its components, or the viewer is closed.
        """
        if not isinstance(uid, str) or self._is_closed() or self._part_uids is None:
            return None
        for key, known in self._part_uids.items():
            if known == uid:
                return key
        return None

    def set_scene_owner(self, token) -> None:
        """@brief Say whose model the following scenes are (one project, one component).

        @param token Any value compared with `==`; None is the owner of a
            fresh viewer. The same token changes nothing.
        @note A different token starts clean: every hidden and ghost state is
            forgotten, on screen and for the scenes to come, of EVERY source
            (the ones set aside while another was shown included). The
            viewer needs it because two parametric previews (no file behind
            them) of two projects look the same to it.
        @note CONTRACT for the window: call it whenever a project is opened,
            created or closed, with a token of that project (None when none
            is open), before rendering its first scene.
        @note Emits `part_states_changed` when states were dropped.
        @note The footprint overlay (`set_footprint_overlay`) and the measure
            belong to the owner too: both are dropped, the measure announced
            by `measure_changed(None)` when there was one. The measure MODE
            and the overlay's visibility toggle are the user's and stay.
        """
        if token == self._scene_owner:
            return
        self._scene_owner = token
        # `_forget_part_states` below also empties the sources set aside.
        self._part_state_source = _NO_SCENE
        self._part_state_signature = None
        self._part_state_uids = None
        self._forget_part_states()
        self._drop_footprint_overlay()
        self.clear_measure()

    def _forget_part_states(self) -> None:
        """Drop every stored state and bring the scene on screen, if any, back as drawn.

        Every source's: the states set aside for the owner's other sources
        go too, so nothing comes back hidden or ghosted later. Announced
        (`part_states_changed`) only when the bound source had a state.
        """
        self._parked_part_states.clear()
        keys = list(self._part_states)
        self._part_states = {}
        for key in keys:
            self._apply_part_state(key)
        self._part_states_done(bool(keys))

    def _change_part_state(self, key, **changes) -> bool:
        """Update the state of `key`; True when something actually changed."""
        current = self._part_states.get(key) or {"hidden": False, "opacity": 1.0}
        updated = {**current, **changes}
        if updated == current:
            return False
        if not updated["hidden"] and updated["opacity"] == 1.0:
            # Back to the default: no state to carry to the next scene.
            self._part_states.pop(key, None)
        else:
            self._part_states[key] = updated
        self._apply_part_state(key)
        return True

    def _apply_part_state(self, key) -> None:
        """Bring the actors of `key` in line with its state (none: shown, opaque).

        A key with no actor on screen, and a closed viewer, have nothing to
        bring in line: the state waits for the next scene.
        """
        if self._is_closed():
            return
        state = self._part_states.get(key)
        hidden = bool(state and state["hidden"])
        opacity = float(state["opacity"]) if state else 1.0
        for actor in self._part_actors.get(key, ()):
            address = actor.GetAddressAsString('')
            actor.SetVisibility(not hidden)
            # Not pickable either: the mouse reaches what lies behind.
            actor.SetPickable(not hidden)
            actor.GetProperty().SetOpacity(self._base_opacity.get(address, 1.0) * opacity)
            if hidden:
                self._hidden_actors.add(address)
            else:
                self._hidden_actors.discard(address)

    def _part_states_done(self, changed: bool) -> bool:
        """Announce and repaint a finished state change; returns `changed`.

        What is drawn about a part follows it before the repaint: the
        «copia formato» outline of a row and the pin label of a contact
        exist only while that part is visible.
        """
        if changed:
            if not self._is_closed():
                self._sync_part_decorations()
            self.part_states_changed.emit()
            if not self._is_closed():
                self.render()
        return changed

    def _sync_part_decorations(self) -> None:
        """Redraw outlines and pin labels for the parts now visible (no render)."""
        with self._rendering_suppressed():
            if self._format_highlight is not None:
                self.highlight_format_rows(*self._format_highlight)
            if self._hidden_label_keys() != self._labels_hidden_keys:
                self._rebuild_pin_labels()
            # A hidden contact has no cross-probe outline either (item 17).
            if getattr(self, "_probe_numbers", ()):
                self._draw_probe_outlines()

    def _known_key(self, key) -> bool:
        """Whether `key` addresses a part of the scene on screen.

        The one test every public entry applies. Only an int (a component
        row) or a str (an object name) is a key: `True`, `2.0` or a list
        would otherwise match row 1, row 2, or raise. Nothing is known on a
        closed viewer.
        """
        return (type(key) in (int, str) and not self._is_closed()
                and key in self._part_actors)

    def part_keys(self) -> tuple:
        """@brief Every part of the scene on screen that the view tools can address.

        @return Part keys in drawing order: an int is the table row of a
            mounted component (all its solids and its marking together), a str
            the object name of anything else -- board slab, contact
            («Pin<number>»), silkscreen text, the body of a single part.
            Empty on an empty scene and on a closed viewer.
        @note A str key is the part's identity: the name the program gave the
            object. An int key is NOT an identity: it is the component's
            index in the project's component list (`source_row` of the
            preview JSON), and removing or inserting a row renumbers the
            ones after it. The component's identity is its uid (`part_uid`,
            `part_key_for_uid`), which the states follow across a re-render;
            a scene whose file declares no uids keeps them only while every
            component is unchanged (see `set_part_visible`).
        """
        return () if self._is_closed() else tuple(self._part_actors)

    def is_part_visible(self, key) -> bool:
        """@brief Whether a part is shown.

        @param key Part key (see `part_keys`).
        @return False when the part is hidden or not in the scene on screen
            (an unknown key, an empty scene, a closed viewer).
        """
        if not self._known_key(key):
            return False
        state = self._part_states.get(key)
        return not (state and state["hidden"])

    def hidden_parts(self) -> tuple:
        """@brief The parts of the scene now hidden.

        @return Part keys, in drawing order; empty on an empty scene.
        """
        return tuple(key for key in self.part_keys() if not self.is_part_visible(key))

    def set_part_visible(self, key, visible: bool) -> bool:
        """@brief Hide a part or show it again.

        @param key Part key (see `part_keys`).
        @param visible False to hide, True to show.
        @return True when the part exists in the scene (whether or not its
            state changed), False for an unknown key -- anything that is not
            an int or a str included -- which changes nothing.
        @note A hidden part is neither drawn nor pickable: clicks, the
            component menu and `part_at` reach what lies behind it. Its
            «copia formato» outline and its pin label go with it and come
            back with it. Its opacity is kept for when it is shown again.
            The camera does not move; `fit_view` then frames what is visible.
        @note The state is kept across re-renders of the same model
            (regeneration, parameter edits of the parametric preview, a
            cleared preview drawn again). When the components declare their
            uid (`part_uid`) the state follows the component: it stays on it
            through a deleted or inserted row and through a new size,
            position or model, and is dropped only when that component is
            gone. FALLBACK for a preview file without uids: the states are
            kept only while the mounted components are unchanged -- same
            rows, same object names, same solids -- and when any of them
            changed ALL states are dropped, never moved to another part and
            never kept in part. The states belong to the SOURCE they were
            set on (one mesh file, or the parametric preview): another
            source of the same owner has its own, starts with everything
            shown, and showing it in between leaves these waiting for
            their source (`_scene_built`). Another scene owner
            (`set_scene_owner`) starts with everything shown.
        @note Emits `part_states_changed` on an actual change.
        """
        if not self._known_key(key):
            return False
        self._part_states_done(self._change_part_state(key, hidden=not visible))
        return True

    def isolate_part(self, key) -> bool:
        """@brief Show one part alone: every other part of the scene is hidden.

        @param key Part key (see `part_keys`).
        @return True when the part exists; False for an unknown key, which
            hides nothing.
        @note The isolated part is shown even when it was hidden; opacities
            are untouched. `show_all_parts` undoes it.
        """
        if not self._known_key(key):
            return False
        changed = False
        for other in self._part_actors:
            changed = self._change_part_state(other, hidden=other != key) or changed
        self._part_states_done(changed)
        return True

    def show_all_parts(self) -> None:
        """@brief Show every hidden part again; opacities are untouched.

        @note Also without a scene on screen (a cleared preview, a closed
            viewer): the hidden states waiting for the next scene are
            forgotten, so nothing comes back hidden.
        @note The same holds for the owner's OTHER sources (the model file
            while its parametric preview is on screen, and the reverse):
            their hidden states are forgotten too, their opacities kept.
            `part_states_changed` is emitted for a change of the scene's own
            states only.
        @note When no part was visible, the view is framed again on what is
            shown now (`fit_view`): a camera left where an empty view put it
            would otherwise show the parts from wherever it happened to be.
        """
        # No PART visible: a shown footprint overlay framed alone does not
        # count, the parts coming back must be framed.
        nothing_visible = (not self._is_closed() and bool(self._part_actors)
                           and not self._visible_part_actors())
        for source, (states, signature, uids) in list(self._parked_part_states.items()):
            # Same rule as `_change_part_state`: a state back to the default
            # is no state, and a source left with none is not kept.
            shown = {key: {**state, "hidden": False} for key, state in states.items()
                     if state["opacity"] != 1.0}
            if shown:
                self._parked_part_states[source] = (shown, signature, uids)
            else:
                del self._parked_part_states[source]
        changed = False
        for key in list(self._part_states):
            changed = self._change_part_state(key, hidden=False) or changed
        self._part_states_done(changed)
        if changed and nothing_visible and not self._is_closed():
            self.fit_view()

    def part_opacity(self, key) -> float:
        """@brief Opacity factor of a part.

        @param key Part key (see `part_keys`).
        @return Value in (0, 1]; 1.0 for a part drawn as the scene made it,
            and for a key that is not in the scene on screen.
        """
        state = self._part_states.get(key) if self._known_key(key) else None
        return float(state["opacity"]) if state else 1.0

    def set_part_opacity(self, key, opacity: float) -> bool:
        """@brief Draw a part translucent («ghost») or solid again.

        @param key Part key (see `part_keys`).
        @param opacity Factor in (0, 1]; 1.0 restores the part as drawn.
        @return True when the part exists in the scene, False for an unknown
            key, which changes nothing.
        @throws ValueError when `opacity` is not a finite number in (0, 1]
            (0 would be a hidden part that still takes the clicks: use
            `set_part_visible`).
        @note The factor multiplies the opacity the scene gave the part (the
            body of the parametric preview is itself translucent). A ghost
            part stays pickable. Kept across re-renders like the visibility.
        @note Emits `part_states_changed` on an actual change.
        """
        if isinstance(opacity, bool) or not isinstance(opacity, (int, float)):
            raise ValueError("opacity must be a number in (0, 1]")
        value = float(opacity)
        if not (np.isfinite(value) and 0.0 < value <= 1.0):
            raise ValueError("opacity must be a number in (0, 1]")
        if not self._known_key(key):
            return False
        self._part_states_done(self._change_part_state(key, opacity=value))
        return True

    def reset_part_states(self) -> None:
        """@brief Forget every hidden and ghost state: all parts shown as drawn.

        @note Also without a scene on screen (a cleared preview, a closed
            viewer): the states waiting for the next scene are forgotten.
        @note The states of the owner's other sources, set aside while
            another source was shown (`_scene_built`), are forgotten too:
            after a reset no scene of this owner comes back hidden or
            ghosted.
        @note Emits `part_states_changed` when the scene's own source had a
            state to forget.
        """
        self._forget_part_states()

    def _bounds_readout(self, bounds) -> Optional[PartBounds]:
        """Sizes and reference-relative height span of world bounds, or None."""
        if bounds is None:
            return None
        x0, x1, y0, y1, z0, z1 = (float(value) for value in bounds)
        board_top = self._board_top_z
        reference = 0.0 if board_top is None else float(board_top)
        return PartBounds(x1 - x0, y1 - y0, z1 - z0, z0 - reference, z1 - reference,
                          Z_REFERENCE_SEATING_PLANE if board_top is None
                          else Z_REFERENCE_BOARD_TOP, reference)

    def part_bounds(self, key) -> Optional[PartBounds]:
        """@brief Size of a part along X, Y, Z and its height span, in mm.

        @param key Part key (see `part_keys`).
        @return `PartBounds` of the axis-aligned box enclosing every solid of
            the part, in the model frame; None for a part not in the scene
            and on a closed viewer.
        @note Axis-aligned: for a component turned by an angle that is not a
            multiple of 90 degrees, X and Y are the extents of the turned body
            along the model axes, not its own length and width.
        @note `z_min_mm`/`z_max_mm` are measured from the board's top face
            when the model holds a board (the parts the preview file declares
            with the role «board»), from the model's Z=0 otherwise;
            `z_reference` says which. Hidden parts are measured like shown ones.
        """
        if not self._known_key(key):
            return None
        return self._bounds_readout(_merged_bounds(self._part_actors.get(key)))

    def model_bounds(self) -> Optional[PartBounds]:
        """@brief Overall envelope of the model on screen, in mm.

        @return `PartBounds` of the box enclosing every addressable part,
            hidden ones included, with the same height reference as
            `part_bounds`; None for an empty scene and on a closed viewer.
        @note Pin number labels and «copia formato» outlines are not parts
            and do not enlarge the envelope.
        """
        if self._is_closed():
            return None
        return self._bounds_readout(_merged_bounds(
            [actor for actors in self._part_actors.values() for actor in actors]))

    def part_provenance(self, key) -> Optional[dict]:
        """@brief Where the solid of a part comes from, as the viewer was told.

        @param key Part key (see `part_keys`).
        @return None for a part not in the scene and on a closed viewer;
            otherwise a dict with
            `source` -- «kicad_library» (a KiCad library model), «approximation»
            (a shape built from the measured envelope), «parametric_preview»
            (the approximate preview before generation) or None (board,
            contact, text) -- `model_path` (str or None),
            `model_import_failed` (bool), `model_import_error` (str or None),
            and three declarations of the project about a mounted component,
            each None when the preview file does not carry it (a file
            written before they existed, a part that is no component):
            `height_estimated` (bool: the project calls the component's
            height an estimate), `height_source` (str: the project's own
            keyword for where that height comes from) and `model_status`
            (str: the declared status of the library model match;
            «unresolved» is the magenta placeholder), plus `reconstructed`
            (bool: the shape is declared reconstructed from the photograph,
            drawn in the photo's colour and never magenta).
        @note `height_estimated` and `height_source` describe the height the
            PROJECT holds for the component. A solid whose `source` is
            «kicad_library» has the library model's own height, whatever the
            project's value is.
        @note None is «not told», never «measured» or «resolved».
        """
        if not self._known_key(key):
            return None
        info = self._part_info.get(key) or {}
        return {"source": info.get("source"), "model_path": info.get("model_path"),
                "model_import_failed": bool(info.get("model_import_failed")),
                "model_import_error": info.get("model_import_error"),
                "height_estimated": info.get("height_estimated"),
                "height_source": info.get("height_source"),
                "model_status": info.get("model_status"),
                "reconstructed": bool(info.get("reconstructed"))}

    def part_summary(self, key) -> Optional[dict]:
        """@brief Everything the viewer knows about one part, in one call (side panel of item 16).

        @param key Part key (see `part_keys`).
        @return None for a part not in the scene and on a closed viewer;
            otherwise a dict with `key`; `names` (sorted object names of
            its solids, component piece suffixes removed); `uid`
            (`part_uid`, None for a named part or an older file);
            `size_x_mm`, `size_y_mm`, `size_z_mm`, `z_min_mm`, `z_max_mm`,
            `z_reference`, `z_reference_mm` (`part_bounds`: heights from
            the board's top face when the model holds a board, from the
            seating plane otherwise); `visible` and `opacity` (the user's
            state of the part); `provenance` (`part_provenance`).
        @note Sizes are along the model axes (axis-aligned box): a body
            turned by an angle that is not a multiple of 90 degrees reports
            the extents of the turned body, see `part_bounds`.
        """
        if not self._known_key(key):
            return None
        bounds = self.part_bounds(key)
        summary = {"key": key, "names": tuple(sorted(self._part_labels.get(key, ()))),
                   "uid": self.part_uid(key), "visible": self.is_part_visible(key),
                   "opacity": self.part_opacity(key), "provenance": self.part_provenance(key)}
        summary.update({field: getattr(bounds, field) if bounds is not None else None
                        for field in PartBounds._fields})
        return summary

    # -- Footprint overlay (item 18): the footprint drawn under the model ----

    def set_footprint_overlay(self, overlay) -> None:
        """@brief Draw a footprint flat under the model, or remove it.

        @param overlay `core.footprint_overlay.FootprintOverlay` in the MODEL
            frame (mm, Y up, z = 0 the host board's top surface), or None to
            remove it. The window builds it with
            `overlay_from_footprint_text(text, model_offset)` or
            `overlay_from_package`, translated (`FootprintOverlay.translated`)
            only if the scene shows the model where KiCad places it -- this
            viewer shows the STEP file as it is, so unchanged.
        @throws TypeError when `overlay` is neither a FootprintOverlay nor None.
        @throws ValueError when its frame is not «model» or its version is
            not the one this viewer draws (`OVERLAY_VERSION`).
        @note FRAME. The copper is drawn on the MODEL frame's plane z = 0,
            a hair below it (`_OVERLAY_LIFT_MIN_MM`), in every scene kind:
            z = 0 is where KiCad puts the host board's top face, i.e. where
            the footprint's copper is. For a single part it is the seating
            plane; for a photo board (a module on its own PCB, slabs
            declared `ROLE_BOARD` from z = 0 to the board's thickness) it is
            the BOTTOM of the module's board, not its top face: the module's
            pads are under it. Seen from above the module's board covers
            them, as it does on a real host; ghost or hide the board
            (`set_part_opacity`, `set_part_visible`) to see them. The
            parametric preview is drawn in the footprint frame (Y down), so
            the overlay is mirrored in Y there to land on its pins.
        @note What is drawn: each pad's copper polygons filled with the
            colour of its side (`OVERLAY_SIDE_COLORS`) or of its status
            (`overlay_pad_style`, each status with its own outline shape),
            each drilled hole as a dark disc on both faces of the copper, the
            courtyard strokes, a ring around pin 1. Flat, unlit, never
            pickable.
        @note The overlay is no part: not in `part_keys`, `model_bounds`,
            `part_at`, «copia formato» or the part states. It IS framed by
            `fit_view` and the standard views while shown (its pads and
            courtyard reach beyond the body), alone when every part is
            hidden.
        @note Kept across every re-render of the scene owner's scenes (a
            regenerated model, the parametric preview); dropped by
            `clear_preview` and by another scene owner (`set_scene_owner`).
            Does nothing on a closed viewer.
        """
        from ..core.footprint_overlay import OVERLAY_VERSION, FootprintOverlay
        if overlay is not None:
            if not isinstance(overlay, FootprintOverlay):
                raise TypeError("overlay must be a FootprintOverlay or None")
            if overlay.frame != "model" or overlay.version != OVERLAY_VERSION:
                raise ValueError(f"overlay must be in the model frame, version {OVERLAY_VERSION}")
        if self._is_closed():
            return
        self._footprint_overlay = overlay
        self._draw_footprint_overlay()
        self.render()

    def footprint_overlay(self):
        """@brief The footprint overlay the viewer holds.

        @return The `FootprintOverlay` last set and not dropped since, None
            when there is none and on a closed viewer.
        """
        return None if self._is_closed() else self._footprint_overlay

    def set_footprint_overlay_visible(self, visible: bool) -> None:
        """@brief Show or hide the footprint overlay (the window's toggle).

        @param visible True to show it.
        @note The toggle is the user's: it stays across scenes, a cleared
            preview and another scene owner, and also applies to an overlay
            set later. The camera does not move. Nothing on a closed viewer.
        """
        visible = bool(visible)
        if self._is_closed() or visible == self._overlay_visible:
            return
        self._overlay_visible = visible
        for actor in self._overlay_actors.values():
            actor.SetVisibility(visible)
        self.render()

    def is_footprint_overlay_visible(self) -> bool:
        """@brief The overlay toggle.

        @return True when an overlay, now or set later, is shown; False when
            the user hid it, and on a closed viewer.
        """
        return bool(self._overlay_visible) and not self._is_closed()

    def _shown_overlay_actors(self) -> list:
        """The overlay's actors when the toggle shows them, else nothing (for the framing)."""
        if not getattr(self, "_overlay_visible", False):
            return []
        return list((getattr(self, "_overlay_actors", None) or {}).values())

    def _drop_footprint_overlay(self) -> None:
        """Forget the overlay and remove its actors (another scene owner)."""
        self._footprint_overlay = None
        if self._overlay_actors and not self._is_closed():
            self._remove_overlay_actors()
            self.render()
        self._overlay_actors = {}

    def _remove_overlay_actors(self) -> None:
        """Take the overlay's actors off the renderer (no render)."""
        for actor in self._overlay_actors.values():
            self.remove_actor(actor, reset_camera=False, render=False)
        self._overlay_actors = {}
        self._overlay_plane_z = None

    def _overlay_lift(self, overlay) -> float:
        """Distance, mm, of the overlay below z = 0 for this scene (`_OVERLAY_LIFT_MIN_MM`)."""
        extent = 0.0
        bounds = _merged_bounds([actor for group in self._part_actors.values() for actor in group])
        if bounds is not None:
            extent = max(bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4])
        points = [point for pad in overlay.pads for outline in pad.outlines for point in outline]
        points += [point for line in overlay.courtyard for point in line.points]
        if points:
            spread = np.ptp(np.asarray(points, dtype=float), axis=0)
            extent = max(extent, float(spread.max()))
        return max(_OVERLAY_LIFT_MIN_MM, _OVERLAY_LIFT_OF_EXTENT * extent)

    def _draw_footprint_overlay(self) -> None:
        """Build the overlay's actors for the scene on screen, replacing the old ones (no render).

        Merged by colour and style, so a footprint of hundreds of pads adds a
        handful of actors, not hundreds.
        """
        if self._is_closed():
            return
        self._remove_overlay_actors()
        overlay = self._footprint_overlay
        if overlay is None:
            return
        flip = -1.0 if self._scene_y_down else 1.0
        lift = self._overlay_lift(overlay)
        copper_z = -lift
        self._overlay_plane_z = copper_z
        fills, outlines, above, below = {}, {}, [], []
        for pad in overlay.pads:
            fill, style, outline_color = overlay_pad_style(pad)
            rings = [_overlay_ring(outline, flip, copper_z) for outline in pad.outlines]
            if fill is not None:
                fills.setdefault(fill, []).extend(rings)
            if style is not None:
                lines = outlines.setdefault((style, outline_color), [])
                for ring in rings:
                    if style == OUTLINE_DASHED:
                        lines.extend(_dash_segments(ring))
                        continue
                    lines.append(_closed(ring))
                    if style == OUTLINE_DOUBLE:
                        centre = (pad.copper_centre[0], flip * pad.copper_centre[1])
                        lines.append(_closed(_grown_ring(ring, centre,
                                                         _OVERLAY_DOUBLE_GAP * min(pad.size))))
            if pad.hole is not None:
                # One disc on each face of the copper: whichever side the
                # camera is on, the hole is in front of its pad.
                above.append(_overlay_ring(pad.hole.outline, flip, copper_z + lift / 2))
                below.append(_overlay_ring(pad.hole.outline, flip, copper_z - lift / 2))
        for color, rings in fills.items():
            self._add_overlay_actor(f"pads:{color}", _polygon_mesh(rings), color)
        for (style, color), lines in outlines.items():
            width = _OVERLAY_THICK_LINE_PX if style == OUTLINE_THICK else _OVERLAY_LINE_PX
            self._add_overlay_actor(f"outline:{style}:{color}", _polyline_mesh(lines), color, width)
        self._add_overlay_actor("holes:above", _polygon_mesh(above), OVERLAY_HOLE_COLOR)
        self._add_overlay_actor("holes:below", _polygon_mesh(below), OVERLAY_HOLE_COLOR)
        courtyard = {}
        for line in overlay.courtyard:
            courtyard.setdefault(line.layer, []).append(_overlay_ring(line.points, flip, copper_z))
        for layer, lines in courtyard.items():
            self._add_overlay_actor(f"courtyard:{layer}", _polyline_mesh(lines),
                                    OVERLAY_COURTYARD_COLORS.get(layer, OVERLAY_COURTYARD_COLORS["F.CrtYd"]),
                                    _OVERLAY_LINE_PX)
        ring = self._pin_one_ring(overlay, flip, copper_z)
        if ring is not None:
            self._add_overlay_actor("pin_one", _polyline_mesh([_closed(ring)]), OVERLAY_PIN_ONE_COLOR,
                                    _OVERLAY_PIN_ONE_LINE_PX)

    @staticmethod
    def _pin_one_ring(overlay, flip, z):
        """World points of the ring around pin 1 (circumscribing its pad), or None without a pin 1."""
        marker = overlay.pin_one
        if marker is None:
            return None
        pad = next((pad for pad in overlay.pads if pad.number == marker.number
                    and tuple(pad.copper_centre) == tuple(marker.centre)), None)
        radius = _OVERLAY_PIN_ONE_DEFAULT_RADIUS_MM
        if pad is not None:
            radius = 0.5 * float(np.hypot(*pad.size)) + _OVERLAY_PIN_ONE_GAP * min(pad.size)
        angles = np.linspace(0.0, 2.0 * np.pi, _OVERLAY_PIN_ONE_SIDES, endpoint=False)
        circle = np.column_stack([marker.centre[0] + radius * np.cos(angles),
                                  marker.centre[1] + radius * np.sin(angles)])
        return _overlay_ring(circle, flip, z)

    def _add_overlay_actor(self, name, mesh, color, line_width=None) -> None:
        """Add one overlay layer: flat, unlit, never pickable, shown by the toggle (no render)."""
        if mesh is None or not mesh.n_points:
            return
        options = dict(color=color, lighting=False, pickable=False, reset_camera=False, render=False)
        if line_width is not None:
            options["line_width"] = line_width
        actor = self.add_mesh(mesh, **options)
        actor.SetPickable(False)
        actor.SetVisibility(bool(self._overlay_visible))
        self._overlay_actors[name] = actor

    # -- Measure (item 16): two points on the model surface ------------------

    def set_measure_mode(self, enabled: bool) -> None:
        """@brief Switch the two-point measure on or off.

        @param enabled True: a steady left click on a visible part picks a
            point (`measure_changed`); a left drag still turns the view.
        @note Two clicks make a measure: the 3D line between the points,
            their markers, and a label with the distance and ΔX/ΔY/ΔZ in mm.
            A third click starts a new measure from its point (on the
            background it only clears). Escape clears the measure, a second
            Escape leaves the mode (`keyPressEvent`).
        @note While on, the steady left click is the measure's, not
            «copia formato»'s, and a double click opens no component.
        @note Switching off clears the measure. Emits
            `measure_mode_changed` on an actual change. The mode is the
            user's: it stays across scenes. Nothing on a closed viewer.
        """
        enabled = bool(enabled)
        if self._is_closed() or enabled == self._measure_active:
            return
        self._measure_active = enabled
        if not enabled:
            self.clear_measure()
        self.measure_mode_changed.emit(enabled)

    def is_measure_mode(self) -> bool:
        """@brief Whether the measure mode is on.

        @return True while clicks pick measure points; False on a closed viewer.
        """
        return bool(self._measure_active) and not self._is_closed()

    def set_measure_snap(self, enabled: bool) -> None:
        """@brief Take the nearest mesh vertex instead of the picked point, when close enough.

        @param enabled True to snap: a pick within `_SNAP_TOLERANCE_PX` on
            screen of a vertex of the picked triangle measures from that
            vertex (a corner, the end of a lead). Off by default.
        @note Applies to the points picked from now on.
        """
        self._measure_snap = bool(enabled)

    def is_measure_snap(self) -> bool:
        """@brief Whether measure points snap to mesh vertices.

        @return The snapping toggle.
        """
        return bool(self._measure_snap)

    def measure(self) -> Optional[dict]:
        """@brief The measure on screen, as numbers.

        @return None without a picked point and on a closed viewer;
            otherwise a dict with `points` (one or two (x, y, z) in the MODEL
            frame, mm, Y up), `parts` (the part key under each point),
            `snapped` (bool per point), `heights_mm` (z of each point above
            `z_reference_mm`), `z_reference` and `z_reference_mm` (as
            `part_bounds`: the board's top face or the seating plane),
            `complete` (two points), and `distance_mm`, `dx_mm`, `dy_mm`,
            `dz_mm` (second point minus first; None until complete);
            per point `estimated` (True: the part under it has dimensions
            the project calls estimates, `point_estimated`; False: declared
            not; None: not told) and `sources` (`part_provenance` source of
            that part, or None); `estimated_any` True when one point lies
            on an estimated part: the numbers are then estimates, not
            measurements, and the label on screen says «≈ ... stimato».
        """
        if self._is_closed() or not self._measure_points:
            return None
        return self._measure_reading()

    def point_estimated(self, key) -> Optional[bool]:
        """@brief Whether a measure point on part `key` lies on a solid whose dimensions are estimates.

        @param key Part key (see `part_keys`).
        @return True when the project declares the part's height an estimate
            (`height_estimated`) and its solid is not a KiCad library model
            (which has the library's own dimensions, `part_provenance`);
            False when the project declares it measured, or the solid is a
            library model; None when nothing is told (a board, a contact, a
            file written before the declaration, the parametric preview).
        @note None is «not told», never «measured»: only True marks a
            reading as an estimate.
        """
        info = self._part_info.get(key) or {}
        if info.get("source") == "kicad_library":
            return False
        estimated = info.get("height_estimated")
        return estimated if isinstance(estimated, bool) else None

    def refresh_measure_label(self) -> None:
        """@brief Compose the measure's label again (a language change), keeping the points.

        @note The label's «stimato» is translated when it is drawn: the
            window calls this after a language change, as it re-composes
            its own status line. Nothing happens on a closed viewer or
            without a complete measure.
        """
        if self._is_closed() or len(self._measure_points) < 2:
            return
        self._redraw_measure()
        self.render()

    def clear_measure(self) -> None:
        """@brief Remove the measure; the mode stays as it is.

        @note Emits `measure_changed(None)` when there was a measure. On a
            closed viewer the points are forgotten silently.
        """
        had = bool(self._measure_points)
        self._measure_points = []
        if self._is_closed():
            self._measure_actors = []
            return
        if self._measure_actors:
            self._remove_measure_actors()
            self.render()
        if had:
            self.measure_changed.emit(None)

    def _measure_reading(self) -> dict:
        """The `measure()` dict of the picked points."""
        points = self._measure_points
        board_top = self._board_top_z
        reference = 0.0 if board_top is None else float(board_top)
        model = [np.asarray(point.model_point, dtype=float) for point in points]
        reading = {
            "points": tuple(point.model_point for point in points),
            "parts": tuple(point.key for point in points),
            "snapped": tuple(point.snapped for point in points),
            "heights_mm": tuple(float(point[2]) - reference for point in model),
            "z_reference": Z_REFERENCE_SEATING_PLANE if board_top is None else Z_REFERENCE_BOARD_TOP,
            "z_reference_mm": reference,
            "complete": len(points) == 2,
            "distance_mm": None, "dx_mm": None, "dy_mm": None, "dz_mm": None,
        }
        # What each point lies on: an estimated solid makes the whole
        # reading an estimate (a distance is as good as its worse end).
        estimated = tuple(self.point_estimated(point.key) for point in points)
        reading["estimated"] = estimated
        reading["sources"] = tuple((self._part_info.get(point.key) or {}).get("source") for point in points)
        reading["estimated_any"] = any(flag is True for flag in estimated)
        if len(points) == 2:
            delta = model[1] - model[0]
            reading.update(distance_mm=float(np.linalg.norm(delta)), dx_mm=float(delta[0]),
                           dy_mm=float(delta[1]), dz_mm=float(delta[2]))
        return reading

    def _measure_click(self, x, y) -> bool:
        """Serve one steady left click of the measure mode at a Qt point.

        @param x Logical widget X, px.
        @param y Logical widget Y, px (from the top).
        @return True when the measure changed (a point added, or a complete
            measure cleared by a third click).
        """
        if self._is_closed() or not self._measure_active:
            return False
        pick = self._surface_pick_at(x, y)
        if len(self._measure_points) >= 2:
            # Third click: the measure on screen gives way to a new one.
            self._measure_points = []
            if pick is None:
                self._redraw_measure()
                self.render()
                self.measure_changed.emit(None)
                return True
        if pick is None:
            return False
        self._measure_points.append(pick)
        self._redraw_measure()
        self.render()
        self.measure_changed.emit(self._measure_reading())
        return True

    def _surface_pick_at(self, x, y) -> Optional[MeasurePoint]:
        """The point of a visible part under a Qt point, or None.

        Through the viewer's one guarded pick (`_picked`). Only a scene part
        answers: the overlay, outlines, labels and the measure itself are
        not pickable, and a hidden part is refused even if a picker returned
        it. A ghost part is picked like a solid one.
        """
        try:
            ratio = float(self.devicePixelRatioF())
        except (AttributeError, TypeError, ValueError):
            ratio = 1.0
        picker = self._picked(lambda: Preview3DVtk._new_surface_picker(),
                              x * ratio, (self.height() - y) * ratio)
        if picker is None:
            return None
        try:
            actor = picker.GetActor()
            if actor is None:
                return None
            address = actor.GetAddressAsString('')
            point = np.asarray(picker.GetPickPosition(), dtype=float)[:3]
            cell = int(picker.GetCellId())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None
        key = self._part_by_actor.get(address)
        if key is None or address in self._hidden_actors or not np.all(np.isfinite(point)):
            return None
        snapped = False
        if self._measure_snap:
            vertex = self._snap_vertex(actor, cell, point, ratio)
            if vertex is not None:
                point, snapped = vertex, True
        world = tuple(float(value) for value in point)
        flip = -1.0 if self._scene_y_down else 1.0
        model = (world[0], flip * world[1] + 0.0, world[2])
        return MeasurePoint(key, world, model, snapped)

    def _snap_vertex(self, actor, cell, point, ratio):
        """The vertex of the picked triangle nearest on screen to `point`, if within `_SNAP_TOLERANCE_PX`."""
        if cell < 0:
            return None
        try:
            data = actor.GetMapper().GetInput()
            ids = data.GetCell(cell).GetPointIds()
            matrix = actor.GetMatrix()
            vertices = []
            for index in range(ids.GetNumberOfIds()):
                local = data.GetPoint(ids.GetId(index))
                vertices.append(np.asarray(matrix.MultiplyPoint((*local, 1.0))[:3], dtype=float))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None
        if not vertices:
            return None
        picked = self._display_point(point)
        if picked is None:
            return None
        best, best_distance = None, None
        for vertex in vertices:
            shown = self._display_point(vertex)
            if shown is None:
                continue
            distance = float(np.linalg.norm(shown - picked))
            if best_distance is None or distance < best_distance:
                best, best_distance = vertex, distance
        if best is None or best_distance > _SNAP_TOLERANCE_PX * ratio:
            return None
        return best

    def _display_point(self, world):
        """Display coordinates, px, of a world point with the current camera; None when unavailable."""
        try:
            renderer = self.renderer
            renderer.SetWorldPoint(float(world[0]), float(world[1]), float(world[2]), 1.0)
            renderer.WorldToDisplay()
            return np.asarray(renderer.GetDisplayPoint()[:2], dtype=float)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None

    def _remove_measure_actors(self) -> None:
        """Take the measure's line, markers and label off the renderer (no render)."""
        for actor in self._measure_actors:
            self.remove_actor(actor, reset_camera=False, render=False)
        self._measure_actors = []

    def _redraw_measure(self) -> None:
        """Draw the picked points, and with two of them the line and its label (no render)."""
        self._remove_measure_actors()
        points = self._measure_points
        if not points:
            return
        import pyvista as pv
        world = np.asarray([point.point for point in points], dtype=float)
        self._measure_actors.append(self.add_mesh(
            pv.PolyData(world), color=_MEASURE_COLOR, point_size=_MEASURE_POINT_PX,
            render_points_as_spheres=True, lighting=False, pickable=False,
            reset_camera=False, render=False))
        if len(points) < 2:
            return
        self._measure_actors.append(self.add_mesh(
            pv.Line(world[0], world[1]), color=_MEASURE_COLOR, line_width=_MEASURE_LINE_PX,
            lighting=False, pickable=False, reset_camera=False, render=False))
        from vtkmodules.vtkRenderingCore import vtkBillboardTextActor3D
        reading = self._measure_reading()
        label = vtkBillboardTextActor3D()
        distance = f"{reading['distance_mm']:.3f}"
        # A point on a solid with estimated dimensions: an estimate, never
        # shown as a measurement (translated; `refresh_measure_label` on a
        # language change). Otherwise numbers and unit symbols only.
        first = (tx("≈ {distance} mm (stimato)", distance=distance) if reading["estimated_any"]
                 else f"{distance} mm")
        label.SetInput(f"{first}\n"
                       f"ΔX {reading['dx_mm']:+.3f}  ΔY {reading['dy_mm']:+.3f}  "
                       f"ΔZ {reading['dz_mm']:+.3f}")
        label.SetPosition(*((world[0] + world[1]) / 2.0))
        label.GetTextProperty().SetFontSize(16)
        label.GetTextProperty().SetColor(pv.Color(_MEASURE_COLOR).float_rgb)
        label.GetTextProperty().SetJustificationToCentered()
        label.SetPickable(False)
        self.add_actor(label, reset_camera=False, pickable=False, render=False)
        self._measure_actors.append(label)

    def set_pin_numbers(self, enabled: bool) -> None:
        """@brief Enable or disable the pin number labels (still shown only from the pin side).

        @param enabled True to show the labels when the camera looks from the
            pin side (negative Z); False hides them in every view.
        """
        self.show_pin_numbers = enabled
        self._update_label_visibility()

    def _viewing_from_below(self) -> bool:
        """True when the camera looks at the component from below (negative Z).

        The Z=0 plane is the soldering plane: the leads are below, the body
        above, so a camera at negative Z is looking at the pin side.
        """
        try:
            return float(self.camera.position[2]) < 0.0
        except Exception:  # noqa: BLE001 - camera not available
            return False

    def _update_label_visibility(self) -> None:
        """The numbers appear only from the pin side: from above the body covers
        them and they would only add confusion."""
        if self._label_actor is None:
            return
        self._label_actor.SetVisibility(self.show_pin_numbers and self._viewing_from_below())
        self.render()

    def _add_pin_labels(self, anchors) -> None:
        """Numbers centred on the anchors, visible only from the pin side.

        Every anchor is remembered; the labels are built from the anchors of
        the contacts that are visible (`_pin_label_keys` names the part each
        anchor belongs to), so a hidden contact has no number floating where
        it was and the size of the others follows the room they now have.
        """
        self._pin_label_anchors = tuple(anchors)
        self._label_actor = None
        # Tolerant of a view built without __init__ (the label tests): no
        # keys, nothing hidden.
        keys = tuple(getattr(self, "_pin_label_keys", ()) or ())
        hidden = Preview3DVtk._hidden_label_keys(self)
        self._labels_hidden_keys = hidden
        if hidden and len(keys) == len(anchors):
            anchors = [anchor for anchor, key in zip(anchors, keys) if key not in hidden]
        if not self.show_pin_numbers or not anchors:
            return
        import numpy as np

        points = np.array([[x, y, z] for _, x, y, z in anchors], dtype=float)
        names = getattr(self, '_pin_functions', {})
        labels = [f"{pin} ({names[str(pin)]})" if names.get(str(pin)) else str(pin)
                  for pin, _, _, _ in anchors]
        mesh = _pin_text_mesh(points, labels)
        if not mesh.n_points:
            # Nothing drawable: an empty mesh would raise inside add_mesh.
            return
        self._label_actor = self.add_mesh(
            mesh, color=_LABEL_COLOR,
            lighting=False, pickable=False, name='pin-labels',
            reset_camera=False, render=False,
        )

    def _hidden_label_keys(self) -> frozenset:
        """Part keys of the hidden contacts that own a pin label anchor."""
        states = getattr(self, "_part_states", None) or {}
        return frozenset(key for key in getattr(self, "_pin_label_keys", ()) or ()
                         if key is not None and (states.get(key) or {}).get("hidden"))

    def _rebuild_pin_labels(self) -> None:
        """Build the pin labels again from the remembered anchors (no render)."""
        anchors = getattr(self, '_pin_label_anchors', ())
        if getattr(self, '_label_actor', None) is not None:
            self.remove_actor(self._label_actor, reset_camera=False, render=False)
            self._label_actor = None
        if anchors:
            self._add_pin_labels(anchors)
            if self._label_actor is not None:
                self._label_actor.SetVisibility(
                    bool(self.show_pin_numbers and self._viewing_from_below()))

    def set_pin_functions(self, pinout) -> None:
        """@brief Update view-only pin functions without rebuilding CAD or moving the camera.

        @param pinout Pin rows as dicts with `pin` and optional `name`; None
            or empty clears the functions. Rows without `pin` are ignored.
        """
        names = {str(row['pin']).strip(): str(row.get('name') or '').strip()
                 for row in pinout or () if isinstance(row, dict) and 'pin' in row}
        if names == getattr(self, '_pin_functions', {}):
            return
        self._pin_functions = names
        anchors = getattr(self, '_pin_label_anchors', ())
        if getattr(self, '_label_actor', None) is not None:
            self.remove_actor(self._label_actor, reset_camera=False, render=False)
            self._label_actor = None
        if anchors:
            self._add_pin_labels(anchors)
            self._update_label_visibility()

    def _reset(self) -> None:
        self.clear()
        self.set_background(_BG_COLOR)

    def _finish(self) -> None:
        self.show_axes()
        # Three lights instead of the single frontal one: a curved surface lit
        # from the front renders almost flat, and on a dark case the fillets would vanish.
        self.enable_3_lights()
        # The projection is the user's choice, not the scene's: a new scene
        # is framed in it.
        self._apply_projection()
        # The footprint overlay survives the scene's rebuild: drawn again on
        # the new parts, before the framing, which counts it while shown.
        self._draw_footprint_overlay()
        # So does the cross-probe (item 17): its outlines on the new contacts.
        if getattr(self, "_probe_numbers", ()):
            self._draw_probe_outlines()
        self.show_view("iso")

    def fit_view(self) -> None:
        """@brief Frame what is visible with a margin after resynchronizing the render window size.

        @note Frames the visible parts and their pin labels (see
            `reset_camera`): after `isolate_part` the isolated part fills the
            view. With every part hidden, and on a closed viewer, nothing
            moves.
        """
        if Preview3DVtk._is_closed(self):
            return
        parts = getattr(self, "_part_actors", None)
        if parts and self._visible_bounds() is None:
            # Everything hidden: nothing to frame, and zooming on nothing
            # would shrink the view at every call.
            return
        # VTK may have cached a render window size different from the current
        # one of the Qt widget -- it happens when the widget lives inside a
        # layout that changes size after the first render.
        # The renderer is not contained in the scrolling area of the settings.
        # Without resynchronising it,
        # reset_camera() frames with respect to the old area: the model
        # ends up centred in a box that is no longer the visible one,
        # and appears shifted with respect to the real window.
        try:
            ratio = self.devicePixelRatioF()
            self.window_size = (max(1, round(self.width() * ratio)),
                                max(1, round(self.height() * ratio)))
        except Exception:  # noqa: BLE001 - best-effort resynchronisation
            pass
        self.reset_camera()
        self.camera.zoom(0.85)  # without a margin the pins stay out of frame
        self._update_label_visibility()
        self.render()

    def show_view(self, view: str) -> None:
        """@brief Standard view at once: iso / top / bottom / front / back / left / right.

        @param view View name; anything else is the initial isometric view.
        @note Stops a running camera animation: the last request wins.
        @note Frames what is visible (`fit_view`). When the scene has parts
            and every one of them is hidden there is nothing to frame: the
            view then changes its DIRECTION only -- focal point, distance
            and scale stay -- so the parts shown again later are still in
            front of the camera.
        """
        self.stop_camera_animation()
        # pyvista's stock views reset the camera through the renderer, on the
        # visible props: with every part hidden that is an empty box, and the
        # camera would be parked at unit distance from the origin.
        held = None
        if getattr(self, "_part_actors", None) and self._visible_bounds() is None:
            held = self._camera_pose()
        if view == "top":
            self.view_xy()
        elif view == "bottom":
            self.view_xy(negative=True)
        elif view == "front":
            self.view_xz()
        elif view == "back":
            self.view_xz(negative=True)
        elif view == "right":
            self.view_yz()
        elif view == "left":
            self.view_yz(negative=True)
        else:
            self.view_isometric()
            self.camera.azimuth = -35
            self.camera.elevation = 10
        if held is not None:
            self._turn_held_camera(held)
            return
        self.fit_view()

    def _turn_held_camera(self, held) -> None:
        """Give the camera the direction it has now around the pose `held`.

        @param held Camera pose (`_camera_pose`) taken before a stock view
            moved the camera: its focal point, distance, scale and view
            angle are put back, and only the viewing direction and the
            view-up of the stock view are kept.
        """
        turned = self._camera_pose()
        direction = np.asarray(turned.position, dtype=float) - np.asarray(turned.focal, dtype=float)
        norm = float(np.linalg.norm(direction))
        focal = np.asarray(held.focal, dtype=float)
        distance = float(np.linalg.norm(np.asarray(held.position, dtype=float) - focal))
        if norm <= 0 or distance <= 0:
            # No direction to take, or no distance to keep: the pose as it was.
            self._set_camera_pose(held)
        else:
            self._set_camera_pose(held._replace(
                position=tuple(focal + direction / norm * distance), up=turned.up))
        self._update_label_visibility()
        self.render()

    def clear_preview(self) -> None:
        """@brief Empty the preview; the next render_mesh() redraws even the same file.

        @note Emits `part_states_changed`, after the scene is empty, when a
            part on screen had a hidden or ghost state: the readers
            (`hidden_parts`, `part_opacity`) no longer report it. The states
            themselves wait for their source's next scene.
        @note Drops the footprint overlay (the window sets it again with the
            next scene) and the measure (`measure_changed(None)` when there
            was one); the overlay toggle and the measure mode stay.
        """
        before = self._exposed_part_states()
        self._reset()
        # The overlay goes with the preview (`clear` keeps its data for the
        # render paths, which draw it again on their new scene).
        self._footprint_overlay = None
        self.render()
        self._announce_part_states(before)

    def is_showing(self, mesh_path) -> bool:
        """@brief Whether this very file, unchanged, is the mesh on screen.

        Cheap (one stat call): the window uses it to decide whether entering
        the 3D tab needs a loading indicator.

        @param mesh_path Path of a preview JSON.
        @return True when render_mesh(mesh_path) would redraw nothing: the
            same resolved file, with the same size and modification time, is
            displayed and the scene was not cleared or replaced since.
        """
        if self._shown_mesh_key is None or not mesh_path:
            return False
        try:
            return _mesh_file_key(mesh_path) == self._shown_mesh_key
        except (OSError, TypeError, ValueError):
            return False

    def render_params(self, pin_params: PinHeaderParams, body: Body3DParams) -> None:
        """@brief Approximate preview before generation: a box and pin cylinders.

        @param pin_params Pin layout.
        @param body Body dimensions.
        @throws ValueError when the body parameters are invalid.
        @note Drawn with one render at the end, not one per pin.
        @note The parametric preview is a source of its own for the part
            states (`_scene_built`): it never takes or consumes the states
            of a model file shown before or after it.
        @note `part_states_changed`, when the states the readers report
            changed, is emitted last, on the complete scene.
        """
        import pyvista as pv

        body.validate()
        before = self._exposed_part_states()
        with self._rendering_suppressed():
            self._draw_params(pv, pin_params, body)
        self.render()
        self._announce_part_states(before)

    def _draw_params(self, pv, pin_params, body) -> None:
        """Build the approximate scene; the caller renders once at the end."""
        self._reset()
        # Drawn in the generator's footprint coordinates (`pin_positions`,
        # Y down), not in the MODEL frame: the footprint overlay and the
        # measure convert Y for this scene.
        self._scene_y_down = True

        box = pv.Box(bounds=(
            body.offset_x_mm, body.offset_x_mm + body.length_mm,
            body.offset_y_mm, body.offset_y_mm + body.width_mm,
            0.0, body.height_mm,
        ))
        info = {"source": "parametric_preview"}
        # Same keys as the generated mesh gives these parts («Body»,
        # «Pin<number>»), so the view tools address them alike.
        self._register_part("Body", "Body", self.add_mesh(
            box, color=_APPROX_BODY_COLOR, opacity=0.65, specular=0.2,
            reset_camera=False, render=False), info)

        radius = body.pin_diameter_mm / 2.0
        anchors = []
        for number, x, y in pin_positions(pin_params):
            pin = pv.Cylinder(
                center=(x, y, -body.pin_length_mm / 2.0), direction=(0, 0, 1),
                radius=radius, height=body.pin_length_mm,
            )
            self._register_part(f"Pin{number}", f"Pin{number}", self.add_mesh(
                pin, color=_APPROX_PIN_COLOR, specular=0.4,
                reset_camera=False, render=False), info)
            anchors.append((number, x, y, -body.pin_length_mm))

        # No file behind this scene: its source is None, and its states are
        # those of the owner's parametric previews (see `set_scene_owner`),
        # apart from the states of any model file shown in between.
        # Bound before the labels, which are built for the visible pins.
        self._scene_built(None)
        self._pin_label_keys = tuple(f"Pin{number}" for number, _x, _y, _z in anchors)
        # Built here from the pin list: each part's number is the program's own.
        self._pin_label_declared = (True,) * len(anchors)
        self._add_pin_labels(anchors)
        self._finish()

    def prepare_mesh(self, mesh_path) -> int:
        """@brief Prepare a preview JSON off the GUI thread, so `render_mesh` is cheap afterwards.

        @param mesh_path Path of the preview JSON.
        @return Token of this request; `mesh_prepared(token)` or
            `mesh_prepare_failed(token, error)` follows, always after this call
            has returned and always on the GUI thread.
        @note Latest request wins: a request made later supersedes this one,
            whose result is then dropped without any signal. Parsing and
            normals run in the global QThreadPool; the scene is stored in the
            prepared-mesh cache only when its request is still the latest.
        @note A file already shown or already prepared answers at once (queued),
            without starting a job.
        """
        self._prepare_token += 1
        token = self._prepare_token
        try:
            key = _mesh_file_key(mesh_path)
        except (OSError, TypeError, ValueError) as exc:
            self._latest_mesh_key = None
            self._mesh_answer.emit(token, None, None, str(exc) or type(exc).__name__)
            return token
        self._latest_mesh_key = key
        if key == self._shown_mesh_key or key in self._mesh_cache:
            self._mesh_answer.emit(token, key, None, "")
            return token
        if key in self._prepare_in_flight:
            # Same unchanged file already being parsed: its result answers
            # this (latest) request too, instead of a second parse.
            return token
        job = _MeshPrepareJob(token, key, mesh_path)
        self._prepare_jobs[token] = job
        self._prepare_in_flight[key] = job
        job.signals.finished.connect(self._on_mesh_job_finished)
        QThreadPool.globalInstance().start(job)
        return token

    def _on_mesh_job_finished(self, token: int, key, scene, error: str) -> None:
        """GUI-thread end of `prepare_mesh`: keep only the latest request's result."""
        job = self._prepare_jobs.pop(token, None)
        if job is not None and self._prepare_in_flight.get(key) is job:
            del self._prepare_in_flight[key]
        # The job answers the latest request when it was started for it, or
        # when the latest request asked for the same unchanged file.
        current = token == self._prepare_token or key == self._latest_mesh_key
        if getattr(self, "_viewer_closed", False) or not current:
            return  # superseded by a more recent request, or viewer closed
        token = self._prepare_token
        if error:
            self.mesh_prepare_failed.emit(token, error)
            return
        if scene is not None:
            self._mesh_cache[key] = scene
            self._mesh_cache.move_to_end(key)
            while len(self._mesh_cache) > _MESH_CACHE_SIZE:
                self._mesh_cache.popitem(last=False)
        self.mesh_prepared.emit(token)

    def render_mesh(self, mesh_path) -> None:
        """@brief Show the tessellated mesh written by FreeCAD, one colour per part.

        @param mesh_path Path of the preview JSON.
        @throws OSError when the file cannot be read.
        @throws ValueError when it holds no parts or no triangles; the scene on
            screen is then left untouched.
        @note Re-entering the 3D tab calls this every time. When the same
            unchanged file is already shown (see is_showing) nothing is rebuilt:
            scene and camera stay, only the pin labels follow the current
            setting. Otherwise the prepared meshes come from a small cache keyed
            by the file identity, so only a new or changed file is parsed.
        @note Synchronous: an uncached file is parsed here, on the calling
            thread. Callers that must not block the GUI call `prepare_mesh`
            first and render when `mesh_prepared` arrives.
        @note The scene is built with rendering suppressed and drawn once: a
            render per added part used to redraw the growing scene ~170 times
            for a real module.
        @note `part_states_changed`, when the states the readers report
            changed or a state was dropped, is emitted last: the scene is
            complete and `is_showing(mesh_path)` is already True.
        """
        key = _mesh_file_key(mesh_path)
        if key == self._shown_mesh_key:
            self._refresh_pin_labels()
            return
        scene = self._mesh_cache.get(key)
        if scene is None:
            scene = _prepare_mesh_scene(mesh_path)
            self._mesh_cache[key] = scene
            while len(self._mesh_cache) > _MESH_CACHE_SIZE:
                self._mesh_cache.popitem(last=False)
        else:
            self._mesh_cache.move_to_end(key)

        # What the state readers report before the scene is replaced; same
        # tolerance of a stand-in view as for the view tools below.
        exposed = getattr(self, "_exposed_part_states", None)
        before = exposed() if exposed is not None else None
        with self._rendering_suppressed():
            self._reset()
            for part in scene.parts:
                # high ambient: real modules are almost black (#1a1a1a) and with
                # diffuse light only, on a dark background, they became an
                # indistinguishable blot.
                actor = self.add_mesh(
                    part.mesh, color=part.color,
                    smooth_shading=True, specular=0.4, specular_power=20,
                    ambient=0.35, diffuse=0.75, reset_camera=False, render=False,
                )
                if part.row is not None:
                    self._component_actors[actor.GetAddressAsString('')] = part.row
                    # Tolerant of a view built without __init__ (the picking
                    # tests): the map is created on first use.
                    row_actors = getattr(self, "_row_actors", None)
                    if row_actors is None:
                        row_actors = self._row_actors = {}
                    row_actors.setdefault(part.row, []).append(actor)
                # View tools; same tolerance of a stand-in view as above.
                register = getattr(self, "_register_part", None)
                if register is not None:
                    register(part.key, part.label, actor, part.info, part.role)
            # Before the labels and the framing: the labels are built for the
            # contacts the user left visible and a regenerated model is
            # fitted on the visible parts. key[0] is the resolved path: the
            # same file rewritten is the same model, another file another one.
            scene_built = getattr(self, "_scene_built", None)
            if scene_built is not None:
                scene_built(key[0])
            self._mesh_anchors = scene.anchors
            self._mesh_anchor_keys = self._pin_label_keys = scene.anchor_keys
            self._mesh_anchor_declared = self._pin_label_declared = tuple(scene.anchor_declared)
            self._add_pin_labels(list(scene.anchors))
            self._finish()
        self._shown_mesh_key = key
        self.render()
        # Last: a slot of `part_states_changed` finds the whole scene, with
        # `is_showing` already true for this file.
        if exposed is not None:
            self._announce_part_states(before)

    def _refresh_pin_labels(self) -> None:
        """Pin labels of the mesh on screen follow the current setting, no rebuild.

        Renders only when something changed: showing the tab repaints the
        widget anyway, and a full frame of a large module is not free.
        """
        changed = False
        if self.show_pin_numbers and self._label_actor is None and self._mesh_anchors:
            with self._rendering_suppressed():
                self._pin_label_keys = self._mesh_anchor_keys
                self._pin_label_declared = self._mesh_anchor_declared
                self._add_pin_labels(list(self._mesh_anchors))
            changed = True
        if self._label_actor is not None:
            visible = bool(self.show_pin_numbers and self._viewing_from_below())
            if bool(self._label_actor.GetVisibility()) != visible:
                self._label_actor.SetVisibility(visible)
                changed = True
        if changed:
            self.render()
