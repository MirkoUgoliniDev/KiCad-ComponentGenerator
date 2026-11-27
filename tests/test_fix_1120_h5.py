"""@brief Review of H4 (2026-11-20, fixer H5): symbol pins of field-driven pads, placements stored by every own write, undo links.

Coordinator principle of this round: «pins already in the symbol never move
when pads are added»; the places of newly placed pins are stored in the
project pinout by the user actions that write (footprint «Applica», end of a
generation, «Pinout» save, symbol «Applica», the window writing its own
symbol file, the project save of an analysis or of an answered question),
never by a read, compare or preview path. A body without a stored size keeps
re-flowing.

Findings covered:

1. pin header and castellated module (pads built from the fields, no
   package) give the symbol editor pad keys, so their pins keep their points;
2. the window's own symbol file and the analysis's / answer's project save
   store the placement;
3. a pad apply that keeps the pinout is a link of the undo chain;
4. a name typed for an added pad survives its undo and comes back with it;
5. the lattice tolerance is the rounding of the two centres compared;
6. two declared values are checked off the axes too, never raised;
7. the analysis and the answer set the «copper» reset; read paths write nothing.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from kicadgen.core.pad_numbering import pad_renames  # noqa: E402
from kicadgen.core.tolerances import TerminalDimensions  # noqa: E402
from test_fix_1120_h1 import _add_pads_below, _editor_points, _name_in_pinout, automatic_symbol  # noqa: E402,F401
from test_fix_1120_h3 import _generation_finished, _restart, _seven_pads, _spec, _stored_pinout  # noqa: E402
from test_footprint_pad_commands import _package, fp, numbers  # noqa: E402,F401
from test_footprint_pad_drag import _show  # noqa: E402
from test_review_r3_m12_1119 import castellated  # noqa: E402,F401


def _moved(before, after):
    """{pin: (before, after)} of the pins of `before` that stand elsewhere (or are gone) in `after`."""
    return {number: (point, after.get(number)) for number, point in before.items() if after.get(number) != point}


# ── Finding 1: pads built from the fields ───────────────────────────────────

def _header(window, qapp, monkeypatch, body):
    """A 2 x 3 pin header drawn from the fields (no package); the pinout names its six pins on `body` (None: automatic)."""
    window = _show(window, qapp, monkeypatch, None)
    window.field_rows.setValue(2)
    window.field_cols.setValue(3)
    qapp.processEvents()
    ids = window._symbol_pad_ids()
    assert ids == [str(n) for n in range(1, 7)]
    window.pinout = [dict({"pin": n, "name": f"N{n}"}, **({"symbol_body": list(body)} if body else {}))
                     for n in ids]
    assert window._save_project_config(force=True)
    window._refresh_symbol_tab(force=True)
    return window


def test_a_header_grown_by_its_fields_keeps_every_pin_of_a_fixed_body(window, qapp, monkeypatch):
    """The reviewer's probe: 2 x 3 -> 2 x 4 on a 10.16 x 15.24 body moved pins 1-3 and put pin 4 on the other side."""
    window = _header(window, qapp, monkeypatch, (10.16, 15.24))
    assert window._symbol_tab_pads is not None, "the editor knows the pads its drawing was made for"
    before = _editor_points(window)
    window.field_cols.setValue(4)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)
    shown = _editor_points(window)
    assert _moved(before, shown) == {}
    assert set(shown) == {str(n) for n in range(1, 9)}
    assert len(_stored_pinout(window)) == 6, "a refresh is a read: nothing stored yet"
    # The generation that writes the grown header stores the places (a user action that writes).
    _generation_finished(window, monkeypatch)
    stored = {row["pin"]: row for row in _stored_pinout(window)}
    assert set(stored) == set(shown) and all(stored[n].get("symbol_offset") is not None for n in stored)
    _restart(window)
    assert _editor_points(window) == shown


def test_a_header_with_an_automatic_body_still_reflows(window, qapp, monkeypatch):
    """Negative: no stored body size, the same growth re-flows the automatic rows and stores no place."""
    window = _header(window, qapp, monkeypatch, None)
    before = _editor_points(window)
    window.field_cols.setValue(4)
    qapp.processEvents()
    window._refresh_symbol_tab(force=True)
    after = _editor_points(window)
    assert after["4"][0] < 0 < before["4"][0], "pin 4 follows the automatic two-column rule to the left"
    _generation_finished(window, monkeypatch)
    assert all(row.get("symbol_offset") is None for row in _stored_pinout(window))


def _castellated_grows(window, body):
    """The castellated module's last side gains two contacts; return the editor points before and after."""
    ids = window._symbol_pad_ids()
    window.pinout = [dict({"pin": n, "name": f"N{n}"}, **({"symbol_body": list(body)} if body else {}))
                     for n in ids]
    window._refresh_symbol_tab(force=True)
    before = _editor_points(window)
    window._sides[-1]["count"] = int(window._sides[-1]["count"]) + 2
    window._draw_preview()
    assert len(window._symbol_pad_ids()) == len(ids) + 2
    window._refresh_symbol_tab(force=True)
    return before, _editor_points(window)


def test_a_castellated_side_that_gains_contacts_keeps_the_pins_of_a_fixed_body(castellated):
    """The reviewer's probe G: a side 3 -> 5 contacts on a 30.48 mm body re-flowed every pin."""
    before, after = _castellated_grows(castellated, (30.48, 30.48))
    assert _moved(before, after) == {}


def test_a_castellated_module_with_an_automatic_body_still_reflows(castellated):
    """Negative: without a stored body the automatic rows take the new contacts and the old pins move."""
    before, after = _castellated_grows(castellated, None)
    assert _moved(before, after) != {}


def test_field_pad_keys_never_rename_a_pad_whose_copper_moved_to_another_number():
    """A header re-centred by its fields may put old pad 3's copper where pad 1 stands: no rename for field pads."""
    from kicadgen.gui.main_window import MainWindow
    # (number, type, x, y, rotation, w, h, drill, offset, overrides, footprint overrides)
    def record(number, x):
        return (number, "thru_hole", x, 0.0, 0.0, 1.7, 1.7, (1.0,), (0.0, 0.0), (), ())
    before = MainWindow._field_pad_keys([record("1", -2.54), record("2", 0.0), record("3", 2.54)])
    after = MainWindow._field_pad_keys([record("1", 2.54), record("2", 3.81), record("3", 5.08)])
    assert pad_renames(before, after) == {}
    assert MainWindow._pins_of_the_drawing(before, after) == ({}, ["1", "2", "3"]), "matched by number"
    # Negative: the package keys of the same copper (no number inside) pair old 3 with new 1.
    package = MainWindow._electrical_pad_keys.__get__(SimpleNamespace(_pad_identity=MainWindow._pad_identity))
    old = package([PinSpec("1", -2.54, 0.0, 1.7, 1.7), PinSpec("2", 0.0, 0.0, 1.7, 1.7), PinSpec("3", 2.54, 0.0, 1.7, 1.7)])
    new = package([PinSpec("1", 2.54, 0.0, 1.7, 1.7), PinSpec("2", 3.81, 0.0, 1.7, 1.7), PinSpec("3", 5.08, 0.0, 1.7, 1.7)])
    assert pad_renames(old, new) == {"3": "1"}


def test_field_pad_keys_survive_the_recovery_file_form():
    """The keys go into the symbol recovery file (`pads_json`): read back, they are the same keys."""
    import json
    from kicadgen.gui.main_window import MainWindow
    from kicadgen.services.symbol_draft import pads_from_json, pads_json
    keys = MainWindow._field_pad_keys([("1", "smd", 0.0, -0.0, 0.0, 1.2, 0.6, (), (0.0, 0.0), (), ()),
                                       ("2", "thru_hole", 2.54, 0.0, 90.0, 1.7, 1.7, (1.0, 2.0), (0.0, 0.0), (), ())])
    assert pads_from_json(json.loads(json.dumps(pads_json(keys)))) == keys


# ── Finding 2: the own symbol file and the analysis store the placement ─────

def _analysis_replaced_the_package(window, extra):
    """As an analysis (or an answer) does: a package with `extra` more pads and the «copper» reset.

    The project file is written first with the four pads, as the project stood before the analysis.
    """
    from dataclasses import replace
    assert window._save_project_config(force=True)
    pins = list(window.package_geometry.pins)
    for n in range(extra):
        pins.append(PinSpec(str(5 + n), -3.0 + 1.5 * n, 5.0, 1.2, 0.6))
    window.package_geometry = replace(window.package_geometry, pins=pins)
    window._symbol_drawing_reset = "copper"


def test_the_own_symbol_file_stores_the_placement_after_a_new_analysis(automatic_symbol):
    """The reviewer's probe B with the window's OWN file: the placement survives a restart."""
    window = automatic_symbol
    original = _editor_points(window)
    _analysis_replaced_the_package(window, 2)
    window._refresh_symbol_tab(force=True)
    shown = _editor_points(window)
    assert _moved(original, shown) == {}
    assert len(_stored_pinout(window)) == 4, "the refresh stored nothing"
    assert window._save_applied_electrical_symbol() is not None, window.symbol_tab.status.text()
    stored = {row["pin"]: row for row in _stored_pinout(window)}
    assert set(stored) == {str(n) for n in range(1, 7)}
    _restart(window)
    assert _editor_points(window) == shown


def test_a_copy_written_elsewhere_stores_nothing(automatic_symbol, tmp_path):
    """Negative: «Esporta simbolo KiCad…» writes a copy, not the project: the pinout file stays as it was."""
    window = automatic_symbol
    _analysis_replaced_the_package(window, 2)
    window._refresh_symbol_tab(force=True)
    assert window._save_applied_electrical_symbol(tmp_path / "Copy.kicad_sym") is not None
    assert len(_stored_pinout(window)) == 4 and len(window.pinout) == 4


def _probe_reset_at(window, monkeypatch, method):
    """Replace `method` with a stop that records `_symbol_drawing_reset` when it is reached."""
    seen = []

    class _Stop(Exception):
        """Ends the call under test at the probe."""

    def stop(*_args, **_kwargs):
        seen.append(window._symbol_drawing_reset)
        raise _Stop
    monkeypatch.setattr(window, method, stop)
    return seen, _Stop


def _matrix_result():
    from kicadgen.services.datasheet_extractor import ExtractedParams
    return ExtractedParams(name="Part", description="", tags="", confidence="high", notes="", rows=2, cols=4,
                           pitch_mm=2.54, row_spacing_mm=7.62, pad_diameter_mm=1.7, drill_mm=1.0)


def test_a_new_analysis_sets_the_copper_reset(window, monkeypatch):
    """Finding 7: the analysis's apply marks the drawing as evidence by copper only (removing the line turns this red)."""
    window._symbol_drawing_reset = None
    seen, stop = _probe_reset_at(window, monkeypatch, "_review_geometry_doubts")
    with pytest.raises(stop):
        window._apply_extracted_result(_matrix_result())
    assert seen == ["copper"]


def test_the_analysis_save_stores_the_placement_before_the_project(window, monkeypatch):
    """Finding 2: the automatic analysis's own project save calls the placement store first, in the same save.

    CONTRACT CHANGED (2026-11-20, review of H5, finding 4): this pins the ORDER
    only (the store is faked). With today's settling the analysis's call
    stores nothing in practice -- `_settle_pinout_rows` keeps a fixed body only
    for the «keep» answer with the pads exactly the stored pins -- as the
    window documents at the call; the store's real effect is tested on the
    answered question (`test_an_answer_that_re_derives_the_pads_...` below).
    """
    calls = []
    monkeypatch.setattr(window, "_persist_shown_symbol_placement", lambda: calls.append("placement") or False)
    original = window._save_project_config
    monkeypatch.setattr(window, "_save_project_config",
                        lambda force=False: calls.append("project") or original(force=force))
    window._auto_after_extraction = True
    window._apply_extracted_result(_matrix_result())
    assert "placement" in calls, "the analysis's save stores the placement"
    assert calls[calls.index("placement") + 1] == "project", "in the same project save, right before it"


def test_an_analysis_without_its_own_save_stores_nothing(window, monkeypatch):
    """Negative: an analysis applied without the automatic flow does not save the project, nor the placement."""
    calls = []
    monkeypatch.setattr(window, "_persist_shown_symbol_placement", lambda: calls.append("placement") or False)
    window._auto_after_extraction = False
    window._apply_extracted_result(_matrix_result())
    assert calls == []


def _answer_question(window, monkeypatch, package):
    """Run `_resolve_one_footprint_question` on a faked pad-layout question whose answer gives `package`."""
    from kicadgen.services import datasheet_extractor
    question = {"key": "k1", "field": "pad_layout", "text": "Quale disposizione?",
                "options": [{"value": "a", "label": "A"}]}
    updated = SimpleNamespace(questions=[])
    monkeypatch.setattr(window, "_settled_extraction", lambda: SimpleNamespace(questions=[question]))
    monkeypatch.setattr(window, "_extraction_holds_question", lambda *_a: True)
    monkeypatch.setattr(window, "_ask_extraction_question", lambda _q: "a")
    monkeypatch.setattr(datasheet_extractor, "apply_answers", lambda *_a, **_k: updated)
    monkeypatch.setattr(window, "_package_from_answered", lambda _u: (True, package))
    monkeypatch.setattr(window, "_is_layout_block_answer", lambda _a: False)
    monkeypatch.setattr(window, "_ask_opened_questions", lambda _keys, value, ask=True: (value, False))
    for name in ("_dropped_footprint_pads", "_pads_with_unread_holes", "_pads_with_unfit_values",
                 "_holes_read_elsewhere", "_unquoted_unread_pads"):
        monkeypatch.setattr(window, name, lambda *_a, **_k: [])
    monkeypatch.setattr(window, "_unread_pads_account", lambda *_a, **_k: None)
    monkeypatch.setattr(window, "_sync_single_tht_pad_controls", lambda: None)
    window._extraction_questions = [question]
    window._extraction_answers = {}
    return window._resolve_one_footprint_question(question)


def test_an_answer_that_re_derives_the_pads_sets_the_reset_and_stores_the_placement(automatic_symbol, monkeypatch):
    """Finding 7 and 2: the answer's package marks the copper reset, and its own save stores the placement first."""
    from dataclasses import replace
    window = automatic_symbol
    window._symbol_drawing_reset = None
    package = replace(window.package_geometry, pins=list(window.package_geometry.pins)
                      + [PinSpec("5", -3.0, 5.0, 1.2, 0.6), PinSpec("6", -1.5, 5.0, 1.2, 0.6)])
    calls = []
    real = window._persist_shown_symbol_placement

    def persist():
        calls.append(("placement", window._symbol_drawing_reset))
        return real()
    monkeypatch.setattr(window, "_persist_shown_symbol_placement", persist)
    original = _editor_points(window)
    assert _answer_question(window, monkeypatch, package)
    assert calls == [("placement", "copper")]
    stored = {row["pin"]: row for row in _stored_pinout(window)}
    assert set(stored) == {str(n) for n in range(1, 7)}, "the answer's save holds the new pins"
    window._refresh_symbol_tab(force=True)
    assert _moved(original, _editor_points(window)) == {}


def test_an_answer_that_keeps_the_package_sets_no_reset(automatic_symbol, monkeypatch):
    """Negative: an answer that builds no package (side numbering, contact style) leaves the drawing's evidence as it is."""
    window = automatic_symbol
    window._symbol_drawing_reset = None
    assert _answer_question(window, monkeypatch, None)
    assert window._symbol_drawing_reset is None
    assert len(_stored_pinout(window)) == 4


# ── Finding 7: read paths write nothing ─────────────────────────────────────

def test_the_read_paths_store_nothing(window, qapp, monkeypatch):
    """The component check, the symbol file comparison and the pin/pad table read the placed rows, never write them."""
    window = _seven_pads(window, qapp, monkeypatch)
    saved = []
    original = window._save_project_config
    monkeypatch.setattr(window, "_save_project_config",
                        lambda force=False: saved.append(force) or original(force=force))
    window._component_check_args()
    window._applied_symbol_text()
    window._pin_pad_table_lists()
    window._refresh_symbol_tab(force=True)
    assert saved == [] and len(window.pinout) == 4
    # Positive twin: the window's own symbol file is a write: the places go with it.
    assert window._save_applied_electrical_symbol() is not None, window.symbol_tab.status.text()
    assert saved and len(window.pinout) == 7


# ── Finding 3: a pad apply that keeps the pinout is a link ──────────────────

def test_an_undo_across_a_nudge_puts_the_pinout_back(automatic_symbol):
    """The reviewer's probe D6: ten pads added, pad 1 nudged and applied, both undone: the pinout is the original."""
    window = automatic_symbol
    original = [dict(row) for row in window.pinout]
    _add_pads_below(window, 10)
    assert window._move_package_pads([0], 0.1, 0.0)
    assert window.apply_footprint_draft()
    assert len(window._symbol_placement_history) == 2, "the nudge is a pass-through link"
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert window._symbol_drawing_reset is None, "undoing the link alone moved no place: the drawing is still evidence"
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert window.pinout == original


def test_an_undo_across_a_nudge_after_a_symbol_edit_puts_nothing_back(automatic_symbol):
    """Negative: a pin placed elsewhere since the nudge breaks the chain, link or not."""
    window = automatic_symbol
    _add_pads_below(window, 10)
    assert window._move_package_pads([0], 0.1, 0.0)
    assert window.apply_footprint_draft()
    rows = [dict(row) for row in window.pinout]
    rows[0]["symbol_offset"] = float(rows[0].get("symbol_offset") or 0.0) + 2.54
    window.pinout = rows
    window._undo_footprint_drawing()
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert len(window.pinout) == 14 and window.pinout[0]["symbol_offset"] == rows[0]["symbol_offset"]


# ── Finding 4: a name typed for an added pad ───────────────────────────────

def _log(window):
    return window._log_plain_text()


def test_a_named_added_pad_comes_back_with_its_name(automatic_symbol):
    """The reviewer's probe H: pad 5 named FOO, undone (logged, kept aside), redone: FOO again."""
    window = automatic_symbol
    _add_pads_below(window, 3)
    _name_in_pinout(window, {"5": "FOO"})
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert [row["pin"] for row in window.pinout] == ["1", "2", "3", "4"]
    assert set(window._dropped_pin_rows) == {"5"}, "only the row that carried the user's data"
    assert "5 FOO" in _log(window)
    window._redo_footprint_drawing()
    assert window.apply_footprint_draft()
    assert {row["pin"]: row.get("name") for row in window.pinout}["5"] == "FOO"
    assert window._dropped_pin_rows == {}


def test_another_pad_under_the_same_number_gets_a_bare_row(automatic_symbol):
    """Negative: after the undo, a NEW pad 5 elsewhere (another pitch) is another pad: no name, the kept row waits."""
    window = automatic_symbol
    _add_pads_below(window, 3)
    _name_in_pinout(window, {"5": "FOO"})
    window._undo_footprint_drawing()
    assert window.apply_footprint_draft()
    spec = {"rows": 2, "columns": 1, "pitch_x": 2.54, "pitch_y": 2.54, "scheme": "rows", "start": 5, "prefix": ""}
    assert window._create_pad_array(3, spec)
    assert window.apply_footprint_draft()
    assert {row["pin"]: row.get("name") for row in window.pinout}.get("5", "") == ""
    assert set(window._dropped_pin_rows) == {"5"}


# ── Finding 5: the tolerance of two rounded centres ─────────────────────────

def _two_pads(window, qapp, monkeypatch, xs, pitch):
    pads = [PinSpec(str(n), x, 0.0, 0.3, 0.3) for n, x in enumerate(xs, start=1)]
    package = _package(pads, terminal_dimensions=TerminalDimensions(roles={"pitch": {"nom_mm": pitch}}))
    window = _show(window, qapp, monkeypatch, package)
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (1.0, 1.0))
    return window


@pytest.mark.parametrize("pitch, xs", [(0.65, [-0.33, 0.33]), (1.27, [-0.64, 0.64]), (0.635, [-0.32, 0.32])])
def test_centres_printed_to_two_decimals_agree_with_their_pitch(window, qapp, monkeypatch, pitch, xs):
    """The reviewer's probe I: +-0.325 printed +-0.33 stand 0.66 apart and still agree with 0.65 mm."""
    window = _two_pads(window, qapp, monkeypatch, xs, pitch)
    assert window._declared_array_pitch(0)[0] == pitch


@pytest.mark.parametrize("pitch, xs", [(0.5, [-0.254, 0.254]), (0.65, [-0.34, 0.34])])
def test_centres_beyond_their_own_rounding_contradict_the_pitch(window, qapp, monkeypatch, pitch, xs):
    """Negative: centres written to 0.001 (0.508 apart) cannot be 0.5 apart; 0.68 is beyond two 0.01 roundings of 0.65."""
    window = _two_pads(window, qapp, monkeypatch, xs, pitch)
    assert window._declared_array_pitch(0) == (None, None)


# ── Finding 6: declared values checked off the axes ─────────────────────────

def _lone_rotated(window, qapp, monkeypatch, width):
    pads = [PinSpec("1", 0.0, 0.0, width, 0.5, rotation_deg=45.0)]
    package = _package(pads, terminal_dimensions=TerminalDimensions(roles={"pitch": {"nom_mm": 2.54}}))
    window = _show(window, qapp, monkeypatch, package)
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (1.0, 1.0))
    window._declared_row_spacing = 2.0
    return window


def test_declared_values_whose_diagonal_copies_touch_give_one_axis_up(window, qapp, monkeypatch):
    """The reviewer's probe C: a 3.4 x 0.5 mm pad at 45 degrees opened at (2.54, 2.0) and its 2 x 2 was refused."""
    window = _lone_rotated(window, qapp, monkeypatch, 3.4)
    assert window._declared_array_pitch(0) == (2.54, 2.0)
    pitch = window._default_array_pitch(0)
    kept = [axis for axis in (0, 1) if pitch[axis] == (2.54, 2.0)[axis]]
    assert len(kept) == 1, "one declared value stays, the other axis gives way"
    given = 1 - kept[0]
    assert pitch[given] == round(pitch[given]), "the axis given up takes the fallback, on the grid"
    for rows, columns in ((2, 2), (3, 3), (4, 4)):
        assert window._pad_array_refusal(0, _spec(pitch, rows=rows, columns=columns)) == ""


def test_declared_values_whose_diagonal_copies_are_apart_are_both_kept(window, qapp, monkeypatch):
    """Negative: a 2.4 mm bar at the same angle reaches no diagonal copy: both declared values stay."""
    window = _lone_rotated(window, qapp, monkeypatch, 2.4)
    pitch = window._default_array_pitch(0)
    assert pitch == pytest.approx((2.54, 2.0))
    assert window._pad_array_refusal(0, _spec(pitch, rows=3, columns=3)) == ""
