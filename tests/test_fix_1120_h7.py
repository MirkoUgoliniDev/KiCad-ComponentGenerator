"""@brief Review of H6 (2026-11-20, fixer H7): the record of the pinout's drawing describes where the pins stand.

Coordinator principle of this round: «pins already in the symbol never move
when pads are added»; the project file is written only by user actions that
write, and the record of the stored pinout's drawing (`symbol_pinout_pads`)
is a fact, never a placement.

Findings covered:

1. the record's digest covered whole rows, names included: a name typed in
   «Pinout» while the placement could not be stored (a pending footprint
   draft) dropped the evidence for good and every pin of a fixed body moved
   at the next opening. The digest now covers the pin set and the keys that
   position a pin (`_pinout_digest`); a row named for a pad added since the
   record is read apart (`_rows_of_the_drawing`); the relay toggle writes the
   record of the rows it stores; a record of the first form is accepted only
   for the very rows it was made from;
2. rows the symbol editor holds but could not draw (a growth the fixed body
   refused) are no drawing: the stored pinout's drawing stands in for them
   (`_drawing_refused`).

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
import json

import pytest

pytest.importorskip("PyQt6")

from test_fix_1120_h1 import _add_pads_below, _editor_points, automatic_symbol, fake_pinout_dialog  # noqa: E402,F401
from test_fix_1120_h3 import _restart, _stored_pinout  # noqa: E402
from test_fix_1120_h5 import _header, _moved  # noqa: E402
from test_footprint_pad_commands import _package, fp  # noqa: E402,F401

#: A 10.16 x 15.24 mm symbol body: fixed, as the user's «Applica» stores it.
FIXED_BODY = (10.16, 15.24)


def _stored_state(window):
    """The `state` object of the open project's file."""
    from kicadgen.gui.project_state import project_config_path
    return json.loads(project_config_path(window._open_project_folder).read_text(encoding="utf-8"))["state"]


def _grow(window, qapp, columns):
    """The header's fields get `columns` columns (no «Applica»); the editor is loaded for them."""
    window.field_cols.setValue(columns)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)


def _grown_and_autosaved(window, qapp, monkeypatch):
    """2 x 3 header on a fixed body grown to 2 x 4 by its fields, written by the autosave.

    @return The editor points shown after the growth.
    """
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    _grow(window, qapp, 4)
    shown = _editor_points(window)
    assert _moved(before, shown) == {}
    assert window._save_project_config(), "the autosave writes the changed fields"
    assert len(_stored_pinout(window)) == 6, "the autosave stores no placement"
    return window, shown


def _name(window, monkeypatch, names):
    """Name pins through the real «Pinout» path (`_show_pinout_dialog`) with a table that types `names`."""
    fake_pinout_dialog(window, monkeypatch, names)
    window._show_pinout_dialog()


# ── Finding 1: names move no pin ────────────────────────────────────────────

def _bare_keys(numbers):
    """Pad keys of a field-driven footprint (`_field_pad_keys` shape) for the pad `numbers`."""
    return [(str(n), ("fields", str(n))) for n in numbers]


def test_the_drawing_digest_ignores_names_and_types():
    """Positive: names, types, a named row for a recorded pad without a row, row order: one digest."""
    from kicadgen.gui.main_window import MainWindow
    pads = _bare_keys(range(1, 4))
    rows = [{"pin": "1", "name": "A", "symbol_body": [10.16, 10.16]},
            {"pin": "2", "name": "B", "symbol_body": [10.16, 10.16]}]
    digest = MainWindow._pinout_digest(rows, pads)
    renamed = [dict(row, name="X", electrical_type="input") for row in reversed(rows)]
    assert MainWindow._pinout_digest(renamed, pads) == digest
    named_pad = rows + [{"pin": "3", "name": "C"}]
    assert MainWindow._pinout_digest(named_pad, pads) == digest, "a recorded pad is drawn bare with or without a row"


@pytest.mark.parametrize("change", [
    {"symbol_side": "right"}, {"symbol_offset": 2.54}, {"symbol_position": [0.0, 7.62]}, {"symbol_angle": 90},
    {"symbol_body": [12.7, 10.16]}, {"symbol_pin_length": 5.08}])
def test_the_drawing_digest_follows_every_key_that_positions_a_pin(change):
    """Negative: a side, an offset, a free point, an angle, the body or the pin length moves a pin: another digest.

    Limit (review of H7, finding 3): the keys are the digest's own whitelist,
    so this cannot reveal a key that positions pins and is missing from it.
    The independent check, keys taken from what the layout reads and the
    expectation from the layout's points, is
    `test_fix_1120_h8.test_the_drawing_digest_changes_exactly_when_a_pin_point_moves`.
    """
    from kicadgen.gui.main_window import MainWindow
    pads = _bare_keys(range(1, 3))
    rows = [{"pin": "1", "name": "A", "symbol_body": [10.16, 10.16]},
            {"pin": "2", "name": "B", "symbol_body": [10.16, 10.16]}]
    moved = [dict(rows[0], **change), dict(rows[1])]
    assert MainWindow._pinout_digest(moved, pads) != MainWindow._pinout_digest(rows, pads)


@pytest.mark.parametrize("outcome", ["discard", "apply"])
def test_a_pin_named_while_a_footprint_draft_is_pending_keeps_the_pins_after_a_restart(
        window, qapp, monkeypatch, outcome):
    """The reviewer's probes h6a and h6b: anchor draft pending, pin 3 named in «Pinout», draft settled, restart: no pin moves."""
    window, shown = _grown_and_autosaved(window, qapp, monkeypatch)
    assert window._edit_footprint_draft({"anchor": (1.27, 0.0)})
    assert window.has_pending_footprint_edits()
    _name(window, monkeypatch, {"3": "RENAMED"})
    assert {row["pin"]: row["name"] for row in _stored_pinout(window)}["3"] == "RENAMED"
    assert window.PINOUT_DRAWING_KEY in _stored_state(window), "the «Pinout» save carries the record"
    if outcome == "discard":
        window.discard_footprint_draft()
    else:
        assert window.apply_footprint_draft()
    window._refresh_symbol_tab()
    window._save_project_config()
    assert window.PINOUT_DRAWING_KEY in _stored_state(window)
    _restart(window)
    assert _moved(shown, _editor_points(window)) == {}


def test_pads_added_since_the_record_and_named_while_a_draft_is_pending_keep_the_pins(window, qapp, monkeypatch):
    """Rows the table adds for pads 7 and 8 (grown since the record, no place): the record still names the drawing."""
    window, shown = _grown_and_autosaved(window, qapp, monkeypatch)
    assert window._edit_footprint_draft({"anchor": (1.27, 0.0)})
    _name(window, monkeypatch, {"7": "A7", "8": "A8"})
    stored = {row["pin"]: row for row in _stored_pinout(window)}
    assert set(stored) == {str(n) for n in range(1, 9)} and stored["7"].get("symbol_offset") is None, \
        "the draft kept the placement out of the file"
    assert window._pinout_drawing_evidence() is not None
    assert window.PINOUT_DRAWING_KEY in _stored_state(window)
    window.discard_footprint_draft()
    window._save_project_config()
    _restart(window)
    assert _moved(shown, _editor_points(window)) == {}


def test_pads_of_a_package_named_in_pinout_after_their_apply_keep_the_record_in_the_file(automatic_symbol, monkeypatch):
    """The coordinator's real run: package pads added and applied (placed and stored), then named in the real «Pinout».

    The rows already had their places, so the refresh after the table's save
    placed nothing and recorded only in memory, after the write: with the
    whole-row digest the file lost the record. The negative twins (a pin
    moved drops the record) are the digest tests above and
    `test_a_pinout_changed_in_the_session_drops_the_evidence` (H6).
    """
    window = automatic_symbol
    _add_pads_below(window, 3)
    assert window.PINOUT_DRAWING_KEY in _stored_state(window)
    _name(window, monkeypatch, {str(n): f"N{n}" for n in (5, 6, 7)})
    state = _stored_state(window)
    assert {row["pin"]: row["name"] for row in state["pinout"]}["6"] == "N6"
    assert window._saved_pinout_drawing(state[window.PINOUT_DRAWING_KEY]) is not None


def test_a_row_the_drawing_did_not_have_with_a_place_of_its_own_is_not_read_apart(window, qapp, monkeypatch):
    """Negative of the second reading: a row added since the record WITH a place, or a placed row taken away, is another drawing."""
    window, _shown = _grown_and_autosaved(window, qapp, monkeypatch)
    record = window._pinout_drawn_pads
    assert window._rows_of_the_drawing(record, window.pinout) is not None
    added_bare = window.pinout + [{"pin": "7", "name": "A7"}]
    assert window._rows_of_the_drawing(record, added_bare) is not None
    added_placed = window.pinout + [{"pin": "7", "name": "A7", "symbol_side": "left", "symbol_offset": 0.0}]
    assert window._rows_of_the_drawing(record, added_placed) is None
    removed = [row for row in window.pinout if row["pin"] != "6"]
    assert window._rows_of_the_drawing(record, removed) is None, "pin 6 stood on the body; without it the rows re-flow"


def test_a_record_of_the_first_form_is_accepted_only_for_the_very_rows_it_was_made_from(window, qapp, monkeypatch):
    """`pinout_sha256` (whole rows): restored when it names the rows, turned into the drawing digest; renamed rows: refused.

    Limit (review of H7, finding 3): the first-form digest is built here with
    today's `_legacy_pinout_digest`, so a drift of that function from the
    formula the old records were written with cannot show. The literal
    fixture is `test_fix_1120_h8.test_a_first_form_record_written_by_the_old_formula_is_read`.
    """
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    keys = window._pinout_drawn_pads[0]
    from kicadgen.services.symbol_draft import pads_json
    first_form = {"pads": pads_json(keys), "pinout_sha256": window._legacy_pinout_digest(window.pinout)}
    restored = window._saved_pinout_drawing(first_form)
    assert restored is not None and restored[1] == window._pinout_digest(window.pinout, keys)
    window.pinout = [dict(row, name="X") for row in window.pinout]
    assert window._saved_pinout_drawing(first_form) is None, "the whole-row digest cannot tell a name from a place"


def test_the_functional_symbol_toggle_writes_the_record_of_the_rows_it_stores(window, monkeypatch, tmp_path):
    """The relay toggle: the file's record names the stored rows (box, then composition); the box's record never names the composition."""
    from tests.test_relay_symbol_gui import DPDT
    from tests.ui_flow_helpers import package_extraction, prepare, run_extraction, soic_geometry
    prepare(window, monkeypatch, tmp_path, "K1")
    run_extraction(window, package_extraction(soic_geometry(), pinout=DPDT))
    window._toggle_functional_symbol(False)
    state = _stored_state(window)
    box_record = window._saved_pinout_drawing(state[window.PINOUT_DRAWING_KEY])
    assert box_record is not None, "the record of the box reached the file"
    window._toggle_functional_symbol(True)
    state = _stored_state(window)
    composed = state["pinout"]
    assert any(row.get("symbol_position") for row in composed)
    assert window._saved_pinout_drawing(state[window.PINOUT_DRAWING_KEY]) is not None
    assert window._rows_of_the_drawing(box_record, composed) is None, "the box's drawing is not the composition's"


# ── Finding 2: a drawing the fixed body refused is no evidence ──────────────

def test_rows_that_do_not_lay_out_are_a_refused_drawing():
    """`_drawing_refused`: True for a fixed body without room; False for rows that lay out and for an automatic body."""
    from kicadgen.gui.main_window import MainWindow
    fits = [{"pin": str(n), "name": "", "symbol_body": [10.16, 15.24]} for n in range(1, 7)]
    assert not MainWindow._drawing_refused(fits)
    crowded = [{"pin": str(n), "name": "", "symbol_body": [10.16, 15.24]} for n in range(1, 41)]
    assert MainWindow._drawing_refused(crowded)
    automatic = [{"pin": str(n), "name": ""} for n in range(1, 41)]
    assert not MainWindow._drawing_refused(automatic), "an automatic body never refuses room"


@pytest.mark.parametrize("restart", [False, True])
def test_a_refused_growth_then_one_that_fits_moves_no_pin(window, qapp, monkeypatch, restart):
    """The reviewer's probes h6d/h6e: 2 x 20 refused by the fixed body, then 2 x 4: pins 1-6 keep their points."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    _grow(window, qapp, 20)
    assert window._drawing_refused(window.symbol_tab.rows()), "the editor holds the refused rows"
    assert window._save_project_config()
    if restart:
        _restart(window)
    _grow(window, qapp, 4)
    assert _moved(before, _editor_points(window)) == {}


def test_without_the_record_a_refused_drawing_tells_nothing(window, qapp, monkeypatch):
    """Negative: no record of the stored drawing: after the refusal nothing says where pins stood, the rows re-flow."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    _grow(window, qapp, 20)
    window._pinout_drawn_pads = None
    _grow(window, qapp, 4)
    assert _moved(before, _editor_points(window)) != {}, "no evidence, never a guess"


def test_without_the_record_a_drawing_that_laid_out_is_still_the_evidence(window, qapp, monkeypatch):
    """Positive twin: a growth the body held (2 x 5), then 2 x 4, no record: the editor's own drawing keeps the pins."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    _grow(window, qapp, 5)
    assert not window._drawing_refused(window.symbol_tab.rows())
    window._pinout_drawn_pads = None
    _grow(window, qapp, 4)
    assert _moved(before, _editor_points(window)) == {}
