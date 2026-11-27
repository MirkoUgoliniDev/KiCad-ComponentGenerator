"""@brief Review of H2 (2026-11-20, fixer H3): symbol pins of added pads persisted, array pitch per axis, stack names.

Coordinator decision of this round: «pins already in the symbol never move
when pads are added». The places `symbol.place_added_pins` gives the pins on a
body of FIXED size are stored in the project pinout (the footprint's
«Applica», or the symbol tab's load when no draft is pending), so they survive
a restart and a later naming in «Pinout»; a body without a stored size keeps
re-flowing as before.

Findings covered here (the pure placement contracts live in
`test_fix_1120_h1.py`, updated there):

1. a drawing on a body grown by the placement stays the evidence once the new
   pads are named (window level);
2. the placement survives a restart; a failed project write rolls it back;
4. a declared pitch or row spacing goes to an axis only when the pads agree
   with it there;
5. «Crea serie…» on a pad rotated off the axes: the default clears the
   diagonal copies, and the remedy never cites values already met;
6. a stack whose member had its own pin length is named as a stack;
7. the editor's drawing is matched to the pads by copper, not by number;
8. one two-column rule for the editor and the generator.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
import pytest

from kicadgen.generators.symbol import _editor_sides, two_column_side

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from test_fix_1120_h1 import (_add_pads_below, _editor_points, _layout, _name_in_pinout, _points,  # noqa: E402,F401
                              automatic_symbol, fixed_symbol)
from test_footprint_pad_commands import _package, fp, numbers  # noqa: E402,F401
from test_footprint_pad_drag import _show  # noqa: E402


# ── Finding 8: one two-column rule ──────────────────────────────────────────

@pytest.mark.parametrize("count", [1, 4, 5, 7])
def test_the_editor_and_the_generator_give_the_same_default_sides(qapp, count):
    """`SymbolTab.set_data` and `symbol._editor_sides` both call `two_column_side`: the larger half on the left."""
    from kicadgen.gui.symbol_tab import SymbolTab
    numbers_ = [str(n) for n in range(count, 0, -1)]  # out of order on purpose
    rows = [{"pin": number, "name": ""} for number in numbers_]
    tab = SymbolTab()
    try:
        tab.set_data("Part", rows, "L:Part", numbers_)
        editor = {row["pin"]: row["symbol_side"] for row in tab.draft_rows()}
    finally:
        tab.deleteLater()
    generator = {row["pin"]: row["symbol_side"] for row in _editor_sides(rows)}
    assert editor == generator
    assert sum(side == "left" for side in editor.values()) == (count + 1) // 2


def test_a_declared_side_is_kept_by_the_shared_rule():
    """Negative: the rule only fills a side a row does not name."""
    rows = [{"pin": "1", "name": "", "symbol_side": "right"}, {"pin": "2", "name": ""}]
    assert [row["symbol_side"] for row in _editor_sides(rows)] == ["right", "right"]
    assert (two_column_side(0, 2), two_column_side(1, 2)) == ("left", "right")


# ── Finding 2: the placement is stored with the project ─────────────────────

def _stored_pinout(window):
    """The pinout as the project file holds it (what a restart reads)."""
    from kicadgen.gui.project_state import read_project_config
    return [dict(row) for row in read_project_config(window._open_project_folder)["pinout"]]


def _restart(window):
    """A restart: a new process remembers no pads, then the project is opened through the real open path.

    CONTRACT CHANGED (2026-11-20, review of H3, finding 8): the stored pinout
    was copied into the window by hand; the project is now read and applied
    by `_open_project_at` (`_switch_project` -> `_apply_project_state`), as a
    restart does, so what the file does not hold is lost here too.
    """
    window._symbol_tab_pads = None
    window._symbol_placement_history = []
    window._open_project_at(window._open_project_folder, save_current=False)


def test_the_placement_survives_a_restart_and_a_later_naming(automatic_symbol):
    """The reviewer's probe: pads added, the program restarted, then named in «Pinout»: no pin moves."""
    window = automatic_symbol
    _add_pads_below(window, 3)
    shown = _editor_points(window)
    stored = {row["pin"]: row for row in _stored_pinout(window)}
    assert set(stored) == {str(n) for n in range(1, 8)}, "every pin of the symbol is in the project file"
    assert all(stored[number].get("symbol_offset") is not None for number in stored), "with its place"
    _restart(window)
    assert _editor_points(window) == shown
    _name_in_pinout(window, {str(n): f"N{n}" for n in (5, 6, 7)})
    assert _editor_points(window) == shown


def test_a_grown_body_survives_the_naming_of_the_new_pads(automatic_symbol, tmp_path):
    """Finding 1 (the reviewer's probe): ten pads grow the body; named afterwards, nothing moves and the file is written."""
    window = automatic_symbol
    original = _editor_points(window)
    _add_pads_below(window, 10)
    shown = _editor_points(window)
    assert {number: shown[number] for number in original} == original
    assert window.symbol_tab.rows()[0]["symbol_body"] != [10.16, 10.16], "the body grew"
    _name_in_pinout(window, {str(n): f"N{n}" for n in range(5, 15)})
    assert _editor_points(window) == shown
    assert window._save_applied_electrical_symbol(tmp_path / "Part.kicad_sym") is not None, \
        window.symbol_tab.status.text()


def test_a_failed_project_write_puts_the_pinout_back(automatic_symbol, monkeypatch):
    """Negative of finding 2: the footprint's «Applica» fails to write: the pinout keeps neither the new rows nor their places."""
    from PyQt6.QtWidgets import QMessageBox
    window = automatic_symbol
    before = [dict(row) for row in window.pinout]
    spec = {"rows": 4, "columns": 1, "pitch_x": 1.27, "pitch_y": 1.27, "scheme": "rows", "start": 5, "prefix": ""}
    assert window._create_pad_array(3, spec)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: None)
    monkeypatch.setattr(window, "_save_project_config", lambda force=False: False)
    assert not window.apply_footprint_draft()
    assert window.pinout == before


def _seven_pads(window, qapp, monkeypatch):
    """A window whose APPLIED footprint has seven pads while the pinout names four automatic pins on a fixed body."""
    pads = [PinSpec(str(n), -6.0 + 2.0 * ((n - 1) % 4), -3.0 + 1.5 * ((n - 1) // 4), 1.2, .6) for n in range(1, 8)]
    window = _show(window, qapp, monkeypatch, _package(pads))
    window.pinout = [{"pin": str(n), "name": "", "symbol_body": [10.16, 10.16]} for n in range(1, 5)]
    return window


def _generation_finished(window, monkeypatch):
    """Run the window's own end of a generation (`_on_generated`) without a worker, FreeCAD or a file on disk."""
    monkeypatch.setattr(window, "_cad_result_is_current", lambda: True)
    monkeypatch.setattr(window, "_reconcile_pinout_with_written_footprint", lambda: None)
    monkeypatch.setattr(window, "_save_applied_electrical_symbol", lambda *args, **kwargs: None)
    monkeypatch.setattr(window, "_draw_preview_3d", lambda *args, **kwargs: None)
    window._on_generated("Part.kicad_mod")


def test_a_generation_stores_the_placement_of_the_pads_it_brought(window, qapp, monkeypatch):
    """Pads that came with a generation (no footprint «Applica»): its end places them and stores the places.

    CONTRACT CHANGED (2026-11-20, review of H3, finding 6): the symbol tab's
    load stored them; a load is a read (component check, export comparison,
    tab switch, a second window) and stores nothing now. The generation's end
    writes the project anyway, so the places go there.
    """
    window = _seven_pads(window, qapp, monkeypatch)
    _generation_finished(window, monkeypatch)
    stored = {row["pin"]: row for row in _stored_pinout(window)}
    assert set(stored) == {str(n) for n in range(1, 8)}
    shown = _editor_points(window)
    _restart(window)
    assert _editor_points(window) == shown


def test_the_symbol_load_alone_stores_nothing(window, qapp, monkeypatch):
    """Negative of the test above (finding 6): the same rows placed by a plain load are shown, never written."""
    window = _seven_pads(window, qapp, monkeypatch)
    saved = []
    original = window._save_project_config
    monkeypatch.setattr(window, "_save_project_config",
                        lambda force=False: saved.append(force) or original(force=force))
    window._refresh_symbol_tab(force=True)
    assert len(_editor_points(window)) == 7, "the editor shows every pad's pin"
    assert saved == [] and len(window.pinout) == 4


def test_the_symbol_load_stores_nothing_over_unapplied_symbol_edits(window, qapp, monkeypatch):
    """Negative: the editor holds a draft: its «Applica» stores the rows, the load writes nothing."""
    window = _seven_pads(window, qapp, monkeypatch)
    monkeypatch.setattr(window.symbol_tab, "has_pending_edits", lambda: True)
    saved = []
    monkeypatch.setattr(window, "_save_project_config", lambda force=False: saved.append(force) or True)
    window._refresh_symbol_tab(force=True, persist=True)
    assert saved == [] and len(window.pinout) == 4


# ── Finding 7: the drawing is matched by copper ─────────────────────────────

A, B, C, D = (("a",), ("b",), ("c",), ("d",))


def test_a_swap_keeps_every_pin_matched_through_the_renumbering():
    from kicadgen.gui.main_window import MainWindow
    renames, same = MainWindow._pins_of_the_drawing([("1", A), ("2", B), ("3", C)], [("1", B), ("2", A), ("3", C)])
    assert renames == {"1": "2", "2": "1"} and same == ["1", "2", "3"]


def test_the_same_numbers_on_other_copper_are_not_the_same_pins_after_a_new_analysis():
    """Negative: a new analysis gives numbers 1 and 2 to other copper: only pin 3 keeps its point.

    CONTRACT CHANGED (2026-11-20, review of H3, finding 1): the copper decides
    only after a new analysis (`by_copper`, the window's «copper» reset); a
    pad nudged or resized in the footprint editor keeps its number and is the
    same pin (`test_fix_1120_h4.py`).
    """
    from kicadgen.gui.main_window import MainWindow
    before, after = [("1", A), ("2", B), ("3", C)], [("1", D), ("2", ("e",)), ("3", C)]
    assert MainWindow._pins_of_the_drawing(before, after, by_copper=True) == ({}, ["3"])
    assert MainWindow._pins_of_the_drawing(before, after) == ({}, ["1", "2", "3"])


def test_the_editor_drawing_follows_a_swap_of_two_pads(automatic_symbol):
    """In the window: the editor's rows, numbered for the pads before a swap, come back in the new numbering."""
    window = automatic_symbol
    shown = list(window._draft_pad_keys())
    window.symbol_tab.rows()  # the applied rows of pins 1-4
    swapped = [(shown[1][0], shown[0][1]), (shown[0][0], shown[1][1])] + shown[2:]
    window._symbol_tab_pads = swapped
    before = {row["pin"]: row for row in window.symbol_tab.rows()}
    rows, same = window._symbol_drawing_reference(shown)
    after = {row["pin"]: row for row in rows}
    assert same == ["1", "2", "3", "4"]
    assert after["1"]["symbol_side"] == before["2"]["symbol_side"] and after["2"]["symbol_side"] == before["1"]["symbol_side"]
    moved = [(shown[0][0], ("elsewhere",))] + shown[1:]
    window._symbol_tab_pads = moved
    # CONTRACT CHANGED (2026-11-20, review of H3, finding 1): a pad whose
    # copper changed under the same number is still that pin; only after a
    # new analysis is it no evidence.
    assert window._symbol_drawing_reference(shown)[1] == ["1", "2", "3", "4"], "pad 1 nudged: still pin 1"
    window._symbol_drawing_reset = "copper"
    assert window._symbol_drawing_reference(shown)[1] == ["2", "3", "4"], "after a new analysis: no evidence"


# ── Finding 6: a member's own pin length ────────────────────────────────────

def test_a_stack_whose_member_had_its_own_length_is_named_a_stack(qapp):
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    try:
        tab.set_data("Part", [{"pin": "1", "name": "GND", "electrical_type": "power_in"},
                              {"pin": "2", "name": "GND", "electrical_type": "power_in", "symbol_pin_length": 5.08},
                              {"pin": "3", "name": "OUT"}], "L:Part", ["1", "2", "3"])
        assert tab.stack_pins(["1", "2"], anchor="1")
        assert tab.undo_step_name() == ("impila pin {pins}", {"pins": "1, 2"})
    finally:
        tab.deleteLater()


def test_a_pin_outside_the_stack_losing_its_length_is_no_stack(qapp):
    """Negative: the same key dropped from a pin OUTSIDE the stack is a reset of the layout, not a stack."""
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    try:
        tab.set_data("Part", [{"pin": "1", "name": "GND", "electrical_type": "power_in"},
                              {"pin": "2", "name": "GND", "electrical_type": "power_in"},
                              {"pin": "3", "name": "OUT", "symbol_pin_length": 5.08}], "L:Part", ["1", "2", "3"])
        before = tab.draft_rows()
        assert tab.stack_pins(["1", "2"], anchor="1")
        after = tab.draft_rows()
        assert tab._stack_step_name(before, after) == ("impila pin {pins}", {"pins": "1, 2"})
        for row in after:
            if row["pin"] == "3":
                row.pop("symbol_pin_length", None)
        assert tab._stack_step_name(before, after) is None
    finally:
        tab.deleteLater()


# ── Finding 4: a declared value goes where the pads agree ───────────────────

def _declared(window, qapp, monkeypatch, places, spacing=7.62):
    """1.7 mm THT pads at `places`, a declared 2.54 mm pitch and `spacing` mm row spacing; 1 mm grid."""
    from kicadgen.core.tolerances import TerminalDimensions
    pads = [PinSpec(str(n), x, y, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0)
            for n, (x, y) in enumerate(places, start=1)]
    package = _package(pads, terminal_dimensions=TerminalDimensions(roles={"pitch": {"nom_mm": 2.54}}))
    window = _show(window, qapp, monkeypatch, package)
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (1.0, 1.0))
    window._declared_row_spacing = spacing
    return window


def test_gapped_rows_put_the_pitch_along_them_and_the_row_spacing_across(window, qapp, monkeypatch):
    """Two rows of pads 10.16 mm apart (four pitches), 7.62 mm across: the nearest neighbour (Y) no longer takes the pitch."""
    window = _declared(window, qapp, monkeypatch, [(0.0, 0.0), (10.16, 0.0), (0.0, 7.62), (10.16, 7.62)])
    assert window._default_array_pitch(0) == pytest.approx((2.54, 7.62))


def test_one_pin_per_row_puts_the_row_spacing_on_its_axis(window, qapp, monkeypatch):
    """Two pads 7.62 mm apart on Y: the row spacing (one value away) takes Y, the pitch (three away) does not."""
    window = _declared(window, qapp, monkeypatch, [(0.0, 0.0), (0.0, 7.62)])
    assert window._default_array_pitch(0) == pytest.approx((2.54, 7.62))


def test_a_square_grid_cannot_tell_the_row_axis_and_falls_back(window, qapp, monkeypatch):
    """Negative: pads 7.62 mm apart on both axes agree with either way: neither declared value is guessed."""
    window = _declared(window, qapp, monkeypatch, [(0.0, 0.0), (7.62, 0.0), (0.0, 7.62)])
    assert window._declared_array_pitch(0) == (None, None)
    assert window._default_array_pitch(0) == pytest.approx((2.0, 2.0))


def test_a_row_that_contradicts_the_pitch_gives_it_to_no_axis(window, qapp, monkeypatch):
    """Negative: a neighbour 4 mm away is on no multiple of 2.54 mm; the empty Y axis does not take the pitch by elimination."""
    window = _declared(window, qapp, monkeypatch, [(0.0, 0.0), (4.0, 0.0)], spacing=None)
    assert window._declared_array_pitch(0) == (None, None)


# ── Finding 5: a pad rotated off the axes ───────────────────────────────────

def _bar(window, qapp, monkeypatch, rotation):
    """Two 2 x 0.5 mm SMD bars at `rotation` degrees, 10 mm apart on X; 0.1 mm grid."""
    pads = [PinSpec("1", 0.0, 0.0, 2.0, 0.5, rotation_deg=rotation),
            PinSpec("2", -10.0, 0.0, 2.0, 0.5, rotation_deg=rotation)]
    window = _show(window, qapp, monkeypatch, _package(pads))
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (0.1, 0.1))
    return window


def _spec(pitch, rows=2, columns=2):
    return {"rows": rows, "columns": columns, "pitch_x": pitch[0], "pitch_y": pitch[1], "scheme": "rows",
            "start": 3, "prefix": ""}


def test_the_default_pitch_of_a_rotated_pad_clears_the_diagonal_copies(window, qapp, monkeypatch):
    """The reviewer's probe: (1.0, 1.0) cleared the copies along X and Y and the diagonal ones touched."""
    window = _bar(window, qapp, monkeypatch, 45.0)
    pitch = window._default_array_pitch(0)
    floor = window._array_pitch_floor(0)
    assert pitch[0] > floor[0] + 0.5 or pitch[1] > floor[1] + 0.5, "one axis was raised past the side-by-side floor"
    for sign in (1, -1):
        assert window._pad_array_refusal(0, _spec((pitch[0], sign * pitch[1]))) == ""


def test_an_unrotated_pad_keeps_the_side_by_side_floor(window, qapp, monkeypatch):
    """Negative: an axis-aligned bar's diagonal copies are apart once the side-by-side ones are: no axis is raised."""
    window = _bar(window, qapp, monkeypatch, 0.0)
    floor = window._array_pitch_floor(0)
    assert window._default_array_pitch(0) == pytest.approx(tuple(window._on_paste_grid(value, 0.1) for value in floor))


def test_a_diagonal_overlap_names_the_values_with_the_other_pitch(window, qapp, monkeypatch):
    """A 2 x 2 array at (1, 1) mm: side by side the copies are apart; the remedy names the diagonal's own values.

    CONTRACT CHANGED (2026-11-20, review of H3, finding 3): the remedy names
    the two copies the validation found touching and the grid values of X
    (with the array's Y) and of Y (with its X) at which the array is
    accepted; the `diagonal` parameter of the side-by-side limits is gone
    (`_array_lattice_contact` measures every off-axis copy).
    """
    window = _bar(window, qapp, monkeypatch, 45.0)
    reason = window._pad_array_refusal(0, _spec((1.0, 1.0)))
    assert "in diagonale" in reason and "(e 1 mm in Y)" in reason and "(e 1 mm in X)" in reason
    assert "le copie di questo pad si toccano" not in reason, "never the side-by-side values the pitch already meets"
    fit_x = window._array_off_axis_clear_pitch(0, (1.0, 1.0), (2, 2), 0.2, 0, 0.1)
    fit_y = window._array_off_axis_clear_pitch(0, (1.0, 1.0), (2, 2), 0.2, 1, 0.1)
    assert fit_x > 1.0 and fit_y > 1.0, "the values named are beyond the array's own pitch"
    assert f"Con {fit_x:g} mm in X" in reason and f"con {fit_y:g} mm in Y" in reason
    assert window._pad_array_refusal(0, _spec((fit_x, 1.0))) == "" and window._pad_array_refusal(0, _spec((1.0, fit_y))) == ""


def test_copies_too_close_side_by_side_keep_the_axis_remedy(window, qapp, monkeypatch):
    """Negative: one row at 0.5 mm is short of the side-by-side limit: the axis text, no diagonal."""
    window = _bar(window, qapp, monkeypatch, 45.0)
    reason = window._pad_array_refusal(0, _spec((0.5, 1.0), rows=1))
    assert "Aumenta il passo: le copie di questo pad si toccano" in reason and "diagonale" not in reason


def test_copies_apart_that_meet_another_pad_get_the_direction_remedy(window, qapp, monkeypatch):
    """Negative: copies far apart running into pad 2: no pitch value is named, the direction is."""
    window = _bar(window, qapp, monkeypatch, 45.0)
    reason = window._pad_array_refusal(0, _spec((-5.0, 1.0), rows=1, columns=3))
    assert "passo negativo" in reason and "fino a" not in reason
