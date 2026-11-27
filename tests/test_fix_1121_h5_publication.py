"""@brief Re-review 2026-11-21, findings R5-M3, R5-M4 and R5-L2: a vendor model's publication and its recovery.

R5-M3: the recovery of a publication killed half way decided file by file
and could put an OLD preview back beside a STEP the generator wrote since.
It now decides once for the whole model: any final written since
supersedes the publication, nothing is restored, every backup goes.

R5-M4: when the rollback of a failed publication failed too, the journal
was deleted and the message said «previous model restored» while it waited
under a backup name. The journal now stays for the next build, and the
message names where the previous model is.

R5-L2: `_run_child` let raw OSErrors escape (parameter file, log folder);
they are `VendorStepError`s naming the path.
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

import pytest

from kicadgen.cad3d import vendor_step
from kicadgen.cad3d.step_generator import staging_path
from kicadgen.cad3d.vendor_step import VendorStepError
from tests.test_vendor_step import NAME, FakeChild, _build, leftovers, seed_generated


def _identity(data: bytes) -> dict:
    """@brief The journal's record of a file's bytes."""
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _killed_after_moving_everything(out: Path, *, step_now=None, wrl_now=None) -> dict:
    """@brief A publication killed after moving the old STEP, WRL and preview aside, before any new file.

    `step_now`/`wrl_now`: bytes something wrote under the final name since
    (None: the final is absent, as the publication left it).
    """
    outputs = vendor_step.model_outputs(out, NAME)
    outputs["step"].parent.mkdir(parents=True, exist_ok=True)
    for key in ("step", "wrl", "mesh"):
        vendor_step.backup_path(outputs[key]).write_bytes(b"old " + key.encode())
    if step_now is not None:
        outputs["step"].write_bytes(step_now)
    if wrl_now is not None:
        outputs["wrl"].write_bytes(wrl_now)
    vendor_step.journal_path(out, NAME).write_text(json.dumps({
        "version": vendor_step.JOURNAL_VERSION, "committed": False, "entries": [
            {"name": outputs["wrl"].name, "existed": True, "new": _identity(b"new wrl")},
            {"name": outputs["mesh"].name, "existed": True, "new": _identity(b"new mesh")},
            {"name": outputs["fcstd"].name, "existed": False, "new": None},
            {"name": outputs["step"].name, "existed": True, "new": _identity(b"new step")}]}))
    return outputs


# ── R5-M3: one decision for the whole publication ──────────────────────────

def test_a_step_written_since_supersedes_the_whole_publication(tmp_path):
    """@brief The generator republished the STEP: the old preview and WRL are NOT put back beside it."""
    out = tmp_path / "project"
    outputs = _killed_after_moving_everything(out, step_now=b"fresh generated step")
    assert vendor_step.recover_interrupted_publication(out, NAME) == []
    assert outputs["step"].read_bytes() == b"fresh generated step"
    assert not outputs["mesh"].exists() and not outputs["wrl"].exists()
    assert leftovers(out) == []


def test_a_final_the_publication_only_removes_counts_when_it_reappears(tmp_path):
    """@brief An FCStd (recorded new None, absent before) written since also supersedes: nothing restored."""
    out = tmp_path / "project"
    outputs = _killed_after_moving_everything(out)
    outputs["fcstd"].write_bytes(b"PK fresh source")
    assert vendor_step.recover_interrupted_publication(out, NAME) == []
    assert outputs["fcstd"].read_bytes() == b"PK fresh source" and not outputs["step"].exists()
    assert leftovers(out) == []


def test_without_a_newer_file_every_backup_comes_back(tmp_path):
    """@brief Negative: the finals are absent or hold the journal's bytes: the whole old model returns."""
    out = tmp_path / "project"
    outputs = _killed_after_moving_everything(out, wrl_now=b"new wrl")
    restored = vendor_step.recover_interrupted_publication(out, NAME)
    assert sorted(restored) == sorted([outputs["step"], outputs["wrl"], outputs["mesh"]])
    assert [outputs[k].read_bytes() for k in ("step", "wrl", "mesh")] == [b"old step", b"old wrl", b"old mesh"]
    assert leftovers(out) == []


def test_a_final_never_moved_keeps_its_old_bytes_and_does_not_supersede(tmp_path):
    """@brief Negative: killed while moving: the preview still holds the old model (no backup) -- not «newer»."""
    out = tmp_path / "project"
    outputs = _killed_after_moving_everything(out)
    vendor_step.backup_path(outputs["mesh"]).replace(outputs["mesh"])
    restored = vendor_step.recover_interrupted_publication(out, NAME)
    assert sorted(restored) == sorted([outputs["step"], outputs["wrl"]])
    assert outputs["mesh"].read_bytes() == b"old mesh" and outputs["step"].read_bytes() == b"old step"


def test_a_backup_that_cannot_come_back_keeps_the_journal(monkeypatch, tmp_path):
    """@brief A restore refused during recovery: the journal stays, the next recovery finishes the job."""
    out = tmp_path / "project"
    outputs = _killed_after_moving_everything(out)
    real_replace = vendor_step.replace_file

    def refusing(source, target, **kwargs):
        """Refuse putting the STEP back once."""
        if Path(target) == outputs["step"]:
            raise PermissionError("held by a viewer")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(vendor_step, "replace_file", refusing)
    vendor_step.recover_interrupted_publication(out, NAME)
    assert vendor_step.journal_path(out, NAME).exists() and not outputs["step"].exists()
    monkeypatch.setattr(vendor_step, "replace_file", real_replace)
    assert vendor_step.recover_interrupted_publication(out, NAME) == [outputs["step"]]
    assert outputs["step"].read_bytes() == b"old step" and leftovers(out) == []


# ── R5-M4: a failed rollback is told as such and finished later ───────────

def test_a_rollback_that_fails_keeps_the_journal_and_names_where_the_old_model_waits(monkeypatch, tmp_path):
    """@brief The STEP cannot be published NOR put back: no «restored», the backup named, the next build restores it."""
    FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    real_replace = vendor_step.replace_file
    backup = vendor_step.backup_path(outputs["step"])

    def refusing(source, target, **kwargs):
        """Refuse the staged STEP's publication and the old STEP's way back."""
        if Path(target) == outputs["step"]:
            raise PermissionError("held by a viewer")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(vendor_step, "replace_file", refusing)
    with pytest.raises(VendorStepError) as caught:
        _build(tmp_path)
    message = str(caught.value)
    assert str(backup) in message and "held by a viewer" in message
    assert "ripristinato il modello precedente" not in message
    assert isinstance(caught.value.__cause__, vendor_step.RollbackIncomplete)
    assert caught.value.__cause__.waiting == (backup,)
    journal = vendor_step.journal_path(tmp_path / "project", NAME)
    assert journal.exists() and json.loads(journal.read_text())["committed"] is False
    assert backup.read_bytes() == previous["step"] and not outputs["step"].exists()
    # The other files did come back.
    assert all(outputs[key].read_bytes() == previous[key] for key in ("wrl", "mesh", "fcstd"))
    # The next build's recovery puts the old STEP back.
    monkeypatch.setattr(vendor_step, "replace_file", real_replace)
    assert vendor_step.recover_interrupted_publication(tmp_path / "project", NAME) == [outputs["step"]]
    assert outputs["step"].read_bytes() == previous["step"] and leftovers(tmp_path / "project") == []


def test_a_rollback_that_succeeds_says_the_previous_model_is_back(monkeypatch, tmp_path):
    """@brief Negative: only the publication fails: the old message, no journal, nothing waiting."""
    FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    outputs = vendor_step.model_outputs(tmp_path / "project", NAME)
    real_replace = vendor_step.replace_file

    def refusing(source, target, **kwargs):
        """Refuse only the publication of the staged STEP."""
        if Path(target) == outputs["step"] and Path(source) == staging_path(outputs["step"]):
            raise PermissionError("held by a viewer")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(vendor_step, "replace_file", refusing)
    with pytest.raises(VendorStepError) as caught:
        _build(tmp_path)
    assert not isinstance(caught.value.__cause__, vendor_step.RollbackIncomplete)
    assert not vendor_step.journal_path(tmp_path / "project", NAME).exists()
    assert all(outputs[key].read_bytes() == data for key, data in previous.items())


# ── R5-L2: file errors of the child launch ─────────────────────────────────

def test_a_parameter_file_that_cannot_be_created_is_a_vendor_error(monkeypatch, tmp_path):
    """@brief mkstemp refused: a VendorStepError naming the temporary folder, never a raw OSError."""
    FakeChild(monkeypatch, tmp_path)

    def refused(*args, **kwargs):
        """The temporary folder is full."""
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(vendor_step.tempfile, "mkstemp", refused)
    with pytest.raises(VendorStepError) as caught:
        vendor_step._run_child({"mode": "inspect"}, tmp_path / "log", sys.executable, None, None)
    assert tempfile.gettempdir() in str(caught.value)


def test_a_log_folder_that_cannot_be_made_is_a_vendor_error(monkeypatch, tmp_path):
    """@brief The log folder's place is a file: a VendorStepError naming it; the parameter file is removed."""
    FakeChild(monkeypatch, tmp_path)
    blocker = tmp_path / "log"
    blocker.write_text("a file, not a folder")
    made = []
    real_mkstemp = vendor_step.tempfile.mkstemp
    monkeypatch.setattr(vendor_step.tempfile, "mkstemp",
                        lambda **kwargs: (lambda pair: (made.append(pair[1]), pair)[1])(real_mkstemp(**kwargs)))
    with pytest.raises(VendorStepError) as caught:
        vendor_step._run_child({"mode": "inspect"}, blocker / "sub", sys.executable, None, None)
    assert str(blocker / "sub") in str(caught.value)
    assert made and not Path(made[0]).exists()


def test_an_inspection_that_launches_is_not_turned_into_a_file_error(monkeypatch, tmp_path):
    """@brief Negative: a working launch returns the child's output untouched."""
    FakeChild(monkeypatch, tmp_path)
    source = tmp_path / "x.step"
    source.write_text("ISO-10303-21;")
    output, code = vendor_step._run_child({"mode": "inspect", "source_path": str(source),
                                           "evidence_path": str(tmp_path / "e.json"),
                                           "evidence_staging": str(tmp_path / "e.json.part")},
                                          tmp_path / "log", sys.executable, None, None)
    assert code == 0 and "KICADGEN_VENDOR_IMPORT_START" in output
