"""@brief The symbol editor's status line gives the width to the message first (`gui/status_row.py`).

Item 6 put the pointer readout on the row of the word-wrapped status message.
In a plain `QHBoxLayout` the message's wrap width followed the readout's text,
which changes at every pointer move: a message near the limit wrapped and
unwrapped, the canvas changed height and its auto-fit moved the drawing under
a still pointer (`test_symbol_drawing_review_fixes.py::
test_the_last_collected_point_is_not_a_snap_candidate`,
`test_symbol_outline_hit.py::
test_the_hover_move_cursor_is_undone_when_a_glyph_placement_starts`).

Positive and negative cases differ for a structural reason: a message that
fits the whole row stays on one line whatever the readout shows (the readout
is elided); a message wider than the whole row wraps (the readout gives way).
"""
from copy import deepcopy

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QLabel, QWidget  # noqa: E402

from kicadgen.gui.status_row import ElidedLabel, StatusRowLayout, one_line_width  # noqa: E402
from kicadgen.gui.symbol_tab import SymbolTab  # noqa: E402

ROW_WIDTH = 600
LONG_READOUT = 'X -1234.56  Y -7890.12 mm  |  1234%  |  12 pin  |  da: angolo del corpo'
SHORT_READOUT = 'X 1.00  Y 2.00 mm'


def _settle(qapp, times=6):
    """@brief Process pending events (layout passes)."""
    for _ in range(times):
        qapp.processEvents()


@pytest.fixture
def row(qapp):
    """@brief A shown widget holding a wrapped message and an elided readout in a `StatusRowLayout`."""
    host = QWidget()
    message = QLabel()
    message.setWordWrap(True)
    readout = ElidedLabel()
    layout = StatusRowLayout(host, spacing=12)
    layout.addWidget(message)
    layout.addWidget(readout)
    host.resize(ROW_WIDTH, 200)
    host.show()
    _settle(qapp)
    yield host, layout, message, readout
    host.hide()
    host.deleteLater()
    _settle(qapp, 2)


def _text_of_width(label, width):
    """@brief A text of words whose one-line width is just under `width` pixels in `label`'s font."""
    words = []
    while True:
        label.setText(' '.join(words + ['parola']))
        if one_line_width(label) >= width:
            label.setText(' '.join(words))
            return ' '.join(words)
        words.append('parola')


def _one_line_height(label):
    """@brief Height of `label` with a one-word text (one line)."""
    return label.heightForWidth(10_000) if label.text() else 0


def test_a_message_that_fits_the_row_stays_on_one_line_whatever_the_readout_shows(row, qapp):
    """@brief Positive: the message fits the whole row but not beside the long readout; the readout gives way."""
    host, layout, message, readout = row
    readout.setText(LONG_READOUT)
    need = ROW_WIDTH - 12 - readout.sizeHint().width() // 2
    text = _text_of_width(message, need)
    assert one_line_width(message) + 12 + readout.sizeHint().width() > ROW_WIDTH, \
        'precondition: message and readout do not fit side by side'
    _settle(qapp)
    single = message.heightForWidth(10_000)
    assert message.height() == single, 'the message is not wrapped'
    assert message.width() >= one_line_width(message)
    assert 0 < readout.width() < readout.sizeHint().width(), 'the readout is elided, not the message wrapped'
    assert readout.text() == LONG_READOUT, 'the readout keeps its whole text'
    heights = set()
    for value in (SHORT_READOUT, LONG_READOUT, '', LONG_READOUT + ' extra'):
        readout.setText(value)
        _settle(qapp)
        heights.add(host.layout().heightForWidth(ROW_WIDTH))
        assert message.height() == single, f'a readout of {value!r} does not wrap the message'
    assert len(heights) == 1, 'the row keeps one height while only the readout changes'
    assert message.text() == text


def test_a_message_wider_than_the_whole_row_wraps_and_the_readout_gives_way(row, qapp):
    """@brief Negative: wider than the row, the message wraps at the whole row width and the readout gets none."""
    host, layout, message, readout = row
    readout.setText(SHORT_READOUT)
    _text_of_width(message, ROW_WIDTH * 2)
    _settle(qapp)
    assert message.height() > message.heightForWidth(10_000), 'the message wraps'
    assert message.width() == ROW_WIDTH, 'at the whole row width'
    assert readout.width() == 0, 'the readout gives way'


def test_a_short_message_leaves_the_readout_its_whole_width_at_the_right(row, qapp):
    """@brief A short message: the readout gets its size hint, flush with the right edge; the message the rest."""
    host, layout, message, readout = row
    message.setText('Pronto.')
    readout.setText(SHORT_READOUT)
    _settle(qapp)
    assert readout.width() == readout.sizeHint().width()
    assert readout.geometry().right() == ROW_WIDTH - 1
    assert message.geometry().left() == 0 and message.width() == ROW_WIDTH - 12 - readout.width()


def test_the_symbol_canvas_keeps_its_size_while_the_readout_changes_beside_a_long_hint(qapp):
    """@brief The symbol tab: a status near the row width does not resize the canvas when the readout grows.

    @note Negative: a status wider than the whole row does make the canvas
        shorter (the message wraps, as it did when the readout had a line
        of its own).
    """
    tab = SymbolTab()
    tab.resize(1400, 900)
    tab.set_data('Board', deepcopy([{'pin': str(i), 'name': f'P{i}'} for i in range(1, 5)]),
                 pad_ids=[str(i) for i in range(1, 5)])
    tab.show()
    try:
        _settle(qapp, 10)
        row_width = tab.status_row.geometry().width()
        tab.readout.setText(SHORT_READOUT)
        tab.set_status(_text_of_width(tab.status, row_width - 40))
        _settle(qapp, 10)
        before = tab.view.viewport().size()
        tab.readout.setText(LONG_READOUT * 2)
        _settle(qapp, 10)
        assert tab.view.viewport().size() == before, 'a longer readout does not resize the canvas'
        assert tab.status.height() == tab.status.heightForWidth(10_000), 'the status stays on one line'
        tab.set_status(_text_of_width(tab.status, row_width * 2))
        _settle(qapp, 10)
        assert tab.view.viewport().height() < before.height(), 'negative: a status wider than the row wraps'
    finally:
        tab.hide()
        tab.deleteLater()
        _settle(qapp, 2)
