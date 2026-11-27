"""@brief Third-round fixes of review 2026-11-21 to «Pad esposto…», «Crea serie…» and the IPC panel.

- R2-L3: OK on a treatment saved without lands whose legacy choice leaves a
  land out stores the ticked lands, so the warning does not return.
- R2-L1/R2-L2 in the dialog: a refusal for «no window fits» says when the
  windows did fit but were reduced below the printable minimum; asked windows
  below the minimum are flagged in the summary.
- R7-G7: a number TYPED in «Crea serie…» that only reads like another pad's
  («a1» beside «A1») is a warning, still allowed; the exact text is refused;
  the program's own choices still avoid such pairs.
- Dead code: `ipc_land_dialog._DECLARED_FORMS` removed.

Each rule has a positive and a negative case that differ for a structural
reason. No AI, no network.
"""
from __future__ import annotations

import pytest

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows, ThermalVias, legacy_lands_left_out
from kicadgen.core.package_geometry import PinSpec
from kicadgen.core.pad_numbering import next_free_numbers, read_alike_twins, used_by_others

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QDialog  # noqa: E402

from kicadgen.gui import ipc_land_dialog  # noqa: E402
from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog, PadArrayDialog  # noqa: E402


def _tx(text):
    """Identity translation: the Italian sources."""
    return text


#: KiCad's SOT-223-3_TabPin2 pads numbered «2»: the signal pin and the tab, in pin order.
SIGNAL = PinSpec("2", -3.15, 0.0, 2.0, 1.5)
TAB_LAND = PinSpec("2", 3.15, 0.0, 2.0, 3.8)
#: A treatment saved before the lands were named.
LEGACY = ExposedPadTreatment("2", paste=PasteWindows(rows=2, columns=1, coverage=0.65))


# ── R2-L3 ───────────────────────────────────────────────────────────────────

def test_ok_on_a_legacy_treatment_that_leaves_a_land_out_stores_the_choice(qapp):
    lands = [SIGNAL, TAB_LAND]
    assert legacy_lands_left_out(lands, LEGACY) == (0,)
    dialog = ExposedPadDialog(None, _tx, "2", lands, LEGACY, lambda _t: "")
    try:
        dialog.accept()
        stored = dialog.result_treatment
        assert stored is not None and stored.lands == (1,)
        assert legacy_lands_left_out(lands, stored) == (), "the load warning has nothing left to say"
    finally:
        dialog.deleteLater()
    # Reopened with the stored treatment: no note, and OK changes nothing.
    again = ExposedPadDialog(None, _tx, "2", lands, stored, lambda _t: "")
    try:
        assert not again._legacy_confirmation_due and again.treatment() == stored
    finally:
        again.deleteLater()


def test_ok_on_a_legacy_treatment_that_leaves_nothing_out_keeps_it_as_saved(qapp):
    """Negative: one land only (nothing for the legacy rule to leave out) -- opening and OK is no edit."""
    dialog = ExposedPadDialog(None, _tx, "2", [TAB_LAND], LEGACY, lambda _t: "")
    try:
        dialog.accept()
        assert dialog.result_treatment == LEGACY and dialog.result_treatment.lands is None
    finally:
        dialog.deleteLater()


# ── R2-L1 / R2-L2 in the dialog ──────────────────────────────────────────────

def test_a_refusal_says_when_the_windows_fit_only_below_the_printable_minimum(qapp):
    land = PinSpec("9", 0.0, 0.0, 0.7, 0.7, shape="roundrect")
    treatment = ExposedPadTreatment("9", paste=PasteWindows(2, 2, window_x_mm=0.2, window_y_mm=0.2, gap_mm=0.25))
    dialog = ExposedPadDialog(None, _tx, "9", [land], treatment, lambda _t: "")
    try:
        assert "nessuna finestra" in dialog.message.text()
        # CONTRACT CHANGED (review 2026-11-21, P3-L2): the asked 0.2 mm windows are already below 0.66
        # (area ratio 0.53), so the floor their reductions had to keep was 0.53, not 0.66: the sentence
        # names the asked window's ratio; it said «rapporto d'area 0.66» before.
        assert ("4 finestre ridotte sotto la misura chiesta sono omesse: la misura chiesta ha già un rapporto "
                "d'area di 0.53") in dialog.message.text()
        assert "rapporto d'area 0.66" not in dialog.message.text()
    finally:
        dialog.deleteLater()


def test_a_refusal_for_windows_that_fit_at_no_size_does_not_blame_the_stencil(qapp):
    """Negative: every window centre on a via hole -- no size fits, the stencil is not the reason."""
    land = PinSpec("1", 0.0, 0.0, 3.0, 3.0, shape="rect")
    treatment = ExposedPadTreatment("1", paste=PasteWindows(3, 3, coverage=0.65),
                                    vias=ThermalVias(3, 3, 1.0, 1.0, 0.3, 0.6))
    dialog = ExposedPadDialog(None, _tx, "1", [land], treatment, lambda _t: "")
    try:
        assert "nessuna finestra" in dialog.message.text()
        assert "minimo stampabile" not in dialog.message.text()
    finally:
        dialog.deleteLater()


def test_the_summary_flags_asked_windows_below_the_printable_minimum(qapp):
    land = PinSpec("9", 0.0, 0.0, 0.7, 0.7, shape="rect")
    small = ExposedPadTreatment("9", paste=PasteWindows(2, 2, window_x_mm=0.2, window_y_mm=0.2, gap_mm=0.25))
    dialog = ExposedPadDialog(None, _tx, "9", [land], small, lambda _t: "")
    try:
        assert dialog.message.text() == ""
        assert "4 finestre alla misura chiesta sono sotto il minimo stampabile ipotizzato" in dialog.summary.text()
        assert "rapporto d'area 0.53 contro 0.66" in dialog.summary.text()
        # Negative: 0.3 mm windows print at the assumed stencil -- no flag.
        dialog.window_x.setValue(0.3)
        dialog.window_y.setValue(0.3)
        dialog.window_gap.setValue(0.05)
        dialog.flush_pending()
        assert dialog.message.text() == "" and "minimo stampabile" not in dialog.summary.text()
    finally:
        dialog.deleteLater()


# ── R7-G7 ───────────────────────────────────────────────────────────────────

def test_typed_numbers_that_only_read_alike_are_warned_not_refused():
    assert used_by_others(["a1"], ["A1"]) == ["a1"], "the program's rule: a read-alike pair is taken"
    assert used_by_others(["a1"], ["A1"], read_alike=False) == []
    assert read_alike_twins(["a1", "A1", "b2"], ["A1", "B02"]) == ["a1", "b2"]
    # Negative: the exact text is a collision, never a mere twin.
    assert used_by_others(["A1"], ["A1"], read_alike=False) == ["A1"]
    assert read_alike_twins(["A1"], ["A1"]) == []
    # The program's own choice still avoids the pair.
    assert next_free_numbers(["A1", "a2"], 1, "A1") == ["A3"]


def test_the_array_dialog_accepts_a_typed_twin_with_a_warning(qapp):
    dialog = PadArrayDialog(None, _tx, "1", ["1", "a2"], (1.0, 1.0), check=lambda _spec: "")
    try:
        dialog.prefix.setText("A")
        dialog.start.setValue(2)
        assert dialog.twins() == ["A2"] and "A2 (a2)" in dialog.twin_note.text()
        assert dialog.message.text() == ""
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def test_the_array_dialog_refuses_a_typed_number_taken_exactly(qapp):
    """Negative: «a2» typed beside «a2» is the same KiCad pad number -- refused, OK does nothing."""
    dialog = PadArrayDialog(None, _tx, "1", ["1", "a2"], (1.0, 1.0), check=lambda _spec: "")
    try:
        dialog.prefix.setText("a")
        dialog.start.setValue(2)
        assert dialog.collisions() == ["a2"] and "a2" in dialog.message.text()
        assert dialog.twins() == []
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


# ── Dead code ────────────────────────────────────────────────────────────────

def test_the_former_private_lead_form_map_is_gone():
    assert not hasattr(ipc_land_dialog, "_DECLARED_FORMS")
    assert ipc_land_dialog.DECLARED_LEAD_FORMS == {"gull_wing": "gull_wing", "j_lead": "j_lead"}
