"""@brief The «IPC-7351» group of the footprint side panel (item 25's interface, 2026-11-19).

The repository's tables are not transcribed, so every calculation is refused
-- and the interface must say EXACTLY why. Each rule has a positive and a
negative case that differ structurally:

- with the repository's tables the status names the untranscribed values
  (how many of how many) in the user's words, and only the audit's
  «Dettagli tecnici» names the missing keys -- never a citation nor the
  file to fill, which stay in `technical_details` for developers and are
  never logged (review M8, finding 4);
  with the FAKE tables of the calculator's tests (invented values, never
  IPC's) and complete inputs, the audit shows the calculation's lines;
- missing tolerances are named by role, all of them; an undeclared
  terminal form is a reason, a declared one is not;
- «Applica piazzole IPC» is never enabled and its tooltip is the reason;
- the density level is stored per project only when it is not the
  default «B», read back, and a stored value this version cannot use is
  kept as written until the user picks one; the tooltip calls B a default.
No AI, no network.
"""
import json

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.ipc7351_tables import REQUIRED_KEYS, real_tables  # noqa: E402
from kicadgen.core.package_geometry import PackageGeometry  # noqa: E402
from kicadgen.core.tolerances import TerminalDimensions  # noqa: E402
from kicadgen.gui.ipc_land_dialog import (TABLES_FILE, IpcAuditDialog, apply_refusal, audit_text,  # noqa: E402
                                          ipc_status, missing_keys_line, status_line, technical_details)
from test_footprint_pad_drag import PINS  # noqa: E402
from tests.ipc7351_fakes import FAKE_TABLES  # noqa: E402

#: Invented gull-wing dimensions with their limits (the calculator tests' GULL), not a real package.
GULL = {"span_x": {"min_mm": 6.00, "max_mm": 6.20}, "terminal_length": {"min_mm": 0.50, "max_mm": 0.90},
        "terminal_width": {"min_mm": 0.30, "max_mm": 0.50}, "pitch": {"nom_mm": 1.00, "basic": True}}


def _tx(text):
    return text


def _package(lead_form="gull_wing", dimensions=GULL):
    return PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS), lead_form=lead_form,
                           terminal_dimensions=TerminalDimensions.from_mapping(dimensions) if dimensions else None)


def test_the_repository_tables_block_every_calculation_with_the_count_and_the_first_citation():
    """CONTRACT CHANGED (review W5a, L7, then review M8, finding 4): the user reads only how many values
    are missing; «Dettagli tecnici» names the missing keys and NOTHING else -- the citation is a
    placeholder until transcribed («IPC-7351 ? §?») and the file is a repository path, so both stay in
    `technical_details`, for developers and tests only."""
    status = ipc_status(_package(), "B", _tx)
    total = len(REQUIRED_KEYS)
    assert status.missing_tables == total and status.total_tables == total and not status.calculations
    first = REQUIRED_KEYS[0]
    assert status.first_missing == first and status.missing_keys == list(REQUIRED_KEYS)
    assert status.first_citation == real_tables().entry(first).citation.text()
    line = status_line(status, _tx)
    assert f"{total} su {total}" in line and "non ancora disponibili in questa versione" in line
    for user_text in (line, apply_refusal(status, _tx), *status.reasons):
        assert first not in user_text and "ipc7351_tables.py" not in user_text, user_text
        assert status.first_citation not in user_text and "§?" not in user_text, user_text
    text = audit_text(status, _tx)
    assert f"non ancora disponibili in questa versione: {total} su {total}" in text
    head, _sep, details = text.partition("Dettagli tecnici")
    assert details and all(key in details for key in REQUIRED_KEYS), "every missing key is named"
    assert status.first_citation not in text and "§?" not in text and TABLES_FILE not in text
    assert first not in head, "the key is only under the technical heading"
    assert missing_keys_line(status, _tx) in details
    # The developer's sentence still has the citation and the file, for tests and maintainers.
    developer = technical_details(status, _tx)
    assert first in developer and status.first_citation in developer and TABLES_FILE in developer
    assert developer not in text
    assert apply_refusal(status, _tx) == status.reasons[0], "the button says the tables block it"


def test_technical_details_only_while_values_are_missing():
    """Negative: with every value present (FAKE tables) there is no technical heading and no detail."""
    status = ipc_status(_package(), "B", _tx, tables=FAKE_TABLES)
    assert technical_details(status, _tx) == "" and "Dettagli tecnici" not in audit_text(status, _tx)
    assert missing_keys_line(status, _tx) == "" and status.missing_keys == []


def test_with_fake_tables_and_complete_inputs_the_audit_shows_the_calculation():
    """Positive counterpart (FAKE values, never IPC's): nothing blocks, the audit lists the steps."""
    status = ipc_status(_package(), "B", _tx, tables=FAKE_TABLES)
    assert status.reasons == [] and status.possible and [axis for axis, _calc in status.calculations] == ["x"]
    text = audit_text(status, _tx)
    assert "asse X" in text and status.calculations[0][1].audit_lines()[0] in text
    assert "non è possibile" not in text
    # Even then no pad is replaced: the step is not built, and the button says so.
    assert "non è ancora disponibile" in apply_refusal(status, _tx)


def test_missing_tolerances_are_named_by_role_all_of_them():
    nominal_only = dict(GULL, terminal_length={"nom_mm": 0.7}, terminal_width={"nom_mm": 0.4})
    status = ipc_status(_package(dimensions=nominal_only), "B", _tx, tables=FAKE_TABLES)
    joined = " ".join(status.reasons)
    assert "terminal_length" in joined and "terminal_width" in joined and not status.calculations
    # Negative: no dimensions at all is the absent span, not an invented one.
    status = ipc_status(_package(dimensions=None), "B", _tx, tables=FAKE_TABLES)
    assert any("span_x" in reason for reason in status.reasons)


def test_an_undeclared_terminal_form_is_a_reason_and_the_dialog_can_choose_one(qapp):
    status = ipc_status(_package(lead_form="unknown"), "B", _tx, tables=FAKE_TABLES)
    assert any("Forma dei terminali non dichiarata" in reason for reason in status.reasons)
    chosen = ipc_status(_package(lead_form="unknown"), "B", _tx, lead_form="gull_wing", tables=FAKE_TABLES)
    assert chosen.possible, "negative: chosen in «Calcolo…», nothing else blocks"
    dialog = IpcAuditDialog(None, _tx, "B", lambda form: ipc_status(
        _package(lead_form="unknown"), "B", _tx, lead_form=form, tables=FAKE_TABLES), None)
    try:
        assert "Forma dei terminali non dichiarata" in dialog.shown_text()
        dialog.lead_form.setCurrentIndex(dialog.lead_form.findData("gull_wing"))
        assert "asse X" in dialog.shown_text()
    finally:
        dialog.deleteLater()


# ── The window ───────────────────────────────────────────────────────────

def test_the_group_shows_the_status_and_never_enables_apply(window, monkeypatch):
    logged = []
    monkeypatch.setattr(window, "_append_log", logged.append)
    window.package_geometry = _package()
    window._refresh_ipc_panel()
    assert "non ancora disponibili in questa versione" in window.label_ipc_status.text()
    assert not window.btn_ipc_apply.isEnabled()
    assert window.btn_ipc_apply.toolTip().startswith("Valori della norma IPC-7351 non ancora disponibili")
    # CONTRACT CHANGED (review M8, finding 4; before: one log line per session with the key, the
    # placeholder citation and the repository path): nothing technical reaches the user's log.
    window._refresh_ipc_panel()
    assert not [line for line in logged if TABLES_FILE in line or "IPC-7351 ?" in line or "§?" in line
                or REQUIRED_KEYS[0] in line], logged
    assert "non una raccomandazione" in window.combo_ipc_level.toolTip()
    assert window.combo_ipc_level.currentData() == "B"


def test_the_level_is_stored_only_when_not_the_default_and_read_back(window):
    window.package_geometry = _package()
    window._refresh_ipc_panel()
    assert "ipc_density_level" not in window._project_state(), "B is the default: nothing stored"
    window._on_ipc_level_chosen(window.combo_ipc_level.findData("A"))
    assert window._project_state()["ipc_density_level"] == "A"
    assert window.label_ipc_status.text().startswith("Livello A")
    window._load_ipc_density_level({"ipc_density_level": "C"})
    assert window._ipc_level() == "C" and window.combo_ipc_level.currentData() == "C"
    # A value this version cannot use goes back as read until the user picks a level.
    window._load_ipc_density_level({"ipc_density_level": "Z"})
    assert window._ipc_level() == "B"
    assert json.dumps(window._project_state()["ipc_density_level"]) == '"Z"'
    window._on_ipc_level_chosen(window.combo_ipc_level.findData("B"))
    assert "ipc_density_level" not in window._project_state()


def test_the_audit_dialog_opens_from_the_window_with_the_reasons(window, monkeypatch):
    window.package_geometry = _package(lead_form="unknown")
    shown = []
    monkeypatch.setattr(window, "_run_modal", lambda dialog: shown.append(dialog.shown_text()) or 0)
    window._show_ipc_audit()
    assert shown and "non ancora disponibili" in shown[0] and "Forma dei terminali non dichiarata" in shown[0]
    assert "Dettagli tecnici" in shown[0]
