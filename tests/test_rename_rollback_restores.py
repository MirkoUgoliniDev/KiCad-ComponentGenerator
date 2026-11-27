"""@brief A rename rollback names every file whose content it could not put back (review finding 5, 2026-11-19).

«Rinomina progetto» rewrites three files with the new name inside: the
footprint, the symbol and the STEP. When the rename fails afterwards, the
rollback writes their original bytes back BEFORE reversing the file names.
Before, a failed byte restore of the footprint or of the symbol was silenced
(`except OSError: pass`): the file went back to the OLD file name while
still naming the NEW one inside, with no line about it. Only the STEP's was
collected, under the generic «file conservati in» line, which did not say the
content was relabelled. Now each failure gets its own content sentence, with
the command that rewrites the file.

Positive cases: one restore fails at a time (footprint, symbol, STEP) and
exactly that file is named, with what it says inside. Negative cases: no
restore fails, so no line; the other two files are back byte for byte.
"""
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QDialog

from kicadgen import fsutil
from kicadgen.cad3d import step_generator
from kicadgen.gui import main_window as gui
from kicadgen.gui.project_dialogs import OpenProjectDialog
from tests.fake_step import freecad_step

#: The Italian marker every incomplete-rollback line starts with.
INCOMPLETE = "ripristino rinomina incompleto"


def _project(window, monkeypatch, name="AlphaBoard"):
    """A project with a footprint, a symbol and a STEP that all name `name`; returns their paths."""
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    folder = window._library_root() / name
    pretty = folder / f"{name}.pretty"
    pretty.mkdir(parents=True)
    footprint = pretty / f"{name}.kicad_mod"
    footprint.write_bytes((
        f'(footprint "{name}"\n  (property "Value" "{name}")\n'
        f'  (model "${{KIPRJMOD}}/{name}.3dshapes/{name}.step")\n)\n').encode("utf-8"))
    symbol = folder / f"{name}.kicad_sym"
    symbol.write_bytes((
        f'(kicad_symbol_lib\n  (symbol "{name}"\n    (property "Value" "{name}")\n'
        f'    (property "Footprint" "KiCadGen:{name}")\n    (symbol "{name}_0_1")\n  )\n)\n'
    ).encode("utf-8"))
    shapes = folder / f"{name}.3dshapes"
    shapes.mkdir()
    step = shapes / f"{name}.step"
    step.write_bytes(freecad_step().encode("latin-1"))
    assert step_generator.label_step_file(step).changed
    monkeypatch.setattr(OpenProjectDialog, "selected_name", lambda self: name)
    monkeypatch.setattr(OpenProjectDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    window._open_project()
    monkeypatch.setattr(window, "_flush_project_config", lambda: None)
    return {".kicad_mod": footprint, ".kicad_sym": symbol, ".step": step}


def _logged(window, monkeypatch):
    """Record every log line with its `persist` flag, still logging it."""
    lines = []
    real = window._append_log

    def record(text, *args, **kwargs):
        lines.append((str(text), kwargs.get("persist", True)))
        return real(text, *args, **kwargs)

    monkeypatch.setattr(window, "_append_log", record)
    return lines


def _fail_rename(window, monkeypatch, fail_suffix=None):
    """Rename AlphaBoard -> BetaBoard with the final move failing.

    @param fail_suffix The suffix of the file whose ORIGINAL-bytes restore
        fails during the rollback, or None for a rollback that restores all.
    @return The log lines (text, persist).
    """
    root = window._library_root()
    path_type = type(root)
    real_rename = path_type.rename
    real_replace = fsutil.replace_file
    failed = []

    def fail_the_final_move(path, target):
        if "rinomina" in Path(path).name and Path(target) == root / "BetaBoard":
            failed.append(Path(path))
            raise PermissionError("held open")
        return real_rename(path, target)

    def fail_one_restore(source, target, *args, **kwargs):
        # Only the rollback's restore (after the final move failed) of that one file.
        if failed and fail_suffix is not None and Path(target).suffix == fail_suffix:
            raise OSError("disk full")
        return real_replace(source, target, *args, **kwargs)

    lines = _logged(window, monkeypatch)
    monkeypatch.setattr(path_type, "rename", fail_the_final_move)
    monkeypatch.setattr(fsutil, "replace_file", fail_one_restore)
    assert window._rename_project_folder("BetaBoard") == "AlphaBoard"
    assert failed, "the final move was attempted and failed"
    return lines


@pytest.mark.parametrize("suffix, kind, remedy", [
    (".kicad_mod", "il footprint", "«Applica ai file»"),
    (".kicad_sym", "il simbolo", "«Applica ai file»"),
    (".step", "il modello STEP", "«Rigenera modello STEP con queste annotazioni»"),
])
def test_a_failed_content_restore_is_named_with_what_the_file_says(window, monkeypatch, suffix, kind,
                                                                   remedy):  # noqa: F811
    """Positive: one restore fails; the file is back under the OLD file name, says BetaBoard inside,
    and exactly one line names it, its content and the command that rewrites it."""
    files = _project(window, monkeypatch)
    before = {key: path.read_bytes() for key, path in files.items()}
    monkeypatch.setattr(window, "_regen_3d_command_enabled", lambda: True)
    lines = _fail_rename(window, monkeypatch, fail_suffix=suffix)
    root = window._library_root()
    assert not (root / "BetaBoard").exists()
    assert not any(child.name.startswith(".") for child in root.iterdir()), "no stage folder left"
    target = files[suffix]
    assert target.is_file(), "the file name was reversed"
    assert b"BetaBoard" in target.read_bytes(), "its content could not be restored"
    incomplete = [(text, persist) for text, persist in lines if INCOMPLETE in text]
    assert len(incomplete) == 1
    text, persist = incomplete[0]
    assert str(target) in text and kind in text and "BetaBoard" in text and "AlphaBoard" in text
    assert remedy in text
    assert "file conservati in" not in text, "the content line is not the generic moved-file line"
    assert persist is True, "the project is back in place: the line goes into its diary"
    # Negative inside the same run: the other two files are back byte for byte.
    for key, path in files.items():
        if key != suffix:
            assert path.read_bytes() == before[key], key


def test_a_step_line_never_names_a_disabled_regeneration(window, monkeypatch):  # noqa: F811
    """Negative twin of the STEP case: with the command off the line says when the name comes back."""
    files = _project(window, monkeypatch)
    monkeypatch.setattr(window, "_regen_3d_command_enabled", lambda: False)
    lines = _fail_rename(window, monkeypatch, fail_suffix=".step")
    incomplete = [text for text, _ in lines if INCOMPLETE in text]
    assert len(incomplete) == 1 and str(files[".step"]) in incomplete[0]
    assert "Rigenera" not in incomplete[0]
    assert "quando il modello STEP sarà generato di nuovo" in incomplete[0]


def test_a_rollback_that_restores_everything_says_nothing_incomplete(window, monkeypatch):  # noqa: F811
    """Negative: no restore fails; every file is byte for byte what it was and no line is incomplete."""
    files = _project(window, monkeypatch)
    before = {key: path.read_bytes() for key, path in files.items()}
    lines = _fail_rename(window, monkeypatch, fail_suffix=None)
    assert not any(INCOMPLETE in text for text, _ in lines)
    for key, path in files.items():
        assert path.read_bytes() == before[key], key


def test_a_stage_folder_left_behind_is_named_on_screen_only(window, monkeypatch):  # noqa: F811
    """The staged folder cannot be renamed back: the line names the hidden folder where the project
    is, and is not persisted (a diary line would recreate a second folder under the old name)."""
    files = _project(window, monkeypatch)
    root = window._library_root()
    path_type = type(root)
    real_rename = path_type.rename
    lines = _logged(window, monkeypatch)

    def fail_every_stage_move(path, target):
        # Neither forward to BetaBoard nor back to AlphaBoard.
        if "rinomina" in Path(path).name and Path(target) in (root / "BetaBoard", root / "AlphaBoard"):
            raise PermissionError("held open")
        return real_rename(path, target)

    monkeypatch.setattr(path_type, "rename", fail_every_stage_move)
    try:
        assert window._rename_project_folder("BetaBoard") == "AlphaBoard"
        stages = [child for child in root.iterdir() if "rinomina" in child.name]
        assert len(stages) == 1
        incomplete = [(text, persist) for text, persist in lines if INCOMPLETE in text]
        assert [persist for _, persist in incomplete] == [False]
        assert str(stages[0]) in incomplete[0][0] and "file conservati in" in incomplete[0][0]
    finally:
        # Put the project back so the window's teardown finds its folder.
        monkeypatch.setattr(path_type, "rename", real_rename)
        for child in root.iterdir():
            if "rinomina" in child.name:
                real_rename(child, root / "AlphaBoard")
    assert files[".step"].is_file()
