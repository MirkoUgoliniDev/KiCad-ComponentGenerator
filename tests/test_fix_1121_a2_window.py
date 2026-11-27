"""@brief Main-window fixes of the 2026-11-21 review (fixer A2): GA-2, GA-5, D4-4 and the exposed-pad call sites.

Each rule has a positive and a negative case told apart by structure:

- GA-2: after «Rinomina progetto» relabels the STEP, the identity record
  follows the relabelled file only when it vouched for the file before;
- GA-5: the refusal of a malformed library reference is composed again on a
  language change, and a hidden line stays hidden;
- D4-4: the 3D measure line says «valori stimati» only when the viewer marks
  a point on a body with estimated dimensions, and a language change asks the
  viewer to compose its own label again;
- F6-2 call sites: a finding on a pad the exposed-pad writer added selects the
  lands the treatment TREATS (a SOT-223-like signal pin sharing the tab's
  number is left out), the dialog is told which land was clicked, and a
  legacy treatment that now leaves a land out is said once on load.
"""
import hashlib

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QDialog  # noqa: E402

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows  # noqa: E402
from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.generators.package import build_package  # noqa: E402
from kicadgen.gui import footprint_pad_dialogs  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.services.i18n import DEFAULT_TRANSLATIONS  # noqa: E402
from tests.test_footprint_pad_drag import _show  # noqa: E402
from tests.test_rename_step_identity import _project_with_step  # noqa: E402


# ── GA-2: the STEP identity follows the relabel ──────────────────────────

def test_the_identity_record_follows_the_relabelled_step(window, monkeypatch):
    step = _project_with_step(window, monkeypatch, "AlphaBoard")
    window._step_source_file = gui._step_file_identity(step)
    window._step_source_pads, window._step_source_body = [], {}
    assert window._step_file_matches_record()
    assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    renamed = window._library_root() / "BetaBoard" / "BetaBoard.3dshapes" / "BetaBoard.step"
    assert window._step_file_matches_record(), "the same model, relabelled: its records still hold"
    assert window._project_state()["step_source_file"] == gui._step_file_identity(renamed)


def test_a_record_that_did_not_vouch_for_the_step_is_not_adopted(window, monkeypatch):
    """Negative: a record of another file stays what it was; the relabel does not launder it."""
    _project_with_step(window, monkeypatch, "AlphaBoard")
    foreign = {"size": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}
    window._step_source_file = dict(foreign)
    window._step_source_pads, window._step_source_body = [], {}
    assert window._apply_project_rename("BetaBoard") == "BetaBoard"
    assert window._step_source_file == foreign and not window._step_file_matches_record()


# ── GA-5: the reference refusal follows the language ────────────────────

def test_the_reference_refusal_is_composed_again_in_the_new_language(window):
    source = ("ui:Riferimento non valido: «{reference}». Scrivi «Libreria:Nome», per esempio "
              "«Package_SO:SOIC-8_3.9x4.9mm_P1.27mm», oppure svuota il campo.")
    window.field_library_reference.setText("no colon")
    window._commit_library_reference()
    label = window.label_library_reference_error
    assert label.text().startswith("Riferimento non valido: «no colon»")
    try:
        window._on_language_changed(window.language_combo.findData("en"))
        assert label.text() == DEFAULT_TRANSLATIONS[source]["en"].format(reference="no colon")
        # Negative: a valid reference hides the line, and a language change keeps it hidden.
        window.field_library_reference.setText("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm")
        window._commit_library_reference()
        window._on_language_changed(window.language_combo.findData("it"))
        assert label.text() == "" and not label.isVisibleTo(window)
    finally:
        window._on_language_changed(window.language_combo.findData("it"))


# ── D4-4: «stimato» in the 3D measure ───────────────────────────────────

def _reading(estimated, complete=True):
    return {"points": [(0, 0, 0), (1, 0, 0)] if complete else [(0, 0, 0)], "complete": complete,
            "distance_mm": 1.0, "dx_mm": 1.0, "dy_mm": 0.0, "dz_mm": 0.0, "heights_mm": [0.5, 0.5],
            "z_reference": "board_top", "estimated_any": estimated}


def test_the_measure_line_says_estimated_only_for_an_estimated_body(window):
    suffix = "≈ valori stimati: un punto è su un corpo con dimensioni stimate"
    assert window._measure_text(_reading(True)).endswith(" · " + suffix)
    assert window._measure_text(_reading(True, complete=False)).endswith(" · " + suffix), "one point too"
    # Negative: a body read from the documents, or a viewer that says nothing.
    assert suffix not in window._measure_text(_reading(False))
    reading = _reading(None)
    del reading["estimated_any"]
    assert suffix not in window._measure_text(reading)


def test_a_language_change_asks_the_viewer_for_its_label(window, monkeypatch):
    calls = []
    monkeypatch.setattr(window.preview_3d, "refresh_measure_label", lambda: calls.append(True), raising=False)
    try:
        window._on_language_changed(window.language_combo.findData("en"))
        assert calls == [True]
    finally:
        window._on_language_changed(window.language_combo.findData("it"))
    # Negative: a viewer without the tool (the placeholder) is left alone.
    monkeypatch.delattr(window.preview_3d, "refresh_measure_label", raising=False)
    window._on_language_changed(window.language_combo.findData("it"))


# ── F6-2 call sites: a SOT-223-like tab and a pin sharing its number ─────

#: Pins 1-3 in a row, pin «2» small, and the tab «2» larger (KiCad's SOT-223-3_TabPin2 shape).
SOT223 = [PinSpec("1", -2.3, 3.15, 1.5, 2.0, shape="rect", pad_type="smd"),
          PinSpec("2", 0.0, 3.15, 1.5, 2.0, shape="rect", pad_type="smd"),
          PinSpec("3", 2.3, 3.15, 1.5, 2.0, shape="rect", pad_type="smd"),
          PinSpec("2", 0.0, -3.15, 3.8, 2.0, shape="rect", pad_type="smd")]
PIN_2, TAB = 1, 3


def _sot223(window, qapp, monkeypatch, lands=None):
    treatment = ExposedPadTreatment(number="2", paste=PasteWindows(rows=1, columns=2, coverage=0.6), lands=lands)
    package = PackageGeometry(family="custom", body_length_mm=6.5, body_width_mm=3.5, pins=list(SOT223),
                              exposed_pads=(treatment,))
    return _show(window, qapp, monkeypatch, package)


def _added_pad_index(window):
    built = build_package(window.package_geometry)
    return next(index for index, pad in enumerate(built.pads) if getattr(pad, "exposed_pad_role", None))


def test_a_finding_on_a_paste_window_selects_the_tab_not_the_pin_sharing_its_number(window, qapp, monkeypatch):
    window = _sot223(window, qapp, monkeypatch)
    assert window._exposed_pad_owner_indices(_added_pad_index(window)) == [TAB]


def test_a_treatment_naming_both_lands_selects_both(window, qapp, monkeypatch):
    """Negative of the above: the user ticked both parts, so both are the exposed pad."""
    window = _sot223(window, qapp, monkeypatch, lands=(0, 1))
    assert window._exposed_pad_owner_indices(_added_pad_index(window)) == [PIN_2, TAB]


class _Captured(QDialog):
    """Stands for ExposedPadDialog: records what the window passes, then is cancelled."""
    seen = []

    def __init__(self, parent, tx, number, lands, treatment, check, clicked_land=None):
        super().__init__(parent)
        _Captured.seen.append((number, [pin.pad_length_mm for pin in lands], clicked_land))


def test_the_dialog_is_told_which_land_was_clicked(window, qapp, monkeypatch):
    window = _sot223(window, qapp, monkeypatch)
    window.package_geometry = PackageGeometry(family="custom", body_length_mm=6.5, body_width_mm=3.5,
                                              pins=list(SOT223))
    monkeypatch.setattr(footprint_pad_dialogs, "ExposedPadDialog", _Captured)
    monkeypatch.setattr(window, "_run_modal", lambda dialog: QDialog.DialogCode.Rejected)
    _Captured.seen = []
    assert not window._edit_exposed_pad(PIN_2)
    assert not window._edit_exposed_pad(TAB)
    # Both lands of «2» in pin order; the clicked one is the pin (ordinal 0), then the tab (ordinal 1).
    assert _Captured.seen == [("2", [1.5, 3.8], 0), ("2", [1.5, 3.8], 1)]


def test_a_legacy_treatment_leaving_a_land_out_is_said_on_load(window, qapp, monkeypatch):
    window = _sot223(window, qapp, monkeypatch)
    lines = []
    real = window._append_log
    monkeypatch.setattr(window, "_append_log", lambda text, *a, **k: (lines.append(str(text)), real(text, *a, **k)))
    window._apply_project_state(window._project_state())
    said = [line for line in lines if line.startswith("Pad esposto 2:")]
    assert len(said) == 1 and "le parti 1 " in said[0]
    # Negative: a treatment that names its lands is the user's choice, nothing to say.
    lines.clear()
    window.package_geometry = PackageGeometry(
        family="custom", body_length_mm=6.5, body_width_mm=3.5, pins=list(SOT223),
        exposed_pads=(ExposedPadTreatment(number="2", paste=PasteWindows(rows=1, columns=2, coverage=0.6),
                                          lands=(1,)),))
    window._apply_project_state(window._project_state())
    assert not [line for line in lines if line.startswith("Pad esposto 2:")]
