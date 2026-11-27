"""@brief An OFFERED symbol draft follows renumbered pads (review A and C, 2026-11-19).

A crash draft offered by «Recupera bozza» (recover the draft) is not shown in
the editor, so the window used to renumber the pins only for shown edits; the
reload that followed bound the recovery file to a baseline it no longer
matched, the offer was dropped and the next checkpoint overwrote the file.
The contract pinned here, each rule with a structural positive and negative
case:

- `has_recoverable_draft` is True exactly while a draft waits to be
  recovered (offered or carried), never for a clean editor;
- `renumber_pins` renames an offered draft from the recovery file IN PLACE
  (its baseline binding renamed), and the offer survives the reload: the
  recovered edit lands on the same pad under its new number, also when the
  reloaded rows differ from the renamed ones (`_refresh_offer` carries the
  renamed binding onto them);
- a draft that cannot be kept in the new numbering refuses the renumbering
  and changes nothing;
- a clean editor (nothing offered) writes nothing for a renumbering;
- dropped undo steps are said on the status line.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.gui.symbol_tab import SymbolTab  # noqa: E402
from kicadgen.services import symbol_draft  # noqa: E402

ROWS = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}, {"pin": "3", "name": "C"}]
#: The same rows numbered for the pads after the swap 1 <-> 2: pad A is «2» now.
SWAPPED = [{"pin": "2", "name": "A"}, {"pin": "1", "name": "B"}, {"pin": "3", "name": "C"}]


def _crash_draft(path):
    """Leave a recovery file holding «pin 1 (A) is an input» and return a NEW editor offering it."""
    first = SymbolTab()
    first.set_data("Part", ROWS, "L:Part", ["1", "2", "3"])
    first.set_recovery_path(path)
    assert first.set_pin_attributes(["1"], electrical_type="input")
    first.deleteLater()
    tab = SymbolTab()
    tab.set_data("Part", ROWS, "L:Part", ["1", "2", "3"])
    tab.set_recovery_path(path)
    return tab


def _types(rows):
    """{pin: (name, electrical type)}."""
    return {row["pin"]: (row["name"], row["electrical_type"]) for row in rows}


@pytest.mark.parametrize("reload_rows", [SWAPPED, [dict(row, note="x") for row in SWAPPED]],
                         ids=["reload-equal", "reload-differs"])
def test_an_offered_draft_survives_a_renumbering_and_lands_on_the_same_pad(qapp, tmp_path, reload_rows):
    path = tmp_path / ".symbol-draft.json"
    tab = _crash_draft(path)
    try:
        assert tab.has_recoverable_draft() and not tab.has_pending_edits()
        assert tab.renumber_pins({"1": "2", "2": "1"})
        # Renamed in place: the recovery file is bound to the renamed baseline,
        # no superseded snapshot was needed.
        assert _types(symbol_draft.load_draft(path, tab.rows()))["2"] == ("A", "input")
        assert sorted(p.name for p in tmp_path.iterdir() if "superseded" in p.name) == []
        # The window reloads the rows numbered for the new pads and binds again.
        tab.set_data("Part", reload_rows, "L:Part", ["2", "1", "3"])
        tab.set_recovery_path(path)
        assert tab.has_recoverable_draft(), "the offer was not dropped by the reload"
        # An edit before recovering keeps the offer (it is snapshotted, never overwritten).
        assert tab.set_pin_attributes(["3"], electrical_type="output")
        assert tab.has_recoverable_draft()
        tab.recover_draft()
        assert _types(tab.draft_rows())["2"] == ("A", "input"), "pad A's edit, under its new number"
        assert _types(tab.draft_rows())["1"] == ("B", "passive")
    finally:
        tab.deleteLater()


def test_without_the_renumbering_the_reload_cannot_find_the_draft(qapp, tmp_path):
    """Negative control of the test above: the reload alone (what the window did before) drops the offer, so
    the survival above comes from `renumber_pins`, not from the reload."""
    path = tmp_path / ".symbol-draft.json"
    tab = _crash_draft(path)
    try:
        tab.set_data("Part", SWAPPED, "L:Part", ["2", "1", "3"])
        tab.set_recovery_path(path)
        assert not tab.has_recoverable_draft()
    finally:
        tab.deleteLater()


def test_a_draft_that_cannot_be_kept_in_the_new_numbering_refuses_the_renumbering(qapp, tmp_path, monkeypatch):
    """The recovery file cannot be rewritten AND no snapshot can be written: nothing changes, False."""
    path = tmp_path / ".symbol-draft.json"
    tab = _crash_draft(path)
    try:
        before_file = path.read_bytes()
        before_rows, before_offer = tab.rows(), tab._recoverable

        def refuse(*_args, **_kwargs):
            raise OSError("disk full")
        monkeypatch.setattr(symbol_draft, "save_draft", refuse)
        monkeypatch.setattr(tab, "_write_snapshot", lambda *args: None)
        assert not tab.renumber_pins({"1": "2", "2": "1"})
        assert tab.rows() == before_rows and tab._recoverable == before_offer
        assert path.read_bytes() == before_file
    finally:
        tab.deleteLater()


def test_a_failed_rewrite_of_the_recovery_file_falls_back_to_a_snapshot(qapp, tmp_path, monkeypatch):
    path = tmp_path / ".symbol-draft.json"
    tab = _crash_draft(path)
    try:
        def refuse(*_args, **_kwargs):
            raise OSError("locked")
        monkeypatch.setattr(symbol_draft, "save_draft", refuse)
        assert tab.renumber_pins({"1": "2", "2": "1"})
        monkeypatch.undo()
        assert [p for p in tmp_path.iterdir() if "superseded" in p.name], "kept as a snapshot"
        tab.set_data("Part", SWAPPED, "L:Part", ["2", "1", "3"])
        tab.set_recovery_path(path)
        tab.recover_draft()
        assert _types(tab.draft_rows())["2"] == ("A", "input")
    finally:
        tab.deleteLater()


def test_a_clean_editor_writes_nothing_for_a_renumbering(qapp, tmp_path):
    """Negative: nothing offered, nothing pending -- no recovery file, no snapshot, nothing offered after."""
    path = tmp_path / ".symbol-draft.json"
    tab = SymbolTab()
    try:
        tab.set_data("Part", ROWS, "L:Part", ["1", "2", "3"])
        tab.set_recovery_path(path)
        assert not tab.has_recoverable_draft()
        assert tab.renumber_pins({"1": "2", "2": "1"})
        assert list(tmp_path.iterdir()) == []
        tab.set_data("Part", SWAPPED, "L:Part", ["2", "1", "3"])
        tab.set_recovery_path(path)
        assert not tab.has_recoverable_draft() and not tab.has_pending_edits()
    finally:
        tab.deleteLater()


def test_a_carried_draft_counts_as_recoverable_until_it_is_discarded(qapp, tmp_path):
    """`set_data` with other pins carries the pending draft to the next `set_recovery_path`, which offers it;
    «Scarta bozza» (discard the draft) ends it. Negative: the same editor before any edit has nothing."""
    tab = SymbolTab()
    try:
        tab.set_data("Part", ROWS, "L:Part", ["1", "2", "3"])
        tab.set_recovery_path(tmp_path / ".symbol-draft.json")
        assert not tab.has_recoverable_draft()
        assert tab.set_pin_attributes(["1"], electrical_type="input")
        assert not tab.has_recoverable_draft(), "a SHOWN edit is a pending edit, not a recoverable draft"
        tab.set_data("Part", ROWS + [{"pin": "4", "name": "D"}], "L:Part", ["1", "2", "3", "4"])
        assert tab._carry is not None and tab.has_recoverable_draft()
        tab.set_recovery_path(tmp_path / ".symbol-draft.json")
        assert tab._carry is None and tab.has_recoverable_draft(), "now offered by «Recupera bozza»"
        assert tab.discard_draft()
        assert not tab.has_recoverable_draft()
    finally:
        tab.deleteLater()


def test_dropped_undo_steps_are_said_and_kept_steps_are_not(qapp):
    """C: an undo step holding a since-removed pin on a number now taken cannot be renamed and is cut; the
    status line says how many. Negative twin: a renumbering that renames every step says nothing of it."""
    tab = SymbolTab()
    try:
        tab.set_data("Part", ROWS, "L:Part", ["1", "2", "3"])
        assert tab.set_pin_attributes(["1"], electrical_type="input")
        # The public commands never leave such a step (every step's pins are
        # among the loaded rows', which are renamed first): the state the cut
        # handles is built directly, an older step holding a pin «4».
        tab._history.insert(0, tab._history[0] + [{"pin": "4", "name": "D", "electrical_type": "passive"}])
        tab._history_index += 1
        steps = len(tab._history)
        assert tab.renumber_pins({"3": "4"})
        assert len(tab._history) == steps - 1
        assert "pin che non esistono più: 1." in tab.status.text()
        # Negative twin: every remaining step renames, nothing is cut, nothing said.
        assert tab.renumber_pins({"1": "11"})
        assert "passi di annullamento" not in tab.status.text()
        assert tab.undo_button.defaultAction().isEnabled(), "the kept steps are still undoable"
    finally:
        tab.deleteLater()
