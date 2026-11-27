"""@brief Review 2026-11-21, findings D4-2, D4-3, D4-5, D4-6, D4-7: a published manufacturer model stays honest.

- D4-2: renaming a component relabels its STEP (`label_step_file`); a
  manufacturer's model keeps its credits and «Geometry from» line (user
  decision 2026-11-19, item 26 question 2), a header with a licence comment
  before its keywords can be labelled and the comment stays.
- D4-3: an interrupted publication is undone only where the files still
  hold what the publication put there, and never outside the component's
  ``.3dshapes`` folder.
- D4-5: the root's neutral name gets the generator's own sentence.
- D4-6: a file operation of the build fails as `VendorStepError`, naming
  the file.
- D4-7: a cancel that arrives after the child ended still keeps the
  previous model.

Every case runs on a faked FreeCAD child (`tests.test_vendor_step.FakeChild`).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from kicadgen.cad3d import process_log, step_generator, vendor_step
from kicadgen.cad3d.step_generator import Cad3DCancelled, label_step_file, root_neutral_warning
from kicadgen.cad3d.step_identity import VENDOR_MODEL_LINE, StepLabelError, label_step, read_step_header
from kicadgen.cad3d.vendor_step import VendorStepError
from kicadgen.services.messages import tx
from tests.fake_step import FREECAD_STEP, freecad_step, product_names
from tests.test_vendor_step import NAME, FakeChild, leftovers, seed_generated, vendor_text, write_vendor

NEW_NAME = "Renamed_Part"


def _build(tmp_path, **kwargs):
    """@brief Import the manufacturer's file into ``project`` and publish it as NAME (a quarter turn)."""
    out = tmp_path / "project"
    copied = vendor_step.import_vendor_step(write_vendor(tmp_path / "downloads"), out, NAME)
    build = vendor_step.build_vendor_step(copied.path, vendor_step.manual_matrix((0, 0, 0), (0, 0, 90), 1.0),
                                          out, NAME, freecadcmd_path=sys.executable,
                                          expected_sha256=copied.sha256, **kwargs)
    return out, build


def _renamed(step_path: Path) -> Path:
    """@brief Move a published STEP to the new component name, as the window's rename does before relabelling."""
    target = step_path.with_name(f"{NEW_NAME}.step")
    shutil.move(str(step_path), str(target))
    return target


# ── D4-2: rename of a manufacturer's model ─────────────────────────────────

def test_a_renamed_manufacturer_model_keeps_its_credits_and_source_line(monkeypatch, tmp_path):
    """@brief The new name replaces the old one; authors, organisation and «Geometry from» stay."""
    FakeChild(monkeypatch, tmp_path)
    _out, build = _build(tmp_path)
    renamed = _renamed(build.step_path)
    outcome = label_step_file(renamed)
    assert outcome.changed and outcome.warnings == []
    text = renamed.read_bytes().decode("latin-1")
    header = read_step_header(text)
    assert header.description == (NEW_NAME, VENDOR_MODEL_LINE, "Geometry from acme_part.step")
    assert header.author == ("Jane Doe", "René") and header.organization == ("ACME Corp",)
    assert header.file_name == f"{NEW_NAME}.step"
    assert product_names(text)[0] == (f"'{NEW_NAME}'", f"'{NEW_NAME}'")
    # Labelling again changes nothing.
    assert label_step_file(renamed).changed is False


def test_a_renamed_generated_model_stays_a_generated_model_without_credits(tmp_path):
    """@brief Negative: a file without the manufacturer's line is relabelled as generated, no credit invented."""
    folder = tmp_path / "Old.3dshapes"
    folder.mkdir()
    step = folder / "Old.step"
    step.write_bytes(FREECAD_STEP.encode("latin-1"))
    label_step_file(step)
    renamed = step.with_name(f"{NEW_NAME}.step")
    shutil.move(str(step), str(renamed))
    label_step_file(renamed)
    header = read_step_header(renamed.read_bytes().decode("latin-1"))
    assert header.description == tuple(step_generator.step_description(NEW_NAME, False))
    assert VENDOR_MODEL_LINE not in header.description
    assert header.author == () and header.organization == ()


def test_a_header_with_a_licence_comment_before_its_keywords_is_labelled_and_keeps_the_comment():
    """@brief The comment before FILE_DESCRIPTION used to make every label refuse the file; now it stays in place."""
    text = vendor_text()
    labelled = label_step(text, NAME, "KiCadGen", [NAME, VENDOR_MODEL_LINE])
    assert "/* Copyright (C) 2026 ACME\n * licence notice */\nFILE_DESCRIPTION(" in labelled.text
    header = read_step_header(labelled.text)
    assert header.description == (NAME, VENDOR_MODEL_LINE)
    assert header.comments == ("Copyright (C) 2026 ACME\n * licence notice",)
    # Labelled twice: the same text, one comment.
    assert label_step(labelled.text, NAME, "KiCadGen", [NAME, VENDOR_MODEL_LINE]).text == labelled.text


def test_a_comment_does_not_make_a_header_without_file_name_labellable():
    """@brief Negative: skipping comments finds keywords, it does not invent a missing statement."""
    text = vendor_text()
    text = text[:text.index("FILE_NAME(")] + text[text.index("FILE_SCHEMA("):]
    with pytest.raises(StepLabelError):
        label_step(text, NAME, "KiCadGen", [NAME])


def test_a_renamed_manufacturer_model_with_a_licence_comment_keeps_it(tmp_path):
    """@brief A published manufacturer file that carries its notice (a future build that copies it) keeps it on a rename."""
    folder = tmp_path / f"{NAME}.3dshapes"
    folder.mkdir()
    step = folder / f"{NAME}.step"
    published = label_step(vendor_text(), NAME, step_generator.step_originating_system(),
                           vendor_step.vendor_description(NAME, "acme_part.step"),
                           author="('Jane Doe')", organization="('ACME Corp')")
    step.write_bytes(published.text.encode("latin-1"))
    renamed = _renamed(step)
    outcome = label_step_file(renamed)
    assert outcome.changed and outcome.warnings == []
    header = read_step_header(renamed.read_bytes().decode("latin-1"))
    assert header.comments == ("Copyright (C) 2026 ACME\n * licence notice",)
    assert header.description[0] == NEW_NAME and header.author == ("Jane Doe",)


# ── D4-3: recovery acts only on what the publication left ──────────────────

def _identity(data: bytes) -> dict:
    """@brief The journal's record of a file's bytes."""
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _interrupted(out: Path, *, step_now: bytes = None, mesh_now: bytes = b"new mesh", entries=None):
    """@brief A publication killed after moving the old STEP aside and adding a preview; returns the outputs."""
    outputs = vendor_step.model_outputs(out, NAME)
    outputs["step"].parent.mkdir(parents=True, exist_ok=True)
    vendor_step.backup_path(outputs["step"]).write_bytes(b"old step")
    if step_now is not None:
        outputs["step"].write_bytes(step_now)
    outputs["mesh"].write_bytes(mesh_now)
    vendor_step.journal_path(out, NAME).write_text(json.dumps({
        "version": vendor_step.JOURNAL_VERSION, "committed": False, "entries": entries if entries is not None else [
            {"name": outputs["mesh"].name, "existed": False, "new": _identity(b"new mesh")},
            {"name": outputs["step"].name, "existed": True, "new": _identity(b"new step")}]}))
    return outputs


def test_the_backup_comes_back_over_what_the_publication_put_there(tmp_path):
    """@brief Positive: the final holds the journal's bytes (or is absent): the old file returns, the added one goes."""
    out = tmp_path / "project"
    outputs = _interrupted(out, step_now=b"new step")
    assert vendor_step.recover_interrupted_publication(out, NAME) == [outputs["step"]]
    assert outputs["step"].read_bytes() == b"old step" and not outputs["mesh"].exists()
    assert leftovers(out) == []


def test_a_file_written_after_the_interruption_is_newer_than_the_backup_and_stays(tmp_path):
    """@brief Negative: the generator wrote a fresh STEP and preview since: neither is overwritten nor deleted."""
    out = tmp_path / "project"
    outputs = _interrupted(out, step_now=b"fresh generated step", mesh_now=b"fresh preview")
    assert vendor_step.recover_interrupted_publication(out, NAME) == []
    assert outputs["step"].read_bytes() == b"fresh generated step"
    assert outputs["mesh"].read_bytes() == b"fresh preview"
    # The stale backup is the publication's leftover: gone with the journal.
    assert leftovers(out) == []


def test_a_journal_never_reaches_a_file_outside_the_component_folder(tmp_path):
    """@brief Entries that are paths, «..» or other files are ignored, whatever the journal says of them."""
    out = tmp_path / "project"
    outside = tmp_path / "elsewhere.step"
    outside.write_bytes(b"new step")
    sibling = out / "notes.txt"
    out.mkdir()
    sibling.write_bytes(b"new step")
    outputs = vendor_step.model_outputs(out, NAME)
    entries = [{"name": str(outside), "existed": False, "new": _identity(b"new step")},
               {"name": "../../elsewhere.step", "existed": False, "new": _identity(b"new step")},
               {"name": "../notes.txt", "existed": False, "new": _identity(b"new step")},
               {"name": outputs["step"].name, "existed": True, "new": _identity(b"new step")}]
    _interrupted(out, step_now=b"new step", entries=entries)
    vendor_step.recover_interrupted_publication(out, NAME)
    assert outside.read_bytes() == b"new step" and sibling.read_bytes() == b"new step"
    assert outputs["step"].read_bytes() == b"old step"


def test_a_journal_of_the_old_absolute_form_is_not_acted_on(tmp_path):
    """@brief Without version and hashes nothing can be verified: the files stay, the journal goes."""
    out = tmp_path / "project"
    outputs = vendor_step.model_outputs(out, NAME)
    outputs["step"].parent.mkdir(parents=True)
    outputs["step"].write_bytes(b"current")
    vendor_step.journal_path(out, NAME).write_text(json.dumps({
        "existed": [], "new": [str(outputs["step"])], "committed": False}))
    assert vendor_step.recover_interrupted_publication(out, NAME) == []
    assert outputs["step"].read_bytes() == b"current"
    assert not vendor_step.journal_path(out, NAME).exists()


def test_the_publication_journal_names_files_relative_with_their_hashes(monkeypatch, tmp_path):
    """@brief What `_publish_together` writes first: names, existence, sizes and hashes, no absolute path."""
    FakeChild(monkeypatch, tmp_path)
    seed_generated(tmp_path / "project")
    written = []
    real = vendor_step._write_journal
    monkeypatch.setattr(vendor_step, "_write_journal", lambda path, data: (written.append(data), real(path, data)))
    _out, build = _build(tmp_path)
    first = written[0]
    assert first["version"] == vendor_step.JOURNAL_VERSION and first["committed"] is False
    names = {entry["name"]: entry for entry in first["entries"]}
    assert set(names) == {f"{NAME}.step", f"{NAME}.wrl", f"{NAME}.preview.json", f"{NAME}.FCStd"}
    assert names[f"{NAME}.step"]["new"] == _identity(build.step_path.read_bytes())
    assert names[f"{NAME}.FCStd"]["new"] is None and names[f"{NAME}.FCStd"]["existed"] is True
    assert not any(("/" in name or "\\" in name) for name in names)


# ── D4-5: the root's neutral name ──────────────────────────────────────────

def test_a_root_that_takes_the_neutral_name_is_told_with_the_generators_sentence(monkeypatch, tmp_path):
    """@brief A piece already named like the component: the header has the name, the root is «<name>_assembly»."""
    FakeChild(monkeypatch, tmp_path, step_text=freecad_step(pieces=(NAME,)))
    _out, build = _build(tmp_path)
    assert build.warnings == (root_neutral_warning(f"{NAME}_assembly"),)
    assert not any(tx("Modello STEP lasciato con i nomi predefiniti di FreeCAD: {exc}", exc="") in w
                   for w in build.warnings)


def test_a_model_without_a_name_collision_has_no_naming_warning(monkeypatch, tmp_path):
    """@brief Negative: pieces named otherwise, the root takes the component's name and nothing is said."""
    FakeChild(monkeypatch, tmp_path, step_text=freecad_step(pieces=("Body",)))
    _out, build = _build(tmp_path)
    assert build.warnings == ()


# ── D4-6: file operations fail as VendorStepError ──────────────────────────

def test_a_model_folder_that_cannot_be_created_is_a_vendor_error_naming_it(monkeypatch, tmp_path):
    """@brief ``<name>.3dshapes`` is a file: the build stops with its path, before FreeCAD starts."""
    child = FakeChild(monkeypatch, tmp_path)
    out = tmp_path / "project"
    copied = vendor_step.import_vendor_step(write_vendor(tmp_path / "downloads"), out, NAME)
    blocker = out / f"{NAME}.3dshapes"
    blocker.write_bytes(b"not a folder")
    with pytest.raises(VendorStepError) as error:
        vendor_step.build_vendor_step(copied.path, vendor_step.manual_matrix(), out, NAME,
                                      freecadcmd_path=sys.executable)
    assert str(blocker) in str(error.value)
    assert child.calls() == [] and blocker.read_bytes() == b"not a folder"


def test_a_staged_step_that_cannot_be_hashed_is_a_vendor_error_and_the_previous_model_stays(monkeypatch, tmp_path):
    """@brief The hash of the staged STEP fails: VendorStepError naming it, nothing published, nothing left."""
    FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    real = vendor_step.file_sha256

    def failing(path):
        """Refuse only the staged STEP."""
        if ".3dshapes" in str(path) and vendor_step.STAGING_MARKER in str(path) and ".step" in str(path):
            raise PermissionError("held by a scanner")
        return real(path)

    monkeypatch.setattr(vendor_step, "file_sha256", failing)
    with pytest.raises(VendorStepError) as error:
        _build(tmp_path)
    assert "held by a scanner" in str(error.value) and vendor_step.STAGING_MARKER in str(error.value)
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())
    assert leftovers(tmp_path / "project") == []


# ── D4-7: cancel after the child ended ─────────────────────────────────────

def test_a_cancel_after_the_child_ended_keeps_the_previous_model(monkeypatch, tmp_path):
    """@brief The child finished its files, then the user stopped: Cad3DCancelled, the previous model byte for byte."""
    import threading
    FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    cancel = threading.Event()
    real_run = process_log.run_logged

    def run_then_cancel(*args, **kwargs):
        """Run the child to its end, then set the cancel channel (the user's click arrived late)."""
        result = real_run(*args, **kwargs)
        cancel.set()
        return result

    monkeypatch.setattr(process_log, "run_logged", run_then_cancel)
    with pytest.raises(Cad3DCancelled):
        _build(tmp_path, cancel=cancel)
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())
    assert leftovers(tmp_path / "project") == []


def test_without_a_cancel_the_same_run_publishes(monkeypatch, tmp_path):
    """@brief Negative: the same channel left unset, the model is published."""
    import threading
    FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    _out, build = _build(tmp_path, cancel=threading.Event())
    assert build.step_path.read_bytes() != previous["step"]
