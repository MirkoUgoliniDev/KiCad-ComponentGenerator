"""@brief Pin graphic style of the electrical symbol: model, writer, persistence, editor, canvas, checks.

The style (KiCad's `line`, `inverted`, `clock`...) is a DECLARED attribute of
a pin. Each rule has a positive case and a negative twin that differ for a
structural reason:

- writer: default pins give the file written before the style existed; a
  styled pin changes its own shape token and nothing else;
- model: a style of KiCad's list is kept, one outside it is refused, and a
  pin NAME that looks «active low» never sets a style;
- persistence: the style lives in the rows like the pin length (no key for
  the default) and survives the recovery draft and a JSON round trip;
- editor: the dialog's combo commits the style as one undo step, an
  unchanged combo commits nothing, an unknown style is refused untouched;
- canvas: the marks are KiCad's (measured on `kicad-cli sym export svg` of
  KiCad 10, 2026-11-18), the bubble shortens the line, and only the pin
  whose style changed is drawn again;
- checks: a non-`line` shape neither adds a KLC finding nor hides one.
"""

from __future__ import annotations

import hashlib
import json
import re

import pytest
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QGraphicsEllipseItem, QGraphicsLineItem,
                             QGraphicsPathItem)

import kicadgen.generators.symbol as sym
from kicadgen.generators.symbol import (PIN_GRAPHIC_STYLE_KEY, PIN_GRAPHIC_STYLES, PIN_STYLE_MARK_MM, SymbolError,
                                        SymbolPin, layout_symbol, normalize_pins, pin_style_marks,
                                        serialize_symbol, symbol_inputs)
from kicadgen.gui.symbol_tab import SCENE_UNITS_PER_MM, SymbolTab, _STYLE_LABELS
from kicadgen.services.klc_checks import check_symbol_text
from kicadgen.services.symbol_draft import load_draft, save_draft

#: The nine tokens of the KiCad 9/10 symbol format, written out so a typo in
#: the production tuple cannot pass by comparing the tuple with itself.
KICAD_TOKENS = ('line', 'inverted', 'clock', 'inverted_clock', 'input_low', 'clock_low', 'output_low',
                'edge_clock_high', 'non_logic')


def _pins(**first):
    """Four pins, one per side of the body; `first` are extra fields of pin 1."""
    return [SymbolPin('1', 'A', 'input', 'left', **first), SymbolPin('2', 'B', 'output', 'right'),
            SymbolPin('3', 'C', 'passive', 'top'), SymbolPin('4', 'D', 'power_in', 'bottom')]


# ── model ────────────────────────────────────────────────────────────────────

def test_the_styles_are_kicads_tokens_and_the_default_is_line():
    assert PIN_GRAPHIC_STYLES == KICAD_TOKENS
    assert SymbolPin('1', 'A').graphic_style == 'line'
    assert sym.DEFAULT_PIN_GRAPHIC_STYLE == 'line'


@pytest.mark.parametrize('style', KICAD_TOKENS)
def test_a_known_style_is_kept_by_the_validation(style):
    assert normalize_pins(_pins(graphic_style=style))[0].graphic_style == style


def test_no_declared_style_is_the_plain_line():
    """A row without the key, or a pin built with None, is a `line` pin."""
    assert normalize_pins(_pins(graphic_style=None))[0].graphic_style == 'line'
    pins, _body = symbol_inputs([{'pin': '1', 'name': 'A'}])
    assert normalize_pins(pins)[0].graphic_style == 'line'


@pytest.mark.parametrize('style', ['bubble', 'Inverted', '', 'line ', 7, True])
def test_an_unknown_style_is_refused_with_the_pin_named(style):
    """Negative twin: not in KiCad's list (also by case or spacing) is an error, never a silent `line`."""
    with pytest.raises(SymbolError) as caught:
        normalize_pins(_pins(graphic_style=style))
    assert 'Pin 1' in str(caught.value) and 'graphic style' in str(caught.value)
    assert '{number}' in caught.value.text.template and '{style}' in caught.value.text.template
    with pytest.raises(ValueError):
        layout_symbol(_pins(graphic_style=style))


@pytest.mark.parametrize('name', ['nRESET', '/CS', '~{OE}', 'CLK', 'RESET_N'])
def test_a_pin_name_never_sets_the_style(name):
    """The style is declared, not read from the name: every such pin is written `line`."""
    pins, _body = symbol_inputs([{'pin': '1', 'name': name, 'electrical_type': 'input'}])
    assert normalize_pins(pins)[0].graphic_style == 'line'
    assert '(pin input line (at' in serialize_symbol('X', pins)


# ── writer ───────────────────────────────────────────────────────────────────

def _without_header_versions(text):
    """The library text with the format and generator versions of its header blanked.

    The two versions (`SYMBOL_FORMAT_VERSION`, `SYMBOL_GENERATOR_VERSION`)
    follow KiCad releases and say nothing about pins: a bump of either must
    not turn the pin identity below red.
    """
    text, formats = re.subn(r'\(version \d+\)', '(version N)', text, count=1)
    text, generators = re.subn(r'\(generator_version "[^"]*"\)', '(generator_version "N")', text, count=1)
    assert (formats, generators) == (1, 1), 'the header carries both versions'
    return text


def test_default_pins_write_the_file_written_before_the_style_existed():
    """Byte identity apart from the header versions: the digest is of the writer of commit 841e03f (no style field)."""
    pins = [SymbolPin('1', 'A', 'input', 'left'), SymbolPin('2', 'B (ALT1, ALT2)', 'output', 'right'),
            SymbolPin('3', 'C', 'passive', 'top', length=5.08, hidden=True),
            SymbolPin('A1', 'D', 'power_in', 'bottom', text_size=1.0, alternates=('X', 'Y'))]
    text = serialize_symbol('Part', pins, footprint='Lib:Part')
    digest = hashlib.sha256(_without_header_versions(text).encode('utf-8')).hexdigest()
    assert digest == DEFAULT_OUTPUT_SHA256
    explicit = [SymbolPin(p.number, p.name, p.electrical_type, p.side, length=p.length, hidden=p.hidden,
                          text_size=p.text_size, alternates=p.alternates, graphic_style='line') for p in pins]
    assert serialize_symbol('Part', explicit, footprint='Lib:Part') == text


def test_a_header_version_bump_leaves_the_pin_identity_alone_and_a_pin_change_does_not(monkeypatch):
    """The digest follows the pins, not the header: a bumped version keeps it, a styled pin breaks it."""
    pins = _pins()
    before = _without_header_versions(serialize_symbol('Part', pins))
    monkeypatch.setattr(sym, 'SYMBOL_FORMAT_VERSION', sym.SYMBOL_FORMAT_VERSION + 1)
    monkeypatch.setattr(sym, 'SYMBOL_GENERATOR_VERSION', sym.SYMBOL_GENERATOR_VERSION + '.9')
    assert _without_header_versions(serialize_symbol('Part', pins)) == before
    # Negative twin: what the digest is there to catch still changes it.
    assert _without_header_versions(serialize_symbol('Part', _pins(graphic_style='inverted'))) != before


#: SHA-256 of the text above, header versions blanked
#: (`_without_header_versions`), as written by `serialize_symbol` at commit
#: 841e03f, before the pin graphic style existed. Computed 2026-11-18 from
#: the output whose whole-file digest (2e6a6622...795d36e, taken from
#: `git show 841e03f:kicadgen/generators/symbol.py`) was verified first.
DEFAULT_OUTPUT_SHA256 = 'f2424957b4f38ed2ba5024a4ffb5debac05273f9d2bbe46aa97825ec1f007056'


@pytest.mark.parametrize('style', [s for s in KICAD_TOKENS if s != 'line'])
def test_a_styled_pin_changes_its_own_shape_token_and_nothing_else(style):
    plain = serialize_symbol('Part', _pins(alternates=('ALT',)))
    styled = serialize_symbol('Part', _pins(alternates=('ALT',), graphic_style=style))
    assert f'(pin input {style} (at ' in styled
    assert f'(alternate "ALT" input {style})' in styled
    # The three other pins keep `line`; putting `line` back gives the plain file.
    assert len(re.findall(r'\(pin \w+ line \(at ', styled)) == 3
    assert styled.replace(f'input {style}', 'input line') == plain


def test_the_written_style_is_read_back_by_the_library_reader():
    from kicadgen.generators.symbol_glyphs import parse_sexpr
    text = serialize_symbol('Part', _pins(graphic_style='inverted_clock'))

    def pin_forms(node):
        if isinstance(node, list):
            if node and node[0] == 'pin':
                yield node
            for item in node:
                yield from pin_forms(item)
    shapes = {next(i for i in form if isinstance(i, list) and i[0] == 'number')[1]: form[2]
              for form in pin_forms(parse_sexpr(text))}
    assert {str(k): v for k, v in shapes.items()} == {'1': 'inverted_clock', '2': 'line', '3': 'line', '4': 'line'}


# ── persistence ──────────────────────────────────────────────────────────────

def test_the_row_key_carries_the_style_through_json_and_the_recovery_draft(tmp_path):
    baseline = [{'pin': '1', 'name': 'A'}, {'pin': '2', 'name': 'B'}]
    rows = [{'pin': '1', 'name': 'A', PIN_GRAPHIC_STYLE_KEY: 'output_low'}, {'pin': '2', 'name': 'B'}]
    assert PIN_GRAPHIC_STYLE_KEY == 'symbol_pin_style'
    reloaded = json.loads(json.dumps(rows))
    pins, _body = symbol_inputs(reloaded)
    assert [p.graphic_style for p in normalize_pins(pins)] == ['output_low', 'line']
    path = tmp_path / '.symbol-draft.json'
    assert save_draft(path, baseline, rows)
    assert load_draft(path, baseline) == rows
    # Negative twin: a draft that differs from the baseline by nothing is no draft.
    assert save_draft(path, baseline, baseline) and load_draft(path, baseline) is None


def test_a_stored_unknown_style_makes_the_symbol_invalid_instead_of_a_line():
    pins, body = symbol_inputs([{'pin': '1', 'name': 'A', PIN_GRAPHIC_STYLE_KEY: 'dot'}])
    with pytest.raises(SymbolError):
        layout_symbol(pins, body)


# ── marks: KiCad's geometry ──────────────────────────────────────────────────

def _same(mark, expected):
    """A mark equals the expected one, a polyline also when walked the other way."""
    def close(a, b):
        return all(abs(u - v) < 1e-9 for u, v in zip(a, b))
    if mark[0] != expected[0]:
        return False
    if mark[0] == 'circle':
        return close(mark[1], expected[1]) and abs(mark[2] - expected[2]) < 1e-9
    points, wanted = list(mark[1]), list(expected[1])
    return len(points) == len(wanted) and (all(close(a, b) for a, b in zip(points, wanted))
                                            or all(close(a, b) for a, b in zip(points, reversed(wanted))))


#: (style, inner end, outward) -> (line shortening, marks) as KiCad 10 plots
#: them: coordinates read from `kicad-cli sym export svg` of a 10.16 mm body
#: with 2.54 mm pins (2026-11-18), y turned up. The low-level flags are the
#: structural case: they stand UP on both horizontal pins and LEFT on both
#: vertical ones, so a mark mirrored with the pin would fail here.
KICAD_MARKS = [
    ('line', (-5.08, 0), (-1, 0), 0.0, []),
    ('inverted', (-5.08, 0), (-1, 0), 1.27, [('circle', (-5.715, 0), 0.635)]),
    ('inverted', (0, 5.08), (0, 1), 1.27, [('circle', (0, 5.715), 0.635)]),
    ('clock', (5.08, 0), (1, 0), 0.0, [('polyline', ((5.08, -0.635), (3.81, 0), (5.08, 0.635)))]),
    ('clock', (0, -5.08), (0, -1), 0.0, [('polyline', ((0.635, -5.08), (0, -3.81), (-0.635, -5.08)))]),
    ('inverted_clock', (-5.08, 0), (-1, 0), 1.27,
     [('circle', (-5.715, 0), 0.635), ('polyline', ((-5.08, -0.635), (-3.81, 0), (-5.08, 0.635)))]),
    ('input_low', (-5.08, 0), (-1, 0), 0.0, [('polyline', ((-6.35, 0), (-6.35, 1.27), (-5.08, 0)))]),
    ('input_low', (5.08, 0), (1, 0), 0.0, [('polyline', ((6.35, 0), (6.35, 1.27), (5.08, 0)))]),
    ('input_low', (0, 5.08), (0, 1), 0.0, [('polyline', ((0, 6.35), (-1.27, 6.35), (0, 5.08)))]),
    ('input_low', (0, -5.08), (0, -1), 0.0, [('polyline', ((0, -6.35), (-1.27, -6.35), (0, -5.08)))]),
    ('clock_low', (-5.08, 0), (-1, 0), 0.0,
     [('polyline', ((-5.08, -0.635), (-3.81, 0), (-5.08, 0.635))),
      ('polyline', ((-6.35, 0), (-6.35, 1.27), (-5.08, 0)))]),
    ('output_low', (-5.08, 0), (-1, 0), 0.0, [('polyline', ((-5.08, 1.27), (-6.35, 0)))]),
    ('output_low', (5.08, 0), (1, 0), 0.0, [('polyline', ((5.08, 1.27), (6.35, 0)))]),
    ('output_low', (0, 5.08), (0, 1), 0.0, [('polyline', ((-1.27, 5.08), (0, 6.35)))]),
    ('output_low', (0, -5.08), (0, -1), 0.0, [('polyline', ((-1.27, -5.08), (0, -6.35)))]),
    ('edge_clock_high', (-5.08, 0), (-1, 0), 1.27,
     [('polyline', ((-5.08, -0.635), (-6.35, 0), (-5.08, 0.635)))]),
    ('edge_clock_high', (0, 5.08), (0, 1), 1.27, [('polyline', ((0.635, 5.08), (0, 6.35), (-0.635, 5.08)))]),
    ('non_logic', (-5.08, 0), (-1, 0), 0.0,
     [('polyline', ((-4.445, 0.635), (-5.715, -0.635))), ('polyline', ((-4.445, -0.635), (-5.715, 0.635)))]),
    ('non_logic', (0, 5.08), (0, 1), 0.0,
     [('polyline', ((0.635, 4.445), (-0.635, 5.715))), ('polyline', ((-0.635, 4.445), (0.635, 5.715)))]),
]


@pytest.mark.parametrize('style,inner,outward,shortening,expected', KICAD_MARKS)
def test_the_marks_are_the_ones_kicad_plots(style, inner, outward, shortening, expected):
    got_shortening, marks = pin_style_marks(style, inner, outward)
    assert got_shortening == pytest.approx(shortening)
    assert len(marks) == len(expected)
    for wanted in expected:
        assert any(_same(mark, wanted) for mark in marks), f'{style}: missing {wanted} in {marks}'


def test_the_mark_size_is_kicads_pin_symbol_size_and_unknown_styles_have_no_marks():
    assert PIN_STYLE_MARK_MM == 0.635
    with pytest.raises(ValueError):
        pin_style_marks('bubble', (0, 0), (1, 0))


# ── editor and canvas ────────────────────────────────────────────────────────

def _tab(count=4):
    """A symbol tab holding `count` pins named A, B, C..."""
    tab = SymbolTab()
    tab.resize(1200, 800)
    tab.set_data('Board', [{'pin': str(i), 'name': chr(64 + i)} for i in range(1, count + 1)],
                 pad_ids=[str(i) for i in range(1, count + 1)])
    return tab


def _row(tab, number='1'):
    return next(r for r in tab.draft_rows() if r['pin'] == number)


def _pin_parts(tab, number):
    """(visible line, style marks) of a drawn pin, read from the items the tab built under its root."""
    root = tab._pin_items[number][1]
    children = root.childItems()
    marks = [item for item in children if item.data(1) == 'pin_style_mark']
    # The first line is the visible one; the second is the wide transparent grab line.
    line = next(item for item in children if isinstance(item, QGraphicsLineItem))
    return line, marks


def test_the_default_style_is_not_stored_and_another_one_is(qapp):
    tab = _tab()
    try:
        assert tab.set_pin_properties('1', graphic_style='inverted')
        assert _row(tab)[PIN_GRAPHIC_STYLE_KEY] == 'inverted'
        assert tab._symbol.pins[0].pin.graphic_style == 'inverted'
        assert tab.set_pin_properties('1', graphic_style='line')
        assert PIN_GRAPHIC_STYLE_KEY not in _row(tab), 'the default is not stored, like the default length'
    finally:
        tab.deleteLater()


def test_an_unknown_style_is_refused_and_the_draft_untouched(qapp):
    tab = _tab()
    try:
        before, steps = tab.draft_rows(), tab._history_index
        assert not tab.edit_pin('1', graphic_style='bubble')
        assert tab.draft_rows() == before and tab._history_index == steps
        assert tab._symbol is not None, 'the symbol stays valid'
    finally:
        tab.deleteLater()


def test_the_same_style_commits_nothing(qapp):
    """Negative twin of the edit: the current value is no change, the layout stays automatic."""
    tab = _tab()
    try:
        before, steps = tab.draft_rows(), tab._history_index
        assert tab.edit_pin('1', graphic_style='line')
        assert tab.draft_rows() == before and tab._history_index == steps and not tab.has_pending_edits()
    finally:
        tab.deleteLater()


def _run_pin_dialog(tab, monkeypatch, script):
    """Open the pin dialog of pin 1 and let `script(dialog)` drive it."""
    tab._select_pins({'1'}, '1')
    monkeypatch.setattr(QDialog, 'exec', script)
    tab._edit_selected_pin()


def _ok(dialog):
    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()


def test_the_dialog_offers_every_style_with_a_label_and_commits_one_undo_step(qapp, monkeypatch):
    tab = _tab()
    try:
        before, steps = tab.draft_rows(), tab._history_index
        seen = {}

        def script(dialog):
            combo = dialog.findChild(QComboBox, 'pin_graphic_style')
            seen['styles'] = [combo.itemData(i) for i in range(combo.count())]
            seen['labels'] = [combo.itemText(i) for i in range(combo.count())]
            seen['shown'] = combo.currentData()
            combo.setCurrentIndex(combo.findData('clock_low'))
            _ok(dialog)

        _run_pin_dialog(tab, monkeypatch, script)
        assert tuple(seen['styles']) == KICAD_TOKENS and seen['shown'] == 'line'
        assert set(_STYLE_LABELS) == set(KICAD_TOKENS)
        assert all(seen['labels']) and len(set(seen['labels'])) == len(KICAD_TOKENS), 'one readable label each'
        assert _row(tab)[PIN_GRAPHIC_STYLE_KEY] == 'clock_low'
        assert tab._history_index == steps + 1, 'one edit, one undo step'
        tab.undo()
        assert tab.draft_rows() == before
        tab.redo()
        assert _row(tab)[PIN_GRAPHIC_STYLE_KEY] == 'clock_low'
    finally:
        tab.deleteLater()


def test_the_dialog_shows_the_stored_style_and_ok_without_changes_commits_nothing(qapp, monkeypatch):
    tab = _tab()
    try:
        assert tab.edit_pin('1', graphic_style='inverted')
        before, steps = tab.draft_rows(), tab._history_index
        seen = {}

        def script(dialog):
            seen['shown'] = dialog.findChild(QComboBox, 'pin_graphic_style').currentData()
            _ok(dialog)

        _run_pin_dialog(tab, monkeypatch, script)
        assert seen['shown'] == 'inverted'
        assert tab.draft_rows() == before and tab._history_index == steps
    finally:
        tab.deleteLater()


def test_the_bubble_is_drawn_on_the_body_and_shortens_the_line(qapp):
    tab = _tab()
    try:
        scale = SCENE_UNITS_PER_MM
        placed = tab._symbol.pins[0]
        assert placed.angle == 0, 'precondition: pin 1 is a left pin pointing right'
        plain_line, plain_marks = _pin_parts(tab, '1')
        inner_x = (placed.x + tab._symbol.pin_length) * scale
        assert plain_marks == [] and plain_line.line().x2() == pytest.approx(inner_x)
        assert tab.edit_pin('1', graphic_style='inverted')
        placed = tab._symbol.pins[0]
        inner_x = (placed.x + tab._symbol.pin_length) * scale
        line, marks = _pin_parts(tab, '1')
        assert len(marks) == 1 and isinstance(marks[0], QGraphicsEllipseItem)
        rect = marks[0].rect()
        # The bubble touches the body edge and is two mark sizes wide.
        assert rect.right() == pytest.approx(inner_x) and rect.width() == pytest.approx(2 * 0.635 * scale)
        assert rect.center().y() == pytest.approx(-placed.y * scale)
        # The visible line stops where the bubble starts; the connection end is unmoved.
        assert line.line().x2() == pytest.approx(inner_x - 2 * 0.635 * scale)
        assert line.line().x1() == pytest.approx(placed.x * scale)
    finally:
        tab.deleteLater()


def test_the_clock_wedge_points_inside_the_body_and_keeps_the_whole_line(qapp):
    """Negative twin of the bubble: a mark inside the body takes nothing from the line."""
    tab = _tab()
    try:
        scale = SCENE_UNITS_PER_MM
        assert tab.edit_pin('1', graphic_style='clock')
        placed = tab._symbol.pins[0]
        inner_x = (placed.x + tab._symbol.pin_length) * scale
        line, marks = _pin_parts(tab, '1')
        assert len(marks) == 1 and isinstance(marks[0], QGraphicsPathItem)
        bounds = marks[0].path().boundingRect()
        assert bounds.left() == pytest.approx(inner_x) and bounds.right() == pytest.approx(inner_x + 1.27 * scale)
        assert bounds.height() == pytest.approx(1.27 * scale)
        assert line.line().x2() == pytest.approx(inner_x)
    finally:
        tab.deleteLater()


#: Unit vector from a pin's connection point towards the body for each KiCad
#: pin angle, symbol coordinates (y up); written out, not computed, so the
#: expectation below shares nothing with the drawing code.
PIN_DIRECTION = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}

#: (final pin angle, how the pin gets there): typed in the pin dialog's way
#: (`edit_pin`), or turned by the R key's command (`rotate_pin`) AFTER the
#: style was set, which is the redraw of an already styled pin.
ORIENTATIONS = [(0, 'edit'), (90, 'edit'), (180, 'edit'), (270, 'edit'),
                (90, 'rotate'), (180, 'rotate'), (270, 'rotate')]


def _styled_pin_at(tab, style, angle, how):
    """Give pin 1 `style` and bring it to `angle`; return (inner end in scene units, direction, scale)."""
    if how == 'rotate':
        assert tab.edit_pin('1', graphic_style=style)
        assert tab.rotate_pin('1', angle)
    else:
        assert tab.edit_pin('1', angle=angle)
        assert tab.edit_pin('1', graphic_style=style)
    placed = tab._symbol.pins[0]
    assert placed.pin.number == '1' and placed.angle == angle, 'precondition: the pin points the wanted way'
    dx, dy = PIN_DIRECTION[angle]
    length = tab._symbol.pin_length
    scale = SCENE_UNITS_PER_MM
    # The scene's y grows downwards: the symbol's y is negated.
    inner = ((placed.x + dx * length) * scale, -(placed.y + dy * length) * scale)
    return inner, (dx, -dy), scale


@pytest.mark.parametrize('angle,how', ORIENTATIONS)
def test_the_bubble_stands_outside_the_body_whichever_way_the_pin_points(qapp, angle, how):
    """The bubble sits between the body end and the connection point, and the line stops at it."""
    tab = _tab()
    try:
        (ix, iy), (dx, dy), scale = _styled_pin_at(tab, 'inverted', angle, how)
        line, marks = _pin_parts(tab, '1')
        assert len(marks) == 1 and isinstance(marks[0], QGraphicsEllipseItem)
        centre = marks[0].rect().center()
        # One mark size back from the body end, towards the connection point.
        assert centre.x() == pytest.approx(ix - dx * 0.635 * scale)
        assert centre.y() == pytest.approx(iy - dy * 0.635 * scale)
        assert marks[0].rect().width() == pytest.approx(1.27 * scale)
        # The visible line ends two mark sizes short of the body.
        assert line.line().x2() == pytest.approx(ix - dx * 1.27 * scale)
        assert line.line().y2() == pytest.approx(iy - dy * 1.27 * scale)
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('angle,how', ORIENTATIONS)
def test_the_low_level_flag_stands_up_or_left_whichever_way_the_pin_points(qapp, angle, how):
    """Negative twin of a mirrored mark: the flag is on the screen's top (horizontal pin) or left
    (vertical pin) for BOTH pins of each axis, while its foot follows the pin outwards."""
    tab = _tab()
    try:
        (ix, iy), (dx, dy), scale = _styled_pin_at(tab, 'input_low', angle, how)
        line, marks = _pin_parts(tab, '1')
        assert len(marks) == 1 and isinstance(marks[0], QGraphicsPathItem)
        bounds = marks[0].path().boundingRect()
        size = 1.27 * scale
        # Outwards: from the body end to two mark sizes towards the connection point.
        out_x, out_y = ix - dx * size, iy - dy * size
        if dy == 0:
            assert (bounds.left(), bounds.right()) == pytest.approx((min(ix, out_x), max(ix, out_x)))
            # Up on the screen is the smaller scene y.
            assert (bounds.top(), bounds.bottom()) == pytest.approx((iy - size, iy))
        else:
            assert (bounds.top(), bounds.bottom()) == pytest.approx((min(iy, out_y), max(iy, out_y)))
            assert (bounds.left(), bounds.right()) == pytest.approx((ix - size, ix))
        # A flag takes nothing from the line.
        assert (line.line().x2(), line.line().y2()) == pytest.approx((ix, iy))
    finally:
        tab.deleteLater()


# ── dialog labels in the interface language ──────────────────────────────────

@pytest.mark.parametrize('language', ['it', 'en', 'fr'])
def test_the_style_combo_and_its_caption_follow_the_interface_language(qapp, monkeypatch, tmp_path, language):
    """English and French show the catalogue's translations; Italian shows the source labels unchanged."""
    from PyQt6.QtWidgets import QLabel
    from kicadgen.services.analysis_profiles import ProfileStore
    from kicadgen.services.i18n import DEFAULT_TRANSLATIONS, I18n
    i18n = I18n(ProfileStore(tmp_path / 'profiles.sqlite3'), language)
    tab = SymbolTab(tx=i18n.text)
    try:
        tab.resize(1200, 800)
        tab.set_data('Board', [{'pin': '1', 'name': 'A'}, {'pin': '2', 'name': 'B'}], pad_ids=['1', '2'])
        seen = {}

        def script(dialog):
            combo = dialog.findChild(QComboBox, 'pin_graphic_style')
            seen['labels'] = [combo.itemText(i) for i in range(combo.count())]
            seen['captions'] = [label.text() for label in dialog.findChildren(QLabel)]
            dialog.reject()

        _run_pin_dialog(tab, monkeypatch, script)
        italian = [_STYLE_LABELS[style] for style in KICAD_TOKENS]
        expected = [DEFAULT_TRANSLATIONS['ui:' + label][language] for label in italian]
        assert seen['labels'] == expected
        assert DEFAULT_TRANSLATIONS['ui:Stile grafico'][language] in seen['captions']
        if language == 'it':
            assert seen['labels'] == italian and 'Stile grafico' in seen['captions']
        else:
            # A real translation: most labels differ from the Italian source
            # («Clock» is the same word in every language).
            assert sum(a != b for a, b in zip(seen['labels'], italian)) >= 7
            assert 'Stile grafico' not in seen['captions']
    finally:
        tab.deleteLater()


def test_only_the_pin_whose_style_changed_is_drawn_again(qapp):
    """The picture key holds the style: pin 1 is rebuilt, the others keep their items."""
    tab = _tab()
    try:
        # A first edit turns the automatic layout into a free one; measure from there.
        assert tab.edit_pin('1', graphic_style='inverted')
        roots = {number: entry[1] for number, entry in tab._pin_items.items()}
        assert tab.edit_pin('1', graphic_style='non_logic')
        after = {number: entry[1] for number, entry in tab._pin_items.items()}
        assert after['1'] is not roots['1'], 'the styled pin has a new picture'
        assert all(after[n] is roots[n] for n in ('2', '3', '4')), 'the other pins are kept'
        _line, marks = _pin_parts(tab, '1')
        assert len(marks) == 2, 'the cross replaced the bubble'
    finally:
        tab.deleteLater()


# ── KLC checks ───────────────────────────────────────────────────────────────

def _codes(text):
    return sorted(finding.code for finding in check_symbol_text(text))


@pytest.mark.parametrize('style', [s for s in KICAD_TOKENS if s != 'line'])
def test_a_styled_pin_adds_no_klc_finding(style):
    assert _codes(serialize_symbol('Part', _pins(graphic_style=style))) == _codes(serialize_symbol('Part', _pins()))


@pytest.mark.parametrize('style', ['inverted', 'non_logic'])
def test_a_styled_pin_does_not_hide_a_real_finding(style):
    """Negative twin: a defect of a styled pin (texts not 1.27 mm) is still reported."""
    plain = _codes(serialize_symbol('Part', _pins(text_size=1.0)))
    styled = _codes(serialize_symbol('Part', _pins(text_size=1.0, graphic_style=style)))
    assert 'pin_text_size' in plain
    assert styled == plain
