"""@brief Seventh-round fixes of review 2026-11-21 (fixer M1) to how exposed-pad treatments follow pad edits: RL1-M1, RL1-L1, RL1-L2.

- RL1-M1: with a map derived from two pad lists, an unexplained new SMD pad
  counts as possibly a lost land only when it keeps at least one of the
  three kinds a pad is known by -- its centre, its form (size, shape, type,
  hole) or its number -- since a pad changed in two kinds at once keeps the
  third. The former test on the shape alone separated nothing: `roundrect`
  is every pad's default.
- RL1-L1: a chain of renames is said in dependency order (10->11 before
  9->10), and treatments that exchange numbers in a cycle are said as ONE
  «exchanged» change, so no line names a number in its old meaning after a
  line that handed it out.
- RL1-L2: the documented order inside a survivor's block -- its own changes,
  the merged treatments, then its «joined» pads.

Each rule has a positive and a negative case that differ for a structural
reason (a kind kept or not, a dependency or a cycle present or not), never by
the shape default. No Qt window, no AI, no network.
"""
from __future__ import annotations

import types
from dataclasses import replace

import pytest

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows
from kicadgen.core.package_geometry import PinSpec

pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import exposed_pads_following, in_place_index_map  # noqa: E402
from kicadgen.gui.main_window import MainWindow  # noqa: E402

#: The words of the «dropped» line that claim no part is left.
GONE = "nessuna delle sue parti"
#: The words of the «unfollowed» line.
UNRECOGNISED = "non sono state riconosciute"


def _identity(pin):
    """Copper identity without the number, as `MainWindow._pad_identity` (place, size, shape, type, angle, hole)."""
    return (pin.x_mm, pin.y_mm, pin.pad_length_mm, pin.pad_width_mm, pin.shape, pin.pad_type, pin.rotation_deg,
            pin.drill_mm)


def _said(changes) -> list:
    """The Italian lines `MainWindow._exposed_pad_change_lines` composes for `changes`."""
    return MainWindow._exposed_pad_change_lines(types.SimpleNamespace(text=lambda source: source), list(changes))


def _following(old, new, treatments):
    """`exposed_pads_following` with the in-place map of an edit that kept every pad's index."""
    return exposed_pads_following(old, new, treatments, _identity, index_map=in_place_index_map(len(old)))


# ── RL1-M1: a lost land may hide only in a pad that kept one of its kinds ───

#: Four signal pads and an exposed pad «5», ALL of the default shape (no
#: shape declared), as the extraction writes them: the shape tells nothing.
SIGNALS = [PinSpec(str(i + 1), -4.0, -1.5 + i, 0.8, 0.3) for i in range(4)]
EP = PinSpec("5", 0.0, 0.0, 2.4, 2.4)
T5 = ExposedPadTreatment("5", paste=PasteWindows(1, 1, coverage=0.65), lands=(0,))


@pytest.mark.parametrize("edited", [
    replace(EP, number="9", pad_length_mm=2.0, pad_width_mm=2.0),
    replace(EP, number="9", shape="rect"),
    replace(EP, number="9", x_mm=3.0, y_mm=1.0),
    replace(EP, x_mm=3.0, pad_length_mm=2.0),
], ids=["renumbered-and-resized-same-centre", "renumbered-and-reshaped-same-centre",
        "renumbered-and-moved-same-form", "moved-and-resized-same-number"])
def test_a_land_changed_in_two_kinds_is_unfollowed_whatever_its_shape(edited):
    """Two kinds changed at once: the derived map cannot follow the land, but the new pad kept the third kind
    (centre, form or number), so it may be the land -- «not followed», never «no part left»."""
    result, changes = exposed_pads_following(SIGNALS + [EP], SIGNALS + [edited], (T5,), _identity)
    assert result is None and changes == [("unfollowed", "5", None)]
    line = _said(changes)[0]
    assert UNRECOGNISED in line and GONE not in line


def test_a_pad_keeping_no_kind_of_the_land_lets_the_treatment_be_dropped():
    """Negative (the reviewer's S1): the EP deleted, a small pad «6» added far away -- same default shape as the
    EP, but another centre, form AND number: it could be the EP only after three changes, «dropped»."""
    added = PinSpec("6", 4.0, 1.5, 0.8, 0.3)
    assert added.shape == EP.shape, "the shape is the same on purpose: it must not decide"
    result, changes = exposed_pads_following(SIGNALS + [EP], SIGNALS + [added], (T5,), _identity)
    assert result is None and changes == [("dropped", "5", None)]
    line = _said(changes)[0]
    assert GONE in line and UNRECOGNISED not in line


def test_the_same_far_small_pad_carrying_the_lands_number_leaves_it_unfollowed():
    """The structural counterpart of the negative: the same pad, numbered «5» -- it kept the number, so the EP
    may have been moved and resized into it."""
    added = PinSpec("5", 4.0, 1.5, 0.8, 0.3)
    _result, changes = exposed_pads_following(SIGNALS + [EP], SIGNALS + [added], (T5,), _identity)
    assert changes == [("unfollowed", "5", None)]


def test_a_rect_land_renumbered_and_reshaped_in_place_is_not_said_gone():
    """The reviewer's S2: a rect EP renumbered «9» and turned roundrect at the same centre and size was «dropped»
    («no part left») although it was there; the centre is kept, so it is «unfollowed»."""
    rect = replace(EP, shape="rect")
    result, changes = exposed_pads_following(SIGNALS + [rect], SIGNALS + [replace(rect, number="9",
                                                                                   shape="roundrect")],
                                             (T5,), _identity)
    assert result is None and changes == [("unfollowed", "5", None)]


def test_a_pad_keeping_a_kind_of_a_land_still_needs_to_be_smd():
    """Negative of the kind rule: a through-hole pad at the EP's very centre cannot be a land (a treatment
    follows SMD lands only) -- «dropped» although the centre is kept."""
    added = replace(EP, number="9", pad_type="thru_hole", drill_mm=0.8, pad_length_mm=2.0, pad_width_mm=2.0)
    _result, changes = exposed_pads_following(SIGNALS + [EP], SIGNALS + [added], (T5,), _identity)
    assert changes == [("dropped", "5", None)]


# ── RL1-L1: chains in dependency order, cycles said as an exchange ─────────

PIN1 = PinSpec("1", -5.0, 0.0, 0.8, 0.3)
LANDS9 = [PinSpec("9", x, 0.0, 1.0, 1.0, shape="rect") for x in (-1.2, 0.0, 1.2)]
T9 = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0, 1, 2))
EP10 = PinSpec("10", 0.0, 3.0, 1.0, 1.0, shape="rect")
T10 = ExposedPadTreatment("10", paste=PasteWindows(2, 1, coverage=0.5), lands=(0,))
EP11 = PinSpec("11", 0.0, 6.0, 1.0, 1.0, shape="rect")
T11 = ExposedPadTreatment("11", paste=PasteWindows(1, 2, coverage=0.5), lands=(0,))
OLD = [PIN1] + LANDS9 + [EP10, EP11]


def _renumbered(numbers):
    """`OLD` with the lands of «9», «10» and «11» renumbered to `numbers[0..2]`."""
    return ([PIN1] + [replace(land, number=numbers[0]) for land in LANDS9]
            + [replace(EP10, number=numbers[1]), replace(EP11, number=numbers[2])])


@pytest.mark.parametrize("order", [(T9, T10, T11), (T11, T9, T10), (T10, T11, T9)],
                         ids=["storage-9-10-11", "storage-11-9-10", "storage-10-11-9"])
def test_a_chain_of_renames_is_said_from_the_last_link_in_any_storage_order(order):
    """9->10, 10->11, 11->12: each number is handed out only after the line naming its old meaning."""
    result, changes = _following(OLD, _renumbered(("10", "11", "12")), order)
    assert sorted(treatment.number for treatment in result) == ["10", "11", "12"]
    assert changes == [("renamed", "11", "12"), ("renamed", "10", "11"), ("renamed", "9", "10")]
    lines = _said(changes)
    assert "pad esposto 11 segue il pad, ora numerato 12" in lines[0]
    assert "pad esposto 9 segue il pad, ora numerato 10" in lines[2]


def test_independent_renames_keep_the_storage_order():
    """Negative: 9->20 and 10->21 hand out numbers nobody named before -- no dependency, storage order."""
    old = [PIN1] + LANDS9 + [EP10]
    new = [PIN1] + [replace(land, number="20") for land in LANDS9] + [replace(EP10, number="21")]
    assert _following(old, new, (T9, T10))[1] == [("renamed", "9", "20"), ("renamed", "10", "21")]
    assert _following(old, new, (T10, T9))[1] == [("renamed", "10", "21"), ("renamed", "9", "20")]


def test_a_swap_is_said_as_one_exchange():
    """9<->10: no order of two «renamed» lines avoids naming a number in both meanings -- one line names both
    moves."""
    result, changes = _following(OLD, _renumbered(("10", "9", "11")), (T9, T10, T11))
    assert [(treatment.number, treatment.paste) for treatment in result] == [("10", T9.paste), ("9", T10.paste),
                                                                            ("11", T11.paste)]
    assert changes == [("exchanged", ("9", "10"), ("10", "9"))]
    lines = _said(changes)
    assert len(lines) == 1 and "si sono scambiati i numeri" in lines[0] and "9 → 10, 10 → 9" in lines[0]


def test_a_three_number_cycle_is_one_exchange_listed_in_treatment_order():
    """9->10->11->9 stored as (11, 9, 10): one exchange, the moves listed in treatment order."""
    changes = _following(OLD, _renumbered(("10", "11", "9")), (T11, T9, T10))[1]
    assert changes == [("exchanged", ("11", "9", "10"), ("9", "10", "11"))]
    assert "11 → 9, 9 → 10, 10 → 11" in _said(changes)[0]


def test_a_chain_is_not_an_exchange():
    """Negative of the cycle: 9->10, 10->11 (11 is not handed back to 9) -- two «renamed», no exchange."""
    changes = _following(OLD, _renumbered(("10", "11", "11")), (T9, T10))[1]
    assert changes == [("renamed", "10", "11"), ("renamed", "9", "10")]
    assert not any(change[0] == "exchanged" for change in changes)


def test_a_chain_with_a_pad_joining_never_puts_two_meanings_of_a_number_side_by_side():
    """The reviewer's case 7b: 9->10, 10->11 and a signal pad renumbered «10». The old «10» is said first, then
    the rename to «10» and the joined pad, both about the treatment that now carries «10»."""
    signal = PinSpec("3", 4.0, 0.0, 0.8, 0.3)
    old = [PIN1] + LANDS9 + [EP10, signal]
    new = [PIN1] + [replace(land, number="10") for land in LANDS9] + [replace(EP10, number="11"),
                                                                       replace(signal, number="10")]
    changes = _following(old, new, (T9, T10))[1]
    assert changes == [("renamed", "10", "11"), ("renamed", "9", "10"), ("joined", "10", 5)]
    lines = _said(changes)
    assert "pad esposto 10 segue il pad, ora numerato 11" in lines[0]
    assert "pad esposto 10" not in lines[1] and "il pad SMD ora numerato 10" in lines[2]


def test_a_rename_onto_the_number_of_a_merged_treatment_follows_the_merge():
    """«9» merges into the kept «10» while «12» is renumbered «9»: the merge names the old «9», so it comes
    before the rename that hands «9» out -- even when «12» is stored first."""
    ep12 = PinSpec("12", 0.0, 9.0, 1.0, 1.0, shape="rect")
    t12 = ExposedPadTreatment("12", paste=PasteWindows(1, 1, coverage=0.4), lands=(0,))
    old = [PIN1] + LANDS9 + [EP10, ep12]
    new = [PIN1] + [replace(land, number="10") for land in LANDS9] + [EP10, replace(ep12, number="9")]
    changes = _following(old, new, (t12, T10, T9))[1]
    assert changes == [("merged", "9", "10"), ("renamed", "12", "9")]


def test_a_pad_joining_a_member_of_an_exchange_is_said_after_the_exchange():
    """A swap 9<->10 with a signal pad renumbered «10»: the joined pad names «10» in its new meaning, after the
    exchange line that gave it."""
    signal = PinSpec("3", 4.0, 0.0, 0.8, 0.3)
    old = [PIN1] + LANDS9 + [EP10, signal]
    new = [PIN1] + [replace(land, number="10") for land in LANDS9] + [replace(EP10, number="9"),
                                                                       replace(signal, number="10")]
    changes = _following(old, new, (T9, T10))[1]
    assert changes == [("exchanged", ("9", "10"), ("10", "9")), ("joined", "10", 5)]


# ── RL1-L2: the order inside a survivor's block ─────────────────────────────

def test_a_survivors_joined_pads_come_after_the_treatments_merged_into_it():
    """«9» (more lands) and «10» both go to «11», a signal pad takes «11» too: the survivor's «renamed», the
    merged run, then the joined pad -- the survivor's changes are not contiguous, as the docstring now says."""
    signal = PinSpec("3", 4.0, 0.0, 0.8, 0.3)
    old = [PIN1] + LANDS9 + [EP10, signal]
    new = [PIN1] + [replace(land, number="11") for land in LANDS9] + [replace(EP10, number="11"),
                                                                       replace(signal, number="11")]
    for order in ((T9, T10), (T10, T9)):
        changes = _following(old, new, order)[1]
        assert changes == [("renamed", "9", "11"), ("merged", "10", "11"), ("joined", "11", 5)]
