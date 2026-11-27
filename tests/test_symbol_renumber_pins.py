"""@brief `SymbolTab.renumber_pins`: the pins follow renumbered pads everywhere the editor keeps rows (M3, 2026-11-19).

The window calls it when the footprint pads a pending symbol draft was
numbered for carry other numbers now (a swap, a cycle, a single renumber).
The contract pinned here, each rule with a structural positive and negative
case:

- all at once: a swap stays a swap in the baseline, the draft, every undo
  step and an offered recoverable draft;
- the wire anchors follow the pin they were drawn to;
- a rename that would put two rows on one number changes NOTHING (False);
- the renumbering is not an edit: no undo step, the pending state unchanged,
  `source_revision` grows (the applied rows carry other numbers);
- the absent-pin judgement follows the renamed pad numbers.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.gui.symbol_tab import SymbolTab, renumbered_symbol_rows  # noqa: E402


def _tab(qapp, pins=("1", "2", "3"), names=("A", "B", "C")):
    """A symbol editor loaded with one row per pin, pads equal to the pins."""
    tab = SymbolTab()
    tab.set_data("Part", [{"pin": pin, "name": name} for pin, name in zip(pins, names)],
                 "KiCadGen:Part", list(pins))
    return tab


def _draft(tab):
    """{pin: (name, electrical type)} of the draft."""
    return {row["pin"]: (row["name"], row["electrical_type"]) for row in tab.draft_rows()}


def test_a_swap_renames_baseline_draft_and_history_at_once(qapp):
    tab = _tab(qapp)
    assert tab.set_pin_attributes(["1"], electrical_type="input")
    revision = tab.source_revision()
    steps = len(tab._history)
    assert tab.renumber_pins({"1": "2", "2": "1"})
    assert _draft(tab) == {"2": ("A", "input"), "1": ("B", "passive"), "3": ("C", "passive")}
    assert {row["pin"]: row["name"] for row in tab.rows()} == {"2": "A", "1": "B", "3": "C"}
    assert tab.has_pending_edits(), "still pending: the renumbering is no edit"
    assert len(tab._history) == steps, "no undo step added"
    assert tab.source_revision() > revision, "the applied rows carry other numbers"
    tab.undo()
    assert _draft(tab)["2"] == ("A", "passive"), "the older step was renamed too"
    assert not tab.has_pending_edits()
    tab.deleteLater()


def test_a_three_cycle_is_one_rename(qapp):
    tab = _tab(qapp)
    assert tab.set_pin_attributes(["3"], electrical_type="output")
    assert tab.renumber_pins({"1": "2", "2": "3", "3": "1"})
    assert _draft(tab) == {"2": ("A", "passive"), "3": ("B", "passive"), "1": ("C", "output")}
    tab.deleteLater()


def test_a_colliding_rename_changes_nothing(qapp):
    """Negative: pad 2 renamed to 3 while the row 3 stays -- two rows on «3»: refused, untouched."""
    tab = _tab(qapp)
    assert tab.set_pin_attributes(["1"], electrical_type="input")
    before, baseline = tab.draft_rows(), tab.rows()
    revision = tab.source_revision()
    assert not tab.renumber_pins({"2": "3"})
    assert tab.draft_rows() == before and tab.rows() == baseline
    assert tab.source_revision() == revision
    tab.deleteLater()


def test_an_empty_or_identity_mapping_is_accepted_and_changes_nothing(qapp):
    tab = _tab(qapp)
    before = tab.draft_rows()
    assert tab.renumber_pins({})
    assert tab.renumber_pins({"1": "1"})
    assert tab.draft_rows() == before
    assert not tab.renumber_pins({"1": ""}), "a blank number is refused"
    tab.deleteLater()


def test_the_absent_pins_follow_the_renamed_pads(qapp):
    """The pad numbers of the source key are renamed: a renamed pad is not an absent pin."""
    tab = _tab(qapp)
    assert tab.set_pin_attributes(["1"], electrical_type="input")
    assert tab.renumber_pins({"1": "11"})
    assert tab.absent_pins() == []
    assert _draft(tab)["11"] == ("A", "input")
    tab.deleteLater()


def test_a_wire_anchored_to_a_pin_follows_it():
    """Pure helper: the anchor of a wire drawn to pin 1 names 2 after the swap; a free point and an
    element terminal anchor are left alone."""
    graphics = [{"key": "wire", "primitives": [{"points": [
        {"x": 0.0, "y": 0.0, "anchor": {"kind": "pin", "number": "1"}},
        {"x": 1.0, "y": 0.0},
        {"x": 2.0, "y": 0.0, "anchor": {"kind": "terminal", "element": "e1", "index": 0}},
        {"x": 3.0, "y": 0.0, "anchor": {"kind": "pin", "number": "3"}}]}]}]
    rows = [{"pin": "1", "symbol_graphics": graphics}, {"pin": "2", "symbol_graphics": graphics},
            {"pin": "3", "symbol_graphics": graphics}]
    renamed = renumbered_symbol_rows(rows, {"1": "2", "2": "1"})
    points = renamed[0]["symbol_graphics"][0]["primitives"][0]["points"]
    assert points[0]["anchor"] == {"kind": "pin", "number": "2"}
    assert "anchor" not in points[1]
    assert points[2]["anchor"]["kind"] == "terminal"
    assert points[3]["anchor"]["number"] == "3", "an unrenamed pin keeps its anchor"
    assert renamed[0]["symbol_graphics"] is renamed[2]["symbol_graphics"], "one shared list, renamed once"
    assert graphics[0]["primitives"][0]["points"][0]["anchor"]["number"] == "1", "the input is not changed"
    assert renumbered_symbol_rows(rows, {"2": "3"}) is None, "two rows on «3»"


def test_an_offered_recoverable_draft_is_renamed_with_the_rest(qapp, tmp_path):
    """The offered draft is kept as a snapshot in the NEW numbering: recovering it after the
    renumbering puts its edit on the renamed pin."""
    tab = _tab(qapp)
    tab.set_recovery_path(tmp_path / ".symbol-draft.json")
    assert tab.set_pin_attributes(["1"], electrical_type="input")
    # The edited draft becomes the offered one; the editor goes back to the applied rows.
    tab._recoverable = tab.draft_rows()
    tab.discard_edits()
    assert tab.set_pin_attributes(["3"], electrical_type="output")     # a pending draft of its own
    assert tab.renumber_pins({"1": "2", "2": "1"})
    assert {row["pin"]: row["electrical_type"] for row in tab._recoverable}["2"] == "input"
    tab.recover_draft()
    assert _draft(tab)["2"] == ("A", "input"), "the offered edit lands on A's renamed pin"
    tab.deleteLater()
