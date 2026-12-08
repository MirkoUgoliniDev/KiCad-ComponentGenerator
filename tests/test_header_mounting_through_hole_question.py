"""A pin header mounting asks for the through holes of a side instead of stopping the generation.

Real run 2026-12-08: the analysis read «half holes only» on a module it had
read with through holes the day before; with the mounting on pin headers the
generation stopped at the first contact («Il contatto 1 non ha un foro
passante per gli header.») and no field named a way out. The window now asks,
side by side, and remembers a «Yes» with the project.

The cases tell the rule apart for structural reasons: the mounting (headers
or direct), the style of each side (with or without a through hole), the
identity of the answered side (edge and contact count) and the path the
question is reached through (`_generate`, never the deferred rewrite).
"""

import pytest

from test_photo_inventory_gui import gui
from kicadgen.generators.host_mounting import header_footprint_params

YES = gui.QMessageBox.StandardButton.Yes
NO = gui.QMessageBox.StandardButton.No


@pytest.fixture
def board(window, monkeypatch):
    """A castellated module in the window with pin header mounting and a recorded question box."""
    window.group_castellated.setChecked(True)
    assert len(window._sides) == 2
    window.combo_mounting.setCurrentIndex(window.combo_mounting.findData("headers"))
    assert window._photo_inventory_family() is True and window._is_castellated()
    asked = []
    window.test_answers = []

    def question(_parent, _title, text, *_args, **_kwargs):
        asked.append(text)
        return window.test_answers.pop(0)

    monkeypatch.setattr(gui.QMessageBox, "question", question)
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *args, **kwargs: None)
    window.test_asked = asked
    return window


def styles(window):
    """The contact style of each side, in side order."""
    return [side["contact_style"] for side in window._sides]


def set_styles(window, *values):
    """Give the sides the styles an analysis would have brought."""
    for side, value in zip(window._sides, values):
        side["contact_style"] = value
    window._on_sides_changed()


def test_the_generator_refuses_the_state_the_question_settles(board):
    """The dead end itself: without the question, headers on a side without through holes raise."""
    set_styles(board, "half_hole", "half_and_through")
    with pytest.raises(ValueError, match="foro passante per gli header"):
        header_footprint_params(board._current_castellated_params(photo_components=False), 1.7, 1.0)


def test_yes_gives_the_side_its_through_holes_and_saves_the_answer(board):
    """Positive: one side without through holes is asked; «Yes» makes it half + through, saved."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [YES]
    assert board._settle_header_through_holes() == ""
    assert styles(board) == ["half_and_through", "half_and_through"]
    (text,) = board.test_asked
    assert str(gui.edge_label(board._sides[0]["edge"])) in text
    key = board._header_hole_key(board._sides[0])
    assert board._header_hole_answers == {key: "half_and_through"}
    assert board._project_state()["header_hole_answers"] == {key: "half_and_through"}
    # The module's own pads now convert to header lands.
    header_footprint_params(board._current_castellated_params(photo_components=False), 1.7, 1.0)


def test_every_side_without_through_holes_is_asked_not_only_a_mixed_module(board):
    """The class, not the specimen: ALL sides «half holes only» are asked one by one."""
    set_styles(board, "half_hole", "half_hole")
    board.test_answers = [YES, YES]
    assert board._settle_header_through_holes() == ""
    assert len(board.test_asked) == 2
    assert styles(board) == ["half_and_through", "half_and_through"]
    assert len(board._header_hole_answers) == 2


def test_no_stops_with_a_remedy_changes_nothing_and_is_not_saved(board):
    """Negative: «No» leaves the side as read, saves nothing and names the other mounting."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [NO]
    block = board._settle_header_through_holes()
    assert "Saldatura diretta" in block
    assert styles(board) == ["half_hole", "half_and_through"]
    assert board._header_hole_answers == {}
    assert "header_hole_answers" not in board._project_state()


def test_a_no_on_the_second_side_keeps_the_yes_on_the_first(board):
    """Each side is its own fact: the first «Yes» is applied and saved, the second side blocks."""
    set_styles(board, "half_hole", "half_hole")
    board.test_answers = [YES, NO]
    assert board._settle_header_through_holes()
    assert styles(board) == ["half_and_through", "half_hole"]
    assert list(board._header_hole_answers) == [board._header_hole_key(board._sides[0])]


@pytest.mark.parametrize("sides", [("half_and_through", "half_and_through"),
                                   ("through_hole", "half_and_through")])
def test_sides_that_have_through_holes_are_never_asked(board, sides):
    """Negative: nothing to settle when every side carries a through hole."""
    set_styles(board, *sides)
    assert board._settle_header_through_holes() == ""
    assert board.test_asked == [] and styles(board) == list(sides)


def test_direct_mounting_never_asks(board):
    """Negative: the module's own lands need no through hole, whatever the sides are."""
    board.combo_mounting.setCurrentIndex(board.combo_mounting.findData("direct"))
    set_styles(board, "half_hole", "half_hole")
    assert board._settle_header_through_holes() == ""
    assert board.test_asked == [] and styles(board) == ["half_hole", "half_hole"]


def test_a_side_without_any_style_keeps_its_own_block(board):
    """Negative: an undetermined style is another question (`_missing_contact_style_message`)."""
    set_styles(board, None, "half_and_through")
    assert board._settle_header_through_holes() == ""
    assert board.test_asked == [] and styles(board)[0] is None


def test_a_saved_answer_is_applied_after_a_new_analysis_without_asking(board):
    """The answer survives the project file and a later reading «half holes only»."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [YES]
    board._settle_header_through_holes()
    saved = board._project_state()["header_hole_answers"]
    # A new analysis reads the side without through holes again.
    set_styles(board, "half_hole", "half_and_through")
    board.test_asked.clear()
    board._header_hole_answers = dict(saved)
    assert board._settle_header_through_holes() == ""
    assert board.test_asked == []
    assert styles(board) == ["half_and_through", "half_and_through"]


def test_a_saved_answer_does_not_reach_another_row_of_contacts(board):
    """Negative: same edge, another contact count is another side and is asked again."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [YES]
    board._settle_header_through_holes()
    board._sides[0]["count"] += 1
    set_styles(board, "half_hole", "half_and_through")
    board.test_asked.clear()
    board.test_answers = [NO]
    assert board._settle_header_through_holes()
    assert len(board.test_asked) == 1 and styles(board)[0] == "half_hole"


@pytest.mark.parametrize("stored", [{"left:3": "half_hole"}, {"left:3": "nonsense"},
                                    {"left:3": 7}, {5: "half_and_through"}, "text", None])
def test_only_through_hole_styles_are_read_back_as_answers(window, stored):
    """A project file cannot bring an answer that is not a style with a through hole."""
    state = window._project_state()
    state["header_hole_answers"] = stored
    window._apply_project_state(state)
    assert window._header_hole_answers == {}


def test_a_valid_saved_answer_is_read_back(window):
    """Positive of the filter above."""
    state = window._project_state()
    state["header_hole_answers"] = {"left:3": "half_and_through", "top:4": "through_hole"}
    window._apply_project_state(state)
    assert window._header_hole_answers == {"left:3": "half_and_through", "top:4": "through_hole"}


def test_forget_answers_drops_them(board):
    """«Dimentica le risposte» forgets the declared sides too."""
    board._header_hole_answers = {"left:3": "half_and_through"}
    board._forget_extraction_answers()
    assert board._header_hole_answers == {}


def test_generate_asks_before_writing_and_goes_on_after_yes(board, monkeypatch):
    """The real path: `_generate` settles the sides, then runs with every side drilled."""
    set_styles(board, "half_hole", "half_hole")
    board.test_answers = [YES, YES]
    seen = []
    monkeypatch.setattr(board, "_generate_applied",
                        lambda **kwargs: seen.append(styles(board)) or True)
    assert board._generate() is True
    assert seen == [["half_and_through", "half_and_through"]]


def test_generate_stops_on_no_and_says_why(board, monkeypatch):
    """Negative of the real path: «No» writes nothing and the reason is beside the mounting."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [NO]
    monkeypatch.setattr(board, "_generate_applied",
                        lambda **kwargs: pytest.fail("nothing must be generated"))
    assert board._generate() is False
    assert "Saldatura diretta" in board.label_mounting_error.text()


def test_the_automatic_generation_reports_the_block(board, monkeypatch):
    """After an analysis the block of a «No» is said as every other automatic block."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [NO]
    blocked = []
    monkeypatch.setattr(board, "_automatic_generation_blocked", blocked.append)
    monkeypatch.setattr(board, "_generate_applied",
                        lambda **kwargs: pytest.fail("nothing must be generated"))
    assert board._generate(automatic=True) is False
    assert len(blocked) == 1 and "Saldatura diretta" in blocked[0]


def test_the_deferred_rewrite_never_opens_the_question(board, monkeypatch):
    """Negative: a rewrite run from a timer asks nothing and leaves the sides as they are."""
    set_styles(board, "half_hole", "half_and_through")
    monkeypatch.setattr(board, "_fp_rewrite_flushing", True, raising=False)
    monkeypatch.setattr(board, "_generate_applied", lambda **kwargs: False)
    board._generate(footprint_only=True)
    assert board.test_asked == [] and styles(board) == ["half_hole", "half_and_through"]


# --- audit of the rework (2026-12-08): two stores, the side's identity, the estimate ----------------

def test_square_header_pads_ask_as_round_ones(board):
    """Both header mountings need the through hole: the pad shape is not the criterion."""
    board.combo_mounting.setCurrentIndex(board.combo_mounting.findData("headers_square"))
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [YES]
    assert board._settle_header_through_holes() == ""
    assert len(board.test_asked) == 1


def test_the_question_says_the_hole_position_may_be_an_estimate(board):
    """A side read without holes has no read hole position: the user is told to check it."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [NO]
    board._settle_header_through_holes()
    assert "stima" in board.test_asked[0]


def test_choosing_the_style_by_hand_forgets_the_saved_answer(board):
    """A later choice in «Tipo contatto (tutti i lati)» is newer: the saved «Yes» must not undo it."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [YES]
    board._settle_header_through_holes()
    assert board._header_hole_answers
    combo = board.combo_contact_style_3d
    combo.setCurrentIndex(combo.findData("half_hole"))
    assert styles(board) == ["half_hole", "half_hole"]
    assert board._header_hole_answers == {}
    # Asked again, never turned back silently.
    board.test_asked.clear()
    board.test_answers = [NO]
    assert board._settle_header_through_holes()
    assert len(board.test_asked) == 1 and styles(board) == ["half_hole", "half_hole"]


def test_a_contrary_extraction_answer_makes_the_saved_yes_ask_again(board):
    """Two stores, one fact: «half holes only» answered to the extractor is not overridden silently."""
    set_styles(board, "half_hole", "half_and_through")
    edge = board._sides[0]["edge"]
    key = board._header_hole_key(board._sides[0])
    board._header_hole_answers = {key: "half_and_through"}
    contrary = f"contact_style:half_and_through|half_hole|{edge}"
    board._extraction_answers = {contrary: "half_hole", "row_spacing:1|2": "1"}
    board.test_answers = [NO]
    assert board._settle_header_through_holes()
    assert len(board.test_asked) == 1 and styles(board)[0] == "half_hole"
    assert contrary in board._extraction_answers
    # A new «Yes» is the newest statement: the contrary answer goes, the others stay.
    board.test_answers = [YES]
    assert board._settle_header_through_holes() == ""
    assert board._extraction_answers == {"row_spacing:1|2": "1"}
    assert styles(board)[0] == "half_and_through"


def test_an_extraction_answer_for_another_edge_or_with_a_hole_does_not_block_the_saved_yes(board):
    """Negative of the contradiction: only a no-hole answer for THIS edge counts."""
    set_styles(board, "half_hole", "half_and_through")
    edge, other = board._sides[0]["edge"], board._sides[1]["edge"]
    board._header_hole_answers = {board._header_hole_key(board._sides[0]): "half_and_through"}
    board._extraction_answers = {
        f"contact_style:half_and_through|half_hole|{other}": "half_hole",
        f"contact_style:half_and_through|{edge}|through_hole": "half_and_through"}
    assert board._settle_header_through_holes() == ""
    assert board.test_asked == [] and styles(board)[0] == "half_and_through"


def test_two_rows_on_one_edge_with_equal_counts_are_two_questions(board):
    """The key tells two rows of one edge apart: one «Yes» is never applied to both."""
    board._sides.append(dict(board._sides[0]))
    set_styles(board, "half_hole", "half_and_through", "half_hole")
    first, _, third = board._sides
    assert board._header_hole_key(first) != board._header_hole_key(third)
    board.test_answers = [YES, NO]
    assert board._settle_header_through_holes()
    assert len(board.test_asked) == 2
    assert styles(board) == ["half_and_through", "half_and_through", "half_hole"]


def test_the_answer_survives_the_project_state_with_its_sides(board):
    """Round trip through the project state: the saved side and its answer come back together."""
    set_styles(board, "half_hole", "half_and_through")
    board.test_answers = [YES]
    board._settle_header_through_holes()
    state = board._project_state()
    answers = dict(board._header_hole_answers)
    board._header_hole_answers = {}
    board._apply_project_state(state)
    assert board._header_hole_answers == answers
    assert styles(board) == ["half_and_through", "half_and_through"]
    assert board._settle_header_through_holes() == "" and len(board.test_asked) == 1


@pytest.mark.parametrize("style,expected", [("through_hole", True), ("half_and_through", True),
                                            ("half_hole", False), (None, False), ("", False)])
def test_the_through_hole_helper_without_the_generators_function(monkeypatch, style, expected):
    """GUI and generator evolve separately: without the function the contract values decide."""
    from types import SimpleNamespace
    monkeypatch.setattr(gui, "_castellated_module", SimpleNamespace())
    assert gui.style_carries_through_hole(style) is expected
