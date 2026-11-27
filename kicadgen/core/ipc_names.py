"""@brief The IPC-7351 land-pattern name, written only from a transcribed naming rule, never guessed.

HANDOFF «PIANO VOCE 25», wave A: the name the standard gives a land
pattern follows its naming rule (table T7 of `core.ipc7351_tables`). The
repository holds the rule's key and citation, not the rule: until a human
transcribes it, `ipc7351_name` returns None. It also returns None when any
input the rule uses is missing or out of contract -- a name with a guessed
part would look authoritative and be wrong.

The family code is the caller's input (the program does not map package
names to codes). Pure: no Qt, no I/O.
"""

from __future__ import annotations

import math
from typing import Optional

from .ipc7351_tables import (EP_FIELDS, LEVELS, IpcTableNotTranscribed, NamingRule, Tables, real_tables,
                             round_to_increment, template_fields)


def _length(value) -> Optional[float]:
    """Return a finite positive length as float, None for anything else (missing, zero, text, boolean)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _scaled(rule: NamingRule, field: str, value_mm: float) -> int:
    """Return a length written as the rule's integer: mm times the field's scale, rounded in the rule's direction."""
    return int(round_to_increment(value_mm * dict(rule.scales)[field], 1, rule.rounding))


def ipc7351_name(family_code: str, pitch: Optional[float], span: Optional[float], height_max: Optional[float],
                 pin_count: Optional[int], level: str, ep: Optional[tuple] = None, *,
                 tables: Optional[Tables] = None) -> Optional[str]:
    """@brief The land-pattern name of a package by the transcribed naming rule, or None.

    @param family_code The rule's family code, given by the caller («» or
        None gives None).
    @param pitch Pitch along the rows, mm.
    @param span Terminal tip to terminal tip across the rows, mm.
    @param height_max Seated height, maximum, mm.
    @param pin_count Number of terminals (an int > 0, the exposed pad not
        counted unless the rule's template says otherwise).
    @param level Density level, one of LEVELS.
    @param ep (ep_x, ep_y) of the exposed pad, mm, or None when there is none.
    @param tables The tables holding the rule; None for the repository's.
    @return The name; None when the rule is not transcribed, when a field
        the rule uses is missing or invalid, when the level has no code in
        the rule, or when an exposed pad is given and the rule has no
        exposed-pad template. Lengths the rule does not use are not
        required.
    """
    tables = real_tables() if tables is None else tables
    try:
        rule = tables.naming_rule()
    except IpcTableNotTranscribed:
        return None
    used = set(template_fields(rule.template))
    values = {}
    if "family" in used:
        if not isinstance(family_code, str) or not family_code.strip():
            return None
        values["family"] = family_code.strip()
    for name, raw in (("pitch", pitch), ("span", span), ("height", height_max)):
        if name in used:
            length = _length(raw)
            if length is None:
                return None
            values[name] = _scaled(rule, name, length)
    if "pins" in used:
        if isinstance(pin_count, bool) or not isinstance(pin_count, int) or pin_count <= 0:
            return None
        values["pins"] = pin_count
    if "level" in used:
        codes = dict(rule.level_codes)
        if level not in LEVELS or level not in codes:
            return None
        values["level"] = codes[level]
    if ep is not None:
        if not rule.ep_template:
            # The rule as transcribed does not say how to write an exposed
            # pad: a name without it would describe another package.
            return None
        if not isinstance(ep, (tuple, list)) or len(ep) != 2:
            return None
        sizes = [_length(part) for part in ep]
        if None in sizes:
            return None
        ep_used = set(template_fields(rule.ep_template))
        ep_values = {field: _scaled(rule, field, size) for field, size in zip(EP_FIELDS, sizes) if field in ep_used}
        ep_text = rule.ep_template.format(**ep_values)
    else:
        ep_text = ""
    if "ep" in used:
        values["ep"] = ep_text
    elif ep is not None:
        # An exposed pad the main template has no place for: same reason.
        return None
    return rule.template.format(**values)
