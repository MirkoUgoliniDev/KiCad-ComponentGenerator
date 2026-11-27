"""@brief The 19/11 features wired into the main window: fields in the file, report, library reference, profile.

Each rule has a positive and a negative case that differ structurally:

- item 15 / M6-1: the user's own symbol fields reach `<project>/<name>.kicad_sym`
  (one builder for the file and every comparison), so a change of a field
  VALUE alone makes the file stale and a reinstall writes the new value;
- M6-3: the layout kept over a new analysis is validated as the file is
  written (hidden pin names);
- item 21: «Rapporto di verifica…» is offered only after a finished check of
  the current files, writes JSON + HTML + PDF off the GUI thread, can be
  stopped (nothing written) and says why it failed with what to do;
- item 24: the declared «Libreria:Nome» is validated, saved in the project,
  passed to the check (row redone alone), suggestions never filled in alone;
- item 23: the fabrication profile shows in the footprint tab, the
  unselectable ones greyed with their reason, an unusable stored one falls
  back to the default with a log line.

No AI, no network, no kicad-cli: the check is scripted, the report's
kicad-cli steps are replaced on the service module.
"""
import json
import re

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QMessageBox  # noqa: E402

from kicadgen.core import fab_profiles  # noqa: E402
from kicadgen.generators.symbol import (PIN_NAMES_HIDDEN_KEY, SYMBOL_FIELDS_KEY,  # noqa: E402
                                        SymbolField)
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.project_state import read_project_config  # noqa: E402
from kicadgen.services import kicad_library  # noqa: E402
from kicadgen.services import library_compare  # noqa: E402
from kicadgen.services import verification_report  # noqa: E402
from tests.test_kicad_guided_tab import (FILE_READ, OK, READ, Script, enter_kicad_tab, finished,  # noqa: E402
                                         guided, wait_idle, wait_until)
from tests.test_tab_title_marks import STALE, _project as _header_project  # noqa: E402


def _properties(text):
    """{name: value} of every `(property "Name" "Value"` line of a .kicad_sym text."""
    return dict(re.findall(r'\(property "([^"]*)" "([^"]*)"', text))


def _with_field_value(rows, value):
    """The rows with the MPN field of value `value` on every row, as the editor stores it."""
    return [dict(row, **{SYMBOL_FIELDS_KEY: [{"name": "MPN", "value": value, "visible": False}]})
            for row in rows]


# ── item 15: the custom fields reach the symbol file ────────────────────

def test_a_custom_field_reaches_the_symbol_file_and_a_value_change_makes_it_stale(window, monkeypatch, tmp_path):
    window = _header_project(window, monkeypatch, tmp_path)
    name = window._component_name()
    path = window._project_dir() / f"{name}.kicad_sym"
    assert "MPN" not in _properties(path.read_text(encoding="utf-8")), "negative: no field before"
    tab = window.symbol_tab
    window._refresh_symbol_tab()
    assert tab.set_symbol_fields([SymbolField("MPN", "ABC-1", False)])
    tab.apply()
    assert _properties(path.read_text(encoding="utf-8"))["MPN"] == "ABC-1", "«Applica» wrote the field"
    window._refresh_output_actions()
    assert window._symbol_alignment_block() is None, "the file is the applied symbol"
    assert STALE not in window.tabs.tabText(gui.TAB_SYMBOL)
    # Only the VALUE changes in the applied pinout (an analysis, the table):
    # the file still holds ABC-1, so it is stale -- both sides used to be
    # rendered without fields and compared equal.
    window.pinout = _with_field_value(window.pinout, "ABC-2")
    window._refresh_symbol_tab()
    block = window._symbol_alignment_block()
    assert block is not None and block[0] == "symbol_text"
    window._refresh_output_actions()
    assert STALE in window.tabs.tabText(gui.TAB_SYMBOL)
    # The remedy rewrites the file with the new value.
    window._update_symbol_file()
    assert _properties(path.read_text(encoding="utf-8"))["MPN"] == "ABC-2"
    assert window._symbol_alignment_block() is None


def test_a_reinstall_writes_the_new_field_value_and_an_identical_one_writes_nothing(window, monkeypatch, tmp_path):
    window = _header_project(window, monkeypatch, tmp_path)
    tab = window.symbol_tab
    window._refresh_symbol_tab()
    assert tab.set_symbol_fields([SymbolField("MPN", "ABC-1", False)])
    tab.apply()
    destination = tmp_path / "kicad-project"
    destination.mkdir()
    library = destination / "KiCadGen.kicad_sym"
    kicad_library.install_component_library(window._current_kicad_artifacts(), destination, overwrite=True)
    assert _properties(library.read_text(encoding="utf-8"))["MPN"] == "ABC-1"
    # Negative: nothing changed, the symbol in the library is identical.
    plan = kicad_library.plan_component_install(window._current_kicad_artifacts(), destination)
    assert plan.symbol_identical
    # A field VALUE changed and applied: the library is not identical any more.
    assert tab.set_symbol_fields([SymbolField("MPN", "ABC-2", False)])
    tab.apply()
    plan = kicad_library.plan_component_install(window._current_kicad_artifacts(), destination)
    assert not plan.symbol_identical
    kicad_library.install_component_library(window._current_kicad_artifacts(), destination, overwrite=True)
    assert _properties(library.read_text(encoding="utf-8"))["MPN"] == "ABC-2"


# ── M6-3: the kept layout is validated with the hidden names ────────────

def test_the_kept_layout_is_validated_as_the_file_is_written(window, monkeypatch):
    """Positive: rows that hide their names are laid out with `names_hidden=True`. Negative: rows that
    show them, with False (the flag is read from the rows, never assumed)."""
    from kicadgen.generators import symbol as symbol_module
    seen = []
    real = symbol_module.layout_symbol
    monkeypatch.setattr(symbol_module, "layout_symbol",
                        lambda pins, body=None, **options: seen.append(options.get("names_hidden"))
                        or real(pins, body, **options))
    for hidden in (True, False):
        previous = [{"pin": str(n), "name": f"P{n}", "symbol_position": [-7.62, 2.54 * n], "symbol_angle": 0}
                    for n in (1, 2)]
        if hidden:
            for row in previous:
                row[PIN_NAMES_HIDDEN_KEY] = True
        rows = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}]
        window._keep_symbol_layout(rows, previous, ["1", "2"])
    assert seen == [True, False]


# ── item 21: the verification report ─────────────────────────────────────

def _fake_kicad_steps(monkeypatch, hold=None):
    """Replace the report's kicad-cli steps on the service module; `hold` (an Event) blocks the export."""
    monkeypatch.setattr(verification_report, "detect_tool_versions",
                        lambda **_: verification_report.ToolVersions(kicadgen="test", kicad="10.0.0"))

    def export(files, name, **_options):
        """No kicad-cli: one fake drawing per kind, after `hold` when given."""
        if hold is not None:
            hold.wait(5)
        return verification_report.ImageExport({"symbol": "<svg xmlns='http://www.w3.org/2000/svg'/>"}, ())
    monkeypatch.setattr(verification_report, "export_svg_images", export)


def _wait_report(window, limit=10.0):
    assert wait_until(lambda: not window._report_running(), limit), "the report ended"
    wait_until(lambda: window._report_worker is None, 2.0)


def test_the_report_waits_for_a_check_of_the_current_files(guided, monkeypatch):
    """Negative: no check yet -> the command is off and says why; positive: after a finished check it is on."""
    window = guided
    button = window.btn_verification_report
    window._refresh_verification_report_action()
    assert not button.isEnabled()
    assert window.i18n.text(window.REPORT_NEEDS_CHECK) in button.toolTip()
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    assert button.isEnabled(), button.toolTip()


def test_the_report_writes_json_html_and_pdf_beside_the_chosen_file(guided, monkeypatch, tmp_path):
    window = guided
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    _fake_kicad_steps(monkeypatch)
    name = window._component_name()
    asked = []
    target = tmp_path / "out" / f"{name}-verifica.html"
    target.parent.mkdir()
    monkeypatch.setattr(window, "_ask_verification_report_path",
                        lambda default: asked.append(default) or str(target))
    window.btn_verification_report.click()
    _wait_report(window)
    assert asked == [window._project_dir() / f"{name}-verifica.html"], "proposed in the project folder"
    for extension in ("json", "html", "pdf"):
        assert (target.parent / f"{name}-verifica.{extension}").is_file(), extension
    data = json.loads((target.parent / f"{name}-verifica.json").read_text(encoding="utf-8"))
    assert data["component"] == name
    assert {check["code"] for check in data["checks"]} >= {"footprint_geometry", "kicad_footprint_read"}
    assert data["pads"] and data["tools"]["kicad"] == "10.0.0"
    assert any(image["kind"] == "symbol" for image in data["images"])
    assert "salvato" in window.label_report_status.text()
    assert window.btn_verification_report.text() == window.i18n.text(window.REPORT_IDLE_LABEL)


def test_a_stopped_report_writes_nothing(guided, monkeypatch, tmp_path):
    import threading
    window = guided
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    hold = threading.Event()
    _fake_kicad_steps(monkeypatch, hold)
    target = tmp_path / "stopped.html"
    monkeypatch.setattr(window, "_ask_verification_report_path", lambda default: str(target))
    window.btn_verification_report.click()
    assert window._report_running()
    assert window.btn_verification_report.text() == window.i18n.text(window.REPORT_STOP_LABEL)
    window.btn_verification_report.click()          # «Interrompi il rapporto»
    hold.set()
    _wait_report(window)
    assert not any(tmp_path.glob("stopped.*")), "nothing written after the stop"
    assert "interrotto" in window.label_report_status.text()


def test_a_report_that_cannot_be_written_names_the_remedy(guided, monkeypatch, tmp_path):
    window = guided
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    _fake_kicad_steps(monkeypatch)
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warned.append(text))
    # A folder that does not exist: the atomic write cannot create its file.
    monkeypatch.setattr(window, "_ask_verification_report_path",
                        lambda default: str(tmp_path / "missing" / "r.html"))
    window.btn_verification_report.click()
    _wait_report(window)
    assert len(warned) == 1 and "un'altra cartella" in warned[0]
    assert not window.label_report_status.isVisible() or "salvato" not in window.label_report_status.text()


def test_the_report_inputs_come_from_the_window_state(guided, monkeypatch):
    window = guided
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    inputs = window._verification_report_inputs()
    assert inputs["name"] == window._component_name()
    assert inputs["files"] == verification_report.expected_component_files(window._project_dir(), inputs["name"])
    assert [check.code for check in inputs["checks"]] == [check.code for check in window.kicad_check_panel.results]
    assert inputs["pads"], "the pads of the applied footprint"
    # CONTRACT CHANGED (review of 2026-11-21, K7-1): `file_bytes` carries the
    # files read once, which the worker hashes and draws instead of the disk.
    # CONTRACT CHANGED (re-review of 2026-11-21, R1-F4): the STEP and WRL
    # models are stamped here (`deferred_stamps`) and read by the worker, so
    # the window's thread never reads a large model in full.
    assert set(inputs) == {"name", "project_dir", "files", "file_bytes", "deferred_stamps", "checks", "pads",
                           "body", "documents", "ai_costs", "step_models", "default_model"}
    assert inputs["file_bytes"]["footprint"] == inputs["files"]["footprint"].read_bytes()
    assert not {"step", "wrl"} & set(inputs["file_bytes"]) and set(inputs["deferred_stamps"]) == {"step", "wrl"}
    # Negative: a check of other files is not reported (stale rows).
    monkeypatch.setattr(window, "_kicad_check_state", lambda: "stale")
    assert window._verification_report_inputs()["checks"] is None


def test_the_report_wording_uses_the_interfaces_default_model_term():
    """The model of the steps without their own is «modello predefinito», as in «Modello AI…»."""
    report = verification_report.build_report(
        name="X", project_dir=".", files={}, step_models={"pad_prompt": ""}, default_model="m/a",
        report_date="2026-11-19")
    page = verification_report.to_html(report, translate=lambda text, **values: text.format(**values))
    assert "modello predefinito (m/a)" in page
    assert "modello unico" not in page


# ── item 24: the declared library reference ─────────────────────────────

def test_the_library_reference_is_validated_saved_and_passed_to_the_check(guided, monkeypatch):
    window = guided
    field = window.field_library_reference
    field.setText("not a reference")
    window._commit_library_reference()
    assert window._library_reference is None and not window.label_library_reference_error.isHidden()
    field.setText(" Package_SO : SOIC-8_3.9x4.9mm_P1.27mm ")
    window._commit_library_reference()
    assert window._library_reference == "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
    assert window.label_library_reference_error.isHidden()
    assert read_project_config(window._project_dir())["library_reference"] == window._library_reference
    assert window._component_check_args()["library_reference"] == window._library_reference
    field.clear()                                   # the built-in clear button
    assert window._library_reference is None
    assert "library_reference" not in read_project_config(window._project_dir())


def test_a_reopened_project_shows_its_reference_and_drops_a_malformed_one(guided):
    window = guided
    state = window._project_state()
    window._apply_project_state(dict(state, library_reference="Lib:Part"))
    assert window.field_library_reference.text() == "Lib:Part"
    window._apply_project_state(dict(state, library_reference="no colon"))
    assert window._library_reference is None and window.field_library_reference.text() == ""
    assert any("non valido" in str(line) for line in window._log_lines)


def _choose_and_wait(window):
    """«Scegli…» and the end of its library search, which runs off the GUI thread (review 2026-11-19 round 4, L6)."""
    window._choose_library_reference()
    assert wait_until(lambda: getattr(window, "_suggestions_worker", None) is None, 5.0), "the search ended"


def test_choose_offers_suggestions_and_never_fills_one_by_itself(guided, monkeypatch):
    # CONTRACT CHANGED (review 2026-11-19 round 4, L6): the search runs in a
    # worker, so the outcome is read once it has ended (`_choose_and_wait`).
    window = guided
    monkeypatch.setattr(library_compare, "suggested_references", lambda part, root=None: ["Lib:A", "Lib:B"])
    offered = []
    monkeypatch.setattr(window, "_ask_library_reference", lambda items: offered.append(list(items)) or None)
    _choose_and_wait(window)
    assert offered == [["Lib:A", "Lib:B"]] and window._library_reference is None, "cancelled: nothing stored"
    monkeypatch.setattr(window, "_ask_library_reference", lambda items: "Lib:B")
    _choose_and_wait(window)
    assert window._library_reference == "Lib:B"
    told = []
    monkeypatch.setattr(library_compare, "suggested_references", lambda part, root=None: [])
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, _title, text: told.append(text))
    _choose_and_wait(window)
    assert len(told) == 1 and "a mano" in told[0] and window._library_reference == "Lib:B"


def test_a_changed_reference_redoes_only_the_comparison_row(guided, monkeypatch):
    window = guided
    script = Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    runs = script.runs
    name = window._component_name()
    own = window._project_dir() / f"{name}.pretty" / f"{name}.kicad_mod"
    monkeypatch.setattr(library_compare, "resolve_reference_footprint",
                        lambda lib, footprint, **_options: library_compare.ReferenceResolution(own))
    window.field_library_reference.setText("Lib:Same")
    window._commit_library_reference()
    rows = [check for check in window.kicad_check_panel.results if check.code == "library_compare"]
    assert [row.status for row in rows] == ["OK"], "the footprint against itself"
    assert script.runs == runs, "no full run"
    window.field_library_reference.clear()
    assert not [check for check in window.kicad_check_panel.results if check.code == "library_compare"]


# ── item 23: the fabrication profile ─────────────────────────────────────

def test_the_profiles_are_listed_with_the_unselectable_ones_greyed(guided):
    window = guided
    combo = window.combo_fab_profile
    names = [combo.itemData(index) for index in range(combo.count())]
    assert names == [profile.name for profile in fab_profiles.available_profiles()]
    assert combo.currentData() == fab_profiles.DEFAULT_PROFILE_NAME
    model = combo.model()
    for index, profile in enumerate(fab_profiles.available_profiles()):
        assert model.item(index).isEnabled() is profile.is_selectable()
        tip = combo.itemData(index, Qt.ItemDataRole.ToolTipRole)
        if not profile.is_selectable():
            assert tip == str(fab_profiles.ProfileNotSelectable(profile))
    assert "non ricalcola" in window.label_fab_profile.toolTip()


def test_an_unusable_stored_profile_falls_back_to_the_default_with_a_log_line(guided):
    window = guided
    state = window._project_state()
    assert fab_profiles.PROJECT_KEY not in state, "the default is not stored"
    for stored in ("ipc-2222-level-a", "no-such-profile"):
        window._apply_project_state(dict(state, **{fab_profiles.PROJECT_KEY: stored}))
        assert window._fab_profile() is fab_profiles.DEFAULT_PROFILE
        assert window.combo_fab_profile.currentData() == fab_profiles.DEFAULT_PROFILE_NAME
        assert any("Profilo di fabbricazione del progetto non usabile" in str(line) for line in window._log_lines)
    # Negative: the default stored explicitly says nothing.
    window._log_lines.clear()
    window._apply_project_state(dict(state, **{fab_profiles.PROJECT_KEY: fab_profiles.DEFAULT_PROFILE_NAME}))
    assert not any("Profilo di fabbricazione" in str(line) for line in window._log_lines)
