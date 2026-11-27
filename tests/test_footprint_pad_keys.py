"""@brief Keyboard commands on selected pads in the footprint preview (2026-11-18).

Before, with pads selected `_fp_targets` returned [] and Delete, R, Shift+R,
Ctrl+D and Ctrl+C did nothing and said nothing, while the arrows moved the
pads. Now:

- R / Shift+R turn the selected pads a quarter turn about their own centre,
  through the model of the pad dialog's «Rotazione:» (the angle seen from the
  top), as ONE undo step of the draft;
- a pad the turn maps onto itself (one side length and a round hole, or no
  hole) is left alone, and the pads of a part mounted on a strip header are
  refused: both are said with a toast, never silent;
- Delete, Ctrl+D and Ctrl+C act on the selected pads (CONTRACT CHANGED
  2026-11-19, item 8: they said «not yet»); Ctrl+V with an empty clipboard is
  quiet;
- the drawings are not acted on while pads are selected, as before.

Every rule has a positive and a negative case that differ structurally (pad
sides, hole kind, mounting, what is selected), never by a tuned number.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402

from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from test_footprint_pad_drag import CTRL, PINS, SHIFT, _show, _with_line, click, vp  # noqa: E402


def _package(pins, **fields):
    return PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(pins), **fields)


@pytest.fixture
def fp(window, qapp, monkeypatch):
    """Four oblong SMD pads (1.2 x 0.6 mm) and the toasts the commands show, as (title, body)."""
    window = _show(window, qapp, monkeypatch, _package(PINS))
    window.toasts = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: window.toasts.append((title, body)))
    return window


def angles(window):
    """{pad number: angle seen from the top, degrees}: what KiCad receives."""
    return {p.number: p.rotation_deg for p in window.package_geometry.pins_seen_from_top()}


def centres(window):
    return {p.number: (round(p.x_mm, 6), round(p.y_mm, 6)) for p in window.package_geometry.pins_seen_from_top()}


def key(window, which, modifier=Qt.KeyboardModifier.NoModifier):
    """Press a key in the preview, which holds the focus as after a click in it (the shortcuts' context)."""
    window.preview_view.setFocus()
    QTest.keyClick(window.preview_view, which, modifier)


# ── R / Shift+R ─────────────────────────────────────────────────────────

def test_r_turns_the_selected_pads_as_one_undo_step(fp):
    window = fp
    click(window, vp(window, -3, -2))
    click(window, vp(window, 3, -2), CTRL)
    assert window._fp_selected_pads() == [0, 1]
    undo, where = len(window._fp_drawings_undo), centres(window)
    key(window, Qt.Key.Key_R)
    # Clockwise on screen is -90 in KiCad's counter-clockwise angle.
    assert angles(window) == {"1": 270.0, "2": 270.0, "3": 0.0, "4": 0.0}, "only the selected pads turn"
    assert centres(window) == where, "each pad turns about its own centre"
    assert len(window._fp_drawings_undo) == undo + 1, "one key = one undo step for the whole selection"
    assert window.has_pending_footprint_edits(), "a draft edit (Applica/Annulla), like the pad dialog's"
    assert window._fp_selected_pads() == [0, 1], "the turned pads stay selected"
    assert window.toasts == []
    window._undo_footprint_drawing()
    assert angles(window) == {"1": 0.0, "2": 0.0, "3": 0.0, "4": 0.0}


def test_shift_r_turns_the_other_way(fp):
    window = fp
    click(window, vp(window, -3, -2))
    key(window, Qt.Key.Key_R, SHIFT)
    assert angles(window)["1"] == 90.0
    key(window, Qt.Key.Key_R)
    assert angles(window)["1"] == 0.0
    assert not window.has_pending_footprint_edits(), "back on the applied angle: nothing pending"


def test_without_a_selected_pad_r_turns_no_pad(fp):
    """Negative: nothing selected and no drawing under the pointer."""
    window = fp
    undo = len(window._fp_drawings_undo)
    key(window, Qt.Key.Key_R)
    assert set(angles(window).values()) == {0.0}
    assert len(window._fp_drawings_undo) == undo and window.toasts == []


@pytest.mark.parametrize("view, mirrored, orientation", [
    ("top", False, 0.0), ("bottom", False, 0.0), ("top", True, 0.0), ("bottom", True, 0.0),
    ("top", False, 90.0), ("bottom", False, 30.0)])
def test_the_turn_is_the_one_seen_from_the_top_in_every_source_frame(window, qapp, monkeypatch, view,
                                                                    mirrored, orientation):
    """A reflection negates the stored angle, an orientation adds to it: on screen R is always clockwise."""
    window = _show(window, qapp, monkeypatch, _package(PINS, source_view=view, mirrored=mirrored,
                                                       orientation_deg=orientation))
    before = angles(window)
    window._select_footprint_pad(0)
    assert window._turn_footprint_targets(False)
    after = angles(window)
    assert round((after["1"] - before["1"]) % 360.0, 6) == 270.0
    assert {k: v for k, v in after.items() if k != "1"} == {k: v for k, v in before.items() if k != "1"}
    # The same result as typing the new angle in the pad dialog's «Rotazione:» field.
    window._undo_footprint_drawing()
    pin = window.package_geometry.pins[0]
    assert window._apply_package_pad_dialog(0, pin.shape, pin.pad_length_mm, pin.pad_width_mm, None, (0.0, 0.0),
                                            rotation_deg=before["1"] - 90.0)
    assert round((angles(window)["1"] - after["1"]) % 360.0, 6) == 0.0


# ── Pads a quarter turn does not change ─────────────────────────────────

#: A disc, a square with a round hole, and a square with a SLOT: same copper
#: sides, but the slot turns with the pad, so only the third is changed.
ROUND = PinSpec("1", -4.0, 0.0, 1.5, 1.5, shape="circle")
SQUARE_HOLE = PinSpec("2", 0.0, 0.0, 1.5, 1.5, shape="rect", pad_type="thru_hole", drill_mm=0.8)
SQUARE_SLOT = PinSpec("3", 4.0, 0.0, 1.5, 1.5, shape="rect", pad_type="thru_hole", drill_mm=0.5,
                      drill_length_mm=1.0)


@pytest.fixture
def squares(window, qapp, monkeypatch):
    window = _show(window, qapp, monkeypatch, _package([ROUND, SQUARE_HOLE, SQUARE_SLOT]))
    window.toasts = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: window.toasts.append((title, body)))
    return window


@pytest.mark.parametrize("index", [0, 1])
def test_a_pad_the_turn_maps_onto_itself_is_left_alone_and_said(squares, index):
    window = squares
    window._select_footprint_pad(index)
    undo = len(window._fp_drawings_undo)
    key(window, Qt.Key.Key_R)
    assert set(angles(window).values()) == {0.0}
    assert len(window._fp_drawings_undo) == undo and not window.has_pending_footprint_edits()
    assert len(window.toasts) == 1 and window.toasts[0][0] and window.toasts[0][1], "said, not silent"


def test_a_square_pad_with_a_slot_is_turned(squares):
    """Positive twin of the square with a round hole: the slot makes the turn visible."""
    window = squares
    window._select_footprint_pad(2)
    key(window, Qt.Key.Key_R)
    assert angles(window) == {"1": 0.0, "2": 0.0, "3": 270.0}
    assert window.toasts == []


def test_a_selection_of_both_kinds_turns_what_can_turn_and_counts_the_rest(squares):
    window = squares
    window._select_footprint_pad(0)
    window._select_footprint_pad(1, additive=True)
    window._select_footprint_pad(2, additive=True)
    undo = len(window._fp_drawings_undo)
    key(window, Qt.Key.Key_R)
    assert angles(window) == {"1": 0.0, "2": 0.0, "3": 270.0}
    assert len(window._fp_drawings_undo) == undo + 1
    assert len(window.toasts) == 1 and "2" in window.toasts[0][0], "the two unturned pads are counted"


def test_the_pads_of_a_part_on_a_strip_header_are_not_turned(fp, monkeypatch):
    """The drawn pads are the header's lands there (`_package_pads_movable`), which have no angle."""
    window = fp
    window._select_footprint_pad(0)
    monkeypatch.setattr(window, "_package_pads_movable", lambda: False)
    undo = len(window._fp_drawings_undo)
    key(window, Qt.Key.Key_R)
    assert set(angles(window).values()) == {0.0} and len(window._fp_drawings_undo) == undo
    assert len(window.toasts) == 1
    # Negative: the same pad of a part with its own pads turns.
    monkeypatch.setattr(window, "_package_pads_movable", lambda: True)
    key(window, Qt.Key.Key_R)
    assert angles(window)["1"] == 270.0 and len(window.toasts) == 1


def test_a_turn_the_package_refuses_changes_nothing_and_says_why(window, qapp, monkeypatch):
    """Two pads side by side along Y, clear of each other lying down, overlapping once one stands up."""
    pins = [PinSpec("1", 0.0, 0.0, 1.2, 0.4), PinSpec("2", 0.0, 0.7, 1.2, 0.4)]
    window = _show(window, qapp, monkeypatch, _package(pins))
    toasts = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: toasts.append((title, body)))
    window._select_footprint_pad(0)
    undo = len(window._fp_drawings_undo)
    key(window, Qt.Key.Key_R)
    assert set(angles(window).values()) == {0.0} and len(window._fp_drawings_undo) == undo
    assert not window.has_pending_footprint_edits()
    assert len(toasts) == 1 and toasts[0][1]


# ── Delete, Ctrl+D, Ctrl+C, Ctrl+V ──────────────────────────────────────
# CONTRACT CHANGED (2026-11-19, footprint editor item 8): these keys now act
# on the selected pads (they showed «non si possono ancora…»). The full
# behaviour is in tests/test_footprint_pad_commands.py; here the keys reach
# the pads and leave the drawings alone, as R does.

@pytest.mark.parametrize("which, modifier, pads, clipboard", [
    (Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier, 3, False),
    (Qt.Key.Key_D, CTRL, 5, False),
    (Qt.Key.Key_C, CTRL, 4, True)])
def test_the_keys_act_on_the_selected_pads_and_not_on_the_drawings(fp, which, modifier, pads, clipboard):
    window = fp
    _with_line(window)
    lines = [dict(r) for r in window.footprint_drawings]
    click(window, vp(window, -3, -2))
    assert window._fp_selected_pads() == [0]
    undo = len(window._fp_drawings_undo)
    key(window, which, modifier)
    assert len(window.package_geometry.pins) == pads
    assert [dict(r) for r in window.footprint_drawings] == lines, "the drawings are not acted on"
    assert len(window._fp_drawings_undo) == undo + (pads != 4), "one key = one undo step (a copy edits nothing)"
    assert bool(window._fp_clipboard) is clipboard
    assert window.toasts == [], "nothing refused, nothing to say"
    # Negative: with nothing selected and nothing under the pointer the key changes nothing.
    window._clear_footprint_selection()
    before = list(window.package_geometry.pins)
    key(window, which, modifier)
    assert list(window.package_geometry.pins) == before and window.toasts == []


def test_ctrl_v_with_an_empty_clipboard_and_pads_selected_is_quiet(fp):
    """CONTRACT CHANGED (item 8): it said «not yet on pads»; an empty clipboard is now quiet, as for drawings."""
    window = fp
    click(window, vp(window, -3, -2))
    undo = len(window._fp_drawings_undo)
    key(window, Qt.Key.Key_V, CTRL)
    assert len(window.package_geometry.pins) == 4 and len(window._fp_drawings_undo) == undo
    assert window.toasts == []


def test_ctrl_v_still_pastes_drawings_while_pads_are_selected(fp):
    window = fp
    _with_line(window)
    window._copy_drawings([0])
    click(window, vp(window, -3, -2))
    assert window._fp_selected_pads() == [0]
    key(window, Qt.Key.Key_V, CTRL)
    assert len(window.footprint_drawings) == 2 and window.toasts == []


# ── Pads and drawings selected together ─────────────────────────────────

def test_with_pads_and_drawings_selected_the_drawings_are_left_as_before(fp):
    """The interface never selects both (`_select_footprint_pad`); forced here, the pads take the
    key and the drawings are not acted on, exactly as `_fp_targets` has always answered."""
    window = fp
    _with_line(window)
    lines = [dict(r) for r in window.footprint_drawings]
    window._select_footprint_drawing(0)
    window._fp_selected_pads()
    window._fp_pad_selection.select(0, True)
    assert window._fp_selected_indices() == [0] and window._fp_selected_pads() == [0]
    key(window, Qt.Key.Key_R)
    assert angles(window)["1"] == 270.0, "the pad turns"
    assert [dict(r) for r in window.footprint_drawings] == lines, "the line is not turned"
    # CONTRACT CHANGED (item 8): Delete takes the pad (it said «not yet»), never the line.
    key(window, Qt.Key.Key_Delete)
    assert [dict(r) for r in window.footprint_drawings] == lines and window.toasts == []
    assert [pin.number for pin in window.package_geometry.pins] == ["2", "3", "4"]
    # Negative: the drawing alone selected is turned and deleted, as before.
    window._clear_footprint_selection()
    window._select_footprint_drawing(0)
    key(window, Qt.Key.Key_R)
    assert [dict(r) for r in window.footprint_drawings] != lines
    key(window, Qt.Key.Key_Delete)
    assert window.footprint_drawings == [] and window.toasts == []
    assert len(window.package_geometry.pins) == 3


# ── Review 2026-11-18: full turns, counts, non-finite sizes ─────────────

@pytest.mark.parametrize("view, orientation", [("top", 0.0), ("bottom", 0.0), ("top", 30.0)])
@pytest.mark.parametrize("start", [30.1, 12.3, 33.333, 33.3333333])
def test_four_quarter_turns_end_on_the_applied_state_with_no_draft(window, qapp, monkeypatch, start, view,
                                                                   orientation):
    """Finding 2: the float sum drifted (30.1 -> 30.100000000000023) and left a draft with nothing changed.

    The start angles are not sums of binary fractions, and the last has more
    digits than a KiCad file holds: the full turn must still end on the
    applied pads exactly, in every source frame.
    """
    from dataclasses import replace
    pins = [replace(pin, rotation_deg=start) for pin in PINS]
    window = _show(window, qapp, monkeypatch, _package(pins, source_view=view, orientation_deg=orientation))
    applied = list(window.package_geometry.pins)
    window._select_footprint_pad(0)
    window._select_footprint_pad(1, additive=True)
    # Negative: one press IS a change and leaves a draft.
    assert window._turn_footprint_targets(False)
    assert window.has_pending_footprint_edits()
    assert list(window.package_geometry.pins) != applied
    for _ in range(3):
        assert window._turn_footprint_targets(False)
    assert list(window.package_geometry.pins) == applied, "the stored angles are the applied ones, bit for bit"
    assert not window.has_pending_footprint_edits(), "nothing changed: «Applica» stays off"
    assert not window.btn_fp_apply.isEnabled()
    # The other way round, and a mixed sequence, end there too.
    for counter_clockwise in (True, True, True, True, False, True, False, True):
        window._turn_footprint_targets(counter_clockwise)
    assert list(window.package_geometry.pins) == applied and not window.has_pending_footprint_edits()


def test_every_stored_angle_of_a_turn_is_one_a_kicad_file_holds(window, qapp, monkeypatch):
    """The turned angle is at the file's resolution, in [0, 360), never -0."""
    from dataclasses import replace
    from kicadgen.core.sexpr import format_number
    pins = [replace(PINS[0], rotation_deg=0.1), replace(PINS[1], rotation_deg=359.9999999),
            replace(PINS[2], rotation_deg=90.0), PINS[3]]
    window = _show(window, qapp, monkeypatch, _package(pins))
    for index in range(4):
        window._select_footprint_pad(index, additive=bool(index))
    for _ in range(3):
        assert window._turn_footprint_targets(False)
        for pin in window.package_geometry.pins:
            angle = pin.rotation_deg
            assert 0.0 <= angle < 360.0 and str(angle) != "-0.0"
            assert float(format_number(angle)) == angle, "exactly the number the file would hold"


def test_one_pad_left_unturned_is_said_in_the_singular(squares):
    """Finding 5: «1 pad non ruotati» was the plural sentence with a count of one."""
    window = squares
    window._select_footprint_pad(1)
    window._select_footprint_pad(2, additive=True)
    key(window, Qt.Key.Key_R)
    assert angles(window) == {"1": 0.0, "2": 0.0, "3": 270.0}
    assert [title for title, _body in window.toasts] == ["1 pad non ruotato."]
    # Negative: two pads left are the plural sentence with its count.
    window._undo_footprint_drawing()
    window.toasts.clear()
    window._clear_footprint_selection()
    for index in range(3):
        window._select_footprint_pad(index, additive=bool(index))
    key(window, Qt.Key.Key_R)
    assert [title for title, _body in window.toasts] == ["2 pad non ruotati."]


@pytest.mark.parametrize("field", ["pad_length_mm", "pad_width_mm", "rotation_deg"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_non_finite_pad_value_never_leaves_the_shortcut_with_an_exception(fp, field, bad):
    """Finding 7: the classification of the pads ran outside the guarded block and raised on NaN/inf."""
    from dataclasses import replace
    window = fp
    package = window.package_geometry
    good = list(package.pins)
    broken = [replace(good[0], **{field: bad}), *good[1:]]
    object.__setattr__(package, "pins", broken)
    undo = len(window._fp_drawings_undo)
    assert window._turn_package_pads([0], False) is False, "refused, not raised"
    assert len(window.toasts) == 1 and window.toasts[0][0] and window.toasts[0][1]
    assert len(window._fp_drawings_undo) == undo and window.package_geometry.pins[0] is broken[0]
    # Negative: the same pad with finite values turns.
    object.__setattr__(package, "pins", good)
    window.toasts.clear()
    assert window._turn_package_pads([0], False) is True and window.toasts == []
