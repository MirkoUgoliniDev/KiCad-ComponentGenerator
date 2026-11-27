"""@brief Fixes of review 2026-11-21 to «Crea serie…» and «Calcolo IPC-7351»: S8-1, S8-3, S8-4.

- S8-1: an array's new numbers keep the source's zero padding when they
  continue its series («B03» -> «B05»), and a number that READS like a taken
  one («B5» beside «B05») is never chosen by the program; typed by the user
  in «Crea serie…» it is a warning, not a refusal (review R7-G7);
- S8-3: «Non dichiarata» chosen in «Calcolo…» uses NO terminal form, while
  None still means «the package's own»; the audit states the form it used;
- S8-4: the pitch boxes span KiCad's coordinate range, and a proposal that
  cannot be shown as such (NaN, beyond the limit) is said, never shown as a
  number it is not.

Each rule has a positive and a negative case that differ for a structural
reason. No AI, no network.
"""
import math

import pytest

from kicadgen.core.footprint import KICAD_COORD_LIMIT_MM
from kicadgen.core.package_geometry import PackageGeometry, PinSpec
from kicadgen.core.pad_numbering import (array_numbering, natural_twins, next_free_numbers, sequence_numbers,
                                         series_width, used_by_others)
from kicadgen.core.tolerances import TerminalDimensions

pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import PadArrayDialog, proposed_pitch  # noqa: E402
from kicadgen.gui.ipc_land_dialog import (LEAD_FORM_NOT_DECLARED, IpcAuditDialog, audit_text,  # noqa: E402
                                          declared_lead_form, ipc_status, lead_form_line)
from tests.ipc7351_fakes import FAKE_TABLES  # noqa: E402

#: Invented gull-wing dimensions with their limits (the calculator tests' GULL), not a real package.
GULL = {"span_x": {"min_mm": 6.00, "max_mm": 6.20}, "terminal_length": {"min_mm": 0.50, "max_mm": 0.90},
        "terminal_width": {"min_mm": 0.30, "max_mm": 0.50}, "pitch": {"nom_mm": 1.00, "basic": True}}


def _tx(text):
    """Identity translation: the Italian sources."""
    return text


def _package(lead_form):
    """A two-pad SMD package with toleranced dimensions and the given declared terminal form."""
    pins = [PinSpec("1", -3.0, 0.0, 1.0, 0.5), PinSpec("2", 3.0, 0.0, 1.0, 0.5)]
    return PackageGeometry(family="soic", body_length_mm=5, body_width_mm=4, pins=pins, lead_form=lead_form,
                           terminal_dimensions=TerminalDimensions.from_mapping(GULL))


# ── S8-1: zero padding and numbers that read alike ──────────────────────────

def test_an_array_continuing_a_padded_series_keeps_the_padding():
    assert [n for _r, _c, n in array_numbering(1, 3, "rows", "B03", 5, "B")] == ["B03", "B05", "B06"]
    assert series_width("B03", "B") == 2
    # Negative: another prefix is another series, and an unpadded source pads nothing.
    assert [n for _r, _c, n in array_numbering(1, 3, "rows", "B03", 5, "C")] == ["B03", "C5", "C6"]
    assert [n for _r, _c, n in array_numbering(1, 3, "rows", "3", 4, "")] == ["3", "4", "5"]
    # An explicit width wins over the inference.
    assert sequence_numbers(7, 2, "A", 3) == ["A007", "A008"]


def test_a_number_that_reads_like_a_taken_one_collides():
    assert used_by_others(["B5", "B6"], ["B05", "B04"]) == ["B5"]
    assert natural_twins("B5", ["B05", "B5", "C5"]) == ["B05"]
    # Negative: different indices never collide, and the same text is a plain collision, not a twin.
    assert used_by_others(["B7"], ["B05", "B70"]) == []
    assert natural_twins("B05", ["B05"]) == []
    # The program never makes such a pair by itself.
    assert next_free_numbers(["B05", "b6"], 1, "B03") == ["B07"]


def test_the_array_dialog_keeps_the_padding_and_names_the_twin(qapp):
    dialog = PadArrayDialog(None, _tx, "B03", ["B03", "B04"], (1.0, 1.0), check=lambda _spec: "")
    try:
        assert dialog.prefix.text() == "B" and dialog.start.value() == 5
        assert [n for _r, _c, n in dialog.numbering()] == ["B03", "B05"]
        assert dialog.spec()["width"] == 2 and dialog.collisions() == []
        dialog.start.setValue(4)
        assert dialog.collisions() == ["B04"]
    finally:
        dialog.deleteLater()


def test_the_array_dialog_warns_on_a_typed_number_reading_like_another_pad(qapp):
    """CONTRACT CHANGED (review 2026-11-21, R7-G7): the prefix and first number are typed by the user and KiCad
    compares pad numbers case-sensitively, so «B5» beside «B05» is warned (the twin named), no longer refused."""
    dialog = PadArrayDialog(None, _tx, "A1", ["A1", "B05"], (1.0, 1.0), check=lambda _spec: "")
    try:
        dialog.prefix.setText("B")
        dialog.start.setValue(5)
        assert dialog.collisions() == [] and dialog.message.text() == ""
        assert dialog.twins() == ["B5"] and "B5 (B05)" in dialog.twin_note.text()
        # Negative: B6 reads like no pad.
        dialog.start.setValue(6)
        assert dialog.twins() == [] and dialog.twin_note.text() == ""
    finally:
        dialog.deleteLater()


# ── S8-4: the pitch boxes ───────────────────────────────────────────────────

def test_a_pitch_proposal_is_shown_as_is_or_said_why_not():
    assert proposed_pitch(1.27) == (1.27, "")
    assert proposed_pitch(-150.0) == (-150.0, ""), "beyond the old ±100 mm, within KiCad's range"
    assert proposed_pitch(float("nan")) == (0.0, "missing")
    assert proposed_pitch(None) == (0.0, "missing")
    assert proposed_pitch(5000.0) == (KICAD_COORD_LIMIT_MM, "clamped")
    assert proposed_pitch(-5000.0) == (-KICAD_COORD_LIMIT_MM, "clamped")


def test_the_array_dialog_never_shows_a_nan_and_says_what_it_changed(qapp):
    dialog = PadArrayDialog(None, _tx, "1", ["1"], (float("nan"), 5000.0), check=lambda _spec: "")
    try:
        assert dialog.pitch_x.value() == 0.0 and not math.isnan(dialog.spec()["pitch_x"])
        assert math.isclose(dialog.pitch_y.value(), KICAD_COORD_LIMIT_MM, abs_tol=1e-3)
        assert not dialog.pitch_note.isHidden()
        assert "Passo X proposto non disponibile" in dialog.pitch_note.text()
        assert "Passo Y proposto oltre il limite di KiCad" in dialog.pitch_note.text()
    finally:
        dialog.deleteLater()
    # Negative: a proposal within range is shown as proposed, with no note -- also beyond the old 100 mm.
    plain = PadArrayDialog(None, _tx, "1", ["1"], (150.0, 2.54), check=lambda _spec: "")
    try:
        assert plain.pitch_x.value() == 150.0 and plain.pitch_y.value() == 2.54
        assert plain.pitch_note.isHidden() and plain.pitch_notes == []
    finally:
        plain.deleteLater()


# ── S8-3: «Non dichiarata» is not «the package's own» ───────────────────────

def test_not_declared_uses_no_form_while_none_uses_the_packages():
    package = _package("gull_wing")
    own = ipc_status(package, "B", _tx, tables=FAKE_TABLES)
    assert own.lead_form == "gull_wing" and own.lead_form_source == "package" and own.possible
    none = ipc_status(package, "B", _tx, lead_form=LEAD_FORM_NOT_DECLARED, tables=FAKE_TABLES)
    assert none.lead_form is None and none.lead_form_source == "none" and not none.possible
    assert any("Forma dei terminali non dichiarata" in reason for reason in none.reasons)
    chosen = ipc_status(package, "B", _tx, lead_form="j_lead", tables=FAKE_TABLES)
    assert chosen.lead_form == "j_lead" and chosen.lead_form_source == "chosen"
    assert declared_lead_form(package) == "gull_wing" and declared_lead_form(_package("unknown")) is None


def test_the_audit_states_the_form_it_used():
    package = _package("gull_wing")
    assert audit_text(ipc_status(package, "B", _tx, tables=FAKE_TABLES), _tx).splitlines()[0] == \
        "Forma dei terminali usata: Ad ala di gabbiano (dichiarata dal package)."
    assert lead_form_line(ipc_status(package, "B", _tx, lead_form="j_lead", tables=FAKE_TABLES), _tx) == \
        "Forma dei terminali usata: A J (scelta qui)."
    assert lead_form_line(ipc_status(package, "B", _tx, lead_form=LEAD_FORM_NOT_DECLARED, tables=FAKE_TABLES),
                          _tx) == "Forma dei terminali usata: nessuna."


def test_choosing_not_declared_in_the_dialog_sends_the_sentinel_not_none(qapp):
    package = _package("gull_wing")
    asked = []

    def compute(form):
        asked.append(form)
        return ipc_status(package, "B", _tx, lead_form=form, tables=FAKE_TABLES)
    dialog = IpcAuditDialog(None, _tx, "B", compute, declared_lead_form(package))
    try:
        assert asked[-1] == "gull_wing" and "dichiarata dal package" in dialog.shown_text()
        dialog.lead_form.setCurrentIndex(dialog.lead_form.findData(LEAD_FORM_NOT_DECLARED))
        assert asked[-1] == LEAD_FORM_NOT_DECLARED and None not in asked
        assert dialog.shown_text().startswith("Forma dei terminali usata: nessuna.")
        assert "Forma dei terminali non dichiarata" in dialog.shown_text()
    finally:
        dialog.deleteLater()
    # Negative: a package declaring nothing opens on «Non dichiarata», which is its own (no form) anyway.
    bare = _package("unknown")
    opened = IpcAuditDialog(None, _tx, "B", lambda form: ipc_status(bare, "B", _tx, lead_form=form,
                                                                   tables=FAKE_TABLES), declared_lead_form(bare))
    try:
        assert opened.lead_form.currentData() == LEAD_FORM_NOT_DECLARED
        assert opened.shown_text().startswith("Forma dei terminali usata: nessuna.")
    finally:
        opened.deleteLater()
