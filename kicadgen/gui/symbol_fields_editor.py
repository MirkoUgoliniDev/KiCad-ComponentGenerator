"""@brief The «Campi» (fields) section of the symbol tab: the user's own properties of the symbol.

The editor holds no state of its own beyond what it shows: every user action
(add, remove, rename, new value, visible flag, move up or down) emits the
WHOLE new list through `fields_edited`, and the symbol tab commits it to the
draft as one undo step; the tab then shows the draft's list again with
`set_fields`, which never emits.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QMenu, QTableWidget, QTableWidgetItem,
                             QToolButton, QVBoxLayout, QWidget)

from ..generators.symbol import SUGGESTED_FIELD_NAMES, SymbolField

#: Italian sources of the three column headers.
FIELD_COLUMN_SOURCES = ('Nome', 'Valore', 'Visibile')
#: Italian source of the section title (a toggle that shows or hides the section).
FIELDS_TITLE_SOURCE = 'Campi'
#: Italian source of the menu entry adding a field without a name.
EMPTY_FIELD_SOURCE = 'Campo senza nome'
#: Italian sources of the tooltips of the four buttons.
ADD_TOOLTIP_SOURCE = 'Aggiungi un campo al simbolo: un nome suggerito o un campo da nominare'
REMOVE_TOOLTIP_SOURCE = 'Togli il campo selezionato'
UP_TOOLTIP_SOURCE = 'Sposta su il campo selezionato'
DOWN_TOOLTIP_SOURCE = 'Sposta giù il campo selezionato'
#: Italian source of the tooltip of the table.
TABLE_TOOLTIP_SOURCE = ('Campi propri del simbolo (codice del produttore, fornitore…), scritti nel file KiCad dopo '
                        'quelli standard. Nascosti nello schema se «Visibile» è spento.')
#: Italian source of the tooltip of the disabled section: the fields are
#: stored on the pin rows, so a symbol without pins cannot hold them.
NO_PINS_TOOLTIP_SOURCE = 'Nessun pin nel simbolo: i campi si salvano con i pin. Carica o analizza un progetto.'


class SymbolFieldsEditor(QWidget):
    """@brief A compact table of the user fields with add, remove and reorder buttons.

    @param tx Translation of an Italian source into the interface language.
    @param parent Optional Qt parent.
    @note Suggested names (`symbol.SUGGESTED_FIELD_NAMES`) are offered by the
        add menu only, never applied by themselves, and a field is never
        given a value the user did not type.
    """

    #: The new list of `SymbolField` after one user action.
    fields_edited = pyqtSignal(list)

    def __init__(self, tx, parent=None):
        """@brief Build the title toggle, the table and the buttons.

        @param tx Translation function.
        @param parent Optional Qt parent widget.
        """
        super().__init__(parent)
        self.tx = tx
        #: The list shown (`set_fields`), the base every action edits.
        self._fields: list[SymbolField] = []
        #: True while the table is filled by the program: no edit is emitted.
        self._filling = False
        #: False while the symbol has no pin to store the fields on (`set_available`).
        self._available = True
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        self.toggle = QToolButton()
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setArrowType(Qt.ArrowType.DownArrow)
        self.toggle.setProperty('i18n_skip', True)
        self.toggle.toggled.connect(self._toggled)
        column.addWidget(self.toggle)
        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(2)
        self.table = QTableWidget(0, len(FIELD_COLUMN_SOURCES))
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 70)
        self.table.setMaximumHeight(130)
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemSelectionChanged.connect(self._refresh_buttons)
        body.addWidget(self.table)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        self.add_button = QToolButton()
        self.add_button.setText('+')
        self.add_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.add_menu = QMenu(self.add_button)
        self.add_button.setMenu(self.add_menu)
        self.add_menu.aboutToShow.connect(self._fill_add_menu)
        self.remove_button = QToolButton()
        self.remove_button.setText('−')
        self.remove_button.clicked.connect(self.remove_selected)
        self.up_button = QToolButton()
        self.up_button.setText('↑')
        self.up_button.clicked.connect(lambda: self.move_selected(-1))
        self.down_button = QToolButton()
        self.down_button.setText('↓')
        self.down_button.clicked.connect(lambda: self.move_selected(1))
        for button in (self.add_button, self.remove_button, self.up_button, self.down_button):
            button.setProperty('i18n_skip', True)
            buttons.addWidget(button)
        buttons.addStretch(1)
        body.addLayout(buttons)
        column.addWidget(self.body)
        self.retranslate()
        self._refresh_buttons()

    def retranslate(self) -> None:
        """@brief Put every visible text in the interface language."""
        self.toggle.setText(self.tx(FIELDS_TITLE_SOURCE))
        self.table.setHorizontalHeaderLabels([self.tx(source) for source in FIELD_COLUMN_SOURCES])
        # Disabled, every part of the body says why: a child's own tooltip
        # would hide the body's.
        reason = None if self._available else self.tx(NO_PINS_TOOLTIP_SOURCE)
        self.body.setToolTip(reason or '')
        self.table.setToolTip(reason or self.tx(TABLE_TOOLTIP_SOURCE))
        for button, source in ((self.add_button, ADD_TOOLTIP_SOURCE), (self.remove_button, REMOVE_TOOLTIP_SOURCE),
                               (self.up_button, UP_TOOLTIP_SOURCE), (self.down_button, DOWN_TOOLTIP_SOURCE)):
            button.setToolTip(reason or self.tx(source))
            button.setAccessibleName(self.tx(source))

    def set_available(self, available: bool) -> None:
        """@brief Enable the section, or disable it with a tooltip naming why (a symbol without pins).

        @param available False while the draft has no pin row: the fields are
            stored on the rows (`SYMBOL_FIELDS_KEY`), so «+» could add nothing.
        @note The title toggle stays enabled (it only shows or hides the
            section). Cheap when unchanged: called by every draft refresh.
        """
        available = bool(available)
        if available == self._available:
            return
        self._available = available
        self.body.setEnabled(available)
        self.retranslate()

    def fields(self) -> list[SymbolField]:
        """@brief The list shown.

        @return A new list of `SymbolField`.
        """
        return list(self._fields)

    def set_fields(self, fields) -> None:
        """@brief Show a list of fields without emitting anything; the selected row is kept when it still exists.

        @param fields Iterable of `SymbolField` (the draft's).
        @note Rows whose texts are unchanged are not rewritten, so a refresh
            after an edit never disturbs the cell being typed in.
        """
        fields = list(fields)
        if fields == self._fields and self.table.rowCount() == len(fields):
            return
        self._fields = fields
        current = self.table.currentRow()
        self._filling = True
        try:
            self.table.setRowCount(len(fields))
            for index, entry in enumerate(fields):
                for column, text in ((0, entry.name), (1, entry.value)):
                    item = self.table.item(index, column)
                    if item is None:
                        self.table.setItem(index, column, QTableWidgetItem(text))
                    elif item.text() != text:
                        item.setText(text)
                shown = self.table.item(index, 2)
                if shown is None:
                    shown = QTableWidgetItem()
                    shown.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                                   | Qt.ItemFlag.ItemIsUserCheckable)
                    self.table.setItem(index, 2, shown)
                state = Qt.CheckState.Checked if entry.visible else Qt.CheckState.Unchecked
                if shown.checkState() != state:
                    shown.setCheckState(state)
            if 0 <= current < len(fields):
                self.table.selectRow(current)
        finally:
            self._filling = False
        self._refresh_buttons()

    def add_field(self, name: str = '') -> None:
        """@brief Add a field at the end, with `name` and an empty value, hidden; one emitted edit.

        @param name The field name: a suggestion picked from the menu, or ''
            for a field the user names in the table.
        """
        self._emit(self._fields + [SymbolField(name, '', False)], select=len(self._fields))

    def remove_selected(self) -> None:
        """@brief Remove the selected field; nothing without a selection."""
        index = self.table.currentRow()
        if 0 <= index < len(self._fields):
            fields = self._fields[:index] + self._fields[index + 1:]
            self._emit(fields, select=min(index, len(fields) - 1))

    def move_selected(self, step: int) -> None:
        """@brief Move the selected field one place up (-1) or down (+1); nothing at an end.

        @param step -1 or +1.
        """
        index = self.table.currentRow()
        target = index + step
        if 0 <= index < len(self._fields) and 0 <= target < len(self._fields):
            fields = list(self._fields)
            fields[index], fields[target] = fields[target], fields[index]
            self._emit(fields, select=target)

    def _emit(self, fields, select=None) -> None:
        """Emit `fields` as the result of one user action, then select row `select` once the tab refreshed.

        Nothing is emitted while the section is unavailable (`set_available`).
        """
        if not self._available:
            return
        self.fields_edited.emit(list(fields))
        if select is not None and 0 <= select < self.table.rowCount():
            self.table.selectRow(select)

    def _item_changed(self, item) -> None:
        """A cell was edited by the user: the name, the value or the visible flag of one field."""
        if self._filling or not 0 <= item.row() < len(self._fields):
            return
        entry = self._fields[item.row()]
        if item.column() == 0:
            entry = SymbolField(item.text().strip(), entry.value, entry.visible)
        elif item.column() == 1:
            entry = SymbolField(entry.name, item.text(), entry.visible)
        else:
            entry = SymbolField(entry.name, entry.value, item.checkState() == Qt.CheckState.Checked)
        if entry != self._fields[item.row()]:
            fields = list(self._fields)
            fields[item.row()] = entry
            self._emit(fields)

    def _fill_add_menu(self) -> None:
        """The add menu: every suggested name (greyed when a field already has it) and a field to name."""
        self.add_menu.clear()
        used = {entry.name.strip().casefold() for entry in self._fields}
        for name in SUGGESTED_FIELD_NAMES:
            action = self.add_menu.addAction(name)
            action.setEnabled(name.casefold() not in used)
            action.triggered.connect(lambda _checked=False, chosen=name: self.add_field(chosen))
        self.add_menu.addSeparator()
        blank = self.add_menu.addAction(self.tx(EMPTY_FIELD_SOURCE))
        blank.triggered.connect(lambda _checked=False: self.add_field(''))

    def _refresh_buttons(self) -> None:
        """Enable remove and the moves only where they would do something."""
        index = self.table.currentRow() if self.table.selectedItems() else -1
        count = len(self._fields)
        self.remove_button.setEnabled(0 <= index < count)
        self.up_button.setEnabled(0 < index < count)
        self.down_button.setEnabled(0 <= index < count - 1)

    def _toggled(self, shown: bool) -> None:
        """Show or hide the section's body under its title."""
        self.body.setVisible(shown)
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)
