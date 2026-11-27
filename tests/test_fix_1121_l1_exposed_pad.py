"""@brief Sixth-round fixes of review 2026-11-21 (fixer L1) to how exposed-pad changes are listed and said: RK1-M1, RK1-L1..L3.

- RK1-M1: a land no longer SMD («left_not_smd») says «the treatment stays on
  the other parts» only when no other change of the SAME treatment follows;
  before a split, a merge, a rename or a detached land the line is neutral,
  so the next line is never contradicted.
- RK1-L1: the changes are listed so that every number can be read: removed
  treatments first (they name numbers from before the edit), merged
  treatments after their survivor's own changes (they name the survivor by
  its number after the edit, which the survivor's «renamed» explains).
- RK1-L2: «unfollowed» needs an unexplained new SMD pad that could be a
  lost land (since RL1-M1, tests/test_fix_1121_m1_exposed_pad.py: one that
  keeps its centre, form or number -- the shape alone separated nothing);
  and the
  recovery of a draft, the one production path where a derived map's
  changes are the real outcome, puts their lines in its notes. An undo stays
  silent by design (the recorded state carries its own treatments).
- RK1-L3: a split's leftover part or a detached land that ends on a kept
  treatment's number is said once, by its own change, never also «joined».

Each rule has a positive and a negative case that differ for a structural
reason. The log runs over a stand-in carrying `_append_log` and an identity
`i18n`; the recovery tests use the suite's window fixture. No AI, no network,
no FreeCAD.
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
from test_exposed_pad_gui import EP, TREATMENT, _ep_index, ep  # noqa: E402,F401

#: The clause of the «left_not_smd» line that claims the treatment stays on the other parts.
STAYS = "il trattamento resta sulle altre parti"
#: The words of the «dropped» line that claim no part is left.
GONE = "nessuna delle sue parti"
#: The words of the «unfollowed» line that hint at a land moved and resized.
UNRECOGNISED = "non sono state riconosciute"


def _identity(pin):
    """Copper identity without the number, as `MainWindow._pad_identity` (place, size, shape, type, angle, hole)."""
    return (pin.x_mm, pin.y_mm, pin.pad_length_mm, pin.pad_width_mm, pin.shape, pin.pad_type, pin.rotation_deg,
            pin.drill_mm)


def _said(changes) -> list:
    """The log lines `_log_exposed_pad_changes` writes for `changes`, in Italian (the catalog's source)."""
    lines = []
    fake = types.SimpleNamespace(_append_log=lambda text, *a, **kw: lines.append(text),
                                 i18n=types.SimpleNamespace(text=lambda source: source))
    MainWindow._log_exposed_pad_changes(fake, list(changes))
    return lines


def _tht(pin, number=None):
    """`pin` turned through-hole (a 0.4 mm drill), renumbered to `number` when given."""
    return replace(pin, pad_type="thru_hole", drill_mm=0.4, number=number or pin.number)


#: A signal pad and three equal lands «9» of a split exposed pad, all treated.
PIN1 = PinSpec("1", -5.0, 0.0, 0.8, 0.3)
LANDS = [PinSpec("9", x, 0.0, 1.0, 1.0, shape="rect") for x in (-1.2, 0.0, 1.2)]
T9 = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0, 1, 2))
#: A second exposed pad «10» with its own treatment.
EP10 = PinSpec("10", 0.0, 3.0, 1.0, 1.0, shape="rect")
T10 = ExposedPadTreatment("10", paste=PasteWindows(2, 1, coverage=0.5), lands=(0,))
#: A third exposed pad «12», three lands, with its own treatment.
LANDS12 = [PinSpec("12", x, 5.0, 2.0, 2.0, shape="rect") for x in (-3.0, 0.0, 3.0)]
T12 = ExposedPadTreatment("12", paste=PasteWindows(1, 1, coverage=0.5), lands=(0, 1, 2))


def _following(old, new, treatments):
    """`exposed_pads_following` with the in-place map of an edit that kept every pad's index."""
    return exposed_pads_following(old, new, treatments, _identity, index_map=in_place_index_map(len(old)))


# ── RK1-M1: «stays on the other parts» only when nothing else follows ──────

@pytest.mark.parametrize("numbers, kind", [(("10", "11"), "split"), (("10", "10"), "merged"),
                                           (("11", "11"), "renamed"), (("9", "21"), "detached")],
                         ids=["split-and-merged", "merged", "renamed", "detached"])
def test_a_land_no_longer_smd_before_another_change_of_its_treatment_is_said_neutrally(numbers, kind):
    """The THT land is listed first; the change that follows tells what became of the other lands, so the
    first line never says the treatment «stays» on them."""
    old = [PIN1] + LANDS + [EP10]
    new = [PIN1, _tht(LANDS[0]), replace(LANDS[1], number=numbers[0]), replace(LANDS[2], number=numbers[1]), EP10]
    changes = _following(old, new, (T9, T10))[1]
    assert changes[0] == ("left_not_smd", "9", "9") and changes[1][0] == kind and changes[1][1] == "9"
    lines = _said(changes)
    assert "non è più un pad SMD e lascia il pad esposto 9" in lines[0]
    assert STAYS not in lines[0], "a later line of the same treatment would contradict it"


def test_a_land_no_longer_smd_alone_says_the_treatment_stays():
    """Negative: nothing else happens to the treatment -- «stays on the other parts» is the truth."""
    old = [PIN1] + LANDS
    new = [PIN1, _tht(LANDS[0]), LANDS[1], LANDS[2]]
    result, changes = _following(old, new, (T9,))
    assert changes == [("left_not_smd", "9", "9")] and result[0].lands == (0, 1)
    lines = _said(changes)
    assert len(lines) == 1 and STAYS in lines[0]


def test_only_the_last_of_several_lands_no_longer_smd_says_the_treatment_stays():
    """Two lands of three turn THT: a line followed by another change of the treatment is neutral, the last
    one says the treatment stays on the remaining land.

    CONTRACT CHANGED (RN1-3, review of 2026-11-22): the two lands keep the number «9», so their changes are
    EQUAL and were said by two near-identical lines; now one line says them both, as the last change of the
    treatment («stays»), with «(2 pad)» before its final full stop. Two lands that leave with DIFFERENT numbers still give a neutral
    line then the «stays» one (`test_fix_1121_n1_exposed_pad.py`,
    `test_different_changes_of_one_treatment_keep_one_line_each`)."""
    old = [PIN1] + LANDS
    new = [PIN1, _tht(LANDS[0]), _tht(LANDS[1]), LANDS[2]]
    changes = _following(old, new, (T9,))[1]
    assert changes == [("left_not_smd", "9", "9"), ("left_not_smd", "9", "9")]
    lines = _said(changes)
    assert len(lines) == 1 and STAYS in lines[0] and lines[0].endswith("(Ctrl+Z lo riporta) (2 pad).")
    different = [PIN1, _tht(replace(LANDS[0], number="12")), _tht(replace(LANDS[1], number="13")), LANDS[2]]
    lines = _said(_following(old, different, (T9,))[1])
    assert len(lines) == 2 and STAYS not in lines[0] and STAYS in lines[1]


def test_a_change_of_another_treatment_after_it_keeps_the_stays_wording():
    """Negative: the change that follows belongs to ANOTHER treatment (its own number), so nothing more happens
    to this one -- the line still says it stays."""
    lines = _said([("left_not_smd", "9", "9"), ("renamed", "10", "11")])
    assert STAYS in lines[0] and "pad esposto 10 segue il pad" in lines[1]
    # A «joined» of the same number adds a pad, it takes none of the treatment's lands: «stays» holds.
    assert STAYS in _said([("left_not_smd", "9", "9"), ("joined", "9", 5)])[0]


# ── RK1-L1: the order that lets every number be read ───────────────────────

@pytest.mark.parametrize("order", [(T9, T12), (T12, T9)], ids=["merged-first", "survivor-first"])
def test_a_merge_into_a_renamed_survivor_comes_after_the_survivors_rename(order):
    """Both treatments' lands go to «10», none carried it: «12» (more copper) survives. Its «renamed» says where
    the «pad esposto 10» of the merged line comes from, so it is listed first in either storage order."""
    old = [PIN1] + LANDS + LANDS12
    new = [PIN1] + [replace(land, number="10") for land in LANDS + LANDS12]
    result, changes = _following(old, new, order)
    assert [treatment.paste for treatment in result] == [T12.paste], "the survivor keeps its own settings"
    assert changes == [("renamed", "12", "10"), ("merged", "9", "10")]
    lines = _said(changes)
    assert "pad esposto 12 segue il pad, ora numerato 10" in lines[0] and "pad esposto 9" in lines[1]


def test_a_split_carrier_merging_into_a_renamed_survivor_follows_the_rename():
    """The reviewer's case K: the split of «9» hands its carrier «10» to the renamed «12»."""
    old = [PIN1] + LANDS + LANDS12
    new = [PIN1, replace(LANDS[0], number="10"), replace(LANDS[1], number="10"),
           replace(LANDS[2], number="11")] + [replace(land, number="10") for land in LANDS12]
    changes = _following(old, new, (T9, T12))[1]
    assert changes == [("renamed", "12", "10"), ("split", "9", ("10", "11")), ("merged", "9", "10")]
    assert len(_said(changes)) == 2, "the split and its merge stay one line"


def test_a_removed_treatment_is_said_before_its_number_is_handed_on():
    """The reviewer's case L: EP «10» turns THT (treatment removed) while «9» is renumbered «10». The removal
    names the number from BEFORE the edit, so it comes first, never after the rename that reuses it."""
    old = [PIN1] + LANDS + [EP10]
    new = [PIN1] + [replace(land, number="10") for land in LANDS] + [_tht(EP10)]
    result, changes = _following(old, new, (T9, T10))
    assert [treatment.number for treatment in result] == ["10"] and result[0].paste == T9.paste
    assert changes == [("not_smd", "10", None), ("renamed", "9", "10")]


def test_unrelated_changes_keep_the_treatment_order():
    """Negative: two treatments renamed apart, no merge and no removal -- nothing to explain first, so the
    changes stay in storage order."""
    old = [PIN1] + LANDS + LANDS12
    new = [PIN1] + [replace(land, number="20") for land in LANDS] + [replace(land, number="21") for land in LANDS12]
    assert _following(old, new, (T12, T9))[1] == [("renamed", "12", "21"), ("renamed", "9", "20")]
    assert _following(old, new, (T9, T12))[1] == [("renamed", "9", "20"), ("renamed", "12", "21")]


def test_a_merge_into_a_survivor_that_kept_its_number_needs_no_rename():
    """Negative: the survivor «10» kept its number -- the merged line alone, nothing listed before it."""
    old = [PIN1] + LANDS + [EP10]
    new = [PIN1] + [replace(land, number="10") for land in LANDS] + [EP10]
    assert _following(old, new, (T10, T9))[1] == [("merged", "9", "10")]


# ── RK1-L2: «unfollowed» only when a lost land may hide among new pads ─────

SIGNALS = [PinSpec(str(i + 1), -4.0, -1.5 + i, 0.8, 0.3) for i in range(4)]
BIG_EP = PinSpec("5", 0.0, 0.0, 2.4, 2.4, shape="rect")
T5 = ExposedPadTreatment("5", paste=PasteWindows(1, 1, coverage=0.65), lands=(0,))


def test_a_new_smd_pad_with_the_lands_shape_leaves_the_land_unfollowed():
    """The EP moved AND resized between two lists: the derived map cannot follow it, an SMD pad that keeps its
    number is unexplained -- the land may be it, so the change says «not followed», never «no part left»."""
    new = SIGNALS + [replace(BIG_EP, x_mm=0.5, pad_length_mm=2.0)]
    result, changes = exposed_pads_following(SIGNALS + [BIG_EP], new, (T5,), _identity)
    assert result is None and changes == [("unfollowed", "5", None)]
    assert UNRECOGNISED in _said(changes)[0]


# CONTRACT CHANGED (review of 2026-11-21, RL1-M1): the «another-shape» case was a roundrect pad «5» against a
# rect EP «5»; the shape separates nothing (roundrect is every pad's default) and the pad keeps the EP's
# number, so it may be the EP moved and resized («unfollowed»). The negative is now a pad that keeps none of
# the EP's centre, form and number (three changes at once).
@pytest.mark.parametrize("added", [PinSpec("6", 2.0, 1.5, 0.8, 0.3),
                                   PinSpec("5", 2.0, 1.5, 0.8, 0.8, shape="rect", pad_type="thru_hole",
                                           drill_mm=0.4)],
                         ids=["no-kind-kept", "through-hole"])
def test_a_new_pad_that_cannot_be_the_land_lets_the_treatment_be_dropped(added):
    """Negative: the EP deleted and a pad added -- keeping none of its centre, form and number (it would be the
    EP only after three changes at once) or not SMD (a treatment follows SMD lands only). No lost land can hide
    in it: «dropped»."""
    result, changes = exposed_pads_following(SIGNALS + [BIG_EP], SIGNALS + [added], (T5,), _identity)
    assert result is None and changes == [("dropped", "5", None)]
    line = _said(changes)[0]
    assert GONE in line and UNRECOGNISED not in line


def _draft_form(window, pins, exposed):
    """The recovery JSON form of the window's package with other pads and treatments."""
    state = dict(window._footprint_edit_state(), package_pins=list(pins), package_exposed_pads=exposed)
    return window._footprint_state_json(state)


def test_a_recovery_that_falls_back_on_the_open_treatments_says_what_following_did(ep):
    """The draft renumbered the EP «5» to «9» but its treatments name a pad it lacks: the open package's
    treatment follows the draft's pads through a derived map, and the notes now say how."""
    window = ep
    pins = list(window.package_geometry.pins)
    pins[_ep_index(window)] = replace(pins[_ep_index(window)], number="9")
    notes = []
    state, refusal = window._footprint_recovery_state(
        _draft_form(window, pins, (replace(TREATMENT, number="77"),)), notes)
    assert refusal == "" and [t.number for t in state["package_exposed_pads"]] == ["9"]
    assert len(notes) == 2 and "non sono validi" in notes[0]
    assert "il trattamento del pad esposto 5 segue il pad, ora numerato 9" in notes[1]


def test_a_recovery_that_cannot_follow_the_land_says_it_was_not_followed(ep):
    """The draft moved AND resized the EP: the fallback treatment cannot be followed and goes -- said, the
    truthful kind («unfollowed») reaching the user at last."""
    window = ep
    pins = list(window.package_geometry.pins)
    index = _ep_index(window)
    pins[index] = replace(pins[index], x_mm=0.25, pad_length_mm=2.5)
    notes = []
    state, refusal = window._footprint_recovery_state(
        _draft_form(window, pins, (replace(TREATMENT, number="77"),)), notes)
    assert refusal == "" and state["package_exposed_pads"] is None
    assert any(UNRECOGNISED in note for note in notes) and not any(GONE in note for note in notes)


def test_a_recovery_with_its_own_valid_treatments_adds_no_change_line(ep):
    """Negative: the draft's own treatments are valid on its pads -- they are the user's, nothing was
    followed, so no change line is added."""
    window = ep
    pins = list(window.package_geometry.pins)
    pins[_ep_index(window)] = replace(pins[_ep_index(window)], number="9")
    notes = []
    state, refusal = window._footprint_recovery_state(
        _draft_form(window, pins, (replace(TREATMENT, number="9"),)), notes)
    assert refusal == "" and [t.number for t in state["package_exposed_pads"]] == ["9"]
    assert notes == []


def test_an_undo_across_a_renumber_writes_no_exposed_pad_line(ep):
    """An undo restores the recorded treatments exactly: the derived map's changes are not said (they would
    describe a «following» that did not happen). The edit itself is said once."""
    window = ep
    window._log_lines.clear()
    window._select_footprint_pad(_ep_index(window))
    window._fp_property_committed("number", "9")
    said = [line for line in window._log_lines if "pad esposto" in str(line)]
    assert len(said) == 1 and "ora numerato 9" in str(said[0])
    window._log_lines.clear()
    window._undo_footprint_drawing()
    assert window.package_geometry.exposed_pads == (TREATMENT,)
    assert not [line for line in window._log_lines if "pad esposto" in str(line)]


# ── RK1-L3: a part left untreated is said once ─────────────────────────────

def test_a_split_leftover_on_a_kept_treatments_number_is_not_also_joined():
    """The reviewer's case I: «9» splits to 11/11/10 while «10» keeps its land. The leftover «10» is said by the
    split line; a «joined» would say it again (once even before the split)."""
    old = [PIN1] + LANDS + [EP10]
    new = [PIN1, replace(LANDS[0], number="11"), replace(LANDS[1], number="11"), replace(LANDS[2], number="10"),
           EP10]
    result, changes = _following(old, new, (T9, T10))
    assert changes == [("split", "9", ("11", "10"))]
    assert [(t.number, t.lands) for t in result] == [("11", (0, 1)), ("10", (1,))], "the leftover stays untreated"


def test_a_detached_land_on_a_kept_treatments_number_is_not_also_joined():
    """Same class, other change: one land of «9» renumbered alone to «10» -- said as detached, once."""
    old = [PIN1] + LANDS + [EP10]
    new = [PIN1, LANDS[0], LANDS[1], replace(LANDS[2], number="10"), EP10]
    assert _following(old, new, (T9, T10))[1] == [("detached", "9", "10")]


def test_a_pad_of_no_treatment_renumbered_onto_a_kept_number_is_still_joined():
    """Negative: in the same edit a signal pad that belonged to no treatment takes «10» -- no other change says
    it, so «joined» does (and the split's leftover still is not)."""
    signal = PinSpec("3", 4.0, 0.0, 0.8, 0.3)
    old = [PIN1] + LANDS + [EP10, signal]
    new = [PIN1, replace(LANDS[0], number="11"), replace(LANDS[1], number="11"), replace(LANDS[2], number="10"),
           EP10, replace(signal, number="10")]
    changes = _following(old, new, (T9, T10))[1]
    assert changes == [("split", "9", ("11", "10")), ("joined", "10", 5)]
