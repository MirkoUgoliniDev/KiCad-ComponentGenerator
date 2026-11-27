"""@brief The warning/error mark beside a field and the window it opens (user request, 2026-11-27).

«Dove si verifica un problema o un warning devi mettere di lato a quel campo
il triangolo; se clicchi si apre la modale con la spiegazione» (where a
problem or a warning occurs, put the triangle beside that field; a click
opens the modal window with the explanation). A fix button exists only where
the rule declares a fix whose value is certain.

Each rule has a positive and a negative case that differ for a structural
reason: a finding or none, a declared fix or none, one fix or several.
"""
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPushButton, QScrollArea

from kicadgen.gui import field_finding_mark as marks
from kicadgen.gui import main_window as gui_module
from kicadgen.gui.field_finding_mark import (FieldFinding, FieldFindingMark,
                                             build_field_findings_dialog, show_field_findings,
                                             worst_severity)
from kicadgen.services import klc_checks

RELAY = [{"pin": "1", "function": "coil"}, {"pin": "2", "function": "coil"},
         {"pin": "3", "function": "common"}, {"pin": "4", "function": "no"}]


def _same(text):
    """Identity translation: the texts under test are the Italian sources."""
    return text


def _fix_buttons(dialog):
    """The fix buttons of a findings window, in layout order."""
    return [button for button in dialog.findChildren(QPushButton) if button.property("finding_fix")]


# ── Rules: the declared fix and the findings of a field ─────────────

def test_a_relay_with_another_designator_declares_the_fix_and_its_value():
    """@brief Positive: the fix and its value are attributes of the finding, not words of its text."""
    findings = klc_checks.check_metadata({"reference": "RELE"}, "Fp",
                                         pin_functions=[row["function"] for row in RELAY])
    convention = [finding for finding in findings if finding.code == "reference_convention"]
    assert len(convention) == 1
    assert convention[0].fix == klc_checks.FIX_REFERENCE_CONVENTION
    assert convention[0].fix_value == klc_checks.CONVENTIONAL_REFERENCE_BY_KIND["relay"]
    assert convention[0].fix in klc_checks.FIX_IDS and convention[0].fix in klc_checks.FIELD_VALUE_FIXES


def test_findings_without_a_certain_value_declare_no_fix():
    """@brief Negative: an empty or malformed field has no single right value, so no fix."""
    findings = klc_checks.check_metadata(
        {"reference": "", "description": "", "keywords": "", "datasheet": "", "fp_filters": ""}, "Fp",
        pin_functions=[row["function"] for row in RELAY])
    findings += klc_checks.check_metadata({"reference": "K1"}, "Fp",
                                          pin_functions=[row["function"] for row in RELAY])
    assert {finding.code for finding in findings} >= {"reference_empty", "reference_letters",
                                                      "description_empty", "datasheet_empty"}
    assert all(finding.fix == "" and finding.fix_value == "" for finding in findings)


def test_an_accepted_designator_has_no_finding_to_fix():
    """@brief Negative: the conventional prefix itself yields no convention finding at all."""
    findings = klc_checks.check_metadata({"reference": "K"}, "Fp",
                                         pin_functions=[row["function"] for row in RELAY])
    assert "reference_convention" not in {finding.code for finding in findings}


def test_field_finding_list_groups_by_field_with_errors_first():
    """@brief The findings of one field come whole, the error before the warning."""
    F = klc_checks.Finding
    warning = F("datasheet_blanks", "warning", "spaces")
    error = F("datasheet_empty", "error", "empty")
    other = F("fp_filters_empty", "warning", "no filter")
    grouped = klc_checks.field_finding_list([warning, error, other, F("pin_grid", "error", "grid")])
    assert grouped == {"datasheet": [error, warning], "fp_filters": [other]}


# ── The mark ────────────────────────────────────────────────────────

def test_the_mark_is_hidden_without_findings_and_keeps_its_place(qapp):
    """@brief Negative: no finding, no mark; the reserved place does not move the field."""
    mark = FieldFindingMark(_same)
    try:
        assert mark.isHidden() and mark.severity() == "" and mark.findings() == ()
        assert mark.sizePolicy().retainSizeWhenHidden()
        assert not FieldFindingMark(_same, reserve=False).sizePolicy().retainSizeWhenHidden()
    finally:
        mark.deleteLater()


def test_the_mark_shows_the_worst_severity_names_the_field_and_hides_again(qapp):
    """@brief Positive: an error outranks a warning; clearing the findings hides the mark."""
    mark = FieldFindingMark(_same)
    try:
        mark.set_findings("Descrizione", [FieldFinding("warning", "Primo"), FieldFinding("error", "Secondo")])
        assert not mark.isHidden() and mark.severity() == "error"
        assert mark.accessibleName() == "Errore: Descrizione"
        assert "Primo" in mark.toolTip() and "Secondo" in mark.toolTip()
        assert not mark.icon().isNull()
        mark.set_findings("Descrizione", [FieldFinding("warning", "Primo")])
        assert mark.severity() == "warning" and mark.accessibleName() == "Avviso: Descrizione"
        mark.set_findings("Descrizione", [])
        assert mark.isHidden() and mark.toolTip() == "" and mark.accessibleName() == ""
    finally:
        mark.deleteLater()


def test_the_two_severities_have_two_icon_files_that_exist():
    """@brief The pair is told apart by shape: two different files, both shipped."""
    from pathlib import Path
    assets = Path(marks.__file__).parent / "assets"
    assert marks.MARK_ICONS["error"] != marks.MARK_ICONS["warning"]
    assert all((assets / name).is_file() for name in marks.MARK_ICONS.values())
    assert worst_severity([]) == ""
    assert worst_severity([FieldFinding("warning", "a")]) == "warning"


# ── The window ──────────────────────────────────────────────────────

def test_the_window_lists_every_finding_with_its_remedy_and_no_fix_button(qapp):
    """@brief Negative: findings without a declared fix get no button; «Chiudi» is the default."""
    dialog = build_field_findings_dialog(None, "Datasheet (URL o file)", [
        FieldFinding("error", "Datasheet vuoto.", "Scrivi un URL oppure ~."),
        FieldFinding("warning", "Contiene spazi.")], _same)
    try:
        assert dialog.isModal()
        assert dialog.findChild(QLabel, "fieldFindingsField").text() == "Datasheet (URL o file)"
        assert [label.text() for label in dialog.findChildren(QLabel, "findingSeverity")] == [
            "⛔ Errore", "⚠ Avviso"]
        assert [label.text() for label in dialog.findChildren(QLabel, "findingMessage")] == [
            "Datasheet vuoto.", "Contiene spazi."]
        # One remedy heading only: the second finding has no hint.
        assert len(dialog.findChildren(QLabel, "findingRemedyTitle")) == 1
        assert _fix_buttons(dialog) == []
        close = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
        assert close.text() == "Chiudi" and close.isDefault()
    finally:
        dialog.deleteLater()


def test_a_single_declared_fix_is_accented_and_says_what_it_writes(qapp):
    """@brief Positive: one certain fix -> one accented button, next to the sentence that explains it.

    CONTRACT CHANGED 2026-11-27 (review, L1): the lone fix was the default
    button, so Enter on a window opened to read an explanation changed the
    field. «Chiudi» (close) is now the default and focused button in every case.
    """
    fixable = FieldFinding("warning", "Designatore «RELE».", "Usa K.", "«Correggi» scrive «K».", "token")
    dialog = build_field_findings_dialog(None, "Designatore di riferimento", [fixable], _same)
    try:
        buttons = _fix_buttons(dialog)
        assert len(buttons) == 1 and buttons[0].text() == "Correggi"
        assert buttons[0].objectName() == "primary"
        assert not buttons[0].isDefault() and not buttons[0].autoDefault()
        close = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
        assert close.isDefault()
        assert dialog.findChild(QLabel, "findingFixText").text() == "«Correggi» scrive «K»."
        assert dialog.chosen_fix is None
        buttons[0].click()
        assert dialog.chosen_fix is fixable and dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def test_with_two_fixes_enter_applies_none_of_them(qapp):
    """@brief Negative: several fixes -> none is the default, so Enter only closes."""
    first = FieldFinding("warning", "Uno.", "", "Scrive A.", "a")
    second = FieldFinding("warning", "Due.", "", "Scrive B.", "b")
    dialog = build_field_findings_dialog(None, "Campo", [first, second], _same)
    try:
        buttons = _fix_buttons(dialog)
        assert len(buttons) == 2 and not any(button.isDefault() for button in buttons)
        assert all(button.objectName() != "primary" for button in buttons)
        buttons[1].click()
        assert dialog.chosen_fix is second
    finally:
        dialog.deleteLater()


def test_nothing_to_show_opens_no_window(qapp, monkeypatch):
    """@brief Negative: no finding, no window; a closed window returns no fix."""
    opened = []
    monkeypatch.setattr(QDialog, "exec", lambda self: opened.append(self) or 0)
    assert build_field_findings_dialog(None, "Campo", [], _same) is None
    assert show_field_findings(None, "Campo", [], _same) is None
    assert opened == []
    assert show_field_findings(None, "Campo", [FieldFinding("warning", "Testo")], _same) is None
    assert len(opened) == 1


# ── Main window: the metadata fields ────────────────────────────────

def _relay_with(window, reference):
    """Give the window a relay pinout and a typed designator; return the mark of the field."""
    window.pinout = [dict(row) for row in RELAY]
    window.field_reference.setText(reference)
    window._refresh_klc_findings()
    # The fixture's window has no footprint, so «Metadati del componente»
    # (component metadata) and the KiCad tab are disabled, as in the program;
    # these tests are about a project that has one.
    window.group_metadata.setEnabled(True)
    window.tabs.setTabEnabled(gui_module.TAB_KICAD, True)
    window.tabs.widget(gui_module.TAB_KICAD).setEnabled(True)
    assert window.field_reference.isEnabled(), "precondition: the field can be edited"
    return window._field_marks["reference"][0]


def test_without_a_footprint_the_fix_is_refused(window):
    """@brief Negative: a disabled field (no footprint yet) is never written by a fix."""
    window.pinout = [dict(row) for row in RELAY]
    window.field_reference.setText("RELE")
    window._refresh_klc_findings()
    assert not window.field_reference.isEnabled(), "precondition: the fixture has no footprint"
    stale = [finding for finding in window._field_marks["reference"][0].findings() if finding.fixable]
    assert window._apply_klc_fix(stale[0].fix) is False
    assert window.field_reference.text() == "RELE"


def test_every_metadata_field_has_a_mark_between_the_field_and_its_help(window):
    """@brief Structural: one mark per field that can carry a finding, placed before the ⓘ."""
    assert set(window.METADATA_MARKED_FIELDS) == set(klc_checks.METADATA_FIELD_OF_CODE.values())
    for key, field in window._metadata_fields().items():
        mark = window._field_marks[key][0]
        layout = field.parentWidget().layout()
        help_button = window._metadata_help_buttons[key]
        assert layout.indexOf(field) < layout.indexOf(mark) < layout.indexOf(help_button)
        assert mark.sizePolicy().retainSizeWhenHidden()


def test_a_field_with_a_finding_shows_its_mark_and_a_clean_field_does_not(window):
    """@brief Positive and negative on the same field: empty datasheet, then «~»."""
    mark = window._field_marks["datasheet"][0]
    window.field_datasheet.setText("")
    window._refresh_klc_findings()
    assert not mark.isHidden() and mark.severity() == "error"
    assert mark.title() == "Datasheet (URL o file)"
    assert all(finding.hint for finding in mark.findings())
    assert not any(finding.fixable for finding in mark.findings())
    window.field_datasheet.setText("~")
    assert mark.isHidden() and mark.findings() == ()
    # The border and the mark never disagree.
    assert window.field_datasheet.property("klc") == ""


def test_the_click_opens_the_window_with_the_findings_of_that_field(window, monkeypatch):
    """@brief The window is given the field's name and its findings, and the field gets the focus back."""
    from kicadgen.gui import main_window as gui
    mark = _relay_with(window, "RELE")
    seen = []
    monkeypatch.setattr(gui, "show_field_findings",
                        lambda parent, title, findings, translate: seen.append((title, findings)) or None)
    mark.click()
    assert len(seen) == 1 and seen[0][0] == "Designatore di riferimento"
    assert [finding.severity for finding in seen[0][1]] == ["warning"]
    assert window.field_reference.text() == "RELE"


def test_the_fix_writes_the_conventional_prefix_in_the_field_only(window, monkeypatch):
    """@brief Positive: «Correggi» writes «K», the mark disappears, the files are not touched."""
    from kicadgen.gui import main_window as gui
    mark = _relay_with(window, "RELE")
    fixable = [finding for finding in mark.findings() if finding.fixable]
    assert len(fixable) == 1 and "«K»" in fixable[0].fix_text
    written = []
    monkeypatch.setattr(window, "_generate", lambda *args, **kwargs: written.append(args) or True)
    monkeypatch.setattr(gui, "show_field_findings", lambda parent, title, findings, translate: fixable[0])
    assert window._show_field_findings("reference") is True
    assert window.field_reference.text() == "K"
    assert mark.isHidden()
    assert written == []
    # Ctrl+Z brings the typed designator back: the fix is an edit, not a reset.
    window.field_reference.undo()
    assert window.field_reference.text() == "RELE"


def test_a_stale_fix_is_not_applied(window):
    """@brief Negative: the field changed after the finding was made; nothing is written."""
    mark = _relay_with(window, "RELE")
    stale = [finding for finding in mark.findings() if finding.fixable][0].fix
    window.field_reference.setText("KF")
    assert window._apply_klc_fix(stale) is False
    assert window.field_reference.text() == "KF"


def test_the_list_row_of_the_same_finding_offers_the_same_fix(window):
    """@brief One fix, two places: the row of «Controlli KiCad (KLC)» has its «Correggi» too."""
    _relay_with(window, "RELE")
    # Through the rows, not `findChildren`: the buttons of the rows a refresh
    # just replaced are still waiting for their deferred deletion.
    rows = [window.klc_list.itemWidget(window.klc_list.item(index))
            for index in range(window.klc_list.count())]
    buttons = [button for row in rows if row is not None for button in row.findChildren(QPushButton)
               if button.property("klc_fix") == klc_checks.FIX_REFERENCE_CONVENTION]
    assert len(buttons) == 1
    buttons[0].click()
    assert window.field_reference.text() == "K"


def test_the_marks_follow_a_language_switch(window, monkeypatch):
    """@brief Composed texts are written again: name, tooltip and findings in the new language."""
    from kicadgen.gui import main_window as gui
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    mark = _relay_with(window, "RELE")
    italian = mark.findings()[0].message
    italian_fix = mark.findings()[0].fix_text
    combo = window.language_combo
    combo.setCurrentIndex(combo.findData("en"))
    assert mark.accessibleName() == "Warning: Reference designator"
    assert mark.findings()[0].message != italian
    # Re-composed, not merely kept: another sentence, with the same value in it.
    assert mark.findings()[0].fix_text != italian_fix and "«K»" in mark.findings()[0].fix_text
    assert "Click" in mark.toolTip()
    combo.setCurrentIndex(combo.findData("it"))
    assert mark.accessibleName() == "Avviso: Designatore di riferimento"


# ── Main window: the estimated values ───────────────────────────────

def test_an_estimated_value_gets_a_mark_with_a_remedy_and_no_fix(window):
    """@brief Positive and negative: estimated pad diameter marked, read drill not marked."""
    from types import SimpleNamespace
    params = SimpleNamespace(value_sources={"pad_diameter_mm": "estimated", "drill_mm": "document"})
    window._mark_estimated_fields(params)
    pad = window._field_marks["spin_single_tht_pad"][0]
    drill = window._field_marks["spin_single_tht_drill"][0]
    assert not pad.isHidden() and pad.severity() == "warning"
    assert pad.title() == "Diametro piazzola componente THT"
    assert [finding.hint for finding in pad.findings()] == [window.i18n.text(window.ESTIMATE_REMEDY)]
    assert not any(finding.fixable for finding in pad.findings())
    assert drill.isHidden()
    # No reserved place here: a permanent gap would part the field from the next label.
    assert not pad.sizePolicy().retainSizeWhenHidden()
    window._mark_estimated_fields(None)
    assert pad.isHidden()


# ── Review of 2026-11-27: keyboard, dismissal, unused fields, tall windows ──

def test_enter_on_the_window_closes_it_and_never_applies_the_lone_fix(qapp):
    """@brief Negative (L1): real key events -- Return rejects, the fix is not chosen."""
    fixable = FieldFinding("warning", "Designatore «RELE».", "Usa K.", "«Correggi» scrive «K».", "token")
    dialog = build_field_findings_dialog(None, "Designatore di riferimento", [fixable], _same)
    try:
        dialog.show()
        qapp.processEvents()
        close = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
        assert dialog.focusWidget() is close
        QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Return)
        assert dialog.chosen_fix is None and dialog.result() == QDialog.DialogCode.Rejected
    finally:
        dialog.close()
        dialog.deleteLater()


def test_the_mark_opens_with_space_enter_and_return(qapp):
    """@brief Positive (M3): the three keys a user expects; a letter does nothing."""
    mark = FieldFindingMark(_same)
    try:
        mark.set_findings("Campo", [FieldFinding("warning", "Testo")])
        clicks = []
        mark.clicked.connect(lambda _checked=False: clicks.append(1))
        for key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QTest.keyClick(mark, key)
        assert len(clicks) == 3
        QTest.keyClick(mark, Qt.Key.Key_A)
        assert len(clicks) == 3
    finally:
        mark.deleteLater()


def test_a_suppressed_mark_stays_hidden_and_comes_back_with_its_findings(qapp):
    """@brief Positive and negative (M4): suppression hides, lifting it shows the same findings."""
    mark = FieldFindingMark(_same)
    try:
        mark.set_findings("Campo", [FieldFinding("warning", "Testo")])
        mark.set_suppressed(True)
        assert mark.isHidden() and len(mark.findings()) == 1
        mark.set_findings("Campo", [FieldFinding("warning", "Altro")])
        assert mark.isHidden()
        mark.set_suppressed(False)
        assert not mark.isHidden() and mark.findings()[0].message == "Altro"
        # Negative: lifting the suppression never shows a mark without findings.
        mark.set_findings("Campo", [])
        mark.set_suppressed(False)
        assert mark.isHidden()
    finally:
        mark.deleteLater()


def test_many_long_findings_scroll_inside_a_window_that_fits_the_screen(qapp):
    """@brief Positive and negative (L2): a tall content is capped and scrolls, a short one is not."""
    screen = qapp.primaryScreen().availableGeometry().height()
    long_text = "Testo lungo di un rilievo, ripetuto per occupare molte righe. " * 12
    tall = build_field_findings_dialog(
        None, "Campo", [FieldFinding("error", long_text, long_text) for _ in range(8)], _same)
    short = build_field_findings_dialog(None, "Campo", [FieldFinding("warning", "Breve.")], _same)
    try:
        assert tall.height() <= int(screen * marks.DIALOG_SCREEN_SHARE)
        tall.show()
        short.show()
        qapp.processEvents()
        assert tall.findChild(QScrollArea).verticalScrollBar().maximum() > 0
        assert short.findChild(QScrollArea).verticalScrollBar().maximum() == 0
        assert short.height() < tall.height()
    finally:
        for dialog in (tall, short):
            dialog.close()
            dialog.deleteLater()


def test_tab_goes_from_a_field_to_its_mark_and_then_to_the_next_field(window):
    """@brief Positive and negative (M1): the focus chain, not the layout order.

    With a finding the mark is the stop after its field; without one Qt skips
    the hidden mark and Tab reaches the next field directly.
    """
    _relay_with(window, "RELE")
    window.field_meta_description.setText("Relè")
    reference_mark = window._field_marks["reference"][0]
    description_mark = window._field_marks["description"][0]
    assert not reference_mark.isHidden() and description_mark.isHidden()
    assert window.field_reference.nextInFocusChain() is reference_mark
    assert reference_mark.nextInFocusChain() is window.field_meta_description
    # The hidden mark is still next in the chain, and Qt's Tab skips hidden widgets.
    assert window.field_meta_description.nextInFocusChain() is description_mark
    assert description_mark.nextInFocusChain() is window.field_meta_keywords


def test_typing_the_value_dismisses_the_estimate_mark_until_the_next_analysis(window):
    """@brief Positive and negative (M2): the edited field loses its mark, the other keeps it."""
    from types import SimpleNamespace
    params = SimpleNamespace(value_sources={"pad_diameter_mm": "estimated", "drill_mm": "estimated"})
    window._mark_estimated_fields(params)
    pad = window._field_marks["spin_single_tht_pad"][0]
    drill = window._field_marks["spin_single_tht_drill"][0]
    window.spin_single_tht_pad.setValue(window.spin_single_tht_pad.value() + 0.5)
    assert pad.isHidden() and window.spin_single_tht_pad.lineEdit().property("klc") == ""
    assert not drill.isHidden()
    # A language change re-composes the marks: the dismissed one stays away.
    window._remark_estimated_fields()
    assert pad.isHidden() and not drill.isHidden()
    # A new analysis that estimates the value again marks it again.
    window._mark_estimated_fields(params)
    assert not pad.isHidden()


def test_the_board_thickness_mark_follows_the_edit_and_the_reset(window):
    """@brief M2 on the thickness row: «impostato da te» (set by you) and the mark never disagree."""
    from types import SimpleNamespace
    window._mark_estimated_fields(SimpleNamespace(value_sources={"pcb_thickness_mm": "estimated"}))
    mark = window._field_marks["spin_pcb_thickness"][0]
    assert not mark.isHidden()
    window.spin_pcb_thickness.setValue(window.spin_pcb_thickness.value() + 0.3)
    assert window._pcb_thickness_source == "user" and mark.isHidden()
    window._reset_pcb_thickness()
    assert not mark.isHidden()


def test_no_mark_beside_the_pad_fields_while_they_are_not_used(window, monkeypatch):
    """@brief Positive and negative (M4): explicit pads -> marks hidden; grid again -> marks back."""
    from types import SimpleNamespace
    window._mark_estimated_fields(SimpleNamespace(
        value_sources={"pad_diameter_mm": "estimated", "drill_mm": "estimated"}))
    pad = window._field_marks["spin_single_tht_pad"][0]
    monkeypatch.setattr(window, "_explicit_pads_are_footprint", lambda: True)
    window._sync_single_tht_pad_controls()
    assert not window.spin_single_tht_pad.isEnabled() and pad.isHidden()
    assert len(pad.findings()) == 1
    monkeypatch.setattr(window, "_explicit_pads_are_footprint", lambda: False)
    window._sync_single_tht_pad_controls()
    assert not pad.isHidden()


def test_a_fix_the_field_would_refuse_leaves_the_text_untouched(window):
    """@brief Negative (L3): a value the validator or the length limit refuses is never inserted."""
    from dataclasses import replace
    mark = _relay_with(window, "RELE")
    finding = [item for item in mark.findings() if item.fixable][0].fix
    for value in ("K1", "KKKKKKKKKKKK"):
        refused = replace(finding, fix_value=value)
        assert window._apply_field_value_fix(refused) is False
        assert window.field_reference.text() == "RELE"


def test_the_focus_is_shown_on_the_mark_without_a_named_rule_in_the_theme(qapp):
    """@brief The mark styles its own focus; the theme keeps no tool button style by name.

    Negative side kept by tests/test_3d_tab_workflow_icons.py: a named
    QToolButton rule in the theme would let one icon of a bar stand out.
    """
    from kicadgen.gui import theme
    mark = FieldFindingMark(_same)
    try:
        assert ":focus" in mark.styleSheet() and theme.BLUE in mark.styleSheet()
        assert "QToolButton#" not in theme.APP_QSS
    finally:
        mark.deleteLater()
