"""@brief Defects D1, D3 and D4 of the real run of 2026-11-20 (realrun-C): new pads on a fixed symbol body, «Crea serie…», step names.

D1 (medium): a pad added to the footprint becomes a symbol pin without a
place; the automatic rows of a side are spaced by the pin count of that side,
pins with a free position included. On a body of FIXED size (stored by the
user, by «Disponi per funzione», by a composed relay symbol) two added pads
put the first new pin past the body edge: the layout refused it, the symbol
file kept 5 pins beside a footprint of 7 pads, and «Aggiorna il file del
simbolo» wrote nothing and said nothing. Now:

- `symbol.place_added_pins` gives every added pin a free slot of the body
  edges (its own side, the opposite, then top and bottom; the body grows on
  the axis whose edges carry no freely placed pin when every slot is taken),
  and pins the automatic rows placed before keep their point;
- when no slot and no growth can take them, the rows are left as they are and
  the layout's refusal names the remedy («Ripristina disposizione»);
- `_update_symbol_file` says what it did, or why not in a message;
- the symbol editor's «Applica» refreshes the tab marks at once.

D3 (low): «Crea serie…» opened with the grid step as pitch (1 mm), smaller
than a THT pad: the default now clears the source pad's copper plus the copy
clearance, and an overlapping array is refused with the least pitch named.

D4 (cosmetic): the undo step of a pin stack is «impila pin …» / «separa pin
…», no longer «modifica pin …»; the library comparison at the default (exact)
tolerance says so in words instead of «tolleranza 0.000001 mm».

Review of H1 (same day, fixer H2): the pins to place are the rows WITHOUT a
place, chosen only when the automatic rows refuse them (pads named in
«Pinout» before «Applica» came back without a place; automatic layouts that
still worked were rewritten); the editor's drawing is the evidence of where
each pin stood; the body never grows under a pin that existed (and at most
doubles a side, a declared heuristic); the refusal names a pin without a
place; «Crea serie…» keeps a declared pitch whenever the copies do not touch,
puts the row spacing across the rows, and its remedy names the refusal's own
threshold; a stack step names only the pins that entered or left a stack.

Each rule has a positive and a negative case that differ structurally. No AI,
no network, no FreeCAD.
"""
import math

import pytest

from kicadgen.generators.symbol import (PIN_GRID_MM, NoRoomForPinError, SymbolError, layout_symbol,
                                        place_added_pins, symbol_inputs)

#: A composed relay symbol as stored (VE12H-K): body 20.32 x 10.16 mm, every
#: pin at a FREE position on the top or the bottom edge, pointing at the body.
RELAY_ROWS = [
    {"pin": "1", "name": "NC", "symbol_position": [2.54, 7.62], "symbol_angle": 270},
    {"pin": "2", "name": "Coil", "symbol_position": [-5.08, 7.62], "symbol_angle": 270},
    {"pin": "3", "name": "Coil", "symbol_position": [-5.08, -7.62], "symbol_angle": 90},
    {"pin": "4", "name": "NO", "symbol_position": [7.62, 7.62], "symbol_angle": 270},
    {"pin": "5", "name": "COM", "symbol_position": [5.08, -7.62], "symbol_angle": 90},
]
RELAY_BODY = [20.32, 10.16]


def _relay(added_count):
    """The relay rows with the stored body and pin length, plus `added_count` bare rows as the window adds them."""
    rows = [dict(row, symbol_body=list(RELAY_BODY), symbol_pin_length=2.54, symbol_pin_names_hidden=True)
            for row in RELAY_ROWS]
    added = [str(6 + index) for index in range(added_count)]
    rows += [{"pin": number, "name": ""} for number in added]
    return rows, added


def _two_column_sides(rows):
    """The rows with the editor's own default sides (`SymbolTab.set_data`): first half left, the rest right."""
    rows = [dict(row) for row in rows]
    for index, row in enumerate(rows):
        row.setdefault("symbol_side", "left" if index < (len(rows) + 1) // 2 else "right")
    return rows


def _layout(rows):
    pins, body = symbol_inputs(rows)
    return layout_symbol(pins, body, names_hidden=any(row.get("symbol_pin_names_hidden") for row in rows))


def _points(layout):
    return {placed.pin.number: (placed.x, placed.y, placed.angle) for placed in layout.pins}


def _inside_edges(layout, number):
    """True when the pin's inner end lies on a body edge, within its span (a pin that really stands on the body)."""
    placed = next(p for p in layout.pins if p.pin.number == number)
    dx, dy = {0: (1, 0), 180: (-1, 0), 90: (0, 1), 270: (0, -1)}[placed.angle]
    x, y = placed.x + dx * PIN_GRID_MM, placed.y + dy * PIN_GRID_MM
    hw, hh = layout.width / 2, layout.height / 2
    on_vertical = math.isclose(abs(x), hw, abs_tol=1e-6) and abs(y) < hh
    on_horizontal = math.isclose(abs(y), hh, abs_tol=1e-6) and abs(x) < hw
    return on_vertical or on_horizontal


# ── D1: added pins get a place on a body of fixed size ─────────────────────

def test_the_reported_case_two_added_pins_were_refused_before():
    """The chain of D1, kept as evidence: the automatic rows put pin 6 at 5.08 mm on a 10.16 mm high body."""
    rows, _added = _relay(2)
    with pytest.raises(SymbolError) as caught:
        _layout(_two_column_sides(rows))
    # The new refusal of an automatic pin on a fixed body names the remedy.
    assert "Ripristina disposizione" in caught.value.text.template and caught.value.text.values == {"pin": "6"}


@pytest.mark.parametrize("count", [2, 3, 5])
def test_added_pins_get_free_slots_and_the_old_pins_do_not_move(count):
    rows, added = _relay(count)
    placed = place_added_pins(rows, added)
    layout = _layout(_two_column_sides(placed))
    points = _points(layout)
    assert sorted(points, key=int) == [str(n) for n in range(1, 6 + count)], "every pad has its pin"
    for row in RELAY_ROWS:
        assert points[row["pin"]][:2] == tuple(row["symbol_position"]), "a freely placed pin never moves"
    for number in added:
        assert _inside_edges(layout, number), f"pin {number} stands on a body edge"
    assert len({point[:2] for point in points.values()}) == len(points), "no two pins on one point"
    assert [layout.width, layout.height] == RELAY_BODY, "room was found without growing the body"
    assert rows == _relay(count)[0], "the input rows are never modified"


def test_one_added_pin_lands_where_the_automatic_rows_put_it_before():
    """Negative twin: one pad worked before the fix; its pin stays exactly where it was drawn."""
    rows, added = _relay(1)
    before = _points(_layout(_two_column_sides(rows)))
    after = _points(_layout(_two_column_sides(place_added_pins(rows, added))))
    assert after == before


def test_a_full_body_grows_on_the_axis_whose_edges_carry_no_free_pin():
    """17 added pins: the 15 free slots are taken, then the body widens (the top/bottom pins are free, so not taller)."""
    rows, added = _relay(17)
    placed = place_added_pins(rows, added)
    layout = _layout(_two_column_sides(placed))
    assert len(layout.pins) == 22
    assert layout.height == RELAY_BODY[1], "a taller body would swallow the free top/bottom pins"
    assert layout.width > RELAY_BODY[0]
    for row in RELAY_ROWS:
        assert _points(layout)[row["pin"]][:2] == tuple(row["symbol_position"])
    for number in added:
        assert _inside_edges(layout, number)


def test_an_automatic_body_is_left_to_the_automatic_rows():
    """Negative: without a stored body the body is sized from the pin counts and grows with them: nothing is pinned."""
    rows = [{"pin": str(n), "name": f"P{n}"} for n in range(1, 8)]
    assert place_added_pins(rows, ["6", "7"]) == rows


def _automatic(count):
    """`count` automatic pins (no side, no place) on a FIXED 10.16 mm square body: its edges hold three rows a side."""
    return [{"pin": str(n), "name": "", "symbol_body": [10.16, 10.16]} for n in range(1, count + 1)]


def test_automatic_pins_of_a_fixed_body_keep_their_point_when_the_rows_cannot_hold_the_added_pins():
    """Three pads added to four automatic pins: seven rows need four a side, the edge holds three (the layout refuses).

    CONTRACT CHANGED (2026-11-20, review of H1, finding 4): the old pins keep
    their point only when the automatic rows refuse; the twin below is left
    to the automatic rows, as before H1.
    """
    rows = _automatic(4)
    before = _points(_layout(_two_column_sides(rows)))
    grown = rows + [{"pin": str(n), "name": ""} for n in (5, 6, 7)]
    with pytest.raises(SymbolError):
        _layout(_two_column_sides(grown))
    after = _points(_layout(_two_column_sides(place_added_pins(grown, ["5", "6", "7"]))))
    assert {number: after[number] for number in before} == before
    assert {"5", "6", "7"} <= set(after)


@pytest.mark.parametrize("count", [1, 2])
def test_old_pins_of_a_fixed_body_keep_their_point_even_when_the_automatic_rows_still_hold(count):
    """One or two pads added, the rows fit three a side: the old pins keep their points all the same.

    CONTRACT CHANGED (2026-11-20, review of H2, finding 3; coordinator
    decision «pins already in the symbol never move when pads are added»):
    the automatic rows re-flowed (pin 3 went to the left column, the other
    old pins shifted to stay centred) because the layout still held; on a
    body of FIXED size the old pins now keep their points and only the new
    pins get a place. The twin below, without a stored body size, keeps
    re-flowing as before.

    CONTRACT CHANGED (2026-11-20, review of H3, finding 2): the old pins'
    points come from the earlier drawing (`previous`, the editor's rows),
    never from the rows without the added pins: without a drawing and with
    the automatic rows holding, those rows ARE what the editor drew, and the
    rows come back unchanged (the twin below).
    """
    rows = _automatic(4)
    before = _points(_layout(_two_column_sides(rows)))
    added = [str(n) for n in range(5, 5 + count)]
    grown = rows + [{"pin": number, "name": ""} for number in added]
    moved = _points(_layout(_two_column_sides(grown)))
    assert any(moved[number] != before[number] for number in before), "the re-flow of finding 3"
    placed = place_added_pins(grown, added, previous=rows)
    layout = _layout(_two_column_sides(placed))
    after = _points(layout)
    assert {number: after[number] for number in before} == before, "no old pin moved"
    for number in added:
        assert _inside_edges(layout, number)
    assert [layout.width, layout.height] == [10.16, 10.16]


@pytest.mark.parametrize("count", [1, 2])
def test_without_an_earlier_drawing_rows_that_hold_are_the_drawing(count):
    """Review of H3, finding 2 (a project of before H1, pads without a pinout row, body fixed): nothing moves.

    The editor drew every pad's pin by the automatic rows, which still hold
    them: those rows are the drawing the user saw. Negative twin of the test
    above, structurally different by the missing earlier drawing only; the
    H1 twin where the rows CANNOT hold keeps the rows-without-the-new-pins
    evidence (`test_automatic_pins_of_a_fixed_body_keep_their_point_when_the_rows_cannot_hold_the_added_pins`).
    """
    grown = _automatic(4) + [{"pin": str(n), "name": ""} for n in range(5, 5 + count)]
    assert place_added_pins(grown, [str(n) for n in range(5, 5 + count)]) == grown
    # A drawing that is no evidence (a body smaller on a side) is no drawing either.
    smaller = [dict(row, symbol_body=[10.16, 5.08]) for row in _automatic(2)]
    assert place_added_pins(grown, [str(n) for n in range(5, 5 + count)], previous=smaller) == grown


def test_an_automatic_body_still_reflows_when_pads_are_added():
    """Negative twin of finding 3 (review of H2): without a stored body size the rows are left to the automatic layout."""
    rows = [{"pin": str(n), "name": ""} for n in range(1, 5)]
    grown = rows + [{"pin": "5", "name": ""}, {"pin": "6", "name": ""}]
    assert place_added_pins(grown, ["5", "6"]) == grown


def _drawn_seven():
    """The four automatic pins plus pads 5-7 as the editor drew them after the pads were added (no name yet)."""
    return place_added_pins(_automatic(4) + [{"pin": str(n), "name": ""} for n in (5, 6, 7)], ["5", "6", "7"])


def _named_seven():
    """The stored pinout once pads 5-7 were named in «Pinout» before «Applica»: rows with a name and no place."""
    return _automatic(4) + [{"pin": str(n), "name": f"N{n}"} for n in (5, 6, 7)]


def test_pins_without_a_place_are_chosen_by_structure_not_by_a_missing_row():
    """Review of H1, finding 1: pads named in «Pinout» before «Applica» have a row and still no place.

    The earlier drawing (`previous`, the editor's rows) tells where each pin
    stood: every pin keeps that point. Without it the named rows are placed
    on free slots all the same: the symbol always pairs with the pads.
    """
    drawn = _drawn_seven()
    shown = _points(_layout(_two_column_sides(drawn)))
    with pytest.raises(SymbolError):
        _layout(_two_column_sides(_named_seven()))
    with_drawing = place_added_pins(_named_seven(), [], previous=drawn, same_pins=[str(n) for n in range(1, 8)])
    assert _points(_layout(_two_column_sides(with_drawing))) == shown, "nothing the user saw moves"
    without = place_added_pins(_named_seven(), [])
    points = _points(_layout(_two_column_sides(without)))
    assert sorted(points, key=int) == [str(n) for n in range(1, 8)], "every pad has its pin all the same"


def test_a_drawing_of_other_pads_or_of_a_smaller_body_is_not_evidence():
    """Negative of the drawing evidence: pins outside `same_pins`, or a drawing on a body smaller on a side, keep nothing from it.

    CONTRACT CHANGED (2026-11-20, review of H2, finding 1): a drawing on a
    body GROWN from the stored one is evidence (the next test); one that is
    smaller on a side, or grown past `ADDED_PIN_GROWTH_LIMIT`, is another
    symbol.
    """
    from kicadgen.generators.symbol import ADDED_PIN_GROWTH_LIMIT
    drawn = _drawn_seven()
    partial = place_added_pins(_named_seven(), [], previous=drawn, same_pins=["1", "2", "3", "4"])
    by_number = {row["pin"]: row for row in drawn}
    for row in partial:
        if row["pin"] in ("1", "2", "3", "4"):
            assert (row["symbol_side"], row["symbol_offset"]) == (by_number[row["pin"]]["symbol_side"],
                                                                  by_number[row["pin"]]["symbol_offset"])
    rows = [dict(row, symbol_body=[15.24, 15.24]) for row in _named_seven()]
    smaller = [dict(row, symbol_body=[15.24, 10.16]) for row in drawn]
    assert place_added_pins(rows, [], previous=smaller) == place_added_pins(rows, [])
    too_wide = [dict(row, symbol_body=[10.16 * ADDED_PIN_GROWTH_LIMIT + 2 * PIN_GRID_MM, 10.16]) for row in drawn]
    assert place_added_pins(_named_seven(), [], previous=too_wide) == place_added_pins(_named_seven(), [])


def test_a_drawing_on_a_body_grown_from_the_stored_one_keeps_every_point_and_its_body():
    """Review of H2, finding 1: the body grew to take the added pads, then the pads were named: nothing moves.

    The editor showed the grown body; the stored rows still carry the
    original one. The earlier drawing is the evidence, with its own body.
    """
    added = [str(n) for n in range(5, 15)]
    drawn = place_added_pins(_automatic(4) + [{"pin": n, "name": ""} for n in added], added)
    shown = _layout(_two_column_sides(drawn))
    assert [shown.width, shown.height] != [10.16, 10.16], "the body grew: the case of finding 1"
    named = _automatic(4) + [{"pin": n, "name": "N" + n} for n in added]
    again = place_added_pins(named, [], previous=drawn, same_pins=[str(n) for n in range(1, 15)])
    layout = _layout(_two_column_sides(again))
    assert _points(layout) == _points(shown)
    assert [layout.width, layout.height] == [shown.width, shown.height]


def _probe2_rows():
    """Six automatic pins filling the left and right edges and six free pins filling the top and bottom of a 10.16 mm body."""
    rows = [{"pin": str(n), "name": "", "symbol_body": [10.16, 10.16], "symbol_side": "left" if n < 4 else "right"}
            for n in range(1, 7)]
    number = 7
    for y, angle, side in ((7.62, 270, "top"), (-7.62, 90, "bottom")):
        for x in (-2.54, 0.0, 2.54):
            rows.append({"pin": str(number), "name": "", "symbol_body": [10.16, 10.16], "symbol_position": [x, y],
                         "symbol_angle": angle, "symbol_side": side})
            number += 1
    return rows


def test_a_full_body_never_moves_the_pins_on_the_edges_it_would_grow():
    """Review of H1, finding 3: a wider body would carry pins 1-6 with the left and right edges; a taller one would swallow the free pins 7-12.

    So the body does not grow, no old pin moves, and the refusal names the
    added pin (finding 5), never pin 1.
    """
    rows = _probe2_rows()
    before = _points(_layout(rows))
    placed = place_added_pins(rows + [{"pin": "13", "name": ""}], ["13"])
    assert all(row["symbol_body"] == [10.16, 10.16] for row in placed if "symbol_body" in row)
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(_two_column_sides(placed))
    assert caught.value.pin == "13" and caught.value.text.values == {"pin": "13"}
    assert _points(_layout([row for row in placed if row["pin"] != "13"])) == before, "no old pin moved"


def test_pins_placed_by_offset_also_block_the_growth_of_their_edges():
    """The same refusal when pins 1-6 stand on the left and right edges by an explicit side and offset."""
    rows = _probe2_rows()
    for row, offset in zip(rows[:6], (2.54, 0.0, -2.54) * 2):
        row["symbol_offset"] = offset
    grown = rows + [{"pin": "13", "name": ""}]
    assert place_added_pins(grown, ["13"]) == grown
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(_two_column_sides(grown))
    assert caught.value.pin == "13"


def test_the_growth_of_a_fixed_body_stops_at_its_declared_bound():
    """`ADDED_PIN_GROWTH_LIMIT` (a declared heuristic): no side more than doubles; past it the rows are refused with the remedy.

    120 pads added to the relay body made it 157.48 mm wide before the bound.
    """
    from kicadgen.generators.symbol import ADDED_PIN_GROWTH_LIMIT
    rows, added = _relay(120)
    placed = place_added_pins(rows, added)
    assert all("symbol_offset" not in row for row in placed if row["pin"] in added), "nothing half-placed"
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(_two_column_sides(placed))
    assert caught.value.pin in added
    widest = None
    for count in range(17, 120):
        rows, added = _relay(count)
        placed = place_added_pins(rows, added)
        if not any("symbol_offset" in row for row in placed if row["pin"] in added):
            break
        widest = _layout(_two_column_sides(placed)).width
    assert widest is not None and RELAY_BODY[0] < widest <= ADDED_PIN_GROWTH_LIMIT * RELAY_BODY[0] + 1e-6


def test_an_automatic_pin_on_a_placed_pin_has_no_room_on_either_body():
    """Review of H1, finding 5: the automatic rows running into a pin with an offset name the automatic pin.

    CONTRACT CHANGED (SY-L3 of the 2026-11-21 review): the same rows on an
    automatic body used to keep a stack refusal, whose remedy («make the
    names equal», or «one visible pin») does not apply to a pin nobody
    placed; they are now refused as a pin without room on both body kinds,
    with a message that claims a fixed size only for a fixed body.
    Negative: two PLACED pins on one point are a stack the user made, still
    judged as a stack on an automatic body.
    """
    from kicadgen.generators.symbol import PinStackError
    rows = [{"pin": "1", "name": "", "symbol_side": "right", "symbol_offset": 0.0},
            {"pin": "2", "name": "", "symbol_side": "right"}]
    with pytest.raises(NoRoomForPinError) as caught:
        _layout([dict(row, symbol_body=[10.16, 10.16]) for row in rows])
    assert caught.value.pin == "2"
    assert "dimensioni fissate" in caught.value.text.template
    with pytest.raises(NoRoomForPinError) as caught:
        _layout(rows)
    assert caught.value.pin == "2"
    assert "dimensioni fissate" not in caught.value.text.template
    stacked = [dict(row, symbol_offset=0.0) for row in rows]
    with pytest.raises(PinStackError) as caught:
        _layout(stacked)
    assert not isinstance(caught.value, NoRoomForPinError)


def _boxed_rows(added_count):
    """A 10.16 mm square body whose 12 edge slots all hold a pin at a FREE position: no slot and no growth is left."""
    rows = []
    number = 1
    for side, (angle, fixed) in {"left": (0, ("x", -7.62)), "right": (180, ("x", 7.62)),
                                 "top": (270, ("y", 7.62)), "bottom": (90, ("y", -7.62))}.items():
        for offset in (-2.54, 0.0, 2.54):
            position = [fixed[1], offset] if fixed[0] == "x" else [offset, fixed[1]]
            rows.append({"pin": str(number), "name": "", "symbol_position": position, "symbol_angle": angle,
                         "symbol_body": [10.16, 10.16]})
            number += 1
    added = [str(number + index) for index in range(added_count)]
    return rows + [{"pin": item, "name": ""} for item in added], added


def test_a_layout_that_cannot_take_the_pins_is_left_as_it_is_and_says_the_remedy():
    rows, added = _boxed_rows(1)
    assert _layout([row for row in rows if row["pin"] not in added]), "the stored symbol is valid"
    assert place_added_pins(rows, added) == rows, "never a half-placed symbol"
    with pytest.raises(SymbolError) as caught:
        _layout(_two_column_sides(rows))
    assert "Ripristina disposizione" in caught.value.text.template
    # CONTRACT CHANGED (2026-11-20): the English fallback names the button by
    # its English label, as the catalog does, not by the Italian one.
    assert "Reset layout" in str(caught.value) and "13" in str(caught.value)


def test_an_explicit_offset_out_of_the_edge_keeps_its_own_message():
    """Negative of the new text: a pin the user placed by offset is not «no room», it is out of its edge."""
    rows = [{"pin": "1", "name": "", "symbol_body": [10.16, 10.16], "symbol_side": "left", "symbol_offset": 7.62}]
    with pytest.raises(SymbolError) as caught:
        _layout(rows)
    assert caught.value.text.template == "Il pin deve restare entro il lato del corpo."


# ── D1 in the window: symbol file, «Aggiorna il file del simbolo», tab marks ─

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from test_footprint_pad_commands import _package, fp, numbers  # noqa: E402,F401
from test_footprint_pad_drag import _show  # noqa: E402

#: Composed-style layout for the four pads of the `fp` fixture: free positions on the top and bottom edges.
FOUR_FIXED = [
    {"pin": "1", "name": "A", "symbol_position": [2.54, 7.62], "symbol_angle": 270},
    {"pin": "2", "name": "B", "symbol_position": [-5.08, 7.62], "symbol_angle": 270},
    {"pin": "3", "name": "C", "symbol_position": [-5.08, -7.62], "symbol_angle": 90},
    {"pin": "4", "name": "D", "symbol_position": [5.08, -7.62], "symbol_angle": 90},
]


@pytest.fixture
def fixed_symbol(fp, monkeypatch):
    """The `fp` window with a symbol of FIXED body whose four pins stand at free positions."""
    window = fp
    window.pinout = [dict(row, symbol_body=list(RELAY_BODY), symbol_pin_length=2.54) for row in FOUR_FIXED]
    window._refresh_symbol_tab(force=True)
    return window


def _add_pads_below(window, count):
    """«Crea serie…» of pad 4 (at (-3, 2) mm) downwards: `count` new pads, applied."""
    spec = {"rows": count + 1, "columns": 1, "pitch_x": 1.27, "pitch_y": 1.27, "scheme": "rows", "start": 5,
            "prefix": ""}
    assert window._create_pad_array(3, spec)
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab()


def _pins_in(path):
    import re
    return re.findall(r'\(number "([^"]*)"', path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("count", [1, 2, 3, 5])
def test_the_symbol_file_gets_a_pin_for_every_added_pad(fixed_symbol, tmp_path, count):
    """Positive (2, 3, 5 pads) and the twin that already worked (1 pad): the file pairs with the pads."""
    window = fixed_symbol
    _add_pads_below(window, count)
    assert len(numbers(window)) == 4 + count
    assert not window.symbol_tab.has_pending_edits()
    target = window._save_applied_electrical_symbol(tmp_path / "Part.kicad_sym")
    assert target is not None, window.symbol_tab.status.text()
    assert sorted(_pins_in(tmp_path / "Part.kicad_sym"), key=int) == [str(n) for n in range(1, 5 + count)]


def _editor_points(window):
    """{pin: (x, y, angle)} of the symbol editor's applied rows, as the file is written."""
    return _points(_layout(window.symbol_tab.rows()))


def _name_in_pinout(window, names):
    """Name pins as the «Pinout» table does: the name of an existing row changes, its other keys stay; a row is added only for a pin without one.

    CONTRACT CHANGED (2026-11-20, review of H2, finding 2): the footprint's
    «Applica» now stores the rows of the added pads with their places, so
    the table edits those rows (`PinoutDialog.edited_pinout` keeps every
    row key) instead of appending a second row per pin, as the tests did.

    CONTRACT CHANGED (2026-11-20, review of H6, finding 4): the helper set
    the pinout, saved and refreshed the editor by itself (a forced refresh
    without `persist`, a save it asserted): not the path a user takes. It
    now drives the real `_show_pinout_dialog` with a table that types the
    names (`fake_pinout_dialog`), so the save, its refusal and the refresh
    that stores the places are the program's own.
    """
    with pytest.MonkeyPatch.context() as patch:
        fake_pinout_dialog(window, patch, names)
        window._show_pinout_dialog()


def fake_pinout_dialog(window, monkeypatch, names):
    """Make `_show_pinout_dialog` open a table that types `names` ({pin: name}) and is accepted.

    The table gets the rows the program gives it (`_pinout_rows_for_dialog`)
    and returns them as `PinoutDialog.edited_pinout` does: every row key
    kept, the name replaced by the one typed, a prefilled row left untouched
    not returned and its flag never returned.
    """
    from PyQt6.QtWidgets import QDialog

    import kicadgen.gui.main_window as main_window
    from kicadgen.gui.pinout_dialog import PREFILLED_KEY

    class Table:
        """Stand-in for `PinoutDialog`: same constructor and answers, the user's typing given as `names`."""

        def __init__(self, rows, _name, _parent, primary_names=False):
            self._rows = [dict(row) for row in rows]
            self._primary = primary_names

        def primary_names(self):
            """«Solo nome principale» as it was."""
            return self._primary

        def edited_pinout(self):
            """The rows with the names typed, as the real table returns them."""
            result = []
            for row in self._rows:
                copy = dict(row)
                prefilled = bool(copy.pop(PREFILLED_KEY, False))
                number = str(copy.get("pin", "")).strip()
                if number in names:
                    copy["name"] = names[number]
                elif prefilled:
                    continue
                result.append(copy)
            return result

    monkeypatch.setattr(main_window, "PinoutDialog", Table)
    monkeypatch.setattr(type(window), "_run_modal", staticmethod(lambda _dialog: QDialog.DialogCode.Accepted))
    monkeypatch.setattr(window.i18n, "retranslate_widgets", lambda _dialog: None)


def test_pads_named_in_the_pinout_table_after_applying_still_get_their_pins(fixed_symbol, tmp_path):
    """Review of H1, finding 1 (the reviewer's probe): three pads added, then named in «Pinout», then the file is written."""
    window = fixed_symbol
    _add_pads_below(window, 3)
    shown = _editor_points(window)
    _name_in_pinout(window, {"5": "X", "6": "Y", "7": "Z"})
    assert window._save_applied_electrical_symbol(tmp_path / "Part.kicad_sym") is not None, \
        window.symbol_tab.status.text()
    assert sorted(_pins_in(tmp_path / "Part.kicad_sym"), key=int) == [str(n) for n in range(1, 8)]
    assert _editor_points(window) == shown, "naming the pads moved none of them"


@pytest.fixture
def automatic_symbol(fp):
    """The `fp` window whose four pins are AUTOMATIC (no place) on a stored 10.16 mm square body."""
    window = fp
    window.pinout = [{"pin": str(n), "name": "", "symbol_body": [10.16, 10.16]} for n in range(1, 5)]
    window._refresh_symbol_tab(force=True)
    return window


def test_automatic_pins_named_after_the_pads_were_added_keep_the_drawing_the_user_saw(automatic_symbol, tmp_path):
    """Finding 1 with old pins that are automatic too: the places stored with the footprint's «Applica» keep the drawing."""
    window = automatic_symbol
    original = _editor_points(window)
    _add_pads_below(window, 3)
    shown = _editor_points(window)
    assert {number: shown[number] for number in original} == original, "the old pins kept their point"
    _name_in_pinout(window, {str(n): f"N{n}" for n in (5, 6, 7)})
    assert _editor_points(window) == shown
    assert window._save_applied_electrical_symbol(tmp_path / "Part.kicad_sym") is not None, \
        window.symbol_tab.status.text()
    assert sorted(_pins_in(tmp_path / "Part.kicad_sym"), key=int) == [str(n) for n in range(1, 8)]


def test_old_pins_keep_their_point_in_the_window_even_when_the_automatic_rows_hold(automatic_symbol):
    """Two pads, six rows fit three a side: the four old pins keep their points, the two new ones get a slot.

    CONTRACT CHANGED (2026-11-20, review of H2, finding 3): no pin had an
    offset of its own and the old pins re-flowed; on a body of FIXED size
    they keep their points (coordinator decision). The twin below, without a
    stored body size, still leaves the rows to the automatic layout.
    """
    window = automatic_symbol
    original = _editor_points(window)
    _add_pads_below(window, 2)
    shown = _editor_points(window)
    assert len(shown) == 6
    assert {number: shown[number] for number in original} == original
    stored = {row["pin"]: row for row in window.pinout}
    assert all(stored[number].get("symbol_offset") is not None for number in ("5", "6")), "placed and stored"


def test_an_automatic_body_is_left_to_the_automatic_rows_in_the_window(fp):
    """Negative twin of finding 3 (review of H2): no stored body, two pads added: nothing gets an offset or is stored."""
    window = fp
    window.pinout = [{"pin": str(n), "name": f"P{n}"} for n in range(1, 5)]
    window._refresh_symbol_tab(force=True)
    _add_pads_below(window, 2)
    assert len(window.symbol_tab.rows()) == 6
    assert all(row.get("symbol_offset") is None and row.get("symbol_position") is None
               for row in window.symbol_tab.rows())
    assert len(window.pinout) == 4, "no row stored for the unnamed pads"


def test_update_symbol_file_says_why_it_wrote_nothing(window, qapp, monkeypatch):
    """A fixed body whose every slot is taken by a free pin: the command shows the refusal and its remedy."""
    from PyQt6.QtWidgets import QMessageBox
    rows, added = _boxed_rows(1)
    pads = [PinSpec(str(n), -6.0 + 2.0 * ((n - 1) % 4), -3.0 + 1.5 * ((n - 1) // 4), 1.2, .6)
            for n in range(1, 13)]
    window = _show(window, qapp, monkeypatch, _package(pads))
    window.pinout = [row for row in rows if row["pin"] not in added]
    window._refresh_symbol_tab(force=True)
    spec = {"rows": 1, "columns": 2, "pitch_x": 2.0, "pitch_y": 1.27, "scheme": "rows", "start": 13, "prefix": ""}
    assert window._create_pad_array(11, spec)
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab()
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: shown.append(args[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: shown.append(args[2]))
    window._update_symbol_file()
    assert len(shown) == 1, "never silent"
    assert "Ripristina disposizione" in shown[0] and "13" in shown[0]


def test_update_symbol_file_logs_what_it_wrote(fixed_symbol, monkeypatch):
    """Negative twin: a symbol that lays out is written, said in the log, and no message box is raised."""
    from PyQt6.QtWidgets import QMessageBox
    window = fixed_symbol
    _add_pads_below(window, 2)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: shown.append(args[2]))
    logged = []
    monkeypatch.setattr(window, "_append_log", lambda text, *a, **k: logged.append(str(text)))
    window._update_symbol_file()
    assert shown == []
    assert any(".kicad_sym" in line for line in logged)


def test_the_symbol_apply_refreshes_the_tab_marks_at_once(fixed_symbol, monkeypatch):
    """«Applica» of the symbol editor reads the files again (no tab switch needed); a working-folder change does not."""
    window = fixed_symbol
    calls = []
    monkeypatch.setattr(window, "_refresh_output_actions", lambda: calls.append(True) or True)
    rows = [dict(row) for row in window.symbol_tab.rows()]
    rows[0]["name"] = "A2"
    window._apply_symbol_pinout(rows)
    assert calls, "the marks follow the file just written"
    calls.clear()
    rows = [dict(row) for row in window.symbol_tab.rows()]
    rows[0]["name"] = "A3"
    window._symbol_apply_folder = window._project_dir()
    try:
        window._apply_symbol_pinout(rows)
    finally:
        window._symbol_apply_folder = None
    assert calls == [], "the window is leaving that project: the switch refreshes"


# ── D3: «Crea serie…» default pitch and refusal ─────────────────────────────

THT = [PinSpec("1", 0.0, 0.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0),
       PinSpec("2", 0.0, 2.54, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0)]


@pytest.fixture
def tht(window, qapp, monkeypatch):
    """Two 1.7 mm THT pads 2.54 mm apart, no declared pitch; toasts recorded."""
    window = _show(window, qapp, monkeypatch, _package(THT))
    window.toasts = []
    monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: window.toasts.append((title, body)))
    return window


def _dialog_spec(window, index):
    """The spec the dialog proposes when opened on pad `index` (its default pitch, nothing typed)."""
    from kicadgen.gui.footprint_pad_dialogs import PadArrayDialog
    dialog = PadArrayDialog(window, window.i18n.text, window.package_geometry.pins[index].number,
                            numbers(window), window._default_array_pitch(index),
                            check=lambda spec: window._pad_array_refusal(index, spec))
    try:
        return dialog.spec()
    finally:
        dialog.deleteLater()


def test_the_default_pitch_clears_a_tht_pad_and_ok_is_accepted(tht):
    window = tht
    step = window._footprint_paste_step()[0]
    assert step < 1.7, "the grid alone is smaller than the pad: the case of D3"
    spec = _dialog_spec(window, 0)
    floor = 1.7 + 0.2
    assert spec["pitch_x"] >= floor and math.isclose(spec["pitch_x"] / step, round(spec["pitch_x"] / step),
                                                     abs_tol=1e-6)
    assert window._pad_array_refusal(0, spec) == ""
    assert window._create_pad_array(0, spec)


@pytest.mark.parametrize("step, expected", [(1.0, (2.0, 1.0)), (0.5, (1.5, 1.0)), (0.1, (1.4, 0.8))])
def test_the_default_pitch_of_a_small_smd_pad_is_the_least_grid_multiple_that_keeps_the_clearance(
        fp, monkeypatch, step, expected):
    """Without a declared pitch: 1.2 x 0.6 mm copper plus the 0.2 mm copy clearance (1.4 x 0.8 mm), up to the grid.

    CONTRACT CHANGED (2026-11-20, review of H1, finding 8): independent
    expectations per grid step instead of the implementation's formula; the
    old name «stays the grid step» was false on X.
    """
    window = fp
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (step, step))
    assert _dialog_spec(window, 3)["pitch_x"] == pytest.approx(expected[0])
    assert _dialog_spec(window, 3)["pitch_y"] == pytest.approx(expected[1])


def _fine_pitch(window, qapp, monkeypatch, declared):
    """Two 0.25 x 0.8 mm SMD pads 0.5 mm apart along X, the document declaring `declared` mm of pitch; 1 mm grid."""
    from kicadgen.core.tolerances import TerminalDimensions
    pads = [PinSpec("1", 0.0, 0.0, 0.25, 0.8), PinSpec("2", 0.5, 0.0, 0.25, 0.8)]
    package = _package(pads, terminal_dimensions=TerminalDimensions(roles={"pitch": {"nom_mm": declared}}))
    window = _show(window, qapp, monkeypatch, package)
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (1.0, 1.0))
    return window


def test_a_declared_fine_pitch_is_kept_when_the_copies_do_not_touch(window, qapp, monkeypatch):
    """Review of H1, finding 2: 0.25 mm pads at a declared 0.5 mm stay 0.25 mm apart: the pitch is kept (it opened at 1 mm)."""
    window = _fine_pitch(window, qapp, monkeypatch, 0.5)
    pitch = window._default_array_pitch(0)
    assert pitch[0] == pytest.approx(0.5)
    spec = {"rows": 1, "columns": 2, "pitch_x": pitch[0], "pitch_y": pitch[1], "scheme": "rows", "start": 3,
            "prefix": ""}
    # A copy of pad 1 at 0.5 mm lands on pad 2: the series runs the other way, which the validation accepts.
    spec["pitch_x"] = -pitch[0]
    assert window._pad_array_refusal(0, spec) == ""


def test_a_declared_pitch_at_which_the_copies_touch_falls_back_to_the_grid(window, qapp, monkeypatch):
    """Negative: a declared 0.2 mm is less than the 0.25 mm copper: the copies would touch, so the fallback (0.45 mm up to the 1 mm grid)."""
    window = _fine_pitch(window, qapp, monkeypatch, 0.2)
    assert window._default_array_pitch(0)[0] == pytest.approx(1.0)


def test_a_declared_pitch_goes_along_the_row_and_the_row_spacing_across(window, qapp, monkeypatch):
    """Review of H1, finding 6: pitch and row spacing are different values; the pads tell the row's axis.

    CONTRACT CHANGED (2026-11-20): the declared pin pitch no longer stands
    for the distance across the rows. The THT pads run along Y here: the
    pitch goes on Y and X takes the fallback (1.7 + 0.2 mm up to the 1 mm
    grid) until a row spacing is declared.
    """
    from kicadgen.core.tolerances import TerminalDimensions
    package = _package(THT, terminal_dimensions=TerminalDimensions(roles={"pitch": {"nom_mm": 2.54}}))
    window = _show(window, qapp, monkeypatch, package)
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (1.0, 1.0))
    window._declared_row_spacing = None
    assert window._default_array_pitch(0) == pytest.approx((2.0, 2.54))
    window._declared_row_spacing = 7.62
    assert window._default_array_pitch(0) == pytest.approx((7.62, 2.54))


def test_pads_along_x_take_the_pitch_on_x(window, qapp, monkeypatch):
    """The twin on the other axis: the same pads along X put the pitch on X and the row spacing on Y."""
    from kicadgen.core.tolerances import TerminalDimensions
    pads = [PinSpec(pin.number, pin.y_mm, pin.x_mm, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0)
            for pin in THT]
    package = _package(pads, terminal_dimensions=TerminalDimensions(roles={"pitch": {"nom_mm": 2.54}}))
    window = _show(window, qapp, monkeypatch, package)
    monkeypatch.setattr(window, "_footprint_paste_step", lambda: (1.0, 1.0))
    window._declared_row_spacing = 7.62
    assert window._default_array_pitch(0) == pytest.approx((2.54, 7.62))


def test_an_overlapping_array_is_refused_with_the_least_pitch(tht):
    """CONTRACT CHANGED (2026-11-20, review of H1, finding 2): the remedy names the refusal's own limit (the copper touching, 1.7 mm) and the proposed pitch with the clearance (1.9 mm), both unrounded."""
    window = tht
    spec = {"rows": 1, "columns": 2, "pitch_x": 1.0, "pitch_y": 1.0, "scheme": "rows", "start": 3, "prefix": ""}
    reason = window._pad_array_refusal(0, spec)
    assert "Aumenta il passo" in reason
    assert "fino a 1.7 mm in X" in reason and "almeno 1.9 mm in X" in reason and "0.2 mm" in reason


def test_the_refusal_threshold_is_the_copper_touching_not_the_clearance(tht):
    """Positive and negative around ONE threshold: 1.69 mm (copper overlapping) is refused, 1.75 mm (apart, under the 1.9 mm proposal) is accepted."""
    window = tht
    spec = {"rows": 1, "columns": 2, "pitch_x": 1.69, "pitch_y": 1.0, "scheme": "rows", "start": 3, "prefix": ""}
    assert "Aumenta il passo" in window._pad_array_refusal(0, spec)
    spec["pitch_x"] = 1.75
    assert window._pad_array_refusal(0, spec) == ""


def test_a_refusal_that_is_not_an_overlap_keeps_its_own_text(fp):
    """Negative: taken numbers are refused for their own reason, without the pitch remedy."""
    window = fp
    spec = {"rows": 1, "columns": 2, "pitch_x": 5.0, "pitch_y": 5.0, "scheme": "rows", "start": 2, "prefix": ""}
    reason = window._pad_array_refusal(3, spec)
    assert reason and "Aumenta il passo" not in reason


# ── D4: step names of a pin stack; the exact comparison in words ────────────

def test_a_stack_and_its_separation_are_named_as_such(qapp):
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    try:
        tab.set_data("Part", [{"pin": "1", "name": "GND", "electrical_type": "power_in"},
                              {"pin": "2", "name": "GND", "electrical_type": "power_in"},
                              {"pin": "3", "name": "OUT"}], "L:Part", ["1", "2", "3"])
        assert tab.stack_pins(["1", "2"])
        assert tab.undo_step_name() == ("impila pin {pins}", {"pins": "1, 2"})
        assert tab.unstack_pins("1")
        assert tab.undo_step_name() == ("separa pin {pins}", {"pins": "1, 2"})
        tab.undo()
        assert tab.redo_step_name() == ("separa pin {pins}", {"pins": "1, 2"})
    finally:
        tab.deleteLater()


def _three_stack(tab):
    """A tab with pins 1-3 (GND) stacked and pin 4 (OUT) beside them; returns the draft rows after the stack."""
    tab.set_data("Part", [{"pin": str(n), "name": "GND", "electrical_type": "power_in"} for n in (1, 2, 3)]
                 + [{"pin": "4", "name": "OUT"}], "L:Part", ["1", "2", "3", "4"])
    assert tab.stack_pins(["1", "2", "3"])
    return tab.draft_rows()


def _dragged_out(tab, rows, number):
    """Copies of `rows` with pin `number` moved to the first free grid point below the stack."""
    import copy
    after = copy.deepcopy(rows)
    taken = set(tab._step_placements(rows).values())
    row = next(item for item in after if item["pin"] == number)
    x, y = row["symbol_position"]
    step = 1
    while any(point[:2] == (x, round(y - step * PIN_GRID_MM, 4)) for point in taken):
        step += 1
    row["symbol_position"] = [x, round(y - step * PIN_GRID_MM, 4)]
    return after


def test_one_pin_dragged_out_of_a_stack_of_three_is_the_only_one_named(qapp):
    """Review of H1, finding 7: the step names the pin that left the stack, not the two that stay stacked."""
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    try:
        before = _three_stack(tab)
        # Pin 3 is a hidden member: pins 1 (visible) and 2 stay a legal stack.
        assert tab._stack_step_name(before, _dragged_out(tab, before, "3")) == ("separa pin {pins}", {"pins": "3"})
    finally:
        tab.deleteLater()


def test_a_step_that_drops_a_layout_key_of_another_pin_is_not_a_stack(qapp):
    """Negative of finding 7: the same drag plus pin 4 losing a layout key (its point unchanged, as «Ripristina disposizione» drops them) is no stack step."""
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    try:
        before = _three_stack(tab)
        for row in before:
            if row["pin"] == "4":
                row["symbol_pin_length"] = 2.54
        after = _dragged_out(tab, before, "3")
        assert tab._stack_step_name(before, after) == ("separa pin {pins}", {"pins": "3"}), "the key kept: a stack step"
        for row in after:
            if row["pin"] == "4":
                del row["symbol_pin_length"]
        assert tab._step_placements(after)["4"] == tab._step_placements(before)["4"], "pin 4 did not move"
        assert tab._stack_step_name(before, after) is None
    finally:
        tab.deleteLater()


def test_a_step_that_moves_another_pin_too_is_not_called_a_stack(qapp):
    """Negative: a rename has nothing to do with stacks and keeps its own name."""
    from kicadgen.gui.symbol_tab import SymbolTab
    tab = SymbolTab()
    try:
        tab.set_data("Part", [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}], "L:Part", ["1", "2"])
        rows = tab.draft_rows()
        rows[0]["name"] = "A2"
        before, after = tab.rows(), rows
        assert tab._stack_step_name(before, after) is None
    finally:
        tab.deleteLater()


def test_the_exact_library_comparison_is_said_in_words_and_a_declared_tolerance_in_mm(monkeypatch):
    """The default tolerance (one KiCad internal unit) reads «at the resolution of the KiCad files»; a declared one in mm."""
    from kicadgen.services import component_check, library_compare

    from types import SimpleNamespace

    class _Comparison:
        """The part of `FootprintComparison` the OK row reads."""
        identical = True
        # CONTRACT CHANGED (review of 2026-11-21, E-R1): the OK row reads each
        # compared pad's number and its (generated, reference) fabrication
        # properties, as `library_compare.PadDelta` carries them; bare pad
        # numbers no longer stand for the pads.
        pads = (SimpleNamespace(number="1", fabrication=((), ())),
                SimpleNamespace(number="2", fabrication=((), ())))

        def __init__(self, tolerance):
            self.tolerance_mm = tolerance
    monkeypatch.setattr(library_compare, "resolve_reference_footprint",
                        lambda *a, **k: library_compare.ReferenceResolution(__file__))
    # CONTRACT CHANGED (review of 2026-11-21, RK3-F4): the row counts a pad number across ALL
    # the pads of the generated footprint to decide whether a label needs its position, so the
    # stubbed footprint records carry the `pads` a `FootprintRecord` has.
    monkeypatch.setattr(library_compare, "read_footprint_text", lambda text: SimpleNamespace(pads=()))
    monkeypatch.setattr(library_compare, "read_footprint_file", lambda path: SimpleNamespace(pads=()))
    monkeypatch.setattr(library_compare, "compare_footprints", lambda mine, theirs, tolerance: _Comparison(tolerance))
    exact = component_check.library_comparison_checks("(footprint)", "Lib:Name")
    assert "risoluzione dei file KiCad" in exact[0].detail and "0.000001" not in exact[0].detail
    declared = component_check.library_comparison_checks("(footprint)", "Lib:Name", tolerance_mm=0.01)
    assert "0.01 mm" in declared[0].detail and "risoluzione" not in declared[0].detail
