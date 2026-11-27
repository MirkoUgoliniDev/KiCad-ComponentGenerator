"""@brief IPC-7351 land calculation (`core.ipc7351.calculate`) on FAKE tables.

FAKE_TABLES (tests/ipc7351_fakes.py) -- invented values for testing the
formula only, not IPC values. The package dimensions below are invented
test geometry as well. Each rule has a positive and a negative case that
differ for a structural reason: a tolerance of zero leaves only F and P in
the RMS term, a non-zero one adds to it; a terminal tolerance narrows the
RMS-corrected inner distance, none leaves it equal to the worst case; a
span read where it belongs computes, a foot length read as the span (the
JEDEC «L» against the IPC «L») is refused; limits compute, a nominal alone
is refused naming its role; transcribed tables compute, the repository's
untranscribed ones refuse.
"""
import json
import math

import pytest

from kicadgen.core.ipc7351 import FORMULA_CHECKED_AGAINST_STANDARD, IpcInputRefused, calculate
from kicadgen.core.ipc7351_tables import (FABRICATION_KEY, PITCH_BOUNDARY_KEY, IpcTableNotTranscribed,
                                          fillet_key, round_direction_key)
from kicadgen.core.tolerances import TerminalDimensions, ToleranceMissing
from tests.ipc7351_fakes import FAKE_TABLES, fake_tables

#: FAKE F and P of FAKE_TABLES, mm.
F, P = FAKE_TABLES.value(FABRICATION_KEY), FAKE_TABLES.value("tolerance.placement_P")

#: Invented two-row gull-wing geometry, mm (not a real package).
GULL = {"span_x": {"min_mm": 6.00, "max_mm": 6.20}, "terminal_length": {"min_mm": 0.50, "max_mm": 0.90},
        "terminal_width": {"min_mm": 0.30, "max_mm": 0.50}, "pitch": {"nom_mm": 1.00, "basic": True}}

#: Invented flat no-lead geometry, mm.
NO_LEAD = {"span_x": {"min_mm": 4.90, "max_mm": 5.10}, "terminal_length": {"min_mm": 0.30, "max_mm": 0.50},
           "terminal_width": {"min_mm": 0.18, "max_mm": 0.30}, "pitch": {"nom_mm": 0.50, "basic": True}}


def dims(base: dict, **changes) -> TerminalDimensions:
    """Return the dimensions of `base` with roles replaced (a None value drops the role)."""
    roles = dict(base)
    for role, value in changes.items():
        if value is None:
            roles.pop(role, None)
        else:
            roles[role] = value
    return TerminalDimensions.from_mapping(roles)


def gull(level="B", tables=FAKE_TABLES, **changes):
    """Calculate the gull-wing land of GULL with role changes."""
    return calculate(dims(GULL, **changes), "gull_wing", level, tables=tables)


# ── the formula's terms ────────────────────────────────────────────────────

def test_zero_tolerances_leave_only_f_and_p_in_the_rms_terms():
    exact = gull(span_x={"min_mm": 6.1, "max_mm": 6.1}, terminal_length={"min_mm": 0.7, "max_mm": 0.7},
                 terminal_width={"min_mm": 0.4, "max_mm": 0.4})
    fp = math.sqrt(F ** 2 + P ** 2)
    for name in ("RMS_Z", "RMS_G", "RMS_X"):
        assert exact.intermediate(name) == pytest.approx(fp, abs=1e-9)
    jt = FAKE_TABLES.value(fillet_key("gull_wing_pitch_above", "Jt", "B"))
    assert exact.intermediate("Zmax") == pytest.approx(6.1 + 2 * jt + fp, abs=1e-9)
    toleranced = gull()
    assert toleranced.intermediate("RMS_Z") == pytest.approx(math.sqrt(0.2 ** 2 + F ** 2 + P ** 2), abs=1e-9)
    assert toleranced.intermediate("RMS_Z") > fp


def test_a_larger_toe_goal_moves_z_by_twice_the_change_before_rounding_and_nothing_else():
    key = fillet_key("gull_wing_pitch_above", "Jt", "B")
    delta = 0.03
    base, moved = gull(), gull(tables=fake_tables({key: FAKE_TABLES.value(key) + delta}))
    assert moved.intermediate("Zmax") - base.intermediate("Zmax") == pytest.approx(2 * delta, abs=1e-9)
    assert moved.intermediate("Gmin") == base.intermediate("Gmin")
    assert moved.intermediate("Xmax") == base.intermediate("Xmax")
    heel = fillet_key("gull_wing_pitch_above", "Jh", "B")
    heel_moved = gull(tables=fake_tables({heel: FAKE_TABLES.value(heel) + delta}))
    assert heel_moved.intermediate("Gmin") - base.intermediate("Gmin") == pytest.approx(-2 * delta, abs=1e-9)
    assert heel_moved.intermediate("Zmax") == base.intermediate("Zmax")


def test_the_rms_corrected_inner_distance_is_narrower_than_the_worst_case_only_with_a_terminal_tolerance():
    both = gull()                                                    # CL 0.2, CT 0.4
    worst = both.intermediate("Smax_worst") - both.intermediate("Smin_worst")
    rms = both.intermediate("Smax") - both.intermediate("Smin")
    assert worst == pytest.approx(0.2 + 2 * 0.4) and rms == pytest.approx(math.sqrt(0.2 ** 2 + 2 * 0.4 ** 2))
    assert rms < worst
    # The range shrinks around the same centre.
    assert (both.intermediate("Smax") + both.intermediate("Smin")) == pytest.approx(
        both.intermediate("Smax_worst") + both.intermediate("Smin_worst"))
    exact_foot = gull(terminal_length={"min_mm": 0.7, "max_mm": 0.7})  # CT 0
    assert (exact_foot.intermediate("Smax") - exact_foot.intermediate("Smin")) == pytest.approx(
        exact_foot.intermediate("Smax_worst") - exact_foot.intermediate("Smin_worst"), abs=1e-12)


def test_rounding_follows_the_table_direction():
    up = gull()                                                      # FAKE: Z up, G down, X up, by 0.05
    assert up.intermediate("Zmax") == pytest.approx(7.01, abs=1e-9)  # 6.00 + 2*0.40 + 0.21
    assert up.z_mm == 7.05 and up.z_mm >= up.intermediate("Zmax")
    assert up.g_mm == 3.75 and up.g_mm <= up.intermediate("Gmin")
    assert up.x_mm == 0.55 and up.x_mm >= up.intermediate("Xmax")
    down = gull(tables=fake_tables({round_direction_key("Z"): "down"}))
    assert down.z_mm == 7.00 and down.z_mm <= down.intermediate("Zmax")
    assert up.pad_length_mm == pytest.approx((7.05 - 3.75) / 2) and up.pad_centre_mm == pytest.approx((7.05 + 3.75) / 4)
    assert up.pad_width_mm == up.x_mm


# ── table rows ─────────────────────────────────────────────────────────────

def test_a_pitch_just_above_the_boundary_and_one_at_it_use_different_rows():
    boundary = FAKE_TABLES.value(PITCH_BOUNDARY_KEY)
    narrow = {"terminal_width": {"min_mm": 0.10, "max_mm": 0.15}, "pitch": None}
    above = calculate(dims(GULL, **narrow), "gull_wing", "B", boundary + 0.01, tables=FAKE_TABLES)
    at = calculate(dims(GULL, **narrow), "gull_wing", "B", boundary, tables=FAKE_TABLES)
    assert above.terminal_row == "gull_wing_pitch_above" and at.terminal_row == "gull_wing_pitch_at_or_below"
    jt = [FAKE_TABLES.value(fillet_key(row, "Jt", "B")) for row in ("gull_wing_pitch_above",
                                                                    "gull_wing_pitch_at_or_below")]
    assert at.intermediate("Zmax") - above.intermediate("Zmax") == pytest.approx(2 * (jt[1] - jt[0]), abs=1e-9)


def test_gull_wing_and_j_lead_goals_differ_on_the_same_dimensions():
    wing = gull()
    j_lead = calculate(dims(GULL), "j_lead", "B", tables=FAKE_TABLES)
    assert j_lead.terminal_row == "j_lead"
    assert j_lead.intermediate("Zmax") != wing.intermediate("Zmax")
    assert gull().intermediate("Zmax") == wing.intermediate("Zmax")    # same form, same land


def test_flat_no_lead_needs_the_pullback_and_the_exposed_pad_is_not_calculated():
    with pytest.raises(IpcInputRefused) as caught:
        calculate(dims(NO_LEAD), "flat_no_lead", "B", tables=FAKE_TABLES)
    assert caught.value.reason == "pullback_unknown"
    pulled = calculate(dims(NO_LEAD, pullback={"min_mm": 0.05, "max_mm": 0.15}, ep_x={"nom_mm": 3.0}),
                       "flat_no_lead", "B", tables=FAKE_TABLES)
    flush = calculate(dims(NO_LEAD), "flat_no_lead", "B", has_pullback=False, tables=FAKE_TABLES)
    assert pulled.terminal_row == "flat_no_lead_pullback" and flush.terminal_row == "flat_no_lead_no_pullback"
    assert pulled.exposed_pad == "not_calculated" and flush.exposed_pad == "absent"
    assert any("Pad esposto" in line for line in pulled.audit_lines())
    assert not any("Pad esposto" in line for line in flush.audit_lines())


def test_a_chip_needs_no_pitch_and_skips_the_row_overlap_check():
    chip = calculate(TerminalDimensions.from_mapping({
        "span_x": {"min_mm": 1.50, "max_mm": 1.70}, "terminal_length": {"min_mm": 0.30, "max_mm": 0.40},
        "terminal_width": {"min_mm": 0.70, "max_mm": 0.90}}), "chip", "B", tables=FAKE_TABLES)
    assert chip.terminal_row == "chip_above" and chip.pitch_mm is None
    assert chip.row_overlap_check == "not_applicable"
    j_lead = calculate(dims(GULL, pitch=None), "j_lead", "B", tables=FAKE_TABLES)
    assert j_lead.row_overlap_check == "not_checked"
    assert gull().row_overlap_check == "checked"


# ── refusals ───────────────────────────────────────────────────────────────

def test_the_repository_tables_refuse_and_fake_tables_compute():
    with pytest.raises(IpcTableNotTranscribed):
        calculate(dims(GULL), "gull_wing", "B")                        # REAL_TABLES: every value None
    assert gull().z_mm > 0
    with pytest.raises(IpcTableNotTranscribed) as caught:
        gull(tables=fake_tables({FABRICATION_KEY: None}))
    assert caught.value.key == FABRICATION_KEY


def test_a_nominal_alone_is_refused_naming_its_role():
    with pytest.raises(ToleranceMissing) as caught:
        gull(terminal_width={"nom_mm": 0.40})
    assert caught.value.role == "terminal_width" and caught.value.side == "both"
    with pytest.raises(ToleranceMissing) as caught:
        calculate(dims(GULL), "gull_wing", "B", axis="y", tables=FAKE_TABLES)
    assert caught.value.role == "span_y" and caught.value.side == "absent"
    with pytest.raises(ToleranceMissing) as caught:
        gull(pitch=None)                                               # gull-wing row needs the pitch
    assert caught.value.role == "pitch"
    assert gull(terminal_width={"min_mm": 0.30, "max_mm": 0.50}).x_mm > 0


def test_a_foot_length_read_as_the_span_is_refused_and_the_right_roles_compute():
    # JEDEC «L» (the foot) typed into the span role: opposite terminals
    # would overlap, S min <= 0.
    with pytest.raises(IpcInputRefused) as caught:
        gull(span_x={"min_mm": 0.50, "max_mm": 0.90})
    assert caught.value.reason == "inner_distance"
    # IPC «L» (the span) typed into the foot-length role: same refusal.
    with pytest.raises(IpcInputRefused) as caught:
        gull(terminal_length={"min_mm": 6.00, "max_mm": 6.20})
    assert caught.value.reason == "inner_distance"
    right = gull()
    assert right.g_mm < right.z_mm and right.intermediate("Smin_worst") > 0


def test_an_inverted_or_merging_land_and_pads_wider_than_the_pitch_are_refused():
    toe = fillet_key("gull_wing_pitch_above", "Jt", "B")
    heel = fillet_key("gull_wing_pitch_above", "Jh", "B")
    with pytest.raises(IpcInputRefused) as caught:                    # FAKE negative toe goal: G >= Z
        gull(tables=fake_tables({toe: -3.0}))
    assert caught.value.reason == "land_inverted"
    with pytest.raises(IpcInputRefused) as caught:                    # FAKE huge heel goal: G <= 0
        gull(tables=fake_tables({heel: 3.0}))
    assert caught.value.reason == "lands_merge"
    with pytest.raises(IpcInputRefused) as caught:                    # X >= pitch 1.00
        gull(terminal_width={"min_mm": 0.80, "max_mm": 1.00})
    assert caught.value.reason == "pads_overlap_along_row"
    assert gull().x_mm < 1.00


def test_a_given_pitch_must_agree_with_the_read_one():
    with pytest.raises(IpcInputRefused) as caught:
        calculate(dims(GULL), "gull_wing", "B", 1.27, tables=FAKE_TABLES)
    assert caught.value.reason == "pitch_conflict"
    assert calculate(dims(GULL), "gull_wing", "B", 1.00, tables=FAKE_TABLES).pitch_mm == 1.00


@pytest.mark.parametrize("args", [
    {"lead_form": "ball_grid", "level": "B"}, {"lead_form": "gull_wing", "level": "D"},
    {"lead_form": "gull_wing", "level": "B", "axis": "z"}])
def test_arguments_outside_the_contract_are_refused(args):
    with pytest.raises(ValueError):
        calculate(dims(GULL), tables=FAKE_TABLES, **args)


# ── provenance, audit and record ───────────────────────────────────────────

def test_the_land_is_derived_from_read_inputs_and_estimated_from_an_estimate():
    assert gull().provenance == "derived"
    estimated = gull(terminal_width={"min_mm": 0.30, "max_mm": 0.50, "source": "estimated"})
    assert estimated.provenance == "estimated"
    assert "read" not in (gull().provenance, estimated.provenance)


def test_the_audit_and_the_record_list_every_input_table_value_and_intermediate():
    result = gull()
    lines = "\n".join(result.audit_lines())
    for role in ("span_x", "terminal_length", "terminal_width", "pitch"):
        assert role in lines
    for item in result.table_values:
        assert item.key in lines and "FAKE-NOT-IPC" in item.citation
    for name in ("CL", "CS", "Smax", "Zmax", "Gmin", "Xmax", "pad_centre"):
        assert f"{name} = " in lines
    record = json.loads(json.dumps(result.as_record()))
    assert record["kind"] == "ipc7351_land" and record["tables_digest"] == FAKE_TABLES.digest()
    assert record["formula_checked"] is FORMULA_CHECKED_AGAINST_STANDARD is False
    assert set(record["inputs"]) == {"span_x", "terminal_length", "terminal_width", "pitch"}
    assert record["z_mm"] == result.z_mm and record["exposed_pad"] == "absent"
    assert record["intermediates"]["Zmax"] == result.intermediate("Zmax")
