"""@brief A pin's declared attributes are not layout: the main window keeps them where it drops a layout (2026-11-18).

`generators.symbol.SYMBOL_PIN_ATTRIBUTE_KEYS` names the row keys that say
what a pin is drawn like wherever it stands (graphic style, hidden flag, size
of its texts). The main window used to treat every `symbol_*` key as layout:

- a pin that only had a style counted as a hand-made layout, so the automatic
  functional composition was skipped (`_compose_functional_symbol`,
  `_keep_symbol_layout`);
- switching «Simbolo funzionale» off stripped the style with the layout;
- a new analysis with other pins stripped it from the pins that were still
  there.

Now the attributes stay on every pin that survives and go only with a pin
that disappears. Each rule has its negative: a real layout key still counts
as a layout, and a pin that is gone takes its attributes with it.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.generators.symbol import (PIN_GRAPHIC_STYLE_KEY, SYMBOL_FIELDS_KEY,  # noqa: E402
                                        SYMBOL_PIN_ATTRIBUTE_KEYS, SYMBOL_SHARED_DECLARED_KEYS)
from kicadgen.generators.symbol_relay import COMPOSED_KEY  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from tests.test_relay_symbol_gui import DPDT, _action  # noqa: E402
from tests.ui_flow_helpers import package_extraction, prepare, run_extraction, soic_geometry  # noqa: E402

#: One value per declared attribute key, as the symbol editor stores them.
ATTRIBUTES = {PIN_GRAPHIC_STYLE_KEY: "inverted", "symbol_pin_hidden": True, "symbol_pin_text_size": 1.0,
              "symbol_pin_rail": "ground",
              # CONTRACT CHANGED 2026-11-19: the user fields of the symbol
              # are declared data kept with the attributes.
              "symbol_fields": [{"name": "MPN", "value": "X-1", "visible": False}]}
STALE_LAYOUT_LINE = "Disposizione del simbolo scelta a mano non più valida"


def _attributes_of(rows, per_pin_only=False):
    """{pin: its declared attribute keys} for the rows that carry any; `per_pin_only` leaves out the symbol-level ones."""
    found = {}
    for row in rows:
        kept = {key: row[key] for key in row if key in SYMBOL_PIN_ATTRIBUTE_KEYS
                and not (per_pin_only and key in SYMBOL_SHARED_DECLARED_KEYS)}
        if kept:
            found[str(row["pin"])] = kept
    return found


def _layout_keys(rows):
    return sorted({key for row in rows for key in row if gui.MainWindow._is_symbol_layout_key(key)})


def _logged(window, text):
    return any(text in str(line) for line in window._log_lines)


def test_the_table_of_attribute_keys_is_the_one_under_test():
    """Every declared attribute key is exercised here; a key added to the table must be added to this file."""
    assert set(ATTRIBUTES) == set(SYMBOL_PIN_ATTRIBUTE_KEYS)
    for key in SYMBOL_PIN_ATTRIBUTE_KEYS:
        assert key.startswith(gui.MainWindow.SYMBOL_LAYOUT_PREFIX)
        assert not gui.MainWindow._is_symbol_layout_key(key)
    # Negative: the layout keys of the editor, the pin length among them, are layout.
    for key in ("symbol_position", "symbol_angle", "symbol_body", "symbol_offset", "symbol_pin_length",
                "symbol_graphics", "symbol_side"):
        assert gui.MainWindow._is_symbol_layout_key(key)
    assert not gui.MainWindow._is_symbol_layout_key("name")


@pytest.mark.parametrize("key", sorted(SYMBOL_PIN_ATTRIBUTE_KEYS))
def test_a_row_with_only_a_declared_attribute_is_not_a_hand_made_layout(key):
    rows = [{"pin": "1", "name": "A", key: ATTRIBUTES[key]}, {"pin": "2", "name": "B", "symbol_side": "right"}]
    assert not gui.MainWindow._has_custom_symbol_layout(rows)
    # Negative: the same rows with one position are a layout somebody made.
    rows[1]["symbol_position"] = [0.0, 2.54]
    assert gui.MainWindow._has_custom_symbol_layout(rows)


# ── (a) the automatic functional composition ────────────────────────────

def test_a_styled_pin_does_not_stop_the_functional_composition_and_keeps_its_style(window, monkeypatch, tmp_path):
    prepare(window, monkeypatch, tmp_path, "K1")
    run_extraction(window, package_extraction(soic_geometry(), pinout=DPDT))
    # Back to the box, then one pin gets its declared attributes: no layout at all.
    _action(window).setChecked(False)
    rows = [dict(row) for row in window.pinout]
    assert _layout_keys(rows) == []
    rows[0].update(ATTRIBUTES)
    window.pinout = rows
    window._set_project_option("functional_symbol", True)
    assert window._compose_functional_symbol() is True, "attributes alone are not a custom layout"
    assert all(row.get(COMPOSED_KEY) for row in window.pinout)
    assert _attributes_of(window.pinout) == {"1": ATTRIBUTES}


def test_a_hand_made_layout_still_stops_the_automatic_composition(window, monkeypatch, tmp_path):
    """Negative of the test above: the difference is one real layout key."""
    prepare(window, monkeypatch, tmp_path, "K2")
    run_extraction(window, package_extraction(soic_geometry(), pinout=DPDT))
    _action(window).setChecked(False)
    rows = [dict(row) for row in window.pinout]
    rows[0].update(ATTRIBUTES)
    rows[0]["symbol_offset"] = 2.54
    window.pinout = rows
    window._set_project_option("functional_symbol", True)
    assert window._compose_functional_symbol() is False
    assert not any(row.get(COMPOSED_KEY) for row in window.pinout)
    assert _attributes_of(window.pinout) == {"1": ATTRIBUTES}, "and nothing was touched"


# ── (b) «Simbolo funzionale» switched off ───────────────────────────────

def test_switching_the_functional_symbol_off_keeps_the_declared_attributes(window, monkeypatch, tmp_path):
    prepare(window, monkeypatch, tmp_path, "K3")
    run_extraction(window, package_extraction(soic_geometry(), pinout=DPDT))
    rows = [dict(row) for row in window.pinout]
    assert all(row.get(COMPOSED_KEY) for row in rows)
    rows[2].update(ATTRIBUTES)
    window.pinout = rows
    _action(window).setChecked(False)
    assert _layout_keys(window.pinout) == [], "the composed layout is gone: the box is back"
    assert _attributes_of(window.pinout) == {"3": ATTRIBUTES}, "what the pin is declared to look like stays"
    # Negative: the pins that declared nothing got nothing.
    assert all(not key.startswith("symbol_") for row in window.pinout if row["pin"] != "3" for key in row)
    # And the way back composes again, the attributes still there.
    _action(window).setChecked(True)
    assert all(row.get(COMPOSED_KEY) for row in window.pinout)
    assert _attributes_of(window.pinout) == {"3": ATTRIBUTES}


# ── (c) a new analysis: `_keep_symbol_layout` ───────────────────────────

def _previous(layout: bool):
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
def test_a_new_analysis_with_other_pins_keeps_the_attributes_of_the_pins_that_survive(window, layout):
    previous = _previous(layout)
    rows = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}, {"pin": "3", "name": "C"}]
    result = window._keep_symbol_layout(rows, previous, ["1", "2", "3"])
    assert [row["pin"] for row in result] == ["1", "2", "3"]
    assert _layout_keys(result) == [], "the layout of four pins does not fit three: automatic again"
    # CONTRACT CHANGED 2026-11-19: the user fields describe the whole symbol
    # (`symbol.carry_symbol_level_keys`): they reach EVERY new row, whichever
    # pin numbers survive; the per-pin attributes still follow their pin.
    per_pin = {key: value for key, value in ATTRIBUTES.items() if key not in SYMBOL_SHARED_DECLARED_KEYS}
    assert _attributes_of(result, per_pin_only=True) == {"1": per_pin}, \
        "pin 1 is still there and keeps them; pin 4 took its own away"
    assert all(row[SYMBOL_FIELDS_KEY] == ATTRIBUTES[SYMBOL_FIELDS_KEY] for row in result), "the symbol's fields stay"
    assert [row["name"] for row in result] == ["A", "B", "C"]
    # The log speaks of a dropped layout only when there was one.
    assert _logged(window, STALE_LAYOUT_LINE) is layout


def test_the_same_pins_keep_layout_and_attributes_together(window):
    """The path that already worked: nothing of it changes."""
    previous = _previous(True)
    rows = [{"pin": str(n), "name": f"N{n}"} for n in (1, 2, 3, 4)]
    result = window._keep_symbol_layout(rows, previous, ["1", "2", "3", "4"])
    assert [row["symbol_position"] for row in result] == [row["symbol_position"] for row in previous]
    assert _attributes_of(result) == {"1": ATTRIBUTES, "4": ATTRIBUTES}
    assert not _logged(window, STALE_LAYOUT_LINE)


def test_a_surviving_pad_the_analysis_does_not_name_keeps_its_attributes_on_a_row_of_its_own(window):
    previous = _previous(False)
    # Pads 1, 2, 3 and 5; the analysis names 2 and 3 only. Pad 1 had attributes, pad 5 is new.
    rows = [{"pin": "2", "name": "B"}, {"pin": "3", "name": "C"}]
    result = window._keep_symbol_layout(rows, previous, ["1", "2", "3", "5"])
    by_pin = {row["pin"]: row for row in result}
    assert by_pin["1"] == {"pin": "1", "name": "", **ATTRIBUTES}
    # Negative: pad 5 never declared anything and pin 4 is no pad any more: neither gets a row.
    assert sorted(by_pin) == ["1", "2", "3"]


def test_the_kept_attributes_are_copies(window):
    """A kept value must not alias the previous rows, which the caller may still hold."""
    previous = _previous(False)
    previous[0]["symbol_pin_text_size"] = [1.0]  # a mutable stand-in
    result = window._keep_symbol_layout([{"pin": "1", "name": "A"}], previous, ["1"])
    assert result[0]["symbol_pin_text_size"] == [1.0]
    assert result[0]["symbol_pin_text_size"] is not previous[0]["symbol_pin_text_size"]
