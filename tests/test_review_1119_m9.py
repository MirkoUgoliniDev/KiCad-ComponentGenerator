"""@brief Fixes of the read-only review of round M8 (pad modals, recovery edge cases, test gaps).

Each finding is pinned with a positive and a negative case that differ
structurally:

- finding 1: every pad path that reads the package (and a pad index) before
  a modal drops the answer when the package was replaced while the modal was
  open -- the pad dialog, the «Numero già usato» question, «Crea serie…»,
  the pad menu and the stale-draft question -- with one toast naming the
  modal; the same package (or the pad dialog's own nested «Pad esposto…»
  edit, which only changes the treatments) still gets the answer.
  `_edit_footprint_draft` checks the treatments it re-derives for new pads
  with the writer, so pads checked on another package never reach a
  package they do not build on;
- finding 5: a draft without pads whose treatments belong to another package
  gets a complete sentence naming «Scarta bozza»; unreadable draft
  treatments replaced by the open package's are said in the log; the
  recovery state's own writer check covers what `_exposed_pads_refusal`
  would judge (why the second check could be removed);
- finding 6: `_checked_pad_edit` reached at window level through «Rinumera
  pad…» (a small pad renumbered into the treated number), through
  «Crea serie…» and through R (turn); «detached» is not logged when both
  lands follow or one is deleted;
- finding 4 (coordinator decision): the technical line of the missing
  IPC-7351 values -- placeholder citation, repository path -- reaches the
  DEBUG level of `logging` only, once per session and content, never the
  user's log; with every value transcribed nothing is recorded.
No AI, no network, no FreeCAD, no VTK.
"""
import logging
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QPoint  # noqa: E402
from PyQt6.QtWidgets import QDialog, QLineEdit, QMessageBox  # noqa: E402

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows, ThermalVias  # noqa: E402
from kicadgen.core.package_geometry import PackageGeometry  # noqa: E402
from kicadgen.generators.package import build_package  # noqa: E402
from kicadgen.gui import canvas_menus  # noqa: E402
from kicadgen.gui.footprint_pad_dialogs import PadArrayDialog  # noqa: E402
from test_exposed_pad_gui import EP, TREATMENT, _ep_index, ep  # noqa: E402,F401
from test_footprint_pad_drag import PINS, _show  # noqa: E402
from test_review_1119_w5a import REMEDY, _draft_form, _log  # noqa: E402

#: The toast of an answer dropped because the package changed (Italian source, the part before the title).
CHANGED = "Il package è cambiato mentre era aperta la finestra"


def _replace_package(window):
    """What an analysis finishing during a modal does: another package object, with other contents."""
    window.package_geometry = replace(window.package_geometry, family="soic")
    return window.package_geometry


def _modal(window, monkeypatch, handle):
    """Answer every modal through `handle(dialog)`, which returns what `_run_modal` returns."""
    monkeypatch.setattr(window, "_run_modal", handle)


def _spy_checked_pad_edit(window, monkeypatch):
    """Record each (package, pins) `_checked_pad_edit` is asked about, and whether it refused."""
    calls = []
    original = window._checked_pad_edit

    # CONTRACT CHANGED (re-review of 2026-11-21, R2-M1): the check takes the
    # edit's own index map as an optional third argument, passed through.
    def spy(package, pins, index_map=None):
        try:
            result = original(package, pins, index_map)
        except ValueError:
            calls.append((package, list(pins), False))
            raise
        calls.append((package, list(pins), True))
        return result
    monkeypatch.setattr(window, "_checked_pad_edit", spy)
    return calls


# ── Finding 1: answers of modals opened on a replaced package ─────────────

@pytest.mark.parametrize("replaced", [True, False])
def test_the_pad_dialog_answer_follows_only_its_package(ep, monkeypatch, replaced):
    window = ep
    seen = []

    def answer(dialog):
        dialog.findChild(QLineEdit, "pad_number").setText("9")
        if replaced:
            seen.append(_replace_package(window))
        dialog.accept()
        return QDialog.DialogCode.Accepted
    _modal(window, monkeypatch, answer)
    window._edit_package_pad(0)
    if replaced:
        assert window.package_geometry is seen[0] and window.package_geometry.pins[0].number == "1"
        assert window.toasts and f"{CHANGED} «Modifica pad 1»" in window.toasts[-1][1]
    else:
        # Negative: the same package takes the answer.
        assert window.package_geometry.pins[0].number == "9" and not window.toasts


def test_the_pad_dialog_own_exposed_pad_edit_is_not_a_replaced_package(ep, monkeypatch):
    """The nested «Pad esposto…» rebinds the package to a copy with new treatments: the pad answer still applies."""
    window = ep
    fewer = replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.65))

    def answer(dialog):
        assert window._edit_footprint_draft({"package_exposed_pads": (fewer,)})
        dialog.findChild(QLineEdit, "pad_number").setText("9")
        dialog.accept()
        return QDialog.DialogCode.Accepted
    _modal(window, monkeypatch, answer)
    window._edit_package_pad(0)
    assert window.package_geometry.pins[0].number == "9" and window.package_geometry.exposed_pads == (fewer,)
    assert not window.toasts


@pytest.mark.parametrize("replaced", [True, False])
def test_the_shared_number_question_answered_after_a_replacement_changes_nothing(ep, monkeypatch, replaced):
    window = ep
    seen = []

    def answer(box):
        assert isinstance(box, QMessageBox) and box.windowTitle() == "Numero già usato"
        if replaced:
            seen.append(_replace_package(window))
        return QMessageBox.StandardButton.Yes
    _modal(window, monkeypatch, answer)
    result = window._set_package_pads_fields([0], {"number": "2"})
    if replaced:
        assert not result and window.package_geometry is seen[0]
        assert [pin.number for pin in window.package_geometry.pins[:2]] == ["1", "2"]
        assert f"{CHANGED} «Numero già usato»" in window.toasts[-1][1]
    else:
        assert result and [pin.number for pin in window.package_geometry.pins[:2]] == ["2", "2"]


@pytest.mark.parametrize("replaced", [True, False])
def test_the_array_dialog_answer_follows_only_its_package(ep, monkeypatch, replaced):
    window = ep
    count = len(window.package_geometry.pins)

    def answer(dialog):
        assert isinstance(dialog, PadArrayDialog)
        dialog.pitch_x.setValue(-2.0)                       # one copy 2 mm to the left, on free board
        if replaced:
            _replace_package(window)
        dialog.accept()
        accepted = dialog.result() == QDialog.DialogCode.Accepted.value
        return QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected
    _modal(window, monkeypatch, answer)
    result = window._show_pad_array_dialog(0)
    if replaced:
        assert not result and len(window.package_geometry.pins) == count
        assert f"{CHANGED} «Crea serie di pad»" in window.toasts[-1][1]
    else:
        assert result and len(window.package_geometry.pins) == count + 1


@pytest.mark.parametrize("replaced", [True, False])
def test_the_pad_menu_command_follows_only_its_package(ep, monkeypatch, replaced):
    window = ep
    count = len(window.package_geometry.pins)

    def chosen(_menu, _keys, _pos):
        if replaced:
            _replace_package(window)
        return canvas_menus.DELETE
    monkeypatch.setattr(canvas_menus, "exec_element_menu", chosen)
    window._footprint_pad_context_menu(0, QPoint(0, 0))
    if replaced:
        assert len(window.package_geometry.pins) == count, "no pad of the new package deleted"
        assert "mentre il menu del pad era aperto" in window.toasts[-1][1]
    else:
        assert len(window.package_geometry.pins) == count - 1


@pytest.mark.parametrize("replaced", [True, False])
def test_the_stale_draft_question_answered_after_a_replacement_recovers_nothing(ep, monkeypatch, replaced):
    window = ep
    moved = list(window.package_geometry.pins)
    moved[0] = replace(moved[0], x_mm=moved[0].x_mm - 0.5)
    form = _draft_form(window, pins=moved)
    window._fp_recoverable, window._fp_recoverable_source = form, "main"
    monkeypatch.setattr(window, "_kept_draft_predates", lambda _draft: True)
    seen = []

    def ask():
        if replaced:
            seen.append(_replace_package(window))
        return "replace"
    monkeypatch.setattr(window, "_ask_stale_footprint_draft_pads", ask)
    window.recover_footprint_draft()
    if replaced:
        assert window.package_geometry is seen[0] and window.package_geometry.pins[0] == PINS[0]
        assert window._fp_recoverable is form, "the draft is still offered"
        assert "la bozza non è stata recuperata" in window.toasts[-1][1]
    else:
        assert window.package_geometry.pins[0] == moved[0] and window._fp_recoverable is None


def test_pads_checked_on_another_package_are_checked_again_on_the_open_one(ep):
    """`_edit_footprint_draft` judges the treatments `_rebind_package_pins` will derive, whoever checked before."""
    window = ep
    before = window.package_geometry
    pins = list(before.pins)
    index = _ep_index(window)
    pins[index] = replace(pins[index], pad_length_mm=0.4, pad_width_mm=0.4)
    # Checked on a package without treatments (as a caller that read the package before a modal): it passes.
    window._checked_pad_edit(replace(before, exposed_pads=None), pins)
    assert not window._edit_footprint_draft({"package_pins": pins})
    assert window.package_geometry is before and "via termica" in window.toasts[-1][1]
    assert REMEDY in window.toasts[-1][1]
    build_package(window.package_geometry)
    # Negative: pads the open package's treatments still build on are taken.
    pins[index] = replace(pins[index], pad_length_mm=3.2, pad_width_mm=3.2)
    assert window._edit_footprint_draft({"package_pins": pins})
    build_package(window.package_geometry)


# ── Finding 5: recovery edge cases ───────────────────────────────────────

def test_a_draft_without_pads_of_another_package_gets_a_complete_sentence(ep):
    window = ep
    changed = replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.65))
    form = _draft_form(window, exposed=(changed,))
    form["package_pins"] = None
    form["package_identity"] = ["soic", "body_center", "top", 0.0, False]
    state, refusal = window._footprint_recovery_state(form)
    assert state["package_exposed_pads"] == (TREATMENT,)
    assert refusal == window._other_package_treatments_text()
    assert not refusal.startswith("Anche") and "«Scarta bozza»" in refusal
    # Negative: the same package's draft without pads takes its treatments, nothing to say.
    form["package_identity"] = window._package_identity(window.package_geometry)
    state, refusal = window._footprint_recovery_state(form)
    assert state["package_exposed_pads"] == (changed,) and refusal == ""


@pytest.mark.parametrize("readable", [False, True])
def test_unreadable_draft_treatments_replaced_by_the_open_ones_are_logged(ep, monkeypatch, readable):
    window = ep
    moved = list(window.package_geometry.pins)
    moved[0] = replace(moved[0], x_mm=moved[0].x_mm - 0.5)
    treatment = (replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.65)) if readable
                 else replace(TREATMENT, number="77"))           # names no pad: refused by the validation
    window._fp_recoverable = _draft_form(window, pins=moved, exposed=(treatment,))
    window._fp_recoverable_source = "main"
    monkeypatch.setattr(window, "_kept_draft_predates", lambda _draft: False)
    window.recover_footprint_draft()
    assert window.package_geometry.pins[0] == moved[0], "the draft's pads are taken either way"
    line = "sono stati sostituiti da quelli del package aperto"
    if readable:
        assert window.package_geometry.exposed_pads == (treatment,) and line not in _log(window)
    else:
        assert window.package_geometry.exposed_pads == (TREATMENT,) and line in _log(window)
        assert "«Pad esposto…»" in _log(window)


def test_the_recovery_state_covers_the_writer_check_of_the_draft_edit(ep):
    """Why `recover_footprint_draft` needs no second check: a state given without refusal never fails it."""
    window = ep
    index = _ep_index(window)
    moved = list(window.package_geometry.pins)
    moved[0] = replace(moved[0], x_mm=moved[0].x_mm - 0.5)
    shrunk = list(window.package_geometry.pins)
    shrunk[index] = replace(shrunk[index], pad_length_mm=0.4, pad_width_mm=0.4)
    fewer = replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.65))
    forms = [_draft_form(window, pins=moved), _draft_form(window, pins=moved, exposed=(fewer,)),
             _draft_form(window, exposed=(fewer,)), _draft_form(window, pins=shrunk)]
    for form in list(forms):
        bodied = dict(form, package_body=[14.0, 9.0])
        forms.append(bodied)
    outcomes = []
    for form in forms:
        state, refusal = window._footprint_recovery_state(form)
        outcomes.append(bool(refusal))
        if not refusal:
            assert window._exposed_pads_refusal(state) == "", form
    # Both kinds are present: the property is not vacuous.
    assert True in outcomes and False in outcomes


# ── Finding 6: the shared check reached at window level ──────────────────

def test_renumbering_a_small_pad_into_the_treated_number_leaves_it_untreated(ep, monkeypatch):
    """Pad 1 (1.2 x 0.6 mm) renumbered «5» shares the EP's number but is not one of its lands.

    CONTRACT CHANGED (review 2026-11-21, F6-2): a treatment named its lands
    by number alone, so the renumbered pad got the EP's 0.7 mm vias, none
    fitted its 0.6 mm side, and the renumbering was refused. The treatment
    now follows the lands it names (`exposed_pads_following`): the shared
    check still runs (`calls`), passes, and the small pad stays a plain pad
    -- as the signal pin «2» beside a SOT-223 tab «2».
    """
    window = ep
    wide = ExposedPadTreatment(number="5", vias=ThermalVias(rows=2, columns=2, pitch_x_mm=1.0, pitch_y_mm=1.0,
                                                            drill_mm=0.3, diameter_mm=0.7))
    window.package_geometry = replace(window.package_geometry, exposed_pads=(wide,))
    build_package(window.package_geometry)
    calls = _spy_checked_pad_edit(window, monkeypatch)
    try:
        assert window._arm_pad_renumber(5)
        assert window._renumber_clicked((PINS[0].x_mm, PINS[0].y_mm))
        package = window.package_geometry
        assert package.pins[0].number == "5" and calls and calls[-1][2] is True
        built = build_package(package)
        vias = [pad for pad in built.pads if getattr(pad, "exposed_pad_role", None)
                and pad.exposed_pad_role[0] == "thermal_via"]
        # Every via sits on the EP (centred on the origin, 3 mm square), none on pad 1.
        assert len(vias) == 4 and all(abs(pad.at[0]) < 1.5 and abs(pad.at[1]) < 1.5 for pad in vias)
        assert "F.Paste" in built.pads[0].layers, "pad 1 keeps its own paste"
        window._cancel_footprint_drawing()
        window._undo_footprint_drawing()
        # Negative: a number no treatment names is given.
        assert window._arm_pad_renumber(6)
        assert window._renumber_clicked((PINS[0].x_mm, PINS[0].y_mm))
        assert window.package_geometry.pins[0].number == "6" and calls[-1][2] is True
        build_package(window.package_geometry)
    finally:
        window._cancel_footprint_drawing()


def test_the_array_dialog_goes_through_the_shared_check(ep, monkeypatch):
    window = ep
    calls = _spy_checked_pad_edit(window, monkeypatch)
    messages = []

    def answer(dialog, pitch):
        dialog.pitch_x.setValue(pitch)
        dialog.accept()
        messages.append(dialog.message.text())
        accepted = dialog.result() == QDialog.DialogCode.Accepted.value
        return QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected
    count = len(window.package_geometry.pins)
    # A copy 6 mm to the right of pad 1 lands on pad 2: refused by the same check.
    _modal(window, monkeypatch, lambda dialog: answer(dialog, 6.0))
    assert not window._show_pad_array_dialog(0)
    assert len(window.package_geometry.pins) == count and calls and calls[-1][2] is False and messages[-1]
    # Negative: on free board the array is added, checked with the treated package, and builds.
    _modal(window, monkeypatch, lambda dialog: answer(dialog, -2.0))
    assert window._show_pad_array_dialog(0)
    assert len(window.package_geometry.pins) == count + 1 and calls[-1][2] is True
    assert calls[-1][0].exposed_pads == (TREATMENT,)
    assert window.package_geometry.exposed_pads == (TREATMENT,)
    build_package(window.package_geometry)


def test_a_turn_goes_through_the_shared_check(window, qapp, monkeypatch):
    """A treated rectangular EP turns with its grid (the writer lays it in the land's frame); a turn into an overlap is refused."""
    flat = replace(EP, pad_length_mm=3.0, pad_width_mm=1.0)
    # Left of the EP (x -5.6..-1.6 mm); turned, it spans y -2.6..1.4 mm and crosses pad 1.
    long_pad = replace(EP, number="6", x_mm=-3.6, y_mm=-0.6, pad_length_mm=4.0, pad_width_mm=0.4)
    treatment = ExposedPadTreatment(number="5", vias=ThermalVias(rows=1, columns=3, pitch_x_mm=1.0, pitch_y_mm=1.0,
                                                                 drill_mm=0.2, diameter_mm=0.5))
    package = PackageGeometry(family="qfn", body_length_mm=15, body_width_mm=10,
                              pins=list(PINS) + [flat, long_pad], exposed_pads=(treatment,))
    window = _show(window, qapp, monkeypatch, package)
    window.toasts = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: window.toasts.append((title, body)))
    calls = _spy_checked_pad_edit(window, monkeypatch)
    ep_index, long_index = len(PINS), len(PINS) + 1
    assert window._turn_package_pads([ep_index], counter_clockwise=True)
    assert calls[-1][2] is True and window.package_geometry.exposed_pads == (treatment,)
    built = build_package(window.package_geometry)
    vias = [pad for pad in built.pads if getattr(pad, "exposed_pad_role", None) and pad.pad_type == "thru_hole"]
    xs = {round(pad.at[0], 6) for pad in vias}
    assert len(vias) == 3 and len(xs) == 1, "the via row turned with the land"
    # Negative: the long pad turned crosses pad 1: refused by the same check, nothing changes.
    before = window.package_geometry
    assert not window._turn_package_pads([long_index], counter_clockwise=True)
    assert window.package_geometry is before and calls[-1][2] is False


def test_a_land_renumbered_with_its_partner_or_deleted_is_not_detached(window, qapp, monkeypatch):
    """Window-level negative of «detached»: both lands follow (renamed), or one is deleted (kept)."""
    left, right = replace(EP, x_mm=-0.8, pad_length_mm=1.4), replace(EP, x_mm=0.8, pad_length_mm=1.4)
    treatment = ExposedPadTreatment(number="5", paste=PasteWindows(rows=1, columns=1, coverage=0.5))
    package = PackageGeometry(family="qfn", body_length_mm=15, body_width_mm=10, pins=list(PINS) + [left, right],
                              exposed_pads=(treatment,))
    window = _show(window, qapp, monkeypatch, package)
    pins = list(window.package_geometry.pins)
    pins[len(PINS)] = replace(pins[len(PINS)], number="6")
    pins[len(PINS) + 1] = replace(pins[len(PINS) + 1], number="6")
    assert window._edit_footprint_draft({"package_pins": pins})
    assert "segue il pad, ora numerato 6" in _log(window)
    assert "non fa più parte del pad esposto" not in _log(window)
    assert [t.number for t in window.package_geometry.exposed_pads] == ["6"]
    window._undo_footprint_drawing()
    assert window._delete_package_pads([len(PINS)])
    assert "non fa più parte del pad esposto" not in _log(window)
    assert window.package_geometry.exposed_pads == (treatment,)


# ── Finding 4: the IPC-7351 technical line at diagnostic level only ──────

@pytest.mark.parametrize("transcribed", [False, True])
def test_the_ipc_technical_line_reaches_the_debug_log_only(window, monkeypatch, caplog, transcribed):
    """Missing table values: one DEBUG record with the citation and the file, nothing in the user's log.

    Negative: with every value transcribed (the calculator tests' FAKE tables, invented values) there is
    nothing to record -- the record follows the missing values, not the refresh.
    """
    from kicadgen.gui.ipc_land_dialog import TABLES_FILE
    from test_ipc7351_panel import _package
    from tests.ipc7351_fakes import FAKE_TABLES
    logged = []
    monkeypatch.setattr(window, "_append_log", logged.append)
    if transcribed:
        monkeypatch.setattr(window, "_ipc_tables", lambda: FAKE_TABLES)
    window._ipc_details_logged = set()
    window.package_geometry = _package()
    caplog.set_level(logging.DEBUG, logger="kicadgen.gui.ipc_land_dialog")
    window._refresh_ipc_panel()
    window._refresh_ipc_panel()
    records = [record for record in caplog.records if record.name == "kicadgen.gui.ipc_land_dialog"]
    assert not [record for record in records if record.levelno > logging.DEBUG], "diagnostics only"
    assert not [line for line in logged if TABLES_FILE in line or "§?" in line], logged
    if transcribed:
        assert records == []
    else:
        status = window._ipc_status()
        assert len(records) == 1, "once per session and content, not at every refresh"
        message = records[0].getMessage()
        assert TABLES_FILE in message and status.first_citation in message and status.first_missing in message
