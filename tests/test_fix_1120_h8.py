"""@brief Review of H7 (2026-11-20, fixer H8): a drawing the fixed symbol body refused is never stored nor recorded.

Coordinator principle of this round: «pins already in the symbol never move
when pads are added»; the placement of new pins is stored only by user
actions that write; a body of fixed size keeps the points of its pins.

Findings covered:

1. a write during a growth the fixed body refused stored the rows
   `place_added_pins` gave up with (the kept pins plus a bare row for every
   pad without a place) and recorded them as the drawing: the project held
   a pinout that could not be drawn, a restart kept the refusal, and once
   the pads were back «Applica» stayed disabled. A refused drawing is now
   never stored (`_persist_symbol_placement`,
   `_placed_pinout_for_applied_pads`) nor recorded
   (`_note_shown_pinout_drawing`): the stored pinout and its record stay the
   evidence, and a size that fits again restores the kept points;
2. `_drawing_refused` judged with the lenient reading and missed an
   automatic pin on a placed pin's slot: it now uses the strict layout
   (`symbol.drawing_refused`);
3. the drawing digest's keys are checked against the keys the layout reads
   (not against its own whitelist), and the first-form record against a
   literal digest.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
import json

import pytest

pytest.importorskip("PyQt6")

from test_fix_1120_h1 import _add_pads_below, _editor_points, automatic_symbol, fake_pinout_dialog  # noqa: E402,F401
from test_fix_1120_h3 import _restart, _stored_pinout  # noqa: E402
from test_fix_1120_h5 import _header, _moved  # noqa: E402
from test_footprint_pad_commands import fp  # noqa: E402,F401

#: A 10.16 x 15.24 mm symbol body: fixed, as the user's «Applica» stores it.
FIXED_BODY = (10.16, 15.24)


def _grow(window, qapp, columns):
    """The header's fields get `columns` columns (no «Applica»); the editor is loaded for them."""
    window.field_cols.setValue(columns)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)


def _bare(rows):
    """Pin numbers of `rows` that carry no place of their own (no offset, no free position)."""
    return {row["pin"] for row in rows
            if row.get("symbol_offset") is None and row.get("symbol_position") is None}


def _refusal_names_a_new_pin(window, old_count):
    """Whether the symbol tab shows the fixed body's refusal naming a pin numbered past `old_count`.

    CONTRACT CHANGED (2026-11-21, review of H8, finding 3): the pin was read
    from the Italian status text with a regular expression, so a reworded or
    translated message failed the test for no defect. The refusal is now the
    `NoRoomForPinError` the strict layout raises on the editor's rows (its
    `pin`), and the status must show that very error in the interface
    language (`error_text`).
    """
    from kicadgen.generators.symbol import NoRoomForPinError, layout_symbol, symbol_inputs, symbol_pin_names_hidden
    rows = window.symbol_tab.rows()
    pins, body = symbol_inputs(rows)
    try:
        layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))
    except NoRoomForPinError as error:
        shown = window.symbol_tab.error_text(error) in window.symbol_tab.status.text()
        return shown and error.pin.isdigit() and int(error.pin) > old_count
    return False


# ── Finding 1: a refused drawing is never stored ─────────────────────────────

@pytest.mark.parametrize("writer", ["pinout", "persist_shown"])
def test_a_write_during_a_refused_growth_stores_no_bare_rows_and_the_pins_come_back(window, qapp, monkeypatch,
                                                                                    writer):
    """The reviewer's probes h7a/h7d: 2 x 20 refused, a write, back to 2 x 4: no pin moved, nothing refused, after a restart too."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    stored_before = _stored_pinout(window)
    record_before = window._pinout_drawn_pads
    _grow(window, qapp, 20)
    assert window._drawing_refused(window.symbol_tab.rows())
    assert _refusal_names_a_new_pin(window, 6), window.symbol_tab.status.text()
    if writer == "pinout":
        fake_pinout_dialog(window, monkeypatch, {"3": "RENAMED"})
        window._show_pinout_dialog()
    else:
        assert not window._persist_shown_symbol_placement()
    stored = _stored_pinout(window)
    assert [row["pin"] for row in stored] == [row["pin"] for row in stored_before], "no row for a pad without a place"
    assert [{k: v for k, v in row.items() if k != "name"} for row in stored] == \
        [{k: v for k, v in row.items() if k != "name"} for row in stored_before], "no place stored"
    assert window._pinout_drawn_pads[0] == record_before[0], "the refused drawing is not recorded"
    _grow(window, qapp, 4)
    assert not window._drawing_refused(window.symbol_tab.rows())
    assert _moved(before, _editor_points(window)) == {}
    window._save_project_config()
    _restart(window)
    assert _moved(before, _editor_points(window)) == {}
    assert window.symbol_tab.can_apply() or not window.symbol_tab.has_pending_edits()


def test_a_write_during_a_growth_that_fits_stores_the_placement(window, qapp, monkeypatch):
    """Positive twin: 2 x 5 fits the fixed body; the same write stores the new pins' places (the guard is the refusal, not the growth)."""
    window = _header(window, qapp, monkeypatch, FIXED_BODY)
    before = _editor_points(window)
    _grow(window, qapp, 5)
    assert not window._drawing_refused(window.symbol_tab.rows())
    fake_pinout_dialog(window, monkeypatch, {"3": "RENAMED"})
    window._show_pinout_dialog()
    stored = _stored_pinout(window)
    assert {row["pin"] for row in stored} == {str(n) for n in range(1, 11)}
    assert not _bare(stored), "every pin stored with its place"
    assert len(window._pinout_drawn_pads[0]) == 10, "the drawing stored is recorded"
    assert _moved(before, _editor_points(window)) == {}


def test_a_footprint_apply_the_fixed_body_refuses_applies_the_pads_and_leaves_the_pinout(automatic_symbol):
    """The reviewer's probes h7b/h7f: 40 package pads applied on a full body: pads applied, pinout as it was, refusal shown."""
    window = automatic_symbol
    before = _editor_points(window)
    pinout_before = [dict(row) for row in window.pinout]
    record_before = window._pinout_drawn_pads
    _add_pads_below(window, 40)
    assert not window.has_pending_footprint_edits(), "the footprint is applied all the same"
    assert len(window.package_geometry.pins) == 44
    assert window.pinout == pinout_before, "no bare row and no place stored for the refused pads"
    assert [row["pin"] for row in _stored_pinout(window)] == ["1", "2", "3", "4"]
    assert window._pinout_drawn_pads == record_before, "the refused drawing is not recorded"
    assert window._drawing_refused(window.symbol_tab.rows())
    assert _refusal_names_a_new_pin(window, 4), window.symbol_tab.status.text()
    assert window._delete_package_pads(list(range(6, 44)))
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab()
    assert not window._drawing_refused(window.symbol_tab.rows())
    shown = _editor_points(window)
    assert _moved(before, shown) == {}, "the size that fits again restores the kept points"
    _restart(window)
    assert _moved(before, _editor_points(window)) == {}


def test_a_footprint_apply_the_fixed_body_holds_stores_the_placement(automatic_symbol):
    """Negative twin: two pads the body holds are placed and stored in the same apply (no refusal, nothing held back)."""
    window = automatic_symbol
    before = _editor_points(window)
    _add_pads_below(window, 2)
    stored = _stored_pinout(window)
    assert {row["pin"] for row in stored} == {str(n) for n in range(1, 7)}
    assert not {"5", "6"} & _bare(stored)
    assert len(window._pinout_drawn_pads[0]) == 6
    assert _moved(before, _editor_points(window)) == {}


def test_a_refused_drawing_keeps_the_record_in_place(automatic_symbol):
    """`_note_shown_pinout_drawing`: pads the stored rows cannot be drawn for record nothing; pads they fit are recorded."""
    window = automatic_symbol
    record = window._pinout_drawn_pads
    keys = list(record[0])
    crowded = keys + [(str(n), ("probe", n)) for n in range(5, 45)]
    window.package_geometry = None  # the keys are the applied pads' only through the package check
    window._note_shown_pinout_drawing(crowded)
    assert window._pinout_drawn_pads == record
    fitting = keys + [("5", ("probe", 5))]
    window._note_shown_pinout_drawing(fitting)
    assert window._pinout_drawn_pads[0] == fitting


# ── Finding 2: the strict layout judges the refusal ──────────────────────────

def _one_pinned(offset):
    """Three pins on a 10.16 mm square body: pin 1 placed on the left at `offset`, pins 2 and 3 automatic."""
    body = [10.16, 10.16]
    return [{"pin": "1", "name": "", "symbol_side": "left", "symbol_offset": offset, "symbol_body": body},
            {"pin": "2", "name": "", "symbol_body": body}, {"pin": "3", "name": "", "symbol_body": body}]


def test_an_automatic_pin_on_a_placed_pins_slot_is_a_refused_drawing():
    """Pin 1 placed at 0.0, where the automatic row of pin 2 falls: the editor refuses, so does `_drawing_refused`."""
    from kicadgen.generators.symbol import NoRoomForPinError, layout_symbol, pinned_rows, symbol_inputs
    from kicadgen.gui.main_window import MainWindow
    rows = _one_pinned(0.0)
    assert pinned_rows(rows) is not None, "the lenient reading lays it out"
    pins, body = symbol_inputs(rows)
    with pytest.raises(NoRoomForPinError):
        layout_symbol(pins, body)
    assert MainWindow._drawing_refused(rows)


def test_a_placed_pin_off_the_automatic_slots_is_a_drawing():
    """Negative twin: pin 1 placed at 2.54 mm, a slot the automatic rows leave free: drawn, not refused."""
    from kicadgen.gui.main_window import MainWindow
    assert not MainWindow._drawing_refused(_one_pinned(2.54))
    # CONTRACT CHANGED (2026-11-21, R3-L2 of the re-review): an automatic
    # body is judged too, as `layout_symbol` judges it. The same rows without
    # the body still put automatic pin 2 on placed pin 1, two VISIBLE pins
    # (no legal stack), which the editor refuses: refused. A placement off
    # the automatic slots is drawn on the automatic body as on the fixed one.
    automatic = [{k: v for k, v in row.items() if k != "symbol_body"} for row in _one_pinned(0.0)]
    assert MainWindow._drawing_refused(automatic), "what the editor refuses is refused on either body"
    free = [{k: v for k, v in row.items() if k != "symbol_body"} for row in _one_pinned(2.54)]
    assert not MainWindow._drawing_refused(free)


# ── Finding 3: the digest checked against the keys the layout reads ──────────

class _ReadKeys(dict):
    """A row that remembers every key the layout reads from it."""

    seen = set()

    def get(self, key, default=None):
        """Record `key`, then read it."""
        _ReadKeys.seen.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        """Record `key`, then read it."""
        _ReadKeys.seen.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        """Record `key`, then test it."""
        _ReadKeys.seen.add(key)
        return super().__contains__(key)


def _base_rows():
    """Four pins on a fixed 15.24 mm square body: 1-3 automatic (explicit sides), 4 at a free point."""
    body = [15.24, 15.24]
    return [{"pin": "1", "name": "A", "symbol_side": "left", "symbol_body": list(body)},
            {"pin": "2", "name": "B", "symbol_side": "left", "symbol_body": list(body)},
            {"pin": "3", "name": "C", "symbol_side": "right", "symbol_body": list(body)},
            {"pin": "4", "name": "D", "symbol_position": [0.0, -10.16], "symbol_angle": 90,
             "symbol_body": list(body)}]


#: One perturbation per row key the layout may read: (rows it applies to, value).
#: Chosen to MOVE a point when the key positions pins at all; a key read by the
#: layout and missing here fails the test, so a new key cannot slip past.
_PERTURBATIONS = {
    "name": ((0,), "A_MUCH_LONGER_NAME"),
    "electrical_type": ((0,), "input"),
    "symbol_side": ((0,), "right"),
    "symbol_offset": ((0,), -5.08),
    "symbol_position": ((3,), [2.54, -10.16]),
    "symbol_angle": ((3,), 270),
    "symbol_pin_length": ((0,), 5.08),
    "symbol_pin_hidden": ((0,), True),
    "symbol_pin_text_size": ((0,), 1.0),
    "symbol_pin_style": ((0,), "inverted"),
    "symbol_pin_names_hidden": ((0, 1, 2, 3), True),
    "symbol_body": ((0, 1, 2, 3), [20.32, 15.24]),
}


def _points_of(rows):
    """{pin: (x, y, angle)} of the strict layout of `rows`."""
    from kicadgen.generators.symbol import layout_symbol, symbol_inputs, symbol_pin_names_hidden
    pins, body = symbol_inputs(rows)
    layout = layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))
    return {p.pin.number: (round(p.x, 4), round(p.y, 4), p.angle % 360) for p in layout.pins}


def test_the_drawing_digest_changes_exactly_when_a_pin_point_moves():
    """Every key the layout reads, perturbed: the digest changes if and only if a pin's point or angle moves.

    CONTRACT CHANGED (2026-11-20, review of H7, finding 3): the expectation
    was parametrised from the digest's own whitelist (`_DRAWING_ROW_KEYS`),
    so a key that positions pins and is missing from it could not show.
    The keys come from what `symbol_inputs` and `symbol_pin_names_hidden`
    actually read; the expectation from the layout's points.
    """
    from kicadgen.generators.symbol import symbol_inputs, symbol_pin_names_hidden
    from kicadgen.gui.main_window import MainWindow
    _ReadKeys.seen = set()
    spied = [_ReadKeys(row) for row in _base_rows()]
    symbol_inputs(spied)
    symbol_pin_names_hidden(spied)
    read = set(_ReadKeys.seen) - {"pin"}  # the pin number IS the digest's key, never a value of it
    assert read <= set(_PERTURBATIONS), f"keys the layout reads with no perturbation: {read - set(_PERTURBATIONS)}"
    assert set(MainWindow._DRAWING_ROW_KEYS) <= read, "the digest names a key the layout never reads"
    pads = [(str(n), ("fields", str(n))) for n in range(1, 5)]
    base = _base_rows()
    base_points, base_digest = _points_of(base), MainWindow._pinout_digest(base, pads)
    outcomes = {}
    for key in sorted(read):
        indices, value = _PERTURBATIONS[key]
        rows = [dict(row, **{key: value}) if index in indices else dict(row) for index, row in enumerate(base)]
        moved = _points_of(rows) != base_points
        changed = MainWindow._pinout_digest(rows, pads) != base_digest
        outcomes[key] = (moved, changed)
    assert {key: moved for key, (moved, _changed) in outcomes.items()} == \
        {key: changed for key, (_moved, changed) in outcomes.items()}
    # Both kinds are present, so the equality above is no coincidence of one kind.
    assert any(moved for moved, _ in outcomes.values()) and not all(moved for moved, _ in outcomes.values())


#: Rows and the digest of the record's first form (`pinout_sha256`), computed
#: ONCE on 2026-11-20 with the whole-row formula of that form (SHA-256 of
#: `json.dumps(rows, sort_keys=True, ensure_ascii=False, default=str)`), not
#: with today's `_legacy_pinout_digest`: a drift of that function fails here.
_FIRST_FORM_ROWS = [
    {"pin": "1", "name": "VCC", "electrical_type": "power_in", "symbol_body": [10.16, 10.16]},
    {"pin": "2", "name": "GND", "symbol_side": "right", "symbol_offset": 2.54, "symbol_body": [10.16, 10.16]},
    {"pin": "3", "name": "OUT", "symbol_body": [10.16, 10.16]},
]
_FIRST_FORM_DIGEST = "29b6983da42ee099b0d3facbe7bb5adb476a44dfa68c00b6a30e2059913bf462"


def test_a_first_form_record_written_by_the_old_formula_is_read(window):
    """The literal first-form digest is accepted for its rows and turned into the drawing digest; a renamed pin refuses it."""
    from kicadgen.services.symbol_draft import pads_json
    keys = [(str(n), ("fields", str(n))) for n in range(1, 4)]
    assert window._legacy_pinout_digest(json.loads(json.dumps(_FIRST_FORM_ROWS))) == _FIRST_FORM_DIGEST
    window.pinout = json.loads(json.dumps(_FIRST_FORM_ROWS))
    record = {"pads": pads_json(keys), "pinout_sha256": _FIRST_FORM_DIGEST}
    restored = window._saved_pinout_drawing(record)
    assert restored is not None and restored[1] == window._pinout_digest(window.pinout, keys)
    window.pinout = [dict(row, name="X") if row["pin"] == "3" else row for row in window.pinout]
    assert window._saved_pinout_drawing(record) is None
