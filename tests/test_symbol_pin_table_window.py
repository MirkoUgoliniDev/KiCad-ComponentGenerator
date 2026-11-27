"""@brief The pin table of the symbol tab detached into a non-modal window and docked back (user request 2026-11-21)."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget

from kicadgen.gui import symbol_tab as st
from kicadgen.gui.symbol_tab import SymbolTab


ROWS = [{'pin': '1', 'name': 'GND'}, {'pin': '2', 'name': 'VCC'}, {'pin': '3', 'name': 'OUT'}]


def _tab(qapp, tx=None):
    """A shown symbol tab with three pins and its pin table visible in the tab."""
    tab = SymbolTab(tx=tx)
    tab.resize(1100, 750)
    tab.set_data('Board', [dict(row) for row in ROWS], 'KiCadGen:Board', ['1', '2', '3'])
    tab.table_toggle.defaultAction().setChecked(True)
    tab.show()
    qapp.processEvents()
    return tab


def _dispose(tab, qapp):
    """Close and delete the tab (its detached window goes with it)."""
    tab.close()
    tab.deleteLater()
    qapp.processEvents()


def test_detached_table_lives_in_a_non_modal_window_and_stays_linked_to_the_drawing(qapp):
    tab = _tab(qapp)
    try:
        assert not tab.pin_table_detached()
        assert tab._splitter.indexOf(tab.table_panel) == 0
        tab.table_detach_button.click()
        qapp.processEvents()
        window = tab._table_window
        assert tab.pin_table_detached()
        # The panel left the splitter for a top-level window that does not block the tab.
        assert tab._splitter.indexOf(tab.table_panel) == -1
        assert tab.table_panel.window() is window and window.isWindow() and window.isVisible()
        assert not window.isModal() and window.windowModality() == Qt.WindowModality.NonModal
        assert tab.isEnabled() and tab.view.isEnabled()
        assert tab.table_toggle.defaultAction().isChecked()
        assert window.windowTitle() == 'Tabella pin · Board'
        assert tab.table_detach_button.text() == st.PIN_TABLE_DOCK_SOURCE
        # The tab's 1000 px cap does not bound the window.
        assert tab.table_panel.maximumWidth() > 1000
        # Live link: a row selected in the window selects its pin in the drawing,
        # and a name typed there reaches the draft at once.
        tab.table.selectRow(1)
        qapp.processEvents()
        assert tab._selected_pin == '2'
        tab.table.item(2, st.COLUMN_NAME).setText('SIG')
        assert tab.draft_rows()[2]['name'] == 'SIG'
        assert tab.has_pending_edits()
    finally:
        _dispose(tab, qapp)


def test_dock_button_puts_the_panel_back_shown_with_the_draft_kept(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        tab.table.item(0, st.COLUMN_NAME).setText('GROUND')
        tab.table_detach_button.click()
        qapp.processEvents()
        assert not tab.pin_table_detached()
        assert tab._splitter.indexOf(tab.table_panel) == 0
        assert tab.table_panel.isVisible() and not tab._table_window.isVisible()
        assert tab.table_toggle.defaultAction().isChecked()
        assert tab.table_panel.maximumWidth() == 1000
        assert tab.table_detach_button.text() == st.PIN_TABLE_DETACH_SOURCE
        # Moving the panel is not an edit: the typed name is still the draft's.
        assert tab.draft_rows()[0]['name'] == 'GROUND'
        assert tab.has_pending_edits()
    finally:
        _dispose(tab, qapp)


def test_closing_the_window_docks_the_panel_hidden_and_turns_the_toggle_off(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        qapp.processEvents()
        tab._table_window.close()
        qapp.processEvents()
        assert not tab.pin_table_detached()
        assert tab._splitter.indexOf(tab.table_panel) == 0
        assert not tab.table_panel.isVisible()
        assert not tab.table_toggle.defaultAction().isChecked()
        # The toggle on again shows the panel in the tab, not a window.
        tab.table_toggle.defaultAction().setChecked(True)
        qapp.processEvents()
        assert tab.table_panel.isVisible() and not tab.pin_table_detached()
        assert not tab._table_window.isVisible()
    finally:
        _dispose(tab, qapp)


def test_toggle_while_detached_hides_by_docking_and_shows_by_raising(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        qapp.processEvents()
        # Toggle off while detached: the panel is docked back, hidden, and the window closes.
        tab.table_toggle.defaultAction().setChecked(False)
        qapp.processEvents()
        assert not tab.pin_table_detached()
        assert not tab.table_panel.isVisible() and not tab._table_window.isVisible()
        # Detach again from a hidden table: shown in the window, toggle on.
        tab.table_detach_button.click()
        qapp.processEvents()
        assert tab.pin_table_detached() and tab._table_window.isVisible()
        assert tab.table_toggle.defaultAction().isChecked()
    finally:
        _dispose(tab, qapp)


def test_window_geometry_is_kept_for_the_next_detach_in_the_session(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        qapp.processEvents()
        # Smaller than the offscreen test screen (800 x 600), which clamps a restored geometry.
        tab._table_window.resize(700, 450)
        qapp.processEvents()
        tab.table_detach_button.click()
        tab.table_detach_button.click()
        qapp.processEvents()
        assert (tab._table_window.width(), tab._table_window.height()) == (700, 450)
    finally:
        _dispose(tab, qapp)


def test_texts_follow_the_language_and_the_state(qapp):
    language = {'value': 'it'}
    english = {st.PIN_TABLE_DETACH_SOURCE: 'Separate window', st.PIN_TABLE_DOCK_SOURCE: 'Dock',
               st.PIN_TABLE_WINDOW_TITLE_SOURCE: 'Pin table'}

    def tx(text):
        """Identity in Italian, the few English texts this test reads otherwise."""
        return english.get(text, text) if language['value'] == 'en' else text
    tab = _tab(qapp, tx=tx)
    try:
        assert tab.table_detach_button.text() == 'Finestra separata'
        tab.table_detach_button.click()
        language['value'] = 'en'
        tab.retranslate()
        assert tab.table_detach_button.text() == 'Dock'
        assert tab._table_window.windowTitle() == 'Pin table · Board'
        tab.table_detach_button.click()
        assert tab.table_detach_button.text() == 'Separate window'
    finally:
        _dispose(tab, qapp)


def test_the_window_belongs_to_the_tab_and_never_counts_as_a_main_window(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        qapp.processEvents()
        window = tab._table_window
        # Owned by the tab: destroyed with it, and not a primary window that
        # would keep the application alive after the main window closed.
        assert window.parent() is tab
        assert isinstance(window, QWidget) and window.windowType() == Qt.WindowType.Window
    finally:
        _dispose(tab, qapp)


def test_the_status_line_is_repeated_in_the_detached_window(qapp):
    tab = _tab(qapp)
    try:
        tab.set_status('before')
        tab.table_detach_button.click()
        window = tab._table_window
        # The line already shown when the window opens, then every later one,
        # whether written through set_status or straight on the label.
        assert window.status.text() == 'before'
        tab.set_status('Riga 3 rifiutata')
        assert window.status.text() == 'Riga 3 rifiutata'
        tab.status.setText('direct')
        assert window.status.text() == 'direct'
        # The window's own line sits under the table, the panel above it.
        layout = window.layout()
        assert layout.indexOf(tab.table_panel) < layout.indexOf(window.status)
    finally:
        _dispose(tab, qapp)


def test_the_window_hides_and_returns_with_the_tab_but_never_reopens_after_a_close(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        qapp.processEvents()
        window = tab._table_window
        # Another main tab chosen (the page is hidden): the window goes too, still detached.
        tab.hide()
        qapp.processEvents()
        assert not window.isVisible() and tab.pin_table_detached()
        tab.show()
        qapp.processEvents()
        assert window.isVisible() and tab.pin_table_detached()
        # Negative: a window the user closed does not come back when the tab is shown again.
        window.close()
        tab.hide()
        tab.show()
        qapp.processEvents()
        assert not window.isVisible() and not tab.pin_table_detached()
    finally:
        _dispose(tab, qapp)


def test_the_window_title_follows_the_project(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        assert tab._table_window.windowTitle() == 'Tabella pin · Board'
        tab.set_data('Other', [dict(row) for row in ROWS], 'KiCadGen:Other', ['1', '2', '3'])
        assert tab._table_window.windowTitle() == 'Tabella pin · Other'
    finally:
        _dispose(tab, qapp)


def test_bringing_the_window_forward_restores_it_from_minimised(qapp):
    tab = _tab(qapp)
    try:
        tab.table_detach_button.click()
        window = tab._table_window
        window.setWindowState(window.windowState() | Qt.WindowState.WindowMinimized)
        tab._raise_pin_table_window()
        assert not window.windowState() & Qt.WindowState.WindowMinimized
    finally:
        _dispose(tab, qapp)


def test_first_opening_fits_the_screen_and_keeps_the_natural_width_when_it_fits(qapp):
    area = qapp.primaryScreen().availableGeometry()
    tab = _tab(qapp)
    try:
        # Columns far wider than the screen: the window is bounded by it.
        header = tab.table.horizontalHeader()
        for column in range(tab.table.columnCount()):
            header.resizeSection(column, 400)
        tab.table_detach_button.click()
        qapp.processEvents()
        window = tab._table_window
        assert window.width() <= area.width() and window.height() <= area.height()
        assert area.contains(window.geometry().topLeft())
    finally:
        _dispose(tab, qapp)
    tab = _tab(qapp)
    try:
        # Negative: narrow columns keep the program's natural width (640 px), unclamped.
        header = tab.table.horizontalHeader()
        for column in range(tab.table.columnCount()):
            header.resizeSection(column, 40)
        tab.table_detach_button.click()
        qapp.processEvents()
        assert tab._table_window.width() == 640
    finally:
        _dispose(tab, qapp)


def test_csv_file_dialogs_open_over_the_window_that_holds_the_table(qapp, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog
    parents = []

    def fake_open(parent, *_args, **_kwargs):
        """Record the parent and cancel the dialog."""
        parents.append(parent)
        return '', ''
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', staticmethod(fake_open))
    tab = _tab(qapp)
    try:
        tab.import_pin_csv()
        assert parents[-1] is tab.window() and parents[-1] is not tab._table_window
        tab.table_detach_button.click()
        tab.import_pin_csv()
        assert parents[-1] is tab._table_window
    finally:
        _dispose(tab, qapp)


def test_without_detaching_no_window_is_ever_built(qapp):
    tab = _tab(qapp)
    try:
        # Negative case: hiding and showing the docked table never creates a window.
        tab.table_toggle.defaultAction().setChecked(False)
        tab.table_toggle.defaultAction().setChecked(True)
        qapp.processEvents()
        assert tab._table_window is None
        assert not tab.pin_table_detached()
        assert tab._splitter.indexOf(tab.table_panel) == 0 and tab.table_panel.isVisible()
    finally:
        _dispose(tab, qapp)
