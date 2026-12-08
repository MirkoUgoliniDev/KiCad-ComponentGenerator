"""@brief Step 3 file dates and the «Aggiorna» button of the export history (user, 2026-12-08).

Two additions to the delivery workflow:

- «Cosa viene installato» shows, beside each file that exists, when it was
  last written on disk; a missing file shows no date.
- every installation row of «Esportazioni» carries «Aggiorna», which repeats
  the installation of the OPEN component into the row's destination through
  the same sink as step 3's buttons, skipping only the folder question.

Each rule has a positive and a negative case told apart by structure: the
file exists or not, the row is an installation of the open component or not,
the destination folder exists or not.
"""
import os
from datetime import datetime
from types import SimpleNamespace

from PyQt6.QtWidgets import QMessageBox, QPushButton

from kicadgen.gui import main_window as gui
from tests.test_generated_files_alignment import dialogs  # noqa: F401
from tests.test_kicad_gate_remedies import NAME, _ready

ACTION = gui.MainWindow.EXPORT_ACTION_COLUMN


def _set_language(window, language):
    """Switch the window language as the user does, through the combo."""
    window.language_combo.setCurrentIndex(window.language_combo.findData(language))


def _set_written(path, when):
    """Give a file a known modification time."""
    stamp = when.timestamp()
    os.utime(path, (stamp, stamp))


def _record(component, destination, kind="project_library", stamp="2026-12-07T16:01:15"):
    """One export-history record as `record_export` writes it."""
    return {"component": component, "kind": kind, "source": "src",
            "destination": str(destination), "timestamp": stamp}


def _show_history(window, monkeypatch, records):
    """Draw the export history from the given records."""
    monkeypatch.setattr(gui, "load_kicad_export_history", lambda: records)
    window._refresh_kicad_export_history()


def _button(window, row):
    """The «Aggiorna» button of a history row, or None."""
    widget = window.kicad_export_table.cellWidget(row, ACTION)
    assert widget is None or isinstance(widget, QPushButton)
    return widget


def _warnings(monkeypatch):
    """Record the text of every warning box shown from now on.

    Installed AFTER `_ready`, whose project preparation replaces the message
    boxes the `dialogs` fixture recorded.
    """
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: shown.append(text))
    return shown


def _capture_installs(monkeypatch):
    """Replace the library install with a recorder of (destination, project_library)."""
    calls = []

    def install(artifacts, destination, **kwargs):
        calls.append((destination, kwargs["project_library"]))
        return SimpleNamespace(identifier="KiCadGen:" + NAME, footprint_path="fp", table_path="t")
    monkeypatch.setattr(gui, "install_component_library", install)
    return calls


# ── dates of the files step 3 installs ───────────────────────────────────

def test_each_existing_file_shows_when_it_was_written(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: footprint, symbol and STEP each show their own modification time."""
    folder = _ready(window, monkeypatch, tmp_path, with_body=False)
    footprint = folder / f"{NAME}.pretty" / f"{NAME}.kicad_mod"
    symbol = folder / f"{NAME}.kicad_sym"
    step = folder / f"{NAME}.3dshapes" / f"{NAME}.step"
    _set_written(footprint, datetime(2026, 12, 8, 14, 32))
    _set_written(symbol, datetime(2026, 11, 3, 9, 5))
    _set_written(step, datetime(2025, 1, 2, 23, 59))
    window._refresh_output_actions()
    assert NAME + ".kicad_mod" in window.label_kicad_footprint.text()
    assert "08/12/2026 14:32" in window.label_kicad_footprint.text()
    assert "03/11/2026 09:05" in window.label_kicad_symbol.text()
    assert "02/01/2025 23:59" in window.label_kicad_step.text()
    # The tooltip is still the plain path, with no markup.
    assert window.label_kicad_footprint.toolTip() == str(footprint)


def test_a_missing_file_shows_no_date(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Negative: a file that is not there keeps its plain text, nothing that reads as a date."""
    folder = _ready(window, monkeypatch, tmp_path, with_body=False)
    (folder / f"{NAME}.3dshapes" / f"{NAME}.step").unlink()
    (folder / f"{NAME}.kicad_sym").unlink()
    window._refresh_output_actions()
    assert window.label_kicad_step.text() == "—"
    assert window.label_kicad_symbol.text() == "Manca: premi «Applica» nella scheda «Simbolo»"
    # The footprint is still there, so the rule is not «never a date».
    assert "<span" in window.label_kicad_footprint.text()


def test_the_date_follows_the_interface_language(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: German order with dots, English ISO. Negative: Italian back unchanged."""
    folder = _ready(window, monkeypatch, tmp_path, with_body=False)
    _set_written(folder / f"{NAME}.pretty" / f"{NAME}.kicad_mod", datetime(2026, 12, 8, 14, 32))
    _set_language(window, "de")
    assert "08.12.2026 14:32" in window.label_kicad_footprint.text()
    _set_language(window, "en")
    assert "2026-12-08 14:32" in window.label_kicad_footprint.text()
    _set_language(window, "it")
    assert "08/12/2026 14:32" in window.label_kicad_footprint.text()


def test_a_file_name_with_markup_characters_is_shown_literally(window, tmp_path):
    """@brief Positive: the `&` of a name is escaped in the rich-text label.
    Negative: a missing file of the same name stays plain text, unescaped."""
    # `&` is legal in a file name on every platform the suite runs on.
    odd = tmp_path / "A&B.kicad_mod"
    odd.write_text("x", encoding="utf-8")
    window._set_file_label(window.label_kicad_footprint, odd, "—")
    assert "A&amp;B.kicad_mod" in window.label_kicad_footprint.text()
    odd.unlink()
    window._set_file_label(window.label_kicad_footprint, odd, "—")
    assert window.label_kicad_footprint.text() == "A&B.kicad_mod"


def test_an_unusable_date_pattern_falls_back_instead_of_failing(window, monkeypatch, tmp_path):
    """@brief Negative: a catalogue pattern strftime refuses still gives a date (ISO)."""
    target = tmp_path / "f.kicad_mod"
    target.write_text("x", encoding="utf-8")
    _set_written(target, datetime(2026, 12, 8, 14, 32))
    monkeypatch.setattr(window.i18n, "text", lambda source: None)
    assert window._file_written_text(target) == "2026-12-08 14:32"
    assert window._file_written_text(tmp_path / "missing.kicad_mod") == ""


# ── «Aggiorna» in the export history ────────────────────────────────────

def test_update_is_offered_only_on_installations_of_the_open_component(
        window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: the open component's installation rows are enabled. Negative: other
    components are disabled with the reason, a symbol file has no button."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    here = tmp_path / "board"
    _show_history(window, monkeypatch, [
        _record(NAME, here),
        _record("OTHER", here),
        _record(NAME, tmp_path / "copy.kicad_sym", kind="symbol_file"),
        _record(NAME, tmp_path / "global", kind="Libreria globale"),
        _record(NAME, "relative/folder"),
    ])
    assert _button(window, 0).isEnabled()
    assert str(here) in _button(window, 0).toolTip()
    assert not _button(window, 1).isEnabled()
    assert "OTHER" in _button(window, 1).toolTip()
    assert _button(window, 2) is None
    # A legacy Italian kind is still an installation.
    assert _button(window, 3).isEnabled()
    # A destination that is not an absolute folder cannot be repeated.
    assert _button(window, 4) is None
    # Every action cell has an item, for whoever reads the table by items.
    assert all(window.kicad_export_table.item(row, ACTION) is not None for row in range(5))


def test_only_the_newest_row_of_one_installation_offers_update(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: same component, kind and folder -> one button, on the newest row.
    Negative: another folder or another kind is another installation and keeps its own."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    board = tmp_path / "board"
    _show_history(window, monkeypatch, [
        _record(NAME, board, stamp="2026-12-08T10:00:00"),
        _record(NAME, str(board).upper() + os.sep, stamp="2026-12-07T10:00:00"),
        _record(NAME, tmp_path / "other", stamp="2026-12-06T10:00:00"),
        _record(NAME, board, kind="global_library", stamp="2026-12-05T10:00:00"),
    ])
    assert _button(window, 0) is not None
    assert _button(window, 1) is None
    assert _button(window, 2) is not None
    assert _button(window, 3) is not None


def test_update_reinstalls_into_the_row_destination_without_asking_the_folder(
        window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: a click installs the open component into the recorded project folder."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    board = tmp_path / "board"
    board.mkdir()
    (board / "board.kicad_pro").write_text("{}", encoding="utf-8")
    calls = _capture_installs(monkeypatch)
    recorded = []
    monkeypatch.setattr(gui, "record_kicad_export", lambda **k: recorded.append(k) or True)
    _show_history(window, monkeypatch, [_record(NAME, board)])
    _button(window, 0).click()
    assert calls == [(board, True)]
    assert dialogs["folder"] == []
    assert [(r["component"], r["kind"], r["destination"]) for r in recorded] == [
        (NAME, "project_library", str(board))]


def test_update_of_a_global_row_resolves_the_table_again(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: a global row installs globally into its folder, no folder dialog."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    library = tmp_path / "libs"
    library.mkdir()
    table = tmp_path / "kicad" / "10.0" / "fp-lib-table"
    monkeypatch.setattr(gui, "resolve_global_fp_lib_table", lambda cli: SimpleNamespace(
        path=table, version="10.0", version_source="kicad-cli"))
    # The common sink is replaced: what reaches it is the contract here.
    calls = []
    monkeypatch.setattr(window, "_install_kicad_library",
                        lambda dest, **k: calls.append((dest, k["project_library"], k["table_path"])))
    _show_history(window, monkeypatch, [_record(NAME, library, kind="global_library")])
    _button(window, 0).click()
    assert calls == [(library, False, table)]
    assert dialogs["folder"] == []


def test_update_writes_nothing_when_the_destination_is_gone(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Negative: a destination folder that no longer exists is reported, never recreated."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    gone = tmp_path / "moved-away"
    calls = _capture_installs(monkeypatch)
    shown = _warnings(monkeypatch)
    _show_history(window, monkeypatch, [_record(NAME, gone)])
    _button(window, 0).click()
    assert calls == []
    assert not gone.exists()
    assert len(shown) == 1 and str(gone) in shown[0]


def test_update_goes_through_the_gate_of_step_3(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Negative: files not matching the parameters refuse the update with the gate's reason."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    board = tmp_path / "board"
    board.mkdir()
    calls = _capture_installs(monkeypatch)
    _show_history(window, monkeypatch, [_record(NAME, board)])
    window._fp_file_stale = True
    window._refresh_output_actions()
    reason = window._kicad_command_block_reason()
    assert reason
    shown = _warnings(monkeypatch)
    _button(window, 0).click()
    assert calls == []
    assert shown == [reason]


def test_update_follows_the_open_component(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: renaming the open component moves the enabled button to its rows.
    Negative: a click on a row whose state is stale installs nothing."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    board = tmp_path / "board"
    board.mkdir()
    calls = _capture_installs(monkeypatch)
    _show_history(window, monkeypatch, [_record(NAME, board), _record("OTHER", board)])
    assert _button(window, 0).isEnabled() and not _button(window, 1).isEnabled()
    monkeypatch.setattr(window, "_component_name", lambda: "OTHER")
    # Defence in depth: the handler checks the component itself. The other
    # component is made installable, so only that check can stop the click
    # (review 2026-12-08, M1: without it the missing files refused first).
    monkeypatch.setattr(window, "_kicad_output_complete", lambda: True)
    monkeypatch.setattr(window, "_refuse_kicad_command", lambda: False)
    told = []
    monkeypatch.setattr(QMessageBox, "information",
                        lambda parent, title, text, *a, **k: told.append(text))
    window._update_from_export_history(_record(NAME, board))
    assert calls == []
    assert len(told) == 1 and NAME in told[0]
    window._refresh_export_update_buttons()
    assert not _button(window, 0).isEnabled() and _button(window, 1).isEnabled()


def test_update_keeps_the_questions_of_step_3(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Negative: a folder that is not a KiCad project is asked about, and «No» installs nothing.
    Positive: «Yes» to the same question installs."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    plain = tmp_path / "not-a-project"
    plain.mkdir()
    calls = _capture_installs(monkeypatch)
    monkeypatch.setattr(gui, "record_kicad_export", lambda **k: True)
    _show_history(window, monkeypatch, [_record(NAME, plain)])
    asked = []
    answer = [QMessageBox.StandardButton.No]
    monkeypatch.setattr(QMessageBox, "question",
                        lambda parent, title, text, *a, **k: asked.append(title) or answer[0])
    _button(window, 0).click()
    assert asked == ["Cartella di progetto non riconosciuta"] and calls == []
    answer[0] = QMessageBox.StandardButton.Yes
    # The table was not rebuilt (nothing installed): the same button again.
    _button(window, 0).click()
    assert calls == [(plain, True)]


def test_update_button_is_translated_and_rebuilt_on_a_language_change(window, monkeypatch, tmp_path, dialogs):  # noqa: F811
    """@brief Positive: English text after the switch. Negative: Italian before it."""
    _ready(window, monkeypatch, tmp_path, with_body=False)
    _show_history(window, monkeypatch, [_record(NAME, tmp_path / "board")])
    assert _button(window, 0).text() == "Aggiorna"
    _set_language(window, "en")
    assert _button(window, 0).text() == "Update"
    assert _button(window, 0).isEnabled()
    assert window.kicad_export_table.horizontalHeaderItem(ACTION).text() == "Action"
