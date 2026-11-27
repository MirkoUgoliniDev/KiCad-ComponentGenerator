"""@brief Shared cross-probe marks of the symbol editor, the footprint preview and the STEP viewer (item 17).

@details The cross-probe shows, in every view, the pins, pads and terminals
of the numbers another view selected. Its highlights are a VIEW state: never
in a draft, an undo step or a file, never a pick target, never framed by a
camera. This module owns what the three views share about them -- the item
data role that tags a highlight in a Qt scene and the highlight colour -- so
no view owns a rule the others read (review R2 of 2026-11-19, L6: the role
lived in `footprint_view`, which the symbol editor and the framing rule had
to import from).

The framing rule that leaves the highlights out is
`canvas_measure.bounds_without_measures` (one rule for both canvases).
`footprint_view` re-exports both names for its older importers.
"""
from __future__ import annotations

#: Item data role of a cross-probe highlight (item 17): the pin/pad number it
#: marks, as text. Such an item is a VIEW state: never a pick target, never
#: framed by the camera (`canvas_measure.bounds_without_measures`), drawn
#: again after every redraw from the probe its owner holds.
PROBE_ITEM_ROLE = 0x50524F

#: Colour of the cross-probe highlight in the symbol editor, the footprint
#: preview and the STEP viewer (item 17): a saturated orange, readable on the
#: dark and on KiCad's light canvas, distinct from the selection (yellow /
#: KiCad blue), the measures (teal), the «Copia formato» (format painter)
#: outlines (yellow and green) and the anchor marker (pale peach). A contrast
#: choice of this program, not a KiCad theme value.
CROSS_PROBE_COLOR = "#fe640b"


def is_probe_item(item) -> bool:
    """@brief Whether a scene item is a cross-probe highlight.

    @param item A QGraphicsItem (only its base `data` is read, which is safe
        on a wrapper of any type, `.claude/rules/canvas.md`).
    @return True when the item carries `PROBE_ITEM_ROLE`.
    """
    return item.data(PROBE_ITEM_ROLE) is not None
