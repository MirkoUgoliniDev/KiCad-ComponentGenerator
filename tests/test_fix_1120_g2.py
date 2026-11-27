"""@brief Symbol editor fixes of the real run of 2026-11-20 (HANDOFF «RIPRESA 20/11», agent B findings 4, 7, 8).

Each rule has a positive case and a negative twin that differ for a
structural reason:

- finding 4: a pasted header line is recognised in any of the four
  catalogue languages, whatever the interface language; a first line that
  is data (a cell that is no column word) stays data;
- finding 7: «Disponi per funzione» with no pin it could place (every type
  unconfirmed) changes nothing, records no undo step and says why with the
  remedy; with one type confirmed it arranges as before, one undo step;
- finding 8: «Impila i pin selezionati» asks before making one net of pins
  that are not power pins (the two terminals of a coil may share a name);
  declined, nothing changes; supply pins are stacked without a question.
"""
from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QMessageBox

from kicadgen.gui.symbol_pin_table import COLUMN_NAME, plan_paste, split_tsv
from kicadgen.gui.symbol_tab import (ARRANGE_SOURCE, ARRANGE_UNCONFIRMED_SOURCE, STACK_CANCELLED_SOURCE,
                                     STACK_CONFIRM_SOURCE, SymbolTab)
from kicadgen.services.i18n import DEFAULT_TRANSLATIONS, LANGUAGES
from tests.test_symbol_pin_grid import _select


def _tab(rows, tx=None):
    """A symbol tab holding `rows`, one footprint pad per pin."""
    tab = SymbolTab(tx=tx) if tx is not None else SymbolTab()
    tab.resize(1400, 800)
    tab.set_data('Board', rows, pad_ids=[row['pin'] for row in rows])
    return tab


def _row(tab, number):
    return next(row for row in tab.draft_rows() if row['pin'] == number)


def _pins(types, names=None, reviewed=True):
    """Rows numbered 1.. with the given types; `reviewed` the confirmation of every type (None: key absent)."""
    rows = []
    for index, kind in enumerate(types):
        row = {'pin': str(index + 1), 'name': (names or {}).get(index + 1, f'P{index + 1}'), 'electrical_type': kind}
        if reviewed is not None:
            row['electrical_type_reviewed'] = reviewed
        rows.append(row)
    return rows


# ── finding 4: a pasted header in any language ──────────────────────────────

def _header(language, sources=('Pin', 'Nome', 'Tipo elettrico')):
    """A header line worded in `language` from the catalogue itself (no hand-typed translation)."""
    return '\t'.join(DEFAULT_TRANSLATIONS[f'ui:{source}'][language] for source in sources)


def test_the_header_of_the_real_run_is_recognised_in_the_italian_interface(qapp):
    tab = _tab(_pins(['passive'] * 5, reviewed=None))
    try:
        # The exact text of the real run: no row selected, header «Pin / Nome».
        assert tab.paste_pin_rows('Pin\tNome\n5\tX\n')
        assert _row(tab, '5')['name'] == 'X'
        assert 'Nessuna riga selezionata' not in tab.status.text()
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('language', sorted(LANGUAGES))
@pytest.mark.parametrize('interface', ['it', 'en'])
def test_a_header_copied_in_any_catalogue_language_maps_the_columns(qapp, language, interface):
    """Header words of every language, in any letter case, whatever language the interface shows."""
    def tx(source):
        entry = DEFAULT_TRANSLATIONS.get(f'ui:{source}', {})
        return entry.get(interface, source)

    tab = _tab(_pins(['passive'] * 3, reviewed=None), tx=tx)
    try:
        # The values are KiCad tokens: only the header's language is under test.
        assert tab.paste_pin_rows(f'{_header(language).upper()}\n3\tOUT3\toutput\n1\tIN1\tinput\n')
        assert (_row(tab, '3')['name'], _row(tab, '3')['electrical_type']) == ('OUT3', 'output')
        assert (_row(tab, '1')['name'], _row(tab, '1')['electrical_type']) == ('IN1', 'input')
        assert _row(tab, '2')['name'] == 'P2', 'a pin the lines do not name is untouched'
    finally:
        tab.deleteLater()


def test_the_column_title_and_the_column_word_both_name_the_name_column(qapp):
    """«Funzione» (the grid's title) and «Nome» (the column's word) both map to the name column, in every language."""
    tab = _tab(_pins(['passive'] * 2, reviewed=None))
    try:
        names = tab._paste_header_names()
        for language in LANGUAGES:
            for source in ('Funzione', 'Nome'):
                assert names[DEFAULT_TRANSLATIONS[f'ui:{source}'][language].casefold()] == 'name'
        # The CSV keys «Esporta CSV…» writes are still accepted.
        assert names['pin'] == 'pin' and names['name'] == 'name' and names['electrical_type'] == 'electrical_type'
    finally:
        tab.deleteLater()


def test_no_header_word_of_one_column_names_another_column(qapp):
    """The four languages together never give one word to two columns (a word would map silently to one)."""
    from kicadgen.gui.symbol_pin_table import COLUMN_KEYS, COLUMN_SOURCES
    from kicadgen.gui.symbol_tab import HEADER_WORD_SOURCES
    owners = {}
    for key, title in zip(COLUMN_KEYS, COLUMN_SOURCES):
        for source in (title, *HEADER_WORD_SOURCES.get(key, ())):
            for text in (key, source, *DEFAULT_TRANSLATIONS.get(f'ui:{source}', {}).values()):
                owners.setdefault(text.strip().casefold(), set()).add(key)
    assert {word: keys for word, keys in owners.items() if len(keys) > 1} == {}


def test_a_first_line_of_data_is_not_taken_for_a_header(qapp):
    """Negative twin: «5\\tinput» names no column, so both lines are data for the selected rows."""
    tab = _tab(_pins(['passive'] * 5, reviewed=None))
    try:
        choices, headers = tab._paste_choices()
        plan = plan_paste(split_tsv('5\tinput\n4\toutput\n'), [str(n) for n in range(1, 6)], ['1', '2'],
                          COLUMN_NAME, choices, headers, {})
        assert not plan.by_number and plan.refused == [] and plan.ignored == 0
        assert plan.change_lines == [1, 2], 'line 1 is data, not a header'
        assert plan.changes == [('1', {'name': '5', 'electrical_type': 'input'}),
                                ('2', {'name': '4', 'electrical_type': 'output'})]
        # A line mixing a column word with a value is not a header either.
        _select(tab, '1', '2')
        assert tab.paste_pin_rows('Pin\tinput\nP\toutput\n')
        assert (_row(tab, '1')['name'], _row(tab, '2')['name']) == ('Pin', 'P')
    finally:
        tab.deleteLater()


# ── finding 7: «Disponi per funzione» with nothing to arrange ───────────────

@pytest.mark.parametrize('types, reviewed', [
    (['passive', 'passive', 'unspecified', 'passive'], None),        # defaults nobody confirmed
    (['input', 'output', 'input', 'output'], False),                 # proofs explicitly revoked
])
def test_nothing_to_arrange_changes_nothing_and_says_why_with_the_remedy(qapp, types, reviewed):
    tab = _tab(_pins(types, reviewed=reviewed))
    try:
        action = tab.arrange_button.defaultAction()
        message = tab.tx(ARRANGE_UNCONFIRMED_SOURCE)
        assert not action.isEnabled() and action.toolTip() == message
        before, steps = tab.draft_rows(), tab._history_index
        assert tab.arrange_by_function() is False
        assert tab.draft_rows() == before and tab._history_index == steps, 'no change, no undo step'
        assert tab.status.text() == message and '«Tipo elettrico»' in message
        assert tab.tx('Pin disposti per funzione.') not in tab.status.text()
    finally:
        tab.deleteLater()


def test_one_confirmed_type_is_enough_to_arrange_as_before(qapp):
    """Positive twin: the same pins with ONE type confirmed are arranged, one undo step, with the count of the rest."""
    rows = _pins(['input', 'output', 'input', 'output'], reviewed=False)
    rows[1]['electrical_type_reviewed'] = True
    tab = _tab(rows)
    try:
        action = tab.arrange_button.defaultAction()
        assert action.isEnabled() and action.toolTip() == tab.tx(ARRANGE_SOURCE)
        steps = tab._history_index
        assert tab.arrange_by_function()
        assert tab._history_index == steps + 1
        lines = tab.status.text().split('\n')
        assert lines[0] == tab.tx('Pin disposti per funzione.') and lines[1].startswith('3 ')
    finally:
        tab.deleteLater()


def test_confirming_the_last_type_enables_the_command_again(qapp):
    """The disabled state follows the draft: confirming a type in the grid re-enables the button."""
    tab = _tab(_pins(['passive', 'passive'], reviewed=None))
    try:
        action = tab.arrange_button.defaultAction()
        assert not action.isEnabled()
        # Choosing the type in the grid's combo confirms it (as the user does).
        tab.table.cellWidget(0, 2).activated.emit(tab.table.cellWidget(0, 2).currentIndex())
        assert _row(tab, '1').get('electrical_type_reviewed') is True
        assert action.isEnabled()
    finally:
        tab.deleteLater()


# ── finding 8: a stack of pins that are not power pins asks first ───────────

def _answer(monkeypatch, button):
    """Answer the stack confirmation with `button`; the questions asked are recorded."""
    asked = []

    def question(parent, title, text, *args, **kwargs):
        asked.append(text)
        return button

    monkeypatch.setattr(QMessageBox, 'question', question)
    return asked


def _coil(kind='passive'):
    """Two terminals that share a name, plus two other pins: the shape of a relay coil."""
    return _tab(_pins([kind, kind, 'passive', 'passive'], names={1: 'Coil', 2: 'Coil', 3: 'COM', 4: 'NO'}))


def test_declining_the_question_stacks_nothing(qapp, monkeypatch):
    asked = _answer(monkeypatch, QMessageBox.StandardButton.No)
    tab = _coil()
    try:
        assert tab.stack_refusal({'1', '2'}) == '', 'KLC S4.3 allows it: same name, same type'
        before, steps = tab.draft_rows(), tab._history_index
        assert tab.stack_pins({'1', '2'}, anchor='1') is False
        assert asked == [tab.tx(STACK_CONFIRM_SOURCE).format(pins='1, 2')]
        assert tab.draft_rows() == before and tab._history_index == steps
        assert tab.stack_members('1') == []
        assert tab.status.text() == tab.tx(STACK_CANCELLED_SOURCE).format(pins='1, 2')
    finally:
        tab.deleteLater()


def test_accepting_the_question_stacks_as_one_undo_step(qapp, monkeypatch):
    asked = _answer(monkeypatch, QMessageBox.StandardButton.Yes)
    tab = _coil()
    try:
        steps = tab._history_index
        assert tab.stack_pins({'1', '2'}, anchor='1')
        assert len(asked) == 1 and 'una sola rete' in asked[0]
        assert tab.stack_members('1') == ['1', '2'] and tab._history_index == steps + 1
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('kind', ['power_in', 'power_out'])
def test_supply_pins_are_stacked_without_a_question(qapp, monkeypatch, kind):
    """Negative twin: the same two pins declared as supply pins are KLC S4.3's own case, nothing is asked."""
    asked = _answer(monkeypatch, QMessageBox.StandardButton.No)
    tab = _coil(kind)
    try:
        assert tab.stack_pins({'1', '2'}, anchor='1')
        assert asked == [] and tab.stack_members('1') == ['1', '2']
    finally:
        tab.deleteLater()


@pytest.mark.parametrize('kind', ['power_in', 'power_out'])
def test_supply_pins_nobody_confirmed_are_asked_like_any_other(qapp, monkeypatch, kind):
    """Review of the G2 round, finding 2: a power type guessed or revoked (a rename revokes it) is
    no proof of one net; only a CONFIRMED power type skips the question (twin: the test above)."""
    asked = _answer(monkeypatch, QMessageBox.StandardButton.No)
    tab = _tab(_pins([kind, kind, 'passive', 'passive'], names={1: 'Coil', 2: 'Coil', 3: 'COM', 4: 'NO'},
                     reviewed=False))
    try:
        assert tab.stack_pins({'1', '2'}, anchor='1') is False
        assert len(asked) == 1 and tab.stack_members('1') == []
    finally:
        tab.deleteLater()


# ── review of the G2 round: duplicate header columns, spellings ─────────────

def test_a_datasheet_header_naming_one_column_twice_keeps_the_first_and_says_so(qapp):
    """Finding 1: «Name» and «Function» both name the name column; the description of the
    datasheet must not overwrite the pin names in silence. Negative twin: the same paste
    without the second column writes the names and says nothing about columns."""
    tab = _tab(_pins(['passive'] * 3, reviewed=None))
    try:
        assert tab.paste_pin_rows('Pin\tName\tFunction\n1\tVCC\tSupply voltage input\n2\tGND\tGround\n')
        assert [_row(tab, n)['name'] for n in ('1', '2')] == ['VCC', 'GND']
        assert '«Function»' in tab.status.text()
    finally:
        tab.deleteLater()
    tab = _tab(_pins(['passive'] * 3, reviewed=None))
    try:
        assert tab.paste_pin_rows('Pin\tName\n1\tVCC\n2\tGND\n')
        assert [_row(tab, n)['name'] for n in ('1', '2')] == ['VCC', 'GND']
        assert '«' not in tab.status.text()
    finally:
        tab.deleteLater()


def test_header_words_compare_in_one_spelling():
    """Finding 3: an ASCII or typographic apostrophe, and a decomposed accent, read the same;
    a different word stays different."""
    import unicodedata
    from kicadgen.gui.symbol_pin_table import header_word
    assert header_word("Polarité d'alimentation") == header_word('Polarité d’alimentation')
    assert header_word(unicodedata.normalize('NFD', 'Côté')) == header_word('Côté') == 'côté'
    assert header_word('Côté') != header_word('Cote')
