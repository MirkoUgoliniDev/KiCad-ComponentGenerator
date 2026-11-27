"""@brief «Rinomina progetto» waits out a file held for an instant by another process (2026-11-19).

Root cause of the intermittent rename tests (`test_rename_step_identity`,
`test_rename_symbol`): right after the rename rewrote the STEP (and the
footprint and symbol) inside the hidden stage folder, an outside process
-- antivirus scanner, search indexer -- opened the fresh file; while it held
it, Windows refused the final ``stage -> project`` folder move with
PermissionError (WinError 5). No handle of the program was open in the
project, and the same move succeeded a moment later. The rename did not
retry, so it rolled back and returned the old name.

Every move of the rename and of its rollback now goes through the shared
bounded retry (`fsutil.retry_transient`). The tests hold a REAL handle on
the relabelled STEP, the file the scanner opens, so the refusal is the
operating system's own, not a simulated one:

- positive: the handle is released when the first refusal is seen (as a
  scanner does): the rename completes under the new name;
- negative: the handle outlasts every attempt of the policy (a program that
  keeps the file, e.g. KiCad): the rename still fails after a bounded number
  of attempts and rolls back whole.

A twin without a real handle (a refusal raised once) checks the same
contract on any operating system.
"""
import sys
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QDialog

from kicadgen import fsutil
from kicadgen.cad3d import step_generator
from kicadgen.gui import main_window as gui
from kicadgen.gui.project_dialogs import OpenProjectDialog
from kicadgen.services.project_lock import LOCK_FILE_NAME
from tests.fake_step import freecad_step

windows_only = pytest.mark.skipif(
    sys.platform != "win32",
    reason="only Windows refuses to rename a folder while a file inside it is open")


def _project_with_step(window, monkeypatch, name="AlphaBoard"):
    """Open a project holding a STEP labelled with `name`; returns the project folder."""
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    folder = window._library_root() / name
    shapes = folder / f"{name}.3dshapes"
    shapes.mkdir(parents=True)
    step = shapes / f"{name}.step"
    step.write_bytes(freecad_step().encode("latin-1"))
    assert step_generator.label_step_file(step).changed
    monkeypatch.setattr(OpenProjectDialog, "selected_name", lambda self: name)
    monkeypatch.setattr(OpenProjectDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    window._open_project()
    monkeypatch.setattr(window, "_flush_project_config", lambda: None)
    return folder


class _ScannerHold:
    """A real open handle on the relabelled STEP, taken right after the relabelling.

    It stands for the scanner that opens a file the moment it is written,
    and is closed after `release_after` refusals of a move: 1 is the scanner
    that lets go a moment later; the policy's whole number of attempts is a
    hold that outlasts the retry (it ends only once the rename has given up,
    so the rollback, which moves the same folders, can run).
    """

    def __init__(self, monkeypatch, root: Path, release_after: int):
        """@brief Install the hold: a spy on the labelling and a witness on every rename."""
        self.handle = None
        self.refusals: list[tuple[str, str]] = []
        self.release_after = release_after
        real_label = step_generator.label_step_file

        def label_then_hold(path, *args, **kwargs):
            outcome = real_label(path, *args, **kwargs)
            # Opened like a scanner reading it: Python's open() does not
            # share delete, so Windows refuses moving the file or its folders.
            self.handle = open(path, "rb")
            return outcome

        monkeypatch.setattr(step_generator, "label_step_file", label_then_hold)
        path_type = type(root)
        real_rename = path_type.rename

        def witnessed_rename(path, target):
            try:
                return real_rename(path, target)
            except PermissionError:
                self.refusals.append((Path(path).name, Path(target).name))
                if len(self.refusals) >= self.release_after:
                    self.close()
                raise

        monkeypatch.setattr(path_type, "rename", witnessed_rename)

    def close(self):
        """@brief Release the handle, if still open."""
        if self.handle is not None:
            self.handle.close()
            self.handle = None


@windows_only
def test_a_hold_released_a_moment_later_does_not_fail_the_rename(window, monkeypatch):  # noqa: F811
    """Positive: the OS refuses the final folder move once, the hold ends, the rename completes."""
    folder = _project_with_step(window, monkeypatch)
    root = window._library_root()
    hold = _ScannerHold(monkeypatch, root, release_after=1)
    try:
        assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    finally:
        hold.close()
    # The refusal really happened, on the move of the stage onto the new name:
    # without the retry this test returns «AlphaBoard».
    assert len(hold.refusals) == 1
    staged, target = hold.refusals[0]
    assert "rinomina" in staged and target == "BetaBoard"
    renamed = root / "BetaBoard" / "BetaBoard.3dshapes" / "BetaBoard.step"
    assert b"BetaBoard" in renamed.read_bytes() and b"AlphaBoard" not in renamed.read_bytes()
    assert not folder.exists()
    assert not any("rinomina" in child.name for child in root.iterdir())


@windows_only
def test_a_hold_longer_than_the_retry_still_rolls_the_rename_back(window, monkeypatch):  # noqa: F811
    """Negative: the file stays open through every attempt; the retry is bounded,
    the rename gives up and the project is back whole under its old name."""
    folder = _project_with_step(window, monkeypatch)
    root = window._library_root()
    step = folder / "AlphaBoard.3dshapes" / "AlphaBoard.step"
    before = step.read_bytes()
    lock_before = (folder / LOCK_FILE_NAME).exists()
    hold = _ScannerHold(monkeypatch, root, release_after=fsutil.REPLACE_ATTEMPTS)
    try:
        assert window._rename_project_folder("BetaBoard") == "AlphaBoard"
    finally:
        hold.close()
    # Bounded: exactly the attempts of the shared policy on the final move,
    # all refused by the OS, then the rollback -- no other move was refused.
    assert hold.refusals == [(hold.refusals[0][0], "BetaBoard")] * fsutil.REPLACE_ATTEMPTS
    assert "rinomina" in hold.refusals[0][0]
    assert step.read_bytes() == before
    assert not (root / "BetaBoard").exists()
    assert (folder / LOCK_FILE_NAME).exists() is lock_before
    assert not any("rinomina" in child.name for child in root.iterdir())


@pytest.mark.parametrize("refused_move", ["stage", "project"])
def test_a_refusal_raised_once_is_retried_on_any_system(window, monkeypatch, refused_move):  # noqa: F811
    """Twin without a real handle: the first move (project -> stage) or the last
    (stage -> project) is refused once; the rename completes either way.

    Negative within the same test: the refusal is counted, so a rename that
    never met it cannot pass for one that waited it out.
    """
    folder = _project_with_step(window, monkeypatch)
    root = window._library_root()
    path_type = type(root)
    real_rename = path_type.rename
    refused = []

    def refuse_once(path, target):
        source, target_path = Path(path), Path(target)
        first = refused_move == "stage" and source == folder and "rinomina" in target_path.name
        last = (refused_move == "project" and "rinomina" in source.name
                and target_path == root / "BetaBoard")
        if (first or last) and not refused:
            refused.append((source.name, target_path.name))
            raise PermissionError(13, "held for an instant")
        return real_rename(path, target)

    monkeypatch.setattr(path_type, "rename", refuse_once)
    assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    assert len(refused) == 1
    assert (root / "BetaBoard" / "BetaBoard.3dshapes" / "BetaBoard.step").is_file()
    assert not folder.exists()
