"""@brief Persist reviewed CAD choices without transferring them to a different photo/body."""
from copy import deepcopy
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

from ..fsutil import atomic_write_bytes

FILENAME = 'kicad-model-choices.json'


def component_key(component):
    """@brief Identify unchanged component geometry and package independently of row order.

    @param component Component dict with x_mm, y_mm, length_mm, width_mm,
        rotation_deg (rounded to 1e-6), package, kind, _detected_kind and
        bbox_basis.
    @return SHA-256 hex digest of those values.
    """
    values = {key: component.get(key) for key in (
        'x_mm', 'y_mm', 'length_mm', 'width_mm', 'rotation_deg', 'package', 'kind',
        '_detected_kind', 'bbox_basis')}
    values.update(_geometry(component))
    # The saved side of the comparison is a row read back from the components
    # table, which writes a value for what a fresh analysis row leaves out
    # (`MainWindow._component_from_photo`): no basis is «unknown», no type is
    # «generic», no package is "". Keyed as they came, the two never matched,
    # and no choice was ever restored after a relaunch of the same photo
    # (defect found 2026-12-08 on `bbox_basis`; the other two are the same
    # class and are normalised with it).
    values['bbox_basis'] = str(values['bbox_basis'] or 'unknown')
    values['kind'] = values['kind'] or 'generic'
    values['package'] = str(values['package'] or '')
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


#: Keys of the rectangle a body occupies on the calibrated photo.
_GEOMETRY_KEYS = ('x_mm', 'y_mm', 'length_mm', 'width_mm', 'rotation_deg')


def _geometry(component):
    """@brief The rectangle of a body as both sides of a comparison spell it.

    @param component Component dict.
    @return x_mm, y_mm, length_mm, width_mm and rotation_deg rounded to 1e-6,
        the rotation within [0, 360): the table stores it that way, so a
        fresh -90 and a stored 270 are the same orientation.
    """
    values = {key: round(float(component.get(key) or 0), 6) for key in _GEOMETRY_KEYS}
    # Rounded again after the modulo: 359.9999999 rounds to 360, which is 0.
    values['rotation_deg'] = round(values['rotation_deg'] % 360, 6) % 360
    return values


def body_key(component):
    """@brief Identify the rectangle a body occupies, whatever it is said to be.

    @param component Component dict with x_mm, y_mm, length_mm, width_mm and
        rotation_deg (rounded to 1e-6).
    @return SHA-256 hex digest of the geometry alone.
    @note The key of the user's own declarations (`USER_DECLARATIONS`): a type
        typed by hand changes `component_key`, which holds the type, so what
        the user said about a body is found again by where the body is.
    """
    return hashlib.sha256(json.dumps(_geometry(component), sort_keys=True).encode()).hexdigest()


#: What a user can declare about a body by hand: marker key -> value key.
#: The marker holds «user» while the value is the user's own
#: (`component_state.mark_kind_typed`, `mark_package_typed`,
#: `mark_marking_typed`, `mark_name_typed`, `mark_height_measured`,
#: `set_shield_declared`). A new analysis writes its own readings over every
#: row; these are saved beside the choices and given back to the same body.
#: Every field of `component_key` a user can type is here (type, package): a
#: typed one that did not come back would leave the key of the fresh row
#: different from the saved one, and the choices made after it lost.
USER_DECLARATIONS = {
    '_kind_source': 'kind',
    '_package_source': 'package',
    '_marking_source': 'marking',
    '_shield_source': 'shield',
    '_height_source': 'height_mm',
    '_name_source': 'name',
}


def _user_declared(component):
    """The values `component` carries as the user's own, by value key."""
    return {value_key: deepcopy(component.get(value_key))
            for marker, value_key in USER_DECLARATIONS.items()
            if component.get(marker) == 'user' and value_key in component}


def _apply_user_declared(component, declared):
    """@brief Give a fresh row back what the user declared about the same body.

    @param component Fresh component dict, changed in place.
    @param declared Saved `user_declared` mapping of the matching record.
    @note Each value passes through the same marking function as the edit
        that produced it, so a restored declaration is indistinguishable from
        a typed one. A value of the wrong type (a file edited by hand)
        restores nothing for that field: the analysis' reading stays.
    @note A field the fresh row already carries as the user's own (its marker
        says «user») is newer than the saved one and is left alone.
    @note A restored type or package that differs from the fresh reading
        withdraws what was computed for the fresh one (network identity, and
        for a type the automatic model report), exactly as typing it in the
        review does; the explicit model choice comes back afterwards through
        `component_key`, which the restored type and package are part of.
    """
    from ..gui.component_state import (mark_height_measured, mark_kind_typed,
                                       mark_marking_typed, mark_name_typed,
                                       mark_package_typed, set_shield_declared)
    from .smd_component_classifier import drop_classifier_identity

    def offered(marker, value_key):
        """The saved value of a field the fresh row does not already declare."""
        if component.get(marker) == 'user':
            return None
        return declared.get(value_key)

    kind = offered('_kind_source', 'kind')
    if isinstance(kind, str) and kind.strip():
        if kind != component.get('kind'):
            component['kind'] = kind
            drop_classifier_identity(component)
            component.pop('model_match', None)
            component.pop('model_selection', None)
        mark_kind_typed(component)
    package = offered('_package_source', 'package')
    if isinstance(package, str):
        if package != str(component.get('package') or ''):
            component['package'] = package
            drop_classifier_identity(component)
        mark_package_typed(component)
    marking = offered('_marking_source', 'marking')
    if isinstance(marking, str):
        component['marking'] = marking
        mark_marking_typed(component)
    if offered('_shield_source', 'shield') in ('present', 'absent'):
        set_shield_declared(component, declared['shield'])
    height = offered('_height_source', 'height_mm')
    if (isinstance(height, (int, float)) and not isinstance(height, bool)
            and math.isfinite(height) and height > 0):
        component['height_mm'] = float(height)
        mark_height_measured(component)
    name = offered('_name_source', 'name')
    if isinstance(name, str) and name.strip():
        component['name'] = name
        mark_name_typed(component)


def save_choices(directory, photo_png, components):
    """@brief Atomically save candidate JSON and explicit choices scoped to one calibrated photo.

    @param directory Component output directory, not a global library.
    @param photo_png Original calibrated photo bytes; never copied to the JSON.
    @param components Detached component dictionaries with optional model_match/selection.
    @return Path of the saved audit document.
    @throws OSError If persistence fails; callers must inform the user.
    """
    # The key and the reader of a row's stable identity live with the rows
    # (pure data, no widget); imported here so this service names no key twice.
    from ..gui.component_state import COMPONENT_UID_KEY, component_uid
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    data = {'version': 1, 'photo_sha256': hashlib.sha256(photo_png).hexdigest(),
            'components': [{
                'key': component_key(c),
                # Where the body is, and what the user declared about it by
                # hand: given back to the same rectangle of the same photo
                # (`restore_choices`), also when the type changed the key.
                'body_key': body_key(c),
                'user_declared': _user_declared(c),
                'name': c.get('name', ''),
                # Stable identity of the row ("" when it has none yet): a new
                # analysis of the same photo that finds the same unchanged
                # body gets it back (`restore_choices`).
                COMPONENT_UID_KEY: component_uid(c),
                # Keep the complete local CAD state in the audit JSON.  Only
                # explicit selections are restored automatically below; the
                # other fields remain evidence for the next replay.
                'model_selection': deepcopy(c.get('model_selection')),
                'model_match': deepcopy(c.get('model_match')),
                'model_path': c.get('model_path'),
                'model_rotation_deg': c.get('model_rotation_deg'),
                'render_3d': c.get('render_3d', True),
                'rotation_deg': c.get('rotation_deg'),
                # The user's direct choices on the solid, distinct from
                # render_3d/model_rotation_deg which above are the computed
                # outcome: only these are reapplied on re-entry.
                'render_3d_override': c.get('render_3d_override'),
                'model_rotation_delta_deg': c.get('model_rotation_delta_deg') or 0,
            } for c in components]}
    target = directory / FILENAME
    _write_json(target, data, '.model-choices-')
    return target


def _write_json(target, data, prefix):
    """Write `data` as JSON to `target` durably: flushed, fsynced, then atomically replaced.

    Without the fsync a power cut right after the rename could publish an
    empty file under the final name (review R7-2). The JSON is built before
    anything is written, so a value it cannot hold leaves the old file as it was.
    """
    payload = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False).encode('utf-8')
    atomic_write_bytes(target, payload, prefix=prefix)


def restore_choices(directory, photo_png, components, outcome=None):
    """@brief Restore only explicit choices for identical photos and unchanged component geometry.

    @param directory Component output directory holding FILENAME.
    @param photo_png Calibrated photo bytes; choices are restored only when
        their SHA-256 matches the saved one.
    @param components Current component dictionaries (never modified).
    @param outcome Optional dict the call fills for the caller's log:
        `declared` (saved bodies of this photo carrying a declaration of the
        user) and `reapplied` (those found again). Left untouched when the
        file is missing or belongs to another photo.
    @return Independent component list; missing state is normal, corrupt state raises ValueError.
    @throws ValueError When the choice file has an unsupported version or
        its component records are not a list.
    @note Restored: an explicit confirmed/rejected model_selection (with the
        model_match report saved alongside it), the manual exclusion and the
        manual rotation delta. An automatic model_match without an explicit
        selection stays in the audit JSON only.
    @note Restored first, by the rectangle alone (`body_key`, unique on both
        sides): what the user declared by hand about the body
        (`USER_DECLARATIONS`: type, package, marking, shield, height, name).
        A body moved or resized, by the user or by a new detection, is a new
        body and gets nothing back; `outcome` lets the caller say how many
        declarations found no body, because the next save drops them.
    @note AI responses never authorize arbitrary model paths; only this local choice store does.
    @note The stable identity of a row (`component_state.COMPONENT_UID_KEY`)
        is restored through the same match, with or without an explicit
        choice: a body found again unchanged on the same photo is the same
        body. A body the match does not find (moved, resized, another photo,
        duplicate geometry) arrives without identity and is a new body.
    """
    from ..gui.component_state import COMPONENT_UID_KEY, component_uid
    result = deepcopy(components)
    target = Path(directory) / FILENAME
    if not target.is_file() or not photo_png:
        return result
    data = json.loads(target.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('version') != 1:
        raise ValueError('Unsupported KiCad model choice document')
    if data.get('photo_sha256') != hashlib.sha256(photo_png).hexdigest():
        return result
    records = data.get('components', [])
    if not isinstance(records, list):
        raise ValueError('Invalid KiCad model choice records')
    valid = [r for r in records if isinstance(r, dict) and isinstance(r.get('key'), str)]
    # The user's declarations first, by the rectangle alone: a restored type
    # is part of `component_key`, which the choices below are matched by.
    # Two bodies on the same rectangle have no unique identity: nothing is
    # given to either, as for the choices.
    declaring = [r for r in valid if isinstance(r.get('body_key'), str)
                 and isinstance(r.get('user_declared'), dict) and r['user_declared']]
    recorded_bodies = Counter(r['body_key'] for r in valid if isinstance(r.get('body_key'), str))
    current_bodies = Counter(body_key(c) for c in result)
    declarations = {r['body_key']: r['user_declared'] for r in declaring
                    if recorded_bodies[r['body_key']] == 1 and current_bodies[r['body_key']] == 1}
    reapplied = 0
    for component in result:
        declared = declarations.get(body_key(component))
        if declared:
            _apply_user_declared(component, declared)
            reapplied += 1
    if outcome is not None:
        outcome.update(declared=len(declaring), reapplied=reapplied)
    recorded_counts = Counter(r['key'] for r in valid)
    current_counts = Counter(component_key(c) for c in result)
    # Duplicate geometry has no unique identity: do not propagate one row's choice.
    choices = {r['key']: r for r in valid
               if recorded_counts[r['key']] == 1 and current_counts[r['key']] == 1}
    # Identities already present among the current rows: never given twice.
    taken = {component_uid(c) for c in result if isinstance(c, dict)} - {''}
    for component in result:
        record = choices.get(component_key(component), {})
        # The identity follows the SAME match as the choices, and only it:
        # identical photo, identical geometry and package key, unique on both
        # sides. A row that already has an identity keeps it.
        saved_uid = component_uid(record)
        if saved_uid and not component_uid(component) and saved_uid not in taken:
            component[COMPONENT_UID_KEY] = saved_uid
            taken.add(saved_uid)
        selection = record.get('model_selection')
        explicit = isinstance(selection, dict) and selection.get('status') in ('confirmed', 'rejected')
        if explicit:
            component['model_selection'] = deepcopy(selection)
        # The match report travels only with the explicit decision it
        # documents: an automatic report is recomputed, never replayed, so a
        # stale automatic match cannot pose as a user choice.
        if explicit and isinstance(record.get('model_match'), dict):
            component['model_match'] = deepcopy(record['model_match'])
        # Manual exclusion and rotation: they are user choices like the
        # model selection, so they must survive regeneration exactly like
        # it. A missing value or one of the wrong type overwrites nothing:
        # the automatic behaviour comes back.
        if isinstance(record.get('render_3d_override'), bool):
            component['render_3d_override'] = record['render_3d_override']
        delta = record.get('model_rotation_delta_deg')
        if isinstance(delta, (int, float)) and not isinstance(delta, bool):
            component['model_rotation_delta_deg'] = float(delta)
    return result


def save_candidate_report(directory, components):
    """@brief Save the bounded candidate lists supplied to the CAD builder as inspectable JSON.

    @param directory Component output directory (created when missing).
    @param components Component dictionaries with their candidate lists.
    @return Path of the report, preserving both uncertainty and explicit user selections.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / 'kicad-model-candidates.json'
    data = {'version': 1, 'components': [
        {
            'name': c.get('name'),
            'source_row': c.get('source_row'),
            'x': c.get('x'),
            'y': c.get('y'),
            'length_mm': c.get('length_mm'),
            'width_mm': c.get('width_mm'),
            'rotation_deg': c.get('rotation_deg'),
            'package': c.get('package'),
            'model_match': c.get('model_match'),
            'model_selection': c.get('model_selection'),
            'model_path': c.get('model_path'),
            'model_rotation_deg': c.get('model_rotation_deg'),
            'render_3d': c.get('render_3d', True),
        } for c in components]}
    _write_json(target, data, '.model-candidates-')
    return target
