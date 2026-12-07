"""@brief Documents and photograph that show the board a quarter turn apart are told to the user.

2026-12-07, a cellular breakout: the pinout drawing showed the contact rows
left and right, the saved photograph the same board a quarter turn away, and
the re-run of the inventory joined the sides of one with the bodies of the
other without a word. The witness needs two measures, both structural: no
declared row is found on its own edge (one at least a measured absence), and
every one of them is found a quarter turn away (it fits the edge, more than
half of its lands). One declared side alone is never judged. The negative
cases differ from the positive one in STRUCTURE (where the rows are, how many
of them, how long), never in a number near a threshold.
"""
import cv2
import numpy as np
import pytest

from kicadgen.services import photo_global_inventory
from kicadgen.services import photo_inventory as inv
from kicadgen.services.edge_lands import (MIN_ROW_LANDS, quarter_turn_warning,
                                          quarter_turn_witness)

SCALE = 30                      # px per mm, isotropic
SIDE = 40.0                     # square board, mm: a row fits on every edge
PITCH, COUNT = 2.54, 12
BOARD, GOLD, HOLE = (28, 28, 28), (60, 170, 215), (90, 90, 90)


def _px(mm):
    return int(round(mm * SCALE))


def _top_row(count=COUNT):
    """A black board with `count` identical lands on its top edge at PITCH."""
    image = np.full((_px(SIDE), _px(SIDE), 3), BOARD, np.uint8)
    for k in range(count):
        cx = _px(5.0 + k * PITCH)
        cv2.rectangle(image, (cx - _px(0.9), 0), (cx + _px(0.9), _px(2.6)), GOLD, -1)
        cv2.circle(image, (cx, _px(1.6)), _px(0.5), HOLE, -1)
    return image


def board(edges, count=COUNT, stray=()):
    """A board with a row of `count` lands on each edge of `edges`, two stray lands on each of `stray`."""
    turns = {"top": None, "right": cv2.ROTATE_90_CLOCKWISE, "bottom": cv2.ROTATE_180,
             "left": cv2.ROTATE_90_COUNTERCLOCKWISE}
    image = np.full((_px(SIDE), _px(SIDE), 3), BOARD, np.uint8)
    for edge, lands in [(edge, count) for edge in edges] + [(edge, 2) for edge in stray]:
        row = _top_row(lands)
        if turns[edge] is not None:
            row = cv2.rotate(row, turns[edge])
        image = np.maximum(image, row)
    return image


def sides(*edges, count=COUNT, pitch=PITCH):
    """Declared castellated sides, as the extraction hands them over."""
    return [dict(edge=edge, count=count, pitch_mm=pitch, contact_style="half_hole")
            for edge in edges]


def test_rows_on_the_edges_a_quarter_turn_away_are_a_witness():
    witness = quarter_turn_witness(board(("top", "bottom")), sides("left", "right"), SIDE, SIDE)
    assert witness is not None
    assert sorted(witness["declared"]) == ["left", "right"]
    assert sorted(witness["seen"]) == ["bottom", "top"]
    assert witness["contacts"] == 2 * COUNT


def test_one_declared_side_alone_is_never_judged():
    """Negative: one row can be imitated by one chance chain (generality audit 2026-12-07)."""
    for seen in ("top", "bottom"):
        assert quarter_turn_witness(board((seen,)), sides("left"), SIDE, SIDE) is None


def test_sides_declared_on_adjacent_edges_give_no_witness():
    """Declared limit: a quarter turn puts one of the rows on another declared edge."""
    assert quarter_turn_witness(board(("top", "right")), sides("left", "top"), SIDE, SIDE) is None


def test_rows_on_their_declared_edges_are_no_witness():
    """Negative: the same picture, declared as it is."""
    assert quarter_turn_witness(board(("top", "bottom")), sides("top", "bottom"), SIDE, SIDE) is None
    assert quarter_turn_witness(board(("left", "right")), sides("left", "right"), SIDE, SIDE) is None


def test_two_stray_lands_on_one_declared_edge_do_not_hide_the_turn():
    """Real photographs: the bare edge beside a mounted part is unverifiable, not empty."""
    picture = board(("top", "bottom"), stray=("right",))
    witness = quarter_turn_witness(picture, sides("left", "right"), SIDE, SIDE)
    assert witness is not None and sorted(witness["seen"]) == ["bottom", "top"]


def test_declared_edges_that_are_all_unverifiable_are_no_witness():
    """Negative on the same rows: without one measured absence nothing says the rows are not there."""
    picture = board(("top", "bottom"), stray=("left", "right"))
    assert quarter_turn_witness(picture, sides("left", "right"), SIDE, SIDE) is None


def test_missing_rows_alone_are_no_witness():
    """Negative: contacts that are not seen anywhere are not a turned board."""
    assert quarter_turn_witness(board(()), sides("left", "right"), SIDE, SIDE) is None


def test_one_turned_row_out_of_two_is_no_witness():
    """Negative: both declared rows must be found a quarter turn away."""
    assert quarter_turn_witness(board(("top",)), sides("left", "right"), SIDE, SIDE) is None


def test_a_turned_row_longer_than_declared_is_no_witness():
    """Negative: more lands than the documents declare are another row."""
    picture = board(("top", "bottom"))
    declared = sides("left", "right", count=COUNT - 3)
    assert quarter_turn_witness(picture, declared, SIDE, SIDE) is None


def test_a_turned_row_with_hidden_lands_is_still_a_witness():
    """Positive on the same structure: a confirmed row shorter than declared is the row, partly hidden."""
    picture = board(("top", "bottom"), count=COUNT - 3)
    witness = quarter_turn_witness(picture, sides("left", "right"), SIDE, SIDE)
    assert witness is not None and witness["contacts"] == 2 * (COUNT - 3)


def test_a_chain_of_less_than_half_the_declared_row_is_no_witness():
    """Negative on the same rows: 5 lands are not a row of 12 partly hidden."""
    picture = board(("top", "bottom"), count=MIN_ROW_LANDS)
    assert quarter_turn_witness(picture, sides("left", "right"), SIDE, SIDE) is None


def test_a_declared_row_that_does_not_fit_the_turned_edge_is_no_witness():
    """Negative: 20 contacts at 2.54 mm are 48 mm, the edge is 40 (a physical fact)."""
    assert (20 - 1) * PITCH > SIDE and 2 * COUNT > 20, "premise"
    declared = sides("left", "right", count=20)
    assert quarter_turn_witness(board(("top", "bottom")), declared, SIDE, SIDE) is None


def test_a_row_too_short_to_be_judged_leaves_the_question_open():
    short = MIN_ROW_LANDS - 1
    picture = board(("top", "bottom"), count=short)
    assert quarter_turn_witness(picture, sides("left", "right", count=short), SIDE, SIDE) is None


@pytest.mark.parametrize("declared", [None, [], [dict(edge="left", count=COUNT)],
                                      [dict(edge="left", pitch_mm=PITCH)], "left"])
def test_sides_that_cannot_be_read_give_no_witness(declared):
    assert quarter_turn_witness(board(("top", "bottom")), declared, SIDE, SIDE) is None
    assert quarter_turn_witness(None, sides("left"), SIDE, SIDE) is None


def test_the_warning_names_both_pairs_of_edges_and_the_remedy():
    witness = quarter_turn_witness(board(("top", "bottom")), sides("left", "right"), SIDE, SIDE)
    text = quarter_turn_warning(witness)
    # Stable order (by edge key), whatever order the sides were declared in.
    assert "lati sinistro, destro," in text and "lati inferiore, superiore (" in text
    assert f"{2 * COUNT} piazzole contate su {2 * COUNT} dichiarate" in text and "90°" in text


class _Stop(Exception):
    """Raised by the faked global request: the test ends where the paid call would start."""


def _rerun(monkeypatch, tmp_path, picture, declared_edges, layout="castellated"):
    """Log lines of a re-run of the inventory up to its (faked) paid request."""
    def stop(*args, **kwargs):
        raise _Stop()
    monkeypatch.setattr(photo_global_inventory, "review_global_inventory", stop)
    lines = []
    proposal = dict(_id=1, _box=[.4, .4, .6, .6], x_mm=0.0, y_mm=0.0, length_mm=8.0,
                    width_mm=8.0, height_mm=1.0, kind="generic", name="generic 1")
    with pytest.raises(_Stop):
        inv.reconcile_saved_proposals(
            picture, [proposal], SIDE, SIDE, "test/model", None, lines.append, tmp_path,
            declared=dict(layout=layout, castellated_sides=sides(*declared_edges)))
    return lines


def test_the_rerun_of_the_inventory_warns_about_a_saved_photo_turned_by_a_quarter(monkeypatch, tmp_path):
    lines = _rerun(monkeypatch, tmp_path, board(("top", "bottom")), ("left", "right"))
    assert sum("un quarto di giro" in line for line in lines) == 1


def test_the_rerun_of_the_inventory_says_nothing_when_photo_and_sides_agree(monkeypatch, tmp_path):
    lines = _rerun(monkeypatch, tmp_path, board(("left", "right")), ("left", "right"))
    assert not any("un quarto di giro" in line for line in lines)


def test_the_rerun_judges_castellated_layouts_only(monkeypatch, tmp_path):
    """Negative: sides left over beside another layout are not this board's contacts."""
    lines = _rerun(monkeypatch, tmp_path, board(("top", "bottom")), ("left", "right"),
                   layout="matrix")
    assert not any("un quarto di giro" in line for line in lines)


def test_a_failing_check_never_stops_the_rerun(monkeypatch, tmp_path):
    """A warning-only measure: its failure is logged and the re-run goes on to its request."""
    from kicadgen.services import edge_lands

    def broken(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(edge_lands, "quarter_turn_witness", broken)
    lines = _rerun(monkeypatch, tmp_path, board(("top", "bottom")), ("left", "right"))
    assert sum("non eseguito: boom" in line for line in lines) == 1


def test_the_note_of_the_main_analysis_is_the_same_warning():
    """`extract_inventory` and the re-run share `_quarter_turn_note`: positive and negative."""
    declared = dict(layout="castellated", castellated_sides=sides("left", "right"))
    turned = inv._quarter_turn_note(board(("top", "bottom")), declared, SIDE, SIDE, lambda _: None)
    assert turned and "un quarto di giro" in turned
    assert inv._quarter_turn_note(board(("left", "right")), declared, SIDE, SIDE,
                                  lambda _: None) is None
    assert inv._quarter_turn_note(board(("top", "bottom")), None, SIDE, SIDE, lambda _: None) is None
