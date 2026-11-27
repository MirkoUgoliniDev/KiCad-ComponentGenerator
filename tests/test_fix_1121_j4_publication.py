"""@brief Review 2026-11-21 (round 4), finding D5-M2: a kept publication journal is never lost.

After a `RollbackIncomplete` the journal stays so the next build puts the old
model back. If that recovery failed again (the file still held by a viewer),
its result was ignored, the next publication OVERWROTE the journal -- losing
the only record of where the old STEP waited -- and the message said «previous
model restored». Now the recovery reports what stayed stranded, a build
refuses to publish while a journal remains (naming the backups and the
remedy), and `_publish_together` never overwrites a live journal.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kicadgen.cad3d import vendor_step
from kicadgen.cad3d.vendor_step import VendorStepError
from tests.test_fix_1121_h5_publication import _killed_after_moving_everything
from tests.test_vendor_step import NAME, FakeChild, _build, leftovers, seed_generated


def _refuse_step_restore(monkeypatch, outputs):
    """@brief Make putting anything under the final STEP name fail (a viewer holds it); returns the real function."""
    real_replace = vendor_step.replace_file

    def refusing(source, target, **kwargs):
        """Refuse every rename onto the final STEP."""
        if Path(target) == outputs["step"]:
            raise PermissionError("held by a viewer")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(vendor_step, "replace_file", refusing)
    return real_replace


def test_recovery_reports_the_backups_it_could_not_put_back(monkeypatch, tmp_path):
    """@brief Negative: the STEP's restore refused: stranded names its backup, the journal stays and is named."""
    out = tmp_path / "project"
    outputs = _killed_after_moving_everything(out)
    _refuse_step_restore(monkeypatch, outputs)
    recovery = vendor_step.recover_publication(out, NAME)
    assert recovery.stranded == (vendor_step.backup_path(outputs["step"]),)
    assert recovery.pending and recovery.journal == vendor_step.journal_path(out, NAME)
    assert sorted(recovery.restored) == sorted([outputs["wrl"], outputs["mesh"]])
    # The list-returning wrapper keeps its contract.
    assert vendor_step.recover_interrupted_publication(out, NAME) == []


def test_a_complete_recovery_reports_nothing_pending(tmp_path):
    """@brief Positive: every backup comes back: nothing stranded, no journal left."""
    out = tmp_path / "project"
    outputs = _killed_after_moving_everything(out)
    recovery = vendor_step.recover_publication(out, NAME)
    assert recovery.stranded == () and not recovery.pending and recovery.journal is None
    assert sorted(recovery.restored) == sorted([outputs["step"], outputs["wrl"], outputs["mesh"]])
    assert vendor_step.recover_publication(out, NAME) == vendor_step.PublicationRecovery()


def test_a_build_refuses_while_the_old_model_is_stranded_and_keeps_the_journal(monkeypatch, tmp_path):
    """@brief The reviewer's sequence: build 1 rollback incomplete, build 2 recovery fails again -> refused, journal intact.

    Build 2 must neither run FreeCAD nor touch the journal; once the file is
    released, the next recovery puts the old STEP back.
    """
    child = FakeChild(monkeypatch, tmp_path)
    previous = seed_generated(tmp_path / "project")
    out = tmp_path / "project"
    outputs = vendor_step.model_outputs(out, NAME)
    backup = vendor_step.backup_path(outputs["step"])
    journal = vendor_step.journal_path(out, NAME)
    real_replace = _refuse_step_restore(monkeypatch, outputs)
    with pytest.raises(VendorStepError) as first:
        _build(tmp_path)
    assert isinstance(first.value.__cause__, vendor_step.RollbackIncomplete)
    kept = journal.read_bytes()
    launches = len(child.calls())
    with pytest.raises(VendorStepError) as second:
        _build(tmp_path)
    message = str(second.value)
    assert str(backup) in message and "ripristinato" not in message
    assert len(child.calls()) == launches, "FreeCAD must not run while a publication is unfinished"
    assert journal.read_bytes() == kept and json.loads(kept)["committed"] is False
    assert backup.read_bytes() == previous["step"] and not outputs["step"].exists()
    # Released: the next recovery finishes the job.
    monkeypatch.setattr(vendor_step, "replace_file", real_replace)
    assert vendor_step.recover_interrupted_publication(out, NAME) == [outputs["step"]]
    assert outputs["step"].read_bytes() == previous["step"] and leftovers(out) == []


def test_a_build_after_a_finished_recovery_publishes(monkeypatch, tmp_path):
    """@brief Negative of the above: the file released before build 2: recovery completes, the build publishes."""
    FakeChild(monkeypatch, tmp_path)
    seed_generated(tmp_path / "project")
    out = tmp_path / "project"
    outputs = vendor_step.model_outputs(out, NAME)
    real_replace = _refuse_step_restore(monkeypatch, outputs)
    with pytest.raises(VendorStepError):
        _build(tmp_path)
    monkeypatch.setattr(vendor_step, "replace_file", real_replace)
    _out, _copied, build = _build(tmp_path)
    assert build.step_path == outputs["step"] and outputs["step"].exists() and leftovers(out) == []


def test_a_journal_that_cannot_be_removed_also_blocks_the_build(monkeypatch, tmp_path):
    """@brief A committed journal whose removal fails: no backup is stranded, the journal itself is named."""
    child = FakeChild(monkeypatch, tmp_path)
    seed_generated(tmp_path / "project")
    out = tmp_path / "project"
    journal = vendor_step.journal_path(out, NAME)
    journal.write_text(json.dumps({"version": vendor_step.JOURNAL_VERSION, "committed": True, "entries": []}))
    real_unlink = vendor_step._quiet_unlink

    def keeping(path):
        """The journal is held: its removal fails silently, as `_quiet_unlink` does."""
        if Path(path) != journal:
            real_unlink(path)

    monkeypatch.setattr(vendor_step, "_quiet_unlink", keeping)
    with pytest.raises(VendorStepError) as caught:
        _build(tmp_path)
    assert str(journal) in str(caught.value) and child.calls() == []


def test_publish_together_never_overwrites_a_live_journal(tmp_path):
    """@brief A journal already there: PublicationPending, nothing moved, the journal byte for byte the same."""
    out = tmp_path / "project"
    outputs = vendor_step.model_outputs(out, NAME)
    outputs["step"].parent.mkdir(parents=True)
    outputs["step"].write_bytes(b"old step")
    staged = vendor_step.staging_path(outputs["step"])
    staged.write_bytes(b"new step")
    journal = vendor_step.journal_path(out, NAME)
    journal.write_bytes(b'{"live": true}')
    with pytest.raises(vendor_step.PublicationPending) as caught:
        vendor_step._publish_together([(staged, outputs["step"])], journal)
    assert caught.value.journal == journal and journal.read_bytes() == b'{"live": true}'
    assert outputs["step"].read_bytes() == b"old step" and staged.read_bytes() == b"new step"
    # Without a journal the same call publishes.
    journal.unlink()
    vendor_step._publish_together([(staged, outputs["step"])], journal)
    assert outputs["step"].read_bytes() == b"new step" and not journal.exists()
