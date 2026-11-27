"""@brief A renumbered pad keeps its pin name: symbol, files, recovery and the pad tools (review 2026-11-19).

Project invariant: the symbol pins are exactly the footprint pads, and a pin
name never silently lands on another pad. The footprint editor can now add,
delete and renumber package pads; the review of that work found the classes
pinned here:

- H1: `self.pinout` (and the user's / analysis's pin names) is keyed by the
  APPLIED footprint's numbers. What the symbol editor or the pinout table
  hands back while a renumbering is pending is brought back to them, so the
  footprint's «Applica» renames it once; a swap is a permutation, which a
  number-SET comparison never sees, so the pin-pad gate compares numbers per
  pad place;
- M1: the symbol file and the component check pair with the .kicad_mod on
  disk (applied numbering), never with the unapplied draft;
- M3: an unapplied symbol draft numbered for other pads is not rebased by
  number onto pads that now carry those numbers;
- H2: a crash draft with added / deleted / renumbered pads is recovered when
  it belongs to the open package (`_package_identity`), else kept and said;
- M2, L1, L2, L3: the «Aggiungi pad» template, exotic digits in the natural
  order, a renumber session across a package replacement, the analysis names
  and the log line of a failed save.

Every rule has a positive and a negative case that differ structurally.
"""
import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from test_footprint_pad_commands import _package, fp, key, numbers, symbol, undo_steps  # noqa: E402,F401
from test_footprint_pad_drag import PINS, click, top, vp  # noqa: E402
from tests.test_footprint_draft import _crash_and_reopen, project  # noqa: E402,F401


def names_by_place(window, rows=None):
    """{(x, y) mm of each pad seen from the top: the name its number has in `rows` (the pinout by default)}."""
    rows = window.pinout if rows is None else rows
    names = {str(row["pin"]): row.get("name") for row in rows}
    return {place: names.get(number) for number, place in top(window).items()}


def swap_pads_1_and_2(window):
    """«Rinumera pad…» twice: the pad at (-3, -2) becomes 2, the pad at (3, -2) becomes 1."""
    window._arm_pad_renumber(2)
    click(window, vp(window, -3, -2))
    window._arm_pad_renumber(1)
    click(window, vp(window, 3, -2))
    key(window, Qt.Key.Key_Escape)
    assert numbers(window) == ["2", "1", "3", "4"]


def rename_in_symbol(window, old_name, new_name):
    """The symbol editor's rows with one pin renamed, as «Applica» hands them over."""
    rows = [dict(row) for row in window.symbol_tab.rows()]
    for row in rows:
        if row["name"] == old_name:
            row["name"] = new_name
    return rows


BEFORE = {(-3.0, -2.0): "A", (3.0, -2.0): "B", (3.0, 2.0): "C", (-3.0, 2.0): "D"}


# ── H1: the pinout is stored in the applied numbering ───────────────────

def test_symbol_applied_during_a_swap_keeps_every_name_on_its_pad(symbol):
    window = symbol
    assert names_by_place(window) == BEFORE
    swap_pads_1_and_2(window)
    window._refresh_symbol_tab()
    window._apply_symbol_pinout(rename_in_symbol(window, "C", "C2"))
    # Stored with the APPLIED numbers: pad 1 is still the one at (-3, -2).
    assert {row["pin"]: row["name"] for row in window.pinout} == {"1": "A", "2": "B", "3": "C2", "4": "D"}
    assert window.apply_footprint_draft()
    assert names_by_place(window) == {**BEFORE, (3.0, 2.0): "C2"}, "one rename, not two"


def test_the_pad_tooltip_names_the_pin_of_that_pad_during_a_renumbering(symbol):
    window = symbol
    assert window._pad_tooltip("1") == "Pin 1: A"
    swap_pads_1_and_2(window)
    assert window._pad_tooltip("1") == "Pin 1: B", "pad 1 of the draft is B's pad"
    assert window._pad_tooltip("2") == "Pin 2: A"
    window.discard_footprint_draft()
    assert numbers(window) == ["1", "2", "3", "4"]
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "11")
    window._add_package_pad_at(0.0, 4.0, edit=False)
    window._select_footprint_pad(4)
    window._fp_property_committed("number", "4")       # a NEW pad takes the freed number
    assert window._pad_tooltip("11") == "Pin 11: D"
    assert window._pad_tooltip("4") == "Pin 4", "the new pad 4 is not D's pad"


def test_a_three_pad_cycle_is_renamed_once(symbol):
    window = symbol
    window._arm_pad_renumber(2)
    click(window, vp(window, -3, -2))           # 1 -> 2
    window._arm_pad_renumber(3)
    click(window, vp(window, 3, -2))            # 2 -> 3
    window._arm_pad_renumber(1)
    click(window, vp(window, 3, 2))             # 3 -> 1
    key(window, Qt.Key.Key_Escape)
    assert numbers(window) == ["2", "3", "1", "4"]
    window._refresh_symbol_tab()
    window._apply_symbol_pinout(rename_in_symbol(window, "D", "D2"))
    assert window.apply_footprint_draft()
    assert names_by_place(window) == {**BEFORE, (-3.0, 2.0): "D2"}


def test_without_a_renumbering_the_rows_are_stored_as_they_come(symbol):
    """Negative: nothing pending, nothing renamed (the mapping is the identity, not a guess)."""
    window = symbol
    window._apply_symbol_pinout(rename_in_symbol(window, "A", "A2"))
    assert {row["pin"]: row["name"] for row in window.pinout} == {"1": "A2", "2": "B", "3": "C", "4": "D"}


def test_the_pinout_table_edited_during_a_swap_is_stored_in_the_applied_numbering(symbol, monkeypatch):
    from kicadgen.gui import main_window as gui
    window = symbol
    swap_pads_1_and_2(window)
    seen = []

    class FakeDialog:
        def __init__(self, rows, *_args, **_kwargs):
            seen.append({str(row["pin"]): row["name"] for row in rows})
            self.rows = [dict(row, name=row["name"] + "x") if row["pin"] == "1" else dict(row) for row in rows]

        def edited_pinout(self):
            return self.rows

        def primary_names(self):
            return window._primary_pin_names_preference()

    monkeypatch.setattr(gui, "PinoutDialog", FakeDialog)
    monkeypatch.setattr(window, "_run_modal", lambda dialog: gui.QDialog.DialogCode.Accepted)
    monkeypatch.setattr(window.i18n, "retranslate_widgets", lambda dialog: None)
    window._show_pinout_dialog()
    assert seen == [{"1": "B", "2": "A", "3": "C", "4": "D"}], "the table shows the preview's numbers"
    # The pad numbered 1 in the table is the one at (3, -2): B became «Bx», on that pad.
    assert {row["pin"]: row["name"] for row in window.pinout} == {"1": "A", "2": "Bx", "3": "C", "4": "D"}
    assert window.apply_footprint_draft()
    assert names_by_place(window) == {**BEFORE, (3.0, -2.0): "Bx"}


def test_footprint_apply_renames_the_analysis_names_too_and_logs_only_a_saved_rename(symbol, monkeypatch):
    window = symbol
    window._analysis_pin_names = {"1": "A", "2": "B", "3": "C", "4": "D"}
    window._user_pin_names = {"4": "Dx"}
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "11")
    logs = []
    monkeypatch.setattr(window, "_append_log", logs.append)
    monkeypatch.setattr("kicadgen.gui.main_window.QMessageBox.warning", lambda *args, **kwargs: None)
    failing = [True]          # the first save fails, every later one is real
    real_save = window._save_project_config
    monkeypatch.setattr(window, "_save_project_config",
                        lambda force=False: False if failing and failing.pop() else real_save(force=force))
    assert not window.apply_footprint_draft()
    assert not any("rinumerati" in line for line in logs), "a failed save says nothing was renumbered"
    assert window._analysis_pin_names == {"1": "A", "2": "B", "3": "C", "4": "D"}, "put back"
    assert window.apply_footprint_draft()
    assert window._analysis_pin_names == {"1": "A", "2": "B", "3": "C", "11": "D"}
    assert window._user_pin_names == {"11": "Dx"}
    assert any("4 → 11" in line for line in logs)


def test_a_renumbering_onto_a_number_the_pinout_gives_a_padless_pin_is_refused(symbol, monkeypatch):
    window = symbol
    window.pinout = window.pinout + [{"pin": "11", "name": "ORPHAN"}]
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "11")
    warned = []
    monkeypatch.setattr("kicadgen.gui.main_window.QMessageBox.warning",
                        lambda _parent, _title, text: warned.append(text))
    pinout = [dict(row) for row in window.pinout]
    assert not window.apply_footprint_draft()
    assert window.pinout == pinout and window.has_pending_footprint_edits(), "nothing changed"
    assert len(warned) == 1 and "4 → 11" in warned[0] and "11" in warned[0].split("(")[2]


# ── H1: the pin-pad gate sees a permutation ─────────────────────────────

def _expected_records(window):
    _params, host = window._footprint_inputs_now()
    return list(window._footprint_signature_of(host, window._applied_drawings_now(),
                                               window.applied_footprint_anchor())[0])


def test_a_footprint_file_with_two_pad_numbers_swapped_is_refused_by_the_symbol_gate(symbol, monkeypatch):
    window = symbol
    records = _expected_records(window)
    monkeypatch.setattr(window, "_written_footprint_pads", lambda folder=None: records)
    assert window._written_footprint_symbol_mismatch(["1", "2", "3", "4"]) == "", "the file as applied"
    swapped = [(("2" if r[0] == "1" else "1" if r[0] == "2" else r[0]),) + tuple(r[1:]) for r in records]
    monkeypatch.setattr(window, "_written_footprint_pads", lambda folder=None: swapped)
    reason = window._written_footprint_symbol_mismatch(["1", "2", "3", "4"])
    assert "1 → 2" in reason and "2 → 1" in reason, "same number set, other pads: refused"
    assert window.symbol_tab.set_pin_attributes(["1"], electrical_type="input")
    window.symbol_tab.apply()
    assert window.pinout[0].get("electrical_type", "passive") == "passive", "not applied over that file"
    assert window.symbol_tab.has_pending_edits(), "the draft is kept"


# ── M1: the symbol file pairs with the footprint on disk ────────────────

def _export_pins(window):
    _name, pins, _kwargs = window._applied_symbol_export_args()
    return {pin.number: pin.name for pin in pins}


def test_the_symbol_file_keeps_the_applied_numbers_while_a_swap_is_pending(symbol):
    window = symbol
    swap_pads_1_and_2(window)
    assert _export_pins(window) == {"1": "A", "2": "B", "3": "C", "4": "D"}
    assert window._symbol_pad_mismatch() == ""
    assert window.apply_footprint_draft()
    # Negative: once applied, the file follows the new numbers.
    assert _export_pins(window) == {"1": "B", "2": "A", "3": "C", "4": "D"}


def test_the_symbol_file_keeps_the_applied_numbers_while_a_renumber_is_pending(symbol):
    window = symbol
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "11")
    window._refresh_symbol_tab()
    assert _export_pins(window) == {"1": "A", "2": "B", "3": "C", "4": "D"}
    assert window.apply_footprint_draft()
    assert _export_pins(window) == {"1": "A", "2": "B", "3": "C", "11": "D"}


# ── M3: a pending symbol draft follows renumbered pads (SymbolTab.renumber_pins) ──

def _draft_by_place(window):
    """{pad place seen from the top: (name, electrical type)} of the symbol editor's DRAFT."""
    places = top(window)
    return {places[row["pin"]]: (row["name"], row["electrical_type"])
            for row in window.symbol_tab.draft_rows() if row["pin"] in places}


def test_a_pending_pin_type_stays_on_its_pad_across_a_swap(symbol):
    # CONTRACT CHANGED 2026-11-19 (M3 proper fix): the refresh no longer
    # holds the draft back in its old numbering with a status line; the
    # editor renumbers it (`SymbolTab.renumber_pins`), so it shows the
    # preview's numbers and the pending type stays on the pad it was set for.
    window = symbol
    assert window.symbol_tab.set_pin_attributes(["1"], electrical_type="input")   # pin A
    assert window.symbol_tab.has_pending_edits()
    swap_pads_1_and_2(window)
    window._refresh_symbol_tab()
    rows = {row["pin"]: row for row in window.symbol_tab.draft_rows()}
    assert (rows["2"]["name"], rows["2"]["electrical_type"]) == ("A", "input"), "the preview's number of A's pad"
    assert (rows["1"]["name"], rows["1"]["electrical_type"]) == ("B", "passive")
    assert _draft_by_place(window)[(-3.0, -2.0)] == ("A", "input")
    assert "rinumerati" not in window.symbol_tab.status.text(), "nothing held back, nothing to explain"
    assert window.symbol_tab.has_pending_edits(), "still a draft: the renumbering is not an edit"
    window.symbol_tab.apply()
    applied = {row["pin"]: row for row in window.pinout}
    # H1 unchanged: stored in the APPLIED numbering (pad 1 is A's pad there).
    assert (applied["1"]["name"], applied["1"]["electrical_type"]) == ("A", "input")
    assert applied["2"].get("electrical_type", "passive") == "passive"
    assert window.apply_footprint_draft()
    window._refresh_symbol_tab()
    by_place = {top(window)[row["pin"]]: (row["name"], row["electrical_type"]) for row in window.symbol_tab.rows()}
    assert by_place[(-3.0, -2.0)] == ("A", "input") and by_place[(3.0, -2.0)][1] != "input"


def test_a_pending_pin_type_stays_on_its_pad_across_a_three_pad_cycle(symbol):
    window = symbol
    assert window.symbol_tab.set_pin_attributes(["3"], electrical_type="output")   # pin C
    window._arm_pad_renumber(2)
    click(window, vp(window, -3, -2))           # 1 -> 2
    window._arm_pad_renumber(3)
    click(window, vp(window, 3, -2))            # 2 -> 3
    window._arm_pad_renumber(1)
    click(window, vp(window, 3, 2))             # 3 -> 1
    key(window, Qt.Key.Key_Escape)
    window._refresh_symbol_tab()
    rows = {row["pin"]: (row["name"], row["electrical_type"]) for row in window.symbol_tab.draft_rows()}
    assert rows == {"1": ("C", "output"), "2": ("A", "passive"), "3": ("B", "passive"), "4": ("D", "passive")}
    window.symbol_tab.apply()
    assert {row["pin"]: (row["name"], row.get("electrical_type", "passive")) for row in window.pinout} == {
        "1": ("A", "passive"), "2": ("B", "passive"), "3": ("C", "output"), "4": ("D", "passive")}
    assert window.apply_footprint_draft()
    assert names_by_place(window) == BEFORE, "one rename at the footprint's «Applica», not two"


def test_undo_and_redo_after_the_renumbering_keep_the_new_numbers(symbol):
    """Every history step is renamed with the draft: undo goes back to the pin as it was ON ITS PAD,
    redo brings the edit back there; the renumbering itself is not a step."""
    window = symbol
    tab = window.symbol_tab
    assert tab.set_pin_attributes(["1"], electrical_type="input")      # step 1: A input
    assert tab.set_pin_attributes(["1"], electrical_type="output")     # step 2: A output
    swap_pads_1_and_2(window)
    window._refresh_symbol_tab()
    assert _draft_by_place(window)[(-3.0, -2.0)] == ("A", "output")
    tab.undo()
    assert _draft_by_place(window)[(-3.0, -2.0)] == ("A", "input"), "undo: the previous edit, same pad"
    assert {row["pin"]: row["name"] for row in tab.draft_rows()}["2"] == "A", "the history carries the new numbers"
    tab.undo()
    assert _draft_by_place(window)[(-3.0, -2.0)] == ("A", "passive")
    assert not tab.has_pending_edits(), "back to the applied symbol, renumbered too"
    tab.redo()
    tab.redo()
    assert _draft_by_place(window)[(-3.0, -2.0)] == ("A", "output")
    assert not tab.redo_button.defaultAction().isEnabled(), "the renumbering added no step to redo"


def test_a_renumbering_the_editor_cannot_follow_is_held_back_with_an_enabled_remedy(symbol, monkeypatch):
    """Negative: when two editor rows would end on one number, nothing is renumbered nor loaded and
    the status names «Applica» only while it is enabled."""
    window = symbol
    tab = window.symbol_tab
    assert tab.set_pin_attributes(["1"], electrical_type="input")
    swap_pads_1_and_2(window)
    # CONTRACT CHANGED (open case of M7, 2026-11-19): the window also passes the pads the renamed rows
    # are numbered for (`pads=`), which the editor writes into its recovery file.
    monkeypatch.setattr(tab, "renumber_pins", lambda mapping, **_pads: False)
    window._refresh_symbol_tab()
    rows = {row["pin"]: (row["name"], row["electrical_type"]) for row in tab.draft_rows()}
    assert rows["1"] == ("A", "input"), "kept in its own numbering"
    assert "rinumerati" in tab.status.text() and "Applica" in tab.status.text()
    assert tab.can_apply()
    # An invalid draft: «Applica» is disabled, the text says to correct first.
    monkeypatch.setattr(tab, "can_apply", lambda: False)
    window._refresh_symbol_tab()
    assert "Correggi" in tab.status.text()


def test_a_pending_symbol_draft_is_loaded_normally_without_a_renumbering(symbol):
    """Negative: the same draft and a pad edit that renumbers nothing: the refresh is not held back."""
    window = symbol
    assert window.symbol_tab.set_pin_attributes(["1"], electrical_type="input")
    window._add_package_pad_at(0.0, 4.0, edit=False)
    window._refresh_symbol_tab()
    assert "5" in {row["pin"] for row in window.symbol_tab.rows()}, "the new pad reached the editor"
    assert "rinumerati" not in window.symbol_tab.status.text()


# ── H2: crash drafts with other pads ────────────────────────────────────

def _project_numbers(window):
    return [pin.number for pin in window.package_geometry.pins]


def _free_pad_point(window):
    """A top-view point (mm) clear of every pad of the package: 6 mm under the lowest one."""
    pads = window.package_geometry.pins_seen_from_top()
    return 0.0, max(pin.y_mm for pin in pads) + 6.0


def test_a_crash_draft_with_an_added_and_a_renumbered_pad_is_recovered(project):
    window, _generations = project
    assert window._add_package_pad_at(*_free_pad_point(window), edit=False) is not None
    window._select_footprint_pad(0)
    window._fp_property_committed("number", "11")
    edited = _project_numbers(window)
    assert edited == ["11", "2", "3"]
    _crash_and_reopen(window)
    assert _project_numbers(window) == ["1", "2"] and not window.has_pending_footprint_edits()
    assert window._fp_recoverable is not None
    window.recover_footprint_draft()
    assert _project_numbers(window) == edited and window.has_pending_footprint_edits()
    assert window._fp_recoverable is None, "recovered, so no longer offered"


def _keep(window, draft):
    from kicadgen.services.footprint_draft import save_kept_drafts
    assert save_kept_drafts(window._footprint_kept_path(), [draft])
    window._offer_footprint_recovery()
    assert window._fp_recoverable is not None and window._fp_recoverable_source == "kept"


def _draft_with_extra_pad(window, overlapping=False):
    """The JSON form of the current state plus one pad: clear of the others, or on top of pad 1."""
    from dataclasses import replace
    pins = list(window.package_geometry.pins)
    first = pins[0]
    x, y = (first.x_mm, first.y_mm) if overlapping else (first.x_mm, first.y_mm - 8.0)
    pins.append(replace(first, number="9", name="", x_mm=x, y_mm=y))
    return window._footprint_state_json(dict(window._footprint_edit_state(), package_pins=pins))


def test_a_kept_draft_of_another_package_is_kept_offered_and_explained(project, monkeypatch):
    window, _generations = project
    draft = _draft_with_extra_pad(window)
    draft["package_identity"] = ["qfn"] + list(draft["package_identity"][1:])   # another family
    _keep(window, draft)
    logs = []
    monkeypatch.setattr(window, "_append_log", logs.append)
    window.recover_footprint_draft()
    assert _project_numbers(window) == ["1", "2"] and not window.has_pending_footprint_edits()
    assert window._fp_recoverable is not None, "still offered, not consumed"
    assert window._load_kept_footprint_drafts(window._footprint_kept_path()), "still in the kept file"
    assert any("altro package" in line and "Scarta bozza" in line for line in logs)


def test_a_kept_draft_of_the_same_package_is_recovered_with_its_added_pad(project):
    """Positive twin: the same draft bound to the open package's identity is taken whole."""
    window, _generations = project
    _keep(window, _draft_with_extra_pad(window))
    window.recover_footprint_draft()
    assert _project_numbers(window) == ["1", "2", "9"] and window.has_pending_footprint_edits()


def test_a_kept_draft_with_overlapping_pads_is_kept_with_the_reason(project, monkeypatch):
    window, _generations = project
    _keep(window, _draft_with_extra_pad(window, overlapping=True))
    logs = []
    monkeypatch.setattr(window, "_append_log", logs.append)
    window.recover_footprint_draft()
    assert _project_numbers(window) == ["1", "2"] and window._fp_recoverable is not None
    assert any("non formano un footprint valido" in line for line in logs)


def test_a_kept_draft_written_before_the_identity_follows_the_earlier_rule(project):
    """Legacy drafts: the open package's numbers bind them (positive), other numbers do not (negative)."""
    from dataclasses import replace
    window, _generations = project
    pins = list(window.package_geometry.pins)
    moved = [pins[0], replace(pins[1], y_mm=pins[1].y_mm + 0.5)]
    legacy = window._footprint_state_json(dict(window._footprint_edit_state(), package_pins=moved))
    legacy.pop("package_identity")
    _keep(window, legacy)
    window.recover_footprint_draft()
    assert window.has_pending_footprint_edits()
    assert window.package_geometry.pins[1].y_mm == pins[1].y_mm + 0.5
    window.discard_footprint_draft()
    other = _draft_with_extra_pad(window)
    other.pop("package_identity")
    _keep(window, other)
    window.recover_footprint_draft()
    assert _project_numbers(window) == ["1", "2"] and window._fp_recoverable is not None


# ── M2: «Aggiungi pad» never copies another package's pad ───────────────

def test_the_add_pad_template_is_forgotten_with_its_package(fp):
    window = fp
    tht = _package([PinSpec("1", -2.54, 0, 1.7, 1.7, pad_type="thru_hole", drill_mm=1.0, shape="circle"),
                    PinSpec("2", 2.54, 0, 1.7, 1.7, pad_type="thru_hole", drill_mm=1.0, shape="circle")])
    window.package_geometry = tht
    window._draw_preview()
    window._select_footprint_pad(0)
    window._clear_footprint_selection()
    window.package_geometry = _package([PinSpec("1", -3.0, -2.0, 1.2, .6), PinSpec("2", 3.0, -2.0, 1.2, .6)])
    window._draw_preview()
    index = window._add_package_pad_at(0.0, 4.0, edit=False)
    pin = window.package_geometry.pins[index]
    assert (pin.pad_type, pin.drill_mm) == ("smd", None)


def test_the_add_pad_template_of_the_same_package_is_still_copied(fp):
    """Negative: the remembered pad belongs to this package, so it is the one copied (not pad 1)."""
    window = fp
    window.package_geometry = _package(list(PINS[:3]) + [PinSpec("4", -3.0, 2.0, 2.0, 1.0)])
    window._draw_preview()
    window._select_footprint_pad(3)
    window._clear_footprint_selection()
    index = window._add_package_pad_at(0.0, 5.0, edit=False)
    pin = window.package_geometry.pins[index]
    assert (pin.pad_length_mm, pin.pad_width_mm) == (2.0, 1.0)


# ── L1: one natural order, exotic digits included ───────────────────────

@pytest.mark.parametrize("number", ["²", "①", "A²", "٣"])
def test_the_natural_order_reads_non_ascii_digits_as_text(number):
    from kicadgen.core.pad_numbering import natural_key, repeated_numbers
    from kicadgen.gui.pinout_dialog import pin_sort_key
    numbers_ = ["10", number, "2", "A1"]
    ordered = sorted(numbers_, key=natural_key)
    assert ordered[:2] == ["2", "10"], "ASCII indices still compare as integers"
    assert sorted(numbers_, key=lambda n: pin_sort_key({"pin": n})) == ordered, "one implementation"
    assert repeated_numbers([number, number]) == [number]


def test_a_pad_numbered_with_a_superscript_can_be_deleted(symbol):
    window = symbol
    window._select_footprint_pad(3)
    window._fp_property_committed("number", "²")
    window._delete_package_pads([3])
    assert numbers(window) == ["1", "2", "3"]


# ── L2: a renumber session ends with its package ────────────────────────

def test_a_renumber_session_ends_when_the_package_is_replaced(fp, qapp):
    window = fp
    window._arm_pad_renumber(7)
    click(window, vp(window, -3, -2))
    assert numbers(window)[0] == "7"
    window.package_geometry = _package([PinSpec("1", -3.0, -2.0, 1.2, .6), PinSpec("2", 3.0, -2.0, 1.2, .6)])
    window._draw_preview()
    click(window, vp(window, 3, -2))
    assert numbers(window) == ["1", "2"] and undo_steps(window) == 0, "no edit without an undo step"
    qapp.processEvents()
    assert window._fp_renumber is None
    collector = window._fp_click_collector()
    assert collector is None or not collector.armed, "the tool is disarmed too"


def test_a_renumber_session_on_the_same_package_goes_on(fp):
    """Negative: a pad edit rebinds the package (a copy), which is not a replacement."""
    window = fp
    window._arm_pad_renumber(7)
    click(window, vp(window, -3, -2))
    click(window, vp(window, 3, -2))
    assert numbers(window)[:2] == ["7", "8"] and undo_steps(window) == 1
    key(window, Qt.Key.Key_Escape)
