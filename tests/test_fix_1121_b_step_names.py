"""@brief Fix C3-A1 of the 2026-11-21 review: the undo step of a drawn element has the same name in both tabs.

The symbol editor named every change of its drawn elements «elementi
grafici», while the footprint preview said «aggiungi disegno», «elimina
{count} disegni», «modifica disegno». Both now go through
`edit_history.drawing_step_name`. The first element placed on an automatic
symbol layout also writes the automatic body into `symbol_body`; drawn the
same, that body is no change and the step is still «aggiungi disegno».

Each rule has a positive case and a negative twin that differ structurally.
"""
from __future__ import annotations

import pytest

from kicadgen.core.footprint import validate_footprint_drawings
from kicadgen.gui import main_window as gui
from kicadgen.gui.edit_history import drawing_step_name, footprint_step_name, symbol_step_name
from kicadgen.gui.symbol_tab import SymbolTab
from tests.test_edit_menu_window import _menu_texts, fp  # noqa: F401  (fixture)

ROWS = [{"pin": "1", "name": "A", "symbol_body": [10, 10]}, {"pin": "2", "name": "B", "symbol_body": [10, 10]}]
LINE = {"kind": "line", "points": [[0, 0], [2.54, 0]]}
ARC = {"kind": "arc", "points": [[0, 0], [1, 1], [2, 0]]}


def _graphics(rows, records, **shared):
    """Rows carrying `records` as their shared `symbol_graphics` (and `shared` keys) on every row."""
    return [dict(row, symbol_graphics=list(records), **shared) for row in rows]


def _footprint(drawings):
    return {"drawings": list(drawings), "texts": {}, "pad_overrides": {}, "package_pins": [],
            "package_body": (10.0, 6.0), "anchor": (0.0, 0.0), "package_exposed_pads": None}


# ── Same words for the same list change ─────────────────────────────────────

@pytest.mark.parametrize("before, after, expected", [
    ([], [LINE], ("aggiungi disegno", {})),
    ([], [LINE, ARC], ("aggiungi {count} disegni", {"count": 2})),
    ([LINE, ARC], [ARC], ("elimina disegno", {})),
    ([LINE, ARC], [], ("elimina {count} disegni", {"count": 2})),
    ([LINE], [dict(LINE, width=0.3)], ("modifica disegno", {})),
])
def test_symbol_and_footprint_name_a_drawing_change_alike(before, after, expected):
    assert drawing_step_name(before, after) == expected
    assert footprint_step_name(_footprint(before), _footprint(after)) == expected
    assert symbol_step_name(_graphics(ROWS, before), _graphics(ROWS, after)) == expected


def test_rows_without_graphics_count_as_no_element():
    assert symbol_step_name(ROWS, _graphics(ROWS, [LINE])) == ("aggiungi disegno", {})


def test_a_graphics_value_that_is_no_list_keeps_the_symbol_level_name():
    """Negative twin: a stored value that is not a list of elements cannot be counted."""
    assert symbol_step_name(_graphics(ROWS, []), [dict(row, symbol_graphics={"bad": 1}) for row in ROWS]) == \
        ("elementi grafici", {})


# ── The body frozen by the first geometry edit ───────────────────────────────

def test_a_body_written_as_drawn_does_not_hide_the_added_drawing():
    before = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}]
    after = _graphics(before, [LINE], symbol_body=[10, 10])
    assert symbol_step_name(before, after, body_of=lambda rows: (10.0, 10.0)) == ("aggiungi disegno", {})


def test_a_body_drawn_differently_is_a_symbol_change():
    """Negative twin: the same keys, but the drawn body changed size: two kinds, the generic name."""
    before = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}]
    after = _graphics(before, [LINE], symbol_body=[12.7, 10])
    sizes = iter([(10.0, 10.0), (12.7, 10.0)])
    assert symbol_step_name(before, after, body_of=lambda rows: next(sizes)) == ("modifica simbolo", {})


def test_a_body_key_alone_keeps_its_own_name():
    """Negative twin: nothing else names the step, so the body key is never dropped."""
    body = [dict(row, symbol_body=[12.7, 10]) for row in ROWS]
    assert symbol_step_name(ROWS, body, body_of=lambda rows: (10.0, 10.0)) == ("corpo del simbolo", {})


# ── In the tabs ─────────────────────────────────────────────────────────────

def test_placing_and_deleting_elements_in_the_symbol_editor_names_drawings(qapp):
    from kicadgen.generators.symbol_glyphs import catalogue
    tab = SymbolTab()
    try:
        tab.set_data("SOIC", [{"pin": n, "name": f"N{n}"} for n in "1234"])
        key = catalogue()[0].key
        assert tab.place_glyph(key, 0.0, 0.0)
        assert tab.undo_step_name() == ("aggiungi disegno", {}), "first element on an automatic layout"
        assert tab.place_glyph(key, 10.16, 0.0)
        assert tab.undo_step_name() == ("aggiungi disegno", {})
        assert tab._edit_selected_graphics("delete")
        assert tab.undo_step_name() == ("elimina disegno", {})
        tab.undo()
        assert tab.redo_step_name() == ("elimina disegno", {})
    finally:
        tab.close()
        tab.deleteLater()


def test_the_menu_names_an_added_drawing_the_same_in_both_tabs(fp, qapp):  # noqa: F811
    window = fp
    assert window.tabs.currentIndex() == gui.TAB_PREVIEW
    window._apply_footprint_drawings(validate_footprint_drawings(
        [{"kind": "line", "layer": "F.SilkS", "width": 0.12, "points": [[0, 0], [5, 0]]}]))
    footprint_text = _menu_texts(window)[0]
    assert footprint_text == "Annulla: aggiungi disegno"
    window.tabs.setCurrentIndex(gui.TAB_SYMBOL)
    qapp.processEvents()
    from kicadgen.generators.symbol_glyphs import catalogue
    assert window.symbol_tab.place_glyph(catalogue()[0].key, 0.0, 0.0)
    assert _menu_texts(window)[0] == footprint_text
