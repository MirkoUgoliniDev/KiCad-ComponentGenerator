"""@brief «Strumenti» menu: the six entries removed on 25/09, back in one place (user, 2026-09-26)."""
from PyQt6.QtWidgets import QMessageBox

from tests.test_photo_inventory_gui import fill_required_metadata, gui

KICAD_ACTIONS = ("action_test_kicad", "action_export", "action_install_global")


def _write_outputs(window, *, step):  # noqa: F811
    name = window._component_name()
    footprint = window._project_dir() / f"{name}.pretty" / f"{name}.kicad_mod"
    footprint.parent.mkdir(parents=True, exist_ok=True)
    footprint.write_text("(footprint)", encoding="utf-8")
    if step:
        model = window._project_dir() / f"{name}.3dshapes" / f"{name}.step"
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_text("ISO-10303-21;", encoding="utf-8")
    window._refresh_output_actions()


def test_the_menu_bar_order_and_the_tools_entries(window):  # noqa: F811
    titles = [action.text() for action in window.menuBar().actions()]
    # CONTRACT CHANGED 2026-11-19 (item 20): «Modifica» (Edit) joins the bar
    # in its usual place, right after File; the other menus keep their order.
    assert titles == ["File", "Modifica", "Configurazione", "Strumenti", "?"]
    texts = [a.text() for a in window.menu_tools.actions() if not a.isSeparator()]
    # CONTRACT CHANGED 2026-11-15: one name for the preview command, the KiCad
    # tab's «Apri in KiCad» (review of the guided tab), no longer «Prova in KiCad...».
    assert texts == ["Apri cartella componente", "Apri in KiCad...",
                     "Installa nel progetto KiCad...", "Installa come libreria globale...",
                     "Apri cartella progetto tool", "Apri config.json",
                     # Recorded answers of the analysis questions (2026-11-04, H7)
                     # and the partial re-reads (M16), visible with RereadWorker.
                     "Dimentica le risposte", "Rileggi solo le quote del corpo",
                     "Rileggi solo le posizioni dei pad",
                     # The registry number of the analysis log back to the
                     # prompt text (2026-11-12).
                     "Prompt inviati...",
                     # CONTRACT CHANGED 2026-11-16 (user decision, R10-1): the
                     # stored «not measurable» model verdicts forgotten on request.
                     "Riprova i modelli KiCad non misurabili"]


def test_kicad_entries_are_off_with_the_reason_until_the_footprint_exists(window):  # noqa: F811
    window._refresh_output_actions()
    for attr in KICAD_ACTIONS + ("action_open_output",):
        action = getattr(window, attr)
        assert not action.isEnabled() and action.toolTip().startswith("Genera prima")
    # CONTRACT CHANGED 2026-11-12 (user decision A: delivery without STEP): the footprint alone switches the
    # KiCad entries on (the STEP only adds the 3D model). The install entries
    # also need the required metadata (CONTRACT CHANGED 2026-10-15), filled here
    # so this test keeps checking the file gate.
    fill_required_metadata(window)
    _write_outputs(window, step=False)
    assert window.action_open_output.isEnabled()
    assert all(getattr(window, attr).isEnabled() for attr in KICAD_ACTIONS)
    _write_outputs(window, step=True)
    assert all(getattr(window, attr).isEnabled() for attr in KICAD_ACTIONS)


def test_menu_entries_and_kicad_tab_buttons_stay_in_step(window):  # noqa: F811
    """@brief Voce di menu e pulsante della scheda KiCad sono lo stesso comando."""
    pairs = (("action_test_kicad", "btn_test_kicad"), ("action_export", "btn_export"),
             ("action_install_global", "btn_install_global"))
    for step in (False, True):
        if step:
            _write_outputs(window, step=True)
        else:
            window._refresh_output_actions()
        for action, button in pairs:
            assert getattr(window, action).isEnabled() == getattr(window, button).isEnabled()


def test_the_technical_entries_open_their_folder_and_file(window, monkeypatch, tmp_path):  # noqa: F811
    opened = []
    monkeypatch.setattr(gui.webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.setenv("KICADGEN_DATA_DIR", str(tmp_path / "dati"))
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(gui, "config_path", lambda: config)
    window.action_open_tool_dir.trigger()
    window.action_open_config.trigger()
    assert opened == [(tmp_path / "dati").as_uri(), config.as_uri()]


def test_the_tools_menu_follows_the_language(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    combo = window.language_combo
    combo.setCurrentIndex(combo.findData("en"))
    try:
        assert window.menu_tools.title() == "Tools"
        assert window.menu_help.title() == "Help"
        assert window.action_open_config.text() == "Open config.json"
        # CONTRACT CHANGED 2026-11-15: the menu entry is «Apri in KiCad...».
        assert window.action_test_kicad.text() == "Open in KiCad..."
    finally:
        combo.setCurrentIndex(combo.findData("it"))
