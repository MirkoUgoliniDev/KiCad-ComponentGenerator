"""@brief Hole-row spacing of a castellated module and its dimension in the 2D preview.

User request of 2026-12-07 (preview of a 2x13 module): the drawing showed the
body and the overall copper size but not the centre-to-centre distance between
the two rows of through-holes, the figure a host board needs for two pin
strips. `through_hole_row_spacings` reports it from the same hole centres the
footprint drills (`thru_hole_centre`); the preview draws it and says when the
hole position is an estimate of the program.

Each rule has a positive case and a negative one that differ structurally:
closed through-holes on both facing edges vs half-holes only, a declared hole
position vs the program's fallback, one row per edge vs two sides of one edge
with holes at different distances.
"""
import pytest

from kicadgen.generators.castellated_module import (
    CONTACT_HALF_AND_THROUGH, CONTACT_HALF_HOLE, CONTACT_THROUGH_HOLE, INSET_FALLBACK,
    INSET_HALF_HOLE_ROWS, CastellatedModuleParams, CastellatedSide, build_castellated_module,
    pad_positions, through_hole_row_spacings,
)
from kicadgen.services.i18n import DEFAULT_TRANSLATIONS, LANGUAGES


def _module(left=CONTACT_HALF_AND_THROUGH, right=CONTACT_HALF_AND_THROUGH, **changes):
    """A 2x13 module, 38.78 mm across its left/right rows at 2.54 mm pitch."""
    values = dict(
        name="Rows", body_length=38.78, body_width=42.0,
        sides=[CastellatedSide(edge="left", count=13, pitch=2.54, first_pin=1, contact_style=left),
               CastellatedSide(edge="right", count=13, pitch=2.54, first_pin=14, reverse=True,
                               contact_style=right)])
    values.update(changes)
    return CastellatedModuleParams(**values)


def _spacings(params):
    """The reported spacings of a module the generator accepts and writes.

    A spacing asserted on parameters `build_castellated_module` refuses would
    describe a footprint that cannot exist (review 2026-12-07, M1).
    """
    build_castellated_module(params)
    return through_hole_row_spacings(params)


def _hole_xs(params, edge):
    """Distinct X of the through-hole centres the footprint drills on `edge`."""
    return {round(params.thru_hole_centre(placement)[0], 6)
            for placement in pad_positions(params) if placement.edge == edge}


def test_a_declared_row_spacing_is_reported_between_the_drilled_centres():
    params = _module(row_spacing=35.56)
    (rows,) = _spacings(params)
    assert rows.edges == ("left", "right")
    assert rows.spacing == pytest.approx(35.56)
    assert not rows.estimated
    # The two ends are the centres the footprint drills, not a second computation.
    assert {round(rows.first, 6)} == _hole_xs(params, "left")
    assert {round(rows.second, 6)} == _hole_xs(params, "right")


def test_an_explicit_hole_offset_is_declared_too():
    (rows,) = _spacings(_module(thru_hole_offset=2.5))
    assert rows.spacing == pytest.approx(38.78 - 2 * 2.5)
    assert not rows.estimated


def test_without_any_declared_position_the_spacing_is_marked_estimated():
    """Negative of the two above: nothing declares where the holes are."""
    params = _module()
    assert params.through_hole_inset_source("left") == INSET_FALLBACK, "premise"
    (rows,) = _spacings(params)
    assert rows.estimated
    assert rows.spacing == pytest.approx(38.78 - 2 * params.through_hole_inset("left"))


def test_a_row_spacing_that_belongs_to_the_half_holes_leaves_the_hole_rows_estimated():
    """The declared 38.0 mm cannot hold a closed ring: it is the castellations' spacing."""
    params = _module(row_spacing=38.0)
    assert params.through_hole_inset_source("left") == INSET_HALF_HOLE_ROWS, "premise"
    (rows,) = _spacings(params)
    assert rows.estimated
    assert rows.spacing < 38.0


def test_through_hole_only_rows_are_measured_between_their_rings():
    (rows,) = _spacings(
        _module(CONTACT_THROUGH_HOLE, CONTACT_THROUGH_HOLE, row_spacing=35.56))
    assert rows.spacing == pytest.approx(35.56)
    assert not rows.estimated


def test_half_hole_only_rows_have_no_hole_row_spacing():
    """Negative: there is no closed hole to measure from."""
    assert _spacings(_module(CONTACT_HALF_HOLE, CONTACT_HALF_HOLE)) == ()


def test_one_half_hole_only_edge_is_enough_to_report_nothing():
    assert _spacings(_module(CONTACT_HALF_AND_THROUGH, CONTACT_HALF_HOLE)) == ()


def _mixed_left_edge(second_style):
    """Left edge = a holed side plus a second side of `second_style`; right edge holed."""
    params = _module()
    params.sides = [
        CastellatedSide(edge="left", count=4, pitch=2.54, first_pin=1, offset=-8.0),
        CastellatedSide(edge="left", count=4, pitch=2.54, first_pin=5, offset=8.0,
                        contact_style=second_style),
        CastellatedSide(edge="right", count=8, pitch=2.54, first_pin=9, reverse=True)]
    return params


def test_half_hole_only_contacts_on_a_holed_edge_do_not_hide_its_hole_row():
    """Review M2: the left edge still drills ONE row, so the spacing exists."""
    params = _mixed_left_edge(CONTACT_HALF_HOLE)
    (rows,) = _spacings(params)
    drilled = {round(params.thru_hole_centre(placement)[0], 6)
               for placement in pad_positions(params)
               if placement.edge == "left" and params.contact_geometry(placement).has_thru_holes}
    assert drilled == {round(rows.first, 6)}


def test_two_sides_of_one_edge_with_holes_at_the_same_distance_are_one_row():
    """Positive twin of the different-distances case below."""
    (rows,) = _spacings(_mixed_left_edge(CONTACT_HALF_AND_THROUGH))
    assert rows.edges == ("left", "right")


def test_a_single_row_has_nothing_to_measure_against():
    params = _module()
    params.sides = params.sides[:1]
    assert _spacings(params) == ()


def test_top_and_bottom_rows_are_measured_across_the_body_width():
    params = CastellatedModuleParams(
        name="Rows", body_length=42.0, body_width=38.78, row_spacing=35.56,
        sides=[CastellatedSide(edge="top", count=13, pitch=2.54, first_pin=1),
               CastellatedSide(edge="bottom", count=13, pitch=2.54, first_pin=14, reverse=True)])
    (rows,) = _spacings(params)
    assert rows.edges == ("top", "bottom")
    assert rows.spacing == pytest.approx(35.56)
    assert rows.first < rows.second


def test_four_edges_give_one_spacing_per_facing_pair():
    params = CastellatedModuleParams(
        name="Four", body_length=30.0, body_width=20.0, thru_hole_offset=2.5,
        sides=[CastellatedSide(edge=edge, count=4, pitch=2.54, first_pin=1 + 4 * index)
               for index, edge in enumerate(("left", "bottom", "right", "top"))])
    by_pair = {rows.edges: rows.spacing for rows in _spacings(params)}
    assert by_pair == {("left", "right"): pytest.approx(25.0), ("top", "bottom"): pytest.approx(15.0)}


def test_two_sides_of_one_edge_with_holes_at_different_distances_give_no_single_spacing():
    """Negative of a single row per edge: the left edge carries two rows."""
    params = _module()
    params.sides = [
        CastellatedSide(edge="left", count=4, pitch=2.54, first_pin=1, offset=-8.0),
        CastellatedSide(edge="left", count=4, pitch=2.54, first_pin=5, offset=8.0,
                        hole_diameter=2.0),
        CastellatedSide(edge="right", count=8, pitch=2.54, first_pin=9, reverse=True)]
    assert len(_hole_xs(params, "left")) == 2, "premise: two hole distances on the left edge"
    assert _spacings(params) == ()


@pytest.mark.parametrize("key", ("dim.hole_rows", "dim.hole_rows_estimated"))
def test_the_label_keys_exist_in_four_languages(key):
    entry = DEFAULT_TRANSLATIONS.get(key)
    assert entry is not None, f"{key} missing from the catalogue"
    for language in LANGUAGES:
        assert "{value:.2f}" in entry.get(language, ""), (key, language)
    assert len({entry[language] for language in LANGUAGES}) == len(LANGUAGES)


# ── The preview ─────────────────────────────────────────────────────────────

pytest.importorskip("PyQt6")
pytest.importorskip("pyvistaqt")


def _dimension_labels(window):
    """The dimension label items of the preview as it is drawn now."""
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QGraphicsSimpleTextItem
    from kicadgen.gui.canvas_measure import DIMENSION_COLOR
    colour = QColor(DIMENSION_COLOR)
    return [item for item in window.preview_scene.items()
            if isinstance(item, QGraphicsSimpleTextItem) and item.brush().color() == colour]


def _preview_dimensions(window, params):
    """Texts of the dimension labels of the drawn castellated preview."""
    window._draw_preview_castellated(params)
    return [item.text() for item in _dimension_labels(window)]


def _record_dimension_calls(window, monkeypatch):
    """Record the ends the window gives its dimension lines, still drawing them.

    @return {"h": {text: (x1, x2, y)}, "v": {text: (y1, y2, x)}}, scene px,
        filled by the next drawings.
    """
    calls = {"h": {}, "v": {}}
    draw_h, draw_v = window._add_dim_h, window._add_dim_v

    def add_h(x1, x2, y, text, edit_key=None):
        calls["h"][text] = (x1, x2, y)
        return draw_h(x1, x2, y, text, edit_key=edit_key)

    def add_v(y1, y2, x, text, edit_key=None):
        calls["v"][text] = (y1, y2, x)
        return draw_v(y1, y2, x, text, edit_key=edit_key)

    monkeypatch.setattr(window, "_add_dim_h", add_h)
    monkeypatch.setattr(window, "_add_dim_v", add_v)
    return calls


def test_the_preview_draws_the_declared_hole_row_spacing(window, monkeypatch):
    calls = _record_dimension_calls(window, monkeypatch)
    labels = _preview_dimensions(window, _module(row_spacing=35.56))
    text = window._dim_label("dim.hole_rows", 35.56)
    assert text in labels
    assert window._dim_label("dim.hole_rows_estimated", 35.56) not in labels
    # The two dimensions that were there stay.
    assert window._dim_label("dim.body", 38.78) in labels
    (total,) = [name for name in calls["h"] if name.startswith("totale ")]
    # The line ends on the two rows of hole centres (20 px per mm) and lies
    # further out than «totale» (overall), so the two labels cannot meet.
    x1, x2, y = calls["h"][text]
    assert (x1, x2) == pytest.approx((-35.56 / 2 * 20, 35.56 / 2 * 20))
    assert y > calls["h"][total][2]
    assert text not in calls["v"]


def test_the_preview_says_when_the_hole_row_spacing_is_estimated(window):
    params = _module()
    (rows,) = _spacings(params)
    labels = _preview_dimensions(window, params)
    assert window._dim_label("dim.hole_rows_estimated", rows.spacing) in labels
    assert window._dim_label("dim.hole_rows", rows.spacing) not in labels


def test_the_preview_of_half_hole_rows_has_no_hole_row_dimension(window):
    """Negative: body and overall size only, as before."""
    labels = _preview_dimensions(window, _module(CONTACT_HALF_HOLE, CONTACT_HALF_HOLE))
    assert not any("interasse" in text for text in labels)
    assert len(labels) == 3


def test_top_and_bottom_rows_are_drawn_as_a_vertical_dimension_clear_of_the_texts(window, monkeypatch):
    """Review L2: on a small module the rotated label must not cross the Value text."""
    from kicadgen.gui.footprint_view import TEXT_KEY_ROLE
    calls = _record_dimension_calls(window, monkeypatch)
    # A Value far wider than the 12 mm body, whatever the project is called.
    monkeypatch.setattr(window, "_footprint_property_texts",
                        lambda: {"Reference": "REF**", "Value": "Componente_di_prova_dal_nome_lungo"})
    params = CastellatedModuleParams(
        name="Rows", body_length=12.0, body_width=8.0,
        sides=[CastellatedSide(edge="top", count=4, pitch=2.54, first_pin=1),
               CastellatedSide(edge="bottom", count=4, pitch=2.54, first_pin=5, reverse=True)])
    (rows,) = _spacings(params)
    text = window._dim_label("dim.hole_rows_estimated", rows.spacing)
    assert text in _preview_dimensions(window, params)
    assert text not in calls["h"]
    y1, y2, x = calls["v"][text]
    assert (y1, y2) == pytest.approx((rows.first * 20, rows.second * 20))
    texts = [item for item in window.preview_scene.items()
             if item.data(TEXT_KEY_ROLE) is not None and item.parentItem() is None]
    assert texts, "premise: the footprint texts are drawn"
    widest = max(item.sceneBoundingRect().right() for item in texts)
    assert widest > 12.0 / 2 * 20, "premise: a text reaches past the body on the right"
    assert x > widest
    (label,) = [item for item in _dimension_labels(window) if item.text() == text]
    assert not any(label.sceneBoundingRect().intersects(item.sceneBoundingRect()) for item in texts)


def test_the_hole_row_dimension_follows_a_language_change(window, monkeypatch):
    """The redraw is the window's own, started by the language change."""
    params = _module(row_spacing=35.56)
    monkeypatch.setattr(window, "_preview_params", lambda *args, **kwargs: params)
    window._draw_preview()
    assert "interasse fori 35.56 mm" in [item.text() for item in _dimension_labels(window)], "premise"
    window._on_language_changed(window.language_combo.findData("en"))
    labels = [item.text() for item in _dimension_labels(window)]
    assert "hole row spacing 35.56 mm" in labels
    assert not any("interasse" in text for text in labels)
