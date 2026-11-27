"""@brief Names of the undo steps and the history of the project parameters («Modifica» menu, item 20).

@details Two independent pieces, both read by the «Modifica» menu of the main
window:

- **Step names.** The symbol editor and the footprint preview keep their undo
  history as snapshots of the whole draft (the symbol's pin rows, the
  footprint's edit state). A step is named here by COMPARING the two
  snapshots around it, structurally: which pins or pads appeared, vanished,
  were renumbered (pads), moved, turned or edited, or which symbol-level part
  changed (body, drawn elements, Reference/Value). The drawn elements are
  named with the same words in both tabs (`drawing_step_name`). Deriving the name from the
  data instead of tagging every command where it pushes a snapshot keeps ONE
  rule for every path that records a step (dialogs, drags, keys, pastes,
  recovery), including the paths added later, and a name can never lie about
  what the step changes.
- **Parameter history.** `ParameterHistory` records the changes of the
  project parameters (the values the generated files are built from) with
  their time, old -> new value and source: an analysis or the user (user
  decision of 2026-11-19, table 9: every value is listed, with a «Fonte»
  (source) column). It is read-only: a restore goes back through the very
  setter of the parameter, never through this module.

Every name is returned as an Italian source template plus its values, so the
caller translates it when the menu is shown and a language change words it
again.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, fields, is_dataclass
from typing import Callable, Iterable, Optional

from ..core.pad_numbering import natural_key

#: How many numbers a step name lists before it abbreviates («1, 2, 3 … (8)»).
NAMED_NUMBERS = 3

# ── Symbol step names ──────────────────────────────────────────────────────

#: Per-pin row keys whose change is a MOVE of the pin (position, side, offset).
SYMBOL_MOVE_KEYS = frozenset({"symbol_position", "symbol_offset", "symbol_side"})
#: Per-pin row key whose change is a TURN of the pin.
SYMBOL_TURN_KEYS = frozenset({"symbol_angle"})
#: Keys that only carry the proof of a declared electrical type: they follow a
#: rename or a type change and never name a step by themselves.
SYMBOL_PROOF_KEYS = frozenset({"electrical_type_reviewed", "electrical_type_evidence"})
#: Row keys that describe the WHOLE symbol (the same value is stored on every
#: row): their change names a symbol-level step, never «modifica pin 1, 2, 3 …».
#: Keys of this program's own row schema (`generators.symbol`), not names of
#: components.
SYMBOL_LEVEL_STEPS = {
    "symbol_body": "corpo del simbolo",
    "symbol_graphics": "elementi grafici",
    "symbol_properties": "sposta testi",
    "symbol_fields": "campi del simbolo",
}
#: Step name of a symbol-level change no entry above describes.
SYMBOL_GENERIC_STEP = "modifica simbolo"
#: Names of a change of the drawn elements, the SAME in both tabs (the
#: symbol's `symbol_graphics`, the footprint's `drawings`): (added, removed,
#: edited) for one element, then for `{count}` of them (`drawing_step_name`).
#: Review 2026-11-21, C3-A1: the symbol named every such step «elementi
#: grafici» while the footprint said what happened and to how many.
DRAWING_STEP_SINGULAR = ("aggiungi disegno", "elimina disegno", "modifica disegno")
DRAWING_STEP_PLURAL = ("aggiungi {count} disegni", "elimina {count} disegni", "modifica {count} disegni")


def numbers_text(numbers: Iterable) -> str:
    """@brief The numbers a step name lists: natural order, at most `NAMED_NUMBERS`, then «… (count)».

    @param numbers Pin or pad numbers (text); repeats are listed once.
    @return «3», «1, 2», «1, 2, 3 … (8)»; '' for none.
    @note Language-neutral on purpose (digits, commas, an ellipsis): the
        template around it is what is translated.
    """
    unique = sorted({str(number) for number in numbers}, key=natural_key)
    if len(unique) <= NAMED_NUMBERS:
        return ", ".join(unique)
    return ", ".join(unique[:NAMED_NUMBERS]) + f" … ({len(unique)})"


def _row_number(row) -> str:
    """The pin number of a symbol row, as text with blanks stripped."""
    return str((row or {}).get("pin", "")).strip()


def _by_number(rows) -> dict:
    """{number: first row with that number} of a list of rows."""
    mapping = {}
    for row in rows or ():
        mapping.setdefault(_row_number(row), row)
    return mapping


def symbol_step_name(before, after, placements: Optional[Callable] = None,
                     body_of: Optional[Callable] = None) -> Optional[tuple]:
    """@brief Name the step that turns the symbol rows `before` into `after`.

    @param before Pin rows (dicts with `pin`) before the step.
    @param after Pin rows after the step.
    @param placements Optional callable rows -> {pin number: (x, y, angle)}
        of the laid-out symbol, or None when the rows do not lay out. Given,
        a move or a turn is judged on where each pin is DRAWN: the first
        geometry edit of an automatic layout writes every pin's position and
        angle into its row, and judged on the keys that edit would name every
        pin of the symbol.
    @param body_of Optional callable rows -> the DRAWN body (any comparable
        value, e.g. (width, height) in mm), or None when the rows do not lay
        out. The same first geometry edit also writes the automatic body into
        `symbol_body`: when another symbol-level key changed too and the body
        is drawn the same, the body key names nothing (placing the first
        drawn element is «aggiungi disegno», not «modifica simbolo»).
    @note A change of `symbol_graphics` alone is named like the footprint's
        drawings (`drawing_step_name`): added, removed or edited, with the
        count (review 2026-11-21, C3-A1); «elementi grafici» is left for a
        change of the stored value that is not a list of elements.
    @return (Italian template, values) -- e.g. («ruota pin {pins}»,
        {"pins": "3"}) -- or None when the two snapshots are equal.
    @note Structural: pins whose number appears or disappears are added or
        removed. When the snapshots keep the pin count but their numbers, in
        LIST order, differ -- other numbers, or the same numbers permuted
        over the rows (a swap 1 <-> 2) -- the rows are compared in list order
        as `_pad_step` compares pads, and the step is «modifica pin» of the
        rows that changed (`_symbol_renumber_step`); it is never «rinomina
        pin», which is a change of NAME (review R2 of 2026-11-19, L7: a
        permutation compared by number looked like two renames). Otherwise,
        for the pins in both snapshots the changed row keys (and the drawn
        placement, when known) say whether they moved, turned, were renamed,
        retyped or edited; a key of `SYMBOL_LEVEL_STEPS` names a symbol-level
        step. Several kinds of change in one step give the most specific
        shared name, else «modifica pin …».
    @note CONTRACT CHANGED 2026-11-19 (review R2, L7): «rinumera pin» is no
        longer named. No command of the symbol editor makes a step that
        changes pin numbers: the number column of the pin grid is read-only,
        the pin dialog edits position and orientation, pins are added and
        removed only as whole rows, and a pad renumbering
        (`SymbolTab.renumber_pins`) renames every snapshot of the history at
        once WITHOUT recording a step. A number change between two snapshots
        can only come from stored rows (a recovered draft), and «modifica pin»
        names it truthfully without a template no command reaches.
    """
    given_before, given_after = before, after
    before = list(before or ())
    after = list(after or ())
    if before == after:
        return None
    old_numbers = Counter(_row_number(row) for row in before)
    new_numbers = Counter(_row_number(row) for row in after)
    added = list((new_numbers - old_numbers).elements())
    removed = list((old_numbers - new_numbers).elements())
    if added and not removed:
        return "aggiungi pin {pins}", {"pins": numbers_text(added)}
    if removed and not added:
        return "rimuovi pin {pins}", {"pins": numbers_text(removed)}
    if added and removed and len(before) != len(after):
        return SYMBOL_GENERIC_STEP, {}
    if (len(before) == len(after) and [_row_number(row) for row in before] != [_row_number(row) for row in after]
            and Counter(map(_row_key, before)) != Counter(map(_row_key, after))):
        # Same count, numbers that differ in list order (other numbers, or a
        # permutation), and not merely the same rows reordered: compared row
        # by row, never by number (a swap compared by number reads as renames).
        return _symbol_renumber_step(before, after)
    old_rows, new_rows = _by_number(before), _by_number(after)
    old_places = new_places = None
    if placements is not None:
        # The snapshots as the caller gave them (its own lists).
        old_places, new_places = placements(given_before), placements(given_after)
    level_keys = set()
    kinds = {}
    for number, old in old_rows.items():
        new = new_rows.get(number, {})
        keys = {key for key in set(old) | set(new) if old.get(key) != new.get(key)}
        # A symbol-level key is stored on every row: it names the step once,
        # never as an edit of every pin.
        level = keys & set(SYMBOL_LEVEL_STEPS)
        level_keys |= level
        keys -= level
        layout_keys = keys & (SYMBOL_MOVE_KEYS | SYMBOL_TURN_KEYS)
        if layout_keys and old_places and new_places and number in old_places and number in new_places:
            # A pin moves only when the step wrote its position AND it is
            # drawn elsewhere: position keys written for a pin that stays
            # where the automatic layout drew it are no move of that pin. A
            # pin whose keys did not change is never called moved, even if
            # the automatic layout redrew it elsewhere (a longer name widens
            # the body): the step did not touch it.
            keys -= layout_keys
            turned = old_places[number][2] != new_places[number][2]
            moved = tuple(old_places[number][:2]) != tuple(new_places[number][:2])
            if turned or moved:
                kinds[number] = ("modifica pin {pins}" if keys else
                                 "ruota pin {pins}" if turned else "sposta pin {pins}")
                continue
        if keys:
            kinds[number] = _symbol_change_kind(keys)
    if kinds:
        shared = set(kinds.values())
        kind = shared.pop() if len(shared) == 1 else "modifica pin {pins}"
        return kind, {"pins": numbers_text(kinds)}
    if len(level_keys) > 1 and "symbol_body" in level_keys and body_of is not None:
        # The body key written with the body the automatic layout already
        # drew (the first geometry edit freezes it) is no body change; judged
        # only when something else names the step, so a step that changes
        # the body key alone keeps «corpo del simbolo».
        old_body, new_body = body_of(given_before), body_of(given_after)
        if old_body is not None and old_body == new_body:
            level_keys.discard("symbol_body")
    if len(level_keys) == 1:
        key = next(iter(level_keys))
        if key == "symbol_graphics":
            drawings = _symbol_graphics_step(before, after)
            if drawings is not None:
                return drawings
        return SYMBOL_LEVEL_STEPS[key], {}
    return SYMBOL_GENERIC_STEP, {}


def _shared_value(rows, key):
    """The value of `key` on the first row that carries it (symbol-level keys are stored on every row), else None."""
    for row in rows:
        if isinstance(row, dict) and key in row:
            return row[key]
    return None


def _symbol_graphics_step(before, after) -> Optional[tuple]:
    """The drawing step name of a change of `symbol_graphics`, None when a side is not a list of elements.

    A row without the key carries no element (`symbol_glyphs.symbol_graphics`
    reads it as []), so a missing value counts as an empty list.
    """
    old, new = _shared_value(before, "symbol_graphics"), _shared_value(after, "symbol_graphics")
    if not all(value is None or isinstance(value, (list, tuple)) for value in (old, new)):
        return None
    return drawing_step_name(old, new)


def _row_key(row) -> str:
    """A whole symbol row as comparable text (key order of nested mappings ignored)."""
    return json.dumps(dict(row or {}), sort_keys=True, default=repr)


def _symbol_renumber_step(before, after) -> tuple:
    """The name of a step that keeps the pin count but changes the numbers in list order: «modifica pin».

    The rows are compared in list order, as `_pad_step` compares pads (the
    editor rewrites a number in place, `symbol_tab.renumbered_symbol_rows`);
    the pins listed are the OLD numbers of the rows that changed. Never
    «rinomina pin»: a swap of two numbers compared by number would read as
    two renames (review R2 of 2026-11-19, L7). No «rinumera pin» either: no
    command of the editor reaches it (`symbol_step_name`).
    """
    changed = [_row_number(old) for old, new in zip(before, after) if old != new]
    return "modifica pin {pins}", {"pins": numbers_text(changed)}


def _symbol_change_kind(keys) -> str:
    """The template of a per-pin change, from the row keys that changed."""
    if keys <= SYMBOL_MOVE_KEYS:
        return "sposta pin {pins}"
    if keys & SYMBOL_TURN_KEYS and keys <= SYMBOL_MOVE_KEYS | SYMBOL_TURN_KEYS:
        return "ruota pin {pins}"
    if "name" in keys and keys <= {"name"} | SYMBOL_PROOF_KEYS:
        return "rinomina pin {pins}"
    if "electrical_type" in keys and keys <= {"electrical_type"} | SYMBOL_PROOF_KEYS:
        return "tipo elettrico del pin {pins}"
    if keys <= SYMBOL_PROOF_KEYS:
        return "tipo elettrico del pin {pins}"
    return "modifica pin {pins}"


# ── Footprint step names ───────────────────────────────────────────────────

#: Pad fields whose change is a MOVE of the pad.
PAD_MOVE_FIELDS = frozenset({"x_mm", "y_mm"})
#: Pad fields a quarter turn may change: the angle, and the centre when the
#: pads turn about a common point. A change of the angle names the turn.
PAD_TURN_FIELDS = frozenset({"rotation_deg"}) | PAD_MOVE_FIELDS
#: Step name of a footprint change no rule below describes.
FOOTPRINT_GENERIC_STEP = "modifica footprint"


def _pad_number(pad) -> str:
    """The number of a package pad (`PinSpec`) as stripped text."""
    return str(getattr(pad, "number", "")).strip()


def _record_values(record) -> dict:
    """The field values of a dataclass record (a `PinSpec`), or of a mapping, as a dict."""
    if is_dataclass(record):
        return {f.name: getattr(record, f.name) for f in fields(record)}
    if isinstance(record, dict):
        return dict(record)
    return {"value": record}


def _changed_fields(old, new) -> set:
    """The names of the fields whose value differs between two pad records."""
    old_values, new_values = _record_values(old), _record_values(new)
    return {key for key in set(old_values) | set(new_values) if old_values.get(key) != new_values.get(key)}


def _pad_change_kind(old, new) -> Optional[str]:
    """The template of a change of one pad, None when it did not change."""
    changed = _changed_fields(old, new)
    if not changed:
        return None
    if changed <= PAD_MOVE_FIELDS:
        return "sposta pad {pads}"
    if "rotation_deg" in changed and changed <= PAD_TURN_FIELDS:
        return "ruota pad {pads}"
    return "modifica pad {pads}"


def _pad_step(before, after) -> Optional[tuple]:
    """The step name of a change of the package pads, None when they are equal."""
    before = list(before or ())
    after = list(after or ())
    if before == after:
        return None
    old_numbers = [_pad_number(pad) for pad in before]
    new_numbers = [_pad_number(pad) for pad in after]
    if len(before) == len(after) and old_numbers != new_numbers and all(
            (getattr(a, "x_mm", None), getattr(a, "y_mm", None)) == (getattr(b, "x_mm", None), getattr(b, "y_mm", None))
            for a, b in zip(before, after)):
        # Every pad where it was, other numbers. A renumbering only when the
        # number is the ONLY field that changed (review of W5b, table 5):
        # a pad renumbered and resized in one step is an edit of those pads,
        # the name must not hide the resize.
        fields_changed = [_changed_fields(a, b) for a, b in zip(before, after)]
        if all(changed <= {"number"} for changed in fields_changed):
            renumbered = [old for old, new in zip(old_numbers, new_numbers) if old != new]
            return "rinumera pad {pads}", {"pads": numbers_text(renumbered)}
        edited = [old for old, changed in zip(old_numbers, fields_changed) if changed]
        return "modifica pad {pads}", {"pads": numbers_text(edited)}
    added = list((Counter(new_numbers) - Counter(old_numbers)).elements())
    removed = list((Counter(old_numbers) - Counter(new_numbers)).elements())
    if added and not removed:
        return "aggiungi pad {pads}", {"pads": numbers_text(added)}
    if removed and not added:
        return "elimina pad {pads}", {"pads": numbers_text(removed)}
    if added or removed:
        return FOOTPRINT_GENERIC_STEP, {}
    # Equal multisets of numbers: equal lengths, pads compared in list order
    # (the edits keep each pad at its index).
    kinds = {}
    for old, new in zip(before, after):
        kind = _pad_change_kind(old, new)
        if kind is not None:
            kinds.setdefault(kind, []).append(_pad_number(old))
    if not kinds:
        return None
    if len(kinds) == 1:
        kind, numbers = next(iter(kinds.items()))
        return kind, {"pads": numbers_text(numbers)}
    numbers = [number for listed in kinds.values() for number in listed]
    return "modifica pad {pads}", {"pads": numbers_text(numbers)}


def _without_resolved_anchors(value):
    """`value` (an element, or anything inside one) with the stored x/y of every ANCHORED point left out.

    A point that carries an anchor (`{"x", "y", "anchor": {...}}`, a wire
    end attached to a pin or to a glyph terminal) is drawn where its anchor
    resolves; its x/y are only the fallback for an anchor that no longer
    resolves, rewritten by `symbol_glyphs.refresh_wire_anchors` after every
    committed draft. A step that moves or turns the element a wire is
    attached to rewrites that fallback without any edit of the wire, so two
    points are the same edit-wise when their anchors are (review of
    2026-11-21, R3-L1). Only a mapping anchor counts: the footprint's text
    `anchor` is a string and stays compared. Never modifies `value`.
    """
    if isinstance(value, dict):
        anchored = isinstance(value.get("anchor"), dict)
        return {key: _without_resolved_anchors(item) for key, item in value.items()
                if not (anchored and key in ("x", "y"))}
    if isinstance(value, (list, tuple)):
        return [_without_resolved_anchors(item) for item in value]
    return value


def _list_step(before, after, singular: tuple, plural: tuple) -> Optional[tuple]:
    """The step name of a change of a list (the drawings): added, removed or edited, with the count.

    With an equal length, an element counts as edited when it differs with
    the fallback positions of its anchored points left out
    (`_without_resolved_anchors`): a wire that changed only because the
    element it is attached to moved is no edit of its own (R3-L1 of
    2026-11-21). When the lists differ only there (no command makes such a
    step alone), the raw differences are counted, so a step is never
    unnamed.
    """
    before = list(before or ())
    after = list(after or ())
    if before == after:
        return None
    if len(after) > len(before):
        count, (one, many) = len(after) - len(before), (singular[0], plural[0])
    elif len(after) < len(before):
        count, (one, many) = len(before) - len(after), (singular[1], plural[1])
    else:
        count = sum(1 for old, new in zip(before, after)
                    if old != new and _without_resolved_anchors(old) != _without_resolved_anchors(new))
        if not count:
            count = sum(1 for old, new in zip(before, after) if old != new)
        one, many = singular[2], plural[2]
    return (one, {}) if count == 1 else (many, {"count": count})


def drawing_step_name(before, after) -> Optional[tuple]:
    """@brief Name a change of the drawn elements, with the same words in the symbol editor and the footprint preview.

    @param before The elements before the step (the footprint's `drawings`,
        the symbol's `symbol_graphics`); None for none.
    @param after The elements after it.
    @return («aggiungi disegno», {}), («elimina {count} disegni», {"count": 2}),
        («modifica disegno», {}) ...; None when the two lists are equal.
    @note One rule for both tabs (review 2026-11-21, C3-A1): a longer list
        is an addition, a shorter one a removal, both counted by the length
        difference; an equal length counts the elements that differ in list
        order.
    """
    return _list_step(before, after, DRAWING_STEP_SINGULAR, DRAWING_STEP_PLURAL)


def footprint_step_names(before: Optional[dict], after: Optional[dict]) -> list:
    """@brief Name every kind of change between two footprint edit states.

    @param before The edit state before the step (`MainWindow._footprint_edit_state`).
    @param after The edit state after it.
    @return [(Italian template, values), ...] in the order pads, exposed
        pads, body, drawings, texts, pin-header lands, anchor; [] when nothing
        a name covers changed.
    """
    before = before or {}
    after = after or {}
    names = []
    pads = _pad_step(before.get("package_pins"), after.get("package_pins"))
    if pads is not None:
        names.append(pads)
    if before.get("package_exposed_pads") != after.get("package_exposed_pads"):
        names.append(("pad esposto", {}))
    if before.get("package_body") != after.get("package_body"):
        names.append(("corpo del footprint", {}))
    drawings = drawing_step_name(before.get("drawings"), after.get("drawings"))
    if drawings is not None:
        names.append(drawings)
    if before.get("texts") != after.get("texts"):
        names.append(("sposta testi", {}))
    old_lands, new_lands = before.get("pad_overrides") or {}, after.get("pad_overrides") or {}
    if old_lands != new_lands:
        changed = [number for number in set(old_lands) | set(new_lands)
                   if old_lands.get(number) != new_lands.get(number)]
        names.append(("modifica pad {pads}", {"pads": numbers_text(changed)}))
    if tuple(before.get("anchor") or ()) != tuple(after.get("anchor") or ()):
        names.append(("sposta ancora", {}))
    return names


def footprint_step_name(before: Optional[dict], after: Optional[dict]) -> Optional[tuple]:
    """@brief Name the footprint step from `before` to `after`: the first kind of change, or the generic name.

    @param before The edit state before the step.
    @param after The edit state after it.
    @return (Italian template, values); («modifica footprint», {}) when the
        states differ in something no name covers; None when equal.
    @note When one step changes several kinds (a pad edit that drags an
        exposed-pad treatment along) the first, most specific, names it;
        `footprint_step_names` lists them all.
    """
    names = footprint_step_names(before, after)
    if names:
        return names[0]
    return None if (before or {}) == (after or {}) else (FOOTPRINT_GENERIC_STEP, {})


def compose_step_name(name: Optional[tuple], translate: Callable[[str], str]) -> str:
    """@brief The translated text of a step name.

    @param name (template, values) from `symbol_step_name` / `footprint_step_name`, or None.
    @param translate The catalog lookup (Italian source -> current language).
    @return The text, '' for None.
    """
    if not name:
        return ""
    template, values = name
    return translate(template).format(**values)


# ── Parameter history ──────────────────────────────────────────────────────

#: Source of a parameter change: the user set it (typed, a dialog, an answer
#: to a question, a restore from the history).
SOURCE_USER = "user"
#: Source of a parameter change: an analysis wrote it (document or photo
#: extraction applying its values).
SOURCE_ANALYSIS = "analysis"
#: The sources a change may carry.
PARAMETER_SOURCES = (SOURCE_ANALYSIS, SOURCE_USER)
#: «Fonte» (source) column text of each source (Italian sources, translated by the dialog).
SOURCE_LABELS = {SOURCE_ANALYSIS: "Analisi", SOURCE_USER: "Utente"}


@dataclass(frozen=True)
class ParameterChange:
    """@brief One recorded change of a project parameter.

    @note `when` is the wall-clock time (seconds since the epoch) the change
        was seen; `old` and `new` are the values as the parameter stores
        them (rounded and clamped by the parameter itself); `source` is who
        set it, `SOURCE_USER` or `SOURCE_ANALYSIS` (user decision of
        2026-11-19, table 9). It defaults to the user, so a record built
        without it (an older caller) keeps meaning what it meant.
    """

    when: float
    key: str
    old: object
    new: object
    source: str = SOURCE_USER


class ParameterHistory:
    """@brief The recent changes of the project parameters, newest first, read-only.

    @note The owner registers each parameter with its current value
        (`rebase`) and reports every change (`note`). While `suspended` (a
        project being loaded, a value the program restores) a change only
        moves the baseline: the history lists what changed in the open
        project, not how a project was read in.
    @note A restore is NOT done here: the owner sets the old value through
        the parameter's own setter, which reports the change back like any
        other (so the restore appears in the history too, as the user's).
    @note Every change is listed, the analysis's too (user decision of
        2026-11-19, table 9), each with its source: given to `note`, or else
        the source of the innermost `attributed` block, or else the user.
        The owner's change listeners therefore need not know who set a
        value: the code that applies an analysis wraps itself in
        `attributed(SOURCE_ANALYSIS)`.
    """

    def __init__(self, limit: int = 200, clock: Callable[[], float] = time.time):
        """@brief Start with an empty history.

        @param limit How many changes are kept; the oldest go first.
        @param clock Source of the time of a change (seconds since the epoch).
        """
        self._limit = max(1, int(limit))
        self._clock = clock
        self._entries: list = []
        self._last: dict = {}
        self._suspended = 0
        #: Sources of the open `attributed` blocks, innermost last.
        self._sources: list = []

    def rebase(self, values: dict) -> None:
        """@brief Forget every change and take `values` as the current value of each parameter.

        @param values {parameter key: current value}.
        """
        self._entries = []
        self._last = dict(values)

    def note(self, key: str, value, source: Optional[str] = None) -> Optional[ParameterChange]:
        """@brief A parameter took `value`: record the change from its last known value.

        @param key Parameter key.
        @param value Its new value.
        @param source `SOURCE_USER` or `SOURCE_ANALYSIS`; None takes the
            source of the innermost `attributed` block, else the user.
        @return The change recorded, or None (same value, a parameter never
            registered, or a suspended history, which only moves the baseline).
        @throws ValueError For a source that is not one of `PARAMETER_SOURCES`
            (a misspelt source would be listed as neither).
        """
        if source is None:
            source = self._sources[-1] if self._sources else SOURCE_USER
        elif source not in PARAMETER_SOURCES:
            raise ValueError(f"unknown parameter change source: {source!r}")
        if key not in self._last:
            # Not registered: nothing known to compare with; remembered from now on.
            self._last[key] = value
            return None
        old = self._last[key]
        self._last[key] = value
        if self._suspended or old == value:
            return None
        change = ParameterChange(self._clock(), key, old, value, source)
        self._entries.insert(0, change)
        del self._entries[self._limit:]
        return change

    @contextmanager
    def suspended(self):
        """@brief Within the block, changes move the baseline and are not listed (re-entrant).

        @return A context manager yielding this history.
        """
        self._suspended += 1
        try:
            yield self
        finally:
            self._suspended -= 1

    @contextmanager
    def attributed(self, source: str):
        """@brief Within the block, a change noted without a source is attributed to `source` (re-entrant, innermost wins).

        @param source `SOURCE_USER` or `SOURCE_ANALYSIS`.
        @return A context manager yielding this history.
        @throws ValueError For a source that is not one of `PARAMETER_SOURCES`.
        """
        if source not in PARAMETER_SOURCES:
            raise ValueError(f"unknown parameter change source: {source!r}")
        self._sources.append(source)
        try:
            yield self
        finally:
            self._sources.pop()

    def entries(self) -> list:
        """@brief The recorded changes, newest first.

        @return A copy of the list of `ParameterChange`.
        """
        return list(self._entries)

    def current(self, key: str):
        """@brief The last known value of a parameter.

        @param key Parameter key.
        @return The value, or None when the key was never seen.
        """
        return self._last.get(key)


class ParameterHistoryDialog:
    """@brief «Storia dei parametri…»: the recent parameter changes, read-only, with «Ripristina».

    @note A thin factory around a QDialog (built by `build`), so this module's
        pure parts import without a display. The table never edits a value:
        «Ripristina il valore precedente» hands the selected change to the
        owner's `restore`, which sets the old value through the parameter's
        own setter; the dialog then reads the history again.
    """

    #: Column headers (Italian sources), in column order. «Fonte» (source)
    #: says who set the value (user decision of 2026-11-19, table 9).
    COLUMN_SOURCES = ("Ora", "Parametro", "Prima", "Dopo", "Fonte")

    def __init__(self, tx: Callable[[str], str], history: ParameterHistory, *,
                 label_of: Callable[[str], str], format_value: Callable[[str, object], str],
                 restore: Callable[[ParameterChange], bool], parent=None):
        """@brief Build the dialog and fill it.

        @param tx Catalog lookup (Italian source -> current language).
        @param history The window's parameter history.
        @param label_of Callable key -> translated parameter label.
        @param format_value Callable (key, value) -> text.
        @param restore Callable (change) -> bool: sets `change.old` through
            the parameter's setter; False when it could not.
        @param parent Owner widget.
        """
        from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                                     QTableWidget, QVBoxLayout)
        self.tx = tx
        self._history = history
        self._label_of = label_of
        self._format_value = format_value
        self._restore = restore
        #: The changes on screen, in table order (newest first).
        self.changes: list = []
        self.dialog = QDialog(parent)
        self.dialog.setWindowTitle(tx("Storia dei parametri"))
        self.dialog.setModal(True)
        layout = QVBoxLayout(self.dialog)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setProperty("i18n_skip", True)
        layout.addWidget(self.note)
        self.table = QTableWidget(0, len(self.COLUMN_SOURCES))
        self.table.setProperty("i18n_skip", True)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._refresh_button)
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        self.restore_button = QPushButton(tx("Ripristina il valore precedente"))
        self.restore_button.setProperty("i18n_skip", True)
        self.restore_button.clicked.connect(lambda _checked=False: self.restore_selected())
        close = QPushButton(tx("Chiudi"))
        close.setProperty("i18n_skip", True)
        close.clicked.connect(self.dialog.accept)
        buttons.addWidget(self.restore_button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.dialog.resize(720, 420)
        self.refresh()

    def refresh(self) -> None:
        """@brief Read the history again and show it, newest first."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QTableWidgetItem
        self.changes = self._history.entries()
        self.table.setHorizontalHeaderLabels([self.tx(source) for source in self.COLUMN_SOURCES])
        self.table.setRowCount(len(self.changes))
        for index, change in enumerate(self.changes):
            texts = (time.strftime("%H:%M:%S", time.localtime(change.when)), self._label_of(change.key),
                     self._format_value(change.key, change.old), self._format_value(change.key, change.new),
                     self.tx(SOURCE_LABELS.get(change.source, SOURCE_LABELS[SOURCE_USER])))
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table.setItem(index, column, item)
        self.note.setText(self.tx(
            "Le modifiche dei parametri del progetto aperto, la più recente in alto. «Ripristina il valore "
            "precedente» rimette il valore «Prima» della riga scelta, come se lo avessi inserito tu.")
            if self.changes else self.tx("Nessun parametro del progetto è cambiato da quando è aperto."))
        self._refresh_button()

    def selected_change(self) -> Optional[ParameterChange]:
        """@brief The change of the selected row, None without a selection.

        @return A `ParameterChange`, or None.
        """
        model = self.table.selectionModel()
        rows = model.selectedRows() if model is not None else []
        if not rows or not 0 <= rows[0].row() < len(self.changes):
            return None
        return self.changes[rows[0].row()]

    def _refresh_button(self) -> None:
        """Enable «Ripristina il valore precedente» only with a selected row, else say why in its tooltip."""
        selected = self.selected_change() is not None
        self.restore_button.setEnabled(selected)
        self.restore_button.setToolTip("" if selected else self.tx("Seleziona una riga della tabella."))

    def restore_selected(self) -> bool:
        """@brief Set the selected change's old value back through the owner's setter, then read the history again.

        @return True when the owner restored it.
        """
        change = self.selected_change()
        if change is None:
            return False
        done = bool(self._restore(change))
        self.refresh()
        return done

    def exec(self) -> int:
        """@brief Show the dialog modally.

        @return The QDialog result code.
        """
        return self.dialog.exec()
