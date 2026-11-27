"""@brief Window fixes of the review of the M9+M10a+M10b delta (R1 and R2, window side; M11, 2026-11-19).

Each rule has a positive case and a negative twin that differ for a
structural reason:

- R1 M1: a body side typed while an analysis replaced the package is
  dropped with a toast; typed on the package still open, it is applied;
- R1 M2: after a project switch the cross-probe and the pin/pad table read
  the OPEN project's footprint, never the closed one's; a redraw of the
  same package keeps the one it drew; a package replaced without a redraw
  is drawn again before it is read;
- R1 M3: a redraw under the open pin/pad table while a cell is being typed
  in keeps the typed text and the row it was typed on, and is done when the
  editor closes; without an editor open it is done at once;
- R1 L4: an edit the footprint draft refuses is said by the draft's toast
  only (no success message, False), and a refused recovery keeps the kept
  draft offered and in its file;
- R2 L5: the window's pad filters and its pin = pad gate go through the
  table's one rule (`pin_pad_table.is_electrical_pad`), the gate is judged
  by calling the real `_symbol_pad_mismatch`;
- R2 L6: the footprint camera frames what `canvas_measure.bounds_without_measures`
  frames: never a probe outline, nothing when only overlays are there;
- R2 M1 (window side): STEP terminals that are all hidden are worded apart
  in the status bar, never «highlighted»;
- table 9 (user decision): the parameter history says who set a value --
  the analysis inside the apply guard, the user otherwise and on a restore.
No AI, no network, no FreeCAD.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QGraphicsRectItem, QLineEdit  # noqa: E402

from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.gui.canvas_probe import PROBE_ITEM_ROLE  # noqa: E402
from kicadgen.gui.edit_history import SOURCE_ANALYSIS, SOURCE_USER  # noqa: E402
from kicadgen.gui.pin_pad_table import COLUMN_NAME, PinPadTableDialog, match_pins_to_pads  # noqa: E402
from test_cross_probe import _probe_pads, probe  # noqa: E402,F401 - `probe` is a fixture
from test_exposed_pad_gui import ep  # noqa: E402,F401 - `ep` is a fixture
from test_footprint_pad_drag import PINS  # noqa: E402
from tests.test_footprint_draft import project  # noqa: E402,F401 - `project` is a fixture


def _package(pins=PINS):
    """A fresh SOIC-like package object with copies of `pins`."""
    return PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(pins))


# ── R1 M1: «Modifica quota…» of a body side after its modal ──────────────

@pytest.mark.parametrize("replaced", [True, False], ids=["package replaced meanwhile", "same package"])
def test_a_body_side_typed_while_the_package_was_replaced_is_dropped(ep, monkeypatch, replaced):
    window = ep
    before = window.package_geometry

    def ask(_current):
        if replaced:
            # What an analysis finishing under the modal does: another package object.
            window.package_geometry = replace(before, body_width_mm=12.0)
        return 16.0
    monkeypatch.setattr(window, "_ask_measure_value", ask)
    window.toasts.clear()
    result = window._edit_body_dimension(window.BODY_DIM_X)
    body = (window.package_geometry.body_length_mm, window.package_geometry.body_width_mm)
    if replaced:
        assert result is False
        assert body == (15, 12.0), "the new package's width is never replaced by the old one's"
        assert window.toasts and window.toasts[-1][0] == "Modifica scartata."
        assert "Modifica quota" in window.toasts[-1][1]
    else:
        assert result is True
        assert body == (16.0, 10), "the typed side is applied on the package it was asked on"
        assert not any(title == "Modifica scartata." for title, _body in window.toasts)


# ── R1 M2: the probe footprint follows the open project ──────────────────

def test_after_a_project_switch_the_probe_reads_the_open_projects_footprint(probe):
    window = probe
    old = window._fp_probe_footprint
    assert old is not None and window._probe_footprint() is old
    window._switch_project("ALTRO", window._general_project_state)
    assert window._probe_footprint() is None and not window._probe_footprint_drawn(), \
        "the closed project's footprint is forgotten"
    window._set_cross_probe("symbol", ["1"])
    assert window._probe_footprint_drawn(), "the probe drew the open project's preview first"
    assert window._probe_footprint() is not old
    _rows, pads, _stacks = window._pin_pad_table_lists()
    assert all(pad not in old.pads for pad in pads), "the table lists the open project's pads"


def test_a_redraw_of_the_same_package_keeps_the_drawn_footprint(probe):
    """Negative of the switch: nothing changed but a redraw, the footprint read is the one it drew."""
    window = probe
    window._draw_preview()
    drawn = window._fp_probe_footprint
    assert window._probe_footprint_drawn() and window._probe_footprint() is drawn
    assert [str(pad.number) for pad in drawn.pads] == ["1", "2", "3", "4"]


def test_a_package_replaced_without_a_redraw_is_drawn_before_it_is_probed(probe):
    window = probe
    window.package_geometry = _package(PINS + [PinSpec("5", 0.0, 4.0, 1.2, .6)])
    # No redraw yet: what the preview drew belongs to the replaced package.
    assert not window._probe_footprint_drawn() and window._probe_footprint() is None
    window.symbol_tab.set_data("SOIC", [{"pin": n, "name": f"N{n}"} for n in "12345"],
                               pad_ids=list("12345"))
    window.symbol_tab._select_pins({"5"}, "5")
    assert set(_probe_pads(window)) == {"5"}, "pad 5 of the new package is found, never «missing»"
    assert "pad 5 evidenziati" in window.messages[-1]


# ── R1 M3: a redraw under a cell being typed in ──────────────────────────

def _type_in_first_name_cell(dialog, qapp, text):
    """Open the editor of row 0's name cell and type `text` into it; return the editor."""
    dialog.show()
    qapp.processEvents()
    item = dialog.table.item(0, COLUMN_NAME)
    dialog.table.setCurrentItem(item)
    dialog.table.editItem(item)
    qapp.processEvents()
    editor = dialog.table.findChild(QLineEdit)
    assert editor is not None
    editor.setText(text)
    return editor


def _run_table(window, monkeypatch, body):
    """Open the pin/pad table with `body(dialog)` run while it is up."""
    def modal(dialog):
        if isinstance(dialog, PinPadTableDialog):
            try:
                body(dialog)
            finally:
                # Closed even when `body` fails: a dialog left up would outlive the test.
                dialog.close()
        return 0
    monkeypatch.setattr(window, "_run_modal", modal)
    window._show_pin_pad_table()


def _worker_renumbers_from_zero(window):
    """What an analysis finishing under the modal table does: pads and pins 0-4, editor reloaded."""
    window.pinout = [{"pin": n, "name": f"P{n}"} for n in "01234"]
    window.package_geometry = _package([PinSpec("0", 0.0, -4.0, 1.2, .6)] + list(PINS))
    window._draw_preview()
    window._refresh_symbol_tab(force=True)


def test_typing_in_the_table_survives_a_worker_and_lands_on_the_pin_it_was_typed_on(probe, monkeypatch, qapp):
    window = probe
    window.pinout = [{"pin": n, "name": f"P{n}"} for n in "1234"]
    window._refresh_symbol_tab(force=True)
    seen = {}

    def body(dialog):
        assert dialog.rows[0].number == "1"
        editor = _type_in_first_name_cell(dialog, qapp, "TYPED")
        _worker_renumbers_from_zero(window)
        qapp.processEvents()
        seen["text"] = editor.text()
        seen["rows while typing"] = [row.number for row in dialog.rows]
        seen["stale"] = window._pin_pad_table_stale
        # Checked BEFORE Enter: with the editor gone (the defect), Enter would
        # press the dialog's default button and open a modal pin dialog.
        assert editor.text() == "TYPED" and editor.isVisible(), "the editor survived the worker"
        # Enter commits the typed name: the delegate commits, then closes the editor.
        QTest.keyClick(editor, Qt.Key.Key_Return)
        qapp.processEvents()
        seen["rows after"] = [row.number for row in dialog.rows]
        seen["names"] = {row.number: (row.pin or {}).get("name") for row in dialog.rows}
        seen["stale after"] = window._pin_pad_table_stale
    _run_table(window, monkeypatch, body)
    assert seen["text"] == "TYPED", "the open editor keeps what the user typed"
    assert seen["rows while typing"] == ["1", "2", "3", "4"] and seen["stale"], "the refresh waits"
    assert seen["rows after"][0] == "0" and not seen["stale after"], "done when the editor closed"
    assert seen["names"]["1"] == "TYPED", "the name goes to the pin it was typed on"
    assert seen["names"]["0"] == "P0", "never to the pin a refresh put on that row"


def test_without_a_cell_being_typed_in_a_worker_change_is_listed_at_once(probe, monkeypatch, qapp):
    """Negative: no editor open, so nothing to protect: the table follows the worker immediately."""
    window = probe
    window.pinout = [{"pin": n, "name": f"P{n}"} for n in "1234"]
    window._refresh_symbol_tab(force=True)
    seen = {}

    def body(dialog):
        dialog.show()
        qapp.processEvents()
        _worker_renumbers_from_zero(window)
        seen["rows"] = [row.number for row in dialog.rows]
        seen["stale"] = window._pin_pad_table_stale
    _run_table(window, monkeypatch, body)
    assert seen["rows"][0] == "0" and not seen["stale"]


# ── R1 L4: an edit the draft refuses ─────────────────────────────────────

@pytest.mark.parametrize("refused", [True, False], ids=["draft refuses", "draft accepts"])
def test_a_pad_deletion_the_draft_refuses_says_nothing_of_success(ep, monkeypatch, refused):
    window = ep
    if refused:
        monkeypatch.setattr(window, "_exposed_pads_refusal", lambda _changes: "refused by the draft")
    shown = []
    monkeypatch.setattr(window.statusBar(), "showMessage", lambda text, *_a: shown.append(text))
    before = [pin.number for pin in window.package_geometry.pins]
    result = window._delete_package_pads([0])
    after = [pin.number for pin in window.package_geometry.pins]
    if refused:
        assert result is False and after == before
        assert window.toasts[-1] == ("Modifica scartata.", "refused by the draft")
        assert not any("eliminat" in text for text in shown), "no «pad eliminati» for nothing"
    else:
        assert result is True and after == before[1:]
        assert any("eliminat" in text for text in shown)


@pytest.mark.parametrize("refused", [True, False], ids=["draft refuses", "draft accepts"])
def test_new_pads_the_draft_refuses_are_not_announced(ep, monkeypatch, refused):
    window = ep
    if refused:
        monkeypatch.setattr(window, "_exposed_pads_refusal", lambda _changes: "refused by the draft")
    shown = []
    monkeypatch.setattr(window.statusBar(), "showMessage", lambda text, *_a: shown.append(text))
    pins = list(window.package_geometry.pins) + [replace(PINS[0], number="9", y_mm=-8.0)]
    added = window._commit_new_pads(pins, "ADDED")
    if refused:
        assert added == [] and "ADDED" not in shown
    else:
        assert added == [len(pins) - 1] and "ADDED" in shown


@pytest.mark.parametrize("refused", [True, False], ids=["draft refuses", "draft accepts"])
def test_a_refused_recovery_keeps_the_kept_draft_offered_and_in_its_file(project, monkeypatch, refused):
    from test_pad_renumber_pin_follow import _draft_with_extra_pad, _keep
    window, _generations = project
    draft = _draft_with_extra_pad(window)
    _keep(window, draft)
    if refused:
        toasts = []
        monkeypatch.setattr(window, "_draw_feedback_toast", lambda title, body: toasts.append((title, body)))
        monkeypatch.setattr(window, "_exposed_pads_refusal", lambda _changes: "refused by the draft")
    window.recover_footprint_draft()
    kept = window._load_kept_footprint_drafts(window._footprint_kept_path())
    numbers = [pin.number for pin in window.package_geometry.pins]
    if refused:
        assert numbers == ["1", "2"] and not window.has_pending_footprint_edits()
        assert window._fp_recoverable == draft and window._fp_recoverable_source == "kept"
        assert kept, "judged before the kept copy is dropped: the only copy stays"
        assert toasts and toasts[-1][1] == "refused by the draft"
    else:
        assert numbers == ["1", "2", "9"] and window.has_pending_footprint_edits()
        assert not kept, "recovered: the kept copy is consumed"



# ── R2 L5: one pin = pad rule in the window ──────────────────────────────

CASES = [
    # (pin numbers, pad records (number, type), the gate accepts): each pair
    # of neighbours differs by ONE structural attribute named in its comment.
    (["1", "2"], [("1", "smd"), ("2", "smd")], True),
    (["1"], [("1", "smd"), ("MH", "np_thru_hole")], True),     # a numbered NPTH is no pin
    (["1"], [("1", "smd"), ("MH", "thru_hole")], False),       # the same number, plated: a pin without a pin row
    (["1"], [("1", "smd"), ("", "smd")], True),                # a pad without a number is no pin
    (["1"], [("1", "smd"), ("1", "smd")], True),               # one number on two lands: one pin
    (["1", "1"], [("1", "smd")], False),                       # two pins on one pad
    (["1", ""], [("1", "smd")], False),                        # a pin without a number
    ([], [], False),                                           # nothing for a symbol to stand for
    ([" 3 "], [("3", "thru_hole")], True),                     # compared as stripped text
    (["A1", "1"], [("1", "smd"), ("A1", "smd")], True),        # «A1» is a number of its own
]


@pytest.mark.parametrize("pins, records, accepted", CASES)
def test_the_window_gate_refuses_exactly_what_the_one_rule_refuses(probe, monkeypatch, pins, records, accepted):
    window = probe
    full = [(number, kind, 0.0, 0.0, 0.0, 1.0, 1.0, (), (0.0, 0.0), (), ()) for number, kind in records]
    monkeypatch.setattr(window, "_footprint_inputs_now", lambda: (None, object()))
    monkeypatch.setattr(window, "_pad_records_of", lambda _params: full)
    monkeypatch.setattr(window, "_applied_symbol_rows", lambda: [{"pin": number} for number in pins])
    monkeypatch.setattr(window, "_written_footprint_symbol_mismatch", lambda _numbers, folder=None: "")
    # The real gate, with the window's own pad filter: the verdict written out per case.
    assert (window._symbol_pad_mismatch() == "") is accepted
    # And the table's rule on the pads the window kept says the same.
    assert match_pins_to_pads(pins, window._applied_symbol_pad_ids()).matches is accepted


def test_the_pad_keys_renumbering_follows_are_the_electrical_pads_only(probe):
    window = probe
    pins = [PinSpec("1", 0.0, 0.0, 1.0, 1.0), PinSpec("MH", 4.0, 0.0, 1.0, 1.0, pad_type="np_thru_hole"),
            PinSpec("2", 8.0, 0.0, 1.0, 1.0, pad_type="thru_hole")]
    assert [number for number, _identity in window._electrical_pad_keys(pins)] == ["1", "2"]


# ── R2 L6: one framing rule ──────────────────────────────────────────────

def test_a_probe_outline_never_changes_the_framing_and_a_pad_does(probe):
    window = probe
    framed = window._preview_framing_rect()
    window.symbol_tab._select_pins({"1"}, "1")
    assert window._fp_probe_items, "the probe outline is on the scene"
    assert window._preview_framing_rect() == framed
    # Negative: an ordinary item far away is part of the footprint's frame.
    far = window.preview_scene.addRect(framed.right() + 500, 0, 10, 10)
    assert window._preview_framing_rect() != framed
    window.preview_scene.removeItem(far)


def test_a_scene_of_overlays_only_frames_nothing(probe):
    window = probe
    window._forget_preview_items()
    window.preview_scene.clear()
    ring = QGraphicsRectItem(0, 0, 50, 50)
    ring.setData(PROBE_ITEM_ROLE, "1")
    window.preview_scene.addItem(ring)
    assert window._preview_framing_rect() is None, "the overlay is never framed, not even alone"
    plain = window.preview_scene.addRect(0, 0, 50, 50)
    assert window._preview_framing_rect() is not None
    window.preview_scene.removeItem(plain)


# ── R2 M1, window side: hidden STEP terminals ────────────────────────────

@pytest.mark.parametrize("answer, said, unsaid", [
    ({"found": [], "hidden": ["2"], "missing": [], "declared": True}, "terminali 2 nascosti", "evidenziati."),
    ({"found": ["2"], "hidden": [], "missing": [], "declared": True}, "terminali 2 evidenziati", "nascosti"),
    # A viewer answering in the older shape (no "hidden"): read as before.
    ({"found": ["2"], "missing": [], "declared": True}, "terminali 2 evidenziati", "nascosti"),
], ids=["all hidden", "shown", "older answer"])
def test_hidden_terminals_are_worded_apart_from_highlighted_ones(probe, answer, said, unsaid):
    window = probe
    message = window._cross_probe_message("symbol", ["2"], {"pads": (["2"], []), "terminals": answer})
    step = message[message.index("Modello STEP"):]
    assert said in step and unsaid not in step


# ── Table 9: the source of a parameter change ────────────────────────────

def test_a_value_the_analysis_writes_is_listed_as_the_analysis_and_a_typed_one_as_the_user(probe):
    window = probe
    window._rebase_parameter_history()
    with window._extraction_apply_guard():
        window.field_pitch.setValue(1.27)
    window.field_row_spacing.setValue(7.62)
    sources = {change.key: change.source for change in window._parameter_history_store().entries()}
    assert sources == {"field_pitch": SOURCE_ANALYSIS, "field_row_spacing": SOURCE_USER}


def _package_fields(window) -> None:
    """CONTRACT CHANGED (reviews of 2026-11-21, GA-3 and R7-G2): `probe` is a package project, whose
    history lists only the fields that reach its files; the pin-header pitch and row spacing used
    before reach nothing there, and a package without its height builds no STEP. The package gets its
    height, and the tests use its body and lead colours (the SMD terminal boxes take the latter)."""
    window._rebind_package(body_height_mm=2.0)
    window._rebase_parameter_history()


def test_a_restore_of_an_analysis_value_is_the_users(probe, monkeypatch):
    window = probe
    _package_fields(window)
    with window._extraction_apply_guard():
        window.field_body_color.setText("#12ab34")
    change = window._parameter_history_store().entries()[0]
    assert change.source == SOURCE_ANALYSIS
    assert window._restore_parameter(change)
    restored = window._parameter_history_store().entries()[0]
    assert (restored.new, restored.source) == (change.old, SOURCE_USER)


def test_the_history_dialog_shows_the_source_column(probe, monkeypatch):
    from kicadgen.gui.edit_history import ParameterHistoryDialog
    window = probe
    _package_fields(window)
    with window._extraction_apply_guard():
        window.field_body_color.setText("#12ab34")
    window.field_pin_color.setText("#34ab12")
    captured = []
    real_init = ParameterHistoryDialog.__init__

    def capture(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        captured.append(self)
    monkeypatch.setattr(ParameterHistoryDialog, "__init__", capture)
    monkeypatch.setattr(window, "_run_modal", lambda dialog: 0)
    window._show_parameter_history()
    history = captured[0]
    column = ParameterHistoryDialog.COLUMN_SOURCES.index("Fonte")
    shown = {history.table.item(row, 1).text(): history.table.item(row, column).text()
             for row in range(history.table.rowCount())}
    assert shown == {"Colore corpo": "Analisi", "Colore pin": "Utente"}
    history.dialog.deleteLater()
