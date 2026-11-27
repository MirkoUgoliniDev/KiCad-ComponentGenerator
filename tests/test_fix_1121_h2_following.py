"""@brief Third-round fixes of review 2026-11-21 to how exposed-pad treatments follow pad edits: R2-M1, R2-M2.

- R2-M1 (= R7-G6): two pad lists of the same length are mapped index to index
  only when every index reads as one pad changed in place (it kept its
  copper, or kept its number with its old copper gone and its new copper
  new); otherwise they are aligned on (number, copper). A single edit that
  KNOWS its map passes it (`in_place_index_map`, `removal_index_map`,
  `append_index_map`), checked by `checked_index_map`.
- R2-M2: an SMD pad that takes a kept treatment's number without being one of
  its lands is left untreated and said with a ("joined", number, index)
  change; a pad that already shared the number untreated is not "joined".

Each rule has a positive and a negative case that differ for a structural
reason. No Qt window, no AI, no network.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows, treated_land_indices
from kicadgen.core.package_geometry import PinSpec

pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import (append_index_map, checked_index_map,  # noqa: E402
                                                exposed_pads_following, in_place_index_map, pin_index_map,
                                                removal_index_map)


def _identity(pin):
    """Copper identity without the number, as `MainWindow._pad_identity` (place, size, shape, type)."""
    return (pin.x_mm, pin.y_mm, pin.pad_length_mm, pin.pad_width_mm, pin.shape, pin.pad_type)


#: A signal pad «1», the 2.4 mm exposed pad «9» and a signal pad «2».
PIN1 = PinSpec("1", -2.0, -1.0, 0.8, 0.3)
EP = PinSpec("9", 0.0, 0.0, 2.4, 2.4, shape="rect")
PIN2 = PinSpec("2", -2.0, 1.0, 0.8, 0.3)
PIN3 = PinSpec("3", 2.0, 1.0, 0.8, 0.3)
#: Windows on the EP, its one land named explicitly as the dialog stores it.
EP_TREATMENT = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0,))


# ── R2-M1: index identity only for in-place edits ──────────────────────────

@pytest.mark.parametrize("treatment", [EP_TREATMENT, replace(EP_TREATMENT, lands=None)])
def test_a_deletion_and_an_addition_of_equal_length_keep_the_treatment_on_the_exposed_pad(treatment):
    """Pad 1 deleted, pad 3 added: same length, every pad one place up -- the EP keeps «9» and its windows."""
    old, new = [PIN1, EP, PIN2], [EP, PIN2, PIN3]
    result, changes = exposed_pads_following(old, new, (treatment,), _identity)
    assert changes == [] and result[0].number == "9"
    assert treated_land_indices(new, result[0]) == (0,), "the EP, never the signal pin «2»"
    assert pin_index_map(old, new, _identity) == {1: 0, 2: 1}


def test_an_in_place_edit_of_equal_length_still_maps_index_to_index():
    """Negative: the EP renumbered alone (copper kept), or moved alone (number kept), is the same pad."""
    renumbered = [PIN1, replace(EP, number="10"), PIN2]
    result, changes = exposed_pads_following([PIN1, EP, PIN2], renumbered, (EP_TREATMENT,), _identity)
    assert changes == [("renamed", "9", "10")] and result[0].number == "10"
    moved = [PIN1, replace(EP, x_mm=0.3), PIN2]
    assert pin_index_map([PIN1, EP, PIN2], moved, _identity) == {0: 0, 1: 1, 2: 2}
    result, changes = exposed_pads_following([PIN1, EP, PIN2], moved, (EP_TREATMENT,), _identity)
    assert changes == [] and result == (EP_TREATMENT,)


def test_a_split_land_deleted_and_another_added_is_not_taken_for_a_move():
    """Two lands «9»: land 0 deleted, a new «9» added at the end. Same length, numbers equal at every index,
    but the new copper of index 0 is the old land 1's -- not a move: land 1 keeps its own (untreated) state."""
    left = PinSpec("9", -0.9, 0.0, 1.5, 3.0, shape="rect")
    right = PinSpec("9", 0.9, 0.0, 1.5, 3.0, shape="rect")
    extra = PinSpec("9", 0.0, 3.0, 1.5, 1.0, shape="rect")
    assert pin_index_map([left, right], [right, extra], _identity) == {1: 0}
    treatment = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0,))
    result, changes = exposed_pads_following([left, right], [right, extra], (treatment,), _identity)
    # The treated land (left) is gone: the treatment goes, never onto the untreated right land.
    # CONTRACT CHANGED (review of 2026-11-21, Q4-L4): the derived map leaves the new pad «extra»
    # unexplained -- it could be the treated land moved AND resized -- so the change says «not followed»,
    # never «no part left».
    assert result is None and changes == [("unfollowed", "9", None)]


def test_a_single_edit_passes_its_own_map_to_follow_a_pad_whose_number_and_copper_changed():
    """The pad dialog renumbers the EP to «10» AND moves it in one OK: the lists alone cannot follow it."""
    old = [PIN1, EP, PIN2]
    new = [PIN1, replace(EP, number="10", x_mm=0.5), PIN2]
    derived, derived_changes = exposed_pads_following(old, new, (EP_TREATMENT,), _identity)
    # CONTRACT CHANGED (review of 2026-11-21, Q4-L4): the EP is still there, renumbered and moved; the
    # derived map cannot follow it, and now says so («unfollowed») instead of «no part left».
    assert derived is None and derived_changes == [("unfollowed", "9", None)]
    known, changes = exposed_pads_following(old, new, (EP_TREATMENT,), _identity, index_map=in_place_index_map(3))
    assert changes == [("renamed", "9", "10")] and known[0].number == "10"


def test_the_explicit_maps_of_single_edits():
    assert in_place_index_map(3) == {0: 0, 1: 1, 2: 2}
    assert removal_index_map(4, [1, 3]) == {0: 0, 2: 1}
    assert append_index_map(2) == {0: 0, 1: 1}
    # A deletion with its map: the EP keeps «9» whatever the copper comparison would say.
    result, changes = exposed_pads_following([PIN1, EP, PIN2], [EP, PIN2], (EP_TREATMENT,), _identity,
                                             index_map=removal_index_map(3, [0]))
    assert changes == [] and result == (EP_TREATMENT,)


@pytest.mark.parametrize("bad", [{0: 3}, {5: 0}, {0: 1, 1: 1}, {True: 0}, {0: 1.0}])
def test_an_explicit_map_out_of_contract_is_refused(bad):
    with pytest.raises(ValueError, match="pad index map"):
        checked_index_map(bad, 3, 3)
    # Negative: a map within range and one to one is taken as given.
    assert checked_index_map({0: 2, 2: 0}, 3, 3) == {0: 2, 2: 0}


# ── R2-M2: a pad that takes the treated number is said ─────────────────────

def test_the_second_half_renumbered_into_the_exposed_pad_is_said_joined_and_left_untreated():
    left = PinSpec("9", -0.9, 0.0, 1.5, 3.0, shape="rect")
    right = PinSpec("10", 0.9, 0.0, 1.5, 3.0, shape="rect")
    treatment = ExposedPadTreatment("9", paste=PasteWindows(2, 1, coverage=0.65), lands=(0,))
    old = [PIN1, left, right]
    new = [PIN1, left, replace(right, number="9")]
    result, changes = exposed_pads_following(old, new, (treatment,), _identity)
    assert result == (treatment,), "the treatment keeps the land it names"
    assert changes == [("joined", "9", 2)]
    # A new SMD pad added with the number is joined too.
    added = [PIN1, left, right, PinSpec("9", 0.0, 3.0, 1.0, 1.0, shape="rect")]
    _result, changes = exposed_pads_following(old, added, (treatment,), _identity)
    assert changes == [("joined", "9", 3)]


def test_a_pad_that_already_shared_the_number_untreated_is_not_joined():
    """Negative: SOT-223's signal pin «2» beside the tab «2» -- an edit elsewhere changes nothing for it."""
    pin1 = PinSpec("1", -3.15, -2.3, 2.0, 1.5)
    signal = PinSpec("2", -3.15, 0.0, 2.0, 1.5)
    tab = PinSpec("2", 3.15, 0.0, 2.0, 3.8)
    treatment = ExposedPadTreatment("2", paste=PasteWindows(2, 1, coverage=0.65), lands=(1,))
    old = [pin1, signal, tab]
    moved = [replace(pin1, x_mm=-3.2), signal, tab]
    result, changes = exposed_pads_following(old, moved, (treatment,), _identity)
    assert changes == [] and result == (treatment,)
    # A pad added with ANOTHER number joins nothing.
    _result, changes = exposed_pads_following(old, old + [PinSpec("4", 0.0, 3.0, 1.0, 1.0)], (treatment,),
                                              _identity)
    assert changes == []


def test_a_legacy_treatment_does_not_silently_take_an_equal_land_added_with_its_number():
    """A treatment saved without lands applies to the largest lands: an equal land added later would be
    treated by that rule, so the followed treatment names its old land explicitly and the new one is said."""
    legacy = replace(EP_TREATMENT, lands=None)
    twin = replace(EP, x_mm=4.0)
    result, changes = exposed_pads_following([PIN1, EP], [PIN1, EP, twin], (legacy,), _identity)
    assert result[0].lands == (0,) and changes == [("joined", "9", 2)]
    assert treated_land_indices([PIN1, EP, twin], result[0]) == (1,)
