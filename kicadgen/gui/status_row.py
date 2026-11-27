"""@brief One status line under a canvas: the message on the left, the pointer readout on the right.

@details Item 6 of 2026-11-19 put the symbol editor's pointer readout on the
row of its status message, as in the footprint preview. The message is a
word-wrapped label (it carries long outcomes with their remedies), so in a
plain `QHBoxLayout` its wrap width was «the row minus the readout», and the
readout's width changes with every pointer move (digits, sign, zoom). A
message near the limit then wrapped and unwrapped as the pointer moved, or
when a step hint grew by a few words: the row changed height, the canvas
above it was resized, and its auto-fit camera rescaled the drawing under the
pointer while the user was drawing (two symbol tests saw a collected point
and a shape outline move away from a pointer that did not move).

`StatusRowLayout` gives the width to the MESSAGE first: the message gets the
width it needs on one line (all of the row at most), the readout takes what
is left and is elided (`ElidedLabel`) when that is less than its text. The
message therefore wraps exactly when it is wider than the whole row (the
condition it had when the readout was a line of its own), never because of
the readout's text, and a pointer move never changes the row's height.

@note Known and accepted: while a message wider than the whole row is shown,
    the readout gets no width and is not seen; it comes back with a shorter
    message.
"""
from __future__ import annotations

from PyQt6.QtCore import QRect, QSize, Qt
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QLabel, QLayout

#: Height asked of a label for a width so large that nothing wraps: its
#: natural height, the reference a candidate one-line width is checked against.
_UNWRAPPED_WIDTH = 1 << 20


class ElidedLabel(QLabel):
    """@brief A one-line `QLabel` that ends its text with «…» when it is given less width than the text needs.

    @note `text()` keeps the whole text (readers and tests see every
        character); only the painting is shortened. The size hint is the full
        text's, the minimum width is zero, so a layout may shrink it freely.
    """

    def minimumSizeHint(self) -> QSize:
        """@brief Qt override: no minimum width (the text is elided), the height of one line.

        @return QSize(0, the size hint's height).
        """
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, event) -> None:
        """@brief Qt override: paint the text elided on the right when it does not fit the label's width.

        @param event The paint event.
        @note A text that fits is painted by `QLabel` itself, unchanged.
        """
        rect = self.contentsRect()
        metrics = self.fontMetrics()
        if metrics.horizontalAdvance(self.text()) <= rect.width():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        try:
            # The widget's foreground colour, as QLabel paints its text.
            painter.setPen(self.palette().color(self.foregroundRole()))
            elided = metrics.elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0, rect.width()))
            painter.drawText(rect, int(self.alignment().value), elided)
        finally:
            painter.end()


def one_line_width(label: QLabel) -> int:
    """@brief The narrowest width at which a word-wrapped label shows its text without wrapping.

    @param label A `QLabel` with word wrap on.
    @return Pixels; 0 for an empty text. Measured with the label's own
        `heightForWidth`, so margins, indent and rich text are those Qt lays
        out: the width whose height equals the label's unwrapped height.
    """
    text = label.text()
    if not text:
        return 0
    natural = label.heightForWidth(_UNWRAPPED_WIDTH)
    margins = label.contentsMargins()
    extra = margins.left() + margins.right() + 2 * max(0, label.margin()) + max(0, label.indent())
    # A first estimate from the font, then the label's own layout decides.
    estimate = max(label.fontMetrics().horizontalAdvance(line) for line in text.splitlines() or [text]) + extra
    if label.heightForWidth(estimate) <= natural:
        # The estimate fits: search downwards for the narrowest width that
        # still does not wrap (rich text may need less than the plain advance).
        low, high = 0, estimate
    else:
        # Too narrow (bold runs, indent): double until a width fits.
        low, high = estimate, max(1, estimate) * 2
        while label.heightForWidth(high) > natural and high < _UNWRAPPED_WIDTH:
            low, high = high, high * 2
    # Invariant: `high` fits, `low` wraps (or is 0); bisect to the boundary.
    while high - low > 1:
        middle = (low + high) // 2
        if label.heightForWidth(middle) <= natural:
            high = middle
        else:
            low = middle
    return high


class StatusRowLayout(QLayout):
    """@brief Horizontal two-item layout: a word-wrapped message (first item) and a readout (second item).

    @note The message gets `one_line_width` (at most the whole row), the
        readout the rest up to its size hint; see the module description.
        Added in this order: `addWidget(message)`, then `addWidget(readout)`.
    """

    def __init__(self, parent=None, spacing: int = 12):
        """@brief Build an empty row.

        @param parent Optional parent widget or layout.
        @param spacing Pixels between the message and the readout when both show.
        """
        super().__init__(parent)
        self._items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)
        #: (text, font key, width) of the last `one_line_width` measure: the
        #: message is measured once per text, not at every layout pass (a
        #: pointer move re-lays the row out through the readout's text).
        self._measured = None

    def addItem(self, item) -> None:
        """@brief Qt override: append an item (the message first, the readout second).

        @param item The layout item; `QLayout.addWidget` builds it in C++ and
            hands it here (the standard custom-layout pattern, so Qt's own
            `removeWidget` may delete it safely).
        """
        self._items.append(item)

    def count(self) -> int:
        """@brief Qt override: the number of items.

        @return 0, 1 or 2.
        """
        return len(self._items)

    def itemAt(self, index):
        """@brief Qt override: the item at `index`, or None.

        @param index Item index.
        @return The layout item, or None out of range.
        """
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        """@brief Qt override: remove and return the item at `index`, or None.

        @param index Item index.
        @return The removed item, or None out of range.
        """
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        """@brief Qt override: the row grows horizontally only.

        @return `Qt.Orientation.Horizontal`.
        """
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:
        """@brief Qt override: the height depends on the width (the message wraps).

        @return True.
        """
        return True

    def heightForWidth(self, width: int) -> int:
        """@brief Qt override: the row's height for a given width.

        @param width The row's width in pixels.
        @return The taller of the message at its share of the width and the readout.
        """
        margins = self.contentsMargins()
        inner = width - margins.left() - margins.right()
        message_width, _readout_width = self._split(inner)
        return self._height(message_width) + margins.top() + margins.bottom()

    def sizeHint(self) -> QSize:
        """@brief Qt override: the message on one line beside the whole readout.

        @return The preferred size.
        """
        message, readout = self._widgets()
        message_width = self._message_width()
        readout_width = readout.sizeHint().width() if readout is not None else 0
        gap = self.spacing() if message_width and readout_width else 0
        margins = self.contentsMargins()
        width = message_width + gap + readout_width + margins.left() + margins.right()
        return QSize(width, self.heightForWidth(width))

    def minimumSize(self) -> QSize:
        """@brief Qt override: as narrow as the message can wrap; the readout may vanish.

        @return The minimum size.
        """
        message, _readout = self._widgets()
        margins = self.contentsMargins()
        width = (message.minimumSizeHint().width() if message is not None else 0) + margins.left() + margins.right()
        return QSize(width, self.heightForWidth(max(width, 1)))

    def setGeometry(self, rect: QRect) -> None:
        """@brief Qt override: place the message on the left and the readout at the right, both at the top.

        @param rect The row's rectangle.
        """
        super().setGeometry(rect)
        inner = self.contentsRect()
        message, readout = self._widgets()
        message_width, readout_width = self._split(inner.width())
        if message is not None:
            # Its own height for its width, at the top like the readout: a
            # row given more height than it asked for leaves the rest empty.
            height = min(inner.height(), message.heightForWidth(max(1, message_width)))
            message.setGeometry(QRect(inner.left(), inner.top(), message_width, height))
        if readout is not None:
            height = min(inner.height(), readout.sizeHint().height())
            readout.setGeometry(QRect(inner.right() + 1 - readout_width, inner.top(), readout_width, height))

    # ── internals ──────────────────────────────────────────────────────

    def _widgets(self):
        """(message, readout) widgets, None for a missing or hidden one."""
        found = []
        for index in range(2):
            item = self.itemAt(index)
            widget = item.widget() if item is not None else None
            found.append(widget if widget is not None and not widget.isHidden() else None)
        return found[0], found[1]

    def _message_width(self) -> int:
        """The message's one-line width, measured once per text and font."""
        message, _readout = self._widgets()
        if message is None:
            return 0
        key = (message.text(), message.font().key())
        if self._measured is None or self._measured[:2] != key:
            self._measured = key + (one_line_width(message),)
        return self._measured[2]

    def _split(self, width: int):
        """(message width, readout width) for an inner row width: the message's need first, the readout the rest."""
        message, readout = self._widgets()
        width = max(0, width)
        if readout is None:
            return width, 0
        if message is None:
            return 0, min(width, readout.sizeHint().width())
        need = min(self._message_width(), width)
        room = width - need - self.spacing()
        readout_width = max(0, min(readout.sizeHint().width(), room))
        if readout_width == 0:
            return width, 0
        # The message keeps every pixel the readout does not use: it never
        # wraps narrower than its one-line need.
        return width - self.spacing() - readout_width, readout_width

    def _height(self, message_width: int) -> int:
        """The row's height when the message is `message_width` wide."""
        message, readout = self._widgets()
        heights = [0]
        if message is not None:
            heights.append(message.heightForWidth(max(1, message_width)) if message_width else 0)
        if readout is not None:
            heights.append(readout.sizeHint().height())
        return max(heights)
