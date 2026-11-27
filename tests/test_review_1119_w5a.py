"""@brief Fixes of the read-only review of round W5a (exposed pad GUI, STEP-tab overlay and panel, IPC status).

Each finding is pinned with a positive and a negative case that differ
structurally:

- H1: a recovered draft brings back its exposed-pad treatments only when its
  pads are taken too (same package); a draft of ANOTHER package, a draft
  whose pads are refused, and «Riprendi senza i pad» keep the open package's
  treatments and say so in the same log line;
- M2: every pad edit is checked with the writer's exposed-pad layout, so a
  land shrunk under its vias is refused with the writer's reason and the
  remedy naming «Pad esposto…»; an edit that still builds goes through;
- M3: the «Pad esposto…» answer is dropped when the package changed while
  the dialog was open, and `_edit_footprint_draft` refuses treatments that do
  not validate or build on the package they are applied to;
- L5: a land of a split EP renumbered alone is reported as detached;
- L6: the proposed via grid fits small lands (fewer vias, down to one),
  judged on every land of a split EP.
The STEP-tab findings (L4, L9, L10) are in tests/test_review_1119_w5a_step.py.
No AI, no network, no FreeCAD, no VTK.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QDialog  # noqa: E402

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows, ThermalVias  # noqa: E402
from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.generators.package import build_package  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.footprint_pad_dialogs import (ExposedPadDialog, exposed_pad_build_error,  # noqa: E402
                                                exposed_pads_following, proposed_via_count_and_pitch)
from test_exposed_pad_gui import EP, TREATMENT, _answer, _ep_index, ep, identity  # noqa: E402,F401
from test_footprint_pad_drag import PINS  # noqa: E402

#: The sentence a recovery adds when the draft's treatments are set aside (Italian source).
KEPT = "Anche i trattamenti del pad esposto della bozza non sono stati ripresi"
#: The remedy of a pad edit the writer's exposed-pad layout refuses (Italian source).
REMEDY = "«Pad esposto…»"


def _log(window):
    return " | ".join(str(line) for line in window._log_lines)


# ── H1: recovered treatments follow the pad decision ─────────────────────

def _draft_form(window, pins=None, exposed=None):
    """The recovery JSON form of the window's package with other pads and/or treatments."""
    state = dict(window._footprint_edit_state())
    if pins is not None:
        state["package_pins"] = list(pins)
    if exposed is not None:
        state["package_exposed_pads"] = exposed
    return window._footprint_state_json(state)


def test_a_draft_of_another_package_keeps_the_open_package_treatments(ep):
    """The reviewer's case: a QFN draft (EP «5» with 4 windows) recovered onto a SOIC whose «5» is a signal pad."""
    window = ep
    added = replace(EP, number="6", x_mm=4.5, pad_length_mm=0.5, pad_width_mm=0.5)
    form = _draft_form(window, pins=list(window.package_geometry.pins) + [added])
    signal = [PinSpec(number=str(i + 1), x_mm=-4.0 + 2.0 * i, y_mm=-2.0, pad_length_mm=1.2, pad_width_mm=0.4,
                      shape="rect", pad_type="smd") for i in range(5)]
    window.package_geometry = PackageGeometry(family="soic", body_length_mm=12, body_width_mm=8, pins=signal)
    state, refusal = window._footprint_recovery_state(form)
    assert state["package_pins"] == signal, "another package's pads are refused"
    assert state["package_exposed_pads"] is None, "and so are its treatments: pad 5 keeps its own paste"
    assert "altro package" in refusal and KEPT in refusal, "said in the same log line"
    built = build_package(replace(window.package_geometry, exposed_pads=state["package_exposed_pads"]))
    assert not [pad for pad in built.pads if getattr(pad, "exposed_pad_role", None)]


def test_a_draft_of_the_same_package_brings_its_treatments_back(ep):
    """Positive counterpart: the same package's draft gives its pads AND its treatments, nothing said."""
    window = ep
    changed = replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.65))
    moved = list(window.package_geometry.pins)
    moved[0] = replace(moved[0], x_mm=moved[0].x_mm - 0.5)
    state, refusal = window._footprint_recovery_state(_draft_form(window, pins=moved, exposed=(changed,)))
    assert refusal == "" and state["package_pins"] == moved and state["package_exposed_pads"] == (changed,)


def test_pads_that_do_not_rebuild_take_no_treatment_either(ep):
    window = ep
    form = _draft_form(window, exposed=(replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.6)),))
    form["package_pins"] = [{"number": "1"}]          # no footprint can be built from this
    state, refusal = window._footprint_recovery_state(form)
    assert "non formano un footprint valido" in refusal and KEPT in refusal
    assert state["package_exposed_pads"] == (TREATMENT,)


def test_draft_treatments_the_writer_refuses_keep_the_draft_offered(ep):
    """Draft pads with a land shrunk under its vias: neither pads nor treatments are taken (never consumed)."""
    window = ep
    pins = list(window.package_geometry.pins)
    index = _ep_index(window)
    pins[index] = replace(pins[index], pad_length_mm=0.4, pad_width_mm=0.4)
    state, refusal = window._footprint_recovery_state(_draft_form(window, pins=pins))
    assert "non formano un footprint valido" in refusal and "via termica" in refusal
    assert state["package_pins"] == list(window.package_geometry.pins)
    assert state["package_exposed_pads"] == (TREATMENT,)


@pytest.mark.parametrize("answer", ["rest", "replace"])
def test_resume_without_pads_keeps_the_current_treatments(ep, monkeypatch, answer):
    window = ep
    changed = replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.65))
    moved = list(window.package_geometry.pins)
    moved[0] = replace(moved[0], x_mm=moved[0].x_mm - 0.5)
    window._fp_recoverable = _draft_form(window, pins=moved, exposed=(changed,))
    window._fp_recoverable_source = "main"
    monkeypatch.setattr(window, "_kept_draft_predates", lambda _draft: True)
    monkeypatch.setattr(window, "_ask_stale_footprint_draft_pads", lambda: answer)
    window.recover_footprint_draft()
    package = window.package_geometry
    if answer == "rest":
        assert package.exposed_pads == (TREATMENT,) and package.pins[0] == PINS[0]
        assert KEPT in _log(window)
    else:
        # Negative: «Sostituisci i pad» takes the draft's pads and treatments together.
        assert package.exposed_pads == (changed,) and package.pins[0] == moved[0]
        assert KEPT not in _log(window)


# ── M2: pad edits checked with the writer ────────────────────────────────

def test_a_land_shrunk_under_its_vias_is_refused_with_the_writer_reason(ep, monkeypatch):
    """The reviewer's probe: a 0.4 x 0.4 resize validated but no longer built."""
    window = ep
    warnings = []
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda _parent, _title, text, *a, **k: warnings.append(text))
    before = window.package_geometry
    assert not window._apply_package_pad_dialog(_ep_index(window), "rect", 0.4, 0.4, None, (0.0, 0.0))
    assert window.package_geometry is before, "nothing changed"
    assert warnings and "nessuna via termica entra" in warnings[-1] and REMEDY in warnings[-1]
    build_package(window.package_geometry)
    # Negative: a resize the vias still fit goes through, and builds.
    assert window._apply_package_pad_dialog(_ep_index(window), "rect", 3.2, 3.2, None, (0.0, 0.0))
    build_package(window.package_geometry)


def test_the_shared_pad_check_refuses_every_path_alike(ep):
    window = ep
    pins = list(window.package_geometry.pins)
    index = _ep_index(window)
    pins[index] = replace(pins[index], pad_length_mm=0.4, pad_width_mm=0.4)
    assert not window._validated_pads(pins, "Modifica scartata.")
    assert REMEDY in window.toasts[-1][1]
    with pytest.raises(ValueError, match="via termica"):
        window._checked_pad_edit(window.package_geometry, pins)
    # Negative: the same shrink WITHOUT a treatment is a plain pad edit.
    bare = replace(window.package_geometry, exposed_pads=None)
    assert window._checked_pad_edit(bare, pins).pins[index].pad_length_mm == 0.4


def test_exposed_pad_build_error_is_the_writer_reason():
    package = PackageGeometry(family="qfn", body_length_mm=15, body_width_mm=10, pins=list(PINS) + [EP],
                              exposed_pads=(TREATMENT,))
    assert exposed_pad_build_error(package) == ""
    small = replace(package, pins=list(PINS) + [replace(EP, pad_length_mm=0.4, pad_width_mm=0.4)])
    small.validate()                                   # what was checked before: it passes
    error = exposed_pad_build_error(small)
    with pytest.raises(ValueError) as raised:
        build_package(small)
    assert error and error == str(raised.value)


# ── M3: the dialog's answer and the draft's treatments ───────────────────

def test_an_answer_for_a_replaced_package_is_dropped(ep, monkeypatch):
    window = ep
    replaced = []

    def edit(dialog):
        dialog.paste_rows.setValue(3)
        # An analysis finishes while the modal is open: the package is replaced.
        window.package_geometry = replace(window.package_geometry, family="soic")
        replaced.append(window.package_geometry)
    _answer(window, monkeypatch, edit)
    assert not window._edit_exposed_pad(_ep_index(window))
    assert window.package_geometry is replaced[0] and window.package_geometry.exposed_pads == (TREATMENT,)
    # CONTRACT CHANGED (review M8, finding 1): one sentence for every pad modal, naming the
    # dialog by its window title («Pad esposto 5»), instead of a sentence of this dialog only.
    assert window.toasts and "era aperta la finestra «Pad esposto 5»" in window.toasts[-1][1]


def test_the_draft_refuses_treatments_that_do_not_build_or_name_no_pad(ep):
    window = ep
    before = window.package_geometry
    wide = replace(TREATMENT, vias=replace(TREATMENT.vias, diameter_mm=5.0, pitch_x_mm=6.0, pitch_y_mm=6.0))
    assert not window._edit_footprint_draft({"package_exposed_pads": (wide,)})
    assert window.package_geometry is before and "nessuna via termica entra" in window.toasts[-1][1]
    orphan = replace(TREATMENT, number="77")
    assert not window._edit_footprint_draft({"package_exposed_pads": (TREATMENT, orphan)})
    assert window.package_geometry is before
    # Negative: a treatment that builds is taken.
    fewer = replace(TREATMENT, paste=PasteWindows(rows=3, columns=3, coverage=0.65))
    assert window._edit_footprint_draft({"package_exposed_pads": (fewer,)})
    assert window.package_geometry.exposed_pads == (fewer,)


# ── L5: a land detached from a split EP ──────────────────────────────────

def test_one_land_of_a_split_ep_renumbered_alone_is_detached():
    left, right = replace(EP, x_mm=-1.0, pad_length_mm=1.5), replace(EP, x_mm=1.0, pad_length_mm=1.5)
    kept, changes = exposed_pads_following([left, right], [replace(left, number="6"), right], (TREATMENT,), identity)
    assert kept == (TREATMENT,) and changes == [("detached", "5", "6")]
    # Negatives: both lands to one number follow it; one land deleted is not detached.
    moved, changes = exposed_pads_following([left, right], [replace(left, number="6"), replace(right, number="6")],
                                            (TREATMENT,), identity)
    assert [t.number for t in moved] == ["6"] and changes == [("renamed", "5", "6")]
    kept, changes = exposed_pads_following([left, right], [right], (TREATMENT,), identity)
    assert kept == (TREATMENT,) and changes == []


def test_the_window_logs_a_detached_land(window, qapp, monkeypatch):
    from test_footprint_pad_drag import _show
    left, right = replace(EP, x_mm=-0.8, pad_length_mm=1.4), replace(EP, x_mm=0.8, pad_length_mm=1.4)
    treatment = ExposedPadTreatment(number="5", paste=PasteWindows(rows=1, columns=1, coverage=0.5))
    package = PackageGeometry(family="qfn", body_length_mm=15, body_width_mm=10, pins=list(PINS) + [left, right],
                              exposed_pads=(treatment,))
    window = _show(window, qapp, monkeypatch, package)
    pins = list(window.package_geometry.pins)
    pins[len(PINS)] = replace(pins[len(PINS)], number="6")
    assert window._edit_footprint_draft({"package_pins": pins})
    assert "il pad ora numerato 6 non fa più parte del pad esposto 5" in _log(window)


# ── L6: the proposed via grid ────────────────────────────────────────────

def test_the_proposed_via_grid_shrinks_until_the_holes_do_not_touch():
    assert proposed_via_count_and_pitch([3.0], 2, 0.2, 0.5) == (3, 1.25), "the library's pattern, unchanged"
    assert proposed_via_count_and_pitch([0.8], 2, 0.2, 0.5) == (2, 0.3)
    count, pitch = proposed_via_count_and_pitch([0.6], 2, 0.2, 0.5)
    assert count == 1 and pitch > 0
    # A split EP: the smallest land decides for the one grid of all lands.
    assert proposed_via_count_and_pitch([3.0, 0.8], 2, 0.2, 0.5) == (2, 0.3)
    # Negative: the old proposal (3 vias at (0.8 - 0.5) / 2) is refused by the model itself.
    with pytest.raises(ValueError, match="si toccano"):
        ThermalVias(rows=3, columns=3, pitch_x_mm=0.15, pitch_y_mm=0.15, drill_mm=0.2, diameter_mm=0.5).validate()


@pytest.mark.parametrize("lands", [[replace(EP, pad_length_mm=0.8, pad_width_mm=0.8)],
                                   [EP, replace(EP, x_mm=4.0, pad_length_mm=0.8, pad_width_mm=0.8)]])
def test_ticking_the_vias_on_a_small_land_is_not_refused(qapp, lands):
    """CONTRACT CHANGED (review 2026-11-21, F6-2 and F6-3).

    A split EP is now the lands the treatment names: a NEW treatment
    proposes the largest land of the number only, so the split case opens a
    treatment that names both lands (the smallest still decides the one via
    grid). The summary is laid out after a pause: `flush_pending` shows it.
    """
    treatment = (None if len(lands) == 1 else
                 ExposedPadTreatment(number="5", paste=PasteWindows(rows=2, columns=2, coverage=0.65), lands=(0, 1)))
    dialog = ExposedPadDialog(None, lambda text: text, "5", lands, treatment, lambda _t: "")
    try:
        dialog.paste_group.setChecked(False)
        dialog.vias_group.setChecked(True)
        dialog.flush_pending()
        assert "si toccano" not in dialog.message.text()
        assert dialog.message.text() == "", dialog.message.text()
        assert (dialog.via_rows.value(), dialog.via_columns.value()) == (2, 2)
    finally:
        dialog.deleteLater()
