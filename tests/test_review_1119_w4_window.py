"""@brief Window-side fixes of the 2026-11-19 round-4 review (W4A): drafts, pinout, report, search, profile.

Each rule has a positive and a negative case that differ structurally:

- H1: a symbol crash draft the editor only OFFERS follows a pad renumbering
  of the footprint draft (it is renumbered like a shown draft); without a
  renumbering it keeps its own numbers;
- M2: a pin whose pad only the unapplied footprint draft has (renumbered
  AND moved) never enters the stored pinout, from the symbol editor or the
  pinout table; a renumbering the symbol follows is stored as before;
- M3: the pads the symbol editor's rows were numbered for survive a package
  replacement (a reopen of the same project), so a pending symbol draft
  stays on its pads; another project forgets them;
- M5: a kept footprint draft made on other applied pads (a new analysis
  with the same package identity) is not recovered silently: the offer
  says so and «Recupera bozza» asks; made on the same pads, it is not asked;
- L6: «Scegli…» searches off the GUI thread, busy meanwhile, and asks for a
  part number first; a result of an abandoned search is ignored;
- L7: the report's files come from an «.html» stem only, a file the
  program owns is refused, existing files are confirmed at once;
- L8: a report outcome of another project is ignored;
- L9: a stored fabrication profile this version cannot use is saved back
  unchanged until the user picks one.

No AI, no network, no kicad-cli.
"""
import json
import threading
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")

from PyQt6.QtWidgets import QDialog, QMessageBox  # noqa: E402

from kicadgen.core import fab_profiles  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.services import library_compare  # noqa: E402
from kicadgen.services.footprint_draft import KEPT_DRAFTS_FILE, STAMP_KEYS  # noqa: E402
from kicadgen.services.symbol_draft import save_draft  # noqa: E402
from test_footprint_pad_commands import _package, fp, key, numbers, symbol  # noqa: E402,F401
from test_pad_renumber_pin_follow import swap_pads_1_and_2  # noqa: E402
from tests.test_footprint_draft import _crash_and_reopen, project, record  # noqa: E402,F401
from tests.test_kicad_guided_tab import (FILE_READ, OK, READ, Script, enter_kicad_tab, finished,  # noqa: E402,F401
                                         guided, wait_idle, wait_until)
from tests.test_window_wiring_1119 import _fake_kicad_steps, _wait_report  # noqa: E402
from kicadgen.core.footprint import validate_footprint_drawings  # noqa: E402


def _types(rows):
    """{pin number: electrical type} of symbol rows."""
    return {str(row["pin"]): row.get("electrical_type") for row in rows or ()}


# ── H1: an offered symbol draft follows a pad renumbering ───────────────

def _offer_power_in_on_pin_1(window):
    """A crash draft offered by the symbol editor («Recupera bozza»): pin 1 typed power_in."""
    tab = window.symbol_tab
    path = window._symbol_recovery_path()
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = tab.draft_rows()
    for row in rows:
        if row["pin"] == "1":
            row["electrical_type"] = "power_in"
    assert save_draft(path, tab._baseline, rows)
    tab.set_recovery_path(None)
    tab.set_recovery_path(path)
    assert tab.has_recoverable_draft() and not tab.has_pending_edits()


def test_an_offered_symbol_draft_follows_a_pad_swap_and_recovers_on_the_same_pad(symbol):
    window = symbol
    tab = window.symbol_tab
    _offer_power_in_on_pin_1(window)
    names_before = {row["pin"]: row["name"] for row in tab.rows()}
    assert names_before["1"] == "A"
    swap_pads_1_and_2(window)          # the pad named A (was 1) is now 2
    window._refresh_symbol_tab()
    assert tab.has_recoverable_draft(), "the offer survives the refresh that renumbers the rows"
    tab.recover_draft()
    rows = {row["pin"]: row for row in tab.draft_rows()}
    assert rows["2"]["name"] == "A" and rows["2"]["electrical_type"] == "power_in", \
        "the recovered type is on the pad it was typed for"
    assert rows["1"]["electrical_type"] != "power_in"


def test_an_offered_symbol_draft_without_renumbering_keeps_its_numbers(symbol):
    """Negative: no pad renumbered, nothing renamed: power_in stays on pin 1."""
    window = symbol
    tab = window.symbol_tab
    _offer_power_in_on_pin_1(window)
    window._refresh_symbol_tab(force=True)
    assert tab.has_recoverable_draft()
    tab.recover_draft()
    assert _types(tab.draft_rows())["1"] == "power_in"


# ── M2: a pad only the footprint draft has never enters the pinout ──────

def _renumber_and_move_pad_4(window, move=True):
    """Pad 4 becomes 11 in the footprint draft; moved by 0.5 mm when `move` (then no longer followed)."""
    pins = list(window.package_geometry.pins)
    pins[3] = replace(pins[3], number="11", x_mm=pins[3].x_mm - (0.5 if move else 0.0))
    assert window._edit_footprint_draft({"package_pins": pins})
    window._refresh_symbol_tab()


def test_the_symbol_editor_cannot_store_a_pin_of_a_pad_only_the_draft_has(symbol):
    window = symbol
    tab = window.symbol_tab
    _renumber_and_move_pad_4(window)
    assert tab.absent_pins() == ["4"]
    tab.remove_absent_pins()
    tab.apply()
    assert [row["pin"] for row in window.pinout] == ["1", "2", "3", "4"], "nothing stored"
    assert tab.has_pending_edits(), "the draft is kept"
    assert any("Applica" in str(line) and "11" in str(line) and "Footprint" in str(line)
               for line in window._log_lines), "the remedy is the footprint's Applica/Annulla"
    # The remedy works: «Annulla» of the footprint leaves no orphan pin...
    window.discard_footprint_draft()
    assert "11" not in {row["pin"] for row in window.pinout}


def test_after_the_footprint_applica_the_same_symbol_edit_is_stored(symbol):
    """Positive counterpart: the pad 11 applied, the symbol's «Applica» stores it."""
    window = symbol
    tab = window.symbol_tab
    _renumber_and_move_pad_4(window)
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab()
    assert tab.absent_pins() == ["4"], "moved: not followed, the old pin is absent"
    tab.remove_absent_pins()
    tab.apply()
    assert [row["pin"] for row in window.pinout] == ["1", "2", "3", "11"], "pad 11 is applied now: stored"
    assert not tab.has_pending_edits()


def test_a_renumbering_the_symbol_follows_is_stored_in_the_applied_numbering(symbol):
    """Negative: renumbered WITHOUT moving, the pad is followed: no refusal, stored as pin 4."""
    window = symbol
    tab = window.symbol_tab
    _renumber_and_move_pad_4(window, move=False)
    assert tab.absent_pins() == []
    assert window._draft_only_pin_numbers(window._rows_in_applied_numbering(tab.rows())) == []
    assert tab.set_pin_attributes(["11"], electrical_type="output")
    tab.apply()
    assert _types(window.pinout)["4"] == "output", "stored under the applied number"


class _FakePinoutDialog:
    """A pinout table answered by the test: it hands back `rows`."""
    rows = []

    def __init__(self, rows, name, parent, primary_names=False):
        self._primary = primary_names

    def primary_names(self):
        return self._primary

    def edited_pinout(self):
        return [dict(row) for row in self.rows]

    def exec(self):
        return QDialog.DialogCode.Accepted


def test_the_pinout_table_keeps_aside_a_pin_of_a_pad_only_the_draft_has(symbol, monkeypatch):
    """CONTRACT CHANGED (review of 2026-11-21, GB2): the table used to be refused whole (a warning)
    when one row named a pad only the unapplied footprint draft has. Now the other rows are stored,
    the draft-only row is kept aside (`_draft_pin_rows_pending`) until the draft is applied, and an
    information message names it. Negative: a table without such a row stores without any message."""
    window = symbol
    _renumber_and_move_pad_4(window)
    warned, told = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warned.append(text))
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, _title, text: told.append(text))
    monkeypatch.setattr(gui, "PinoutDialog", _FakePinoutDialog)
    _FakePinoutDialog.rows = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"},
                              {"pin": "3", "name": "C"}, {"pin": "11", "name": "D2"}]
    window._show_pinout_dialog()
    stored = {row["pin"]: row["name"] for row in window.pinout}
    assert "11" not in stored and stored["1"] == "A"
    assert warned == [] and len(told) == 1 and "11" in told[0]
    assert "11" in window._draft_pin_rows_pending
    # Negative: the same table without the draft-only pad is stored, nothing said.
    _FakePinoutDialog.rows = [{"pin": "1", "name": "A1"}, {"pin": "2", "name": "B"},
                              {"pin": "3", "name": "C"}]
    window._show_pinout_dialog()
    assert {row["pin"]: row["name"] for row in window.pinout}["1"] == "A1" and warned == [] and len(told) == 1


# ── M3: the pads the symbol rows follow survive a package replacement ───

def test_a_pending_symbol_draft_stays_on_its_pad_across_a_reopen_with_a_pending_swap(project, monkeypatch):
    window, _generations = project
    monkeypatch.setattr(window, "_confirm_shared_pad_number", lambda number: True)
    window.pinout = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}]
    assert window._save_project_config(force=True)
    window._refresh_symbol_tab(force=True)
    places = {pin.number: (pin.x_mm, pin.y_mm) for pin in window.package_geometry.pins}
    tab = window.symbol_tab
    assert tab.set_pin_attributes(["1"], electrical_type="power_in")
    tab._checkpoint.flush()
    for index, number in ((0, "9"), (1, "1"), (0, "2")):      # swap pads 1 <-> 2
        window._select_footprint_pad(index)
        window._fp_property_committed("number", number)
    window._refresh_symbol_tab()
    assert _types(tab.draft_rows())["2"] == "power_in", "followed the swapped pad"
    window._flush_footprint_checkpoint()
    _crash_and_reopen(window)
    assert window._symbol_tab_pads is not None, "the same project keeps the numbering"
    tab = window.symbol_tab
    # The same window keeps the editor's draft across the reopen of its own
    # project (`set_data` carries it): renumbered for the applied pads.
    assert tab.has_pending_edits()
    # The footprint draft is only offered: the applied numbering is shown.
    by_number = {pin.number: (pin.x_mm, pin.y_mm) for pin in window.package_geometry.pins}
    typed = [number for number, kind in _types(tab.draft_rows()).items() if kind == "power_in"]
    assert [by_number[number] for number in typed] == [places["1"]], "power_in on the pad it was typed for"
    # Recovering the footprint swap brings the type along again.
    window.recover_footprint_draft()
    window._refresh_symbol_tab()
    by_number = {pin.number: (pin.x_mm, pin.y_mm) for pin in window.package_geometry.pins}
    typed = [number for number, kind in _types(tab.draft_rows()).items() if kind == "power_in"]
    assert [by_number[number] for number in typed] == [places["1"]]


def test_another_project_forgets_the_numbering_of_the_symbol_rows(project):
    """Negative: a switch to ANOTHER project drops `_symbol_tab_pads`; the same project keeps it."""
    window, _generations = project
    window._refresh_symbol_tab(force=True)
    assert window._symbol_tab_pads is not None
    _crash_and_reopen(window)
    assert window._symbol_tab_pads is not None
    old = list(window._symbol_tab_pads)
    window._switch_project("Altro_progetto_w4", window._general_project_state)
    # CONTRACT CHANGED (2026-11-20): review of H4, finding 1 -- a pin header
    # drawn from the fields now has pad keys too (`_symbol_pad_keys`), so the
    # other project's load records ITS pads; the old project's numbering is
    # still forgotten (None was the field-driven project's «no keys»).
    assert window.package_geometry is None
    assert window._symbol_tab_pads != old
    assert window._symbol_tab_pads == window._symbol_pad_keys()
    assert all(identity[0] == "fields" for _number, identity in window._symbol_tab_pads)


# ── M5: a kept footprint draft of other applied pads is asked ───────────

def _keep_a_pad_draft(window):
    """A draft with a pad edit, offered after a crash, then displaced into the kept file by a new edit."""
    pins = list(window.package_geometry.pins)
    pins[0] = replace(pins[0], pad_length_mm=pins[0].pad_length_mm * 0.9)
    assert window._edit_footprint_draft({"package_pins": pins})
    window._flush_footprint_checkpoint()
    _crash_and_reopen(window)
    assert window._fp_recoverable is not None
    window._apply_footprint_drawings(validate_footprint_drawings([record()]))
    window.discard_footprint_draft()
    assert window._fp_recoverable is not None and window._fp_recoverable_source == "kept"
    kept = json.loads((window._project_dir() / KEPT_DRAFTS_FILE).read_text(encoding="utf-8"))["drafts"]
    assert all(STAMP_KEYS[0] in draft for draft in kept), "stamped with the applied pads"
    return pins[0]


def _new_analysis_same_identity(window):
    """Another analysis of the same package (same identity), whose pads read slightly wider."""
    package = window.package_geometry
    identity = window._package_identity(package)
    window.package_geometry = replace(package, pins=[replace(pin, pad_width_mm=pin.pad_width_mm * 1.1)
                                                     for pin in package.pins])
    assert window._package_identity(window.package_geometry) == identity
    assert window._save_project_config(force=True)


def test_a_kept_draft_of_an_earlier_analysis_is_offered_as_such_and_asked(project, monkeypatch):
    window, _generations = project
    _keep_a_pad_draft(window)
    _new_analysis_same_identity(window)
    analysed = list(window.package_geometry.pins)
    _crash_and_reopen(window)
    assert window._kept_draft_predates(window._fp_recoverable)
    assert any("pad diversi da quelli applicati ora" in str(line) for line in window._log_lines)
    asked = []
    monkeypatch.setattr(window, "_ask_stale_footprint_draft_pads", lambda: asked.append(1) or None)
    window.recover_footprint_draft()
    assert asked == [1] and list(window.package_geometry.pins) == analysed, "cancelled: nothing replaced"
    assert window._fp_recoverable is not None
    monkeypatch.setattr(window, "_ask_stale_footprint_draft_pads", lambda: "rest")
    window.recover_footprint_draft()
    assert list(window.package_geometry.pins) == analysed, "the rest only: the analysed pads stay"
    assert window._fp_recoverable is not None, "still offered"
    window.discard_footprint_draft()
    monkeypatch.setattr(window, "_ask_stale_footprint_draft_pads", lambda: "replace")
    window.recover_footprint_draft()
    assert list(window.package_geometry.pins) != analysed, "replaced on the user's answer"


def test_a_kept_draft_made_on_the_applied_pads_is_recovered_without_a_question(project, monkeypatch):
    """Negative: no analysis since, same applied pads: recovered as before, nothing asked."""
    window, _generations = project
    edited = _keep_a_pad_draft(window)
    assert not window._kept_draft_predates(window._fp_recoverable)
    monkeypatch.setattr(window, "_ask_stale_footprint_draft_pads",
                        lambda: pytest.fail("no question for a draft of the applied pads"))
    window.recover_footprint_draft()
    assert window.package_geometry.pins[0] == edited


# ── L6: «Scegli…» off the GUI thread ─────────────────────────────────────

def test_choose_searches_off_the_gui_thread_with_a_busy_button(guided, monkeypatch):
    window = guided
    hold = threading.Event()
    calls = []

    def search(part, root=None):
        """A slow library walk: waits for the test."""
        calls.append(part)
        hold.wait(5)
        return ["Lib:A"]
    monkeypatch.setattr(library_compare, "suggested_references", search)
    offered = []
    monkeypatch.setattr(window, "_ask_library_reference", lambda items: offered.append(list(items)) or None)
    window._choose_library_reference()
    button = window.btn_choose_library_reference
    assert not button.isEnabled() and button.text() == window.i18n.text("Ricerca…"), "busy"
    assert offered == [], "the GUI thread did not wait for the search"
    window._choose_library_reference()          # a second press while busy starts nothing
    hold.set()
    assert wait_until(lambda: offered == [["Lib:A"]], 5.0)
    assert calls == [window._part_number_for_analysis()]
    assert button.isEnabled() and button.text() == window.i18n.text("Scegli…")


def test_choose_without_a_part_number_asks_for_it_and_searches_nothing(guided, monkeypatch):
    window = guided
    monkeypatch.setattr(window, "_part_number_for_analysis", lambda: None)
    monkeypatch.setattr(library_compare, "suggested_references",
                        lambda part, root=None: pytest.fail("nothing to search"))
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, _title, text: told.append(text))
    window._choose_library_reference()
    assert len(told) == 1 and "Sigla del componente" in told[0]
    assert getattr(window, "_suggestions_worker", None) is None


def test_a_search_abandoned_by_a_project_switch_is_ignored(guided, monkeypatch):
    window = guided
    hold = threading.Event()
    monkeypatch.setattr(library_compare, "suggested_references",
                        lambda part, root=None: hold.wait(5) and ["Lib:A"])
    offered = []
    monkeypatch.setattr(window, "_ask_library_reference", lambda items: offered.append(list(items)) or None)
    window._choose_library_reference()
    worker = window._suggestions_worker
    window._abandon_project_workers()
    assert window.btn_choose_library_reference.isEnabled()
    hold.set()
    assert wait_until(lambda: worker.isFinished(), 5.0)
    wait_until(lambda: False, 0.2)              # let the queued result arrive
    assert offered == [], "the abandoned result opens nothing"


# ── L7: the report's targets ─────────────────────────────────────────────

def test_report_targets_come_from_an_html_stem_and_never_hit_the_programs_files(project, tmp_path):
    window, _generations = project
    folder = window._project_dir()
    name = window._component_name()
    config = folder / "project_config.json"
    # «project_config.json» typed: the stem is the whole name, the project file is not a target.
    targets, refusal = window._verification_report_targets(config)
    assert refusal == "" and targets["json"].name == "project_config.json.json"
    # Refused: the project file through an .html stem, a program folder, a component folder, a dot file.
    for chosen in (folder / "project_config.html", folder / ".kicad-preview" / "r.html",
                   folder / f"{name}.pretty" / "r.html", folder / "docs" / "r.html",
                   folder / ".symbol-draft.html", folder / "AI-COSTS.html"):
        targets, refusal = window._verification_report_targets(chosen)
        assert targets is None and "Rapporto di verifica" in refusal, chosen
    # Refused anywhere: an existing JSON that is not a report.
    other = tmp_path / "data.json"
    other.write_text('{"a": 1}', encoding="utf-8")
    targets, refusal = window._verification_report_targets(tmp_path / "data.html")
    assert targets is None and "non è un rapporto" in refusal
    # Negative: a previous report may be replaced; a fresh name outside the project is free.
    other.write_text(json.dumps({"kind": "kicadgen-verification-report"}), encoding="utf-8")
    assert window._verification_report_targets(tmp_path / "data.html")[1] == ""
    assert window._verification_report_targets(tmp_path / "fresh.htm")[0]["pdf"] == tmp_path / "fresh.pdf"
    assert window._verification_report_targets(folder / "mine-verifica.html")[1] == ""


def test_existing_report_files_are_confirmed_once_together(guided, monkeypatch, tmp_path):
    window = guided
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    _fake_kicad_steps(monkeypatch)
    target = tmp_path / "r.html"
    monkeypatch.setattr(window, "_ask_verification_report_path", lambda default: str(target))
    asked = []
    monkeypatch.setattr(window, "_confirm_report_overwrite", lambda paths: asked.append(list(paths)) or False)
    window.btn_verification_report.click()
    _wait_report(window)
    assert asked == [], "negative: nothing existed, nothing asked"
    written = {path.name: path.read_bytes() for path in tmp_path.glob("r.*")}
    assert set(written) == {"r.json", "r.html", "r.pdf"}
    (tmp_path / "r.html").write_text("mine", encoding="utf-8")
    window.btn_verification_report.click()
    assert len(asked) == 1 and {path.name for path in asked[0]} == {"r.json", "r.html", "r.pdf"}
    assert not window._report_running(), "declined: no report started"
    assert (tmp_path / "r.html").read_text(encoding="utf-8") == "mine"
    assert (tmp_path / "r.json").read_bytes() == written["r.json"]


# ── L8: a report outcome of another project is ignored ──────────────────

def test_a_report_outcome_of_another_project_is_ignored(project):
    window, _generations = project
    window._report_serial = 5
    path = window._project_dir() / "r.html"
    window._log_lines.clear()
    window._on_verification_report_done(gui._ReportOutcome("ok", (path,)), (5, window._project_dir().parent / "x"))
    assert not any("Rapporto di verifica" in str(line) for line in window._log_lines)
    # Negative: the open project's outcome is reported.
    window._on_verification_report_done(gui._ReportOutcome("ok", (path,)), (5, window._project_dir()))
    assert any("Rapporto di verifica salvato" in str(line) for line in window._log_lines)


def test_a_project_switch_stops_the_running_report(guided, monkeypatch, tmp_path):
    window = guided
    Script(monkeypatch, finished(OK, READ, FILE_READ))
    enter_kicad_tab(window)
    wait_idle(window)
    hold = threading.Event()
    _fake_kicad_steps(monkeypatch, hold)
    monkeypatch.setattr(window, "_ask_verification_report_path", lambda default: str(tmp_path / "s.html"))
    window.btn_verification_report.click()
    worker = window._report_worker
    assert window._report_running()
    window._log_lines.clear()
    window._switch_project("Altro_progetto_w4", window._general_project_state)
    assert window._report_worker is None and worker.cancel.is_set(), "stopped"
    hold.set()
    assert wait_until(lambda: worker.isFinished(), 5.0)
    wait_until(lambda: False, 0.2)              # let the queued outcome arrive
    assert not any("Rapporto di verifica" in str(line) for line in window._log_lines)
    assert not any(tmp_path.glob("s.*")), "nothing written after the stop"


# ── L9: an unusable stored fabrication profile is kept ──────────────────

def test_an_unusable_stored_profile_is_saved_back_until_the_user_picks_one(guided):
    window = guided
    state = window._project_state()
    window._apply_project_state(dict(state, **{fab_profiles.PROJECT_KEY: "no-such-profile"}))
    assert window._fab_profile() is fab_profiles.DEFAULT_PROFILE, "estimates use the default meanwhile"
    assert window._project_state()[fab_profiles.PROJECT_KEY] == "no-such-profile", "kept as read"
    # The user picks the default explicitly: the stored value is replaced.
    combo = window.combo_fab_profile
    window._on_fab_profile_chosen(combo.findData(fab_profiles.DEFAULT_PROFILE_NAME))
    assert fab_profiles.PROJECT_KEY not in window._project_state()
    # Negative: a project without the key stays without it.
    window._apply_project_state(state)
    assert fab_profiles.PROJECT_KEY not in window._project_state()
