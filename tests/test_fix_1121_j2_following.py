"""@brief Fourth-round fixes of review 2026-11-21 to how exposed-pad treatments follow pad edits: P3-M1, P3-L3.

- P3-M1: two treatments that end on one number merge whatever their storage
  order: the treatment whose lands already carried the number survives, the
  other's lands join it ("merged"); lands spread over numbers none of which
  is the old one are said as "split", lands no longer SMD as "not_smd", and
  "dropped" only when no land is left; "joined" is judged against the number
  the treatment carries after the edit.
- P3-L3: «same number, new copper» is the same pad only for a change of ONE
  kind (a move keeps size, shape and type; a resize keeps the centre): an
  exposed pad deleted and a small pad appended with the freed number are two
  pads, and a sibling pin moved during several edits stays itself.

Each rule has a positive and a negative case that differ for a structural
reason. No Qt window, no AI, no network.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows, ThermalVias
from kicadgen.core.package_geometry import PinSpec

pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import (exposed_pads_following, in_place_index_map,  # noqa: E402
                                                pin_index_map)


def _identity(pin):
    """Copper identity without the number, as `MainWindow._pad_identity` (place, size, shape, type, angle, hole)."""
    return (pin.x_mm, pin.y_mm, pin.pad_length_mm, pin.pad_width_mm, pin.shape, pin.pad_type, pin.rotation_deg,
            pin.drill_mm)


#: A signal pad «1» and the two halves «9» and «10» of a split exposed pad.
PIN1 = PinSpec("1", -3.0, 0.0, 0.8, 0.3)
HALF_A = PinSpec("9", -0.9, 0.0, 1.5, 3.0, shape="rect")
HALF_B = PinSpec("10", 0.9, 0.0, 1.5, 3.0, shape="rect")
#: Two treatments with different settings, so the survivor can be told apart.
TREAT_A = ExposedPadTreatment("9", paste=PasteWindows(2, 1, coverage=0.65), lands=(0,))
TREAT_B = ExposedPadTreatment("10", paste=PasteWindows(3, 1, coverage=0.5),
                              vias=ThermalVias(2, 1, 1.0, 1.0, 0.2, 0.5), lands=(0,))


# ── P3-M1: merged ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("order", [(TREAT_A, TREAT_B), (TREAT_B, TREAT_A)])
def test_a_land_renumbered_onto_another_treatments_number_merges_into_it_in_either_storage_order(order):
    old = [PIN1, HALF_A, HALF_B]
    new = [PIN1, replace(HALF_A, number="10"), HALF_B]
    result, changes = exposed_pads_following(old, new, order, _identity, index_map=in_place_index_map(3))
    # The treatment whose land ALREADY carried «10» survives with its own settings; the renumbered land joins it.
    assert result == (replace(TREAT_B, lands=(0, 1)),)
    assert changes == [("merged", "9", "10")]
    assert not any(kind in ("dropped", "joined") for kind, *_rest in changes), "B's land was never touched"


def test_a_land_renumbered_onto_a_free_number_is_renamed_not_merged():
    """Negative: «9» renumbered «11», a number no treatment ends on -- each treatment keeps its own lands."""
    old = [PIN1, HALF_A, HALF_B]
    new = [PIN1, replace(HALF_A, number="11"), HALF_B]
    result, changes = exposed_pads_following(old, new, (TREAT_A, TREAT_B), _identity,
                                             index_map=in_place_index_map(3))
    assert result == (replace(TREAT_A, number="11"), TREAT_B)
    assert changes == [("renamed", "9", "11")]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_treatments_moved_onto_one_new_number_pick_the_same_survivor_in_either_order(order):
    """Neither carried the target before: the treatment with more lands survives, in either storage order."""
    third = PinSpec("9", -0.9, 2.0, 1.5, 1.0, shape="rect")
    treat_a = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0, 1))
    treatments = (treat_a, TREAT_B)
    old = [PIN1, HALF_A, third, HALF_B]
    new = [PIN1, replace(HALF_A, number="12"), replace(third, number="12"), replace(HALF_B, number="12")]
    result, changes = exposed_pads_following(old, new, tuple(treatments[i] for i in order), _identity,
                                             index_map=in_place_index_map(4))
    assert result == (replace(treat_a, number="12", lands=(0, 1, 2)),)
    assert sorted(changes) == [("merged", "10", "12"), ("renamed", "9", "12")]


# ── P3-M1: split, not_smd, dropped ──────────────────────────────────────────

EP_PARTS = [PinSpec("9", x, 0.0, 1.0, 1.0, shape="rect") for x in (-1.2, 0.0, 1.2)]
TREAT_PARTS = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0, 1, 2))


def test_lands_spread_over_numbers_none_of_which_is_the_old_one_are_a_split_kept_on_the_largest_group():
    new = [replace(EP_PARTS[0], number="11"), replace(EP_PARTS[1], number="12"), replace(EP_PARTS[2], number="11")]
    result, changes = exposed_pads_following(EP_PARTS, new, (TREAT_PARTS,), _identity,
                                             index_map=in_place_index_map(3))
    assert result == (replace(TREAT_PARTS, number="11", lands=(0, 1)),)
    assert changes == [("split", "9", ("11", "12"))], "never «dropped»: two lands still carry the treatment"


def test_lands_that_partly_kept_the_number_are_detached_not_split():
    """Negative: one land keeps «9» -- the treatment stays on its number and only the land that left is said."""
    new = [EP_PARTS[0], replace(EP_PARTS[1], number="12"), EP_PARTS[2]]
    result, changes = exposed_pads_following(EP_PARTS, new, (TREAT_PARTS,), _identity,
                                             index_map=in_place_index_map(3))
    assert result == (replace(TREAT_PARTS, lands=(0, 1)),)
    assert changes == [("detached", "9", "12")]


def test_lands_still_there_but_no_longer_smd_are_said_as_not_smd():
    tht = [replace(part, pad_type="thru_hole", drill_mm=0.4) for part in EP_PARTS]
    result, changes = exposed_pads_following(EP_PARTS, tht, (TREAT_PARTS,), _identity,
                                             index_map=in_place_index_map(3))
    assert result is None and changes == [("not_smd", "9", None)]
    # One land deleted, the others turned THT: some land still exists, so it is not «dropped» either.
    mixed = tht[1:]
    result, changes = exposed_pads_following(EP_PARTS, mixed, (TREAT_PARTS,), _identity,
                                             index_map={1: 0, 2: 1})
    assert result is None and changes == [("not_smd", "9", None)]


def test_a_treatment_is_dropped_only_when_no_land_of_it_is_left():
    """Negative of «not_smd»: every land deleted -- nothing of the exposed pad remains."""
    result, changes = exposed_pads_following([PIN1] + EP_PARTS, [PIN1], (TREAT_PARTS,), _identity,
                                             index_map={0: 0})
    assert result is None and changes == [("dropped", "9", None)]


# ── P3-M1: joined against the number carried after the edit ────────────────

def test_a_pad_that_already_carried_the_new_number_has_not_joined_a_renamed_treatment():
    signal = PinSpec("10", 3.0, 0.0, 0.8, 0.3)
    old = [PIN1, HALF_A, signal]
    new = [PIN1, replace(HALF_A, number="10"), signal]
    result, changes = exposed_pads_following(old, new, (TREAT_A,), _identity, index_map=in_place_index_map(3))
    assert result == (replace(TREAT_A, number="10", lands=(0,)),)
    assert changes == [("renamed", "9", "10")], "the signal pin «10» was «10» before: nothing changed for it"


def test_a_pad_renumbered_into_the_new_number_in_the_same_edit_has_joined():
    """Negative: the signal pin was «3» and became «10» together with the land -- it is new to the number."""
    signal = PinSpec("3", 3.0, 0.0, 0.8, 0.3)
    old = [PIN1, HALF_A, signal]
    new = [PIN1, replace(HALF_A, number="10"), replace(signal, number="10")]
    result, changes = exposed_pads_following(old, new, (TREAT_A,), _identity, index_map=in_place_index_map(3))
    assert changes == [("renamed", "9", "10"), ("joined", "10", 2)]


# ── P3-L3: one kind of change ───────────────────────────────────────────────

SIGNALS = [PinSpec(str(i + 1), -2.0, -1.5 + i, 0.8, 0.3) for i in range(4)]
BIG_EP = PinSpec("5", 0.0, 0.0, 2.4, 2.4, shape="rect")
TREAT_EP = ExposedPadTreatment("5", paste=PasteWindows(1, 1, coverage=0.65), lands=(0,))


def test_an_exposed_pad_deleted_and_a_small_pad_appended_with_its_number_are_two_pads():
    small = PinSpec("5", 2.0, 1.5, 0.8, 0.3)
    assert 4 not in pin_index_map(SIGNALS + [BIG_EP], SIGNALS + [small], _identity)
    result, changes = exposed_pads_following(SIGNALS + [BIG_EP], SIGNALS + [small], (TREAT_EP,), _identity)
    # CONTRACT CHANGED (review of 2026-11-21, Q4-L4): the treatment still goes (two pads, P3-L3), but a
    # derived map with an unexplained new pad cannot tell this from the EP moved AND resized, so the
    # change said «not followed» instead of «no part left».
    # CONTRACT CHANGED (review of 2026-11-21, RK1-L2): the small pad is a roundrect, the EP a rect -- the
    # moved-and-resized change «unfollowed» hints at keeps the shape, so this pad cannot be the EP without a
    # third kind of change (a reshape): the EP is gone, «dropped». The positive case (a rect SMD pad left
    # unexplained) is in tests/test_fix_1121_l1_exposed_pad.py.
    # CONTRACT CHANGED (review of 2026-11-21, RL1-M1): the shape separated nothing (roundrect is every pad's
    # default). The appended pad keeps the EP's NUMBER: it may be the EP moved AND resized, the two-kind
    # change a derived map cannot follow -- «not followed» again, never «no part left». A pad that keeps none
    # of centre, form and number is «dropped» (tests/test_fix_1121_m1_exposed_pad.py).
    assert result is None and changes == [("unfollowed", "5", None)]


@pytest.mark.parametrize("edited", [replace(BIG_EP, x_mm=0.5, y_mm=-0.25),
                                    replace(BIG_EP, pad_length_mm=2.0, pad_width_mm=2.6),
                                    replace(BIG_EP, x_mm=0.5, rotation_deg=90.0)],
                         ids=["moved", "resized", "moved-and-turned"])
def test_an_exposed_pad_changed_in_one_kind_stays_itself(edited):
    """Negative: a move keeps the form, a resize keeps the centre -- the same pad, treatment kept."""
    assert pin_index_map(SIGNALS + [BIG_EP], SIGNALS + [edited], _identity) == in_place_index_map(5)
    result, changes = exposed_pads_following(SIGNALS + [BIG_EP], SIGNALS + [edited], (TREAT_EP,), _identity)
    assert result == (TREAT_EP,) and changes == []


#: KiCad's SOT-223 shape: tab «2» and a smaller signal pin «2» beside it.
TAB = PinSpec("2", 0.0, 0.0, 2.0, 3.8, shape="rect")
SIBLING = PinSpec("2", 3.0, 0.0, 2.0, 1.5, shape="rect")
PAD3 = PinSpec("3", 3.0, 2.0, 0.8, 0.3)
TREAT_TAB = ExposedPadTreatment("2", paste=PasteWindows(1, 1, coverage=0.65), lands=(0,))


def test_a_sibling_pin_moved_during_several_edits_is_followed_and_not_joined():
    old = [PIN1, TAB, SIBLING]
    # Several edits at once (the recovery of a draft): pad 1 deleted, the sibling «2» moved, pad 3 appended.
    new = [TAB, replace(SIBLING, x_mm=3.5), PAD3]
    assert pin_index_map(old, new, _identity) == {1: 0, 2: 1}
    result, changes = exposed_pads_following(old, new, (TREAT_TAB,), _identity)
    assert result == (TREAT_TAB,) and changes == []


def test_a_new_pin_with_the_tabs_number_after_several_edits_has_joined():
    """Negative: the old sibling deleted and a pad of another size appended elsewhere as «2» -- a new pad."""
    old = [PIN1, TAB, SIBLING]
    other = PinSpec("2", -3.0, 2.0, 0.8, 0.3)
    new = [TAB, PAD3, other]
    assert 2 not in pin_index_map(old, new, _identity)
    result, changes = exposed_pads_following(old, new, (TREAT_TAB,), _identity)
    assert result == (TREAT_TAB,) and changes == [("joined", "2", 2)]
