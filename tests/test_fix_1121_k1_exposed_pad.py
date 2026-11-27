"""@brief Fifth-round fixes of review 2026-11-21 (fixer K1) to the exposed-pad change log and ratio texts: Q4-M1, Q4-L1..L4.

- Q4-M1: a «split» names the number that now carries the treatment (the
  service's choice, first in the change), never «the most numerous group»,
  false on a tie (parts 11/12/13); a split whose carrier group then merges
  into another treatment is said in ONE line, never a «stays» line followed
  by a contradicting «merged» one.
- Q4-L1: the «split with the number kept» wording was dead (the service says
  that case as "detached"): removed.
- Q4-L2: an area ratio shown beside the 0.66 threshold is floored to two
  decimals, so a ratio in [0.655, 0.66) is never printed «0.66».
- Q4-L3: one land of several turned through-hole leaves the treatment with a
  ("left_not_smd", EP number, land number) change and a log line.
- Q4-L4: with a map derived from the two pad lists, lands that cannot be
  followed while the new list holds pads the map does not explain are said
  ("unfollowed"), never «dropped» (no part left).

Each rule has a positive and a negative case that differ for a structural
reason. The log runs over a stand-in carrying `_append_log` and an identity
`i18n`. No AI, no network, no FreeCAD.
"""
from __future__ import annotations

import types
from dataclasses import replace

import pytest

from kicadgen.core.exposed_pad import (FIT_EPS_MM, STENCIL_AREA_RATIO_MIN, ExposedPadTreatment, PasteWindows,
                                       area_ratio_text, exposed_pad_layout, window_area_ratio)
from kicadgen.core.package_geometry import PinSpec

pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import (ExposedPadDialog, exposed_pads_following,  # noqa: E402
                                                in_place_index_map, removal_index_map)
from kicadgen.gui.main_window import MainWindow  # noqa: E402

#: Words of the «dropped» text that claim the lands are gone.
GONE = "nessuna delle sue parti"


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


def _tx(text):
    """Identity translation: the Italian sources."""
    return text


#: A signal pad and three equal lands «9» of a split exposed pad, all treated.
PIN1 = PinSpec("1", -5.0, 0.0, 0.8, 0.3)
LANDS = [PinSpec("9", x, 0.0, 1.0, 1.0, shape="rect") for x in (-1.2, 0.0, 1.2)]
T9 = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0, 1, 2))
#: A second exposed pad «10» with its own treatment.
EP10 = PinSpec("10", 0.0, 3.0, 1.0, 1.0, shape="rect")
T10 = ExposedPadTreatment("10", paste=PasteWindows(2, 1, coverage=0.5), lands=(0,))


def _renumbered(numbers):
    """The three lands carrying `numbers`, after the signal pad, followed by «10»."""
    return [PIN1] + [replace(land, number=number) for land, number in zip(LANDS, numbers)] + [EP10]


# ── Q4-M1 / Q4-L1: the split names its carrier ─────────────────────────────

def test_a_tied_split_names_the_carrier_the_service_chose():
    """Three single lands on 11/12/13: no group is larger; the line names the carrier, «11», and the others."""
    old = [PIN1] + LANDS
    new = [PIN1] + [replace(land, number=n) for land, n in zip(LANDS, ("11", "12", "13"))]
    result, changes = exposed_pads_following(old, new, (T9,), _identity, index_map=in_place_index_map(4))
    assert changes == [("split", "9", ("11", "12", "13"))] and result[0].number == "11"
    lines = _said(changes)
    assert len(lines) == 1
    assert "passa alle parti numerate 11" in lines[0] and "le parti numerate 12, 13 restano" in lines[0]
    assert "più numeroso" not in lines[0] and GONE not in lines[0]


def test_a_split_whose_carrier_merges_is_said_in_one_line():
    """Lands to 10/10/11: the «10» group takes the treatment, then joins treatment «10»: ONE account."""
    old = [PIN1] + LANDS + [EP10]
    changes = exposed_pads_following(old, _renumbered(("10", "10", "11")), (T9, T10), _identity,
                                     index_map=in_place_index_map(5))[1]
    assert changes == [("split", "9", ("10", "11")), ("merged", "9", "10")]
    lines = _said(changes)
    assert len(lines) == 1, "never a «stays» line contradicted by a «merged» one"
    line = lines[0]
    assert "le parti numerate 10 passano al trattamento del pad esposto 10" in line
    assert "le parti numerate 11 restano" in line and "il trattamento del pad esposto 9 non c'è più" in line
    assert "il trattamento passa alle parti numerate" not in line


def test_a_split_alone_keeps_its_treatment_and_says_so():
    """Negative of the merged account: lands to 11/11/12 with no other treatment on 11 -- the treatment lives
    on «11», so the line never says it is gone."""
    old = [PIN1] + LANDS + [EP10]
    result, changes = exposed_pads_following(old, _renumbered(("11", "11", "12")), (T9, T10), _identity,
                                             index_map=in_place_index_map(5))
    assert changes == [("split", "9", ("11", "12"))]
    assert [treatment.number for treatment in result] == ["11", "10"]
    lines = _said(changes)
    assert len(lines) == 1 and "passa alle parti numerate 11" in lines[0] and "non c'è più" not in lines[0]


def test_a_split_followed_by_another_treatments_merge_stays_two_lines():
    """Negative of the adjacency rule: the «merged» that follows a split belongs to ANOTHER treatment, so it is
    not folded into the split's line."""
    lines = _said([("split", "9", ("11", "12")), ("merged", "7", "11")])
    assert len(lines) == 2
    assert "passa alle parti numerate 11" in lines[0] and "pad esposto 7" in lines[1]


def test_the_split_with_the_number_kept_wording_is_gone():
    """Q4-L1: lands that kept «9» are said as "detached" by the service; no «resta sulle parti» line exists."""
    old = [PIN1] + LANDS
    new = [PIN1, LANDS[0], LANDS[1], replace(LANDS[2], number="12")]
    changes = exposed_pads_following(old, new, (T9,), _identity, index_map=in_place_index_map(4))[1]
    assert changes == [("detached", "9", "12")]
    assert all("resta sulle parti" not in line for line in _said(changes))


# ── Q4-L2: ratios floored beside the threshold ──────────────────────────────

@pytest.mark.parametrize("ratio, text", [(0.6599, "0.65"), (0.655, "0.65"), (0.66 - 2 * FIT_EPS_MM, "0.65")])
def test_a_ratio_below_the_threshold_never_prints_equal_to_it(ratio, text):
    assert ratio < STENCIL_AREA_RATIO_MIN
    assert area_ratio_text(ratio) == text and f"{ratio:.2f}" == "0.66", "rounded, it would read «0.66»"


@pytest.mark.parametrize("ratio, text", [(0.66, "0.66"), (0.67, "0.67"), (0.29, "0.29"), (0.75, "0.75")])
def test_a_ratio_on_a_two_decimal_value_prints_that_value(ratio, text):
    """Negative: at or above the threshold (or exactly on two decimals) flooring changes nothing -- binary
    noise such as 0.29 * 100 = 28.999999999999996 does not drop it to 0.28."""
    assert area_ratio_text(ratio) == text


def _dialog(lands, treatment):
    """The «Pad esposto…» dialog on `lands`, with the summary laid out at once."""
    dialog = ExposedPadDialog(None, _tx, "9", lands, treatment, lambda _t: "")
    dialog.flush_pending()
    return dialog


def test_the_dialog_names_an_asked_ratio_just_below_the_threshold_floored(qapp):
    """A 0.20 x 0.33 mm asked window has ratio 0.6555: written as asked, and named «0.65», never «0.66»."""
    ratio = window_area_ratio(0.2, 0.33)
    assert 0.655 <= ratio < STENCIL_AREA_RATIO_MIN - FIT_EPS_MM
    land = PinSpec("9", 0.0, 0.0, 0.6, 0.73, shape="rect")
    treatment = ExposedPadTreatment("9", paste=PasteWindows(1, 1, window_x_mm=0.2, window_y_mm=0.33, gap_mm=0.0))
    assert exposed_pad_layout(land.shape, land.pad_length_mm, land.pad_width_mm, treatment
                              ).asked_below_ratio_windows == 1
    dialog = _dialog([land], treatment)
    try:
        text = dialog.summary.text()
        assert "rapporto d'area 0.65 contro 0.66" in text and "rapporto d'area 0.66 contro" not in text
    finally:
        dialog.deleteLater()


def test_the_dialog_says_nothing_of_an_asked_window_above_the_threshold(qapp):
    """Negative: a 0.30 x 0.33 mm window is above 0.66 -- no «below the minimum» sentence at all."""
    assert window_area_ratio(0.3, 0.33) > STENCIL_AREA_RATIO_MIN
    land = PinSpec("9", 0.0, 0.0, 0.7, 0.73, shape="rect")
    treatment = ExposedPadTreatment("9", paste=PasteWindows(1, 1, window_x_mm=0.3, window_y_mm=0.33, gap_mm=0.0))
    dialog = _dialog([land], treatment)
    try:
        assert "alla misura chiesta sono sotto" not in dialog.summary.text()
    finally:
        dialog.deleteLater()


def test_the_unprintable_sentence_floors_the_asked_floor(qapp):
    """The «reduced below the asked size» sentence keys and prints its floor floored too (same rule, other site);
    a floor AT the threshold (negative) goes to the standard IPC sentence instead."""
    land = PinSpec("9", 0.0, 0.0, 2.0, 2.0, shape="rect")
    dialog = _dialog([land], ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65)))
    try:
        below = types.SimpleNamespace(unprintable_windows=2, ratio_floor=0.6578)
        at = types.SimpleNamespace(unprintable_windows=3, ratio_floor=STENCIL_AREA_RATIO_MIN)
        sentences = dialog._unprintable_sentences([below, at])
        assert len(sentences) == 2
        assert sentences[0].startswith("3 finestre ridotte sotto il minimo stampabile")
        assert "rapporto d'area di 0.65, sotto 0.66" in sentences[1]
    finally:
        dialog.deleteLater()


# ── Q4-L3: one land no longer SMD ───────────────────────────────────────────

def test_one_land_turned_through_hole_leaves_the_treatment_and_is_said():
    old = [PIN1] + LANDS
    new = [PIN1, replace(LANDS[0], pad_type="thru_hole", drill_mm=0.5), LANDS[1], LANDS[2]]
    result, changes = exposed_pads_following(old, new, (T9,), _identity, index_map=in_place_index_map(4))
    assert changes == [("left_not_smd", "9", "9")]
    assert result[0].number == "9" and result[0].lands == (0, 1), "the two SMD lands keep it"
    lines = _said(changes)
    assert len(lines) == 1 and "non è più un pad SMD e lascia il pad esposto 9" in lines[0]
    assert GONE not in lines[0] and "rimosso" not in lines[0]


def test_every_land_turned_through_hole_is_not_smd_without_per_land_lines():
    """Negative: no SMD land is left, so the treatment goes ("not_smd"); no land «leaves» a treatment that
    no longer exists."""
    old = [PIN1] + LANDS
    new = [PIN1] + [replace(land, pad_type="thru_hole", drill_mm=0.5) for land in LANDS]
    result, changes = exposed_pads_following(old, new, (T9,), _identity, index_map=in_place_index_map(4))
    assert result is None and changes == [("not_smd", "9", None)]


def test_a_land_turned_through_hole_before_a_split_keeps_the_split_next_to_its_merge():
    """The per-land change comes first, so the split and its merge stay one account in the log."""
    old = [PIN1] + LANDS + [EP10]
    new = [PIN1, replace(LANDS[0], number="10"), replace(LANDS[1], number="10"),
           replace(LANDS[2], number="11", pad_type="thru_hole", drill_mm=0.5), EP10]
    lands_split = [PIN1, replace(LANDS[0], number="10"), replace(LANDS[1], number="11"),
                   replace(LANDS[2], number="12", pad_type="thru_hole", drill_mm=0.5), EP10]
    changes = exposed_pads_following(old, new, (T9, T10), _identity, index_map=in_place_index_map(5))[1]
    assert changes == [("left_not_smd", "9", "11"), ("merged", "9", "10")]
    changes = exposed_pads_following(old, lands_split, (T9, T10), _identity, index_map=in_place_index_map(5))[1]
    assert changes == [("left_not_smd", "9", "12"), ("split", "9", ("10", "11")), ("merged", "9", "10")]
    assert len(_said(changes)) == 2


# ── Q4-L4: lands a derived map cannot follow ────────────────────────────────

#: Four signal pads and the two halves «9» of a split exposed pad, both treated.
SIGNALS = [PinSpec(str(i + 1), -3.0, -1.5 + i, 0.8, 0.3) for i in range(4)]
HALVES = [PinSpec("9", x, 0.0, 1.0, 2.0, shape="rect") for x in (-0.6, 0.6)]
T_HALVES = ExposedPadTreatment("9", paste=PasteWindows(1, 1, coverage=0.65), lands=(0, 1))


def test_halves_dragged_and_resized_are_said_unfollowed_never_dropped():
    """Recovery fallback: one half moved, the other moved AND resized, between the two lists. The derived map
    follows one kind of change only, so it cannot follow them -- but they exist: never «dropped»."""
    old = SIGNALS + HALVES
    new = SIGNALS + [replace(HALVES[0], x_mm=-0.1), replace(HALVES[1], x_mm=1.1, pad_width_mm=1.8)]
    result, changes = exposed_pads_following(old, new, (T_HALVES,), _identity)
    assert result is None and changes == [("unfollowed", "9", None)]
    lines = _said(changes)
    assert len(lines) == 1 and "non sono state riconosciute" in lines[0] and "Pad esposto…" in lines[0]
    assert GONE not in lines[0]


def test_halves_deleted_with_every_new_pad_explained_are_dropped():
    """Negative: the halves are deleted and nothing is added -- every new pad is an old one, so no land can
    hide among them: «dropped» is the truth."""
    result, changes = exposed_pads_following(SIGNALS + HALVES, list(SIGNALS), (T_HALVES,), _identity)
    assert result is None and changes == [("dropped", "9", None)]


def test_an_explicit_map_says_dropped_even_with_new_pads():
    """Negative: with the edit's own map an unmapped new pad IS new (not a land changed twice): «dropped»."""
    old = SIGNALS + HALVES
    new = list(SIGNALS) + [PinSpec("9", 0.0, 3.0, 0.8, 0.3)]
    result, changes = exposed_pads_following(old, new, (T_HALVES,), _identity,
                                             index_map=removal_index_map(len(old), [4, 5]))
    assert result is None and changes == [("dropped", "9", None)]
