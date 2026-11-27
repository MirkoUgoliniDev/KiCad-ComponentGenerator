"""@brief Fixes of review 2026-11-22 (fixer N1) to the order and wording of the exposed-pad changes after a pad edit.

- Finding 1: a cycle of moves that closes through a MERGED treatment (9->12
  merged, 11->12, 12->9) was said «exchanged» -- false, 11 and 12 did not
  exchange numbers -- and the «merged» line after it named «9» in its old
  meaning. Now a cycle is «exchanged» only when its old and new numbers are
  the same set, «moved» otherwise, and a merged member is said after that
  line with the old numbers marked «prima» («moved_merged»).
- Finding 2: inside a cycle, a member's «split» and «left_not_smd» named its
  old number right after the line that gave that number out. Now they follow
  as «moved_split» and «moved_left_not_smd», which mark the old number.
- The general order rule: a number given to a detached land, a split part or
  a land no longer SMD is a dependency like a renamed treatment's: the line
  naming the number's old meaning comes first.
- Review RN1 of those fixes: a line of moves lists only the treatments that
  survive (a merged one is gone, its «moved_merged» says where its parts
  went; RN1-1); the property check samples per-land renumberings, so it
  catches a merged treatment said before its moved survivor (RN1-2); equal
  consecutive changes or lines are said once with «(N pad)», equal changes of
  one treatment made adjacent (RN1-3).

Each rule has a positive and a negative case that differ for a structural
reason (the cycle's old and new numbers the same set or not, a cycle present
or not, a land given a treatment's old number or a free one), plus a seeded
property check of the order rule over many renumberings. No Qt window, no
AI, no network.
"""
from __future__ import annotations

import random
import re
import types
from dataclasses import replace

import pytest

from kicadgen.core.exposed_pad import ExposedPadTreatment, PasteWindows
from kicadgen.core.package_geometry import PackageGeometry, PinSpec

pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import exposed_pads_following, in_place_index_map  # noqa: E402
from kicadgen.gui.main_window import MainWindow  # noqa: E402

#: A signal pad, never part of a treatment.
PIN1 = PinSpec("1", -8.0, 0.0, 1.0, 0.8)
#: A second signal pad: two signal pads renumbered onto one kept EP number give two «joined» changes.
PIN2 = PinSpec("2", -8.0, 2.0, 1.0, 0.8)


def _land(number: str, x: float, y: float) -> PinSpec:
    """One rectangular SMD land of an exposed pad, 2 x 2 mm, at (x, y)."""
    return PinSpec(number, x, y, 2.0, 2.0, shape="rect")


def _treatment(number: str, lands: int, coverage: float = 0.5) -> ExposedPadTreatment:
    """A treatment on the first `lands` SMD lands of `number` (coverage tells treatments apart)."""
    return ExposedPadTreatment(number, paste=PasteWindows(1, 1, coverage=coverage), lands=tuple(range(lands)))


def _tht(pin: PinSpec) -> PinSpec:
    """The same pad turned through-hole (no longer SMD)."""
    return replace(pin, pad_type="thru_hole", drill_mm=0.3)


def _following(old, new, treatments):
    """`exposed_pads_following` with the in-place map of an edit that kept every pad's index, checked valid."""
    result, changes = exposed_pads_following(old, new, tuple(treatments), MainWindow._pad_identity,
                                             index_map=in_place_index_map(len(old)))
    PackageGeometry(pins=list(new), exposed_pads=result).validate()
    return result, changes


def _said(changes) -> list:
    """The Italian lines `MainWindow._exposed_pad_change_lines` composes for `changes`."""
    return MainWindow._exposed_pad_change_lines(types.SimpleNamespace(text=lambda source: source), list(changes))


# ── Finding 1: a cycle through a merge is not an exchange ────────────────────

#: EP 9 (one land), EP 11 (two lands), EP 12 (one land): the reviewer's case.
OLD_9_11_12 = [PIN1, _land("9", 0.0, 0.0), _land("11", 0.0, 4.0), _land("11", 6.0, 4.0), _land("12", 0.0, 8.0)]
TREATMENTS_9_11_12 = (_treatment("9", 1, 0.3), _treatment("11", 2, 0.4), _treatment("12", 1, 0.45))


def _renumbered_9_11_12(nine: str, eleven: str, twelve: str) -> list:
    """`OLD_9_11_12` with the lands of 9, 11 and 12 renumbered to the three numbers given."""
    return [PIN1, replace(OLD_9_11_12[1], number=nine), replace(OLD_9_11_12[2], number=eleven),
            replace(OLD_9_11_12[3], number=eleven), replace(OLD_9_11_12[4], number=twelve)]


def test_a_cycle_closing_through_a_merge_is_said_as_moves_not_as_an_exchange():
    """9->12, 11->12, 12->9: 9 merges into 11 (more lands) on 12, and 12 takes 9 -- a cycle whose numbers are not
    only permuted: one «moved» line with the moves of the treatments that survive, then the merge with the old
    numbers marked.

    CONTRACT CHANGED (RN1-1, review of 2026-11-22): the «moved» line listed «9 → 12» too, saying that the
    treatment of 9 follows its pads, while the next line says it no longer exists; the merged member's move is
    now said only by its «moved_merged» line."""
    result, changes = _following(OLD_9_11_12, _renumbered_9_11_12("12", "12", "9"), TREATMENTS_9_11_12)
    assert sorted((t.number, t.paste.coverage, t.lands) for t in result) == [("12", 0.4, (0, 1, 2)),
                                                                            ("9", 0.45, (0,))]
    assert changes == [("moved", ("11", "12"), ("12", "9")), ("moved_merged", "9", ("12", "11"))]
    lines = _said(changes)
    assert len(lines) == 2
    assert "scambiati" not in lines[0] and "(11 → 12, 12 → 9:" in lines[0]
    assert "9 → 12" not in lines[0]
    assert "prima erano del pad esposto 9 e ora sono numerate 12" in lines[1]
    assert "prima era del pad esposto 11, ora numerato 12" in lines[1]
    assert all("{" not in line for line in lines)


def test_a_cycle_permuting_its_numbers_stays_an_exchange():
    """Negative: 9<->12 with 11 kept -- the old and new numbers are the same set {9, 12}: «exchanged»."""
    _result, changes = _following(OLD_9_11_12, _renumbered_9_11_12("12", "11", "9"), TREATMENTS_9_11_12)
    assert changes == [("exchanged", ("9", "12"), ("12", "9"))]
    assert "si sono scambiati i numeri" in _said(changes)[0]


# ── RN1-1: a line of moves lists only the treatments that survive ────────────

def test_a_cycle_whose_members_all_survive_lists_every_move():
    """Negative of RN1-1: 9->12 while the three lands of 12 become 13, 13 and 9 -- a cycle (the split part takes
    «9») with no merge: both treatments survive, so the «moved» line lists both moves."""
    old = [PIN1, _land("9", 0.0, 0.0), _land("12", 0.0, 4.0), _land("12", 6.0, 4.0), _land("12", 12.0, 4.0)]
    new = [PIN1, replace(old[1], number="12"), replace(old[2], number="13"), replace(old[3], number="13"),
           replace(old[4], number="9")]
    _result, changes = _following(old, new, (_treatment("9", 1, 0.3), _treatment("12", 3, 0.4)))
    assert changes == [("moved", ("9", "12"), ("12", "13")), ("moved_split", "12", ("13", "9"))]
    assert "(9 → 12, 12 → 13:" in _said(changes)[0]


def test_a_cycle_closed_only_by_merged_members_says_no_line_of_moves():
    """RN1-1, the extreme: 9 splits into 12 (carrier, merged into the kept 12) and 10, while 10 splits into 13
    (merged into the kept 13) and 9 -- each gives the other's old number to a leftover part, and neither
    survives. No member follows its pads, so no «moved» line: only the members' changes, old numbers marked."""
    old = [PIN1, _land("9", 0.0, 0.0), _land("9", 6.0, 0.0), _land("10", 0.0, 4.0), _land("10", 6.0, 4.0),
           _land("12", 0.0, 8.0), _land("13", 0.0, 12.0)]
    new = [PIN1, replace(old[1], number="12"), replace(old[2], number="10"), replace(old[3], number="13"),
           replace(old[4], number="9"), old[5], old[6]]
    treatments = (_treatment("9", 2, 0.3), _treatment("10", 2, 0.35), _treatment("12", 1, 0.4),
                  _treatment("13", 1, 0.45))
    result, changes = _following(old, new, treatments)
    assert sorted(t.number for t in result) == ["12", "13"]
    assert changes == [("moved_split", "9", ("12", "10")), ("moved_merged", "9", ("12", "12")),
                       ("moved_split", "10", ("13", "9")), ("moved_merged", "10", ("13", "13"))]
    assert not any("seguono i loro pad" in line for line in _said(changes))


# ── Finding 2: a member's other changes never name its old number unmarked ───

#: EP 9 (one land) and EP 12 (two lands).
OLD_9_12 = [PIN1, _land("9", 0.0, 0.0), _land("12", 0.0, 4.0), _land("12", 6.0, 4.0)]
TREATMENTS_9_12 = (_treatment("9", 1, 0.3), _treatment("12", 2, 0.4))


def test_a_split_member_of_an_exchange_is_said_after_it_with_its_old_number_marked():
    """9->12 while the lands of 12 become 9 and 11 (the treatment goes with 9): the exchange line gives «12» and
    «9» out, so the split's leftover part is said after it as «moved_split», «12» marked as the old number."""
    new = [PIN1, replace(OLD_9_12[1], number="12"), replace(OLD_9_12[2], number="9"),
           replace(OLD_9_12[3], number="11")]
    _result, changes = _following(OLD_9_12, new, TREATMENTS_9_12)
    assert changes == [("exchanged", ("9", "12"), ("12", "9")), ("moved_split", "12", ("9", "11"))]
    lines = _said(changes)
    assert "le parti ora numerate 11, che prima erano del pad esposto 12" in lines[1]
    assert not any(kind == "split" for kind, _a, _b in changes)


def test_a_split_outside_any_cycle_keeps_its_plain_wording():
    """Negative: 9->13 instead of 12 -- no cycle. The split names the old «12» unmarked; the rename naming the
    old «9» comes first, because the split gives «9» to a land."""
    new = [PIN1, replace(OLD_9_12[1], number="13"), replace(OLD_9_12[2], number="9"),
           replace(OLD_9_12[3], number="11")]
    _result, changes = _following(OLD_9_12, new, TREATMENTS_9_12)
    assert changes == [("renamed", "9", "13"), ("split", "12", ("9", "11"))]


def test_a_land_no_longer_smd_in_an_exchange_is_said_after_it_marked():
    """9<->12 where one land of 12 is renumbered 9 AND turned through-hole: «moved_left_not_smd» after the
    exchange, never a «left_not_smd» naming the old «12» after the line that gave «12» to the former 9."""
    new = [PIN1, replace(OLD_9_12[1], number="12"), replace(OLD_9_12[2], number="9"),
           _tht(replace(OLD_9_12[3], number="9"))]
    _result, changes = _following(OLD_9_12, new, TREATMENTS_9_12)
    assert changes == [("exchanged", ("9", "12"), ("12", "9")), ("moved_left_not_smd", "12", "9")]
    assert "il pad ora numerato 9, che prima era del pad esposto 12, non è più un pad SMD" in _said(changes)[1]


def test_a_land_no_longer_smd_outside_any_cycle_keeps_its_plain_wording():
    """Negative: 9->13 -- no cycle: «left_not_smd» and «renamed» of 12, after the rename that frees «9»."""
    new = [PIN1, replace(OLD_9_12[1], number="13"), replace(OLD_9_12[2], number="9"),
           _tht(replace(OLD_9_12[3], number="9"))]
    _result, changes = _following(OLD_9_12, new, TREATMENTS_9_12)
    assert changes == [("renamed", "9", "13"), ("left_not_smd", "12", "9"), ("renamed", "12", "9")]


# ── The general rule: numbers given to lands are dependencies too ────────────

#: EP 10 (two lands) and EP 11 (one land), stored in this order.
OLD_10_11 = [PIN1, _land("10", 0.0, 0.0), _land("10", 6.0, 0.0), _land("11", 0.0, 4.0)]
TREATMENTS_10_11 = (_treatment("10", 2, 0.3), _treatment("11", 1, 0.4))


def test_a_land_detached_onto_a_moved_treatments_old_number_is_said_after_that_move():
    """A land of the kept 10 renumbered 11 while 11 moves to 13: «the pad now numbered 11» is the new meaning of
    «11», so the rename naming the old «11» comes first, although 10 is stored first."""
    new = [PIN1, OLD_10_11[1], replace(OLD_10_11[2], number="11"), replace(OLD_10_11[3], number="13")]
    _result, changes = _following(OLD_10_11, new, TREATMENTS_10_11)
    assert changes == [("renamed", "11", "13"), ("detached", "10", "11")]


def test_a_land_detached_onto_a_free_number_keeps_the_storage_order():
    """Negative: the same land renumbered 14, a number no treatment carried -- no dependency, storage order."""
    new = [PIN1, OLD_10_11[1], replace(OLD_10_11[2], number="14"), replace(OLD_10_11[3], number="13")]
    _result, changes = _following(OLD_10_11, new, TREATMENTS_10_11)
    assert changes == [("detached", "10", "14"), ("renamed", "11", "13")]


#: EP 9 (one land) and EP 10 (two lands), stored 9 first.
OLD_9_10 = [PIN1, _land("9", 0.0, 0.0), _land("10", 0.0, 4.0), _land("10", 6.0, 4.0)]
TREATMENTS_9_10 = (_treatment("9", 1, 0.3), _treatment("10", 2, 0.4))


def test_a_kept_survivor_is_said_before_the_treatment_merged_into_it():
    """9 merges into the kept 10 while a land of 10 is detached to the free 14: no dependency between them,
    so the survivor's account comes first (as for a survivor that moved), whatever the storage order."""
    new = [PIN1, replace(OLD_9_10[1], number="10"), OLD_9_10[2], replace(OLD_9_10[3], number="14")]
    _result, changes = _following(OLD_9_10, new, TREATMENTS_9_10)
    assert changes == [("detached", "10", "14"), ("merged", "9", "10")]


def test_a_kept_survivor_whose_land_took_the_merged_number_waits_for_the_merge():
    """Negative: the land of 10 is detached to «9» instead -- its line names «9» in the new meaning, so the
    merge naming the old «9» must come first: the preference yields to the order rule (no cycle formed)."""
    new = [PIN1, replace(OLD_9_10[1], number="10"), OLD_9_10[2], replace(OLD_9_10[3], number="9")]
    _result, changes = _following(OLD_9_10, new, TREATMENTS_9_10)
    assert changes == [("merged", "9", "10"), ("detached", "10", "9")]


# ── RN1-3: equal changes said once ──────────────────────────────────────────

#: EP 12 with three lands.
OLD_12x3 = [PIN1, _land("12", 0.0, 4.0), _land("12", 6.0, 4.0), _land("12", 12.0, 4.0)]

#: The count a merged line carries (Italian source «({count} pad)»), before its final full stop.
PAD_COUNT = re.compile(r" \((\d+) pad\)\.?$")


def _pad_count(line: str) -> int:
    """How many equal one-pad changes `line` stands for: its «(N pad)» count, else 1."""
    match = PAD_COUNT.search(line)
    return int(match.group(1)) if match else 1


def test_equal_changes_of_one_treatment_are_said_by_one_line_with_their_count():
    """Two lands of 12 turned through-hole in place: two equal «left_not_smd» changes (one per land), said by
    ONE line -- the last change of its treatment, so «resta sulle altre parti» -- with «(2 pad)» before its
    final full stop (it reads as part of the sentence, not as a line logged twice)."""
    new = [PIN1, OLD_12x3[1], _tht(OLD_12x3[2]), _tht(OLD_12x3[3])]
    _result, changes = _following(OLD_12x3, new, (_treatment("12", 3, 0.4),))
    assert changes == [("left_not_smd", "12", "12")] * 2
    lines = _said(changes)
    assert len(lines) == 1
    assert "il trattamento resta sulle altre parti" in lines[0]
    assert lines[0].endswith("(Ctrl+Z lo riporta) (2 pad).")


def test_different_changes_of_one_treatment_keep_one_line_each():
    """Negative: the two lands turned through-hole AND renumbered 9 and 13 -- the changes differ (another number
    each), so two lines, neither with a count; only the last says the treatment stays."""
    new = [PIN1, OLD_12x3[1], _tht(replace(OLD_12x3[2], number="9")), _tht(replace(OLD_12x3[3], number="13"))]
    _result, changes = _following(OLD_12x3, new, (_treatment("12", 3, 0.4),))
    assert changes == [("left_not_smd", "12", "9"), ("left_not_smd", "12", "13")]
    lines = _said(changes)
    assert len(lines) == 2 and not any(" pad)" in line for line in lines)
    assert "resta sulle altre parti" not in lines[0] and "resta sulle altre parti" in lines[1]


#: EP 10 with four lands in one row.
OLD_10x4 = [PIN1] + [_land("10", 6.0 * column, 0.0) for column in range(4)]


def test_lands_detached_onto_one_number_are_adjacent_whatever_their_pin_order():
    """Lands of the kept 10 detached to 14, 15, 14 in pin order: the equal changes are made adjacent (in the
    order the first was met), so the log says «14» once with «(2 pad)», then «15»."""
    new = [PIN1, OLD_10x4[1], replace(OLD_10x4[2], number="14"), replace(OLD_10x4[3], number="15"),
           replace(OLD_10x4[4], number="14")]
    _result, changes = _following(OLD_10x4, new, (_treatment("10", 4, 0.4),))
    assert changes == [("detached", "10", "14"), ("detached", "10", "14"), ("detached", "10", "15")]
    lines = _said(changes)
    assert len(lines) == 2
    assert "numerato 14" in lines[0] and _pad_count(lines[0]) == 2
    assert "numerato 15" in lines[1] and _pad_count(lines[1]) == 1


def test_lands_detached_onto_different_numbers_keep_one_line_each():
    """Negative: detached to 14, 15, 16 -- no two changes are equal, so three lines in pin order, no count."""
    new = [PIN1, OLD_10x4[1], replace(OLD_10x4[2], number="14"), replace(OLD_10x4[3], number="15"),
           replace(OLD_10x4[4], number="16")]
    _result, changes = _following(OLD_10x4, new, (_treatment("10", 4, 0.4),))
    assert changes == [("detached", "10", "14"), ("detached", "10", "15"), ("detached", "10", "16")]
    assert [_pad_count(line) for line in _said(changes)] == [1, 1, 1]


def test_lands_no_longer_smd_onto_one_number_are_adjacent_whatever_their_pin_order():
    """Three lands of 10 turned through-hole AND renumbered 14, 15, 14 in pin order (the first land stays SMD
    10): the two equal «left_not_smd» changes are made adjacent, one neutral line for the two «14» with
    «(2 pad)» (another change of the treatment follows), then the «15» line, the last, saying it stays."""
    new = [PIN1, OLD_10x4[1], _tht(replace(OLD_10x4[2], number="14")), _tht(replace(OLD_10x4[3], number="15")),
           _tht(replace(OLD_10x4[4], number="14"))]
    _result, changes = _following(OLD_10x4, new, (_treatment("10", 4, 0.4),))
    assert changes == [("left_not_smd", "10", "14"), ("left_not_smd", "10", "14"), ("left_not_smd", "10", "15")]
    lines = _said(changes)
    assert len(lines) == 2
    assert "numerato 14" in lines[0] and _pad_count(lines[0]) == 2 and "resta sulle altre parti" not in lines[0]
    assert "numerato 15" in lines[1] and _pad_count(lines[1]) == 1 and "resta sulle altre parti" in lines[1]


def test_lands_no_longer_smd_onto_different_numbers_keep_one_line_each():
    """Negative: renumbered 14, 15, 16 -- three lines in pin order, no count, only the last saying it stays."""
    new = [PIN1, OLD_10x4[1], _tht(replace(OLD_10x4[2], number="14")), _tht(replace(OLD_10x4[3], number="15")),
           _tht(replace(OLD_10x4[4], number="16"))]
    _result, changes = _following(OLD_10x4, new, (_treatment("10", 4, 0.4),))
    assert changes == [("left_not_smd", "10", "14"), ("left_not_smd", "10", "15"), ("left_not_smd", "10", "16")]
    lines = _said(changes)
    assert [_pad_count(line) for line in lines] == [1, 1, 1]
    assert ["resta sulle altre parti" in line for line in lines] == [False, False, True]


def test_equal_changes_of_a_cycle_member_are_said_once():
    """The reviewer's case: 9<->12 where two lands of 12 become 9 AND turn through-hole -- two equal
    «moved_left_not_smd» changes after the exchange, said by one line with «(2 pad)»; a single such land (the
    negative) gives the same line without a count."""
    old = OLD_9_12 + [_land("12", 12.0, 4.0)]
    two = [PIN1, replace(old[1], number="12"), replace(old[2], number="9"), _tht(replace(old[3], number="9")),
           _tht(replace(old[4], number="9"))]
    _result, changes = _following(old, two, (_treatment("9", 1, 0.3), _treatment("12", 3, 0.4)))
    assert changes == [("exchanged", ("9", "12"), ("12", "9"))] + [("moved_left_not_smd", "12", "9")] * 2
    lines = _said(changes)
    assert len(lines) == 2 and _pad_count(lines[1]) == 2
    one = two[:3] + [_tht(replace(old[3], number="9")), replace(old[4], number="9")]
    _result, changes = _following(old, one, (_treatment("9", 1, 0.3), _treatment("12", 3, 0.4)))
    assert changes == [("exchanged", ("9", "12"), ("12", "9")), ("moved_left_not_smd", "12", "9")]
    assert [_pad_count(line) for line in _said(changes)] == [1, 1]


def test_the_merge_of_equal_changes_does_not_depend_on_the_kind():
    """The rule is on equality, not on a kind name: a kind the window does not know, twice in a row, gives its
    neutral line once with «(2 pad)»; the same two changes with another change between them are not consecutive
    and keep a line each (the negative)."""
    unknown = ("a_kind_added_later", "9", None)
    assert [_pad_count(line) for line in _said([unknown, unknown])] == [2]
    assert [_pad_count(line) for line in _said([unknown, ("dropped", "10", None), unknown])] == [1, 1, 1]


def test_joined_pads_of_one_number_are_said_by_one_line():
    """The text-level merge: two «joined» changes differ only in the pad index, which their line does not show,
    so their two equal lines become one with «(2 pad)»; joined pads of two numbers (the negative) give two lines.
    """
    assert [_pad_count(line) for line in _said([("joined", "9", 3), ("joined", "9", 5)])] == [2]
    assert [_pad_count(line) for line in _said([("joined", "9", 3), ("joined", "10", 5)])] == [1, 1]


# ── Seeded property check of the order rule ─────────────────────────────────

#: The numbers the property check renumbers among.
NUMBERS = ("9", "10", "11", "12", "13")


def _meaning_problems(treatments, result, changes) -> list:
    """The breaches of the order rule in `changes`: a number named in a meaning a reader cannot give it there.

    A number whose treatment does not carry it after the edit changes
    meaning; a reader takes it in its meaning before the edit until a line
    gives it out. Breaches: an unmarked old use after a line gave it out; an
    unmarked new use (a merge's survivor, a joined pad) before any line gave
    it out; an «exchanged» that is not a permutation, a «moved» that is; a
    move said as followed by its treatment («renamed», a pair of «exchanged»
    or «moved») whose treatment does not carry the new number after the edit
    (RN1-1: a merged treatment is gone, it follows nothing).
    """
    after = {treatment.paste.coverage: treatment.number for treatment in (result or ())}
    before = {treatment.number: treatment.paste.coverage for treatment in treatments}
    changed = {t.number for t in treatments if after.get(t.paste.coverage) != t.number}
    given, problems = set(), []
    for kind, first, second in changes:
        if kind in ("exchanged", "moved", "renamed"):
            pairs = zip(first, second) if kind != "renamed" else [(first, second)]
            problems.extend(("said as following but gone", kind, a, b) for a, b in pairs
                            if after.get(before.get(a)) != b)
        old_uses, new_uses, gives = set(), set(), set()
        if kind in ("renamed", "split", "merged", "left_not_smd", "not_smd", "dropped", "unfollowed", "detached"):
            old_uses.add(first)
        if kind == "merged":
            new_uses.add(second)
        elif kind == "joined":
            new_uses.add(first)
        elif kind == "moved_merged":
            new_uses.add(second[0])
        if kind in ("renamed", "merged", "detached", "moved_left_not_smd") or (kind == "left_not_smd"
                                                                              and second != first):
            gives.add(second)
        elif kind == "split":
            gives.update(second)
        elif kind == "moved_split":
            gives.update(second[1:])
        elif kind in ("exchanged", "moved"):
            gives.update(second)
            permutation = set(first) == set(second) and len(set(second)) == len(second)
            if permutation != (kind == "exchanged"):
                problems.append(("not the right cycle kind", kind, first, second))
        problems.extend(("old after given", kind, number) for number in old_uses if number in changed
                        and number in given)
        problems.extend(("new before given", kind, number) for number in new_uses if number in changed
                        and number not in given)
        given.update(gives)
    return problems


def _changes_said(lines) -> int:
    """How many changes `lines` account for: each line's «(N pad)» count, plus one for every «split» line that
    also says the «merged» of the same treatment (one line for two changes)."""
    combined = sum(1 for line in lines if "ora hanno numeri diversi" in line and "non c'è più" in line)
    return sum(_pad_count(line) for line in lines) + combined


def test_no_renumbering_names_a_number_in_a_meaning_a_reader_cannot_give_it():
    """Seeded renumberings of 2-4 treatments of 1-4 lands each (whole-number permutations, then each land
    renumbered on its own with probability 0.3, lands turned through-hole, two signal pads onto EP numbers): none
    breaks the order rule, none says a gone treatment follows its pads, and the lines account for every change
    exactly once (the counts of merged lines plus the split+merged pairs said as one line: a change lost or
    counted twice by the merge of equal lines fails it). Each case runs with the edit's own index map AND with
    the map derived from the two lists (`index_map=None`, as the recovery of a draft does), whose «unfollowed»
    and lost lands the edit's map never produces.
    The check has teeth: the reviewer's cycle-through-merge case breaks it under the former kinds.

    RN1-2 (review of 2026-11-22): with at most two single lands renumbered and 400 cases, the sample never held
    a merged treatment whose survivor moved AND took the merged treatment's old number on a land, so the mutant
    «a merged treatment need not wait for its moved survivor» passed; a per-land renumbering makes splits and
    merges onto moved survivors common, and 2000 cases reach that shape many times over (one case costs well
    under a millisecond)."""
    rng = random.Random(20261122)
    kinds_seen: set = set()
    signals = 2
    for _case in range(2000):
        pins, treatments = [PIN1, PIN2], []
        for row, number in enumerate(rng.sample(NUMBERS[:4], rng.randint(2, 4))):
            count = rng.randint(1, 4)
            pins.extend(PinSpec(number, column * 6.0, row * 4.0, 1.0 + row, 1.0, shape="rect")
                        for column in range(count))
            treatments.append(_treatment(number, count, 0.3 + 0.05 * row))
        permutation = dict(zip(NUMBERS, rng.sample(NUMBERS, len(NUMBERS))))
        new = [pin if index < signals else replace(pin, number=permutation[pin.number])
               for index, pin in enumerate(pins)]
        for index in range(signals, len(new)):
            if rng.random() < 0.3:
                new[index] = replace(new[index], number=rng.choice(NUMBERS))
        if rng.random() < 0.3:
            index = rng.randrange(signals, len(new))
            new[index] = _tht(new[index])
        for index in range(signals):
            if rng.random() < 0.2:
                new[index] = replace(new[index], number=rng.choice(NUMBERS))
        rng.shuffle(treatments)
        derived = exposed_pads_following(pins, new, tuple(treatments), MainWindow._pad_identity, index_map=None)
        PackageGeometry(pins=list(new), exposed_pads=derived[0]).validate()
        for result, changes in (_following(pins, new, treatments), derived):
            assert _meaning_problems(treatments, result, changes) == [], (treatments, changes)
            lines = _said(changes)
            assert _changes_said(lines) == len(changes), (changes, lines)
            kinds_seen.update(kind for kind, _a, _b in changes)
    # The sample reaches the kinds this fix is about.
    assert {"exchanged", "moved", "moved_merged", "moved_split", "moved_left_not_smd"} <= kinds_seen
    # Teeth: the former output of the reviewer's case breaks the rule.
    former = [("exchanged", ("11", "12"), ("12", "9")), ("merged", "9", "12")]
    result, _changes = _following(OLD_9_11_12, _renumbered_9_11_12("12", "12", "9"), TREATMENTS_9_11_12)
    assert _meaning_problems(TREATMENTS_9_11_12, result, former)
    # Teeth of RN1-1: the output before it listed the merged 9 as following its pads.
    listed = [("moved", ("9", "11", "12"), ("12", "12", "9")), ("moved_merged", "9", ("12", "11"))]
    assert _meaning_problems(TREATMENTS_9_11_12, result, listed) == [("said as following but gone", "moved",
                                                                       "9", "12")]
