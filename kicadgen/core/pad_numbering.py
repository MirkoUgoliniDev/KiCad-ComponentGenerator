"""@brief Pad numbering rules of the footprint editor: natural order, next free numbers, arrays, renumbering.

Qt-free helpers of the package-pad commands of the footprint preview
(«Aggiungi pad», Delete, Ctrl+D, Ctrl+C / Ctrl+V, «Crea serie…»,
«Rinumera pad…»). Every rule here is about the TEXT of pad numbers and the
order of grid cells; geometry and validation stay with
`core.package_geometry`.

Contract:

- a number the program chooses by itself (a new, duplicated, pasted or
  arrayed pad) is never one that another pad already carries
  (`next_free_numbers`): two pads share a number only when the user types it;
- numbers are compared as KiCad and the symbol compare them, as stripped
  text; the natural order puts «2» before «10» and «A2» before «A10»;
- an array keeps its source pad as the first cell, numbered as it was; the
  other cells take a sequence `prefix + start, prefix + start + 1, …`,
  zero-padded like the source when they continue its series («B03» ->
  «B05», «B06»);
- a number the program chooses is also never one that READS as a number
  another pad carries (same `natural_key`: «B5» and «B05», «a1» and «A1»):
  a person, a schematic or a BOM cannot tell those pins apart, so the
  program never makes such a pair by itself (review 2026-11-21, S8-1);
- a number the USER types (the prefix and first number of «Crea serie…»)
  is refused only when its exact text is taken: KiCad compares pad numbers
  case-sensitively, so «a1» beside «A1» is two pads for KiCad, and a pair
  that only reads alike is the user's call, WARNED, not refused
  (`used_by_others(..., read_alike=False)` for the refusal,
  `read_alike_twins` for the warning; review 2026-11-21, R7-G7). No
  footprint of KiCad 10's own library holds such a pair (scan of
  share/kicad/footprints, same review), so the warning is the rare case.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Iterable, Optional

#: Array numbering along the rows: left to right, then the next row down.
ARRAY_ALONG_ROWS = "rows"
#: Array numbering along the columns: top to bottom, then the next column right.
ARRAY_ALONG_COLUMNS = "columns"
#: Array numbering down the first column, up the second, down the third...: the
#: counter-clockwise order of a dual-in-line part (pin 1 top left, the last
#: pin top right), KiCad's «reverse numbering on alternate columns».
ARRAY_SERPENTINE = "serpentine"
#: The numbering schemes of «Crea serie…», in the order the dialog offers them.
ARRAY_SCHEMES = (ARRAY_ALONG_ROWS, ARRAY_ALONG_COLUMNS, ARRAY_SERPENTINE)

#: A number ending in ASCII digits: (prefix)(digits).
_TRAILING_DIGITS = re.compile(r"^(.*?)([0-9]+)$")


def number_text(number) -> str:
    """@brief A pad number as every comparison uses it: text, ends stripped.

    @param number Pad number (text or int); None reads as "".
    @return The stripped text.
    """
    return "" if number is None else str(number).strip()


def natural_key(number) -> tuple:
    """@brief Natural sort key of a pad number: «2» before «10», «A2» before «A10».

    @param number Pad number (text or int).
    @return A tuple comparable with the key of any other number; empty
        numbers sort last. Digits compare as integers, letters case-folded.
    @note The ONE implementation of the natural pin order: the pinout
        table (`gui.pinout_dialog.pin_sort_key`), the symbol pin table and
        the library comparison sort with it, so a pad list and a pin list
        never disagree on order. Only ASCII digits count as an index: a
        superscript «²» or a circled «①» is a digit for `str.isdigit` but
        not for `int`, and the regex split only isolates ASCII runs, so such
        characters stay text (compared case-folded) instead of crashing.
    """
    text = number_text(number)
    if not text:
        return (1, ())
    parts = re.split(r"([0-9]+)", text)
    return (0, tuple((0, int(part), "") if _is_ascii_index(part) else (1, 0, part.casefold())
                     for part in parts if part != ""))


def _is_ascii_index(part: str) -> bool:
    """@brief True when `part` is a run of ASCII digits, the only text `int` reads as an index.

    @param part One piece of a split pad number.
    @return Whether it is a non-empty ASCII digit run.
    """
    return bool(part) and part.isascii() and part.isdigit()


def split_number(number) -> tuple:
    """@brief Split a pad number into its text prefix and its trailing index.

    @param number Pad number.
    @return (prefix, index, width): «A12» -> ("A", 12, 0), «7» -> ("", 7, 0),
        «B03» -> ("B", 3, 2) (width > 0 for a zero-padded index, kept by the
        numbers made after it), «EP» -> ("EP", None, 0).
    """
    text = number_text(number)
    match = _TRAILING_DIGITS.match(text)
    if match is None:
        return text, None, 0
    digits = match.group(2)
    width = len(digits) if len(digits) > 1 and digits.startswith("0") else 0
    return match.group(1), int(digits), width


def format_number(prefix: str, index: int, width: int = 0) -> str:
    """@brief The pad number `prefix` + `index`, zero-padded to `width` digits.

    @param prefix Text before the digits («» for plain numbers).
    @param index Non-negative integer.
    @param width Minimum number of digits (0: no padding).
    @return The number text.
    """
    return f"{prefix}{str(int(index)).zfill(int(width)) if width else int(index)}"


def next_free_numbers(existing: Iterable, count: int, template="") -> list:
    """@brief `count` numbers no pad carries yet, continuing the template's series.

    @param existing The numbers of every pad of the footprint (any text).
    @param count How many numbers are wanted (>= 0).
    @param template The number of the pad the new ones are made from: its
        prefix is kept («A3» -> «A…»); a template without trailing digits
        («EP», «») gives plain numbers.
    @return Ascending numbers after the highest index of that series among
        `existing` (1 when the series is empty), skipping any number already
        used; never one of `existing`, never twice the same.
    @note Never reuses a number, even one freed in the middle of the series
        (a deleted pad 3 of 1..5 gives 6, not 3): a gap is the user's to
        fill by typing, a number reused by the program would silently give
        a pin of the symbol a new pad.
    """
    prefix, index, width = split_number(template)
    if index is None:
        prefix, width = "", 0
    used = {number_text(number) for number in existing}
    # Read alike counts as taken too (module contract: «B5» next to «B05»).
    used_keys = {natural_key(number) for number in used}
    highest = 0
    for number in used:
        own_prefix, own_index, _own_width = split_number(number)
        if own_index is not None and own_prefix == prefix:
            highest = max(highest, own_index)
    result = []
    candidate = highest + 1
    while len(result) < int(count):
        text = format_number(prefix, candidate, width)
        if text not in used and natural_key(text) not in used_keys:
            result.append(text)
            used.add(text)
            used_keys.add(natural_key(text))
        candidate += 1
    return result


def sequence_numbers(start: int, count: int, prefix: str = "", width: int = 0) -> list:
    """@brief The numbers `prefix + start`, `prefix + (start + 1)`, … (`count` of them).

    @param start First index (>= 0).
    @param count How many (>= 0).
    @param prefix Text before each index; its ends are stripped.
    @param width Minimum number of digits of each index, zero-padded
        (`format_number`); 0 pads nothing.
    @return The list of numbers.
    @throws ValueError When `start` or `width` is negative.
    """
    if int(start) < 0:
        raise ValueError(f"negative start index: {start!r}")
    if int(width) < 0:
        raise ValueError(f"negative index width: {width!r}")
    prefix = number_text(prefix)
    return [format_number(prefix, int(start) + offset, int(width)) for offset in range(int(count))]


def used_by_others(numbers: Iterable, existing: Iterable, *, read_alike: bool = True) -> list:
    """@brief The numbers among `numbers` that another pad already carries, or one that reads alike.

    @param numbers Numbers about to be given.
    @param existing The numbers of the pads that keep theirs.
    @param read_alike True (default, for numbers the PROGRAM chooses): a
        number whose `natural_key` is taken collides too («B5» next to an
        existing «B05»: `natural_twins` names the existing one). False (for
        numbers the USER typed, module contract): only the exact text
        collides; `read_alike_twins` lists the rest for a warning.
    @return The colliding numbers (the NEW ones' text), once each, in
        natural order; [] when none.
    @note CONTRACT CHANGED (review 2026-11-21, S8-1): only the exact text
        was compared, so an array numbered «B5» beside «B05» passed. Then
        (R7-G7) `read_alike` so typed numbers are refused on the exact text
        only.
    """
    taken = {number_text(number) for number in existing}
    taken_keys = {natural_key(number) for number in taken} if read_alike else set()
    wanted = {number_text(number) for number in numbers}
    return sorted((number for number in wanted if number in taken or natural_key(number) in taken_keys),
                  key=natural_key)


def read_alike_twins(numbers: Iterable, existing: Iterable) -> list:
    """@brief The numbers among `numbers` whose text is free but that READ like a number another pad carries.

    @param numbers Numbers about to be given (typed by the user).
    @param existing The numbers of the pads that keep theirs.
    @return Those numbers (the NEW ones' text), once each, in natural
        order: «a1» beside «A1», «B5» beside «B05»; [] when none. A number
        whose exact text is taken is not listed (it is a collision,
        `used_by_others`).
    @note For a WARNING on typed numbers (module contract, review
        2026-11-21, R7-G7): KiCad tells «a1» and «A1» apart, a person
        reading a schematic or a BOM may not.
    """
    taken = {number_text(number) for number in existing}
    taken_keys = {natural_key(number) for number in taken}
    wanted = {number_text(number) for number in numbers}
    return sorted((number for number in wanted if number not in taken and natural_key(number) in taken_keys),
                  key=natural_key)


def natural_twins(number, existing: Iterable) -> list:
    """@brief The existing numbers that read like `number` but are written differently.

    @param number A pad number.
    @param existing The numbers of the other pads.
    @return Those numbers, once each, in text order: «B05» for «B5»; []
        when none (an identical text is not a twin, it is the same number).
    """
    text, key = number_text(number), natural_key(number)
    return sorted({number_text(other) for other in existing
                   if number_text(other) != text and natural_key(other) == key})


def series_width(source_number, prefix: str) -> int:
    """@brief The zero-padding an array's new numbers keep: the source's, when they continue its series.

    @param source_number Number of the source pad («B03»).
    @param prefix Prefix of the new numbers.
    @return The source's index width (`split_number`: 2 for «B03») when the
        new numbers continue its series (same prefix, stripped); 0 otherwise
        (another series, or a source without a zero-padded index).
    """
    own_prefix, index, width = split_number(source_number)
    if index is None or own_prefix != number_text(prefix):
        return 0
    return width


def array_cells(rows: int, columns: int, scheme: str) -> list:
    """@brief The (row, column) cells of a pad array in numbering order.

    @param rows Number of rows (>= 1), growing along +Y (down on screen).
    @param columns Number of columns (>= 1), growing along +X (right).
    @param scheme One of ARRAY_SCHEMES.
    @return Every cell once; the first is always (0, 0), the source pad.
    @throws ValueError For a count below 1 or an unknown scheme.
    """
    rows, columns = int(rows), int(columns)
    if rows < 1 or columns < 1:
        raise ValueError(f"an array needs at least one row and one column: {rows} x {columns}")
    if scheme == ARRAY_ALONG_ROWS:
        return [(row, column) for row in range(rows) for column in range(columns)]
    if scheme == ARRAY_ALONG_COLUMNS:
        return [(row, column) for column in range(columns) for row in range(rows)]
    if scheme == ARRAY_SERPENTINE:
        cells = []
        for column in range(columns):
            order = range(rows) if column % 2 == 0 else range(rows - 1, -1, -1)
            cells.extend((row, column) for row in order)
        return cells
    raise ValueError(f"unknown array numbering scheme: {scheme!r}")


def array_numbering(rows: int, columns: int, scheme: str, source_number, start: int,
                    prefix: str = "", width: Optional[int] = None) -> list:
    """@brief Every cell of a pad array with the number it gets.

    @param rows Number of rows (>= 1).
    @param columns Number of columns (>= 1).
    @param scheme One of ARRAY_SCHEMES.
    @param source_number Number of the source pad: cell (0, 0) keeps it.
    @param start Index of the first NEW pad (the second cell in order).
    @param prefix Text before the new indices.
    @param width Zero-padding of the new indices; None (default) keeps the
        source's when the new numbers continue its series (`series_width`:
        «B03» -> «B05», «B06»).
    @return [(row, column, number)] in numbering order, the source first.
    @throws ValueError As `array_cells` and `sequence_numbers`.
    @note CONTRACT CHANGED (review 2026-11-21, S8-1): the padding was
        dropped («B03» gave «B5», «B6»).
    """
    cells = array_cells(rows, columns, scheme)
    width = series_width(source_number, prefix) if width is None else int(width)
    numbers = [number_text(source_number)] + sequence_numbers(start, len(cells) - 1, prefix, width)
    return [(row, column, number) for (row, column), number in zip(cells, numbers)]


def repeated_numbers(numbers: Iterable) -> list:
    """@brief The non-empty numbers carried by more than one pad.

    @param numbers The numbers of every pad.
    @return Those numbers, once each, in natural order.
    """
    seen, repeated = set(), set()
    for number in numbers:
        text = number_text(number)
        if not text:
            continue
        if text in seen:
            repeated.add(text)
        seen.add(text)
    return sorted(repeated, key=natural_key)


def pad_renames(before: Iterable, after: Iterable) -> dict:
    """@brief The numbers a set of pads changed, when every pad of each number can be followed.

    @param before (number, identity key) of every pad as applied; the key is
        any hashable value naming the pad's copper (its place and size).
    @param after (number, identity key) of every pad now.
    @return {old number: new number} for each old number whose pads ALL
        reappear (each key found exactly once on each side) under ONE new
        number, that new number being carried by those pads only; old and
        new differ and neither is empty. A number partly renumbered (some
        lands of an exposed pad), a pad moved AND renumbered (its key
        changed), or a key found twice are left out: their pins then follow
        the existing flow for absent and new pins.
    @note A structural pairing, not a guess: the same copper at the same
        place under another number is the renumbered pad. A swap (1 <-> 2)
        is two renames, applied at once by the caller (`renamed_rows`).
    """
    before = [(number_text(number), key) for number, key in before]
    after = [(number_text(number), key) for number, key in after]
    count_before: dict = {}
    count_after: dict = {}
    for _number, key in before:
        count_before[key] = count_before.get(key, 0) + 1
    for _number, key in after:
        count_after[key] = count_after.get(key, 0) + 1
    after_number = {key: number for number, key in after}
    keys_before: dict = {}
    keys_after: dict = {}
    for number, key in before:
        keys_before.setdefault(number, []).append(key)
    for number, key in after:
        keys_after.setdefault(number, []).append(key)
    renames = {}
    for old, keys in keys_before.items():
        if not old or any(count_before[key] != 1 or count_after.get(key, 0) != 1 for key in keys):
            continue
        targets = {after_number[key] for key in keys}
        if len(targets) != 1:
            continue
        new = targets.pop()
        if not new or new == old:
            continue
        # Every pad carrying the new number must come from `old`, and from
        # nowhere else. Compared as multisets by equality, as the counts
        # above: by `repr`, an identity saved with a drill of 1 (int) or a
        # -0.0 never matched the same copper read as 1.0 or 0.0 (review of
        # the M12 fixes, round 4).
        if Counter(keys_after.get(new, [])) == Counter(keys):
            renames[old] = new
    return renames


def renamed_rows(rows, renames: dict) -> Optional[list]:
    """@brief Pinout rows with their pin numbers renamed at once (a swap stays a swap).

    @param rows Pinout rows (dicts with a "pin" key); not modified.
    @param renames {old number: new number} (`pad_renames`).
    @return New row dicts with the renamed numbers; None when the renamed
        numbers would collide (two rows on one number): the caller then
        leaves the rows as they are.
    """
    renamed = []
    for row in rows:
        copy = dict(row)
        old = number_text(copy.get("pin"))
        if old in renames:
            copy["pin"] = renames[old]
        renamed.append(copy)
    numbers = [number_text(row.get("pin")) for row in renamed if number_text(row.get("pin"))]
    if len(numbers) != len(set(numbers)):
        return None
    return renamed
