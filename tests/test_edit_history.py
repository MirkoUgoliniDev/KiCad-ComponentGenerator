"""@brief Names of the undo steps and the parameter history (item 20, `kicadgen/gui/edit_history.py`).

The «Modifica» menu names the step it would undo («Annulla: ruota pad 3»)
from the two snapshots around it. Each rule is pinned with a positive case
and a negative one that differs in the structure of the change only: a pad
whose angle changed is a turn, the same pad moved is a move; a renumbering
keeps every pad in place, an addition changes the count; a key stored on
every pin row names the symbol once, a per-pin key names the pins.
"""
from dataclasses import replace

import pytest

from kicadgen.core.package_geometry import PinSpec
from kicadgen.gui.edit_history import (ParameterHistory, compose_step_name, footprint_step_name,
                                       footprint_step_names, numbers_text, symbol_step_name)

PADS = [PinSpec("1", -3.0, -2.0, 1.2, .6), PinSpec("2", 3.0, -2.0, 1.2, .6),
        PinSpec("3", 3.0, 2.0, 1.2, .6), PinSpec("4", -3.0, 2.0, 1.2, .6)]


def _state(pads=PADS, **fields):
    """A footprint edit state as `MainWindow._footprint_edit_state` returns it."""
    state = {"drawings": [], "texts": {}, "pad_overrides": {}, "package_pins": list(pads),
             "package_body": (10.0, 6.0), "anchor": (0.0, 0.0), "package_exposed_pads": None,
             "package_identity": ["soic", "body_center", "top", 0.0, False]}
    state.update(fields)
    return state


def _with(pads, index, **changes):
    pads = list(pads)
    pads[index] = replace(pads[index], **changes)
    return pads


# ── Numbers listed in a name ───────────────────────────────────────────────

def test_numbers_are_listed_in_natural_order_and_abbreviated_after_three():
    assert numbers_text(["10", "2", "A1"]) == "2, 10, A1"
    assert numbers_text(["1", "1"]) == "1", "a repeated number is listed once"
    assert numbers_text([str(n) for n in range(1, 9)]) == "1, 2, 3 … (8)"
    assert numbers_text([]) == ""


# ── Footprint steps ────────────────────────────────────────────────────────

def test_a_turned_pad_is_named_a_turn_and_a_moved_pad_a_move():
    turned = footprint_step_name(_state(), _state(_with(PADS, 2, rotation_deg=90.0)))
    moved = footprint_step_name(_state(), _state(_with(PADS, 2, x_mm=4.0)))
    assert turned == ("ruota pad {pads}", {"pads": "3"})
    assert moved == ("sposta pad {pads}", {"pads": "3"})


def test_a_resized_pad_is_an_edit_not_a_move():
    assert footprint_step_name(_state(), _state(_with(PADS, 0, pad_length_mm=2.0))) == \
        ("modifica pad {pads}", {"pads": "1"})


def test_a_renumbering_keeps_every_pad_in_place_an_addition_changes_the_count():
    renumbered = _with(_with(PADS, 0, number="2"), 1, number="1")
    assert footprint_step_name(_state(), _state(renumbered)) == ("rinumera pad {pads}", {"pads": "1, 2"})
    added = PADS + [PinSpec("5", 0.0, 4.0, 1.2, .6)]
    assert footprint_step_name(_state(), _state(added)) == ("aggiungi pad {pads}", {"pads": "5"})
    assert footprint_step_name(_state(), _state(PADS[:3])) == ("elimina pad {pads}", {"pads": "4"})


def test_a_renumbered_pad_that_also_moved_is_not_called_a_renumbering():
    # Same count, other numbers, but a pad left its place: no structural renumbering.
    changed = _with(PADS, 0, number="9", x_mm=0.0)
    assert footprint_step_name(_state(), _state(changed)) == ("modifica footprint", {})


def test_drawings_texts_body_and_anchor_name_their_own_steps():
    line = {"kind": "line", "layer": "F.SilkS", "width": 0.12, "points": [[0, 0], [1, 0]]}
    assert footprint_step_name(_state(), _state(drawings=[line])) == ("aggiungi disegno", {})
    assert footprint_step_name(_state(drawings=[line, line]), _state()) == ("elimina {count} disegni", {"count": 2})
    assert footprint_step_name(_state(), _state(texts={"Value": (1.0, 2.0)})) == ("sposta testi", {})
    assert footprint_step_name(_state(), _state(package_body=(12.0, 6.0))) == ("corpo del footprint", {})
    assert footprint_step_name(_state(), _state(anchor=(1.0, 0.0))) == ("sposta ancora", {})
    assert footprint_step_name(_state(), _state(pad_overrides={"3": {"shape": "rect"}})) == \
        ("modifica pad {pads}", {"pads": "3"})


def test_one_step_with_several_kinds_is_named_by_the_pads_first():
    names = footprint_step_names(_state(), _state(_with(PADS, 1, rotation_deg=90.0), package_body=(9.0, 6.0)))
    assert names[0] == ("ruota pad {pads}", {"pads": "2"}) and names[1] == ("corpo del footprint", {})


def test_equal_states_have_no_name():
    assert footprint_step_name(_state(), _state()) is None
    assert symbol_step_name([{"pin": "1"}], [{"pin": "1"}]) is None


# ── Symbol steps ───────────────────────────────────────────────────────────

ROWS = [{"pin": "1", "name": "VCC", "electrical_type": "power_in", "symbol_body": [10, 10]},
        {"pin": "2", "name": "GND", "electrical_type": "power_in", "symbol_body": [10, 10]}]


def _rows(**per_pin):
    rows = [dict(row) for row in ROWS]
    for number, changes in per_pin.items():
        rows[int(number[1:]) - 1].update(changes)
    return rows


def test_a_per_pin_key_names_the_pins_and_a_shared_key_names_the_symbol_once():
    moved = symbol_step_name(ROWS, _rows(p2={"symbol_position": [2.54, 0]}))
    assert moved == ("sposta pin {pins}", {"pins": "2"})
    body = [dict(row, symbol_body=[12, 10]) for row in ROWS]
    assert symbol_step_name(ROWS, body) == ("corpo del simbolo", {}), \
        "the body is stored on every row: one symbol step, never «modifica pin 1, 2»"


def test_turn_rename_and_type_are_told_apart_by_the_keys_that_changed():
    assert symbol_step_name(ROWS, _rows(p1={"symbol_angle": 90})) == ("ruota pin {pins}", {"pins": "1"})
    assert symbol_step_name(ROWS, _rows(p1={"name": "VDD", "electrical_type_reviewed": False})) == \
        ("rinomina pin {pins}", {"pins": "1"})
    assert symbol_step_name(ROWS, _rows(p2={"electrical_type": "passive"})) == \
        ("tipo elettrico del pin {pins}", {"pins": "2"})
    assert symbol_step_name(ROWS, _rows(p2={"symbol_pin_hidden": True})) == \
        ("modifica pin {pins}", {"pins": "2"})


def test_with_the_drawn_placement_a_written_position_that_did_not_move_is_no_move():
    # The first geometry edit of an automatic layout writes every pin's
    # position into its row; only pin 2 is drawn somewhere else.
    after = _rows(p1={"symbol_position": [-7.62, 0], "symbol_angle": 0},
                  p2={"symbol_position": [7.62, 2.54], "symbol_angle": 180})
    drawn = {id(ROWS): {"1": (-7.62, 0, 0), "2": (7.62, 0, 180)},
             id(after): {"1": (-7.62, 0, 0), "2": (7.62, 2.54, 180)}}
    assert symbol_step_name(ROWS, after, lambda rows: drawn[id(rows)]) == ("sposta pin {pins}", {"pins": "2"})
    # Without the placement the keys alone name both pins: what the placement corrects.
    assert symbol_step_name(ROWS, after) == ("ruota pin {pins}", {"pins": "1, 2"})
    turned = {id(ROWS): drawn[id(ROWS)], id(after): {"1": (-7.62, 0, 0), "2": (7.62, 0, 90)}}
    assert symbol_step_name(ROWS, after, lambda rows: turned[id(rows)]) == ("ruota pin {pins}", {"pins": "2"})


def test_added_and_removed_pins_are_named_by_number():
    assert symbol_step_name(ROWS, ROWS + [{"pin": "3", "name": "IO"}]) == ("aggiungi pin {pins}", {"pins": "3"})
    assert symbol_step_name(ROWS, ROWS[:1]) == ("rimuovi pin {pins}", {"pins": "2"})


def test_compose_translates_the_template_then_fills_it():
    catalog = {"ruota pad {pads}": "rotate pad {pads}"}
    assert compose_step_name(("ruota pad {pads}", {"pads": "3"}), lambda s: catalog.get(s, s)) == "rotate pad 3"
    assert compose_step_name(None, str) == ""


# ── Parameter history ──────────────────────────────────────────────────────

def test_a_change_is_recorded_with_its_old_and_new_value_newest_first():
    ticks = iter(range(100, 200))
    history = ParameterHistory(clock=lambda: next(ticks))
    history.rebase({"pitch": 2.54, "rows": 2})
    assert history.note("pitch", 2.0).old == 2.54
    history.note("rows", 3)
    entries = history.entries()
    assert [(e.key, e.old, e.new) for e in entries] == [("rows", 2, 3), ("pitch", 2.54, 2.0)]
    assert entries[0].when > entries[1].when


def test_an_unchanged_value_and_a_suspended_history_record_nothing_but_move_the_baseline():
    history = ParameterHistory()
    history.rebase({"pitch": 2.54})
    assert history.note("pitch", 2.54) is None, "same value: no change"
    with history.suspended():
        assert history.note("pitch", 1.27) is None
    assert history.entries() == [] and history.current("pitch") == 1.27
    change = history.note("pitch", 2.54)
    assert (change.old, change.new) == (1.27, 2.54), "the next change starts from the suspended value"


def test_rebase_forgets_the_changes_and_the_limit_drops_the_oldest():
    history = ParameterHistory(limit=2)
    history.rebase({"a": 0})
    for value in (1, 2, 3):
        history.note("a", value)
    assert [e.new for e in history.entries()] == [3, 2]
    history.rebase({"a": 0})
    assert history.entries() == []


def test_an_unregistered_key_is_learnt_not_recorded():
    history = ParameterHistory()
    assert history.note("new", 5) is None and history.current("new") == 5
    assert history.note("new", 6).old == 5


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__])
