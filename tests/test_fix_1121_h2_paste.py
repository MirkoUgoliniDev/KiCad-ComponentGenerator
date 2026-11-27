"""@brief Third-round fixes of review 2026-11-21 to the paste-window layout: R2-L1, R2-L2 (= R7-G3), R2-L4, R2-L5.

- R2-L1: a window left out is «unprintable» only when some positive size of
  it fits; one that fits at no size (a via hole at its centre) is just omitted.
- R2-L2: one printability floor for asked and reduced windows, min(IPC-7525
  0.66, the asked window's own ratio); asked windows below 0.66 are written
  and counted (`asked_below_ratio_windows`).
- R2-L4: the layout memo is bounded in entries and in windows plus vias held.
- R2-L5: «the largest lands» of a legacy treatment compare sizes at KiCad's
  1 nm resolution.

Each rule has a positive and a negative case that differ for a structural
reason. No Qt window, no AI, no network.
"""
from __future__ import annotations

from kicadgen.core import exposed_pad as ep
from kicadgen.core.exposed_pad import (MEMO_MAX_ENTRIES, MEMO_MAX_ITEMS, STENCIL_AREA_RATIO_MIN,
                                       ExposedPadTreatment, PasteWindows, ThermalVias, _LayoutMemo,
                                       exposed_pad_layout, legacy_land_ordinals, window_area_ratio)
from kicadgen.core.package_geometry import PinSpec


def _vias(rows, columns, pitch, drill=0.3, diameter=0.6):
    """A via grid of one pitch on both axes."""
    return ThermalVias(rows=rows, columns=columns, pitch_x_mm=pitch, pitch_y_mm=pitch, drill_mm=drill,
                       diameter_mm=diameter)


# ── R2-L1 ───────────────────────────────────────────────────────────────────

def test_a_window_with_a_via_hole_at_its_centre_is_omitted_but_not_called_unprintable():
    """3 x 3 windows on a 3 x 3 via grid of the same pitch: every window centre is on a hole, no size fits."""
    layout = exposed_pad_layout("rect", 3.0, 3.0, ExposedPadTreatment(
        "1", paste=PasteWindows(3, 3, coverage=0.65), vias=_vias(3, 3, 1.0)))
    assert layout.windows == () and layout.omitted_windows == 9 and layout.unprintable_windows == 0


def test_a_window_that_fits_only_as_a_sliver_is_called_unprintable():
    """Negative: a 2 x 2 via cluster under ONE window leaves room for a tiny window between the holes."""
    layout = exposed_pad_layout("rect", 5.0, 5.0, ExposedPadTreatment(
        "5", paste=PasteWindows(1, 1, window_x_mm=1.47, window_y_mm=1.55, gap_mm=0.0),
        vias=ThermalVias(2, 2, 0.4, 0.4, 0.2, 0.35)))
    assert layout.windows == () and layout.omitted_windows == layout.unprintable_windows == 1


# ── R2-L2 ───────────────────────────────────────────────────────────────────

def test_asked_windows_below_the_ratio_are_written_and_counted():
    asked = 0.2
    assert window_area_ratio(asked, asked) < STENCIL_AREA_RATIO_MIN
    layout = exposed_pad_layout("rect", 0.7, 0.7, ExposedPadTreatment(
        "9", paste=PasteWindows(2, 2, window_x_mm=asked, window_y_mm=asked, gap_mm=0.25)))
    assert len(layout.windows) == 4 and layout.reduced_windows == 0
    assert layout.asked_below_ratio_windows == 4


def test_asked_windows_above_the_ratio_are_not_counted():
    """Negative: 0.3 mm windows print at the assumed stencil -- nothing to flag."""
    assert window_area_ratio(0.3, 0.3) >= STENCIL_AREA_RATIO_MIN
    layout = exposed_pad_layout("rect", 1.0, 1.0, ExposedPadTreatment(
        "9", paste=PasteWindows(2, 2, window_x_mm=0.3, window_y_mm=0.3, gap_mm=0.3)))
    assert len(layout.windows) == 4 and layout.asked_below_ratio_windows == 0


def test_a_window_reduced_below_the_floor_is_left_out_and_one_reduced_above_it_is_kept():
    """The floor is min(0.66, asked ratio). A 1 mm window reduced a little (ratio still above 0.66) is kept;
    asked 0.2 mm windows (ratio 0.53) on a land whose rounded corners force a reduction are left out, since
    any reduction falls below the asked ratio (the ratio grows with the window's scale)."""
    kept = exposed_pad_layout("roundrect", 2.0, 2.0, ExposedPadTreatment(
        "9", paste=PasteWindows(1, 1, window_x_mm=1.95, window_y_mm=1.95, gap_mm=0.0)), 0.25)
    assert len(kept.windows) == 1 and kept.reduced_windows == 1
    size = kept.windows[0]
    assert window_area_ratio(size.size_x, size.size_y) >= STENCIL_AREA_RATIO_MIN
    dropped = exposed_pad_layout("roundrect", 0.7, 0.7, ExposedPadTreatment(
        "9", paste=PasteWindows(2, 2, window_x_mm=0.2, window_y_mm=0.2, gap_mm=0.25)), 0.25)
    assert dropped.windows == () and dropped.unprintable_windows == 4
    assert dropped.asked_below_ratio_windows == 0, "none written, none to flag"


# ── R2-L4 ───────────────────────────────────────────────────────────────────

def test_the_process_memo_is_bounded_by_the_declared_constants():
    assert ep._memo_layout.max_entries == MEMO_MAX_ENTRIES <= 64
    assert ep._memo_layout.max_items == MEMO_MAX_ITEMS
    ep._memo_layout.cache_clear()
    for columns in range(1, MEMO_MAX_ENTRIES + 10):
        exposed_pad_layout("rect", 5.0, 5.0, ExposedPadTreatment("1", paste=PasteWindows(1, columns,
                                                                                         coverage=0.65)))
    info = ep._memo_layout.cache_info()
    assert info["entries"] <= MEMO_MAX_ENTRIES and info["items"] <= MEMO_MAX_ITEMS
    ep._memo_layout.cache_clear()


def test_the_memo_keeps_small_layouts_and_evicts_by_items():
    memo = _LayoutMemo(max_entries=10, max_items=30)
    small = ("rect", 5.0, 5.0, ExposedPadTreatment("1", paste=PasteWindows(3, 3, coverage=0.65)), 0.25)
    first = memo(*small)
    assert memo(*small) is first and memo.cache_info()["hits"] == 1
    assert memo.cache_info()["items"] == 9
    # Two more layouts of 9 and 16 windows: 34 > 30, the least recently used goes.
    memo(*small[:3], ExposedPadTreatment("1", paste=PasteWindows(3, 3, coverage=0.5)), 0.25)
    memo(*small[:3], ExposedPadTreatment("1", paste=PasteWindows(4, 4, coverage=0.65)), 0.25)
    info = memo.cache_info()
    assert info["items"] <= 30 and info["entries"] == 2
    assert small not in memo._entries, "the oldest layout was evicted"


def test_a_layout_larger_than_the_whole_budget_is_returned_but_not_kept():
    """Negative: 6 x 6 windows (36 items) never fit a 30-item budget -- computed every time, kept never."""
    memo = _LayoutMemo(max_entries=10, max_items=30)
    large = ("rect", 6.0, 6.0, ExposedPadTreatment("1", paste=PasteWindows(6, 6, coverage=0.65)), 0.25)
    layout = memo(*large)
    assert len(layout.windows) == 36
    assert memo.cache_info()["entries"] == 0 and memo(*large) == layout
    assert memo.cache_info()["misses"] == 2


# ── R2-L5 ───────────────────────────────────────────────────────────────────

def test_lands_differing_below_a_nanometre_are_one_size():
    """0.1 nm apart: KiCad cannot write the difference, both are the largest."""
    pins = [PinSpec("5", 0.0, 0.0, 2.0, 3.0, shape="rect"), PinSpec("5", 3.0, 0.0, 2.0, 3.0000001, shape="rect")]
    assert legacy_land_ordinals(pins, "5") == (0, 1)


def test_lands_one_nanometre_apart_are_two_sizes():
    """Negative: 1 nm is a difference a KiCad file holds -- only the larger land is taken."""
    pins = [PinSpec("5", 0.0, 0.0, 2.0, 3.0, shape="rect"), PinSpec("5", 3.0, 0.0, 2.0, 3.000001, shape="rect")]
    assert legacy_land_ordinals(pins, "5") == (1,)
