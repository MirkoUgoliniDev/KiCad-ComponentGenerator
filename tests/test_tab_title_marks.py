"""@brief The tab titles say when a tab holds an unapplied draft or an out-of-date file (2026-11-18).

Before, a draft showed only inside its own tab (the enabled «Applica» and
«Annulla») and a stale file only in the KiCad tab: the user could edit the
symbol, move on and never see a warning on the tabs. Now
`MainWindow._refresh_tab_titles` derives every title from the current states:

- « •» on the footprint and symbol tabs while their draft is pending;
- « ⚠» on the footprint, symbol and STEP tabs while their file is out of date
  (the alignment blocks the KiCad gate already computes, nothing new);
- a tooltip with the full sentence and the remedy, so the mark is not the only
  information and colour is never needed;
- the marks survive a language change, which rewrites the titles.

Each rule has a positive and a negative case that differ in the state alone.
"""
import inspect
import re

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtTest import QTest  # noqa: E402

from kicadgen.core.footprint import validate_footprint_drawings  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from tests.ui_flow_helpers import header_extraction, prepare, run_extraction  # noqa: E402

DRAFT, STALE = gui.TAB_DRAFT_MARK, gui.TAB_STALE_MARK
MARKED_TABS = (gui.TAB_PREVIEW, gui.TAB_SYMBOL, gui.TAB_MODEL_3D)


def _project(window, monkeypatch, tmp_path, name="HDR"):
    """A generated pin-header project with its symbol file; the footprint rewrite is not run."""
    prepare(window, monkeypatch, tmp_path, name)
    run_extraction(window, header_extraction(name=name))
    assert (window._project_dir() / f"{name}.kicad_sym").is_file()
    monkeypatch.setattr(window, "_schedule_footprint_rewrite", lambda **_kwargs: None)
    window._refresh_output_actions()
    return window


def _settle(window):
    """Wait for the coalesced output refresh a parameter change asked for (no manual hub call)."""
    timer = window._output_refresh_timer
    assert timer.isActive(), "the change scheduled the refresh"
    for _ in range(300):
        if not timer.isActive():
            return
        QTest.qWait(10)
    raise AssertionError("the scheduled refresh never ran")


#: The draft sentences, as the Italian source: valid draft, and a draft «Applica» refuses.
DRAFT_FOOTPRINT = ("Modifiche al footprint non applicate: non sono ancora nei file del componente. "
                   "Premi «Applica» in questa scheda per salvarle, oppure «Annulla» per scartarle.")
DRAFT_SYMBOL = ("Modifiche al simbolo non applicate: non sono ancora nei file del componente. "
                "Premi «Applica» in questa scheda per salvarle, oppure «Annulla» per scartarle.")
DRAFT_SYMBOL_INVALID = ("Modifiche al simbolo non applicate: non sono ancora nei file del componente, e "
                        "così non si possono applicare. Correggi l'errore indicato in questa scheda, "
                        "oppure premi «Annulla» per scartarle.")


def _title(window, tab):
    return window.tabs.tabText(tab)


def _name(window, tab):
    return window.i18n.tr(gui.TAB_TITLE_KEYS[tab])


def _line():
    return validate_footprint_drawings([
        {"kind": "line", "layer": "F.SilkS", "width": 0.12, "points": [[-6, 4], [6, 4]]}])


def _only_step_stale(window, monkeypatch, code="step_body", reason="STEP reason"):
    """Make the STEP block the only alignment block that stands (the staleness itself is not under test)."""
    monkeypatch.setattr(window, "_footprint_pending_block", lambda: None)
    monkeypatch.setattr(window, "_footprint_alignment_block", lambda: None)
    monkeypatch.setattr(window, "_symbol_alignment_block", lambda: None)
    monkeypatch.setattr(window, "_step_alignment_block", lambda: (code, reason))
    window._refresh_output_actions()


def test_a_project_with_nothing_pending_shows_the_plain_names(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    assert window._kicad_block() is None, "the fixture project is aligned"
    for tab in gui.TAB_TITLE_KEYS:
        assert _title(window, tab) == _name(window, tab)
    for tab in MARKED_TABS:
        assert window.tabs.tabToolTip(tab) == ""


def test_the_symbol_tab_is_marked_while_its_draft_is_pending(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    tab = window.symbol_tab
    tab.table.item(0, 1).setText("VCC")
    assert tab.has_pending_edits()
    assert _title(window, gui.TAB_SYMBOL) == _name(window, gui.TAB_SYMBOL) + DRAFT
    assert tab.can_apply(), "the remedy the tooltip names is enabled"
    assert window.tabs.tabToolTip(gui.TAB_SYMBOL) == DRAFT_SYMBOL
    # Negative: the other tabs hold no draft.
    assert DRAFT not in _title(window, gui.TAB_PREVIEW) and DRAFT not in _title(window, gui.TAB_MODEL_3D)
    # «Annulla» of the symbol editor: the applied symbol is back, the mark goes.
    tab.cancel_button.click()
    assert not tab.has_pending_edits()
    assert _title(window, gui.TAB_SYMBOL) == _name(window, gui.TAB_SYMBOL)
    assert window.tabs.tabToolTip(gui.TAB_SYMBOL) == ""


def test_a_symbol_draft_that_cannot_be_applied_is_not_told_to_press_applica(window, monkeypatch, tmp_path):
    """Finding 3: «Applica» is enabled only for a valid draft, «Annulla» for any (KICAD_BLOCK_REMEDIES' principle)."""
    window = _project(window, monkeypatch, tmp_path)
    tab = window.symbol_tab
    tab.table.item(0, 1).setText("A\tB")  # a control character: the editor refuses the name
    assert tab.has_pending_edits() and not tab.can_apply()
    assert not tab.apply_button.defaultAction().isEnabled() and tab.cancel_button.defaultAction().isEnabled()
    assert _title(window, gui.TAB_SYMBOL) == _name(window, gui.TAB_SYMBOL) + DRAFT
    tooltip = window.tabs.tabToolTip(gui.TAB_SYMBOL)
    assert tooltip == DRAFT_SYMBOL_INVALID and "«Applica»" not in tooltip and "«Annulla»" in tooltip
    # The draft turns valid while still pending: the flag does not flip, the tooltip follows.
    tab.table.item(0, 1).setText("VCC")
    assert tab.has_pending_edits() and tab.can_apply()
    assert window.tabs.tabToolTip(gui.TAB_SYMBOL) == DRAFT_SYMBOL
    # And invalid again.
    tab.table.item(0, 1).setText("A\tB")
    assert window.tabs.tabToolTip(gui.TAB_SYMBOL) == DRAFT_SYMBOL_INVALID
    tab.cancel_button.click()
    assert window.tabs.tabToolTip(gui.TAB_SYMBOL) == ""


def test_the_footprint_draft_sentence_names_applica_because_it_is_always_enabled(window, monkeypatch, tmp_path):
    """The footprint side of finding 3: its «Applica» is on for every pending draft, so one sentence is true."""
    window = _project(window, monkeypatch, tmp_path)
    window._edit_footprint_draft({"drawings": _line()})
    assert window.has_pending_footprint_edits() and window.btn_fp_apply.isEnabled()
    assert window.tabs.tabToolTip(gui.TAB_PREVIEW) == DRAFT_FOOTPRINT
    window.discard_footprint_draft()
    assert not window.btn_fp_apply.isEnabled() and window.tabs.tabToolTip(gui.TAB_PREVIEW) == ""


def test_applying_the_symbol_draft_removes_the_mark(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    tab = window.symbol_tab
    tab.table.item(0, 1).setText("VCC")
    assert DRAFT in _title(window, gui.TAB_SYMBOL)
    tab.apply_button.click()
    assert not tab.has_pending_edits()
    assert DRAFT not in _title(window, gui.TAB_SYMBOL)
    # Undo after an apply starts a new draft over the applied state: marked again.
    tab.undo()
    assert tab.has_pending_edits() and DRAFT in _title(window, gui.TAB_SYMBOL)
    tab.redo()
    assert not tab.has_pending_edits() and DRAFT not in _title(window, gui.TAB_SYMBOL)


def test_the_footprint_tab_is_marked_while_its_draft_is_pending(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    window._edit_footprint_draft({"drawings": _line()})
    assert window.has_pending_footprint_edits()
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW) + DRAFT
    assert "«Applica»" in window.tabs.tabToolTip(gui.TAB_PREVIEW)
    # Negative: the symbol tab holds no draft.
    assert _title(window, gui.TAB_SYMBOL) == _name(window, gui.TAB_SYMBOL)
    # Undo back to the applied state is not a draft any more.
    window._undo_footprint_drawing()
    assert not window.has_pending_footprint_edits()
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW)
    # Redo, then «Annulla».
    window._redo_footprint_drawing()
    assert DRAFT in _title(window, gui.TAB_PREVIEW)
    window.discard_footprint_draft()
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW)
    assert window.tabs.tabToolTip(gui.TAB_PREVIEW) == ""


def test_applying_the_footprint_draft_turns_the_draft_mark_into_the_file_mark(window, monkeypatch, tmp_path):
    """«Applica» saves the draft; until the .kicad_mod is rewritten the FILE is behind, and the tab says that."""
    window = _project(window, monkeypatch, tmp_path)
    window._edit_footprint_draft({"drawings": _line()})
    assert DRAFT in _title(window, gui.TAB_PREVIEW) and STALE not in _title(window, gui.TAB_PREVIEW)
    assert window.apply_footprint_draft()
    assert DRAFT not in _title(window, gui.TAB_PREVIEW)
    # The rewrite is replaced by a no-op in this test: the applied edit is not in the file.
    window._fp_file_stale = True
    window._refresh_output_actions()
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW) + STALE
    assert window.tabs.tabToolTip(gui.TAB_PREVIEW) == window._footprint_pending_block()[1]
    # Negative: the file caught up.
    window._fp_file_stale = False
    window._refresh_output_actions()
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW)


def test_a_footprint_file_behind_the_parameters_marks_the_footprint_tab(window, monkeypatch, tmp_path):
    """The real alignment block: one more column in the fields than in the .kicad_mod on disk."""
    window = _project(window, monkeypatch, tmp_path)
    window.field_cols.setValue(window.field_cols.value() + 1)
    # No hub call here: the mark must follow the edit by itself (review 2026-11-18, finding 1).
    _settle(window)
    block = window._footprint_alignment_block()
    assert block is not None and block[0] == "footprint_pads"
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW) + STALE
    assert window.tabs.tabToolTip(gui.TAB_PREVIEW) == block[1], "the tooltip is the block's reason, remedy included"
    # Negative: back to the written parameters, the mark goes.
    window.field_cols.setValue(window.field_cols.value() - 1)
    _settle(window)
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW)
    assert window.tabs.tabToolTip(gui.TAB_PREVIEW) == ""


#: One parameter of each kind the footprint block reads, with the code its change must raise:
#: pad count, pad geometry and body outline, each through its own state object.
@pytest.mark.parametrize("field, step, code", [
    ("field_rows", 1, "footprint_pads"), ("field_pitch", 0.5, "footprint_pads"),
    ("field_row_spacing", 0.5, "footprint_pads"), ("field_pad", 0.2, "footprint_pads"),
    ("field_drill", 0.1, "footprint_pads"), ("field_body_length", 1.0, "footprint_outline"),
    ("field_body_width", 1.0, "footprint_outline"), ("field_body_offset_x", 0.5, "footprint_outline")])
def test_every_parameter_the_footprint_is_compared_with_marks_the_tab_by_itself(window, monkeypatch, tmp_path,
                                                                                 field, step, code):
    window = _project(window, monkeypatch, tmp_path)
    state = getattr(window, field)
    before = state.value()
    state.setValue(before + step)
    _settle(window)
    block = window._footprint_alignment_block()
    assert block is not None and block[0] == code, "the parameter is one the block reads"
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW) + STALE
    state.setValue(before)
    _settle(window)
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW)


@pytest.mark.parametrize("change", [
    lambda window: window.field_body_height.setValue(window.field_body_height.value() + 1.0),
    lambda window: window.field_pin_length_3d.setValue(window.field_pin_length_3d.value() + 1.0),
    lambda window: window._on_header_pins_toggled(not window._show_pins_3d()),
    lambda window: window._on_pcb_thickness_edited(window.field_cast_pcb.value() + 0.4)],
    ids=["body height", "3D pin length", "pins in the model", "PCB thickness"])
def test_a_change_of_what_the_step_is_built_from_refreshes_the_step_tab_by_itself(window, monkeypatch, tmp_path,
                                                                                 change):
    """The STEP block needs a built model; what is under test is that the change REACHES the titles.

    The block is made to follow the model revision, which every such change
    increments (`_invalidate_generated_mesh`): stale exactly after a change.
    """
    window = _project(window, monkeypatch, tmp_path)
    built = window._model_revision
    for name in ("_footprint_pending_block", "_footprint_alignment_block", "_symbol_alignment_block"):
        monkeypatch.setattr(window, name, lambda: None)
    monkeypatch.setattr(window, "_step_alignment_block",
                        lambda: ("step_body", "STEP reason") if window._model_revision != built else None)
    window._refresh_output_actions()
    assert _title(window, gui.TAB_MODEL_3D) == _name(window, gui.TAB_MODEL_3D), "negative: nothing changed yet"
    change(window)
    assert window._model_revision != built
    _settle(window)
    assert _title(window, gui.TAB_MODEL_3D) == _name(window, gui.TAB_MODEL_3D) + STALE
    assert window.tabs.tabToolTip(gui.TAB_MODEL_3D) == "STEP reason"


def test_a_burst_of_parameter_steps_is_one_refresh(window, monkeypatch, tmp_path):
    """A held spin arrow: every step restarts the wait, the hub runs once when the burst ends."""
    window = _project(window, monkeypatch, tmp_path)
    QTest.qWait(window._FP_CHECKS_DELAY_MS * 2)
    calls = []
    real = window._refresh_output_actions
    monkeypatch.setattr(window, "_refresh_output_actions", lambda: (calls.append(1), real())[1])
    for step in range(1, 13):
        window.field_pitch.setValue(2.54 + 0.01 * step)
        QTest.qWait(5)  # the event loop turns between the steps, as between key repeats
    assert calls == [], "no refresh inside the burst"
    _settle(window)
    assert calls == [1]
    assert STALE in _title(window, gui.TAB_PREVIEW)
    # Negative: a value set to itself is not a change and schedules nothing.
    window.field_pitch.setValue(window.field_pitch.value())
    assert not window._output_refresh_timer.isActive()


def test_a_parameter_step_never_postpones_a_refresh_already_due(window, monkeypatch, tmp_path):
    """A worker's end asks for the next event-loop turn; a parameter edit right after must not delay it."""
    window = _project(window, monkeypatch, tmp_path)
    QTest.qWait(window._FP_CHECKS_DELAY_MS * 2)
    window._schedule_output_refresh()
    window.field_pitch.setValue(window.field_pitch.value() + 0.5)
    assert window._output_refresh_timer.interval() == 0
    # The other way round: the sooner request wins over a waiting debounce.
    _settle(window)
    window.field_pitch.setValue(window.field_pitch.value() + 0.5)
    assert window._output_refresh_timer.interval() == window._FP_CHECKS_DELAY_MS
    window._schedule_output_refresh()
    assert window._output_refresh_timer.interval() == 0
    _settle(window)


# ── The gate never answers from a remembered block (finding 4) ──────────

def test_the_gate_sees_an_alignment_change_between_two_evaluations(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    assert window._kicad_block_now() is None and window._kicad_block() is None
    window._fp_file_stale = True  # no refresh in between
    assert window._kicad_block_now()[0] == "footprint_pending_write"
    assert window._kicad_block()[0] == "footprint_pending_write"
    window._fp_file_stale = False
    assert window._kicad_block_now() is None, "negative: the change back is seen too"


def test_the_gate_does_not_read_a_block_remembered_by_a_running_refresh(window, monkeypatch, tmp_path):
    """Inside a refresh the tab titles reuse the gate's blocks; the gate itself evaluates them again."""
    window = _project(window, monkeypatch, tmp_path)
    window._output_refresh_memo = {}
    try:
        assert window._kicad_block_now() is None
        assert window._memo_alignment_block("footprint_pending") is None
        window._fp_file_stale = True
        assert window._kicad_block_now()[0] == "footprint_pending_write", "evaluated, not remembered"
        # The titles' reading is the one the gate just left: one evaluation serves both.
        evaluated = []
        monkeypatch.setattr(window, "_footprint_pending_block", lambda: evaluated.append(1))
        assert window._memo_alignment_block("footprint_pending")[0] == "footprint_pending_write"
        assert evaluated == []
    finally:
        window._output_refresh_memo = None
        window._fp_file_stale = False


@pytest.mark.parametrize("block, tab", [
    ("_footprint_pending_block", gui.TAB_PREVIEW), ("_footprint_alignment_block", gui.TAB_PREVIEW),
    ("_symbol_alignment_block", gui.TAB_SYMBOL), ("_step_alignment_block", gui.TAB_MODEL_3D)])
def test_each_stale_code_marks_its_own_tab_and_no_other(window, monkeypatch, tmp_path, block, tab):
    window = _project(window, monkeypatch, tmp_path)
    for name in ("_footprint_pending_block", "_footprint_alignment_block",
                 "_symbol_alignment_block", "_step_alignment_block"):
        monkeypatch.setattr(window, name, lambda: None)
    for code in window.TAB_STALE_CODES[tab]:
        if block == "_footprint_pending_block" and code != "footprint_pending_write":
            continue
        if block == "_footprint_alignment_block" and code == "footprint_pending_write":
            continue
        monkeypatch.setattr(window, block, lambda code=code: (code, "reason of " + code))
        window._refresh_output_actions()
        for other in MARKED_TABS:
            expected = _name(window, other) + (STALE if other == tab else "")
            assert _title(window, other) == expected, code
            assert window.tabs.tabToolTip(other) == ("reason of " + code if other == tab else "")
    # Every code of the table was driven through one of the four blocks.
    assert set(sum(window.TAB_STALE_CODES.values(), ())) <= set(window.KICAD_BLOCK_REMEDIES)


#: Codes an alignment block returns that do NOT mean «the file is behind the parameters», with the reason.
NOT_A_STALE_FILE = {"footprint_invalid"}  # the parameters cannot be generated at all
#: The tab that shows the file each alignment block judges.
BLOCK_TABS = {"_footprint_pending_block": gui.TAB_PREVIEW, "_footprint_alignment_block": gui.TAB_PREVIEW,
              "_symbol_alignment_block": gui.TAB_SYMBOL, "_step_alignment_block": gui.TAB_MODEL_3D}


def _codes_returned_by(function):
    """The codes a block's source returns: every `return` is None or a tuple opening with a literal code."""
    source = inspect.getsource(function)
    codes = set()
    for value in re.findall(r"^[ \t]*return\b[ \t]*(.*)$", source, re.M):
        if value.strip() == "None":
            continue
        literal = re.match(r'\(\s*"([a-z_]+)"\s*,', value)
        assert literal, f"{function.__name__}: a return whose code this test cannot read: {value!r}"
        codes.add(literal.group(1))
    return codes


def test_every_code_an_alignment_block_returns_is_known_to_the_tab_marks():
    """The converse of the guard above: a NEW code of a block fails here instead of showing no mark.

    The codes are read from the blocks' own source, not from a list kept by hand.
    """
    window_class = gui.MainWindow
    # The four blocks are exactly the ones the gate and the titles ask.
    source = inspect.getsource(window_class._alignment_block_now)
    assert set(re.findall(r"self\.(_\w+_block)\b", source)) == set(BLOCK_TABS)
    found = {}
    for name, tab in BLOCK_TABS.items():
        codes = _codes_returned_by(getattr(window_class, name))
        assert codes, name
        found.setdefault(tab, set()).update(codes)
    for tab, codes in found.items():
        marked = set(window_class.TAB_STALE_CODES[tab])
        assert codes - NOT_A_STALE_FILE == marked, (tab, codes ^ marked)
    every = set().union(*found.values())
    assert NOT_A_STALE_FILE <= every, "an exemption no block returns any more must be removed"
    assert every <= set(window_class.KICAD_BLOCK_REMEDIES), "every code names its remedy"


def test_invalid_parameters_are_not_a_stale_file(window, monkeypatch, tmp_path):
    """`footprint_invalid` says the parameters cannot be generated, not that a file is behind."""
    window = _project(window, monkeypatch, tmp_path)
    monkeypatch.setattr(window, "_footprint_alignment_block", lambda: ("footprint_invalid", "x"))
    window._refresh_output_actions()
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW)


def test_the_files_are_not_judged_while_work_is_running(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    _only_step_stale(window, monkeypatch)
    assert _title(window, gui.TAB_MODEL_3D) == _name(window, gui.TAB_MODEL_3D) + STALE
    # The same block while a worker runs: the gate says «busy», the tab says nothing.
    monkeypatch.setattr(window, "_kicad_work_busy", lambda: True)
    window._refresh_output_actions()
    assert _title(window, gui.TAB_MODEL_3D) == _name(window, gui.TAB_MODEL_3D)
    # The work ended: marked again.
    monkeypatch.setattr(window, "_kicad_work_busy", lambda: False)
    window._refresh_output_actions()
    assert _title(window, gui.TAB_MODEL_3D) == _name(window, gui.TAB_MODEL_3D) + STALE


def test_a_draft_and_a_stale_file_show_both_marks_and_both_sentences(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    for name in ("_footprint_pending_block", "_footprint_alignment_block", "_step_alignment_block"):
        monkeypatch.setattr(window, name, lambda: None)
    monkeypatch.setattr(window, "_symbol_alignment_block", lambda: ("symbol_text", "SYMBOL reason"))
    window._refresh_output_actions()
    window.symbol_tab.table.item(0, 1).setText("VCC")
    assert _title(window, gui.TAB_SYMBOL) == _name(window, gui.TAB_SYMBOL) + DRAFT + STALE
    tooltip = window.tabs.tabToolTip(gui.TAB_SYMBOL)
    assert tooltip.endswith("SYMBOL reason") and "«Applica»" in tooltip.split("\n\n")[0]


def test_the_marks_survive_a_language_change(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    _only_step_stale(window, monkeypatch)
    window.symbol_tab.table.item(0, 1).setText("VCC")
    window._edit_footprint_draft({"drawings": _line()})
    italian = {tab: _name(window, tab) for tab in gui.TAB_TITLE_KEYS}
    assert window.tabs.tabToolTip(gui.TAB_SYMBOL) == DRAFT_SYMBOL
    assert window.tabs.tabToolTip(gui.TAB_PREVIEW) == DRAFT_FOOTPRINT
    shown = {}
    for language in ("en", "de"):
        window.language_combo.setCurrentIndex(window.language_combo.findData(language))
        assert window.i18n.language == language
        for tab, source in ((gui.TAB_SYMBOL, DRAFT_SYMBOL), (gui.TAB_PREVIEW, DRAFT_FOOTPRINT)):
            tooltip = window.tabs.tabToolTip(tab)
            assert tooltip == window.i18n.text(source), "the tooltip is composed again in the new language"
            assert tooltip and tooltip != source, f"{language}: the tooltip is translated, not left in Italian"
            shown[language, tab] = tooltip
        assert _title(window, gui.TAB_MODEL_3D).endswith(STALE) and _title(window, gui.TAB_SYMBOL).endswith(DRAFT)
    assert shown["en", gui.TAB_SYMBOL] != shown["de", gui.TAB_SYMBOL], "two languages, two texts"
    # Italian back: the source sentences again.
    window.language_combo.setCurrentIndex(window.language_combo.findData("it"))
    assert window.tabs.tabToolTip(gui.TAB_SYMBOL) == DRAFT_SYMBOL
    assert window.tabs.tabToolTip(gui.TAB_PREVIEW) == DRAFT_FOOTPRINT
    assert {tab: _name(window, tab) for tab in gui.TAB_TITLE_KEYS} == italian
    window.language_combo.setCurrentIndex(window.language_combo.findData("en"))
    assert window.i18n.language == "en"
    assert _name(window, gui.TAB_SYMBOL) != italian[gui.TAB_SYMBOL], "the names are translated"
    assert _title(window, gui.TAB_PREVIEW) == _name(window, gui.TAB_PREVIEW) + DRAFT
    assert _title(window, gui.TAB_SYMBOL) == _name(window, gui.TAB_SYMBOL) + DRAFT
    assert _title(window, gui.TAB_MODEL_3D) == _name(window, gui.TAB_MODEL_3D) + STALE
    # Negative: the tabs without a state are plain names in the new language.
    for tab in (gui.TAB_PROJECT, gui.TAB_KICAD, gui.TAB_EXPORTS):
        assert _title(window, tab) == _name(window, tab)
    # And a state that ends after the switch still clears its mark.
    window.symbol_tab.cancel_button.click()
    assert _title(window, gui.TAB_SYMBOL) == _name(window, gui.TAB_SYMBOL)


def test_another_project_starts_without_marks(window, monkeypatch, tmp_path):
    window = _project(window, monkeypatch, tmp_path)
    window.symbol_tab.table.item(0, 1).setText("VCC")
    window._edit_footprint_draft({"drawings": _line()})
    assert DRAFT in _title(window, gui.TAB_SYMBOL) and DRAFT in _title(window, gui.TAB_PREVIEW)
    monkeypatch.setattr(window, "_ask_pending_edits_choice",
                        lambda editors, can_apply: window.PENDING_EDITS_DISCARD)
    window._switch_project("OTHER", window._general_project_state)
    assert window._component_name() == "OTHER"
    for tab in gui.TAB_TITLE_KEYS:
        assert _title(window, tab) == _name(window, tab)
    for tab in MARKED_TABS:
        assert window.tabs.tabToolTip(tab) == ""


def test_the_symbol_draft_is_followed_through_the_editors_own_flip_signal(window, monkeypatch, tmp_path):
    """Finding 9: the title follows `SymbolTab.draft_pending_changed`, not the state of a button."""
    window = _project(window, monkeypatch, tmp_path)
    tab = window.symbol_tab
    flips = []
    tab.draft_pending_changed.connect(flips.append)
    tab.table.item(0, 1).setText("A\tB")  # pending, but «Applica» stays off: only this signal says so
    assert flips == [True] and DRAFT in _title(window, gui.TAB_SYMBOL)
    tab.cancel_button.click()
    assert flips == [True, False] and DRAFT not in _title(window, gui.TAB_SYMBOL)
    # The slot trusts its payload: no button of the editor is read.
    source = inspect.getsource(gui.MainWindow._on_symbol_draft_signal)
    assert "cancel_button" not in source and "defaultAction" not in source


def test_the_symbol_signal_costs_nothing_while_the_state_does_not_flip(window, monkeypatch, tmp_path):
    """The editor emits on every refresh (drags included): only a flip rewrites the titles."""
    window = _project(window, monkeypatch, tmp_path)
    calls = []
    real = window._refresh_tab_titles
    monkeypatch.setattr(window, "_refresh_tab_titles", lambda **kwargs: (calls.append(kwargs), real(**kwargs)))
    tab = window.symbol_tab
    tab.table.item(0, 1).setText("VCC")
    flips = [call for call in calls if call == {"reread_files": False}]
    assert len(flips) == 1, "the first edit flips the draft state once"
    tab.table.item(0, 1).setText("VDD")
    tab.table.item(1, 1).setText("GND")
    assert [call for call in calls if call == {"reread_files": False}] == flips, "still a draft: nothing rewritten"


@pytest.mark.parametrize("change", [
    lambda window: window.group_castellated.setChecked(True),
    lambda window: window._set_project_option("include_nc_pins", not window._include_nc_pins()),
    lambda window: window.field_cast_body_length.setValue(window.field_cast_body_length.value() + 1.0)],
    ids=["castellated sides", "generation option", "castellated body"])
def test_the_writers_that_bypass_the_state_listener_schedule_the_refresh_too(window, monkeypatch, tmp_path, change):
    """Sides and options are not `BoundedValue` fields: their own sinks ask for the same coalesced refresh.

    `_settle` also proves the refresh does not ask for itself again: a hub
    that scheduled the hub would keep the timer running for ever.
    """
    window = _project(window, monkeypatch, tmp_path)
    QTest.qWait(window._FP_CHECKS_DELAY_MS * 2)
    calls = []
    real = window._refresh_output_actions
    monkeypatch.setattr(window, "_refresh_output_actions", lambda: (calls.append(1), real())[1])
    assert not window._output_refresh_timer.isActive(), "negative: nothing changed, nothing scheduled"
    change(window)
    _settle(window)
    assert calls == [1]
    QTest.qWait(window._FP_CHECKS_DELAY_MS * 2)
    assert calls == [1] and not window._output_refresh_timer.isActive()
