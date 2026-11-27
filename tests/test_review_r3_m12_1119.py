"""@brief Fixes of the review R3 of the S11+M11 delta (M12, 2026-11-19): probe footprint, renumbered probe, STEP panel.

Each rule has a positive case and a negative twin that differ for a
structural reason:

- M1: the footprint the cross-probe and the pin/pad table read is keyed on
  the inputs it was BUILT from, compared by value, for every kind of
  footprint: a pin header or a castellated module whose fields changed
  while the preview was not redrawn is drawn again before it is read
  (the old key, the identity of `package_geometry`, was None for them and
  always matched); unchanged inputs are read without a redraw; a package
  edited in place is stale, an equal copy is not;
- M1, review of M12: the key carries the type of every value (an assumed
  size is not a declared one of the same value); one probe operation builds
  the inputs once;
- M2, CONTRACT CHANGED by the review of M12: the probe keeps the numbering
  it was made in and each view translates it by copper identity (symbol =
  its rows' pads, footprint = the draft, STEP = the applied pads), so the
  ring stays on the same physical pin from every tab, never renamed twice;
  a renumbering that does not touch the probed pin leaves the probe as it was;
- L3: the STEP body panel says «Modello STEP in aggiornamento» only while a
  STEP job runs; with none it shows the plain empty text, and a closed
  viewer closes the panel;
- L4: «corpo portato a ...» is logged only once the footprint draft has
  taken the change;
- L5: the STEP viewer answers «hidden» for a number whose terminals WITH
  geometry are all hidden, and «missing» only when no declared terminal
  has geometry.
No AI, no network, no FreeCAD.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.generators.castellated_module import CastellatedModuleParams, build_castellated_module  # noqa: E402
from kicadgen.generators.pin_header import build_pin_header  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.pin_pad_table import electrical_pad_numbers  # noqa: E402
from test_cross_probe import _part, _probe_pads, _write, probe  # noqa: E402,F401 - `probe` is a fixture
from test_footprint_pad_drag import PINS, _show  # noqa: E402


def _numbers(pads):
    """The sorted electrical pad numbers of `pads` (the table's own rule)."""
    return sorted(electrical_pad_numbers(pads))


def _count_redraws(window, monkeypatch):
    """Wrap the window's `_draw_preview` so the test can count the redraws it does."""
    calls = []
    original = window._draw_preview

    def counted():
        calls.append(1)
        return original()
    monkeypatch.setattr(window, "_draw_preview", counted)
    return calls


# ── M1: the drawn footprint is keyed on the inputs it was built from ─────

@pytest.fixture
def header(window, qapp, monkeypatch):
    """A pin header drawn from the Project tab's fields (no package), then the Project tab on screen."""
    window = _show(window, qapp, monkeypatch, None)
    assert isinstance(window._preview_params(), gui.PinHeaderParams)
    window.tabs.setCurrentIndex(gui.TAB_PROJECT)
    qapp.processEvents()
    window.messages = []
    monkeypatch.setattr(window.statusBar(), "showMessage", lambda text, *_a: window.messages.append(text))
    return window


def test_a_header_field_changed_without_a_redraw_is_drawn_before_it_is_read(header, qapp):
    window = header
    old = window._fp_probe_footprint
    window.field_cols.setValue(window.field_cols.value() + 2)
    qapp.processEvents()
    fresh = _numbers(build_pin_header(window._current_params()).pads)
    assert _numbers(old.pads) != fresh, "the field change gave other pads"
    # The hidden preview was not redrawn: what it drew is the old header's.
    assert not window._probe_footprint_drawn() and window._probe_footprint() is None
    _rows, pads, _stacks = window._pin_pad_table_lists()
    assert _numbers(pads) == fresh, "the table lists the header of the current fields"
    assert window._probe_footprint_drawn()
    newest = fresh[-1]
    window.tabs.setCurrentIndex(gui.TAB_SYMBOL)
    qapp.processEvents()
    window.symbol_tab._select_pins({newest}, newest)
    assert f"pad {newest} evidenziati" in window.messages[-1]
    assert f"nessun pad numerato {newest}" not in window.messages[-1]


def test_unchanged_header_fields_are_read_without_a_redraw(header, monkeypatch):
    """Negative of the field change: the inputs equal the drawn ones, the drawn footprint is read as it is."""
    window = header
    drawn = window._fp_probe_footprint
    redraws = _count_redraws(window, monkeypatch)
    assert window._probe_footprint_drawn() and window._probe_footprint() is drawn
    _rows, pads, _stacks = window._pin_pad_table_lists()
    assert redraws == [] and pads == drawn.pads


@pytest.fixture
def castellated(window, qapp, monkeypatch):
    """A castellated module drawn from its sides and fields (no package), board size known."""
    window = _show(window, qapp, monkeypatch, None)
    window._board_size_known = True
    window.group_castellated.setChecked(True)
    window._draw_preview()
    assert isinstance(window._preview_params(), CastellatedModuleParams)
    assert window._probe_footprint_drawn() and window._fp_probe_footprint is not None
    return window


def test_a_castellated_side_changed_without_a_redraw_is_drawn_before_it_is_read(castellated):
    window = castellated
    old = window._fp_probe_footprint
    # The data of a side changes and nothing redraws the preview (as a
    # field typed in another tab): its first contact takes another number.
    side = window._sides[0]
    side["first_pin"] = int(side["first_pin"]) + 100
    fresh = _numbers(build_castellated_module(window._current_castellated_params(photo_components=False)).pads)
    assert _numbers(old.pads) != fresh
    assert not window._probe_footprint_drawn()
    _rows, pads, _stacks = window._pin_pad_table_lists()
    assert _numbers(pads) == fresh, "the table lists the module of the current sides"


def test_an_unchanged_castellated_module_is_read_without_a_redraw(castellated, monkeypatch):
    """Negative of the side change: same sides and fields, the drawn module is read as it is."""
    window = castellated
    drawn = window._fp_probe_footprint
    redraws = _count_redraws(window, monkeypatch)
    _rows, pads, _stacks = window._pin_pad_table_lists()
    assert redraws == [] and pads == drawn.pads and window._probe_footprint() is drawn


def test_a_package_edited_in_place_is_stale(probe):
    window = probe
    # The SAME package object gains a pad: the identity matches, the inputs do not.
    window.package_geometry.pins.append(PinSpec("5", 0.0, 4.0, 1.2, .6))
    assert not window._probe_footprint_drawn()
    _rows, pads, _stacks = window._pin_pad_table_lists()
    assert _numbers(pads) == ["1", "2", "3", "4", "5"]


def test_an_equal_copy_of_the_package_is_not_stale(probe, monkeypatch):
    """Negative of the in-place edit: another object with the same values builds the same footprint."""
    window = probe
    drawn = window._fp_probe_footprint
    window.package_geometry = replace(window.package_geometry, pins=list(window.package_geometry.pins))
    redraws = _count_redraws(window, monkeypatch)
    assert window._probe_footprint_drawn() and window._probe_footprint() is drawn
    window._pin_pad_table_lists()
    assert redraws == []


def test_an_assumed_size_and_a_declared_one_are_different_inputs():
    """Review of M12, finding 6: `AssumedSize(1.2) == 1.2`, yet only the assumed size may be
    reduced, so the two build different pads. Negative: equal values of the same type
    give equal keys, and a list order still matters."""
    from dataclasses import dataclass
    from kicadgen.generators.castellated_module import AssumedSize

    @dataclass
    class Side:
        """A parameter set with one size field."""
        pad_width: float
        pads: list

    assumed = gui._typed_inputs_key(Side(AssumedSize(1.2), [1, 2]))
    declared = gui._typed_inputs_key(Side(1.2, [1, 2]))
    assert Side(AssumedSize(1.2), [1, 2]) == Side(1.2, [1, 2]), "equal by value: the old key"
    assert assumed != declared
    assert gui._typed_inputs_key(Side(1.2, [1, 2])) == declared
    assert gui._typed_inputs_key(Side(1.2, [2, 1])) != declared


def test_nan_keys_equal_themselves():
    """Review of the M12 fixes, finding 3: two separate NaN floats give the same key.
    Negative: a number is still not NaN."""
    nan_a, nan_b = float("nan"), float("nan")
    assert gui._typed_inputs_key([nan_a]) == gui._typed_inputs_key([nan_b])
    assert gui._typed_inputs_key([nan_a]) != gui._typed_inputs_key([1.0])


def test_one_probe_operation_builds_the_inputs_once(probe, monkeypatch):
    """Review of M12, finding 7: a pin click asked for the parameters four to six times
    (~5 ms each on 400 pads). Negative twin: two operations, with an edit between them,
    each read the inputs again (the memo never outlives its operation)."""
    window = _symbol_window(probe, False)
    window.symbol_tab._select_pins({"1"}, "1")  # drawn once, so the next ones only read
    calls = []
    original = window._quiet_preview_params

    def counted():
        calls.append(1)
        return original()
    monkeypatch.setattr(window, "_quiet_preview_params", counted)
    window._apply_cross_probe(announce=True)
    assert len(calls) == 1
    calls.clear()
    window._apply_cross_probe()
    window._pin_pad_table_lists()
    assert len(calls) == 2, "one read per operation, never shared between them"


# ── M2: a pad renumbering keeps the probe on the same physical pin ───────

def _swap_pads(window, first, second, refresh=False):
    """Swap the numbers of the package pads `first` and `second` as one footprint draft edit.

    As in the app, from the Footprint tab: the symbol tab is refreshed only
    when `refresh` asks (the app does it when the tab is entered). The M12
    test refreshed it by hand right after the edit, an order the app does
    not follow, and missed review finding 1.
    """
    pins = list(window.package_geometry.pins)
    a = next(i for i, pin in enumerate(pins) if pin.number == first)
    b = next(i for i, pin in enumerate(pins) if pin.number == second)
    pins[a], pins[b] = replace(pins[a], number=second), replace(pins[b], number=first)
    assert window._edit_footprint_draft({"package_pins": pins})
    if refresh:
        window._refresh_symbol_tab()


def _symbol_window(window, pending):
    """The probe window with the symbol loaded; with `pending`, an unapplied symbol edit (renumbering via `renumber_pins`)."""
    window.pinout = [{"pin": n, "name": f"P{n}"} for n in "1234"]
    window._refresh_symbol_tab(force=True)
    if pending:
        assert window.symbol_tab.set_pin_name("3", "XX") == ""
        assert window.symbol_tab.has_pending_edits()
    return window


@pytest.fixture
def renumbering(probe):
    """The probe window with a pending symbol edit, so a pad renumbering goes through `SymbolTab.renumber_pins`."""
    return _symbol_window(probe, True)


@pytest.mark.parametrize("pending", [True, False], ids=["symbol edits pending", "no symbol edit"])
@pytest.mark.parametrize("refresh", [False, True], ids=["seen from the Footprint tab", "after the symbol tab"])
def test_a_swap_keeps_the_symbol_probe_on_the_same_physical_pad(probe, pending, refresh):
    """CONTRACT CHANGED (review of M12, finding 1): the probe keeps the numbering it was made
    in and each view translates it; the ring stays on the same copper at once, whether
    or not the symbol tab was refreshed and whether or not it holds edits."""
    window = _symbol_window(probe, pending)
    window.symbol_tab._select_pins({"1"}, "1")
    assert window._probe_state() == ("symbol", ("1",))
    centre = _probe_pads(window)["1"]
    window.messages.clear()
    _swap_pads(window, "1", "2", refresh=refresh)
    if refresh and not pending:
        # Without edits the symbol tab is reloaded and its selection, which
        # IS the probe, goes: nothing is rung anywhere, never a wrong pad.
        assert window._probe_state() == (None, ()) and _probe_pads(window) == {}
        return
    assert window._probe_state()[0] == "symbol"
    assert window._probe_numbers_for("footprint") == ("2",), "the same copper is pad 2 in the draft"
    assert _probe_pads(window) == {"2": centre}, "the same physical pad is outlined"
    assert window.messages == [], "a renumbering is no selection to announce"
    if refresh and pending:
        assert window.symbol_tab._selection_ids() == {"2"}, "the selection followed the pin"
    window._draw_preview()
    assert _probe_pads(window) == {"2": centre}


def test_a_pad_probe_made_after_a_swap_is_never_renamed_twice(renumbering):
    """Review of M12, finding 2: a pad probe made AFTER the swap is in the draft's numbering
    already; the symbol rings it in its own numbering before and after its refresh, and
    the STEP scene is asked for the applied number of the same copper."""
    window = renumbering
    index = next(i for i, pin in enumerate(window.package_geometry.pins) if pin.number == "1")
    _swap_pads(window, "1", "2")
    window._select_footprint_pad(index)  # physical pad A, numbered 2 in the draft
    assert window._probe_state() == ("footprint", ("2",))
    assert window.symbol_tab.probed_pins() == ["1"], "the symbol, not yet renumbered, calls pad A 1"
    window._refresh_symbol_tab()
    assert window._probe_state() == ("footprint", ("2",))
    assert window.symbol_tab.probed_pins() == ["2"], "renumbered: pad A is row 2, rung once"
    assert window._fp_selected_pads() == [index]
    assert window._probe_numbers_for("step") == ("1",), "the scene still numbers pad A 1"


@pytest.mark.parametrize("swap, step", [(("1", "2"), ("1",)), (None, ("1",)), (("3", "4"), ("1",))],
                         ids=["swap of the probed pad", "no draft", "swap of other pads"])
def test_the_step_viewer_is_asked_in_the_numbering_of_its_scene(renumbering, monkeypatch, swap, step):
    """Review of M12, finding 3: a draft never regenerates the scene, whose terminals carry
    the applied numbers; the footprint follows the draft. Structural twin: without a
    swap of the probed pad both numberings agree."""
    window = renumbering
    asked = []
    monkeypatch.setattr(window, "_viewer_tool", lambda name: (lambda numbers: asked.append(tuple(numbers))))
    window.symbol_tab._select_pins({"1"}, "1")
    if swap:
        _swap_pads(window, *swap)
    asked.clear()
    window._apply_3d_probe()
    assert asked == [step]
    assert window._probe_numbers_for("footprint") == (("2",) if swap == ("1", "2") else ("1",))


def test_the_step_numbering_is_the_scene_s_even_after_the_draft_is_applied(renumbering, monkeypatch):
    """Review of the M12 fixes, finding 1: a pad «Applica» (or an undo) changes the applied
    pads without regenerating the scene; the scene's own keys, recorded when its STEP was
    written, decide. Negative: without a record, an up-to-date STEP follows the applied pads."""
    window = renumbering
    scene_keys = window._electrical_pad_keys(window.package_geometry.pins)
    window.symbol_tab._select_pins({"1"}, "1")
    _swap_pads(window, "1", "2")
    monkeypatch.setattr(window, "_fp_applied", None)  # as after «Applica»: the draft IS the applied state
    assert window._probe_numbers_for("footprint") == ("2",)
    _step_records(window, monkeypatch, stale=False)
    monkeypatch.setattr(window, "_step_probe_keys", None)
    assert window._probe_numbers_for("step") == ("2",), "no record, STEP pads match: the applied pads"
    monkeypatch.setattr(window, "_step_probe_keys", scene_keys)
    assert window._probe_numbers_for("step") == ("1",), "the scene still calls that copper 1"


def _step_records(window, monkeypatch, stale, recorded=True):
    """Give the STEP real pad records (or none) and let their comparison with the current pads answer `stale`."""
    params, _host = window._footprint_inputs_now()
    monkeypatch.setattr(window, "_step_source_pads", window._pad_records_of(params) if recorded else None)
    monkeypatch.setattr(window, "_records_differ_cached", lambda _a, _b: stale)


@pytest.mark.parametrize("stale, recorded, step", [(True, True, ()), (False, False, ()), (False, True, ("1",))],
                         ids=["pads differ", "no pad record (older project)", "pads match"])
def test_without_a_numbering_record_only_matching_step_pads_are_probed(renumbering, monkeypatch,
                                                                         stale, recorded, step):
    """Finding 1 of the review of the M12 fixes, reopened project: decided on the pad records
    themselves (never on the first alignment code, which says `step_unbuildable` over stale
    pads); stale or unknown pads ring no terminal."""
    window = renumbering
    window.symbol_tab._select_pins({"1"}, "1")
    monkeypatch.setattr(window, "_step_probe_keys", None)
    monkeypatch.setattr(window, "_step_alignment_block", lambda: ("step_unbuildable", "no body"))
    _step_records(window, monkeypatch, stale, recorded)
    assert window._probe_numbers_for("step") == step


@pytest.mark.parametrize("probing", [True, False], ids=["probe held", "no probe"])
def test_a_new_scene_is_sent_the_probe_again(probe, monkeypatch, tmp_path, probing):
    """Finding 1, second part: the viewer keeps the numbers it was sent; a new generated
    scene gets them again in its numbering. Negative: with no probe nothing is sent."""
    window = _symbol_window(probe, False)
    if probing:
        window.symbol_tab._select_pins({"1"}, "1")
    sent = []
    monkeypatch.setattr(window.preview_3d, "render_mesh", lambda path: None, raising=False)
    monkeypatch.setattr(window, "_apply_3d_probe", lambda: sent.append(1))
    window._apply_generated_mesh(tmp_path / "x.preview.json")
    assert (sent == [1]) is probing


@pytest.mark.parametrize("shown", [True, False], ids=["new scene shown", "new scene never shown"])
def test_a_written_step_s_numbering_becomes_current_only_with_its_scene(probe, monkeypatch, tmp_path, shown):
    """Finding 3 of the review of the M12 fixes: the keys of a written STEP wait for its scene.
    Negative: a preparation that failed (no `_apply_generated_mesh`) leaves the old scene's
    numbering current."""
    window = probe
    old = window._step_probe_keys
    new = [("9", ("other",))]
    window._step_probe_keys_pending = new
    window._step_probe_pending_mesh = tmp_path / "x.preview.json"
    monkeypatch.setattr(window.preview_3d, "render_mesh", lambda path: None, raising=False)
    if shown:
        window._apply_generated_mesh(tmp_path / "x.preview.json")
    assert window._step_probe_keys == (new if shown else old)


@pytest.mark.parametrize("same_mesh", [True, False], ids=["the pending scene's mesh", "another mesh"])
def test_any_render_of_the_new_scene_makes_its_numbering_current(probe, monkeypatch, tmp_path, same_mesh):
    """Round 3 of the review of the M12 fixes, finding 1: a display toggle that renders the
    new mesh before `_apply_generated_mesh` makes its numbering current too. Negative: the
    render of another mesh leaves it pending, and a pending numbering probes nothing."""
    window = probe
    new = [("9", ("other",))]
    mesh = tmp_path / "new.preview.json"
    window._step_probe_keys_pending = new
    window._step_probe_pending_mesh = mesh
    window.symbol_tab._select_pins({"1"}, "1")
    assert window._probe_numbers_for("step") == (), "pending: the scene's numbering is unknown"
    shown = mesh if same_mesh else tmp_path / "old.preview.json"
    monkeypatch.setattr(window, "_last_mesh_path", shown)
    monkeypatch.setattr(window.preview_3d, "render_mesh", lambda path: None, raising=False)
    window._render_mesh_for_toggle(shown)
    assert (window._step_probe_keys == new) is same_mesh
    assert ("_step_probe_keys_pending" in window.__dict__) is not same_mesh


@pytest.mark.parametrize("matches", [True, False], ids=["STEP file is the recorded one", "STEP file replaced"])
def test_the_step_numbering_is_trusted_only_for_the_recorded_file(probe, monkeypatch, matches):
    """Round 3, finding 2: a STEP put back from a backup is not the file the keys describe."""
    window = probe
    window.symbol_tab._select_pins({"1"}, "1")
    monkeypatch.setattr(window, "_step_source_file", {"size": 1, "sha256": "x"})
    monkeypatch.setattr(window, "_step_file_matches_record", lambda: matches)
    assert window._probe_numbers_for("step") == (("1",) if matches else ())


#: Pad keys as `_pad_identity` builds them: (x, y, length, width, ...).
_A = (-1.0, 0.0, 0.6, 0.6)
_B = (1.0, 0.0, 0.6, 0.6)


@pytest.mark.parametrize("selected, step", [
    ([("1", (1.0, 0.0, 0.7, 0.7)), ("2", (-1.0, 0.0, 0.7, 0.7))], None),
    ([("1", (-1.0, 0.0, 0.7, 0.7)), ("2", (1.0, 0.0, 0.7, 0.7))], "1"),
    ([("1", (-3.0, 0.0, 0.6, 0.6)), ("2", _B)], "1"),
], ids=["swap with every pad resized", "every pad only resized", "pad 1 only moved to a free place"])
def test_the_step_refuses_an_unfollowed_number_only_when_its_place_is_another_pin_s(probe, monkeypatch,
                                                                                     selected, step):
    """Rounds 4-5 of the review of the M12 fixes: a swap made with a size change of every pad
    follows nothing, and number 1 must not light the scene's terminal 1, which sits where pin 2
    is now. Negatives (round 5, M1, a regression of round 4): a pad only resized, or only
    moved to a free place, is still that pin's terminal in a stale scene. The footprint view
    always keeps the number (its pad 1 IS pin 1)."""
    window = probe
    scene = [("1", _A), ("2", _B)]
    window._cross_probe = ("symbol", ("1",))
    window._cross_probe_basis = selected
    monkeypatch.setattr(window, "_probe_view_keys", lambda view: scene if view == "step" else selected)
    assert window._probe_translation("step") == [("1", step)]
    assert window._probe_translation("footprint") == [("1", "1")]


@pytest.mark.parametrize("failure", ["preparation", "render"])
def test_a_scene_that_failed_to_load_is_unknown_and_a_later_render_still_takes_it(probe, monkeypatch, qapp,
                                                                                  tmp_path, failure):
    """Rounds 5-6 of the review of the M12 fixes: once nothing is on its way any more, the
    probe says «non nota ... rigenera», the status line that said «loading» is told again,
    and a later SUCCESSFUL render of the same mesh still makes its numbering current."""
    window = probe
    window.preview_3d.probe_answer = lambda numbers: {"found": list(numbers), "missing": [], "declared": True}
    window.preview_3d.set_probe_pins = window.preview_3d.probe_answer
    mesh = tmp_path / "new.preview.json"
    keys = window._electrical_pad_keys(window.package_geometry.pins)
    window._step_probe_keys_pending = keys
    window._step_probe_pending_mesh = mesh
    on_its_way = {"now": True}
    monkeypatch.setattr(window, "_step_scene_on_its_way", lambda: on_its_way["now"])
    window.symbol_tab._select_pins({"1"}, "1")
    assert "Modello STEP in caricamento" in window.messages[-1]
    on_its_way["now"] = False  # the failing request is over
    if failure == "preparation":
        window._generated_mesh_unavailable(mesh, None, "broken")
    else:
        def broken(_path):
            raise RuntimeError("broken")
        monkeypatch.setattr(window.preview_3d, "render_mesh", broken, raising=False)
        window._apply_generated_mesh(mesh)
    qapp.processEvents()
    assert window._step_numbering_unknown(window._probe_view_keys("step")) == "unknown"
    assert "rigenera il modello STEP" in window.messages[-1] and "caricamento" not in window.messages[-1]
    monkeypatch.setattr(window, "_last_mesh_path", mesh)
    monkeypatch.setattr(window.preview_3d, "render_mesh", lambda path: None, raising=False)
    window._render_mesh_for_toggle(mesh)
    assert window._step_probe_keys == keys and "_step_probe_keys_pending" not in window.__dict__


def test_a_data_edit_during_the_preparation_ends_loading(probe, monkeypatch, tmp_path):
    """Round 6, finding 1: a data edit drops the preparation without any callback; nothing is
    on its way, so the numbering is unknown, not «loading» for ever. Negative: while the
    preparation runs it is «loading»."""
    window = probe
    window._step_probe_keys_pending = window._electrical_pad_keys(window.package_geometry.pins)
    window._step_probe_pending_mesh = tmp_path / "new.preview.json"
    monkeypatch.setattr(window, "_mesh_request", ("token", 0, None, None))
    assert window._step_numbering_unknown(window._probe_view_keys("step")) == "loading"
    window._drop_mesh_request()
    assert window._step_numbering_unknown(window._probe_view_keys("step")) == "unknown"


@pytest.mark.parametrize("mesh_known", [True, False], ids=["scene loading", "scene never coming"])
def test_a_loading_scene_is_said_and_told_again_when_it_arrives(probe, monkeypatch, tmp_path, mesh_known):
    """Round 4, finding 2: while the new scene loads the status bar says so (never «regenerate»)
    and its arrival tells what is lit. Negative: a pending numbering with no mesh coming is
    unknown, with the regeneration remedy."""
    window = probe
    window.preview_3d.probe_answer = lambda numbers: {"found": list(numbers), "missing": [], "declared": True}
    window.preview_3d.set_probe_pins = window.preview_3d.probe_answer
    mesh = tmp_path / "new.preview.json"
    window._step_probe_keys_pending = window._electrical_pad_keys(window.package_geometry.pins)
    monkeypatch.setattr(window, "_step_scene_on_its_way", lambda: True)  # its preparation runs
    if mesh_known:
        window._step_probe_pending_mesh = mesh
    window.symbol_tab._select_pins({"1"}, "1")
    assert ("Modello STEP in caricamento" in window.messages[-1]) is mesh_known
    assert ("rigenera il modello STEP" in window.messages[-1]) is not mesh_known
    if mesh_known:
        monkeypatch.setattr(window, "_last_mesh_path", mesh)
        monkeypatch.setattr(window.preview_3d, "render_mesh", lambda path: None, raising=False)
        window._render_mesh_for_toggle(mesh)
        assert "terminali 1 evidenziati" in window.messages[-1]


def test_pad_renames_follows_identities_saved_with_int_drills_or_negative_zero():
    """Round 4, finding 3: identities saved before the normalisation (drill 1, x -0.0) still
    follow the same copper read now as 1.0 and 0.0. Negative: another drill is another copper."""
    from kicadgen.core.pad_numbering import pad_renames
    old = [("1", (-0.0, 0.0, 1)), ("2", (2.0, 0.0, 1))]
    swapped = [("2", (0.0, 0.0, 1.0)), ("1", (2.0, 0.0, 1.0))]
    assert pad_renames(old, swapped) == {"1": "2", "2": "1"}
    other_drill = [("2", (0.0, 0.0, 1.2)), ("1", (2.0, 0.0, 1.2))]
    assert pad_renames(old, other_drill) == {}


def test_the_copper_identity_ignores_int_float_and_negative_zero(probe):
    """Round 3, finding 3: one copper gives one key, so 1 and 1.0, -0.0 and 0.0 agree (also by `repr`).
    Negative: a different drill is still another copper."""
    pin = PINS[0]
    same = gui.MainWindow._pad_identity
    assert same(replace(pin, drill_mm=1)) == same(replace(pin, drill_mm=1.0))
    assert repr(same(replace(pin, x_mm=-0.0))) == repr(same(replace(pin, x_mm=0.0)))
    assert same(replace(pin, drill_mm=1.0)) != same(replace(pin, drill_mm=1.1))


def test_the_step_numbering_is_saved_with_the_project_and_read_back(probe):
    """Finding 1: a reopened project keeps the scene's numbering. Negative: a malformed or
    absent value, or keys without the STEP's pad records, read as unknown (None)."""
    window = probe
    window._step_source_pads = [("1", "smd", 0.0, 0.0, 0.0, 1.0, 1.0, (), (0.0, 0.0))]
    state = window._project_state()
    saved = state["step_probe_keys"]
    assert gui._valid_probe_keys(saved) == [(n, tuple(i)) for n, i in saved]
    assert [(n, tuple(i)) for n, i in saved] == [(n, tuple(i)) for n, i in window._step_probe_keys]
    assert gui._valid_probe_keys([["1", "not a list"]]) is None
    assert gui._valid_probe_keys(None) is None
    window._apply_project_state(dict(state, step_source_pads=None))
    assert window._step_probe_keys is None


def test_an_unknown_step_numbering_is_said_in_the_status_bar(renumbering, monkeypatch):
    """Finding 2 of the review of the M12 fixes: nothing ringed in the scene is said, with
    the remedy. Negative: a known numbering lists the terminals in the selected numbering."""
    window = renumbering
    window.preview_3d.probe_answer = lambda numbers: {"found": list(numbers), "missing": [], "declared": True}
    _step_records(window, monkeypatch, stale=True)
    monkeypatch.setattr(window, "_step_probe_keys", None)
    window.symbol_tab._select_pins({"1"}, "1")
    assert "numerazione dei terminali della scena non nota (modello generato da altri pad)" in window.messages[-1]
    # Round 3, finding 4: no record at all is unknown WITHOUT the claim of other pads.
    _step_records(window, monkeypatch, stale=False, recorded=False)
    window.symbol_tab._select_pins({"3"}, "3")
    assert "numerazione dei terminali della scena non nota, nessuno" in window.messages[-1]
    assert "altri pad" not in window.messages[-1]
    monkeypatch.setattr(window, "_step_probe_keys", window._electrical_pad_keys(window.package_geometry.pins))
    window.symbol_tab._select_pins({"2"}, "2")
    assert "terminali 2 evidenziati" in window.messages[-1]
    assert "non nota" not in window.messages[-1]


def _without_pad_one_and_two_renamed(window, move_one=False):
    """A draft where pad 1's copper is gone (deleted, or moved and renumbered 9) and pad 2 is renumbered 1."""
    pins = list(window.package_geometry.pins)
    one = next(i for i, pin in enumerate(pins) if pin.number == "1")
    two = next(i for i, pin in enumerate(pins) if pin.number == "2")
    pins[two] = replace(pins[two], number="1")
    if move_one:
        pins[one] = replace(pins[one], number="9", x_mm=pins[one].x_mm - 3.0)
    else:
        del pins[one]
    assert window._edit_footprint_draft({"package_pins": pins})


@pytest.mark.parametrize("move_one", [False, True], ids=["pad 1 deleted", "pad 1 moved and renumbered"])
def test_a_pin_whose_pad_is_gone_is_missing_not_another_pad(renumbering, move_one):
    """Review of the M12 fixes, finding 2: pad 2 renamed to 1 must not take pin 1's ring."""
    window = renumbering
    window.symbol_tab._select_pins({"1"}, "1")
    _without_pad_one_and_two_renamed(window, move_one)
    assert window._probe_numbers_for("footprint") == ()
    assert _probe_pads(window) == {}
    assert window._draw_footprint_probe() == ([], ["1"]), "pin 1 is missing, under the number the user chose"


def test_a_pad_moved_without_renumbering_keeps_its_ring(renumbering):
    """Negative twin of finding 2: no other pad took number 1, so the moved pad 1 is pin 1."""
    window = renumbering
    window.symbol_tab._select_pins({"1"}, "1")
    pins = list(window.package_geometry.pins)
    one = next(i for i, pin in enumerate(pins) if pin.number == "1")
    pins[one] = replace(pins[one], x_mm=pins[one].x_mm - 3.0)
    assert window._edit_footprint_draft({"package_pins": pins})
    assert window._probe_numbers_for("footprint") == ("1",)
    assert set(_probe_pads(window)) == {"1"}


def test_a_swap_drops_a_pad_probe_with_its_selection_and_rings_no_other_pin(renumbering):
    """A pad selection belongs to the pad numbers it was made on (`_fp_selected_pads`): other numbers clear it.

    The probe it made goes with it, so no ring is left on a pin under a
    number that now names another pad.
    """
    window = renumbering
    index = next(i for i, pin in enumerate(window.package_geometry.pins) if pin.number == "1")
    window._select_footprint_pad(index)
    assert window._probe_state() == ("footprint", ("1",)) and window.symbol_tab.probed_pins() == ["1"]
    _swap_pads(window, "1", "2", refresh=True)
    assert window._probe_state() == (None, ())
    assert window.symbol_tab.probed_pins() == []


@pytest.mark.parametrize("mapping, rung", [({"1": "2", "2": "1"}, ["2"]), ({"3": "4", "4": "3"}, ["1"])],
                         ids=["swap of the ringed pin", "swap of other pins"])
def test_the_symbol_probe_rings_follow_a_renumbering(qapp, mapping, rung):
    """The rings another view asked for follow the pin they ring (`SymbolTab.renumber_pins`), quietly."""
    from test_review_r2_s11_1119 import _close, _tab
    tab = _tab(("1", "2", "3", "4"))
    try:
        told = []
        tab.pins_selection_changed.connect(told.append)
        tab.set_probe_pins(["1"])
        assert tab.probed_pins() == ["1"]
        assert tab.renumber_pins(mapping)
        assert tab.probed_pins() == rung
        assert told == [], "a renumbering announces nothing"
    finally:
        _close(tab)


def test_a_swap_that_does_not_touch_the_probed_pin_leaves_the_probe(renumbering):
    """Negative of the swap: the renumbering maps 3 <-> 4, the probed pin 1 keeps its number and pad."""
    window = renumbering
    window.symbol_tab._select_pins({"1"}, "1")
    centre = _probe_pads(window)["1"]
    _swap_pads(window, "3", "4", refresh=True)
    assert window._probe_state() == ("symbol", ("1",))
    assert _probe_pads(window) == {"1": centre}


# ── L3: «in aggiornamento» only while a STEP job runs ────────────────────

class _RunningWorker:
    """A worker slot stand-in: `isRunning` answers what the test sets."""

    def __init__(self, running):
        self.running = running

    def isRunning(self):  # noqa: N802 - QThread's name
        return self.running


@pytest.fixture
def cleared_panel(window, monkeypatch):
    """The body panel on body B of a STEP scene with identities (tests/test_review_1119_m9_step.py's stand-in)."""
    pytest.importorskip("pyvistaqt")
    from tests.test_3d_view_tools_window import BODY, _scene
    from tests.test_review_1119_m9_step import ClearingViewer
    from tests.test_review_1119_w5a_step import OTHER_BODY
    window.package_geometry = PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(PINS))
    fake = ClearingViewer()
    window._install_preview_3d(fake)
    window._last_mesh_path = None
    fake.uids = {0: "a" * 32, 1: "b" * 32}
    _scene(window, fake, {0: BODY, 1: OTHER_BODY})
    window._show_3d_part_panel(1)
    worker = _RunningWorker(False)
    monkeypatch.setattr(window, "_cad3d_worker", worker)
    return window, fake, worker


def _panel_text(window):
    from tests.test_review_1119_m9_step import _shown
    return _shown(window)


def test_a_cleared_scene_says_updating_while_a_step_job_runs(cleared_panel, qapp):
    window, _viewer, worker = cleared_panel
    worker.running = True
    window._draw_preview_3d()
    assert not window.part_panel_3d.isHidden()
    assert "Modello STEP in aggiornamento" in _panel_text(window)
    # The job ends without a scene (a failed regeneration): the end of the
    # worker refreshes the panel, which no longer promises an update.
    worker.running = False
    window._refresh_3d_part_panel_soon()
    qapp.processEvents()
    assert "Modello STEP in aggiornamento" not in _panel_text(window)
    assert "Nessuna selezione" in _panel_text(window)
    assert not window.part_panel_3d.isHidden() and window._part_panel_3d_uid == "b" * 32


def test_a_cleared_scene_without_a_step_job_shows_the_empty_text(cleared_panel):
    """Negative: the same cleared scene with no job running promises nothing."""
    window, _viewer, _worker = cleared_panel
    window._draw_preview_3d()
    assert not window.part_panel_3d.isHidden()
    assert "Nessuna selezione" in _panel_text(window)
    assert "Modello STEP in aggiornamento" not in _panel_text(window)


@pytest.mark.parametrize("uid", [True, False], ids=["part with a uid", "part without a uid"])
@pytest.mark.parametrize("closed", [True, False], ids=["viewer closed", "viewer open"])
def test_a_closed_viewer_closes_the_body_panel(cleared_panel, monkeypatch, closed, uid):
    """Review of M12, finding 5: also a part without a uid (a named part, an older scene)."""
    window, viewer, _worker = cleared_panel
    if not uid:
        window._part_panel_3d_uid = ""
    monkeypatch.setattr(viewer, "is_closed", lambda: closed, raising=False)
    window._draw_preview_3d()
    assert window.part_panel_3d.isHidden() is closed


@pytest.mark.parametrize("still_running", [False, True], ids=["render over", "a STEP job still runs"])
def test_updating_ends_with_the_render_not_only_with_a_worker(cleared_panel, qapp, still_running):
    """Review of M12, finding 4: a render that clears the scene (e.g. it failed) while the
    render flag is up said «in aggiornamento» for ever, since only a worker's end refreshed
    the panel. Hiding the loading indicator refreshes it. Negative: a STEP job still running
    keeps the text."""
    window, _viewer, worker = cleared_panel
    window._rendering_3d = True
    window._draw_preview_3d()
    assert "Modello STEP in aggiornamento" in _panel_text(window)
    window._rendering_3d = False
    worker.running = still_running
    window._show_3d_loading(False)
    qapp.processEvents()
    assert ("Modello STEP in aggiornamento" in _panel_text(window)) is still_running


class _GenerationWorker(_RunningWorker):
    """A generation worker stand-in with the `body` it was started with (None = STEP deferred)."""

    def __init__(self, body):
        super().__init__(True)
        self.body = body


@pytest.mark.parametrize("body, on_its_way", [(object(), True), (None, False)],
                         ids=["generation with a STEP", "footprint only, STEP deferred"])
def test_a_generation_with_the_step_deferred_is_no_step_update(window, monkeypatch, body, on_its_way):
    """Review of M12, finding 4: a footprint-only generation produces no STEP scene."""
    monkeypatch.setattr(window, "_cad3d_worker", None)
    monkeypatch.setattr(window, "_worker", _GenerationWorker(body))
    monkeypatch.setattr(window, "_mesh_request", None)
    monkeypatch.setattr(window, "_pending_3d_render", None)
    monkeypatch.setattr(window, "_rendering_3d", False)
    assert window._step_scene_on_its_way() is on_its_way


def test_the_worker_slots_refresh_the_body_panel_when_they_end(window, qapp, monkeypatch):
    """`_track_background_work` hooks the panel refresh on the worker's end, as the output refresh."""
    from PyQt6.QtCore import QThread

    class Quick(QThread):
        """A worker whose work ends at once (QThread's own `run` would wait in an event loop)."""

        def run(self):
            return None
    worker = Quick()
    calls = []
    monkeypatch.setattr(window, "_refresh_3d_part_panel_soon", lambda: calls.append(1))
    window._track_background_work(worker)
    assert calls == [], "nothing before the worker ends"
    worker.start()
    assert worker.wait(5000)
    qapp.processEvents()
    assert calls == [1]


# ── L4: the body log line follows the draft's answer ─────────────────────

@pytest.mark.parametrize("taken", [True, False], ids=["draft takes it", "draft refuses it"])
def test_the_body_line_is_logged_only_when_the_draft_takes_it(probe, monkeypatch, taken):
    window = probe
    lines = []
    monkeypatch.setattr(window, "_append_log", lambda text, *_a, **_k: lines.append(str(text)))
    monkeypatch.setattr(window, "_edit_footprint_draft", lambda changes: taken)
    monkeypatch.setattr(window, "_body_dimensions_editable", lambda _package: True)
    monkeypatch.setattr(window, "_ask_measure_value", lambda _current: 16.0)
    assert window._edit_body_dimension(window.BODY_DIM_X) is taken
    assert any("corpo portato a 16.00" in line for line in lines) is taken
    lines.clear()
    # The mouse gesture of the body outline: a new size, centred where it was.
    assert window._commit_body_rect((-8.5, -5.0, 8.5, 5.0)) is taken
    assert any("corpo portato a 17.00" in line for line in lines) is taken


# ── L5: hidden is judged on the terminals that have geometry ─────────────

@pytest.fixture
def viewer(qapp):
    """A shown STEP viewer (as tests/test_cross_probe.py)."""
    pytest.importorskip("pyvistaqt")
    from kicadgen.gui.preview_3d_vtk import Preview3DVtk
    view = Preview3DVtk()
    view.resize(400, 300)
    view.show()
    qapp.processEvents()
    yield view
    view.close()
    qapp.processEvents()


def _two_terminals_of_pin_1(viewer, tmp_path):
    viewer.render_mesh(_write(tmp_path / "part.preview.json", [
        _part("Body", (0, 4, 0, 4, 0, 2)),
        _part("PinA", (0, 1, 0, 1, -3, 0), pin="1"),
        _part("PinB", (3, 4, 3, 4, -3, 0), pin="1")]))
    # PinB stands for a declared terminal without geometry to outline: it
    # is in the scene, with no actor that has bounds.
    viewer._part_actors["PinB"] = []


def test_a_pin_whose_terminals_with_geometry_are_hidden_is_hidden(viewer, tmp_path):
    _two_terminals_of_pin_1(viewer, tmp_path)
    assert viewer.set_part_visible("PinA", False)
    assert viewer.probe_answer(["1"]) == {"found": [], "hidden": ["1"], "missing": [], "declared": True}


def test_a_pin_without_any_terminal_with_geometry_is_missing(viewer, tmp_path):
    """Negative: nothing of pin 1 could ever be outlined, hidden or not, so it is missing."""
    _two_terminals_of_pin_1(viewer, tmp_path)
    viewer._part_actors["PinA"] = []
    assert viewer.probe_answer(["1"]) == {"found": [], "hidden": [], "missing": ["1"], "declared": True}
    assert viewer.set_part_visible("PinB", False) is not None
    assert viewer.probe_answer(["1"])["missing"] == ["1"]


def test_a_closed_viewer_says_so(viewer):
    assert viewer.is_closed() is False
    viewer.close()
    assert viewer.is_closed() is True
