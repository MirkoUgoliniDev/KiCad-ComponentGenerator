"""@brief Review of H3 (2026-11-20, fixer H4): symbol pins kept by pad number, placement stored only on writes, «Crea serie» on any array.

Coordinator principle of the round: «pins already in the symbol never move
when pads are added; the placement of newly placed pins is persisted in the
project pinout, surviving restart, project switch and later naming; existing
pins on a fixed-size body keep their points; a plain automatic body still
reflows».

Findings covered here:

1. a pad nudged or resized keeps its pin (matched by number, not by copper);
   the symbol editor's drawing follows every footprint apply;
2. a project of before H1 (pads without a pinout row) whose automatic rows
   still hold loads unchanged and is not written;
3. the default pitch of «Crea serie…» suits an array of any size on a pad
   rotated off the axes; the remedy names the copies that touch;
4. a 2 x N header with only its pitch declared gets it on both axes;
5. a neighbour agrees with a declared pitch only to the printing resolution;
6. the placement is stored only by actions that write the project;
7. an undo of added pads puts the earlier pinout (and body) back;
8. negatives of the storing rules.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from test_fix_1120_h1 import _add_pads_below, _editor_points, automatic_symbol  # noqa: E402,F401
from test_fix_1120_h3 import _declared, _generation_finished, _restart, _seven_pads, _spec, _stored_pinout  # noqa: E402
from test_footprint_pad_commands import _package, fp  # noqa: E402,F401
from test_footprint_pad_drag import _show  # noqa: E402

A, B, C, D = (("a",), ("b",), ("c",), ("d",))


def _count_saves(window, monkeypatch, saved):
    """Record every project write in `saved` and still write (the window's close saves what the test changed)."""
    original = window._save_project_config
    monkeypatch.setattr(window, "_save_project_config",
                        lambda force=False: saved.append(force) or original(force=force))


def _layout_keys(rows):
    """{pin: (side, offset, position, body)} of stored rows: where each pin stands."""
    return {row["pin"]: (row.get("symbol_side"), row.get("symbol_offset"), row.get("symbol_position"),
                         row.get("symbol_body")) for row in rows}


# ── Finding 1: a pad that keeps its number keeps its pin ───────────────────

def _nudge(window):
    """Pad 3 (index 2) moved by 0.1 mm."""
    assert window._move_package_pads([2], 0.1, 0.0)


def _resize(window):
    """Pad 3 (index 2) made longer by 0.2 mm."""
    pins = list(window.package_geometry.pins)
    pins[2] = replace(pins[2], pad_length_mm=pins[2].pad_length_mm + 0.2)
    assert window._edit_footprint_draft({"package_pins": pins})


@pytest.mark.parametrize("edit", [_nudge, _resize], ids=["nudged", "resized"])
@pytest.mark.parametrize("same_draft", [False, True], ids=["applied-first", "same-draft"])
def test_a_pad_edited_in_place_keeps_its_pin_when_pads_are_added(automatic_symbol, edit, same_draft):
    """The reviewer's probe: pad 3 nudged or resized, then three pads added: no old pin moves, in the window or stored."""
    window = automatic_symbol
    original = _editor_points(window)
    edit(window)
    if not same_draft:
        assert window.apply_footprint_draft()
    _add_pads_below(window, 3)
    shown = _editor_points(window)
    assert {number: shown[number] for number in original} == original
    _restart(window)
    assert _editor_points(window) == shown, "what was stored is what was shown"


def test_a_number_a_renumbering_takes_away_is_no_pin_of_the_drawing():
    """Negative of finding 1: pad 3 renumbered 9 (same copper), a new pad given number 3: 9 is the old pin, 3 is not."""
    from kicadgen.gui.main_window import MainWindow
    renames, same = MainWindow._pins_of_the_drawing([("1", A), ("3", C)], [("1", A), ("9", C), ("3", D)])
    assert renames == {"3": "9"} and same == ["1", "9"]
    # Two old numbers that would become one (old 1 renamed 2, old 2 moved AND renumbered 3, so not
    # followed) are no evidence either: number 2 has two sources, number 3 none.
    assert MainWindow._pins_of_the_drawing([("1", A), ("2", B)], [("2", A), ("3", D)]) == ({"1": "2"}, [])


def test_the_editor_drawing_follows_every_footprint_apply(automatic_symbol):
    """Pad 3 nudged and applied, then renumbered 9 and applied, the Symbol tab never shown: every pin keeps its point."""
    window = automatic_symbol
    original = _editor_points(window)
    _nudge(window)
    assert window.apply_footprint_draft()
    assert window._symbol_tab_pads == window._draft_pad_keys(), "the evidence names the pads just applied"
    pins = [replace(pin, number="9") if pin.number == "3" else pin for pin in window.package_geometry.pins]
    assert window._edit_footprint_draft({"package_pins": pins})
    assert window.apply_footprint_draft()
    after = _editor_points(window)
    assert after["9"] == original["3"], "the renumbered pin stays where pin 3 was"
    assert {number: after[number] for number in ("1", "2", "4")} == {n: original[n] for n in ("1", "2", "4")}


def test_after_a_new_analysis_only_the_same_copper_is_evidence(automatic_symbol):
    """Negative of the number rule: the analysis reset («copper») makes a nudged pad's pin lose its point evidence."""
    window = automatic_symbol
    shown = list(window._draft_pad_keys())
    window._symbol_tab_pads = [(shown[2][0], ("other copper",))] + shown[:2] + shown[3:]
    assert window._symbol_drawing_reference(shown)[1] == ["1", "2", "3", "4"]
    window._symbol_drawing_reset = "copper"
    assert window._symbol_drawing_reference(shown)[1] == ["1", "2", "4"]
    window._refresh_symbol_tab(force=True)
    assert window._symbol_drawing_reset is None, "the next load clears the reset"


# ── Finding 2: a project of before H1 whose rows still hold ────────────────

def _legacy(window, qapp, monkeypatch):
    """Six applied pads, a pinout of four automatic pins on a fixed body that also holds six (pads 5, 6 have no row)."""
    pads = [PinSpec(str(n), -6.0 + 2.0 * ((n - 1) % 3), -3.0 + 3.0 * ((n - 1) // 3), 1.2, .6) for n in range(1, 7)]
    window = _show(window, qapp, monkeypatch, _package(pads))
    window.pinout = [{"pin": str(n), "name": f"P{n}", "symbol_body": [10.16, 15.24]} for n in range(1, 5)]
    window._symbol_tab_pads = None
    return window


def test_a_legacy_project_whose_rows_hold_loads_unchanged_and_unwritten(window, qapp, monkeypatch):
    """The reviewer's g1 probe in the window: the editor draws what it always drew, the project is not written."""
    from kicadgen.generators.symbol import _editor_sides, layout_symbol, symbol_inputs
    window = _legacy(window, qapp, monkeypatch)
    full = window.pinout + [{"pin": "5", "name": ""}, {"pin": "6", "name": ""}]
    pins, body = symbol_inputs(_editor_sides(full))
    before = {placed.pin.number: (placed.x, placed.y) for placed in layout_symbol(pins, body).pins}
    saved = []
    _count_saves(window, monkeypatch, saved)
    window._refresh_symbol_tab(force=True)
    assert {number: point[:2] for number, point in _editor_points(window).items()} == before
    assert saved == [] and len(window.pinout) == 4
    assert all(row.get("symbol_offset") is None for row in window.symbol_tab.rows()), "nothing placed"


def test_a_legacy_project_whose_rows_cannot_hold_still_gets_places(window, qapp, monkeypatch):
    """Negative: seven pads on a body whose edges hold three a side: the new pins get places (shown, not written)."""
    window = _seven_pads(window, qapp, monkeypatch)
    window._refresh_symbol_tab(force=True)
    rows = {row["pin"]: row for row in window.symbol_tab.rows()}
    assert len(rows) == 7 and all(rows[n].get("symbol_offset") is not None for n in ("5", "6", "7"))
    assert len(window.pinout) == 4


# ── Finding 3: «Crea serie…» on a rotated pad, any array size ───────────────

def _long_bar(window, qapp, monkeypatch, rotation):
    """Two 6 x 0.4 mm SMD bars at `rotation` degrees, 30 mm apart on X; 0.1 mm grid."""
    pads = [PinSpec("1", 0.0, 0.0, 6.0, 0.4, rotation_deg=rotation),
            PinSpec("2", -30.0, 0.0, 6.0, 0.4, rotation_deg=rotation)]
    window = _show(window, qapp, monkeypatch, _package(pads))
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (0.1, 0.1))
    return window


SIZES = ((1, 2), (2, 1), (2, 2), (2, 3), (3, 2), (3, 3), (4, 4), (6, 6))


@pytest.mark.parametrize("rotation", [20.0, 30.0, 45.0, 60.0])
def test_the_default_pitch_of_a_rotated_pad_suits_every_array_size(window, qapp, monkeypatch, rotation):
    """The reviewer's sweep: accepted 2 x 2 and refused 2 x 3, 3 x 3, 4 x 4 before; now accepted at every size, both Y signs."""
    window = _long_bar(window, qapp, monkeypatch, rotation)
    pitch = window._default_array_pitch(0)
    for rows, columns in SIZES:
        for sign in (1, -1):
            assert window._pad_array_refusal(0, _spec((pitch[0], sign * pitch[1]), rows=rows, columns=columns)) == "", \
                (rows, columns, sign)


def test_an_unrotated_pad_keeps_the_side_by_side_floor_at_every_size(window, qapp, monkeypatch):
    """Negative: an axis-aligned bar's off-axis copies are apart once the side-by-side ones are: no axis is raised."""
    window = _long_bar(window, qapp, monkeypatch, 0.0)
    floor = window._array_pitch_floor(0)
    pitch = window._default_array_pitch(0)
    assert pitch == pytest.approx(tuple(window._on_paste_grid(value, 0.1) for value in floor))
    assert window._pad_array_refusal(0, _spec(pitch, rows=6, columns=6)) == ""


def test_the_remedy_names_the_copies_that_touch_and_values_that_are_accepted(window, qapp, monkeypatch):
    """A 3 x 3 array of the 20 degree bar at (1.8, 1.3) mm: the copies two columns and one row apart touch."""
    window = _long_bar(window, qapp, monkeypatch, 20.0)
    reason = window._pad_array_refusal(0, _spec((1.8, 1.3), rows=3, columns=3))
    assert "scarto di colonne 2, di righe 1" in reason
    fit_x = window._array_off_axis_clear_pitch(0, (1.8, 1.3), (3, 3), 0.2, 0, 0.1)
    fit_y = window._array_off_axis_clear_pitch(0, (1.8, 1.3), (3, 3), 0.2, 1, 0.1)
    assert f"Con {fit_x:g} mm in X (e 1.3 mm in Y)" in reason and f"con {fit_y:g} mm in Y (e 1.8 mm in X)" in reason
    assert window._pad_array_refusal(0, _spec((fit_x, 1.3), rows=3, columns=3)) == ""
    assert window._pad_array_refusal(0, _spec((1.8, fit_y), rows=3, columns=3)) == ""
    # The same pitch is fine for a 2 x 2 array: the offset that touches does not exist there.
    assert window._pad_array_refusal(0, _spec((1.8, 1.3), rows=2, columns=2)) == ""


# ── Findings 4 and 5: declared values and the neighbours' resolution ────────

def test_a_header_with_only_its_pitch_declared_gets_it_on_both_axes(window, qapp, monkeypatch):
    """A 2 x 2 header at 2.54 mm, row spacing not declared: each axis measures 2.54 mm on its own neighbour."""
    window = _declared(window, qapp, monkeypatch, [(0.0, 0.0), (2.54, 0.0), (0.0, 2.54), (2.54, 2.54)], spacing=None)
    assert window._declared_array_pitch(0) == pytest.approx((2.54, 2.54))
    assert window._default_array_pitch(0) == pytest.approx((2.54, 2.54))


def test_neighbours_two_pitches_away_on_both_axes_still_tie(window, qapp, monkeypatch):
    """Negative: neighbours 5.08 mm away on both axes may be a 2.54 mm pitch or a 5.08 mm row spacing: unknown."""
    window = _declared(window, qapp, monkeypatch, [(0.0, 0.0), (5.08, 0.0), (0.0, 5.08)], spacing=None)
    assert window._declared_array_pitch(0) == (None, None)


@pytest.mark.parametrize("offset, agrees", [(0.0, True), (0.004, True), (0.06, False), (-0.54, False)])
def test_a_neighbour_agrees_with_the_pitch_only_to_the_printing_resolution(window, qapp, monkeypatch, offset, agrees):
    """2.54 mm declared, the neighbour at 2.54 + `offset`: within half a printed hundredth it agrees, a fraction of a pitch off it does not.

    The reviewer's case is -0.54 (a neighbour at 2.0 mm, 21 % off the lattice),
    which the half-pad-width tolerance accepted.
    """
    window = _declared(window, qapp, monkeypatch, [(0.0, 0.0), (-(2.54 + offset), 0.0)], spacing=None)
    assert (window._declared_array_pitch(0)[0] is not None) is agrees
    if agrees:
        # The accepted pitch continues the row from its last pad: the default array is accepted.
        pitch = window._default_array_pitch(0)
        assert pitch[0] == pytest.approx(2.54)
        assert window._pad_array_refusal(0, _spec(pitch, rows=1, columns=3)) == ""


# ── Finding 6 and 8: the placement is stored only by writing actions ─────────

def test_the_storing_refresh_stores_nothing_with_a_footprint_draft_pending(window, qapp, monkeypatch):
    """Negative: the footprint's «Applica» will place and store; a refresh meanwhile writes nothing."""
    window = _seven_pads(window, qapp, monkeypatch)
    monkeypatch.setattr(window, "has_pending_footprint_edits", lambda: True)
    saved = []
    _count_saves(window, monkeypatch, saved)
    window._refresh_symbol_tab(force=True, persist=True)
    assert saved == [] and len(window.pinout) == 4


def test_the_storing_refresh_stores_nothing_during_a_working_folder_change(window, qapp, monkeypatch, tmp_path):
    """Negative: `_symbol_apply_folder` names the project being left: nothing is written into the new folder."""
    window = _seven_pads(window, qapp, monkeypatch)
    window._symbol_apply_folder = tmp_path
    saved = []
    _count_saves(window, monkeypatch, saved)
    try:
        window._refresh_symbol_tab(force=True, persist=True)
    finally:
        window._symbol_apply_folder = None
    assert saved == [] and len(window.pinout) == 4


def test_the_storing_refresh_stores_when_nothing_is_pending(window, qapp, monkeypatch):
    """Positive twin of the two negatives above: same rows, nothing pending: the places are stored."""
    window = _seven_pads(window, qapp, monkeypatch)
    window._refresh_symbol_tab(force=True, persist=True)
    assert len(_stored_pinout(window)) == 7


def test_read_paths_never_write_the_project(window, qapp, monkeypatch):
    """Finding 6: the component check, the symbol export's comparison and a tab switch only read."""
    from kicadgen.gui import main_window as gui
    window = _seven_pads(window, qapp, monkeypatch)
    saved = []
    _count_saves(window, monkeypatch, saved)
    window._refresh_symbol_tab()
    window.tabs.setCurrentIndex(gui.TAB_SYMBOL)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)
    assert saved == [] and len(window.pinout) == 4
    _generation_finished(window, monkeypatch)
    assert saved, "the generation's end is a write and stores the places"


# ── Finding 7: an undo of added pads puts the earlier pinout back ───────────

def test_undoing_added_pads_puts_the_body_and_the_rows_back(automatic_symbol):
    """Ten pads grow the body; Ctrl+Z and «Applica»: the stored body, rows and the editor's drawing are the original ones."""
    window = automatic_symbol
    original_rows = [dict(row) for row in window.pinout]
    original = _editor_points(window)
    _add_pads_below(window, 10)
    assert window.symbol_tab.rows()[0]["symbol_body"] != [10.16, 10.16], "the body grew"
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert window.pinout == original_rows
    assert _stored_pinout(window) == original_rows
    assert _editor_points(window) == original
    assert window.symbol_tab.rows()[0]["symbol_body"] == [10.16, 10.16]


def test_two_undone_applies_put_the_first_pinout_back(automatic_symbol):
    """The chain: ten pads, then two more, both undone and applied at once: the pinout before the first apply."""
    window = automatic_symbol
    original_rows = [dict(row) for row in window.pinout]
    _add_pads_below(window, 10)
    spec = {"rows": 3, "columns": 1, "pitch_x": 1.27, "pitch_y": 1.27, "scheme": "rows", "start": 15, "prefix": ""}
    last = [pin.number for pin in window.package_geometry.pins].index("14")
    assert window._create_pad_array(last, spec)
    assert window.apply_footprint_draft()
    window._undo_footprint_drawing()
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert window.pinout == original_rows


def test_an_undo_after_the_symbol_changed_puts_nothing_back(automatic_symbol):
    """Negative: a pin added to the symbol after the pads (a row without a pad) breaks the chain: the body stays grown."""
    window = automatic_symbol
    _add_pads_below(window, 10)
    grown = window.pinout[0]["symbol_body"]
    window.pinout = [dict(row) for row in window.pinout] + [{"pin": "X1", "name": "EXTRA"}]
    assert window._save_project_config(force=True)
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert window.pinout[0]["symbol_body"] == grown
    assert any(row["pin"] == "X1" for row in window.pinout)
