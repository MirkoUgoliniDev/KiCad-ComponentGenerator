"""@brief Fixes of review 2026-11-21 to the exposed-pad treatment: F6-1 .. F6-5.

- F6-1: a coverage whose window rounds to 0 mm leaves every window out (the
  writer refuses) instead of dividing by zero inside the dialog's slot; an
  arithmetic failure in the slot becomes a refusal, a real bug still raises.
- F6-2: a treatment names its lands among the SMD pads of its number; a
  signal pin sharing a tab's number (KiCad's SOT-223-3_TabPin2) is never
  treated; old treatments without lands take the largest lands.
- F6-3: the layout is the old linear scan's wherever the old one wrote no
  sliver, with a bounded number of fit tests; the dialog lays out after a
  pause and the writer reuses the dialog's layout.
- F6-4: the B.Cu copy carries the land's local overrides, the vias its zone
  connection, thermal relief and clearance.
- F6-5: a REDUCED window below the IPC-7525 area ratio is left out and
  counted, a window at the asked size never is.

Each rule has a positive and a negative case that differ for a structural
reason. The kicad-cli test skips where KiCad is not installed.
"""
from __future__ import annotations

import logging
import math
import re
import subprocess
from dataclasses import replace

import pytest

from kicadgen.core import exposed_pad as ep
from kicadgen.core.exposed_pad import (FIT_EPS_MM, PASTE_WINDOW_SIZE_GRID_MM, STENCIL_AREA_RATIO_MIN,
                                       ExposedPadLayout, ExposedPadTreatment, PasteWindow, PasteWindows, ThermalVias,
                                       _centred, _on_grid, _window_fits, core_depth, exposed_pad_layout, land_core,
                                       legacy_land_ordinals, legacy_lands_left_out, normalised_exposed_pads,
                                       rounded_box_area, treated_land_indices, window_area_ratio,
                                       window_corner_radius)
from kicadgen.core.footprint import LocalOverrides
from kicadgen.core.package_geometry import ROUNDRECT_RRATIO, PackageGeometry, PinSpec, package_from_mapping
from kicadgen.generators.package import build_package, exposed_pad_layouts, exposed_pad_pads
from kicadgen.services.system_dependencies import find_kicad_cli

#: The library's QFN-48 EP vias (QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm_ThermalVias).
LIBRARY_VIAS = ThermalVias(rows=5, columns=5, pitch_x_mm=1.275, pitch_y_mm=1.275, drill_mm=0.2, diameter_mm=0.5)


def _sot223(tab_number="2", treatment=None) -> PackageGeometry:
    """KiCad's SOT-223-3_TabPin2 pads: pins 1, 2, 3 (2 x 1.5 mm) and the tab (2 x 3.8 mm), tab numbered «2»."""
    pins = [PinSpec("1", -3.15, -2.3, 2.0, 1.5), PinSpec("2", -3.15, 0.0, 2.0, 1.5),
            PinSpec(tab_number, 3.15, 0.0, 2.0, 3.8), PinSpec("3", -3.15, 2.3, 2.0, 1.5)]
    return PackageGeometry(name="SOT223", family="custom", body_length_mm=6.5, body_width_mm=3.5, pins=pins,
                           exposed_pads=None if treatment is None else (treatment,))


#: Tab treatment: 2 x 1 windows and three vias (between and around them) inside the 2 x 3.8 mm tab.
TAB = ExposedPadTreatment("2", paste=PasteWindows(rows=2, columns=1, coverage=0.65),
                          vias=ThermalVias(rows=3, columns=1, pitch_x_mm=1.0, pitch_y_mm=1.6, drill_mm=0.3,
                                           diameter_mm=0.6))


def _roles(footprint, role):
    """The pads the writer added with `role`."""
    return [pad for pad in footprint.pads if pad.exposed_pad_role and pad.exposed_pad_role[0] == role]


# ── The pre-fix layout, verbatim, as the F6-3 reference ────────────────────

def _old_layout(shape, length, width, treatment, corner_ratio=ROUNDRECT_RRATIO):
    """The layout before review 2026-11-21: every window scanned step by step against every via."""
    length, width = float(length), float(width)
    core = land_core(shape, length, width, corner_ratio)
    land_area = rounded_box_area(2 * core[0] + 2 * core[2], 2 * core[1] + 2 * core[2], core[2])
    vias, omitted_vias, hole_radius = [], 0, 0.0
    if treatment.vias is not None:
        spec = treatment.vias
        hole_radius = float(spec.drill_mm) / 2
        reach = float(spec.diameter_mm) / 2
        for y in _centred(spec.rows, float(spec.pitch_y_mm)):
            for x in _centred(spec.columns, float(spec.pitch_x_mm)):
                if core_depth(x, y, core) >= reach - FIT_EPS_MM:
                    vias.append((x + 0.0, y + 0.0))
                else:
                    omitted_vias += 1
    if treatment.paste is None:
        return ExposedPadLayout(vias=tuple(vias), omitted_vias=omitted_vias, land_area_mm2=land_area)
    paste = treatment.paste
    cell_x, cell_y = length / paste.columns, width / paste.rows
    if paste.coverage is not None:
        scale = math.sqrt(float(paste.coverage))
        asked = (min(_on_grid(cell_x * scale), cell_x), min(_on_grid(cell_y * scale), cell_y))
        pitch = (cell_x, cell_y)
    else:
        asked = (float(paste.window_x_mm), float(paste.window_y_mm))
        pitch = (asked[0] + float(paste.gap_mm), asked[1] + float(paste.gap_mm))
    clearance = None if paste.via_clearance_mm is None or not vias else float(paste.via_clearance_mm)
    windows, reduced, omitted, area = [], 0, 0, 0.0
    longest = max(asked)
    for y in _centred(paste.rows, pitch[1]):
        for x in _centred(paste.columns, pitch[0]):
            step = 0
            while True:
                scale = (longest - step * PASTE_WINDOW_SIZE_GRID_MM) / longest
                size_x, size_y = round(asked[0] * scale, 9), round(asked[1] * scale, 9)
                if size_x <= FIT_EPS_MM or size_y <= FIT_EPS_MM:
                    omitted += 1
                    break
                if _window_fits(x, y, size_x, size_y, core, vias, hole_radius, clearance):
                    windows.append(PasteWindow(x + 0.0, y + 0.0, size_x, size_y))
                    area += rounded_box_area(size_x, size_y, window_corner_radius(size_x, size_y))
                    reduced += step > 0
                    break
                step += 1
    return ExposedPadLayout(windows=tuple(windows), vias=tuple(vias), asked_window=asked, reduced_windows=reduced,
                            omitted_windows=omitted, omitted_vias=omitted_vias, land_area_mm2=land_area,
                            paste_area_mm2=area)


# ── F6-1: no division by a zero window ─────────────────────────────────────

def test_a_coverage_rounding_the_window_to_zero_leaves_every_window_out_and_the_writer_refuses():
    """4 mm land, 100 x 100 cells of 0.04 mm: at 1 % the window is 0.004 mm -> 0; at 100 % it is 0.04 mm."""
    tiny = ExposedPadTreatment("9", paste=PasteWindows(100, 100, coverage=0.01))
    layout = exposed_pad_layout("rect", 4.0, 4.0, tiny)
    assert layout.windows == () and layout.omitted_windows == 10000 and layout.asked_window == (0.0, 0.0)
    land = PinSpec("9", 0.0, 0.0, 4.0, 4.0, shape="rect")
    with pytest.raises(ValueError, match="nessuna finestra di pasta"):
        exposed_pad_pads(land, tiny)
    # Negative: the same grid at 100 % has a positive window (0.04 mm) that fits.
    full = exposed_pad_layout("rect", 4.0, 4.0, ExposedPadTreatment("9", paste=PasteWindows(100, 100, coverage=1.0)))
    assert len(full.windows) == 10000 and full.asked_window == (0.04, 0.04)


def test_the_dialog_refuses_a_zero_window_instead_of_ending_the_program(qapp):
    from PyQt6.QtWidgets import QDialogButtonBox

    from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog
    land = PinSpec("9", 0.0, 0.0, 4.0, 4.0, shape="rect")
    dialog = ExposedPadDialog(None, lambda text: text, "9", [land], None, lambda _t: "")
    try:
        dialog.paste_rows.setValue(100)
        dialog.paste_columns.setValue(100)
        dialog.coverage.setValue(1.0)
        dialog.flush_pending()
        assert "nessuna finestra di pasta" in dialog.message.text()
        assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        # Negative: a grid whose windows fit is accepted.
        dialog.paste_rows.setValue(2)
        dialog.paste_columns.setValue(2)
        dialog.coverage.setValue(65.0)
        dialog.flush_pending()
        assert dialog.message.text() == "" and dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    finally:
        dialog.deleteLater()


def test_an_arithmetic_failure_in_the_slot_is_a_refusal_but_another_error_still_raises(qapp, monkeypatch, caplog):
    """ArithmeticError would end the program from a Qt slot: refused and logged; a RuntimeError is a bug and raises."""
    from kicadgen.generators import package as package_module
    from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog
    land = PinSpec("9", 0.0, 0.0, 4.0, 4.0, shape="rect")
    dialog = ExposedPadDialog(None, lambda text: text, "9", [land], None, lambda _t: "")
    try:
        def divide(*_args):
            raise ZeroDivisionError("float division by zero")
        monkeypatch.setattr(package_module, "exposed_pad_pads", divide)
        with caplog.at_level(logging.ERROR, logger="kicadgen.gui.footprint_pad_dialogs"):
            summary, error = dialog.evaluate()
        assert summary == "" and "Valori non calcolabili" in error
        assert any(record.exc_info for record in caplog.records), "the traceback is recorded, not hidden"

        def broken(*_args):
            raise RuntimeError("a defect")
        monkeypatch.setattr(package_module, "exposed_pad_pads", broken)
        with pytest.raises(RuntimeError):
            dialog.evaluate()
    finally:
        dialog.deleteLater()


# ── F6-2: lands named, never the number alone ──────────────────────────────

def test_a_tab_treatment_leaves_the_signal_pin_sharing_its_number_alone():
    """SOT-223 «2»: the tab gets windows and vias; the 2 x 1.5 mm pin «2» keeps its paste and gets nothing."""
    geometry = _sot223(treatment=TAB)
    footprint = build_package(geometry)
    pin_two, tab = footprint.pads[1], footprint.pads[2]
    assert "F.Paste" in pin_two.layers and "F.Paste" not in tab.layers
    windows, vias = _roles(footprint, "paste_window"), _roles(footprint, "thermal_via")
    assert len(windows) == 2 and len(vias) == 3
    assert all(pad.at[0] > 2.0 for pad in windows + vias), "everything sits on the tab (x = 3.15)"
    assert [index for _number, index, _layout in exposed_pad_layouts(geometry)] == [2]
    # Negative: an EP split into two EQUAL lands numbered alike -- both are lands.
    split = PackageGeometry(name="SPLIT", family="qfn", body_length_mm=6, body_width_mm=6, pins=[
        PinSpec("1", -2.0, 0.0, 1.5, 3.0), PinSpec("1", 2.0, 0.0, 1.5, 3.0)],
        exposed_pads=(ExposedPadTreatment("1", paste=PasteWindows(2, 1, coverage=0.65)),))
    built = build_package(split)
    assert all("F.Paste" not in pad.layers for pad in built.pads[:2])
    assert len(_roles(built, "paste_window")) == 4


def test_explicit_lands_are_the_users_choice_and_must_exist():
    """lands=(0,) treats the small pin (the first «2»); lands=(2,) names a third «2» that does not exist."""
    small = replace(TAB, vias=None, paste=PasteWindows(1, 1, coverage=0.65), lands=(0,))
    footprint = build_package(_sot223(treatment=small))
    assert "F.Paste" not in footprint.pads[1].layers and "F.Paste" in footprint.pads[2].layers
    with pytest.raises(ValueError, match="parte 3"):
        _sot223(treatment=replace(TAB, lands=(2,))).validate()
    for bad in ((), (1, 0), (0, 0), (-1,), (True,)):
        with pytest.raises(ValueError, match="parti del pad"):
            replace(TAB, lands=bad).validate()


def test_a_treatment_saved_before_the_lands_loads_and_takes_the_largest_lands():
    saved = {"number": "2", "paste": {"rows": 2, "columns": 1, "coverage": 0.65}, "vias": None, "bottom_land": False}
    data = {"name": "SOT223", "family": "custom", "pins": [
        {"number": "1", "x_mm": -3.15, "y_mm": -2.3, "pad_length_mm": 2.0, "pad_width_mm": 1.5},
        {"number": "2", "x_mm": -3.15, "y_mm": 0.0, "pad_length_mm": 2.0, "pad_width_mm": 1.5},
        {"number": "2", "x_mm": 3.15, "y_mm": 0.0, "pad_length_mm": 2.0, "pad_width_mm": 3.8},
        {"number": "3", "x_mm": -3.15, "y_mm": 2.3, "pad_length_mm": 2.0, "pad_width_mm": 1.5}],
        "exposed_pads": [saved]}
    geometry = package_from_mapping(data)
    treatment = geometry.exposed_pads[0]
    assert treatment.lands is None and treated_land_indices(geometry.pins, treatment) == (2,)
    assert legacy_lands_left_out(geometry.pins, treatment) == (0,), "the small «2» left out is named"
    # A saved list of lands becomes a tuple.
    explicit = normalised_exposed_pads([{**saved, "lands": [1]}])[0]
    assert explicit.lands == (1,) and legacy_lands_left_out(geometry.pins, explicit) == ()
    # Negative: lands of one size are all the EP's, nothing is left out.
    equal = [PinSpec("5", 0.0, 0.0, 1.0, 2.0), PinSpec("5", 2.0, 0.0, 2.0, 1.0)]
    assert legacy_land_ordinals(equal, "5") == (0, 1)


def test_following_drops_a_tab_treatment_when_the_tab_goes_even_if_the_pin_keeps_the_number():
    from kicadgen.gui.footprint_pad_dialogs import exposed_pads_following

    def identity(pin):
        return (pin.x_mm, pin.y_mm, pin.pad_length_mm, pin.pad_width_mm, pin.shape, pin.pad_type)
    pins = list(_sot223().pins)
    explicit = replace(TAB, lands=(1,))
    for treatment in (TAB, explicit):
        result, changes = exposed_pads_following(pins, pins[:2] + pins[3:], (treatment,), identity)
        assert result is None and changes == [("dropped", "2", None)]
        # Negative: the small pin deleted -- the tab is still there and keeps the treatment.
        kept, changes = exposed_pads_following(pins, [pins[0]] + pins[2:], (treatment,), identity)
        assert changes == [] and len(kept) == 1
        assert treated_land_indices([pins[0]] + pins[2:], kept[0]) == (1,), "now the only «2»"
    # An edit elsewhere renames nothing: the same treatment object, no spurious undo label.
    moved = [replace(pins[0], x_mm=-3.2)] + pins[1:]
    same, changes = exposed_pads_following(pins, moved, (explicit,), identity)
    assert same[0] is explicit and changes == []
    shorter, _changes = exposed_pads_following(pins, pins[1:], (explicit,), identity)
    assert shorter[0] is explicit, "deleting pin 1 (another number) keeps the tab's ordinal among the «2»"


def test_the_dialog_lists_the_lands_and_proposes_the_largest(qapp):
    from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog
    pins = _sot223().pins
    lands = [pins[1], pins[2]]
    dialog = ExposedPadDialog(None, lambda text: text, "2", lands, None, lambda _t: "")
    try:
        assert len(dialog.land_boxes) == 2
        assert [box.isChecked() for box in dialog.land_boxes] == [False, True]
        assert dialog.treatment().lands == (1,)
        assert "Parti trattate: 1 su 2" in dialog.summary.text()
        dialog.land_boxes[1].setChecked(False)
        dialog.flush_pending()
        assert "Spunta almeno una parte" in dialog.message.text()
    finally:
        dialog.deleteLater()
    # Opened from the small pin: proposed alone (the user's click is the evidence).
    clicked = ExposedPadDialog(None, lambda text: text, "2", lands, None, lambda _t: "", clicked_land=0)
    try:
        assert clicked.treatment().lands == (0,)
    finally:
        clicked.deleteLater()
    # CONTRACT CHANGED (review 2026-11-21, R2-L3): a treatment saved without lands whose legacy choice leaves
    # the small «2» out is shown with a note, and OK confirms it -- the explicit lands are stored, so the
    # warning does not return at every load. Before, it kept None and the warning came back for ever.
    legacy = ExposedPadDialog(None, lambda text: text, "2", lands, TAB, lambda _t: "")
    try:
        assert legacy.treatment().lands == (1,) and legacy.treatment() == replace(TAB, lands=(1,))
    finally:
        legacy.deleteLater()
    # Negative: a legacy treatment whose lands are all one size leaves nothing out -- opened and left as is,
    # it keeps None (no draft edit, nothing to confirm).
    equal = [replace(pins[2], x_mm=-3.15), pins[2]]
    same = ExposedPadDialog(None, lambda text: text, "2", equal, TAB, lambda _t: "")
    try:
        assert same.treatment().lands is None and same.treatment() == TAB
    finally:
        same.deleteLater()


# ── F6-3: same layout, bounded work, one layout per change ────────────────

ORDINARY = [
    ("rect", 5.6, 5.6, ExposedPadTreatment("49", paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS)),
    ("roundrect", 5.6, 5.6, ExposedPadTreatment("49", paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS)),
    ("oval", 5.6, 3.0, ExposedPadTreatment("49", paste=PasteWindows(2, 4, coverage=0.5),
                                           vias=ThermalVias(2, 3, 1.5, 1.2, 0.3, 0.6))),
    ("rect", 3.0, 1.0, ExposedPadTreatment("9", paste=PasteWindows(1, 3, window_x_mm=0.9, window_y_mm=0.6,
                                                                   gap_mm=0.2))),
    ("rect", 3.0, 3.0, ExposedPadTreatment("5", paste=PasteWindows(2, 2, coverage=0.65),
                                           vias=ThermalVias(3, 3, 1.25, 1.25, 0.2, 0.5))),
    ("rect", 4.0, 3.0, ExposedPadTreatment("9", paste=PasteWindows(2, 3, window_x_mm=1.0, window_y_mm=0.8,
                                                                   gap_mm=0.3))),
]


@pytest.mark.parametrize("case", ORDINARY)
def test_the_layout_equals_the_old_linear_scan_on_ordinary_lands(case):
    new = exposed_pad_layout(*case)
    assert new.unprintable_windows == 0
    # CONTRACT CHANGED (review 2026-11-21, P3-L2): the layout also states the asked window's area ratio and
    # the floor its reductions kept, which the old scan did not record; the windows and vias are compared.
    assert replace(new, asked_ratio=None, ratio_floor=None) == _old_layout(*case)


def test_the_fit_tests_are_bounded_by_windows_times_a_logarithm(monkeypatch):
    """20 mm land, 50 x 50 windows, vias every 0.5 mm: the old scan made tens of thousands of fit tests per row."""
    treatment = ExposedPadTreatment("9", paste=PasteWindows(50, 50, coverage=0.65),
                                    vias=ThermalVias(39, 39, 0.5, 0.5, 0.2, 0.45))
    counts = {"fits": 0, "holes": 0}
    real = ep._window_fits

    def counting(x, y, size_x, size_y, core, holes, hole_radius, clearance):
        counts["fits"] += 1
        counts["holes"] += len(holes)
        return real(x, y, size_x, size_y, core, holes, hole_radius, clearance)
    monkeypatch.setattr(ep, "_window_fits", counting)
    ep._memo_layout.cache_clear()
    layout = exposed_pad_layout("rect", 20.0, 20.0, treatment)
    windows = 50 * 50
    longest_steps = math.ceil(max(layout.asked_window) / PASTE_WINDOW_SIZE_GRID_MM) + 1
    # CONTRACT CHANGED (review 2026-11-21, P3-L1): a window whose first fitting grid step falls below the
    # printable floor is also tried at the exact floor size -- one more fit test for such a window.
    assert counts["fits"] <= windows * (1 + math.ceil(math.log2(longest_steps)) + 2)
    # Each window is tested against the vias within its reach only (a 0.32 mm
    # window between vias 0.5 mm apart: a handful), never all 1521.
    assert counts["holes"] <= counts["fits"] * 16
    # Negative: the old scan on the same land made far more fit tests.
    old_counts = {"fits": 0}

    def old_counting(*args):
        old_counts["fits"] += 1
        return real(*args)
    import sys
    monkeypatch.setattr(sys.modules[__name__], "_window_fits", old_counting)
    _old_layout("rect", 20.0, 20.0, treatment)
    # CONTRACT CHANGED (P3-L1): the factor was 5 when no floor window was tried; the extra test per
    # window that reaches the floor (most of the 2304 omitted here) leaves the old linear scan 4.6 times
    # costlier, still a linear scan against a logarithmic search.
    assert old_counts["fits"] > 4 * counts["fits"]


def test_the_layout_is_memoised_so_dialog_check_and_writer_share_it():
    treatment = ExposedPadTreatment("49", paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS)
    first = exposed_pad_layout("rect", 5.6, 5.6, treatment)
    assert exposed_pad_layout("rect", 5.6, 5.6, replace(treatment)) is first
    # Negative: another land size is another layout.
    assert exposed_pad_layout("rect", 5.7, 5.6, treatment) is not first


def test_the_dialog_lays_out_after_the_pause_and_ok_judges_the_current_fields(qapp):
    from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog
    land = PinSpec("5", 0.0, 0.0, 3.0, 3.0, shape="rect")
    dialog = ExposedPadDialog(None, lambda text: text, "5", [land], None, lambda _t: "")
    try:
        before = dialog.summary.text()
        assert before, "the dialog opens with a summary"
        dialog.vias_group.setChecked(True)
        dialog.via_diameter.setValue(5.0)
        assert dialog.summary.text() == before and dialog._evaluation_timer.isActive(), "pending, not laid out"
        dialog.accept()
        assert dialog.result_treatment is None and "nessuna via termica entra" in dialog.message.text()
        # Negative: fields the writer accepts are taken by OK at once, without waiting.
        dialog.via_diameter.setValue(0.5)
        dialog.accept()
        assert dialog.result_treatment is not None
    finally:
        dialog.deleteLater()


# ── F6-4: overrides of the land on its copy and its vias ──────────────────

def _ep_with_overrides(overrides):
    """A QFN-like package whose EP «9» carries `overrides`, with one centred via and the back copy."""
    pins = [PinSpec("1", -2.0, 0.0, 0.8, 0.3), PinSpec("2", 2.0, 0.0, 0.8, 0.3),
            PinSpec("9", 0.0, 0.0, 2.4, 2.4, shape="rect", overrides=overrides)]
    return PackageGeometry(name="EPOV", family="qfn", body_length_mm=5, body_width_mm=5, pins=pins,
                           exposed_pads=(ExposedPadTreatment("9", paste=PasteWindows(2, 2, coverage=0.65),
                                                             vias=ThermalVias(1, 1, 1.2, 1.2, 0.3, 0.6),
                                                             bottom_land=True),))


def test_the_back_copy_and_the_vias_carry_the_lands_overrides():
    land = LocalOverrides(zone_connect="solid", clearance_mm=0.3, solder_mask_margin_mm=0.05,
                          solder_paste_margin_mm=-0.05)
    footprint = build_package(_ep_with_overrides(land))
    (copy,) = _roles(footprint, "bottom_land")
    vias = _roles(footprint, "thermal_via")
    assert copy.overrides == land
    assert all(via.overrides == LocalOverrides(zone_connect="solid", clearance_mm=0.3) for via in vias)
    text = footprint.render()
    assert len(vias) == 1 and text.count("(zone_connect 2)") == 1 + 1 + 1, "land, copy and the via"
    # Negative: a land without overrides gives copy and vias none, and the file holds no zone token.
    plain = build_package(_ep_with_overrides(None))
    assert all(pad.overrides is None for pad in _roles(plain, "thermal_via") + _roles(plain, "bottom_land"))
    assert "zone_connect" not in plain.render()
    # A land with mask and paste margins only: the vias carry nothing, the copy carries them.
    margins = LocalOverrides(solder_mask_margin_mm=0.05)
    built = build_package(_ep_with_overrides(margins))
    assert all(via.overrides is None for via in _roles(built, "thermal_via"))
    assert _roles(built, "bottom_land")[0].overrides == margins


def test_kicad_keeps_the_overrides_of_the_copy_and_the_vias(tmp_path):
    """kicad-cli 10 `fp upgrade --force` re-saves the footprint with every zone_connect token in place."""
    cli = find_kicad_cli()
    if not cli:
        pytest.skip("KiCad CLI not installed")
    library = tmp_path / "ov.pretty"
    build_package(_ep_with_overrides(LocalOverrides(zone_connect="solid", clearance_mm=0.3))).save(
        str(library / "EPOV.kicad_mod"))
    done = subprocess.run([cli, "fp", "upgrade", "--force", str(library)], capture_output=True, timeout=300,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert done.returncode == 0, done.stderr
    saved = (library / "EPOV.kicad_mod").read_text(encoding="utf-8")
    assert saved.count("(zone_connect 2)") == 3 and len(re.findall(r"\(clearance 0\.3\)", saved)) == 3


# ── F6-5: slivers left out, asked windows kept ────────────────────────────

def test_a_window_reduced_below_the_stencil_area_ratio_is_left_out_and_counted():
    """1.47 x 1.55 mm window, a 2 x 2 via cluster under it: the old scan wrote a ~0.21 x 0.22 mm sliver."""
    case = ("rect", 5.0, 5.0, ExposedPadTreatment("5", paste=PasteWindows(1, 1, window_x_mm=1.47, window_y_mm=1.55,
                                                                          gap_mm=0.0),
                                                  vias=ThermalVias(2, 2, 0.4, 0.4, 0.2, 0.35)))
    old = _old_layout(*case)
    assert len(old.windows) == 1 and window_area_ratio(old.windows[0].size_x, old.windows[0].size_y) \
        < STENCIL_AREA_RATIO_MIN
    new = exposed_pad_layout(*case)
    assert new.windows == () and new.omitted_windows == new.unprintable_windows == 1
    # Negative: the same window reduced only a little (vias farther apart) is kept.
    wide = ("rect", 5.0, 5.0, replace(case[3], vias=ThermalVias(2, 2, 1.4, 1.4, 0.2, 0.35)))
    kept = exposed_pad_layout(*wide)
    assert len(kept.windows) == 1 and kept.reduced_windows == 1 and kept.unprintable_windows == 0


def test_a_window_at_the_asked_size_is_kept_whatever_its_area_ratio():
    """0.2 mm windows asked (area ratio 0.5): the user's size is written; reduced to the same size it is not."""
    asked = exposed_pad_layout("rect", 2.0, 2.0, ExposedPadTreatment(
        "5", paste=PasteWindows(2, 2, window_x_mm=0.2, window_y_mm=0.2, gap_mm=0.5)))
    assert window_area_ratio(0.2, 0.2) < STENCIL_AREA_RATIO_MIN
    assert len(asked.windows) == 4 and asked.unprintable_windows == 0


def test_the_dialog_summary_names_the_windows_left_out_for_the_stencil(qapp):
    from kicadgen.gui.footprint_pad_dialogs import ExposedPadDialog
    land = PinSpec("5", 0.0, 0.0, 7.0, 4.0, shape="roundrect")
    treatment = ExposedPadTreatment("5", paste=PasteWindows(3, 5, coverage=0.7),
                                    vias=ThermalVias(4, 6, 1.1, 0.9, 0.3, 0.6))
    layout = exposed_pad_layout("roundrect", 7.0, 4.0, treatment)
    assert layout.windows and layout.unprintable_windows > 0, "some windows kept, some slivers left out"
    dialog = ExposedPadDialog(None, lambda text: text, "5", [land], treatment, lambda _t: "")
    try:
        assert f"{layout.unprintable_windows} finestre ridotte sotto il minimo stampabile" in dialog.summary.text()
        dialog.vias_group.setChecked(False)
        dialog.flush_pending()
        assert "sotto il minimo stampabile" not in dialog.summary.text(), "no via, no sliver"
    finally:
        dialog.deleteLater()
