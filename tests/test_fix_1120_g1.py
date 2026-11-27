"""@brief Defects of the 2026-11-20 real run fixed in the main window (agent G1).

HANDOFF «RIPRESA 20/11», ESITO AGENTE A / ESITO AGENTE B. Each rule has a
positive and a negative case that differ structurally:

1. Ctrl+D / Ctrl+V on package pads: the copy moves by whole grid steps along
   the diagonal, starting past the copied group's own enclosing box plus the
   copper clearance (`pin_header.MIN_PAD_GAP_MM`), further only when that
   place is taken. A THT pad wider than the step lands clear of its source by
   at least the clearance (positive); a small SMD pad still lands one step
   away (negative); a whole pin grid is copied beside the field, never into
   it. Copies of lands sharing one number share one new number (review G1,
   finding 3); copies that overlap each other wherever they go are refused
   once, before any search, with the reason.
4. A click on a castellated pad names the free remedy (contact type) before
   the paid one (a new analysis).
5. The KiCad gate is computed again when the STEP currency row comes or goes.
6. The «rigeneralo (F5)» remedy is named only while F5 can run; otherwise the
   reason it cannot and that reason's own way out.
7. (b) driven through the REAL `_on_extracted`.
3. The IPC-7351 level tooltip follows the interface language.
5. A STEP scene without terminal numbers names the remedy (regenerate).
6. A click on a pad that cannot be selected says why in the status bar;
   a click on the background or on a selectable pad says nothing of it.
9. The IPC-7351 SMD calculation is not offered for a package whose declared
   pads are all through-hole; a package with one surface land keeps it.
(a) A check run over a STEP the current data would not build carries a row
    saying so; a STEP built from the current data carries none.
(b) An inventory relaunch on a base rebuilt from the fields keeps the
    project's document facts; a real extraction still settles its own.
No AI, no network, no FreeCAD, no kicad-cli.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QPointF, Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402

from kicadgen.core.package_geometry import (PackageGeometry, PinSpec, copper_separation,  # noqa: E402
                                            pad_copper_shape)
from kicadgen.generators.pin_header import MIN_PAD_GAP_MM  # noqa: E402
from test_footprint_pad_drag import CTRL, PINS, _show, top, vp  # noqa: E402


def _package(pins, **fields):
    return PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(pins), **fields)


#: Two through-hole pads 1.8 mm across, 5.08 mm apart: wider than the 1 mm
#: step the hidden grid gives (`_footprint_paste_step`).
THT = [PinSpec("1", -2.54, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0),
       PinSpec("2", 2.54, 0.0, 1.8, 1.8, pad_type="thru_hole", shape="circle", drill_mm=1.0)]


@pytest.fixture
def toasts(monkeypatch):
    """Record the footprint tab's toasts as (title, body) instead of showing them."""
    def install(window):
        window.toasts = []
        monkeypatch.setattr(window, "_draw_feedback_toast",
                            lambda title, body: window.toasts.append((title, body)))
        return window
    return install


def _numbers(window):
    return [pin.number for pin in window.package_geometry.pins]


def _min_separation(window, number):
    """Smallest copper gap, mm, between pad `number` and every other pad (top view)."""
    seen = window.package_geometry.pins_seen_from_top()
    pad = next(p for p in seen if p.number == number)
    return min(copper_separation(pad_copper_shape(pad), pad_copper_shape(other))
               for other in seen if other is not pad)


# ── 1. Ctrl+D / Ctrl+V clear the copied pads' own copper ────────────────

def _clearance_to_others(window, numbers):
    """Smallest copper gap, mm, between the pads `numbers` and every pad NOT in `numbers` (top view)."""
    seen = window.package_geometry.pins_seen_from_top()
    mine = [p for p in seen if p.number in numbers]
    others = [p for p in seen if p.number not in numbers]
    return min(copper_separation(pad_copper_shape(a), pad_copper_shape(b)) for a in mine for b in others)


def test_a_duplicated_tht_pad_wider_than_the_step_lands_clear_of_copper(window, qapp, monkeypatch, toasts):
    window = toasts(_show(window, qapp, monkeypatch, _package(THT)))
    step = window._footprint_paste_step()[0]
    assert step < 1.8, "the pad is wider than one grid step: one step would overlap"
    window._select_footprint_pad(0)
    window.preview_view.setFocus()
    QTest.keyClick(window.preview_view, Qt.Key.Key_D, CTRL)
    assert _numbers(window) == ["1", "2", "3"] and window.toasts == []
    x, y = top(window)["3"]
    multiple = round((x + 2.54) / step)
    assert multiple >= 2 and (x, y) == (round(-2.54 + multiple * step, 3), round(multiple * step, 3)), \
        "a whole number of grid steps along the same diagonal"
    assert _min_separation(window, "3") >= MIN_PAD_GAP_MM - 1e-6, "the copy keeps the copper clearance"
    # The nearest such place: past the pad's own box (1.8 mm) plus the
    # clearance (0.2 mm), snapped up to the 1 mm grid.
    assert multiple == 2


def test_a_wide_tht_pad_is_copied_at_least_the_clearance_away(window, qapp, monkeypatch, toasts):
    """Review G1, finding 1: a 2.8 mm pad on a 1 mm grid ended 0.028 mm from its source (first node not touching)."""
    wide = [PinSpec("1", 0.0, 0.0, 2.8, 2.8, pad_type="thru_hole", shape="circle", drill_mm=1.2)]
    window = toasts(_show(window, qapp, monkeypatch, _package(wide)))
    step = window._footprint_paste_step()[0]
    assert window._duplicate_package_pads([0]) and window.toasts == []
    x, y = top(window)["2"]
    source = next(p for p in window.package_geometry.pins_seen_from_top() if p.number == "1")
    multiple = round((x - source.x_mm) / step)
    assert _min_separation(window, "2") >= MIN_PAD_GAP_MM - 1e-6
    # Past the pad's own box plus the clearance: ceil((2.8 + 0.2) / 1) = 3
    # steps; two steps (the first node where the copper does not touch) is
    # what the defect gave.
    assert multiple == 3 and (y - source.y_mm) == pytest.approx(3 * step)


def _pin_grid(rows, columns, pitch, size):
    """A rows x columns field of round THT pads at `pitch` mm, numbered row by row."""
    return [PinSpec(str(r * columns + c + 1), round(c * pitch, 4), round(r * pitch, 4), size, size,
                    pad_type="thru_hole", shape="circle", drill_mm=1.0)
            for r in range(rows) for c in range(columns)]


def test_a_copied_pin_grid_lands_beside_the_field_never_inside_it(window, qapp, monkeypatch, toasts):
    """Review G1, finding 1: a 10x10 grid at 2.54 mm had its copies slotted 0.054 mm between the pads."""
    window = toasts(_show(window, qapp, monkeypatch, _package(_pin_grid(10, 10, 2.54, 1.7))))
    seen = window.package_geometry.pins_seen_from_top()
    field = (min(p.x_mm for p in seen) - 0.85, min(p.y_mm for p in seen) - 0.85,
             max(p.x_mm for p in seen) + 0.85, max(p.y_mm for p in seen) + 0.85)
    assert window._duplicate_package_pads(list(range(100))) and window.toasts == []
    added = [str(n) for n in range(101, 201)]
    assert _numbers(window)[100:] == added
    copies = [p for p in window.package_geometry.pins_seen_from_top() if p.number in added]
    # The whole pad field moves with each edit (estimated body centre), so
    # the original field is located again from its own pads.
    originals = [p for p in window.package_geometry.pins_seen_from_top() if p.number not in added]
    shift = (originals[0].x_mm - seen[0].x_mm, originals[0].y_mm - seen[0].y_mm)
    box = (field[0] + shift[0], field[1] + shift[1], field[2] + shift[0], field[3] + shift[1])
    inside = [p.number for p in copies if box[0] < p.x_mm < box[2] and box[1] < p.y_mm < box[3]]
    assert inside == [], "no copy inside the original field"
    assert _clearance_to_others(window, set(added)) >= MIN_PAD_GAP_MM - 1e-6


def test_one_pad_of_a_pin_grid_is_copied_clear_of_every_pad(window, qapp, monkeypatch, toasts):
    """Same grid, ONE pad: its group box is small, so the search walks on until the copper clearance holds."""
    window = toasts(_show(window, qapp, monkeypatch, _package(_pin_grid(10, 10, 2.54, 1.7))))
    assert window._duplicate_package_pads([0]) and window.toasts == []
    assert _min_separation(window, "101") >= MIN_PAD_GAP_MM - 1e-6


def test_pasted_tht_pads_never_land_on_an_earlier_paste(window, qapp, monkeypatch, toasts):
    window = toasts(_show(window, qapp, monkeypatch, _package(THT)))
    window._select_footprint_pad(0)
    window._copy_package_pads([0])
    assert window._paste_footprint_drawings() and window._paste_footprint_drawings()
    assert _numbers(window) == ["1", "2", "3", "4"] and window.toasts == []
    assert _min_separation(window, "3") >= MIN_PAD_GAP_MM - 1e-6
    assert _min_separation(window, "4") >= MIN_PAD_GAP_MM - 1e-6
    assert top(window)["3"] == (-0.54, 2.0) and top(window)["4"] == (1.46, 4.0)


def test_a_small_smd_pad_is_still_duplicated_one_step_away(window, qapp, monkeypatch, toasts):
    """Negative: a pad whose own box plus the clearance fits one step lands exactly where it always did."""
    window = toasts(_show(window, qapp, monkeypatch, _package(PINS)))
    window._select_footprint_pad(0)
    window._duplicate_package_pads([0])
    step = window._footprint_paste_step()[0]
    assert top(window)["5"] == (round(-3.0 + step, 3), round(-2.0 + step, 3)) and window.toasts == []
    assert _min_separation(window, "5") >= MIN_PAD_GAP_MM - 1e-6


# CONTRACT CHANGED (review G1 of 2026-11-20, finding 3): the two lands of
# one number used to be copied with two numbers and refused («pad
# sovrapposti tra i pin 6 e 7»); they now share one new number and copy.
def test_lands_of_one_number_are_copied_as_one_new_pin(window, qapp, monkeypatch, toasts):
    """Two lands of ONE number overlap by design (one pin): their copies share one new number and stay legal."""
    lands = [PinSpec("5", 0.0, 5.0, 2.0, 1.0), PinSpec("5", 0.8, 5.0, 1.0, 1.0)]
    window = toasts(_show(window, qapp, monkeypatch, _package(PINS + lands)))
    assert window._duplicate_package_pads([4, 5]) and window.toasts == []
    assert _numbers(window) == ["1", "2", "3", "4", "5", "5", "6", "6"]
    assert _clearance_to_others(window, {"6"}) >= MIN_PAD_GAP_MM - 1e-6


def test_pads_of_different_numbers_keep_different_new_numbers(window, qapp, monkeypatch, toasts):
    """Negative: two pins copied together stay two pins."""
    window = toasts(_show(window, qapp, monkeypatch, _package(PINS)))
    assert window._duplicate_package_pads([0, 1]) and window.toasts == []
    assert _numbers(window)[4:] == ["5", "6"]


def test_copies_that_overlap_each_other_are_refused_once_before_any_search(window, qapp, monkeypatch, toasts):
    """Clipboard records of two DIFFERENT numbers that overlap: no offset can mend it, so no place is tried."""
    from kicadgen.gui import main_window as gui
    window = toasts(_show(window, qapp, monkeypatch, _package(PINS)))
    pin_a, pin_b = PinSpec("7", 0.0, 0.0, 2.0, 1.0), PinSpec("8", 0.5, 0.0, 2.0, 1.0)
    window._fp_clipboard.copy([gui._PadClip(pin_a, 0.0, 6.0, 0.0), gui._PadClip(pin_b, 0.5, 6.0, 0.0)])
    tried = []
    monkeypatch.setattr(gui._CopperField, "clears", lambda self, *a: tried.append(a) or True)
    before = _numbers(window)
    undo = len(window._fp_drawings_undo)
    assert not window._paste_footprint_drawings()
    assert _numbers(window) == before and len(window._fp_drawings_undo) == undo
    assert tried == [], "refused before the offset search"
    assert len(window.toasts) == 1
    title, body = window.toasts[0]
    assert title == "Modifica scartata."
    assert body.startswith("Nessun posto valido per le copie dei pad") and "«Aggiungi pad»" in body
    assert "le copie dei pad 7 e 8 si sovrapporrebbero tra loro" in body


def test_copies_apart_from_each_other_go_to_the_search(window, qapp, monkeypatch, toasts):
    """Negative of the previous: the same two records apart are pasted."""
    from kicadgen.gui import main_window as gui
    window = toasts(_show(window, qapp, monkeypatch, _package(PINS)))
    pin_a, pin_b = PinSpec("7", 0.0, 0.0, 2.0, 1.0), PinSpec("8", 3.0, 0.0, 2.0, 1.0)
    window._fp_clipboard.copy([gui._PadClip(pin_a, 0.0, 6.0, 0.0), gui._PadClip(pin_b, 3.0, 6.0, 0.0)])
    assert window._paste_footprint_drawings() and window.toasts == []
    assert len(_numbers(window)) == 6


def test_copying_pads_validates_the_package_a_fixed_number_of_times(window, qapp, monkeypatch, toasts):
    """Review G1, finding 2: 400 pads took 49.6 s on the GUI thread (one full validation per pad per place).

    Structural, not timed: the number of whole-package validations
    (`pins_seen_from_top`) a copy costs does not grow with the pads copied.
    """
    import time
    calls = {}
    original = PackageGeometry.pins_seen_from_top

    def counted(self):
        calls["n"] = calls.get("n", 0) + 1
        return original(self)

    monkeypatch.setattr(PackageGeometry, "pins_seen_from_top", counted)
    window = toasts(window)
    per_count = {}
    for count in (20, 100, 400):
        window = _show(window, qapp, monkeypatch, _package(_pin_grid(count // 20, 20, 2.54, 1.7)))
        calls["n"] = 0
        started = time.perf_counter()
        assert window._duplicate_package_pads(list(range(count))) and window.toasts == []
        print(f"duplicate {count} pads: {time.perf_counter() - started:.3f} s, "
              f"{calls['n']} package validations")
        per_count[count] = calls["n"]
    assert per_count[400] == per_count[100] == per_count[20], per_count


def test_a_pad_array_validates_the_package_a_fixed_number_of_times(window, qapp, monkeypatch):
    """Review of G1b, M1: «Crea serie…» validated the whole package once per array cell
    (a 10x10 array on 400 pads froze the GUI for seconds). Structural twin of the copy
    test: a 2x2 and a 6x6 array cost the same number of whole-package validations."""
    from kicadgen.core.pad_numbering import ARRAY_ALONG_ROWS
    calls = {}
    original = PackageGeometry.pins_seen_from_top

    def counted(self):
        calls["n"] = calls.get("n", 0) + 1
        return original(self)

    monkeypatch.setattr(PackageGeometry, "pins_seen_from_top", counted)
    window = _show(window, qapp, monkeypatch, _package(_pin_grid(1, 20, 2.54, 1.7)))
    per_size = {}
    for size in (4, 36):
        calls["n"] = 0
        # One column going down, where the 1x20 row leaves the space free.
        spec = {"rows": size, "columns": 1, "pitch_x": 2.54, "pitch_y": 2.54,
                "scheme": ARRAY_ALONG_ROWS, "start": 100, "prefix": ""}
        pins = window._pad_array_pins(0, spec)
        assert len(pins) == 20 + size - 1
        per_size[size] = calls["n"]
    assert per_size[4] == per_size[36], per_size


# ── 3. The IPC level tooltip follows the language ───────────────────────

def test_the_ipc_level_tooltip_is_translated_and_follows_a_language_change(window):
    italian = window.combo_ipc_level.toolTip()
    assert italian == window.IPC_LEVEL_TOOLTIP
    window._on_language_changed(window.language_combo.findData("en"))
    try:
        english = window.combo_ipc_level.toolTip()
        assert english == window.i18n.text(window.IPC_LEVEL_TOOLTIP) and english != italian
    finally:
        window._on_language_changed(window.language_combo.findData("it"))
    assert window.combo_ipc_level.toolTip() == italian, "back in Italian, not left in English"


# ── 5. A scene without terminal numbers names the remedy ────────────────

def _probe_terminals(declared):
    return {"terminals": {"found": [] if not declared else ["1"], "hidden": [],
                          "missing": ["1"] if not declared else [], "declared": declared}}


def test_a_scene_that_declares_no_terminal_names_the_regeneration(window, monkeypatch):
    monkeypatch.setattr(window, "_freecad_available", True)
    monkeypatch.setattr(window, "_regen_3d_command_enabled", lambda: True)
    text = window._cross_probe_message("symbol", ["1"], _probe_terminals(False))
    assert "non dichiara il numero dei terminali" in text and "rigeneralo (F5)" in text
    # Negative: a scene that declares its terminals highlights them, no remedy.
    text = window._cross_probe_message("symbol", ["1"], _probe_terminals(True))
    assert "terminali 1 evidenziati" in text and "rigeneralo" not in text


def test_without_freecad_the_scene_sentence_names_freecad_not_a_dead_f5(window, monkeypatch):
    """Review G1, finding 6: F5 does nothing without FreeCAD."""
    monkeypatch.setattr(window, "_freecad_available", False)
    monkeypatch.setattr(window, "_regen_3d_command_enabled", lambda: True)
    text = window._cross_probe_message("symbol", ["1"], _probe_terminals(False))
    assert "FreeCAD non è installato: installalo" in text and "rigeneralo (F5)" not in text


def test_without_a_documented_body_the_scene_sentence_names_that_reason(window, monkeypatch):
    """Review G1, finding 6: F5 is off without documented body dimensions; the reason carries its way out."""
    monkeypatch.setattr(window, "_freecad_available", True)
    monkeypatch.setattr(window, "_regen_3d_command_enabled", lambda: False)
    monkeypatch.setattr(window, "_missing_body_reason", lambda: "Modello STEP non disponibile: X. Fai Y.")
    text = window._cross_probe_message("symbol", ["1"], _probe_terminals(False))
    assert "ora non si può rigenerare. Modello STEP non disponibile: X. Fai Y." in text
    assert "rigeneralo (F5)" not in text
    # Negative: the command off for no body reason (a generation running)
    # keeps the ordinary sentence: the model being built declares them.
    monkeypatch.setattr(window, "_missing_body_reason", lambda: "")
    assert "rigeneralo (F5)" in window._cross_probe_message("symbol", ["1"], _probe_terminals(False))


# ── 6. A click on a pad that cannot be selected says why ────────────────

def _castellated_shown(window, qapp, monkeypatch):
    from test_contact_style import dev_kit
    from kicadgen.generators.castellated_module import CONTACT_HALF_HOLE, pad_positions
    from kicadgen.gui import main_window as gui
    params = dev_kit(CONTACT_HALF_HOLE)
    monkeypatch.setattr(window, "_draw_preview", lambda *_a, **_k: window._draw_preview_castellated(params))
    # As `_show`: the footprint tab is enabled only after an acquisition.
    window._acquisition_completed = True
    window._set_acquisition_tabs_enabled(True)
    window.resize(1400, 900)
    window.show()
    qapp.processEvents()
    window.tabs.setCurrentIndex(gui.TAB_PREVIEW)
    qapp.processEvents()
    window._draw_preview_castellated(params)
    view = window.preview_view
    view.auto_fit = False
    view.resetTransform()
    view.scale(1.0, 1.0)
    view.centerOn(0, 0)
    qapp.processEvents()
    return next(iter(pad_positions(params)))


def _click_at(window, pos):
    viewport = window.preview_view.viewport()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pos)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pos)


def test_a_click_on_a_castellated_pad_says_why_nothing_is_selected(window, qapp, monkeypatch):
    first = _castellated_shown(window, qapp, monkeypatch)
    view = window.preview_view
    pad = view.mapFromScene(QPointF(first.x * 20.0, first.y * 20.0))
    window.statusBar().clearMessage()
    _click_at(window, pad)
    qapp.processEvents()
    message = window.statusBar().currentMessage()
    assert message.startswith(f"Pad {first.number}:") and "modulo castellato" in message
    # CONTRACT CHANGED (review G1 of 2026-11-20, finding 4): the free remedy
    # (the contact type, no AI) is named first, the paid analysis second.
    free = message.find("«Tipo contatto (tutti i lati)»")
    assert free != -1 and "senza analisi AI" in message
    assert free < message.find("ripeti l'analisi")
    assert window.combo_contact_style_3d.isEnabled(), "the named command is there to use"
    assert window._fp_selected_pads() == [], "what is selectable did not change"
    # Negative: a click on the empty background far from every pad says nothing.
    window.statusBar().clearMessage()
    _click_at(window, view.mapFromScene(QPointF(0.0, 0.0)))
    qapp.processEvents()
    assert window.statusBar().currentMessage() == ""


def test_a_click_on_a_selectable_package_pad_selects_it_and_explains_nothing(window, qapp, monkeypatch):
    """Negative of the class: a pad that CAN be selected is selected, no «not selectable» sentence."""
    window = _show(window, qapp, monkeypatch, _package(PINS))
    window.statusBar().clearMessage()
    _click_at(window, vp(window, -3, -2))
    qapp.processEvents()
    assert window._fp_selected_pads() == [0]
    assert "non si selezion" not in window.statusBar().currentMessage()
    assert window._unselectable_pad_click_text(vp(window, -3, -2)) == ""


def test_a_pin_grid_land_names_its_own_editor(window, qapp, monkeypatch):
    """The same class for a pin header's lands: generated from the grid, edited with a right click."""
    from kicadgen.generators.pin_header import PinHeaderParams
    from kicadgen.gui.footprint_view import PAD_KEY_ROLE
    window._last_params = PinHeaderParams(rows=1, cols=3, pitch=2.54)
    window._draw_preview()
    item = next(i for i in window.preview_scene.items() if i.data(PAD_KEY_ROLE) == "header:2")
    centre = window.preview_view.mapFromScene(item.sceneBoundingRect().center())
    text = window._unselectable_pad_click_text(centre)
    assert text.startswith("Pad 2:") and "Clic destro sul pad" in text


# ── 9. No SMD land calculation for a through-hole-only package ──────────

def test_a_through_hole_only_package_is_not_offered_the_smd_land_calculation(window, monkeypatch):
    shown = []
    monkeypatch.setattr(window, "_run_modal", lambda dialog: shown.append(dialog) or 0)
    window.package_geometry = _package(THT)
    window._refresh_ipc_panel()
    assert window.label_ipc_status.text().startswith("Non si applica: tutti i pad")
    # Own state, not the tab's (the footprint tab waits for an acquisition here).
    group = window.fp_ipc_group
    assert not window.combo_ipc_level.isEnabledTo(group) and not window.btn_ipc_audit.isEnabledTo(group)
    assert not window.btn_ipc_apply.isEnabled() and window.btn_ipc_apply.toolTip().startswith("Non si applica")
    assert "Forma dei terminali non dichiarata" not in window.label_ipc_status.text()
    window._show_ipc_audit()
    assert shown == [], "no dialog asking for an SMD terminal form"


@pytest.mark.parametrize("surface", ["smd", "connect"])
def test_one_surface_land_keeps_the_calculation(window, monkeypatch, surface):
    """Negative: a mixed part (THT pins and one surface land) is still a candidate, as before."""
    shown = []
    monkeypatch.setattr(window, "_run_modal", lambda dialog: shown.append(dialog) or 0)
    window.package_geometry = _package(THT + [PinSpec("3", 0.0, 4.0, 2.0, 1.0, pad_type=surface)])
    window._refresh_ipc_panel()
    group = window.fp_ipc_group
    assert window.combo_ipc_level.isEnabledTo(group) and window.btn_ipc_audit.isEnabledTo(group)
    assert "non ancora disponibili in questa versione" in window.label_ipc_status.text()
    window._show_ipc_audit()
    assert len(shown) == 1


# ── (a) The check says when the STEP is not the current data's ──────────

def test_a_check_over_a_stale_step_carries_a_row_saying_so(window, monkeypatch, tmp_path):
    from test_generated_files_alignment import _enable_3d, _project
    from test_kicad_guided_tab import FILE_READ, IMPORT_3D, OK, READ, REQUIRED_ROWS, Script, finished, wait_idle
    from tests.qt_fixtures import use_real_kicad_check
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.information", lambda *a, **k: None)
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.warning", lambda *a, **k: None)
    _project(window, monkeypatch, tmp_path)
    _enable_3d(window)
    window._regenerate_3d()
    use_real_kicad_check(window)
    Script(monkeypatch, finished(OK, READ, FILE_READ, REQUIRED_ROWS[2], IMPORT_3D))
    code = window.STEP_CURRENCY_CHECK_CODE

    def rows():
        return [r for r in window.kicad_check_panel.results if r.code == code]

    # Negative: a STEP built from the current data -- no row.
    window._refresh_output_actions()
    assert window._step_alignment_block() is None
    assert window._verify_component()
    wait_idle(window)
    assert rows() == []
    # Positive: the body changes after the STEP was built (as an inventory
    # relaunch does): the gate says «step_body» and the outcome on screen
    # now carries the row, with the gate's own reason and remedy.
    window.field_body_height.setValue(4.0)
    window._refresh_output_actions()
    block = window._step_alignment_block()
    assert block is not None and block[0] == "step_body"
    assert [(r.status, r.detail) for r in rows()] == [("WARN", block[1])]
    assert "Rigenera il modello STEP" in rows()[0].detail
    # A new run over the same stale STEP keeps saying it.
    assert window._verify_component()
    wait_idle(window)
    assert len(rows()) == 1 and window._kicad_check_state() != "ok"
    # Regenerated: the row goes away with the cause.
    window._regenerate_3d()
    window._refresh_output_actions()
    assert window._step_alignment_block() is None and rows() == []


@pytest.mark.parametrize("changed", [True, False])
def test_the_kicad_gate_follows_the_step_currency_row(window, monkeypatch, changed):
    """Review G1, finding 5: the row is synced AFTER the gate; a row that came or went recomputes it.

    Positive (the row changed): the gate runs again, once. Negative (no
    change, the common refresh): it is not recomputed a second time.
    """
    gates = []
    monkeypatch.setattr(window, "_sync_step_currency_row", lambda: changed)
    monkeypatch.setattr(window, "_refresh_kicad_command_gate", lambda: gates.append(1))
    window._refresh_output_actions()
    assert gates == ([1] if changed else [])


def test_the_step_currency_sync_says_whether_the_outcome_changed(window, monkeypatch):
    """The return value the gate refresh relies on: True only when the row was replaced."""
    from kicadgen.services.component_check import Check
    panel = window.kicad_check_panel
    replaced = []
    monkeypatch.setattr(panel, "is_running", lambda: False)
    monkeypatch.setattr(panel, "verdict_key", "x", raising=False)
    monkeypatch.setattr(panel, "replace_checks", lambda code, rows: replaced.append(rows))
    row = Check("WARN", "t", "d", code=window.STEP_CURRENCY_CHECK_CODE)
    monkeypatch.setattr(panel, "results", [], raising=False)
    monkeypatch.setattr(window, "_step_currency_checks", lambda: [row])
    assert window._sync_step_currency_row() is True and replaced == [[row]]
    monkeypatch.setattr(panel, "results", [row], raising=False)
    assert window._sync_step_currency_row() is False and len(replaced) == 1


# ── (b) A synthesised relaunch base keeps the project's document facts ──

def _document_facts(window):
    return (window._pin_numbers_printed, list(window._convention_pinout), window._side_numbering_key,
            window._pads_kept_blocked, list(window._extraction_questions))


def _seed_document_facts(window):
    window._pin_numbers_printed = False
    window._convention_pinout = [{"pin": "1", "name": "GND"}, {"pin": "2", "name": "3V3"}]
    window._side_numbering_key = "side_numbering:abc"
    window._pads_kept_blocked = True
    window._extraction_questions = [{"key": "body_height:x", "field": "body_height_mm", "text": "?",
                                     "options": [{"value": "a", "label": "A"}], "evidence": None}]


def test_a_relaunch_on_a_base_rebuilt_from_the_fields_keeps_the_document_facts(window, monkeypatch):
    """The chain of defect (b): `_on_reconciled` -> `_on_extracted` -> `_review_extraction_questions`."""
    from types import SimpleNamespace
    from kicadgen.services.datasheet_extractor import ExtractedParams
    _seed_document_facts(window)
    before = _document_facts(window)
    seen = []
    monkeypatch.setattr(window, "_analysis_result_is_current", lambda: True)
    monkeypatch.setattr(window, "_on_extracted",
                        lambda params: seen.append(window._review_extraction_questions(params)))
    window._relaunch_base_synthesized = True
    window._last_extracted = ExtractedParams(layout="castellated", castellated_sides=[], name="X",
                                             description="", tags="", confidence="low", notes="",
                                             components_3d=[], body_length_mm=20.0, body_width_mm=10.0)
    report = SimpleNamespace(components=[], calibration={}, warnings=[], overlay_png=None, photo_png=None)
    window._on_reconciled(report)
    assert len(seen) == 1 and seen[0][1] is False
    assert _document_facts(window) == before, "the base rebuilt from the fields is no reading"
    assert window._applying_synthesized_relaunch is False, "scoped to that apply only"


def test_a_real_extraction_still_settles_its_own_document_facts(window):
    """Negative: outside a synthesised relaunch the analysis states its own facts, as before."""
    from kicadgen.services.datasheet_extractor import ExtractedParams
    _seed_document_facts(window)
    window._relaunch_base_synthesized = True  # left on by an earlier relaunch: not this apply
    params = ExtractedParams(layout="castellated", castellated_sides=[], name="X", description="", tags="",
                             confidence="low", notes="", components_3d=[], body_length_mm=20.0,
                             body_width_mm=10.0)
    params.pin_numbers_printed = True
    window._review_extraction_questions(params)
    assert window._pin_numbers_printed is True and window._convention_pinout == []
    assert window._side_numbering_key is None and window._pads_kept_blocked is False
    assert window._extraction_questions == []


def _relaunch_through_the_real_apply(window, monkeypatch, base, synthesized):
    """Run `_on_reconciled` with the REAL `_on_extracted` on `base`; return the errors it reported."""
    from types import SimpleNamespace
    errors = []
    monkeypatch.setattr(window, "_analysis_result_is_current", lambda: True)
    monkeypatch.setattr(window, "_on_extract_error", lambda message, **_k: errors.append(str(message)))
    window._relaunch_base_synthesized = synthesized
    window._last_extracted = base
    report = SimpleNamespace(components=[], calibration={"proposal_count": 0}, warnings=[], overlay_png=None,
                             photo_png=None)
    window._on_reconciled(report)
    return errors


def test_a_synthesised_relaunch_through_the_real_apply_keeps_the_document_facts(window, monkeypatch):
    """Review G1, finding 7: the whole chain, `_on_reconciled` -> real `_on_extracted` -> `_apply_extracted_result`."""
    from types import SimpleNamespace
    _seed_document_facts(window)
    before = _document_facts(window)
    # The base a relaunch builds after a restart: from the bundle and the fields.
    base = window._relaunch_base_params(SimpleNamespace(body_length_mm=20.0, body_width_mm=10.0, photo_path=None))
    errors = _relaunch_through_the_real_apply(window, monkeypatch, base, synthesized=True)
    assert errors == [], "the apply ran to its end"
    assert "Inventario rilanciato" in str(window._last_extracted.notes), "the relaunch was applied"
    assert _document_facts(window) == before, "the base rebuilt from the fields is no reading"
    assert window._applying_synthesized_relaunch is False


def test_a_relaunch_on_a_real_extraction_through_the_real_apply_settles_its_facts(window, monkeypatch):
    """Twin: the base is a real extraction of this session, which states its own document facts."""
    from types import SimpleNamespace
    _seed_document_facts(window)
    base = window._relaunch_base_params(SimpleNamespace(body_length_mm=20.0, body_width_mm=10.0, photo_path=None))
    base.pin_numbers_printed = True
    errors = _relaunch_through_the_real_apply(window, monkeypatch, base, synthesized=False)
    assert errors == []
    assert "Inventario rilanciato" in str(window._last_extracted.notes)
    assert window._pin_numbers_printed is True and window._convention_pinout == []
    assert window._side_numbering_key is None and window._pads_kept_blocked is False
    assert window._extraction_questions == []
