"""@brief Dialogs of the package-pad commands of the footprint preview.

- `PadArrayDialog`: «Crea serie…», an array of copies of one pad, with the
  numbers of every cell shown before anything is applied.
- `PadRenumberDialog`: the first number and prefix of «Rinumera pad…», with
  the numbers the next clicks will give.
- `PadFieldsDialog`: the multi-pad editor (E with several pads selected),
  the SAME `canvas_properties.PropertiesPanel` as the side panel, so a field
  shared by every pad shows its value and a mixed one «(vari)».
- `ExposedPadDialog`: «Pad esposto…», the paste windows, thermal vias and
  back copper of an exposed (thermal) pad (item 11), with the coverage and
  what had to give way shown live (`core.exposed_pad`).

The dialogs only collect values: the window validates and applies them as
one undo step of the footprint draft. Visible texts are Italian sources
handed to the caller's translation function `tx`.

`exposed_pads_following` keeps the exposed-pad treatments of a package on
the pads they were declared for when the pads are renumbered or deleted, so
a pad edit never leaves a treatment naming no pad (which
`PackageGeometry.validate` refuses: the project would not load).
`exposed_pad_build_error` runs the writer's own exposed-pad layout on a
candidate package, which `validate` does not: every pad edit is checked with
it before it is taken.
"""
from __future__ import annotations

import difflib
import logging
import math
from dataclasses import replace
from typing import Callable, Optional

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                             QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QRadioButton, QSpinBox,
                             QVBoxLayout)

from ..core.exposed_pad import (ASSUMED_STENCIL_THICKNESS_MM, DEFAULT_VIA_PASTE_CLEARANCE_MM, FIT_EPS_MM,
                                MAX_GRID_COUNT, STENCIL_AREA_RATIO_MIN, ExposedPadTreatment, PasteWindows,
                                ThermalVias, area_ratio_text, land_copper_area, legacy_land_ordinals,
                                legacy_lands_left_out, treated_land_indices)
from ..core.footprint import KICAD_COORD_LIMIT_MM
from ..core.pad_numbering import (ARRAY_ALONG_COLUMNS, ARRAY_ALONG_ROWS, ARRAY_SERPENTINE, array_numbering,
                                  natural_twins, next_free_numbers, read_alike_twins, sequence_numbers,
                                  series_width, split_number, used_by_others)
from .canvas_properties import MIXED_PLACEHOLDER, PropertiesPanel
from .theme import RED, SUBTEXT, YELLOW

#: Diagnostic logger of these dialogs: an arithmetic failure turned into a
#: refusal is recorded here with its traceback, so it is never hidden.
_LOG = logging.getLogger(__name__)

#: Labels of the array numbering schemes, in the order of `pad_numbering.ARRAY_SCHEMES` (Italian sources).
ARRAY_SCHEME_LABELS = (
    (ARRAY_ALONG_ROWS, "Lungo le righe"),
    (ARRAY_ALONG_COLUMNS, "Lungo le colonne"),
    (ARRAY_SERPENTINE, "A serpentina (giù la prima colonna, su la seconda: come i DIP)"),
)

#: Largest number of rows and of columns the array dialog offers: a bound of
#: the spin boxes, so a typo cannot ask for a million pads; KiCad's own array
#: dialog bounds its counts too.
ARRAY_MAX_COUNT = 100

#: Rows and columns of the number preview shown at most; the rest is «…».
_PREVIEW_ROWS, _PREVIEW_COLUMNS = 8, 10

#: Largest first index offered by the numbering spin boxes.
_MAX_START = 999999


def _fixed_font() -> QFont:
    """The system's fixed-pitch font, so the preview's columns line up."""
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)


def proposed_pitch(value) -> tuple:
    """@brief The value a «Crea serie…» pitch box can show for a proposed pitch, and what had to change.

    @param value The proposed pitch, mm (any number; NaN or infinite when
        the window could derive none).
    @return (shown, state): `shown` a finite mm value within
        +-KICAD_COORD_LIMIT_MM; `state` "" when it is the proposal itself,
        "missing" when the proposal is not a finite number (0 shown: the
        user types the pitch), "clamped" when it lay beyond KiCad's
        coordinate limit (the limit shown, with the proposal's sign).
    @note Review 2026-11-21, S8-4: the boxes clamped silently to +-100 mm
        and a NaN proposal showed as 100.
    """
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0, "missing"
    if not math.isfinite(number):
        return 0.0, "missing"
    if abs(number) > KICAD_COORD_LIMIT_MM:
        return math.copysign(KICAD_COORD_LIMIT_MM, number), "clamped"
    return number, ""


def _first_free(existing, template) -> tuple:
    """(prefix, index) of the first number no pad carries, in the template's series."""
    prefix, index, _width = split_number(next_free_numbers(existing, 1, template)[0])
    return prefix, int(index or 1)


class PadArrayDialog(QDialog):
    """@brief «Crea serie…»: rows x columns copies of one pad, numbered by a chosen scheme.

    @note The source pad is the first cell (row 0, column 0) and keeps its
        number; the other cells take `prefix + start`, `prefix + start + 1`…
        in the scheme's order. The preview shows every number before OK; a
        number another pad carries is named there and OK is refused, as is
        an array the package validation refuses (`check`).
    @note The prefix and the first number are TYPED by the user, so a new
        number that only READS like another pad's («a1» beside «A1», «B5»
        beside «B05») is named in a yellow warning and allowed
        (`pad_numbering` contract, review 2026-11-21, R7-G7): KiCad tells
        them apart. The numbers proposed when the dialog opens never make
        such a pair (`next_free_numbers`).
    """

    def __init__(self, parent, tx: Callable[[str], str], source_number: str, existing, pitch_mm: tuple,
                 check: Callable[[dict], str]):
        """@brief Build the dialog.

        @param parent Parent widget.
        @param tx Translation function of the window.
        @param source_number Number of the source pad.
        @param existing Numbers no new pad may take: every pad of the
            footprint, and those the window adds (symbol pins, applied
            footprint).
        @param pitch_mm (x, y) default pitch, mm.
        @param check `spec -> reason`: '' when the array can be made, else
            the translated reason shown in the dialog (OK stays refused).
        """
        super().__init__(parent)
        self._tx = tx
        self._source = str(source_number)
        self._existing = [str(number) for number in existing]
        self._check = check
        self.setWindowTitle(tx("Crea serie di pad"))
        column = QVBoxLayout(self)
        form = QFormLayout()
        column.addLayout(form)
        self.rows = QSpinBox(self)
        self.rows.setRange(1, ARRAY_MAX_COUNT)
        self.rows.setValue(1)
        self.columns = QSpinBox(self)
        self.columns.setRange(1, ARRAY_MAX_COUNT)
        self.columns.setValue(2)
        form.addRow(tx("Righe:"), self.rows)
        form.addRow(tx("Colonne:"), self.columns)

        #: Lines saying which proposed pitch could not be shown as proposed (`proposed_pitch`).
        self.pitch_notes: list = []

        def pitch_box(value, axis: str) -> QDoubleSpinBox:
            """A pitch spin box over KiCad's whole coordinate range, the proposal shown or said why not."""
            box = QDoubleSpinBox(self)
            # Negative: the copies grow to the left or upwards. KiCad's own
            # coordinate limit, never a narrower bound that clamps in silence.
            box.setRange(-KICAD_COORD_LIMIT_MM, KICAD_COORD_LIMIT_MM)
            box.setDecimals(3)
            box.setSingleStep(0.1)
            box.setSuffix(" mm")
            shown, state = proposed_pitch(value)
            box.setValue(shown)
            if state == "missing":
                self.pitch_notes.append(tx("Passo {axis} proposto non disponibile: scrivi il passo.").format(
                    axis=axis))
            elif state == "clamped":
                self.pitch_notes.append(tx("Passo {axis} proposto oltre il limite di KiCad: ridotto a {limit} mm."
                                           ).format(axis=axis, limit=f"{shown:.3f}"))
            return box
        self.pitch_x = pitch_box(pitch_mm[0], "X")
        self.pitch_y = pitch_box(pitch_mm[1], "Y")
        self.pitch_x.setToolTip(tx("Distanza fra le colonne; negativa per crescere verso sinistra."))
        self.pitch_y.setToolTip(tx("Distanza fra le righe; negativa per crescere verso l'alto."))
        form.addRow(tx("Passo X:"), self.pitch_x)
        form.addRow(tx("Passo Y:"), self.pitch_y)
        self.scheme = QComboBox(self)
        for key, label in ARRAY_SCHEME_LABELS:
            self.scheme.addItem(tx(label), key)
        form.addRow(tx("Numerazione:"), self.scheme)
        prefix, start = _first_free(self._existing, self._source)
        self.prefix = QLineEdit(prefix, self)
        self.prefix.setToolTip(tx("Testo davanti al numero, per esempio «A» per A1, A2…"))
        self.start = QSpinBox(self)
        self.start.setRange(0, _MAX_START)
        self.start.setValue(start)
        form.addRow(tx("Prefisso:"), self.prefix)
        form.addRow(tx("Primo numero nuovo:"), self.start)
        self.preview = QLabel(self)
        self.preview.setFont(_fixed_font())
        self.preview.setProperty("i18n_skip", True)
        column.addWidget(QLabel(tx("Numeri dei pad (fra parentesi quadre il pad di partenza):"), self))
        column.addWidget(self.preview)
        #: The pitch proposals that could not be shown as proposed; hidden when there is none.
        self.pitch_note = QLabel(" ".join(self.pitch_notes), self)
        self.pitch_note.setWordWrap(True)
        self.pitch_note.setStyleSheet(f"color: {YELLOW};")
        self.pitch_note.setProperty("i18n_skip", True)
        self.pitch_note.setVisible(bool(self.pitch_notes))
        column.addWidget(self.pitch_note)
        #: Typed numbers that only read like another pad's: warned, still allowed (R7-G7).
        self.twin_note = QLabel(self)
        self.twin_note.setWordWrap(True)
        self.twin_note.setStyleSheet(f"color: {YELLOW};")
        self.twin_note.setProperty("i18n_skip", True)
        self.twin_note.setVisible(False)
        column.addWidget(self.twin_note)
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        self.message.setStyleSheet(f"color: {RED};")
        self.message.setProperty("i18n_skip", True)
        column.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
                                   parent=self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)
        for box in (self.rows, self.columns, self.start):
            box.valueChanged.connect(self._refresh)
        for box in (self.pitch_x, self.pitch_y):
            box.valueChanged.connect(self._refresh)
        self.scheme.currentIndexChanged.connect(self._refresh)
        self.prefix.textChanged.connect(self._refresh)
        self._refresh()

    def spec(self) -> dict:
        """@brief The array the dialog describes now.

        @return {"rows", "columns", "pitch_x", "pitch_y" (mm), "scheme", "start", "prefix",
            "width"}: "width" is the zero-padding of the new numbers, the
            source's when they continue its series (`pad_numbering.series_width`:
            «B03» -> «B05»), which `pad_numbering.array_numbering` also
            infers by itself from the source and the prefix.
        """
        prefix = self.prefix.text().strip()
        return {"rows": self.rows.value(), "columns": self.columns.value(),
                "pitch_x": round(self.pitch_x.value(), 6) + 0.0, "pitch_y": round(self.pitch_y.value(), 6) + 0.0,
                "scheme": self.scheme.currentData(), "start": self.start.value(),
                "prefix": prefix, "width": series_width(self._source, prefix)}

    def numbering(self) -> list:
        """@brief Every cell of the array with its number (`pad_numbering.array_numbering`).

        @return [(row, column, number)] in numbering order, the source first.
        """
        spec = self.spec()
        return array_numbering(spec["rows"], spec["columns"], spec["scheme"], self._source,
                               spec["start"], spec["prefix"], spec["width"])

    def preview_text(self) -> str:
        """@brief The numbers laid out as the pads will be, the source in brackets, cut with «…» when large.

        @return Plain text, one line per row.
        """
        spec = self.spec()
        grid = {(row, column): number for row, column, number in self.numbering()}
        shown_rows = min(spec["rows"], _PREVIEW_ROWS)
        shown_columns = min(spec["columns"], _PREVIEW_COLUMNS)
        cells = {key: (f"[{number}]" if key == (0, 0) else number) for key, number in grid.items()}
        width = max(len(text) for text in cells.values())
        # Rows grow downwards on screen with a positive pitch Y: listed in that order.
        row_order = range(shown_rows) if spec["pitch_y"] >= 0 else range(shown_rows - 1, -1, -1)
        column_order = (range(shown_columns) if spec["pitch_x"] >= 0
                        else range(shown_columns - 1, -1, -1))
        lines = []
        for row in row_order:
            line = " ".join(cells[(row, column)].rjust(width) for column in column_order)
            if spec["columns"] > shown_columns:
                line += " …"
            lines.append(line)
        if spec["rows"] > shown_rows:
            lines.append("…")
        return "\n".join(lines)

    def collisions(self) -> list:
        """@brief The new numbers another pad already carries, exact text (the source keeps its own).

        @return Those numbers in natural order; [] when none is taken
            (`pad_numbering.used_by_others` with `read_alike=False`).
        @note CONTRACT CHANGED (review 2026-11-21, R7-G7): a number that
            only reads alike («B5» beside «B05», «a1» beside «A1») was a
            collision; typed by the user, it is a warning (`twins`).
        """
        new = [number for _row, _column, number in self.numbering()[1:]]
        return used_by_others(new, self._existing, read_alike=False)

    def twins(self) -> list:
        """@brief The new numbers that only READ like a number another pad or pin carries.

        @return Those numbers in natural order (`pad_numbering.read_alike_twins`);
            [] when none. Warned in the dialog, never a reason to refuse OK.
        """
        new = [number for _row, _column, number in self.numbering()[1:]]
        return read_alike_twins(new, self._existing)

    def _refresh(self, *_args) -> None:
        """Show the numbers; say which are taken (refused) and which only read like a taken one (warned)."""
        self.preview.setText(self.preview_text())
        taken = self.collisions()
        # The window passes as `existing` also the numbers held only by symbol
        # pins or by the applied footprint, so the text names both owners.
        self.message.setText("" if not taken else self._tx(
            "Numeri già usati da altri pad o da pin del simbolo: {numbers}. Scegli un altro primo numero o un "
            "altro prefisso.").format(numbers=", ".join(taken)))
        twins = self.twins()
        shown = [f"{number} ({', '.join(natural_twins(number, self._existing))})" for number in twins]
        self.twin_note.setText("" if not twins else self._tx(
            "Numeri che si leggono come quelli di altri pad o pin: {numbers}. KiCad li distingue, ma in uno "
            "schema o in una distinta si confondono facilmente: controlla che sia voluto.").format(
                numbers=", ".join(shown)))
        self.twin_note.setVisible(bool(twins))

    def accept(self) -> None:
        """@brief OK: refused, with the reason shown, while a number is taken or the package refuses the array."""
        if self.collisions():
            self._refresh()
            return
        reason = self._check(self.spec())
        if reason:
            self.message.setText(reason)
            return
        super().accept()


class PadRenumberDialog(QDialog):
    """@brief First number and prefix of «Rinumera pad…», with the numbers the clicks will give."""

    def __init__(self, parent, tx: Callable[[str], str], start: int = 1, prefix: str = ""):
        """@brief Build the dialog.

        @param parent Parent widget.
        @param tx Translation function of the window.
        @param start First index proposed.
        @param prefix Prefix proposed.
        """
        super().__init__(parent)
        self._tx = tx
        self.setWindowTitle(tx("Rinumera pad"))
        column = QVBoxLayout(self)
        intro = QLabel(tx("Clicca i pad nell'ordine voluto: ognuno prende il numero successivo. "
                          "Esc o il tasto destro per finire; Ctrl+Z annulla tutta la rinumerazione."), self)
        intro.setWordWrap(True)
        column.addWidget(intro)
        form = QFormLayout()
        column.addLayout(form)
        self.prefix = QLineEdit(str(prefix), self)
        self.start = QSpinBox(self)
        self.start.setRange(0, _MAX_START)
        self.start.setValue(int(start))
        form.addRow(tx("Prefisso:"), self.prefix)
        form.addRow(tx("Primo numero:"), self.start)
        self.preview = QLabel(self)
        self.preview.setProperty("i18n_skip", True)
        column.addWidget(self.preview)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
                                   parent=self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)
        self.prefix.textChanged.connect(self._refresh)
        self.start.valueChanged.connect(self._refresh)
        self._refresh()

    def values(self) -> tuple:
        """@brief The first number and the prefix chosen.

        @return (start, prefix): an int and the prefix text, ends stripped.
        """
        return self.start.value(), self.prefix.text().strip()

    def _refresh(self, *_args) -> None:
        """Show the first numbers the clicks will give."""
        start, prefix = self.values()
        self.preview.setText(self._tx("Numeri dei clic: {numbers}, …").format(
            numbers=", ".join(sequence_numbers(start, 4, prefix))))


class PadFieldsDialog(QDialog):
    """@brief The fields of several pads in one dialog; only the fields the user changed are kept.

    @note The panel is the side panel's own (`canvas_properties.PropertiesPanel`):
        a mixed field shows «(vari)» and is changed only once the user types,
        steps or chooses a value there (`changes`).
    """

    def __init__(self, parent, tx: Callable[[str], str], title: str, specs):
        """@brief Build the dialog.

        @param parent Parent widget.
        @param tx Translation function of the window.
        @param title Bold heading of the fields (already translated).
        @param specs `FieldSpec` list of the selected pads.
        """
        super().__init__(parent)
        self.setWindowTitle(tx("Modifica pad selezionati"))
        column = QVBoxLayout(self)
        self.panel = PropertiesPanel(self, mixed_placeholder=tx(MIXED_PLACEHOLDER))
        self.panel.set_fields(specs, title)
        #: {field key: value} of every field the user changed, in the order of the changes.
        self.changes: dict = {}
        self.panel.committed.connect(self._take)
        column.addWidget(self.panel)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
                                   parent=self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)
        self.resize(320, self.sizeHint().height())

    def _take(self, key: str, value) -> None:
        """Keep the last value the user gave a field."""
        self.changes[key] = value


# ── Exposed (thermal) pad, item 11 ──────────────────────────────────────────

def in_place_index_map(count: int) -> dict:
    """@brief The index map of an edit that changes pads IN PLACE: every pad stays at its index.

    @param count The number of pads (the same before and after).
    @return {i: i} for every index.
    @note For the single edits that replace the pad at its index whatever
        they change (pad dialog, move, resize, turn, renumber, swap): passed
        to `exposed_pads_following` as `index_map`, it follows a pad whose
        number AND copper changed in one edit, which the derived map cannot.
    """
    return {index: index for index in range(int(count))}


def removal_index_map(count: int, removed) -> dict:
    """@brief The index map of an edit that deletes some pads and keeps the others in order.

    @param count The number of pads before the edit.
    @param removed The indices deleted (any iterable; out-of-range ignored).
    @return {old index: new index} of the pads kept.
    """
    gone = {int(index) for index in removed}
    mapping, new_index = {}, 0
    for index in range(int(count)):
        if index in gone:
            continue
        mapping[index] = new_index
        new_index += 1
    return mapping


def append_index_map(count: int) -> dict:
    """@brief The index map of an edit that appends new pads after the old ones (add, paste, duplicate, array).

    @param count The number of pads before the edit.
    @return {i: i} for every old index: the old pads keep their place, the
        new ones follow them.
    """
    return in_place_index_map(count)


def checked_index_map(index_map, old_count: int, new_count: int) -> dict:
    """@brief An explicit index map checked against the two pad lists it maps.

    @param index_map {old index: new index} given by the caller of a single edit.
    @param old_count Pads before the edit.
    @param new_count Pads after it.
    @return The map as a dict of ints.
    @throws ValueError When an index is not an int (bools refused), lies out
        of range, or two old pads map to one new pad: a programming error of
        the caller, said rather than followed.
    """
    result, seen = {}, set()
    for old, new in dict(index_map).items():
        if any(isinstance(value, bool) or not isinstance(value, int) for value in (old, new)):
            raise ValueError(f"pad index map holds a non-integer index: {old!r} -> {new!r}")
        if not (0 <= old < old_count and 0 <= new < new_count):
            raise ValueError(f"pad index map out of range: {old} -> {new} ({old_count} -> {new_count} pads)")
        if new in seen:
            raise ValueError(f"pad index map sends two pads to new pad {new}")
        seen.add(new)
        result[old] = new
    return result


def pin_index_map(old_pins, new_pins, identity: Callable) -> dict:
    """@brief Which pad of a new pad list each pad of the old list became, derived from the two lists alone.

    @param old_pins The pads before an edit (or several edits).
    @param new_pins The pads after it.
    @param identity `pin -> hashable` copper identity without the number
        (`MainWindow._pad_identity`).
    @return {old index: new index} of the pads followed; an old pad absent
        from it was deleted (or cannot be told apart).
    @note Structural. Index identity is trusted only when EVERY index
        reads as one pad changed in place: it kept its copper (renumbered,
        or untouched), or it kept its number while its old copper is gone
        from the new list, its new copper is absent from the old one, and
        the change is of ONE kind (`_one_kind_change`: moved, keeping size,
        shape and type; or resized, reshaped or turned about its own
        centre). Otherwise -- pads deleted and added, or lists that differ
        by many edits (the recovery of a draft) -- the unchanged pads are
        aligned in order on (number, copper) (`difflib.SequenceMatcher`,
        which keeps the order of both lists); a pad renumbered meanwhile is
        followed when its copper is found exactly once among the new pads
        left unmatched; and a pad changed in one kind under its own number
        is followed when it is the ONLY such pair among the pads still
        unmatched (a sibling pin moved during the edits stays itself).
    @note CONTRACT CHANGED (review 2026-11-21, P3-L3): «same number, new
        copper» read as the same pad whatever changed, so an exposed pad
        deleted (the last pad) and a small pad appended with the freed
        number read as the exposed pad moved, and kept its treatment. A
        deletion plus an addition changes the centre AND the form: two
        pads, not one.
    @note CONTRACT CHANGED (review 2026-11-21, R2-M1): two lists of the
        same length were mapped index to index unconditionally, so «delete
        pad 1, add pad 3» (same length, every pad one place up) moved an
        exposed-pad treatment «9» onto the signal pin «2». A single edit
        that changes a pad's number AND copper at once passes its own map
        (`in_place_index_map`, `removal_index_map`, `append_index_map`) to
        `exposed_pads_following`.
    """

    def copper(pin):
        """The pad's copper identity, or a fresh object (equal to nothing) when it cannot be read."""
        try:
            key = identity(pin)
            hash(key)
            return key
        except (TypeError, ValueError):
            return object()

    old_copper = [copper(pin) for pin in old_pins]
    new_copper = [copper(pin) for pin in new_pins]
    if len(old_pins) == len(new_pins):
        old_set, new_set = set(old_copper), set(new_copper)

        def in_place(index: int) -> bool:
            """Whether the pad at `index` reads as itself changed in place."""
            if old_copper[index] == new_copper[index]:
                return True
            return (str(old_pins[index].number) == str(new_pins[index].number)
                    and old_copper[index] not in new_set and new_copper[index] not in old_set
                    and _one_kind_change(old_pins[index], new_pins[index]))
        if all(in_place(index) for index in range(len(old_pins))):
            return in_place_index_map(len(old_pins))
    old_keys = [(str(pin.number), key) for pin, key in zip(old_pins, old_copper)]
    new_keys = [(str(pin.number), key) for pin, key in zip(new_pins, new_copper)]
    mapping = {}
    matcher = difflib.SequenceMatcher(None, old_keys, new_keys, autojunk=False)
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            mapping[block.a + offset] = block.b + offset
    used = set(mapping.values())
    left: dict = {}
    for index, key in enumerate(new_copper):
        if index not in used:
            left.setdefault(key, []).append(index)
    lost: dict = {}
    for index, key in enumerate(old_copper):
        if index not in mapping:
            lost.setdefault(key, []).append(index)
    for key, indices in lost.items():
        found = left.get(key, [])
        if len(indices) == 1 and len(found) == 1:
            mapping[indices[0]] = found[0]
    # Last pass (P3-L3): a pad that kept its number and changed in ONE kind
    # (moved, or reshaped about its centre) is followed when the pairing is
    # unambiguous both ways among the pads still unmatched.
    used = set(mapping.values())
    old_free = [index for index in range(len(old_pins)) if index not in mapping]
    new_free = [index for index in range(len(new_pins)) if index not in used]
    candidates = {old: [new for new in new_free
                        if str(old_pins[old].number) == str(new_pins[new].number)
                        and _one_kind_change(old_pins[old], new_pins[new])]
                  for old in old_free}
    claimed: dict = {}
    for old, news in candidates.items():
        for new in news:
            claimed[new] = claimed.get(new, 0) + 1
    for old, news in candidates.items():
        if len(news) == 1 and claimed[news[0]] == 1:
            mapping[old] = news[0]
    return mapping


def _pad_attribute(pin, name: str):
    """A pad attribute compared by `_one_kind_change`: numbers at KiCad's 1 nm (or 1e-6 degree), text as text."""
    value = getattr(pin, name, None)
    if value is None or isinstance(value, str):
        return value
    try:
        return round(float(value), 6) + 0.0
    except (TypeError, ValueError, OverflowError):
        # Unreadable: a fresh object, equal to nothing, so the pad is not followed.
        return object()


#: The attributes of a pad's centre, compared by `_one_kind_change` and `_shares_a_kind`.
_CENTRE_ATTRIBUTES = ("x_mm", "y_mm")
#: The attributes of a pad's form (size, shape, type and hole; not the angle,
#: which KiCad turns together with a move of a selection).
_FORM_ATTRIBUTES = ("pad_length_mm", "pad_width_mm", "shape", "pad_type", "drill_mm", "drill_length_mm")


def _same_attributes(old_pin, new_pin, names) -> bool:
    """Whether the two pads agree on every attribute of `names` (`_pad_attribute` comparison)."""
    return all(_pad_attribute(old_pin, name) == _pad_attribute(new_pin, name) for name in names)


def _one_kind_change(old_pin, new_pin) -> bool:
    """Whether a pad that kept its number changed in ONE kind, so it can be the same pad (P3-L3).

    A move keeps size, shape, type and hole (a turn with it is allowed: KiCad
    turns a selection about a common point, which moves and turns each pad
    at once); a resize, reshape or turn keeps the centre. A deletion plus an
    addition changes the centre AND the form: not the same pad.
    """
    if _same_attributes(old_pin, new_pin, _CENTRE_ATTRIBUTES):
        return True
    return _same_attributes(old_pin, new_pin, _FORM_ATTRIBUTES)


def _shares_a_kind(old_pin, new_pin) -> bool:
    """Whether `new_pin` kept at least one of the three kinds of `old_pin`: centre, form or number (RL1-M1).

    A pad keeps its identity through ONE kind of change (renumbered, moved
    or reshaped); a pad changed in two kinds at once -- the case a map
    derived from two lists cannot follow -- still keeps the third. A pad
    that shares none of the three with a lost land would be that land only
    after three changes at once, which is the same evidence as a deletion
    plus an addition, so it does not count as possibly that land.
    """
    if _same_attributes(old_pin, new_pin, _CENTRE_ATTRIBUTES):
        return True
    if _same_attributes(old_pin, new_pin, _FORM_ATTRIBUTES):
        return True
    return str(getattr(old_pin, "number", None)) == str(getattr(new_pin, "number", None))


def _strongly_connected(nodes, preds) -> list:
    """The strongly connected components of a small directed graph (Tarjan's algorithm, without recursion).

    @param nodes The nodes (hashable, sortable), in the order the search starts from them.
    @param preds {node: set of nodes}: the edges, each from a predecessor to the key.
    @return A list of components, each a list of nodes; a node on no cycle is a
        component of its own.
    """
    index_of: dict = {}
    low: dict = {}
    on_stack: set = set()
    stack: list = []
    components: list = []
    for root in nodes:
        if root in index_of:
            continue
        index_of[root] = low[root] = len(index_of)
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(sorted(preds[root])))]
        while work:
            node, children = work[-1]
            descended = False
            for child in children:
                if child not in index_of:
                    # First visit: descend into it, the node resumes later.
                    index_of[child] = low[child] = len(index_of)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(preds[child]))))
                    descended = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index_of[child])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                # The node is the root of a component: pop it off the stack.
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                components.append(component)
    return components


def _dependency_order(keys, preds) -> list:
    """The order in which groups of changes are said: each after the groups it depends on (RL1-L1, N1).

    @param keys {node: sortable key}: the preferred order when no dependency
        decides (treatment order, a survivor's merged treatments and joined
        pads right after it).
    @param preds {node: set of nodes that must be said before it}.
    @return A list of components, each a list of nodes sorted by key: every
        component comes after the components of its predecessors; nodes that
        depend on one another in a cycle form one component (numbers moved
        around a cycle, said by one line); among components free to go, the
        one with the smallest key goes first, preceded by the predecessors
        it still waits for (a depth-first walk, so a chain is said from its
        last link).
    """
    nodes = sorted(keys, key=keys.__getitem__)
    components = _strongly_connected(nodes, preds)
    component_of = {node: index for index, members in enumerate(components) for node in members}
    component_key = [min(keys[node] for node in members) for members in components]
    component_preds = [set() for _ in components]
    for index, members in enumerate(components):
        for node in members:
            component_preds[index].update(component_of[pred] for pred in preds[node]
                                          if component_of[pred] != index)
    order: list = []
    done: set = set()
    for start in sorted(range(len(components)), key=component_key.__getitem__):
        if start in done:
            continue
        work = [(start, iter(sorted(component_preds[start], key=component_key.__getitem__)))]
        entered = {start}
        while work:
            index, waiting = work[-1]
            # The components form an acyclic graph, so a predecessor already
            # entered on this walk is also done.
            following = next((pred for pred in waiting if pred not in done and pred not in entered), None)
            if following is not None:
                entered.add(following)
                work.append((following, iter(sorted(component_preds[following], key=component_key.__getitem__))))
                continue
            work.pop()
            done.add(index)
            order.append(sorted(components[index], key=keys.__getitem__))
    return order


def _ancestors(node, preds) -> set:
    """Every node that must be said before `node`, directly or through others (`preds` as `_dependency_order`)."""
    seen: set = set()
    waiting = list(preds[node])
    while waiting:
        pred = waiting.pop()
        if pred not in seen:
            seen.add(pred)
            waiting.extend(preds[pred])
    return seen


#: The change kinds that name, in their wording, the treatment by the number
#: it carried before the edit with nothing marking it as such: inside a group
#: of moves said by one line they are said by their «moved_» counterpart,
#: which marks that number «prima» (before) (N1, review of 2026-11-22).
_MOVED_COUNTERPART = {"left_not_smd": "moved_left_not_smd", "split": "moved_split", "merged": "moved_merged"}


def _alike_together(changes: list) -> list:
    """The same changes with equal ones made adjacent, each run where its first change was met (stable).

    RN1-3 (review of 2026-11-22): a change is said once per land («detached»,
    «left_not_smd»), so two lands that end on one number give two equal
    changes; in pin order they could be apart, and the log could not say
    them as one line. Only the order among the changes of ONE kind of ONE
    treatment is touched, which carries no meaning (none of them names a
    number the others give out).

    @param changes Change tuples (hashable).
    @return A new list holding the same changes.
    """
    runs: dict = {}
    for change in changes:
        runs.setdefault(change, []).append(change)
    return [change for run in runs.values() for change in run]


def _numbers_given(change) -> set:
    """The numbers a change names in their meaning AFTER the edit (a treatment or a land that now carries them).

    @param change A change of `exposed_pads_following` that belongs to one
        treatment ("renamed", "split", "merged", "detached", "left_not_smd")
        or a "joined".
    @return The set of numbers, as text.
    """
    kind, first, second = change
    if kind == "split":
        return {str(number) for number in second}
    if kind == "joined":
        return {str(first)}
    if kind in ("renamed", "merged", "detached", "left_not_smd"):
        return {str(second)}
    return set()


def exposed_pads_following(old_pins, new_pins, treatments, identity: Callable,
                           index_map: Optional[dict] = None) -> tuple:
    """@brief The exposed-pad treatments of a package after its pads changed, and what that did to them.

    @param old_pins The package pads before the edit (`PinSpec` list).
    @param new_pins The pads after it.
    @param treatments `PackageGeometry.exposed_pads` before the edit (a
        tuple of `ExposedPadTreatment`, or None).
    @param identity `pin -> hashable` copper identity without the number
        (`MainWindow._pad_identity`): how `pin_index_map` follows a pad.
    @param index_map {old index: new index} the caller KNOWS from a single
        edit (`in_place_index_map`, `removal_index_map`,
        `append_index_map`), checked by `checked_index_map`; None derives it
        from the two lists (`pin_index_map`), as the comparison of states
        many edits apart must (the recovery of a draft).
    @return (treatments, changes): the treatments for `new_pins` (None when
        none is left) and the list of changes ([] when nothing changed), in
        this order (RK1-L1, RL1-L1, N1): first the changes of the treatments
        left on no land ("not_smd", "unfollowed", "dropped"), in treatment
        order; then one group per treatment left on lands -- a survivor's
        own changes; a merged treatment's own changes ending with its
        "merged" -- and one group per survivor with "joined" changes. The
        ORDER RULE: a number whose treatment does not carry it after the
        edit changes meaning, and no line names it unmarked in its meaning
        before the edit after a line that gave it out (a treatment renamed,
        split or merged onto it, a detached land, a land no longer SMD or a
        split part that now carries it); so a group comes after the group
        of every treatment whose old number it hands out (10->11 before
        9->10), a merged treatment after its survivor when the survivor
        moved (the "merged" names the survivor by its new number), and
        joined pads after their survivor. Otherwise the preferred order: a
        survivor, the treatments merged into it (also when it kept its
        number, unless one of its own lands took a merged treatment's old
        number), its joined pads, survivors in treatment order. Groups that
        depend on one another in a cycle are said as one "exchanged" (the
        numbers only permuted: 9<->10, 9->10->11->9) or one "moved" change
        (otherwise: a move onto a survivor another member merges into, a
        number handed to split parts) listing every surviving member's
        move, followed by each member's other changes in their "moved_"
        form, which marks the number before the edit as such. Equal
        changes of one treatment (two lands detached onto one number, two
        lands no longer SMD now carrying one number) are adjacent, so a
        reader can say them once (RN1-3). A treatment's own changes are
        contiguous; a survivor's "joined" changes come after the treatments
        merged into it. Every change is a 3-tuple (kind, a, b):
        - ("renamed", old number, new number): every land of the treatment
          now carries one other number; the treatment follows it.
        - ("exchanged", old numbers, new numbers): two tuples of the same
          length, in treatment order, holding the SAME numbers: the
          treatments of those numbers exchanged numbers in a cycle (the
          k-th old number now is the k-th new one); it replaces the members'
          "renamed", and a member's "split" and "left_not_smd" follow it as
          "moved_split" and "moved_left_not_smd".
        - ("moved", old numbers, new numbers): as "exchanged" for a cycle
          whose listed numbers are NOT only permuted (a member's split parts
          or a land no longer SMD took the old number of another member, or
          a member merged onto a number another member moved to): the move
          of every member that SURVIVES the edit (RN1-1: a merged member is
          gone, so it is never listed as following its pads); the merged
          members' "merged" follow it as "moved_merged", which says where
          their parts went. "exchanged" and "moved" list only survivors
          too, judged on the listed numbers; a cycle with no survivor (it
          closes only through the leftover parts of merged members) has no
          such line, only its members' "moved_" changes.
        - ("moved_split", old number, (number now carried, *numbers left)):
          a "split" of a member of a "moved"/"exchanged" cycle, said after
          that line: the line said the move, the parts of the other numbers
          are left untreated; the old number is marked as such.
        - ("moved_left_not_smd", old number, the land's new number): a
          "left_not_smd" of a member of such a cycle, said after its line.
        - ("moved_merged", old number, (target number, survivor's number
          before the edit)): a "merged" of a member of such a cycle, said
          after its line, naming the survivor by its number before the edit
          (marked as such) and the number it carries now.
        - ("detached", EP number, the land's new number): one per land
          renumbered away while other lands kept the EP number; the
          treatment stays on those, the land loses windows and vias.
        - ("split", old number, (number now carried, *numbers left)): the
          lands now carry several numbers, NONE of them the old one; the
          treatment goes with the largest group (most lands, then most
          copper, then the first in pin order) and now carries the tuple's
          first number; the lands of the other numbers (the rest of the
          tuple, in pin order) are left untreated. No separate «renamed».
        - ("merged", old number, target number): the treatment's lands
          ended on a number another treatment also ends on; they join the
          survivor (the treatment whose lands already carried that number)
          and this treatment's settings are dropped.
        - ("left_not_smd", EP number, the land's new number): one per land
          that is no longer SMD (turned THT or NPTH) while other lands of
          the treatment still are; the treatment stays on those, that land
          leaves it (review 2026-11-21, Q4-L3: it went silently).
        - ("not_smd", old number, None): lands of the treatment are still
          there but none is SMD any more (turned THT or NPTH).
        - ("unfollowed", old number, None): only with `index_map` None (the
          map derived from the two lists): no land of the treatment could
          be followed, but the new list holds an SMD pad the derived map
          does not explain (no old pad became it) that shares with one of
          the lost lands at least one of the three kinds a pad is known by
          -- the same centre, the same form (size, shape, type and hole) or
          the same number -- so a land may still be there, changed in two
          kinds at once (moved AND resized keeps the number, renumbered AND
          moved keeps the form, renumbered AND reshaped keeps the centre);
          the treatment is removed, the change says it could not be
          followed, never that no land is left (Q4-L4, RK1-L2, RL1-M1).
        - ("dropped", old number, None): no land of the treatment is left:
          the map is the edit's own, or no unexplained new pad could be one
          of its lands (none is SMD, or each differs from every lost land
          in centre, form AND number: three changes at once).
        - ("joined", EP number, index in `new_pins` of the land): an SMD
          pad now carries a kept treatment's number without being one of
          its lands, and no other change of the list already says it is
          left untreated (see below).
        A treatment that is split or merged may also have "detached",
        "left_not_smd" or "split" changes before its "merged"; its
        "left_not_smd" changes come before its "split", so a "split" is
        IMMEDIATELY followed by the "merged" of the same treatment when the
        group that took the treatment then merges -- one account, said as
        one (`MainWindow._log_exposed_pad_changes`; the split's first number
        is the merge target).
    @throws ValueError When `index_map` is given and out of contract.
    @note Structural, on the LANDS each treatment names
        (`core.exposed_pad.treated_land_indices`), followed through the edit
        (`pin_index_map` or `index_map`): a treatment goes with its lands when ALL those
        still SMD carry one new number (a renumbering; a swap stays a swap);
        when they carry several numbers it stays on its own number with the
        lands that kept it, else on the largest group ("split"); it is
        dropped only when none of its lands is left, even if another pad
        still carries the number -- a signal pin sharing a tab's number
        never inherits the tab's treatment (review 2026-11-21, F6-2).
    @note CONTRACT CHANGED (review 2026-11-21, P3-M1): two treatments that
        ended on one number kept the FIRST in storage order and dropped the
        second -- with a false «no part remains» although its lands were
        there, and a survivor that depended on the order. Now the treatment
        whose lands already carried the number survives in either order,
        the other's lands join it ("merged"); lands split over numbers none
        of which is the old one, or no longer SMD, are said as "split" and
        "not_smd", not as "dropped".
    @note CONTRACT CHANGED (review of 2026-11-21, Q4-L3 and Q4-L4): one
        land of several turned THT left the treatment with no change at all
        (now "left_not_smd"); and with a derived map, a land both moved and
        resized (or renumbered and moved) between the two lists was said
        "dropped" -- «no part left» -- while the part was still there. The
        derived map cannot tell such a land from a pad deleted plus a pad
        added (P3-L3 keeps those apart on purpose), so the treatment still
        goes, but the change is "unfollowed" whenever the new list holds a
        pad the derived map does not explain.
    @note The followed lands are named again by their ordinals among the
        SMD pads of the number in the new list; a treatment without explicit
        lands (saved before 2026-11-21) keeps None while the legacy rule
        (`core.exposed_pad.legacy_land_ordinals`) still picks exactly them,
        so an edit elsewhere does not rewrite it.
    @note A kept treatment whose land was renumbered ALONE leaves that land:
        it loses its windows and vias, and a "detached" change says so
        (review W5a, L5: it went silently). A land deleted is not detached:
        it is gone.
    @note The other way round, a "joined" change (review 2026-11-21,
        R2-M2): an SMD pad that carries a kept treatment's number after the
        edit but did not carry the treatment's number before (a new pad, or
        one renumbered into it -- the second half of a split EP renumbered
        «9») is NOT treated -- the treatment keeps the lands it names, the
        user ticks the new one in «Pad esposto…» -- and is said, never
        silent. A pad that already carried the number the treatment carries
        AFTER the edit, untreated (the signal pin beside a tab), is not
        "joined": nothing changed for it.
    @note CONTRACT CHANGED (review of 2026-11-21, RK1-L1, RK1-L2, RK1-L3):
        the changes were in treatment order, so a "merged" could name the
        survivor by its new number before the survivor's "renamed" said
        where that number came from, and a removal named a number a rename
        listed just before had handed to another treatment; now removals
        come first and merged treatments after their survivor (see
        @return). "unfollowed" needed any unexplained new pad, so a small
        signal pad added elsewhere made the change hint that the exposed pad
        was moved and resized; now the pad must be SMD with a lost land's
        shape. A split's leftover part or a detached land that ended on a
        kept treatment's number was said twice (its own change and a
        "joined", sometimes before it); now only by its own change.
    @note CONTRACT CHANGED (review of 2026-11-21, RL1-M1, RL1-L1): the
        shape test of "unfollowed" separated nothing (`roundrect` is every
        pad's default): a roundrect EP deleted and a small roundrect pad
        added far away was "unfollowed", a rect EP renumbered and turned
        roundrect in place was "dropped". Now an unexplained pad counts for
        a lost land when it keeps its centre, its form or its number (see
        "unfollowed"). Renames of a chain were said in storage order (9->10
        then 10->11, the second «10» being the old one); now in dependency
        order, and cycles are said as one "exchanged".
    @note CONTRACT CHANGED (review of 2026-11-22, N1 findings 1 and 2): a
        cycle that closed through a MERGED treatment (9->12 merged, 11->12,
        12->9) was said «exchanged» -- 11 and 12 «exchanged numbers», false
        -- and the next «merged» named «9» in its old meaning after the
        exchange gave «9» out; a member's «split» and «left_not_smd» named
        its old number right after the exchange line; and the numbers given
        to detached lands, leftover split parts and lands no longer SMD were
        not dependencies at all (a «detached» naming «11» now came before
        the «split» naming the old «11»). Now every number a line gives out
        is a dependency, a cycle is «exchanged» only when its old and new
        numbers are the same set and «moved» otherwise, and the members'
        other changes follow in a form that marks the old number.
    @note CONTRACT CHANGED (review of 2026-11-22, RN1-1 and RN1-3): the
        «moved» line listed a merged member's move among the treatments that
        «follow their pads» while its «moved_merged» line, right after, said
        that treatment was gone; now the cycle lines list only the members
        that survive (a merged member's move is said by its «moved_merged»).
        Equal «detached» or «left_not_smd» changes of one treatment came in
        pin order, so equal lines could be apart; now equal changes of one
        treatment are adjacent, in the order their first one was met.
    """
    if not treatments:
        return treatments, []
    if index_map is None:
        mapping = pin_index_map(old_pins, new_pins, identity)
    else:
        mapping = checked_index_map(index_map, len(old_pins), len(new_pins))
    origin = {new: old for old, new in mapping.items()}
    # Q4-L4: with a derived map, a new pad no old pad became may be a land
    # changed in two ways at once (the derived map follows one kind of
    # change only); with the edit's own map, an unmapped new pad is new.
    # RK1-L2 (review of 2026-11-21): only an SMD pad can be such a land (a
    # treatment follows SMD lands only). RL1-M1: a pad changed in two kinds
    # at once still keeps the third of centre, form and number, so an
    # unexplained pad counts for a lost land only when it shares one of them
    # with it (`_shares_a_kind`); one that shares none is the evidence of a
    # deletion plus an addition, and the treatment is said "dropped".
    unexplained = []
    if index_map is None:
        unexplained = [new_pins[index] for index in range(len(new_pins))
                       if index not in origin and getattr(new_pins[index], "pad_type", None) == "smd"]
    # RK1-L3: new indices another change already says are left untreated (a
    # split's leftover parts, a detached land): never said again as "joined".
    left_untreated: set = set()

    def area(index: int) -> float:
        """The copper area, mm2, of the new pad at `index` (0 when it cannot be read)."""
        pin = new_pins[index]
        try:
            return land_copper_area(pin.shape, float(pin.pad_length_mm), float(pin.pad_width_mm))
        except (AttributeError, TypeError, ValueError, ArithmeticError):
            return 0.0

    # Phase 1: where the lands of each treatment went, judged on that
    # treatment alone. `proposals[i]` is None for a treatment left on no land.
    proposals, own_changes = [], []
    for treatment in treatments:
        number = treatment.number
        followed, remaining, not_smd = [], False, []
        lands_before = treated_land_indices(old_pins, treatment)
        for old_index in lands_before:
            new_index = mapping.get(old_index)
            if new_index is None:
                continue
            remaining = True
            if getattr(new_pins[new_index], "pad_type", None) == "smd":
                followed.append(new_index)
            else:
                not_smd.append(new_index)
        if not followed:
            # «dropped» only when no land is left at all; lands still there
            # but no longer SMD (turned THT or NPTH) are said as such, and
            # lands a derived map could not follow while an unexplained pad
            # could be one of them are said as not followed (Q4-L4, RK1-L2,
            # RL1-M1: the pad must keep a lost land's centre, form or number).
            hidden = any(_shares_a_kind(old_pins[index], pad) for index in lands_before
                         if index not in mapping for pad in unexplained)
            kind = "not_smd" if remaining else ("unfollowed" if hidden else "dropped")
            proposals.append(None)
            own_changes.append([(kind, number, None)])
            continue
        groups: dict = {}
        for index in followed:
            groups.setdefault(str(new_pins[index].number), []).append(index)
        # Q4-L3: each land no longer SMD leaves the treatment, said first so
        # a "split" stays adjacent to its "merged" (see @return).
        changes_here = _alike_together([("left_not_smd", number, str(new_pins[index].number))
                                        for index in not_smd])
        if len(groups) == 1:
            target = next(iter(groups))
            if target != number:
                changes_here.append(("renamed", number, target))
        elif number in groups:
            # Some lands kept the number: the treatment stays with them, each
            # land that left is said (review W5a, L5).
            target = number
            detached = []
            for index in followed:
                if str(new_pins[index].number) != number:
                    detached.append(("detached", number, str(new_pins[index].number)))
                    left_untreated.add(index)
            # RN1-3: lands detached onto one number are adjacent.
            changes_here.extend(_alike_together(detached))
        else:
            # No land kept the number: the treatment goes with the largest
            # group -- most lands, then most copper, then the group met first
            # in pin order (a deterministic tie-break, not a physical rule);
            # the other groups are left untreated and the split is said with
            # the carrier first, so the log names it (Q4-M1: on a tie no
            # group is «the most numerous»).
            target = min(groups, key=lambda key: (-len(groups[key]), -sum(area(i) for i in groups[key]),
                                                  groups[key][0]))
            others = [key for key in sorted(groups, key=lambda key: groups[key][0]) if key != target]
            changes_here.append(("split", number, (target, *others)))
            for key in others:
                left_untreated.update(groups[key])
        proposals.append((target, list(groups[target])))
        own_changes.append(changes_here)

    # Phase 2: treatments that end on one number merge, whatever their
    # storage order (review 2026-11-21, P3-M1). The survivor is the one
    # whose lands ALREADY carried the number; between treatments that both
    # moved there, the one with more lands, then more copper, then the one
    # whose lands come first in pin order (deterministic tie-break). The
    # others' lands join the survivor; their settings are dropped.
    by_target: dict = {}
    for position, proposal in enumerate(proposals):
        if proposal is not None:
            by_target.setdefault(proposal[0], []).append(position)
    survivor_of, merged_lands = {}, {}
    for target, positions in by_target.items():
        survivor = min(positions, key=lambda p: (treatments[p].number != target, -len(proposals[p][1]),
                                                 -sum(area(i) for i in proposals[p][1]), min(proposals[p][1])))
        lands = set()
        for position in positions:
            survivor_of[position] = survivor
            lands.update(proposals[position][1])
        merged_lands[survivor] = sorted(lands)

    # Phase 3: the treatments for the new pads, and the changes in the order
    # that lets every number be read (RK1-L1, RL1-L1, N1, see @return): the
    # removed treatments first, then one group of changes per treatment --
    # a survivor's own changes, a merged treatment's run, a survivor's
    # joined pads -- each after the groups whose numbers it hands out.
    result, removed = [], []
    # Groups of changes: {node: (survivor position, rank, own position)} as
    # the preferred order (a survivor, then the treatments merged into it,
    # then its joined pads) and {node: list of changes}; a node is
    # ("own", position) for a treatment left on lands (survivor or merged)
    # and ("joined", position) for a survivor's joined pads.
    group_keys: dict = {}
    group_lines: dict = {}
    for position, treatment in enumerate(treatments):
        number = treatment.number
        proposal = proposals[position]
        if proposal is None:
            removed.extend(own_changes[position])
            continue
        target = proposal[0]
        survivor = survivor_of[position]
        if survivor != position:
            # The «renamed» of a merged treatment is replaced by «merged»;
            # its lands left untreated (split, detached) are still said.
            run = [change for change in own_changes[position] if change[0] != "renamed"]
            group_keys[("own", position)] = (survivor, 1, position)
            group_lines[("own", position)] = run + [("merged", number, target)]
            continue
        group_keys[("own", position)] = (position, 0, position)
        group_lines[("own", position)] = list(own_changes[position])
        joined = []
        kept = merged_lands[position]
        carriers = [index for index, pin in enumerate(new_pins)
                    if getattr(pin, "pad_type", None) == "smd" and str(pin.number) == target]
        ordinals = tuple(sorted(carriers.index(index) for index in kept))
        lands = None if treatment.lands is None and ordinals == legacy_land_ordinals(new_pins, target) else ordinals
        if target == number and lands == treatment.lands:
            result.append(treatment)
        else:
            result.append(replace(treatment, number=target, lands=lands))
        kept_set = set(kept)
        for index in carriers:
            if index in kept_set or index in left_untreated:
                # A land of the treatment, or a pad another change of this
                # edit already says is left untreated (RK1-L3).
                continue
            # Judged against the number the treatment carries NOW (P3-M1): a
            # pad that already carried it untreated has not joined anything.
            before = origin.get(index)
            already = (before is not None and getattr(old_pins[before], "pad_type", None) == "smd"
                       and str(old_pins[before].number) == target)
            if not already:
                joined.append(("joined", target, index))
        if joined:
            group_keys[("joined", position)] = (position, 2, position)
            group_lines[("joined", position)] = joined
    # Removed treatments name only their numbers before the edit: said first,
    # before any other group hands one of those numbers out.
    changes = list(removed)
    # RL1-L1, N1 (review of 2026-11-22): a number whose treatment does not
    # carry it after the edit changes meaning. Every line naming it in its
    # meaning BEFORE the edit (the lines of that treatment's group) is said
    # before every line naming it in its meaning AFTER the edit -- a
    # treatment renamed or merged onto it, a split part, a detached land or
    # a land no longer SMD that now carries it, a joined pad: 10->11 before
    # 9->10. A merged treatment is also said after its survivor's group when
    # the survivor changed number (the «merged» line names the survivor by
    # its new number, which the survivor's group introduces), and joined
    # pads after their survivor. Groups that depend on one another in a
    # cycle are said by ONE line (see below).
    moved_from = {str(treatments[position].number): node for node, (_s, _r, position) in group_keys.items()
                  if node[0] == "own" and str(proposals[position][0]) != str(treatments[position].number)}
    preds: dict = {node: set() for node in group_keys}
    for node, lines in group_lines.items():
        own_number = str(treatments[node[1]].number) if node[0] == "own" else None
        for change in lines:
            for given in _numbers_given(change):
                owner = moved_from.get(given)
                if owner is not None and owner != node and given != own_number:
                    preds[node].add(owner)
        survivor = group_keys[node][0]
        survivor_node = ("own", survivor)
        if node[0] == "joined" or (survivor != node[1]
                                   and str(proposals[survivor][0]) != str(treatments[survivor].number)):
            preds[node].add(survivor_node)
    # A survivor that kept its number gives no number a new meaning by its
    # move, so its merged treatments need not follow it; they still do (the
    # account of the survivor first, as for a survivor that moved) unless
    # the survivor's own group must wait for that merged treatment (one of
    # its lands now carries the merged treatment's old number): a preference
    # added only where it closes no cycle.
    for node in sorted(group_keys, key=group_keys.__getitem__):
        survivor = group_keys[node][0]
        if node[0] == "own" and survivor != node[1] and ("own", survivor) not in preds[node]:
            if node not in _ancestors(("own", survivor), preds):
                preds[node].add(("own", survivor))
    for members in _dependency_order(group_keys, preds):
        if len(members) == 1:
            changes.extend(group_lines[members[0]])
            continue
        # A cycle (only treatment groups: joined pads depend on nothing that
        # depends on them): every member moved to another number (a member
        # that kept its number names no number in two meanings). One line
        # names every move «before -> after» -- "exchanged" when the numbers
        # are only permuted, else "moved" (a move onto a merged survivor, a
        # number handed to split parts) -- and each member's other changes
        # follow with the number before the edit marked as such
        # ("moved_left_not_smd", "moved_split", "moved_merged"): left unmarked
        # after that line, it would read in its new meaning.
        positions = sorted(node[1] for node in members)
        # RN1-1 (review of 2026-11-22): the line of the moves says that each
        # listed treatment «follows its pads», so it lists only the members
        # that survive the edit; a merged member is gone, and its
        # «moved_merged» line below says where its parts went. The kind is
        # judged on the listed moves; with no surviving member (a cycle
        # closed only through split parts or lands no longer SMD of merged
        # treatments) no line of moves is said at all.
        kept = [position for position in positions if survivor_of[position] == position]
        olds = tuple(treatments[position].number for position in kept)
        news = tuple(proposals[position][0] for position in kept)
        if kept:
            exchange = set(olds) == set(news) and len(set(news)) == len(news)
            changes.append(("exchanged" if exchange else "moved", olds, news))
        for position in positions:
            # A merged member names its survivor by the number it carried before the edit, marked so.
            survivor_number = treatments[survivor_of[position]].number
            for kind, first, second in group_lines[("own", position)]:
                if kind == "renamed":
                    # Said by the line of the moves.
                    continue
                if kind == "merged":
                    changes.append(("moved_merged", first, (second, survivor_number)))
                else:
                    # A kind without a counterpart (none expected: a member
                    # moved, so it has no "detached") is kept as it is.
                    changes.append((_MOVED_COUNTERPART.get(kind, kind), first, second))
    return (tuple(result) or None), changes


def exposed_pad_build_error(package, lands=None) -> str:
    """@brief Why the writer would refuse the package's exposed-pad treatments, or ''.

    @param package A `PackageGeometry`.
    @param lands `package.pins_seen_from_top()` when the caller has it
        already (it validates the geometry: one O(n^2) scan saved); None
        computes it.
    @return '' when every treated land gets its declared windows and vias;
        else the writer's own reason (`generators.package.exposed_pad_pads`,
        «Pad esposto N: nessuna finestra/via ... entra ...»).
    @throws ValueError When the geometry itself does not validate
        (`pins_seen_from_top`).
    @note The same function and the same lands the writer uses
        (`pins_seen_from_top`, `core.exposed_pad.treated_land_indices`):
        `PackageGeometry.validate` alone does not lay the grids out, so a
        pad resized smaller than its vias passed it and the next «Applica»
        saved a footprint that did not generate (review W5a, M2).
    """
    from ..generators.package import exposed_pad_pads
    treatments = package.exposed_pads or ()
    if not treatments:
        return ""
    lands = package.pins_seen_from_top() if lands is None else lands
    for treatment in treatments:
        for index in treated_land_indices(lands, treatment):
            try:
                exposed_pad_pads(lands[index], treatment)
            except ValueError as exc:
                return str(exc)
    return ""


def proposed_via_count_and_pitch(extents, windows: int, drill_mm: float, reach_mm: float) -> tuple:
    """@brief The via count and pitch the dialog proposes along one land axis.

    @param extents The copper extent, mm, of every land of the EP along that
        axis (a split EP has several; ONE grid is declared for all of them).
    @param windows The paste windows along the axis: the proposal starts at
        one via more, between and around them.
    @param drill_mm Proposed via drill, mm.
    @param reach_mm Proposed via copper diameter, mm (the outer vias sit
        flush with the land's edge).
    @return (count, pitch_mm): the largest count from `windows + 1` down to
        1 whose pitch `(extent - reach) / (count - 1)` on the SMALLEST land
        is larger than the drill, the rule `ThermalVias.validate` applies
        (holes that touch); with one via the pitch is a placeholder > 0.
    @note A starting point the user changes, not a rule. Without the
        reduction the box was refused the moment it was ticked on lands under
        about 0.9 mm (review W5a, L6), and taking only the first land of a
        split EP proposed a grid a smaller land refused.
    """
    smallest = min((float(extent) for extent in extents), default=1.0)
    span = smallest - float(reach_mm)
    count = max(1, min(int(windows) + 1, MAX_GRID_COUNT))
    # Judged at the 3 decimals the spin box keeps: a pitch a hair above the
    # drill would be shown, and validated, equal to it.
    while count > 1 and round(span / (count - 1), 3) <= float(drill_mm):
        count -= 1
    pitch = span / (count - 1) if count > 1 else span
    return count, max(round(pitch, 3), 0.01)


#: Thermal-via mask choices of the dialog: (`ThermalVias.mask` word, Italian label).
VIA_MASK_LABELS = (
    ("tented", "Coperte dalla maschera (tented)"),
    ("open", "Scoperte anche sul lato inferiore"),
)

#: Thermal-via fill choices: (`ThermalVias.fill` word or None, Italian label).
VIA_FILL_LABELS = (
    (None, "Nessuno"),
    ("plugged", "Tappate (plugged)"),
    ("filled", "Riempite (filled)"),
    ("filled_capped", "Riempite e coperte (filled and capped)"),
)

#: Paste coverage the dialog proposes, percent: the KiCad library's
#: (`core.exposed_pad`, 1.4 mm cells x sqrt(0.65) = 1.13 mm windows). A
#: starting value the user changes, not a rule.
DEFAULT_COVERAGE_PERCENT = 65.0

#: Drill and copper diameter, mm, the dialog proposes for new thermal vias:
#: the KiCad library's QFN ThermalVias footprints (`core.exposed_pad`:
#: «(size 0.5 0.5) (drill 0.2)»). Starting values, not a rule.
DEFAULT_VIA_DRILL_MM = 0.2
DEFAULT_VIA_DIAMETER_MM = 0.5

#: Delay, ms, between the last change of a field of «Pad esposto…» and the
#: new layout shown (review 2026-11-21, F6-3): typing «0.35» or holding a
#: spin-box arrow lays the grids out once at the end, not at every keystroke.
#: A responsiveness choice of the interface, not a geometric value: OK and
#: `flush_pending` always evaluate the current fields at once.
EVALUATION_DELAY_MS = 150


class ExposedPadDialog(QDialog):
    """@brief «Pad esposto…»: paste windows, thermal vias and back copper of one exposed pad.

    @note The dialog builds an `core.exposed_pad.ExposedPadTreatment` from its
        fields and shows, at every change, the coverage achieved and the
        windows reduced or left out and the vias left out, from the same
        layout the writer uses (`generators.package.exposed_pad_pads`). A
        treatment that does not validate, that yields no window or no via, or
        that the window's `check` refuses (the whole package) is shown in red
        and OK is refused. «Rimuovi trattamento» (offered for an existing
        treatment) closes the dialog with `removed` True.
    @note With several SMD pads carrying the number, «Parti del pad esposto»
        lists them and the user ticks the lands of the EP (review 2026-11-21,
        F6-2: a signal pin sharing a tab's number was treated with the tab).
        The proposal is the treatment's own lands, else the largest lands of
        the number (`core.exposed_pad.legacy_land_ordinals`), else the land
        the command was opened on. A treatment saved without lands whose
        legacy choice leaves a land out is shown with a yellow note and OK
        stores the ticked lands explicitly (the confirmation is kept).
    @note The summary is laid out again `EVALUATION_DELAY_MS` after the last
        change (one QTimer, restarted at every change); OK evaluates the
        current fields at once, so it never accepts a stale summary.
    """

    def __init__(self, parent, tx: Callable[[str], str], number: str, lands, treatment, check: Callable,
                 clicked_land: Optional[int] = None):
        """@brief Build the dialog.

        @param parent Parent widget.
        @param tx Translation function of the window.
        @param number The exposed pad's number.
        @param lands EVERY SMD pad (`PinSpec`) carrying that number, in pin
            order: the ordinals of `ExposedPadTreatment.lands` count them.
        @param treatment The current `ExposedPadTreatment`, or None.
        @param check `treatment -> reason`: '' when the package with this
            treatment validates and builds, else the translated reason.
        @param clicked_land Ordinal in `lands` of the pad the command was
            opened on, or None: proposed alone for a NEW treatment when the
            largest lands of the number do not include it.
        """
        super().__init__(parent)
        self._tx = tx
        self._number = str(number)
        self._lands = list(lands)
        self._check = check
        self._treatment_in = treatment
        # Ordinals the treatment as opened treats (its own, or the legacy rule's).
        self._lands_in: tuple = ()
        if treatment is not None:
            self._lands_in = (tuple(ordinal for ordinal in treatment.lands if ordinal < len(self._lands))
                              if treatment.lands is not None else legacy_land_ordinals(self._lands, self._number))
            proposed = self._lands_in
        else:
            proposed = legacy_land_ordinals(self._lands, self._number)
            if (clicked_land is not None and 0 <= int(clicked_land) < len(self._lands)
                    and int(clicked_land) not in proposed):
                proposed = (int(clicked_land),)
        proposed = proposed or tuple(range(len(self._lands)))
        # A treatment saved without lands whose legacy choice leaves a land
        # out: shown with a note, and OK stores the explicit choice (R2-L3).
        self._legacy_confirmation_due = bool(treatment is not None and len(self._lands) > 1
                                             and legacy_lands_left_out(self._lands, treatment))
        #: True when the user chose «Rimuovi trattamento».
        self.removed = False
        #: The validated treatment of an accepted dialog (None until then).
        self.result_treatment: Optional[ExposedPadTreatment] = None
        self.setWindowTitle(tx("Pad esposto {number}").format(number=self._number))
        column = QVBoxLayout(self)
        intro = QLabel(tx("Finestre di pasta, via termiche e rame sul lato inferiore del pad {number}: "
                          "valori dichiarati da te e scritti nel footprint.").format(number=self._number), self)
        intro.setWordWrap(True)
        intro.setProperty("i18n_skip", True)
        column.addWidget(intro)
        #: One check box per SMD pad of the number (empty with a single land).
        self.land_boxes: list = []
        self.lands_group = None
        if len(self._lands) > 1:
            self.lands_group = QGroupBox(tx("Parti del pad esposto"), self)
            self.lands_group.setToolTip(tx("Scegli quali pad con questo numero sono il pad esposto: un pin con lo "
                                           "stesso numero (per esempio il terminale accanto alla linguetta) resta "
                                           "un pad normale."))
            lands_column = QVBoxLayout(self.lands_group)
            for ordinal, land in enumerate(self._lands):
                box = QCheckBox(tx("Parte {index}: {x} × {y} mm in ({px}; {py}) mm").format(
                    index=ordinal + 1, x=f"{float(land.pad_length_mm):g}", y=f"{float(land.pad_width_mm):g}",
                    px=f"{float(land.x_mm):g}", py=f"{float(land.y_mm):g}"), self.lands_group)
                box.setProperty("i18n_skip", True)
                box.setChecked(ordinal in proposed)
                lands_column.addWidget(box)
                self.land_boxes.append(box)
            if self._legacy_confirmation_due:
                # A treatment saved before the lands were named: the legacy
                # rule's choice is shown and the user is asked to confirm it.
                note = QLabel(tx("Il trattamento salvato non indicava le parti: è applicato alle parti più "
                                 "grandi. Controlla la scelta."), self.lands_group)
                note.setWordWrap(True)
                note.setStyleSheet(f"color: {YELLOW};")
                lands_column.addWidget(note)
            column.addWidget(self.lands_group)
        selected = [self._lands[ordinal] for ordinal in proposed if ordinal < len(self._lands)]
        first = selected[0] if selected else (self._lands[0] if self._lands else None)
        land_x = float(first.pad_length_mm) if first is not None else 1.0
        land_y = float(first.pad_width_mm) if first is not None else 1.0
        paste = treatment.paste if treatment is not None else None
        vias = treatment.vias if treatment is not None else None

        def count_box(value: int) -> QSpinBox:
            """A grid count spin box, 1 to MAX_GRID_COUNT."""
            box = QSpinBox(self)
            box.setRange(1, MAX_GRID_COUNT)
            box.setValue(int(value))
            return box

        def length_box(value: float, minimum: float = 0.0) -> QDoubleSpinBox:
            """A length spin box in mm, three decimals."""
            box = QDoubleSpinBox(self)
            box.setRange(minimum, 1000.0)
            box.setDecimals(3)
            box.setSingleStep(0.05)
            box.setSuffix(" mm")
            box.setValue(float(value))
            return box

        # Paste windows.
        self.paste_group = QGroupBox(tx("Finestre di pasta"), self)
        self.paste_group.setCheckable(True)
        self.paste_group.setChecked(treatment is None or paste is not None)
        self.paste_group.setToolTip(tx("La pasta del pad è sostituita da una griglia di finestre: il componente "
                                       "non galleggia e lo stagno non forma vuoti."))
        paste_form = QFormLayout(self.paste_group)
        self.paste_rows = count_box(paste.rows if paste is not None else 2)
        self.paste_columns = count_box(paste.columns if paste is not None else 2)
        paste_form.addRow(tx("Righe:"), self.paste_rows)
        paste_form.addRow(tx("Colonne:"), self.paste_columns)
        self.by_coverage = QRadioButton(tx("Copertura %"), self.paste_group)
        self.by_size = QRadioButton(tx("Finestra X/Y mm"), self.paste_group)
        modes = QButtonGroup(self)
        modes.addButton(self.by_coverage)
        modes.addButton(self.by_size)
        explicit = paste is not None and paste.coverage is None
        self.by_size.setChecked(explicit)
        self.by_coverage.setChecked(not explicit)
        self.coverage = QDoubleSpinBox(self)
        self.coverage.setRange(1.0, 100.0)
        self.coverage.setDecimals(1)
        self.coverage.setSuffix(" %")
        self.coverage.setValue(100.0 * float(paste.coverage) if paste is not None and paste.coverage is not None
                               else DEFAULT_COVERAGE_PERCENT)
        self.coverage.setToolTip(tx("Area di pasta voluta rispetto al rame del pad. 65 % è il valore delle "
                                    "librerie KiCad, proposto come punto di partenza, non una regola."))
        paste_form.addRow(self.by_coverage, self.coverage)
        self.window_x = length_box(paste.window_x_mm if explicit else land_x / 3, 0.01)
        self.window_y = length_box(paste.window_y_mm if explicit else land_y / 3, 0.01)
        self.window_gap = length_box(paste.gap_mm if explicit else 0.2)
        size_row = QHBoxLayout()
        size_row.addWidget(self.window_x)
        size_row.addWidget(self.window_y)
        paste_form.addRow(self.by_size, size_row)
        paste_form.addRow(tx("Distanza tra le finestre:"), self.window_gap)
        self.via_clearance_on = QCheckBox(tx("Distanza dai fori delle via"), self.paste_group)
        clearance = DEFAULT_VIA_PASTE_CLEARANCE_MM if paste is None else paste.via_clearance_mm
        self.via_clearance_on.setChecked(clearance is not None)
        self.via_clearance_on.setToolTip(tx("Una finestra più vicina al foro di una via viene ridotta. Spenta: "
                                            "nessuna distanza, i controlli segnalano la pasta sopra un foro."))
        self.via_clearance = length_box(DEFAULT_VIA_PASTE_CLEARANCE_MM if clearance is None else clearance)
        paste_form.addRow(self.via_clearance_on, self.via_clearance)
        column.addWidget(self.paste_group)

        # Thermal vias.
        self.vias_group = QGroupBox(tx("Via termiche"), self)
        self.vias_group.setCheckable(True)
        self.vias_group.setChecked(vias is not None)
        self.vias_group.setToolTip(tx("Fori metallizzati con il numero del pad esposto: portano il calore ai "
                                      "piani interni e al lato inferiore."))
        vias_form = QFormLayout(self.vias_group)
        # Proposed grid for new vias: one more row and column than the
        # windows, at the cell pitch shrunk so the outer vias sit flush with
        # the land's edge -- between and around the windows, the layout of
        # the KiCad library's ThermalVias footprints (`core.exposed_pad`:
        # 4 x 4 windows, 5 x 5 vias at 1.275 = (5.6 - 0.5) / 4 mm). A
        # starting point the user changes, not a rule: fewer vias on a land
        # too small for that many holes, judged on every land of a split EP
        # (`proposed_via_count_and_pitch`).
        window_rows = paste.rows if paste is not None else 2
        window_columns = paste.columns if paste is not None else 2
        extents_x = [float(land.pad_length_mm) for land in selected] or [land_x]
        extents_y = [float(land.pad_width_mm) for land in selected] or [land_y]
        columns_x, proposed_x = proposed_via_count_and_pitch(extents_x, window_columns, DEFAULT_VIA_DRILL_MM,
                                                             DEFAULT_VIA_DIAMETER_MM)
        rows_y, proposed_y = proposed_via_count_and_pitch(extents_y, window_rows, DEFAULT_VIA_DRILL_MM,
                                                          DEFAULT_VIA_DIAMETER_MM)
        self.via_rows = count_box(vias.rows if vias is not None else rows_y)
        self.via_columns = count_box(vias.columns if vias is not None else columns_x)
        vias_form.addRow(tx("Righe:"), self.via_rows)
        vias_form.addRow(tx("Colonne:"), self.via_columns)
        self.via_pitch_x = length_box(vias.pitch_x_mm if vias is not None else proposed_x, 0.01)
        self.via_pitch_y = length_box(vias.pitch_y_mm if vias is not None else proposed_y, 0.01)
        vias_form.addRow(tx("Passo X:"), self.via_pitch_x)
        vias_form.addRow(tx("Passo Y:"), self.via_pitch_y)
        self.via_drill = length_box(vias.drill_mm if vias is not None else DEFAULT_VIA_DRILL_MM, 0.01)
        self.via_diameter = length_box(vias.diameter_mm if vias is not None else DEFAULT_VIA_DIAMETER_MM, 0.01)
        vias_form.addRow(tx("Foro:"), self.via_drill)
        vias_form.addRow(tx("Diametro:"), self.via_diameter)
        self.via_mask = QComboBox(self)
        for word, label in VIA_MASK_LABELS:
            self.via_mask.addItem(tx(label), word)
        self.via_mask.setCurrentIndex(max(0, self.via_mask.findData(vias.mask if vias is not None else "tented")))
        vias_form.addRow(tx("Maschera:"), self.via_mask)
        self.via_fill = QComboBox(self)
        for word, label in VIA_FILL_LABELS:
            self.via_fill.addItem(tx(label), word)
        self.via_fill.setCurrentIndex(max(0, self.via_fill.findData(vias.fill if vias is not None else None)))
        self.via_fill.setToolTip(tx("KiCad non scrive il riempimento in un pad: resta come nota nella "
                                    "descrizione del footprint, per chi produce la scheda."))
        vias_form.addRow(tx("Riempimento:"), self.via_fill)
        column.addWidget(self.vias_group)
        self.bottom_land = QCheckBox(tx("Rame sul lato inferiore"), self)
        self.bottom_land.setChecked(bool(treatment is not None and treatment.bottom_land))
        self.bottom_land.setToolTip(tx("Copia del pad su B.Cu, unita al pad dalle via termiche: richiede le via."))
        column.addWidget(self.bottom_land)

        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet(f"color: {SUBTEXT};")
        self.summary.setProperty("i18n_skip", True)
        column.addWidget(self.summary)
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        self.message.setStyleSheet(f"color: {RED};")
        self.message.setProperty("i18n_skip", True)
        column.addWidget(self.message)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel, parent=self)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        #: «Rimuovi trattamento», offered only when the pad has a treatment.
        self.remove_button = None
        if treatment is not None:
            self.remove_button = self.buttons.addButton(tx("Rimuovi trattamento"),
                                                        QDialogButtonBox.ButtonRole.DestructiveRole)
            self.remove_button.clicked.connect(self._remove)
        column.addWidget(self.buttons)

        # One single-shot timer: every change restarts it, the layout runs once
        # after the last one (`EVALUATION_DELAY_MS`).
        self._evaluation_timer = QTimer(self)
        self._evaluation_timer.setSingleShot(True)
        self._evaluation_timer.setInterval(EVALUATION_DELAY_MS)
        self._evaluation_timer.timeout.connect(self._show_evaluation)
        for box in (self.paste_rows, self.paste_columns, self.coverage, self.window_x, self.window_y,
                    self.window_gap, self.via_clearance, self.via_rows, self.via_columns, self.via_pitch_x,
                    self.via_pitch_y, self.via_drill, self.via_diameter):
            box.valueChanged.connect(self._refresh)
        for widget in [self.paste_group, self.vias_group, self.by_coverage, self.by_size, self.via_clearance_on,
                       self.bottom_land] + self.land_boxes:
            widget.toggled.connect(self._refresh)
        self.via_mask.currentIndexChanged.connect(self._refresh)
        self.via_fill.currentIndexChanged.connect(self._refresh)
        self._update_enabled()
        # The first summary at once: the dialog never opens without one.
        self._show_evaluation()

    def selected_lands(self) -> tuple:
        """@brief The ordinals of the lands ticked in «Parti del pad esposto».

        @return Increasing ordinals among `lands`; (0,) with a single land;
            () when the user unticked every land (the dialog then refuses OK).
        """
        if not self.land_boxes:
            return (0,) if self._lands else ()
        return tuple(ordinal for ordinal, box in enumerate(self.land_boxes) if box.isChecked())

    def _treatment_lands(self) -> Optional[tuple]:
        """The `lands` field to store: the opened treatment's own when the user kept its lands, else the ticked ones.

        A treatment saved without lands whose legacy choice leaves a land
        out (`legacy_lands_left_out`: the yellow note asked to check it)
        stores the ticked ordinals even when unchanged: OK is the user's
        confirmation, so the warning does not come back at every load
        (review 2026-11-21, R2-L3).
        """
        selected = self.selected_lands()
        if (self._treatment_in is not None and selected == self._lands_in
                and not self._legacy_confirmation_due):
            # Unchanged: a treatment saved without lands keeps None, so
            # opening and closing the dialog is not an edit of the draft.
            return self._treatment_in.lands
        return selected or None

    def treatment(self) -> ExposedPadTreatment:
        """@brief The treatment the fields describe now, NOT validated.

        @return An `ExposedPadTreatment` of the dialog's number; coverage as
            a fraction (the field shows a percentage); lengths rounded to
            KiCad's 1 nm; `lands` the ticked ordinals (`selected_lands`), or
            the opened treatment's own value when they did not change.
        """
        def mm(box: QDoubleSpinBox) -> float:
            """The box's value, mm, without float noise."""
            return round(float(box.value()), 6) + 0.0

        paste = None
        if self.paste_group.isChecked():
            clearance = mm(self.via_clearance) if self.via_clearance_on.isChecked() else None
            if self.by_coverage.isChecked():
                paste = PasteWindows(rows=self.paste_rows.value(), columns=self.paste_columns.value(),
                                     coverage=round(float(self.coverage.value()) / 100.0, 6),
                                     via_clearance_mm=clearance)
            else:
                paste = PasteWindows(rows=self.paste_rows.value(), columns=self.paste_columns.value(),
                                     window_x_mm=mm(self.window_x), window_y_mm=mm(self.window_y),
                                     gap_mm=mm(self.window_gap), via_clearance_mm=clearance)
        vias = None
        if self.vias_group.isChecked():
            vias = ThermalVias(rows=self.via_rows.value(), columns=self.via_columns.value(),
                               pitch_x_mm=mm(self.via_pitch_x), pitch_y_mm=mm(self.via_pitch_y),
                               drill_mm=mm(self.via_drill), diameter_mm=mm(self.via_diameter),
                               mask=self.via_mask.currentData(), fill=self.via_fill.currentData())
        return ExposedPadTreatment(number=self._number, paste=paste, vias=vias,
                                   bottom_land=bool(self.bottom_land.isChecked() and vias is not None),
                                   lands=self._treatment_lands())

    def evaluate(self) -> tuple:
        """@brief What the current fields would give: the live summary and the reason they are refused.

        @return (summary, error): the translated summary line ('' when the
            treatment is refused) and '' or the translated reason.
        @note The layout of each TICKED land is the writer's own
            (`generators.package.exposed_pad_pads`), which also refuses
            declared windows or vias none of which fits; with no land ticked
            the reason says to tick one.
        @note The documented refusals are ValueError and TypeError (a value
            out of contract). An ArithmeticError (overflow, a division by
            zero) is NOT a documented refusal: it is shown as a refusal --
            this runs in a Qt slot, where an escaping exception ends the
            program through the crash handler (review 2026-11-21, F6-1) --
            and recorded with its traceback in this module's logger, so the
            defect stays visible.
        """
        from ..generators.package import exposed_pad_pads
        treatment = self.treatment()
        selected = self.selected_lands()
        if not selected:
            return "", self._tx("Spunta almeno una parte del pad esposto.")
        layouts = []
        try:
            treatment.validate()
            for ordinal in selected:
                layouts.append(exposed_pad_pads(self._lands[ordinal], treatment)[1])
        except (TypeError, ValueError) as exc:
            return "", " ".join(part for part in (str(exc), self._unprintable_reason(treatment, selected)) if part)
        except ArithmeticError as exc:
            _LOG.exception("exposed-pad layout failed for pad %s", self._number)
            return "", self._tx("Valori non calcolabili ({error}): cambia i valori.").format(error=exc)
        return self._summary(treatment, layouts), self._check(treatment)

    def _unprintable_reason(self, treatment: ExposedPadTreatment, selected) -> str:
        """Why the writer found no window although some would fit: they were reduced below the printable minimum.

        '' when the treatment does not validate, declares no windows, or no
        ticked land has a window left out for the stencil rule (R2-L1/L2:
        the writer's «no window fits» alone hid that they fit, unprintable).
        """
        from ..core.exposed_pad import exposed_pad_layout
        if treatment.paste is None:
            return ""
        try:
            treatment.validate()
            layouts = [exposed_pad_layout(self._lands[ordinal].shape, self._lands[ordinal].pad_length_mm,
                                          self._lands[ordinal].pad_width_mm, treatment)
                       for ordinal in selected]
        except (TypeError, ValueError, ArithmeticError):
            return ""
        return " ".join(self._unprintable_sentences(layouts))

    def _unprintable_sentences(self, layouts) -> list:
        """The sentences naming the windows left out because reduced below the floor each land used (P3-L2).

        One sentence per floor actually applied: the IPC-7525 ratio
        (`STENCIL_AREA_RATIO_MIN`), or -- for a land whose asked window is
        already below it -- that asked window's own ratio, stated per value
        (lands with the same value share one sentence, their counts summed).
        The value is floored to two decimals (`area_ratio_text`, Q4-L2), so a
        ratio below 0.66 is never written «0.66».
        """
        tx = self._tx
        standard, asked_floor = 0, {}
        for layout in layouts:
            if not layout.unprintable_windows:
                continue
            floor = layout.ratio_floor
            # The same test the layout used to call its asked window below the minimum.
            if floor is None or floor >= STENCIL_AREA_RATIO_MIN - FIT_EPS_MM:
                standard += layout.unprintable_windows
            else:
                # Floored, never rounded up to the threshold it is below (Q4-L2).
                key = area_ratio_text(floor)
                asked_floor[key] = asked_floor.get(key, 0) + layout.unprintable_windows
        sentences = []
        if standard:
            sentences.append(tx("{count} finestre ridotte sotto il minimo stampabile sono omesse (rapporto d'area "
                                "{ratio} della IPC-7525 con uno stencil di {thickness} mm, spessore ipotizzato)."
                                ).format(count=standard, ratio=f"{STENCIL_AREA_RATIO_MIN:g}",
                                         thickness=f"{ASSUMED_STENCIL_THICKNESS_MM:g}"))
        for floor, count in asked_floor.items():
            sentences.append(tx("{count} finestre ridotte sotto la misura chiesta sono omesse: la misura chiesta ha "
                                "già un rapporto d'area di {asked}, sotto {ratio} della IPC-7525 con uno stencil di "
                                "{thickness} mm (spessore ipotizzato), e una finestra più piccola non è scritta."
                                ).format(count=count, asked=floor, ratio=f"{STENCIL_AREA_RATIO_MIN:g}",
                                         thickness=f"{ASSUMED_STENCIL_THICKNESS_MM:g}"))
        return sentences

    def _asked_below_sentences(self, layouts) -> list:
        """The sentences naming the windows written at an asked size below the printable minimum, per land (P3-L2).

        One sentence per asked area ratio (lands with the same value share
        one, their counts summed): the ratio was taken from the first land
        only, so a split EP of unequal lands named one value for all. The
        value is floored to two decimals (`area_ratio_text`, Q4-L2): a ratio
        in [0.655, 0.66) printed «0.66 contro 0.66» when rounded.
        """
        by_ratio = {}
        for layout in layouts:
            if layout.asked_below_ratio_windows and layout.asked_ratio is not None:
                # Floored, never rounded up to the threshold it is below (Q4-L2).
                key = area_ratio_text(layout.asked_ratio)
                by_ratio[key] = by_ratio.get(key, 0) + layout.asked_below_ratio_windows
        return [self._tx("{count} finestre alla misura chiesta sono sotto il minimo stampabile ipotizzato "
                         "(rapporto d'area {asked} contro {ratio} della IPC-7525 con uno stencil di "
                         "{thickness} mm): sono scritte come chieste, ma una finestra ridotta sotto la "
                         "misura chiesta è omessa.").format(
                    count=count, asked=asked, ratio=f"{STENCIL_AREA_RATIO_MIN:g}",
                    thickness=f"{ASSUMED_STENCIL_THICKNESS_MM:g}")
                for asked, count in by_ratio.items()]

    def _summary(self, treatment: ExposedPadTreatment, layouts) -> str:
        """The live line: coverage achieved, windows kept/reduced/left out, vias kept/left out."""
        tx = self._tx
        parts = []
        if treatment.paste is not None:
            land_area = sum(layout.land_area_mm2 for layout in layouts)
            paste_area = sum(layout.paste_area_mm2 for layout in layouts)
            coverage = 100.0 * paste_area / land_area if land_area > 0 else 0.0
            parts.append(tx("Copertura della pasta ottenuta: {coverage} %.").format(coverage=f"{coverage:.1f}"))
            parts.append(tx("Finestre: {kept}, ridotte {reduced}, omesse {omitted}.").format(
                kept=sum(len(layout.windows) for layout in layouts),
                reduced=sum(layout.reduced_windows for layout in layouts),
                omitted=sum(layout.omitted_windows for layout in layouts)))
            # Left out by the stencil rule, not because no size fits (F6-5),
            # and written as asked below the assumed minimum (R2-L2): each
            # with the floor and the asked ratio of its own land (P3-L2).
            parts.extend(self._unprintable_sentences(layouts))
            parts.extend(self._asked_below_sentences(layouts))
        if treatment.vias is not None:
            parts.append(tx("Via termiche: {kept}, omesse {omitted}.").format(
                kept=sum(len(layout.vias) for layout in layouts),
                omitted=sum(layout.omitted_vias for layout in layouts)))
        if len(self._lands) > 1:
            parts.append(tx("Parti trattate: {selected} su {count}; finestre e via sono disposte in ciascuna."
                            ).format(selected=len(layouts), count=len(self._lands)))
        return " ".join(parts)

    def _refresh(self, *_args) -> None:
        """A field changed: enable the fields of the chosen modes now, lay the grids out after the pause."""
        self._update_enabled()
        self._evaluation_timer.start()

    def flush_pending(self) -> None:
        """@brief Show at once the summary a pending change would show after `EVALUATION_DELAY_MS`.

        @note A no-op when no change is pending. For callers that read the
            summary right after setting a field (tests, OK).
        """
        if self._evaluation_timer.isActive():
            self._evaluation_timer.stop()
            self._show_evaluation()

    def _show_evaluation(self) -> None:
        """Show the summary or the reason of a refusal, and enable OK accordingly."""
        summary, error = self.evaluate()
        self.summary.setText(summary)
        self.message.setText(error)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not error)

    def _update_enabled(self) -> None:
        """Enable the fields of the chosen modes; back copper only with vias."""
        coverage = self.by_coverage.isChecked()
        self.coverage.setEnabled(coverage)
        for box in (self.window_x, self.window_y, self.window_gap):
            box.setEnabled(not coverage)
        self.via_clearance.setEnabled(self.via_clearance_on.isChecked())
        vias = self.vias_group.isChecked()
        if not vias and self.bottom_land.isChecked():
            # Back copper needs the vias that join it to the pad.
            self.bottom_land.blockSignals(True)
            self.bottom_land.setChecked(False)
            self.bottom_land.blockSignals(False)
        self.bottom_land.setEnabled(vias)

    def accept(self) -> None:
        """@brief OK: refused, with the reason shown, while the treatment is refused (judged on the fields now)."""
        self._evaluation_timer.stop()
        summary, error = self.evaluate()
        if error:
            self.summary.setText(summary)
            self.message.setText(error)
            return
        self.result_treatment = self.treatment()
        self.removed = False
        super().accept()

    def _remove(self) -> None:
        """«Rimuovi trattamento»: close the dialog asking for the treatment to go."""
        self._evaluation_timer.stop()
        self.removed = True
        self.result_treatment = None
        super().accept()

    def done(self, result: int) -> None:
        """@brief Qt override: close the dialog with no layout left pending (OK, Cancel, Esc, «Rimuovi»).

        @param result The dialog code.
        """
        self._evaluation_timer.stop()
        super().done(result)
