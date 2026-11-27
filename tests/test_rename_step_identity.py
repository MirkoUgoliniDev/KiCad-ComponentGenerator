"""@brief «Rinomina progetto» relabels the moved STEP: the name inside equals the file's name.

Regression found by review (2026-11-18): the STEP carries the component's
name inside (root PRODUCT, FILE_DESCRIPTION, FILE_NAME). The rename rewrote
footprint and symbol but only MOVED the STEP, so `B.3dshapes/B.step` still
said `A`. Now the moved file is relabelled (`step_generator.label_step_file`)
inside the same rollback: a rename that fails afterwards puts the exact
original bytes back.

Each rule has a positive and a negative case told apart by structure: which
name the file carries, whether a later step failed, whether the file is a
STEP the labelling can read.
"""
from pathlib import Path

from PyQt6.QtWidgets import QDialog

from kicadgen.cad3d import step_generator
from kicadgen.gui import main_window as gui
from kicadgen.gui.project_dialogs import OpenProjectDialog
from tests.fake_step import freecad_step


def _open(window, monkeypatch, name):  # noqa: F811
    monkeypatch.setattr(OpenProjectDialog, "selected_name", lambda self: name)
    monkeypatch.setattr(OpenProjectDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    window._open_project()


def _project_with_step(window, monkeypatch, name):
    """A project folder holding a STEP already labelled with `name`; returns the STEP path."""
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    shapes = window._library_root() / name / f"{name}.3dshapes"
    shapes.mkdir(parents=True)
    step = shapes / f"{name}.step"
    step.write_bytes(freecad_step().encode("latin-1"))
    outcome = step_generator.label_step_file(step)
    assert outcome.changed and not outcome.warnings
    assert name.encode() in step.read_bytes()
    _open(window, monkeypatch, name)
    monkeypatch.setattr(window, "_flush_project_config", lambda: None)
    return step


def _logged(window, monkeypatch):
    lines = []
    real = window._append_log
    monkeypatch.setattr(window, "_append_log",
                        lambda text, *args, **kwargs: (lines.append(str(text)),
                                                       real(text, *args, **kwargs))[1])
    return lines


def test_the_renamed_step_carries_the_new_name_inside(window, monkeypatch):  # noqa: F811
    """Positive: AlphaBoard -> BetaBoard, the file BetaBoard.step says BetaBoard, not AlphaBoard."""
    _project_with_step(window, monkeypatch, "AlphaBoard")
    lines = _logged(window, monkeypatch)
    assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    renamed = window._library_root() / "BetaBoard" / "BetaBoard.3dshapes" / "BetaBoard.step"
    payload = renamed.read_bytes()
    assert b"BetaBoard" in payload and b"AlphaBoard" not in payload
    # Idempotent: labelling the published file again finds nothing to do.
    again = step_generator.label_step_file(renamed)
    assert not again.changed and not again.warnings
    # A clean relabelling is not announced as a problem.
    assert not any("al suo interno" in line for line in lines)
    assert not list(renamed.parent.glob("*partial*"))


def test_a_rename_that_fails_afterwards_puts_the_original_bytes_back(window, monkeypatch):  # noqa: F811
    """Negative: the last move fails AFTER the relabelling; the STEP is byte for byte the old one."""
    step = _project_with_step(window, monkeypatch, "AlphaBoard")
    before = step.read_bytes()
    root = window._library_root()
    labelled = []
    real_label = step_generator.label_step_file

    def spy(path, *args, **kwargs):
        outcome = real_label(path, *args, **kwargs)
        labelled.append((Path(path).name, outcome.changed, Path(path).read_bytes()))
        return outcome

    monkeypatch.setattr(step_generator, "label_step_file", spy)
    path_type = type(root)
    real_rename = path_type.rename

    def fail_the_final_move(path, target):
        if "rinomina" in Path(path).name and Path(target) == root / "BetaBoard":
            raise PermissionError("held open")
        return real_rename(path, target)

    monkeypatch.setattr(path_type, "rename", fail_the_final_move)
    assert window._rename_project_folder("BetaBoard") == "AlphaBoard"
    # The relabelling really happened before the failure: the rollback had bytes to undo.
    assert [(name, changed) for name, changed, _ in labelled] == [("BetaBoard.step", True)]
    assert b"BetaBoard" in labelled[0][2] and labelled[0][2] != before
    assert step.read_bytes() == before
    assert not (root / "BetaBoard").exists()
    assert not any("rinomina" in child.name for child in root.iterdir())
    assert sorted(child.name for child in step.parent.iterdir()) == ["AlphaBoard.step"]
    assert window._rename_step_warnings == []


def test_a_second_failure_in_the_rollback_does_not_strand_the_project(window, monkeypatch):  # noqa: F811
    """The final move fails AND the STEP's original bytes cannot be written back.

    Before, the second failure was logged into the diary at once: the diary
    resolves under the OLD name, so the log write recreated `<root>/AlphaBoard/`
    and the staged folder could no longer be renamed back onto it -- config,
    lock, STEP and documents stayed in a hidden «.AlphaBoard-rinomina-…»
    folder. Now the line is written after the reversal and names the file
    where it really is. Negative: the STEP keeps the relabelled bytes (its
    restore failed), and the log says so.
    """
    from kicadgen import fsutil
    from kicadgen.services.project_lock import LOCK_FILE_NAME
    from kicadgen.services.recent_projects import PROJECT_CONFIG_NAME
    step = _project_with_step(window, monkeypatch, "AlphaBoard")
    before = step.read_bytes()
    root = window._library_root()
    project = root / "AlphaBoard"
    (project / PROJECT_CONFIG_NAME).write_text("{}", encoding="utf-8")
    documents = project / gui.DOCS_SUBDIR
    documents.mkdir(exist_ok=True)
    (documents / "drawing.pdf").write_bytes(b"%PDF-1.4")
    lock_before = (project / LOCK_FILE_NAME).exists()
    lines = _logged(window, monkeypatch)
    path_type = type(root)
    real_rename = path_type.rename
    real_replace = fsutil.replace_file
    failed = []

    def fail_the_final_move(path, target):
        if "rinomina" in Path(path).name and Path(target) == root / "BetaBoard":
            failed.append(Path(path))
            raise PermissionError("held open")
        return real_rename(path, target)

    def fail_the_step_restore(source, target, *args, **kwargs):
        if failed and Path(target).suffix == ".step":
            raise OSError("disk full")
        return real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(path_type, "rename", fail_the_final_move)
    monkeypatch.setattr(fsutil, "replace_file", fail_the_step_restore)
    assert window._rename_project_folder("BetaBoard") == "AlphaBoard"
    assert failed, "the final move was attempted and failed"
    # The project is back under its old name, whole.
    assert not any(child.name.startswith(".") for child in root.iterdir()), \
        "no hidden stage folder is left"
    assert not (root / "BetaBoard").exists()
    assert (project / PROJECT_CONFIG_NAME).is_file()
    assert (documents / "drawing.pdf").read_bytes() == b"%PDF-1.4"
    assert (project / LOCK_FILE_NAME).exists() is lock_before
    assert sorted(child.name for child in step.parent.iterdir()) == ["AlphaBoard.step"]
    # Negative: its bytes could not be restored, so it still says BetaBoard inside.
    assert step.read_bytes() != before and b"BetaBoard" in step.read_bytes()
    incomplete = [line for line in lines if "ripristino rinomina incompleto" in line]
    assert len(incomplete) == 1 and str(step) in incomplete[0]
    # CONTRACT CHANGED 2026-11-19 (review finding 5): the line says the content still names
    # the new name, not only «file conservati in» (the file name WAS reversed).
    assert "il modello STEP" in incomplete[0] and "BetaBoard" in incomplete[0]
    assert step.is_file(), "the line names a path that exists"


def test_a_case_only_rename_relabels_too(window, monkeypatch):  # noqa: F811
    """«scheda» -> «SCHEDA» (same entry on Windows): the file and the name inside both change case."""
    _project_with_step(window, monkeypatch, "scheda")
    root = window._library_root()
    assert window._apply_project_rename("SCHEDA") == "SCHEDA"
    shapes = root / "SCHEDA" / "SCHEDA.3dshapes"
    assert [child.name for child in shapes.iterdir()] == ["SCHEDA.step"]
    payload = (shapes / "SCHEDA.step").read_bytes()
    assert b"SCHEDA" in payload and b"scheda" not in payload


def _rename_unreadable_step(window, monkeypatch, regen_available):
    """Rename a project whose STEP the labelling cannot read; returns the log lines.

    @param regen_available Whether «Rigenera modello STEP con queste
        annotazioni» is enabled: decided by the documented body dimensions
        (`_missing_body_reason`), the button's own rule.
    """
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    shapes = window._library_root() / "AlphaBoard" / "AlphaBoard.3dshapes"
    shapes.mkdir(parents=True)
    (shapes / "AlphaBoard.step").write_bytes(b"not a step")
    _open(window, monkeypatch, "AlphaBoard")
    monkeypatch.setattr(window, "_flush_project_config", lambda: None)
    monkeypatch.setattr(window, "_missing_body_reason",
                        lambda *args, **kwargs: "" if regen_available else "body length")
    monkeypatch.setattr(window, "_stored_body_height_question", lambda *args, **kwargs: None)
    lines = _logged(window, monkeypatch)
    assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    renamed = window._library_root() / "BetaBoard" / "BetaBoard.3dshapes" / "BetaBoard.step"
    assert renamed.read_bytes() == b"not a step"
    assert not (window._library_root() / "AlphaBoard").exists()
    return lines


def test_a_step_that_cannot_be_relabelled_is_said_with_the_remedy(window, monkeypatch):  # noqa: F811
    """A file the labelling cannot read as a STEP keeps its bytes, and the log names the command.

    Negative of the first test for a structural reason: the content, not the name.
    """
    lines = _rename_unreadable_step(window, monkeypatch, regen_available=True)
    assert window._regen_3d_command_enabled()
    hint = [line for line in lines if "al suo interno" in line]
    assert len(hint) == 1
    assert "AlphaBoard" in hint[0] and "BetaBoard" in hint[0]
    assert "Rigenera modello STEP con queste annotazioni" in hint[0]
    # Said after «Progetto rinominato», i.e. in the renamed project's diary.
    renamed_at = next(i for i, line in enumerate(lines) if line.startswith("Progetto rinominato"))
    assert lines.index(hint[0]) > renamed_at


def test_the_hint_never_names_a_disabled_regeneration(window, monkeypatch):  # noqa: F811
    """Negative twin: no documented body, the command is off -- the hint says what is true instead."""
    lines = _rename_unreadable_step(window, monkeypatch, regen_available=False)
    assert not window._regen_3d_command_enabled()
    hint = [line for line in lines if "al suo interno" in line]
    assert len(hint) == 1
    assert "AlphaBoard" in hint[0] and "BetaBoard" in hint[0]
    assert "Rigenera" not in hint[0]
    assert "quando il modello STEP sarà generato di nuovo" in hint[0]


def test_a_neutral_root_name_gets_no_regeneration_hint(window, monkeypatch):  # noqa: F811
    """`root_neutral`: the file WAS relabelled, with names derived from the new one.

    Regenerating would write the same names, so no hint follows the
    labelling's own warning. Negative of the unreadable STEP: the outcome
    field, not the text, tells them apart.
    """
    _project_with_step(window, monkeypatch, "AlphaBoard")
    monkeypatch.setattr(window, "_missing_body_reason", lambda *args, **kwargs: "")
    real_label = step_generator.label_step_file

    def neutral(path, *args, **kwargs):
        outcome = real_label(path, *args, **kwargs)
        return step_generator.StepLabelOutcome(outcome.changed, ["NEUTRAL ROOT"], True)

    monkeypatch.setattr(step_generator, "label_step_file", neutral)
    lines = _logged(window, monkeypatch)
    assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    assert "NEUTRAL ROOT" in lines, "the labelling's own warning is logged"
    assert not any("al suo interno" in line for line in lines)
