"""@brief Orchestrate 3D generation by running freecadcmd headless on a JSON job.

Builds a JSON with body+pins, passes it to freecad_build_body.py (which runs
inside FreeCAD's embedded Python interpreter) via subprocess, and checks that
the output files were actually written.
"""

from __future__ import annotations

import base64
import glob
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple, Optional

from ..generators.castellated_module import (
    CONTACT_HALF_AND_THROUGH, CONTACT_THROUGH_HOLE, CastellatedModuleParams,
    continuous_pad, pad_positions, style_has_through_hole,
)
from ..generators.pin_header import PinHeaderParams, pin_positions
from ..core.package_geometry import PackageGeometry
from .annotations import FaceTextAnnotation
from .body_params import Body3DParams
from .header_reuse import HeaderModelReuse, REUSE_PROGRESS
from .measurement_uncertainty import (
    ASSUMED_SCALE_PX_PER_MM, SCALE_KEY, SOURCE_ASSUMED, SOURCE_DECLARED, UNCERTAINTY_KEY,
    component_edge_uncertainty, side_uncertainty_mm,
)
from ..core.output_names import validate_output_name
from .process_log import NO_WINDOW_FLAGS, ProcessCancelled, heartbeat_interval
from ..services.messages import CHILD_WARNING, child_warning_text, tx
from ..fsutil import replace_file, retry_transient
from ..core.validation import is_finite_number, positive_number
from ..kicad_versions import newest_version_first, parse_version
from .lead_sides import local_lead_sides

DEFAULT_FONT_FILE = r"C:\Windows\Fonts\arial.ttf"

#: Seconds of SILENCE tolerated from the freecadcmd child, not seconds of work:
#: the count restarts at every printed line (see process_log.run_logged). It is
#: the only place where the number exists; the heartbeat interval of the
#: FreeCAD script is derived from here with `heartbeat_interval`, so the two
#: cannot diverge.
FREECAD_SILENCE_TIMEOUT_S = 300

#: Single text of the interruption requested by whoever is watching. It goes
#: through `Cad3DError`, i.e. through the SAME exit path as every other fault of
#: the 3D generation: the interface already has a path that brings the window
#: back to rest when the 3D does not complete, and an interruption is an
#: uncompleted 3D with a different reason, not a second mechanism to maintain
#: in parallel.
#:
#: It is the Italian SOURCE text (the catalogue key), translated when the
#: exception is raised (`Cad3DCancelled`), never at import, where it was
#: always Italian. It is NOT a detection marker (2026-11-03 second review,
#: C6): an interruption is recognised with `isinstance(exc, Cad3DCancelled)`.
CAD_ABORT_MESSAGE = "Generazione 3D interrotta su richiesta dell'utente."

_SCRIPT_PATH = Path(__file__).parent / "freecad_build_body.py"

_CFLAGS = NO_WINDOW_FLAGS


#: Shortest golden pad drawn inside the board for a castellated contact, in
#: mm. It mirrors the validator's own floor (CastellatedModuleParams keeps
#: every EDGE land at least its side's overhang + 0.01 mm long), so for
#: validated parameters it never lengthens an edge land; it keeps the solid
#: non-empty for parameters that skipped the validation, and for the edge
#: land of a continuous pad, which validate() lets lie wholly outside the
#: edge since 2026-11-17 (its stadium copper runs on to the ring).
CASTELLATED_PAD_MIN_INNER_MM = 0.01

#: Minimum distance kept between a component's edge and the module's edge,
#: when the component is brought back inside (see `place_component`).
COMPONENT_EDGE_MARGIN_MM = 0.2


def _match_evidence(component):
    """Copy only matching observations; evidence cannot replace CAD placement."""
    evidence = getattr(component, "match_evidence", None)
    if not isinstance(evidence, dict):
        return {}
    fields = ("presence_confidence", "class_confidence", "confidence",
              "_smd_class", "_smd_rotation_deg", "_smd_rotation_confidence",
              "_smd_accepted", "_smd_body", "_smd_rotation_kind", "_smd_views_agree",
              "_smd_terminal_count",
              "_yolo_review_only", "_yolo_origin", "terminal_count",
              # Identity of the proposal and presence decision: they let
              # kicad_models._is_yolo_only_hypothesis recognise by
              # structure, not by name, a hypothesis of the detector alone.
              "_yolo_proposal_id", "_presence_reviewed_by_user",
              # Structural counts of leads and terminals (3 leads + tab).
              "lead_count", "lead_count_complete",
              "terminal_layout", "terminal_count_basis", "_global_inventory_status", "class",
              # Observed asymmetric reference: the builder compares it
              # with the centroid of the native model to derive the direction.
              "landmark_feature", "landmark_side", "landmark_confidence",
              # Reliability of the marking reading: a «low» marking does not
              # become a search key for the models (kicad_models).
              "marking_confidence",
              # Who wrote the marking («user» when typed by hand): with the
              # rating it decides whether a reconstructed body carries its
              # marking (freecad_build_body._marking_to_print).
              "_marking_source",
              # Who declared the type («user» when typed by hand): a type of
              # the user is not a doubtful reading (kicad_models.has_reconstructed_shape).
              "_kind_source",
              # Shield can declared on the body («present»/«absent»): the
              # builder draws the can only when it is declared present.
              "shield",
              # Uncertainty of the photo measure (mm per edge) or scale
              # of the photo (px/mm): they decide whether two envelopes are the same
              # size (archive of the matches, kicad_models).
              UNCERTAINTY_KEY, SCALE_KEY,
              # Compact, transient OpenCV descriptor from the calibrated PCB
              # crop; never the source photo or a persisted project field.
              "_accepted_image_descriptor", "_category_source", "_category_status",
              "_ai_class_proposal", "_ai_class_confidence", "_terminal_status", "_crop_class_status", "_crop_terminal_review_required")
    result = {key: evidence[key] for key in fields if key in evidence}
    descriptor = result.get("_accepted_image_descriptor")
    if isinstance(descriptor, (bytes, bytearray, memoryview)):
        # This evidence is written into the FreeCAD job JSON.
        result["_accepted_image_descriptor"] = "base64:" + base64.b64encode(bytes(descriptor)).decode("ascii")
    return result


#: Payload field with a component's stable identity, and the field with the
#: declared provenance of its height: `{"estimated": bool or None, "source":
#: str}`. The FreeCAD child copies them into the preview JSON
#: (`freecad_build_body.py` cannot import this module:
#: `tests/test_component_identity.py` pins that both use the same names).
#: The provenance is NOT spelled `height_source`: the model matching reads a
#: key of that name as its own input (`kicad_models.declared_height`), and
#: telling the viewer where a height comes from must not change which
#: library model is chosen.
PAYLOAD_UID_FIELD = "uid"
PAYLOAD_HEIGHT_PROVENANCE_FIELD = "height_provenance"


def _identity_and_provenance(component):
    """What the payload says about who a component is and where its height comes from.

    The uid is written only when the row has a well-formed one
    (`component_state.valid_component_uid`: the form the program issues; a
    hand-typed value of any other shape or length is no identity and is not
    copied): a payload without it is a body the viewer cannot follow, never
    one with an invented identity. The height provenance is the row's own
    declaration (`ComponentBox.height_estimated` / `height_source`), written
    only when it states something; a value of another type states nothing.
    """
    # Pure data, no widget: the rows' module owns the form of a uid.
    from ..gui.component_state import valid_component_uid
    result = {}
    uid = valid_component_uid(getattr(component, "uid", ""))
    if uid:
        result[PAYLOAD_UID_FIELD] = uid
    estimated = getattr(component, "height_estimated", None)
    estimated = estimated if isinstance(estimated, bool) else None
    source = getattr(component, "height_source", "")
    source = source if isinstance(source, str) else ""
    if estimated is not None or source:
        result[PAYLOAD_HEIGHT_PROVENANCE_FIELD] = {"estimated": estimated, "source": source}
    return result


def payload_has_estimated_dimensions(payload) -> bool:
    """@brief Whether a FreeCAD job builds at least one solid from a dimension declared as an estimate.

    @param payload The job payload (`_run_freecad`), or anything else.
    @return True when a component of `payload["components"]` that is built
        (`render_3d` not False) as an approximate shape (no `model_path`, or
        its import blocked) declares its height an estimate
        (`PAYLOAD_HEIGHT_PROVENANCE_FIELD`, `estimated` True). False in every
        other case, a missing or malformed declaration included: the STEP
        header states an estimate only on a declared flag.
    @note FALLBACK, declared: this is what the job ASKS for, not what the
        child built. `_launch_freecad` uses it only when the run published
        no readable preview file (`preview_has_estimated_dimensions`, which
        reads the solids that exist). It is wrong in both directions: a
        component that yields no solid, or that fails and is skipped with a
        warning, still counts here (the header then OVER-states: it names an
        estimate that is in no solid of the file); a body whose import fails
        INSIDE the child falls back to the approximate shape at the
        estimated height and does not count (the header under-states).
    @note A body that receives a library model is imported at the model's own
        height, so its estimated height is not in the file.
    @note The body of a single part declares no provenance of its dimensions
        (`Body3DParams` has none), so a single-part model never makes this True.
    """
    components = payload.get("components") if isinstance(payload, dict) else None
    for component in components if isinstance(components, (list, tuple)) else ():
        if not isinstance(component, dict) or component.get("render_3d", True) is False:
            continue
        if component.get("model_path") and not component.get("model_import_blocked"):
            continue
        provenance = component.get(PAYLOAD_HEIGHT_PROVENANCE_FIELD)
        if isinstance(provenance, dict) and provenance.get("estimated") is True:
            return True
    return False


#: Preview JSON fields of a part read by `preview_has_estimated_dimensions`,
#: and the value of the origin field for a solid the child shaped itself
#: from the declared sizes (as opposed to an imported library model). The
#: child writes them (`freecad_build_body.py`: PART_HEIGHT_ESTIMATED_FIELD,
#: PART_SOURCE_FIELD, PART_SOURCE_APPROXIMATION) and cannot import this
#: module: `tests/test_component_identity.py` pins that the names are equal.
PREVIEW_PART_HEIGHT_ESTIMATED_FIELD = "height_estimated"
PREVIEW_PART_SOURCE_FIELD = "source"
PREVIEW_SOURCE_APPROXIMATION = "approximation"


def preview_has_estimated_dimensions(preview) -> Optional[bool]:
    """@brief Whether the solids a FreeCAD run BUILT include one shaped from an estimated height.

    @param preview The parsed preview JSON the child published for the run
        (`{"parts": [...]}`), or anything else.
    @return True when a part is an approximate shape
        (`PREVIEW_PART_SOURCE_FIELD` equal to `PREVIEW_SOURCE_APPROXIMATION`)
        whose component declares its height an estimate
        (`PREVIEW_PART_HEIGHT_ESTIMATED_FIELD` True); False when the file
        lists its parts and none is; None when `preview` is not such a
        document (no object, no `parts` list): the caller then falls back
        to `payload_has_estimated_dimensions`.
    @note The preview lists one part per solid that exists in the model, so
        a component the child skipped (no solid, or an error turned into a
        warning) is not there and states nothing, and a body whose library
        import failed inside the child is there as the approximation it was
        built as. A library model is at its own height: its component's
        estimate is not in the file and does not count.
    """
    parts = preview.get("parts") if isinstance(preview, dict) else None
    if not isinstance(parts, list):
        return None
    return any(isinstance(part, dict)
               and part.get(PREVIEW_PART_SOURCE_FIELD) == PREVIEW_SOURCE_APPROXIMATION
               and part.get(PREVIEW_PART_HEIGHT_ESTIMATED_FIELD) is True
               for part in parts)


def _model_placement(component):
    """Keep only explicit finite native-model overrides; None means infer axes.

    The choices made by hand from the context menu of the 3D view --
    exclusion from the solid and orientation correction -- are included too,
    because they must reach the builder for both component families, not
    only for the one that happens to be touched first.
    """
    result = {}
    for field in ("model_rotation_deg", "model_z_offset_mm", "model_rotation_delta_deg"):
        value = getattr(component, field, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                if not math.isfinite(value):
                    continue
            except OverflowError:
                continue
            # A correction of zero degrees is not a choice made: it is omitted,
            # as an unset visibility override is omitted. The
            # other two fields stay as they were so as not to change a contract
            # already in use elsewhere.
            if field == "model_rotation_delta_deg" and not value:
                continue
            result[field] = value
    visible = getattr(component, "render_3d_override", None)
    if isinstance(visible, bool):
        result["render_3d_override"] = visible
        result["render_3d"] = visible
    return result


def _rectangle_axes(rotation: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """Local unit axes, exact for the cardinal rotations."""
    angle = rotation % 360
    if angle % 90 == 0:
        # Modulo 4: a rotation a hair below zero (-1.4e-14) gives
        # `angle == 360.0` in floating point, which indexed past the table.
        c, s = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[int(round(angle / 90)) % 4]
    else:
        c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return (c, s), (-s, c)


def has_finite_geometry(component) -> bool:
    """@brief Tell whether a ComponentBox has finite position, size and rotation.

    @param component Object with x, y, length, width, height and rotation.
    @return False when any of them is missing, boolean, NaN or infinite.
    @note `ComponentBox.is_usable` only checks that the sizes are positive:
        NaN fails that test, but an infinite size and a NaN/inf position or
        rotation pass it and used to become invented coordinates (a NaN centre
        clamped to the board edge, a NaN rotation to the centre).
    """
    return all(is_finite_number(getattr(component, field, None))
               for field in ("x", "y", "length", "width", "height", "rotation"))


def clamp_component_position(
    x: float, y: float, length: float, width: float, rotation: float,
    body_length: float, body_width: float, margin: float = COMPONENT_EDGE_MARGIN_MM,
) -> tuple[float, float]:
    """@brief Keep the centre of a component inside the perimeter of the module.

    The position estimates of the extraction sometimes fall across the edge
    (read close to the margin of the photo, or with a large component near a
    contact): this is a generic geometric constraint, applicable to any
    component of any module, not a correction for one particular part. It
    projects the rotated rectangle onto the X/Y axes; at 90/270 degrees
    length and width swap.

    @param x Centre X of the component, mm (origin at the module centre).
    @param y Centre Y of the component, mm.
    @param length Long side of the component, mm.
    @param width Short side of the component, mm.
    @param rotation Rotation on the module, degrees (any angle).
    @param body_length Module size along X, mm.
    @param body_width Module size along Y, mm.
    @param margin Clearance kept from the module edge, mm.
    @return (x, y) clamped, in mm.
    @throws ValueError When a value is not a finite number: a NaN used to end
        up pushed to the edge, and a NaN rotation or an infinite length at
        the centre, i.e. invented coordinates.
    """
    if not all(is_finite_number(value) for value in
               (x, y, length, width, rotation, body_length, body_width, margin)):
        raise ValueError("component position, size and rotation must be finite numbers")
    (c, s), _ = _rectangle_axes(rotation)
    footprint_x = abs(c) * length + abs(s) * width
    footprint_y = abs(s) * length + abs(c) * width
    half_x = max(0.0, body_length / 2 - footprint_x / 2 - margin)
    half_y = max(0.0, body_width / 2 - footprint_y / 2 - margin)
    return max(-half_x, min(half_x, x)), max(-half_y, min(half_y, y))


def component_overhang(
    x: float, y: float, length: float, width: float, rotation: float,
    body_length: float, body_width: float,
) -> tuple[float, float]:
    """@brief How far a component's rotated outline extends beyond the module edge, per axis.

    @param x Centre X of the component, mm (origin at the module centre).
    @param y Centre Y of the component, mm.
    @param length Long side of the component, mm.
    @param width Short side of the component, mm.
    @param rotation Rotation on the module, degrees (any angle).
    @param body_length Module size along X, mm.
    @param body_width Module size along Y, mm.
    @return (overhang_x, overhang_y) in mm, zero on an axis where the outline
        stays inside the module.
    @throws ValueError When a value is not a finite number.
    """
    if not all(is_finite_number(value) for value in
               (x, y, length, width, rotation, body_length, body_width)):
        raise ValueError("component position, size and rotation must be finite numbers")
    (c, s), _ = _rectangle_axes(rotation)
    footprint_x = abs(c) * length + abs(s) * width
    footprint_y = abs(s) * length + abs(c) * width
    return (max(0.0, abs(x) + footprint_x / 2 - body_length / 2),
            max(0.0, abs(y) + footprint_y / 2 - body_width / 2))


def place_component(
    x: float, y: float, length: float, width: float, rotation: float,
    body_length: float, body_width: float, tolerance_mm: float,
    margin: float = COMPONENT_EDGE_MARGIN_MM,
) -> tuple[float, float, float, float]:
    """@brief Decide, axis by axis, whether an overhanging component is kept or moved inside.

    User decision (2026-09-26): a body sticking out of the edge stays where
    it was measured, with a note in the log; it is moved back inside (with
    `margin`) only when the overrun is smaller than the measurement
    uncertainty, i.e. when the overhang cannot be told apart from the error
    of the photo. A module with an antenna, a connector or a cantilevered
    button thus keeps its real geometry.

    @param x Measured centre X, mm.
    @param y Measured centre Y, mm.
    @param length Long side, mm.
    @param width Short side, mm.
    @param rotation Rotation on the module, degrees.
    @param body_length Module size along X, mm.
    @param body_width Module size along Y, mm.
    @param tolerance_mm Uncertainty of the overhang: an overhang up to this
        value is treated as measurement error.
    @param margin Clearance kept from the edge when a body is moved inside.
    @return (x, y, kept_overhang_x, kept_overhang_y): the centre to build and,
        for each axis, the overhang left in place (zero when none was kept).
    @throws ValueError When a value is not a finite number or the tolerance
        is negative.
    @note Each axis is decided on its own: a body can project 3 mm beyond one
        edge (kept) and 0.1 mm beyond the other (measurement error, moved).
        A body that does not overhang at all is treated as before: moved only
        to keep `margin` from the edge.
    """
    if not is_finite_number(tolerance_mm) or tolerance_mm < 0:
        raise ValueError("overhang tolerance must be a finite non-negative number")
    over_x, over_y = component_overhang(x, y, length, width, rotation,
                                        body_length, body_width)
    clamped_x, clamped_y = clamp_component_position(
        x, y, length, width, rotation, body_length, body_width, margin)
    keep_x, keep_y = over_x > tolerance_mm, over_y > tolerance_mm
    return (x if keep_x else clamped_x, y if keep_y else clamped_y,
            over_x if keep_x else 0.0, over_y if keep_y else 0.0)


def _uncertainty_basis(source: str) -> str:
    """Italian phrase saying where the overhang tolerance comes from."""
    if source == SOURCE_DECLARED:
        return tx("dichiarata dalla misura")
    if source == SOURCE_ASSUMED:
        return tx("stimata: scala della foto non nota, ipotizzati {scale:.0f} px/mm",
                  scale=ASSUMED_SCALE_PX_PER_MM)
    return tx("dalla scala della foto")


#: Minimum overlap, on both axes, for two components to
#: count as overlapping (not merely adjacent/touching).
OVERLAP_TOLERANCE_MM = 0.05


def find_overlapping_components(components: list) -> list[str]:
    """@brief Return log warnings for pairs of components whose rotated outlines overlap.

    The positions come from the extraction estimate, taken component by
    component: nothing prevents two independent estimates from ending up one
    on top of the other. No attempt is made to resolve it by moving
    something (that would be an arbitrary choice, not geometry) -- the pair
    is reported, so it gets corrected with «Modifica componenti…» instead of
    being discovered only in the finished 3D model.

    The separating-axes test compares the oriented rectangles, avoiding false
    positives between diagonal components with overlapping bounding boxes.

    @param components Component dictionaries with x, y, length_mm, width_mm
        and optional rotation_deg (already clamped, already rotated);
        entries with unusable numbers are skipped.
    @return Warning lines ready for the log, one for each overlapping pair.
    """
    boxes = []
    for component in components:
        try:
            rotation = float(component.get("rotation_deg") or 0.0)
            length = float(component["length_mm"])
            width = float(component["width_mm"])
            x, y = float(component["x"]), float(component["y"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        # A non-finite value has no outline to compare: NaN made
        # every comparison false and the pair vanished without warnings. The
        # component is already excluded upstream; nothing is invented here.
        if not all(math.isfinite(value) for value in (rotation, length, width, x, y)):
            continue
        u, v = _rectangle_axes(rotation)
        corners = [
            (x + a * length / 2 * u[0] + b * width / 2 * v[0],
             y + a * length / 2 * u[1] + b * width / 2 * v[1])
            for a, b in ((-1, -1), (-1, 1), (1, 1), (1, -1))
        ]
        boxes.append((component.get("name", "?"), corners, (u, v)))

    warnings = []
    for i in range(len(boxes)):
        name_a, corners_a, axes_a = boxes[i]
        for j in range(i + 1, len(boxes)):
            name_b, corners_b, axes_b = boxes[j]
            overlaps = []
            # X/Y keep the measures of the message for the cardinal cases;
            # the local axes remove the false positives of the bounding boxes.
            for ux, uy in ((1.0, 0.0), (0.0, 1.0)) + axes_a + axes_b:
                pa = [x * ux + y * uy for x, y in corners_a]
                pb = [x * ux + y * uy for x, y in corners_b]
                overlaps.append(min(max(pa), max(pb)) - max(min(pa), min(pb)))
            if all(overlap > OVERLAP_TOLERANCE_MM for overlap in overlaps):
                overlap_x, overlap_y = overlaps[:2]
                warnings.append(
                    tx("componenti sovrapposti: '{name_a}' e '{name_b}' "
                       "({overlap_x:.2f}x{overlap_y:.2f}mm in comune) -- correggi posizione o "
                       "rotazione con «Modifica componenti…» nel tab Modello STEP.",
                       name_a=name_a,
                       name_b=name_b,
                       overlap_x=overlap_x,
                       overlap_y=overlap_y)
                )
    return warnings


def _hex_to_rgb(color: str) -> tuple[float, float, float]:
    try:
        h = color.lstrip("#")
        return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]
    except (ValueError, IndexError):
        return (0.5, 0.5, 0.5)


def colorize_step(step_text: str, colors: list) -> str:
    """@brief Add one colour for each solid, in export order, to an AP214 STEP text.

    FreeCAD's `Part.export` writes the geometry only: without these
    presentation entities KiCad and the other CADs show everything in grey.
    For every MANIFOLD_SOLID_BREP the chain
    COLOUR_RGB -> FILL_AREA_STYLE -> ... -> STYLED_ITEM is added, plus a
    single MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION collecting
    them.

    @param step_text Full text of the AP214 STEP file written by FreeCAD.
    @param colors '#rrggbb' strings, one for each solid, in export order.
    @return The STEP text with the presentation entities inserted before the
        end of the data section.
    @throws ValueError When the count does not add up (empty geometry,
        partial export), the geometric context or the terminator is missing:
        the file stays as it is -- better grey than randomly coloured.
    """
    breps = re.findall(r"#(\d+) = MANIFOLD_SOLID_BREP", step_text)
    if not breps:
        raise ValueError(tx("nessun solido nello STEP"))
    if len(breps) != len(colors):
        raise ValueError(tx("{n_breps} solidi nello STEP ma {n_colors} colori",
                            n_breps=len(breps),
                            n_colors=len(colors)))
    context = re.search(r"#(\d+) = \( GEOMETRIC_REPRESENTATION_CONTEXT", step_text)
    if not context:
        raise ValueError(tx("contesto geometrico non trovato nello STEP"))
    if "END-ISO-10303-21;" not in step_text:
        raise ValueError(tx("STEP senza terminatore"))

    last = max(int(n) for n in re.findall(r"#(\d+)\s*=", step_text))
    entities = []

    def entity(text: str) -> int:
        nonlocal last
        last += 1
        entities.append(f"#{last} = {text};")
        return last

    styled = []
    for brep, color in zip(breps, colors):
        r, g, b = _hex_to_rgb(color)
        rgb = entity(f"COLOUR_RGB('',{r:.4f},{g:.4f},{b:.4f})")
        fill = entity(f"FILL_AREA_STYLE_COLOUR('',#{rgb})")
        area = entity(f"FILL_AREA_STYLE('',(#{fill}))")
        surf = entity(f"SURFACE_STYLE_FILL_AREA(#{area})")
        side = entity(f"SURFACE_SIDE_STYLE('',(#{surf}))")
        usage = entity(f"SURFACE_STYLE_USAGE(.BOTH.,#{side})")
        style = entity(f"PRESENTATION_STYLE_ASSIGNMENT((#{usage}))")
        styled.append(entity(f"STYLED_ITEM('',(#{style}),#{brep})"))
    entity(
        "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',("
        + ",".join(f"#{n}" for n in styled) + f"),#{context[1]})"
    )

    marker = "ENDSEC;\nEND-ISO-10303-21;"
    if marker not in step_text:
        marker = "ENDSEC;\r\nEND-ISO-10303-21;"
    return step_text.replace(marker, "\n".join(entities) + "\n" + marker, 1)


def _step_is_complete(path: Path) -> bool:
    """@brief Whether a STEP file ends with the ISO 10303-21 trailer.

    @param path STEP file the child reported as exported.
    @return True when the last non-blank bytes are ``END-ISO-10303-21;``;
        False as well when the file cannot be read.
    @note The rule is `kicad_library.step_file_is_complete`, the one the
        packaging already applies before shipping a STEP: one rule, so a
        model accepted here is never refused there.
    """
    from ..services.kicad_library import step_file_is_complete
    try:
        return step_file_is_complete(path)
    except OSError:
        return False


#: Suffix of the published model file; what precedes it is the component's
#: output name (`_run_freecad` builds the path as ``<name>.step``).
_STEP_SUFFIX = ".step"


def step_originating_system() -> str:
    """@brief The program name and version written as a STEP file's originating system.

    @return ``KiCadGen <version>``, the version being `kicadgen.__version__`,
        the single place where the application version lives.
    """
    from .. import __version__
    return f"KiCadGen {__version__}"


#: Line of ``FILE_DESCRIPTION`` saying that the model was built from at least
#: one dimension declared as an estimate. File content, English like every
#: generated file; `label_step_file` reads it back to keep the statement when
#: a file is labelled again by a caller that does not know.
STEP_ESTIMATED_DIMENSIONS_LINE = "Contains estimated dimensions (component heights not measured)"


def step_description(name: str, estimated_dimensions: bool = False) -> list:
    """@brief The lines of a delivered STEP file's ``FILE_DESCRIPTION``.

    @param name Component output name.
    @param estimated_dimensions True ONLY when a structured flag says that a
        solid of the model was built from an estimated dimension
        (`payload_has_estimated_dimensions`); never deduced from note texts.
    @return The component's name, then what the file is, then
        `STEP_ESTIMATED_DIMENSIONS_LINE` when `estimated_dimensions` is True.
        English: the language of every generated file (user decision,
        2026-11-15).
    @note Deterministic: the same arguments give the same lines, so labelling
        a labelled file again changes nothing.
    """
    lines = [str(name), "3D model for KiCad generated by KiCadGen"]
    if estimated_dimensions is True:
        lines.append(STEP_ESTIMATED_DIMENSIONS_LINE)
    return lines


class StepLabelOutcome(NamedTuple):
    """@brief What `label_step_file` did to one STEP file.

    @note `changed` False with no warning means the file already carried its
        component's identity. `root_neutral` True means the header is the
        component's and the root product carries the neutral name derived
        from the component's (a piece of the model already carries the
        component's name): its warning is the only one, and it is given on
        every pass, also when nothing had to be rewritten. A warning with
        `root_neutral` False means nothing was changed.
    """

    #: True when the file on disk was rewritten.
    changed: bool
    #: Translated warnings, each a full sentence; empty when all went well.
    warnings: list
    #: The name collision, told as a fact: callers and tests recognise the
    #: case by this field, never by the translated sentence.
    root_neutral: bool = False


def root_neutral_warning(root_name: str) -> str:
    """@brief The sentence for a labelled STEP whose root product took the neutral name.

    @param root_name The name the root product carries
        (`step_identity.LabelledStep.root_name`).
    @return The translated sentence: the header DOES carry the component's
        name, a piece of the model already has it, so the root product is
        called `root_name`. Shared by every writer that labels a STEP
        (`label_step_file`, `vendor_step.build_vendor_step`): «left with
        FreeCAD's default names» would be false here.
    """
    return tx("Modello STEP: l'intestazione porta il nome del componente; un "
              "pezzo del modello ha già quel nome, quindi il prodotto principale "
              "si chiama «{root}».", root=root_name)


def label_step_file(step_path: Path, staged: Optional[Path] = None, *,
                    estimated_dimensions: Optional[bool] = None) -> StepLabelOutcome:
    """@brief Rewrite a STEP file so it carries the identity of the component it is named after.

    @param step_path Complete STEP published as ``<name>.step``: `name` is
        the component's output name, taken from the file name. Also a model
        that was moved or renamed after its export: labelling it again gives
        it the name of its new path.
    @param staged Staging file used for the rewrite; by default the
        `staging_path` sibling of `step_path`. What this call writes there
        is never left behind; a file found there when the call fails before
        writing is not this call's and is left alone.
    @param estimated_dimensions Whether the header states that the model
        holds estimated dimensions (`step_description`): True or False from
        the caller that built the model and holds the structured flag; None
        (default) for a caller that does not know -- a rename, a move -- and
        then the file keeps what it already states.
    @return Whether the file was rewritten, and the translated warnings:
        either why NOTHING was changed (the file keeps the names it had), or
        -- `root_neutral` True -- that the header carries the component's
        name while the root product carries a neutral name derived from it
        (`step_identity.assembly_name`), because a piece of the model
        already has the component's name. Never raises for an ordinary
        failure.
    @note Shared by every generator: all of them publish through
        `_launch_freecad`, so no STEP-writing path can skip it. Labelling is
        cosmetic, like the colours: ANY ordinary failure leaves the complete
        exported STEP, byte for byte, and a warning, never a failed run. The
        rewrite is staged, checked for the ISO 10303-21 trailer and renamed,
        so a kill while writing leaves the exported file.
    @note The read is retried like the final rename (`fsutil.retry_transient`):
        on Windows a scanner or an indexer opens a file right after it is
        published, and a refusal lasting an instant must not decide whether
        the model gets its name.
    @note The bytes are mapped one to one (Latin-1) in both directions: the
        inserted text is pure ASCII (`step_identity.step_string`), so every
        byte the exporter wrote outside the rewritten fields is preserved,
        whatever its encoding and line endings.
    @note A manufacturer's model published by `vendor_step` (its description
        holds `step_identity.VENDOR_MODEL_LINE`) is relabelled as one: the
        component's name replaces the first description line and the root's
        name, the other description lines and the manufacturer's authors
        and organisation stay (`estimated_dimensions` does not apply).
        Comments in front of the header keywords (a licence notice) stay.
    """
    from .step_identity import (VENDOR_MODEL_LINE, description_has_line, label_step, read_step_header,
                                vendor_relabel_description)
    step_path = Path(step_path)
    staged = Path(staged) if staged is not None else staging_path(step_path)

    def warning(reason) -> str:
        """The sentence shown to the user when the file was left as it was."""
        return tx("Modello STEP lasciato con i nomi predefiniti di FreeCAD: {exc}", exc=reason)

    #: Whether this call wrote (or started writing) the staging file.
    staged_written = False
    try:
        name = step_path.name
        if name.lower().endswith(_STEP_SUFFIX):
            name = name[:-len(_STEP_SUFFIX)]
        original = retry_transient(step_path.read_bytes)
        text = original.decode("latin-1")
        if description_has_line(text, VENDOR_MODEL_LINE):
            # A manufacturer's model published by `vendor_step` (user
            # decision 2026-11-19, item 26 question 2): the root and the
            # first description line take the component's name, while the
            # manufacturer's authors and organisation and the «Geometry
            # from <file>» line stay. Rewriting it as a generated model
            # would erase the credits.
            header = read_step_header(text)
            result = label_step(text, name, step_originating_system(),
                                vendor_relabel_description(name, header.description),
                                author=header.author_literal, organization=header.organization_literal)
        else:
            if estimated_dimensions is None:
                # The caller does not know: the statement the file carries stays.
                estimated_dimensions = description_has_line(text, STEP_ESTIMATED_DIMENSIONS_LINE)
            result = label_step(text, name, step_originating_system(),
                                step_description(name, estimated_dimensions is True))
        if result.root_neutral:
            # Its own sentence: here the header DOES carry the component's
            # name, so «left with FreeCAD's default names» would be false.
            # True on every pass: it says what the file reads, not what
            # this call changed.
            warnings = [root_neutral_warning(result.root_name)]
        else:
            warnings = [warning(reason) for reason in result.warnings]
        labelled = result.text.encode("latin-1")
        if labelled == original:
            return StepLabelOutcome(False, warnings, result.root_neutral)
        # From here the staging file is this call's: a partial write too.
        staged_written = True
        staged.write_bytes(labelled)
        if not _step_is_complete(staged):
            raise ValueError(tx("STEP senza terminatore"))
        replace_file(staged, step_path)
        return StepLabelOutcome(True, warnings, result.root_neutral)
    # BaseException (cancel, KeyboardInterrupt) still propagates.
    except Exception as exc:  # noqa: BLE001 - only the labelling may fail
        # The rewrite that was not published is not an output of anything.
        # Only the file THIS call wrote: a failure before the write (the
        # read, the labelling) leaves a staging file that was already there
        # to the operation it belongs to.
        if staged_written:
            _remove_output(staged, quiet=True)
        return StepLabelOutcome(False, [warning(exc)])


class Cad3DError(Exception):
    """@brief Application error: freecadcmd missing or 3D generation failed or cancelled."""


class Cad3DCancelled(Cad3DError):
    """@brief The 3D generation was stopped because the user asked for it.

    @note A subclass, so every handler of `Cad3DError` keeps working (the
        interruption goes through the same exit path as any uncompleted 3D),
        while a caller that must not call it a fault tests the type instead of
        looking for a text in the message, which depends on the language.
    """

    def __init__(self, message=None):
        """@brief Carry the interruption text in the active language.

        @param message Text to carry; None = `CAD_ABORT_MESSAGE` translated now.
        """
        # The literal (equal to CAD_ABORT_MESSAGE) keeps the catalogue scan able to see it.
        super().__init__(tx("Generazione 3D interrotta su richiesta dell'utente.")
                         if message is None else message)


def _output_text(value) -> str:
    """Decode subprocess output that may be None, bytes or str."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _timeout_error(exc) -> "Cad3DError":
    """@brief Turn a FreeCAD watchdog timeout into the application's CAD error.

    @param exc subprocess.TimeoutExpired raised by run_logged (silence watchdog).
    @return Cad3DError carrying the last lines of the child's output, so the
        interface shows the FreeCAD tail instead of an "unexpected error".
    """
    output = _output_text(getattr(exc, "output", None)) + _output_text(getattr(exc, "stderr", None))
    tail = "\n".join(output.strip().splitlines()[-15:]) or tx("(nessun output)")
    return Cad3DError(tx("Generazione STEP interrotta: FreeCAD non ha prodotto output per "
                         "{timeout} s.\n\nOutput freecadcmd:\n{tail}",
                         timeout=getattr(exc, "timeout", FREECAD_SILENCE_TIMEOUT_S), tail=tail))


_FOLDER_VERSION = re.compile(r"(\d+(?:\.\d+)*)\s*$")
#: Leading version of a folder named after FreeCAD, whatever follows it:
#: «FreeCAD 1.1-dev», «FreeCAD 1.1 RC», «FreeCAD_1.0.2-conda-Windows-x86_64».
_FREECAD_FOLDER_VERSION = re.compile(r"^freecad[\s_-]*v?(\d+(?:\.\d+)*)", re.IGNORECASE)


def freecad_folder_version(executable: str) -> str:
    """@brief Version written in the installation folder of a freecadcmd path.

    @param executable Path such as ``C:/Program Files/FreeCAD 1.1/bin/freecadcmd.exe``
        (backslashes accepted).
    @return The dotted number of the folder holding ``bin`` (``"1.1"``), or
        ``""`` when the folder carries none (``FreeCAD``, ``/usr``): such an
        installation is still usable but never preferred.
    @note A folder named after FreeCAD gives the number right after the name,
        and a suffix after it does not change the number: «FreeCAD 1.1-dev»
        and «FreeCAD 1.1 RC» are version 1.1, not unversioned folders ranked
        below 0.19. Whether the suffix marks a pre-release is a separate
        question, answered by `freecad_folder_is_prerelease`. Any other folder
        gives the number at its end, as before.
    """
    folder = Path(str(executable).replace("\\", "/")).parent.parent.name
    match = _FREECAD_FOLDER_VERSION.search(folder) or _FOLDER_VERSION.search(folder)
    return match.group(1) if match else ""


#: One word of a folder suffix that marks a pre-release build: «dev», «alpha»,
#: «beta», «rc», «pre», «preview» or a development build («nightly», «weekly»,
#: «snapshot»), optionally followed by digits («rc2»), or the short PEP 440
#: forms «a»/«b» followed by digits («b1»).
_PRERELEASE_WORD = re.compile(
    r"(?:dev|alpha|beta|rc|pre|preview|nightly|weekly|snapshot)\d*|[ab]\d+", re.IGNORECASE)


def freecad_folder_is_prerelease(executable: str) -> bool:
    """@brief Tell whether the installation folder of a freecadcmd path names a pre-release.

    @param executable Path of freecadcmd, as for `freecad_folder_version`.
    @return True when the folder is named after FreeCAD, carries a version
        and the text after that version contains a pre-release word
        («FreeCAD 1.1-dev», «FreeCAD 1.1 RC», «FreeCAD 1.0rc2»,
        «FreeCAD 1.1 beta»); False otherwise, including folders without a
        version.
    @note The suffix is split into alphanumeric words and each word is
        compared with an explicit list (`_PRERELEASE_WORD`): dev, alpha,
        beta, rc, pre, preview, and the development builds nightly, weekly
        and snapshot, each optionally followed by digits, and
        a/b followed by digits. Any other word is a packaging tag, not a
        pre-release: «FreeCAD_1.0.2-conda-Windows-x86_64» is a release. An
        unknown suffix therefore ranks as a release (user decision D4,
        2026-10-14).
    """
    folder = Path(str(executable).replace("\\", "/")).parent.parent.name
    match = _FREECAD_FOLDER_VERSION.search(folder)
    if not match:
        return False
    words = re.split(r"[^0-9A-Za-z]+", folder[match.end():])
    return any(_PRERELEASE_WORD.fullmatch(word) for word in words if word)


def _freecad_install_order(candidates: list) -> list:
    """@brief Order freecadcmd paths from the most to the least preferred.

    @param candidates freecadcmd paths found on the system.
    @return The paths, highest numeric folder version first; at equal
        version a release before a pre-release; then by path text, as
        `newest_version_first` breaks ties. Unversioned folders come last.
    @note The second sort is stable, so the text tie-break of
        `newest_version_first` survives among installations of the same
        version and the same release state (two pre-releases of one
        version, e.g. «1.1-dev» and «1.1 RC», keep the reverse text order:
        «FreeCAD 1.1-dev» before «FreeCAD 1.1 RC»).
    @note Trailing zero components are dropped before comparing
        (`_comparable_version`): «1.1.0» and «1.1» are the same version,
        otherwise «FreeCAD 1.1.0-dev» would outrank the release «FreeCAD 1.1».
    """
    ordered = newest_version_first(candidates, freecad_folder_version)
    ordered.sort(key=lambda path: (_comparable_version(freecad_folder_version(path)),
                                   not freecad_folder_is_prerelease(path)),
                 reverse=True)
    return ordered


def _comparable_version(name: str) -> tuple:
    """@brief Numeric version without trailing zero components, for equality tests.

    @param name Dotted version such as ``"1.1.0"``, or ``""``.
    @return ``(1, 1)`` for ``"1.1.0"`` and ``"1.1"``; ``()`` when the name is
        not a version, so unversioned folders still sort last.
    """
    version = list(parse_version(name) or ())
    while version and version[-1] == 0:
        version.pop()
    return tuple(version)


def find_freecadcmd() -> str:
    """@brief Locate freecadcmd via FREECAD_CMD_PATH or typical installation folders; raise Cad3DError if absent.

    @return Path of the chosen freecadcmd.
    @throws Cad3DError When no installation is found.
    @note Among several installations the highest NUMERIC folder version
        wins (``FreeCAD 1.10`` over ``FreeCAD 1.9`` over ``FreeCAD 0.21``):
        a text sort ranked ``1.9`` above ``1.10``. At equal version the
        official release beats a pre-release (``FreeCAD 1.1`` over
        ``FreeCAD 1.1-dev``), while a higher number still wins
        (``FreeCAD 1.2-dev`` over ``FreeCAD 1.1``). Folders without a version
        come last; remaining ties are broken by the path text
        (`_freecad_install_order`).

    The search order is the FREECAD_CMD_PATH environment variable first,
    then every installation found under the program roots (per machine and
    per user, `installed_programs.program_roots`) or declared by FreeCAD's
    «Uninstall» registry entries, which cover a folder the user chose; all
    of them are ranked together."""
    from ..services import installed_programs

    env_path = os.environ.get("FREECAD_CMD_PATH")
    if env_path and Path(env_path).is_file():
        return env_path

    candidates = []
    for base in installed_programs.program_roots():
        candidates.extend(glob.glob(f"{base}\\FreeCAD*\\bin\\freecadcmd.exe"))
    candidates.extend(installed_programs.executables_in(
        installed_programs.registered_install_dirs(r"FreeCAD\b"), "freecadcmd.exe"))
    for base in ("/usr/bin", "/usr/local/bin"):
        candidates.extend(glob.glob(f"{base}/freecadcmd"))

    candidates = installed_programs.unique_paths(candidates)
    if candidates:
        return _freecad_install_order(candidates)[0]

    raise Cad3DError(
        tx("freecadcmd non trovato. Installa FreeCAD, oppure imposta la variabile "
           "d'ambiente FREECAD_CMD_PATH con il percorso completo di "
           "freecadcmd.exe.")
    )


#: Margin between the end of a pad and the centre of its silkscreen label,
#: beyond the hole radius: it is the convention by which the 3D lays out the
#: labels (and which contact_zones replicates to mask them). It does not change
#: between contact types: only where the pad ends changes.
SILK_LABEL_MARGIN_MM = 0.55


def castellated_contact_payload(params: CastellatedModuleParams, pin_color_hex: str):
    """@brief Describe every contact of a castellated module for the FreeCAD script.

    @param params Validated module description.
    @param pin_color_hex Colour of every plated feature (same metal everywhere).
    @return (notches, contacts, silk_texts, notes):
        `notches` are the cylinders subtracted from the board; `contacts` the
        plated features, one entry per contact; `silk_texts` the optional
        labels; `notes` human-readable lines about estimated quantities
        (Italian, for the log): params.geometry_notes().
    @note Hole sizes and through-hole positions are those of each side
        (CastellatedModuleParams.side_geometry): each side may declare its own
        half-hole, drill and ring, and an assumed size too large for the pitch
        is reduced there (and reported in `notes`), never here.
    @note No board silkscreen frame any more (user, 2026-09-26): it was a
        rectangle drawn inside the contacts, taken from no document or photo,
        and it read as a real feature of the board.
    @note For each contact style:
        * half_hole -- a notch of radius hole_diameter/2 at half_hole_inset,
          and an edge contact (sleeve + rectangular pads on both faces);
        * half_and_through -- the same, plus the closed hole's notch and, in
          the contact, a `through_hole` entry {x, y, radius, pad_diameter_mm}
          so the script plates it with a barrel and a ring on both faces. The
          entry is new: without it the hole was cut but never plated, and it
          rendered as a small dark dot instead of a gold ring. The contact
          also carries `stadium` {length_mm, width_mm}: ONE continuous gold
          pad per face, from the board edge inward to length_mm, width_mm
          wide (the same continuous_pad the footprint draws), which replaces
          the rectangular edge pads and the separate rings -- so there is no
          bare board between the half-hole and the through-hole;
        * through_hole -- NO edge notch (the board edge stays straight), the
          through-hole's notch, and a contact with edge="through" and
          board_edge set to the side, so the script builds barrel and rings
          and knows which way is "inside" for the label.
    @note Pure function: no FreeCAD, testable on its own.
    """
    half_length = params.body_length / 2
    half_width = params.body_width / 2

    notches = []
    contacts = []
    silk_texts = []
    for placement in pad_positions(params):
        # Hole dimensions of the contact's SIDE: the sides can have different ones.
        geometry = params.contact_geometry(placement)
        radius = geometry.half_hole / 2
        # A castellated hole is not centred on the edge: it is a normal hole
        # drilled near the edge and then cut away, so its centre lies
        # INSIDE the board by a fraction of the diameter.
        inset = geometry.half_hole_inset
        drill_radius = geometry.drill / 2
        label_gap = radius + SILK_LABEL_MARGIN_MM
        if placement.style == CONTACT_THROUGH_HOLE:
            centre = (placement.x, placement.y)
            ring = geometry.ring
            gap = drill_radius + SILK_LABEL_MARGIN_MM
            inward = {"left": (1, 0), "right": (-1, 0), "top": (0, 1), "bottom": (0, -1)}[placement.edge]
            label = (centre[0] + inward[0] * (ring / 2 + gap),
                     centre[1] + inward[1] * (ring / 2 + gap))
            notches.append({"x": centre[0], "y": centre[1], "radius": drill_radius})
            contacts.append({
                "x": centre[0], "y": centre[1], "radius": drill_radius,
                "number": placement.number, "edge": "through",
                "board_edge": placement.edge,
                "pad_length_mm": ring, "pad_width_mm": ring,
                "color_hex": pin_color_hex,
            })
        else:
            pad_len = placement.width if placement.edge in ("left", "right") else placement.height
            pad_w = placement.height if placement.edge in ("left", "right") else placement.width
            # Part of the pad that lies inside the board: it is the visible
            # golden pad, never longer than that part of the footprint land
            # (2026-11-03 second review, G9: a 0.6 mm floor drew gold where
            # the land has none). See CASTELLATED_PAD_MIN_INNER_MM.
            # The overhang the footprint really uses for this contact's side
            # (an assumed one may be reduced to fit a declared land, review I
            # 2026-11-16; per side since 2026-11-17), so the 3D gold matches
            # the copper of the written footprint.
            inner_len = max(pad_len - params.contact_pad_overhang(placement),
                            CASTELLATED_PAD_MIN_INNER_MM)
            if placement.edge == "left":
                centre = (-half_length + inset, placement.y)
                label = (-half_length + inner_len + label_gap, placement.y)
            elif placement.edge == "right":
                centre = (half_length - inset, placement.y)
                label = (half_length - inner_len - label_gap, placement.y)
            elif placement.edge == "top":
                centre = (placement.x, -half_width + inset)
                label = (placement.x, -half_width + inner_len + label_gap)
            else:
                centre = (placement.x, half_width - inset)
                label = (placement.x, half_width - inner_len - label_gap)
            notches.append({"x": centre[0], "y": centre[1], "radius": radius})
            contact = {
                "x": centre[0], "y": centre[1], "radius": radius,
                "number": placement.number, "edge": placement.edge,
                "pad_length_mm": inner_len, "pad_width_mm": pad_w,
                "color_hex": pin_color_hex,
            }
            if placement.style == CONTACT_HALF_AND_THROUGH and geometry.has_thru_holes:
                # The whole hole does not touch the edge: it is the other half of the
                # contact, the one into which a strip is soldered. It must be cut AND
                # plated: same number, same metal, same solid.
                hole_x, hole_y = params.thru_hole_centre(placement)
                notches.append({"x": hole_x, "y": hole_y, "radius": drill_radius})
                contact["through_hole"] = {
                    "x": hole_x, "y": hole_y, "radius": drill_radius,
                    "pad_diameter_mm": geometry.ring,
                }
                # Continuous copper from the edge to past the annular ring, as on the
                # real board: it replaces the edge pad and the rings.
                # Same dimensions as the footprint pad (continuous_pad),
                # measured from the edge inwards: the module has no copper
                # beyond its own edge, the overhang belongs to the motherboard.
                land = continuous_pad(params, placement)
                contact["stadium"] = {"length_mm": land.inner_reach, "width_mm": land.across}
                inward = {"left": (1, 0), "right": (-1, 0), "top": (0, 1), "bottom": (0, -1)}[placement.edge]
                edge_x = centre[0] - inward[0] * inset
                edge_y = centre[1] - inward[1] * inset
                depth = max(inner_len, land.inner_reach) + label_gap
                label = (edge_x + inward[0] * depth, edge_y + inward[1] * depth)
            contacts.append(contact)
        text = params.silk_labels.get(placement.number, "").strip()
        if text and params.show_silk_labels_3d:
            silk_texts.append({
                "x": label[0], "y": label[1], "text": text, "size_mm": 0.7,
                "angle": 0, "color_hex": params.silk_color_hex,
            })

    # The notes on the estimated dimensions (edge distance of the through holes,
    # holes reduced to fit the pitch) are written by the footprint generator:
    # they are the same dimensions, so a single source.
    notes = params.geometry_notes()
    return notches, contacts, silk_texts, notes


def header_side_pitch(side) -> tuple:
    """@brief Pitch of the male header drawn under one castellated side.

    @param side `CastellatedSide` of the module.
    @return (pitch_mm, assumed): the declared pitch and False, or the
        reference 2.54 mm header pitch and True when the side declares none
        (a single contact may have pitch 0: there is no neighbour to measure).
    @note The one place where the substitution is decided: the pins and the
        note that declares the estimate both read it, so they cannot disagree.
    """
    from .header_geometry import REFERENCE_PITCH_MM
    if side.pitch > 0:
        return side.pitch, False
    return REFERENCE_PITCH_MM, True


def header_pitch_notes(params: CastellatedModuleParams) -> list:
    """@brief Notes for every side whose header pitch is the reference, not a declared one.

    @param params Validated module description.
    @return One translated note per side drawn with the assumed pitch, naming
        the side and the pitch; empty when every side declares its pitch.
    @note Project invariant: an estimate that reaches the model is recorded in
        the notes (2026-10-27 review, H7). The note is emitted only for sides
        that actually receive a header pin, so a board drawn without pins
        says nothing about a pitch nobody used.
    """
    placements = iter(pad_positions(params))
    notes = []
    for side in params.sides:
        pitch, assumed = header_side_pitch(side)
        drawn = False
        for _number in side.numbers():
            placement = next(placements)
            if (style_has_through_hole(placement.style)
                    and params.contact_geometry(placement).has_thru_holes):
                drawn = True
        if assumed and drawn:
            notes.append(tx(
                "Pin 3D: il lato {edge} non dichiara un passo (un solo contatto): lo strip "
                "maschio e' disegnato al passo di riferimento {pitch} mm, una stima.",
                edge=side.edge, pitch=f"{pitch:g}"))
    return notes


def castellated_header_pins(params: CastellatedModuleParams):
    """@brief Where a male header can be soldered on a castellated module.

    @param params Validated module description.
    @return (pins, pitches, skipped): `pins` a list of [number, x, y] at the
        CLOSED through-hole centre of every contact that has one (footprint
        coordinates, mm, Y down); `pitches` the declared pitch (mm) of the
        side of each pin, aligned with `pins`; `skipped` the numbers of the
        contacts that have no closed through-hole (half-hole only).
    @note Rule (user decision, 2026-09-26): a strip is soldered only in a real
        through-hole -- contact style through_hole or half_and_through AND a
        declared hole on the contact's side (SideGeometry.has_thru_holes:
        drill and ring > 0, the same condition under which the 3D cuts and
        plates the hole). A half-hole
        alone cannot hold a pin. The centre comes from
        params.thru_hole_centre(), the function the footprint and the 3D
        contacts already use, never from a second formula.
    @note A side with a single contact may declare no pitch (0): the
        reference 2.54 mm header is drawn, which is an estimate.
    """
    placements = iter(pad_positions(params))
    pins, pitches, skipped = [], [], []
    for side in params.sides:
        pitch, _assumed = header_side_pitch(side)
        for _number in side.numbers():
            placement = next(placements)
            if (style_has_through_hole(placement.style)
                    and params.contact_geometry(placement).has_thru_holes):
                x, y = params.thru_hole_centre(placement)
                pins.append([placement.number, x, y])
                pitches.append(pitch)
            else:
                skipped.append(placement.number)
    return pins, pitches, skipped


def header_seating_plan(pins, pitches, flat_contacts) -> tuple:
    """@brief Z lift of the whole STEP model for drawn male headers, with its note.

    @param pins The [number, x, y] that receive a drawn header (empty when no
        header is drawn, e.g. pins switched off).
    @param pitches Declared pitch of every pin, aligned with `pins`, or None
        to infer it from the pins (header_geometry rules).
    @param flat_contacts Numbers of the module's contacts that do NOT get a
        header and are soldered flat on their pads (half-hole castellations).
    @return (lift_mm, notes): the lift the FreeCAD script applies to every
        object, and the translated notes that state it.
    @note User-confirmed seating plane (2026-11-13): with headers under the
        module, KiCad's Z=0 (host top) is the bottom of the plastic spacer, so
        the model is lifted by the spacer height -- a catalogue estimate,
        always said in a note. The lift applies ONLY when every contact is
        header-mounted: a single flat-soldered contact seats the module on
        its pads (lifting would leave those castellations floating above the
        host by the spacer height), so the lift is 0 and a note says the
        headers are drawn but the module rests on its flat contacts.
        No header drawn: lift 0, no note (flat-soldered module as before).
    """
    from .header_geometry import header_seating
    if not pins:
        return 0.0, []
    if flat_contacts:
        return 0.0, [tx(
            "Modello STEP non sollevato: i pettini sono disegnati, ma {count} contatti "
            "({numbers}) si saldano in piano, quindi il modulo appoggia sui contatti "
            "piatti e non sul distanziale del pettine.",
            count=len(flat_contacts), numbers=", ".join(str(n) for n in flat_contacts))]
    lift, pitch = header_seating(pins, pitches)
    return lift, [tx(
        "Modello STEP sollevato di {mm} mm: altezza del distanziale del pettine "
        "stimata da catalogo (passo {pitch} mm).",
        mm=f"{lift:.2f}", pitch=f"{pitch:g}")]


def component_payloads(components, board_length: float, board_width: float,
                       height_cap: float, *, centre=(0.0, 0.0),
                       photo_scale_px_per_mm: Optional[float] = None):
    """@brief Turn ComponentBox rows into the FreeCAD component payload, one policy for every board.

    @param components ComponentBox-like objects, coordinates in mm relative to
        the board centre (X right, Y down), rotation in degrees (any angle).
    @param board_length Board size along X, mm.
    @param board_width Board size along Y, mm.
    @param height_cap Maximum component height above the PCB, mm (body
        height minus PCB thickness); ignored when not > 0.
    @param centre Board centre in the payload frame, mm; added to every
        component position after placement.
    @param photo_scale_px_per_mm Calibrated photo scale, used for the
        overhang tolerance when a component carries none of its own.
    @return (payloads, notes, height_notes): payload dictionaries (with
        `source_row`, the index in `components`), localized notes about
        excluded, moved or overhanging bodies, and (payload, note) pairs
        for heights reduced to the cap, to be reported only for bodies
        built as approximate shapes (see attach_library_models).
    @note Excluded components are always noted, never dropped silently. An
        edge-mating connector keeps its measured centre (it may project).
        A reduced height is an estimate corrected, so it is reported.
    """
    payloads, notes, height_notes = [], [], []
    for source_row, component in enumerate(components):
        if not has_finite_geometry(component):
            notes.append(tx("Componente {name}: posizione, rotazione o quote non "
                            "finite, escluso.", name=component.name))
            continue
        if not component.is_usable():
            notes.append(tx("Componente {name}: dimensioni non valide, escluso.",
                            name=component.name))
            continue
        # An observed edge-mating connector can legitimately project beyond
        # the PCB. Do not move its measured centre to fit the entire envelope.
        if component.mating == "edge":
            x, y = component.x, component.y
        else:
            # The uncertainty of the overhang is that of two edges measured
            # on the same photo: the body edge and the board edge.
            edge_mm, source = component_edge_uncertainty(component, photo_scale_px_per_mm)
            tolerance = side_uncertainty_mm(edge_mm)
            x, y, kept_x, kept_y = place_component(
                component.x, component.y, component.length, component.width,
                component.rotation, board_length, board_width, tolerance,
            )
            if abs(x - component.x) > 1e-9 or abs(y - component.y) > 1e-9:
                notes.append(tx(
                    "Componente {name}: centro spostato da ({x0:.2f}, {y0:.2f}) a "
                    "({x1:.2f}, {y1:.2f}) mm per restare dentro il modulo.",
                    name=component.name, x0=component.x, y0=component.y, x1=x, y1=y))
            if kept_x or kept_y:
                notes.append(tx(
                    "Componente {name}: sporge dal bordo del modulo di {overhang:.2f} mm, "
                    "piu' dell'incertezza di misura ({tolerance:.2f} mm, {basis}): "
                    "lasciato dove e' stato misurato.",
                    name=component.name, overhang=max(kept_x, kept_y),
                    tolerance=tolerance, basis=_uncertainty_basis(source)))
        height = component.height
        height_note = None
        if 0 < height_cap < component.height:
            height = height_cap
            height_note = tx(
                "Componente {name}: altezza stimata {height:.2f} mm ridotta a {cap:.2f} mm "
                "(altezza del corpo meno lo spessore del PCB).",
                name=component.name, height=component.height, cap=height_cap)
        render_kind = component.kind
        if render_kind == "generic" and component.detected_kind:
            render_kind = component.detected_kind
        if (component.detected_kind and render_kind in {"ic_soic", "ic_qfn"}
                and not component.terminal_geometry):
            # A verified family still does not establish terminal count/pitch.
            # Manually selected legacy packages have no photographic hint.
            render_kind = "ic"
        payloads.append({
            "source_row": source_row,
            "name": component.name,
            "kind": render_kind,
            "x": centre[0] + x, "y": centre[1] + y,
            "length_mm": component.length, "width_mm": component.width,
            "height_mm": height,
            "color_hex": component.color_hex, "marking": component.marking,
            "rotation_deg": component.rotation,
            "pin_count": component.pin_count,
            "pin_count_confidence": component.pin_count_confidence,
            "pin_count_source": component.pin_count_source,
            "pins_by_side": component.pins_by_side,
            # Same sides in the builder's local frame (long axis on
            # X, before the rotation): it is from here that the leads are drawn.
            "lead_sides_local": local_lead_sides(component.pins_by_side, component.rotation),
            "terminal_geometry": component.terminal_geometry,
            "package": component.package,
            "detected_kind": component.detected_kind,
            "mating": component.mating,
            "bbox_basis": component.bbox_basis,
            "package_evidence": component.package_evidence,
            "model_selection": component.model_selection,
            "model_match": component.model_match,
            **_model_placement(component),
            **_match_evidence(component),
            **_identity_and_provenance(component),
        })
        if height_note:
            height_notes.append((payloads[-1], height_note))
    return payloads, notes, height_notes


def attach_library_models(components, height_notes, notes, report, *,
                          model_progress=None, cancel=None) -> None:
    """@brief Attach KiCad library models to component payloads, falling back to approximate shapes.

    @param components Payloads from component_payloads, updated in place.
    @param height_notes (payload, note) pairs from component_payloads.
    @param notes List that receives the height notes still relevant.
    @param report Callback for model-matching messages.
    @param model_progress Optional progress callback of the matching.
    @param cancel Optional threading.Event that aborts the work.
    @throws Cad3DCancelled When the user cancels.
    @note The library is an extra, never a requirement: any other error is
        reported and every body is built as an approximate shape. The
        resolution runs here, not inside FreeCAD: measuring a model needs its
        own FreeCAD process, which cannot be started from inside the one
        building the solid.
    @note A reduced height is reported only for bodies without a library
        model: a body that receives one is imported at the model's height
        (point 66c, user decision of 2026-09-26). If that import then fails,
        FreeCAD falls back to the capped shape, and the body is already
        flagged as a failed import.
    @note All or nothing (2026-11-16 review, R10-7): `attach_models` edits the
        payloads one by one, so an error half-way used to leave some bodies
        with a model and the others without, while the message announced
        approximate shapes for all. On an error every payload is put back as
        it was before the call, which is what the message says.
    """
    snapshot = _payload_snapshot(components)
    try:
        from .kicad_models import attach_models
        # The channel is passed ONLY when present, as for `run_logged`: a
        # replacement of `attach_models` written before this parameter
        # must not make a good generation fail.
        attach_models(components, log=report, progress=model_progress,
                      **({"cancel": cancel} if cancel is not None else {}))
    except ProcessCancelled as exc:
        # The give-up is NOT a defect of the 3D library: if it ended in the branch
        # below, it would be announced as «libreria non utilizzabile» (library not
        # usable) and the construction of the solid would start anyway.
        raise Cad3DCancelled() from exc
    except Exception as exc:  # noqa: BLE001 - the library is an extra, never a requirement
        _restore_payloads(components, snapshot)
        report(tx("Libreria 3D KiCad non utilizzabile ({exc}); si usano le forme "
                  "approssimate.",
                  exc=exc))
    notes.extend(note for rendered, note in height_notes
                 if not rendered.get("model_path"))


def _payload_snapshot(components) -> list:
    """Deep copies of the component payloads, to undo a half-done model attachment."""
    import copy
    snapshot = []
    for component in components:
        try:
            snapshot.append(copy.deepcopy(component))
        except Exception:  # noqa: BLE001 - an uncopiable value: fall back to the top level
            snapshot.append(dict(component) if isinstance(component, dict) else component)
    return snapshot


def _restore_payloads(components, snapshot) -> None:
    """Put every payload dict back in place to its snapshot (same objects, old content)."""
    for component, before in zip(components, snapshot):
        if isinstance(component, dict) and isinstance(before, dict):
            component.clear()
            component.update(before)


def reused_height_notes(height_notes, reused) -> list:
    """@brief Height notes still relevant when the model choices come from a snapshot.

    @param height_notes (payload, note) pairs from `component_payloads` of
        THIS run (fresh payloads, without model paths).
    @param reused Component payloads loaded from `HeaderModelReuse`, with the
        model paths chosen by the run that saved them.
    @return The notes `attach_library_models` would have kept: a body with no
        library model in the snapshot keeps its "reduced estimated height"
        note; one that received a model is imported at the model's height and
        gets none.
    @note Fresh and reused payloads are paired by `source_row` (the index in
        the component list, stable because the snapshot is valid only for the
        same components), falling back to the position in the list. A fresh
        body with no counterpart keeps its note: a correction of an estimate
        is never dropped for lack of evidence that it no longer applies.
    """
    by_row = {}
    for index, component in enumerate(reused or []):
        if isinstance(component, dict):
            by_row.setdefault(component.get("source_row", index), component)
    kept = []
    for fresh, note in height_notes:
        match = by_row.get(fresh.get("source_row"))
        if not (isinstance(match, dict) and match.get("model_path")):
            kept.append(note)
    return kept


def resolve_or_reuse_models(reuse, components, height_notes, notes, report, *,
                            progress=None, model_progress=None, cancel=None) -> list:
    """@brief Attach library models, or reuse the snapshot of a headers-only change.

    @param reuse HeaderModelReuse of this generation.
    @param components Fresh payloads from `component_payloads`.
    @param height_notes (payload, note) pairs from `component_payloads`.
    @param notes List receiving the height notes still relevant.
    @param report Callback for model-resolution messages.
    @param progress Optional progress callback; receives REUSE_PROGRESS on reuse.
    @param model_progress Optional progress callback of the matching.
    @param cancel Optional threading.Event that aborts the matching.
    @return The payloads to build: the fresh ones, now resolved, or the reused ones.
    @throws Cad3DCancelled When the user cancels the matching.
    @note Both paths produce the same notes: on reuse the model-resolution
        messages saved with the snapshot are reported again, and the height
        notes are filtered by the reused model paths (`reused_height_notes`),
        so a headers-only regeneration never silently loses the
        "estimated height reduced" correction.
    """
    previous = reuse.load()
    if previous is None:
        attach_library_models(components, height_notes, notes, report,
                              model_progress=model_progress, cancel=cancel)
        return components
    if progress:
        progress(REUSE_PROGRESS)
    for message in reuse.notes:
        report(message)
    notes.extend(reused_height_notes(height_notes, previous))
    return reused_with_current_declarations(previous, components)


def reused_with_current_declarations(reused, fresh) -> list:
    """@brief Give the payloads of a reused snapshot the identity and provenance the rows have NOW.

    @param reused Component payloads loaded from `HeaderModelReuse`, changed
        in place (a list read from the snapshot file, owned by the caller).
    @param fresh Payloads of this run (`component_payloads`), each with its
        `source_row`.
    @return `reused`, every entry carrying the `PAYLOAD_UID_FIELD` and
        `PAYLOAD_HEIGHT_PROVENANCE_FIELD` of the fresh payload with the same
        `source_row`, or neither when that payload has none.
    @note The reuse key leaves identity and provenance out
        (`header_reuse._physical_inputs`): they do not change the solid, so
        a snapshot stays valid when they change. What the snapshot saved
        about them is therefore the PREVIOUS run's -- a uid given to a row
        since, a height declared measured since -- and the preview file and
        the STEP header's estimate line must say what the project declares
        now. Pairing is by an explicit int `source_row` only: the snapshot
        is valid for the same components, so each row has one payload on
        each side. A reused entry with no fresh counterpart (no row, or a
        payload the matching added) keeps neither field: nothing current
        states them.
    """
    by_row = {}
    for payload in fresh or ():
        row = payload.get("source_row") if isinstance(payload, dict) else None
        if type(row) is int:
            by_row.setdefault(row, payload)
    for payload in reused or ():
        if not isinstance(payload, dict):
            continue
        row = payload.get("source_row")
        current = by_row.get(row) if type(row) is int else None
        for field in (PAYLOAD_UID_FIELD, PAYLOAD_HEIGHT_PROVENANCE_FIELD):
            if isinstance(current, dict) and field in current:
                # A copy: the reused payload must not share the fresh dict.
                payload[field] = json.loads(json.dumps(current[field]))
            else:
                payload.pop(field, None)
    return reused


def generate_castellated_3d_model(
    params: CastellatedModuleParams,
    body: Body3DParams,
    output_dir: Path,
    freecadcmd_path: Optional[str] = None,
    fillets: Optional[list] = None,
    face_texts: Optional[list] = None,
    font_file: str = DEFAULT_FONT_FILE,
    progress=None,
    model_progress=None,
    cancel=None,
    photo_scale_px_per_mm: Optional[float] = None,
) -> dict:
    """@brief Generate the 3D model of a castellated module as a real PCB.

    What is seen on a real module, and what is reconstructed here:

    * the **PCB** -- FR4 substrate between two solder-mask layers,
      `pcb_thickness` thick, with the half-holes cut on the edge of the sides
      that have them only (`CastellatedSide.contact_style`): a through_hole
      side has a straight edge;
    * the **contacts**: plated hole (sleeve) plus the gold pad on the top and
      bottom faces, so they are visible from both sides; the through-hole is
      plated the same way, with a ring on both faces; a half_and_through
      contact is ONE continuous gold pad from the edge to beyond the ring,
      as on the real board (see castellated_contact_payload);
    * the **silkscreen**: label next to each contact (from `silk_labels`) and
      the edge frame;
    * the **components** read from the photo, each with the shape of its
      type (SOIC with leads, filleted transformer, LED with lens...); the
      marking read from the photo is NOT printed on top, unless
      `body.show_markings_3d` asks for it: the standard path produces generic
      volumes without writing.

    There are no cylindrical pins: the contacts are half-holes and
    through-holes. With `body.show_pins_3d` every contact that has a closed
    through-hole receives a male header strip soldered underneath (see
    castellated_header_pins and header_geometry); half-hole-only contacts
    stay without one, and a note says so when the board has both kinds.
    The notes of the result say where the edge distance of the through-holes
    comes from, and whether it is an estimate.

    @param params Validated castellated module description (contacts, sides,
        components, PCB thickness).
    @param body Body parameters: total height, colours and the
        show_pins_3d/show_markings_3d choices; the height of the PCB itself
        is `params.pcb_thickness`. An optional attribute `height_declared`
        set to False says the total height is not documented: then no
        estimated «Componenti» block is built when the photo gave no bodies.
    @param output_dir Project directory receiving the `.3dshapes` folder.
    @param freecadcmd_path Explicit freecadcmd executable; None looks it up.
    @param fillets EdgeFilletAnnotation list applied to the board before the
        export, or None.
    @param face_texts FaceTextAnnotation list printed on the board faces, or
        None.
    @param font_file TrueType font used for every text solid.
    @param progress Optional callable receiving one status line at a time.
    @param model_progress Optional callback(done, total) of the KiCad model
        matching of the components.
    @param cancel Cancellation channel (see `_run_freecad`): a
        `threading.Event` that whoever started the job sets to stop it.
    @param photo_scale_px_per_mm Scale of the calibrated photo the component
        positions come from, when known: the measurement uncertainty is
        derived from it (see `measurement_uncertainty`). A component carrying
        its own (`measurement_uncertainty_mm` or `photo_scale_px_per_mm` in
        its evidence) uses that one. With neither, a declared fallback is
        used and the note says so. A body sticking out of the edge by more
        than the uncertainty stays where it was measured (note in the log);
        one sticking out by less is moved back inside (see
        `place_component`). Edge-mating connectors (`mating == "edge"`) are
        never moved.
    @return The `_run_freecad` result ({"step_path", "wrl_path", ...}) with
        the placement, height, pin and matching notes appended.
    @throws Cad3DError When freecadcmd is missing, the FreeCAD script fails
        or the job is stopped on request.
    """
    params.validate()

    notches, contacts, silk_texts, inset_notes = castellated_contact_payload(
        params, body.pin_color_hex)

    # Male strips only in real through holes (user decision,
    # 2026-09-26). With no pins to show the payload stays as before:
    # no pins and no style.
    header_pins, header_pitches, header_skipped = (
        castellated_header_pins(params) if getattr(body, "show_pins_3d", True) else ([], [], []))
    # Seating plane: lifted onto the spacer only when every contact carries
    # a header; any half-hole-only contact seats the module flat.
    seating_lift, seating_notes = header_seating_plan(
        header_pins, header_pitches, header_skipped)
    header_payload = ({"pin_style": "male_header", "header_pitches": header_pitches,
                       "header_seating_lift_mm": seating_lift}
                      if header_pins else {})
    # An assumed pitch is an estimate: said in the notes, never silent.
    header_notes = header_pitch_notes(params) if header_pins else []
    if header_pins and header_skipped:
        header_notes.append(tx(
            "Pin 3D: {count} contatti a solo mezzo foro ({numbers}) restano senza pin "
            "maschio, perche' uno strip si salda solo in un foro passante.",
            count=len(header_skipped), numbers=", ".join(header_skipped)))
    header_notes += seating_notes

    # The body is the module's PCB; the total height of `body` stays the
    # reference for the component block when there is no photo.
    pcb = replace(body, height_mm=params.pcb_thickness)
    component_height = body.height_mm - params.pcb_thickness

    # Every value changed here (centre moved inside the module, estimated
    # height reduced) is a correction of an estimate: it must be stated, not
    # done silently (project rule on estimated heights).
    components, placement_notes, height_notes = component_payloads(
        params.components, params.body_length, params.body_width, component_height,
        photo_scale_px_per_mm=photo_scale_px_per_mm)

    extra_boxes = []
    block_notes = []
    inset_c = params.component_inset
    # Provenance of the module's TOTAL height (2026-11-03 review). Neither
    # Body3DParams nor the module parameters record it today, so a caller
    # that knows the height is NOT documented (a placeholder left in the
    # field) declares it with `height_declared = False` on the body, and the
    # block is not built: without a declared or estimated height it would be
    # an invented volume (project rule). The main window sets it from the
    # body-height field (False while the field still holds its placeholder);
    # None -- a caller that does not know, such as a script -- keeps the
    # block, always with the note that states it is an estimate. The
    # GUI already passes a total height equal to the PCB thickness when the
    # analysis found none, which leaves no block (height 0) on its own.
    height_declared = getattr(body, "height_declared", None)
    if not components and component_height > 0 and height_declared is False:
        block_notes.append(tx(
            "Blocco «Componenti» non costruito: l'altezza totale del modulo non e' "
            "dichiarata dai documenti ne' stimata dalla foto."))
    elif (not components and component_height > 0
            and params.body_length > 2 * inset_c and params.body_width > 2 * inset_c):
        # Without the component list the single block remains: it approximates
        # the envelope, which is still better than a bare slab. It is an
        # ESTIMATED volume, never a measured one, and the note says so.
        block_notes.append(tx(
            "Blocco «Componenti»: volume stimato, non misurato -- la foto non ha fornito "
            "componenti; ingombro del modulo ridotto di {inset} mm per lato, alto "
            "{height} mm (altezza totale {total} mm meno lo spessore PCB {pcb} mm).",
            inset=f"{inset_c:g}", height=f"{component_height:.2f}",
            total=f"{body.height_mm:g}", pcb=f"{params.pcb_thickness:g}"))
        extra_boxes.append({
            "name": "Componenti",
            "x": -params.body_length / 2 + inset_c,
            "y": -params.body_width / 2 + inset_c,
            "z": params.pcb_thickness,
            "length_mm": params.body_length - 2 * inset_c,
            "width_mm": params.body_width - 2 * inset_c,
            "height_mm": component_height,
            "color_hex": params.component_color_hex,
        })

    # Real 3D models from the KiCad library, when the package is known and
    # the envelope confirms it (see `attach_library_models`).
    model_notes = []
    def report_model(message):
        model_notes.append(message)
        if progress:
            progress(message)
    reuse = HeaderModelReuse(output_dir, params, body,
        [fillets, face_texts, font_file, photo_scale_px_per_mm])
    components = resolve_or_reuse_models(
        reuse, components, height_notes, placement_notes, report_model,
        progress=progress, model_progress=model_progress, cancel=cancel)

    # Detected BEFORE calling FreeCAD: it is a geometric check on data
    # already prepared, there is no need to build the solid to notice it, and so
    # the warning arrives even if the overlap makes one of the shapes fail
    # (clashing fillet/cut) further on in the script. AFTER the
    # matching, though: that is where the hypotheses of the detector alone are
    # excluded from the 3D, and a body that will not be built overlaps
    # nothing.
    overlap_warnings = find_overlapping_components(_rendered(components))

    from ..services.model_choices import save_candidate_report
    candidate_report = save_candidate_report(output_dir, components)
    result = _run_freecad(
        params.name, header_pins, pcb, output_dir,
        freecadcmd_path=freecadcmd_path, fillets=fillets, face_texts=face_texts,
        font_file=font_file, notches=notches, extra_boxes=extra_boxes,
        edge_contacts=contacts,
        progress=progress,
        cancel=cancel,
        extra_payload={
            "substrate": {"color_hex": params.substrate_color_hex, "mask_thickness_mm": 0.02},
            "silk_texts": silk_texts,
            "silk_color_hex": params.silk_color_hex,
            "components": components,
            **header_payload,
        },
    )
    result["warnings"] = overlap_warnings + result["warnings"]
    result["candidate_report_path"] = candidate_report
    _reconcile_model_imports(result, components, output_dir)
    # Informative annotations, distinct from warnings: they tell how many real
    # models were used. Without them, the outcome of the resolution does not
    # reach the user and the mechanism seems not to have kicked in.
    result["notes"] = ([] if progress else model_notes) + list(result.get("notes", []))
    # The provenance of the edge distance of the through holes is not a
    # detail: when it is an estimate it must reach the user, always.
    result["notes"] = (inset_notes + header_notes + placement_notes + block_notes
                       + result["notes"])
    reuse.save(components, result, notes=model_notes)
    return result


def _rendered(components):
    """Components that the FreeCAD script will actually build."""
    return [component for component in components
            if component.get("render_3d", True) is not False]

def generate_3d_model(
    pin_params: PinHeaderParams,
    body: Body3DParams,
    output_dir: Path,
    freecadcmd_path: Optional[str] = None,
    fillets: Optional[list] = None,
    face_texts: Optional[list] = None,
    font_file: str = DEFAULT_FONT_FILE,
    progress=None,
    model_progress=None,
    cancel=None,
) -> dict:
    """@brief Generate the STEP (and best-effort WRL) model of a pin header body in output_dir.

    Writes <Name>.step (and best-effort <Name>.wrl) in output_dir/<Name>.3dshapes/.

    @param pin_params Pin grid of the header; validated here.
    @param body Body dimensions, colours and the populated-board options.
    @param output_dir Project directory receiving the `.3dshapes` folder.
    @param freecadcmd_path Explicit freecadcmd executable; None looks it up.
    @param fillets EdgeFilletAnnotation list (kicadgen.cad3d.annotations)
        applied to the body before the export, first and in order.
    @param face_texts FaceTextAnnotation list laid on the resulting faces
        after the fillets.
    @param font_file TrueType font used for every text solid.
    @param progress Optional callable receiving one status line at a time.
    @param model_progress Optional callback(done, total) of the KiCad model
        matching, used only for a populated board.
    @param cancel Cancellation channel (see `_run_freecad`).
    @return {"step_path": Path, "wrl_path": Path | None}.
    @throws Cad3DError For application problems (freecadcmd missing, FreeCAD
        script failed, interruption requested by the user), with the
        freecadcmd output included for debugging.
    """
    pin_params.validate()
    pins = [[pin, x, y] for pin, x, y in pin_positions(pin_params)]
    if body.populated_board or body.components:
        return _generate_populated_tht(pin_params, body, pins, output_dir,
            freecadcmd_path=freecadcmd_path, fillets=fillets, face_texts=face_texts,
            font_file=font_file, progress=progress, model_progress=model_progress,
            cancel=cancel)
    return _run_freecad(
        pin_params.name, pins, body, output_dir,
        freecadcmd_path=freecadcmd_path, fillets=fillets, face_texts=face_texts,
        font_file=font_file,
        progress=progress,
        cancel=cancel,
    )


def generate_single_package_3d_model(
    package: PackageGeometry,
    body: Body3DParams,
    output_dir: Path,
    freecadcmd_path: Optional[str] = None,
    fillets: Optional[list] = None,
    face_texts: Optional[list] = None,
    font_file: str = DEFAULT_FONT_FILE,
    progress=None,
    model_progress=None,
    cancel=None,
    photo_scale_px_per_mm=None,
) -> dict:
    """@brief Build a generic single-part solid directly from its package geometry.

    @param package Explicit pad geometry of the part (THT and/or SMD pins).
    @param body Colours and fallback dimensions when the package gives none.
        An optional attribute `lead_diameter_mm` (not a dataclass field, so
        the recorded body of existing projects is unchanged) carries the lead
        diameter quoted by the documents; without it the leads are estimated
        from the smallest hole (`single_part_lead_diameter`).
    @param output_dir Project directory receiving the `.3dshapes` folder.
    @param freecadcmd_path Explicit freecadcmd executable; None looks it up.
    @param fillets EdgeFilletAnnotation list applied to the body, or None.
    @param face_texts FaceTextAnnotation list laid on the body faces, or None.
    @param font_file TrueType font used for every text solid.
    @param progress Optional callable receiving one status line at a time.
    @param model_progress Accepted for signature compatibility with the other
        generators; this path performs no model matching.
    @param cancel Cancellation channel (see `_run_freecad`).
    @param photo_scale_px_per_mm Accepted for signature compatibility; a
        single part has no photographic placement to tolerate.
    @return The `_run_freecad` result with a generic-model note appended.
    @note The body box turns with the package: `orientation_deg` (KiCad
        convention, any angle) is applied to the body about the footprint
        origin, exactly as `pins_seen_from_top` applies it to the pads and
        the footprint applies it to the F.Fab outline. Pin-number labels are
        placed in the body's own frame and turn with it. At 0 degrees the
        FreeCAD payload is the previous one, field for field.

    This path intentionally makes no KiCad library, archive, or model-match
    calls. Through-hole leads are cylindrical approximations; SMD terminals
    are thin boxes sized from their land geometry until source documents give
    more precise terminal dimensions.
    """
    pins = package.pins_seen_from_top()
    length = package.body_length_mm or body.length_mm
    width = package.body_width_mm or body.width_mm
    height = package.body_height_mm or body.height_mm
    centered = replace(body, length_mm=length, width_mm=width, height_mm=height,
                       offset_x_mm=-length / 2, offset_y_mm=-width / 2,
                       components=[], populated_board=False, show_pins_3d=True)
    leads = []
    terminals = []
    drills = []
    for pin in pins:
        if pin.pad_type == "thru_hole":
            # A lead is modelled as a round pin of the first hole side: a
            # slotted pad (`drill_length_mm`) gets no flat tab in 3D.
            drills.append(float(pin.drill_mm))
            leads.append([str(pin.number), pin.x_mm, pin.y_mm])
        elif pin.pad_type == "smd":
            terminals.append({
                "name": f"Terminal_{pin.number}",
                "x": pin.x_mm - pin.pad_length_mm / 2,
                "y": pin.y_mm - pin.pad_width_mm / 2,
                # On the board surface, under the body: a terminal below
                # z = 0 would sit inside the PCB in KiCad's viewer (review B).
                "z": 0.0,
                "length_mm": pin.pad_length_mm,
                "width_mm": pin.pad_width_mm,
                "height_mm": SMD_TERMINAL_THICKNESS_MM,
                "rotation_deg": pin.rotation_deg,
                "color_hex": body.pin_color_hex,
            })
    lead_notes = []
    if leads:
        # One lead diameter for the whole part (the FreeCAD payload has one):
        # the documents' quoted diameter when it fits the smallest hole, the
        # declared estimate from that hole otherwise (`single_part_lead_diameter`).
        diameter, lead_note = single_part_lead_diameter(
            getattr(body, "lead_diameter_mm", None), drills)
        centered = replace(centered, pin_diameter_mm=diameter)
        if lead_note:
            lead_notes.append(lead_note)
    texts = list(face_texts or [])
    turn = _normal_degrees(package.orientation_deg)
    if body.pin_numbers_3d and leads:
        # The labels lie on the body, which is described in its own frame
        # and turned by FreeCAD: place them from the leads seen in that frame.
        texts.extend(pin_number_labels(
            [(n, *body_frame_point(x, y, turn)) for n, x, y in leads], centered))
    if progress:
        progress(tx("Modello STEP generico del componente: nessuna ricerca nelle librerie KiCad."))
    result = _run_freecad(
        package.name or "Package", leads, centered, output_dir,
        freecadcmd_path=freecadcmd_path, fillets=fillets, face_texts=texts,
        font_file=font_file, extra_boxes=terminals, progress=progress, cancel=cancel,
        body_rotation_deg=turn,
    )
    result.setdefault("notes", []).append(tx(
        "Corpo package generico. Terminali THT cilindrici e terminali SMD ricavati dai pad: "
        "verificare quote e forma sui documenti del componente."))
    result["notes"].extend(lead_notes)
    return result


def single_part_lead_diameter(declared, drills) -> tuple:
    """@brief Diameter of the lead cylinders of a single through-hole part, with its provenance.

    @param declared Lead diameter quoted by the documents, in mm
        (`lead_diameter_mm` of the extraction), or None.
    @param drills Drill diameters of the part's through-hole pads, in mm (non-empty).
    @return (diameter in mm, note or None). The quoted diameter is used as
        it is when it is a positive finite number smaller than the smallest
        hole; otherwise the lead is ESTIMATED as `LEAD_OF_DRILL_FRACTION` of
        the smallest hole, capped at `LEAD_MAX_DIAMETER_MM`, and a quoted
        value that does not fit the hole is reported in the note.
    @note 2026-11-03 second review, G6: the quoted diameter was read from the
        documents but never reached the solid, which always drew the
        estimate -- 0.8 mm for a power relay or terminal block whose leads
        are quoted at 1.0-1.5 mm. The smallest hole bounds the quoted value
        because ONE diameter is drawn for every lead: a lead wider than any
        hole of the part would not go through it.
    """
    smallest = min(float(value) for value in drills)
    value = positive_number(declared)
    if value is not None and value < smallest:
        return value, None
    estimate = min(smallest * LEAD_OF_DRILL_FRACTION, LEAD_MAX_DIAMETER_MM)
    if value is None:
        return estimate, None
    return estimate, tx(
        "Diametro dei terminali dichiarato ({lead} mm) non minore del foro piu' piccolo "
        "({drill} mm): nel modello STEP i terminali hanno il diametro stimato dal foro "
        "({estimate} mm).", lead=f"{value:g}", drill=f"{smallest:g}", estimate=f"{estimate:.2f}")


def _normal_degrees(angle) -> float:
    """Map an angle to [0, 360) degrees, with exact 0 for every full turn and no -0."""
    value = round(float(angle) % 360.0, 9)
    return 0.0 if value in (0.0, 360.0) else value + 0.0


def body_frame_point(x: float, y: float, turn_deg: float) -> tuple[float, float]:
    """@brief Bring a footprint point into the frame of a body turned by `turn_deg`.

    @param x Point X in footprint coordinates (Y down), mm.
    @param y Point Y in footprint coordinates, mm.
    @param turn_deg Body turn about the origin, KiCad convention (degrees
        counter-clockwise on screen), any angle.
    @return (x, y) in the body's axis-aligned frame, mm: the inverse of the
        rotation `PackageGeometry.pins_seen_from_top` applies, so turning the
        result by `turn_deg` gives the input back. 0 returns the input as is.
    """
    if not turn_deg:
        return x, y
    angle = math.radians(turn_deg)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    # Inverse of (x cos + y sin, -x sin + y cos): rotate by -turn_deg.
    return (round(x * cos_a - y * sin_a, 9) + 0.0, round(x * sin_a + y * cos_a, 9) + 0.0)


#: Lead diameter of a generic through-hole part as a fraction of its hole:
#: an ESTIMATE (a hole is usually the lead plus 0.2-0.3 mm) used only to draw
#: the lead cylinders of a part whose documents give no lead size
#: (`single_part_lead_diameter`); a quoted diameter replaces it.
LEAD_OF_DRILL_FRACTION = 0.65
#: Largest ESTIMATED lead diameter, in mm. DECLARED FALLBACK, not a physical
#: limit: power relays and terminal blocks have leads of 1.0-1.5 mm, and a
#: quoted diameter is never capped. It only keeps a guess on the thin side
#: (a signal lead) when the documents are silent, so an estimated lead never
#: looks thicker than the real one.
LEAD_MAX_DIAMETER_MM = 0.8
#: Thickness, in mm, of the box standing for an SMD terminal on the board.
SMD_TERMINAL_THICKNESS_MM = 0.04
#: Glyph width of the FreeCAD font as a fraction of the font size: an
#: ESTIMATE used only to keep a label clear of its pin and inside the body
#: (Arial digits are about 0.55 of the size; 0.65 leaves a margin). A label
#: is silkscreen, so a few tenths of a millimetre either way change nothing.
GLYPH_WIDTH_FRACTION = 0.65
#: Gap, in mm, between the edge of a lead and its printed number.
PIN_LABEL_GAP_MM = 0.25
#: Largest font size, in mm, of a pin number on the bottom face.
PIN_LABEL_MAX_SIZE_MM = 1.0


#: Below this font size a pin number is a smudge; a label is still placed
#: (the user asked for numbers) but never smaller.
PIN_LABEL_MIN_SIZE_MM = 0.3


def pin_number_labels(leads, body: Body3DParams) -> list:
    """@brief Pin numbers on the bottom face, one beside each lead of any single part.

    @param leads (number, x_mm, y_mm) of every lead, footprint coordinates.
    @param body Body dimensions, offset and lead diameter.
    @return FaceTextAnnotation list on face «bottom», one per lead, centred
        beside it; empty without leads.
    @note Placement rule, the same for every part: the label moves from the
        lead along the axis with fewer distinct lead coordinates (Y for a
        DIP-style module and for a single row, X for a single column),
        towards the body centre, or towards the farther edge when the lead
        lies on the centre line. The room is measured to the NEAREST obstacle
        in that direction: the midpoint to the next line of leads, or the
        body edge (review B of 2026-10-10: measured to the centre, a centred
        single row always got the smallest size). The font size is the
        largest of PIN_LABEL_MAX_SIZE_MM that keeps the longest number, at
        GLYPH_WIDTH_FRACTION, within that room AND within the spacing of the
        neighbouring leads on the other axis, so labels never overlap each
        other; never below PIN_LABEL_MIN_SIZE_MM. The label is then clamped
        inside the body outline. Numbers only, no names.
    """
    leads = [(number, float(x), float(y)) for number, x, y in leads]
    if not leads:
        return []
    xs = sorted({round(x, 6) for _, x, _ in leads})
    ys = sorted({round(y, 6) for _, _, y in leads})
    along_y = len(ys) <= len(xs)
    lines = ys if along_y else xs                 # lead lines along the travel axis
    across = xs if along_y else ys                # neighbours on the other axis
    across_gap = min(b - a for a, b in zip(across, across[1:])) if len(across) > 1 else None
    low = body.offset_y_mm if along_y else body.offset_x_mm
    high = low + (body.width_mm if along_y else body.length_mm)
    centre = (low + high) / 2
    lead_r = body.pin_diameter_mm / 2
    longest = max(len(str(number)) for number, _, _ in leads)
    width_per_mm = GLYPH_WIDTH_FRACTION * longest   # label width per mm of size
    labels = []
    for number, x, y in leads:
        c = y if along_y else x
        if abs(c - centre) < 1e-6:
            direction = 1.0 if high - c >= c - low else -1.0
        else:
            direction = 1.0 if c < centre else -1.0
        beyond = [v for v in lines if (v - c) * direction > 1e-6]
        limit = ((c + min(beyond, key=lambda v: abs(v - c))) / 2 if beyond
                 else (high if direction > 0 else low))
        room = abs(limit - c) - lead_r - PIN_LABEL_GAP_MM
        # Extent along the travel axis: the label height when moving along
        # Y, its width when moving along X; the other extent must fit
        # between neighbouring leads.
        travel_per_mm = 1.0 if along_y else width_per_mm
        across_per_mm = width_per_mm if along_y else 1.0
        size = min(PIN_LABEL_MAX_SIZE_MM, room / travel_per_mm)
        if across_gap is not None:
            size = min(size, (across_gap - 2 * PIN_LABEL_GAP_MM) / across_per_mm)
        size = max(PIN_LABEL_MIN_SIZE_MM, size)
        half_w = width_per_mm * size / 2
        half_h = size / 2
        if along_y:
            ax, ay = x, y + direction * (lead_r + PIN_LABEL_GAP_MM + half_h)
        else:
            ax, ay = x + direction * (lead_r + PIN_LABEL_GAP_MM + half_w), y
        ax = min(max(ax, body.offset_x_mm + half_w), body.offset_x_mm + body.length_mm - half_w)
        ay = min(max(ay, body.offset_y_mm + half_h), body.offset_y_mm + body.width_mm - half_h)
        labels.append(FaceTextAnnotation(face="bottom", text=str(number), size_mm=round(size, 3),
                                         x_mm=round(ax, 3), y_mm=round(ay, 3)))
    return labels


def pin_number_face_texts(pin_params: PinHeaderParams, body: Body3DParams) -> list:
    """@brief Pin numbers of a pin grid on the bottom face (see `pin_number_labels`).

    @param pin_params Validated pin grid of the part (positions, pitch, numbering).
    @param body Body dimensions and offset; the pin diameter is the lead's.
    @return FaceTextAnnotation list, one per populated pin; empty without pins.
    """
    return pin_number_labels(list(pin_positions(pin_params)), body)


def generate_single_tht_3d_model(
    pin_params: PinHeaderParams,
    body: Body3DParams,
    output_dir: Path,
    freecadcmd_path: Optional[str] = None,
    fillets: Optional[list] = None,
    face_texts: Optional[list] = None,
    font_file: str = DEFAULT_FONT_FILE,
    progress=None,
    model_progress=None,
    cancel=None,
    photo_scale_px_per_mm=None,
) -> dict:
    """@brief Build a simple single THT component directly, without library matching.

    @param pin_params Pin grid of the part; validated here.
    @param body Body dimensions, colours and the `pin_numbers_3d` choice.
    @param output_dir Project directory receiving the `.3dshapes` folder.
    @param freecadcmd_path Explicit freecadcmd executable; None looks it up.
    @param fillets EdgeFilletAnnotation list applied to the body, or None.
    @param face_texts Texts on the faces (the top-face writing from the GUI);
        the pin numbers of `pin_number_face_texts` are appended when
        `body.pin_numbers_3d` is set.
    @param font_file TrueType font used for every text solid.
    @param progress Optional callable receiving one status line at a time.
    @param model_progress Accepted for signature compatibility with the other
        generators; this path performs no model matching.
    @param cancel Cancellation channel (see `_run_freecad`).
    @param photo_scale_px_per_mm Accepted for signature compatibility; a
        single part has no photographic placement to tolerate.
    @return The `_run_freecad` result with a generic-model note appended.
    """
    pin_params.validate()
    pins = [[pin, x, y] for pin, x, y in pin_positions(pin_params)]
    texts = list(face_texts or [])
    if body.pin_numbers_3d:
        texts.extend(pin_number_face_texts(pin_params, body))
    if progress:
        progress(tx("Modello STEP THT generico del componente: nessuna ricerca nelle librerie KiCad."))
    result = _run_freecad(
        pin_params.name, pins, body, output_dir,
        freecadcmd_path=freecadcmd_path, fillets=fillets, face_texts=texts,
        font_file=font_file, progress=progress, cancel=cancel,
    )
    result.setdefault("notes", []).append(tx(
        "Modello THT generico: verificare posizione e dimensioni dei reofori sui documenti del componente."))
    return result


def _generate_populated_tht(params, body, pins, output_dir, **options):
    """Build a populated PCB using matrix pin coordinates and centred photo boxes.

    Components go through the same `component_payloads` and
    `attach_library_models` as the castellated module: same edge placement,
    same height cap (body height minus PCB thickness), same notes for excluded
    bodies, and the same fallback to approximate shapes when the KiCad library
    cannot be used. Component coordinates are relative to the board centre;
    the PCB box starts at (offset_x_mm, offset_y_mm).
    """
    progress = options.get("progress")
    # Extracted, not read: further on `options` is forwarded as is
    # to _run_freecad, which does not know this callback and would reject the call.
    model_progress = options.pop("model_progress", None)
    notes = []
    def report(message):
        notes.append(message)
        if progress:
            progress(message)
    thickness = body.pcb_thickness_mm or 1.6
    if body.pcb_thickness_mm is None:
        report(tx("Spessore PCB stimato: 1.6 mm (non quotato)."))
    pcb = replace(body, height_mm=thickness)
    centre = (body.offset_x_mm + body.length_mm / 2, body.offset_y_mm + body.width_mm / 2)
    components, placement_notes, height_notes = component_payloads(
        body.components or [], body.length_mm, body.width_mm, body.height_mm - thickness,
        centre=centre)
    # `options` travels intact up to `_run_freecad`, which still wants the
    # channel: here it is ONLY READ. Same rule as the castellated site --
    # a single request covers the measure of the candidates and the construction
    # of the solid.
    reuse = HeaderModelReuse(output_dir, params, body,
        [options.get('fillets'), options.get('face_texts'), options.get('font_file')])
    # Only the model-resolution messages go into the snapshot: the thickness
    # note above is recomputed on every run and must not be replayed twice.
    model_notes = []

    def report_model(message):
        model_notes.append(message)
        report(message)
    components = resolve_or_reuse_models(
        reuse, components, height_notes, placement_notes, report_model,
        progress=progress, model_progress=model_progress, cancel=options.get("cancel"))
    overlap_warnings = find_overlapping_components(_rendered(components))
    from ..services.model_choices import save_candidate_report
    candidate_report = save_candidate_report(output_dir, components)
    holes = [{"x": x, "y": y, "radius": params.drill / 2} for _, x, y in pins]
    contacts = [dict(hole, number=str(pin), edge="through",
                     pad_width_mm=params.pad_diameter, pad_length_mm=params.pad_diameter,
                     color_hex=body.pin_color_hex)
                for (pin, _, _), hole in zip(pins, holes)]
    # Every pin of a populated board gets a header, so the board rests on the
    # spacers whenever the pins are drawn; switched off, nothing is lifted.
    header_pitches = [params.pitch] * len(pins)
    seating_lift, seating_notes = header_seating_plan(
        pins if getattr(body, "show_pins_3d", True) else [], header_pitches, [])
    result = _run_freecad(params.name, pins, pcb, output_dir,
        notches=holes, edge_contacts=contacts,
        extra_payload={"components": components,
                       "substrate": {"color_hex": "#2f3f1f", "mask_thickness_mm": .02},
                       # A populated board connects through male strips soldered
                       # underneath (user, 2026-09-26): square pins and black
                       # spacer, not cylinders (see header_geometry).
                       "pin_style": "male_header",
                       # Missing positions do not change the physical header pitch.
                       "header_pitches": header_pitches,
                       "header_seating_lift_mm": seating_lift},
        **options)
    result["warnings"] = overlap_warnings + result.get("warnings", [])
    result["notes"] = (([] if progress else notes) + placement_notes + seating_notes
                       + list(result.get("notes", [])))
    result["candidate_report_path"] = candidate_report
    _reconcile_model_imports(result, components, output_dir)
    reuse.save(components, result, notes=model_notes)
    return result


def _reconcile_model_imports(result, components, output_dir):
    """A selected file is not an imported solid: expose runtime fallback in the JSON."""
    mesh_path = result.get('mesh_path')
    if not mesh_path or not Path(mesh_path).is_file():
        return
    try:
        mesh = json.loads(Path(mesh_path).read_text(encoding='utf-8'))
        failed = {part.get('source_row', part.get('component_index'))
                  for part in mesh.get('parts', []) if isinstance(part, dict)
                  and part.get('model_import_failed')}
        rendered = {}
        for part in mesh.get('parts', []):
            if not isinstance(part, dict) or part.get('source') != 'kicad_library':
                continue
            angle = part.get('model_local_rotation_deg')
            if isinstance(angle, (int, float)) and not isinstance(angle, bool) and math.isfinite(angle):
                rendered[part.get('source_row', part.get('component_index'))] = part
        updated = False
        for index, component in enumerate(components):
            part = rendered.get(component.get('source_row', index))
            if (part and component.get('source_row', index) not in failed
                    and part.get('model_path') == component.get('model_path')):
                report = dict(component.get('model_match') or {})
                report['rendered_local_rotation_deg'] = part['model_local_rotation_deg']
                report['rendered_manual_delta_deg'] = float(component.get('model_rotation_delta_deg') or 0)
                component['model_match'] = report
                updated = True
            if component.get('source_row', index) not in failed:
                continue
            report = dict(component.get('model_match') or {})
            report.update(status='import_failed', selected_path=None,
                          error=tx("Il file STEP selezionato non è stato importato; visualizzato un "
                                   "segnaposto."))
            component['model_match'] = report
            result.setdefault('warnings', []).append(f"{component.get('name')}: {report['error']}")
        if failed or updated:
            from ..services.model_choices import save_candidate_report
            save_candidate_report(output_dir, components)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        result.setdefault('warnings', []).append(tx("Verifica importazione modelli non disponibile: {exc}", exc=exc))


#: Marker inserted before the extension of a staged output. The extension is
#: kept because FreeCAD chooses the STEP exporter from it.
STAGING_MARKER = ".kicadgen-partial"


def staging_path(final: Path) -> Path:
    """@brief Name under which an output is written before being published.

    @param final Final path of a STEP, WRL or preview JSON output.
    @return Sibling path (same folder, so the rename is atomic) with
        STAGING_MARKER inserted before the extension, e.g.
        ``X.kicadgen-partial.step``.
    """
    return final.with_name(f"{final.stem}{STAGING_MARKER}{final.suffix}")


def _published_outputs(step_path: Path, wrl_path: Path, mesh_path: Path,
                       fcstd_path: Optional[Path] = None) -> dict:
    """Map each 3D output of a run to its (final, staging) paths.

    The FreeCAD source (.FCStd) is staged like the shipped exports when the
    caller names it (2026-10-27 review, H8): written straight to its final
    name, a kill left a truncated file and a failed save left the previous
    run's file looking current.
    """
    outputs = [("step", step_path), ("wrl", wrl_path), ("mesh", mesh_path)]
    if fcstd_path is not None:
        outputs.append(("fcstd", fcstd_path))
    return {key: (final, staging_path(final)) for key, final in outputs}


def _child_failure(output: str, marker: str) -> Optional[str]:
    """Text the child printed after `marker` (e.g. ``KICADGEN_WRL_FAILED:``), or None."""
    for line in str(output or "").splitlines():
        line = line.strip()
        if line.startswith(marker):
            return line[len(marker):].strip() or None
    return None


def missing_output_warnings(output: str, returncode) -> list:
    """@brief Warnings for the WRL and the preview a run with a good STEP did not produce.

    @param output Whole output of the FreeCAD child.
    @param returncode Exit code of the child (None or 0 when it ended cleanly).
    @return One warning per missing output, with the reason the child gave
        (``KICADGEN_WRL_FAILED:<text>``), else the exit code of a child that
        died after the STEP, else a plain «no outcome». Empty when both
        outputs carry their success marker: a non-zero exit code alone, with
        every output present, is not reported.
    """
    def reason(failed):
        """The child's own reason, else the exit code, else «no outcome»."""
        text = _child_failure(output, failed)
        if text is None and returncode not in (0, None):
            text = tx("FreeCAD terminato con codice {code} dopo lo STEP", code=returncode)
        return text if text is not None else tx("nessun esito da FreeCAD")

    warnings = []
    text = str(output or "")
    if "KICADGEN_WRL_OK" not in text:
        warnings.append(tx("Modello WRL non esportato ({reason}): la libreria avra' solo il "
                           "modello STEP.", reason=reason("KICADGEN_WRL_FAILED:")))
    if "KICADGEN_MESH_OK" not in text:
        warnings.append(tx("Anteprima della geometria reale non esportata ({reason}).",
                           reason=reason("KICADGEN_MESH_FAILED:")))
    return warnings


def _remove_output(path: Path, *, quiet: bool = False) -> None:
    """Delete one output file if present.

    @throws Cad3DError When the file exists and cannot be removed (for
        example held open by another program) and `quiet` is False: running
        FreeCAD anyway would leave the old file looking like the new result.
    """
    try:
        # A scanner or a preview holding the file for an instant refuses the
        # delete with PermissionError: waited for briefly, as every other
        # file operation of the program (2026-11-16 review, R10-6).
        retry_transient(path.unlink)
    except FileNotFoundError:
        pass
    except OSError as exc:
        if not quiet:
            raise Cad3DError(tx("Impossibile rimuovere il vecchio file 3D {path}: {exc}",
                                path=path, exc=exc)) from exc


def _discard_staging(published: dict) -> None:
    """Remove leftover staging files; never raises (cleanup only)."""
    for _, staged in published.values():
        _remove_output(staged, quiet=True)


def _discard_outputs(published: dict, *, quiet: bool = False) -> None:
    """Remove final and staging files of the STEP, WRL and preview JSON.

    @note Contract of a 3D run: the previous outputs are deleted right before
        freecadcmd starts, and deleted again if the run fails or is
        cancelled, so the folder only ever holds outputs whose export
        completed in the latest run. They are deleted, not moved aside: an
        old model is never a valid result for the current footprint, so there
        is nothing worth restoring. The FreeCAD source (.FCStd) follows the
        same rule when `published` names it: a stale source from an earlier
        run must not sit next to a newer STEP. Every file is attempted before
        the first error is raised.
    """
    first_error = None
    for final, staged in published.values():
        for path in (final, staged):
            try:
                _remove_output(path, quiet=quiet)
            except Cad3DError as exc:
                first_error = first_error or exc
    if first_error is not None:
        raise first_error


def _run_freecad(
    name: str,
    pins: list,
    body: Body3DParams,
    output_dir: Path,
    freecadcmd_path: Optional[str] = None,
    fillets: Optional[list] = None,
    face_texts: Optional[list] = None,
    font_file: str = DEFAULT_FONT_FILE,
    notches: Optional[list] = None,
    extra_boxes: Optional[list] = None,
    edge_contacts: Optional[list] = None,
    extra_payload: Optional[dict] = None,
    progress=None,
    cancel=None,
    body_rotation_deg: float = 0.0,
) -> dict:
    """Build the JSON and launch freecadcmd; shared by every 3D generator.

    `body_rotation_deg` turns the body box, its fillets and its face texts
    about the footprint origin (Z axis), KiCad convention (degrees
    counter-clockwise on screen, footprint Y down), any angle. The body and
    its texts are described in the body's own axis-aligned frame; pins,
    extra boxes and notches stay in the footprint frame. 0 (the default)
    writes no field, so the payload and the solid are exactly the previous
    ones. Edge contacts are classified on the axis-aligned board edges and
    cannot be combined with a turned body (ValueError).

    `pins` are the cylinders to add under the body (empty for castellated
    modules), `notches` the cylinders to SUBTRACT from the body to carve the
    half-holes on the edge, `extra_boxes` the solids to add on top of the
    body (for modules, the block representing the components mounted on the
    PCB).

    `cancel` is the cancellation channel: an object with `is_set()`/`wait()`
    (typically `threading.Event`) that whoever started the job sets to ask
    it to stop. The freecadcmd child is killed by the same machinery that
    kills it when it stays silent too long (process_log.run_logged) and the
    call exits with `Cad3DCancelled`, a `Cad3DError`, i.e. through the path
    by which the interface already brings the window back to rest.

    Every call runs the child through `process_log.run_logged`, also without
    `progress` and without `cancel` (plain script callers): the timeout is
    always FREECAD_SILENCE_TIMEOUT_S seconds of SILENCE, restarted by every
    line and heartbeat, and on expiry the whole process tree is killed
    (contract changed 2026-10-27, H5: before, that path used subprocess.run,
    an overall-duration cap that killed only the direct child).

    The SAME channel covers both halves of the 3D phase: the matching of the
    library models, which precedes this call, receives it from the caller
    (`attach_models` -> `model_candidates` -> `model_sizes` ->
    `kicad_models.measure_models`) and kills its own freecadcmd child -- the
    one measuring the candidates not yet in cache -- instead of waiting for
    the batch to finish. A cancellation requested during the matching thus
    exits immediately, through the same path (`Cad3DCancelled`, a `Cad3DError`),
    and this function does not even start the child of the solid.

    Output contract (see `_discard_outputs`): right before freecadcmd starts,
    the previous ``<name>.step``, ``.wrl`` and ``.preview.json`` are deleted;
    the child writes each export under `staging_path` and renames it only
    once that export succeeded; if the run fails, times out or is cancelled,
    whatever it published is deleted again. A WRL or preview without its
    success marker is deleted too, and its absence becomes a warning that
    says why (`missing_output_warnings`). So a 3D file present after this
    call is always a complete export of the latest run.

    Library models that kill the child (2026-11-16 review, R10-4): when the
    child dies with a failing exit code while importing a library model
    (`import_in_progress`), before the STEP, that model is remembered for
    this FreeCAD build (`kicad_models.record_import_crash`) and the run is
    repeated ONCE without importing it -- the body gets the approximate
    shape and is flagged as a failed import. Later runs skip the remembered
    model at once. Measuring (`Part.read`) and building (`Import.insert`)
    use different readers, so a model the measure read may still crash here.
    """
    body.validate()
    if not is_finite_number(body_rotation_deg):
        raise ValueError(f"body_rotation_deg must be a finite number, got {body_rotation_deg!r}")
    body_turn = _normal_degrees(body_rotation_deg)
    if body_turn and edge_contacts:
        raise ValueError("a turned body cannot carry edge contacts")
    fillets = fillets or []
    face_texts = face_texts or []
    for f in fillets:
        f.validate()
    for t in face_texts:
        t.validate()

    # SAFETY BOUNDARY: the name is joined to output_dir below; a name holding
    # a separator or ".." would write outside it (2026-10-27 review, H4).
    # Same rule as the interface, through the shared helper.
    validate_output_name(name)
    freecadcmd = freecadcmd_path or find_freecadcmd()

    shapes_dir = output_dir / f"{name}.3dshapes"
    shapes_dir.mkdir(parents=True, exist_ok=True)
    step_path = shapes_dir / f"{name}.step"
    wrl_path = shapes_dir / f"{name}.wrl"
    mesh_path = shapes_dir / f"{name}.preview.json"
    fcstd_path = shapes_dir / f"{name}.FCStd"
    payload = {
        "body": {
            "length_mm": body.length_mm,
            "width_mm": body.width_mm,
            "height_mm": body.height_mm,
            "offset_x_mm": body.offset_x_mm,
            "offset_y_mm": body.offset_y_mm,
            "color_hex": body.color_hex,
            # Only a real turn is written: a 0-degree payload stays the old one.
            **({"rotation_deg": body_turn} if body_turn else {}),
        },
        "pins": pins,
        "notches": list(notches or []),
        "extra_boxes": list(extra_boxes or []),
        "edge_contacts": list(edge_contacts or []),
        "pin_diameter_mm": body.pin_diameter_mm,
        "pin_length_mm": body.pin_length_mm,
        "pin_color_hex": body.pin_color_hex,
        "step_path": str(step_path),
        "wrl_path": str(wrl_path),
        "mesh_path": str(mesh_path),
        "fcstd_path": str(fcstd_path),
        "fillets": [{"edge": f.edge, "radius_mm": f.radius_mm} for f in fillets],
        "face_texts": [
            {
                "face": t.face, "text": t.text, "size_mm": t.size_mm,
                "thickness_mm": t.thickness_mm, "color_hex": t.color_hex,
                "x_mm": t.x_mm, "y_mm": t.y_mm,
            }
            for t in face_texts
        ],
        "font_file": font_file,
        # The markings stay in the component payload (they serve whoever
        # matches the library models and whoever rereads the JSON), but the
        # FreeCAD script prints them only if the body explicitly asks for it.
        "show_markings_3d": bool(body.show_markings_3d),
        "show_pins_3d": bool(getattr(body, "show_pins_3d", True)),
    }
    payload.update(extra_payload or {})

    # Transport channel of the heartbeat: the FreeCAD script cannot import
    # this module (it runs in the embedded interpreter), so the interval
    # travels in the JSON instead of being rewritten by hand in there. Written
    # AFTER the update of extra_payload: a caller must not be able to
    # disconnect the heartbeat from the watchdog by mistake.
    #
    # The same number is the budget of the direction measure of a native
    # model (freecad_parts._landmark_budget_s): a measure that stayed silent
    # longer than the interval between two heartbeats could, on its own,
    # turn a healthy run into the silence the watchdog kills. A single
    # knob, so they cannot diverge.
    payload["heartbeat_interval_s"] = heartbeat_interval(FREECAD_SILENCE_TIMEOUT_S)
    # Staging names of the three shipped outputs: the child writes each one
    # there and renames it only after that export succeeded (see
    # _published_outputs). Written after extra_payload for the same reason as
    # the heartbeat: no caller may point the child back at the final names.
    published = _published_outputs(step_path, wrl_path, mesh_path, fcstd_path)
    payload["staging_paths"] = {key: str(staged) for key, (_, staged) in published.items()}
    # User cache folders (index of the native model directions): the
    # child cannot import kicadgen.app_paths, so it receives them here, with
    # KICADGEN_DATA_DIR already applied.
    from . import model_size_cache
    payload["cache_dirs"] = [str(folder) for folder in model_size_cache.user_cache_dirs()]

    # The models whose import already killed THIS FreeCAD build are not
    # imported again (2026-11-16 review, R10-4): the component gets the
    # approximate shape at once, instead of every generation failing.
    reader = model_size_cache.file_identity(Path(freecadcmd)) if freecadcmd else None
    blocked = _remembered_import_crashes(payload, reader)
    notices = [_import_crash_warning(_payload_model(payload, index)) for index in sorted(blocked)]
    while True:
        try:
            result = _launch_freecad(payload, published, freecadcmd, output_dir, progress,
                                     cancel, blocked)
            break
        except _ImportCrash as crash:
            # Raised only for a model not blocked yet, and every pass blocks
            # one more, so the loop ends: at worst every library model of the
            # payload is blocked and the run uses approximate shapes only.
            # A second crashing model is solo-checked like the first, and
            # every notice is kept (2026-11-16 review E).
            notices.append(_handle_import_crash(crash, payload, freecadcmd, reader, output_dir,
                                                progress, cancel))
            blocked = blocked | {crash.index}
            if progress:
                progress(notices[-1])
    result["warnings"] = notices + result["warnings"]
    return result


def _user_cache_dirs() -> list:
    """The user cache folders the child reads (KICADGEN_DATA_DIR applied); empty on a failure."""
    try:
        from . import model_size_cache
        return list(model_size_cache.user_cache_dirs())
    except (OSError, ValueError):
        return []


def _handle_import_crash(crash, payload, freecadcmd, reader, output_dir, progress,
                         cancel) -> str:
    """@brief Decide whether a crash inside an import is the model's fault; return the notice.

    @note The child died inside this import, but that alone does not prove
        the model guilty: memory used up by the earlier imports, a kill from
        outside (antivirus, Task Manager), a shutdown end a child the same way
        (2026-11-16 review). The model is imported ALONE in a fresh child;
        only a second crash there is remembered. Either way the caller
        repeats the run without it.
    @throws Cad3DCancelled When the user cancels during the solo check.
    """
    component = (payload.get("components") or [])[crash.index]
    outcome = _solo_import_check(freecadcmd, component, output_dir, progress, cancel)
    if outcome == SOLO_CRASHED:
        from .kicad_models import record_import_crash
        record_import_crash(crash.model_path, reader, crash.exit_code, crash.stage)
        if crash.stage == "analysis":
            return tx("Il modello STEP della libreria {name} si legge, ma ha fatto terminare "
                      "FreeCAD durante l'analisi che segue l'importazione: per quel "
                      "componente si usa la forma approssimata.",
                      name=Path(str(crash.model_path)).name)
        return _import_crash_warning(crash.model_path)
    if outcome == SOLO_UNKNOWN:
        return tx("FreeCAD si e' chiuso mentre importava il modello STEP della libreria "
                  "{name} e il controllo del modello da solo non e' arrivato "
                  "all'importazione: in questa generazione si usa la forma approssimata, "
                  "nella prossima si riprova.", name=Path(str(crash.model_path)).name)
    return tx("FreeCAD si e' chiuso mentre importava il modello STEP della "
              "libreria {name}, ma importato da solo il modello si legge: in "
              "questa generazione si usa la forma approssimata, nella prossima "
              "si riprova.", name=Path(str(crash.model_path)).name)


#: Script of the solo import check: the blamed component, alone, through the
#: SAME code the builder runs on it (`freecad_parts._library_model`: the read
#: and the analysis that follows -- body section, landmark booleans), so a
#: model that reads fine but kills the child in the analysis is caught too
#: (2026-11-16 review H). A native crash ends the child without the closing
#: marker. Everything travels in the parameter file, never as an argument:
#: freecadcmd would open an extra ``.step`` argument itself.
_SOLO_IMPORT_SCRIPT = """
import json, sys
with open(sys.argv[-1], encoding="utf-8") as handle:
    data = json.load(handle)
sys.path.insert(0, data["cad_dir"])
import FreeCAD
import freecad_parts
freecad_parts.set_heartbeat_interval(data.get("heartbeat_interval_s"))
freecad_parts.set_cache_dirs(data.get("cache_dirs"))
component = data["component"]
FreeCAD.newDocument("KiCadGenSolo")
print("KICADGEN_SOLO_IMPORT_START", flush=True)
try:
    freecad_parts._library_model(component, 0.0, 0.0, 0.0,
                                 component.get("color_hex") or "#303030")
except Exception:
    pass
print("KICADGEN_SOLO_IMPORT_DONE", flush=True)
"""


#: Outcomes of `_solo_import_check`.
SOLO_CRASHED, SOLO_READ, SOLO_UNKNOWN = "crashed", "read", "unknown"


def _solo_import_check(freecadcmd, component, output_dir, progress, cancel) -> str:
    """@brief Import one component's model ALONE in a fresh FreeCAD child and say what happened.

    @param freecadcmd Executable of the build that died.
    @param component The payload component whose import was open when it
        died; the child runs the builder's own import and analysis on it.
    @param output_dir Component folder; the check is logged in its freecad.log.
    @param progress Optional listener of the child's lines.
    @param cancel Optional cancellation channel.
    @return SOLO_CRASHED only when the child reached the import
        (``KICADGEN_SOLO_IMPORT_START``) and then exited with a failing code
        without ``KICADGEN_SOLO_IMPORT_DONE``; SOLO_READ when it finished;
        SOLO_UNKNOWN when the check never reached the import (an antivirus
        on the temporary script, a full disk, an error before the import)
        or could not run at all (launch failure, timeout): nothing proves
        the model guilty then (2026-11-16 review G).
    @throws Cad3DCancelled When the user cancels during the check.
    """
    from .process_log import ProcessCancelled, run_logged
    script = params = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False,
                                         encoding="utf-8") as handle:
            script = handle.name
            handle.write(_SOLO_IMPORT_SCRIPT)
        with tempfile.NamedTemporaryFile("w", suffix=".kicadgen_params", delete=False,
                                         encoding="utf-8") as handle:
            params = handle.name
            solo = {key: value for key, value in component.items()
                    if key != "model_import_blocked"}
            json.dump({"solo_import": str(component.get("model_path")),
                       "component": solo,
                       "cad_dir": str(Path(__file__).resolve().parent),
                       "heartbeat_interval_s": heartbeat_interval(FREECAD_SILENCE_TIMEOUT_S),
                       "cache_dirs": [str(folder) for folder in _user_cache_dirs()]}, handle)
        result = run_logged([freecadcmd, script, params], Path(output_dir) / "freecad.log",
                            progress=progress, timeout=FREECAD_SILENCE_TIMEOUT_S,
                            creationflags=_CFLAGS,
                            **({"cancel": cancel} if cancel is not None else {}))
    except ProcessCancelled as exc:
        raise Cad3DCancelled() from exc
    except (OSError, ValueError, subprocess.SubprocessError):
        return SOLO_UNKNOWN
    finally:
        for leftover in (script, params):
            if leftover:
                try:
                    os.unlink(leftover)
                except OSError:
                    pass
    output = (result.stdout or "") + (result.stderr or "")
    if "KICADGEN_SOLO_IMPORT_DONE" in output:
        return SOLO_READ
    if ("KICADGEN_SOLO_IMPORT_START" in output
            and getattr(result, "returncode", 0) not in (0, None)):
        return SOLO_CRASHED
    return SOLO_UNKNOWN


class _ImportCrash(Cad3DError):
    """@brief The FreeCAD child died while importing one library model, before the STEP.

    @note A `Cad3DError`: a caller that does not retry sees the failed run
        it always saw. `index` is the payload position of the component whose
        import stayed open (`import_in_progress`); `model_path` is THAT
        component's own ``model_path`` from the payload, never the path the
        child echoed, which the output decoding may have altered.
    """

    def __init__(self, message, index, model_path, exit_code, stage=None):
        """@brief Carry the failure text, the component index and model, the exit code and the stage.

        @param stage "analysis" when the child had printed
            ``KICADGEN_IMPORT_LOADED`` for this import, else "reading".
        """
        super().__init__(message)
        self.index = index
        self.model_path = model_path
        self.exit_code = exit_code
        self.stage = stage or "reading"


#: Markers that close the import of one library model in the child
#: (`freecad_parts._library_model`): its success or its handled failure.
_IMPORT_OUTCOMES = ("KICADGEN_IMPORT_OK:", "KICADGEN_IMPORT_FAILED:")


def import_in_progress(output: str) -> Optional[int]:
    """@brief Payload index of the component whose import was open when the child's output stopped.

    @param output Whole output of the FreeCAD child.
    @return The index carried by the last ``KICADGEN_IMPORT_START:<index>:<path>``
        that no ``KICADGEN_IMPORT_OK``/``KICADGEN_IMPORT_FAILED`` follows, or
        None: no import open (the child died elsewhere), or a START without
        an index, which cannot be tied to a component.
    @note The child imports one model at a time, so the next outcome marker
        always closes the open import: no path is compared. The echoed path
        is not trusted for identity (2026-11-16 review G): decoded with
        ``errors="replace"`` a non-ASCII path no longer equals the payload's,
        and a path may contain ``;`` or ``:`` itself.
    """
    return _open_import(output)[0]


def import_crash_stage(output: str) -> Optional[str]:
    """@brief Where the open import was when the child's output stopped.

    @param output Whole output of the FreeCAD child.
    @return "analysis" when ``KICADGEN_IMPORT_LOADED`` (the file was read)
        follows the open START, "reading" when it does not, None when no
        import is open.
    """
    index, loaded = _open_import(output)
    if index is None:
        return None
    return "analysis" if loaded else "reading"


def _open_import(output: str) -> tuple:
    """(index of the open import or None, whether its LOADED marker was seen)."""
    current, loaded = None, False
    for line in str(output or "").splitlines():
        line = line.strip()
        if line.startswith("KICADGEN_IMPORT_START:"):
            head = line[len("KICADGEN_IMPORT_START:"):].split(":", 1)[0].strip()
            current, loaded = (int(head) if head.isdecimal() else None), False
        elif line.startswith("KICADGEN_IMPORT_LOADED:"):
            loaded = current is not None
        elif line.startswith(_IMPORT_OUTCOMES):
            current, loaded = None, False
    return current, loaded


def _payload_model(payload: dict, index) -> Optional[str]:
    """The `model_path` of the payload component at `index`, or None."""
    components = payload.get("components") or []
    if type(index) is not int or not 0 <= index < len(components):
        return None
    component = components[index]
    path = component.get("model_path") if isinstance(component, dict) else None
    return str(path) if path else None


def _remembered_import_crashes(payload: dict, reader: Optional[str]) -> frozenset:
    """Payload indices of the components whose model's import already killed this FreeCAD build."""
    indices = [index for index in range(len(payload.get("components") or []))
               if _payload_model(payload, index)]
    if not indices or not reader:
        return frozenset()
    from .kicad_models import import_crash_remembered, load_stalls
    memo = load_stalls()
    return frozenset(index for index in indices
                     if import_crash_remembered(memo, _payload_model(payload, index), reader))


def _import_crash_warning(path) -> str:
    """The warning naming a library model that is not imported because it crashed FreeCAD."""
    return tx("Il modello STEP della libreria {name} ha fatto terminare FreeCAD durante "
              "l'importazione: per quel componente si usa la forma approssimata.",
              name=Path(str(path)).name)


def _payload_with_blocked_imports(payload: dict, blocked) -> dict:
    """Copy of `payload` whose components at the `blocked` indices ask the child not to import.

    The caller's component dicts are not touched: they are saved for reuse
    and reported as chosen, and the child marks the body as a failed import.
    """
    if not blocked:
        return payload
    components = []
    for index, component in enumerate(payload.get("components") or []):
        if index in blocked and isinstance(component, dict):
            component = dict(component, model_import_blocked=True)
        components.append(component)
    return dict(payload, components=components)


def _launch_freecad(payload, published, freecadcmd, output_dir, progress, cancel, blocked):
    """Run one FreeCAD child for `payload` and read its outcome (body of `_run_freecad`).

    @throws _ImportCrash When the child died, with a failing exit code and
        before the STEP, while a library model was being imported.
    """
    payload = _payload_with_blocked_imports(payload, blocked)
    step_path = Path(published["step"][0])
    wrl_path = Path(published["wrl"][0])
    mesh_path = Path(published["mesh"][0])
    fcstd_path = Path(published["fcstd"][0])

    # Suffix other than ".json": freecadcmd tries to open as a document every
    # extra argument with an extension it recognises as an importable format
    # (including .json, because of the FEM YAML/JSON importer), causing
    # a noisy exception (harmless, but to be avoided) after the script runs.
    #
    # Serialised BEFORE the file exists (2026-10-29 review, H7): a value that
    # is not JSON used to surface as a bare TypeError and leave the temporary
    # file behind. Now it is a Cad3DError, and a write failure removes the file.
    try:
        params_text = json.dumps(payload)
    except (TypeError, ValueError) as exc:
        raise Cad3DError(tx("Parametri del modello STEP non validi: {exc}", exc=exc)) from exc
    json_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".kicadgen_params", delete=False, encoding="utf-8"
        ) as tmp:
            json_path = tmp.name
            tmp.write(params_text)
    except BaseException:
        if json_path is not None:
            try:
                os.unlink(json_path)
            except OSError:
                pass
        raise

    launched = False
    try:
        try:
            if cancel is not None and cancel.is_set():
                # Give-up already requested during the model matching: do not
                # start a process that would be killed at its first breath.
                raise Cad3DCancelled()
            # From here on the previous outputs are gone: whatever happens to this
            # run, no older STEP/WRL/preview can be mistaken for its result.
            _discard_outputs(published)
            launched = True
            # EVERY caller goes through run_logged: with or without a listener,
            # with or without a cancel channel. Reading the child's lines is
            # what makes the silence watchdog restart at every heartbeat, the
            # cancel work and the whole process tree die on expiry; the old
            # subprocess.run branch for plain script callers could only cap
            # the OVERALL duration and killed only the direct child (review
            # 2026-10-27, H5, completed 2026-10-27). The child's environment is
            # run_logged's default, the same copy of os.environ with
            # PYTHONDONTWRITEBYTECODE=1 that `process_log.child_environment`
            # builds (the only definition), and it
            # decodes the child's UTF-8 output (reconfigured stdout, JSON
            # warnings) with errors="replace".
            from .process_log import ProcessCancelled, run_logged
            # freecadcmd, once the script is done, tries to open as a document every
            # extra argument -- i.e. OUR parameter file -- and writes
            # «File format not supported: <that file>». It is expected by
            # construction and harmless: it stays in freecad.log, but it does not reach
            # the window, where it looked like an error (user, 2026-09-26). The
            # criterion is the exact path of the file we pass, not the
            # FreeCAD text: a line naming other files always passes.
            params_names = {json_path, json_path.replace("\\", "/"), Path(json_path).name}
            # Without a listener (script callers) the lines are read and logged
            # all the same: nobody is notified, but the watchdog still sees them.
            user_progress = progress or (lambda line: None)

            def progress(line, _forward=user_progress):  # noqa: F811 - filter declared above
                """Forward a child line, holding back FreeCAD's complaint about our params file."""
                if "not supported" in str(line) and any(n in str(line) for n in params_names):
                    return
                _forward(line)
            # Seconds of SILENCE, not of work: the count restarts at every line
            # FreeCAD prints, and every long step beats (see
            # heartbeat_interval_s in the payload above). A limit on the
            # overall duration killed the work of the following components
            # because of the first slow import, and it was all the more likely
            # the larger the module was.
            try:
                # The channel is passed ONLY when present: so the signature
                # seen by non-interactive callers (and their replacements
                # in the tests) stays as before.
                result = run_logged(
                    [freecadcmd, str(_SCRIPT_PATH), json_path],
                    output_dir / "freecad.log", progress=progress,
                    timeout=FREECAD_SILENCE_TIMEOUT_S, creationflags=_CFLAGS,
                    **({"cancel": cancel} if cancel is not None else {}),
                )
            except ProcessCancelled as exc:
                raise Cad3DCancelled() from exc
            except subprocess.TimeoutExpired as exc:
                raise _timeout_error(exc) from exc
        finally:
            try:
                os.unlink(json_path)
            except OSError:
                pass

        output = (result.stdout or "") + (result.stderr or "")

        if "KICADGEN_STEP_OK" not in output or not step_path.is_file():
            tail = "\n".join(output.strip().splitlines()[-15:]) or tx("(nessun output)")
            message = tx("Generazione STEP fallita.\n\nOutput freecadcmd:\n{tail}", tail=tail)
            culprit = import_in_progress(output)
            culprit_model = _payload_model(payload, culprit)
            # Blamed only when the child DIED (a failing exit code) inside
            # the import: a run that ended by itself elsewhere is not the
            # model's fault, and a model already blocked is not imported.
            if (culprit_model and culprit not in blocked
                    and getattr(result, "returncode", 0) not in (0, None)):
                raise _ImportCrash(message, culprit, culprit_model, result.returncode,
                                   import_crash_stage(output))
            raise Cad3DError(message)
        # The marker and the file are not enough (2026-10-29 review, H8): a
        # STEP cut short -- a full disk, a writer killed after the rename --
        # still exists. The ISO 10303-21 trailer is the last thing a writer
        # emits, so its absence is a structural proof of truncation; such a
        # run fails like any other and the handler below discards its outputs.
        if not _step_is_complete(step_path):
            tail = "\n".join(output.strip().splitlines()[-15:]) or tx("(nessun output)")
            raise Cad3DError(tx("Generazione STEP fallita: il file STEP e' incompleto (manca "
                                "la chiusura END-ISO-10303-21;).\n\nOutput freecadcmd:\n{tail}",
                                tail=tail))

        # Script warnings (fillet not applicable, face not found...): the
        # generation still succeeds, but without reporting them the user would see
        # a model lacking a feature without understanding why.
        warnings = [
            child_warning_text(line.split(CHILD_WARNING, 1)[1])
            for line in output.splitlines() if CHILD_WARNING in line
        ]

        # Colours in the STEP: Part.export writes only the geometry, and KiCad
        # would show everything grey. The AP214 entities are added starting
        # from the mesh colours, which list the pieces in the same order.
        if ("KICADGEN_STEP_COLORS_OK" not in output
                and "KICADGEN_MESH_OK" in output and mesh_path.is_file()):
            try:
                with open(mesh_path, "r", encoding="utf-8") as fh:
                    parts = json.load(fh).get("parts", [])
                colors = [
                    part.get("color", "#808080")
                    for part in parts for _ in range(int(part.get("solids", 1)))
                ]
                step_text = step_path.read_text(encoding="utf-8", errors="replace")
                # Staged and renamed like the child's exports: a failure or a
                # kill while writing leaves the complete, uncoloured STEP.
                staged_step = published["step"][1]
                staged_step.write_text(colorize_step(step_text, colors), encoding="utf-8")
                replace_file(staged_step, step_path)
            # Colouring is cosmetic: ANY ordinary error here (a preview JSON
            # that is not an object, a part that is not a dict, a non-numeric
            # "solids") leaves the complete uncoloured STEP and a warning. It
            # must never reach the handler below, which deletes the outputs.
            # BaseException (cancel, KeyboardInterrupt) still propagates.
            except Exception as exc:  # noqa: BLE001 - only the colours may fail
                warnings.append(tx("STEP esportato senza colori: {exc}", exc=exc))

        # Identity of the delivered file: the component's name instead of
        # FreeCAD's defaults. After the colours, which add entities only.
        # Whether it holds estimated dimensions is said from the solids the
        # child built -- the preview it published in this run -- and from
        # what the payload asked for only when there is no such file.
        estimated = None
        if "KICADGEN_MESH_OK" in output and mesh_path.is_file():
            try:
                with open(mesh_path, "r", encoding="utf-8") as fh:
                    estimated = preview_has_estimated_dimensions(json.load(fh))
            # Like the colours: an unreadable preview decides nothing.
            except Exception:  # noqa: BLE001 - the fallback below answers
                estimated = None
        if estimated is None:
            estimated = payload_has_estimated_dimensions(payload)
        warnings.extend(label_step_file(
            step_path, published["step"][1], estimated_dimensions=estimated).warnings)

        # An optional output without its success marker is not a result of
        # this run, even if a file with its name exists (e.g. the child died
        # between the rename and the print): it must not ship.
        for key, marker in (("wrl", "KICADGEN_WRL_OK"), ("mesh", "KICADGEN_MESH_OK"),
                            ("fcstd", "KICADGEN_FCSTD_OK")):
            if marker not in output:
                _remove_output(published[key][0], quiet=True)
        # ... and its absence is said (2026-11-16 review, R10-3): a WRL or a
        # preview lost to an export error or to a child that died after the
        # STEP used to vanish without a word, the run looking clean.
        warnings.extend(missing_output_warnings(output, getattr(result, "returncode", 0)))

        return {
            "step_path": step_path,
            "fcstd_path": fcstd_path if "KICADGEN_FCSTD_OK" in output and fcstd_path.is_file() else None,
            "wrl_path": wrl_path if "KICADGEN_WRL_OK" in output and wrl_path.is_file() else None,
            "mesh_path": mesh_path if "KICADGEN_MESH_OK" in output and mesh_path.is_file() else None,
            "warnings": warnings,
        }
    except BaseException:
        # Failed, cancelled or killed after launch: remove whatever the
        # child published, so the folder never holds a 3D file that could
        # be mistaken for the result of this run (see _discard_outputs).
        if launched:
            _discard_outputs(published, quiet=True)
        raise
    finally:
        # A staging file is never a result, not even after a clean run.
        _discard_staging(published)
