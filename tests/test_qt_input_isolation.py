"""@brief The test harness releases the input state a previous test left held (M10b task B, 2026-11-19).

Qt 6.11 stamps every `QTest.mouseMove` with the process-wide last keyboard
modifiers and mouse buttons. A test ending on a Shift click made the next
test's first hover «free» (no object snap): the order-dependent failure of
`test_footprint_measure_parity.py::test_footprint_a_click_anywhere_on_the_copper_takes_the_pad_centre_with_its_tag`
after `test_symbol_measure_parity.py::test_symbol_clear_measures_also_drops_the_pending_point`.
`qt_fixtures.release_leftover_input` (run before every test by the
`no_leftover_input_state` fixture of conftest) releases it.

Positive and negative cases differ structurally: a state left held by an
event versus a neutral state (nothing sent), and the same move observed
before and after the release.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QPoint, Qt  # noqa: E402
from PyQt6.QtGui import QGuiApplication  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QWidget  # noqa: E402

from qt_fixtures import release_leftover_input  # noqa: E402


class _Recorder(QWidget):
    """A shown widget that records the buttons and modifiers of every mouse move it gets."""

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.moves = []

    def mouseMoveEvent(self, event):
        """@brief Record the move's buttons and modifiers."""
        self.moves.append((event.buttons(), event.modifiers()))


def _shown(qapp):
    """A shown recorder, events processed."""
    widget = _Recorder()
    widget.resize(120, 120)
    widget.show()
    qapp.processEvents()
    return widget


def _move(widget, qapp, x):
    """Two QTest moves (two positions, so Qt never drops one as a repeat); the recorded last move."""
    QTest.mouseMove(widget, QPoint(x + 1, x + 1))
    QTest.mouseMove(widget, QPoint(x, x))
    qapp.processEvents()
    return widget.moves[-1]


def _close(widget):
    widget.close()
    widget.deleteLater()


def _left_behind(qapp, click):
    """A widget clicked by `click` and closed (the previous test), then a new shown widget (the next test)."""
    clicked = _shown(qapp)
    click(clicked)
    _close(clicked)
    qapp.processEvents()
    return _shown(qapp)


def test_a_shift_click_leaves_shift_on_later_moves_until_released(qapp):
    later = _left_behind(qapp, lambda widget: QTest.mouseClick(
        widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, QPoint(5, 5)))
    try:
        # The leak the harness exists for: a move of ANOTHER widget, sent with no modifier, carries Shift.
        assert _move(later, qapp, 30)[1] == Qt.KeyboardModifier.ShiftModifier
        assert release_leftover_input() is True
        assert QGuiApplication.keyboardModifiers() == Qt.KeyboardModifier.NoModifier
        assert _move(later, qapp, 50) == (Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    finally:
        _close(later)


def test_a_double_click_left_holding_the_button_is_released_too(qapp):
    later = _left_behind(qapp, lambda widget: QTest.mouseDClick(
        widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(5, 5)))
    try:
        assert _move(later, qapp, 30)[0] == Qt.MouseButton.LeftButton, "the double click's button stays held"
        assert release_leftover_input() is True
        assert _move(later, qapp, 50)[0] == Qt.MouseButton.NoButton
    finally:
        _close(later)


def test_a_neutral_state_sends_nothing(qapp):
    widget = _shown(qapp)
    try:
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(5, 5))
        assert QGuiApplication.keyboardModifiers() == Qt.KeyboardModifier.NoModifier
        assert QGuiApplication.mouseButtons() == Qt.MouseButton.NoButton
        assert release_leftover_input() is False, "nothing held: no event is sent"
    finally:
        _close(widget)


def test_any_held_mouse_button_is_released_not_only_the_five_common_ones(qapp):
    # Review R2 of 2026-11-19, L3: an extra button outside Left/Right/Middle/
    # Back/Forward stayed held. Structurally different from the Shift case:
    # a button bit beyond the old fixed list.
    later = _left_behind(qapp, lambda widget: QTest.mousePress(
        widget, Qt.MouseButton.ExtraButton4, Qt.KeyboardModifier.NoModifier, QPoint(5, 5)))
    try:
        assert QGuiApplication.mouseButtons() == Qt.MouseButton.ExtraButton4, "the press stays held"
        assert release_leftover_input() is True
        assert QGuiApplication.mouseButtons() == Qt.MouseButton.NoButton
        assert _move(later, qapp, 50)[0] == Qt.MouseButton.NoButton
    finally:
        _close(later)


def test_a_state_the_release_cannot_clear_is_an_error_not_a_silent_pass(qapp, monkeypatch):
    # The neutral state is verified after the releases (L3): a state that
    # stays held (simulated: the button query keeps answering Left) raises.
    monkeypatch.setattr(QGuiApplication, "mouseButtons", staticmethod(lambda: Qt.MouseButton.LeftButton))
    with pytest.raises(RuntimeError, match="still held"):
        release_leftover_input()


# ── L4: the autouse fixture is installed (ORDER-DEPENDENT PAIR) ────────────
#
# The two tests below are a pair and must stay in this order, at the end of
# the module: pytest runs a module's tests in file order. The first ENDS on a
# Shift click and leaves Shift (and nothing else) held on purpose; the second
# asserts at its very start that the input state is neutral, which is true
# only because `conftest.no_leftover_input_state` (autouse) ran between them.
# Run alone, the second passes trivially; it proves the fixture only after
# the first (review R2 of 2026-11-19, L4).

def test_pair_1_of_2_ends_on_a_shift_click_and_leaves_shift_held(qapp):
    widget = _shown(qapp)
    try:
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, QPoint(5, 5))
    finally:
        _close(widget)
    # The leak the next test must not see: left held on purpose.
    assert QGuiApplication.keyboardModifiers() == Qt.KeyboardModifier.ShiftModifier


def test_pair_2_of_2_starts_neutral_because_the_autouse_fixture_released_it(qapp):
    assert QGuiApplication.keyboardModifiers() == Qt.KeyboardModifier.NoModifier
    assert QGuiApplication.mouseButtons() == Qt.MouseButton.NoButton
