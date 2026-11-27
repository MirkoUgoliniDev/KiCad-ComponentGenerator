"""@brief Bring a manufacturer's STEP model into a component: copy, inspect, align and bake.

Item 26 of the plan in HANDOFF.md («PIANO VOCE 26», work package WP3), the
parent side of the FreeCAD child `freecad_vendor_step.py`. The pure
alignment lives in `vendor_align`; this module adds what touches files and
FreeCAD:

1. `import_vendor_step`: copy the user's file into the project, in
   ``<output_dir>/<name>.vendor/<original file name>``, staged and checked
   by its SHA-256, so the project stays portable and a later change of the
   copy is detected (`verify_vendor_file`).
2. `inspect_vendor_step`: run the child in «inspect» mode and return the
   evidence `vendor_align.align` reads, plus the declared length unit and
   the file's header (authors, organisation, products).
3. `align_vendor_step`: `vendor_align.align`, stoppable by the same cancel
   channel as the FreeCAD runs.
4. `build_vendor_step`: run the child in «build» mode with the 4x4 matrix
   (user decision 2026-11-19, item 26 question 1: the alignment is BAKED
   into the published STEP), label the result (question 2: the root product
   takes the component's name, the manufacturer's authors and organisation
   stay, a description line says which file the geometry comes from), and
   publish STEP, WRL and preview together under ``<name>.3dshapes/``.
   Only a `bakeable` candidate, an ALIGNED result or a typed transform is
   baked (`bake_matrix_of`, review D5-M1), and nothing is published while
   an earlier interrupted publication is unfinished (review D5-M2).

Scale (question 6): only 1, 25.4 and 1/25.4 are accepted, in a manual
transform as in a baked matrix (`ALLOWED_SCALES`, `check_bake_matrix`).
Mirrors are never baked.

Every FreeCAD launch goes through `process_log.run_logged` (logged,
cancellable, Job Object, process tree killed), a user interruption is
`Cad3DCancelled`. Unlike `step_generator._run_freecad`, which deletes the
previous outputs before its child starts, a vendor build publishes only
after the new files are complete and keeps the previous model until then:
the generated model stays the alternative (question 3) and a failed or
cancelled build must not leave the component without any model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..core.output_names import validate_output_name
from ..fsutil import atomic_write_bytes, replace_file, retry_transient
from ..services.messages import CHILD_WARNING, child_warning_text, tx
from . import process_log
from .step_generator import (FREECAD_SILENCE_TIMEOUT_S, Cad3DCancelled, Cad3DError, STAGING_MARKER,
                             _step_is_complete, _timeout_error, find_freecadcmd, missing_output_warnings,
                             root_neutral_warning, staging_path, step_originating_system)
from .step_identity import VENDOR_MODEL_LINE as _VENDOR_MODEL_LINE
from .step_identity import StepHeader, StepLabelError, label_step, read_step_header
from .vendor_align import (LADDER_EXTENT_STEPS, AlignmentCancelled, AlignmentResult, AlignmentTargets, Candidate,
                           DeclaredUnit, VendorEvidence, align, apply_transform, declared_length_unit,
                           seating_resolution_for, section_ladder, transform_matrix)

#: The FreeCAD child; a module variable so tests can play it with a Python script.
_SCRIPT_PATH = Path(__file__).parent / "freecad_vendor_step.py"

#: Suffix of the project folder that holds the manufacturer's file:
#: ``<output_dir>/<name>.vendor/<original name>`` (plan of item 26).
VENDOR_FOLDER_SUFFIX = ".vendor"

#: File extensions of a STEP model (compared case-insensitively). FreeCAD
#: chooses its importer from the extension, so another one is refused.
STEP_EXTENSIONS = (".step", ".stp")

#: The only scales a manual transform or a baked matrix may carry (user
#: decision 2026-11-19, item 26 question 6): the model as declared, or a
#: model drawn in inches but declared in mm, or the reverse.
ALLOWED_SCALES = (1.0, 25.4, 1.0 / 25.4)

#: Relative tolerance on a scale read back from a matrix: float noise of the
#: product rotation x scale, never a real factor.
SCALE_RELATIVE_TOLERANCE = 1e-9

#: Largest deviation from an orthonormal rotation accepted in a baked
#: matrix, after the scale is divided out: float noise of the trigonometry.
ROTATION_TOLERANCE = 1e-9

#: Marker of a previous output kept aside while a build publishes (same
#: folder, so the rename is atomic): ``<stem>.kicadgen-previous<suffix>``.
BACKUP_MARKER = ".kicadgen-previous"

#: Suffix of the journal of a publication in progress (`journal_path`).
PUBLISH_JOURNAL_SUFFIX = ".kicadgen-publish.json"

#: Line of the published STEP's ``FILE_DESCRIPTION`` that names the
#: manufacturer's file (question 2). File content, English like every
#: generated file.
GEOMETRY_FROM_LINE = "Geometry from {file}"

#: Second line of that description, what the file is: defined in
#: `step_identity` (`step_identity.VENDOR_MODEL_LINE`), where the relabelling
#: of a renamed model recognises it; re-exported here.
VENDOR_MODEL_LINE = _VENDOR_MODEL_LINE

#: Failure codes of the child (`freecad_vendor_step.FAILURE_*`, repeated:
#: the child cannot be imported) and their Italian source sentences.
FAILURE_MESSAGES = {
    "import_failed": "FreeCAD non riesce a leggere il modello STEP del costruttore: {detail}",
    "no_solids": "Il modello STEP del costruttore non contiene solidi (solo superfici aperte): "
                 "non si può allineare ai pad.",
}

#: Suffix of the temporary parameter file. Not ".json": freecadcmd tries to
#: open as a document every extra argument it recognises
#: (`step_generator._launch_freecad`).
_PARAMS_SUFFIX = ".kicadgen_params"


class VendorStepError(Cad3DError):
    """@brief A manufacturer's STEP could not be copied, inspected or built; the text is translated.

    @note A `Cad3DError`, so the interface's 3D error path handles it; a user
        interruption is `Cad3DCancelled`, never this class.
    """


# ── Files ──────────────────────────────────────────────────────────────────

def file_sha256(path) -> str:
    """@brief Hexadecimal SHA-256 of a file's bytes.

    @param path File to hash.
    @return 64 lowercase hexadecimal digits.
    @throws OSError When the file cannot be read.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def vendor_folder(output_dir, name: str) -> Path:
    """@brief The project folder that holds a component's manufacturer STEP.

    @param output_dir The component's output folder (where ``<name>.3dshapes`` lives).
    @param name Component output name.
    @return ``<output_dir>/<name>.vendor``.
    @throws ValueError When `name` is not a valid output name
        (`core.output_names.validate_output_name`).
    """
    validate_output_name(name)
    return Path(output_dir) / f"{name}{VENDOR_FOLDER_SUFFIX}"


@dataclass(frozen=True)
class VendorFile:
    """@brief The manufacturer's STEP copied into the project.

    @note `path` is ``<name>.vendor/<original_name>``; `sha256` the hash of
        its bytes, equal to the source's at the time of the copy; `removed`
        the other STEP files the folder held before (a previous import).
    """

    path: Path
    original_name: str
    sha256: str
    size_bytes: int
    removed: tuple = ()


def _is_step_name(name: str) -> bool:
    """Whether a file name carries a STEP extension."""
    return Path(name).suffix.lower() in STEP_EXTENSIONS


def _has_step_signature(path: Path) -> bool:
    """Whether a file starts with the ISO 10303-21 keyword (blanks allowed) and ends with its trailer."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(64)
    except OSError:
        return False
    return head.lstrip(b" \t\r\n\xef\xbb\xbf").startswith(b"ISO-10303-21") and _step_is_complete(path)


def import_vendor_step(source, output_dir, name: str) -> VendorFile:
    """@brief Copy a manufacturer's STEP into ``<output_dir>/<name>.vendor/``, keeping its file name.

    @param source The user's STEP file.
    @param output_dir The component's output folder.
    @param name Component output name.
    @return The copy, its original name and SHA-256.
    @throws VendorStepError When the source is not a complete STEP file
        (extension, ISO 10303-21 keyword and trailer), or the copy fails or
        does not hash like the source. The folder then holds what it held
        before: the copy is written under a staging name and renamed only
        when its hash matches.
    @throws ValueError When `name` is not a valid output name.
    @note Other STEP files of the folder (a previous import) are removed
        after the new copy is in place, so the folder holds one model; a
        file that cannot be removed is kept and not reported as removed.
    """
    source = Path(source)
    folder = vendor_folder(output_dir, name)
    original = source.name
    if not _is_step_name(original):
        raise VendorStepError(tx("Il file {path} non è un modello STEP (estensione .step o .stp).", path=source))
    if not source.is_file() or not _has_step_signature(source):
        raise VendorStepError(tx("Il file {path} non è un modello STEP completo.", path=source))
    final = folder / original
    staged = staging_path(final)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        expected = file_sha256(source)
        retry_transient(lambda: shutil.copyfile(source, staged))
        copied = file_sha256(staged)
        if copied != expected:
            raise OSError(tx("impronta della copia diversa dall'originale"))
        replace_file(staged, final)
    except OSError as exc:
        try:
            staged.unlink()
        except OSError:
            pass
        raise VendorStepError(tx("Impossibile copiare il modello STEP del costruttore: {exc}", exc=exc)) from exc
    removed = []
    for other in sorted(folder.iterdir()):
        if other == final or not other.is_file() or not _is_step_name(other.name):
            continue
        try:
            retry_transient(other.unlink)
            removed.append(other)
        except OSError:
            pass
    return VendorFile(final, original, expected, final.stat().st_size, tuple(removed))


def verify_vendor_file(path, sha256: str) -> bool:
    """@brief Whether the project's copy of a manufacturer's STEP still has the recorded hash.

    @param path The copy (`VendorFile.path`).
    @param sha256 The recorded hash (`VendorFile.sha256`).
    @return True when the file exists and hashes to `sha256`; False when it
        is missing, unreadable or changed.
    """
    try:
        return file_sha256(path) == str(sha256).lower()
    except OSError:
        return False


# ── FreeCAD child ──────────────────────────────────────────────────────────

def _tail(output: str) -> str:
    """The last lines of a child's output, for an error message."""
    return "\n".join(str(output or "").strip().splitlines()[-15:]) or tx("(nessun output)")


def _child_failure_message(output: str) -> Optional[str]:
    """The translated sentence of a KICADGEN_VENDOR_FAILED line, or None when the child printed none."""
    for line in str(output or "").splitlines():
        line = line.strip()
        if line.startswith("KICADGEN_VENDOR_FAILED:"):
            code, _, detail = line[len("KICADGEN_VENDOR_FAILED:"):].partition(" ")
            template = FAILURE_MESSAGES.get(code)
            if template is not None:
                return tx(template, detail=detail.strip())
            return tx("Elaborazione del modello STEP del costruttore fallita ({code}).\n\n"
                      "Output freecadcmd:\n{tail}", code=code, tail=_tail(output))
    return None


def _child_warnings(output: str) -> list:
    """The child's KICADGEN_WARN lines, translated."""
    return [child_warning_text(line.split(CHILD_WARNING, 1)[1])
            for line in str(output or "").splitlines() if CHILD_WARNING in line]


def _run_child(params: dict, log_dir, freecadcmd: Optional[str], progress, cancel) -> tuple:
    """@brief Run the FreeCAD child on `params` through `process_log.run_logged`.

    @return (merged output text, exit code).
    @throws Cad3DCancelled When `cancel` is set before or during the run.
    @throws Cad3DError When FreeCAD stays silent past the watchdog, or the
        parameters cannot be serialised.
    @throws VendorStepError When the parameter file or the log folder cannot
        be created or written, or FreeCAD cannot be started (an `OSError`;
        the message names the file).
    @note The same launch as `step_generator._launch_freecad`: parameter file
        with a suffix freecadcmd does not open, FreeCAD's complaint about it
        held back, silence timeout `FREECAD_SILENCE_TIMEOUT_S` with the
        heartbeat interval in the parameters, no console window.
    """
    freecadcmd = freecadcmd or find_freecadcmd()
    params = dict(params)
    params["heartbeat_interval_s"] = process_log.heartbeat_interval(FREECAD_SILENCE_TIMEOUT_S)
    try:
        text = json.dumps(params)
    except (TypeError, ValueError) as exc:
        raise Cad3DError(tx("Parametri del modello STEP non validi: {exc}", exc=exc)) from exc
    if cancel is not None and cancel.is_set():
        raise Cad3DCancelled()
    try:
        handle, json_path = tempfile.mkstemp(suffix=_PARAMS_SUFFIX)
    except OSError as exc:
        raise _file_error(tempfile.gettempdir(), exc) from exc
    try:
        try:
            stream = os.fdopen(handle, "w", encoding="utf-8")
        except OSError as exc:
            os.close(handle)
            raise _file_error(json_path, exc) from exc
        try:
            with stream:
                stream.write(text)
        except OSError as exc:
            raise _file_error(json_path, exc) from exc
        names = {json_path, json_path.replace("\\", "/"), Path(json_path).name}
        forward = progress or (lambda line: None)

        def filtered(line):
            """Forward a child line, holding back FreeCAD's complaint about the parameter file."""
            if "not supported" in str(line) and any(n in str(line) for n in names):
                return
            forward(line)

        log_dir = Path(log_dir)
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise _file_error(log_dir, exc) from exc
        try:
            result = process_log.run_logged(
                [freecadcmd, str(_SCRIPT_PATH), json_path], log_dir / "freecad.log", progress=filtered,
                timeout=FREECAD_SILENCE_TIMEOUT_S, creationflags=process_log.NO_WINDOW_FLAGS,
                **({"cancel": cancel} if cancel is not None else {}))
        except process_log.ProcessCancelled as exc:
            raise Cad3DCancelled() from exc
        except subprocess.TimeoutExpired as exc:
            raise _timeout_error(exc) from exc
        except OSError as exc:
            # The executable that would not start, or the log it writes.
            raise _file_error(freecadcmd, exc) from exc
    finally:
        try:
            os.unlink(json_path)
        except OSError:
            pass
    return (result.stdout or "") + (result.stderr or ""), getattr(result, "returncode", 0)


# ── Inspect ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class VendorInspection:
    """@brief What FreeCAD measured on a manufacturer's STEP and what its text declares.

    @note `evidence` is validated (`VendorEvidence.from_json`) and carries
        `declared_unit` and the file's `sha256`. `header` is None when the
        header could not be read (`warnings` says why): the published file
        then keeps no author or organisation. `warnings` are translated.
    """

    path: Path
    sha256: str
    evidence: VendorEvidence
    declared_unit: DeclaredUnit
    header: Optional[StepHeader]
    warnings: tuple = ()


def read_vendor_header(path) -> tuple:
    """@brief The header of a manufacturer's STEP and the declared length unit, read from its text.

    @param path The STEP file.
    @return (StepHeader or None, DeclaredUnit, warnings): the header is None
        when it cannot be read, with a translated warning.
    @throws OSError When the file cannot be read.
    @note The bytes are mapped one to one (Latin-1), as `label_step` expects:
        a raw UTF-8 name keeps its bytes when it is copied.
    """
    text = Path(path).read_bytes().decode("latin-1")
    warnings = []
    try:
        header = read_step_header(text)
    except StepLabelError as exc:
        header = None
        warnings.append(tx("Modello STEP del costruttore: intestazione non leggibile ({exc}); autore e "
                           "organizzazione non riportati.", exc=exc))
    return header, declared_length_unit(text), warnings


def inspect_vendor_step(step_path, log_dir, *, freecadcmd_path: Optional[str] = None, progress=None,
                        cancel=None, ladder_mm=None, ladder_extent_steps: int = LADDER_EXTENT_STEPS,
                        extreme_band_mm: float = 0.01, seating_resolution_mm=None,
                        targets: Optional[AlignmentTargets] = None,
                        scale_search: bool = False) -> VendorInspection:
    """@brief Measure a manufacturer's STEP with FreeCAD: the evidence the alignment reads.

    @param step_path The STEP (the project's copy, `VendorFile.path`).
    @param log_dir Folder of ``freecad.log`` (the component's output folder).
    @param freecadcmd_path FreeCAD's command-line executable; None finds it.
    @param progress Optional callable receiving each output line.
    @param cancel Cancellation channel (`threading.Event`-like) or None.
    @param ladder_mm Absolute section depths from each end of each axis,
        VENDOR mm; None: `vendor_align.section_ladder` over `ALLOWED_SCALES`,
        so the dense ladder holds at 1, 25.4 and 1/25.4 (an inspection runs
        once, before anyone knows whether a scale will be proposed).
    @param ladder_extent_steps Levels spread over each axis' whole extent
        (`vendor_align.LADDER_EXTENT_STEPS`): leads longer than the dense
        ladder are crossed too.
    @param extreme_band_mm Distance, mm, within which a planar face counts as
        lying on the model's extreme plane.
    @param seating_resolution_mm Width, VENDOR mm, down to which the child
        bisects a step between two section levels; 0: no bisection; None:
        `vendor_align.seating_resolution_for(targets, scale_search=...)`
        (review D5-L1, 2026-11-21) -- 0 for a footprint without holes,
        whose seating plane is the model's bottom; otherwise
        `SEATING_RESOLUTION_MM` MODEL mm at scale 1, or at every scale of
        `ALLOWED_SCALES` when `scale_search`.
    @param targets The footprint the model will be aligned with
        (`vendor_align.targets_from_*`); None: not known yet, the bisection
        runs (holes cannot be ruled out).
    @param scale_search Whether the alignment will also search the scales
        25.4 and 1/25.4 (`align_vendor_step(try_scales=True)`). Declared
        choice: off by default, as in `align`; a scaled placement read from
        an inspection made without it says its seating is not exact, and a
        scale proposal is never applied anyway.
    @return The validated evidence, declared unit, header and warnings.
    @throws Cad3DCancelled When `cancel` is set.
    @throws VendorStepError When the child fails, writes no evidence, writes
        evidence out of schema (`EvidenceError`'s text), or measured other
        bytes than the file hashes to now (the file changed meanwhile).
    @throws Cad3DError When FreeCAD cannot be found or stays silent past
        the watchdog.
    @throws OSError When the STEP cannot be read.
    """
    step_path = Path(step_path)
    sha = file_sha256(step_path)
    header, unit, warnings = read_vendor_header(step_path)
    with tempfile.TemporaryDirectory(prefix="kicadgen-vendor-") as scratch:
        evidence_path = Path(scratch) / "evidence.json"
        params = {"mode": "inspect", "source_path": str(step_path), "evidence_path": str(evidence_path),
                  "evidence_staging": str(staging_path(evidence_path)),
                  "ladder_mm": list(section_ladder(ALLOWED_SCALES) if ladder_mm is None else ladder_mm),
                  "ladder_extent_steps": int(ladder_extent_steps), "extreme_band_mm": float(extreme_band_mm),
                  "seating_resolution_mm": float(
                      seating_resolution_for(targets, scale_search=scale_search) if seating_resolution_mm is None
                      else seating_resolution_mm)}
        output, _code = _run_child(params, log_dir, freecadcmd_path, progress, cancel)
        failure = _child_failure_message(output)
        if failure is not None:
            raise VendorStepError(failure)
        if "KICADGEN_VENDOR_EVIDENCE_OK" not in output or not evidence_path.is_file():
            raise VendorStepError(tx("FreeCAD non ha prodotto le prove del modello STEP del costruttore.\n\n"
                                     "Output freecadcmd:\n{tail}", tail=_tail(output)))
        try:
            data = json.loads(evidence_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise VendorStepError(tx("Prove del modello STEP non valide: {field}.", field="$")) from exc
    if not isinstance(data, dict):
        raise VendorStepError(tx("Prove del modello STEP non valide: {field}.", field="$"))
    if data.get("source_sha256") != sha:
        raise VendorStepError(tx("Il modello STEP del costruttore {path} è cambiato durante la lettura.",
                                 path=step_path))
    # The unit is read from the file's text here, by the one parser of the
    # project; the child cannot import it.
    data["declared_unit"] = unit.to_json()
    try:
        evidence = VendorEvidence.from_json(data)
    except ValueError as exc:
        raise VendorStepError(str(exc)) from exc
    return VendorInspection(step_path, sha, evidence, unit, header, tuple(warnings + _child_warnings(output)))


def align_vendor_step(evidence: VendorEvidence, targets: AlignmentTargets, *, cancel=None,
                      try_mirror: bool = False, try_scales: bool = False) -> AlignmentResult:
    """@brief `vendor_align.align`, stopped by the same cancel channel as the FreeCAD runs.

    @param evidence `VendorInspection.evidence`.
    @param targets The footprint's pads (`vendor_align.targets_from_*`).
    @param cancel Cancellation channel (`threading.Event`-like) or None.
    @param try_mirror Also search the mirror image when nothing proper fits.
    @param try_scales Also search the scales 25.4 and 1/25.4 when nothing fits.
    @return The alignment's result (only `STATUS_ALIGNED` carries a transform).
    @throws Cad3DCancelled When `cancel` is set during the search.
    @note Pure Python, up to seconds on a large footprint: run it off the
        GUI thread.
    """
    should_stop: Optional[Callable[[], bool]] = cancel.is_set if cancel is not None else None
    try:
        return align(evidence, targets, should_stop=should_stop, try_mirror=try_mirror, try_scales=try_scales)
    except AlignmentCancelled as exc:
        raise Cad3DCancelled() from exc


# ── Transforms ─────────────────────────────────────────────────────────────

def check_scale(scale) -> float:
    """@brief The scale factor, refused unless it is one of `ALLOWED_SCALES`.

    @param scale The factor asked for.
    @return The allowed factor it equals (exactly the constant).
    @throws VendorStepError When it is not a finite number equal, within
        float noise, to 1, 25.4 or 1/25.4 (user decision: no free factor).
    """
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale):
        raise VendorStepError(tx("Scala del modello STEP non ammessa: {scale} (ammesse 1, 25,4 e 1/25,4).",
                                 scale=scale))
    for allowed in ALLOWED_SCALES:
        if abs(scale - allowed) <= SCALE_RELATIVE_TOLERANCE * allowed:
            return allowed
    raise VendorStepError(tx("Scala del modello STEP non ammessa: {scale} (ammesse 1, 25,4 e 1/25,4).",
                             scale=scale))


def manual_matrix(offset=(0.0, 0.0, 0.0), rotate_deg=(0.0, 0.0, 0.0), scale=1.0) -> tuple:
    """@brief The matrix of a transform typed by the user: any offset and rotation, an allowed scale.

    @param offset (x, y, z), mm, MODEL frame.
    @param rotate_deg (rx, ry, rz), degrees, any angle (not only quarter turns).
    @param scale One factor among `ALLOWED_SCALES`, applied to all three axes.
    @return `vendor_align.transform_matrix(offset, rotate_deg, scale)`: the
        ONE matrix used for the preview and for the published file.
    @throws VendorStepError When the scale is not allowed, or a value is not
        finite (`vendor_align`'s text).
    """
    factor = check_scale(scale)
    try:
        return transform_matrix(offset, rotate_deg, factor)
    except ValueError as exc:
        raise VendorStepError(str(exc)) from exc


def check_bake_matrix(matrix) -> float:
    """@brief Check that a 4x4 matrix may be baked into a published STEP; return its scale.

    @param matrix Four rows of four numbers (`vendor_align.transform_matrix`).
    @return The scale, one of `ALLOWED_SCALES`.
    @throws VendorStepError When the matrix is not four rows of four finite
        numbers ending with (0, 0, 0, 1), its linear part is not an
        allowed uniform scale times a proper rotation (a mirror, a shear or
        a free factor is refused).
    """
    def bad(field):
        """The refusal, naming the field."""
        return VendorStepError(tx("Trasformazione del modello STEP non valida: {field}.", field=field))

    try:
        rows = [[float(v) for v in row] for row in matrix]
    except (TypeError, ValueError) as exc:
        raise bad("matrix") from exc
    if len(rows) != 4 or any(len(row) != 4 for row in rows) or \
            not all(math.isfinite(v) for row in rows for v in row):
        raise bad("matrix")
    if rows[3] != [0.0, 0.0, 0.0, 1.0]:
        raise bad("matrix[3]")
    linear = [row[:3] for row in rows[:3]]
    det = (linear[0][0] * (linear[1][1] * linear[2][2] - linear[1][2] * linear[2][1])
           - linear[0][1] * (linear[1][0] * linear[2][2] - linear[1][2] * linear[2][0])
           + linear[0][2] * (linear[1][0] * linear[2][1] - linear[1][1] * linear[2][0]))
    if not det > 0:
        raise bad("mirror")
    scale = check_scale(det ** (1.0 / 3.0))
    for i in range(3):
        for j in range(3):
            dot = sum(linear[k][i] * linear[k][j] for k in range(3)) / (scale * scale)
            if abs(dot - (1.0 if i == j else 0.0)) > ROTATION_TOLERANCE:
                raise bad("rotation")
    return scale


def bake_matrix_of(choice) -> tuple:
    """@brief The 4x4 matrix a build may bake, from the alignment's choice or a typed transform.

    Review D5-M1 (2026-11-21): an AMBIGUOUS result's candidate whose seating
    plane is not exact, picked by the user, used to be baked at the
    ladder's height. Its matrix is now None until the user confirms the
    height (`vendor_align.confirm_seating`), and a build re-checks here.

    @param choice A `vendor_align.Candidate` (it must be `bakeable`), a
        `vendor_align.AlignmentResult` (its `transform`, only an ALIGNED
        result with an exact seat), or four rows of four numbers typed by
        the user (`manual_matrix`: the user stated the whole transform).
    @return The matrix rows, still to be checked by `check_bake_matrix`.
    @throws VendorStepError With the reason, translated: no matrix (an
        unconfirmed seat or an unaligned result), a seat known only to an
        interval, a placement that does not put one terminal on every pad,
        or a mirror image.
    """
    if isinstance(choice, AlignmentResult):
        if choice.transform is not None:
            return choice.transform
        if len(choice.candidates) == 1:
            # SEATING_UNCONFIRMED: the reason is its one candidate's.
            return bake_matrix_of(choice.candidates[0])
        raise VendorStepError(tx("Modello STEP del costruttore: l'allineamento non ha dato una sola posizione "
                                 "da pubblicare; sceglierne una o inserire la trasformazione a mano."))
    if isinstance(choice, Candidate):
        if choice.mirrored:
            raise VendorStepError(tx("Trasformazione del modello STEP non valida: {field}.", field="mirror"))
        if not choice.valid:
            raise VendorStepError(tx("Modello STEP del costruttore: la posizione scelta non mette un terminale "
                                     "su ogni pad; non si può pubblicare."))
        if not choice.bakeable:
            bracket = choice.seating_bracket_mm
            raise VendorStepError(tx(
                "Modello STEP del costruttore: l'altezza di appoggio della posizione scelta è nota solo entro "
                "{bracket} mm; confermarla prima di pubblicare il modello.",
                bracket="?" if bracket is None else f"{bracket:.3f}"))
        return choice.matrix
    if choice is None:
        raise VendorStepError(tx("Modello STEP del costruttore: nessuna trasformazione da pubblicare "
                                 "(posizione non confermata)."))
    return choice


def transformed_model_box(evidence: VendorEvidence, matrix) -> tuple:
    """@brief The box, MODEL frame, mm, of the solids' boxes moved by `matrix`.

    @param evidence The vendor evidence (VENDOR frame).
    @param matrix A 4x4 matrix (`transform_matrix`).
    @return (min xyz, max xyz). Exact for quarter-turn rotations (the box of
        a moved box is a box); for any other angle it encloses the model and
        may be larger: an envelope, never a measure of the outline.
    """
    corners = []
    for solid in evidence.solids:
        low, high = solid.bbox_min, solid.bbox_max
        corners += [(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])]
    moved = apply_transform(matrix, corners)
    return (tuple(min(p[i] for p in moved) for i in range(3)), tuple(max(p[i] for p in moved) for i in range(3)))


# ── Build and publish ──────────────────────────────────────────────────────

def vendor_description(name: str, original_name: str) -> list:
    """@brief The ``FILE_DESCRIPTION`` lines of a published manufacturer model.

    @param name Component output name.
    @param original_name The manufacturer's file name.
    @return The component's name, what the file is, and «Geometry from
        <original name>» (user decision 2026-11-19, item 26 question 2).
        English, like every generated file.
    """
    return [str(name), VENDOR_MODEL_LINE, GEOMETRY_FROM_LINE.format(file=original_name)]


def label_vendor_step_text(step_text: str, name: str, original_name: str,
                           vendor_header: Optional[StepHeader]):
    """@brief Label a built STEP text: the component's name, the manufacturer's credits, the source file.

    @param step_text The text FreeCAD exported (Latin-1 mapped bytes).
    @param name Component output name.
    @param original_name The manufacturer's file name.
    @param vendor_header The manufacturer file's header, or None (no credits kept).
    @return `step_identity.LabelledStep`.
    @throws StepLabelError When the exported text cannot be labelled safely.
    """
    author = vendor_header.author_literal if vendor_header is not None else None
    organization = vendor_header.organization_literal if vendor_header is not None else None
    return label_step(step_text, name, step_originating_system(), vendor_description(name, original_name),
                      author=author, organization=organization)


def backup_path(final: Path) -> Path:
    """@brief Where a previous output waits while a build publishes.

    @param final A published output path.
    @return The sibling ``<stem>.kicadgen-previous<suffix>``.
    """
    final = Path(final)
    return final.with_name(f"{final.stem}{BACKUP_MARKER}{final.suffix}")


def model_outputs(output_dir, name: str) -> dict:
    """@brief The files of a component's published model, by role.

    @param output_dir The component's output folder.
    @param name Component output name.
    @return {"step", "wrl", "mesh", "fcstd": path} under ``<name>.3dshapes``,
        the names every generator uses.
    @throws ValueError When `name` is not a valid output name.
    """
    validate_output_name(name)
    shapes = Path(output_dir) / f"{name}.3dshapes"
    return {"step": shapes / f"{name}.step", "wrl": shapes / f"{name}.wrl",
            "mesh": shapes / f"{name}.preview.json", "fcstd": shapes / f"{name}.FCStd"}


def journal_path(output_dir, name: str) -> Path:
    """@brief The journal of a publication in progress: ``<name>.3dshapes/<name>.kicadgen-publish.json``.

    @param output_dir The component's output folder.
    @param name Component output name.
    @return The journal's path (present only while a publication runs, or
        after a program killed during one).
    @throws ValueError When `name` is not a valid output name.
    """
    return model_outputs(output_dir, name)["step"].parent / f"{name}{PUBLISH_JOURNAL_SUFFIX}"


#: Version of the publication journal: entries named relative to the
#: ``.3dshapes`` folder, each with the size and SHA-256 of the file the
#: publication put under that name. A journal of another version is not
#: acted on (`recover_interrupted_publication`).
JOURNAL_VERSION = 2


def _write_journal(journal: Path, data: dict) -> None:
    """Write the publication journal durably (`fsutil.atomic_write_bytes`)."""
    atomic_write_bytes(journal, json.dumps(data).encode("utf-8"))


def _file_identity(path: Path) -> dict:
    """{"size", "sha256"} of a file's bytes (OSError when it cannot be read)."""
    return {"size": Path(path).stat().st_size, "sha256": file_sha256(path)}


def _holds(path: Path, identity) -> bool:
    """Whether `path` is a file whose size and SHA-256 are `identity`'s; False when absent or unreadable."""
    if not isinstance(identity, dict):
        return False
    try:
        return path.is_file() and path.stat().st_size == identity.get("size") \
            and file_sha256(path) == identity.get("sha256")
    except OSError:
        return False


@dataclass(frozen=True)
class PublicationRecovery:
    """@brief What `recover_publication` did and what it could not do.

    @note `restored`: finals put back from their backup. `stranded`: backups
        that still hold the previous model because putting them back failed
        (a program holds the file). `journal`: the journal's path when it is
        still there afterwards (None when gone); while it is, no new
        publication may start (review D5-M2).
    """

    restored: tuple = ()
    stranded: tuple = ()
    journal: Optional[Path] = None

    @property
    def pending(self) -> bool:
        """@brief Whether an interrupted publication is still unfinished.

        @return True while its journal remains (`journal` is not None).
        """
        return self.journal is not None


def recover_interrupted_publication(output_dir, name: str) -> list:
    """@brief `recover_publication`, returning only the paths put back from their backup.

    @param output_dir The component's output folder.
    @param name Component output name.
    @return The restored finals (`PublicationRecovery.restored`) as a list.
    @note A caller that must know whether something is left over (a
        stranded backup, a journal that remains) uses `recover_publication`.
    """
    return list(recover_publication(output_dir, name).restored)


def recover_publication(output_dir, name: str) -> PublicationRecovery:
    """@brief Finish or undo a publication that a killed program left half done.

    @param output_dir The component's output folder.
    @param name Component output name.
    @return The restored finals, the backups that could not be put back
        (stranded) and the journal if it remains.
    @note Decided by the journal `_publish_together` writes BEFORE it moves
        anything, AND by what is on disk now, ONCE for the whole publication
        (its files are one model: an old preview beside a newer STEP would
        describe another model): «committed» -> every new file is in place,
        the backups are deleted. Otherwise the publication is SUPERSEDED when
        any final holds bytes it could not have left there: present, not the
        bytes the journal records for it (a final the publication only
        removes records none), and either moved aside (its backup exists) or
        absent before the publication. Something wrote the component's model
        after the interruption -- the generator, a later build -- and it is
        newer than every backup: nothing is restored, every backup is
        deleted, and a warning is logged. When not superseded, each final
        whose backup exists gets it back, and a final the publication added
        (absent before) is removed when it still holds the journal's bytes.
        A final listed as existing whose backup is absent was never moved:
        it stays.
    @note A backup that cannot be put back keeps the journal (still not
        committed): the next build's recovery tries again, and nothing
        says the previous model is back while it is not.
    @note Only the files of THIS component's ``<name>.3dshapes`` folder are
        ever touched: the journal names them relative to that folder and an
        entry that is not one of `model_outputs`' file names (a path, a
        «..», another file) is ignored. A journal of another version or
        unreadable is removed and nothing else is done. No journal, nothing
        to do.
    """
    journal = journal_path(output_dir, name)

    def outcome(restored=(), stranded=()) -> PublicationRecovery:
        """The recovery's result, with the journal named while it is still there."""
        return PublicationRecovery(tuple(restored), tuple(stranded), journal if journal.exists() else None)

    try:
        data = json.loads(journal.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return PublicationRecovery()
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or data.get("version") != JOURNAL_VERSION \
            or not isinstance(data.get("entries"), list):
        # An unreadable journal, or one whose entries this version cannot
        # verify, says nothing: the files are left as they are.
        _quiet_unlink(journal)
        return outcome()
    folder = journal.parent
    allowed = {path.name for path in model_outputs(output_dir, name).values()}
    committed = data.get("committed") is True
    entries = [entry for entry in data["entries"] if isinstance(entry, dict)
               and isinstance(entry.get("name"), str) and entry["name"] in allowed]
    if committed:
        for entry in entries:
            _quiet_unlink(backup_path(folder / entry["name"]))
        _quiet_unlink(journal)
        return outcome()
    newer = [folder / entry["name"] for entry in entries if _written_since(folder / entry["name"], entry)]
    if newer:
        # One decision for the whole model: restoring any backup now would
        # put a piece of the old model beside the newer one.
        for entry in entries:
            _quiet_unlink(backup_path(folder / entry["name"]))
        _quiet_unlink(journal)
        logging.getLogger(__name__).warning(
            "interrupted publication of %s superseded by newer files (%s): nothing restored, backups removed",
            name, ", ".join(path.name for path in newer))
        return outcome()
    restored, stranded = [], []
    for entry in entries:
        final = folder / entry["name"]
        backup = backup_path(final)
        if backup.exists():
            try:
                replace_file(backup, final)
                restored.append(final)
            except OSError:
                stranded.append(backup)
        elif entry.get("existed") is not True and _holds(final, entry.get("new")):
            _quiet_unlink(final)
    if not stranded:
        _quiet_unlink(journal)
    return outcome(restored, stranded)


def _written_since(final: Path, entry: dict) -> bool:
    """@brief Whether a final holds bytes an interrupted publication cannot have left there.

    @param final The final path of one journal entry.
    @param entry The entry: whether the final existed, the bytes ("new") the
        publication puts under its name (None: it only removes the final).
    @return True when the final is present, does not hold the recorded bytes,
        and the publication had moved it aside (its backup exists) or found
        it absent: only a later writer can have put it there. A present
        final that existed and was never moved (no backup) holds the old
        model's bytes: False.
    """
    if not final.exists() or _holds(final, entry.get("new")):
        return False
    return backup_path(final).exists() or entry.get("existed") is not True


def _quiet_unlink(path: Path) -> None:
    """Remove a file if present; cleanup never raises."""
    try:
        retry_transient(path.unlink)
    except OSError:
        pass


class PublicationPending(OSError):
    """@brief A new publication refused because the journal of an earlier one is still there.

    @note Never overwrite a live journal (review D5-M2): it is the only
        record of where the previous model waits. `journal` is its path.
    """

    def __init__(self, journal: Path):
        """@brief Record the journal that blocks the publication."""
        super().__init__(f"publication journal still present: {journal}")
        self.journal = Path(journal)


class RollbackIncomplete(OSError):
    """@brief A publication failed and some previous files could not be put back either.

    @note `cause` is the error that stopped the publication; `waiting` the
        backups (``<stem>.kicadgen-previous<suffix>``) that still hold the
        previous model. The publication journal is kept, not committed, so
        `recover_interrupted_publication` (run by the next build) puts them
        back.
    """

    def __init__(self, cause: OSError, waiting: tuple):
        """@brief Record the failure and the backups left in place."""
        super().__init__(str(cause))
        self.cause = cause
        self.waiting = tuple(waiting)


def _publish_together(pairs: list, journal: Path) -> list:
    """@brief Put every staged output in place at once, or none.

    @param pairs (staged path or None, final path), the STEP pair LAST; a
        None staged path means the final must not remain (an output of the
        previous model that the new one does not have). Every final lies in
        the journal's folder.
    @param journal Where the publication is recorded first, so a program
        killed half way is undone or completed later
        (`recover_interrupted_publication`): one entry per final, its name
        relative to the folder, whether it existed, and the size and SHA-256
        of the staged file that will take its name.
    @return The finals removed because the new model has no such output.
    @throws OSError When a staged file cannot be read for the journal or a
        rename fails; every previous file is back under its name and no new
        one remains.
    @throws RollbackIncomplete When a rename fails AND a previous file
        cannot be put back: its backup stays (`RollbackIncomplete.waiting`)
        with the journal, which the next build's recovery acts on.
    @throws PublicationPending When the journal already exists: an earlier
        publication is unfinished and its journal is never overwritten
        (nothing is moved).
    @throws ValueError When a final lies outside the journal's folder (a
        caller's mistake: the journal could not name it).
    """
    for _staged, final in pairs:
        if Path(final).parent != journal.parent:
            raise ValueError(f"{final} is not in {journal.parent}")
    if journal.exists():
        raise PublicationPending(journal)
    existed = [final for _staged, final in pairs if final.exists()]
    entries = [{"name": final.name, "existed": final in existed,
                "new": _file_identity(staged) if staged is not None else None} for staged, final in pairs]
    _write_journal(journal, {"version": JOURNAL_VERSION, "entries": entries, "committed": False})
    moved, published = [], []
    try:
        for final in existed:
            replace_file(final, backup_path(final))
            moved.append(final)
        for staged, final in pairs:
            if staged is not None:
                replace_file(staged, final)
                published.append(final)
        _write_journal(journal, {"version": JOURNAL_VERSION, "entries": entries, "committed": True})
    except OSError as exc:
        for final in published:
            _quiet_unlink(final)
        waiting = []
        for final in moved:
            try:
                replace_file(backup_path(final), final)
            except OSError:
                waiting.append(backup_path(final))
        if waiting:
            # The rollback itself failed: the journal (not committed) stays,
            # so the next build's recovery puts these backups back.
            raise RollbackIncomplete(exc, tuple(waiting)) from exc
        _quiet_unlink(journal)
        raise
    for final in moved:
        _quiet_unlink(backup_path(final))
    _quiet_unlink(journal)
    return [final for staged, final in pairs if staged is None and final in moved]


def _pending_message(journal: Path) -> str:
    """The translated refusal of a publication while an earlier one's journal remains."""
    return tx("Pubblicazione del modello STEP del costruttore rifiutata: una pubblicazione precedente interrotta "
              "è ancora registrata in {path} e non si è potuta concludere. Chiudere il programma che tiene aperti "
              "i file del modello (un visualizzatore o KiCad) e riprovare.", path=journal)


def _refuse_while_pending(recovery: PublicationRecovery) -> None:
    """@brief Refuse a new publication while an earlier one is unfinished (review D5-M2).

    @param recovery What `recover_publication` just did.
    @throws VendorStepError Naming the backups that still hold the previous
        model (or the journal when no backup is left) and the remedy; the
        journal is kept, so a later build finishes the recovery.
    """
    if recovery.stranded:
        raise VendorStepError(tx(
            "Pubblicazione del modello STEP del costruttore rifiutata: il modello precedente è ancora in {paths} "
            "e non si è potuto rimetterlo al suo posto. Chiudere il programma che tiene aperto il file (un "
            "visualizzatore o KiCad) e riprovare.", paths=", ".join(str(path) for path in recovery.stranded)))
    if recovery.pending:
        raise VendorStepError(_pending_message(recovery.journal))


def _file_error(path, exc) -> VendorStepError:
    """The translated error of a file operation of a build that failed (`build_vendor_step`)."""
    return VendorStepError(tx("Modello STEP del costruttore: operazione sul file {path} non riuscita: {exc}",
                              path=path, exc=exc))


@dataclass(frozen=True)
class VendorBuild:
    """@brief A manufacturer's model baked and published as the component's model.

    @note `step_path` is ``<name>.3dshapes/<name>.step``; `wrl_path` and
        `mesh_path` None when the child could not write them (`warnings` say
        why); `step_sha256` the hash of the published STEP (the project
        records it); `removed` the previous model's files the new one has no
        counterpart for (a generated model's FCStd source, a WRL the
        build could not write): removed, never left beside the new STEP.
    """

    step_path: Path
    wrl_path: Optional[Path]
    mesh_path: Optional[Path]
    step_sha256: str
    matrix: tuple
    scale: float
    warnings: tuple = ()
    removed: tuple = ()


def build_vendor_step(source_path, matrix, output_dir, name: str, *, original_name: Optional[str] = None,
                      vendor_header: Optional[StepHeader] = None, expected_sha256: Optional[str] = None,
                      freecadcmd_path: Optional[str] = None, progress=None, cancel=None) -> VendorBuild:
    """@brief Bake `matrix` into a manufacturer's STEP and publish it as the component's model.

    @param source_path The manufacturer's STEP (the project's copy).
    @param matrix What to bake (`bake_matrix_of`): a `vendor_align.Candidate`
        that is `bakeable` (an inexact seat only after
        `vendor_align.confirm_seating`), an `AlignmentResult` (its
        `transform`), or the 4x4 VENDOR -> MODEL rows of `manual_matrix`;
        then checked by `check_bake_matrix`.
    @param output_dir The component's output folder.
    @param name Component output name: files ``<name>.3dshapes/<name>.*``.
    @param original_name The manufacturer's file name for the description;
        None = the source's file name.
    @param vendor_header The manufacturer file's header; None = read it from
        the source now.
    @param expected_sha256 When given, the source must still hash to it
        (`VendorFile.sha256`): a copy changed since its inspection is refused.
    @param freecadcmd_path FreeCAD's command-line executable; None finds it.
    @param progress Optional callable receiving each output line.
    @param cancel Cancellation channel (`threading.Event`-like) or None.
    @return The published files and what happened to them.
    @throws Cad3DCancelled When `cancel` is set, also after the child ended
        but before the publication: the previous model stays.
    @throws VendorStepError When the matrix is refused (an unbakeable
        candidate says why), a previous publication still waits to be
        finished (its backups or journal named, with the remedy), the source changed,
        the child fails or writes an incomplete STEP, a file of the build
        cannot be created, read or written (the message names it), or the
        publication fails (the previous model is put back).
    @throws Cad3DError When FreeCAD cannot be found or stays silent past the watchdog.
    @throws ValueError When `name` is not a valid output name.
    @note Nothing under a final name changes before every new output is
        complete and the STEP is labelled; then STEP, WRL and preview are
        renamed together, the STEP last (`recover_interrupted_publication`).
    """
    outputs = model_outputs(output_dir, name)
    matrix = bake_matrix_of(matrix)
    scale = check_bake_matrix(matrix)
    source_path = Path(source_path)
    if expected_sha256 is not None and not verify_vendor_file(source_path, expected_sha256):
        raise VendorStepError(tx("Il modello STEP del costruttore {path} è cambiato dopo l'importazione "
                                 "(impronta diversa).", path=source_path))
    original_name = original_name or source_path.name
    warnings = []
    if vendor_header is None:
        try:
            vendor_header, _unit, header_warnings = read_vendor_header(source_path)
        except OSError as exc:
            raise VendorStepError(tx("Il file {path} non è un modello STEP completo.", path=source_path)) from exc
        warnings += header_warnings
    try:
        outputs["step"].parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _file_error(outputs["step"].parent, exc) from exc
    _refuse_while_pending(recover_publication(output_dir, name))
    staged = {key: staging_path(outputs[key]) for key in ("step", "wrl", "mesh")}
    for path in staged.values():
        _quiet_unlink(path)
    rows = [list(map(float, row)) for row in matrix]
    params = {"mode": "build", "source_path": str(source_path), "matrix": rows,
              "staging_paths": {key: str(path) for key, path in staged.items()}}
    try:
        output, code = _run_child(params, output_dir, freecadcmd_path, progress, cancel)
        failure = _child_failure_message(output)
        if failure is not None:
            raise VendorStepError(failure)
        if "KICADGEN_STEP_OK" not in output or not staged["step"].is_file():
            raise VendorStepError(tx("Generazione STEP fallita.\n\nOutput freecadcmd:\n{tail}", tail=_tail(output)))
        if not _step_is_complete(staged["step"]):
            raise VendorStepError(tx("Generazione STEP fallita: il file STEP e' incompleto (manca "
                                     "la chiusura END-ISO-10303-21;).\n\nOutput freecadcmd:\n{tail}",
                                     tail=_tail(output)))
        warnings += _child_warnings(output)
        if "KICADGEN_STEP_COLORS_OK" not in output:
            warnings.append(tx("STEP esportato senza colori: {exc}", exc=tx("nessun esito da FreeCAD")))
        # Identity of the published file (question 2). Cosmetic like in
        # `step_generator.label_step_file`: a text that cannot be labelled
        # safely is published as exported, with a warning.
        try:
            original = staged["step"].read_bytes()
        except OSError as exc:
            raise _file_error(staged["step"], exc) from exc
        try:
            labelled = label_vendor_step_text(original.decode("latin-1"), name, original_name, vendor_header)
            if labelled.root_neutral:
                # `labelled.warnings` is non-empty only in this case, where
                # the header DOES carry the component's name: the generator's
                # sentence for it, never «left with FreeCAD's default names».
                warnings.append(root_neutral_warning(labelled.root_name))
            staged["step"].write_bytes(labelled.text.encode("latin-1"))
            if not _step_is_complete(staged["step"]):
                staged["step"].write_bytes(original)
                raise StepLabelError(tx("STEP senza terminatore"))
        except StepLabelError as exc:
            warnings.append(tx("Modello STEP lasciato con i nomi predefiniti di FreeCAD: {exc}", exc=exc))
        except OSError as exc:
            raise _file_error(staged["step"], exc) from exc
        wrl_ok = "KICADGEN_WRL_OK" in output and staged["wrl"].is_file()
        mesh_ok = "KICADGEN_MESH_OK" in output and staged["mesh"].is_file()
        warnings += missing_output_warnings(output, code)
        try:
            step_sha = file_sha256(staged["step"])
        except OSError as exc:
            raise _file_error(staged["step"], exc) from exc
        pairs = [(staged["wrl"] if wrl_ok else None, outputs["wrl"]),
                 (staged["mesh"] if mesh_ok else None, outputs["mesh"]),
                 # The generated model's FreeCAD source does not describe this STEP.
                 (None, outputs["fcstd"]),
                 (staged["step"], outputs["step"])]
        # The last point where an interruption can still keep the previous
        # model: the child may have finished after the user asked to stop.
        if cancel is not None and cancel.is_set():
            raise Cad3DCancelled()
        try:
            removed = _publish_together(pairs, journal_path(output_dir, name))
        except PublicationPending:
            # A journal appeared while the child ran (another build of the
            # same component may be publishing right now): refused, never
            # an overwrite, and no recovery run on a journal that may be live.
            raise VendorStepError(_pending_message(journal_path(output_dir, name))) from None
        except RollbackIncomplete as exc:
            # Never «previous model restored» while it waits under another name.
            raise VendorStepError(tx(
                "Pubblicazione del modello STEP del costruttore fallita e ripristino incompleto: il modello "
                "precedente è ancora in {paths} e verrà rimesso al suo posto alla prossima generazione del "
                "modello STEP: {exc}",
                paths=", ".join(str(path) for path in exc.waiting), exc=exc.cause)) from exc
        except OSError as exc:
            raise VendorStepError(tx("Pubblicazione del modello STEP del costruttore fallita, ripristinato "
                                     "il modello precedente: {exc}", exc=exc)) from exc
    finally:
        # A staging file is never a result, after a success or a failure.
        for path in staged.values():
            _quiet_unlink(path)
    return VendorBuild(outputs["step"], outputs["wrl"] if wrl_ok else None, outputs["mesh"] if mesh_ok else None,
                       step_sha, tuple(tuple(row) for row in rows), scale, tuple(warnings), tuple(removed))


__all__ = [
    "ALLOWED_SCALES", "BACKUP_MARKER", "FAILURE_MESSAGES", "GEOMETRY_FROM_LINE", "JOURNAL_VERSION",
    "PUBLISH_JOURNAL_SUFFIX", "PublicationPending", "PublicationRecovery", "RollbackIncomplete",
    "STEP_EXTENSIONS",
    "VENDOR_FOLDER_SUFFIX", "VENDOR_MODEL_LINE", "VendorBuild", "VendorFile", "VendorInspection",
    "VendorStepError", "align_vendor_step", "backup_path", "bake_matrix_of", "build_vendor_step",
    "check_bake_matrix",
    "check_scale", "file_sha256", "import_vendor_step", "inspect_vendor_step", "journal_path", "label_vendor_step_text",
    "manual_matrix", "model_outputs", "read_vendor_header", "recover_interrupted_publication",
    "recover_publication",
    "transformed_model_box", "vendor_description", "vendor_folder", "verify_vendor_file",
]
