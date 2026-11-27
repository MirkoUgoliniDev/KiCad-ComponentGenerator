"""@brief Manufacturer STEP: copy, inspection, alignment, baked build and publication, with a faked FreeCAD child.

Contract under test (kicadgen.cad3d.vendor_step, item 26 WP3): the user's
file is copied into ``<name>.vendor/`` with its hash; the inspection returns
the evidence the child wrote, validated, with the declared unit read from
the file's text and refused when it measured other bytes; the build sends
the ONE matrix of `transform_matrix` to the child, accepts only the scales
1, 25.4 and 1/25.4 and no mirror, labels the result with the component's
name while keeping the manufacturer's authors and organisation, and
publishes STEP, WRL and preview together or not at all: a failed,
cancelled or half-published build leaves the previous model as it was.

No test needs FreeCAD: a Python script plays freecadcmd (the GitHub runner
has neither FreeCAD nor KiCad). Real runs are reported in HANDOFF.md.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import sys
from pathlib import Path

import pytest

from kicadgen.cad3d import process_log, vendor_align, vendor_step
from kicadgen.cad3d.step_generator import Cad3DCancelled, staging_path
from kicadgen.cad3d.step_identity import (StepLabelError, display_text, is_string_list, label_step,
                                          read_step_header)
from kicadgen.cad3d.vendor_step import VendorStepError
from kicadgen.services.messages import tx
from tests.fake_step import FREECAD_STEP, freecad_step, product_names
from tests.test_vendor_align import RZ90, evidence, moved, sot23_geometry, sot23_model

CAD_DIR = Path(__file__).resolve().parents[1] / "kicadgen" / "cad3d"
NAME = "Part"

#: Header of a manufacturer's file: a licence comment before the statements,
#: authors and organisation, a UTF-8 name written raw (as OpenCASCADE does).
VENDOR_HEADER = (
    "ISO-10303-21;\nHEADER;\n/* Copyright (C) 2026 ACME\n * licence notice */\n"
    "FILE_DESCRIPTION(('ACME part'),'2;1');\n"
    "FILE_NAME('part.step','2026-01-01T00:00:00',('Jane Doe','RenÃ©'),('ACME Corp'),\n"
    "  'ACME CAD 3.1','ACME CAD','');\n"
    "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\n"
    "ENDSEC;\nDATA;\n"
)

#: Length unit entities: the context of `fake_step` names #17.
UNIT_MM = "#17 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
UNIT_INCH = ("#17 = ( CONVERSION_BASED_UNIT('INCH',#20) LENGTH_UNIT() NAMED_UNIT(#21) );\n"
             "#20 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#22);\n"
             "#22 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n")


def vendor_text(unit=UNIT_MM) -> str:
    """@brief A complete manufacturer STEP text: vendor header, FreeCAD-shaped data, a unit."""
    data = FREECAD_STEP.split("DATA;\n", 1)[1]
    data = data.replace("ENDSEC;\nEND-ISO-10303-21;\n", unit + "ENDSEC;\nEND-ISO-10303-21;\n")
    return VENDOR_HEADER + data


def write_vendor(folder: Path, name="acme_part.step", unit=UNIT_MM) -> Path:
    """@brief Write a manufacturer's file, bytes mapped one to one."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(vendor_text(unit).encode("latin-1"))
    return path


#: The fake freecadcmd: behaviour from a plan file, every parameter recorded.
_CHILD = """
import hashlib, json, os, sys
params = json.load(open(sys.argv[-1], encoding="utf-8"))
plan = json.load(open({plan!r}, encoding="utf-8"))
with open({record!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(params) + "\\n")
print("KICADGEN_VENDOR_IMPORT_START:" + params["source_path"], flush=True)
if plan.get("fail"):
    print("KICADGEN_VENDOR_FAILED:" + plan["fail"] + " broken file", flush=True)
    sys.exit(2)
if params["mode"] == "inspect":
    data = plan.get("evidence")
    if data is not None:
        data = dict(data)
        data["source_sha256"] = plan.get("sha") or hashlib.sha256(open(params["source_path"], "rb").read()).hexdigest()
        with open(params["evidence_staging"], "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(params["evidence_staging"], params["evidence_path"])
        print("KICADGEN_VENDOR_EVIDENCE_OK:" + params["evidence_path"], flush=True)
    for warning in plan.get("warnings", []):
        print("KICADGEN_WARN:" + json.dumps({{"t": warning, "v": {{"count": 2}}}}), flush=True)
    sys.exit(0)
staged = params["staging_paths"]
with open(staged["step"], "w", encoding="utf-8", newline="") as fh:
    fh.write(plan.get("step_text", ""))
if plan.get("step_ok", True):
    print("KICADGEN_STEP_COLORS_OK:" + staged["step"], flush=True)
    print("KICADGEN_STEP_OK:" + staged["step"], flush=True)
else:
    sys.exit(1)
if plan.get("mesh", True):
    with open(staged["mesh"], "w", encoding="utf-8") as fh:
        json.dump({{"parts": [], "roles_declared": True, "new": True}}, fh)
    print("KICADGEN_MESH_OK:" + staged["mesh"], flush=True)
else:
    print("KICADGEN_MESH_FAILED:no memory", flush=True)
if plan.get("wrl", True):
    with open(staged["wrl"], "w", encoding="utf-8") as fh:
        fh.write("#VRML V2.0 utf8 NEW")
    print("KICADGEN_WRL_OK:" + staged["wrl"], flush=True)
else:
    print("KICADGEN_WRL_FAILED:disk full", flush=True)
"""


class FakeChild:
    """@brief A Python script installed as the vendor child, its plan and the parameters it received."""

    def __init__(self, monkeypatch, tmp_path, **plan):
        self.plan_path = tmp_path / "child_plan.json"
        self.record_path = tmp_path / "child_params.jsonl"
        self.plan_path.write_text(json.dumps({"step_text": FREECAD_STEP, **plan}), encoding="utf-8")
        script = tmp_path / "fake_vendor_child.py"
        script.write_text(_CHILD.format(plan=str(self.plan_path), record=str(self.record_path)), encoding="utf-8")
        monkeypatch.setattr(vendor_step, "_SCRIPT_PATH", script)

    def calls(self) -> list:
        """@brief Every parameter set the child was launched with, in order."""
        if not self.record_path.exists():
            return []
        return [json.loads(line) for line in self.record_path.read_text(encoding="utf-8").splitlines() if line]


def sot23_evidence() -> dict:
    """@brief Evidence of a SOT-23-like model turned 90 degrees and moved (the WP1 synthetic part)."""
    return evidence(moved(sot23_model(), RZ90, (5.0, -3.0, 2.0)))


def seed_generated(out: Path) -> dict:
    """@brief A previous generated model under ``<name>.3dshapes`` (STEP, WRL, preview, FCStd); returns its bytes."""
    outputs = vendor_step.model_outputs(out, NAME)
    outputs["step"].parent.mkdir(parents=True, exist_ok=True)
    contents = {"step": freecad_step(pieces=("OLD",)).encode("latin-1"), "wrl": b"#VRML V2.0 utf8 OLD",
                "mesh": b'{"parts": [], "old": true}', "fcstd": b"PK old source"}
    for key, data in contents.items():
        outputs[key].write_bytes(data)
    return contents


def leftovers(out: Path) -> list:
    """@brief Staging, backup and journal files left in the model folder."""
    folder = out / f"{NAME}.3dshapes"
    return sorted(p.name for p in folder.iterdir()
                  if "kicadgen-partial" in p.name or "kicadgen-previous" in p.name or "kicadgen-publish" in p.name)


# ── Import of the user's file ──────────────────────────────────────────────

def test_import_copies_the_file_with_its_name_and_hash(tmp_path):
    """@brief The copy lands in <name>.vendor/<original name>, hashes like the source, and replaces an older import."""
    source = write_vendor(tmp_path / "downloads")
    out = tmp_path / "project"
    old = write_vendor(vendor_step.vendor_folder(out, NAME), name="older_model.STP")
    copied = vendor_step.import_vendor_step(source, out, NAME)
    assert copied.path == out / f"{NAME}.vendor" / "acme_part.step"
    assert copied.path.read_bytes() == source.read_bytes()
    assert copied.sha256 == vendor_step.file_sha256(source) and copied.original_name == "acme_part.step"
    assert copied.removed == (old,) and not old.exists()
    assert vendor_step.verify_vendor_file(copied.path, copied.sha256)
    copied.path.write_bytes(copied.path.read_bytes().replace(b"Jane", b"John"))
    assert not vendor_step.verify_vendor_file(copied.path, copied.sha256)


@pytest.mark.parametrize("damage", ["extension", "truncated", "not_step"])
def test_import_refuses_what_is_not_a_complete_step_and_leaves_the_folder(tmp_path, damage):
    """@brief A wrong extension, a missing trailer or another file kind is refused before anything is written."""
    folder = tmp_path / "downloads"
    folder.mkdir()
    text = vendor_text()
    if damage == "extension":
        source = folder / "acme_part.igs"
        source.write_text(text, encoding="latin-1")
    elif damage == "truncated":
        source = folder / "acme_part.step"
        source.write_text(text[: text.index("ENDSEC;\nEND-ISO")], encoding="latin-1")
    else:
        source = folder / "acme_part.step"
        source.write_text("solid ascii stl\nendsolid\nEND-ISO-10303-21;\n", encoding="latin-1")
    out = tmp_path / "project"
    kept = write_vendor(vendor_step.vendor_folder(out, NAME), name="previous.step")
    with pytest.raises(VendorStepError):
        vendor_step.import_vendor_step(source, out, NAME)
    assert sorted(p.name for p in kept.parent.iterdir()) == ["previous.step"]


def test_import_refuses_a_component_name_that_is_a_path(tmp_path):
    """@brief The folder name goes through the shared output-name rule."""
    source = write_vendor(tmp_path)
    with pytest.raises(ValueError):
        vendor_step.import_vendor_step(source, tmp_path / "project", "..\\escape")


# ── Inspection ─────────────────────────────────────────────────────────────

def test_inspection_returns_validated_evidence_with_the_declared_unit_and_header(monkeypatch, tmp_path):
    """@brief The child's evidence is read back, the unit comes from the file's text, the credits from its header."""
    child = FakeChild(monkeypatch, tmp_path, evidence=sot23_evidence(),
                      warnings=["{count} gusci chiusi del modello STEP letti come solidi"])
    source = write_vendor(tmp_path / "v", unit=UNIT_INCH)
    lines = []
    inspection = vendor_step.inspect_vendor_step(source, tmp_path / "log", freecadcmd_path=sys.executable,
                                                 progress=lines.append)
    assert inspection.sha256 == vendor_step.file_sha256(source) == inspection.evidence.source_sha256
    assert inspection.declared_unit.unit == "inch" and inspection.evidence.declared_unit.unit == "inch"
    assert len(inspection.evidence.solids) == 4
    assert inspection.header.author == ("Jane Doe", "René") and inspection.header.organization == ("ACME Corp",)
    assert inspection.warnings == (tx("{count} gusci chiusi del modello STEP letti come solidi", count=2),)
    params = child.calls()[0]
    # CONTRACT CHANGED (2026-11-21, review D4-1): the dense ladder divided by
    # every allowed scale above 1, plus levels spread over each axis' extent,
    # instead of the fixed 8 mm ladder that never reached long leads.
    assert params["mode"] == "inspect"
    assert params["ladder_mm"] == list(vendor_align.section_ladder(vendor_step.ALLOWED_SCALES))
    assert params["ladder_extent_steps"] == vendor_align.LADDER_EXTENT_STEPS
    # CONTRACT CHANGED (2026-11-21, re-review R5-M2): the width down to
    # which the child bisects a step.
    # CONTRACT CHANGED (2026-11-21, review D5-L1): without a footprint (holes
    # cannot be ruled out) and without a scale search asked, 0.01 MODEL mm at
    # scale 1 only; every allowed scale only with `scale_search=True`
    # (tests/test_fix_1121_j4_seat_bake.py covers the footprint cases).
    assert params["seating_resolution_mm"] == pytest.approx(vendor_align.seating_resolution((1.0,)))
    assert params["heartbeat_interval_s"] == process_log.heartbeat_interval(vendor_step.FREECAD_SILENCE_TIMEOUT_S)
    assert any("KICADGEN_VENDOR_EVIDENCE_OK" in line for line in lines)
    # The evidence feeds the alignment as it is.
    result = vendor_step.align_vendor_step(inspection.evidence, vendor_align.targets_from_package(sot23_geometry()))
    assert result.status == vendor_align.STATUS_ALIGNED


def test_inspection_of_other_bytes_than_the_file_holds_is_refused(monkeypatch, tmp_path):
    """@brief Evidence measured on another content (the file changed during the run) is never returned."""
    FakeChild(monkeypatch, tmp_path, evidence=sot23_evidence(), sha="f" * 64)
    with pytest.raises(VendorStepError):
        vendor_step.inspect_vendor_step(write_vendor(tmp_path / "v"), tmp_path, freecadcmd_path=sys.executable)


def test_inspection_evidence_out_of_schema_is_refused(monkeypatch, tmp_path):
    """@brief A section plane not at its stated depth is refused with the schema's error, as a VendorStepError."""
    data = sot23_evidence()
    data["sections"][0]["coordinate_mm"] += 0.5
    FakeChild(monkeypatch, tmp_path, evidence=data)
    with pytest.raises(VendorStepError):
        vendor_step.inspect_vendor_step(write_vendor(tmp_path / "v"), tmp_path, freecadcmd_path=sys.executable)


def test_inspection_failure_of_the_child_says_why(monkeypatch, tmp_path):
    """@brief A structural failure code becomes its own sentence; a silent child the generic one."""
    FakeChild(monkeypatch, tmp_path, fail="no_solids")
    with pytest.raises(VendorStepError) as no_solids:
        vendor_step.inspect_vendor_step(write_vendor(tmp_path / "v"), tmp_path, freecadcmd_path=sys.executable)
    assert str(no_solids.value) == tx(vendor_step.FAILURE_MESSAGES["no_solids"], detail="broken file")
    FakeChild(monkeypatch, tmp_path, evidence=None)
    with pytest.raises(VendorStepError) as silent:
        vendor_step.inspect_vendor_step(write_vendor(tmp_path / "v"), tmp_path, freecadcmd_path=sys.executable)
    assert str(silent.value) != str(no_solids.value)


def test_alignment_stops_on_the_cancel_channel(tmp_path):
    """@brief A set cancel event ends the search as a user interruption; an unset one lets it decide."""
    import threading
    evidence_ = vendor_align.VendorEvidence.from_json(sot23_evidence())
    targets = vendor_align.targets_from_package(sot23_geometry())
    stop = threading.Event()
    assert vendor_step.align_vendor_step(evidence_, targets, cancel=stop).status == vendor_align.STATUS_ALIGNED
    stop.set()
    with pytest.raises(Cad3DCancelled):
        vendor_step.align_vendor_step(evidence_, targets, cancel=stop)


# ── Scale and matrix ───────────────────────────────────────────────────────

@pytest.mark.parametrize("scale", [1, 1.0, 25.4, 1 / 25.4, 25.4 * (1 + 1e-12)])
def test_the_three_scales_are_accepted(scale):
    """@brief 1, 25.4 and 1/25.4 (float noise included) are the allowed factors."""
    assert vendor_step.check_scale(scale) in vendor_step.ALLOWED_SCALES


@pytest.mark.parametrize("scale", [2.0, 25.0, 0.04, 10.0, -1.0, 0.0, float("nan"), float("inf"), True, "25.4"])
def test_any_other_scale_is_refused(scale):
    """@brief A free factor, a mirror, zero, a non-number: refused (user decision, question 6)."""
    with pytest.raises(VendorStepError):
        vendor_step.check_scale(scale)
    with pytest.raises(VendorStepError):
        vendor_step.manual_matrix((0, 0, 0), (0, 0, 0), scale)


def test_a_baked_matrix_may_turn_by_any_angle_at_an_allowed_scale():
    """@brief 37 degrees about Z then 25.4: accepted, its scale read back; the same rotation at 2 is not."""
    good = vendor_align.transform_matrix((1.0, -2.0, 0.5), (10.0, -20.0, 37.0), 25.4)
    assert vendor_step.check_bake_matrix(good) == 25.4
    with pytest.raises(VendorStepError):
        vendor_step.check_bake_matrix(vendor_align.transform_matrix((0, 0, 0), (0, 0, 37.0), 2.0))


@pytest.mark.parametrize("matrix", [
    vendor_align.transform_matrix(scale=(-1.0, 1.0, 1.0)),       # a mirror
    vendor_align.transform_matrix(scale=(1.0, 1.0, 25.4)),       # not uniform
    ((1, 0.3, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)),  # a shear
    ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 1, 1)),    # a projective row
    ((1, 0, 0), (0, 1, 0), (0, 0, 1)),                           # 3x3
    ((1, 0, 0, float("nan")), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)),
])
def test_a_matrix_that_is_no_rotation_times_an_allowed_scale_is_refused(matrix):
    """@brief Mirror, non-uniform scale, shear, projective row, wrong size, NaN: never baked."""
    with pytest.raises(VendorStepError):
        vendor_step.check_bake_matrix(matrix)


def test_transformed_box_follows_the_matrix():
    """@brief A quarter turn maps the solids' box exactly: the envelope the checks compare."""
    data = vendor_align.VendorEvidence.from_json(evidence(sot23_model()))
    low, high = vendor_step.transformed_model_box(data, vendor_align.transform_matrix((1.0, 0, 0), (0, 0, 90), 1.0))
    (l0, h0) = data.model_box()
    assert low == pytest.approx((1.0 - h0[1], l0[0], l0[2])) and high == pytest.approx((1.0 - l0[1], h0[0], h0[2]))


# ── Build and publication ──────────────────────────────────────────────────

def _build(tmp_path, matrix=None, **kwargs):
    """@brief Import the vendor file and bake `matrix` (default: a 90 degree turn and a move) into NAME."""
    out = tmp_path / "project"
    copied = vendor_step.import_vendor_step(write_vendor(tmp_path / "downloads"), out, NAME)
    matrix = matrix or vendor_step.manual_matrix((1.5, -2.0, 0.25), (0.0, 0.0, 90.0), 1.0)
    return out, copied, vendor_step.build_vendor_step(copied.path, matrix, out, NAME, freecadcmd_path=sys.executable,
                                                      expected_sha256=copied.sha256, **kwargs)


def test_the_build_sends_the_one_matrix_and_publishes_a_labelled_model(monkeypatch, tmp_path):
    """@brief The child receives transform_matrix's rows; the published STEP carries the name, the credits, the source."""
    child = FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    out, copied, build = _build(tmp_path)
    params = child.calls()[-1]
    assert params["mode"] == "build" and params["source_path"] == str(copied.path)
    expected = vendor_align.transform_matrix((1.5, -2.0, 0.25), (0.0, 0.0, 90.0), 1.0)
    assert params["matrix"] == [list(row) for row in expected] and build.matrix == expected and build.scale == 1.0
    # Staging names only: the child never writes a final name.
    assert all(vendor_step.STAGING_MARKER in path for path in params["staging_paths"].values())
    text = build.step_path.read_bytes().decode("latin-1")
    header = read_step_header(text)
    assert header.description == (NAME, vendor_step.VENDOR_MODEL_LINE, "Geometry from acme_part.step")
    assert header.author == ("Jane Doe", "René") and header.organization == ("ACME Corp",)
    # The raw UTF-8 bytes of the manufacturer's author are copied unchanged.
    assert b"('Jane Doe','Ren\xc3\xa9')" in build.step_path.read_bytes()
    assert product_names(text)[0] == (f"'{NAME}'", f"'{NAME}'")
    assert build.step_sha256 == vendor_step.file_sha256(build.step_path)
    assert build.wrl_path.read_text(encoding="utf-8") == "#VRML V2.0 utf8 NEW"
    assert json.loads(build.mesh_path.read_text(encoding="utf-8"))["new"] is True
    # The generated model's FreeCAD source does not describe this STEP.
    outputs = vendor_step.model_outputs(out, NAME)
    assert not outputs["fcstd"].exists() and build.removed == (outputs["fcstd"],)
    assert build.step_path.read_bytes() != previous["step"]
    assert build.warnings == () and leftovers(out) == []


def test_a_mirror_is_refused_before_freecad_starts(monkeypatch, tmp_path):
    """@brief A mirrored matrix never reaches the child and the previous model stays; a proper one does."""
    child = FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    with pytest.raises(VendorStepError):
        _build(tmp_path, matrix=vendor_align.transform_matrix(scale=(-1.0, 1.0, 1.0)))
    assert child.calls() == []
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())


def test_a_copy_changed_since_its_import_is_not_built(monkeypatch, tmp_path):
    """@brief The recorded hash must still hold; the child is not launched otherwise."""
    child = FakeChild(monkeypatch, tmp_path)
    out = tmp_path / "project"
    copied = vendor_step.import_vendor_step(write_vendor(tmp_path / "downloads"), out, NAME)
    copied.path.write_bytes(copied.path.read_bytes() + b"\n")
    with pytest.raises(VendorStepError):
        vendor_step.build_vendor_step(copied.path, vendor_step.manual_matrix(), out, NAME,
                                      freecadcmd_path=sys.executable, expected_sha256=copied.sha256)
    assert child.calls() == []


@pytest.mark.parametrize("failure", ["no_step_marker", "truncated", "code"])
def test_a_failed_build_leaves_the_previous_model_byte_for_byte(monkeypatch, tmp_path, failure):
    """@brief No STEP marker, a STEP without trailer, a failure code: the generated model stays, no staging left."""
    plan = {"no_step_marker": {"step_ok": False},
            "truncated": {"step_text": FREECAD_STEP[: FREECAD_STEP.index("CLOSED_SHELL")]},
            "code": {"fail": "import_failed"}}[failure]
    FakeChild(monkeypatch, tmp_path, **plan)
    previous = seed_generated(tmp_path / "project")
    with pytest.raises(VendorStepError):
        _build(tmp_path)
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())
    assert leftovers(tmp_path / "project") == []


def test_a_cancelled_build_keeps_the_previous_model(monkeypatch, tmp_path):
    """@brief The user's interruption is Cad3DCancelled and removes only what the child staged."""
    previous = seed_generated(tmp_path / "project")
    FakeChild(monkeypatch, tmp_path)

    def cancelled_run(command, log_path, **kwargs):
        """Write the staged STEP half way, then stop as a cancelled run does."""
        params = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
        Path(params["staging_paths"]["step"]).write_text("ISO-10303-21;\nHEADER;", encoding="utf-8")
        raise process_log.ProcessCancelled(command)

    monkeypatch.setattr(process_log, "run_logged", cancelled_run)
    with pytest.raises(Cad3DCancelled):
        _build(tmp_path)
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())
    assert leftovers(tmp_path / "project") == []


def test_a_rename_refused_while_publishing_puts_every_previous_file_back(monkeypatch, tmp_path):
    """@brief The STEP (published last) cannot be renamed: the new WRL and preview go, the old four come back."""
    FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    real_replace = vendor_step.replace_file
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)

    def refusing(source, target, **kwargs):
        """Refuse only the publication of the staged STEP."""
        if Path(target) == outputs["step"] and Path(source) == staging_path(outputs["step"]):
            raise PermissionError("held by a viewer")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(vendor_step, "replace_file", refusing)
    with pytest.raises(VendorStepError):
        _build(tmp_path)
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())
    assert leftovers(tmp_path / "project") == []


def test_a_wrl_the_build_could_not_write_does_not_leave_the_generated_one(monkeypatch, tmp_path):
    """@brief Without a new WRL the old one is removed (it shows another model) and a warning says so."""
    FakeChild(monkeypatch, tmp_path, wrl=False)
    seed_generated(tmp_path / "project")
    out, _copied, build = _build(tmp_path)
    outputs = vendor_step.model_outputs(out, NAME)
    assert build.wrl_path is None and not outputs["wrl"].exists() and outputs["wrl"] in build.removed
    assert any("disk full" in warning for warning in build.warnings)
    assert build.mesh_path == outputs["mesh"]


@pytest.mark.parametrize("committed", [False, True])
def test_an_interrupted_publication_is_undone_or_completed_by_its_journal(tmp_path, committed):
    """@brief Not committed: backups go back and added files go; committed: the new files stay, backups go."""
    out = tmp_path / "project"
    outputs = vendor_step.model_outputs(out, NAME)
    outputs["step"].parent.mkdir(parents=True)
    # State of a program killed after moving the old STEP and WRL aside and
    # publishing a new WRL (the old model had no preview; the new one adds it).
    vendor_step.backup_path(outputs["step"]).write_bytes(b"old step")
    vendor_step.backup_path(outputs["wrl"]).write_bytes(b"old wrl")
    outputs["wrl"].write_bytes(b"new wrl")
    outputs["mesh"].write_bytes(b"new mesh")
    if committed:
        outputs["step"].write_bytes(b"new step")
    # CONTRACT CHANGED (2026-11-21, review D4-3): entries named relative to
    # the .3dshapes folder, with the size and SHA-256 of what the
    # publication put there (absolute paths could reach outside the project).
    def identity(data):
        return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    vendor_step.journal_path(out, NAME).write_text(json.dumps({
        "version": vendor_step.JOURNAL_VERSION, "committed": committed, "entries": [
            {"name": outputs["wrl"].name, "existed": True, "new": identity(b"new wrl")},
            {"name": outputs["mesh"].name, "existed": False, "new": identity(b"new mesh")},
            {"name": outputs["step"].name, "existed": True, "new": identity(b"new step")}]}))
    restored = vendor_step.recover_interrupted_publication(out, NAME)
    if committed:
        assert restored == [] and outputs["step"].read_bytes() == b"new step"
        assert outputs["wrl"].read_bytes() == b"new wrl" and outputs["mesh"].read_bytes() == b"new mesh"
    else:
        assert sorted(restored) == sorted([outputs["step"], outputs["wrl"]])
        assert outputs["step"].read_bytes() == b"old step" and outputs["wrl"].read_bytes() == b"old wrl"
        assert not outputs["mesh"].exists()
    assert leftovers(out) == []


# ── Header: read and relabel ───────────────────────────────────────────────

def test_the_header_is_read_past_its_comments():
    """@brief Comments before a statement (library notices) are skipped and kept; the fields are decoded."""
    header = read_step_header(vendor_text())
    assert header.description == ("ACME part",) and header.file_name == "part.step"
    assert header.author == ("Jane Doe", "René") and header.organization == ("ACME Corp",)
    assert header.originating_system == "ACME CAD" and header.preprocessor_version == "ACME CAD 3.1"
    assert header.comments == ("Copyright (C) 2026 ACME\n * licence notice",)
    assert header.author_literal == "('Jane Doe','RenÃ©')"
    assert header.products == ("kicadgen_body", "Body")


def test_a_header_without_file_name_is_not_read():
    """@brief Without FILE_NAME there is nothing to read: refused, as `label_step` refuses it."""
    text = vendor_text()
    start = text.index("FILE_NAME(")
    text = text[:start] + text[text.index("FILE_SCHEMA("):]
    with pytest.raises(StepLabelError):
        read_step_header(text)


def test_authors_that_are_not_a_list_of_literals_are_not_kept():
    """@brief An unset (`$`) author list reads as empty, and is written as the empty list."""
    text = vendor_text().replace("('Jane Doe','RenÃ©')", "$")
    header = read_step_header(text)
    assert header.author == () and header.author_literal == "('')"


def test_label_keeps_given_credits_and_refuses_anything_but_literals():
    """@brief Credits given as literals are written verbatim; text that would end the statement is refused."""
    kept = label_step(FREECAD_STEP, NAME, "KiCadGen", [NAME], author="('Jane')", organization="('ACME')")
    assert "('Jane'),('ACME')" in kept.text
    default = label_step(FREECAD_STEP, NAME, "KiCadGen", [NAME])
    assert "(''),('')" in default.text and "Jane" not in default.text
    for hostile in ("('x'));DATA;#1=(", "'x'", "(#12)"):
        assert not is_string_list(hostile)
        with pytest.raises(ValueError):
            label_step(FREECAD_STEP, NAME, "KiCadGen", [NAME], author=hostile)


def test_display_text_prefers_the_utf8_reading():
    """@brief Raw UTF-8 bytes read as the character they encode; plain Latin-1 text stays as it is."""
    assert display_text("'RenÃ©'") == "René"
    assert display_text("'Café'") == "Café"


# ── The child script ───────────────────────────────────────────────────────

def test_the_child_imports_nothing_of_the_project_and_shares_the_failure_codes():
    """@brief Runs inside FreeCAD: stdlib, FreeCAD and Part only; every code the parent words exists in the child."""
    source = (CAD_DIR / "freecad_vendor_step.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import in the FreeCAD child"
            imported.add(node.module.split(".")[0])
    assert "kicadgen" not in imported
    assert imported <= {"hashlib", "json", "math", "os", "sys", "threading", "time", "FreeCAD", "Part", "Import"}
    codes = {node.value.value for node in ast.walk(tree)
             if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
             and any(isinstance(t, ast.Name) and t.id.startswith("FAILURE_") for t in node.targets)}
    assert set(vendor_step.FAILURE_MESSAGES) <= codes
    # The staging marker and the 0.1 inch WRL scale are the project's numbers.
    assert ".kicadgen-partial" == vendor_step.STAGING_MARKER
    assert "_VRML_SCALE = 1.0 / 25.4 * 10.0" in source
    assert math.isclose(1.0 / 25.4 * 10.0, 10 / 25.4)
