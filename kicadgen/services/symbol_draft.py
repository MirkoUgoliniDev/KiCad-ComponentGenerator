"""@brief Project-local crash recovery; separate from the applied component configuration."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from ..fsutil import replace_file


def fingerprint(rows):
    """@brief Hash applied row data to bind recovery drafts to an exact baseline.

    @param rows JSON-serializable list of applied symbol rows.
    @return SHA-256 hex digest of their canonical JSON.
    """
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def pads_json(pads):
    """@brief The JSON form of the pad keys a draft's rows are numbered for.

    @param pads (number, copper identity) pairs (`MainWindow._electrical_pad_keys`:
        the identity is a tuple of plain values), or None when unknown.
    @return [[number text, [identity values...]], ...], or None.
    @throws TypeError When an identity holds a value JSON cannot write.
    """
    if pads is None:
        return None
    return [[str(number), list(identity) if isinstance(identity, (list, tuple)) else identity]
            for number, identity in pads]


def pads_from_json(value):
    """@brief The pad keys of a draft file read back, in the form `core.pad_numbering.pad_renames` takes.

    @param value The stored "pads" value (`pads_json`), or None.
    @return [(number text, identity tuple)], or None when absent or not of
        that shape (a file written before the field existed, or edited by
        hand): such a draft is read as before, by pin number.
    """
    if not isinstance(value, list):
        return None
    pads = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str):
            return None
        identity = item[1]
        if isinstance(identity, list):
            if any(isinstance(part, (list, dict)) for part in identity):
                return None
            identity = tuple(identity)
        elif isinstance(identity, dict):
            return None
        pads.append((item[0], identity))
    return pads


def draft_pads(path):
    """@brief The pad keys a recovery file says its rows were numbered for.

    @param path Recovery file (`<project>/.symbol-draft.json`) or a
        superseded snapshot beside it.
    @return `pads_from_json` of its "pads" field; None when the file is
        missing, larger than 2 MB, unreadable or written without the field.
    @note Additive field (2026-11-19, open case of M7): a file without it
        loads exactly as before.
    """
    path = Path(path)
    try:
        if not path.is_file() or path.stat().st_size > 2000000:
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return None
    return pads_from_json(data.get('pads')) if isinstance(data, dict) else None


def save_draft(path, baseline, rows, pads=None):
    """@brief Atomically persist recovery rows and the applied-baseline fingerprint.

    @param path Recovery file (`<project>/.symbol-draft.json`).
    @param baseline Applied rows the draft was made on.
    @param rows Draft rows to keep.
    @param pads (number, copper identity) of the footprint pads `baseline`
        and `rows` are numbered for, or None when the caller does not know
        them (nothing is written for them then). A new process reads them
        back (`draft_pads`) to renumber a draft made for pads the footprint
        draft had renumbered before a crash.
    @return True when the file was written; False when the project folder
        does not exist: no folder is ever created for a draft.
    @throws OSError When the folder exists but the file cannot be written.
    @note CONTRACT CHANGED (audit L3, 2026-10-15): the folder used to be
        created. A project renamed or deleted while its editor was still bound
        to the old path then came back as a ghost folder holding only the
        draft. Same rule as `services.footprint_draft`.
    """
    path = Path(path)
    if not path.parent.is_dir():
        return False
    data = {'version': 1, 'baseline': fingerprint(baseline), 'rows': rows}
    if pads is not None:
        data['pads'] = pads_json(pads)
    text = json.dumps(data, ensure_ascii=False)
    fd, temp = tempfile.mkstemp(prefix='.symbol-recovery-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return True


def load_draft(path, baseline):
    """@brief Read a bounded recovery file only when its baseline and pin identities match.

    @param path Recovery file (`<project>/.symbol-draft.json`).
    @param baseline Applied rows the draft must have been made on.
    @return The draft rows, or None when the file is missing, larger than
        2 MB, unreadable, of another version or baseline, with different pin
        identities, or identical to the baseline.
    @note The optional "pads" field (`save_draft`) is not read here: the
        editor reads it with `draft_pads` when the baseline does not match.
    """
    path = Path(path)
    if not path.is_file() or path.stat().st_size > 2000000:
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('version') != 1 or data.get('baseline') != fingerprint(baseline):
            return None
        rows = data['rows']
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return None
        if [str(r.get('pin')) for r in rows] != [str(r.get('pin')) for r in baseline]:
            return None
        return rows if rows != baseline else None
    except (ValueError, KeyError, AttributeError, RecursionError):
        # RecursionError: a deeply nested file (well under the size bound)
        # exceeds the JSON parser's depth; it is unreadable, not fatal.
        return None
