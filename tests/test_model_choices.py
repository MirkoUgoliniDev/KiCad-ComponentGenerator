"""@brief Regression tests for photo-scoped manual CAD decisions."""
from copy import deepcopy
import json
from kicadgen.services.model_choices import save_choices, restore_choices, save_candidate_report


def component():
    return dict(name='R1', kind='generic', _detected_kind='resistor', package='0603',
                x_mm=1, y_mm=2, length_mm=1.6, width_mm=.8, rotation_deg=90,
                bbox_basis='body', model_selection=dict(status='confirmed', path='R_0603.step', rotation_deg=90),
                model_match=dict(status='review_required', candidates=[{'path':'R_0603.step'}]))


def test_restore_same_photo_not_other_body_or_photo(tmp_path):
    original = component()
    save_choices(tmp_path, b'photo', [original])
    fresh = deepcopy(original)
    fresh.pop('model_selection'); fresh.pop('model_match')
    assert restore_choices(tmp_path, b'photo', [fresh])[0]['model_selection'] == original['model_selection']
    assert 'model_selection' not in fresh
    assert 'model_selection' not in restore_choices(tmp_path, b'other', [fresh])[0]
    fresh['length_mm'] = 3.2
    assert 'model_selection' not in restore_choices(tmp_path, b'photo', [fresh])[0]


def test_rejected_choice_survives_and_report_is_json(tmp_path):
    c = component()
    c['model_path'] = 'C:/KiCad/3dmodels/R_0603.step'
    c['model_rotation_deg'] = 45
    c['render_3d'] = False
    c['model_selection'] = dict(status='rejected',path='',rotation_deg=0)
    path = save_choices(tmp_path, b'photo', [c])
    saved_choices = json.loads(path.read_text())['components'][0]
    assert saved_choices['model_selection']['status']=='rejected'
    assert saved_choices['model_path'].endswith('R_0603.step')
    assert saved_choices['model_rotation_deg'] == 45
    assert saved_choices['render_3d'] is False
    fresh=deepcopy(c); fresh.pop('model_selection')
    assert restore_choices(tmp_path,b'photo',[fresh])[0]['model_selection']['status']=='rejected'
    report=save_candidate_report(tmp_path,[c])
    saved_report = json.loads(report.read_text())['components'][0]
    assert saved_report['model_match']['candidates']
    assert saved_report['model_path'].endswith('R_0603.step')
    assert saved_report['model_rotation_deg'] == 45
    assert saved_report['render_3d'] is False
    assert saved_report['rotation_deg'] == 90


def test_reordering_does_not_reassign_selection(tmp_path):
    first=component(); other=deepcopy(first); other['x_mm']=9
    other['model_selection']=dict(status='rejected',path='',rotation_deg=0)
    save_choices(tmp_path,b'photo',[first,other])
    fresh=[deepcopy(other),deepcopy(first)]
    for c in fresh:c.pop('model_selection')
    restored=restore_choices(tmp_path,b'photo',fresh)
    assert [c['model_selection']['status'] for c in restored]==['rejected','confirmed']


def test_duplicate_geometry_does_not_transfer_choices(tmp_path):
    c=component()
    save_choices(tmp_path,b'photo',[c])
    fresh=deepcopy(c); fresh.pop('model_selection')
    result=restore_choices(tmp_path,b'photo',[fresh,deepcopy(fresh)])
    assert all('model_selection' not in row for row in result)


# ── eliminazione e rotazione manuali: devono tornare dal JSON ─────────

def test_manual_exclusion_and_rotation_survive_the_round_trip(tmp_path):
    """Sono scelte dell'utente come la selezione del modello: il giro dal
    JSON deve restituirle, altrimenti "Rigenera modello 3D" le perde."""
    original = dict(component(), render_3d_override=False, model_rotation_delta_deg=90.0)
    save_choices(tmp_path, b'photo', [original])
    fresh = deepcopy(component())
    restored = restore_choices(tmp_path, b'photo', [fresh])[0]
    assert restored['render_3d_override'] is False
    assert restored['model_rotation_delta_deg'] == 90.0
    assert 'render_3d_override' not in fresh, 'la sorgente non va toccata'


def test_a_photo_or_geometry_change_does_not_carry_the_choice_over(tmp_path):
    """Il negativo: le scelte restano legate a quella foto e a quel corpo."""
    save_choices(tmp_path, b'photo',
                 [dict(component(), render_3d_override=False, model_rotation_delta_deg=90.0)])
    other_photo = restore_choices(tmp_path, b'altra-foto', [deepcopy(component())])[0]
    assert 'render_3d_override' not in other_photo
    moved = deepcopy(component()); moved['length_mm'] = 3.2
    assert 'model_rotation_delta_deg' not in restore_choices(tmp_path, b'photo', [moved])[0]


def test_a_malformed_stored_choice_falls_back_to_the_automatic_behaviour(tmp_path):
    """Un JSON manomesso non deve imporre stati impossibili al costruttore."""
    save_choices(tmp_path, b'photo', [component()])
    target = tmp_path / 'kicad-model-choices.json'
    data = json.loads(target.read_text(encoding='utf-8'))
    data['components'][0]['render_3d_override'] = 'forse'
    data['components'][0]['model_rotation_delta_deg'] = 'novanta'
    target.write_text(json.dumps(data), encoding='utf-8')
    restored = restore_choices(tmp_path, b'photo', [deepcopy(component())])[0]
    assert 'render_3d_override' not in restored
    assert 'model_rotation_delta_deg' not in restored


def test_an_automatic_match_alone_is_not_restored(tmp_path):
    """Only explicit choices come back (audit D13): an automatic report is recomputed."""
    automatic = component()
    automatic.pop('model_selection')
    save_choices(tmp_path, b'photo', [automatic])
    fresh = deepcopy(automatic); fresh.pop('model_match')
    assert 'model_match' not in restore_choices(tmp_path, b'photo', [fresh])[0]


def test_the_match_report_of_an_explicit_choice_is_restored(tmp_path):
    """Negative: with a confirmed selection its saved report comes back with it."""
    chosen = component()
    save_choices(tmp_path, b'photo', [chosen])
    fresh = deepcopy(chosen); fresh.pop('model_selection'); fresh.pop('model_match')
    restored = restore_choices(tmp_path, b'photo', [fresh])[0]
    assert restored['model_match'] == chosen['model_match']


def test_both_files_are_published_through_the_retrying_replace(tmp_path, monkeypatch):
    """@brief S10: a transient Windows refusal on publish is retried, not fatal.

    Positive: the first PermissionError of each publish is absorbed by
    fsutil.replace_file and both files are written. Negative: no temporary
    file is left behind.
    """
    from kicadgen import fsutil
    import os
    real_replace = os.replace
    refusals = []

    def refuse_once(source, target):
        if len(refusals) < 2 and str(target) not in refusals:
            refusals.append(str(target))
            raise PermissionError(32, 'busy')
        real_replace(source, target)
    monkeypatch.setattr(fsutil.os, 'replace', refuse_once)
    choices = save_choices(tmp_path, b'photo', [component()])
    report = save_candidate_report(tmp_path, [component()])
    assert len(refusals) == 2
    assert choices.is_file() and report.is_file()
    assert not list(tmp_path.glob('.model-*'))


# ── round trip through the components table (defect of 2026-12-08) ──────

def _fresh_row(**changes):
    """A body as a new analysis returns it: no basis, no package, a signed rotation."""
    row = dict(name='generic 7', kind='generic', _detected_kind='connector',
               x_mm=-13.81, y_mm=-18.46, length_mm=5.75, width_mm=3.44, height_mm=1.2,
               rotation_deg=-90)
    row.update(changes)
    return row


def _through_the_table(row):
    """The same body as the components table stores it and hands it to `save_choices`."""
    from kicadgen.gui.main_window import MainWindow
    return MainWindow._photo_row(MainWindow._component_from_photo(row), row)


def test_a_choice_survives_the_table_and_a_new_analysis_of_the_same_photo(tmp_path):
    """@brief Positive: the table writes «unknown», "" and 270 where the analysis has
    nothing or -90; the same body is still found. Negative: a body the analysis reads
    with another basis is another body."""
    stored = _through_the_table(_fresh_row())
    assert stored['bbox_basis'] == 'unknown' and stored['rotation_deg'] == 270.0
    stored['model_selection'] = dict(status='confirmed', path='U.FL.step', rotation_deg=0)
    save_choices(tmp_path, b'photo', [stored])
    restored = restore_choices(tmp_path, b'photo', [_fresh_row()])[0]
    assert restored['model_selection']['path'] == 'U.FL.step'
    other = restore_choices(tmp_path, b'photo', [_fresh_row(bbox_basis='body')])[0]
    assert 'model_selection' not in other


def test_what_the_user_declared_comes_back_to_the_same_rectangle(tmp_path):
    """@brief Positive: name, shield, type, marking and height typed by hand return with
    their «user» marks, and the model chosen after the type was typed returns too."""
    from kicadgen.gui.component_state import (mark_height_measured, mark_kind_typed,
                                              mark_marking_typed, mark_name_typed,
                                              set_shield_declared)
    stored = _through_the_table(_fresh_row(_smd_accepted=True))
    stored.update(name='ANT1', kind='connector', marking='U.FL', height_mm=2.5)
    for mark in (mark_name_typed, mark_kind_typed, mark_marking_typed, mark_height_measured):
        mark(stored)
    set_shield_declared(stored, 'present')
    stored['model_selection'] = dict(status='confirmed', path='U.FL.step', rotation_deg=0)
    save_choices(tmp_path, b'photo', [stored])
    fresh = _fresh_row(_smd_accepted=True, marking_confidence='low',
                       model_match=dict(status='review_required', candidates=[]))
    restored = restore_choices(tmp_path, b'photo', [fresh])[0]
    assert (restored['name'], restored['kind'], restored['marking'], restored['height_mm'],
            restored['shield']) == ('ANT1', 'connector', 'U.FL', 2.5, 'present')
    assert all(restored[key] == 'user' for key in (
        '_name_source', '_kind_source', '_marking_source', '_height_source', '_shield_source'))
    # What was computed for the replaced type is withdrawn, as when typing it.
    assert '_smd_accepted' not in restored and 'marking_confidence' not in restored
    assert restored['model_selection']['path'] == 'U.FL.step'
    assert fresh['name'] == 'generic 7', 'the source rows are never modified'


def test_only_what_the_user_declared_comes_back(tmp_path):
    """@brief Negative: a name, type or shield the ANALYSIS wrote (no «user» mark) is not
    carried over a new analysis; neither is a declaration of a moved body or another photo."""
    from kicadgen.gui.component_state import mark_name_typed
    read = _through_the_table(_fresh_row(name='old reading', shield='present', marking='XYZ'))
    save_choices(tmp_path, b'photo', [read])
    restored = restore_choices(tmp_path, b'photo', [_fresh_row()])[0]
    assert restored['name'] == 'generic 7' and 'shield' not in restored and 'marking' not in restored
    named = _through_the_table(_fresh_row())
    named['name'] = 'ANT1'
    mark_name_typed(named)
    save_choices(tmp_path, b'photo', [named])
    assert restore_choices(tmp_path, b'photo', [_fresh_row()])[0]['name'] == 'ANT1'
    assert restore_choices(tmp_path, b'photo', [_fresh_row(x_mm=-13.0)])[0]['name'] == 'generic 7'
    assert restore_choices(tmp_path, b'other', [_fresh_row()])[0]['name'] == 'generic 7'


def test_two_bodies_on_one_rectangle_get_no_declaration(tmp_path):
    """@brief Negative: a rectangle that is not unique names no body, as for the choices."""
    from kicadgen.gui.component_state import mark_name_typed
    named = _through_the_table(_fresh_row())
    named['name'] = 'ANT1'
    mark_name_typed(named)
    save_choices(tmp_path, b'photo', [named])
    twins = restore_choices(tmp_path, b'photo', [_fresh_row(), _fresh_row(kind='resistor')])
    assert [row['name'] for row in twins] == ['generic 7', 'generic 7']


def test_a_tampered_declaration_restores_nothing_for_that_field(tmp_path):
    """@brief Negative: impossible values in the file leave the analysis' reading.
    Positive: the valid field beside them still comes back."""
    from kicadgen.gui.component_state import mark_name_typed
    named = _through_the_table(_fresh_row())
    named['name'] = 'ANT1'
    mark_name_typed(named)
    target = save_choices(tmp_path, b'photo', [named])
    data = json.loads(target.read_text(encoding='utf-8'))
    data['components'][0]['user_declared'].update(
        shield='maybe', height_mm=float('-1'), kind=7, marking=None)
    target.write_text(json.dumps(data), encoding='utf-8')
    restored = restore_choices(tmp_path, b'photo', [_fresh_row()])[0]
    assert restored['name'] == 'ANT1'
    assert 'shield' not in restored and restored['height_mm'] == 1.2
    assert restored['kind'] == 'generic' and '_kind_source' not in restored


def test_a_typed_package_comes_back_and_brings_the_choice_made_after_it(tmp_path):
    """@brief Positive (audit 2026-12-08, M1): the package is part of the choice key, so a
    hand-typed one returns and the model chosen after it is found. Negative: a package the
    analysis read (no «user» mark) is not carried over, and neither is its choice."""
    from kicadgen.gui.component_state import mark_package_typed
    typed = _through_the_table(_fresh_row())
    typed['package'] = 'U.FL'
    mark_package_typed(typed)
    typed['model_selection'] = dict(status='confirmed', path='U.FL.step', rotation_deg=0)
    save_choices(tmp_path, b'photo', [typed])
    restored = restore_choices(tmp_path, b'photo', [_fresh_row()])[0]
    assert restored['package'] == 'U.FL' and restored['_package_source'] == 'user'
    assert restored['model_selection']['path'] == 'U.FL.step'
    read = _through_the_table(_fresh_row(package='U.FL'))
    read['model_selection'] = dict(status='confirmed', path='U.FL.step', rotation_deg=0)
    save_choices(tmp_path, b'photo', [read])
    other = restore_choices(tmp_path, b'photo', [_fresh_row()])[0]
    assert 'package' not in other and 'model_selection' not in other


def test_a_declaration_of_the_fresh_row_is_newer_than_the_saved_one(tmp_path):
    """@brief Negative (audit M2): a field the fresh row already carries as the user's own
    is kept. Positive: the other saved declarations of the same body still return."""
    from kicadgen.gui.component_state import mark_height_measured, mark_name_typed
    stored = _through_the_table(_fresh_row())
    stored.update(name='ANT1', height_mm=2.5)
    mark_name_typed(stored)
    mark_height_measured(stored)
    save_choices(tmp_path, b'photo', [stored])
    fresh = _fresh_row(height_mm=3.0)
    mark_height_measured(fresh)
    restored = restore_choices(tmp_path, b'photo', [fresh])[0]
    assert restored['height_mm'] == 3.0 and restored['name'] == 'ANT1'


def test_a_restored_type_equal_to_the_fresh_one_withdraws_nothing(tmp_path):
    """@brief Negative: the user's type equal to the analysis' keeps the network identity and
    the model report. Positive: a different one withdraws them (see the test above)."""
    from kicadgen.gui.component_state import mark_kind_typed
    stored = _through_the_table(_fresh_row())
    mark_kind_typed(stored)
    save_choices(tmp_path, b'photo', [stored])
    fresh = _fresh_row(_smd_accepted=True, model_match=dict(status='matched'))
    restored = restore_choices(tmp_path, b'photo', [fresh])[0]
    assert restored['_kind_source'] == 'user'
    assert restored['_smd_accepted'] is True and restored['model_match'] == dict(status='matched')


def test_a_row_without_a_type_is_the_generic_the_table_writes(tmp_path):
    """@brief Positive: no `kind` and the table's «generic» are one body. Negative: another type is not."""
    untyped = _fresh_row()
    untyped.pop('kind')
    stored = _through_the_table(untyped)
    assert stored['kind'] == 'generic'
    stored['model_selection'] = dict(status='rejected', path='', rotation_deg=0)
    save_choices(tmp_path, b'photo', [stored])
    assert restore_choices(tmp_path, b'photo', [untyped])[0]['model_selection']['status'] == 'rejected'
    assert 'model_selection' not in restore_choices(
        tmp_path, b'photo', [dict(untyped, kind='resistor')])[0]


def test_the_outcome_counts_declarations_that_found_no_body(tmp_path):
    """@brief Positive (audit M3): a moved body is counted as declared and not reapplied, so
    the caller can say it. Negative: an unchanged one is counted on both sides; another photo
    fills nothing."""
    from kicadgen.gui.component_state import mark_name_typed
    first, second = _through_the_table(_fresh_row()), _through_the_table(_fresh_row(x_mm=5.0))
    for row, name in ((first, 'ANT1'), (second, 'ANT2')):
        row['name'] = name
        mark_name_typed(row)
    save_choices(tmp_path, b'photo', [first, second])
    outcome = {}
    restore_choices(tmp_path, b'photo', [_fresh_row(), _fresh_row(x_mm=5.000002)], outcome)
    assert outcome == dict(declared=2, reapplied=1)
    untouched = {}
    restore_choices(tmp_path, b'other', [_fresh_row()], untouched)
    assert untouched == {}
