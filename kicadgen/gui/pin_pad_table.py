"""@brief One table of the symbol pins and the footprint pads, by number (item 19).

@details The program's invariant is that the symbol pins ARE the footprint
pads: the pinout only names them. Before, the two lists lived in two tabs
(the symbol's pin grid, the footprint drawing) and a pin without a pad, or a
pad without a pin, was found by the KiCad tab's check. This table lists,
per number, the symbol pin (name, electrical type, hidden, stack) beside the
footprint pad (shape, size, position, type), and flags the rows that break
the invariant.

The pin = pad comparison (review of W5b, table 4; reworded after review R2
of 2026-11-19, L5, which found this paragraph promising more than the code
kept). What is shared, pure (no Qt):

- `pin_number_text` -- how a pin row's number is read (stripped text; a
  missing or None number is '', a pin without a number);
- `is_electrical_pad` / `electrical_pads` -- which footprint pads are pins;
- `match_pins_to_pads` -- the judgement of a pin number list against an
  electrical pad number list.

This table (`pin_pad_rows`, `pin_pad_match`) and the window's gate before a
symbol is applied or written (`MainWindow._symbol_pad_mismatch`) call the SAME
comparison, `match_pins_to_pads`, so the table never shows «pin e pad» (pin
and pad) for a pin list the gate refuses, nor the other way round -- PROVIDED
both are handed the same pad numbers. Which pads the gate is handed is chosen
by the window's own pad lists; they agree with this table only where those
lists filter the pads through `is_electrical_pad` too. This module does not
and cannot enforce that.

The table is NOT a second writer. Every edit it offers goes through the
command that owns the datum, given by the owner window as callables:

- the pin name and the electrical type through the symbol editor's own
  commands (`SymbolTab.set_pin_name` / `set_pin_type`): one undo step, the
  draft, the stack rules; a refusal comes back as text and is shown;
- the other pin attributes through the symbol editor's pin dialog
  (`SymbolTab.open_pin_dialog`);
- the pad through the footprint preview's pad editor (the dialog that
  checks a pad edit as the writer will, `MainWindow._checked_pad_edit`).

After each edit the table reads both lists again from the owner, so it never
shows a value the editors do not hold.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
                             QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..core.pad_numbering import natural_key

#: Row status: the pin and its pad are both there.
STATUS_OK = "ok"
#: Row status: a symbol pin with no footprint pad of that number.
STATUS_PIN_WITHOUT_PAD = "pin_without_pad"
#: Row status: a footprint pad with no symbol pin of that number.
STATUS_PAD_WITHOUT_PIN = "pad_without_pin"
#: Row status: several symbol pins carry the number (a pad is ONE pin).
STATUS_DUPLICATE_PIN = "duplicate_pin"
#: Row status: a symbol pin without a number (it can match no pad).
STATUS_UNNUMBERED_PIN = "unnumbered_pin"

#: Status column text of each status (Italian sources, translated by the dialog).
STATUS_SOURCES = {STATUS_OK: "Pin e pad", STATUS_PIN_WITHOUT_PAD: "Pin senza pad",
                  STATUS_PAD_WITHOUT_PIN: "Pad senza pin", STATUS_DUPLICATE_PIN: "Numero ripetuto",
                  STATUS_UNNUMBERED_PIN: "Pin senza numero"}

#: Column headers (Italian sources), in column order.
COLUMN_SOURCES = ("Numero", "Nome", "Tipo elettrico", "Nascosto", "Pila", "Forma", "Dimensioni",
                  "Posizione", "Tipo", "Stato")
(COLUMN_NUMBER, COLUMN_NAME, COLUMN_TYPE, COLUMN_HIDDEN, COLUMN_STACK, COLUMN_SHAPE, COLUMN_SIZE,
 COLUMN_POSITION, COLUMN_PAD_TYPE, COLUMN_STATUS) = range(len(COLUMN_SOURCES))

#: Background of a row that breaks the invariant: a translucent warning
#: tint, readable on the dark and the light theme alike (the status column
#: says it in words too, colour is never the only information).
FLAGGED_ROW_COLOR = QColor(250, 179, 135, 70)

#: KiCad's pad type of a mechanical (non-plated) hole: never a pin, whatever
#: number it carries (KiCad gives an NPTH no net).
NPTH_PAD_TYPE = "np_thru_hole"

#: Remedy of a footprint pad no symbol pin has the number of. The symbol
#: editor gets one pin per pad of the footprint at every reload
#: (`SymbolTab.set_data` with the pad numbers, run when its tab is shown,
#: `MainWindow._refresh_symbol_tab`), so such a pad only means the editor was
#: not reloaded since the pad appeared; the commands named exist.
PAD_WITHOUT_PIN_REMEDY = (
    "Nessun pin del simbolo ha questo numero: il simbolo prende un pin per ogni pad del footprint quando "
    "si ricarica. Apri il tab Simbolo (se ha modifiche non applicate, premi prima «Applica» o «Annulla»), "
    "oppure elimina il pad nel tab Footprint.")

#: Why a row of several pins with one number, or of a pin without a number,
#: cannot be edited from the table: the editor's commands name a pin by its
#: number, which here names no single pin. The command named exists and
#: removes exactly these pins when they have no pad (`SymbolTab.absent_pins`).
AMBIGUOUS_PIN_REASON = (
    "Più pin del simbolo hanno questo numero, o nessun numero: la tabella non sa quale modificare. Un pin "
    "assente dal footprint si toglie con «Rimuovi i pin assenti dal footprint» nel tab Simbolo.")


# ── The one pin = pad rule (pure) ─────────────────────────────────────────

def pin_number_text(number) -> str:
    """@brief A pin row's number as the comparison reads it: stripped text, '' for none.

    @param number The row's `pin` value (text, an int, None or missing).
    @return The stripped text; '' for None or a blank, which is a pin
        WITHOUT a number (never the text «None»).
    @note The one reading of `match_pins_to_pads` and `pin_pad_rows`
        (review R2 of 2026-11-19, L5: a row with `pin: None` was a pin
        without a number for the comparison but a pin numbered «None» for
        the table).
    """
    return "" if number is None else str(number).strip()


def is_electrical_pad(number, pad_type, exposed_pad_role=None) -> bool:
    """@brief Whether a footprint pad is a pin of the symbol: the one rule.

    @param number The pad number (text).
    @param pad_type KiCad pad type («smd», «thru_hole», «np_thru_hole», …).
    @param exposed_pad_role `Pad.exposed_pad_role`: None for an ordinary
        pad, set on a paste window or a thermal via added for an exposed pad.
    @return True for a pad with a number that is not a mechanical hole and
        not a helper of an exposed pad.
    @note A non-plated hole is judged by its TYPE, never by its number: an
        NPTH may carry one («MH») and is still no pin. A pad without a number
        has nothing to connect a pin to. A paste window or a thermal via
        carries the number of its exposed pad but is not another pin of it.
        Several pads with one number (a land in two parts) are ONE pin.
    """
    return (number is not None and bool(str(number).strip()) and str(pad_type) != NPTH_PAD_TYPE
            and exposed_pad_role is None)


@dataclass(frozen=True)
class PinPadMatch:
    """@brief How a list of symbol pin numbers matches a list of electrical pad numbers.

    @note Every field is in natural number order. `pad_count` counts the
        distinct pad numbers (several pads with one number are one pin).
    """

    duplicate_pins: tuple
    unnumbered_pins: int
    pins_without_pad: tuple
    pads_without_pin: tuple
    pad_count: int

    @property
    def matches(self) -> bool:
        """@brief Whether every electrical pad has exactly one pin and every pin a pad.

        @return False for a repeated or empty pin number, a pin without a
            pad, a pad without a pin, or a footprint without any electrical
            pad (nothing for a symbol to stand for).
        """
        return not (self.duplicate_pins or self.unnumbered_pins or self.pins_without_pad
                    or self.pads_without_pin) and self.pad_count > 0


def match_pins_to_pads(pin_numbers: Iterable, pad_numbers: Iterable) -> PinPadMatch:
    """@brief Judge the symbol's pin numbers against the footprint's electrical pad numbers.

    @param pin_numbers One number per symbol pin (row), as text; repeats and
        blanks are what this judges, so they are NOT removed by the caller.
    @param pad_numbers The numbers of the pads that are pins
        (`is_electrical_pad`), as text; a number repeated by several pads is
        one pin, and a blank one is no pin (the same rule).
    @return A `PinPadMatch`. Numbers are compared as stripped text, never by
        name or as integers: «A1» and «1» are different, «01» is not «1».
    @note The comparison `MainWindow._symbol_pad_mismatch` calls before a
        symbol is applied or written (unique pin numbers, none empty, the same
        set as the pads, at least one pad): for the same two lists `matches`
        is False exactly when that check refuses. Which pads the window hands
        it is the window's choice (`is_electrical_pad` is the filter to use).
    """
    seen, repeated, unnumbered = set(), set(), 0
    for number in pin_numbers or ():
        text = pin_number_text(number)
        if not text:
            unnumbered += 1
        elif text in seen:
            repeated.add(text)
        else:
            seen.add(text)
    pads = {pin_number_text(number) for number in pad_numbers or ()} - {""}
    return PinPadMatch(tuple(sorted(repeated, key=natural_key)), unnumbered,
                       tuple(sorted(seen - pads, key=natural_key)), tuple(sorted(pads - seen, key=natural_key)),
                       len(pads))


# ── The table's model ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class PadSummary:
    """@brief What the table shows of one footprint pad.

    @note `size` is (width, height) mm, `at` (x, y) mm in footprint
        coordinates (Y down, as KiCad writes them), `rotation` degrees.
    """

    shape: str
    size: tuple
    at: tuple
    pad_type: str
    rotation: float = 0.0


def pad_summary(pad) -> PadSummary:
    """@brief The table's view of a `core.footprint.Pad`.

    @param pad A footprint pad.
    @return Its shape, size, position, type and rotation.
    """
    return PadSummary(str(pad.shape), (float(pad.size[0]), float(pad.size[1])),
                      (float(pad.at[0]), float(pad.at[1])), str(pad.pad_type), float(pad.rotation or 0.0))


def electrical_pads(pads) -> list:
    """@brief The pads that are pins (`is_electrical_pad`).

    @param pads The pads of a built `core.footprint.Footprint`, or any pad
        records with `number` and, when known, `pad_type` and
        `exposed_pad_role` (a record without them is judged by its number).
    @return Those pads, in the order given.
    """
    return [pad for pad in pads or ()
            if is_electrical_pad(getattr(pad, "number", None), getattr(pad, "pad_type", None),
                                 getattr(pad, "exposed_pad_role", None))]


def electrical_pad_numbers(pads) -> list:
    """@brief The distinct numbers of the pads that are pins: what a symbol's pin numbers are compared with.

    @param pads Pad records as `electrical_pads` takes them.
    @return Stripped numbers (`pin_number_text`), first occurrence order;
        several pads with one number (a land in two parts) give it once.
    @note The pad list to hand `match_pins_to_pads` (review R2 of
        2026-11-19, L5): a window filter that keeps an NPTH or an
        exposed-pad helper would judge a pin list against pads that are no
        pins.
    """
    return list(dict.fromkeys(pin_number_text(pad.number) for pad in electrical_pads(pads)))


def pin_pad_match(pin_rows, pads) -> PinPadMatch:
    """@brief `match_pins_to_pads` of the table's two lists: the pin rows and the built footprint's pads.

    @param pin_rows The symbol's pin rows (dicts with `pin`).
    @param pads The footprint's pads (`core.footprint.Pad`).
    @return The match, by the one rule.
    """
    return match_pins_to_pads([row.get("pin") for row in pin_rows or ()],
                              [pad.number for pad in electrical_pads(pads)])


@dataclass(frozen=True)
class PinPadRow:
    """@brief One number of the table: its symbol pin(s) and its footprint pads.

    @note `pin` is None when no symbol pin has the number; `pads` is empty
        when no pad has it. A number may have several pads (a land split in
        two, a terminal with a pad on each side): they are one pin. A number
        several pins carry keeps the first as `pin` and the others in
        `duplicates`; a pin without a number has a row of its own with
        `number` ''.
    """

    number: str
    pin: Optional[dict]
    pads: tuple
    stack: tuple = ()
    duplicates: tuple = ()

    @property
    def status(self) -> str:
        """@brief The row's status: one of the `STATUS_*` values.

        @return The identity problems (no number, a repeated number) first:
            such a row cannot be paired with a pad at all.
        """
        if self.pin is not None and not self.number:
            return STATUS_UNNUMBERED_PIN
        if self.duplicates:
            return STATUS_DUPLICATE_PIN
        if self.pin is not None and self.pads:
            return STATUS_OK
        return STATUS_PIN_WITHOUT_PAD if self.pin is not None else STATUS_PAD_WITHOUT_PIN

    @property
    def editable_pin(self) -> bool:
        """@brief Whether the row names ONE symbol pin, so the editor's commands (by number) can edit it.

        @return False without a pin, without a number, or with a number several pins carry.
        """
        return self.pin is not None and bool(self.number) and not self.duplicates


def pin_pad_rows(pin_rows, pads, stacks: Optional[Callable[[str], list]] = None) -> list:
    """@brief Pair the symbol pins with the footprint pads by number.

    @param pin_rows The symbol's pin rows (dicts with `pin`, `name`,
        `electrical_type`, `symbol_pin_hidden`), in any order.
    @param pads The footprint's pads (`core.footprint.Pad`); only the pins
        among them are listed (`is_electrical_pad`).
    @param stacks Optional callable: the numbers stacked with a pin
        (`SymbolTab.stack_members`), [] for a lone pin.
    @return One `PinPadRow` per number of either list, in natural number
        order («2» before «10»), then one row per pin without a number.
        Numbers are compared as stripped text, never by name: «A1» and «1»
        are different pins.
    @note Nothing is merged or dropped: a number several pins carry is ONE
        row flagged `STATUS_DUPLICATE_PIN` (with every pin), a pin without a
        number a row flagged `STATUS_UNNUMBERED_PIN` -- the two cases the
        window's gate refuses (review of W5b, table 4).
    """
    by_number: dict = {}
    unnumbered = []
    for row in pin_rows or ():
        # The comparison's own reading: a `pin` None is a pin without a number.
        number = pin_number_text(row.get("pin"))
        if number:
            by_number.setdefault(number, [[], []])[0].append(row)
        else:
            unnumbered.append(row)
    for pad in electrical_pads(pads):
        by_number.setdefault(pin_number_text(pad.number), [[], []])[1].append(pad_summary(pad))
    result = []
    for number in sorted(by_number, key=natural_key):
        pins, pad_list = by_number[number]
        pin = pins[0] if pins else None
        stack = tuple(stacks(number) or ()) if (stacks is not None and pin is not None) else ()
        result.append(PinPadRow(number, pin, tuple(pad_list), stack if len(stack) > 1 else (),
                                tuple(pins[1:])))
    result.extend(PinPadRow("", row, ()) for row in unnumbered)
    return result


def mismatch_counts(rows) -> tuple:
    """@brief How many rows are flagged a pin without a pad, and a pad without a pin.

    @param rows `pin_pad_rows` output.
    @return (pins without a pad, pads without a pin), by row status: a row
        of a repeated or empty number has its own status and is not counted
        here (`pin_pad_match` lists those).
    """
    pins = sum(1 for row in rows if row.status == STATUS_PIN_WITHOUT_PAD)
    pads = sum(1 for row in rows if row.status == STATUS_PAD_WITHOUT_PIN)
    return pins, pads


def _mm(value: float) -> str:
    """A length in mm as the table writes it: up to three decimals, no trailing zeros."""
    return f"{value:.3f}".rstrip("0").rstrip(".") if value == value else "?"


class PinPadTableDialog(QDialog):
    """@brief The pin/pad table, reachable from the symbol and the footprint tabs.

    @note Modal: while it is open no other edit can change the lists under
        it; each edit it starts is a modal command of its own, after which
        the table reads both lists again (`refresh`).
    """

    def __init__(self, tx: Callable[[str], str], provider: Callable[[], tuple], *,
                 type_choices: Callable[[], list], set_name: Callable[[str, str], str],
                 set_type: Callable[[str, str], str], edit_pin: Callable[[str], None],
                 edit_pad: Callable[[str], None], pad_edit_refusal: Callable[[str], str],
                 parent=None):
        """@brief Build the dialog and fill it.

        @param tx Catalog lookup (Italian source -> current language).
        @param provider Callable returning (pin rows, pads, stacks callable)
            as `pin_pad_rows` takes them, read again after every edit.
        @param type_choices Callable returning [(label, electrical type)] of
            the symbol editor's type column.
        @param set_name Callable (number, name) -> str: the symbol editor's
            own rename of a pin (`SymbolTab.set_pin_name`); '' when the draft
            holds the name, else why not (shown in the summary).
        @param set_type Callable (number, type) -> str: its own type change
            of that ONE pin (`SymbolTab.set_pin_type`); '' or the reason.
        @param edit_pin Callable (number): the symbol editor's pin dialog.
        @param edit_pad Callable (number): the footprint preview's pad editor.
        @param pad_edit_refusal Callable (number) -> '' when the pad can be
            edited, else the reason shown as the disabled button's tooltip.
        @param parent Owner widget.
        @note CONTRACT CHANGED 2026-11-19 (review of W5b, table 6): `set_name`
            and `set_type` return '' or a reason, not a bool, so a rename the
            stack rule refuses is said in the table instead of vanishing.
        """
        super().__init__(parent)
        self.tx = tx
        self._provider = provider
        self._type_choices = type_choices
        self._set_name = set_name
        self._set_type = set_type
        self._edit_pin = edit_pin
        self._edit_pad = edit_pad
        self._pad_edit_refusal = pad_edit_refusal
        #: True while the program fills the cells: no handler reacts.
        self._filling = False
        #: The rows on screen (`pin_pad_rows`), in table order.
        self.rows: list = []
        #: The match of the lists on screen (`pin_pad_match`), the summary's source.
        self.match: Optional[PinPadMatch] = None
        #: (pin number, reason) of the last edit the symbol editor refused,
        #: None when the last edit was accepted: said in the summary.
        self.refusal: Optional[tuple] = None
        self.setWindowTitle(tx("Tabella pin/pad"))
        self.setModal(True)
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setProperty("i18n_skip", True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, len(COLUMN_SOURCES))
        self.table.setProperty("i18n_skip", True)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                   | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemSelectionChanged.connect(self._refresh_buttons)
        self.table.cellDoubleClicked.connect(self._double_clicked)
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        self.edit_pin_button = QPushButton(tx("Modifica pin…"))
        self.edit_pin_button.setProperty("i18n_skip", True)
        self.edit_pin_button.clicked.connect(lambda _checked=False: self._run_pin_dialog())
        self.edit_pad_button = QPushButton(tx("Modifica pad…"))
        self.edit_pad_button.setProperty("i18n_skip", True)
        self.edit_pad_button.clicked.connect(lambda _checked=False: self._run_pad_dialog())
        close = QPushButton(tx("Chiudi"))
        close.setProperty("i18n_skip", True)
        close.clicked.connect(self.accept)
        buttons.addWidget(self.edit_pin_button)
        buttons.addWidget(self.edit_pad_button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.resize(980, 520)
        self.refresh()

    # ── Filling ────────────────────────────────────────────────────────────

    def refresh(self) -> None:
        """@brief Read both lists from the owner again and show them, keeping the selected number."""
        selected = self._selected_row()
        pin_rows, pads, stacks = self._provider()
        self.rows = pin_pad_rows(pin_rows, pads, stacks)
        self.match = pin_pad_match(pin_rows, pads)
        self._filling = True
        try:
            self.table.setHorizontalHeaderLabels([self.tx(source) for source in COLUMN_SOURCES])
            self.table.setRowCount(len(self.rows))
            for index, row in enumerate(self.rows):
                self._fill_row(index, row)
        finally:
            self._filling = False
        self.summary.setText(self.summary_text())
        if selected is not None and selected.number:
            self.select_number(selected.number)
        self._refresh_buttons()

    def summary_text(self) -> str:
        """@brief The sentence above the table: what breaks the pin = pad rule, or that nothing does.

        @return Translated text, from `match` (the one rule) and, last, the
            refusal of the latest edit (`refusal`).
        """
        match = self.match or match_pins_to_pads((), ())
        parts = []
        if match.pins_without_pad or match.pads_without_pin:
            parts.append(self.tx(
                "{pins} pin senza pad e {pads} pad senza pin: i pin del simbolo devono essere esattamente "
                "i pad del footprint. Le righe evidenziate dicono quale manca.").format(
                    pins=len(match.pins_without_pad), pads=len(match.pads_without_pin)))
        if match.duplicate_pins:
            parts.append(self.tx("Numeri usati da più pin del simbolo: {numbers}. A ogni pad corrisponde un "
                                 "solo pin.").format(numbers=", ".join(match.duplicate_pins)))
        if match.unnumbered_pins:
            parts.append(self.tx("{count} pin del simbolo senza numero: un pin senza numero non corrisponde a "
                                 "nessun pad.").format(count=match.unnumbered_pins))
        if match.matches:
            parts.append(self.tx("Ogni pin del simbolo ha il suo pad e ogni pad il suo pin ({count})."
                                 ).format(count=match.pad_count))
        elif not parts:
            # No pin and no electrical pad: the gate refuses an empty pair too.
            parts.append(self.tx("Nessun pin del simbolo e nessun pad elettrico del footprint."))
        if self.refusal is not None:
            number, reason = self.refusal
            parts.append(self.tx("Pin {number} non modificato: {reason}").format(number=number, reason=reason))
        return " ".join(parts)

    def _fill_row(self, index: int, row: PinPadRow) -> None:
        """Write one table row: pin columns (editable name, type combo), pad columns, status."""
        flagged = row.status != STATUS_OK
        pin = row.pin or {}
        pins = (row.pin,) + row.duplicates if row.pin is not None else ()
        pad = row.pads[0] if row.pads else None
        read_only = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        texts = {
            COLUMN_NUMBER: row.number,
            # Every pin of a repeated number is named: the user sees which ones collide.
            COLUMN_NAME: " / ".join(str(each.get("name", "")) for each in pins),
            # A check mark, language-neutral, as the symbol's pin grid shows the flag.
            COLUMN_HIDDEN: "✓" if row.pin is not None and pin.get("symbol_pin_hidden") else "",
            COLUMN_STACK: ", ".join(row.stack),
            COLUMN_SHAPE: "" if pad is None else pad.shape + (f" ×{len(row.pads)}" if len(row.pads) > 1 else ""),
            COLUMN_SIZE: "" if pad is None else f"{_mm(pad.size[0])} × {_mm(pad.size[1])} mm",
            COLUMN_POSITION: "" if pad is None else f"X {_mm(pad.at[0])}  Y {_mm(pad.at[1])} mm",
            COLUMN_PAD_TYPE: "" if pad is None else pad.pad_type,
            COLUMN_STATUS: self.tx(STATUS_SOURCES[row.status]),
        }
        for column in range(len(COLUMN_SOURCES)):
            if column == COLUMN_TYPE:
                continue
            item = self.table.item(index, column)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(index, column, item)
            item.setText(texts.get(column, ""))
            editable = column == COLUMN_NAME and row.editable_pin
            item.setFlags(read_only | Qt.ItemFlag.ItemIsEditable if editable else read_only)
            item.setBackground(FLAGGED_ROW_COLOR if flagged else QColor(0, 0, 0, 0))
        self._fill_type_cell(index, row, pins)

    def _fill_type_cell(self, index: int, row: PinPadRow, pins: tuple) -> None:
        """The electrical type: a combo for ONE pin, read-only text for several or none."""
        if not row.editable_pin:
            labels = dict((kind, label) for label, kind in self._type_choices())
            self.table.removeCellWidget(index, COLUMN_TYPE)
            item = self.table.item(index, COLUMN_TYPE) or QTableWidgetItem()
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            kinds = dict.fromkeys(str(each.get("electrical_type", "passive")) for each in pins)
            item.setText(" / ".join(labels.get(kind, kind) for kind in kinds))
            item.setBackground(FLAGGED_ROW_COLOR)
            self.table.setItem(index, COLUMN_TYPE, item)
            return
        combo = QComboBox()
        combo.setProperty("i18n_skip", True)
        for label, kind in self._type_choices():
            combo.addItem(label, kind)
        combo.setCurrentIndex(max(0, combo.findData(row.pin.get("electrical_type", "passive"))))
        combo.activated.connect(lambda _i, number=row.number, box=combo: self._type_chosen(number, box))
        self.table.setCellWidget(index, COLUMN_TYPE, combo)

    # ── Selection ──────────────────────────────────────────────────────────

    def selected_number(self) -> Optional[str]:
        """@brief The number of the selected row, None without a selection.

        @return The pin/pad number ('' for a pin without a number), or None.
        """
        row = self._selected_row()
        return None if row is None else row.number

    def select_number(self, number: str) -> bool:
        """@brief Select the row of a number.

        @param number Pin/pad number.
        @return True when a row has it.
        """
        for index, row in enumerate(self.rows):
            if row.number == str(number):
                self.table.selectRow(index)
                return True
        return False

    def _selected_row(self) -> Optional[PinPadRow]:
        """The `PinPadRow` of the selection, or None."""
        model = self.table.selectionModel()
        rows = model.selectedRows() if model is not None else []
        if not rows or not 0 <= rows[0].row() < len(self.rows):
            return None
        return self.rows[rows[0].row()]

    def _refresh_buttons(self) -> None:
        """Enable «Modifica pin…»/«Modifica pad…» for the selected row, or disable them with the reason."""
        row = self._selected_row()
        if row is None:
            reason = self.tx("Seleziona una riga della tabella.")
            for button in (self.edit_pin_button, self.edit_pad_button):
                button.setEnabled(False)
                button.setToolTip(reason)
            return
        self.edit_pin_button.setEnabled(row.editable_pin)
        self.edit_pin_button.setToolTip(
            "" if row.editable_pin else self.tx(PAD_WITHOUT_PIN_REMEDY) if row.pin is None
            else self.tx(AMBIGUOUS_PIN_REASON))
        if not row.pads:
            refusal = self.tx("Nessun pad del footprint ha questo numero: aggiungilo nel tab Footprint, oppure "
                              "togli il pin con «Rimuovi i pin assenti dal footprint» nel tab Simbolo.")
        else:
            refusal = self._pad_edit_refusal(row.number)
        self.edit_pad_button.setEnabled(not refusal)
        self.edit_pad_button.setToolTip(refusal)

    # ── Edits through the owners' commands ────────────────────────────────

    def _item_changed(self, item) -> None:
        """A name typed in the table: handed to the symbol editor's rename, then the table is read again."""
        if self._filling or item.column() != COLUMN_NAME or not 0 <= item.row() < len(self.rows):
            return
        row = self.rows[item.row()]
        if not row.editable_pin:
            return
        self._note_outcome(row.number, self._set_name(row.number, item.text()))
        self.refresh()

    def _type_chosen(self, number: str, combo: QComboBox) -> None:
        """A type chosen in the table: handed to the symbol editor's type change of that pin, then the table is read again."""
        if self._filling:
            return
        self._note_outcome(number, self._set_type(number, combo.currentData()))
        self.refresh()

    def _note_outcome(self, number: str, reason) -> None:
        """Remember the refusal of an edit for the summary ('' or None: accepted, the last refusal is dropped)."""
        self.refusal = (number, str(reason)) if reason else None

    def _double_clicked(self, index: int, column: int) -> None:
        """A double click on a pad column opens the pad editor, on a pin column (not the name) the pin dialog."""
        if not 0 <= index < len(self.rows):
            return
        self.table.selectRow(index)
        if column in (COLUMN_SHAPE, COLUMN_SIZE, COLUMN_POSITION, COLUMN_PAD_TYPE):
            if self.edit_pad_button.isEnabled():
                self._run_pad_dialog()
        elif column in (COLUMN_HIDDEN, COLUMN_STACK, COLUMN_NUMBER):
            if self.edit_pin_button.isEnabled():
                self._run_pin_dialog()

    def _run_pin_dialog(self) -> None:
        """«Modifica pin…»: the symbol editor's pin dialog for the selected pin, then a refresh."""
        row = self._selected_row()
        if row is None or not row.editable_pin:
            return
        self._edit_pin(row.number)
        self.refresh()

    def _run_pad_dialog(self) -> None:
        """«Modifica pad…»: the footprint preview's pad editor for the selected pad, then a refresh."""
        row = self._selected_row()
        if row is None or not row.pads or self._pad_edit_refusal(row.number):
            return
        self._edit_pad(row.number)
        self.refresh()
