"""@brief A symbol crash draft remembers the pads its rows were numbered for (open case of M7, 2026-11-19).

The footprint draft renumbers pads (a swap 1 <-> 2), the symbol rows follow
the pads and the symbol draft is checkpointed; the program crashes. The new
process loads the rows numbered for the APPLIED pads (the footprint draft is
only offered), so the recovery file, bound to the renumbered rows, matched
nothing and was never offered -- the next checkpoint overwrote it. The file
now records the pads (`symbol_draft.save_draft(pads=)`), and a new editor
renumbers the draft back onto the pads it was made for.

Each rule has a positive and a negative case that differ structurally:

- a draft written with its pads, read by a NEW editor told other pads with
  the same copper, is offered renumbered: the edit lands on the same pad;
  the same file stripped of its pads (an old file) is not offered;
- pads with OTHER copper are not followed: nothing is guessed, the file is
  left untouched;
- an old file (no pads) whose baseline matches loads exactly as before;
- the window writes the pads the editor's rows are numbered for.
No AI, no network.
"""
import json

import pytest

pytest.importorskip("PyQt6")

from kicadgen.gui.symbol_tab import SymbolTab  # noqa: E402
from kicadgen.services import symbol_draft  # noqa: E402
from test_footprint_pad_commands import _package, fp, symbol  # noqa: E402,F401
from test_pad_renumber_pin_follow import swap_pads_1_and_2  # noqa: E402

ROWS = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}, {"pin": "3", "name": "C"}]
#: The rows numbered for the pads after the swap 1 <-> 2: pad A is «2» now.
SWAPPED = [{"pin": "2", "name": "A"}, {"pin": "1", "name": "B"}, {"pin": "3", "name": "C"}]
#: Copper of the three pads (place, size...): what `pad_renames` follows.
COPPER = {"A": (-1.0, 0.0, 1.0, 0.5), "B": (1.0, 0.0, 1.0, 0.5), "C": (0.0, 2.0, 1.0, 0.5)}
APPLIED_PADS = [("1", COPPER["A"]), ("2", COPPER["B"]), ("3", COPPER["C"])]
SWAPPED_PADS = [("2", COPPER["A"]), ("1", COPPER["B"]), ("3", COPPER["C"])]


def _types(rows):
    """{pin: (name, electrical type)}."""
    return {row["pin"]: (row["name"], row.get("electrical_type")) for row in rows}


def _crash_with_swapped_draft(path):
    """A first editor, rows numbered for the swapped pads, types pad A («2») as input, then is lost."""
    first = SymbolTab()
    first.set_draft_pads(SWAPPED_PADS)
    first.set_data("Part", SWAPPED, "L:Part", ["2", "1", "3"])
    first.set_recovery_path(path)
    assert first.set_pin_attributes(["2"], electrical_type="input")
    first.deleteLater()


def _new_process_editor(path, pads=APPLIED_PADS):
    """The editor of a NEW process: rows in the applied numbering, as the window loads them."""
    tab = SymbolTab()
    tab.set_draft_pads(pads)
    tab.set_data("Part", ROWS, "L:Part", ["1", "2", "3"])
    tab.set_recovery_path(path)
    return tab


def test_the_recovery_file_records_the_pads_of_its_rows(qapp, tmp_path):
    path = tmp_path / ".symbol-draft.json"
    _crash_with_swapped_draft(path)
    assert symbol_draft.draft_pads(path) == SWAPPED_PADS


def test_a_new_process_offers_the_draft_renumbered_onto_the_same_pad(qapp, tmp_path):
    path = tmp_path / ".symbol-draft.json"
    _crash_with_swapped_draft(path)
    tab = _new_process_editor(path)
    try:
        assert tab.has_recoverable_draft(), "the crash draft is offered"
        # Rewritten in the new numbering: a later binding finds it by its baseline.
        assert symbol_draft.draft_pads(path) == APPLIED_PADS
        assert _types(symbol_draft.load_draft(path, tab.rows()))["1"] == ("A", "input")
        tab.recover_draft()
        assert _types(tab.draft_rows())["1"] == ("A", "input"), "pad A's edit, under its applied number"
        assert _types(tab.draft_rows())["2"][1] != "input"
    finally:
        tab.deleteLater()


def test_the_same_file_without_its_pads_is_not_offered(qapp, tmp_path):
    """Negative: what the new process did before the field existed -- the baseline matches nothing."""
    path = tmp_path / ".symbol-draft.json"
    _crash_with_swapped_draft(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("pads")
    path.write_text(json.dumps(data), encoding="utf-8")
    tab = _new_process_editor(path)
    try:
        assert not tab.has_recoverable_draft()
    finally:
        tab.deleteLater()


def test_pads_with_other_copper_are_not_followed_and_the_file_is_untouched(qapp, tmp_path):
    """Negative: the new pads are not the same copper (a new analysis), so no renumbering is inferred."""
    path = tmp_path / ".symbol-draft.json"
    _crash_with_swapped_draft(path)
    before = path.read_bytes()
    other = [(number, (x + 5.0, y, w, h)) for number, (x, y, w, h) in APPLIED_PADS]
    tab = _new_process_editor(path, pads=other)
    try:
        assert not tab.has_recoverable_draft()
        assert path.read_bytes() == before
    finally:
        tab.deleteLater()


def test_an_old_file_without_pads_loads_as_before(qapp, tmp_path):
    """A file written before the field existed, bound to the applied rows: offered as always."""
    path = tmp_path / ".symbol-draft.json"
    first = SymbolTab()
    first.set_data("Part", ROWS, "L:Part", ["1", "2", "3"])
    first.set_recovery_path(path)
    assert first.set_pin_attributes(["1"], electrical_type="input")
    first.deleteLater()
    assert "pads" not in json.loads(path.read_text(encoding="utf-8")), "no pads told: none written"
    tab = _new_process_editor(path)
    try:
        assert tab.has_recoverable_draft()
        tab.recover_draft()
        assert _types(tab.draft_rows())["1"] == ("A", "input")
    finally:
        tab.deleteLater()


def test_the_window_crash_draft_is_recovered_on_the_applied_pads_by_a_new_editor(symbol):
    """The real flow: the window swaps pads 1 and 2 in the footprint draft, the symbol follows, pad A («2» in
    the draft) is typed power_in and checkpointed; a NEW editor fed as the window feeds it after a restart
    (applied pads, applied pinout) offers it with power_in on pin 1, pad A's applied number."""
    window = symbol
    tab = window.symbol_tab
    path = window._symbol_recovery_path()
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    window._refresh_symbol_tab(force=True)
    swap_pads_1_and_2(window)
    window._refresh_symbol_tab()
    assert {row["pin"]: row["name"] for row in tab.rows()}["2"] == "A"
    assert tab.set_pin_attributes(["2"], electrical_type="power_in")
    tab._checkpoint.flush()
    assert symbol_draft.draft_pads(path) == tab.draft_pads() == [
        (str(n), tuple(k)) for n, k in window._symbol_tab_pads], "the window told the editor its pads"
    applied = window._electrical_pad_keys(window._applied_package_pins())
    fresh = SymbolTab()
    try:
        fresh.set_draft_pads(applied)
        fresh.set_data(window._component_name(), [dict(row) for row in window.pinout],
                       f"KiCadGen:{window._component_name()}", [number for number, _key in applied])
        fresh.set_recovery_path(path)
        assert fresh.has_recoverable_draft()
        fresh.recover_draft()
        rows = {row["pin"]: row for row in fresh.draft_rows()}
        assert rows["1"]["name"] == "A" and rows["1"]["electrical_type"] == "power_in"
        assert rows["2"].get("electrical_type") != "power_in"
    finally:
        fresh.deleteLater()
