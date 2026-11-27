"""@brief Project-local crash recovery of the unapplied footprint edits.

The footprint preview keeps its edits (user drawings, Reference/Value text
positions, host pad overrides, package pad edits) as a DRAFT until «Applica»
(user, 2026-10-14). The draft is checkpointed here, beside the project file,
with the same conventions as the symbol's recovery file
(`services.symbol_draft`): JSON files in the project folder, written
atomically, bound to the applied state they were made on by a fingerprint,
read with a size bound, never creating folders.

Two files:
- FOOTPRINT_DRAFT_FILE holds the current draft (checkpoint of every edit);
- KEPT_DRAFTS_FILE holds older drafts that were offered after a crash and
  displaced by newer edits before the user recovered or discarded them
  (newest first). They stay offered until recovered or discarded.

@note The state handled here is the JSON form of the footprint edits:
    {"drawings": [...], "texts": {key: [x, y]}, "pad_overrides": {...},
    "package_pins": [pin mapping, ...] or None}. Validating the values
    against the open project is the caller's job (the same validators that
    read the project file).
"""
import json
import os
from pathlib import Path
import tempfile

from ..fsutil import replace_file
from .symbol_draft import fingerprint

#: Name of the recovery file inside the project folder (sibling of
#: `.symbol-draft.json`).
FOOTPRINT_DRAFT_FILE = '.footprint-draft.json'

#: Offered crash drafts displaced by newer edits, kept until the user
#: recovers or discards them.
KEPT_DRAFTS_FILE = '.footprint-draft-kept.json'

#: Keys of a footprint edit state, in the order they are written.
STATE_KEYS = ('drawings', 'texts', 'pad_overrides', 'package_pins')

#: Keys added after the first recovery files were written, in the ORDER they
#: were added (package_body: the body size edited from the preview's
#: dimensions, 2026-11-03; anchor: the footprint anchor moved with «Sposta
#: ancora» («Move anchor», 2026-11-09); package_exposed_pads: the
#: exposed-pad treatments, `PackageGeometry.exposed_pads` as a list of
#: `ExposedPadTreatment` mappings or null, 2026-11-19). A file without them is still a
#: complete state: the missing key takes the applied value, so a crash draft
#: written by an earlier version is offered. A new key is APPENDED here: the
#: order is what `_baseline_forms` relies on to tell which version wrote a file.
OPTIONAL_STATE_KEYS = ('package_body', 'anchor', 'package_exposed_pads')

#: Keys that BIND a draft to the package it was made on, added 2026-11-19
#: (package_identity: `MainWindow._package_identity`, the frame and family of
#: the package, which no footprint edit changes; review H2). Kept by the
#: reader. Unlike OPTIONAL_STATE_KEYS they are completed from the applied
#: state only for the current-draft file, which the fingerprint of that
#: applied state already binds; a KEPT draft is bound to no applied state, so
#: the applied value would bind it by assumption: it stays without the key
#: and the caller judges it by the earlier rule.
BINDING_KEYS = ('package_identity',)

#: Keys that record what a KEPT draft was made ON, added 2026-11-19 round 4
#: (applied_pads: the fingerprint of the applied package pads when the
#: draft was moved into KEPT_DRAFTS_FILE, `MainWindow._applied_pads_digest`;
#: review M5). Kept by the reader, never completed from any state: a kept
#: draft is bound to no applied state, so the stamp is the only witness of
#: the pads it was made on, and a draft without it (written before it
#: existed) is simply not judged by it. The current-draft file never
#: carries it (its fingerprint binds it to the applied state already).
STAMP_KEYS = ('applied_pads',)

#: Keys of ONE pin mapping of "package_pins" added after the first recovery
#: files were written (overrides: the pad's KiCad local overrides,
#: `core.package_geometry.PinSpec.overrides`, 2026-11-18). The state is
#: `dataclasses.asdict` of each pin, so every version writes all the keys it
#: knows, null when unset: a file whose pins lack one of these was written
#: before the key existed, never edited it and means null.
OPTIONAL_PIN_KEYS = ('overrides',)

#: Size bound of a recovery file read back (same bound as the symbol's).
MAX_DRAFT_BYTES = 2000000

#: Disk-usage bound of the kept drafts (oldest dropped first).
MAX_KEPT_DRAFTS = 10


def _write_json(path, data):
    """Atomically write `data` as JSON at `path`; False when the folder does not exist."""
    path = Path(path)
    if not path.parent.is_dir():
        return False
    text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    fd, temp = tempfile.mkstemp(prefix='.footprint-recovery-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return True


def _read_json(path):
    """Bounded read of a JSON file; None when missing, too large or unreadable as JSON.

    @throws OSError When the file exists but cannot be read.
    """
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_DRAFT_BYTES:
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, RecursionError):
        # RecursionError: a deeply nested file (well under the size bound)
        # exceeds the parser's depth; unreadable, never fatal for the caller.
        return None


def _valid_state(draft):
    """The draft restricted to STATE_KEYS and the OPTIONAL_STATE_KEYS / BINDING_KEYS / STAMP_KEYS it has, or None when it is not a complete state mapping."""
    if not isinstance(draft, dict) or any(key not in draft for key in STATE_KEYS):
        return None
    return {key: draft[key] for key in STATE_KEYS + OPTIONAL_STATE_KEYS + BINDING_KEYS + STAMP_KEYS
            if key in draft}


def _baseline_forms(baseline, draft):
    """Fingerprints the stored baseline may carry for a draft with these keys.

    The writer of every version fingerprints its own full applied state, so a
    file written by the version that had OPTIONAL_STATE_KEYS[:k] carries the
    fingerprint of the baseline restricted to STATE_KEYS + those k keys, and
    its draft lacks exactly the keys added after them (a SUFFIX of
    OPTIONAL_STATE_KEYS). The accepted forms are therefore: the full baseline
    (the current version) and the baseline without the optional keys the
    draft lacks, only when they form a suffix; no version wrote a draft
    missing an earlier key but holding a later one, so that file is bound to
    the full form only (review 2026-11-09: a fixed list of two forms refused
    every draft of the version before the newest key).

    The pin mappings follow the same reasoning (`OPTIONAL_PIN_KEYS`): a draft
    whose pins lack a pin key was bound to a baseline whose pins lacked it
    too, so each form is also accepted with those keys taken out of the
    baseline's pins -- only when the baseline holds null there, the one
    value an older version could have meant.

    A draft without a BINDING_KEYS key was written before it existed, by a
    writer whose baseline lacked it too: the forms are those of the baseline
    without it.
    """
    if isinstance(baseline, dict) and isinstance(draft, dict):
        unbound = [key for key in BINDING_KEYS if key not in draft]
        if unbound:
            baseline = {key: value for key, value in baseline.items() if key not in unbound}
    states = [baseline]
    if isinstance(baseline, dict) and isinstance(draft, dict):
        missing = [key for key in OPTIONAL_STATE_KEYS if key not in draft]
        if missing and tuple(missing) == OPTIONAL_STATE_KEYS[len(OPTIONAL_STATE_KEYS) - len(missing):]:
            states.append({key: value for key, value in baseline.items() if key not in missing})
        absent = _absent_pin_keys(draft)
        if absent:
            states.extend(older for older in (_without_pin_keys(state, absent) for state in list(states))
                          if older is not None)
    return [fingerprint(state) for state in states]


def _pin_mappings(state):
    """The pin mappings of a state's "package_pins"; [] when it has none or they are not mappings."""
    pins = state.get('package_pins') if isinstance(state, dict) else None
    if not isinstance(pins, list) or not all(isinstance(pin, dict) for pin in pins):
        return []
    return pins


def _absent_pin_keys(draft):
    """The OPTIONAL_PIN_KEYS that NO pin of the draft holds: the draft was written before they existed."""
    pins = _pin_mappings(draft)
    return tuple(key for key in OPTIONAL_PIN_KEYS if pins and all(key not in pin for pin in pins))


def _without_pin_keys(state, keys):
    """`state` with `keys` removed from every pin, as an older version wrote it; None when a pin sets one.

    A pin holding a non-null value for such a key describes a state the
    older version could not have fingerprinted: no older form exists.
    """
    pins = _pin_mappings(state)
    if not pins or any(pin.get(key) is not None for pin in pins for key in keys):
        return None
    return {**state, 'package_pins': [{k: v for k, v in pin.items() if k not in keys} for pin in pins]}


def complete_state(draft, baseline):
    """@brief Fill the OPTIONAL_STATE_KEYS a draft lacks with the applied values of `baseline`.

    @param draft A valid draft state (`_valid_state`), changed in place.
    @param baseline JSON form of the applied footprint state, or None.
    @return `draft`, for chaining.
    @note A draft written before an optional key existed never edited it, so
        the applied value is what it means. The current draft and the kept
        drafts are completed the same way, so an old draft compares equal to
        the current state when it holds no other edit (L8: a kept draft
        without ``package_body`` never equalled the state and was offered
        forever).
    @note Every pin mapping of a draft whose pins all lack a key of
        `OPTIONAL_PIN_KEYS` gains it as null, for the same reason.
    """
    if isinstance(draft, dict) and isinstance(baseline, dict):
        for key in OPTIONAL_STATE_KEYS:
            if key not in draft and key in baseline:
                draft[key] = baseline[key]
    # A pin written before an OPTIONAL_PIN_KEYS key existed means null for
    # it: completed so an old draft compares equal to a current state that
    # sets nothing there (pin by pin, there is no applied value to copy:
    # the draft's pins are its own list).
    for key in _absent_pin_keys(draft):
        draft['package_pins'] = [{**pin, key: None} for pin in draft['package_pins']]
    return draft


def save_footprint_draft(path, baseline, draft):
    """@brief Atomically write the draft, bound to the fingerprint of the applied state.

    @param path Recovery file (`<project>/FOOTPRINT_DRAFT_FILE`).
    @param baseline JSON form of the applied footprint state.
    @param draft JSON form of the draft footprint state.
    @return True when the file was written; False when the project folder
        does not exist (no folder is ever created for a draft).
    @throws OSError When the folder exists but the file cannot be written.
    """
    return _write_json(path, {'version': 1, 'baseline': fingerprint(baseline), 'draft': draft})


def load_footprint_draft(path, baseline):
    """@brief Read a recovery file only when it is bound to `baseline` and differs from it.

    @param path Recovery file.
    @param baseline JSON form of the applied footprint state now in the project.
    @return The draft state (JSON form, every key of STATE_KEYS present), or
        None when the file is missing, too large, malformed (also too deeply
        nested), bound to another applied state, or holds nothing more than
        the applied state.
    @note A file written by an earlier version (its draft lacks the newest
        OPTIONAL_STATE_KEYS) is bound to the baseline without those keys
        (`_baseline_forms`), then completed with their applied values.
    @throws OSError When the file exists but cannot be read.
    """
    data = _read_json(path)
    if not isinstance(data, dict) or data.get('version') != 1:
        return None
    draft = _valid_state(data.get('draft'))
    if draft is None or data.get('baseline') not in _baseline_forms(baseline, draft):
        return None
    complete_state(draft, baseline)
    if isinstance(baseline, dict):
        # Bound by the fingerprint: the draft was made on THIS applied state,
        # so its package is the applied one (BINDING_KEYS).
        for key in BINDING_KEYS:
            if key not in draft and key in baseline:
                draft[key] = baseline[key]
    return None if draft == baseline else draft


def remove_footprint_draft(path):
    """@brief Delete the recovery file, if any.

    @param path Recovery file.
    @throws OSError When the file exists and cannot be deleted.
    """
    Path(path).unlink(missing_ok=True)


def load_kept_drafts(path, baseline=None):
    """@brief Read the kept (displaced) crash drafts, newest first.

    @param path Kept-drafts file (`<project>/KEPT_DRAFTS_FILE`).
    @param baseline JSON form of the applied footprint state, or None: when
        given, every draft lacking an OPTIONAL_STATE_KEYS key gets the
        applied value (`complete_state`), exactly as `load_footprint_draft`
        does, so a kept draft from an earlier version compares equal to the
        current state when it holds nothing more. Pass the same baseline to
        every read that compares drafts (offer and removal alike).
    @return List of draft states (JSON form); malformed entries are dropped,
        an unreadable file gives [].
    @note Not bound to the applied state: each entry is a complete footprint
        state the user has not yet recovered or discarded, and recovering it
        re-validates every value against the open project.
    @throws OSError When the file exists but cannot be read.
    """
    data = _read_json(path)
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('drafts'), list):
        return []
    return [complete_state(state, baseline)
            for state in (_valid_state(d) for d in data['drafts']) if state is not None]


def save_kept_drafts(path, drafts):
    """@brief Write the kept drafts (newest first, at most MAX_KEPT_DRAFTS); remove the file when empty.

    @param path Kept-drafts file.
    @param drafts Draft states (JSON form), newest first; duplicates are dropped.
    @return True when written or removed; False when the project folder does
        not exist.
    @throws OSError When the file cannot be written or removed.
    """
    unique = []
    for draft in drafts:
        if draft not in unique:
            unique.append(draft)
    if not unique:
        Path(path).unlink(missing_ok=True)
        return True
    return _write_json(path, {'version': 1, 'drafts': unique[:MAX_KEPT_DRAFTS]})
