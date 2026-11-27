"""@brief Inspect or re-place a manufacturer's STEP model inside headless FreeCAD.

Item 26 of the plan in HANDOFF.md («PIANO VOCE 26», work package WP3). It is
not meant to be imported by ordinary code: it only runs through
``freecadcmd freecad_vendor_step.py <params>`` (see `vendor_step.py`), where
FreeCAD and Part are supplied by the FreeCAD environment. Like
`freecad_build_body.py` it imports nothing of the project: the numbers it
needs (section ladder, heartbeat interval, staging names) travel in the JSON
parameters.

Two modes, chosen by ``"mode"`` in the parameters:

- ``inspect``: import the STEP and write the EVIDENCE that
  `vendor_align.VendorEvidence.from_json` reads (schema version 1, VENDOR
  frame, mm): every solid with its box, volume, validity and label; the
  horizontal sections at each depth of the ladder (the parent's absolute
  depths plus ``ladder_extent_steps`` levels over each axis' extent, plus
  the levels that bisect a step between two of them down to
  ``seating_resolution_mm``, `_step_levels`) from
  each end of the three axes; the planar faces on the extreme planes with their outward
  normal; every planar face perpendicular to an axis. ``declared_unit`` is
  left null and ``source_sha256`` holds the hash of the bytes read: the
  parent adds the unit, read from the file's text by
  `vendor_align.declared_length_unit` (one parser, in the parent).
- ``build``: import the STEP, move every solid by the 4x4 matrix the parent
  sends (`vendor_align.transform_matrix`, column vectors, rows given), keep
  the face colours, and export the STEP, the WRL (KiCad's 0.1 inch units)
  and the preview mesh JSON under the STAGING names the parent gives. This
  mode never publishes: the parent checks, labels and publishes the files
  together, so a failed build leaves the previous model in place.

Output lines (the parent reads them, never a translated text):
``KICADGEN_VENDOR_EVIDENCE_OK:<path>``, ``KICADGEN_STEP_OK:<path>``,
``KICADGEN_STEP_COLORS_OK:<path>``, ``KICADGEN_WRL_OK``/``_FAILED:<reason>``,
``KICADGEN_MESH_OK``/``_FAILED:<reason>``, ``KICADGEN_VENDOR_FAILED:<code>
<detail>`` for a structural failure (codes in `FAILURE_*`),
``KICADGEN_WARN:<json>`` for a warning the parent translates, and
``KICADGEN_HEARTBEAT:`` lines during long steps.
"""

import hashlib
import json
import math
import os
import sys
import threading
import time

import FreeCAD
import Part

#: Structural failure codes, printed after KICADGEN_VENDOR_FAILED: and mapped
#: to translated sentences by the parent (`vendor_step.FAILURE_MESSAGES`).
FAILURE_IMPORT = "import_failed"
FAILURE_NO_SOLIDS = "no_solids"
FAILURE_BAD_PARAMS = "bad_params"
FAILURE_BAD_MATRIX = "bad_matrix"
FAILURE_STEP_INCOMPLETE = "step_incomplete"

#: Closing keyword of every ISO 10303-21 file and how much of the tail is
#: searched for it: the rule of `kicad_library.step_file_is_complete`, which
#: this script cannot import.
_STEP_TRAILER = b"END-ISO-10303-21;"
_STEP_TAIL_BYTES = 4096

#: KiCad reads .wrl files in units of 0.1 inch: mm are divided by 2.54
#: (`freecad_build_body._VRML_SCALE`, the same number).
_VRML_SCALE = 1.0 / 25.4 * 10.0

#: Largest deviation, mm, between an edge and the points that stand for it
#: when a section's outer boundary is discretised (the evidence schema asks
#: for 1 um on `max_radius_mm`).
_DISCRETISE_DEFLECTION_MM = 0.0005

#: Smallest area, mm2, of a section region or a face kept in the evidence:
#: float slivers of a cut that grazes an edge, not material.
_MIN_AREA_MM2 = 1e-9

#: Largest off-axis component of a unit normal for a planar face to count as
#: perpendicular to an axis (the evidence validator accepts 1e-6).
_AXIS_NORMAL_TOLERANCE = 1e-7

#: Two section regions whose in-plane sides differ by no more than this, mm,
#: are the same region for the step bisection (`_step_levels`): a region's
#: box comes from its outer boundary discretised within
#: `_DISCRETISE_DEFLECTION_MM`, so each side of two boxes of one region may
#: differ by up to four times that. Measurement noise, not a tuned value.
_REGION_TOLERANCE_MM = 4 * _DISCRETISE_DEFLECTION_MM

#: Fallback heartbeat interval, seconds; the parameters carry the real one
#: (`process_log.heartbeat_interval` of the watchdog's timeout).
_HEARTBEAT_INTERVAL_S = 60.0

_AXES = ("x", "y", "z")
_ENDS = ("min", "max")


def _warn(template, **values):
    """Send a warning to the parent, which translates the Italian template (`messages.child_warning_text`)."""
    payload = {"t": template,
               "v": {key: value if value is None or isinstance(value, (bool, int, float, str))
                     else str(value) for key, value in values.items()}}
    print("KICADGEN_WARN:" + json.dumps(payload, ensure_ascii=False), flush=True)


def _fail(code, detail=""):
    """Print a structural failure for the parent and end the child with a failing exit code."""
    print(f"KICADGEN_VENDOR_FAILED:{code} {detail}".rstrip(), flush=True)
    sys.exit(2)


class _Heartbeat:
    """@brief Keep the parent's silence watchdog informed during one long step.

    @note Same contract as `freecad_build_body._StepHeartbeat`: a daemon
        thread prints a line every interval while the C++ call releases the
        GIL, and `beat_if_due` is called from the Python loops. A parse that
        holds the GIL is covered by the parent's CPU accounting of the job
        (`process_log.CpuActivity`).
    """

    def __init__(self, step, interval):
        """@brief Prepare the heartbeat of `step`, beating every `interval` seconds."""
        self._step = str(step)
        self._interval = max(float(interval or _HEARTBEAT_INTERVAL_S), 0.5)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._started = self._last = time.monotonic()

    def __enter__(self):
        """@brief Start the beating thread."""
        self._started = self._last = time.monotonic()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="kicadgen-vendor-heartbeat")
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        """@brief Stop the beating thread; exceptions propagate."""
        with self._lock:
            self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=min(self._interval, 5.0))
            self._thread = None
        return False

    def beat_if_due(self):
        """@brief Beat from the working thread when an interval has elapsed."""
        if time.monotonic() - self._last >= self._interval:
            self._beat()

    def _loop(self):
        """Beat every interval until stopped."""
        while not self._stop.wait(self._interval):
            self._beat()

    def _beat(self):
        """Print one heartbeat line; a closed stdout stops the beating."""
        with self._lock:
            if self._stop.is_set():
                return
            now = time.monotonic()
            self._last = now
            try:
                sys.stdout.write(f"KICADGEN_HEARTBEAT:{self._step}; elapsed={int(now - self._started)}s\n")
                sys.stdout.flush()
            except Exception:  # noqa: BLE001 - a closed stdout: the beat is not the work
                self._stop.set()


def _sha256(path):
    """Hex SHA-256 of a file's bytes."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _step_export_complete(path):
    """Whether an exported STEP ends with the ISO 10303-21 trailer (blanks and NUL padding allowed)."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - _STEP_TAIL_BYTES))
            tail = handle.read()
    except OSError:
        return False
    return tail.rstrip(b" \t\r\n\x00").endswith(_STEP_TRAILER)


def _discard(path):
    """Remove a file of this run after a failed export; cleanup never raises."""
    try:
        os.remove(path)
    except OSError:
        pass


def _in_document_order(imported, doc):
    """The importer's (object, colours) pairs in the order the document created the objects.

    `Import.insert` returns its pairs in a different order on every call
    (`freecad_parts._in_document_order`, measured on FreeCAD 1.1): the
    document's creation order is stable, so the evidence's solid indices and
    the build's export order are the same on every run.
    """
    order = {getattr(obj, "Name", None): index for index, obj in enumerate(getattr(doc, "Objects", None) or [])}
    return sorted(imported, key=lambda pair: order.get(getattr(pair[0], "Name", None), len(order)))


def _import_parts(path, heartbeat):
    """@brief Read the STEP into (shape, face colours or None, label) parts, global placement applied.

    @param path STEP file.
    @param heartbeat The running `_Heartbeat`.
    @return The parts in document order. A part whose shape holds no solid
        but closed shells gets one solid per closed shell (a model exported
        as surfaces); open shells are left out with a warning.
    @note `Import.insert` keeps the face colours; when it returns nothing,
        `Part.read` is tried (geometry only, warned).
    """
    import Import
    doc = FreeCAD.newDocument("kicadgen_vendor_import")
    parts = []
    try:
        imported = Import.insert(str(path), doc.Name, merge=False)
    except Exception as exc:  # noqa: BLE001 - every importer error ends the same way
        imported = None
        _warn("lettura dello STEP con i colori fallita ({exc}): solo geometria", exc=exc)
    if imported:
        for obj, colors in _in_document_order(imported, doc):
            heartbeat.beat_if_due()
            shape = obj.Shape.copy()
            if shape.isNull():
                continue
            # Objects of an assembly carry placements inherited from parents.
            shape.Placement = obj.getGlobalPlacement()
            colors = list(colors or [])
            if len(colors) == 1:
                colors *= len(shape.Faces)
            if len(colors) != len(shape.Faces):
                colors = None
            parts.append((shape, colors, str(getattr(obj, "Label", "") or "")))
    else:
        try:
            shape = Part.read(str(path))
        except Exception as exc:  # noqa: BLE001 - reported as a structural failure
            _fail(FAILURE_IMPORT, str(exc).replace("\n", " "))
        if not shape.isNull():
            parts.append((shape, None, ""))
    if not parts:
        _fail(FAILURE_IMPORT, "no shape")
    return parts


def _solids_of(shape):
    """The solids of a shape; closed shells become solids when the shape has none (warned)."""
    if shape.Solids:
        return list(shape.Solids)
    solids = []
    open_shells = 0
    for shell in shape.Shells:
        if shell.isClosed():
            try:
                solids.append(Part.Solid(shell))
            except Exception:  # noqa: BLE001 - a shell OCCT cannot close is like an open one
                open_shells += 1
        else:
            open_shells += 1
    if solids:
        _warn("{count} gusci chiusi del modello STEP letti come solidi", count=len(solids))
    if open_shells:
        _warn("{count} gusci aperti del modello STEP ignorati (nessun volume)", count=open_shells)
    return solids


def _box_of(shape):
    """(min xyz, max xyz) of a shape, mm: the tight box when FreeCAD offers it, else the plain one."""
    try:
        box = shape.optimalBoundingBox(False, False)
    except Exception:  # noqa: BLE001 - older FreeCAD: the plain box
        box = shape.BoundBox
    return [box.XMin, box.YMin, box.ZMin], [box.XMax, box.YMax, box.ZMax]


def _axis_vector(a):
    """The unit vector of axis index `a`."""
    values = [0.0, 0.0, 0.0]
    values[a] = 1.0
    return FreeCAD.Vector(*values)


def _section_loops(solid, solid_index, a, coordinate):
    """@brief The connected regions of one solid cut by the plane axis[a] = coordinate.

    @return The loop records of the schema, or None when the cut gave open
        wires or no face could be made from them (the whole level is then
        dropped by the caller: a partial level could mislead the matcher).
    """
    wires = solid.slice(_axis_vector(a), coordinate)
    if not wires:
        return []
    if not all(wire.isClosed() for wire in wires):
        return None
    try:
        made = Part.makeFace(wires, "Part::FaceMakerBullseye")
    except Exception:  # noqa: BLE001 - a cut OCCT cannot make into faces
        return None
    loops = []
    for face in made.Faces:
        area = face.Area
        if area <= _MIN_AREA_MM2:
            continue
        centre = face.CenterOfMass
        centroid = [centre.x, centre.y, centre.z]
        centroid[a] = coordinate
        points = face.OuterWire.discretize(Deflection=_DISCRETISE_DEFLECTION_MM)
        low = [min(p[i] for p in points) for i in range(3)]
        high = [max(p[i] for p in points) for i in range(3)]
        low[a] = high[a] = coordinate
        # In-plane distance from the centroid to the outer boundary.
        radius = max(math.hypot(*[p[i] - centroid[i] for i in range(3) if i != a]) for p in points)
        if radius <= 0:
            continue
        loops.append({"solid": solid_index, "centroid": centroid, "area_mm2": area,
                      "bbox_min": low, "bbox_max": high, "max_radius_mm": radius})
    return loops


def _planar_axis_faces(solid):
    """@brief The planar faces of a solid perpendicular to an axis, with their outward normal.

    @return (face, axis index, sign of the outward normal, plane coordinate)
        tuples. The normal is `Face.normalAt`, which follows the face's
        orientation in the solid (measured on FreeCAD 1.1: the bottom faces
        of a KiCad SOIC read (0, 0, -1)); a solid whose volume is negative
        (reversed) flips it.
    """
    flip = -1.0 if solid.Volume < 0 else 1.0
    found = []
    for face in solid.Faces:
        if not isinstance(face.Surface, Part.Plane):
            continue
        u0, u1, v0, v1 = face.ParameterRange
        normal = face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        n = [normal.x * flip, normal.y * flip, normal.z * flip]
        for a in range(3):
            if abs(abs(n[a]) - 1.0) <= _AXIS_NORMAL_TOLERANCE and \
                    all(abs(n[b]) <= _AXIS_NORMAL_TOLERANCE for b in range(3) if b != a):
                low, high = _box_of(face)
                found.append((face, a, 1 if n[a] > 0 else -1, (low[a] + high[a]) / 2.0))
                break
    return found


def _section_depths(extent_mm, ladder_mm, extent_steps):
    """@brief The section depths along one axis: the ladder below the extent plus `extent_steps` equal parts of it.

    The same code as `vendor_align.section_depths`, which this script cannot
    import (a test compares the two syntax trees, docstrings apart, and
    their outputs): a lead longer than the dense ladder is still crossed by
    the levels spread over the whole extent.

    @param extent_mm The model's extent along the axis, mm.
    @param ladder_mm Sorted absolute depths sent by the parent, mm.
    @param extent_steps Number of equal parts of the extent; 0 or 1: none.
    @return Sorted depths strictly inside (0, extent), near-equal ones merged.
    """
    extent = float(extent_mm)
    if not math.isfinite(extent) or extent <= 0:
        return ()
    values = [float(d) for d in ladder_mm if 0 < float(d) < extent]
    steps = int(extent_steps or 0)
    values += [extent * i / steps for i in range(1, steps)] if steps > 1 else []
    out = []
    for value in sorted(values):
        if not out or value - out[-1] > 1e-9 * extent:
            out.append(value)
    return tuple(out)


def _region_sides(loops, a):
    """@brief The in-plane sides (long, short) of every region of a section, largest first.

    @param loops Loop records of one section (`_section_loops`).
    @param a Index of the section's axis: its box has no extent along it.
    @return Sorted (long, short) pairs, mm.
    """
    sides = []
    for loop in loops:
        extents = [loop["bbox_max"][i] - loop["bbox_min"][i] for i in range(3) if i != a]
        sides.append((max(extents), min(extents)))
    return sorted(sides, reverse=True)


def _same_regions(first, second, a, tolerance):
    """@brief Whether two sections hold the same regions: as many, with the same sides within `tolerance`.

    @param first Loop records of one section.
    @param second Loop records of another section along the same axis.
    @param a Index of the axis.
    @param tolerance Largest difference of a side, mm, still read as noise.
    @return True when the region counts are equal and the sorted sides pair up.
    """
    one, two = _region_sides(first, a), _region_sides(second, a)
    return len(one) == len(two) and all(abs(p[0] - q[0]) <= tolerance and abs(p[1] - q[1]) <= tolerance
                                        for p, q in zip(one, two))


def _undominated(upper, lower, a, tolerance):
    """@brief Whether a section holds a region larger, on one of its sides, than every region of another.

    A region that fits through no hole can appear only where this holds: a
    region no larger on both sides than a lower region that fitted a hole
    would fit that hole too. It is the necessary condition of the seating
    level, read without knowing the holes.

    @param upper Loop records of the higher section.
    @param lower Loop records of the lower section.
    @param a Index of the axis.
    @param tolerance Largest difference of a side, mm, still read as noise.
    @return True when some region of `upper` exceeds, by more than
        `tolerance`, every region of `lower` on its long or its short side
        (any region at all when `lower` is empty).
    """
    below = _region_sides(lower, a)
    return any(all(side[0] > other[0] + tolerance or side[1] > other[1] + tolerance for other in below)
               for side in _region_sides(upper, a))


def _step_levels(levels, a, cut, resolution, tolerance):
    """@brief Extra section levels that pin down, to `resolution`, where a step between two levels lies.

    The parent reads the seating plane between the last level whose regions
    all fit a hole and the first one holding a region that fits none
    (`vendor_align._Frame`); without a planar face there, it knows the plane
    only to the gap between the two levels. This bisects that gap where the
    child can tell a step without knowing the holes: the higher level holds
    a region larger than every region of the lower one (`_undominated`,
    the seating level's necessary condition) AND either the number of
    regions changes (a body appearing, leads merging into it) or both levels
    equal their outer neighbours (`_same_regions`: prismatic geometry on
    both sides, a lead meeting a wider shoulder). A gradual change (a
    drafted or curved body keeping its region count) is not bisected: its
    midpoint would differ from both ends, there is no step to find, and the
    parent then says the seating plane is not exact.

    @param levels (depth, loops) of one axis end, sorted by depth, every
        loops a list (levels that could not be cut are left out).
    @param a Index of the axis.
    @param cut Callable(depth) -> loops or None (a level that cannot be cut
        ends that bisection).
    @param resolution Width, VENDOR mm, below which a bracket is not split.
    @param tolerance Side difference read as noise (`_REGION_TOLERANCE_MM`).
    @return (depth, loops) of every level cut by the bisections, in the
        order they were cut. Each bisection moves its upper end down while
        the midpoint holds a region larger than every region of the
        bracket's lower level, its lower end up otherwise: it converges on
        the lowest depth where such a region appears.
    """
    extra = []
    if not resolution or resolution <= 0:
        return extra
    for i in range(len(levels) - 1):
        (low_depth, low), (high_depth, high) = levels[i], levels[i + 1]
        if high_depth - low_depth <= resolution or not _undominated(high, low, a, tolerance):
            continue
        step = len(low) != len(high)
        if not step and i > 0 and i + 2 < len(levels):
            step = _same_regions(levels[i - 1][1], low, a, tolerance) and \
                _same_regions(high, levels[i + 2][1], a, tolerance)
        if not step:
            continue
        lo, hi = low_depth, high_depth
        while hi - lo > resolution:
            mid = (lo + hi) / 2.0
            loops = cut(mid)
            if loops is None:
                break
            extra.append((mid, loops))
            if _undominated(loops, low, a, tolerance):
                hi = mid
            else:
                lo = mid
    return extra


def _inspect(params):
    """@brief Write the evidence of the STEP named by the parameters (mode «inspect»)."""
    source = params["source_path"]
    evidence_path = params["evidence_path"]
    staged = params.get("evidence_staging") or evidence_path + ".kicadgen-partial"
    ladder = sorted({float(d) for d in params.get("ladder_mm") or () if float(d) > 0})
    # Levels spread over each axis' whole extent (0: the ladder alone, the
    # contract of a parent that does not send it).
    extent_steps = int(params.get("ladder_extent_steps") or 0)
    # Width, VENDOR mm, down to which a step between two levels is bisected
    # (`vendor_align.seating_resolution`; 0 or absent: no bisection, the
    # contract of a parent that does not send it).
    seating_resolution = float(params.get("seating_resolution_mm") or 0.0)
    if not math.isfinite(seating_resolution) or seating_resolution < 0:
        _fail(FAILURE_BAD_PARAMS, "seating resolution")
    band = float(params.get("extreme_band_mm", 0.01))
    interval = params.get("heartbeat_interval_s")
    if not ladder:
        _fail(FAILURE_BAD_PARAMS, "empty ladder")
    sha = _sha256(source)
    print(f"KICADGEN_VENDOR_IMPORT_START:{source}", flush=True)
    with _Heartbeat("vendor_import", interval) as heartbeat:
        parts = _import_parts(source, heartbeat)
    with _Heartbeat("vendor_evidence", interval) as heartbeat:
        solids, records = [], []
        for shape, _colors, label in parts:
            for solid in _solids_of(shape):
                heartbeat.beat_if_due()
                low, high = _box_of(solid)
                try:
                    valid = bool(solid.isValid())
                except Exception:  # noqa: BLE001 - a check that cannot run says «not valid»
                    valid = False
                records.append({"index": len(records), "bbox_min": low, "bbox_max": high,
                                "volume_mm3": abs(solid.Volume), "valid": valid, "label": label})
                solids.append(solid)
        if not solids:
            _fail(FAILURE_NO_SOLIDS)
        model_low = [min(r["bbox_min"][i] for r in records) for i in range(3)]
        model_high = [max(r["bbox_max"][i] for r in records) for i in range(3)]

        sections, dropped = [], 0
        # One plane is cut once: a level spread over the extent from one end
        # is often the same plane as one from the other end (depth d from
        # the minimum is extent - d from the maximum), and body sections
        # are the expensive ones. Keyed by axis and coordinate rounded to
        # 1 nm, far below any geometric meaning.
        cut_cache = {}

        def cut(a, coordinate):
            """The loops of the whole shape at axis[a] = coordinate (None: not computable), cut once."""
            key = (a, round(coordinate, 6))
            if key not in cut_cache:
                loops = []
                for index, solid in enumerate(solids):
                    heartbeat.beat_if_due()
                    if not records[index]["bbox_min"][a] <= coordinate <= records[index]["bbox_max"][a]:
                        continue
                    found = _section_loops(solid, index, a, coordinate)
                    if found is None:
                        loops = None
                        break
                    loops.extend(found)
                cut_cache[key] = loops
            return cut_cache[key]

        for a, axis in enumerate(_AXES):
            extent = model_high[a] - model_low[a]
            for end in _ENDS:
                def at(depth, a=a, end=end):
                    """The coordinate of a depth from this end of the axis."""
                    return model_low[a] + depth if end == "min" else model_high[a] - depth

                levels = []
                for depth in _section_depths(extent, ladder, extent_steps):
                    loops = cut(a, at(depth))
                    if loops is None:
                        dropped += 1
                        continue
                    levels.append((depth, loops))
                # Steps bisected down to the parent's resolution: the seating
                # plane is then known where no planar face marks it.
                levels += _step_levels(levels, a, lambda depth, a=a, at=at: cut(a, at(depth)),
                                       seating_resolution, _REGION_TOLERANCE_MM)
                for depth, loops in sorted(levels, key=lambda level: level[0]):
                    sections.append({"axis": axis, "end": end, "depth_mm": depth, "coordinate_mm": at(depth),
                                     "loops": loops})
        if dropped:
            _warn("{count} sezioni del modello STEP non calcolabili, tralasciate", count=dropped)

        faces, planes = [], {}
        for index, solid in enumerate(solids):
            heartbeat.beat_if_due()
            for face, a, sign, plane in _planar_axis_faces(solid):
                area = face.Area
                if area <= _MIN_AREA_MM2:
                    continue
                key = (a, plane, sign)
                planes[key] = planes.get(key, 0.0) + area
                for end, limit in (("min", model_low[a]), ("max", model_high[a])):
                    if abs(plane - limit) <= band:
                        normal = [0.0, 0.0, 0.0]
                        normal[a] = float(sign)
                        low, high = _box_of(face)
                        centre = face.CenterOfMass
                        faces.append({"axis": _AXES[a], "end": end, "solid": index, "plane_mm": plane,
                                      "normal": normal, "area_mm2": area,
                                      "centroid": [centre.x, centre.y, centre.z],
                                      "bbox_min": low, "bbox_max": high})
    evidence = {
        "kind": "kicadgen.vendor_step_evidence", "version": 1, "units": "mm",
        "source_sha256": sha, "declared_unit": None, "extreme_band_mm": band,
        "solids": records, "sections": sections, "faces": faces,
        "planes": [{"axis": _AXES[a], "coordinate_mm": plane, "normal_sign": sign, "area_mm2": area}
                   for (a, plane, sign), area in sorted(planes.items())],
    }
    try:
        with open(staged, "w", encoding="utf-8") as handle:
            json.dump(evidence, handle)
        os.replace(staged, evidence_path)
    except BaseException:
        _discard(staged)
        raise
    print(f"KICADGEN_VENDOR_EVIDENCE_OK:{evidence_path}", flush=True)


def _matrix(rows):
    """@brief The FreeCAD matrix of four rows of four numbers, refused unless proper and finite.

    @note The parent already checks the matrix (`vendor_step.check_bake_matrix`);
        this second check keeps a hand-written parameter file from baking a
        mirror or a degenerate transform.
    """
    try:
        values = [float(v) for row in rows for v in row]
    except (TypeError, ValueError):
        _fail(FAILURE_BAD_MATRIX, "not numbers")
    if len(rows) != 4 or any(len(row) != 4 for row in rows) or not all(math.isfinite(v) for v in values):
        _fail(FAILURE_BAD_MATRIX, "not a finite 4x4 matrix")
    if any(abs(v - w) > 1e-12 for v, w in zip(values[12:], (0.0, 0.0, 0.0, 1.0))):
        _fail(FAILURE_BAD_MATRIX, "last row is not 0 0 0 1")
    a = values
    det = (a[0] * (a[5] * a[10] - a[6] * a[9]) - a[1] * (a[4] * a[10] - a[6] * a[8])
           + a[2] * (a[4] * a[9] - a[5] * a[8]))
    if not det > 0:
        _fail(FAILURE_BAD_MATRIX, "not a proper transform")
    return FreeCAD.Matrix(*values)


def _write_vrml(path, tessellated):
    """Write a VRML97 file with one coloured Shape per colour group, in KiCad's 0.1 inch units."""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#VRML V2.0 utf8\n")
        fh.write("# Manufacturer model placed by KiCadGen (coordinates in 0.1 inch units, as per the KiCad convention)\n\n")
        for name, rgb, (verts, facets) in tessellated:
            fh.write(f"# {name}\nShape {{\n")
            fh.write("  appearance Appearance { material Material { ")
            fh.write(f"diffuseColor {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} specularColor 0.1 0.1 0.1 shininess 0.3 ")
            fh.write("} }\n")
            fh.write("  geometry IndexedFaceSet {\n    coord Coordinate { point [\n")
            for p in verts:
                fh.write(f"      {p.x * _VRML_SCALE:.5f} {p.y * _VRML_SCALE:.5f} {p.z * _VRML_SCALE:.5f},\n")
            fh.write("    ] }\n    coordIndex [\n")
            for a, b, c in facets:
                fh.write(f"      {a},{b},{c},-1,\n")
            fh.write("    ]\n  }\n}\n\n")


def _hex(rgb):
    """'#rrggbb' of an (r, g, b[, a]) colour in 0..1."""
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02x}" for c in rgb[:3])


#: Colour of a part the file gives none, the grey KiCad shows such models in.
_DEFAULT_RGB = (0.8, 0.8, 0.8)


def _build(params):
    """@brief Move the STEP by the parameters' matrix and export STEP, WRL and preview (mode «build»).

    @note Every output goes to the staging name the parameters give; the
        parent publishes. The STEP is required (no KICADGEN_STEP_OK without a
        complete file); WRL and preview are best effort, each with its own
        success or failure line.
    """
    source = params["source_path"]
    staging = params.get("staging_paths") or {}
    step_out = staging.get("step")
    if not step_out:
        _fail(FAILURE_BAD_PARAMS, "no step output")
    matrix = _matrix(params.get("matrix") or [])
    interval = params.get("heartbeat_interval_s")
    print(f"KICADGEN_VENDOR_IMPORT_START:{source}", flush=True)
    with _Heartbeat("vendor_import", interval) as heartbeat:
        parts = _import_parts(source, heartbeat)
    doc = FreeCAD.newDocument("kicadgen_vendor_build")
    placed = []
    with _Heartbeat("vendor_transform", interval) as heartbeat:
        for index, (shape, colors, label) in enumerate(parts):
            heartbeat.beat_if_due()
            solids = _solids_of(shape)
            if not solids:
                continue
            if not shape.Solids:
                # Shells made solid: their faces no longer match the colours.
                shape, colors = Part.makeCompound(solids), None
            moved = shape.transformed(matrix, True, True)
            obj = doc.addObject("Part::Feature", f"Part{index}")
            obj.Shape = moved
            if label:
                obj.Label = label
            if colors is None or len(colors) != len(moved.Faces):
                colors = [_DEFAULT_RGB] * len(moved.Faces)
            placed.append((obj, colors))
    if not placed:
        _fail(FAILURE_NO_SOLIDS)
    print(f"KICADGEN_EXPORT_START:{step_out}", flush=True)
    colours_kept = False
    with _Heartbeat("step_export", interval):
        try:
            import Import
            Import.export([(obj, [tuple(c) for c in colors]) for obj, colors in placed], step_out)
            colours_kept = True
        except Exception as exc:  # noqa: BLE001 - geometry only, as freecad_build_body does
            _warn("export colori STEP fallito ({exc}); solo geometria", exc=exc)
            _discard(step_out)
            Part.export([obj for obj, _ in placed], step_out)
    if not _step_export_complete(step_out):
        _discard(step_out)
        _fail(FAILURE_STEP_INCOMPLETE)
    if colours_kept:
        print(f"KICADGEN_STEP_COLORS_OK:{step_out}", flush=True)
    print(f"KICADGEN_STEP_OK:{step_out}", flush=True)

    tessellated, error = [], None
    try:
        with _Heartbeat("tessellation", interval) as heartbeat:
            for obj, colors in placed:
                groups = {}
                for face, rgba in zip(obj.Shape.Faces, colors):
                    groups.setdefault(_hex(rgba), (tuple(rgba[:3]), []))[1].append(face)
                for number, (key, (rgb, faces)) in enumerate(sorted(groups.items())):
                    heartbeat.beat_if_due()
                    name = obj.Name if number == 0 else f"{obj.Name}_color{number}"
                    tessellated.append((name, rgb, Part.makeCompound(faces).tessellate(0.03)))
    except Exception as exc:  # noqa: BLE001 - WRL and preview are best effort
        error, tessellated = exc, []

    mesh_out = staging.get("mesh")
    if mesh_out:
        try:
            if error is not None:
                raise error
            solids_left = {obj.Name: len(obj.Shape.Solids) for obj, _ in placed}
            parts_json = []
            for name, rgb, (verts, facets) in tessellated:
                parts_json.append({"name": name, "color": _hex(rgb), "solids": solids_left.pop(name, 0),
                                   "label": None,
                                   "vertices": [[p.x, p.y, p.z] for p in verts],
                                   "triangles": [list(f) for f in facets]})
            with open(mesh_out, "w", encoding="utf-8") as fh:
                # Roles declared: no part of a manufacturer's model is a board.
                json.dump({"parts": parts_json, "step_colors_exported": colours_kept,
                           "roles_declared": True}, fh)
            print(f"KICADGEN_MESH_OK:{mesh_out}", flush=True)
        except Exception as exc:  # noqa: BLE001 - preview is best effort
            _discard(mesh_out)
            print(f"KICADGEN_MESH_FAILED:{exc}", flush=True)

    wrl_out = staging.get("wrl")
    if wrl_out:
        try:
            if error is not None:
                raise error
            with _Heartbeat("vrml_export", interval):
                _write_vrml(wrl_out, tessellated)
            print(f"KICADGEN_WRL_OK:{wrl_out}", flush=True)
        except Exception as exc:  # noqa: BLE001 - VRML is best effort
            _discard(wrl_out)
            print(f"KICADGEN_WRL_FAILED:{exc}", flush=True)


def main():
    """@brief Read the parameter file named last on the command line and run its mode."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    try:
        with open(sys.argv[-1], "r", encoding="utf-8") as handle:
            params = json.load(handle)
        mode = params["mode"]
        params["source_path"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _fail(FAILURE_BAD_PARAMS, str(exc))
    if mode == "inspect":
        _inspect(params)
    elif mode == "build":
        _build(params)
    else:
        _fail(FAILURE_BAD_PARAMS, f"unknown mode {mode!r}")


main()
