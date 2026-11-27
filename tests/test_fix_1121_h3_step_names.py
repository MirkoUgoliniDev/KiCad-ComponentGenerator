"""@brief R3-L1 of the 2026-11-21 re-review: a wire moved only by its anchor is no edit of its own in the undo step name.

Turning a glyph with a wire attached to one of its terminals rewrites the
wire's anchored point fallback (`symbol_glyphs.refresh_wire_anchors`), and
the step was named «modifica 2 disegni». The step name now compares the
elements with the stored x/y of their ANCHORED points left out: the coil
alone is «modifica disegno»; a step that really edits the wire too (its
anchor, a free point, its frame) still counts two.
"""
import pytest

from kicadgen.gui.edit_history import drawing_step_name, footprint_step_name


def _coil(angle=0):
    """A placed glyph record (the coil the wire is attached to)."""
    return {"key": "relay_coil", "id": "g1", "x": 0.0, "y": 0.0, "angle": angle}


def _wire(anchor_x, anchor_y, anchor=None, free=(5.08, 7.62)):
    """A wire record whose first point is anchored to the coil's terminal 0 (stored fallback x/y)."""
    anchor = {"kind": "terminal", "element": "g1", "index": 0} if anchor is None else anchor
    return {"key": "wire", "x": 0.0, "y": 0.0,
            "primitives": [{"kind": "polyline", "points": [
                {"x": anchor_x, "y": anchor_y, "anchor": anchor}, [free[0], free[1]]]}]}


# ── unit: the shared step name ───────────────────────────────────────────────

def test_a_turned_glyph_whose_wire_followed_by_its_anchor_is_one_edit():
    before = [_coil(0), _wire(0.0, 7.62)]
    after = [_coil(90), _wire(-7.62, 0.0)]
    assert drawing_step_name(before, after) == ("modifica disegno", {})


def test_a_wire_whose_anchor_changed_is_an_edit_of_its_own():
    """Negative: the anchor itself changed (re-attached to the other terminal): two elements edited."""
    before = [_coil(0), _wire(0.0, 7.62)]
    after = [_coil(90), _wire(-7.62, 0.0, anchor={"kind": "terminal", "element": "g1", "index": 1})]
    assert drawing_step_name(before, after) == ("modifica {count} disegni", {"count": 2})


def test_a_wire_whose_free_point_moved_is_an_edit_of_its_own():
    """Negative: a free (unanchored) point keeps its x/y compared."""
    before = [_coil(0), _wire(0.0, 7.62)]
    after = [_coil(90), _wire(-7.62, 0.0, free=(10.16, 7.62))]
    assert drawing_step_name(before, after) == ("modifica {count} disegni", {"count": 2})


def test_a_step_that_only_refreshed_a_fallback_is_still_named():
    """No command makes it alone, but differing lists are never an unnamed step."""
    before = [_coil(0), _wire(0.0, 7.62)]
    after = [_coil(0), _wire(1.27, 7.62)]
    assert drawing_step_name(before, after) == ("modifica disegno", {})


def test_a_footprint_text_anchor_string_stays_compared():
    """The footprint's text `anchor` is a string, not an attachment: a moved text is an edit."""
    text = {"kind": "text", "x": 1.0, "y": 2.0, "text": "A", "anchor": "bottom_left"}
    moved = dict(text, x=3.0)
    assert drawing_step_name([text], [moved]) == ("modifica disegno", {})
    assert footprint_step_name({"drawings": [text]}, {"drawings": [moved]}) is not None


# ── the symbol editor: one coil turned with a wire attached ──────────────────

def _tab_with_attached_wire(qapp):
    from kicadgen.generators.symbol_glyphs import placed_terminals
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    tab.resize(1200, 800)
    tab.set_data('SOIC', [{'pin': str(i), 'name': f'N{i}'} for i in range(1, 5)])
    assert tab.place_glyph('relay_coil', 0.0, 0.0)
    terminal = placed_terminals(tab._graphics(tab.draft_rows())[0])[0]
    tab.start_wire()
    assert tab.add_wire_point(terminal.x, terminal.y)
    assert tab.add_wire_point(terminal.x + 5.08, terminal.y)
    assert tab.finish_wire()
    assert len(tab._graphics(tab.draft_rows())) == 2
    return tab


def test_turning_only_the_coil_names_one_drawing(qapp):
    tab = _tab_with_attached_wire(qapp)
    try:
        tab._select_graphic(0)
        assert tab.selected_graphics() == [0]
        assert tab._edit_selected_graphics('rotate', 90)
        before = tab._graphics(tab._history[tab._history_index - 1])
        after = tab._graphics(tab._history[tab._history_index])
        assert before[1] != after[1], "the wire's fallback was refreshed: the case of the finding"
        assert tab.undo_step_name() == ("modifica disegno", {})
    finally:
        tab.deleteLater()


def test_an_edit_of_the_coil_and_of_the_wire_names_two_drawings(qapp):
    """Negative twin: both elements selected and given another width, each is edited (the wire's own key)."""
    tab = _tab_with_attached_wire(qapp)
    try:
        tab._select_graphic(0)
        tab._select_graphic(1, additive=True)
        assert tab.selected_graphics() == [0, 1]
        assert tab._edit_selected_graphics('width', 0.5)
        assert tab.undo_step_name() == ("modifica {count} disegni", {"count": 2})
    finally:
        tab.deleteLater()


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__])
