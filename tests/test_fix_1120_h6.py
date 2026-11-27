"""@brief Review of H5 (2026-11-20, fixer H6): evidence of the stored pinout's drawing, undo links, kept rows, field pads.

Coordinator principle of this round: «pins already in the symbol never move
when pads are added»; the project file is written only by user actions that
write. Coordinator decision for finding 1: the placement is NOT put into the
timer autosave (transient field values would store it); the project keeps the
EVIDENCE instead -- the pad keys the stored pinout was last drawn for, with
the digest of that pinout (`symbol_pinout_pads`) -- and the pure
`symbol.place_added_pins` reproduces the session's placement on opening.

Findings covered:

1. pads added by the fields of a pin header or castellated module (autosave
   only) keep the pins of a fixed body after a restart and an A -> B -> A
   switch; an automatic body still re-flows; a record whose digest no longer
   names the stored pinout is not trusted; a read writes nothing;
2. a pad apply before the first placement is a link of the undo chain;
3. a new package (analysis, answer) forgets the placements and the rows kept
   aside by an undo;
4. a field pad is its number also after a new analysis (`by_copper`).

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
import json

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from test_fix_1120_h1 import _add_pads_below, _editor_points, _name_in_pinout, automatic_symbol  # noqa: E402,F401
from test_fix_1120_h3 import _restart, _stored_pinout  # noqa: E402
from test_fix_1120_h5 import _header, _moved  # noqa: E402
from test_footprint_pad_commands import _package, fp, numbers  # noqa: E402,F401
from test_review_r3_m12_1119 import castellated  # noqa: E402,F401

#: A 10.16 x 15.24 mm symbol body: fixed, as the user's «Applica» stores it.
FIXED_BODY = (10.16, 15.24)


def _stored_state(window):
    """The `state` object of the open project's file."""
    from kicadgen.gui.project_state import project_config_path
    return json.loads(project_config_path(window._open_project_folder).read_text(encoding="utf-8"))["state"]


def _grow_header(window, qapp, columns=4):
    """The header's fields gain columns (no «Applica»); the editor shows them; the 2 s autosave writes.

    @return The editor points shown after the growth.
    """
    window.field_cols.setValue(columns)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)
    shown = _editor_points(window)
    assert window._save_project_config(), "the autosave writes the changed fields (not forced)"
    return shown


# ── Finding 1: the evidence of the stored pinout's drawing ──────────────────

def test_a_header_grown_by_its_fields_keeps_its_pins_after_a_restart(window, qapp, monkeypatch):
    """The reviewer's probe A: 2 x 3 -> 2 x 4 on a fixed body, autosave only, restart: no pin moves."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    shown = _grow_header(window, qapp)
    assert _moved(before, shown) == {}
    assert len(_stored_pinout(window)) == 6, "the autosave stores no placement"
    record = _stored_state(window)[window.PINOUT_DRAWING_KEY]
    assert len(record["pads"]) == 6, "the stored rows were last drawn for the six pads, not the eight shown"
    drawn = window._pinout_drawn_pads
    _restart(window)
    assert window._pinout_drawn_pads == drawn, "the keys come back as tuples from the JSON file"
    assert window.field_cols.value() == 4
    assert _editor_points(window) == shown
    assert len(_stored_pinout(window)) == 6, "opening and showing wrote nothing"


def test_a_header_with_an_automatic_body_still_reflows_after_a_restart(window, qapp, monkeypatch):
    """Negative: no stored body size; the evidence is there too, but an automatic body re-flows."""
    window = _header(window, qapp, monkeypatch, None)
    before = _editor_points(window)
    shown = _grow_header(window, qapp)
    _restart(window)
    after = _editor_points(window)
    assert after == shown
    assert after["4"][0] < 0 < before["4"][0], "pin 4 follows the automatic two-column rule"


def test_a_castellated_module_grown_by_its_sides_keeps_its_pins_after_a_restart(castellated):
    """The reviewer's probe A (castellated): a side gains two contacts, autosave only, restart: no pin moves."""
    window = castellated
    ids = window._symbol_pad_ids()
    window.pinout = [{"pin": n, "name": f"N{n}", "symbol_body": [30.48, 30.48]} for n in ids]
    assert window._save_project_config(force=True)
    window._refresh_symbol_tab(force=True)
    before = _editor_points(window)
    window._sides[-1]["count"] = int(window._sides[-1]["count"]) + 2
    window._draw_preview()
    window._refresh_symbol_tab(force=True)
    shown = _editor_points(window)
    assert _moved(before, shown) == {}
    assert window._save_project_config()
    _restart(window)
    assert len(window._symbol_pad_ids()) == len(ids) + 2
    assert _editor_points(window) == shown


def _project_b(window):
    """A second project of the working folder, with nothing in it."""
    folder = window._library_root() / "OtherPart"
    (folder / "docs").mkdir(parents=True)
    state = {"project_kind": "board_module", "widgets": {}, "sides": []}
    (folder / "project_config.json").write_text(json.dumps(
        {"format": "kicadgen-project", "version": 1, "state": state}), encoding="utf-8")
    return folder


def test_a_header_grown_by_its_fields_keeps_its_pins_across_a_project_switch(window, qapp, monkeypatch):
    """A -> B -> A: the switch flushes A's fields; back in A the pins stand where the session showed them."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    folder_a = window._open_project_folder
    window.field_cols.setValue(4)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)
    shown = _editor_points(window)
    window._open_project_at(_project_b(window))
    assert window._open_project_folder != folder_a
    window._open_project_at(folder_a)
    assert window._open_project_folder == folder_a and window.field_cols.value() == 4
    window._refresh_symbol_tab(force=True)
    assert _editor_points(window) == shown


def test_a_record_that_no_longer_names_the_stored_rows_is_not_trusted(window, qapp, monkeypatch):
    """Negative: a pin of the stored pinout moved by hand after the record: no evidence, the rows re-flow as before H6.

    CONTRACT CHANGED (2026-11-20, review of H6, finding 1): the hand edit was
    a NAME, which moves no pin; the record now describes where the pins
    stand (pin set, places, body, pin length), so the stale edit is a pin
    put on the other side (the renamed twin is the positive test below).
    """
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    shown = _grow_header(window, qapp)
    from kicadgen.gui.project_state import project_config_path
    path = project_config_path(window._open_project_folder)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["state"]["pinout"][0]["symbol_side"] = "right"
    path.write_text(json.dumps(document), encoding="utf-8")
    _restart(window)
    assert window._saved_pinout_drawing(document["state"][window.PINOUT_DRAWING_KEY]) is None
    # The load drew the edited rows unchanged for the eight pads: THAT is the new record.
    assert len(window._pinout_drawn_pads[0]) == 8
    assert _moved(before, _editor_points(window)) != {}, "without evidence the automatic rows re-flow"
    assert _editor_points(window) != shown


def test_a_record_whose_rows_were_only_renamed_by_hand_is_still_trusted(window, qapp, monkeypatch):
    """Positive twin: a name edited by hand moves no pin: the record still names the drawing, no pin moves."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    shown = _grow_header(window, qapp)
    from kicadgen.gui.project_state import project_config_path
    path = project_config_path(window._open_project_folder)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["state"]["pinout"][0]["name"] = "EDITED"
    path.write_text(json.dumps(document), encoding="utf-8")
    _restart(window)
    assert window._saved_pinout_drawing(document["state"][window.PINOUT_DRAWING_KEY]) is not None
    assert _editor_points(window) == shown


def test_a_pinout_changed_in_the_session_drops_the_evidence(window, qapp, monkeypatch):
    """Negative in memory: a pin moved since the record is not described by it.

    CONTRACT CHANGED (2026-11-20, review of H6, finding 1): every row was
    RENAMED, which moves no pin and now keeps the evidence (see the next
    test); a pin given another side is what drops it.
    """
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    assert window._pinout_drawing_evidence() is not None
    window.pinout = [dict(row, symbol_side="right") if row["pin"] == "1" else dict(row) for row in window.pinout]
    assert window._pinout_drawing_evidence() is None
    state = window._project_file_state(window._project_state_text())
    assert window.PINOUT_DRAWING_KEY not in state, "a stale record is never written"


def test_a_pinout_renamed_in_the_session_keeps_the_evidence(window, qapp, monkeypatch):
    """Positive twin: names, types and styles move no pin of a fixed body: the record stays and is written."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    window.pinout = [dict(row, name="X", electrical_type="input") for row in window.pinout]
    assert window._pinout_drawing_evidence() is not None
    state = window._project_file_state(window._project_state_text())
    assert window.PINOUT_DRAWING_KEY in state


def test_recording_the_evidence_never_makes_the_project_changed(window, qapp, monkeypatch):
    """A symbol load records the evidence (a read): the autosave writes nothing; a field change writes it with the fields."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    assert window._pinout_drawn_pads is not None
    assert window.PINOUT_DRAWING_KEY not in _stored_state(window), "recorded after the forced save"
    assert not window._save_project_config(), "the record alone is no change"
    window.field_pitch.setValue(2.0)
    qapp.processEvents()
    assert window._save_project_config()
    assert window.PINOUT_DRAWING_KEY in _stored_state(window)


def test_a_project_without_the_record_opens_as_before(window, qapp, monkeypatch):
    """Negative: an older project file has no record; nothing is invented on opening.

    CONTRACT CHANGED (2026-11-20, review of H6, finding 3): the assertion
    held whatever the opening did; now the file's missing record restores
    nothing, and the record after opening is exactly the one the load's own
    drawing made (the six pads shown, the digest of their drawing).
    """
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    assert window.PINOUT_DRAWING_KEY not in _stored_state(window)
    assert window._saved_pinout_drawing(_stored_state(window).get(window.PINOUT_DRAWING_KEY)) is None
    _restart(window)
    keys, digest = window._pinout_drawn_pads
    assert [number for number, _identity in keys] == [str(n) for n in range(1, 7)]
    assert digest == window._pinout_digest(window.pinout, keys)


def test_a_stored_record_with_a_wrong_digest_is_not_restored(window, qapp, monkeypatch):
    """Negative of the restore: the same pads with a digest of another drawing give no record; the right digest does."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    assert window._save_project_config(force=True)
    record = _stored_state(window)[window.PINOUT_DRAWING_KEY]
    assert window._saved_pinout_drawing(record) is not None
    wrong = dict(record, layout_sha256="0" * 64)
    assert window._saved_pinout_drawing(wrong) is None
    assert window._saved_pinout_drawing(dict(record, layout_sha256="not hex")) is None


# ── Finding 2: a pad apply before the first placement is a link ─────────────

def test_a_nudge_before_the_first_placement_is_a_link_of_the_undo(automatic_symbol):
    """The reviewer's probe C: nudge applied, ten pads added, both undone: the original pinout and body come back."""
    window = automatic_symbol
    original = [dict(row) for row in window.pinout]
    assert window._symbol_placement_history == []
    assert window._move_package_pads([0], 0.1, 0.0)
    assert window.apply_footprint_draft()
    assert len(window._symbol_placement_history) == 1, "a link even with no placement on record"
    entry = window._symbol_placement_history[0]
    assert entry["before"] is entry["after"], "a pass-through holds one copy"
    _add_pads_below(window, 10)
    window._undo_footprint_drawing()
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert window.pinout == original


def test_a_nudge_before_the_first_placement_then_a_symbol_edit_puts_nothing_back(automatic_symbol):
    """Negative: a pin placed elsewhere after the placement breaks the chain, links or not."""
    window = automatic_symbol
    assert window._move_package_pads([0], 0.1, 0.0)
    assert window.apply_footprint_draft()
    _add_pads_below(window, 10)
    rows = [dict(row) for row in window.pinout]
    rows[0]["symbol_offset"] = float(rows[0].get("symbol_offset") or 0.0) + 2.54
    window.pinout = rows
    window._undo_footprint_drawing()
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert len(window.pinout) == 14 and window.pinout[0]["symbol_offset"] == rows[0]["symbol_offset"]


def test_the_placement_history_is_bounded(automatic_symbol, monkeypatch):
    """Links at every pad apply: the oldest entries go past the declared bound."""
    window = automatic_symbol
    monkeypatch.setattr(type(window), "SYMBOL_PLACEMENT_HISTORY_LIMIT", 2)
    for _ in range(3):
        assert window._move_package_pads([0], 0.1, 0.0)
        assert window.apply_footprint_draft()
    assert len(window._symbol_placement_history) == 2


# ── Finding 3: a new package forgets the undo's leftovers ───────────────────

def _undo_named_pads(window):
    """Pads 5-7 added, 5 named FOO, undone: the named row is kept aside."""
    _add_pads_below(window, 3)
    _name_in_pinout(window, {"5": "FOO"})
    pad5 = next(pin for pin in window.package_geometry.pins if pin.number == "5")
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert set(window._dropped_pin_rows) == {"5"}
    return pad5


def test_a_new_package_forgets_the_rows_an_undo_kept_aside(automatic_symbol):
    """The reviewer's probe B: after a new package, a pad 5 of the same copper does not bring FOO back."""
    from dataclasses import replace
    window = automatic_symbol
    pad5 = _undo_named_pads(window)
    # As an analysis or an answer does: a NEW package object with a pad 5 of the same copper.
    window.package_geometry = replace(window.package_geometry, pins=list(window.package_geometry.pins) + [pad5])
    window._symbol_drawing_reset = "copper"
    window.pinout = [{"pin": str(n), "name": f"A{n}"} for n in range(1, 5)]
    window._refresh_symbol_tab(force=True)
    assert window._dropped_pin_rows == {} and window._symbol_placement_history == []
    assert window._move_package_pads([0], 0.1, 0.0)
    assert window.apply_footprint_draft()
    assert {row["pin"]: row.get("name") for row in window.pinout}.get("5", "") != "FOO"


def test_a_pad_apply_of_the_same_package_keeps_the_rows_aside(automatic_symbol):
    """Negative: a footprint edit is no new package: the kept row waits for its pads."""
    window = automatic_symbol
    _undo_named_pads(window)
    assert window._move_package_pads([0], 0.1, 0.0)
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab(force=True)
    assert set(window._dropped_pin_rows) == {"5"}


# ── Finding 4: a field pad is its number, also after a new analysis ─────────

def _record(number, x):
    """A field-driven pad record (`footprint_pad_records` shape) at (x, 0) mm."""
    return (number, "thru_hole", x, 0.0, 0.0, 1.7, 1.7, (1.0,), (0.0, 0.0), (), ())


def test_field_pads_whose_copper_moved_stay_their_pins_after_an_analysis():
    """`by_copper` (a new analysis) does not apply to field keys: a new pitch moves every pad, no pin is lost."""
    from kicadgen.gui.main_window import MainWindow
    before = MainWindow._field_pad_keys([_record("1", -2.54), _record("2", 0.0), _record("3", 2.54)])
    after = MainWindow._field_pad_keys([_record("1", -2.0), _record("2", 0.0), _record("3", 2.0)])
    assert MainWindow._pins_of_the_drawing(before, after, by_copper=True) == ({}, ["1", "2", "3"])


def test_package_pads_whose_copper_moved_are_other_pins_after_an_analysis():
    """Negative: package keys of the same numbers, copper moved: only the unchanged pad keeps its pin."""
    from types import SimpleNamespace

    from kicadgen.gui.main_window import MainWindow
    keys = MainWindow._electrical_pad_keys.__get__(SimpleNamespace(_pad_identity=MainWindow._pad_identity))
    before = keys([PinSpec("1", -2.54, 0.0, 1.7, 1.7), PinSpec("2", 0.0, 0.0, 1.7, 1.7), PinSpec("3", 2.54, 0.0, 1.7, 1.7)])
    after = keys([PinSpec("1", -2.0, 0.0, 1.7, 1.7), PinSpec("2", 0.0, 0.0, 1.7, 1.7), PinSpec("3", 2.0, 0.0, 1.7, 1.7)])
    assert MainWindow._pins_of_the_drawing(before, after, by_copper=True)[1] == ["2"]


def test_a_header_reanalysed_with_another_pitch_keeps_the_pins_of_a_fixed_body(window, qapp, monkeypatch):
    """Window level: a header whose pitch and columns an analysis changed («copper» reset): pins 1-6 keep their points."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    window.field_pitch.setValue(2.0)
    window.field_cols.setValue(4)
    qapp.processEvents()
    window._symbol_drawing_reset = "copper"
    window._refresh_symbol_tab(force=True)
    assert _moved(before, _editor_points(window)) == {}
