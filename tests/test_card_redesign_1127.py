"""@brief The work card redesigned (user, 2026-11-27: «è orrendo», and «una modale con un loader» for the report).

Two requests on the same card (`kicadgen/gui/analysis_overlay.py`):

* the finished generation: a warning result (estimated pads) is amber with a
  «⚠» mark instead of the success green, the place to check it is a real
  button («Apri il controllo») instead of «(scheda KiCad, passo 1)» in the
  text, the steps are not numbered, and rows that cannot appear any more give
  their room back;
* the verification report: the same card covers the window while it is made,
  with the worker's real phases as steps, «Interrompi» as a direct stop, and
  the saved files to open from the finished card.

Each rule has a positive case and a negative twin.
"""
import re

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")

from PyQt6.QtTest import QSignalSpy  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.analysis_overlay import AnalysisOverlay  # noqa: E402
from tests.test_main_window_c5_review import _held_card, _package  # noqa: E402
from tests.test_generated_files_alignment import _project, dialogs  # noqa: E402,F401

RESULT = "6 pad con valori stimati, non letti dal disegno: confrontali con il disegno prima dell'uso."


@pytest.fixture
def overlay(qapp):
    """@brief A card on a host widget, released after the test."""
    host = QWidget()
    host.resize(1000, 800)
    card = AnalysisOverlay(host)
    yield card
    card.stop()
    host.deleteLater()
    qapp.processEvents()


def _mark_cell_colour(markup, mark):
    """Colour of the mark cell that holds `mark` (an HTML entity) in the step markup."""
    # The «⚠» sits in a span with its symbol font (review V4); the cell keeps the colour.
    found = re.findall(r"color:(#[0-9a-f]{6}); font-weight:600'>(?:<span [^>]*>)?" + re.escape(mark)
                       + "(?:</span>)?</td>", markup)
    assert len(found) == 1, (mark, found)
    return found[0]


# ── Warning results ──────────────────────────────────────────────────────────

def test_a_warning_result_is_amber_and_marks_its_finished_step(overlay):
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(["Footprint KiCadGen", "Corpo e terminali FreeCAD"])
    overlay.set_step_result(0, RESULT, warning=True)
    overlay.show_completed("Completato: footprint e modello STEP generati.")
    markup = overlay.steps.text()
    assert _mark_cell_colour(markup, "&#9888;") == overlay._STEP_COLORS["warning"]
    # Drawn in a symbol font, so the «⚠» is the mark's amber, not a colour emoji (review V4).
    assert "font-family:'Segoe UI Symbol'" in markup
    # The warning keeps the text's own size: it is what the user must act on (review V7).
    assert f"<span style='color:{overlay._STEP_COLORS['warning']}; font-weight:normal'>6 pad" in markup
    assert overlay.steps_plain_text().splitlines() == [
        "⚠ Footprint KiCadGen", f"    {RESULT}", "✓ Corpo e terminali FreeCAD"]


def test_an_ordinary_result_keeps_the_tick_and_the_quiet_colour(overlay):
    """Negative twin: a count is information, not a warning."""
    overlay.start("Generazione modello STEP")
    overlay.set_steps(["Confronto con i consolidati", "Solido 3D con FreeCAD"])
    overlay.set_step_result(0, "3 trovati · 31 non trovati")
    overlay.show_completed("Completato: modello STEP rigenerato.")
    markup = overlay.steps.text()
    assert "&#9888;" not in markup
    # Information is smaller and quieter; no symbol font without a «⚠».
    assert (f"<span style='font-size:small; color:{overlay._STEP_COLORS['result']}; font-weight:normal'>"
            "3 trovati") in markup
    assert "font-family" not in markup
    assert overlay.steps_plain_text().splitlines()[0] == "✓ Confronto con i consolidati"


def test_a_result_given_again_without_warning_drops_the_amber(overlay):
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(["Footprint KiCadGen"])
    overlay.set_step_result(0, RESULT, warning=True)
    overlay.set_step_result(0, "riscritto")
    overlay.show_completed("Completato.")
    assert overlay.steps_plain_text().splitlines()[0] == "✓ Footprint KiCadGen"


def test_the_steps_carry_no_number(overlay):
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(["Footprint KiCadGen", "Corpo e terminali FreeCAD"])
    overlay.set_current_step(1)
    assert not re.search(r"\d+ ·", overlay.steps.text())
    assert overlay.steps_plain_text().splitlines() == ["✓ Footprint KiCadGen", "● Corpo e terminali FreeCAD"]


# ── Actions of a finished card ───────────────────────────────────────────────

def test_offered_actions_sit_before_chiudi_and_report_their_key(overlay):
    overlay.start("Rapporto di verifica")
    overlay.set_steps(["Composizione del rapporto"])
    overlay.show_completed("Rapporto di verifica salvato.")
    pressed = QSignalSpy(overlay.completed_action)
    overlay.set_completed_actions([("open_report", "Apri il rapporto", ""), ("open_report_folder", "Apri cartella", "")])
    layout = overlay._buttons_layout
    report = overlay.completed_action_button("open_report")
    assert layout.indexOf(report) < layout.indexOf(overlay.completed_action_button("open_report_folder")) \
        < layout.indexOf(overlay.close_button)
    assert report.text() == "Apri il rapporto"
    report.click()
    assert [list(args) for args in pressed] == [["open_report"]]


def test_no_action_without_an_offer_and_none_survives_the_next_operation(overlay):
    """Negative twin: a card offers nothing by itself, and `start` removes what was offered."""
    overlay.start("Generazione modello STEP")
    overlay.set_steps(["Solido 3D con FreeCAD"])
    overlay.show_completed("Completato.")
    assert overlay.completed_action_keys() == []
    overlay.set_completed_actions([("open_kicad_check", "Apri il controllo", "")])
    overlay.start("Analisi AI in corso")
    assert overlay.completed_action_keys() == [] and overlay.completed_action_button("open_kicad_check") is None


def test_the_offered_actions_follow_a_language_change(qapp):
    from kicadgen.services.i18n import I18n
    host = QWidget()
    host.resize(1000, 800)
    i18n = I18n("it")
    card = AnalysisOverlay(host, i18n=i18n)
    try:
        card.start("Rapporto di verifica")
        card.set_steps(["Composizione del rapporto"])
        card.show_completed("Rapporto di verifica salvato.")
        card.set_completed_actions([("open_report", "Apri il rapporto", "Apre il rapporto HTML nel browser.")])
        i18n.set_language("en")
        card.refresh_command_texts()
        button = card.completed_action_button("open_report")
        assert button.text() == "Open the report" and button.toolTip() == "Opens the HTML report in the browser."
        i18n.set_language("it")
        card.refresh_command_texts()
        assert button.text() == "Apri il rapporto"
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


# ── Room of the finished card ────────────────────────────────────────────────

def _retains(widget):
    return widget.sizePolicy().retainSizeWhenHidden()


def test_hidden_rows_keep_their_room_while_work_runs_and_give_it_back_when_finished(overlay):
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(["Footprint KiCadGen", "Corpo e terminali FreeCAD"])
    rows = (overlay.progress_row, overlay.cost, overlay.phases)
    # Running: room kept, so nothing that appears makes the card jump.
    assert all(_retains(row) for row in rows) and _retains(overlay.tool)
    running = overlay.card.minimumHeight()
    overlay.show_completed("Completato.")
    # Finished: nothing can appear any more, the hidden rows give their room back -- the
    # tool header too, now hidden (review V2/V3: it read as work still running).
    assert overlay.tool.isHidden()
    assert not any(_retains(row) for row in rows + (overlay.tool,))
    assert overlay.card.minimumHeight() < running
    # The next operation reserves it again.
    overlay.start("Analisi AI in corso")
    assert all(_retains(row) for row in rows + (overlay.tool,))


# ── The «Apri log AI» button ─────────────────────────────────────────────────

def test_an_operation_without_ai_log_does_not_offer_it(overlay):
    overlay.start("Rapporto di verifica", abortable=True, log=False)
    assert overlay.log_button.isHidden() and not overlay.abort_button.isHidden()
    # Negative twin: the default keeps it.
    overlay.start("Analisi AI in corso")
    assert not overlay.log_button.isHidden()


# ── Generation: estimated pads lead to the check ─────────────────────────────

def _hold_generation_card(window, monkeypatch, estimated):
    """Hold the finished card of a generation that wrote its footprint, with `estimated` pads to check.

    The estimate count is given here: telling estimated pads from read ones has its own
    tests (tests/test_main_window_c5_review.py); the rule under test is what the card does
    with them.
    """
    monkeypatch.setattr(window, "_estimated_pad_count", lambda: estimated)
    overlay = window.analysis_overlay
    overlay.start("Generazione footprint e modello STEP")
    window._show_generation_steps(object(), body=object())
    window._hold_completed_overlay("Completato: footprint generato.", footprint_written=True)
    return overlay


def _real_automatic_check(window, monkeypatch, block=None):
    """Put back the automatic check the window fixture turns off; record the checks it starts."""
    monkeypatch.setattr(gui.MainWindow, "_kicad_check_state", gui.MainWindow._kicad_check_state.real)
    monkeypatch.setattr(gui.MainWindow, "_schedule_kicad_check", gui.MainWindow._schedule_kicad_check.real)
    monkeypatch.setattr(window, "_kicad_block_now", lambda: block)
    started = []
    monkeypatch.setattr(window, "_start_kicad_check", lambda **kw: started.append(kw))
    return started


def _step_lines(overlay):
    """The step lines of the card, without their result lines."""
    return [line for line in overlay.steps_plain_text().splitlines() if not line.startswith(" ")]


def test_estimated_pads_offer_the_check_and_it_starts_the_check(window, monkeypatch, tmp_path, dialogs):
    _project(window, monkeypatch, tmp_path)
    # A real written footprint: the KiCad tab is on by itself, nothing held still.
    assert window.tabs.isTabEnabled(gui.TAB_KICAD)
    started = _real_automatic_check(window, monkeypatch)
    overlay = _hold_generation_card(window, monkeypatch, 2)
    try:
        assert overlay.completed_action_keys() == ["open_kicad_check"]
        assert overlay.completed_action_button("open_kicad_check").text() == "Apri il controllo del componente"
        assert "(scheda KiCad, passo 1)" not in overlay.steps_plain_text()
        assert _step_lines(overlay)[window._generation_step_of["footprint"]].startswith("⚠ ")
        window.tabs.setCurrentIndex(gui.TAB_PROJECT)
        overlay.completed_action_button("open_kicad_check").click()
        assert overlay.isHidden() and window.tabs.currentIndex() == gui.TAB_KICAD
        window._kicad_check_timer.timeout.emit()
        assert len(started) == 1
    finally:
        if not overlay.isHidden():
            overlay._close_completed()


def test_the_check_action_never_bypasses_the_kicad_gate(window, monkeypatch, tmp_path, dialogs):
    """Negative twin: with the KiCad gate closed the tab opens and the check does not start."""
    _project(window, monkeypatch, tmp_path)
    started = _real_automatic_check(window, monkeypatch, block=("footprint_pending_write", "bozza non applicata"))
    overlay = _hold_generation_card(window, monkeypatch, 2)
    window.tabs.setCurrentIndex(gui.TAB_PROJECT)
    overlay.completed_action_button("open_kicad_check").click()
    assert window.tabs.currentIndex() == gui.TAB_KICAD
    window._kicad_check_timer.timeout.emit()
    assert started == []


def test_no_check_button_while_the_kicad_tab_cannot_open(window, monkeypatch):
    """Negative twin (review S1): no footprint on disk, KiCad tab off: the warning stays, without a button
    that would only close the card."""
    assert not window.tabs.isTabEnabled(gui.TAB_KICAD)
    overlay = _hold_generation_card(window, monkeypatch, 2)
    try:
        assert overlay.completed_action_keys() == []
        assert _step_lines(overlay)[window._generation_step_of["footprint"]].startswith("⚠ ")
    finally:
        overlay._close_completed()


def test_the_check_action_closes_the_card_but_never_opens_a_tab_turned_off_since(window, monkeypatch, tmp_path,
                                                                                 dialogs):
    _project(window, monkeypatch, tmp_path)
    overlay = _hold_generation_card(window, monkeypatch, 2)
    window.tabs.setCurrentIndex(gui.TAB_PROJECT)
    window.tabs.setTabEnabled(gui.TAB_KICAD, False)
    overlay.completed_action_button("open_kicad_check").click()
    assert overlay.isHidden() and window.tabs.currentIndex() == gui.TAB_PROJECT


def test_no_check_offered_without_estimated_pads(window, monkeypatch, tmp_path, dialogs):
    """Negative twin: read pads leave nothing to check, so no button and a plain tick."""
    _project(window, monkeypatch, tmp_path)
    overlay = _hold_generation_card(window, monkeypatch, 0)
    try:
        assert overlay.completed_action_keys() == []
        assert _step_lines(overlay)[window._generation_step_of["footprint"]].startswith("✓ ")
    finally:
        overlay._close_completed()


# ── Verification report on the card ──────────────────────────────────────────

class _Signal:
    """A connectable stand-in that records its slots."""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)


class _Worker:
    """Stand-in for `_VerificationReportWorker`: records start and stop."""

    def __init__(self, inputs, targets, *, language="", token=None, **_kw):
        self.done, self.step = _Signal(), _Signal()
        self.token, self.started, self.stopped, self.running = token, False, False, False

    def start(self):
        self.started = self.running = True

    def stop(self):
        self.stopped = True

    def isRunning(self):  # noqa: N802 - Qt name
        return self.running


def _start_report(window, monkeypatch, tmp_path):
    """Start «Rapporto di verifica…» with the gate open and the worker faked; return the worker."""
    monkeypatch.setattr(window, "_verification_report_block", lambda: "")
    monkeypatch.setattr(window, "_ask_verification_report_path", lambda _default: str(tmp_path / "r.html"))
    monkeypatch.setattr(window, "_verification_report_inputs", lambda: {})
    monkeypatch.setattr(gui, "_VerificationReportWorker", _Worker)
    window._export_verification_report()
    return window._report_worker


def test_the_report_runs_on_the_card_with_its_real_phases(window, monkeypatch, tmp_path):
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    try:
        assert worker.started and not overlay.isHidden()
        assert overlay.is_abortable() and overlay.log_button.isHidden()
        assert [line[2:] for line in overlay.steps_plain_text().splitlines()] == [
            window.i18n.text(step) for step in window.REPORT_STEPS]
        window._on_verification_report_step(2, worker.token)
        assert overlay._step_current == 2
        # Negative: a phase of an older report moves nothing.
        window._on_verification_report_step(3, (worker.token[0] - 1, worker.token[1]))
        assert overlay._step_current == 2
    finally:
        overlay.stop()
        window._report_on_card = False
        window._report_worker = None


def test_a_saved_report_holds_the_card_with_its_files_to_open(window, monkeypatch, tmp_path):
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    html = tmp_path / "r.html"
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args))
    opened = []
    monkeypatch.setattr(gui.webbrowser, "open", opened.append)
    try:
        html.write_text("<html></html>", encoding="utf-8")
        worker.running = False
        window._on_verification_report_done(gui._ReportOutcome("ok", (html,)), worker.token)
        assert overlay.is_holding_completed()
        assert overlay.completed_action_keys() == ["open_report", "open_report_folder"]
        assert "salvato" in overlay.status.text() and "⚠" not in overlay.steps_plain_text()
        overlay.completed_action_button("open_report").click()
        overlay.completed_action_button("open_report_folder").click()
        assert opened == [html.as_uri(), tmp_path.as_uri()]
        assert warned == []
    finally:
        overlay._close_completed()


def test_a_report_without_pdf_says_it_on_the_writing_step_without_a_second_window(window, monkeypatch, tmp_path):
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args))
    try:
        worker.running = False
        outcome = gui._ReportOutcome("ok", (tmp_path / "r.json", tmp_path / "r.html"), pdf_error="font missing")
        window._on_verification_report_done(outcome, worker.token)
        lines = overlay.steps_plain_text().splitlines()
        assert lines[-2] == "⚠ " + window.i18n.text(window.REPORT_STEPS[window.REPORT_WRITE_STEP])
        assert "font missing" in lines[-1]
        assert overlay.status.property("outcome") == "partial"
        assert warned == []
    finally:
        overlay._close_completed()


def test_a_report_outcome_without_the_card_keeps_the_message_box(window, monkeypatch, tmp_path):
    """Negative twin: an outcome the card does not show (no card started) warns as before."""
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args))
    window._report_serial = 4
    window._report_on_card = False
    window._on_verification_report_done(
        gui._ReportOutcome("ok", (tmp_path / "r.html",), pdf_error="font missing"), (4, window._project_dir()))
    assert len(warned) == 1 and window.analysis_overlay.isHidden()


def test_stop_on_the_report_card_is_direct_and_the_stopped_report_closes_it(window, monkeypatch, tmp_path):
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args))
    window._request_abort()
    assert worker.stopped and asked == [] and not overlay.is_abortable()
    worker.running = False
    window._on_verification_report_done(gui._ReportOutcome("cancelled"), worker.token)
    assert overlay.isHidden()
    assert "interrotto" in window.label_report_status.text()


def test_a_failed_report_closes_the_card_and_says_why(window, monkeypatch, tmp_path):
    worker = _start_report(window, monkeypatch, tmp_path)
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warned.append(text))
    worker.running = False
    window._on_verification_report_done(gui._ReportOutcome("failed", error="disk full", write_error=True),
                                        worker.token)
    assert window.analysis_overlay.isHidden()
    assert len(warned) == 1 and "disk full" in warned[0]


def test_a_project_switch_takes_the_report_card_away(window, monkeypatch, tmp_path):
    worker = _start_report(window, monkeypatch, tmp_path)
    window._abandon_project_workers()
    assert worker.stopped and window.analysis_overlay.isHidden()
    # Its late outcome (older serial) touches nothing.
    window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), worker.token)
    assert window.analysis_overlay.isHidden()


def test_a_busy_card_is_not_taken_by_the_report(window, monkeypatch, tmp_path):
    """Negative twin: with other work on the card the report runs with the status line only."""
    overlay = window.analysis_overlay
    overlay.start("Generazione modello STEP", abortable=True)
    try:
        worker = _start_report(window, monkeypatch, tmp_path)
        assert worker.started and not window._report_on_card
        assert overlay.title.text() == "Generazione modello STEP"
    finally:
        overlay.stop()
        window._report_worker = None


# ── Findings of the review of 2026-11-27 (M1-M3, L1, L3) ─────────────────────

def test_an_operation_that_takes_the_card_is_never_steered_by_the_report(window, monkeypatch, tmp_path):
    """M1: a paid re-read started from the menus during a report owns the card from then on."""
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args) or QMessageBox.StandardButton.No)

    class _Reread:
        """A paid re-read in flight, as `_ABORTABLE_OPERATIONS` finds it."""
        def isRunning(self):  # noqa: N802 - Qt name
            return True
    monkeypatch.setattr(window, "_reread_worker", _Reread(), raising=False)
    overlay.start("Rilettura parziale dei documenti", abortable=True)
    try:
        # «Interrompi» is the re-read's: its own question is asked (review T5), and the
        # report is not stopped behind the user's back.
        window._request_abort()
        assert len(asked) == 1 and not worker.stopped
        monkeypatch.setattr(window, "_reread_worker", None)
        # The report's phases and outcome do not move or close the re-read's card.
        window._on_verification_report_step(3, worker.token)
        assert overlay._step_current == -1
        worker.running = False
        window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), worker.token)
        assert not overlay.is_holding_completed() and not overlay.isHidden()
        assert overlay.title.text() == "Rilettura parziale dei documenti"
        # A failure off the card says why in its own message box, and leaves the card alone.
        warned = []
        monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warned.append(text))
        window._on_verification_report_done(gui._ReportOutcome("failed", error="x"), worker.token)
        assert not overlay.isHidden() and len(warned) == 1
    finally:
        overlay.stop()


def test_the_report_card_reports_while_it_still_owns_the_card(window, monkeypatch, tmp_path):
    """Negative twin of M1: with no other operation the report's phase moves its own card."""
    worker = _start_report(window, monkeypatch, tmp_path)
    try:
        window._on_verification_report_step(3, worker.token)
        assert window.analysis_overlay._step_current == 3
    finally:
        # The report ends with the test: closing the window would ask about it.
        window._report_worker = None
        window.analysis_overlay.stop()


def test_an_earlier_generation_leaves_nothing_on_the_report_card(window, monkeypatch, tmp_path):
    """M2 and M3: estimated pads and the AI cost of a closed generation card stay off the report card."""
    window.package_geometry = _package(estimated=True)
    generation = _held_card(window)
    generation.set_cost("Costo AI dell'analisi: 0.42 USD")
    generation._close_completed()
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    try:
        assert overlay.cost.isHidden()
        window._on_costs_changed()
        assert overlay.cost.isHidden()
        worker.running = False
        window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), worker.token)
        window._on_costs_changed()
        window.language_combo.setCurrentIndex(window.language_combo.findData("en"))
        assert overlay.completed_action_keys() == ["open_report", "open_report_folder"]
        assert "⚠" not in overlay.steps_plain_text() and overlay.cost.isHidden()
    finally:
        window.language_combo.setCurrentIndex(window.language_combo.findData("it"))
        overlay._close_completed()


def test_a_held_report_card_goes_with_its_project(window, monkeypatch, tmp_path):
    """L1: the finished report card of the closing project does not stay over the next one."""
    worker = _start_report(window, monkeypatch, tmp_path)
    worker.running = False
    window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), worker.token)
    assert window.analysis_overlay.is_holding_completed()
    window._abandon_project_workers()
    assert window.analysis_overlay.isHidden()


def test_a_held_generation_card_is_not_taken_away_by_the_report_cleanup(window):
    """Negative twin of L1: the cleanup closes only a card the report owns."""
    window.package_geometry = _package(estimated=True)
    overlay = _held_card(window)
    try:
        window._abandon_project_workers()
        assert overlay.is_holding_completed()
    finally:
        overlay._close_completed()


def test_the_stopping_line_follows_a_language_change(window, monkeypatch, tmp_path):
    """L3: «Interruzione del rapporto di verifica…» is kept as a source and translated on a switch."""
    _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    try:
        window._request_abort()
        assert overlay.status_plain_text() == "Interruzione del rapporto di verifica…"
        window.language_combo.setCurrentIndex(window.language_combo.findData("en"))
        assert overlay.status_plain_text() == "Stopping the check report…"
    finally:
        # The report ends with the test: closing the window would ask about it.
        window._report_worker = None
        window.language_combo.setCurrentIndex(window.language_combo.findData("it"))
        overlay.stop()


# ── Second review of 2026-11-27: keyboard, finished-card fit, report honesty ─

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QKeyEvent  # noqa: E402
from PyQt6.QtCore import QEvent  # noqa: E402


def _key(widget, key):
    """Send one key press to `widget` as Qt would."""
    widget.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))


def _active(overlay):
    """Show the card's host as the active window: keyboard focus exists only there."""
    host = overlay.parentWidget()
    host.show()
    host.activateWindow()
    QApplication.processEvents()


def test_esc_closes_a_finished_card_and_enter_presses_the_focused_command(overlay):
    _active(overlay)
    overlay.start("Rapporto di verifica")
    overlay.set_steps(["Composizione del rapporto"])
    overlay.show_completed("Rapporto di verifica salvato.")
    pressed = QSignalSpy(overlay.completed_action)
    overlay.set_completed_actions([("open_report", "Apri il rapporto", "")])
    overlay.completed_action_button("open_report").setFocus()
    _key(overlay, Qt.Key.Key_Return)
    assert [list(args) for args in pressed] == [["open_report"]]
    _key(overlay, Qt.Key.Key_Escape)
    assert overlay.isHidden()


def test_esc_does_not_close_a_card_whose_work_runs(overlay):
    """Negative twin: a running card is closed by its work, never by a key."""
    overlay.start("Generazione modello STEP", abortable=True)
    _key(overlay, Qt.Key.Key_Escape)
    assert not overlay.isHidden()


def test_tab_cycles_among_the_card_commands_in_their_visual_order(overlay):
    """Review I2/V6: Tab stays on the card (it reached the KiCad tab's buttons underneath), in row order."""
    _active(overlay)
    overlay.start("Rapporto di verifica")
    overlay.set_steps(["Composizione del rapporto"])
    overlay.show_completed("Rapporto di verifica salvato.")
    overlay.set_completed_actions([("open_report", "Apri il rapporto", ""), ("open_report_folder", "Apri cartella", "")])
    report, folder = (overlay.completed_action_button(key) for key in ("open_report", "open_report_folder"))
    order = [overlay.log_button, report, folder, overlay.close_button]
    assert overlay._card_commands() == order
    # The suggested action is the program's primary button and has the focus.
    assert report.objectName() == "primary" and folder.objectName() != "primary"
    assert report.hasFocus()
    seen = []
    for _ in range(len(order)):
        overlay.focusNextPrevChild(True)
        seen.append(next(button for button in order if button.hasFocus()))
    assert seen == [folder, overlay.close_button, overlay.log_button, report]
    overlay.focusNextPrevChild(False)
    assert overlay.log_button.hasFocus()
    overlay.parentWidget().hide()


def test_offering_the_same_actions_again_keeps_the_buttons(overlay):
    """Review V10: a language change re-offers the actions; the buttons (and their focus) stay."""
    overlay.start("Rapporto di verifica")
    overlay.set_steps(["Composizione del rapporto"])
    overlay.show_completed("Rapporto di verifica salvato.")
    actions = [("open_report", "Apri il rapporto", "")]
    overlay.set_completed_actions(actions)
    before = overlay.completed_action_button("open_report")
    overlay.set_completed_actions(actions)
    assert overlay.completed_action_button("open_report") is before
    # Negative twin: other actions are other buttons.
    overlay.set_completed_actions([("open_report_folder", "Apri cartella", "")])
    assert overlay.completed_action_button("open_report") is None


def test_a_card_without_commands_holds_the_focus_itself(overlay):
    """Review V9: no log, no stop: the card takes the focus, not a hidden button."""
    _active(overlay)
    overlay.start("Rapporto di verifica", abortable=False, log=False)
    assert overlay.hasFocus()
    overlay.start("Rapporto di verifica", abortable=True, log=False)
    assert overlay.abort_button.hasFocus()
    overlay.parentWidget().hide()


def test_each_operation_says_what_its_stop_does(overlay):
    """Review I3: the report's «Interrompi» stops without a question, and its tooltip says so."""
    overlay.start("Rapporto di verifica", abortable=True, log=False, abort_tip="Interrompe senza domande.")
    assert "senza domande" in overlay.abort_button.toolTip()
    overlay.start("Generazione modello STEP", abortable=True)
    assert overlay.abort_button.toolTip().endswith(overlay.ABORT_TIP_DEFAULT)


def test_the_outcome_band_is_only_as_tall_as_the_outcome(overlay):
    """Review V5: three status rows are reserved while work runs; the finished card closes up on its outcome."""
    overlay.start("Generazione modello STEP")
    overlay.set_steps(["Solido 3D con FreeCAD"])
    reserved = overlay.status.minimumHeight()
    overlay.show_completed("Completato.")
    assert overlay.status.minimumHeight() < reserved
    assert overlay.status.minimumHeight() >= overlay.status.fontMetrics().lineSpacing()
    # The size choice still reads the reserved rows.
    assert overlay._status_budget >= reserved


def _full_finished_card(host_height):
    """A finished generation card with steps, a warning, per-model and cached cost lines on a host of that height."""
    host = QWidget()
    host.resize(1000, host_height)
    card = AnalysisOverlay(host)
    card.start("Generazione footprint e modello STEP")
    card.set_steps(["Footprint 2D (KiCadGen)", "Confronto con i consolidati", "Modelli dalla libreria KiCad",
                    "Solido 3D con FreeCAD"])
    card.set_cost("Costo dell'analisi: 0,0421 USD in 7 chiamate")
    card.set_cost_models(["openai/gpt-5.6-sol: 0,0300 USD (3 chiamate)", "anthropic/claude-5.5: 0,0100 USD",
                          "deepseek-chat: 0,0021 USD (2 chiamate)"])
    card.set_cost_cached(["google/gemini-3: 4 letture dalla cache (gratis)", "openai/gpt-5.6-mini: 2 letture"])
    card.show_completed("Footprint generato; modello STEP rinviato: mancano le quote del corpo "
                        "(lunghezza, larghezza, altezza, distanza dal piano).", partial=True)
    card.set_step_result(0, RESULT, warning=True)
    return host, card


def test_a_finished_card_folds_its_cost_detail_to_stay_inside_a_low_window(qapp):
    """Review V1: on a low window «Chiudi» stays on screen; the detail moves into the cost line's tooltip.

    The window is sized from the card's own measures: too low for the full card, high enough
    once the two detail rows are folded -- not a height chosen on one font.
    """
    host, card = _full_finished_card(1400)
    full = card.card.minimumHeight()
    detail = card.cost_models.sizeHint().height() + card.cost_cached.sizeHint().height()
    margin = 1400 - card._available_card_height()
    card.stop()
    host.deleteLater()
    host, card = _full_finished_card(full - detail // 2 + margin)
    try:
        assert card.cost_models.isHidden() and card.cost_cached.isHidden()
        assert "openai/gpt-5.6-sol" in card.cost.toolTip() and "google/gemini-3" in card.cost.toolTip()
        assert card.card.minimumHeight() <= card._available_card_height()
        # The next operation gets its rows back.
        card.start("Analisi AI in corso")
        assert not card.cost_models.isHidden() and not card.cost_cached.isHidden()
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_a_finished_card_keeps_its_cost_detail_when_the_window_has_room(qapp):
    """Negative twin: a window tall enough folds nothing."""
    host, card = _full_finished_card(1400)
    try:
        assert not card.cost_models.isHidden() and not card.cost_cached.isHidden()
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_a_result_announced_with_its_step_does_not_grow_the_running_card(overlay):
    """Review V8: the line of a result announced by `set_steps` is reserved from the start."""
    labels = ["Footprint 2D (KiCadGen)", "Confronto con i consolidati", "Solido 3D con FreeCAD"]
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(labels, results=[1])
    before = overlay.card.minimumHeight()
    overlay.set_current_step(1)
    overlay.set_step_result(1, "3 trovati · 31 non trovati · 12 da verificare")
    assert overlay.card.minimumHeight() == before
    # Negative twin: a result nobody announced does take its line when it arrives.
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(labels)
    before = overlay.card.minimumHeight()
    overlay.set_current_step(1)
    overlay.set_step_result(1, "3 trovati · 31 non trovati · 12 da verificare")
    assert overlay.card.minimumHeight() > before


def test_a_skipped_step_keeps_its_reason_readable(overlay):
    """Review V11: the struck name is dim, its reason in the readable result colour."""
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(["Footprint 2D (KiCadGen)", "Solido 3D con FreeCAD"], {1: "FreeCAD non installato"})
    assert f"<span style='color:{overlay._STEP_COLORS['result']}'>(FreeCAD non installato)</span>" \
        in overlay.steps.text()


# ── Report: phases, pictures, status line, second report, window close ───────

def _run_report_worker(monkeypatch, *, cancel_after=None, notes=()):
    """Run the real report worker synchronously with its services faked; return (phases announced, outcome, write_phase)."""
    from kicadgen.services import verification_report as vr
    phases, seen, written = [], [], []
    worker = gui._VerificationReportWorker({"files": {}, "file_bytes": {}}, {})

    def announced(index, _token):
        phases.append(index)
        if cancel_after is not None and index == cancel_after:
            worker.stop()
    monkeypatch.setattr(vr, "detect_tool_versions", lambda **_kw: None)
    monkeypatch.setattr(vr, "export_svg_images", lambda *_a, **_kw: vr.ImageExport({}, tuple(notes)))
    monkeypatch.setattr(vr, "build_report", lambda **_kw: "report")

    def write(*_a, **_kw):
        written.append(phases[-1])
        return vr.ReportWriteOutcome(written=(), pdf_error="", stale=())
    monkeypatch.setattr(vr, "write_report_files", write)
    worker.step.connect(announced)
    worker.done.connect(lambda outcome, _token: seen.append(outcome))
    try:
        worker.run()
    finally:
        worker._release()
    return phases, seen[0], written


def test_the_worker_announces_every_phase_of_the_one_table_in_order(qapp, monkeypatch):
    """Review T1: the worker's phases, the card's steps and the writing step come from `REPORT_PHASES`."""
    phases, outcome, written = _run_report_worker(monkeypatch)
    assert phases == list(range(len(gui.REPORT_PHASES)))
    assert gui.MainWindow.REPORT_STEPS == tuple(label for _key, label in gui.REPORT_PHASES)
    # The files are written while the card shows the writing step.
    assert written == [gui.MainWindow.REPORT_WRITE_STEP] and outcome.kind == "ok"


def test_a_report_stopped_after_the_pictures_announces_nothing_more(qapp, monkeypatch):
    """Negative twin: a stop during a phase ends the run there; no later phase is announced."""
    phases, outcome, written = _run_report_worker(monkeypatch, cancel_after=gui.report_phase("images"))
    assert phases == [gui.report_phase("read"), gui.report_phase("images")]
    assert outcome.kind == "cancelled" and written == []


def test_pictures_not_made_are_said_on_their_step(window, monkeypatch, tmp_path):
    """Review X2: without KiCad the report is saved without pictures; their step is amber, not a green tick."""
    from kicadgen.services import verification_report as vr
    _phases, outcome, _written = _run_report_worker(monkeypatch, notes=(vr.ReportNote(vr.NOTE_KICAD_MISSING),))
    assert outcome.image_notes == (vr.ReportNote(vr.NOTE_KICAD_MISSING),)
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    try:
        worker.running = False
        window._on_verification_report_done(
            gui._ReportOutcome("ok", (tmp_path / "r.html",), image_notes=outcome.image_notes), worker.token)
        lines = _step_lines(overlay)
        assert lines[window.REPORT_IMAGES_STEP].startswith("⚠ ")
        assert "KiCad non trovato" in overlay.steps_plain_text()
        assert overlay.status.property("outcome") == "partial"
    finally:
        overlay._close_completed()


def test_pictures_made_keep_their_tick(window, monkeypatch, tmp_path):
    """Negative twin: no note, every phase ticked and a plain «salvato»."""
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    try:
        worker.running = False
        window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), worker.token)
        assert all(line.startswith("✓ ") for line in _step_lines(overlay))
        assert overlay.status.property("outcome") == "done"
    finally:
        overlay._close_completed()


def test_the_kicad_tab_line_keeps_saying_the_pdf_is_missing(window, monkeypatch, tmp_path):
    """Review K6: the card closes; the KiCad tab's line still says the PDF was not made."""
    worker = _start_report(window, monkeypatch, tmp_path)
    worker.running = False
    window._on_verification_report_done(
        gui._ReportOutcome("ok", (tmp_path / "r.html",), pdf_error="font missing"), worker.token)
    window.analysis_overlay._close_completed()
    assert "senza PDF" in window.label_report_status.text()
    # Negative twin: with the PDF made, the plain line.
    worker = _start_report(window, monkeypatch, tmp_path)
    worker.running = False
    window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), worker.token)
    window.analysis_overlay._close_completed()
    assert "salvato" in window.label_report_status.text() and "senza PDF" not in window.label_report_status.text()


def test_a_report_without_its_html_offers_only_the_folder(window, monkeypatch, tmp_path):
    """Review T6, negative twin of «Apri il rapporto»: no HTML written, no button to open it."""
    worker = _start_report(window, monkeypatch, tmp_path)
    try:
        worker.running = False
        window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.json",)), worker.token)
        assert window.analysis_overlay.completed_action_keys() == ["open_report_folder"]
    finally:
        window.analysis_overlay._close_completed()


def test_phases_announced_after_the_stop_do_not_move_the_card(window, monkeypatch, tmp_path):
    """Review I3: after «Interrompi» the card says it is stopping, and a queued phase does not tick on."""
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    try:
        # The report card's stop says what it does, without a question -- read while the
        # button is shown (review R2-5: read after the stop, the button was hidden and the
        # check could not fail).
        assert window.i18n.text(window.REPORT_STOP_DETAIL) in overlay.abort_button.toolTip()
        assert overlay.ABORT_TIP_DEFAULT not in overlay.abort_button.toolTip()
        window._on_verification_report_step(1, worker.token)
        window._request_abort()
        window._on_verification_report_step(3, worker.token)
        assert overlay._step_current == 1
    finally:
        worker.running = False
        window._report_worker = None
        overlay.stop()


def test_a_second_report_closes_the_finished_card_of_the_first_and_takes_it(window, monkeypatch, tmp_path):
    """Review I2: the first report's held card is closed through «Chiudi», and the second report owns the card."""
    first = _start_report(window, monkeypatch, tmp_path)
    first.running = False
    window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), first.token)
    assert window.analysis_overlay.is_holding_completed()
    second = _start_report(window, monkeypatch, tmp_path)
    try:
        assert window._report_on_card and window._report_owns_card()
        assert not window.analysis_overlay.is_holding_completed()
        window._abandon_project_workers()
        assert window.analysis_overlay.isHidden()
    finally:
        second.running = False
        window._report_worker = None


def test_a_project_switch_closes_a_held_generation_card(window, monkeypatch, tmp_path):
    """Review I1: the finished generation card of the closing project does not stay over the next one."""
    window.field_library_root.setText(str(tmp_path))
    (tmp_path / "Uno").mkdir()
    window._switch_project("Uno", window._general_project_state)
    window.package_geometry = _package(estimated=True)
    overlay = _held_card(window)
    assert overlay.is_holding_completed()
    (tmp_path / "Due").mkdir()
    window._switch_project("Due", window._general_project_state)
    assert overlay.isHidden() and overlay.completed_action_keys() == []
    # A language change does not bring the closing project's card or estimated pads back.
    window.language_combo.setCurrentIndex(window.language_combo.findData("en"))
    try:
        assert overlay.isHidden() and not overlay.is_holding_completed()
        assert window._held_card_estimated_pads == 0
    finally:
        window.language_combo.setCurrentIndex(window.language_combo.findData("it"))


def test_a_held_card_without_a_project_switch_waits_for_chiudi(window):
    """Negative twin: without a project switch the held card waits for «Chiudi»."""
    window.package_geometry = _package(estimated=True)
    overlay = _held_card(window)
    try:
        window._refresh_verification_report_action()
        assert overlay.is_holding_completed()
    finally:
        overlay._close_completed()


def test_closing_the_window_over_a_running_report_asks_first(window, monkeypatch, tmp_path):
    """Review I4: «No» keeps the window and the report; «Sì» stops the report and closes."""
    from PyQt6.QtGui import QCloseEvent
    worker = _start_report(window, monkeypatch, tmp_path)
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args) or next(answers))
    monkeypatch.setattr(window, "_can_leave_project", lambda: True)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted() and not worker.stopped and len(asked) == 1

    # «Sì»: the report is stopped once the close is accepted, before the window is wound
    # down (the wind-down itself is stopped here: the fixture owns the window).
    class _WoundDown(Exception):
        pass

    def wind_down():
        raise _WoundDown()
    flush = window._flush_footprint_checkpoint
    monkeypatch.setattr(window, "_flush_footprint_checkpoint", wind_down)
    try:
        with pytest.raises(_WoundDown):
            window.closeEvent(QCloseEvent())
    finally:
        # The fixture closes the window at teardown: its wind-down must run then.
        monkeypatch.setattr(window, "_flush_footprint_checkpoint", flush)
    assert worker.stopped and len(asked) == 2
    worker.running = False
    window._report_worker = None
    window.analysis_overlay.stop()


def test_a_refused_close_never_stops_the_report(window, monkeypatch, tmp_path):
    """Negative twin: «Sì», but the project cannot be left: the report goes on."""
    from PyQt6.QtGui import QCloseEvent
    worker = _start_report(window, monkeypatch, tmp_path)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(window, "_can_leave_project", lambda: False)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted() and not worker.stopped
    worker.running = False
    window._report_worker = None
    window.analysis_overlay.stop()


# ── Third round of 2026-11-27: scroll instead of squeeze, late rows, fonts, honesty ─

def test_a_card_taller_than_the_window_scrolls_and_is_never_squeezed(qapp):
    """Review N1/N4: below its layout's minimum the card's lines overlapped; now it keeps its size and scrolls."""
    host, card = _full_finished_card(1400)
    try:
        needed = card.card.minimumHeight()
    finally:
        card.stop()
        host.deleteLater()
    host, card = _full_finished_card(needed // 2)
    try:
        host.show()
        QApplication.processEvents()
        assert card.card.minimumHeight() >= card.card.layout().minimumSize().height()
        assert card.scroll.verticalScrollBar().maximum() > 0
        # Tab brings the command it focuses into view.
        card.focusNextPrevChild(True)
        focused = QApplication.focusWidget()
        assert focused in card._card_commands()
        assert not focused.visibleRegion().isEmpty()
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_a_card_that_fits_does_not_scroll(qapp):
    """Negative twin: a window with room shows no scroll bar."""
    host, card = _full_finished_card(1400)
    try:
        host.show()
        QApplication.processEvents()
        assert card.scroll.verticalScrollBar().maximum() == 0
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_a_late_cost_on_a_folded_card_is_fitted_again(qapp):
    """Review N2/N3: a cost written after the fold folds again, with the tooltip of the CURRENT texts."""
    host, card = _full_finished_card(1400)
    full = card.card.minimumHeight()
    detail = card.cost_models.sizeHint().height() + card.cost_cached.sizeHint().height()
    margin = 1400 - card._available_card_height()
    card.stop()
    host.deleteLater()
    host, card = _full_finished_card(full - detail // 2 + margin)
    try:
        assert card.cost_models.isHidden() or card.cost_cached.isHidden()
        card.set_cost("Costo dell'analisi: 0,0500 USD in 8 chiamate")
        card.set_cost_models(["openai/gpt-5.6-sol: 0,0400 USD (4 chiamate)", "deepseek-chat: 0,0100 USD"])
        # Still fitted: what is folded stays folded, and the tooltip says the new total.
        assert card.card.minimumHeight() <= card._available_card_height()
        assert card.cost.toolTip().startswith("Costo dell'analisi: 0,0500 USD in 8 chiamate")
        assert "0,0421" not in card.cost.toolTip()
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_an_operation_without_tool_bar_or_cost_reserves_none_of_their_rows(overlay):
    """Review N4: the report's card had empty bands for rows it never shows."""
    overlay.start("Rapporto di verifica", abortable=True, log=False, reserve_rows=False)
    assert not any(row.sizePolicy().retainSizeWhenHidden() for row in (overlay.tool, overlay.progress_row,
                                                                       overlay.cost))
    # Negative twin: an operation that may show them reserves them while it runs.
    overlay.start("Generazione modello STEP", abortable=True)
    assert all(row.sizePolicy().retainSizeWhenHidden() for row in (overlay.tool, overlay.progress_row,
                                                                   overlay.cost))


def test_an_announced_result_is_reserved_at_the_size_of_a_warning(overlay):
    """Review N5: a warning (full size) arriving on an announced step does not grow the running card."""
    labels = ["Footprint 2D (KiCadGen)", "Confronto con i consolidati", "Solido 3D con FreeCAD"]
    overlay.start("Generazione footprint e modello STEP")
    overlay.set_steps(labels, results=[0])
    before = overlay.card.minimumHeight()
    overlay.set_current_step(1)
    overlay.set_step_result(0, "2 pad con valori stimati", warning=True)
    assert overlay.card.minimumHeight() == before


def test_the_outcome_marks_come_from_a_symbol_font(overlay):
    """Review N6: the outcome's «⚠» is drawn in the outcome's colour, as the steps' mark."""
    overlay.start("Rapporto di verifica")
    overlay.set_steps(["Composizione del rapporto"])
    overlay.show_completed("Rapporto di verifica salvato senza PDF.", partial=True)
    assert "Segoe UI Symbol" in overlay.status.styleSheet()
    # Negative twin: the running status keeps the plain look.
    overlay.start("Generazione modello STEP")
    assert overlay.status.styleSheet() == ""


def test_the_card_takes_the_window_font_through_the_scroll_area(qapp):
    """Under the overlay's style sheet Qt does not carry the font through the scroll area: given explicitly."""
    from PyQt6.QtGui import QFont
    font = QFont(qapp.font())
    font.setPointSize(16)
    host = QWidget()
    host.setFont(font)
    host.resize(1000, 800)
    card = AnalysisOverlay(host)
    try:
        host.show()
        # Settled first: a font change made before the first event cycle is simply inherited
        # when the widgets are first styled, and proves nothing (third review, 3).
        QApplication.processEvents()
        assert card.status.font().pointSizeF() == 16
        assert card.elapsed.font().pointSizeF() == 16
        # A label with its own style-sheet size keeps exactly it (the title, 18 pt).
        assert card.title.font().pointSizeF() == 18
        reserved = card.status.minimumHeight()
        # A later change of the window's font reaches the card, and the card is sized again on it.
        font.setPointSize(11)
        host.setFont(font)
        QApplication.processEvents()
        assert card.status.font().pointSizeF() == 11 and card.title.font().pointSizeF() == 18
        assert card.status.minimumHeight() < reserved
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_the_generation_titles_name_the_operation_not_its_progress():
    """Review N7: the title stays on the finished card; «werden erzeugt» / «Generating» read as still running."""
    from kicadgen.services.i18n import DEFAULT_TRANSLATIONS, SUPERSEDED_DEFAULTS
    for key in ("ui:Generazione footprint e modello STEP", "ui:Generazione modello STEP"):
        assert not DEFAULT_TRANSLATIONS[key]["en"].startswith("Generating")
        assert "erzeugt" not in DEFAULT_TRANSLATIONS[key]["de"] and "Erzeugung" in DEFAULT_TRANSLATIONS[key]["de"]
        # A database seeded with the former titles gets the new ones.
        assert SUPERSEDED_DEFAULTS[key]["en"] and SUPERSEDED_DEFAULTS[key]["de"]


def _image_note(kind):
    from kicadgen.services import verification_report as vr
    return vr.ReportNote(vr.NOTE_IMAGE_FAILED, (("kind", kind),))


def test_one_failed_picture_is_named_and_two_are_told_as_both(window):
    """Review R2-2: the outcome names the picture really missing."""
    from kicadgen.services import verification_report as vr
    outcome = window._report_images_outcome
    assert outcome((_image_note("footprint"),)) == "Rapporto di verifica salvato senza l'immagine del footprint."
    assert outcome((_image_note("symbol"),)) == "Rapporto di verifica salvato senza l'immagine del simbolo."
    assert outcome((_image_note("symbol"), _image_note("footprint"))) == \
        "Rapporto di verifica salvato senza le immagini di simbolo e footprint."
    assert outcome((vr.ReportNote(vr.NOTE_KICAD_MISSING),)) == \
        "Rapporto di verifica salvato senza le immagini di simbolo e footprint."


def test_two_picture_notes_follow_a_language_change(window, monkeypatch, tmp_path):
    """Review R2-1: the joined sentences are composed again in the new language, both of them."""
    worker = _start_report(window, monkeypatch, tmp_path)
    overlay = window.analysis_overlay
    try:
        worker.running = False
        window._on_verification_report_done(gui._ReportOutcome(
            "ok", (tmp_path / "r.html",), image_notes=(_image_note("symbol"), _image_note("footprint"))),
            worker.token)
        window.language_combo.setCurrentIndex(window.language_combo.findData("en"))
        result = overlay.steps_plain_text().splitlines()[window.REPORT_IMAGES_STEP + 1].strip()
        assert "Immagine" not in result and result.count("kicad-cli") == 2
    finally:
        window.language_combo.setCurrentIndex(window.language_combo.findData("it"))
        overlay._close_completed()


def test_pictures_missing_off_the_card_are_logged_and_told_in_the_tab(window, monkeypatch, tmp_path):
    """Review R2-3: a report that ran without the card says the missing pictures too."""
    from kicadgen.services import verification_report as vr
    logged = []
    monkeypatch.setattr(window, "_append_log", lambda text: logged.append(str(text)))
    window._report_serial = 6
    window._report_on_card = False
    window._on_verification_report_done(gui._ReportOutcome(
        "ok", (tmp_path / "r.html",), image_notes=(vr.ReportNote(vr.NOTE_KICAD_MISSING),)), (6, window._project_dir()))
    assert "senza immagini" in window.label_report_status.text()
    assert any("KiCad non trovato" in line for line in logged)
    # Negative twin: with the pictures made, the plain line and no note in the log.
    logged.clear()
    window._on_verification_report_done(gui._ReportOutcome("ok", (tmp_path / "r.html",)), (6, window._project_dir()))
    assert "senza" not in window.label_report_status.text()
    assert not any("KiCad non trovato" in line for line in logged)


def test_a_report_finished_during_the_close_question_is_not_logged_as_stopped(window, monkeypatch, tmp_path):
    """Review R2-4: the report ends while the question is open; «Sì» then stops nothing and says nothing."""
    from PyQt6.QtGui import QCloseEvent
    worker = _start_report(window, monkeypatch, tmp_path)
    logged = []
    monkeypatch.setattr(window, "_append_log", lambda text: logged.append(str(text)))

    def answer(*_args):
        worker.running = False  # the report ends while the question is open
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", answer)
    monkeypatch.setattr(window, "_can_leave_project", lambda: True)

    class _WoundDown(Exception):
        pass

    def wind_down():
        raise _WoundDown()
    flush = window._flush_footprint_checkpoint
    monkeypatch.setattr(window, "_flush_footprint_checkpoint", wind_down)
    try:
        with pytest.raises(_WoundDown):
            window.closeEvent(QCloseEvent())
    finally:
        monkeypatch.setattr(window, "_flush_footprint_checkpoint", flush)
    assert not worker.stopped
    assert not any("interrotto alla chiusura" in line for line in logged)
    window._report_worker = None
    window.analysis_overlay.stop()


def test_a_new_operation_opens_at_the_top(qapp):
    """Third review, 2: a card scrolled to its bottom does not hand that position to the next operation."""
    host, card = _full_finished_card(1400)
    needed = card.card.minimumHeight()
    card.stop()
    host.deleteLater()
    host, card = _full_finished_card(needed // 2)
    try:
        host.show()
        QApplication.processEvents()
        bar = card.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        assert bar.value() > 0
        card.start("Generazione modello STEP", abortable=True)
        assert bar.value() == 0
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_the_focused_command_is_scrolled_into_view_when_the_card_opens(qapp):
    """Third review, 1: on a card taller than the window the focused command is shown, not left below."""
    host, card = _full_finished_card(1400)
    needed = card.card.minimumHeight()
    card.stop()
    host.deleteLater()
    host, card = _full_finished_card(needed // 2)
    try:
        host.show()
        host.activateWindow()
        QApplication.processEvents()
        card.set_completed_actions([("open_kicad_check", "Apri il controllo del componente", "")])
        QApplication.processEvents()
        primary = card.completed_action_button("open_kicad_check")
        assert primary.hasFocus() and not primary.visibleRegion().isEmpty()
        assert card.scroll.verticalScrollBar().value() > 0
    finally:
        card.stop()
        host.deleteLater()
        qapp.processEvents()


def test_an_operation_with_short_statuses_reserves_one_status_line(overlay):
    """Third review, 4: the report's one-line statuses do not reserve the three rows of the others."""
    overlay.start("Rapporto di verifica", abortable=True, log=False, reserve_rows=False)
    one = overlay.status.minimumHeight()
    assert one <= overlay.status.fontMetrics().lineSpacing() + overlay.status.fontMetrics().descent()
    # Negative twin: an operation that may show long statuses keeps its reserved rows.
    overlay.start("Generazione modello STEP", abortable=True)
    assert overlay.status.minimumHeight() >= 3 * overlay.status.fontMetrics().lineSpacing()
