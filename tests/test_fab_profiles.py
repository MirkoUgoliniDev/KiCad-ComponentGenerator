"""@brief Fabrication profiles (`core.fab_profiles`) and the THT hole made from the lead's maximum (`core.tht_estimates`).

Each rule has a positive and a negative case that differ for a structural
reason: the default profile reproduces the program's former numbers while a
different complete profile changes them (the profile is really read); a
profile whose values are not transcribed cannot be selected; a lead with a
printed maximum gives a hole from that maximum, a lead without one gives the
nominal hole AND says the maximum is unknown; a flat lead is judged on the
diagonal of its maximum section.
"""
import math

import pytest

from kicadgen.core import fab_profiles as fp
from kicadgen.core import tht_estimates as te

ROUND = {"shape": "round", "diameter_mm": 0.6}
FLAT = {"shape": "flat", "width_mm": 1.0, "thickness_mm": 0.4}


# ── the default profile is the former behaviour ────────────────────────────

def test_the_default_profile_carries_the_former_constants_and_is_a_declared_heuristic():
    profile = fp.profile_by_name(None)
    assert profile is fp.DEFAULT_PROFILE and profile.name == fp.DEFAULT_PROFILE_NAME
    assert (profile.lead_hole_allowance_mm, profile.pad_annulus_mm, profile.min_annular_ring_mm,
            profile.drill_step_mm) == (0.25, 0.8, 0.15, 0.05)
    assert (profile.min_drill_mm, profile.min_mask_web_mm) == (0.0, 0.0)  # «no minimum», as before
    assert profile.heuristic and profile.is_selectable()
    assert "DECLARED HEURISTIC" in profile.citation
    assert all(profile.citation_of(key) for key in fp.NUMERIC_FIELDS)
    # The names other modules import still give the same numbers.
    assert (te.LEAD_TO_HOLE_CLEARANCE_MM, te.HOLE_TO_PAD_ANNULUS_MM, te.MIN_ANNULAR_RING_MM,
            te.ESTIMATED_DRILL_STEP_MM) == (0.25, 0.8, 0.15, 0.05)


@pytest.mark.parametrize("lead, drill, pad", [
    (ROUND, 0.85, 1.65),
    (FLAT, 1.35, 2.15),
    ({"shape": "round", "diameter_mm": 1.0}, 1.25, 2.05),
    ({"shape": "flat", "width_mm": 0.64, "thickness_mm": 0.64}, 1.2, 2.0),
])
def test_the_default_profile_gives_the_holes_and_pads_of_before(lead, drill, pad):
    """The values the program wrote before profiles existed (digests of four THT footprints unchanged)."""
    assert te.estimated_round_pad(lead) == (drill, pad)
    assert te.estimated_round_pad(lead, fp.DEFAULT_PROFILE) == (drill, pad)
    assert te.estimated_hole(lead) == drill and te.estimated_pad_diameter(drill) == pad


def test_a_different_complete_profile_changes_the_estimate():
    tight = fp.FabProfile(name="test-tight", label="prova", min_drill_mm=0.0, drill_step_mm=0.1,
                          lead_hole_allowance_mm=0.1, pad_annulus_mm=0.6, min_annular_ring_mm=0.2,
                          min_mask_web_mm=0.1, citation="test only")
    # 0.6 + 0.1 = 0.7, already on the 0.1 step; pad 0.7 + 0.6.
    assert te.estimated_round_pad(ROUND, tight) == (0.7, 1.3)
    assert te.estimated_round_pad(ROUND) == (0.85, 1.65)
    # The profile's minimum drill raises a small hole, then the step applies.
    big_minimum = fp.FabProfile(name="test-min", label="prova", min_drill_mm=0.93, drill_step_mm=0.05,
                                lead_hole_allowance_mm=0.25, pad_annulus_mm=0.8, min_annular_ring_mm=0.15,
                                min_mask_web_mm=0.0, citation="test only")
    assert te.estimated_hole(ROUND, big_minimum) == 0.95
    assert te.estimated_hole({"shape": "round", "diameter_mm": 1.0}, big_minimum) == 1.25


# ── profiles that cannot be selected ───────────────────────────────────────

def test_a_profile_with_untranscribed_values_is_listed_but_not_selectable():
    listed = {profile.name: profile for profile in fp.available_profiles()}
    assert fp.available_profiles()[0] is fp.DEFAULT_PROFILE
    level = listed["ipc-2222-level-b"]
    assert not level.is_selectable() and level.missing_fields() == fp.NUMERIC_FIELDS
    assert "IPC-2222" in level.citation
    with pytest.raises(fp.ProfileNotSelectable) as caught:
        fp.profile_by_name("ipc-2222-level-b")
    assert caught.value.name == "ipc-2222-level-b" and caught.value.missing == fp.NUMERIC_FIELDS
    assert fp.profile_by_name("ipc-2222-level-b", selectable=False) is level
    # No hole is ever made from a profile with a None value.
    with pytest.raises(fp.ProfileNotSelectable):
        te.estimated_hole(ROUND, level)
    with pytest.raises(fp.ProfileNotSelectable):
        te.estimated_pad_diameter(0.85, level)


def test_an_unknown_name_is_refused_and_no_name_is_the_default():
    with pytest.raises(fp.ProfileUnknown):
        fp.profile_by_name("no-such-profile")
    with pytest.raises(fp.ProfileUnknown):
        fp.profile_by_name(3)
    assert fp.profile_by_name("") is fp.DEFAULT_PROFILE
    with pytest.raises(TypeError):
        te.estimated_hole(ROUND, "kicadgen-default")                   # a name is not a profile


@pytest.mark.parametrize("bad", [
    {"pad_annulus_mm": 0.2, "min_annular_ring_mm": 0.15},  # its own estimated pad would fail its ring rule
    {"drill_step_mm": 0.0},                                 # a zero step rounds nothing
    {"lead_hole_allowance_mm": True},                       # a boolean is not a length
    {"min_drill_mm": -0.1},
    {"min_mask_web_mm": float("nan")},
    {"citation": ""},                                       # a value without a source
])
def test_a_profile_out_of_contract_is_refused(bad):
    values = dict(name="test", label="prova", min_drill_mm=0.0, drill_step_mm=0.05, lead_hole_allowance_mm=0.25,
                  pad_annulus_mm=0.8, min_annular_ring_mm=0.15, min_mask_web_mm=0.0, citation="test only")
    values.update(bad)
    with pytest.raises(ValueError):
        fp.FabProfile(**values)


# ── hole from the lead's maximum ───────────────────────────────────────────

def test_lead_limits_are_kept_in_order_and_a_lead_without_them_is_unchanged():
    lead = {"diameter_max_mm": 0.65, "shape": "round", "diameter_mm": 0.6, "diameter_min_mm": 0.55}
    assert list(te.normalised_lead(lead)) == ["shape", "diameter_mm", "diameter_min_mm", "diameter_max_mm"]
    assert te.normalised_lead(ROUND) == ROUND and list(te.normalised_lead(ROUND)) == ["shape", "diameter_mm"]
    assert te.normalised_lead(dict(ROUND, diameter_max_mm=None)) == ROUND  # null states nothing


@pytest.mark.parametrize("bad", [
    {"shape": "round", "diameter_mm": 0.6, "diameter_max_mm": 0.55},   # maximum below the nominal
    {"shape": "round", "diameter_mm": 0.6, "diameter_min_mm": 0.65},   # minimum above it
    {"shape": "round", "diameter_mm": 0.6, "diameter_maximum_mm": 0.7},  # typo: never dropped
    {"shape": "round", "diameter_mm": 0.6, "width_max_mm": 0.7},       # another shape's limit
    {"shape": "flat", "width_mm": 1.0, "thickness_mm": 0.4, "thickness_max_mm": "0.5"},
])
def test_lead_limits_out_of_contract_are_refused(bad):
    with pytest.raises(ValueError):
        te.normalised_lead(bad, "3")


def test_a_printed_maximum_gives_the_hole_and_no_note():
    estimate = te.hole_estimate({"shape": "round", "diameter_mm": 0.6, "diameter_max_mm": 0.65}, number="1")
    assert estimate.drill_mm == 0.9 and estimate.from_maximum and estimate.notes == ()
    assert estimate.profile == fp.DEFAULT_PROFILE_NAME
    # Negative: the same nominal without its maximum keeps the former hole
    # and SAYS the hole does not cover the lead's tolerance.
    nominal = te.hole_estimate(ROUND, number="1")
    assert nominal.drill_mm == 0.85 and not nominal.from_maximum
    assert nominal.unknown_maximum == ("diameter_mm",)
    assert len(nominal.notes) == 1 and "NOMINALE" in nominal.notes[0] and "pin 1" in nominal.notes[0]


def test_a_flat_lead_is_judged_on_the_diagonal_of_its_maximum_section():
    lead = {"shape": "flat", "width_mm": 1.0, "width_max_mm": 1.1, "thickness_mm": 0.4, "thickness_max_mm": 0.45}
    section, unknown = te.maximum_lead(lead)
    assert section == {"shape": "flat", "width_mm": 1.1, "thickness_mm": 0.45} and unknown == ()
    # Diagonal: sqrt(1.1^2 + 0.45^2) = 1.188 mm, + 0.25 = 1.438 -> 1.45 on
    # the 0.05 step; the width at its maximum alone (1.1 + 0.25) would give
    # 1.35, and the nominal diagonal (1.077 + 0.25) the former 1.35 too.
    assert math.hypot(1.1, 0.45) == pytest.approx(1.18849, abs=1e-5)
    assert te.estimated_hole(lead) == 1.45 and te.estimated_hole(FLAT) == 1.35
    # A round hole wider than the blade but narrower than its diagonal
    # does not let it turn: the diagonal is the structural size.
    assert not te.lead_passes(section, 1.15) and te.lead_passes(section, 1.2)


def test_a_partly_printed_maximum_uses_it_and_names_the_rest():
    lead = {"shape": "flat", "width_mm": 1.0, "width_max_mm": 1.1, "thickness_mm": 0.4}
    estimate = te.hole_estimate(lead)
    # sqrt(1.1^2 + 0.4^2) = 1.1705, + 0.25 -> 1.45.
    assert estimate.drill_mm == 1.45 and estimate.unknown_maximum == ("thickness_mm",)
    assert not estimate.from_maximum and len(estimate.notes) == 1
    full = te.round_pad_estimate(lead, number="2")
    assert (full.drill_mm, full.pad_diameter_mm) == (1.45, 2.25) and full.hole.unknown_maximum == ("thickness_mm",)


def test_the_hole_note_follows_a_language_change_made_after_the_estimate():
    """@brief Review 2026-11-19 (L8): the note is kept as a code and translated when shown, not once at creation."""
    from kicadgen.services import messages

    nominal = te.hole_estimate(ROUND, number="4")
    italian = nominal.notes
    assert len(italian) == 1 and "NOMINALE" in italian[0] and "pin 4" in italian[0]
    # A fake catalogue switched on AFTER the estimate was made.
    messages.set_translator(lambda key, default: "EN " + default)
    try:
        switched = nominal.notes
    finally:
        messages.set_translator(None)
    assert switched[0].startswith("EN ") and "pin 4" in switched[0]
    # The profile label inside the note is translated too, by the same function.
    assert switched[0].count("EN ") == 2
    # An explicit translator gives the same codes in its own words.
    assert nominal.notes_text(lambda source, **values: "X") == ("X",)
    # Negative twin: a printed maximum carries no code, so no language shows a note.
    full = te.hole_estimate({"shape": "round", "diameter_mm": 0.6, "diameter_max_mm": 0.65}, number="4")
    assert full.note_codes == () and full.notes == () and full.notes_text(lambda source, **values: "X") == ()
    assert nominal.note_codes[0][0] == te.NOTE_HOLE_FROM_NOMINAL


def test_lead_passes_still_judges_the_nominal_section():
    lead = {"shape": "round", "diameter_mm": 0.6, "diameter_max_mm": 0.7}
    assert te.lead_passes(lead, 0.65)                                   # the nominal clears 0.65
    assert not te.lead_passes(te.maximum_lead(lead)[0], 0.65)           # the worst case does not
