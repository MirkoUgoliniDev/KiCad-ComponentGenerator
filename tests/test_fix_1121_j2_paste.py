"""@brief Fourth-round fixes of review 2026-11-21 to the paste windows of an exposed pad: P3-L1, P3-L2.

- P3-L1: when the first 0.01 mm reduction step that fits falls below the
  printable floor, the window of EXACTLY the floor ratio (the cell's
  proportions with a coverage, the typed ones with an explicit size; sides
  on KiCad's 1 nm) is tried and kept when it fits, so the windows kept never
  decrease as the land grows -- outside the asked-below-minimum regime of
  R2-L2, whose discontinuity is inherent to «the asked size is the floor».
- P3-L2: each layout stores the asked window's area ratio and the floor its
  reductions kept; the dialog names them per land (one sentence per value)
  instead of always «0.66» and the first land's asked ratio.

Each rule has a positive and a negative case that differ for a structural
reason. No AI, no network.
"""
from __future__ import annotations

import pytest

from kicadgen.core.exposed_pad import (FIT_EPS_MM, STENCIL_AREA_RATIO_MIN, ExposedPadTreatment, PasteWindows,
                                       ThermalVias, area_ratio_text, exposed_pad_layout, window_area_ratio)
from kicadgen.core.package_geometry import ROUNDRECT_RRATIO, PinSpec


def _tx(text):
    """Identity translation: the Italian sources."""
    return text


def _on_nm(value: float) -> bool:
    """Whether a size, mm, lies on KiCad's 1 nm grid."""
    return abs(value * 1e6 - round(value * 1e6)) < 1e-6


def _on_grid(value: float) -> bool:
    """Whether a size, mm, lies on the 0.01 mm grid of the window sizes."""
    return abs(value * 100 - round(value * 100)) < 1e-6


# ── P3-L1 ───────────────────────────────────────────────────────────────────

#: The reviewer's case (one.py): 5 x 5 windows at 50 % on a roundrect land
#: 1.5 times longer than wide, corner ratio 0.25. At 2.29 and 2.31 mm the
#: corner windows have a 0.01 mm step above 0.66 that fits; at 2.30 mm the
#: asked window is 0.01 mm wider and the first fitting step is below 0.66.
ONE = ExposedPadTreatment("9", paste=PasteWindows(5, 5, coverage=0.5))


def test_a_corner_window_is_kept_at_the_exact_floor_size_when_no_grid_step_above_it_fits():
    layout = exposed_pad_layout("roundrect", 2.30, 2.30 * 1.5, ONE, 0.25)
    assert len(layout.windows) == 25 and layout.omitted_windows == 0 and layout.reduced_windows == 4
    reduced = [window for window in layout.windows if (window.size_x, window.size_y) != layout.asked_window]
    for window in reduced:
        ratio = window_area_ratio(window.size_x, window.size_y)
        assert STENCIL_AREA_RATIO_MIN - FIT_EPS_MM <= ratio < STENCIL_AREA_RATIO_MIN + 1e-4, "exactly the floor"
        assert _on_nm(window.size_x) and _on_nm(window.size_y)
        assert not _on_grid(window.size_y), "off the 0.01 mm grid: no grid step reaches the floor and fits"
        # In the cell's proportions (the land's), not the rounded asked window's.
        assert window.size_y / window.size_x == pytest.approx(1.5, rel=1e-4)


def test_a_window_whose_grid_step_above_the_floor_fits_keeps_the_grid_reduction():
    """Negative: at 2.31 mm a 0.01 mm step above 0.66 fits -- the floor window is not needed."""
    layout = exposed_pad_layout("roundrect", 2.31, 2.31 * 1.5, ONE, 0.25)
    assert len(layout.windows) == 25 and layout.reduced_windows == 4
    reduced = [window for window in layout.windows if (window.size_x, window.size_y) != layout.asked_window]
    assert all(_on_grid(window.size_y) for window in reduced), "the longer side reduced by 0.01 mm steps"
    assert all(window_area_ratio(window.size_x, window.size_y) > STENCIL_AREA_RATIO_MIN + 1e-3
               for window in reduced)


def test_no_floor_window_is_offered_when_the_asked_window_is_below_the_minimum():
    """Negative (R2-L2 unchanged): the asked window is the floor, so any reduction stays out."""
    layout = exposed_pad_layout("roundrect", 0.7, 0.7, ExposedPadTreatment(
        "9", paste=PasteWindows(2, 2, window_x_mm=0.2, window_y_mm=0.2, gap_mm=0.25)), 0.25)
    assert layout.windows == () and layout.unprintable_windows == 4


def _sweep(shape, corner_ratio, counts, coverages, aspects, sizes):
    """(case, land size, previous count, count) of every place where the windows kept DECREASE as the land grows.

    Pairs where either layout's asked window is below the minimum are skipped: there the floor IS the
    asked ratio (R2-L2), which jumps with the asked size -- a declared limit, not this rule's.
    """
    drops = []
    for count in counts:
        for coverage in coverages:
            for aspect in aspects:
                previous = None
                treatment = ExposedPadTreatment("9", paste=PasteWindows(count, count, coverage=coverage))
                for size in sizes:
                    layout = exposed_pad_layout(shape, size, size * aspect, treatment, corner_ratio)
                    below = layout.asked_ratio < STENCIL_AREA_RATIO_MIN - FIT_EPS_MM
                    kept = len(layout.windows)
                    if previous is not None and not below and not previous[1] and kept < previous[0]:
                        drops.append(((count, coverage, aspect), size, previous[0], kept))
                    previous = (kept, below)
    return drops


def test_the_windows_kept_never_decrease_as_a_roundrect_land_grows():
    """The reviewer's mono4/one cases: before the fix 31 drops in 77 000 layouts (5.47 -> 5.48 mm: 36 -> 32)."""
    sizes = [k / 100 for k in range(150, 600)]
    assert _sweep("roundrect", ROUNDRECT_RRATIO, (4, 5, 6), (0.3, 0.5, 0.65, 0.8), (1.25, 1.5), sizes) == []
    assert _sweep("roundrect", 0.25, (5,), (0.5,), (1.5,), [k / 100 for k in range(200, 260)]) == []


def test_the_windows_kept_never_decrease_as_an_oval_land_grows():
    """The reviewer's mono2 cases on oval lands (asked windows above the minimum)."""
    sizes = [k / 100 for k in range(50, 400)]
    assert _sweep("oval", 0.25, (4, 5), (0.3, 0.5, 0.65), (1.25, 1.5), sizes) == []


def test_the_sweep_does_see_a_drop_in_the_asked_below_regime():
    """Negative of the sweep's exclusion: asked windows below 0.66 (floor = asked ratio) may still drop."""
    drops = []
    treatment = ExposedPadTreatment("9", paste=PasteWindows(4, 4, coverage=0.3))
    previous = None
    for k in range(150, 170):
        layout = exposed_pad_layout("roundrect", k / 100, k / 100 * 1.25, treatment, ROUNDRECT_RRATIO)
        if previous is not None and len(layout.windows) < previous:
            drops.append(k)
        previous = len(layout.windows)
    assert drops, "R2-L2's declared discontinuity: the asked size itself is the floor there"


# ── P3-L2: the floor and the asked ratio per land ──────────────────────────

def test_the_layout_states_the_floor_it_used_and_the_asked_ratio():
    above = exposed_pad_layout("rect", 1.0, 1.0, ExposedPadTreatment(
        "9", paste=PasteWindows(2, 2, window_x_mm=0.3, window_y_mm=0.3, gap_mm=0.3)))
    assert above.asked_ratio == pytest.approx(window_area_ratio(0.3, 0.3))
    assert above.ratio_floor == STENCIL_AREA_RATIO_MIN
    # Negative: asked below the minimum -- the floor is the asked window's own ratio.
    below = exposed_pad_layout("rect", 0.7, 0.7, ExposedPadTreatment(
        "9", paste=PasteWindows(2, 2, window_x_mm=0.2, window_y_mm=0.2, gap_mm=0.25)))
    assert below.ratio_floor == below.asked_ratio == pytest.approx(window_area_ratio(0.2, 0.2))
    assert below.ratio_floor < STENCIL_AREA_RATIO_MIN
    # Without paste windows there is nothing to state.
    vias_only = exposed_pad_layout("rect", 3.0, 3.0, ExposedPadTreatment(
        "9", vias=ThermalVias(2, 2, 1.0, 1.0, 0.3, 0.6)))
    assert vias_only.asked_ratio is None and vias_only.ratio_floor is None


pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog  # noqa: E402


def _dialog(lands, treatment):
    """The «Pad esposto…» dialog on `lands`, with the summary laid out at once."""
    dialog = ExposedPadDialog(None, _tx, "9", lands, treatment, lambda _t: "")
    dialog.flush_pending()
    return dialog


def test_lands_with_different_asked_ratios_are_named_each_with_its_own(qapp):
    """A split EP of two unequal lands at 30 %: each asked window is below 0.66 with its OWN ratio."""
    small = PinSpec("9", -1.0, 0.0, 0.7, 0.7, shape="rect")
    large = PinSpec("9", 1.0, 0.0, 0.8, 0.8, shape="rect")
    treatment = ExposedPadTreatment("9", paste=PasteWindows(2, 2, coverage=0.3), lands=(0, 1))
    ratios = [exposed_pad_layout(land.shape, land.pad_length_mm, land.pad_width_mm, treatment).asked_ratio
              for land in (small, large)]
    # CONTRACT CHANGED (review of 2026-11-21, Q4-L2): the ratios are shown floored (`area_ratio_text`), never
    # rounded up to the threshold; the expected texts follow the same rule.
    assert all(ratio < STENCIL_AREA_RATIO_MIN for ratio in ratios) and area_ratio_text(ratios[0]) != area_ratio_text(
        ratios[1])
    dialog = _dialog([small, large], treatment)
    try:
        text = dialog.summary.text()
        for ratio in ratios:
            assert (f"4 finestre alla misura chiesta sono sotto il minimo stampabile ipotizzato (rapporto d'area "
                    f"{area_ratio_text(ratio)} contro 0.66") in text
    finally:
        dialog.deleteLater()


def test_lands_with_one_asked_ratio_share_one_sentence(qapp):
    """Negative: two equal lands -- one value, one sentence with the summed count."""
    land = PinSpec("9", -1.0, 0.0, 0.7, 0.7, shape="rect")
    twin = PinSpec("9", 1.0, 0.0, 0.7, 0.7, shape="rect")
    treatment = ExposedPadTreatment("9", paste=PasteWindows(2, 2, coverage=0.3), lands=(0, 1))
    dialog = _dialog([land, twin], treatment)
    try:
        text = dialog.summary.text()
        assert text.count("finestre alla misura chiesta") == 1
        assert "8 finestre alla misura chiesta sono sotto il minimo stampabile ipotizzato" in text
    finally:
        dialog.deleteLater()


def test_a_refusal_with_the_standard_floor_names_the_ipc_ratio(qapp):
    """Negative of the asked-floor sentence (test_fix_1121_h2_dialogs): a 1.47 x 1.55 mm window, far above
    0.66, fits only as a sliver between four via holes -- the floor was 0.66 and the sentence says so."""
    land = PinSpec("5", 0.0, 0.0, 5.0, 5.0, shape="rect")
    treatment = ExposedPadTreatment("5", paste=PasteWindows(1, 1, window_x_mm=1.47, window_y_mm=1.55, gap_mm=0.0),
                                    vias=ThermalVias(2, 2, 0.4, 0.4, 0.2, 0.35))
    dialog = _dialog([land], treatment)
    try:
        text = dialog.message.text()
        assert "1 finestre ridotte sotto il minimo stampabile sono omesse (rapporto d'area 0.66" in text
        assert "sotto la misura chiesta" not in text
    finally:
        dialog.deleteLater()
