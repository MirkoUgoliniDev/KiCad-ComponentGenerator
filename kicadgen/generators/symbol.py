"""@brief Electrical symbols: one shared millimetre layout for preview and KiCad export.

Pin IDs are footprint pad IDs, never renumbered. Electrical types must be reviewed
by the user; a GPIO name alone is not evidence of an electrical configuration.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass, replace
import math
import os
import re
from pathlib import Path
import tempfile
import unicodedata
from typing import Iterable

from kicadgen.core import kicad_text as _kicad_text
from kicadgen.core.kicad_text import (  # noqa: F401 (re-exported, see kicad_text_width)
    KICAD_ADVANCE_FALLBACK_UNITS as _KICAD_ADVANCE_FALLBACK_UNITS,
    KICAD_ADVANCE_GROUPS as _KICAD_ADVANCE_GROUPS,
    KICAD_ADVANCE_UNITS as _KICAD_ADVANCE_UNITS,
    KICAD_CENTRE_TO_BOTTOM as _KICAD_CENTRE_TO_BOTTOM,
    SCHEMATIC_DEFAULT_PEN_MM,
    kicad_corner_from_centre,
    kicad_text_margin,
)
from kicadgen.core.output_names import kicad_unsafe_characters
from kicadgen.core.sexpr import format_number, quote
from kicadgen.fsutil import replace_file

ELECTRICAL_TYPES = (
    'input', 'output', 'bidirectional', 'tri_state', 'passive', 'free',
    'unspecified', 'power_in', 'power_out', 'open_collector', 'open_emitter',
    'no_connect',
)
#: Pin graphic styles of the KiCad symbol format, as the tokens written after
#: the electrical type in `(pin <type> <style> ...)`. The first one is the
#: plain line every pin has unless the user declares another. Tokens
#: confirmed against KiCad 10: every one is accepted by `kicad-cli sym export
#: svg`, and its bundled libraries use all but `edge_clock_high` (2026-11-18).
PIN_GRAPHIC_STYLES = (
    'line', 'inverted', 'clock', 'inverted_clock', 'input_low', 'clock_low',
    'output_low', 'edge_clock_high', 'non_logic',
)
#: The style of a pin that declares none.
DEFAULT_PIN_GRAPHIC_STYLE = PIN_GRAPHIC_STYLES[0]
#: Row key carrying a pin's graphic style; absent for the default line, like
#: `symbol_pin_length` and `symbol_pin_hidden` for their defaults.
PIN_GRAPHIC_STYLE_KEY = 'symbol_pin_style'
#: Row key carrying the DECLARED supply rail of a power pin: one of
#: `PIN_RAILS`, absent when nobody declared it. The electrical type says a pin
#: is a supply (`power_in`, `power_out`), never which rail it is, and the pin
#: name is not evidence (project rule: no rule keyed on names), so
#: «Disponi per funzione» (arrange by function) reads the polarity here only.
PIN_RAIL_KEY = 'symbol_pin_rail'
#: The rails a power pin may declare: the positive supply (drawn at the top,
#: KLC S4.2), the ground and the negative supply (both at the bottom).
PIN_RAILS = ('positive', 'ground', 'negative')
#: Electrical types the rail is meaningful for.
POWER_PIN_TYPES = ('power_in', 'power_out')
#: Row keys that are DECLARED attributes of one pin, not layout: what the pin
#: is drawn like wherever it stands. They survive whatever replaces the
#: layout (the composed relay symbol, «Ripristina disposizione» (restore the
#: layout), a new analysis with the same pins) and a row carrying only these
#: is not a hand-made layout. The graphic style, the hidden flag (a pin kept
#: out of the schematic), the size of the pin's own texts and the declared
#: supply rail (`PIN_RAIL_KEY`) say nothing
#: about where the pin is. `symbol_pin_length` is NOT here: the length sets
#: where the connection point falls on the 2.54 mm grid and the composed
#: relay takes it from its glyph terminals, so it belongs to the layout.
#: Row key (written on every row, like `symbol_body`) carrying the user's own
#: fields of the symbol, in the order they are written: a list of
#: {"name": str, "value": str, "visible": bool}. Absent or [] for none; a
#: symbol without fields writes the file it wrote before the key existed,
#: byte for byte (`serialize_symbol`, `symbol_fields`).
SYMBOL_FIELDS_KEY = 'symbol_fields'
#: Row keys of DECLARED data of the whole symbol, not layout: the same value
#: on every row. They ride with `SYMBOL_PIN_ATTRIBUTE_KEYS` below so that
#: every path that keeps the declared attributes of a pin while it drops or
#: replaces the layout (a new analysis, the composed relay, «Ripristina
#: disposizione») keeps them too; a row that lost the key (a pin added by a
#: new analysis) does not cancel it (`symbol_fields` reads the rows that
#: carry it).
SYMBOL_SHARED_DECLARED_KEYS = frozenset({SYMBOL_FIELDS_KEY})
# CONTRACT CHANGED 2026-11-19: the user fields of the symbol
# (`SYMBOL_FIELDS_KEY`) joined the declared keys; before, every `symbol_*`
# key outside the four per-pin attributes was layout, and a new analysis
# would have dropped the fields the user typed.
SYMBOL_PIN_ATTRIBUTE_KEYS = frozenset({PIN_GRAPHIC_STYLE_KEY, 'symbol_pin_hidden', 'symbol_pin_text_size',
                                       PIN_RAIL_KEY}) | SYMBOL_SHARED_DECLARED_KEYS
#: Row key (True, or absent) saying that the pin's `symbol_pin_hidden` flag
#: exists ONLY because the pin was put under the visible pin of a stack
#: («Impila i pin selezionati», stack the selected pins): the pin was
#: visible before. It is the provenance of the hidden flag, so that taking
#: the stack apart shows exactly the pins the stack had hidden and leaves
#: hidden the ones the user had hidden on purpose. It is LAYOUT, deliberately
#: not one of `SYMBOL_PIN_ATTRIBUTE_KEYS`: it means something only while the
#: pin shares its connection point, and whatever drops or replaces the layout
#: must pass the rows through `rows_without_orphan_stack_flags`, which clears
#: it together with the hidden flag it explains (a pin hidden only because it
#: was stacked never ends up alone and invisible).
PIN_STACK_HIDDEN_KEY = 'symbol_pin_stack_hidden'
#: Row key (True, or absent) saying the opposite of `PIN_STACK_HIDDEN_KEY`:
#: the pin is VISIBLE only because it stands for a stack, while the user had
#: hidden it before («Pin nascosto», hidden pin). A stack needs exactly one
#: visible pin, so when every pin to stack, or every pin left in a stack, was
#: hidden on purpose one of them is shown and marked with this key; taking
#: the stack apart hides it again (`rows_without_orphan_stack_flags`). Layout
#: like `PIN_STACK_HIDDEN_KEY`, and settled by the same function.
PIN_STACK_SHOWN_KEY = 'symbol_pin_stack_shown'
#: Electrical types written `passive` on the HIDDEN pins of a stack whose
#: visible pin has that type (KLC S4.3). Confirmed on the libraries bundled
#: with KiCad 10 (2026-11-18, every coincident pin group of every library):
#: 3886 stacks are a visible `power_in` over hidden `passive`, 198 a visible
#: `power_out` over hidden `passive`, 54 a visible `output` over hidden
#: `passive`; the other types repeat the visible pin's type. Several outputs
#: or power outputs on one net are an ERC conflict, a passive pin is not.
PIN_STACK_PASSIVE_TYPES = ('power_in', 'power_out', 'output')
TEXT_SIZE = 1.27
PIN_NAME_OFFSET = 0.508
PIN_GRID_MM = 2.54
#: Symbol library file format written by `serialize_symbol`: the version
#: KiCad 10 writes itself (see its bundled `Relay.kicad_sym`). Older KiCad
#: releases cannot read it; KiCad 8/9 would need 20231120 or 20241209.
SYMBOL_FORMAT_VERSION = 20251024
#: `generator_version` written beside `(generator "kicadgen")`. It is this
#: program's file revision, not a KiCad release. «10.0» is ambiguous: it
#: marked files with symbol text angles in degrees (`0389777`..`bc01ca2`)
#: and, in `af3a92a`, in KiCad's tenths; «10.0.1» marks tenths only. Readers
#: apply the value fallback only to the «10.0» header
#: (`symbol_glyphs.text_angle_from_file`), so this must never go back to «10.0».
SYMBOL_GENERATOR_VERSION = '10.0.1'
#: Characters a symbol name must not contain, besides control characters:
#: `:` separates the library nickname in «Library:Name»; KiCad 10 refuses to
#: load a library whose symbol name holds `"`, `\\`, `<` or `>` (verified
#: with `kicad-cli sym upgrade`, 2026-10-13). `/` is accepted by KiCad for
#: symbols and is therefore allowed. Shared with `klc_checks` so the export
#: and the check refuse the same names.
SYMBOL_NAME_ILLEGAL_CHARACTERS = ':"\\<>'


class LocalizedText:
    """@brief A message kept as an Italian catalogue template plus its values.

    @param template Italian template, looked up as `ui:<template>` in the
        translation catalogue (`kicadgen.services.i18n`).
    @param english English rendering used by `str()`: logs and tests read it.
    @param values Named placeholder values; a value may itself be a
        `LocalizedText` (a field label), rendered in the same language.
    """

    def __init__(self, template: str, english: str, **values) -> None:
        """@brief Keep the Italian template, its English rendering and the placeholder values.

        @param template Italian catalogue template (`ui:<template>` key).
        @param english English rendering with the same placeholders.
        @param values Named placeholder values, possibly `LocalizedText`.
        """
        self.template = template
        self.english = english
        self.values = values

    def __str__(self) -> str:
        """@brief The English text, for logs and exception messages."""
        return self.english.format(**{key: str(value) for key, value in self.values.items()})

    def localized(self, translate=None) -> str:
        """@brief The message in the interface language.

        @param translate Lookup `template -> unformatted text` of the GUI
            (e.g. `SymbolTab.tx`); None uses `services.messages.tx`, which
            falls back to the Italian template outside the GUI.
        @return The formatted message; never raises for a broken translation
            (the Italian template is formatted instead).
        """
        values = {key: value.localized(translate) if isinstance(value, LocalizedText) else value
                  for key, value in self.values.items()}
        if translate is None:
            from ..services.messages import tx
            return tx(self.template, **values)
        try:
            candidates = (str(translate(self.template)), self.template)
        except Exception:  # noqa: BLE001 - a broken catalogue must not hide the error
            candidates = (self.template,)
        for candidate in candidates:
            try:
                return candidate.format(**values)
            except (KeyError, IndexError, ValueError, AttributeError, TypeError):
                continue
        return self.template


class SymbolError(ValueError):
    """@brief A symbol validation error that the interface can show in its own language.

    @param text The message: Italian catalogue template, English rendering
        and values (`LocalizedText`). `str(exc)` is the English text, for logs.
    @note A ValueError subclass: every caller that already catches
        ValueError keeps working; a GUI calls `localized(self.tx)`.
    """

    def __init__(self, text: LocalizedText) -> None:
        """@brief Wrap the localized message; `str(self)` is its English text.

        @param text The message as a `LocalizedText`.
        """
        self.text = text
        super().__init__(str(text))

    def localized(self, translate=None) -> str:
        """@brief The message in the interface language, see `LocalizedText.localized`.

        @param translate Optional translation callable; None uses the
            catalogue of the current interface language.
        @return The localized message text.
        """
        return self.text.localized(translate)


class PinStackError(SymbolError):
    """@brief The refusal of pins that share a connection point without being a legal stack (KLC S4.3).

    @param text The message, as for `SymbolError`.
    @param problem The failed condition, a code of `pin_stack_problem`
        (`names`, `visible`, `types`, `no_connect`, `direction`).
    @param pins The numbers of the pins at the shared point.
    @note A type of its own so that a caller can tell this refusal from
        every other layout error without reading its (translated) text.
    """

    def __init__(self, text: LocalizedText, problem: str, pins: tuple) -> None:
        """@brief Wrap the message with the failed condition and the pins concerned.

        @param text The message as a `LocalizedText`.
        @param problem Code of `pin_stack_problem`.
        @param pins Pin numbers at the shared connection point.
        """
        super().__init__(text)
        self.problem = problem
        self.pins = tuple(pins)


class NoRoomForPinError(SymbolError):
    """@brief The refusal of a pin the automatic rows cannot place: past the edge of a body of FIXED size, or on a placed pin.

    The second cause: an automatic pin that falls on the slot or the
    connection point of a pin placed by hand. On a fixed body always; on an
    automatic body only when the two do not form a legal stack (different
    lengths, or a coincidence `pin_stack_problem` refuses), since a legal
    stack is drawn (SY-L3 of 2026-11-21, R3-L2 of its review).

    @param text The message, as for `SymbolError` (it names the remedy,
        «Ripristina disposizione», restore the layout).
    @param pin The number of the pin that has no room.
    @note A type of its own so that `place_added_pins` can tell whether the
        refusal of the rows it gives up on names one of the pins it could
        not place, without reading the (translated) text.
    """

    def __init__(self, text: LocalizedText, pin: str) -> None:
        """@brief Wrap the message with the pin that has no room.

        @param text The message as a `LocalizedText`.
        @param pin Number of the pin past the body edge.
        """
        super().__init__(text)
        self.pin = str(pin)


def _message(template: str, english: str, /, **values) -> LocalizedText:
    """A translatable message: Italian catalogue template, English text, values.

    Every template given here needs a four-language entry `ui:<template>`
    in the catalogue (checked by tests/test_symbol_review_fixes.py).
    """
    return LocalizedText(template, english, **values)


#: Field labels are messages too, rendered inside the error that names them.
_label = _message


@dataclass(frozen=True)
class SymbolPin:
    """@brief Store a pin identity, electrical role and optional editor placement.

    @note `length` (mm, None = the layout's 2.54) must be a multiple of
        PIN_LENGTH_STEP_MM so the inner end of a grid-placed pin stays on a
        50 mil grid; `hidden` writes `(hide yes)`; `text_size` (mm, None =
        1.27) is the font size of the pin name and number; `alternates`
        are the pin's other functions, written as KiCad
        `(alternate "NAME" <type> <style>)` forms with the pin's own type
        and graphic style (see `split_pin_name` and `symbol_inputs`);
        `graphic_style` is one of PIN_GRAPHIC_STYLES (None = the plain
        line), a DECLARED attribute: it is never derived from the pin name.
    """
    number: str
    name: str
    electrical_type: str = 'passive'
    side: str = 'left'
    offset: float | None = None
    position: tuple[float, float] | None = None
    angle: int | None = None
    length: float | None = None
    hidden: bool = False
    text_size: float | None = None
    alternates: tuple[str, ...] = ()
    graphic_style: str | None = DEFAULT_PIN_GRAPHIC_STYLE


def pin_graphic_style_of(pin: SymbolPin) -> str:
    """@brief The graphic style of a pin: its own or the plain line.

    @param pin The symbol pin.
    @return One of PIN_GRAPHIC_STYLES when the pin is valid; a pin that
        declares none (None) gives DEFAULT_PIN_GRAPHIC_STYLE. An unknown
        value is returned as it is: `normalize_pins` is what refuses it.
    """
    return DEFAULT_PIN_GRAPHIC_STYLE if pin.graphic_style is None else pin.graphic_style


#: Size of the pin style marks, mm: KiCad's pin symbol size (25 mil), the
#: radius of the inversion bubble and half the height of the clock wedge.
#: Measured on `kicad-cli sym export svg` of KiCad 10 (2026-11-18): the marks
#: keep this size whatever the pin length and the pin text size are (tried
#: with 1.27 mm and 2.54 mm texts), so it is a constant, not a ratio.
PIN_STYLE_MARK_MM = 0.635


def pin_style_marks(style: str, inner: tuple[float, float], outward: tuple[int, int],
                    size: float = PIN_STYLE_MARK_MM):
    """@brief The marks KiCad draws for a pin graphic style, and how much of the pin line they replace.

    @param style One of PIN_GRAPHIC_STYLES.
    @param inner (x, y) of the pin end on the symbol body, mm, symbol
        coordinates (y up).
    @param outward Unit vector from `inner` towards the connection point,
        one of (1, 0), (-1, 0), (0, 1), (0, -1), symbol coordinates (y up).
    @param size Mark size, mm (PIN_STYLE_MARK_MM).
    @return (shortening, marks): `shortening` is the length in mm the pin
        line loses at its inner end (the bubble and the outside wedge stand
        in its place; 0 for the other styles); `marks` is a tuple of
        `('circle', (cx, cy), radius)` and `('polyline', ((x, y), ...))`
        items in mm, symbol coordinates (y up), empty for `line`.
    @throws ValueError For a style outside PIN_GRAPHIC_STYLES.
    @note Geometry measured on KiCad 10's own plot of each style on the four
        pin orientations (`kicad-cli sym export svg`, 2026-11-18), with
        s = `size`: the bubble is a circle of radius s touching the body,
        the line starting 2 s out; the clock wedge has its base (2 s wide)
        on the body edge and its tip 2 s INSIDE the body; `edge_clock_high`
        (KiCad's «falling edge clock») is the same wedge pointing OUTSIDE,
        the line starting at its tip; the low-level flag of an input is a
        triangle from the body to 2 s out and 2 s to the side, the flag of
        an output the single slanted stroke; `non_logic` is a cross of half
        diagonal s on the body end. The side of the flags does not follow
        the pin direction: it is up on a horizontal pin and left on a
        vertical one, as KiCad draws them.
    """
    if style not in PIN_GRAPHIC_STYLES:
        raise ValueError(f'unknown pin graphic style: {style!r}')
    x, y = float(inner[0]), float(inner[1])
    dx, dy = outward
    # Perpendicular to the pin, for the base of the wedges (symmetric).
    px, py = -dy, dx
    # Where the line starts again after a bubble or an outside wedge, and
    # the outer corner of the low-level flags.
    out = (x + 2 * size * dx, y + 2 * size * dy)
    # The side the low-level flags stand on: up for a horizontal pin, left
    # for a vertical one, whatever way the pin points.
    sx, sy = (0.0, 2 * size) if dy == 0 else (-2 * size, 0.0)
    base = ((x + size * px, y + size * py), (x - size * px, y - size * py))
    shortening = 0.0
    marks = []
    if style in ('inverted', 'inverted_clock'):
        marks.append(('circle', (x + size * dx, y + size * dy), size))
        shortening = 2 * size
    if style == 'edge_clock_high':
        marks.append(('polyline', (base[0], out, base[1])))
        shortening = 2 * size
    if style in ('clock', 'inverted_clock', 'clock_low'):
        marks.append(('polyline', (base[0], (x - 2 * size * dx, y - 2 * size * dy), base[1])))
    if style in ('input_low', 'clock_low'):
        marks.append(('polyline', (out, (out[0] + sx, out[1] + sy), (x, y))))
    if style == 'output_low':
        marks.append(('polyline', ((x + sx, y + sy), out)))
    if style == 'non_logic':
        marks.append(('polyline', ((x - size, y - size), (x + size, y + size))))
        marks.append(('polyline', ((x - size, y + size), (x + size, y - size))))
    return shortening, tuple(marks)


#: Step of a custom pin length (50 mil) and its allowed range, mm.
PIN_LENGTH_STEP_MM = 1.27
PIN_LENGTH_MAX_MM = 12.7
#: Allowed font size of a pin text, mm (KLC: 1.27).
PIN_TEXT_SIZE_RANGE_MM = (0.5, 5.08)


def _pin_length_accepted(length) -> bool:
    """Whether `length` is a custom pin length the layout accepts: a real number (not a bool, not text), multiple of `PIN_LENGTH_STEP_MM` up to `PIN_LENGTH_MAX_MM`.

    @param length The declared length, mm (any value read from a row).
    @return True when `normalize_pins` keeps it, False when it refuses it.
    @note The ONE acceptance test of a pin length (RL2-L3 of the 2026-11-21
        review): `normalize_pins` refuses what it rejects, and
        `_row_pin_length` falls back to the default for it, so the free-slot
        search never judges a slot with a length the layout would not draw.
    """
    return not isinstance(length, bool) and isinstance(length, (int, float)) and math.isfinite(length) \
        and PIN_LENGTH_STEP_MM - 1e-7 <= length <= PIN_LENGTH_MAX_MM + 1e-7 \
        and math.isclose(length / PIN_LENGTH_STEP_MM, round(length / PIN_LENGTH_STEP_MM), abs_tol=1e-7)


def pin_length_of(pin: SymbolPin, default: float = PIN_GRID_MM) -> float:
    """@brief The length of a pin in mm: its own or the layout default.

    @param pin The symbol pin.
    @param default Length used when the pin declares none, mm.
    @return The pin length as a float, mm.
    """
    return float(pin.length) if pin.length is not None else float(default)


def pin_text_size_of(pin: SymbolPin) -> float:
    """@brief The font size of a pin's texts in mm: its own or TEXT_SIZE.

    @param pin The symbol pin.
    @return The text size as a float, mm.
    """
    return float(pin.text_size) if pin.text_size is not None else TEXT_SIZE


def pin_rail_of(row) -> str | None:
    """@brief The supply rail a pin row declares.

    @param row One project pin row (a dict).
    @return One of PIN_RAILS, or None when the row declares none or holds a
        value outside the list (stored data of another version: read as
        «not declared», never guessed).
    """
    rail = row.get(PIN_RAIL_KEY) if isinstance(row, dict) else None
    return rail if isinstance(rail, str) and rail in PIN_RAILS else None


@dataclass(frozen=True)
class PositionedPin:
    """@brief Pair a symbol pin with its resolved terminal coordinates and angle."""
    pin: SymbolPin
    x: float
    y: float
    angle: int


def pin_stack_problem(members, *, require_visible: bool = True) -> str | None:
    """@brief Why pins sharing one connection point are NOT a legal pin stack (KLC S4.3).

    @param members The pins at one position, each as (name, electrical type,
        hidden, angle, length); an angle or a length given as None is not
        compared (a reader that does not know it).
    @param require_visible True (the generator): exactly one pin is visible.
        False (the checker of a file): none visible is tolerated, as before
        the type rule existed and as some bundled KiCad symbols are drawn.
    @return None for a legal stack, else the first failed condition:
        `names` (different pin names), `visible` (more than one visible, or
        none when one is required), `types` (different electrical types
        beyond what KLC allows), `no_connect` (not-connected pins are never
        stacked) or `direction` (different angle or length: the pins do not
        coincide).
    @note The equality of the names is KLC's DEFINITION of a stack (pins of
        one net drawn as one), not a rule that reads meaning from a name.
        Types: every hidden pin has the visible pin's type, or is `passive`
        under a visible pin of `PIN_STACK_PASSIVE_TYPES`, the form of the
        libraries bundled with KiCad 10 (see that constant).
    """
    members = list(members)
    if len({name for name, *_rest in members}) > 1:
        return 'names'
    shown = [kind for _name, kind, hidden, *_rest in members if not hidden]
    concealed = [kind for _name, kind, hidden, *_rest in members if hidden]
    if len(shown) > 1 or (require_visible and not shown):
        return 'visible'
    if shown:
        leading = shown[0]
    else:
        # No visible pin (tolerated reader mode): the hidden pins agree with
        # the one type among them that is not the passive stand-in.
        others = {kind for kind in concealed if kind != 'passive'}
        if len(others) > 1:
            return 'types'
        leading = next(iter(others), 'passive')
    for kind in concealed:
        if kind != leading and not (kind == 'passive' and leading in PIN_STACK_PASSIVE_TYPES):
            return 'types'
    if any(kind == 'no_connect' for _name, kind, *_rest in members):
        return 'no_connect'
    for index in (3, 4):
        known = {round(float(member[index]), 4) for member in members if member[index] is not None}
        if len(known) > 1:
            return 'direction'
    return None


#: The refusal of an illegal coincidence of pins, by `pin_stack_problem` code:
#: (Italian catalogue template, English text). Every remedy named is enabled
#: whatever the state: undo and the pin table work on an invalid symbol too,
#: and so does «Ripristina disposizione» (restore the layout).
_STACK_REFUSALS = {
    'names': ('Pin {pins} nella stessa posizione con nomi diversi: una pila di pin ha un solo nome (KLC S4.3). '
              'Rendi uguali i nomi nella tabella dei pin oppure annulla la modifica.',
              'Pins {pins} at the same position with different names: a pin stack has one name (KLC S4.3). '
              'Make the names equal in the pin table or undo the edit.'),
    'visible': ('Pin {pins} nella stessa posizione: in una pila di pin esattamente uno è visibile (KLC S4.3). '
                'Annulla la modifica oppure usa «Ripristina disposizione».',
                'Pins {pins} at the same position: in a pin stack exactly one pin is visible (KLC S4.3). '
                'Undo the edit or use «Ripristina disposizione» (restore the layout).'),
    'types': ('Pin {pins} nella stessa posizione con tipi elettrici diversi: i pin di una pila hanno lo stesso '
              'tipo (KLC S4.3). Rendi uguali i tipi nella tabella dei pin oppure annulla la modifica.',
              'Pins {pins} at the same position with different electrical types: the pins of a stack have '
              'the same type (KLC S4.3). Make the types equal in the pin table or undo the edit.'),
    'no_connect': ('Pin {pins} nella stessa posizione: i pin non connessi non si impilano (KLC S4.3). '
                   'Annulla la modifica oppure usa «Ripristina disposizione».',
                   'Pins {pins} at the same position: not-connected pins are never stacked (KLC S4.3). '
                   'Undo the edit or use «Ripristina disposizione» (restore the layout).'),
    'direction': ('Pin {pins} nella stessa posizione con orientamento o lunghezza diversi: i pin di una pila '
                  'coincidono. Annulla la modifica oppure usa «Ripristina disposizione».',
                  'Pins {pins} at the same position with different angle or length: the pins of a stack '
                  'coincide. Undo the edit or use «Ripristina disposizione» (restore the layout).'),
}


def pin_stacks(positioned) -> list[tuple['PositionedPin', ...]]:
    """@brief The groups of two or more pins that share one connection point, in pin order.

    @param positioned Positioned pins (`SymbolLayout.pins`).
    @return A list of tuples of `PositionedPin`, one per shared position, in
        the order of their first pin; pins alone at their position are left
        out. On a layout `layout_symbol` returned every group is a legal
        stack (`pin_stack_problem`).
    """
    groups: dict = {}
    for placed in positioned:
        groups.setdefault((placed.x, placed.y), []).append(placed)
    return [tuple(group) for group in groups.values() if len(group) > 1]


def stack_written_types(positioned) -> dict:
    """@brief The electrical type each pin gets in the FILE, where a stack follows KLC S4.3.

    @param positioned Positioned pins of a valid layout (`SymbolLayout.pins`).
    @return {pin number: electrical type}: the pin's declared type, except
        the hidden pins of a stack whose visible pin has one of
        `PIN_STACK_PASSIVE_TYPES`, written `passive`.
    @note The rows and the pin table keep the DECLARED type of every pin:
        only the written file differs, so separating the stack later needs
        no memory of what the types were.
    """
    written = {placed.pin.number: placed.pin.electrical_type for placed in positioned}
    for group in pin_stacks(positioned):
        shown = [placed.pin.electrical_type for placed in group if not placed.pin.hidden]
        if len(shown) == 1 and shown[0] in PIN_STACK_PASSIVE_TYPES:
            for placed in group:
                if placed.pin.hidden:
                    written[placed.pin.number] = 'passive'
    return written


@dataclass(frozen=True)
class SymbolMetadata:
    """@brief Library metadata of a symbol, the KiCad properties beside Reference/Value.

    @param reference Designator prefix (letters only: U, K, J, RV...), as the
        KiCad Library Conventions require for the Reference property.
    @param description One-line description (property "Description").
    @param keywords Space-separated keywords (property "ki_keywords").
    @param datasheet URL or path of the datasheet (property "Datasheet").
    @param fp_filters Space-separated footprint filter patterns, `*` and `?`
        wildcards (property "ki_fp_filters").
    @note Validation happens in `serialize_symbol`: every field is checked
        there so a GUI can build the record freely and get one error.
    """
    reference: str = 'U'
    description: str = ''
    keywords: str = ''
    datasheet: str = ''
    fp_filters: str = ''


@dataclass(frozen=True)
class SymbolLayout:
    """@brief Describe the shared body and pin geometry used for preview and export."""
    width: float
    height: float
    pin_length: float
    pin_spacing: float
    pins: tuple[PositionedPin, ...]


def _text(value: str, field: LocalizedText, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise SymbolError(_message('{field}: atteso un testo.', '{field}: expected text', field=field))
    if any(unicodedata.category(c) in ('Cc', 'Cs') for c in value):
        raise SymbolError(_message('{field}: caratteri di controllo non ammessi.',
                          '{field}: control characters are not allowed', field=field))
    value = value.strip()
    if required and not value:
        raise SymbolError(_message('{field}: non può essere vuoto.', '{field}: must not be empty', field=field))
    return value


def _reference_prefix(value: str) -> str:
    """Validate a designator prefix: KLC S6.1, letters only, no digits or spaces."""
    value = _text(value, _label('Designatore', 'Reference'), required=True)
    if not value.isalpha():
        raise SymbolError(_message('Designatore: solo lettere (per esempio U, K, J, RV).',
                          'Reference: use letters only (e.g. U, K, J, RV)'))
    return value


def _single_line(value: str, field: LocalizedText) -> str:
    """Validate a property KiCad shows on one line; `_text` already rejects control characters."""
    return _text(value, field)


def _datasheet(value: str) -> str:
    """Validate a datasheet reference: empty, or a URL/path on one line.

    Blanks are accepted: KiCad stores a path here and Windows paths carry
    them (review, 2026-10-10: refusing them left the symbol file stale
    while the footprint took the value); `_text` rejects control characters.
    """
    return _text(value, _label('Datasheet', 'Datasheet'))


#: The character KiCad substitutes for every space of a pin name when it
#: loads a symbol (`SCH_PIN::SetName`): a name written with spaces does not
#: survive the round trip, so the writer applies the same substitution.
PIN_NAME_SPACE_SUBSTITUTE = '_'


def normalize_pin_name(name: str) -> str:
    """@brief Apply to a pin name the rewriting KiCad applies when it loads the symbol.

    KiCad replaces each space of a pin name with an underscore on load, so
    a name saved as «A 5» is shown as «A_5». Writing the substituted name
    keeps the file equal to what KiCad will keep (review 2026-10-27, G2).

    @param name The pin name, already free of control characters.
    @return The name with every space replaced by `PIN_NAME_SPACE_SUBSTITUTE`.
    """
    return name.replace(' ', PIN_NAME_SPACE_SUBSTITUTE)


#: Process-wide choice (user, 2026-11-13, «Solo nome principale»): True
#: writes only the primary name of a pinout entry «PRIMARY (ALT1, ALT2)» as
#: the pin name and its listed functions as KiCad alternates; False writes
#: the full text as before. It is a user preference of the whole program,
#: like the interface language, so it lives here and not in each call:
#: every reader of project rows (symbol editor, export, component check,
#: symbol edits) lays out and writes the same names. The GUI sets it from
#: the saved preference with `set_primary_pin_names`; default ON.
_PRIMARY_PIN_NAMES = {'enabled': True}


def primary_pin_names_enabled() -> bool:
    """@brief Whether pinout names are split into a primary name and KiCad alternates.

    @return The current process-wide choice, True by default.
    """
    return bool(_PRIMARY_PIN_NAMES['enabled'])


def set_primary_pin_names(enabled: bool) -> None:
    """@brief Set the process-wide choice read by `symbol_inputs` (see `_PRIMARY_PIN_NAMES`).

    @param enabled True to write the primary name plus alternates, False to
        write the full pinout text as the pin name.
    """
    _PRIMARY_PIN_NAMES['enabled'] = bool(enabled)


#: Shape of one item of a «PRIMARY (f1, f2)» list that `split_pin_name`
#: accepts as a signal name: a letter first, then letters, digits and
#: «_ + - .», no spaces (ADC1_3, TOUCH4, U0TXD, D+, SPI.CLK). Part of a
#: declared heuristic, see `split_pin_name`.
_ALTERNATE_ITEM = re.compile(r'[A-Za-z][A-Za-z0-9_+\-.]*')
#: Separators of the items inside the one parenthesised group of a pin name
#: (`split_pin_name`): the comma and the slash.
_ALTERNATE_SEPARATORS = re.compile(r'[,/]')
#: Words that read as STATES of one signal, not as other functions
#: («EN (ON/OFF)», «MODE (HIGH/LOW)»): a group made only of them stays in the
#: name. HEURISTIC (audit M1/L4, 2026-11-13): common level and state
#: words, no part or brand names; see `split_pin_name`. «EN» and «DIS» are
#: NOT here (audit L4, 2026-11-14): they are signal names as well (an
#: enable pin), so «RST (EN)» lists a function exactly like «EN (RST)».
_STATE_WORDS = frozenset({"ON", "OFF", "HIGH", "LOW", "HI", "LO", "H", "L", "YES", "NO",
                          "TRUE", "FALSE", "OPEN", "CLOSED", "NC"})


def _same_pin_name(first: str, second: str) -> bool:
    """True when two names are the same pin name once written as KiCad shows it (blanks collapsed, spaces as «_»)."""
    return normalize_pin_name(' '.join(first.split())) == normalize_pin_name(' '.join(second.split()))


#: «PRIMARY (HEAD (INNER))»: one group whose content is a name followed by
#: one nested group that closes the outer one (`_flatten_restated_group`).
_RESTATED_GROUP = re.compile(r'(?P<primary>[^()]+?)\s*\(\s*(?P<head>[^()]+?)\s*\((?P<inner>[^()]*)\)\s*\)')


def _flatten_restated_group(text: str) -> str:
    """«P (P (A, B))» as «P (A, B)» when the nested group's head restates the primary; the text unchanged otherwise.

    HEURISTIC, declared (real run 2026-11-14: the model wrote «+Vin (+Vin
    (Vcc))», restating the pin name before its list). One level is flattened
    only when the result is unambiguous: the outer group holds exactly a
    name and ONE nested group that closes it, and that name is the primary
    itself (`_same_pin_name`), so the nested list can only be the primary's
    list. «A (B (C))» (C could be a remark on B), «P (X, P (Y))», a second
    nesting level or text after the groups stay as written, and
    `split_pin_name` then keeps them whole.
    """
    match = _RESTATED_GROUP.fullmatch(text)
    if not match or not _same_pin_name(match['primary'].strip(), match['head']):
        return text
    return f"{match['primary'].strip()} ({match['inner']})"


def _group_items(text: str):
    """(head, items) of «HEAD (i1, i2)» under the group guards of `split_pin_name`; None when it is no function list.

    Items that repeat the head (`_same_pin_name`) are dropped BEFORE the
    guards: a repeat of the name is not another function and may have any
    shape («+Vin (+Vin)»). The list may come back empty when every item was
    a repeat («GND (GND)»).
    """
    head, bracket, rest = text.partition('(')
    primary = head.strip()
    if not bracket or not primary or ')' in head:
        return None
    # The group must close exactly at the end and contain no other bracket:
    # a nested or second group, or an unclosed one, is not a plain list.
    if not rest.endswith(')'):
        return None
    inner = rest[:-1]
    if '(' in inner or ')' in inner:
        return None
    written = [item.strip() for item in _ALTERNATE_SEPARATORS.split(inner) if item.strip()]
    if not written:
        # «A ()», «A (, )»: no list at all.
        return None
    items = [item for item in written if not _same_pin_name(item, primary)]
    if not items:
        # The parentheses only repeat the name: no other function.
        return primary, []
    if all(len(item) == 1 for item in items) or all(item.upper() in _STATE_WORDS for item in items):
        # Single characters or states of one signal: part of the name.
        return None
    # «,» and «/» both separate the items of the one group: pinout tables
    # write «GPIO4 (ADC1_3, TOUCH4)» and «GPIO4 (ADC1_3/RTC/TOUCH4)» alike.
    if not all(_ALTERNATE_ITEM.fullmatch(item) for item in items):
        return None
    return primary, items


def split_pin_name(name) -> tuple[str, tuple[str, ...]]:
    """@brief Split a pinout entry «PRIMARY (ALT1, ALT2)» into its primary name and its other functions.

    @param name The pin name as the pinout table holds it (any value; None
        reads as empty).
    @return (primary, alternates): the stripped text before the «(» and
        the items inside the parentheses separated by «,» or «/» (both
        may appear in one group), stripped, empty items, duplicates and
        items equal to the primary dropped (equal as KiCad shows them,
        `_same_pin_name`), in their written order. A list that only repeats
        the name gives the primary with no alternate («GND (GND)» -> GND).
        Any other name that does not pass every condition below comes back
        whole with no alternates.
    @note One restated nesting level is flattened first
        (`_flatten_restated_group`, declared heuristic): «+Vin (+Vin (Vcc))»
        reads as «+Vin (Vcc)». Any other nesting keeps the name whole.
    @note Alternatives come ONLY from the parenthesised list (coordinator
        decision, 2026-11-14, after a generality audit): a «/» OUTSIDE
        parentheses is never split, because the text cannot tell two
        alternatives («USB_D-/GPIO19») from one combined signal printed
        with a slash (tied enables «DE/RE», half-duplex «RX/TX», «IN/OUT»,
        «I/O»). The extraction is asked to write alternatives as
        «PRIMARY (ALT1, ALT2)» and to keep a label printed with «/» as
        printed; such a head stays the primary whole («I/O (GPIO4)» gives
        «I/O» with alternate GPIO4).
    @note HEURISTIC, not a structural rule. A parenthesis in a pinout cell
        may hold other functions («GPIO4 (ADC1_3, TOUCH4, RTC)») or a remark
        («RESET (active low)», «VIN (5-12V, 1A max)», «VCC(3.3V)»), and the
        text alone cannot tell which. The guards below were chosen on the
        devkit pinout tables this program reads, which write a pin's other
        functions as «GPIOn (f1, f2)» with identifier-like signal names; a
        remark is usually prose, a value or a range. Conditions, all
        required:
        - exactly ONE balanced top-level group, closing the text (nothing
          after «)»), with a non-empty primary before it: «A (x) (y)»,
          an unclosed «A (x» or a stray «)» are not lists;
        - EVERY non-empty item looks like a signal identifier: starts with
          a letter, no spaces, only letters, digits and «_ + - .» (pattern
          `_ALTERNATE_ITEM`); one non-identifier item («active low»,
          «3.3V», «1A max») keeps the whole name;
        - at least one item survives;
        - the group is NOT made only of single characters («I/O», «N/C»,
          «H/L») nor only of state words (`_STATE_WORDS`: «ON/OFF»,
          «HIGH/LOW»): such a group describes the one signal (audit M1/L4,
          2026-11-13) and stays in the name.
        Known limit: an identifier-like remark is indistinguishable from a
        function and IS split, e.g. «GND (EP)» gives GND with alternate EP
        (same shape as «D0 (RX)»); the switch in the pinout window turns
        the split off. What would make this unnecessary: the extraction
        returning the alternate functions of each pinout entry as a list
        of its own, so nothing has to be parsed out of the name.
    """
    text = '' if name is None else str(name).strip()
    # A name without the one closing function list (no bracket, a remark,
    # a nested or second group, a stray bracket) comes back whole; only a
    # nested group that restates the primary is flattened first.
    parsed = _group_items(_flatten_restated_group(text))
    if parsed is None:
        return text, ()
    primary, items = parsed
    alternates = []
    for item in items:
        if item not in alternates:
            alternates.append(item)
    return primary, tuple(alternates)


class PinNameRewriteNote(LocalizedText):
    """@brief The note that one pin name was written with KiCad's space substitution.

    A type of its own so the interface recognises it without reading the
    translated text (`summarize_pin_notes`), and carries the pin number.
    """

    def __init__(self, number: str, name: str, normalized: str) -> None:
        """@brief Build the per-pin note.

        @param number The pin number.
        @param name The name as given.
        @param normalized The name as written («_» for every space).
        """
        # Built through `_message` so the catalogue test that collects its
        # templates (tests/test_symbol_review_fixes.py) still sees this one.
        base = _message(
            'Pin {number}: nome «{name}» scritto come «{normalized}», come farebbe KiCad al '
            'caricamento (gli spazi diventano «_»).',
            'Pin {number}: name «{name}» written as «{normalized}», as KiCad does on load '
            '(spaces become «_»)', number=number, name=name, normalized=normalized)
        super().__init__(base.template, base.english, **base.values)
        ## @brief The pin number the note is about.
        self.number = number


def pin_number_ranges(numbers: Iterable[str]) -> str:
    """@brief Pin numbers as compact ranges («1–4, 7, A1»).

    @param numbers Pin numbers as text, any order, duplicates allowed.
    @return Canonical ASCII decimals joined into ranges in numeric order,
        then every other number as written, sorted; '' for none.
    @note Only a canonical decimal joins a range: «01» is another pad than
        «1» (KiCad compares pad numbers as text), and a Unicode digit such
        as «²» passes `str.isdigit` but not `int` (same rule as the
        component check dialog's list).
    """
    values = [str(value) for value in numbers]

    def canonical(value):
        """True for an ASCII decimal written without leading zeros."""
        return value.isascii() and value.isdigit() and str(int(value)) == value
    numeric = sorted({int(value) for value in values if canonical(value)})
    other = sorted({value for value in values if not canonical(value)})
    parts = []
    if numeric:
        start = previous = numeric[0]
        for value in numeric[1:]:
            if value == previous + 1:
                previous = value
                continue
            parts.append(str(start) if start == previous else f'{start}–{previous}')
            start = previous = value
        parts.append(str(start) if start == previous else f'{start}–{previous}')
    return ', '.join(parts + other)


def summarize_pin_notes(notes) -> tuple[list, list]:
    """@brief Fold the per-pin space-rewrite notes into ONE status line; keep the details for the log.

    @param notes The notes of `normalize_pins`, in order.
    @return (visible, detail): `visible` holds every note that is not a
        `PinNameRewriteNote` and, when there are any, one summary
        `LocalizedText` (count of pins, their numbers as ranges, the first
        rewrite as example) in the place of the first one; `detail` holds
        the `PinNameRewriteNote`s themselves, one per pin and name, for the
        log (user, 2026-11-13: the repeated per-pin lines filled the status).
    """
    visible, detail = [], []
    summary_at = None
    for note in notes:
        if isinstance(note, PinNameRewriteNote):
            if summary_at is None:
                summary_at = len(visible)
                visible.append(None)
            detail.append(note)
        else:
            visible.append(note)
    if summary_at is not None:
        numbers = list(dict.fromkeys(note.number for note in detail))
        first = detail[0]
        visible[summary_at] = _message(
            'Nomi di {count} pin scritti con «_» al posto degli spazi, come farebbe KiCad al '
            'caricamento (pin {pins}; es. «{name}» → «{normalized}»). Dettaglio nel registro.',
            'Names of {count} pins written with «_» instead of spaces, as KiCad does on load '
            '(pins {pins}; e.g. «{name}» → «{normalized}»). Details in the log',
            count=len(numbers), pins=pin_number_ranges(numbers),
            name=first.values['name'], normalized=first.values['normalized'])
    return visible, detail


def normalize_pins(pins: Iterable[SymbolPin], notes: list | None = None) -> tuple[SymbolPin, ...]:
    """@brief Validate identities; preserve names/order and default unknown types passive.

    @param pins The pins to check, in their intended order.
    @param notes Optional list that receives a `LocalizedText` for every
        silent normalisation worth telling the user (a pin name whose spaces
        became underscores, as a `PinNameRewriteNote`); None discards them.
    @return A tuple of copies with number, name, electrical type, length,
        hidden flag, text size, graphic style (None becomes `line`) and
        alternates normalized (alternates: same
        validation as the name, kept as written, empty ones, repeats and
        the name itself dropped, sorted as KiCad re-saves them); pin order
        preserved.
    @throws SymbolError When an item is not a SymbolPin, a number is empty,
        duplicated or holds whitespace, a side is unknown, a length is not
        a multiple of 1.27 mm up to 12.7 mm, a text size is outside
        0.5-5.08 mm, a graphic style is not one of PIN_GRAPHIC_STYLES, or
        no pin is given.
    @note A pin NUMBER with inner whitespace is refused, not rewritten: the
        footprint pad keeps the number as given while KiCad rewrites the
        symbol's on load (space to underscore), so the two would no longer
        match and the mismatch would be silent. A pin NAME is only a label:
        it gets KiCad's own rewriting (`normalize_pin_name`) and a note.
    """
    result = []
    seen = set()
    for pin in pins:
        if not isinstance(pin, SymbolPin):
            raise SymbolError(_message('Pin non valido: atteso un SymbolPin.', 'Expected SymbolPin'))
        number = _text(pin.number, _label('Numero del pin', 'Pin number'), required=True)
        if any(ch.isspace() for ch in number):
            raise SymbolError(_message(
                'Numero di pin «{number}»: non può contenere spazi (KiCad lo riscriverebbe e non '
                'corrisponderebbe più al pad del footprint).',
                'Pin number «{number}»: must not contain spaces (KiCad would rewrite it and it would '
                'no longer match the footprint pad)', number=number))
        if number in seen:
            raise SymbolError(_message('Numero di pin duplicato: {number}.', 'Duplicate pin number: {number}',
                              number=number))
        seen.add(number)
        name = _text(pin.name, _label('Nome del pin {number}', 'Pin {number} name', number=number))
        normalized_name = normalize_pin_name(name)
        if normalized_name != name:
            if notes is not None:
                notes.append(PinNameRewriteNote(number, name, normalized_name))
            name = normalized_name
        # Alternates get the name's own validation but NOT its space
        # substitution: KiCad 10 keeps an alternate «A B» as written when it
        # loads and re-saves the library (`kicad-cli sym upgrade --force`,
        # 2026-11-13). Empty ones, repeats and the pin's own name are dropped,
        # and they are sorted by code point: KiCad keys alternates by name in
        # a sorted map and re-saves them in that order, so the file stays
        # equal to what KiCad keeps (same principle as `normalize_pin_name`).
        alternates = set()
        for alternate in pin.alternates or ():
            alternate = _text(alternate, _label('Nome del pin {number}', 'Pin {number} name',
                                                number=number))
            if alternate and alternate != name:
                alternates.add(alternate)
        alternates = sorted(alternates)
        if pin.side not in ('left', 'right', 'top', 'bottom'):
            raise SymbolError(_message('Pin {number}: lato non valido.', 'Pin {number}: invalid side', number=number))
        electrical_type = pin.electrical_type if pin.electrical_type in ELECTRICAL_TYPES else 'passive'
        length = pin.length
        if length is not None:
            if not _pin_length_accepted(length):
                raise SymbolError(_message('Pin {number}: la lunghezza deve essere un multiplo di 1,27 mm fino a 12,7 mm.',
                                  'Pin {number}: length must be a multiple of 1.27 mm up to 12.7 mm',
                                  number=number))
            length = round(float(length), 4)
        text_size = pin.text_size
        if text_size is not None:
            if isinstance(text_size, bool) or not isinstance(text_size, (int, float)) or not math.isfinite(text_size) \
                    or not PIN_TEXT_SIZE_RANGE_MM[0] - 1e-7 <= text_size <= PIN_TEXT_SIZE_RANGE_MM[1] + 1e-7:
                raise SymbolError(_message('Pin {number}: la dimensione dei testi deve essere fra 0,5 e 5,08 mm.',
                                  'Pin {number}: text size must be between 0.5 and 5.08 mm', number=number))
            text_size = round(float(text_size), 4)
        # The graphic style is a declared attribute: None is the plain line,
        # anything outside KiCad's list is refused, never replaced in silence
        # (a wrong token would make KiCad refuse the whole library).
        graphic_style = pin_graphic_style_of(pin)
        if not isinstance(graphic_style, str) or graphic_style not in PIN_GRAPHIC_STYLES:
            raise SymbolError(_message('Pin {number}: stile grafico «{style}» sconosciuto.',
                              'Pin {number}: unknown graphic style «{style}».',
                              number=number, style=str(graphic_style)))
        result.append(replace(pin, number=number, name=name, electrical_type=electrical_type,
                              length=length, hidden=bool(pin.hidden), text_size=text_size,
                              alternates=tuple(alternates), graphic_style=graphic_style))
    if not result:
        raise SymbolError(_message('Serve almeno un pin.', 'At least one pin is required'))
    return tuple(result)


def symbol_inputs(rows, *, primary_names: bool | None = None):
    """@brief Decode project metadata without discarding pin identities or electrical roles.

    @param rows Project pin rows (dicts with `pin`, `name`, `electrical_type`,
        the `symbol_*` layout fields and, optionally, `symbol_body`).
    @param primary_names True to write each name «PRIMARY (ALT1, ALT2)» as
        PRIMARY with ALT1, ALT2 as KiCad alternates (`split_pin_name`),
        False to keep the full text as the name; None follows the
        process-wide preference (`primary_pin_names_enabled`).
    @return (pins, body): the SymbolPin list in row order and the shared
        body size, None when no row declares one.
    @throws SymbolError When the rows declare different body sizes.
    @note The rows keep the full text: only the pins built here differ, so
        the pinout table and the project file never lose a function.
    @note A split name is kept whole when another pin with a DIFFERENT
        identity (set of alternates) has the same primary name AS KICAD
        WRITES IT (`normalize_pin_name`: «PWR EN» and «PWR_EN (CE)» both
        show «PWR_EN»): two signals never share a pin name because of the
        split; pins with the same identity stay alike even when their list
        is written in another order («IO5 (RX, TX)» and «IO5 (TX, RX)»).
    """
    split = primary_pin_names_enabled() if primary_names is None else bool(primary_names)

    def name_of(row):
        """(name, alternates) of one row under the chosen mode."""
        name = str(row.get('name') or '')
        return split_pin_name(name) if split else (name, ())
    named = [name_of(row) for row in rows]
    # Pins whose DIFFERENT full names would collapse onto one primary name
    # («SPI (MOSI)» and «SPI (MISO)», «GND (AGND)» and «GND (PGND)») keep
    # their full names: the split must never make two different signals
    # look alike (generality audit 2026-11-13, item 5). Pins with the SAME
    # identity (four «GND», stacked pins, one list written in another
    # order) stay alike. Pins are grouped by the primary name as KiCad will
    # show it (spaces become «_», audit L5 2026-11-14: «PWR EN» and «PWR_EN
    # (CE)» look alike on the sheet) and told apart by the SET of
    # alternates, so a reordered list is not mistaken for another signal.
    full_names: dict = {}

    def shown(name):
        """The pin name as KiCad will display it, the grouping key of the guard."""
        return normalize_pin_name(name.strip())
    for name, alternates in named:
        full_names.setdefault(shown(name), set()).add(frozenset(alternates))
    named = [(str(row.get('name') or ''), ()) if alternates and len(full_names[shown(name)]) > 1
             else (name, alternates)
             for row, (name, alternates) in zip(rows, named)]
    pins = []
    for row, (name, alternates) in zip(rows, named):
        pins.append(SymbolPin(str(row.get('pin', '')), name,
                              row.get('electrical_type', 'passive'),
                              row.get('symbol_side', 'left'), row.get('symbol_offset'),
                              row.get('symbol_position'), row.get('symbol_angle'),
                              row.get('symbol_pin_length'), bool(row.get('symbol_pin_hidden', False)),
                              row.get('symbol_pin_text_size'), alternates,
                              row.get(PIN_GRAPHIC_STYLE_KEY)))
    bodies = [row['symbol_body'] for row in rows if 'symbol_body' in row]
    if bodies and any(body != bodies[0] for body in bodies):
        raise SymbolError(_message('Dimensioni del corpo del simbolo incoerenti fra i pin.',
                          'Inconsistent symbol body dimensions'))
    return pins, bodies[0] if bodies else None


#: Visible symbol properties whose position the user may choose, in the
#: order they are written. The others are hidden and sit at the origin.
PROPERTY_KEYS = ('Reference', 'Value')
#: Row key carrying the chosen property positions, mm, symbol coordinates
#: (y up), as {"Value": [x, y], ...}; identical on every row like `symbol_body`.
PROPERTIES_KEY = 'symbol_properties'
#: Row key (shared like `symbol_body`) saying the pin NAMES are not drawn:
#: KiCad's `(pin_names (hide yes))`, the form of its relay symbols, whose
#: drawing (coil, contacts) says what each pin is (`symbol_relay`). The
#: names stay in the rows and in the file: only their display is off.
PIN_NAMES_HIDDEN_KEY = 'symbol_pin_names_hidden'


def symbol_pin_names_hidden(rows) -> bool:
    """@brief Whether the rows ask for hidden pin names (`PIN_NAMES_HIDDEN_KEY` true on any row).

    @param rows Project pin rows.
    @return True when at least one row carries the key set; the key is
        written on every row like `symbol_body`, so one is enough and a
        row that lacks it (older draft) does not cancel it.
    """
    return any(bool(row.get(PIN_NAMES_HIDDEN_KEY)) for row in rows if isinstance(row, dict))


#: Property names KiCad gives a meaning of its own (its mandatory fields and
#: the ones this writer fills from the metadata): a user field must not take
#: one. Compared without regard to case, see `field_name_problem`.
RESERVED_FIELD_NAMES = ('Reference', 'Value', 'Footprint', 'Datasheet', 'Description')
#: Prefix of KiCad's internal symbol properties (`ki_keywords`,
#: `ki_fp_filters`, `ki_locked`...): reserved as a whole, any case.
RESERVED_FIELD_PREFIX = 'ki_'
#: Names OFFERED when a field is added (a suggestion list, never applied by
#: itself and never filled with a value): the fields distributors and BOM
#: tools commonly read. Not a rule: any other legal name is accepted.
SUGGESTED_FIELD_NAMES = ('MPN', 'Manufacturer', 'Supplier', 'Supplier PN', 'LCSC')


@dataclass(frozen=True)
class SymbolField:
    """@brief One user field of the symbol, written as a KiCad `(property ...)` after the standard ones.

    @param name Field name, unique without regard to case, never one of
        `RESERVED_FIELD_NAMES` nor starting with `RESERVED_FIELD_PREFIX`.
    @param value Field text on one line; may be empty (the KLC check warns).
    @param visible True draws the value in the schematic; False (the default,
        like KiCad's own extra fields) writes `(hide yes)`.
    """
    name: str
    value: str = ''
    visible: bool = False


def _has_control_character(text: str) -> bool:
    """True when `text` holds a control or surrogate character (refused in every property)."""
    return any(unicodedata.category(c) in ('Cc', 'Cs') for c in text)


def field_name_problem(name, taken=()) -> str | None:
    """@brief Why a name cannot be the name of a user field, or None when it can.

    @param name The proposed name (stripped of surrounding blanks first).
    @param taken Names of the OTHER fields of the symbol.
    @return None for a legal name, else a code: `empty`, `control` (a
        control character), `variable` (holds «${», a KiCad text-variable
        reference), `reserved` (a KiCad property name, or the `ki_` prefix)
        or `duplicate` (another field has it).
    @note Measured with `kicad-cli sym upgrade` of KiCad 10 (2026-11-19): a
        property «value» is taken for the mandatory Value and DROPPED, so the
        reserved names are compared without regard to case; a second «MPN»
        is silently renamed «MPN_1», hence the duplicate refusal; a name
        «${X}» gets its value replaced by «${X}». «A:B», «{X}», «$X» and «%»
        are kept as written and are therefore allowed. Duplicates are also
        compared without regard to case: KiCad keeps «MPN» and «mpn» apart,
        but a BOM would show them as two columns of one value (a choice of
        this program, stricter than KiCad, never laxer). The `ki_` prefix is
        reserved as a whole (KiCad's internal properties), also a choice:
        kicad-cli keeps an unknown `ki_custom`.
    """
    if not isinstance(name, str) or not name.strip():
        return 'empty'
    name = name.strip()
    if _has_control_character(name):
        return 'control'
    if '${' in name:
        return 'variable'
    folded = name.casefold()
    if folded in {reserved.casefold() for reserved in RESERVED_FIELD_NAMES} or folded.startswith(
            RESERVED_FIELD_PREFIX):
        return 'reserved'
    if folded in {str(other).strip().casefold() for other in taken}:
        return 'duplicate'
    return None


#: The refusal of a user field by `field_name_problem` code (Italian catalogue
#: template, English text). Each names the place where it is repaired: the
#: «Campi» (fields) section of the symbol tab, enabled in every state.
_FIELD_REFUSALS = {
    'empty': ('Campo del simbolo n. {index}: il nome non può essere vuoto. Scrivilo nella sezione «Campi».',
              'Symbol field no. {index}: the name must not be empty. Type it in the «Campi» (fields) section.'),
    'control': ('Campo del simbolo «{name}»: il nome contiene caratteri di controllo. Correggilo nella '
                'sezione «Campi».',
                'Symbol field «{name}»: the name holds control characters. Fix it in the «Campi» (fields) '
                'section.'),
    'variable': ('Campo del simbolo «{name}»: il nome contiene «${{», che KiCad legge come una variabile di '
                 'testo. Rinominalo nella sezione «Campi».',
                 'Symbol field «{name}»: the name holds «${{», which KiCad reads as a text variable. Rename it '
                 'in the «Campi» (fields) section.'),
    'reserved': ('Campo del simbolo «{name}»: nome riservato da KiCad (Reference, Value, Footprint, Datasheet, '
                 'Description o ki_…). Rinominalo nella sezione «Campi».',
                 'Symbol field «{name}»: a name KiCad reserves (Reference, Value, Footprint, Datasheet, '
                 'Description or ki_…). Rename it in the «Campi» (fields) section.'),
    'duplicate': ('Campo del simbolo «{name}»: nome ripetuto. Rinomina o togli uno dei due nella sezione «Campi».',
                  'Symbol field «{name}»: repeated name. Rename or remove one of them in the «Campi» (fields) '
                  'section.'),
}


def validate_symbol_fields(fields) -> tuple[SymbolField, ...]:
    """@brief The user fields as the writer will write them, validated.

    @param fields Iterable of `SymbolField` (or None for none).
    @return A tuple of `SymbolField` with names and values stripped, in the
        given order.
    @throws SymbolError For a name `field_name_problem` refuses (the first
        one, in order) or a value with a control character.
    """
    result = []
    for index, field in enumerate(fields or (), start=1):
        if not isinstance(field, SymbolField):
            raise SymbolError(_message('Campi del simbolo non validi.', 'fields: expected SymbolField records'))
        problem = field_name_problem(field.name, [kept.name for kept in result])
        if problem is not None:
            raise SymbolError(_message(*_FIELD_REFUSALS[problem], index=index,
                                       name=str(field.name).strip()))
        name = field.name.strip()
        value = _text(field.value, _label('Campo «{name}»', 'Field «{name}»', name=name))
        result.append(SymbolField(name, value, bool(field.visible)))
    return tuple(result)


def symbol_fields(rows) -> tuple[SymbolField, ...]:
    """@brief The user fields carried by the rows (`SYMBOL_FIELDS_KEY`), NOT yet validated.

    @param rows Project pin rows (every row holds the same list, like `symbol_body`).
    @return A tuple of `SymbolField` in the stored order; () when no row
        carries the key or it holds None or []. Names may still be illegal:
        `validate_symbol_fields` (and `serialize_symbol`) refuse them, so an
        editor can show what the user typed and say what is wrong.
    @throws SymbolError When rows disagree or an entry is not a mapping with
        a text `name`, a text `value` and a boolean `visible` (stored data
        that no editor wrote).
    """
    carried = [row[SYMBOL_FIELDS_KEY] for row in rows if isinstance(row, dict) and SYMBOL_FIELDS_KEY in row]
    if not carried:
        return ()
    if any(entry != carried[0] for entry in carried):
        raise SymbolError(_message('Campi del simbolo incoerenti fra i pin.', 'Inconsistent symbol fields'))
    entries = carried[0] or []
    if not isinstance(entries, list):
        raise SymbolError(_message('Campi del simbolo non validi.', '{key}: expected a list', key=SYMBOL_FIELDS_KEY))
    result = []
    for entry in entries:
        if not (isinstance(entry, dict) and isinstance(entry.get('name'), str)
                and isinstance(entry.get('value', ''), str) and isinstance(entry.get('visible', False), bool)):
            raise SymbolError(_message('Campi del simbolo non validi.', '{key}: malformed entry',
                                       key=SYMBOL_FIELDS_KEY))
        result.append(SymbolField(entry['name'], entry.get('value', ''), entry.get('visible', False)))
    return tuple(result)


def fields_to_rows_value(fields) -> list:
    """@brief The stored form of user fields: the list `SYMBOL_FIELDS_KEY` holds on every row.

    @param fields Iterable of `SymbolField`.
    @return [{"name", "value", "visible"}, ...] in order (plain JSON data).
    """
    return [{'name': field.name, 'value': field.value, 'visible': bool(field.visible)} for field in fields]


#: Problem codes of `readable_symbol_fields`: the rows hold different lists,
#: or the list of the shown row is not the form an editor writes.
FIELDS_INCONSISTENT = 'inconsistent'
FIELDS_MALFORMED = 'malformed'


def _readable_field(entry) -> SymbolField | None:
    """One stored field entry as text an editor can show, or None when nothing in it is readable."""
    if isinstance(entry, dict):
        name, value, visible = entry.get('name', ''), entry.get('value', ''), entry.get('visible', False)
        # Scalars written by hand become their text: the user sees and fixes
        # them instead of losing them; containers are not text to show.
        if isinstance(name, (list, dict)) or isinstance(value, (list, dict)):
            return None
        return SymbolField('' if name is None else str(name), '' if value is None else str(value), bool(visible))
    if isinstance(entry, (str, int, float)) and not isinstance(entry, bool):
        return SymbolField(str(entry), '', False)
    return None


def readable_symbol_fields(rows) -> tuple[tuple[SymbolField, ...], str | None, str]:
    """@brief The user fields an editor shows, also when the stored rows are inconsistent or malformed.

    @param rows Project pin rows.
    @return (fields, problem, pin): `fields` are the fields of the FIRST row
        carrying `SYMBOL_FIELDS_KEY`, read as far as they can be read (a
        scalar name or value becomes its text, an unreadable entry is left
        out); `problem` is None when `symbol_fields(rows)` accepts the rows,
        `FIELDS_INCONSISTENT` when rows hold different lists (checked first),
        `FIELDS_MALFORMED` when the shown list is not the form an editor
        writes; `pin` is the pin number of the row shown ('' when no row
        carries the key).
    @note Never raises and never repairs: the rows are left as they are, so
        stored fields are discarded only when the user edits the shown list
        (which `set_symbol_fields` writes on every row).
    """
    carriers = [row for row in rows if isinstance(row, dict) and SYMBOL_FIELDS_KEY in row]
    if not carriers:
        return (), None, ''
    first = carriers[0]
    pin = str(first.get('pin', ''))
    try:
        return symbol_fields(rows), None, pin
    except SymbolError:
        pass
    problem = (FIELDS_INCONSISTENT if any(row[SYMBOL_FIELDS_KEY] != first[SYMBOL_FIELDS_KEY] for row in carriers)
               else FIELDS_MALFORMED)
    entries = first[SYMBOL_FIELDS_KEY]
    if not isinstance(entries, list):
        return (), problem, pin
    readable = [_readable_field(entry) for entry in entries]
    return tuple(entry for entry in readable if entry is not None), problem, pin


def carry_symbol_level_keys(previous_rows, rows) -> list:
    """@brief Rows of a new analysis with the symbol-level declared keys of the previous rows.

    @param previous_rows The rows before (the applied or edited data).
    @param rows The new rows (e.g. a new analysis that renumbered every pad).
    @return Deep copies of `rows`; for each key of
        `SYMBOL_SHARED_DECLARED_KEYS` (the user's fields, `symbol_fields`)
        that NO new row carries, the value of the first previous row carrying
        it is set on every new row. Keys some new row already carries are
        left as the new rows have them.
    @note The keys describe the whole symbol, not one pin: they are carried
        whichever pin numbers survive (none may), unlike the per-pin
        attributes, which follow their pin number. Pure: neither argument is
        changed. With previous rows that disagree, the first carrying row
        wins, the same list `readable_symbol_fields` shows.
    """
    result = deepcopy([dict(row) for row in rows])
    if not result:
        return result
    for key in sorted(SYMBOL_SHARED_DECLARED_KEYS):
        if any(key in row for row in result):
            continue
        source = next((row for row in previous_rows if isinstance(row, dict) and key in row), None)
        if source is None:
            continue
        for row in result:
            row[key] = deepcopy(source[key])
    return result


def custom_field_positions(layout: 'SymbolLayout', fields, chosen=None) -> list:
    """@brief Where each user field is written: the text centre of a visible one, the origin for a hidden one.

    @param layout The symbol geometry.
    @param fields The user fields, in order.
    @param chosen Bottom-left anchors of Reference and Value the user placed
        ({key: (x, y)}, see `property_anchors`), or None.
    @return [(x, y)] mm, one per field, in order. A hidden field sits at
        (0, 0) like KiCad's hidden properties. The visible ones stand in a
        column centred on x = 0 above the visible properties: the k-th at
        2.54 mm x (k + 1) above the highest of the default Reference centre
        and the top of a placed Reference or Value, on the 1.27 mm grid.
    @note Above, because `default_property_positions` already lifts the
        properties clear of every pin drawn above the body; a field never
        meets a pin or the Reference there. A user who moves the Reference
        or the Value moves the column with it.
    """
    top = default_property_positions(layout)['Reference'][1]
    for key in PROPERTY_KEYS:
        if chosen and key in chosen:
            top = max(top, float(chosen[key][1]) + TEXT_SIZE)
    top = math.ceil(top / PROPERTY_GRID_MM - 1e-7) * PROPERTY_GRID_MM
    result, shown = [], 0
    for field in fields:
        if field.visible:
            shown += 1
            result.append((0.0, round(top + 2.54 * shown, 4)))
        else:
            result.append((0.0, 0.0))
    return result


#: Grid the default property positions snap to, mm: KiCad's 50 mil text grid.
PROPERTY_GRID_MM = 1.27
# The height a horizontal pin's number reaches above its line is KiCad's
# own rule, `kicadgen.core.kicad_text.kicad_pin_number_extent` (measured
# with kicad-cli 10, 2026-10-16). It replaced the fixed estimate
# «0.508 mm + size», which KiCad's numbers exceed from size 1.27 upwards
# (1.921 mm against 1.778 mm at 1.27).
#: Upper bound of the advance of one stroke-font character, as a fraction of
#: the font size. KiCad's stroke font advances digits and capitals by less
#: than the font size, so 1.0 overestimates a pin number's length: the
#: estimate may lift the properties a grid step too far, never too little.
_CHAR_ADVANCE_BOUND = 1.0


def _drawn_name_length(name: str) -> int:
    """Characters KiCad draws for a pin name: none for an empty name or «~».

    `serialize_symbol` writes an empty name as `~`, which KiCad treats as
    «no name» and does not draw; anything else is drawn in full.
    """
    return 0 if name in ('', '~') else len(name)


def _pin_drawing_top(placed: 'PositionedPin', default_length: float,
                     half_width: float, half_height: float) -> float:
    """Highest y (mm, symbol coordinates, y up) reached by a pin's line, number and outside name.

    The pin line runs from the connection point (`placed.x`, `placed.y`) to
    the inner end, one pin length along the pin angle (0 = +x, 90 = +y,
    180 = -x, 270 = -y, as KiCad stores it). The texts are drawn as KiCad
    places them with the names inside (`pin_names (offset 0.508)`):
    - the number, on a vertical pin, is rotated and centred on the middle of
      the line, so it overshoots the outer end only when the text is longer
      than the pin (half the excess on each side); on a horizontal pin it
      sits above the line and reaches `kicad_pin_number_extent` (size) higher
      (KiCad's anchor, baseline, glyph top and half pen);
    - the name starts PIN_NAME_OFFSET beyond the inner end and runs on along
      the pin direction (rotated on a vertical pin, centred on the line on a
      horizontal one). It is decided by geometry, never by the `side` field:
      a pin rotated or dragged so that it points away from the body (e.g. at
      the top edge with angle 90) draws its name above the body.
    The text length is bounded by `_CHAR_ADVANCE_BOUND` x size per character.

    @param placed The pin with its resolved connection point and angle.
    @param default_length Pin length used when the pin has none, mm.
    @param half_width Half the body width, mm (the body is centred on 0, 0).
    @param half_height Half the body height, mm.
    @return The highest y the pin draws, mm.
    @note The name counts only when it STARTS outside the body rectangle
        (the point PIN_NAME_OFFSET beyond the inner end lies outside it).
        `layout_symbol` puts every inner end on the body edge with the pin
        pointing inwards, so each of its names starts inside the body and is
        ignored: those symbols keep their exact property positions and file.
        A name that starts inside but is longer than the body (e.g. a long
        name on a bottom pin of a low body) is a body-size problem, not a
        property one: it is deliberately left out, so that a symbol without
        any pin above the body never moves its properties.
    """
    length = pin_length_of(placed.pin, default_length)
    dx, dy = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[placed.angle]
    inner_x, inner_y = placed.x + dx * length, placed.y + dy * length
    top = max(placed.y, inner_y)
    size = pin_text_size_of(placed.pin)
    if dx == 0:
        # Vertical pin: the rotated number spans len x advance along y,
        # centred on the middle of the line.
        half_text = len(placed.pin.number) * size * _CHAR_ADVANCE_BOUND / 2
        top = max(top, (placed.y + inner_y) / 2 + half_text)
    else:
        # Horizontal pin: the number stands above the line where KiCad draws it.
        top = max(top, placed.y + _kicad_text.kicad_pin_number_extent(size))
    characters = _drawn_name_length(placed.pin.name)
    if characters:
        start_x, start_y = inner_x + dx * PIN_NAME_OFFSET, inner_y + dy * PIN_NAME_OFFSET
        # Closed rectangle with a small tolerance: a name starting exactly on
        # the edge would be drawn over the outline, which we treat as inside.
        inside = abs(start_x) <= half_width + 1e-7 and abs(start_y) <= half_height + 1e-7
        if not inside:
            if dx == 0:
                # Vertical pin: the rotated name runs along y from its start;
                # pointing down (dy = -1) its highest point is the start.
                top = max(top, start_y + max(dy, 0) * characters * size * _CHAR_ADVANCE_BOUND)
            else:
                # Horizontal pin: the name is centred on the line, half a
                # text height above it (below the number, kept for clarity).
                top = max(top, start_y + size / 2)
    return top


def default_property_positions(layout: 'SymbolLayout') -> dict:
    """@brief Where KiCad's visible properties go unless the user moved them.

    The base line is the body top edge (h = half body height), lifted to the
    highest point drawn by any pin (its line and its number, see
    `_pin_drawing_top`) when that point is above the body; the lifted value
    is rounded up to the 1.27 mm grid. Value then sits 2.54 mm and Reference
    5.08 mm above the base line, as before.

    @param layout The symbol geometry.
    @return {'Reference': (0, base + 5.08), 'Value': (0, base + 2.54)}, mm,
        on the x axis, both on the 1.27 mm grid.
    @note Rule (2026-10-15): a pin on the top side sticks out of the body by
        its own length, so the old fixed `h + 2.54` put the Value text on the
        tip of a top pin. With the base line at the highest drawn pin point,
        the Value text (1.27 mm tall, centred on its anchor) keeps at least
        2.54 - 1.27 / 2 = 1.905 mm of clearance from every pin line and
        number, whatever the pin length or text size.
    @note Backward compatibility: pins placed by `layout_symbol` on the
        left, right or bottom side never reach above the body with the
        default 1.27 mm text (a side pin is at least 2.54 mm below the top
        edge, its 1.27 mm number at most 1.921 mm above its line, see
        `kicad_pin_number_extent`), so those symbols keep exactly `h + 2.54`
        / `h + 5.08` and write the same file. A side pin in the top row with
        a number larger than 1.798 mm does reach above the body and lifts the
        properties too: same class of overlap (2026-10-16: the threshold was
        2.04 mm with the earlier fixed 0.508 mm gap estimate).
    @note The rule ignores the horizontal extent of the texts: any pin drawn
        above the body lifts the properties, even one far from x = 0. That
        errs on the side of clearance and needs no text-width estimate of
        the Value, which depends on the symbol name.
    @note Pin names count when they are drawn outside the body (a pin rotated
        or dragged to point away from it), see `_pin_drawing_top`.
    @note Hidden pins (`SymbolPin.hidden`, written `(hide yes)`) are left
        out: KiCad draws neither their line nor their texts in the
        schematic, so there is nothing for the properties to clear, and the
        file stays the one of a symbol without that pin.
    """
    h = layout.height / 2
    base = h
    drawn = [placed for placed in layout.pins if not placed.pin.hidden]
    if drawn:
        highest = max(_pin_drawing_top(placed, layout.pin_length, layout.width / 2, h) for placed in drawn)
        if highest > h + 1e-7:
            # Round up to the 50 mil grid so the properties stay where KiCad
            # can place texts; the small tolerance keeps a tip already on the
            # grid (body edge and pin lengths are grid multiples) unchanged.
            base = math.ceil(highest / PROPERTY_GRID_MM - 1e-7) * PROPERTY_GRID_MM
    return {'Reference': (0.0, round(base + 5.08, 4)), 'Value': (0.0, round(base + 2.54, 4))}


#: Value of the `PROPERTY_ANCHOR_FIELD` entry of `symbol_properties` once the
#: stored positions are the bottom-left corners of the texts (user decision,
#: 2026-10-16: Reference and Value anchored like the drawn texts of
#: 2026-10-14). A mapping without it holds the text CENTRES written before.
PROPERTY_ANCHOR_BOTTOM_LEFT = 'bottom_left'
#: Anchor convention of the positions stored before 2026-10-16: text centres.
PROPERTY_ANCHOR_CENTRE = 'centre'
#: Entry of the `symbol_properties` mapping that marks its anchor convention.
PROPERTY_ANCHOR_FIELD = 'anchor'

# KiCad's stroke-font geometry lives in `kicadgen.core.kicad_text`, shared
# with the footprint writer (2026-10-16); the names here keep this module's
# earlier API (`kicad_text_width`, `property_anchor_from_centre` and the
# measured `_KICAD_*` constants imported at the top) for its callers and tests.

#: Constant part of the width KiCad centres a symbol property on, mm, at the
#: schematic default pen `serialize_symbol` always writes (25/19 x 0.1524 =
#: 0.2005, see `kicadgen.core.kicad_text`).
_KICAD_TEXT_WIDTH_MARGIN_MM = kicad_text_margin(TEXT_SIZE, SCHEMATIC_DEFAULT_PEN_MM)


def kicad_text_width(text: str, size: float) -> float:
    """@brief Width KiCad centres a one-line symbol text on, mm (stroke font, default pen).

    @param text The text as KiCad shows it (for the Reference of a library
        symbol «U?», see `property_texts`).
    @param size Font size, mm.
    @return `kicadgen.core.kicad_text.kicad_text_width` at the schematic
        default pen: size x the sum of the advances / 21 + 0.2005 mm.
    """
    return _kicad_text.kicad_text_width(text, size, SCHEMATIC_DEFAULT_PEN_MM)


def property_anchor_from_centre(text: str, size: float, x: float, y: float, angle: int = 0) -> tuple:
    """@brief The bottom-left anchor at which KiCad draws a text where it drew it centred at (x, y).

    @param text The text as KiCad shows it.
    @param size Font size, mm.
    @param x Centre x, mm, symbol coordinates (y up).
    @param y Centre y, mm.
    @param angle Text angle, degrees: 0 (reads +x) or 90 (reads +y, glyph up
        towards -x, as KiCad turns a text); other values are read modulo 180.
    @return (x, y) of the anchor with `(justify left bottom)`, mm, rounded to 0.1 um.
    @note KiCad's own geometry, not the editor's
        (`kicadgen.core.kicad_text.kicad_corner_from_centre` at the
        schematic default pen, y up). In KiCad the converted text does not
        move; the editor draws every text at KiCad's width
        (`kicadgen.gui.kicad_text_item`, 2026-10-16), so on screen it stays
        put too, apart from the side bearings of the first and last glyph.
    """
    return kicad_corner_from_centre(text, size, x, y, thickness=SCHEMATIC_DEFAULT_PEN_MM,
                                    angle=angle, y_down=False)


def property_texts(reference: str, name: str) -> dict:
    """@brief The texts KiCad shows for the visible properties of an unannotated symbol.

    @param reference Designator prefix (e.g. «U»).
    @param name Symbol name (the Value).
    @return {'Reference': reference + '?', 'Value': name}: kicad-cli and the
        schematic show an unannotated Reference with «?», so that is the
        width the anchor conversion uses.
    @note Shown unescaped (`kicad_text.kicad_unescape`): KiCad draws a
        property's «{slash}» as «/» (measured with kicad-cli 10, 2026-10-17).
    """
    return {'Reference': _kicad_text.kicad_unescape(f'{reference}?'),
            'Value': _kicad_text.kicad_unescape(name)}


class PropertyPositions(dict):
    """@brief Chosen property positions {key: (x, y)} mm, with the anchor convention they use.

    @note `anchor` is PROPERTY_ANCHOR_BOTTOM_LEFT for positions stored since
        2026-10-16 (bottom-left corners) and PROPERTY_ANCHOR_CENTRE for those
        stored before (text centres, converted by `property_anchors`). A
        plain dict passed as `properties` is read as centres, the meaning it
        always had. Equality ignores the convention (plain dict comparison).
    """

    def __init__(self, mapping=(), anchor: str = PROPERTY_ANCHOR_BOTTOM_LEFT):
        """@brief Build the mapping.

        @param mapping Initial {key: (x, y)}.
        @param anchor PROPERTY_ANCHOR_BOTTOM_LEFT or PROPERTY_ANCHOR_CENTRE.
        """
        super().__init__(mapping)
        self.anchor = anchor


def property_anchors(layout: 'SymbolLayout', texts: dict, chosen=None, size: float = TEXT_SIZE) -> dict:
    """@brief Bottom-left anchors of Reference and Value: the chosen ones, else the converted defaults.

    @param layout The symbol geometry (for `default_property_positions`).
    @param texts {key: shown text}, see `property_texts`.
    @param chosen Positions carried by the rows (`symbol_property_positions`);
        a `PropertyPositions` states its convention, any other mapping holds
        centres; None or {} for none.
    @param size Font size of the properties, mm.
    @return {key: (x, y)} mm for every key of PROPERTY_KEYS, bottom-left anchors.
    @note The defaults stay CENTRES (`default_property_positions`, which
        clears top pins) and are converted here at every call, so an
        unmoved property keeps following the rule and its centred place in
        KiCad. Legacy chosen centres are converted the same way; nothing is
        converted twice because converted positions are only ever stored
        with the PROPERTY_ANCHOR_BOTTOM_LEFT mark.
    """
    centres = default_property_positions(layout)
    chosen = chosen or {}
    anchored = isinstance(chosen, PropertyPositions) and chosen.anchor == PROPERTY_ANCHOR_BOTTOM_LEFT
    result = {}
    for key in PROPERTY_KEYS:
        if key in chosen and anchored:
            result[key] = tuple(chosen[key])
            continue
        x, y = chosen[key] if key in chosen else centres[key]
        result[key] = property_anchor_from_centre(texts[key], size, x, y)
    return result


def _property_position(value, key: str) -> tuple:
    """Validate one [x, y] of `symbol_properties`: two finite numbers, mm."""
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in value):
        return (round(float(value[0]), 4), round(float(value[1]), 4))
    raise SymbolError(_message('Proprietà {key}: la posizione richiede [x, y] in mm.',
                      '{properties}: {key} needs [x, y] in mm', properties=PROPERTIES_KEY, key=key))


def symbol_property_positions(rows) -> dict:
    """@brief The chosen positions of the visible properties carried by the rows.

    @param rows Symbol rows of the project (every row holds the same mapping,
        like `symbol_body`).
    @return A `PropertyPositions` {key: (x, y)} for the keys present, mm,
        symbol coordinates, whose `anchor` is PROPERTY_ANCHOR_BOTTOM_LEFT
        when the mapping carries that mark (`PROPERTY_ANCHOR_FIELD`) and
        PROPERTY_ANCHOR_CENTRE otherwise (projects saved before 2026-10-16);
        empty when no row carries `symbol_properties` or it holds no position.
    @throws ValueError When rows disagree, the value is not a mapping, a key
        is not one of `PROPERTY_KEYS`, the mark has another value or a
        position is not [x, y] of finite numbers.
    """
    carried = [row[PROPERTIES_KEY] for row in rows if isinstance(row, dict) and PROPERTIES_KEY in row]
    if not carried:
        return PropertyPositions()
    if any(entry != carried[0] for entry in carried):
        raise SymbolError(_message('Posizioni delle proprietà del simbolo incoerenti fra i pin.',
                          'Inconsistent symbol property positions'))
    mapping = carried[0]
    if mapping is None:
        return PropertyPositions()
    if not isinstance(mapping, dict):
        raise SymbolError(_message('Posizioni delle proprietà del simbolo non valide.',
                          '{properties}: expected a mapping', properties=PROPERTIES_KEY))
    anchor = mapping.get(PROPERTY_ANCHOR_FIELD, PROPERTY_ANCHOR_CENTRE)
    if anchor != PROPERTY_ANCHOR_BOTTOM_LEFT and PROPERTY_ANCHOR_FIELD in mapping:
        raise SymbolError(_message('Posizioni delle proprietà del simbolo non valide.',
                          '{properties}: unknown anchor {anchor}', properties=PROPERTIES_KEY,
                          anchor=repr(anchor)))
    result = PropertyPositions(anchor=anchor)
    for key, value in mapping.items():
        if key == PROPERTY_ANCHOR_FIELD:
            continue
        if key not in PROPERTY_KEYS:
            raise SymbolError(_message('Proprietà sconosciuta: {key}.', '{properties}: unknown property {key}',
                              properties=PROPERTIES_KEY, key=repr(key)))
        result[key] = _property_position(value, key)
    return result


def layout_symbol(pins: Iterable[SymbolPin], body=None, *, names_hidden: bool = False) -> SymbolLayout:
    """@brief Shared geometry for editor and export; every terminal is on the 100 mil grid.

    Custom offsets are y coordinates for left/right and x for top/bottom.
    The body stays centred; dimensions are multiples of two grid steps.

    @param pins The pins to place (normalized here).
    @param body Optional explicit (width, height) of the body, mm; None
        sizes the body from the pin counts and name lengths.
    @param names_hidden True when the symbol does not draw its pin names
        (`symbol_pin_names_hidden` of the rows, KiCad's `(pin_names (hide
        yes))`): an automatic body then skips the growth for meeting names
        (no name is drawn, none can meet) and keeps the first-step
        allowance, names included, so it is exactly the body every earlier
        version laid out. Ignored when `body` is given.
        CONTRACT CHANGED 2026-11-19 (review B, coordinator's decision): the
        automatic body of hidden names used to be sized from the pin counts
        alone, which shrank the body and moved the pins of EXISTING projects
        at their first opening («Simbolo non aggiornato» without any user
        action, wires broken by an update from the library in KiCad). Only
        «Disponi per funzione» (arrange by function, `arrange_by_function`),
        an explicit command that stores its body, sizes hidden names from
        the pin counts.
    @return The SymbolLayout with every positioned pin and the body size.
    @throws SymbolError When the pins do not validate, the body is not a
        pair of finite grid-aligned sizes within 10.16-1000 mm, a custom
        position or offset is invalid or off the grid, or pins share a
        connection point without being a legal stack (the message says
        what makes it illegal and names the pins). `NoRoomForPinError`
        (a SymbolError) when a pin placed by the automatic rows runs past
        the edge of a body of fixed size, or falls on the slot or the
        connection point of a pin placed by hand: on a fixed body always
        (never judged as a stack); on an automatic body when the two are
        not a legal stack, a legal one being drawn (SY-L3 of 2026-11-21,
        R3-L2 of its review).
    @note Pin stacks (KLC S4.3): several pins may share one connection
        point when they have the same name, angle and length, exactly one
        is visible, none is `no_connect` and the hidden ones have the
        visible pin's type (`pin_stack_problem`). Each stays a pin of its
        own with its own number, one per footprint pad: KiCad 9's
        `[1-4]` number notation on a single pin is deliberately not used.
    @note Automatic body size, in two steps. First the allowance every
        earlier version used: the width holds the longest left and the
        longest right name side by side, the height the longest top and
        bottom names end to end, one text size per character, and room for
        the pin counts. Then the body grows, to the grid, ONLY where two
        drawn names really meet, measured with KiCad's own advance of each
        text (`_name_extent`) and kept `NAME_CLEARANCE_MM` apart: a left
        and a right name on rows that touch (`_row_name_room`), a top or
        bottom name and a side row it crosses, a top and a bottom name in
        one column, or a name that would reach the opposite edge
        (`_vertical_name_room`). So an existing automatic layout keeps its
        size unless its texts collided, and an automatic layout never
        leaves two names on each other. Only the pins laid out by side
        count for the growth (a pin with a custom position may point
        anywhere) and only names that are drawn (not a hidden pin's, none
        with `names_hidden`, which therefore keeps the first step alone).
    """
    return _layout_symbol(pins, body, True, names_hidden)


#: The least distance, mm, an automatic body keeps between two drawn pin
#: names and between a name and the opposite body edge: KiCad's pin name
#: offset, the gap every name already keeps from its own edge. Two names
#: closer than this on both axes count as a real overlap and make the body
#: grow (`_row_name_room`, `_vertical_name_room`); nothing else does.
NAME_CLEARANCE_MM = PIN_NAME_OFFSET


def _name_extent(pin: SymbolPin) -> float:
    """The length a pin's name takes along its reading direction, mm: KiCad's own advance of the text.

    `core.kicad_text.kicad_advance_width` of the name at the pin's text size,
    the width the editor draws the text at and KiCad plots (markup
    characters not counted). An empty name takes none: KiCad writes it «~»
    and shows nothing.
    """
    if not pin.name:
        return 0.0
    return _kicad_text.kicad_advance_width(pin.name, pin_text_size_of(pin))


def _drawn_names(sides, spacing: float) -> dict:
    """{side: [(offset along the edge, name extent, half text size), ...]}, mm, of every name drawn on each side.

    The pins `_side_offsets` places (laid out by side, at the layout's own
    offsets), minus the hidden ones and the ones without a name: what the
    body sizing measures. Computed once per layout: each extent is a KiCad
    advance summed over the name's characters.
    """
    rows = max(len(sides['left']), len(sides['right']))
    columns = max(len(sides['top']), len(sides['bottom']))
    return {side: [(offset, extent, pin_text_size_of(pin) / 2)
                   for pin, offset in _side_offsets(sides, side, count, spacing, sign)
                   if not pin.hidden and (extent := _name_extent(pin))]
            for side, count, sign in (('left', rows, 1), ('right', rows, 1), ('top', columns, -1),
                                      ('bottom', columns, -1))}


def _row_name_room(drawn) -> float:
    """The half width the body needs so that the drawn left and right names stay clear, mm.

    `drawn` is `_drawn_names`. A left name runs from `PIN_NAME_OFFSET`
    inside the left edge towards
    the right, a right name the mirror. Two of them on rows whose texts are
    closer than `NAME_CLEARANCE_MM` vertically need the body width to hold
    both extents, both offsets and the clearance; a name alone needs its
    extent and `PIN_NAME_OFFSET` at both ends. 0 when there is no drawn name.
    """
    left = drawn['left']
    right = sorted(drawn['right'])
    room = max((extent / 2 + PIN_NAME_OFFSET for _offset, extent, _half in left + right), default=0.0)
    if not left or not right:
        return room
    # Only the right rows within reach of a left row are compared (bisect
    # on the sorted offsets): a symbol of hundreds of rows stays linear.
    offsets = [offset for offset, _extent, _half in right]
    widest = max(half for _offset, _extent, half in right)
    for row, extent, half in left:
        reach = half + widest + NAME_CLEARANCE_MM
        for other, other_extent, other_half in right[bisect_left(offsets, row - reach):
                                                     bisect_right(offsets, row + reach)]:
            if abs(row - other) < half + other_half + NAME_CLEARANCE_MM:
                room = max(room, (extent + other_extent + 2 * PIN_NAME_OFFSET + NAME_CLEARANCE_MM) / 2)
    return room


def _side_offsets(sides, side: str, count: int, spacing: float, sign: int = 1) -> list:
    """(pin, offset along the edge in mm) of the pins of `side` the layout places, as `_layout_symbol` places them.

    An explicit offset, else `sign * ((count // 2) - index) * spacing`, the
    index counting only the pins without a custom position (the layout's own
    rule: `sign` is 1 on a left/right edge and -1 on a top/bottom one). An
    offset that is not a finite number is the layout's to refuse, not read here.
    """
    placed = []
    for index, pin in enumerate(p for p in sides[side] if p.position is None):
        try:
            offset = sign * ((count // 2) - index) * spacing if pin.offset is None else float(pin.offset)
        except (TypeError, ValueError):
            continue
        if math.isfinite(offset):
            placed.append((pin, offset))
    return placed


def _vertical_name_room(drawn, half_width: float) -> float:
    """The half height the body needs so that the drawn top and bottom names stay clear, mm.

    `drawn` is `_drawn_names`. The names of top and bottom pins are written inside the body along the
    pin, i.e. vertically from their edge towards the centre, while the names
    of left and right pins are written on their rows from the edge inwards.
    Two names meet only where they are closer than `NAME_CLEARANCE_MM` on
    BOTH axes; every such meeting a taller body can undo sets a lower bound:
    - a vertical name and a row name it crosses: the strip the vertical name
      occupies (its text size wide) against the stretch the row name
      occupies from its edge (`PIN_NAME_OFFSET` plus `_name_extent`, for
      the given `half_width`); the vertical name must end
      `NAME_CLEARANCE_MM` beyond the row's text, so the edge stands at least
      the row's distance from the centre towards it, half the row's text
      height, the clearance, the name's extent and `PIN_NAME_OFFSET`;
    - a top name and a bottom name in one column: the height holds both
      extents, both offsets and the clearance;
    - a vertical name alone: its extent and `PIN_NAME_OFFSET` at both ends.
    0 when no top or bottom name is drawn. Names on ONE edge never meet a
    neighbour at the default text size (2.54 mm apart, 1.27 mm wide), and
    no body size could separate them if they did, so they set nothing.
    """
    top, bottom = drawn['top'], drawn['bottom']
    room = max((extent / 2 + PIN_NAME_OFFSET for _offset, extent, _half in top + bottom), default=0.0)
    if not top and not bottom:
        return room
    # The row names. A left name stretches from the left edge (+ offset) to
    # its inner end, a right name from its inner end to the right edge: the
    # outer end is the same for every row of a side, so whether a vertical
    # strip crosses a row depends on the row's inner end alone. Each side is
    # kept sorted by that inner end with the running maximum, for each edge,
    # of how far the row's text reaches towards it (its signed distance
    # from the centre plus half its height): a vertical name finds the rows
    # it crosses by bisection, so hundreds of rows stay cheap.
    outer = half_width - PIN_NAME_OFFSET
    left = sorted((-outer + extent, row, half) for row, extent, half in drawn['left'])
    right = sorted((outer - extent, row, half) for row, extent, half in drawn['right'])
    left_ends = [inner for inner, _row, _half in left]
    right_ends = [inner for inner, _row, _half in right]
    # Suffix maxima on the left (rows whose inner end lies beyond a point),
    # prefix maxima on the right (rows whose inner end lies before a point):
    # index 0 for the top edge, 1 for the bottom one.
    left_reach = [[-math.inf] * (len(left) + 1) for _ in range(2)]
    for index in range(len(left) - 1, -1, -1):
        _inner, row, half = left[index]
        for which, towards in enumerate((row, -row)):
            left_reach[which][index] = max(left_reach[which][index + 1], towards + half)
    right_reach = [[-math.inf] * (len(right) + 1) for _ in range(2)]
    for index, (_inner, row, half) in enumerate(right):
        for which, towards in enumerate((row, -row)):
            right_reach[which][index + 1] = max(right_reach[which][index], towards + half)
    for which, names in enumerate((top, bottom)):
        for offset, extent, half in names:
            # The strip the vertical name takes across, widened by the clearance.
            reach = half + NAME_CLEARANCE_MM
            crossed = -math.inf
            # Left rows: the strip starts right of the shared outer end and
            # ends left of the row's inner end.
            if offset + reach > -outer:
                crossed = max(crossed, left_reach[which][bisect_right(left_ends, offset - reach)])
            if offset - reach < outer:
                crossed = max(crossed, right_reach[which][bisect_left(right_ends, offset + reach)])
            if crossed > -math.inf:
                # The name ends the clearance beyond the farthest text it
                # crosses (a row on the far side of the centre asks for less).
                room = max(room, crossed + NAME_CLEARANCE_MM + extent + PIN_NAME_OFFSET)
    bottom = sorted(bottom)
    columns = [offset for offset, _extent, _half in bottom]
    widest = max((half for _offset, _extent, half in bottom), default=0.0)
    for offset, extent, half in top:
        window = half + widest + NAME_CLEARANCE_MM
        for other, other_extent, other_half in bottom[bisect_left(columns, offset - window):
                                                      bisect_right(columns, offset + window)]:
            if abs(offset - other) < half + other_half + NAME_CLEARANCE_MM:
                room = max(room, (extent + other_extent + 2 * PIN_NAME_OFFSET + NAME_CLEARANCE_MM) / 2)
    return room


def _on_grid_above(value: float, spacing: float) -> float:
    """`value` rounded UP to a multiple of `spacing`; 1e-9 keeps a value already on the grid from one step more through a float residue."""
    return math.ceil(value / spacing - 1e-9) * spacing


def _no_room_for(number, *, fixed_body: bool = True) -> NoRoomForPinError:
    """The refusal of pin `number`, placed by the automatic rows where they cannot hold it, with its remedy.

    `fixed_body` True: the body has a stored size and the rows do not fit
    its edge, or meet a placed pin. False: the body is sized automatically
    (it never lacks room for the rows), so the only cause is an automatic
    pin falling on the slot or point of a pin placed by hand; the message
    says so instead of claiming a fixed size (SY-L3 of 2026-11-21). The
    remedy is the same: «Ripristina disposizione» (restore the layout)
    drops the placements and lays every pin out again.
    """
    if not fixed_body:
        return NoRoomForPinError(_message(
            'Il pin {pin} viene disposto automaticamente nel punto di un pin posizionato a mano. Premi '
            '«Ripristina disposizione» e poi «Applica» nella scheda «Simbolo»: i pin '
            'vengono ridisposti su due colonne attorno a un corpo ridimensionato.',
            'Pin {pin} is laid out automatically on the point of a pin placed by hand. Press “Reset '
            'layout” and then “Apply” in the “Symbol” tab: the pins are laid out again in '
            'two columns around a resized body.',
            pin=number), number)
    return NoRoomForPinError(_message(
        'Il corpo del simbolo ha dimensioni fissate e non ha posto per il pin {pin}. Premi '
        '«Ripristina disposizione» e poi «Applica» nella scheda «Simbolo»: i pin '
        'vengono ridisposti su due colonne attorno a un corpo ridimensionato.',
        'The symbol body has a fixed size and no room for pin {pin}. Press “Reset layout” '
        'and then “Apply” in the “Symbol” tab: the pins are laid out again in '
        'two columns around a resized body.',
        pin=number), number)


#: Unit vector along which a pin's line runs from its connection point to
#: the body, by KiCad pin angle (y up, as in the symbol file).
_PIN_DIRECTIONS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def _pin_line(x: float, y: float, angle: int, length: float) -> tuple:
    """The line a pin draws, as `(key, low, high)`, mm.

    @param x X of the connection point, mm.
    @param y Y of the connection point, mm (Y up, as in the symbol file).
    @param angle KiCad pin angle, one of 0, 90, 180, 270.
    @param length Pin length, mm.
    @return `key` names the grid line the pin lies on (`('h', y)` for a
        horizontal pin, `('v', x)` for a vertical one, rounded to 0.1 um as
        the layout rounds its points); `low` and `high` are the ends of the
        pin along that line, `low <= high`.
    @note One definition for the layout's refusal
        (`_refuse_overlapping_lines`) and the free-slot search of
        `place_added_pins` (`_edge_occupancy`, `_free_slot`), so that a slot
        the search offers is never one the layout refuses (Q4-L5 of the
        2026-11-21 review).
    """
    dx, dy = _PIN_DIRECTIONS[angle]
    if dx:
        key, start, end = ('h', round(y, 4)), x, x + dx * length
    else:
        key, start, end = ('v', round(x, 4)), y, y + dy * length
    return key, min(start, end), max(start, end)


def _stretches_overlap(low: float, high: float, other_low: float, other_high: float) -> bool:
    """Whether two stretches of one grid line share a part longer than zero (0.1 um tolerance).

    @param low Start of the first stretch, mm.
    @param high End of the first stretch, mm (`low <= high`).
    @param other_low Start of the second stretch, mm.
    @param other_high End of the second stretch, mm (`other_low <= other_high`).
    @return True when they overlap; stretches that only touch end to end do not.
    """
    return min(high, other_high) - max(low, other_low) > 1e-7


def _overlapping_lines_error(first: str, second: str) -> SymbolError:
    """The refusal of two pins whose lines lie on each other, naming both pins.

    @param first Number of one pin, as text.
    @param second Number of the other pin, as text.
    @return A `SymbolError` whose message names the two pins in natural
        order and says that their lines overlap, with the remedy (move one of
        them or change its length).
    @note Q4-L6 of the 2026-11-21 review: the refusal said only «Due pin non
        possono occupare la stessa posizione» (two pins cannot occupy the same
        position), which named no pin and spoke of a position although the
        two connection points differ; the user could not tell which pins to
        move. Used by both checks that find such pins: the slot check of
        `_layout_symbol` (one slot, two lengths) and the geometric check of
        `_refuse_overlapping_lines`.
    """
    from kicadgen.core.pad_numbering import natural_key
    first, second = sorted((str(first), str(second)), key=natural_key)
    return SymbolError(_message(
        'Le linee dei pin {first} e {second} si sovrappongono: due pin non possono stare sulla stessa '
        'linea con punti di connessione diversi. Sposta uno dei due pin o cambiane la lunghezza.',
        'The lines of pins {first} and {second} overlap: two pins cannot lie on one line with different '
        'connection points. Move one of the two pins or change its length.',
        first=first, second=second))


def _refuse_overlapping_lines(positioned, spacing: float, automatic_pins, judge_stacks: bool,
                              fixed_body: bool) -> None:
    """Refuse two pins whose lines lie on each other while their connection points differ.

    @param positioned The `PositionedPin`s of the layout.
    @param spacing The pin grid, for `pin_length_of`.
    @param automatic_pins ids of the pins the automatic rows placed.
    @param judge_stacks False for the lenient readers (`row_stack_groups`).
    @param fixed_body True when the body has a stored size.
    @throws NoRoomForPinError When an automatic pin's line meets a placed
        pin's line (`judge_stacks` only), as the slot check of
        `_layout_symbol` refuses it.
    @throws SymbolError Otherwise, naming the two pins whose lines overlap
        (`_overlapping_lines_error`, Q4-L6 of the 2026-11-21 review).
    @note Review 2026-11-21, S3-F5: the slot check of `_layout_symbol` saw
        two pins on one line only when both were placed by side and offset;
        a free-position pin (`symbol_position`) lying over another pin's
        line without sharing its connection point was accepted, although
        KiCad draws the two lines as one. The rule is geometric, whatever
        placed the pins: same line (collinear), a common stretch longer
        than zero. Pins that share their connection point are left to the
        stack rule (`pin_stack_problem`, which also judges the angle and
        the length); lines that only touch end to end are not an overlap.
    """
    lines: dict = {}
    for item in positioned:
        key, low, high = _pin_line(item.x, item.y, item.angle, pin_length_of(item.pin, spacing))
        lines.setdefault(key, []).append((low, high, (item.x, item.y), item))
    for members in lines.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda member: member[0])
        for index, (low, high, point, item) in enumerate(members):
            for other_low, other_high, other_point, other in members[index + 1:]:
                if other_low >= high - 1e-7:
                    # Sorted by start: no later member reaches this line.
                    break
                if not _stretches_overlap(low, high, other_low, other_high) or point == other_point:
                    continue
                lone = [p.pin.number for p in (item, other) if id(p.pin) in automatic_pins]
                if judge_stacks and len(lone) == 1:
                    raise _no_room_for(lone[0], fixed_body=fixed_body)
                raise _overlapping_lines_error(item.pin.number, other.pin.number)


def _layout_symbol(pins: Iterable[SymbolPin], body, judge_stacks: bool, names_hidden: bool = False, *,
                   compact_hidden_names: bool = False) -> SymbolLayout:
    """The body of `layout_symbol`; `judge_stacks` False leaves pins that share a point unjudged.

    The lenient form is for readers that must know WHERE the pins of rows
    stand even when a coincidence among them is not a legal stack
    (`row_stack_groups`): everything else is validated as usual.
    `names_hidden` is `layout_symbol`'s. `compact_hidden_names` True (only
    `arrange_by_function`, an explicit command whose body is then stored as
    `symbol_body`) also drops the names from the first-step allowance when
    `names_hidden`, so the body is sized from the pin counts alone.
    """
    pins = normalize_pins(pins)
    spacing = PIN_GRID_MM
    sides = {side: [p for p in pins if p.side == side]
             for side in ('left', 'right', 'top', 'bottom')}
    # The first step (see `layout_symbol`): the allowance of every earlier
    # version, evaluated exactly as it always was so that an existing
    # automatic layout keeps its size to the float, hidden names included
    # (decision 2026-11-19, review B: shrinking it moved the pins of existing
    # projects at their first opening). Only the explicit arrangement leaves
    # undrawn names out (`compact_hidden_names`).
    compact = names_hidden and compact_hidden_names
    lengths = [0 if compact else max((len(p.name) for p in sides[side]), default=0)
               for side in ('left', 'right')]
    half_width = max(5.08, math.ceil((sum(lengths) * TEXT_SIZE + 5.08) / 5.08) * spacing,
                     math.ceil((max(len(sides['top']), len(sides['bottom'])) + 1) / 2) * spacing)
    # Top and bottom pin names are written inside the body along the pin,
    # i.e. vertically: they need body HEIGHT exactly as left/right names need
    # width, with the same text allowance (they used to be ignored, so a long
    # top name crossed the opposite edge or met the bottom names). Counted
    # only for the pins laid out here, which point at the body: a pin with a
    # custom position may point anywhere, and a hidden pin's name is not drawn.
    vertical_lengths = [0 if compact else
                        max((len(p.name) for p in sides[side] if p.position is None and not p.hidden), default=0)
                        for side in ('top', 'bottom')]
    half_height = max(5.08, math.ceil((max(len(sides['left']), len(sides['right'])) + 1) / 2) * spacing,
                      math.ceil((sum(vertical_lengths) * TEXT_SIZE + 5.08) / 5.08) * spacing)
    if not names_hidden and body is None:
        # The second step: grow, to the grid, only where drawn names really
        # meet, measured with KiCad's advance (the allowance above
        # under-counts wide characters and larger text sizes, and never
        # looked at top/bottom names crossing the side rows). The width
        # first: the row names' stretch across, which the height step
        # reads, depends on it; neither step moves a pin row. Skipped for an
        # explicit body, which replaces both sizes below, and for names that
        # are not drawn (`names_hidden`): they cannot meet, and skipping it
        # keeps such an automatic body exactly the one of every earlier version.
        drawn = _drawn_names(sides, spacing)
        half_width = max(half_width, _on_grid_above(_row_name_room(drawn), spacing))
        half_height = max(half_height, _on_grid_above(_vertical_name_room(drawn, half_width), spacing))
    if body is not None:
        if not isinstance(body, (list, tuple)) or len(body) != 2:
            raise SymbolError(_message('Dimensioni del corpo del simbolo non valide.', 'Invalid symbol body dimensions'))
        try:
            width, height = map(float, body)
        except (TypeError, ValueError):
            raise SymbolError(_message('Dimensioni del corpo del simbolo non valide.',
                              'Invalid symbol body dimensions')) from None
        for value in (width, height):
            if not math.isfinite(value) or value < 4 * spacing or value > 1000:
                raise SymbolError(_message('Le dimensioni del corpo del simbolo devono essere fra 10,16 e 1000 mm.',
                                  'Symbol body dimensions must be between 10.16 and 1000 mm'))
            if not math.isclose(value / (2 * spacing), round(value / (2 * spacing)), abs_tol=1e-7):
                raise SymbolError(_message('Il corpo del simbolo deve essere allineato alla griglia.',
                                  'Symbol body must align to the grid'))
        half_width, half_height = width / 2, height / 2
    positioned, occupied = [], {}
    # ids of the pins the automatic rows placed (no offset, no position), on
    # either body kind (SY-L3 of 2026-11-21); the lenient readers
    # (`judge_stacks` False) ignore them.
    automatic_pins = set()
    counters = dict.fromkeys(sides, 0)
    vertical_rows = max(len(sides['left']), len(sides['right']))
    horizontal_rows = max(len(sides['top']), len(sides['bottom']))
    for pin in pins:
        if pin.position is not None:
            if not isinstance(pin.position, (list, tuple)) or len(pin.position) != 2:
                raise SymbolError(_message('Posizione del pin non valida.', 'Invalid pin position'))
            try:
                x, y = map(float, pin.position)
            except (TypeError, ValueError):
                raise SymbolError(_message('Posizione del pin non valida.', 'Invalid pin position')) from None
            for value in (x, y):
                if not math.isfinite(value) or abs(value) > 1000 or not math.isclose(
                        value / spacing, round(value / spacing), abs_tol=1e-7):
                    raise SymbolError(_message('Il punto di connessione del pin deve stare sulla griglia da 2,54 mm.',
                                      'Pin connection must align to the grid'))
            angle = pin.angle
            if angle not in (0, 90, 180, 270):
                raise SymbolError(_message('Orientamento del pin non valido.', 'Invalid pin angle'))
            positioned.append(PositionedPin(pin, round(x, 4), round(y, 4), int(angle)))
            continue
        vertical = pin.side in ('left', 'right')
        count = vertical_rows if vertical else horizontal_rows
        index = counters[pin.side]
        counters[pin.side] += 1
        offset = ((count // 2) - index) * spacing
        if not vertical:
            offset = -offset
        if pin.offset is not None:
            try:
                offset = float(pin.offset)
            except (TypeError, ValueError):
                raise SymbolError(_message('Scostamento del pin non valido.', 'Invalid pin offset')) from None
        if not math.isfinite(offset) or not math.isclose(offset / spacing, round(offset / spacing), abs_tol=1e-7):
            raise SymbolError(_message('Il punto di connessione del pin deve stare sulla griglia da 2,54 mm.', 'Pin connection must align to the grid'))
        offset = round(offset, 4)
        if abs(offset) >= (half_height if vertical else half_width):
            if pin.offset is None and body is not None:
                # A pin the layout places by itself, on a body whose size is
                # FIXED (stored by the user, by «Disponi per funzione» or by a
                # composed symbol): the automatic rows do not fit the edge,
                # and only a new layout can give the pin a place. The remedy
                # is named because no other command of the editor works on a
                # symbol that does not lay out (D1 of 2026-11-20).
                raise _no_room_for(pin.number)
            raise SymbolError(_message('Il pin deve restare entro il lato del corpo.', 'Pin must remain inside its body edge'))
        # The outer end sits one pin length outside the body edge: with a
        # custom length it must still fall on the 100 mil grid (KLC S4.1),
        # which a length of 3.81 mm on a 2.54 mm edge would break.
        length = pin_length_of(pin, spacing)
        # Two pins on one slot of a side with the SAME length share their
        # connection point: a stack, judged below with every other shared
        # point. With different lengths their lines overlap while the
        # connection points differ, which is no stack at all.
        automatic = pin.offset is None
        if automatic:
            automatic_pins.add(id(pin))
        owner = occupied.setdefault((pin.side, offset), (length, automatic, pin.number))
        if owner[2] != pin.number or owner[:2] != (length, automatic):
            if judge_stacks and owner[1] != automatic and (
                    body is not None or not math.isclose(owner[0], length, abs_tol=1e-7)):
                # The automatic rows ran into a pin with an offset of its
                # own: the automatic pin has no room there, and the remedy
                # is the one above (review of H1, finding 5: the refusal
                # names the pin without a place). On a FIXED body always
                # (never a deliberate stack: the editor stacks pins only
                # after giving EVERY pin an offset). On an automatic body
                # only when the lengths differ: the two pins then share no
                # connection point and cannot be a stack at all; with equal
                # lengths they share it and the stack check below judges
                # them (R3-L2 of the 2026-11-21 re-review: a legal stack
                # stays accepted, an illegal one has no room).
                raise _no_room_for(pin.number if automatic else owner[2], fixed_body=body is not None)
            if not math.isclose(owner[0], length, abs_tol=1e-7):
                # One slot, two lengths: both lines start at the edge, so they
                # lie on each other with different connection points; the
                # refusal names the two pins (Q4-L6 of 2026-11-21).
                raise _overlapping_lines_error(owner[2], pin.number)
        x, y, angle = {
            'left': (-half_width - length, offset, 0),
            'right': (half_width + length, offset, 180),
            'top': (offset, half_height + length, 270),
            'bottom': (offset, -half_height - length, 90),
        }[pin.side]
        for value in (x, y):
            if not math.isclose(value / spacing, round(value / spacing), abs_tol=1e-7):
                raise SymbolError(_message('Il punto di connessione del pin deve stare sulla griglia da 2,54 mm.',
                                  'Pin connection must align to the grid'))
        positioned.append(PositionedPin(pin, round(x, 4), round(y, 4), angle))
    _refuse_overlapping_lines(positioned, spacing, automatic_pins, judge_stacks, body is not None)
    # Pins sharing a connection point are accepted only as a legal stack
    # (KLC S4.3, `pin_stack_problem`); anything else is refused with what
    # makes it illegal and the pins concerned.
    for group in pin_stacks(positioned) if judge_stacks else ():
        lone = [p.pin.number for p in group if id(p.pin) in automatic_pins]
        mixed = bool(lone) and len(lone) < len(group)
        if mixed and body is not None:
            # A pin the automatic rows of a FIXED body put on a placed pin's
            # point is no stack: it has no room (see the slot check above).
            raise _no_room_for(lone[0])
        problem = pin_stack_problem((p.pin.name, p.pin.electrical_type, p.pin.hidden, p.angle,
                                     pin_length_of(p.pin, spacing)) for p in group)
        if mixed and problem is not None:
            # On an automatic body an automatic pin meeting a placed one is
            # judged as a stack: legal (one name, one type, the others
            # hidden), it is drawn as before SY-L3; illegal, the automatic
            # pin has no room, and «make the names equal» would not apply to
            # a pin nobody placed (SY-L3 of 2026-11-21, R3-L2 of its review).
            raise _no_room_for(lone[0], fixed_body=False)
        if problem is not None:
            numbers = tuple(p.pin.number for p in group)
            raise PinStackError(_message(*_STACK_REFUSALS[problem], pins=', '.join(numbers)), problem, numbers)
    return SymbolLayout(half_width * 2, half_height * 2, spacing, spacing, tuple(positioned))


def row_stack_groups(rows) -> list[tuple[str, ...]]:
    """@brief The groups of pins that share one connection point, read from the ROWS.

    @param rows Project pin rows (dicts); never modified.
    @return A list of tuples of pin numbers (stripped strings), one per
        shared connection point, in row order; pins alone at their point are
        left out. [] for rows without pins.
    @note Unlike `pin_stacks` of a layout, this also answers for rows whose
        coincidence is NOT a legal stack (one member renamed, two visible
        pins...), which `layout_symbol` refuses: exactly the state in which
        a repair («Ripristina disposizione», restore the layout) must still
        know which pins were stacked. The pins are placed by the layout
        itself with the stack rule left unjudged. Only when the rows do not
        lay out for ANOTHER reason (a pin off the grid, an invalid name) the
        groups are read from the stored keys: an equal `symbol_position`,
        else an equal side, offset and length; a pin placed automatically
        then counts as alone.
    """
    rows = [row for row in rows if isinstance(row, dict)]
    try:
        pins, body = symbol_inputs(rows)
        placed = _layout_symbol(pins, body, False, symbol_pin_names_hidden(rows)).pins if pins else ()
        return [tuple(item.pin.number for item in group) for group in pin_stacks(placed)]
    except (ValueError, TypeError):
        pass
    groups: dict = {}
    for index, row in enumerate(rows):
        position = row.get('symbol_position')
        if isinstance(position, (list, tuple)) and len(position) == 2:
            key = ('at', repr(position[0]), repr(position[1]))
        elif row.get('symbol_offset') is not None:
            # Every stored value enters the key through `repr`: a damaged row
            # may hold a list or a dict in any of them, which cannot be hashed
            # (SY-L1 of the 2026-11-21 review), and this reader must still
            # answer for rows that do not lay out.
            key = ('side', repr(row.get('symbol_side', 'left')), repr(row.get('symbol_offset')),
                   repr(row.get('symbol_pin_length')))
        else:
            # Placed automatically: its point is not stored, so it is alone.
            key = ('auto', index)
        groups.setdefault(key, []).append(str(row.get('pin', '')).strip())
    return [tuple(group) for group in groups.values() if len(group) > 1]


def rows_without_orphan_stack_flags(previous_rows, rows) -> list:
    """@brief Rows in which no pin stays hidden only because of a stack it is no longer part of.

    @param previous_rows The rows the layout of `rows` derives from (before
        layout keys were dropped, replaced or carried over), or `rows`
        itself when there is no earlier state. Only `PIN_STACK_HIDDEN_KEY`
        and `PIN_STACK_SHOWN_KEY` are read from them, by pin number: a
        caller that keeps the declared attributes (`SYMBOL_PIN_ATTRIBUTE_KEYS`)
        and drops every other `symbol_*` key has dropped the provenance
        while keeping the hidden flag, and it is found again here.
    @param rows The rows to settle (dicts with `pin`); never modified.
    @return A new list in the order of `rows`. A row that needs no change is
        the given object; a changed row is a shallow copy of it.
        First, a group of pins sharing one connection point in `rows`
        (`row_stack_groups`) with NO visible pin left (its visible pin was
        removed, for example) gets one shown again, a deterministic choice:
        its first pin in row order that the stack had hidden
        (`PIN_STACK_HIDDEN_KEY`), shown with the key removed, as it was
        before stacking; when the stack hid none of them (every one hidden
        on purpose), its first pin, shown and marked `PIN_STACK_SHOWN_KEY`
        so that taking the stack apart hides it again.
        Then, for every pin whose hidden flag came from a stack
        (`PIN_STACK_HIDDEN_KEY` on its row or on its previous row):
        - still sharing its connection point and still hidden: the
          provenance key is set on the row (restored when it had been
          dropped);
        - alone at its point: `symbol_pin_hidden` and the provenance key are
          removed, so the pin is visible again, as it was before stacking.
        And for every pin shown only to stand for a stack
        (`PIN_STACK_SHOWN_KEY` on its row or on its previous row):
        - still sharing its point and visible: the key is set on the row;
        - alone at its point: hidden again (`symbol_pin_hidden`), the key
          removed, as the user had it before stacking;
        - stacked but hidden: the key is removed (nothing to restore).
        A pin hidden WITHOUT the provenance (the user's own «Pin nascosto»,
        hidden pin, choice) is otherwise never touched.
    @note Pure and idempotent. To be called wherever a layout is dropped or
        replaced outside the editor's own geometry commands: «Ripristina
        disposizione» (restore the layout), the composed relay symbol, a new
        analysis that keeps or strips the layout, the removal of pins.
    """
    def number_of(row):
        """The pin number of a row as every comparison here reads it."""
        return str(row.get('pin', '')).strip()
    rows = list(rows)

    def numbers_with(key):
        """The pin numbers carrying `key` on their row or on their previous row."""
        return {number_of(row) for source in (previous_rows, rows) for row in source
                if isinstance(row, dict) and row.get(key)}
    marked, shown = numbers_with(PIN_STACK_HIDDEN_KEY), numbers_with(PIN_STACK_SHOWN_KEY)
    hidden = {number_of(row) for row in rows if isinstance(row, dict) and row.get('symbol_pin_hidden')}
    # Nothing to settle without a provenance key, and no stack can lack its
    # visible pin while no pin is hidden: the layout below is skipped.
    if not marked and not shown and not hidden:
        return rows
    groups = row_stack_groups(rows)
    stacked = {number for group in groups for number in group}
    # The groups left without a visible pin: one is shown again (see @return).
    reveal, reveal_marked = set(), set()
    for group in groups:
        if all(number in hidden for number in group):
            chosen = next((number for number in group if number in marked), None)
            if chosen is not None:
                reveal.add(chosen)
            else:
                reveal_marked.add(group[0])
    if not marked and not shown and not reveal and not reveal_marked:
        return rows
    result = []
    for row in rows:
        number = number_of(row) if isinstance(row, dict) else None
        if number is None or number not in marked | shown | reveal | reveal_marked:
            result.append(row)
            continue
        settled = dict(row)
        if number in reveal:
            settled.pop('symbol_pin_hidden', None)
            settled.pop(PIN_STACK_HIDDEN_KEY, None)
        elif number in reveal_marked:
            settled.pop('symbol_pin_hidden', None)
            settled[PIN_STACK_SHOWN_KEY] = True
        elif number in marked:
            if number in stacked and row.get('symbol_pin_hidden'):
                settled[PIN_STACK_HIDDEN_KEY] = True
            else:
                settled.pop(PIN_STACK_HIDDEN_KEY, None)
                if number not in stacked:
                    settled.pop('symbol_pin_hidden', None)
        if number in shown and number not in reveal | reveal_marked:
            if number in stacked and not row.get('symbol_pin_hidden'):
                settled[PIN_STACK_SHOWN_KEY] = True
            else:
                settled.pop(PIN_STACK_SHOWN_KEY, None)
                if number not in stacked:
                    settled['symbol_pin_hidden'] = True
        result.append(row if settled == row else settled)
    return result


def lone_hidden_power_pins(layout: SymbolLayout) -> tuple[str, ...]:
    """@brief The hidden supply pins of a layout that are not part of a stack.

    @param layout A valid layout (`layout_symbol`).
    @return Their pin numbers in pin order: pins of `POWER_PIN_TYPES` that
        are hidden and alone at their connection point.
    @note Such a pin is written `(pin power_in ... (hide yes))`: invisible
        in the schematic, so nothing can be wired to it. It is legal (a user
        may hide a pin on purpose with «Pin nascosto», hidden pin) and its
        type is never rewritten: this only makes the state VISIBLE as a
        review item, whatever produced it.
    """
    stacked = {placed.pin.number for group in pin_stacks(layout.pins) for placed in group}
    return tuple(placed.pin.number for placed in layout.pins
                 if placed.pin.hidden and placed.pin.electrical_type in POWER_PIN_TYPES
                 and placed.pin.number not in stacked)


#: Row keys that carry the LAYOUT of the symbol and are dropped when a layout
#: is computed again («Ripristina disposizione» (restore the layout),
#: `arrange_by_function`); `symbol_side` is rewritten, not dropped. The
#: declared attributes (`SYMBOL_PIN_ATTRIBUTE_KEYS`), the drawn elements and
#: the shared display keys are not layout and stay. `PIN_STACK_HIDDEN_KEY` and
#: `PIN_STACK_SHOWN_KEY` are layout too but are not listed:
#: `arrange_by_function` keeps the stacks, and a caller that takes them apart
#: settles each key with the hidden flag it explains through
#: `rows_without_orphan_stack_flags`.
LAYOUT_ROW_KEYS = ('symbol_body', 'symbol_offset', 'symbol_position', 'symbol_angle', 'symbol_pin_length',
                   PROPERTIES_KEY)
#: The body side a pin stands on, by the angle it points into the body with.
_SIDE_OF_ANGLE = {0: 'left', 180: 'right', 270: 'top', 90: 'bottom'}


def pin_side(placed: PositionedPin) -> str:
    """@brief The body side a laid-out pin stands on, read from the angle it points into the body with.

    @param placed A pin of a layout (`SymbolLayout.pins`).
    @return 'left', 'right', 'top' or 'bottom'. A pin the user placed freely
        has a side too: the one its direction makes it look into (a pin
        pointing right stands on the left), the convention «Disponi per
        funzione» (arrange by function) reads.
    """
    return _SIDE_OF_ANGLE[placed.angle % 360]


#: Unit vector each pin angle points along, from the connection point into
#: the body (KiCad's convention: 0 points right, 90 up).
_PIN_DIRECTION = {0: (1, 0), 180: (-1, 0), 90: (0, 1), 270: (0, -1)}
#: Row keys that give a pin a place of its own: a row without any of them is
#: placed by the automatic rows of its side.
_PLACEMENT_KEYS = ('symbol_offset', 'symbol_position')
#: Order in which the sides are tried after a pin's own side is full: the
#: opposite column first (the two-column layout of every automatic symbol),
#: then the top and the bottom edge.
_SIDE_FALLBACK = {'left': ('left', 'right', 'top', 'bottom'), 'right': ('right', 'left', 'top', 'bottom'),
                  'top': ('top', 'bottom', 'left', 'right'), 'bottom': ('bottom', 'top', 'left', 'right')}


def _edge_occupancy(layout: SymbolLayout) -> tuple[set, set, dict]:
    """(slots, points, lines) taken by the pins of a layout.

    @param layout The layout of the pins placed so far.
    @return `slots` is the set {(side, offset)} of the body edge slots pins
        stand on; `points` the set {(x, y)} of every connection point;
        `lines` maps each grid line key of `_pin_line` to the list of
        `(low, high)` stretches the pins draw on it.
    @note A pin stands on the slot of an edge when its inner end lies on that
        edge within the body span: a pin placed freely elsewhere takes no
        slot, only its connection point and its line. Offsets and points are
        rounded to 0.1 um, as the layout rounds them. The lines are what the
        layout's overlap rule (`_refuse_overlapping_lines`) judges: a free pin
        lying on a slot's line without standing on it makes THAT slot
        unusable, and only that one (Q4-L5 of the 2026-11-21 review).
    """
    half_width, half_height = layout.width / 2, layout.height / 2
    slots, points, lines = set(), set(), {}
    for placed in layout.pins:
        points.add((round(placed.x, 4), round(placed.y, 4)))
        length = pin_length_of(placed.pin)
        # The layout only produces the four KiCad angles, so `_pin_line` can
        # index its table directly.
        key, low, high = _pin_line(placed.x, placed.y, placed.angle % 360, length)
        lines.setdefault(key, []).append((low, high))
        dx, dy = _PIN_DIRECTION.get(placed.angle % 360, (0, 0))
        x, y = round(placed.x + dx * length, 4), round(placed.y + dy * length, 4)
        side = pin_side(placed)
        if side in ('left', 'right') and math.isclose(abs(x), half_width, abs_tol=1e-6) \
                and (x < 0) == (side == 'left') and abs(y) < half_height:
            slots.add((side, y))
        elif side in ('top', 'bottom') and math.isclose(abs(y), half_height, abs_tol=1e-6) \
                and (y > 0) == (side == 'top') and abs(x) < half_width:
            slots.add((side, x))
    return slots, points, lines


def _row_pin_length(row, default: float = PIN_GRID_MM) -> float:
    """The length, mm, the layout draws the pin of `row` with: its own `symbol_pin_length`, else `default`.

    @param row One symbol row (a dict).
    @param default Length of a pin that declares none, mm (the layout's pin grid).
    @return The row's `symbol_pin_length`, rounded to 0.1 um as
        `normalize_pins` keeps it, when the layout accepts it
        (`_pin_length_accepted`: a number, not text, multiple of 1.27 mm up
        to 12.7 mm), else `default`.
    @note The same reading as the layout's (`pin_length_of` of the pin
        `symbol_inputs` builds from the row): the free-slot search of
        `place_added_pins` must judge a slot with the length the layout will
        draw there (RK2-L1 of the 2026-11-21 review: the search judged every
        new pin at the default length, offered a slot whose real connection
        point was another pin's, and the layout refused it). A value the
        layout refuses falls back to `default` here: the final layout then
        refuses the row with its own message.
    @note CONTRACT CHANGED (review of 2026-11-21, RL2-L3): text such as
        '3.81' and numbers off the 1.27 mm step such as 3.0 used to be read
        as lengths, which the layout refuses; the acceptance is now the
        layout's own test, shared with `normalize_pins`.
    """
    value = row.get('symbol_pin_length') if isinstance(row, dict) else None
    if value is None or not _pin_length_accepted(value):
        return float(default)
    return round(float(value), 4)


def _slot_line(layout: SymbolLayout, side: str, offset: float, length: float | None = None) -> tuple:
    """The line `(key, low, high)` of `_pin_line` a pin of `length` draws on slot `offset` of `side`.

    @param layout The layout whose body edges hold the slot.
    @param side 'left', 'right', 'top' or 'bottom'.
    @param offset Offset of the slot along its edge, mm.
    @param length Length of the pin, mm; None for the layout's default
        (`layout.pin_spacing`).
    @return The line, from the connection point (`_slot_point`) to the body edge.
    """
    length = layout.pin_spacing if length is None else float(length)
    x, y = _slot_point(layout, side, offset, length)
    angle = {'left': 0, 'right': 180, 'top': 270, 'bottom': 90}[side]
    return _pin_line(x, y, angle, length)


def _slot_point(layout: SymbolLayout, side: str, offset: float, length: float | None = None) -> tuple:
    """The connection point (x, y) of a pin of `length` on slot `offset` of `side`.

    @param layout The layout whose body edges hold the slot.
    @param side 'left', 'right', 'top' or 'bottom'.
    @param offset Offset of the slot along its edge, mm.
    @param length Length of the pin, mm; None for the layout's default
        (`layout.pin_spacing`). The connection point lies one pin length
        outside the edge, as `_layout_symbol` places it.
    @return The point, mm, rounded to 0.1 um as the layout rounds it.
    """
    reach = layout.pin_spacing if length is None else float(length)
    point = {'left': (-layout.width / 2 - reach, offset), 'right': (layout.width / 2 + reach, offset),
             'top': (offset, layout.height / 2 + reach), 'bottom': (offset, -layout.height / 2 - reach)}[side]
    return round(point[0], 4), round(point[1], 4)


def _free_slot(layout: SymbolLayout, side: str, occupancy=None, length: float | None = None) -> float | None:
    """The free offset of `side` a new pin of `length` takes, in reading order; None when the side is full.

    Reading order is the order of the automatic rows of a side
    (`_layout_symbol`): left and right edges from the top down (decreasing
    y, the symbol's Y axis points up), top and bottom edges from the left.
    The new pin goes on the first free slot PAST the last pin standing on
    the side, so that pins added in natural order continue the run below
    (or to the right of) the existing pins; only when the run reaches the
    end of the edge are the slots before it tried, from the start of the
    edge (SY-L2 of the 2026-11-21 review: walking the whole edge from the
    top put a new pin above the run on a body with headroom, and the
    right side read 5, 3, 4, 6). No pin that stands on the side moves, the
    offsets stay on the grid strictly inside the edge (never a corner),
    and the choice depends only on the occupancy (deterministic).
    A slot is free when no pin stands on it, its connection point is no
    other pin's, and the line a pin there would draw lies on no other pin's
    line (`_stretches_overlap`, the rule of `_refuse_overlapping_lines`):
    the search offers only slots the layout accepts. A line that blocks one
    slot blocks only that slot, and the walk goes on to the next one (Q4-L5
    of the 2026-11-21 review: a free pin lying on one slot's line made the
    added pin take that slot, the layout refused it and the whole placement
    gave up with «no room» although other slots were free).
    `occupancy` is `_edge_occupancy(layout)` kept up to date by the caller
    (each pin placed adds its slot, point and line), so that placing many
    pins does not lay the symbol out again for each of them; None reads it
    from `layout`.
    The connection point and the line are those of a pin of `length`, the
    length the layout will draw the new pin with (`_row_pin_length`): a
    longer pin reaches farther out, where another pin may already stand
    (RK2-L1 of the 2026-11-21 review).

    @param layout The layout of the pins placed so far.
    @param side 'left', 'right', 'top' or 'bottom'.
    @param occupancy `(slots, points, lines)` of `_edge_occupancy`, or None.
    @param length Length of the new pin, mm; None for the layout's default.
    @return The offset of the chosen slot, mm, or None when the side is full.
    """
    occupancy = _edge_occupancy(layout) if occupancy is None else occupancy
    offsets = _edge_offsets(layout, side)
    # The index, in reading order, of the last slot a pin stands on; -1 for
    # an empty side, where the walk simply starts at the beginning.
    last = max((index for index, offset in enumerate(offsets) if (side, offset) in occupancy[0]), default=-1)
    for offset in offsets[last + 1:] + offsets[:last + 1]:
        if _slot_is_free(layout, side, offset, occupancy, length):
            return offset
    return None


def _edge_offsets(layout: SymbolLayout, side: str) -> list:
    """The grid offsets of the slots of `side`, mm, in reading order (left/right from the top down, top/bottom from the left).

    @param layout The layout whose body edges hold the slots.
    @param side 'left', 'right', 'top' or 'bottom'.
    @return Offsets on the pin grid strictly inside the edge (never a corner).
    """
    spacing = layout.pin_spacing
    half = layout.height / 2 if side in ('left', 'right') else layout.width / 2
    steps = int(math.floor(half / spacing - 1e-9))
    offsets = [round(step * spacing, 4) for step in range(-steps, steps + 1)]
    if side in ('left', 'right'):
        offsets.reverse()
    return offsets


def _slot_is_free(layout: SymbolLayout, side: str, offset: float, occupancy, length: float | None) -> bool:
    """Whether a new pin of `length` may stand on slot `offset` of `side` given `occupancy` (the test of `_free_slot`).

    @param layout The layout whose body edges hold the slot.
    @param side 'left', 'right', 'top' or 'bottom'.
    @param offset Offset of the slot along its edge, mm.
    @param occupancy `(slots, points, lines)` of `_edge_occupancy`.
    @param length Length of the new pin, mm; None for the layout's default.
    @return True when no pin stands on the slot, its connection point is no
        other pin's and its line lies on no other pin's line.
    @note Monotone in `occupancy`: what `occupancy` refuses, any larger
        occupancy refuses too (`_slot_capacity` relies on it).
    """
    slots, points, lines = occupancy
    if (side, offset) in slots or _slot_point(layout, side, offset, length) in points:
        return False
    key, low, high = _slot_line(layout, side, offset, length)
    return not any(_stretches_overlap(low, high, other_low, other_high)
                   for other_low, other_high in lines.get(key, ()))


def _slot_capacity(layout: SymbolLayout, occupancy, lengths) -> int:
    """How many new pins, at most, can still find a free slot on the edges of `layout`.

    @param layout The layout of the pins that stay where they are.
    @param occupancy `(slots, points, lines)` of `_edge_occupancy(layout)`.
    @param lengths The lengths, mm, of the pins to place (None for the default).
    @return The number of slots of the four edges free (`_slot_is_free`) for
        at least one of `lengths` under `occupancy`.
    @note An upper bound, never an estimate: each pin placed takes a slot of
        its own and only adds to the occupancy, so a slot refused now is
        refused to every later pin of that length, and no more pins than
        this count can be placed (RL2-L1 of the 2026-11-21 review).
    """
    lengths = set(lengths)
    return sum(1 for side in ('left', 'right', 'top', 'bottom') for offset in _edge_offsets(layout, side)
               if any(_slot_is_free(layout, side, offset, occupancy, length) for length in lengths))


def _growth_axes(sides) -> tuple:
    """The body axes `place_added_pins` tries to grow, in order, when a pin trying `sides` finds no slot.

    @param sides The sides the pin tries, its own first (`_SIDE_FALLBACK`).
    @return `(1, 0)` (height first) for a pin of the left or right side,
        `(0, 1)` (width first) for one of the top or bottom side.
    """
    return (1, 0) if sides[0] in ('left', 'right') else (0, 1)


def _doomed_attempt_axes(layout: SymbolLayout, occupancy, tries, capacity: int | None = None) -> tuple | None:
    """The growth axes of a placement attempt that cannot place every pin, or None when it must be played out.

    @param layout The layout of the pins that stay where they are, on the
        body of the attempt.
    @param occupancy `(slots, points, lines)` of `_edge_occupancy(layout)`
        plus the pins this attempt has placed so far.
    @param tries `(sides, length)` of each pin still to place, in placing order.
    @param capacity Optional upper bound of how many of `tries` can still
        find a slot under `occupancy` (`_slot_capacity`, or that count less
        one per pin placed since); None counts it here.
    @return The axes (`_growth_axes`) the attempt would grow, when it is
        sure to fail and the pin it fails on is sure to have those axes;
        None otherwise (the attempt is played out pin by pin).
    @note Any upper bound keeps the answer exact: the argument below only
        needs «at most `capacity` pins can be placed». A looser bound only
        answers None more often.
    @note Exact, not a heuristic (RL2-L1 of the 2026-11-21 review): with
        `capacity` = `_slot_capacity`, at most that many pins can be placed,
        and each pin tries all four edges, so the first pin left without a
        slot has an index of at most `capacity`. When `capacity` is below
        the pin count and every pin up to that index has the same axes, the
        attempt fails with those axes whichever pin it fails on; the growth
        it then chooses depends only on the axes and the pins that stay. A
        placement whose pins have mixed axes in that range, or a body with
        room for all of them on paper, is played out pin by pin, and
        `place_added_pins` asks again, with the pins still to place and the
        occupancy of the pins placed so far, wherever the answer may have
        changed (N2-3 of 2026-11-22): playing the attempt to that pin is
        deterministic, so the remaining pins face exactly the state the full
        attempt would have reached.
    """
    if capacity is None:
        capacity = _slot_capacity(layout, occupancy, [length for _sides, length in tries])
    if capacity >= len(tries):
        return None
    axes = {_growth_axes(sides) for sides, _length in tries[:capacity + 1]}
    return axes.pop() if len(axes) == 1 else None


def _fixed_pins_clear_of(layout: SymbolLayout, width: float, height: float) -> bool:
    """Whether every pin with a free position stays outside a body of `width` x `height` mm (centred).

    A pin the user placed freely does not follow the body edges: a body
    grown under it would swallow its line. Each pin is an axis-aligned
    segment from its connection point to its inner end; it is clear when it
    does not enter the open interior of the body.
    """
    half_width, half_height = width / 2, height / 2
    for placed in layout.pins:
        if placed.pin.position is None:
            continue
        dx, dy = _PIN_DIRECTION.get(placed.angle % 360, (0, 0))
        length = pin_length_of(placed.pin)
        x0, y0 = placed.x, placed.y
        x1, y1 = x0 + dx * length, y0 + dy * length
        low_x, high_x, low_y, high_y = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        # Strictly inside on both axes (touching an edge is standing on it).
        crosses_x = low_x < half_width - 1e-6 and high_x > -half_width + 1e-6
        crosses_y = low_y < half_height - 1e-6 and high_y > -half_height + 1e-6
        if crosses_x and crosses_y:
            return False
    return True


#: Heuristic bound of the growth `place_added_pins` may give a body of FIXED
#: size: each side at most this many times its stored size. Not a law of
#: symbols (a 1 x 40 connector is forty times longer than wide): it only
#: stops a handful of new pads from stretching a stored proportion into a
#: strip (120 pads added to a 20.32 x 10.16 mm body made it 157.48 mm wide,
#: review of H1, 2026-11-20), where a fresh layout («Ripristina
#: disposizione», restore the layout) is the better tool. Chosen on no
#: particular symbol; asking the user (grow the body, or lay the pins out
#: again) would make it superfluous.
#: Consequences, declared (G10-4 of the 2026-11-21 review):
#: - it bounds the GROWTH of each side, not the pin count: a side holds
#:   about (2 x stored length) / 2.54 - 1 slots at most, so the number of
#:   pads that can still be added depends on the stored size;
#: - being relative, it is tightest on the smallest bodies: a 10.16 mm side
#:   (the layout's minimum) grows to 20.32 mm at most, seven slots, and a
#:   body of that size refuses after the fewest added pads;
#: - the width NEVER grows while left or right pins existed before the
#:   placement (they stand on the moving edges, `_edges_hold_pins`), nor the
#:   height while top or bottom pins did: on a two-column symbol only the
#:   height grows, whatever this bound says about the width;
#: - when no slot is left within it, nothing is half-placed: the layout
#:   refuses with `NoRoomForPinError`, whose message names the pin without
#:   a place and the remedy, «Ripristina disposizione» (restore the layout)
#:   then «Applica» (apply), which lays every pin out again around a body
#:   sized from the pin count. No physical criterion picks 2.0 over another
#:   factor, so the value is left as it was; only the question to the user
#:   above would remove it.
ADDED_PIN_GROWTH_LIMIT = 2.0


def _has_place(row) -> bool:
    """True when a row gives its pin a place of its own (an offset on its side or a free position)."""
    return any(row.get(key) is not None for key in _PLACEMENT_KEYS)


def two_column_side(rank: int, count: int) -> str:
    """@brief The side the symbol editor's two-column rule gives the pin of rank `rank` among `count` pins.

    @param rank Zero-based rank of the pin in natural pin order
        (`pad_numbering.natural_key`).
    @param count Number of pins the rule distributes.
    @return 'left' for the first half of the pins (the larger half when
        `count` is odd), 'right' for the rest.
    @note The ONE implementation of the rule (review of H2, 2026-11-20,
        finding 8): `SymbolTab.set_data` (default sides), «Ripristina
        disposizione» (restore the layout), `_editor_sides` and
        `place_added_pins` all call it, so the side a pin is drawn on and the
        side a new pin is placed on can never disagree.
    """
    return 'left' if rank < (count + 1) // 2 else 'right'


def _editor_sides(rows) -> list:
    """Copies of `rows` in natural pin order with the side the symbol editor gives a row without one.

    The editor's own rule (`SymbolTab.set_data`, `two_column_side`): the rows
    sorted by pin number, the first half of them on the left and the rest on
    the right; a row that names its side keeps it. The layout of these
    copies is the symbol the editor draws for `rows`.
    """
    from kicadgen.core.pad_numbering import natural_key
    ordered = sorted((dict(row) for row in rows), key=lambda row: natural_key(str(row.get('pin', '')).strip()))
    for rank, row in enumerate(ordered):
        row.setdefault('symbol_side', two_column_side(rank, len(ordered)))
    return ordered


def _drawing(rows, names_hidden: bool):
    """{number: PositionedPin} of `rows` as the editor draws them; {} when they declare no body or do not lay out."""
    try:
        pins, body = symbol_inputs(_editor_sides(rows))
        if body is None or not pins:
            return {}, None
        layout = _layout_symbol(pins, body, False, names_hidden)
    except ValueError:
        return {}, None
    return {placed.pin.number.strip(): placed for placed in layout.pins}, (float(body[0]), float(body[1]))


def pinned_rows(rows):
    """@brief Copies of symbol rows with the place the editor draws each automatic pin at made explicit.

    @param rows Symbol rows (dicts) on a body of fixed size; not modified.
    @return New rows in which every row without a place of its own gets the
        `symbol_side` and `symbol_offset` of the point the editor draws it at
        (`_editor_sides`); None when the rows declare no body or do not lay
        out (nothing can be pinned).
    @note Review of H3 (2026-11-20), finding 1: the automatic rows of a side
        are ordered by pin NUMBER, so the editor's drawing renumbered as rows
        (a pad renumbered 3 -> 9, a swap) laid the renamed pin out in another
        order and the evidence put it on another pin's point. Pinned first,
        a renumbering keeps every pin on the point the user saw.
    """
    source = [row for row in rows if isinstance(row, dict)]
    drawn, _body = _drawing(source, symbol_pin_names_hidden(source))
    if not drawn:
        return None
    result = []
    for row in source:
        copy = dict(row)
        placed = drawn.get(str(row.get('pin', '')).strip())
        if placed is not None and not _has_place(row):
            side = placed.pin.side
            copy['symbol_side'] = side
            copy['symbol_offset'] = placed.y if side in ('left', 'right') else placed.x
        result.append(copy)
    return result


def drawing_refused(rows) -> bool:
    """@brief Whether the symbol editor refuses to draw symbol rows: it shows an error, not pins.

    @param rows Symbol rows (dicts); not modified.
    @return True when the rows, with the sides the editor gives the rows
        without one (`_editor_sides`), do not lay out with the STRICT layout
        the editor and the export use (`layout_symbol`: no room for a pin on
        a fixed body, an automatic pin on a placed pin's slot that is not a
        legal stack, an illegal stack, two pin lines lying on each other
        without a common connection point (`_refuse_overlapping_lines`,
        S3-F5), inconsistent bodies, an invalid place); also True for a
        declared body with no pin. False for rows
        that lay out, and for rows without any pin on an automatic body
        (nothing to draw is no refusal). An automatic body never lacks room
        for the automatic rows (it grows with the pin count), so on it only
        the other causes answer True.
    @note Review of H7 (2026-11-20), finding 2: judged with the lenient
        reading (`pinned_rows`, which leaves shared points unjudged), rows
        whose automatic pin fell on the slot of a pin with an offset of its
        own counted as drawn while the editor raised `NoRoomForPinError`.
    @note CONTRACT CHANGED (2026-11-21, R3-L2 of the re-review): an
        automatic body is judged too. It always answered False, while
        `layout_symbol` refuses rows on it as well (an automatic pin meeting
        a hand-placed one without a legal stack, an illegal stack of placed
        pins): the answer and the editor disagreed, and such rows counted as
        a drawing.
    """
    source = [row for row in rows or () if isinstance(row, dict)]
    declared = any(row.get('symbol_body') is not None for row in source)
    try:
        pins, body = symbol_inputs(_editor_sides(source))
        if not pins:
            # A declared body with no pin to stand on it is refused, as it
            # always was; no pin on an automatic body is nothing to draw.
            return declared
        if declared and body is None:
            return True
        layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(source))
    except (TypeError, ValueError, IndexError):
        # SymbolError and NoRoomForPinError are ValueErrors.
        return True
    return False


def _stored_body_size(body):
    """[width, height] in mm of a stored `symbol_body`, or None when it is not a pair of finite numbers.

    The same reading as the layout's (`_layout_symbol`: a list or tuple of
    two values `float` accepts, both finite); the grid and the 10.16-1000 mm
    bounds stay the layout's, which refuses them with its own message. A
    mapping, a string or any other value is no size: indexing a mapping by
    0 raised KeyError (R3-L5 of 2026-11-21).
    """
    if not isinstance(body, (list, tuple)) or len(body) != 2:
        return None
    try:
        size = [float(body[0]), float(body[1])]
    except (TypeError, ValueError):
        return None
    return size if all(math.isfinite(value) for value in size) else None


def _same_body(first, second) -> bool:
    """Whether two (width, height) body sizes, mm, are the same to the layout's rounding."""
    return all(math.isclose(float(a), float(b), abs_tol=1e-6) for a, b in zip(first, second))


def _grown_from(drawn_body, body) -> bool:
    """Whether `drawn_body` is `body` grown as `place_added_pins` grows a body: no side smaller, none past its bound."""
    return all(float(b) - 1e-6 <= float(d) <= min(1000.0, ADDED_PIN_GROWTH_LIMIT * float(b)) + 1e-6
               for d, b in zip(drawn_body, body))


def _reference_drawing(rows, added, previous, same_pins, body, names_hidden: bool, rows_hold: bool) -> tuple:
    """({number: PositionedPin}, body) of the symbol as it was drawn before, and the body it was drawn on.

    The evidence, in order: the drawing `previous` (the symbol editor's
    applied rows of the same project) for the pins of `same_pins`; else, only
    when the automatic rows cannot hold every pin (`rows_hold` False), the
    rows without the pins in `added` (pads that had no row at all), as the
    editor drew them on `body`; ({}, body) when no evidence is left.

    CONTRACT CHANGED (review of H3, 2026-11-20, finding 2): the rows without
    the pins in `added` are a drawing nobody was shown when the automatic rows
    hold every pin (the editor then drew them all, the unrowed pads included):
    a project of before H1 whose footprint had pads without a pinout row moved
    its pins at load. They stand in for the earlier drawing only when the
    automatic rows refuse, i.e. when the editor showed the rows without the
    new pins and an error.

    CONTRACT CHANGED (review of H2, 2026-11-20, finding 1): a drawing on a
    body GROWN from `body` (no side smaller, none past the growth bound
    `ADDED_PIN_GROWTH_LIMIT`) is evidence too, with its own body: it is
    what an earlier `place_added_pins` showed for these rows before the
    growth reached the project file, and refusing it re-placed every
    automatic pin from scratch once the new pads were named. A drawing on a
    body that is smaller on a side, or grown past the bound, is another
    symbol and tells nothing.
    """
    if previous is not None:
        drawn, drawn_body = _drawing([row for row in previous if isinstance(row, dict)], names_hidden)
        if drawn and drawn_body is not None and _grown_from(drawn_body, body):
            wanted = None if same_pins is None else {str(number).strip() for number in same_pins}
            kept = {number: placed for number, placed in drawn.items() if wanted is None or number in wanted}
            if kept:
                return kept, list(drawn_body)
    if rows_hold:
        return {}, list(body)
    new = {str(number).strip() for number in added or ()}
    old = [row for row in rows if str(row.get('pin', '')).strip() not in new]
    if not old:
        return {}, list(body)
    drawn, drawn_body = _drawing(old, names_hidden)
    if drawn_body is None or not _same_body(drawn_body, body):
        return {}, list(body)
    return drawn, list(body)


def _moved_pins(layout: SymbolLayout, reference: dict) -> bool:
    """Whether a pin of the earlier drawing `reference` stands elsewhere (point or angle) in `layout`."""
    points = {placed.pin.number.strip(): (round(placed.x, 4), round(placed.y, 4), placed.angle % 360)
              for placed in layout.pins}
    return any(points.get(number) != (round(placed.x, 4), round(placed.y, 4), placed.angle % 360)
               for number, placed in reference.items())


def _edges_hold_pins(layout: SymbolLayout, axis: int, kept) -> bool:
    """Whether growing the body along `axis` (0 width, 1 height) would carry a kept pin with the edge it stands on.

    A pin placed by side and offset follows its edge: a wider body moves
    the left and right pins, a taller one the top and bottom pins. `kept`
    holds the numbers of the pins that existed before this placement; a pin
    placed by the same call has no earlier point to keep.
    """
    moving = ('left', 'right') if axis == 0 else ('top', 'bottom')
    return any(placed.pin.number.strip() in kept and placed.pin.position is None and placed.pin.side in moving
               for placed in layout.pins)


def place_added_pins(rows, added, *, previous=None, same_pins=None) -> list:
    """@brief Rows in which every pin without a place gets one on a body of fixed size, when the automatic rows cannot take it.

    @param rows The symbol rows (dicts) the editor is about to load: the
        stored rows plus a bare row (`pin`, `name`) for each pad the
        footprint gained; never modified.
    @param added Pin numbers of the rows that were just created for pads
        without any row: evidence of what is new when `previous` is None and
        the automatic rows cannot hold every pin.
    @param previous Optional rows of the symbol as it was last drawn (the
        symbol editor's applied rows of the SAME project), the evidence of
        where each pin stood; None when unknown.
    @param same_pins Optional numbers of the pins of `previous` that are
        still the same pins (the window passes the pins whose pad kept its
        number, `MainWindow._pins_of_the_drawing`); None trusts every pin of
        `previous`.
    @return Deep copies of the rows. UNCHANGED when the body is automatic
        (no `symbol_body`: it is sized from the pin counts and grows with
        them), when no pin lacks a place, when there is no earlier drawing
        (`previous` None) and the automatic rows hold every pin (they ARE the
        drawing the user saw), or when the rows lay out as the
        editor draws them (`_editor_sides`) with every pin of the earlier
        drawing at its point and on its body. Otherwise, on a body of fixed
        size, the rows without a place (no `symbol_offset`, no
        `symbol_position`) are settled: a pin the earlier drawing showed
        keeps that point (side and offset, or its free position), every
        other one gets an explicit `symbol_side` and `symbol_offset` on a
        free slot of the body edges.
    @note CONTRACT CHANGED (review of H2, 2026-11-20, finding 3; coordinator
        decision «pins already in the symbol never move when pads are
        added»): on a body of fixed size the pins of the earlier drawing keep
        their points even when the automatic rows would still hold every pin.
        The automatic rows of a side are centred on its pin count, so one
        more pin on a side shifted every pin of it by half a grid step (and
        moved the middle pin to the other column). A body without a stored
        size keeps re-flowing as before.
    @note CONTRACT CHANGED (review of H2, finding 1): the earlier drawing
        may stand on a body grown from the stored one (`_reference_drawing`):
        the pins keep their points on THAT body.
    @note CONTRACT CHANGED (review of H1, 2026-11-20, findings 1 and 4):
        the pins to place are chosen by STRUCTURE, the rows without a place,
        and only when the automatic rows refuse them. Chosen by the absence
        of a row, pads named in the «Pinout» table before the symbol was
        applied came back without a place and the symbol file was refused
        again; and every automatic layout that still worked was rewritten,
        moving pins of symbols written before H1.
    @note D1 of 2026-11-20: with a fixed body the automatic rows of a side
        are spaced by the number of pins on that side, pins with a free
        position included, so new pads push the first automatic pin past the
        edge. Free slots are tried on the pin's own side (the editor's
        two-column rule), then the opposite side, then the top and the
        bottom edge, each walked in reading order from the slot past its
        last pin, then from the start of the edge (`_free_slot`, SY-L2 of
        2026-11-21). A slot whose line lies on another pin's line is not
        free (the layout would refuse it), and it blocks only itself (Q4-L5
        of 2026-11-21).
    @note Growth (review of H1, finding 3): when no edge has a free slot the
        body grows by one grid step on each side of an axis, never moving a
        pin that existed before: an axis whose moving edges carry such a pin
        placed by side (`_edges_hold_pins`) or whose growth would swallow a
        freely placed pin (`_fixed_pins_clear_of`) is not grown, and no side
        grows past `ADDED_PIN_GROWTH_LIMIT` times its stored size (a declared
        heuristic) nor past the 1000 mm the layout accepts.
    @note CONTRACT CHANGED (review of 2026-11-21, RK2-M1): after a growth
        every pin this call places is laid out AGAIN on the grown body, from
        the first one; only the pins that existed before the call keep their
        points. The pins placed before the growth used to stay on their
        slots and, on a moving top or bottom edge, move outward with it
        without being checked against the free pins: the final layout
        refused the stack and nothing was placed although the grown body had
        room. The new pins now stand where a placement on the final body
        puts them, which may differ from where they stood before.
    @note RK2-L1 of 2026-11-21: a new row that carries its own
        `symbol_pin_length` is judged on each slot with that length
        (`_row_pin_length`), as the layout draws it: its connection point
        lies farther out, and a slot whose point or line meets another pin
        there is not free.
    @note RL2-L1 of 2026-11-21: an attempt that the free-slot count proves
        cannot place every pin is skipped and the body grows as that attempt
        would have grown it (`_doomed_attempt_axes`); only attempts that may
        succeed are played out pin by pin. Every placement and every refusal
        is the same as before, at a fraction of the cost (600 pads: about
        5 s before, a few tenths of a second after).
    @note N2-3 of 2026-11-22: the check is asked again during an attempt,
        with the pins still to place against the occupancy of the pins
        placed so far, so one first pin of the other axis no longer has the
        whole doomed attempt laid out (600 pads with the first naming the
        top: 5.6 s before, the same tenths of a second as the bare pads after).
    @note When the pins cannot all be placed, nothing is half-placed: the
        rows come back with only the pins of the earlier drawing kept at
        their points, so that the layout's refusal (`NoRoomForPinError`,
        with the remedy «Ripristina disposizione», restore the layout) names
        a pin that has no place, never an old one (finding 5); if that
        refusal would name another pin, the rows come back UNCHANGED.
    """
    from kicadgen.core.pad_numbering import natural_key
    source = [dict(row) for row in rows if isinstance(row, dict)]
    # ONE deepcopy call: rows sharing one graphics list keep sharing one copy
    # (a copy per row multiplied it by the pin count at every editor load).
    result = deepcopy(source)
    numbers = [str(row.get('pin', '')).strip() for row in result]
    if not numbers or len(numbers) != len(set(numbers)):
        return result
    names_hidden = symbol_pin_names_hidden(result)
    try:
        pins, body = symbol_inputs(_editor_sides(result))
        if body is None or not pins:
            return result
        stored = _stored_body_size(body)
    except (TypeError, ValueError, IndexError):
        return result
    if stored is None:
        # A damaged stored body (`{}`, a dict, one number, NaN ...): nothing
        # is placed and the rows come back unchanged, so the layout's own
        # refusal of the body («Dimensioni del corpo del simbolo non
        # valide», invalid body) is what the editor shows (R3-L5 of
        # 2026-11-21: a mapping raised KeyError out of here, which no
        # caller catches).
        return result
    unplaced = [row for row in result if not _has_place(row)]
    if not unplaced:
        # Every pin has a place of its own: nothing re-flows, and a refusal
        # is about something else (an offset out of its edge, an illegal
        # stack), not new pads.
        return result
    try:
        current = layout_symbol(pins, body, names_hidden=names_hidden)
    except ValueError:
        current = None
    if current is not None and previous is None:
        # No earlier drawing and the automatic rows hold every pin: what the
        # editor draws for these rows IS the drawing the user saw, so nothing
        # moves and nothing is placed (review of H3, finding 2: the rows
        # without the unrowed pads, a drawing never shown, moved the pins of
        # a project of before H1 and the load wrote them).
        return result
    reference, reference_body = _reference_drawing(result, added, previous, same_pins, stored, names_hidden,
                                                   current is not None)
    if current is not None and _same_body(reference_body, stored) and not _moved_pins(current, reference):
        # The automatic rows take every pin and no pin of the earlier
        # drawing moves: they keep doing so (finding 4 of H1, finding 3 of H2).
        return result
    unchanged = deepcopy(result)
    body = list(reference_body)
    kept_keys = {}
    for row in unplaced:
        placed = reference.get(str(row.get('pin', '')).strip())
        if placed is None:
            continue
        if placed.pin.position is not None:
            keys = {'symbol_position': [placed.x, placed.y], 'symbol_angle': placed.angle}
        else:
            side = placed.pin.side
            keys = {'symbol_side': side, 'symbol_offset': placed.y if side in ('left', 'right') else placed.x}
        kept_keys[str(row.get('pin', '')).strip()] = keys
        row.update(keys)
    to_place = sorted((row for row in unplaced if str(row.get('pin', '')).strip() not in kept_keys),
                      key=lambda item: natural_key(str(item.get('pin', '')).strip()))
    waiting = {str(row.get('pin', '')).strip() for row in to_place}
    kept = set(numbers) - waiting

    def give_up() -> list:
        """The rows with only the earlier drawing kept, when their refusal names a pin left without a place; else unchanged."""
        partial = deepcopy(unchanged)
        for row in partial:
            row.update(deepcopy(kept_keys.get(str(row.get('pin', '')).strip(), {})))
            if kept_keys and not _same_body(reference_body, stored):
                # The kept points stand on the body they were drawn on.
                row['symbol_body'] = list(reference_body)
        try:
            partial_pins, partial_body = symbol_inputs(_editor_sides(partial))
            layout_symbol(partial_pins, partial_body, names_hidden=names_hidden)
        except NoRoomForPinError as exc:
            if exc.pin.strip() in waiting:
                return partial
        except ValueError:
            pass
        return unchanged

    # The editor's two-column rule (`two_column_side`, shared with
    # `SymbolTab.set_data` and «Ripristina disposizione», restore the layout).
    ordered = sorted(numbers, key=natural_key)
    own_side = {number: two_column_side(index, len(ordered)) for index, number in enumerate(ordered)}
    # The rows that keep their place through this call: those that came with
    # one and the pins of the earlier drawing given back their points
    # (`kept_keys`). They are the only pins the body of each attempt is laid
    # out with, and no attempt moves them (RL2-L4 of the 2026-11-21 review:
    # the list each attempt also appended its new pins to was never read).
    staying_rows = [row for row in result if str(row.get('pin', '')).strip() not in waiting]
    # The side the editor gives each row without one, over ALL the rows (a
    # rank among a subset would put a row with an offset on another side).
    sides_of = {str(row.get('pin', '')).strip(): row['symbol_side'] for row in _editor_sides(result)}

    def as_drawn(item) -> dict:
        """`item` on the current body with the side the editor gives it."""
        extra = {} if 'symbol_side' in item else {'symbol_side': sides_of[str(item.get('pin', '')).strip()]}
        return dict(item, symbol_body=list(body), **extra)
    spacing = PIN_GRID_MM
    # What each row to place says by itself, read once: the side it names
    # (an attempt on a grown body starts from the rows as they came, not from
    # the slots an earlier attempt wrote into them) and the length the layout
    # will draw it with (RK2-L1 of 2026-11-21).
    # A side the row names is tried first; anything that is not a side name
    # (a damaged project file) falls back to the two-column rule.
    tries = []
    for row in to_place:
        number = str(row.get('pin', '')).strip()
        declared = row.get('symbol_side')
        sides = _SIDE_FALLBACK[declared if isinstance(declared, str) and declared in _SIDE_FALLBACK
                               else own_side[number]]
        tries.append((row, sides, _row_pin_length(row)))
    # What the doomed-attempt check reads of the pins still to place from
    # index i on, computed once (the rows never change across attempts):
    # `plan[i:]` their sides and lengths; `run_length[i]` how many pins from
    # i on share pin i's growth axes; `suffix_lengths[i]` the lengths among
    # them (the capacity of the pins still to place is counted over those
    # lengths only, a tighter upper bound than over every length).
    plan = [(sides, length) for _row, sides, length in tries]
    run_length = [1] * len(plan)
    suffix_lengths = [frozenset()] * len(plan)
    seen = frozenset()
    for index in range(len(plan) - 1, -1, -1):
        if index + 1 < len(plan) and _growth_axes(plan[index + 1][0]) == _growth_axes(plan[index][0]):
            run_length[index] = run_length[index + 1] + 1
        if plan[index][1] not in seen:
            seen = seen | {plan[index][1]}
        suffix_lengths[index] = seen
    # One attempt per body size. Every pin of `to_place` is laid out on the
    # body of the attempt; when one finds no free slot the body grows and the
    # NEXT attempt lays all of them out again on the grown body (RK2-M1 of
    # the 2026-11-21 review: the pins placed earlier in the same call on a
    # top or bottom edge moved outward with the growing edge, unchecked
    # against the free pins, and the final layout refused the whole
    # placement although the grown body had room). The pins that existed
    # before the call are never re-laid: growth spares them
    # (`_edges_hold_pins`, `_fixed_pins_clear_of`). Each attempt grows the
    # body by one grid step on a side, bounded by `ADDED_PIN_GROWTH_LIMIT`
    # and 1000 mm, so the loop ends.
    # An attempt that is sure to fail is not played out (RL2-L1 of the
    # 2026-11-21 review: re-laying every new pin at every growth cost growths
    # x pins x slots, 5 s for 600 pads, paid again at each editor load of a
    # refused placement): `_doomed_attempt_axes` gives the growth that
    # attempt would have chosen, so every outcome stays the same.
    while True:
        try:
            pins, _body = symbol_inputs([as_drawn(item) for item in staying_rows])
            # No pin placed before the call (every pin of the rows lacked a
            # place): the bare body, every slot free.
            layout = (_layout_symbol(pins, body, False, names_hidden) if pins
                      else SymbolLayout(body[0], body[1], spacing, spacing, ()))
        except ValueError:
            return give_up()
        # The occupancy of the pins that existed before the call; each pin
        # placed in this attempt adds its own slot, point and line.
        occupancy = _edge_occupancy(layout)
        axes = None
        # Upper bound of how many of the pins still to place can find a slot
        # (`_slot_capacity`). Each pin placed takes a slot that was counted
        # (free for its own length, which is among the lengths counted) and
        # only adds to the occupancy, so the true count drops by at least
        # one per pin placed: the bound drops by exactly one and stays an
        # upper bound without counting the slots again.
        bound = 0
        for index, (row, sides, length) in enumerate(tries):
            remaining = len(tries) - index
            # The check can only prove pins index.. doomed when fewer than
            # `run_length[index]` of them can be placed (the failing pin then
            # lies inside the run of pin index's axes) and fewer than all of
            # them. The slots are counted again only at the first pin and at
            # the start of a run of two pins or more that the bound does not
            # already settle: inside a run the count can only fall by the
            # pins placed, which the bound follows, and a run of one pin is
            # laid out as cheaply as it is checked (N2-3 of 2026-11-22: a
            # single pin of the other axis among the first pins switched the
            # shortcut off for the whole attempt, 600 pads in 5.6 s).
            settles = bound < min(run_length[index], remaining)
            if index == 0 or (run_length[index - 1] == 1 and run_length[index] > 1 and not settles):
                bound = _slot_capacity(layout, occupancy, suffix_lengths[index])
                settles = bound < min(run_length[index], remaining)
            if index == 0 or settles:
                axes = _doomed_attempt_axes(layout, occupancy, plan[index:], bound)
                if axes is not None:
                    break
            chosen = next(((side, offset) for side in sides
                           if (offset := _free_slot(layout, side, occupancy, length)) is not None), None)
            if chosen is None:
                axes = _growth_axes(sides)
                break
            row['symbol_side'], row['symbol_offset'] = chosen
            # `layout` holds only the pins of before the call, whose
            # positions this attempt never changes: the occupancy follows
            # each new pin with its slot, its point and its line at its
            # own length, the ones `_edge_occupancy` would read from the
            # new layout (Q4-L5, RK2-L1 of 2026-11-21).
            occupancy[0].add(chosen)
            occupancy[1].add(_slot_point(layout, *chosen, length))
            key, low, high = _slot_line(layout, *chosen, length)
            occupancy[2].setdefault(key, []).append((low, high))
            bound -= 1
        if axes is None:
            break
        # Every edge is full: grow the axis that gives the pin's own side
        # room (height for a left/right pin), else the other one, never
        # moving a pin that was there before (finding 3). `layout` holds
        # exactly those pins: the kept ones by side and the free ones.
        grown = None
        for axis in axes:
            candidate = list(body)
            candidate[axis] = round(candidate[axis] + 2 * spacing, 4)
            if candidate[axis] > min(1000.0, ADDED_PIN_GROWTH_LIMIT * stored[axis]) + 1e-6:
                continue
            if _edges_hold_pins(layout, axis, kept) or not _fixed_pins_clear_of(layout, *candidate):
                continue
            grown = candidate
            break
        if grown is None:
            return give_up()
        body = grown
    for row in result:
        row['symbol_body'] = list(body)
    try:
        pins, final_body = symbol_inputs(_editor_sides(result))
        layout_symbol(pins, final_body, names_hidden=names_hidden)
    except ValueError:
        return give_up()
    return result


#: Electrical types «Disponi per funzione» (arrange by function) places on
#: the right with the outputs: every type that only drives its net.
_OUTPUT_TYPES = ('output', 'tri_state', 'open_collector', 'open_emitter')
#: Order of the functional groups along each side, from the top of a
#: left/right side and from the left of a top/bottom one; one empty grid
#: step separates two groups that both hold pins (KLC S4.2: the pins of one
#: functional group adjacent, the groups told apart).
_ARRANGED_GROUPS = {
    'left': ('power', 'input', 'bidirectional', 'kept'),
    'right': ('power', 'output', 'bidirectional', 'kept'),
    'top': ('positive', 'kept'),
    'bottom': ('ground', 'negative', 'kept'),
}


@dataclass(frozen=True)
class FunctionArrangement:
    """@brief The result of `arrange_by_function`.

    @param rows The arranged copy of the rows.
    @param power_without_rail Numbers of the power pins that declare no
        supply rail (`PIN_RAIL_KEY`) and were therefore placed on a side
        instead of the top or the bottom, in row order.
    @param unconfirmed Numbers of the pins whose electrical type nobody
        confirmed: they kept their side, in row order.
    """
    rows: list
    power_without_rail: tuple
    unconfirmed: tuple


def arrange_by_function(rows, layout: SymbolLayout, unconfirmed=()) -> FunctionArrangement:
    """@brief Arrange the pins of a box symbol by their DECLARED electrical function (KLC S4.2).

    @param rows Project pin rows in row order; never modified.
    @param layout The current layout of exactly these rows (`layout_symbol`
        of `symbol_inputs(rows)`): it says which side each pin stands on
        now and which pins are stacked.
    @param unconfirmed Numbers of the pins whose electrical type was never
        confirmed (a default, or a type whose proof was revoked).
    @return A `FunctionArrangement`: the rows with `symbol_side`,
        `symbol_offset` and `symbol_body` rewritten and the other
        `LAYOUT_ROW_KEYS` dropped (positions, angles, pin lengths, property
        positions: Reference and Value follow the new body), every other key
        kept, plus the pins the caller must tell the user about.
    @throws SymbolError When the arranged pins do not lay out.
    @note Placement, by declared attributes only, never by a pin name:
        - `input`: left;
        - `output`, `tri_state`, `open_collector`, `open_emitter`: right;
        - `power_in`, `power_out` with a declared rail (`PIN_RAIL_KEY`):
          `positive` at the top, `ground` and `negative` at the bottom;
          without a rail the polarity is unknown, so the pin stays on a
          side, first of it: `power_in` left, `power_out` right (it drives
          its net like the outputs);
        - `bidirectional`: left or right. The type says nothing about a
          side, so this is a BALANCE choice and nothing else: the whole
          group goes to the side with fewer pins when it fits there without
          making that side longer than the other one (ties: right);
          otherwise it is split in row order, the first pins left and the
          rest right, so that the two sides end level;
        - `passive`, `unspecified`, `free`, `no_connect` and every pin of
          `unconfirmed`: the type does not say where the pin belongs, so it
          keeps the side it stands on (read from its angle), after the
          placed groups.
        Inside a group the row order is kept. A stack moves as one pin: its
        visible pin is classified and the hidden ones follow it.
    """
    from copy import deepcopy
    rows = deepcopy(list(rows))
    unconfirmed = {str(number) for number in unconfirmed}
    members = {placed.pin.number: (placed.pin.number,) for placed in layout.pins}
    followers = set()
    for group in pin_stacks(layout.pins):
        holder = next((placed for placed in group if not placed.pin.hidden), group[0])
        members[holder.pin.number] = tuple(placed.pin.number for placed in group)
        followers.update(placed.pin.number for placed in group if placed is not holder)
    by_number = {str(row.get('pin', '')).strip(): row for row in rows}
    groups = {side: {name: [] for name in names} for side, names in _ARRANGED_GROUPS.items()}
    bidirectional, without_rail, kept_unconfirmed = [], [], []
    for placed in layout.pins:
        number = placed.pin.number
        if number in followers:
            continue
        kind = placed.pin.electrical_type
        if number in unconfirmed:
            kept_unconfirmed.extend(members[number])
            groups[_SIDE_OF_ANGLE[placed.angle]]['kept'].append(number)
        elif kind == 'input':
            groups['left']['input'].append(number)
        elif kind in _OUTPUT_TYPES:
            groups['right']['output'].append(number)
        elif kind in POWER_PIN_TYPES:
            rail = pin_rail_of(by_number.get(number))
            if rail == 'positive':
                groups['top']['positive'].append(number)
            elif rail is not None:
                groups['bottom'][rail].append(number)
            else:
                without_rail.extend(members[number])
                groups['left' if kind == 'power_in' else 'right']['power'].append(number)
        elif kind == 'bidirectional':
            bidirectional.append(number)
        else:
            groups[_SIDE_OF_ANGLE[placed.angle]]['kept'].append(number)
    # The bidirectional pins: a balance choice (see the note). The counts are
    # the pins already on each side, before the bidirectional ones.
    left, right = (sum(len(pins) for pins in groups[side].values()) for side in ('left', 'right'))
    if min(left, right) + len(bidirectional) <= max(left, right):
        groups['left' if left < right else 'right']['bidirectional'] = bidirectional
    else:
        to_left = min(len(bidirectional), max(0, (left + right + len(bidirectional)) // 2 - left))
        groups['left']['bidirectional'] = bidirectional[:to_left]
        groups['right']['bidirectional'] = bidirectional[to_left:]
    # One layout decides positions and body, the same `layout_symbol` that
    # draws and writes the symbol: the holders in group order, with a
    # nameless spacer pin standing for the empty step between two groups.
    originals = {placed.pin.number: placed.pin for placed in layout.pins}
    sequence, spacers = [], set()
    for side, names in _ARRANGED_GROUPS.items():
        filled = [groups[side][name] for name in names if groups[side][name]]
        for index, group in enumerate(filled):
            if index:
                spacer = f'spacer{len(spacers)}'
                while spacer in originals or spacer in spacers:
                    spacer += '_'
                spacers.add(spacer)
                sequence.append(SymbolPin(spacer, '', 'passive', side))
            sequence.extend(replace(originals[number], side=side, offset=None, position=None, angle=None,
                                    length=None) for number in group)
    # A symbol that does not draw its pin names reserves no room for them:
    # only this explicit command sizes them from the pin counts alone (the
    # body is stored, `symbol_body`, so no automatic layout changes size).
    names_hidden = symbol_pin_names_hidden(rows)
    arranged = _layout_symbol(sequence, None, True, names_hidden, compact_hidden_names=True)
    body = [arranged.width, arranged.height]
    for placed in arranged.pins:
        if placed.pin.number in spacers:
            continue
        side = placed.pin.side
        for number in members[placed.pin.number]:
            row = by_number[number]
            for key in LAYOUT_ROW_KEYS:
                row.pop(key, None)
            row['symbol_side'] = side
            # `+ 0.0` turns the -0.0 of a centred top/bottom pin into 0.0.
            row['symbol_offset'] = round(placed.y if side in ('left', 'right') else placed.x, 4) + 0.0
    for row in rows:
        row.pop(PROPERTIES_KEY, None)
        row['symbol_body'] = list(body)
    # The arranged rows must be a valid symbol on their own: refused here,
    # as a whole, rather than handed over half-valid.
    layout_symbol(*symbol_inputs(rows), names_hidden=names_hidden)
    order = {placed.pin.number: index for index, placed in enumerate(layout.pins)}
    return FunctionArrangement(rows, tuple(sorted(without_rail, key=order.__getitem__)),
                               tuple(sorted(kept_unconfirmed, key=order.__getitem__)))


#: Quoting and number formatting are the shared ones of `core.sexpr`, so a
#: symbol file escapes the same characters and writes the same digits as a
#: footprint file (review 2026-10-27, G3/G5: the former private copies wrote
#: `-0` for a centred pin and escaped only `\` and `"`). The old names stay
#: for the callers written against them.
_quote = quote
_num = format_number


def serialize_symbol(name: str, pins: Iterable[SymbolPin], *,
                     footprint: str = '', reference: str = 'U', body=None, graphics=None,
                     metadata: SymbolMetadata | None = None, properties=None,
                     pin_names_hidden: bool = False, fields=()) -> str:
    """@brief Return a KiCad 10 symbol library (format 20251024) with one single-unit symbol.

    @param name Symbol name, also the Value property; no library separator.
    @param pins Pins with identities and electrical roles; see `layout_symbol`.
        Each `SymbolPin.alternates` item becomes an `(alternate "NAME" <type>
        <style>)` form after the pin number (KiCad 10 syntax, verified loading
        with kicad-cli 10). `SymbolPin.graphic_style` is written after the
        electrical type of the pin and of its alternates; the default
        `line` gives the file written before the style existed, byte for byte.
        Pins sharing a connection point are written as a KLC S4.3 stack,
        one `(pin ...)` form each with its own number: the hidden pins of a
        stack under a visible `power_in`, `power_out` or `output` pin are
        written `passive` (`stack_written_types`).
    @param footprint Footprint reference «Library:Name» (hidden property).
    @param reference Designator prefix, letters only; ignored when `metadata`
        is given (its `reference` wins).
    @param body Optional explicit body size in mm, see `layout_symbol`.
    @param graphics Placed glyph records (`symbol_glyphs.instance_from_glyph`)
        and wires drawn inside the body, after the body rectangle; None or []
        for none. Wire points anchored to pins or element terminals are
        exported at their resolved position (`symbol_glyphs.pin_inner_ends`).
    @param metadata Library metadata (description, keywords, datasheet,
        footprint filters) written as hidden properties; the empty keyword
        and filter properties are left out, as KiCad itself does.
    @param properties Chosen positions of the visible properties, {key: (x, y)}
        mm in symbol coordinates (`symbol_property_positions`); a key left
        out takes its `default_property_positions` place. A
        `PropertyPositions` states whether its points are bottom-left
        anchors or text centres; a plain mapping holds centres. None for none.
    @param pin_names_hidden True writes `(pin_names (offset 0.508) (hide yes))`:
        the names are kept on the pins but not drawn, as KiCad's relay
        symbols do (`symbol_pin_names_hidden` of the rows). Without an
        explicit `body` the automatic body is the one every earlier version
        wrote (`layout_symbol`'s `names_hidden`: no growth for meeting
        names, the first-step allowance kept).
    @param fields The user's own fields (`SymbolField`, `symbol_fields` of the
        rows), written in the given order after the standard properties as
        `(property "Name" "Value" (at x y 0) ...)`, `(hide yes)` unless
        visible (`custom_field_positions` places the visible ones). Names
        and values are validated (`validate_symbol_fields`) and quoted like
        every other property. None or () writes no field: the text is then
        byte-identical to the one written before fields existed.
    @return The `.kicad_sym` text, newline-terminated.
    @note A Reference or Value the user placed is written with
        `(justify left bottom)` at its bottom-left anchor (`property_anchors`;
        chosen centres stored before 2026-10-16 are converted with KiCad's
        own text geometry). CONTRACT CHANGED 2026-10-17 (user, «Predefinito
        centrato»): an unmoved one is written centred, without justify, at
        its `default_property_positions` centre, so it stays centred whatever
        Value the schematic shows.
    @throws SymbolError (a ValueError) On an invalid name, reference,
        metadata or geometry; `localized()` gives the translated message.
        A name holding a character of SYMBOL_NAME_ILLEGAL_CHARACTERS or a
        control character is refused.
    @note Layout: one form per line with KiCad's 100 mil grid coordinates;
        KiCad accepts any whitespace, so the file reads back like one saved
        by the symbol editor. The body rectangle and the pin texts follow
        the KLC defaults (stroke 0.254 mm, background fill, 1.27 mm fonts).
    """
    name = _text(name, _label('Nome del simbolo', 'Symbol name'), required=True)
    illegal = ''.join(c for c in SYMBOL_NAME_ILLEGAL_CHARACTERS if c in name)
    if illegal:
        raise SymbolError(_message('Nome del simbolo: non può contenere {characters} (KiCad non caricherebbe la libreria).',
                          'Symbol name must not contain {characters} (the library separator (:) or a '
                          'character KiCad refuses to load).', characters=' '.join(illegal)))
    footprint = _text(footprint, _label('Footprint', 'Footprint'))
    if metadata is None:
        metadata = SymbolMetadata(reference=reference)
    elif not isinstance(metadata, SymbolMetadata):
        raise SymbolError(_message('Metadati del simbolo non validi.', 'metadata: expected SymbolMetadata'))
    reference = _reference_prefix(metadata.reference)
    description = _single_line(metadata.description, _label('Descrizione', 'Description'))
    keywords = _single_line(metadata.keywords, _label('Parole chiave', 'Keywords'))
    datasheet = _datasheet(metadata.datasheet)
    fp_filters = _single_line(metadata.fp_filters, _label('Filtri footprint', 'Footprint filters'))
    fields = validate_symbol_fields(fields)
    # The same body the editor draws, with the same hidden-names rule.
    layout = layout_symbol(pins, body, names_hidden=bool(pin_names_hidden))
    w, h = layout.width / 2, layout.height / 2
    effects = '(effects (font (size 1.27 1.27)))'
    lines = [f'(kicad_symbol_lib (version {SYMBOL_FORMAT_VERSION}) (generator "kicadgen") '
             f'(generator_version {_quote(SYMBOL_GENERATOR_VERSION)})',
             f'  (symbol {_quote(name)}',
             '    (exclude_from_sim no) (in_bom yes) (on_board yes) (in_pos_files yes)',
             '    (duplicate_pin_numbers_are_jumpers no)',
             '    (pin_names (offset 0.508) (hide yes))' if pin_names_hidden
             else '    (pin_names (offset 0.508))']
    chosen = PropertyPositions(anchor=getattr(properties, 'anchor', PROPERTY_ANCHOR_CENTRE))
    for key, value in (properties or {}).items():
        if key not in PROPERTY_KEYS:
            raise SymbolError(_message('Proprietà sconosciuta: {key}.', 'properties: unknown property {key}', key=repr(key)))
        chosen[key] = _property_position(value, key)
    positions = property_anchors(layout, property_texts(reference, name), chosen)
    visible = [('Reference', reference), ('Value', name)]
    hidden = [('Footprint', footprint), ('Datasheet', datasheet), ('Description', description)]
    if keywords:
        hidden.append(('ki_keywords', keywords))
    if fp_filters:
        hidden.append(('ki_fp_filters', fp_filters))
    centres = default_property_positions(layout)
    # A property the user placed is anchored at its bottom-left corner, like
    # the drawn texts (user, 2026-10-16): KiCad starts the text exactly at
    # the point the editor shows. An unmoved one stays a centred KiCad text
    # at its default centre (user, 2026-10-17, «Predefinito centrato»): the
    # schematic shows the Value the user types, of any width, and a centred
    # text stays centred over the body. Hidden ones keep the plain effects.
    entries = [(key, value, positions[key] if key in chosen else centres[key], key in chosen, False)
               for key, value in visible]
    entries += [(key, value, (0.0, 0.0), False, True) for key, value in hidden]
    # The user's fields last, in their order: a hidden one at the origin like
    # the hidden properties above, a visible one centred at its place in the
    # column above the visible properties (`custom_field_positions`).
    placed = custom_field_positions(layout, fields, {key: positions[key] for key in chosen})
    entries += [(field.name, field.value, at, False, not field.visible) for field, at in zip(fields, placed)]
    anchored_effects = '(effects (font (size 1.27 1.27)) (justify left bottom))'
    for key, value, (x, y), anchored, hide in entries:
        flags = '(show_name no) (do_not_autoplace no)' + (' (hide yes)' if hide else '')
        lines.append(f'    (property {_quote(key)} {_quote(value)} (at {_num(x)} {_num(y)} 0) {flags} '
                     f'{anchored_effects if anchored else effects})')
    lines.extend((f'    (symbol {_quote(name + "_0_1")}',
                  f'      (rectangle (start {_num(-w)} {_num(h)}) (end {_num(w)} {_num(-h)})',
                  '        (stroke (width 0.254) (type default)) (fill (type background)))'))
    if graphics:
        from .symbol_glyphs import pin_inner_ends, serialize_graphics, validate_instances
        lines.extend(serialize_graphics(validate_instances(graphics), pin_ends=pin_inner_ends(layout)))
    lines.extend(('    )', f'    (symbol {_quote(name + "_1_1")}'))
    written_types = stack_written_types(layout.pins)
    for item in layout.pins:
        pin = item.pin
        size = _num(pin_text_size_of(pin))
        pin_effects = f'(effects (font (size {size} {size})))'
        hide = ' (hide yes)' if pin.hidden else ''
        # Alternates follow the number inside the pin, as KiCad 10 writes them
        # (`(alternate "NAME" <type> <shape>)`, e.g. its Analog_ADC library);
        # each takes the pin's own type and its own graphic style (the plain
        # «line» unless the user declared another, `PIN_GRAPHIC_STYLES`).
        style = pin_graphic_style_of(pin)
        # The declared type, except the hidden pins of a stack under a
        # visible supply or output pin: `passive`, as KLC S4.3 and KiCad's
        # own libraries write them (`stack_written_types`).
        written_type = written_types[pin.number]
        pin_lines = [f'      (pin {written_type} {style} (at {_num(item.x)} {_num(item.y)} {item.angle}) '
                     f'(length {_num(pin_length_of(pin, layout.pin_length))}){hide}',
                     f'        (name {_quote(pin.name or "~")} {pin_effects})',
                     f'        (number {_quote(pin.number)} {pin_effects})']
        pin_lines += [f'        (alternate {_quote(alternate)} {written_type} {style})'
                      for alternate in pin.alternates]
        # The pin form closes on its last line, as before alternates existed.
        pin_lines[-1] += ')'
        lines.extend(pin_lines)
    lines.extend(('    )', '    (embedded_fonts no)', '  )', ')', ''))
    return '\n'.join(lines)


def export_symbol(path: str | Path, name: str, pins: Iterable[SymbolPin], *,
                  footprint: str = '', reference: str = 'U', body=None, graphics=None,
                  metadata: SymbolMetadata | None = None, properties=None,
                  pin_names_hidden: bool = False, fields=()) -> Path:
    """@brief Validate before touching disk and atomically replace an explicitly chosen file.

    @param path Destination .kicad_sym path; parent folders are created.
    @param name Symbol name.
    @param pins The symbol pins, see `serialize_symbol`.
    @param footprint Footprint property value ("" when none).
    @param reference Reference designator prefix.
    @param body Optional explicit body size, see `layout_symbol`.
    @param graphics Placed glyph records, see `serialize_symbol`.
    @param metadata Library metadata, see `serialize_symbol`.
    @param properties Chosen positions of the visible properties, see `serialize_symbol`.
    @param pin_names_hidden Pin names kept but not drawn, see `serialize_symbol`.
    @param fields The user's own fields, see `serialize_symbol`.
    @return The written path.
    @throws ValueError When the symbol does not validate; the file is untouched.
        A SymbolError too for a name holding a character KiCad mis-handles in
        a symbol name (`core.output_names.KICAD_UNSAFE_NAME_CHARACTERS`, «%»).
    @throws OSError When the temporary file cannot be written or moved in place.
    @note The «%» guard is here, at the writer of the library file, and not
        in `serialize_symbol`: kicad-cli 10 crashes on every read of such a
        symbol, so no file the program writes may hold one (review
        2026-11-16, R11-7), while the component check still serialises such
        a name in memory to tell the user which read fails and why.
    """
    unsafe = kicad_unsafe_characters(name)
    if unsafe:
        raise SymbolError(_message(
            'Il nome del componente non può contenere «{characters}»: KiCad legge questo carattere nei '
            'nomi di footprint e simboli come un codice di formato e si chiude.',
            'The component name cannot contain «{characters}»: KiCad reads this character in footprint '
            'and symbol names as a format code and closes.', characters=' '.join(unsafe)))
    text = serialize_symbol(name, pins, footprint=footprint, reference=reference, body=body,
                            graphics=graphics, metadata=metadata, properties=properties,
                            pin_names_hidden=pin_names_hidden, fields=fields)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + target.name + '.', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
        replace_file(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return target
