"""@brief FAKE IPC-7351 tables for the calculator's tests: invented values, NOT values of the standard.

FAKE_TABLES -- invented values for testing the formula only, not IPC
values. Every number below was made up so that the tests can tell the
formula's terms apart (distinct rows, levels in order, round-off
increments that leave a remainder). None of them was read in, recalled
from or tuned towards IPC-7351; the citations name the document
«FAKE-NOT-IPC» so that a fake record can never pass for a real one.
"""

from kicadgen.core.ipc7351_tables import (CHIP_AT_BOUNDARY_KEY, CHIP_BOUNDARY_KEY, COURTYARD_GRID_KEY,
                                          FABRICATION_KEY, FILLETS, LEAD_FORMS, LEVELS, NAMING_KEY,
                                          PITCH_BOUNDARY_KEY, PLACEMENT_KEY, REAL_TABLES, REQUIRED_KEYS,
                                          ROUND_KINDS, TERMINAL_ROWS, THERMAL_PAD_KEY, Citation, NamingRule,
                                          NamingRuleEntry, TableEntry, Tables, TextEntry, courtyard_key, fillet_key,
                                          round_direction_key, round_increment_key)

#: FAKE fillet goals (Jt, Jh, Js) at level A, mm, one distinct triple per
#: row (invented: row i adds 0.01 * i so that every row differs); level B
#: is A - 0.10 and level C is A - 0.20 on each goal.
FAKE_LEVEL_A = {row: (0.50 + 0.01 * index, 0.40 + 0.01 * index, 0.10 + 0.01 * index)
                for index, row in enumerate(TERMINAL_ROWS)}
#: FAKE step between adjacent density levels, mm (invented).
FAKE_LEVEL_STEP = 0.10


def _fake_values() -> dict:
    """Return every key's FAKE value (invented, not IPC)."""
    values = {}
    for row in TERMINAL_ROWS:
        for fillet_index, fillet in enumerate(FILLETS):
            for level_index, level in enumerate(LEVELS):
                values[fillet_key(row, fillet, level)] = round(
                    FAKE_LEVEL_A[row][fillet_index] - FAKE_LEVEL_STEP * level_index, 6)
    values[PITCH_BOUNDARY_KEY] = 0.70           # FAKE
    values[CHIP_BOUNDARY_KEY] = 1.00            # FAKE
    values[CHIP_AT_BOUNDARY_KEY] = "above"      # FAKE
    values[FABRICATION_KEY] = 0.05              # FAKE
    values[PLACEMENT_KEY] = 0.04                # FAKE
    for kind in ROUND_KINDS:
        values[round_increment_key(kind)] = 0.05  # FAKE
    values[round_direction_key("Z")] = "up"     # FAKE
    values[round_direction_key("G")] = "down"   # FAKE
    values[round_direction_key("X")] = "up"     # FAKE
    for form in LEAD_FORMS:
        for level_index, level in enumerate(LEVELS):
            values[courtyard_key(form, level)] = round(0.60 - 0.20 * level_index, 6)  # FAKE
    values[COURTYARD_GRID_KEY] = 0.05           # FAKE
    values[NAMING_KEY] = FAKE_NAMING_RULE
    values[THERMAL_PAD_KEY] = "absent"          # FAKE
    return values


#: FAKE naming rule: an invented template, invented scales and invented
#: level codes, shaped only to exercise `core.ipc_names`.
FAKE_NAMING_RULE = NamingRule(
    template="FAKE_{family}_{pitch}_{span}_{height}_{pins}{ep}{level}",
    scales=(("pitch", 100), ("span", 100), ("height", 100), ("ep_x", 100), ("ep_y", 100)),
    level_codes=(("A", "-FA"), ("B", "-FB"), ("C", "-FC")),
    ep_template="_EP{ep_x}x{ep_y}",
    rounding="nearest")


def fake_tables(overrides: dict = None) -> Tables:
    """@brief FAKE tables: every key transcribed with an invented value and a FAKE citation.

    @param overrides key -> value replacing the FAKE value (None leaves the
        key untranscribed), to build the negative cases.
    @return The Tables object.
    """
    values = _fake_values()
    values.update(overrides or {})
    entries = []
    for key in REQUIRED_KEYS:
        real = REAL_TABLES.entry(key)
        value = values[key]
        citation = Citation(document="FAKE-NOT-IPC", edition="fake", section="fake", table="fake", page="0",
                            row=real.citation.row, column=real.citation.column,
                            what="FAKE value, invented for formula tests only")
        by, on = ("test fixture (FAKE)", "2000-01-01") if value is not None else ("", "")
        if isinstance(real, TableEntry):
            entries.append(TableEntry(key, value, citation, by, on, "", real.domain))
        elif isinstance(real, TextEntry):
            entries.append(TextEntry(key, value, citation, by, on, "", real.allowed))
        else:
            entries.append(NamingRuleEntry(key, value, citation, by, on))
    return Tables(entries)


#: The FAKE tables with no override.
FAKE_TABLES = fake_tables()
