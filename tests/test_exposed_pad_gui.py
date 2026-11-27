"""@brief «Pad esposto…»: the exposed-pad treatment in the footprint editor (item 11's GUI, 2026-11-19).

What is pinned, each rule with a positive and a negative case that differ
structurally:

- `exposed_pads_following`: a treatment follows its lands when they are
  renumbered (a swap stays a swap), stays while an SMD land keeps its
  number, and goes when none does -- never left naming no pad;
- the dialog builds the treatment from its fields, shows the coverage and
  what gave way from the writer's own layout, and refuses (OK disabled, the
  reason in red) a treatment that yields no window or no via;
- the window applies it as ONE undo step of the footprint draft; a pad
  renumbered or deleted carries or drops the treatment in the SAME step,
  and undo brings both back; the package always validates;
- the preview draws the paste windows on the «F.Paste» layer, never as
  copper pads, and adds no selectable pad; a check finding on an added pad
  selects the EP's land, never reads a pin out of range;
- a THT pad or a header footprint refuses the command with the reason;
- the treatment survives the recovery file's JSON form.
No AI, no network, no FreeCAD.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QDialog, QDialogButtonBox  # noqa: E402

from kicadgen.core.exposed_pad import (ExposedPadTreatment, PasteWindows, ThermalVias,  # noqa: E402
                                       exposed_pad_layout)
from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog, exposed_pads_following  # noqa: E402
from kicadgen.gui.footprint_view import LAYER_ROLE, PAD_KEY_ROLE  # noqa: E402
from test_footprint_pad_drag import PINS, _show  # noqa: E402

#: The four corner pads of the drag tests plus a 3 x 3 mm exposed pad «5» in the middle.
EP = PinSpec(number="5", x_mm=0.0, y_mm=0.0, pad_length_mm=3.0, pad_width_mm=3.0, shape="rect", pad_type="smd")
#: 2 x 2 windows and 3 x 3 vias between and around them, flush with the edge (the KiCad library's pattern).
TREATMENT = ExposedPadTreatment(number="5", paste=PasteWindows(rows=2, columns=2, coverage=0.65),
                                vias=ThermalVias(rows=3, columns=3, pitch_x_mm=1.25, pitch_y_mm=1.25,
                                                 drill_mm=0.2, diameter_mm=0.5))


def identity(pin):
    """Copper identity without the number, as the window's `_pad_identity`."""
    return (pin.x_mm, pin.y_mm, pin.pad_length_mm, pin.pad_width_mm, pin.shape, pin.pad_type)


@pytest.fixture
def ep(window, qapp, monkeypatch):
    """The four SMD pads and the exposed pad «5», treated; toasts recorded."""
    package = PackageGeometry(family="qfn", body_length_mm=15, body_width_mm=10, pins=list(PINS) + [EP],
                              exposed_pads=(TREATMENT,))
    window = _show(window, qapp, monkeypatch, package)
    window.toasts = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: window.toasts.append((title, body)))
    return window


def _ep_index(window):
    return next(i for i, pin in enumerate(window.package_geometry.pins) if pin.number == "5")


# ── exposed_pads_following ───────────────────────────────────────────────

def test_a_treatment_follows_its_renumbered_land_and_a_swap_stays_a_swap():
    other = replace(EP, number="6", x_mm=10.0)
    old = [EP, other]
    swapped = [replace(EP, number="6"), replace(other, number="5")]
    treatments = (TREATMENT, replace(TREATMENT, number="6", vias=None))
    result, changes = exposed_pads_following(old, swapped, treatments, identity)
    assert [t.number for t in result] == ["6", "5"]
    assert result[0].vias is not None and result[1].vias is None, "each treatment stays on its copper"
    # CONTRACT CHANGED (review of 2026-11-21, RL1-L1): a swap was two «renamed» changes, the second naming
    # in its old meaning the number the first had just handed out; now one «exchanged» names both moves.
    assert changes == [("exchanged", ("5", "6"), ("6", "5"))]


def test_a_treatment_without_any_land_left_is_dropped_and_a_split_ep_keeps_it():
    second = replace(EP, x_mm=5.0)
    # Negative of the drop: one of two lands deleted, the number still has an SMD land.
    kept, changes = exposed_pads_following([EP, second], [EP], (TREATMENT,), identity)
    assert kept == (TREATMENT,) and changes == []
    # CONTRACT CHANGED (review 2026-11-21, P3-M1): a land still there but no longer SMD is said as
    # «not_smd», not as «dropped» (which claimed no part of the EP remained); «dropped» is kept for a land
    # deleted.
    gone, changes = exposed_pads_following([EP], [replace(EP, pad_type="thru_hole", drill_mm=0.5)],
                                           (TREATMENT,), identity)
    assert gone is None and changes == [("not_smd", "5", None)]
    dropped, changes = exposed_pads_following([EP, second], [second], (replace(TREATMENT, lands=(0,)),), identity)
    assert dropped is None and changes == [("dropped", "5", None)]


# ── The dialog ───────────────────────────────────────────────────────────

def _dialog(qapp, treatment=None, check=lambda _t: ""):
    return ExposedPadDialog(None, lambda text: text, "5", [EP], treatment, check)


def test_the_dialog_shows_the_coverage_achieved_and_builds_the_treatment(qapp):
    dialog = _dialog(qapp)
    try:
        assert dialog.paste_group.isChecked() and not dialog.vias_group.isChecked()
        assert not dialog.bottom_land.isEnabled(), "back copper needs the vias"
        assert "Copertura della pasta ottenuta" in dialog.summary.text() and dialog.message.text() == ""
        dialog.vias_group.setChecked(True)
        dialog.bottom_land.setChecked(True)
        # CONTRACT CHANGED (review 2026-11-21, F6-3): the summary is laid out
        # after a pause (`EVALUATION_DELAY_MS`); `flush_pending` shows it now.
        dialog.flush_pending()
        treatment = dialog.treatment()
        assert treatment.paste.coverage == 0.65 and treatment.vias.drill_mm == 0.2 and treatment.bottom_land
        # The proposed vias sit between and around the windows, as in the library: they all fit.
        assert (treatment.vias.rows, treatment.vias.columns, treatment.vias.pitch_x_mm) == (3, 3, 1.25)
        layout = exposed_pad_layout("rect", 3.0, 3.0, treatment)
        assert layout.windows and layout.omitted_vias == 0
        assert "Via termiche: 9, omesse 0." in dialog.summary.text() and dialog.message.text() == ""
        assert f"{100 * layout.coverage:.1f} %" in dialog.summary.text(), "the writer's own layout"
        assert dialog.remove_button is None, "nothing to remove on a pad without a treatment"
    finally:
        dialog.deleteLater()


def test_the_dialog_refuses_vias_that_do_not_fit_with_the_writer_reason(qapp):
    """Negative: vias wider than the pad -- none fits, the writer's reason, OK disabled."""
    dialog = _dialog(qapp, TREATMENT)
    try:
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        dialog.via_diameter.setValue(5.0)
        dialog.flush_pending()  # CONTRACT CHANGED (F6-3): the layout runs after a pause.
        assert "nessuna via termica entra" in dialog.message.text()
        assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        dialog.accept()
        assert dialog.result_treatment is None
        assert dialog.remove_button is not None
    finally:
        dialog.deleteLater()


# ── The window ───────────────────────────────────────────────────────────

def _answer(window, monkeypatch, edit):
    """Run the next dialog through `edit(dialog)`, then OK (or the dialog's own close)."""
    def run(dialog):
        result = edit(dialog)
        if result is None:
            dialog.accept()
        accepted = dialog.result() == QDialog.DialogCode.Accepted.value
        return QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected
    monkeypatch.setattr(window, "_run_modal", run)


def test_a_treatment_is_one_undo_step_of_the_draft(ep, monkeypatch):
    window = ep
    undo = len(window._fp_drawings_undo)
    _answer(window, monkeypatch, lambda dialog: dialog.paste_rows.setValue(3))
    assert window._edit_exposed_pad(_ep_index(window))
    assert window.package_geometry.exposed_pads[0].paste.rows == 3
    assert len(window._fp_drawings_undo) == undo + 1 and window.has_pending_footprint_edits()
    window._undo_footprint_drawing()
    assert window.package_geometry.exposed_pads == (TREATMENT,)


def test_remove_treatment_and_cancel(ep, monkeypatch):
    window = ep
    _answer(window, monkeypatch, lambda dialog: dialog.reject() or True)
    assert not window._edit_exposed_pad(_ep_index(window)), "cancel changes nothing"
    _answer(window, monkeypatch, lambda dialog: dialog.remove_button.click() or True)
    assert window._edit_exposed_pad(_ep_index(window))
    assert window.package_geometry.exposed_pads is None


def test_renumbering_the_ep_carries_the_treatment_in_the_same_step(ep):
    window = ep
    undo = len(window._fp_drawings_undo)
    window._select_footprint_pad(_ep_index(window))
    window._fp_property_committed("number", "9")
    package = window.package_geometry
    assert [t.number for t in package.exposed_pads] == ["9"]
    package.validate()
    assert len(window._fp_drawings_undo) == undo + 1, "one step for the pad and its treatment"
    window._undo_footprint_drawing()
    assert window.package_geometry.exposed_pads == (TREATMENT,)
    assert window.package_geometry.pins[_ep_index(window)].number == "5"


def test_deleting_the_ep_drops_the_treatment_and_undo_brings_it_back(ep):
    window = ep
    assert window._delete_package_pads([_ep_index(window)])
    assert window.package_geometry.exposed_pads is None
    window.package_geometry.validate()
    window._undo_footprint_drawing()
    assert window.package_geometry.exposed_pads == (TREATMENT,)


def test_a_tht_pad_refuses_the_command_with_the_reason(ep):
    """Negative: a holed pad has no paste windows nor thermal vias of its own."""
    window = ep
    pins = list(window.package_geometry.pins)
    pins[0] = replace(pins[0], pad_type="thru_hole", drill_mm=0.3, shape="circle", pad_width_mm=1.2)
    assert window._edit_footprint_draft({"package_pins": pins})
    assert not window._edit_exposed_pad(0)
    assert window.toasts and "forato" in window.toasts[-1][1]


def test_the_menu_offers_the_command_for_one_pad_only(ep):
    window = ep
    entries = {entry.key: entry for entry in window._footprint_pad_menu_entries(False)}
    assert entries[window._PAD_MENU_EXPOSED].enabled
    several = {entry.key: entry for entry in window._footprint_pad_menu_entries(True)}
    assert not several[window._PAD_MENU_EXPOSED].enabled


def test_paste_windows_are_drawn_as_paste_and_add_no_selectable_pad(ep):
    window = ep
    window._draw_preview()
    pins = len(window.package_geometry.pins)
    assert len(window._fp_drawn_pad_items) == pins, "only the pins are selectable pads"
    paste = [item for item in window.preview_scene.items() if item.data(LAYER_ROLE) == "F.Paste"]
    assert len(paste) == 4, "the 2 x 2 windows, on the paste layer"
    assert all(item.data(PAD_KEY_ROLE) is None for item in paste)
    vias = [item for item in window.preview_scene.items()
            if item.data(LAYER_ROLE) == "pads" and "Via termica" in (item.toolTip() or "")]
    assert len(vias) == 9 and all(item.data(PAD_KEY_ROLE) is None for item in vias)
    # Negative: without the treatment nothing is drawn on the paste layer.
    window._edit_footprint_draft({"package_exposed_pads": None})
    window._draw_preview()
    assert not [item for item in window.preview_scene.items() if item.data(LAYER_ROLE) == "F.Paste"]


def test_a_finding_on_an_added_pad_names_the_ep_land(ep):
    window = ep
    pins = len(window.package_geometry.pins)
    assert window._exposed_pad_owner_indices(pins) == [_ep_index(window)], "a window stands for its land"
    assert window._exposed_pad_owner_indices(1) == [1], "a pin's own pad"
    assert window._exposed_pad_owner_indices(pins + 1000) == [], "negative: no such pad"


def test_the_treatment_survives_the_recovery_form(ep):
    window = ep
    window._select_footprint_pad(_ep_index(window))
    window._fp_property_committed("number", "9")
    form = window._footprint_state_json(window._footprint_edit_state())
    assert form["package_exposed_pads"][0]["number"] == "9"
    state, refusal = window._footprint_recovery_state(form)
    assert refusal == "" and [t.number for t in state["package_exposed_pads"]] == ["9"]


def test_the_applied_project_state_keeps_the_applied_treatment(ep, monkeypatch):
    """The project file holds the APPLIED treatment while a draft changes it (never the draft's)."""
    window = ep
    _answer(window, monkeypatch, lambda dialog: dialog.paste_rows.setValue(3))
    assert window._edit_exposed_pad(_ep_index(window))
    applied = window._applied_footprint_state()
    assert applied["package_exposed_pads"] == (TREATMENT,)
    assert window.package_geometry.exposed_pads[0].paste.rows == 3
