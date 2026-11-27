"""@brief A new analysis keeps the declared pin attributes and shows the pins a dropped stack had hidden (2026-11-19).

`MainWindow._settle_pinout_rows` makes the pinout of a new analysis current
on three paths: no hand-typed name in conflict (the analysis replaces the
pinout), a conflict answered «keep» (`_keep_symbol_layout`) and a conflict
answered «replace». The declared per-pin attributes
(`symbol.SYMBOL_PIN_ATTRIBUTE_KEYS`: graphic style, hidden flag, text size,
supply rail) used to survive only the «keep» path; the two others dropped
every `symbol_*` key. And wherever the layout was dropped, a pin hidden only
because it stood under the visible pin of a stack stayed hidden ALONE.

Every test goes through `_settle_pinout_rows`, with its positive and its
negative: a surviving pin keeps its attributes, a pin that disappears takes
them with it; a stack whose layout is dropped shows the pin it had hidden,
a stack whose layout is kept keeps it hidden, and the pin the user hid on
purpose stays hidden in both.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.generators.symbol import (PIN_STACK_HIDDEN_KEY, SYMBOL_FIELDS_KEY,  # noqa: E402
                                        SYMBOL_PIN_ATTRIBUTE_KEYS, SYMBOL_SHARED_DECLARED_KEYS)
from tests.test_symbol_pin_attributes_kept import ATTRIBUTES  # noqa: E402
from tests.test_symbol_stack_invariant import NAMES, TYPES, _rows as _stacked_rows  # noqa: E402

#: The three ways `_settle_pinout_rows` makes a candidate current.
PATHS = ("no conflict", "keep", "replace")


def _attributes_of(rows, per_pin_only=False):
    """{pin: its declared attribute keys} for the rows that carry any; `per_pin_only` leaves out the symbol-level ones."""
    found = {}
    for row in rows:
        kept = {key: row[key] for key in row if key in SYMBOL_PIN_ATTRIBUTE_KEYS
                and not (per_pin_only and key in SYMBOL_SHARED_DECLARED_KEYS)}
        if kept:
            found[str(row["pin"])] = kept
    return found


def _settle(window, monkeypatch, path, previous, pads, candidate, conflict_pin):
    """Run `_settle_pinout_rows` on `path` and return the asked conflicts (None when nothing was asked).

    @param conflict_pin Pin whose name the user typed by hand, differently
        from the candidate, on the «keep»/«replace» paths.
    """
    window.pinout = [dict(row) for row in previous]
    monkeypatch.setattr(window, "_symbol_pad_ids", lambda: list(pads))
    asked = []

    def answer(conflicts, proposed, vanished=()):
        """The user's answer, recorded."""
        asked.append(dict(conflicts))
        return (window.USER_PIN_NAMES_KEEP if path == "keep"
                else window.USER_PIN_NAMES_REPLACE)
    monkeypatch.setattr(window, "_ask_user_pin_names", answer)
    window._user_pin_names = {} if path == "no conflict" else {conflict_pin: "MINE"}
    window._settle_pinout_rows([dict(row) for row in candidate])
    return asked or None


def _four_pins(layout: bool):
    """Four pins; 1 and 4 carry the declared attributes, every pin a position when `layout`."""
    rows = [{"pin": str(n), "name": f"P{n}"} for n in (1, 2, 3, 4)]
    rows[0].update(ATTRIBUTES)
    rows[3].update(ATTRIBUTES)
    if layout:
        for index, row in enumerate(rows):
            row["symbol_position"] = [-7.62, 2.54 * index]
            row["symbol_angle"] = 0
    return rows


@pytest.mark.parametrize("layout", [True, False], ids=["hand-made layout", "attributes only"])
@pytest.mark.parametrize("path", PATHS)
def test_a_surviving_pin_keeps_its_attributes_and_a_vanished_one_takes_them(window, monkeypatch,
                                                                            path, layout):
    """Pads 1, 2, 3: pin 1 survives with its attributes, pin 4 is gone with its own."""
    candidate = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}, {"pin": "3", "name": "C"}]
    asked = _settle(window, monkeypatch, path, _four_pins(layout), ["1", "2", "3"], candidate, "2")
    assert (asked is None) is (path == "no conflict"), "the question is asked only on a conflict"
    rows = window.pinout
    assert sorted(str(row["pin"]) for row in rows) == ["1", "2", "3"]
    # Positive: the surviving pin keeps every declared PER-PIN attribute.
    # CONTRACT CHANGED 2026-11-19: the symbol's own fields follow the symbol
    # (`symbol.carry_symbol_level_keys`), so every new row carries them.
    per_pin = {key: value for key, value in ATTRIBUTES.items() if key not in SYMBOL_SHARED_DECLARED_KEYS}
    assert _attributes_of(rows, per_pin_only=True) == {"1": per_pin}
    assert all(row[SYMBOL_FIELDS_KEY] == ATTRIBUTES[SYMBOL_FIELDS_KEY] for row in rows)
    # Negative: no layout key survives a pin set that changed, and the
    # attributes of pin 4 went with it (no row, nothing moved onto another pin).
    assert not any(key.startswith("symbol_") and key not in SYMBOL_PIN_ATTRIBUTE_KEYS
                   for row in rows for key in row)
    names = {str(row["pin"]): row["name"] for row in rows}
    assert names["2"] == ("MINE" if path == "keep" else "B")


@pytest.mark.parametrize("path", PATHS)
def test_a_surviving_pad_the_analysis_does_not_name_keeps_its_attributes(window, monkeypatch, path):
    """Pads 1, 2, 3, 5; the analysis names 2 and 3: pad 1 keeps its attributes on a row of its own."""
    candidate = [{"pin": "2", "name": "B"}, {"pin": "3", "name": "C"}]
    _settle(window, monkeypatch, path, _four_pins(False), ["1", "2", "3", "5"], candidate, "2")
    by_pin = {str(row["pin"]): row for row in window.pinout}
    assert by_pin["1"] == {"pin": "1", "name": "", **ATTRIBUTES}
    # Negative: pad 5 never declared anything and pin 4 is no pad any more.
    assert "5" not in by_pin and "4" not in by_pin


def _stack_candidate(count):
    """The analysis names pads 1..count as the stacked rows did (same names and types)."""
    return [{"pin": str(i + 1), "name": NAMES[i], "electrical_type": TYPES[i]} for i in range(count)]


def _hidden(rows):
    return {str(row["pin"]) for row in rows if row.get("symbol_pin_hidden")}


@pytest.mark.parametrize("path", PATHS)
def test_a_dropped_stack_leaves_no_lone_hidden_pin(window, monkeypatch, path):
    """Pins 1, 2, 3 stacked on 1 (2 hidden by the stack, 3 by the user); pad 5 is gone.

    The pin set changes, so every path drops the layout: pin 2 is shown
    again, pin 3 -- hidden on purpose -- stays hidden.
    """
    previous = _stacked_rows()
    assert previous[1].get(PIN_STACK_HIDDEN_KEY) and _hidden(previous) == {"2", "3"}
    _settle(window, monkeypatch, path, previous, ["1", "2", "3", "4"], _stack_candidate(4), "4")
    rows = window.pinout
    assert sorted(str(row["pin"]) for row in rows) == ["1", "2", "3", "4"]
    assert _hidden(rows) == {"3"}
    assert not any(PIN_STACK_HIDDEN_KEY in row for row in rows)
    assert not any("symbol_position" in row for row in rows), "the layout was dropped"


def test_a_kept_stack_keeps_its_hidden_pins(window, monkeypatch):
    """Negative twin: «keep» with the same pins carries the layout, so the stack still hides pin 2."""
    previous = _stacked_rows()
    _settle(window, monkeypatch, "keep", previous, ["1", "2", "3", "4", "5"], _stack_candidate(5), "4")
    rows = window.pinout
    assert _hidden(rows) == {"2", "3"}
    assert [str(row["pin"]) for row in rows if row.get(PIN_STACK_HIDDEN_KEY)] == ["2"]
    positions = {str(row["pin"]): row.get("symbol_position") for row in rows}
    assert positions["1"] is not None and positions["1"] == positions["2"] == positions["3"]
    assert {str(row["pin"]): row["name"] for row in rows}["4"] == "MINE"


MPN = [{"name": "MPN", "value": "X-1", "visible": False}]


@pytest.mark.parametrize("path", PATHS)
def test_the_symbol_fields_survive_an_analysis_that_renumbers_every_pad(window, monkeypatch, path):
    """Rows 1..4 carry the MPN field; the new analysis names pads A1..A4: no pin number survives.

    Positive: the field follows the symbol onto every new row. Negative: the
    per-pin graphic style of pin 1 does NOT land on A1 (another pin number:
    the per-pin attributes follow their number, never a guess).
    """
    previous = [{"pin": str(n), "name": f"P{n}", SYMBOL_FIELDS_KEY: MPN} for n in (1, 2, 3, 4)]
    previous[0]["symbol_pin_style"] = "inverted"
    candidate = [{"pin": f"A{n}", "name": f"Q{n}"} for n in (1, 2, 3, 4)]
    _settle(window, monkeypatch, path, previous, [f"A{n}" for n in (1, 2, 3, 4)], candidate, "A2")
    rows = window.pinout
    assert sorted(str(row["pin"]) for row in rows) == ["A1", "A2", "A3", "A4"]
    assert all(row.get(SYMBOL_FIELDS_KEY) == MPN for row in rows), "the field went with the symbol"
    assert not any("symbol_pin_style" in row for row in rows), "a per-pin attribute is not moved to A1"


def test_an_analysis_that_names_no_pin_keeps_the_fields_on_unnamed_pad_rows(window, monkeypatch):
    """No row left by the analysis: one unnamed row per pad carries the fields (what the editor adds anyway).

    Negative twin: without fields before, nothing is added (an empty pinout still means «no names»).
    """
    previous = [{"pin": "1", "name": "P1", SYMBOL_FIELDS_KEY: MPN}, {"pin": "2", "name": "P2", SYMBOL_FIELDS_KEY: MPN}]
    _settle(window, monkeypatch, "no conflict", previous, ["A1", "A2"], [], "A1")
    assert window.pinout == [{"pin": "A1", "name": "", SYMBOL_FIELDS_KEY: MPN},
                             {"pin": "A2", "name": "", SYMBOL_FIELDS_KEY: MPN}]
    _settle(window, monkeypatch, "no conflict", [{"pin": "1", "name": "P1"}], ["A1", "A2"], [], "A1")
    assert window.pinout == []
