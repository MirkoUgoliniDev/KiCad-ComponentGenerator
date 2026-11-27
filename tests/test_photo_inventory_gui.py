"""Verifica Qt del confronto e del log; il renderer VTK non e' coinvolto."""
from copy import deepcopy
import gc
import os
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")
from PyQt6.QtCore import Qt, Q_ARG, QMetaObject
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication, QWidget, QDialog, QLabel, QMessageBox, QListWidgetItem
from kicadgen.gui import main_window as gui
from kicadgen.services.datasheet_extractor import ExtractedParams
from kicadgen.services.photo_inventory import draw_inventory
import numpy as np


def tab_outer_layout(window):
    """@brief Layout esterno della scheda Progetto, saltando lo scroll che la contiene."""
    from PyQt6.QtWidgets import QScrollArea
    scroll = window.tabs.widget(0)
    tab = scroll.widget() if isinstance(scroll, QScrollArea) else scroll
    return tab.layout()


def layout_contains(layout, widget):
    """@brief Dice se il widget sta in quel layout, anche annidato in un sotto-layout."""
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item.widget() is widget:
            return True
        if item.layout() is not None and layout_contains(item.layout(), widget):
            return True
    return False


# The `window` fixture, the `PreviewStub` viewer and `shutdown_main_window`
# live in tests/qt_fixtures.py (registered by conftest.py); the names stay
# importable from here for the modules that already do so.
from qt_fixtures import PreviewStub, shutdown_main_window  # noqa: E402,F401 - re-exported


def test_progress_is_visible_on_project_tab_and_literal(window):
    window._on_ai_progress("Crop 1: <b>R1</b> & C1")
    assert "<b>R1</b> & C1" in window.ai_progress_text.toPlainText()
    assert "<b>R1</b> & C1" in window._log_plain_text()
    assert window.analysis_overlay.status.text() == "Crop 1: <b>R1</b> & C1"


def test_extraction_action_stays_in_wizard_footer_below_separate_tools(window, app):
    assert window.group_component_analysis.isAncestorOf(window.combo_component_type)
    assert window.group_component_analysis.isAncestorOf(window.group_ai_tools)
    assert not window.group_component_analysis.isAncestorOf(window.btn_extract_ai)
    assert window.project_wizard.isAncestorOf(window.btn_extract_ai)
    assert not window.group_component_analysis.isAncestorOf(window.docs_list)
    # CONTRACT CHANGED 2026-11-13: one read-only «Modelli AI» line replaces the
    # per-session combo and its picker (user decision).
    assert window.group_ai_tools.isAncestorOf(window.label_ai_models)
    assert not hasattr(window, 'combo_model') and not hasattr(window, 'btn_pick_model')
    assert not hasattr(window, 'combo_vision_model')
    assert not hasattr(window, 'combo_verification_model')
    assert not window.group_ai_tools.isAncestorOf(window.combo_component_type)
    # Dal 2026-09-24 (utente) Log AI e Modifica prompt sono icone nella barra
    # in cima alla scheda, non piu' pulsanti in fondo agli strumenti AI.
    assert not window.group_ai_tools.isAncestorOf(window.btn_ai_log)
    assert not window.group_ai_tools.isAncestorOf(window.btn_component_prompt)
    assert layout_contains(window.project_action_bar, window.btn_component_prompt)
    # Contratto nuovo, chiesto dall'utente («qui c'è troppa confusione con i
    # pulsanti sotto... se questa fase è stata completata, dovrebbe essere
    # possibile poterla sempre editare, inserire un pulsante in basso chiaro»):
    # la revisione fotografica non e' piu' un secondo pulsante fra gli
    # strumenti dell'analisi, dove duplicava il comando della riga in fondo.
    # Resta un comando solo, in fondo alla scheda Progetto: qui si verifica che
    # non sia rimasto fra gli strumenti e che quello in fondo si presenti con
    # un'etichetta leggibile e col tooltip che promette di non generare nulla.
    assert not window.group_ai_tools.isAncestorOf(window.btn_component_review)
    review = window.btn_component_review
    assert window.btn_photo_comparison is review, 'un comando solo, non due widget'
    # Dal 2026-09-24 il comando e' un'icona nella barra in alto (utente):
    # l'originale resta la fonte di nome e tooltip.
    assert layout_contains(window.project_action_bar, window.btn_component_review_top)
    assert review.text().strip()
    assert 'Non avvia la generazione' in review.toolTip()
    # Tolto di proposito il controllo sulla spaziatura della seconda riga di
    # «Strumenti AI» (Log AI e Modifica prompt): quella riga non esiste piu',
    # i due comandi sono saliti nella barra in alto (utente, 2026-09-24).
    assert not window.group_ai_tools.isAncestorOf(window.btn_extract_ai)
    wizard = window.project_wizard
    footer = wizard.layout().itemAt(wizard.layout().count() - 1).layout()
    assert layout_contains(footer, window.btn_extract_ai)
    assert layout_contains(footer, wizard.back)
    assert all(not scroll.isAncestorOf(window.btn_extract_ai) for scroll in wizard.scrolls)
    window.show()
    wizard.set_page(0)
    app.processEvents()
    assert not window.btn_extract_ai.isVisible()
    assert wizard.next.isVisible()
    wizard.set_page(1)
    app.processEvents()
    assert window.btn_extract_ai.isVisible()
    assert not wizard.next.isVisible()
    action_rect = window.btn_extract_ai.geometry()
    assert action_rect.top() >= wizard.stack.geometry().bottom()
    assert abs(action_rect.center().y() - wizard.back.geometry().center().y()) <= 1
    assert not window.btn_extract_ai.icon().isNull()
    assert window.btn_extract_ai.minimumHeight() >= 44
    window._on_extract_finished()
    assert window.btn_extract_ai.text() == "Estrai parametri con AI"


@pytest.mark.parametrize("outcome", ["finished", "error", "done"])
def test_analysis_overlay_closes_on_all_worker_outcomes(window, monkeypatch, outcome):
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    window._analysis_tabs_enabled = window.tabs.isEnabled()
    window.tabs.setEnabled(False)
    window.analysis_overlay.start()
    assert window.analysis_overlay.timer.isActive()
    if outcome == "error":
        window._on_extract_error("Errore simulato")
    elif outcome == "done":
        params = ExtractedParams(name="", description="", tags="", confidence="low", notes="",
                                 layout="castellated", castellated_sides=[])
        window._on_extracted(params)
    else:
        window._on_extract_finished()
    assert window.analysis_overlay.isHidden()
    assert not window.analysis_overlay.timer.isActive()
    assert window.tabs.isEnabled()
    window._on_extract_finished()
    assert window.btn_extract_ai.isEnabled()


def test_startup_size_fits_available_screen(window):
    available = window.screen().availableGeometry()
    assert window.width() == min(1390, max(1, available.width() - 40))
    assert window.height() == min(1050, max(1, available.height() - 40))


def test_startup_dependency_warning_is_localized_and_shown_once(
        window, monkeypatch, tmp_path):
    """@brief Explain missing applications without blocking application startup."""
    from kicadgen.services.system_dependencies import ExternalApplications

    kicad = tmp_path / "kicad-cli.exe"
    kicad.write_bytes(b"")
    monkeypatch.setattr(
        gui, "detect_external_applications",
        lambda: ExternalApplications(str(kicad), None),
    )
    captured = []

    def capture(message):
        captured.append((
            message.windowTitle(), message.text(), message.informativeText(),
            tuple(button.text() for button in message.buttons()),
        ))
        return 0

    monkeypatch.setattr(QMessageBox, "exec", capture)
    window.i18n.set_language("fr")

    assert window._warn_missing_external_applications()
    assert not window._warn_missing_external_applications()
    assert len(captured) == 1
    title, heading, explanation, buttons = captured[0]
    assert title == "Applications requises"
    assert heading == "Non détectées : FreeCAD"
    assert "KiCad détecté" in explanation
    assert "FreeCAD non détecté" in explanation
    assert "Continuer" in buttons


def test_startup_dependency_warning_is_skipped_when_both_are_found(
        window, monkeypatch, tmp_path):
    """@brief Keep startup silent when both applications are installed."""
    from kicadgen.services.system_dependencies import ExternalApplications

    kicad = tmp_path / "kicad-cli.exe"
    freecad = tmp_path / "freecadcmd.exe"
    kicad.write_bytes(b"")
    freecad.write_bytes(b"")
    monkeypatch.setattr(
        gui, "detect_external_applications",
        lambda: ExternalApplications(str(kicad), str(freecad)),
    )
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda message: shown.append(message))

    assert not window._warn_missing_external_applications()
    assert not shown


@pytest.mark.parametrize("accept", [True, False])
def test_generation_options_save_or_cancel(window, monkeypatch, accept):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QDialogButtonBox
    saved = []
    window._config["include_nc_pins"] = True
    monkeypatch.setattr(gui, "save_config", lambda data: saved.append(dict(data)))
    observed = []
    def edit():
        dialog = window.findChild(gui.GenerationOptionsDialog)
        observed.append(dialog.isVisible() and dialog.isModal())
        assert dialog.include_nc_checkbox.isChecked()
        dialog.include_nc_checkbox.setChecked(False)
        assert not hasattr(dialog, "advanced_user_checkbox")
        role = (QDialogButtonBox.StandardButton.Save if accept
                else QDialogButtonBox.StandardButton.Cancel)
        dialog.buttons.button(role).click()
    QTimer.singleShot(0, edit)
    window.action_generation_options.trigger()
    assert observed == [True]
    assert window._config["include_nc_pins"] is (not accept)
    assert len(saved) == int(accept)
    # Nessuna scelta di modalita': salvare non fa ricomparire tab di parametri.
    assert window.tabs.count() == 6  # Progetto, Anteprima, Simbolo, 3D, KiCad, Esportazioni (bde5837)


def test_output_actions_require_current_footprint(window, tmp_path, monkeypatch):
    # Contratto aggiornato (utente, 2026-09-25): le voci equivalenti del menu
    # File sono state tolte; restano i pulsanti, che il cancello deve seguire.
    footprint_controls = (window.btn_open_output,)
    complete_controls = (
        window.btn_test_kicad, window.btn_export, window.btn_install_global,
    )
    controls = footprint_controls + complete_controls
    # Contratto aggiornato di proposito (utente, 2026-09-24): la scheda KiCad
    # si apre solo a progetto completato (footprint + STEP), quindi Qt spegne
    # anche i pulsanti che contiene. Qui si verifica lo stato PROPRIO di ogni
    # comando (`isEnabledTo` la pagina della scheda); la scheda ha il suo.
    page = window.tabs.widget(window.KICAD_TAB_INDEX)

    class _Own:
        def __init__(self, control):
            self.control = control

        def isEnabled(self):
            if isinstance(self.control, QWidget) and page.isAncestorOf(self.control):
                return self.control.isEnabledTo(page)
            return self.control.isEnabled()

    footprint_controls = tuple(_Own(c) for c in footprint_controls)
    complete_controls = tuple(_Own(c) for c in complete_controls)
    controls = footprint_controls + complete_controls
    tab_open = lambda: window.tabs.isTabEnabled(window.KICAD_TAB_INDEX)  # noqa: E731
    assert all(not control.isEnabled() for control in controls)
    # CONTRACT CHANGED 2026-10-15: installation also needs the required
    # metadata (user); filled here so this test keeps checking the FILE gate.
    # The metadata gate has its own tests in test_required_metadata.py.
    fill_required_metadata(window)
    window._docs_dir().mkdir(parents=True, exist_ok=True)
    window._refresh_output_actions()
    assert all(not control.isEnabled() for control in controls)
    name = window._component_name()
    footprint = window._project_dir() / f"{name}.pretty" / f"{name}.kicad_mod"
    footprint.parent.mkdir()
    footprint.write_text("(footprint test)", encoding="utf-8")
    monkeypatch.setattr(window, "_draw_preview", lambda: None)
    monkeypatch.setattr(window, "_draw_preview_3d", lambda: None)
    window._on_generated(str(footprint))
    assert all(control.isEnabled() for control in footprint_controls)
    # CONTRACT CHANGED 2026-11-12 (user decision A: delivery without STEP): the footprint alone enables the
    # KiCad commands too; the STEP only adds the 3D model.
    assert all(control.isEnabled() for control in complete_controls)
    assert tab_open()
    step = window._project_dir() / f"{name}.3dshapes" / f"{name}.step"
    step.parent.mkdir()
    step.write_bytes(b"STEP")
    window._refresh_output_actions()
    assert all(control.isEnabled() for control in controls)
    assert tab_open()
    window.field_name.setText("AltroComponente")
    assert all(not control.isEnabled() for control in controls)
    assert not tab_open()
    window.field_name.setText(name)
    assert all(control.isEnabled() for control in controls)
    window.field_library_root.setText(str(tmp_path / "altro"))
    assert all(not control.isEnabled() for control in controls)


def test_kicad_tab_is_visible(window):
    """@brief Keep the final review workflow available."""
    assert window.tabs.count() == 6  # Progetto, Anteprima, Simbolo, 3D, KiCad, Esportazioni (bde5837)
    assert window.tabs.isTabVisible(gui.TAB_KICAD)
    assert window.tabs.tabText(gui.TAB_KICAD) == "KiCad"
    assert window.tabs.widget(gui.TAB_KICAD).isAncestorOf(window.btn_test_kicad)


def test_kicad_workflow_errors_follow_selected_language(window):
    """@brief Translate structured service failures before displaying them."""
    from kicadgen.services.kicad_library import KiCadLibraryError

    window.i18n.set_language("fr")
    error = KiCadLibraryError(
        "STEP model not found: C:/Demo.step",
        code="step_missing", path="C:/Demo.step",
    )
    assert window._kicad_error_text(error) == (
        "Modèle STEP introuvable : C:/Demo.step")


def test_output_handlers_do_not_open_or_export_without_footprint(window, monkeypatch):
    calls = []
    monkeypatch.setattr(gui.webbrowser, "open", lambda *args: calls.append(args))
    monkeypatch.setattr(gui.QFileDialog, "getExistingDirectory", lambda *args: calls.append(args))
    # Contratto aggiornato di proposito (audit 2026-09-25): senza file il
    # comando non fa nulla MA dice che cosa manca, invece di tacere.
    warnings = []
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *args: warnings.append(args))
    window._open_project_dir()
    window._install_project_library()
    assert calls == []
    assert len(warnings) == 1


def _write_complete_kicad_output(window):
    """@brief Create the minimal footprint/STEP pair required by KiCad actions."""
    name = window._component_name()
    footprint = window._project_dir() / f"{name}.pretty" / f"{name}.kicad_mod"
    step = window._project_dir() / f"{name}.3dshapes" / f"{name}.step"
    footprint.parent.mkdir(parents=True, exist_ok=True)
    step.parent.mkdir(parents=True, exist_ok=True)
    # Pads and an attribute: a footprint without pads is a KLC ERROR and
    # the installation would ask for a confirmation (2026-10-10).
    # CONTRACT CHANGED 2026-10-15 (audit H1): the preview and installations
    # are refused while the .kicad_mod pads differ from those the fields
    # generate, so the hand-written footprint carries exactly those pads.
    footprint.write_text(minimal_aligned_footprint(window, name), encoding="utf-8")
    # A complete STEP: the KiCad tab refuses one without the ISO trailer.
    step.write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")
    # CONTRACT CHANGED 2026-10-15: the installation is refused while a
    # required metadata field is empty (user); a complete output now includes
    # them, the designator being covered by its proposal.
    fill_required_metadata(window)
    window._refresh_output_actions()
    return footprint, step


def minimal_aligned_footprint(window, name):
    """@brief A minimal .kicad_mod whose pads are those the window's fields generate now.

    @param window The main window (its fields decide the pads).
    @param name Footprint name written in the file.
    @return File text: header, attribute matching the pad types, the pads.
    @note Stands for «a footprint generated from the current parameters»
        without the rest of a generated file, so tests about other gates
        (metadata, KLC, files present) are not blocked by the file/parameter
        alignment check (audit 2026-10-15, H1).
    """
    from dataclasses import replace
    _params, host = window._footprint_inputs_now()
    # The pads never depend on the name; the file may be written before the
    # name field is set, and the generators refuse an empty name.
    pads = window._build_footprint(replace(host, name=name)).pads
    attr = "through_hole" if any(p.pad_type == "thru_hole" for p in pads) else "smd"
    body = "".join("\t" + pad.to_sexpr().render(1).strip() + "\n" for pad in pads)
    return (f'(footprint "{name}"\n\t(version 20260206)\n'
            f'\t(generator "test")\n\t(layer "F.Cu")\n\t(attr {attr})\n{body})\n')


def fill_required_metadata(window):
    """@brief Fill description, keywords and datasheet: the required metadata
    the designator proposal does not cover (user, 2026-10-15), and record
    them as written into the files, as the generation of the footprint the
    test writes by hand would (review pass 2, M1: installation also waits
    for the metadata to be applied to the files)."""
    window.field_description.setText("Modulo di prova")
    window.field_tags.setText("prova modulo")
    window.field_datasheet.setText("https://example.org/ds.pdf")
    window._note_metadata_written(window._metadata_snapshot())


def test_kicad_tab_opens_isolated_preview(window, tmp_path, monkeypatch):
    """@brief Test in KiCad creates a preview without touching a library table."""
    from kicadgen.services.system_dependencies import ExternalApplications

    _write_complete_kicad_output(window)
    pcbnew = tmp_path / "pcbnew.exe"
    pcbnew.touch()
    monkeypatch.setattr(
        gui, "detect_external_applications",
        lambda: ExternalApplications(None, None, str(pcbnew)),
    )
    launched = []
    # CONTRACT CHANGED 2026-11-13 (point 8): «Prova in KiCad» opens the preview
    # through `launch_preview_editors` (board and schematic) and renders a 3D
    # image off the GUI thread; both are faked here, the contract on the board
    # and on the untouched library table is unchanged.
    from kicadgen.services.kicad_library import PreviewLaunch

    def fake_launch(preview, executable, *a, **k):
        launched.append((Path(executable), Path(preview.board_path)))
        return PreviewLaunch(((Path(executable), Path(preview.board_path)),), "eeschema_missing")
    monkeypatch.setattr(gui, "launch_preview_editors", fake_launch)
    monkeypatch.setattr(window, "_start_preview_render", lambda *a, **k: None)
    window._test_in_kicad()
    assert launched and launched[0][0] == pcbnew
    assert launched[0][1].is_file()
    assert ".kicad-preview" in launched[0][1].parts
    assert not (window._project_dir() / "fp-lib-table").exists()


def test_kicad_tab_installs_portable_project_library(window, tmp_path, monkeypatch):
    """@brief Project installation creates both libraries and fp-lib-table."""
    _write_complete_kicad_output(window)
    project = tmp_path / "DestinationProject"
    project.mkdir()
    (project / "DestinationProject.kicad_pro").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        gui.QFileDialog, "getExistingDirectory", lambda *args: str(project))
    window._install_project_library()
    name = window._component_name()
    installed = project / "KiCadGen.pretty" / f"{name}.kicad_mod"
    assert installed.is_file()
    assert f'${{KIPRJMOD}}/KiCadGen.3dshapes/{name}.step' in installed.read_text(
        encoding="utf-8")
    assert (project / "KiCadGen.3dshapes" / f"{name}.step").is_file()
    assert '(name "KiCadGen")' in (project / "fp-lib-table").read_text(
        encoding="utf-8")


def test_switching_layout_does_not_change_the_parameters(window):
    """@brief I parametri non dipendono dalla disposizione attiva.

    Positivo: passando da modulo castellated a matrice e ritorno, quote e
    descrizione restano quelle scritte. (Prima lo garantivano i sotto-tab del
    tab Footprint 2D, tolto il 2026-09-26.)
    """
    window.group_castellated.setChecked(True)
    window.field_cast_body_length.setValue(42.8)
    window.field_pitch.setValue(2.0)
    window.field_description.setText("Descrizione conservata")
    window.group_castellated.setChecked(False)
    assert not window._is_castellated()
    window.group_castellated.setChecked(True)
    assert window.field_cast_body_length.value() == 42.8
    assert window.field_pitch.value() == 2.0
    assert window.field_description.text() == "Descrizione conservata"


def test_the_component_type_decides_the_layout(window):
    """@brief Positivo e negativo: la tipologia castellated accende la disposizione, l'uscita la spegne."""
    assert not window._is_castellated()
    combo = window.combo_component_type
    combo.setCurrentIndex(combo.findData("aggregate_castellated"))
    assert window._is_castellated()
    assert len(window._sides) == 2, "i due lati opposti predefiniti"
    window.group_castellated.setChecked(False)
    assert not window._is_castellated()


def test_saved_castellated_type_restores_the_layout(window, monkeypatch):
    monkeypatch.setattr(gui, "load_config", lambda: {
        "component_type": "aggregate_castellated", "system_prompt": ""})
    restored = gui.MainWindow()
    try:
        assert restored._is_castellated()
    finally:
        restored.close()


def test_project_no_longer_has_bottom_ai_help(window):
    assert not any(label.text().startswith("Spunta uno o piu' file in lista")
                   for label in window.findChildren(QLabel))


@pytest.mark.parametrize("action", ["Salva", "Annulla", "escape", "close"])
def test_component_prompt_modal_save_and_cancel(window, action):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QPushButton
    dialog = window.component_prompt_dialog
    field = window.field_component_prompt
    field.setPlainText("Originale\nNota personale")
    assert field.parentWidget() is dialog
    assert not dialog.isVisible()
    assert dialog.isModal()
    observed = []
    def edit_and_finish():
        observed.append(dialog.isVisible())
        field.setPlainText("Modificato <testo>")
        if action == "escape":
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
        elif action == "close":
            dialog.close()
        else:
            next(button for button in dialog.findChildren(QPushButton)
                 if button.text() == action).click()
    QTimer.singleShot(0, edit_and_finish)
    window.btn_component_prompt.click()
    assert observed == [True]
    expected = "Modificato <testo>" if action == "Salva" else "Originale\nNota personale"
    assert field.toPlainText() == expected
    # Reopening keeps the committed value, even after a previous rejection.
    QTimer.singleShot(0, dialog.reject)
    window.btn_component_prompt.click()
    assert field.toPlainText() == expected


def test_project_info_is_only_in_modal(window):
    from PyQt6.QtCore import QTimer
    dialog = window.project_info_dialog
    assert not dialog.isVisible()
    notes = [label for label in dialog.findChildren(QLabel)
             if "Il nome del componente" in label.text()]
    assert len(notes) == 1
    assert dialog.isModal()
    observed = []
    def close():
        observed.append(dialog.isVisible())
        dialog.accept()
    QTimer.singleShot(0, close)
    window.btn_project_info.click()
    assert observed == [True]
    assert not dialog.isVisible()



def test_ai_log_modal_preserves_history_and_receives_live_updates(window):
    from PyQt6.QtCore import QTimer
    dialog = window.ai_log_dialog
    # The log lives in the splitter's actions panel, inside this modal.
    assert dialog.isAncestorOf(window.ai_progress_text)
    assert window.ai_progress_text.isReadOnly()
    assert not dialog.isVisible()
    assert dialog.isModal()
    window._on_ai_progress("Prima dell'apertura")
    observed = []
    def update_and_close():
        observed.append(dialog.isVisible())
        window._on_ai_progress("Durante: <b>testo letterale</b>")
        dialog.accept()
    QTimer.singleShot(0, update_and_close)
    window.btn_ai_log.click()
    assert observed == [True]
    window._on_ai_progress("Dopo la chiusura")
    QTimer.singleShot(0, dialog.reject)
    window.btn_ai_log.click()
    text = window.ai_progress_text.toPlainText()
    assert "Prima dell'apertura" in text
    assert "Durante: <b>testo letterale</b>" in text
    assert "Dopo la chiusura" in text


def test_copy_ai_panels_copies_all_plain_text_without_modifying_logs(window, monkeypatch):
    from unittest.mock import Mock
    clipboard = Mock()
    monkeypatch.setattr(QApplication, 'clipboard', lambda: clipboard)
    assert not window.btn_copy_ai_log.isEnabled()
    assert not window.btn_copy_ai_elements.isEnabled()
    window._copy_ai_output()
    clipboard.setText.assert_not_called()
    window._on_ai_progress('Analisi: <b>testo</b> & quote')
    window._on_ai_progress('#1 Ingombro: 2 mm')
    window._on_ai_progress('#2 Componente: 3 mm')
    assert window.btn_copy_ai_log.isEnabled() and window.btn_copy_ai_elements.isEnabled()
    assert not window.btn_copy_ai_log.icon().isNull()
    assert not window.btn_copy_ai_elements.icon().isNull()
    window.ai_elements_list.setCurrentRow(0)  # Copy all rows, not just the selection.
    actions = window.ai_progress_text.toPlainText()
    window.btn_copy_ai_log.click()
    clipboard.setText.assert_called_with(actions)
    window.btn_copy_ai_elements.click()
    clipboard.setText.assert_called_with('#1 Ingombro: 2 mm\n#2 Componente: 3 mm')
    assert window.ai_progress_text.toPlainText() == actions
    assert window.ai_elements_list.count() == 2
    window.ai_progress_text.clear()
    window.ai_elements_list.clear()
    assert not window.btn_copy_ai_log.isEnabled()
    assert not window.btn_copy_ai_elements.isEnabled()


def test_3d_viewport_is_not_inside_scrolling_or_split_panels(window):
    """@brief L'anteprima 3D occupa la scheda: il pannello delle impostazioni e' stato tolto."""
    from PyQt6.QtWidgets import QScrollArea, QSplitter
    parent = window.preview_3d.parentWidget()
    while parent is not None:
        assert not isinstance(parent, (QScrollArea, QSplitter))
        parent = parent.parentWidget()


def test_3d_actions_are_in_the_top_bar_outside_scroll_and_splitter(window):
    """Contratto aggiornato di proposito (scelta dell'utente, 2026-09-23, nota 6):
    la barra delle azioni e' l'unica barra di icone in CIMA alla scheda, allineata
    a sinistra con gli strumenti di vista (non piu' una riga centrata in fondo).
    Resta il contratto di fondo: fuori da scorrimento e splitter, sopra l'anteprima."""
    from PyQt6.QtWidgets import QScrollArea, QSplitter
    bar = window.model_3d_action_bar
    assert bar.isAncestorOf(window.btn_regen_3d)
    layout = bar.layout()
    # The view tools come first, all of them before the divider; their order
    # among themselves follows the tab chrome shared by the three tabs (item 6
    # of 2026-11-18), so no single button is pinned in position 0.
    widgets = [layout.itemAt(i).widget() for i in range(layout.count())]
    divider = widgets.index(window.toolbar_3d_divider)
    view_tools = (window.chk_ortho_3d, window.btn_show_all_3d, window.chk_footprint_overlay_3d,
                  window.chk_pin_numbers, window.chk_measure_3d)
    assert widgets[0] in view_tools
    assert all(widgets.index(tool) < divider for tool in view_tools)
    assert widgets.index(window.btn_regen_3d) > divider
    assert any(layout.itemAt(i).spacerItem() is not None for i in range(layout.count()))
    parent = bar.parentWidget()
    while parent is not None:
        assert not isinstance(parent, (QScrollArea, QSplitter))
        parent = parent.parentWidget()
    container_layout = bar.parentWidget().layout()
    assert container_layout.itemAt(0).widget() is bar
    assert container_layout.itemAt(1).widget().isAncestorOf(window.preview_3d)


def test_comparison_button_opens_valid_image_and_resets_on_next_result(window,monkeypatch):
    png = draw_inventory(np.full((80,160,3),40,np.uint8), [])
    params = ExtractedParams(name="",description="",tags="",confidence="medium",notes="",
                             layout="castellated",castellated_sides=[],photo_overlay_png=png,
                             photo_source="top.png")
    window._on_extracted(params)
    assert window.btn_photo_comparison.isEnabled()
    def inspect(dialog):
        assert "top.png" in dialog.windowTitle()
        assert any(not label.pixmap().isNull() for label in dialog.findChildren(QLabel))
        return 0
    monkeypatch.setattr(QDialog,"exec",inspect)
    window.btn_photo_comparison.click()
    params.photo_overlay_png = None
    window._on_extracted(params)
    assert not window.btn_photo_comparison.isEnabled()


@pytest.fixture
def raw_params():
    params = ExtractedParams(
        name="", description="", tags="", confidence="medium", notes="",
        layout="castellated", castellated_sides=[], body_length_mm=40, body_width_mm=20,
        rows=2, cols=4, pitch_mm=2.54, row_spacing_mm=2.54,
        pad_diameter_mm=1.7, drill_mm=1.0,
        photo_source="raw-top.png", components_3d=[
            dict(name="U1", kind="ic", x_mm=-4, y_mm=2, length_mm=6, width_mm=2,
                 height_mm=1.5, rotation_deg=90, confidence="low", _uncertain=True,
                 vendor_data={"pins": [1, 2]}, _box=(.2, .3, .5, .6)),
            dict(name="R1", kind="resistor", x_mm=8, y_mm=0, length_mm=2, width_mm=1,
                 height_mm=.5, rotation_deg=0, vendor_data={"pins": [3, 4]}),
        ],
    )
    # Assignment also supports the parent landing the dataclass field separately.
    params.photo_png = draw_inventory(np.full((100, 400, 3), 40, np.uint8), [])
    return params


def test_raw_photo_opens_with_current_table_dimensions_and_cancel_is_unchanged(window, raw_params, monkeypatch):
    window._on_extracted(raw_params)
    window._photo_rows[0]["x_mm"] = -7.5  # correzione gia' fatta sul corpo
    window.field_cast_body_length.setValue(50)
    window._last_mesh_path = Path("previous.preview.json")
    before = window._photo_components_from_table()
    before_status = window.label_3d_status.text()
    assert window._photo_png == raw_params.photo_png
    assert window.btn_photo_comparison.isEnabled()

    def inspect(dialog):
        assert isinstance(dialog, gui.PhotoReviewDialog)
        # HANDOFF 153: nessun nome di file; HANDOFF 162: una finestra, il titolo dice lo stadio.
        assert dialog.windowTitle() == "Revisione componenti — inventario AI"
        assert dialog.photo_transform.body_length_mm == 50
        assert dialog.photo_transform.body_width_mm == 20
        assert dialog.get_components() == before
        assert dialog.get_components()[0]["x_mm"] == -7.5
        assert dialog._items[0].pen().color().name() == "#ffad33"
        dialog.fields["x_mm"].setValue(4)
        dialog.delete_selected()
        dialog.reject()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(gui.PhotoReviewDialog, "exec", inspect)
    window.btn_photo_comparison.click()
    assert window._photo_components_from_table() == before
    assert window._last_mesh_path == Path("previous.preview.json")
    assert window.label_3d_status.text() == before_status


def test_photo_apply_updates_table_metadata_arbitrary_rotation_and_invalidates_mesh(window, raw_params, monkeypatch):
    original = deepcopy(raw_params.components_3d)
    window._on_extracted(raw_params)
    window._last_mesh_path = Path("old.preview.json")
    cleared = []
    monkeypatch.setattr(window.preview_3d, "clear_preview", lambda: cleared.append(True))

    def edit(dialog):
        dialog.fields["x_mm"].setValue(1.234567)
        dialog.fields["rotation_deg"].setValue(37)
        dialog.fields["width_mm"].setValue(.025)
        dialog.component_list.setCurrentRow(1)
        dialog.delete_selected()
        dialog.add_component()
        dialog.text_fields["name"].setText("Manual part")
        dialog.text_fields["kind"].setText("custom-package")
        dialog.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(gui.PhotoReviewDialog, "exec", edit)
    window.btn_photo_comparison.click()
    actual = window._photo_components_from_table()
    assert len(actual) == 2
    assert actual[0]["x_mm"] == pytest.approx(1.234567)
    assert actual[0]["width_mm"] == .025
    assert actual[0]["rotation_deg"] == 37
    assert actual[0]["vendor_data"] == original[0]["vendor_data"]
    assert actual[1]["name"] == "Manual part"
    assert actual[1]["kind"] == "custom-package"
    assert window.castellated_components[0].rotation == 37
    assert window._last_mesh_path is None
    assert cleared == [True]
    assert "da rigenerare" in window.label_3d_status.text()
    assert raw_params.components_3d == original
    actual[0]["vendor_data"]["pins"].append(99)
    assert window._photo_components_from_table()[0]["vendor_data"] == original[0]["vendor_data"]



def test_no_photo_next_extraction_clears_raw_and_disables_editor(window, raw_params):
    window._on_extracted(raw_params)
    raw_params.photo_png = None
    raw_params.photo_overlay_png = None
    raw_params.photo_source = ""
    window._on_extracted(raw_params)
    assert window._photo_png is None
    assert window._photo_overlay_png is None
    assert window._photo_source == ""
    assert not window.btn_photo_comparison.isEnabled()


def test_geometry_changes_refresh_normalized_geometry_cache(window, raw_params):
    window._on_extracted(raw_params)
    window._photo_rows[0].update(x_mm=0, y_mm=0)
    # Local 6 x 2 at 90 degrees has board-aligned span 2 x 6 mm.
    assert window._photo_components_from_table()[0]["_box"] == pytest.approx((.475, .35, .525, .65))


def test_invalid_raw_image_warns_without_modifying_table(window, raw_params, monkeypatch):
    window._on_extracted(raw_params)
    original = window._photo_components_from_table()
    window._photo_png = b"invalid"
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args))
    window.btn_photo_comparison.click()
    assert len(messages) == 1
    assert window._photo_components_from_table() == original


def test_worker_forwards_separate_photo_and_datasheet_models(monkeypatch):
    calls = []
    expected = object()
    def extract(paths, **kwargs):
        calls.append((paths, kwargs))
        return expected
    monkeypatch.setattr(gui, "extract_pin_header_params", extract)
    worker = gui.ExtractWorker([Path("board.png")], model="vendor/datasheet", vision_model="vendor/photo",
                               grounding_prompt="localize", verification_prompt="verify",
                               verification_model="vendor/verifier", terminal_prompt="terminals",
                               crop_prompt="crops", crop_model="vendor/crop-reader")
    spy = QSignalSpy(worker.done)
    worker.run()
    assert spy[0][0] is expected
    assert calls[0][1]["model"] == "vendor/datasheet"
    assert calls[0][1]["vision_model"] == "vendor/photo"
    assert calls[0][1]["grounding_prompt"] == "localize"
    assert calls[0][1]["verification_prompt"] == "verify"
    assert calls[0][1]["verification_model"] == "vendor/verifier"
    assert calls[0][1]["terminal_prompt"] == "terminals"
    assert calls[0][1]["crop_prompt"] == "crops"
    assert calls[0][1]["crop_model"] == "vendor/crop-reader"


def test_settings_preserve_legacy_defaults_but_runtime_uses_one_model(window, monkeypatch):
    """@brief CONTRACT CHANGED 2026-11-12: the window receives the single model and the step table
    only; it saves the model(s) and the CHANGED steps, never a prompt.

    @note Negative: the steps the user did not change stay unsaved (a pad step that
        follows the old «Posizioni pad» default keeps following it).
    """
    window.profile_store.save_defaults({'vision_model': 'vendor/old-photo'})
    saved = []
    shown = window.profile_store.step_models()

    class SettingsStub:
        def __init__(self, *, current_model, parent, current_step_models, **kwargs):
            assert current_model == window.profile_store.defaults()["model"]
            assert current_step_models == shown
            assert parent is window
        def exec(self): return QDialog.DialogCode.Accepted
        # Every modal is released after exec() (`MainWindow._run_modal`,
        # review 2026-10-27 A7): the stub stands in for a QDialog, so it
        # offers the same release call.
        def deleteLater(self): pass
        def pad_model(self): return "vendor/pad-reader"
        def model(self): return "vendor/new-datasheet"
        def vision_model(self): return "vendor/new-photo"
        def verification_model(self): return "vendor/new-verify"
        def step_models(self):
            return dict(shown, pad_positions_prompt="vendor/pad-reader", crop_prompt="vendor/crops")
    monkeypatch.setattr(gui, "LlmSettingsDialog", SettingsStub)
    monkeypatch.setattr(gui, "save_config", lambda config: saved.append(deepcopy(config)))
    before = window.profile_store.defaults()
    window._edit_llm_settings()
    assert saved == []  # No AI profile writes to legacy JSON.
    defaults = window.profile_store.defaults()
    assert defaults["vision_model"] == "vendor/new-photo"
    assert defaults["verification_model"] == "vendor/new-verify"
    # The model window writes no prompt (they are edited in the profile manager only).
    for field in ("grounding_prompt", "verification_prompt", "system_prompt",
                  "system_prompt_single", "numbering_prompt"):
        assert defaults[field] == before[field], field
    assert defaults["model"] == "vendor/new-datasheet"
    # CONTRACT CHANGED 2026-11-12 (review finding B): only the changed steps are
    # saved and the old 'pad_model' field is never written from this window.
    assert defaults["pad_model"] == before["pad_model"]
    assert window.profile_store.step_models_stored() == {
        "pad_positions_prompt": "vendor/pad-reader", "crop_prompt": "vendor/crops"}
    # CONTRACT CHANGED 2026-11-13: no session model replaces the saved one; every
    # stage follows the default just saved, and the «Modelli AI» line shows it.
    assert window._effective_model() == "vendor/new-datasheet"
    assert window._vision_model() == "vendor/new-datasheet"
    assert window._verification_model() == "vendor/new-datasheet"
    assert "vendor/new-datasheet" in window.label_ai_models.text()


def test_the_saved_default_model_drives_all_ai_stages(window):
    """@brief CONTRACT CHANGED 2026-11-13: the per-session picker is gone (user decision).

    Positive: the saved default drives every stage and the «Modelli AI» line.
    Negative: saving another default changes all of them at once (no older
    session choice can keep a stage on the previous model).
    """
    window.profile_store.save_defaults({'model': 'vendor/default'})
    window._refresh_ai_models_line()
    assert window._vision_model() == window._verification_model() == "vendor/default"
    assert window._effective_model() == window._photo_detector_model() == "vendor/default"
    assert "vendor/default" in window.label_ai_models.text()
    window.profile_store.save_defaults({'model': 'vendor/other'})
    window._refresh_ai_models_line()
    assert window._vision_model() == window._photo_detector_model() == "vendor/other"
    assert "vendor/other" in window.label_ai_models.text()
    assert "vendor/default" not in window.label_ai_models.text()


def test_single_default_model_is_used_for_vision(window):
    assert window._vision_model() == window._default_model()
    settings = gui.LlmSettingsDialog("prompt", "vendor/datasheet", window,
                                     current_vision_model=window._vision_model())
    try:
        # One model (2026-10-02): the dialog's photo model is its single model.
        assert settings.vision_model() == settings.model() == "vendor/datasheet"
    finally:
        settings.close()


def test_custom_profile_drives_geometry_family_and_worker_snapshot(window, monkeypatch):
    store = window.profile_store
    key = store.save_type(None, label='Modulo personale', family='aggregate_castellated',
                         instructions='istruzioni specifiche', overrides={
                             'model': 'type/data', 'vision_model': 'type/photo',
                             'verification_model': 'type/verify', 'system_prompt': 'type prompt',
                             'grounding_prompt': 'ground', 'verification_prompt': 'verify',
                             'terminal_prompt': 'terminals', 'crop_prompt': 'crops',
                             'crop_model': 'type/crop-reader', 'image_instructions': 'extra foto'})
    window._reload_profile_types()
    window.field_component_prompt.setPlainText('note libere')
    window.combo_component_type.setCurrentIndex(window.combo_component_type.findData(key))
    assert window.group_castellated.isChecked()
    assert 'istruzioni specifiche' in window.field_component_prompt.toPlainText()
    assert 'note libere' in window.field_component_prompt.toPlainText()
    # One model (2026-10-02): the type's own model is ignored, the global one shows.
    global_model = store.defaults()['model']
    assert global_model in window.label_ai_models.text()
    monkeypatch.setattr(gui.ExtractWorker, 'start', lambda self: None)
    item = QListWidgetItem('board.png')
    item.setCheckState(Qt.CheckState.Checked)
    window.docs_list.addItem(item)
    # Il rilevatore parte forzato su YOLO, che pretende pesi ONNX e runtime
    # installati: senza, l'estrazione si ferma su un avviso e questo test
    # fallirebbe per un motivo che col suo oggetto non c'entra. La scelta
    # predefinita resta verificata in tests/test_photo_detector_ui.py.
    window.combo_photo_detector.setCurrentIndex(
        window.combo_photo_detector.findData('ai'))
    window._extract_with_ai()
    worker = window._extract_worker
    assert (worker.model, worker.vision_model, worker.verification_model) == (
        global_model, global_model, global_model)
    assert worker.system_prompt == 'type prompt'
    assert worker.grounding_prompt.startswith('ground') and 'extra foto' in worker.grounding_prompt
    assert worker.verification_prompt.startswith('verify') and 'extra foto' in worker.verification_prompt
    assert worker.terminal_prompt.startswith('terminals') and 'extra foto' in worker.terminal_prompt
    # The per-body crop prompt never receives the whole-board image
    # instructions (HANDOFF 146 V3).
    assert worker.crop_prompt == 'crops'
    assert worker.crop_model == ''  # Blank: the crops are read with the same single model.
    assert 'istruzioni specifiche' in worker.extra_instructions
    store.save_type(key, label='changed', family='single_smd', overrides={'model': 'next'})
    assert worker.model == global_model  # Running request is isolated from later edits.
    window._on_extract_finished()


def test_no_session_model_mechanism_is_left(window):
    """@brief CONTRACT CHANGED 2026-11-13: the per-session model and vision model are removed.

    Negative: no picker, combo or state of a session model survives, and the
    project state no longer saves a «models» block.
    """
    for name in ("_pick_session_model", "_pick_session_vlm_model", "_on_model_combo_changed",
                 "_session_model", "_vlm_model", "combo_model", "btn_pick_model",
                 "field_vlm_model", "btn_pick_vlm_model"):
        assert not hasattr(window, name), name
    assert "models" not in window._project_state()


def test_removed_type_refresh_preserves_free_notes_and_falls_back(window):
    window.combo_component_type.setCurrentIndex(window.combo_component_type.findData('single_smd'))
    window.field_component_prompt.append('note da conservare')
    window.profile_store.delete_type('single_smd')
    window._reload_profile_types()
    assert window.combo_component_type.currentData() == ''
    assert 'note da conservare' in window.field_component_prompt.toPlainText()
    assert window.combo_component_type.findData('single_smd') == -1


def test_only_defaults_refresh_does_not_replace_session_prompt(window):
    window.combo_component_type.setCurrentIndex(window.combo_component_type.findData('single_smd'))
    window.field_component_prompt.setPlainText('custom edited session instructions')
    window.profile_store.save_defaults({'model': 'new/default'})
    window._reload_profile_types(update_prompt=False)
    assert window.field_component_prompt.toPlainText() == 'custom edited session instructions'
    assert window._effective_model() == 'new/default'


def test_start_extraction_uses_single_model_and_resets_photo_state(window, raw_params, monkeypatch):
    window._on_extracted(raw_params)
    window.profile_store.save_defaults({'vision_model': 'vendor/photo', 'model': 'vendor/datasheet'})
    # Suppress only thread execution: inspect the real constructed worker.
    monkeypatch.setattr(gui.ExtractWorker, "start", lambda self: None)
    row = QListWidgetItem("board.png")
    row.setCheckState(Qt.CheckState.Checked)
    window.docs_list.addItem(row)
    window.combo_photo_detector.setCurrentIndex(
        window.combo_photo_detector.findData('ai'))
    window._extract_with_ai()
    assert window._extract_worker.model == "vendor/datasheet"
    assert window._extract_worker.vision_model == "vendor/datasheet"
    assert window._extract_worker.verification_model == "vendor/datasheet"
    assert window._photo_png is None
    assert window._photo_overlay_png is None
    assert not window.btn_photo_comparison.isEnabled()
    # CONTRACT CHANGED 2026-11-13: «Modello AI unico» renamed «Modello AI predefinito».
    assert "Modello AI predefinito: vendor/datasheet" in window.ai_progress_text.toPlainText()
    assert "modello AI vendor/datasheet" in window._log_plain_text()


@pytest.mark.parametrize("layout", ["castellated", "matrix"])
def test_extraction_discards_previous_mesh(window, raw_params, monkeypatch, tmp_path, layout):
    raw_params.layout = layout
    old_mesh = tmp_path / "old.preview.json"
    old_mesh.touch()
    window._last_mesh_path = old_mesh
    cleared, rendered = [], []
    monkeypatch.setattr(window.preview_3d, "clear_preview", lambda: cleared.append(True))
    monkeypatch.setattr(window.preview_3d, "render_mesh", rendered.append)

    window._on_extracted(raw_params)

    assert window._last_mesh_path is None
    assert cleared
    assert "da rigenerare" in window.label_3d_status.text()
    window._draw_preview_3d()
    window._on_pin_numbers_toggled(True)
    assert rendered == []


@pytest.mark.parametrize("layout", ["castellated", "matrix"])
@pytest.mark.parametrize("regenerate", [False, True], ids=["initial", "regen"])
@pytest.mark.parametrize("change", ["apply", "extraction", "cancel"])
def test_queued_cad_result_respects_photo_revision(
    window, raw_params, monkeypatch, tmp_path, layout, regenerate, change,
):
    raw_params.layout = layout
    raw_params.body_height_mm = 2
    raw_params.castellated_sides = [dict(edge="left", count=4, pitch_mm=2.54, first_pin=1)]
    window._on_extracted(raw_params)
    window.group_3d.setChecked(True)
    monkeypatch.setattr(gui.GenerateWorker, "start", lambda self: None)
    monkeypatch.setattr(gui.Cad3DWorker, "start", lambda self: None)
    rendered = []
    monkeypatch.setattr(window.preview_3d, "render_mesh", rendered.append)
    step = tmp_path / "board.step"
    mesh = tmp_path / "board.preview.json"
    mesh.touch()

    def start():
        if regenerate:
            window._regenerate_3d()
            worker = window._cad3d_worker
        else:
            window._generate()
            worker = window._worker
        assert worker is not None, window._log_plain_text()
        return worker

    worker = start()
    # Deliver real Qt signals only after the user action, without running CAD.
    if not regenerate:
        QMetaObject.invokeMethod(
            worker, "done", Qt.ConnectionType.QueuedConnection,
            Q_ARG(str, str(tmp_path / "board.kicad_mod")),
        )
    QMetaObject.invokeMethod(
        worker, "done" if regenerate else "cad3d_done",
        Qt.ConnectionType.QueuedConnection, Q_ARG(str, str(step)),
    )
    if change == "apply":
        components = window._photo_components_from_table()
        if components:
            components[0]["x_mm"] += 1
        window._apply_photo_review(components)
    elif change == "extraction":
        raw_params.body_width_mm = 25
        window._on_extracted(raw_params)
    else:
        def cancel(dialog):
            dialog.add_component()
            dialog.reject()
            return QDialog.DialogCode.Rejected
        monkeypatch.setattr(gui.PhotoReviewDialog, "exec", cancel)
        window._show_photo_comparison()
    status = window.label_3d_status.text()
    QApplication.processEvents()

    if change == "cancel":
        assert rendered == [mesh]
        assert window._last_mesh_path == mesh
        assert "Modello STEP aggiornato" in window.label_3d_status.text()
    else:
        assert rendered == []
        assert window._last_mesh_path is None
        assert window.label_3d_status.text() == status
        assert "OK (3D)" not in window._log_plain_text()
        # Stale failures/warnings must not overwrite the pending revision either.
        (worker.error if regenerate else worker.cad3d_error).emit("obsolete error")
        worker.warning.emit("obsolete warning")
        assert window.label_3d_status.text() == status
        assert "obsolete" not in window._log_plain_text()

    worker.finished.emit()
    assert window.btn_regen_3d.isEnabled() or not regenerate
    if change != "cancel":
        current_worker = start()
        (current_worker.done if regenerate else current_worker.cad3d_done).emit(str(step))
        assert rendered == [mesh]
        assert window._last_mesh_path == mesh
        assert "Modello STEP aggiornato" in window.label_3d_status.text()
        current_worker.finished.emit()


# ── il nome del componente non lo inventa il programma ───────────────

def test_the_component_name_starts_empty_and_blocks_everything(window):
    """@brief Caso negativo: senza nome non si carica e non si estrae.

    Il nome non e' un'etichetta: e' la cartella dei documenti e il nome con cui
    nascono footprint, simbolo e modello 3D. Un esempio lasciato nel campo
    finiva stampato su tutto il generato senza che nessuno se ne accorgesse
    fino ad aprire KiCad.
    """
    window.field_name.setText("")
    assert window._component_name() == ""
    assert not window.btn_extract_ai.isEnabled()
    assert not window.guided_docs.isEnabled()
    assert not window.docs_list.isEnabled()
    # Nessuna cartella inventata da mostrare.
    assert window.label_project_path.text() == ""
    # Il campo dice cosa manca, invece di lasciare indovinare.
    assert window.field_name.placeholderText()


def test_writing_the_name_unlocks_documents_and_extraction(window):
    """@brief Caso positivo: appena c'e' un nome, si riparte."""
    window.field_name.setText("")
    assert not window.btn_extract_ai.isEnabled()
    window.field_name.setText("ESP32_S3_DevKit")
    assert window.btn_extract_ai.isEnabled()
    assert window.guided_docs.isEnabled() and window.docs_list.isEnabled()
    assert window.label_project_path.text().endswith("ESP32_S3_DevKit")
    # E tornando indietro si richiude.
    window.field_name.setText("   ")
    assert not window.btn_extract_ai.isEnabled()


def test_extraction_refuses_to_start_without_a_name(window, monkeypatch):
    """@brief Il blocco non e' solo nei pulsanti.

    Vale anche per chi arriva da una scorciatoia o da un'automazione: senza
    nome i documenti non hanno una cartella e cio' che verrebbe generato non ha
    un nome da portare.
    """
    started = []
    monkeypatch.setattr(gui.ExtractWorker, "start", lambda self: started.append(self))
    window.field_name.setText("")
    window._extract_with_ai()
    assert not started and window._extract_worker is None


def test_no_folder_appears_before_the_name_is_written(window, tmp_path):
    """@brief Aprire l'applicazione non deve creare cartelle in area di lavoro.

    Il diario del componente scriveva subito, e la cartella se la creava da
    solo con il nome di ripiego: bastava avviare l'applicazione per ritrovarsi
    una cartella che nessuno aveva chiesto, accanto a quelle vere. Le righe
    prodotte prima del nome restano in memoria e finiscono su disco appena il
    nome c'e', senza perdersi.
    """
    root = Path(window.field_library_root.text())
    window.field_name.setText("")
    window._append_log("riga prodotta prima del nome")
    creati = [p.name for p in root.iterdir() if p.is_dir()] if root.exists() else []
    assert not creati, "nessuna cartella deve nascere finche' il componente non ha un nome: %s" % creati

    window.field_name.setText("Componente_con_nome")
    window._append_log("prima riga dopo il nome")
    log = root / "Componente_con_nome" / window.LOG_FILENAME
    assert log.is_file()
    written = log.read_text(encoding="utf-8")
    assert "riga prodotta prima del nome" in written
    assert "prima riga dopo il nome" in written


def test_without_a_name_there_is_no_folder_path_at_all(window):
    """@brief Il nome di ripiego non esiste piu': chiedere la cartella solleva.

    Un ripiego in un percorso non resta un percorso: prima o poi qualcuno ci
    scrive, e in area di lavoro compare una cartella che nessuno ha chiesto.
    Meglio che chi ne ha bisogno prima del tempo se ne accorga qui.
    """
    window.field_name.setText("")
    with pytest.raises(ValueError):
        window._project_dir()
    with pytest.raises(ValueError):
        window._docs_dir()
    # I riepiloghi, che si aggiornano comunque, mostrano un trattino.
    assert window._project_dir_text() == "—"
    # E le viste che girano all'avvio non sollevano.
    window._update_project_path_label()
    window._refresh_docs_list()
    window._refresh_output_actions()


#: Oggetti visti dai test che seguono, non i loro indirizzi: due oggetti con
#: vite disgiunte possono condividere lo stesso puntatore, perche' l'allocatore
#: riusa la memoria appena liberata. Misurato in questo contenitore: 60 cicli
#: crea/distruggi hanno prodotto 39 indirizzi distinti, cioe' il 35% riusati.
#: Confrontare `sip.unwrapinstance` di oggetti che non sono vivi insieme non
#: dimostra quindi nulla, e diventa un falso allarme non appena le prove
#: crescono. Qui gli oggetti restano vivi e si confronta l'identita'.
_SEEN_APPS = []
#: Finestra del test precedente, tenuta viva apposta per il confronto.
_PREVIOUS_WINDOW = None
#: Quante prove hanno davvero campionato: una corsa filtrata (-k, --lf, xdist)
#: ne lascia meno, e senza questo conteggio le asserzioni passerebbero a vuoto.
_WINDOW_SAMPLES = 0


@pytest.mark.parametrize("run", [1, 2])
def test_the_session_never_recreates_the_qapplication(window, run):
    """@brief Una sola QApplication per processo, mentre le finestre si rifanno.

    Positivo: l'oggetto C++ della QApplication e' lo stesso in ogni test. La
    fixture deve tenerne un riferimento di modulo: l'oggetto e' di proprieta'
    di Python e una variabile locale lo farebbe distruggere a fine test.
    Distruggerla invalida in sip tutti i wrapper esistenti mentre i filtri di
    evento Python ne creano di nuovi; la tabella interna di sip viene
    riallocata durante la propria visita e resta un puntatore liberato. Il
    sintomo osservato era un segmentation fault a indice variabile dentro la
    ripassata delle traduzioni di `MainWindow.__init__`, circa una volta su
    due su questo file.

    Negativo (stesso test): la finestra invece cambia a ogni prova, quindi la
    costanza qui sopra e' una garanzia vera e non l'effetto di una fixture che
    non ricostruisce nulla. La finestra precedente viene tenuta viva apposta e
    confrontata per identita': l'indirizzo di un oggetto gia' distrutto puo'
    tornare al successivo, quindi confrontare puntatori non distinguerebbe
    «un'altra finestra» da «la stessa memoria riusata».

    @note Il conteggio dei campioni fa parte del contratto: se la prova gira
        filtrata (`-k`, `--lf`, xdist) le asserzioni sull'unicita' passerebbero
        con un solo campione, cioe' senza aver verificato nulla. Meglio che
        fallisca dicendo che non ha potuto misurare.
    """
    global _PREVIOUS_WINDOW, _WINDOW_SAMPLES
    app = QApplication.instance()
    assert app is not None
    _SEEN_APPS.append(app)
    _WINDOW_SAMPLES += 1
    assert all(seen is app for seen in _SEEN_APPS), "la QApplication non deve essere ricreata"
    assert window is not _PREVIOUS_WINDOW, "ogni test ha la sua finestra"
    _PREVIOUS_WINDOW = window
    assert _WINDOW_SAMPLES == run, (
        f"prova {run} con {_WINDOW_SAMPLES} campioni: le prove precedenti non "
        "sono state eseguite, quindi l'unicita' non e' stata verificata")


def test_every_tab_has_a_line_icon_and_a_title_without_symbols(window):  # noqa: F811
    """@brief Icone a linea al posto delle emoji (utente, 2026-09-24: «stonata con il resto»).

    Positivo: ogni scheda ha un'icona. Negativo: nessun titolo comincia con
    un simbolo o un'emoji, che si sommerebbe all'icona.
    """
    for index in range(window.tabs.count()):
        assert not window.tabs.tabIcon(index).isNull(), index
        title = window.tabs.tabText(index)
        assert title and title[0].isalnum(), title


# ── Rigenerazione automatica dopo «Applica correzioni» (utente, 2026-09-24) ──
# Prima il tab Modello 3D restava nero: l'anteprima vecchia veniva tolta
# (regola 7) e nessuno rigenerava. Ora si rigenera da solo, solo FreeCAD.

@pytest.fixture
def shown_solid(window, raw_params, tmp_path, monkeypatch):
    """Finestra con dati estratti, 3D attivo e un solido sullo schermo."""
    raw_params.body_height_mm = 2
    window._on_extracted(raw_params)
    window.group_3d.setChecked(True)
    mesh = tmp_path / "shown.preview.json"
    mesh.touch()
    window._last_mesh_path = mesh
    calls = []
    monkeypatch.setattr(window, "_regenerate_3d", lambda: calls.append(True))
    return window, calls


def _settle():
    for _ in range(3):
        QApplication.processEvents()


def test_apply_with_a_solid_on_screen_regenerates_by_itself(shown_solid):
    """@brief Positivo: c'era un solido -> dopo l'applica parte la rigenerazione."""
    window, calls = shown_solid
    window._apply_photo_review(window._photo_components_from_table())
    assert window._last_mesh_path is None  # il vecchio non si mostra piu'
    assert calls == []  # parte dopo la chiusura della finestra di revisione
    _settle()
    assert calls == [True]
    assert not window._regen_3d_pending
    assert "rigenerazione automatica" in window._log_plain_text()


def test_apply_without_a_previous_solid_leaves_the_choice_to_the_user(shown_solid):
    """@brief Negativo: nessun solido prima -> niente diventa nero, nessun avvio."""
    window, calls = shown_solid
    window._last_mesh_path = None
    window._apply_photo_review(window._photo_components_from_table())
    _settle()
    assert calls == [] and not window._regen_3d_pending
    assert "Rigenera modello STEP" in window.label_3d_status.text()


def test_apply_during_other_work_waits_for_it_and_runs_once(shown_solid, monkeypatch):
    """@brief Mai due FreeCAD insieme: si aspetta la fine del lavoro in corso."""
    window, calls = shown_solid
    busy = [True]
    monkeypatch.setattr(window, "_background_work_running", lambda: busy[0])
    window._apply_photo_review(window._photo_components_from_table())
    _settle()
    assert calls == [] and window._regen_3d_pending
    busy[0] = False
    window._hide_analysis_overlay()
    _settle()
    window._hide_analysis_overlay()  # una seconda chiusura non la ripete
    _settle()
    assert calls == [True]


def test_a_solid_of_the_current_data_makes_the_pending_request_moot(shown_solid, tmp_path):
    """@brief Negativo: se un'altra generazione ha gia' mostrato i dati nuovi, nulla."""
    window, calls = shown_solid
    window._regen_3d_pending = True
    window._last_mesh_path = tmp_path / "current.preview.json"
    window._run_pending_regen_3d()
    assert calls == [] and not window._regen_3d_pending


def test_a_disabled_3d_model_is_not_regenerated_and_says_why(shown_solid):
    """@brief Negativo: gruppo «Modello 3D» spento -> nessun avvio, motivo nel log."""
    window, calls = shown_solid
    window.group_3d.setChecked(False)
    window._apply_photo_review(window._photo_components_from_table())
    _settle()
    assert calls == [] and not window._regen_3d_pending
    assert "non avviata" in window._log_plain_text()


def test_a_project_change_drops_the_pending_regeneration(shown_solid, monkeypatch):
    """@brief La richiesta del progetto chiuso non tocca quello aperto dopo."""
    window, calls = shown_solid
    monkeypatch.setattr(window, "_background_work_running", lambda: True)
    window._apply_photo_review(window._photo_components_from_table())
    window._reset_project_runtime_state()
    assert not window._regen_3d_pending


def test_the_extract_worker_forwards_a_blank_crop_model_as_is(monkeypatch):
    """Negative: blank means «photo model» downstream; the worker does not decide it."""
    calls = []
    monkeypatch.setattr(gui, "extract_pin_header_params", lambda paths, **kw: calls.append(kw))
    gui.ExtractWorker([Path("board.png")], crop_model="").run()
    gui.ExtractWorker([Path("board.png")]).run()
    assert [c["crop_model"] for c in calls] == ["", None]


@pytest.mark.parametrize('model,crop_model,expected', [
    ('vendor/photo', 'deepseek-api/deepseek-flash', ['deepseek-api/deepseek-flash']),
    ('deepseek-api/deepseek-flash', '', ['deepseek-api/deepseek-flash', 'deepseek-api/deepseek-flash']),
    ('vendor/photo', 'vendor/crop', None),
    ('vendor/photo', None, None),
])
def test_the_relaunch_checks_the_direct_provider_of_the_crop_model_too(monkeypatch, model,
                                                                        crop_model, expected):
    """@brief A DeepSeek crop model needs its key before the relaunch pays; OpenRouter is not re-checked."""
    from kicadgen.services import photo_inventory, providers
    checked = []
    monkeypatch.setattr(providers, 'ensure_providers_ready',
                        lambda models, *a, **k: checked.append(list(models)))
    forwarded = {}

    # Named parameters like the real service: accepted_kwargs forwards crop_model
    # only to a signature that declares it (or **kwargs next to named ones).
    def fake_reconcile(photo, proposals, length, width, model, call, log, cache_dir=None,
                       **kwargs):
        forwarded.update(kwargs)
        return object()
    monkeypatch.setattr(photo_inventory, 'reconcile_saved_proposals', fake_reconcile)
    worker = gui.ReconcileWorker(b"", [], 10, 10, model, None, crop_model=crop_model)
    worker.run()
    assert checked == ([expected] if expected else [])
    assert forwarded['crop_model'] == crop_model
