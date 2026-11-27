"""@brief Cross-probe and pin/pad table fixes of the review of W5b, window side (M10b, 2026-11-19).

Each rule has a positive case and a negative twin that differ for a
structural reason:

- probes 1 and 2: with no BUILT footprint (no parameters to draw, or a
  geometry the generator refuses while its pads are drawn) a pin probe says
  «footprint not built», never «no pad numbered N», which only a built
  footprint can tell; a preview never drawn is drawn first;
- probe 3: a pad probe follows its selection through a redraw -- dropped
  when a new package (an analysis) clears the selection, kept by a plain
  redraw of the same package;
- probe 4: re-selecting the same pad after the symbol took the probe takes
  it back; a restyle or a redraw does not;
- probe 5: a mechanical hole (np_thru_hole) probes nothing, a plated pad does;
- probe 8: the outlines hide with «Pad (rame)», not with another layer;
- probe 9: the STEP viewer renders a probe change only while visible;
- probe 10: pin header and castellated footprints are probed too;
- table 2: the table reloads a stale symbol editor, never a pending draft;
- table 7: an open table follows the pads a worker replaced under it.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.footprint_view import PROBE_ITEM_ROLE  # noqa: E402
from test_cross_probe import _part, _probe_pads, _write, probe  # noqa: E402,F401 - `probe` is a fixture
from test_footprint_pad_drag import PINS, _show  # noqa: E402


def _package(pins=PINS):
    """A fresh SOIC-like package object with copies of `pins`."""
    return PackageGeometry(family="soic", body_length_mm=15, body_width_mm=10, pins=list(pins))


# ── Probes 1 and 2: no built footprint is not «no pad numbered N» ─────────

def test_without_parameters_the_probe_says_the_footprint_is_not_built(probe, monkeypatch):
    window = probe
    monkeypatch.setattr(window, "_preview_params", lambda: None)
    window._draw_preview()
    assert window._fp_probe_footprint is None
    window.symbol_tab._select_pins({"2"}, "2")
    message = window.messages[-1]
    assert "non costruito" in message and "nessun pad numerato" not in message
    assert _probe_pads(window) == {}


def test_a_built_footprint_without_the_number_still_says_no_pad_numbered(probe):
    window = probe
    window.symbol_tab._select_pins({"9"}, "9")
    message = window.messages[-1]
    assert "nessun pad numerato 9" in message and "non costruito" not in message


def test_a_geometry_the_generator_refuses_draws_its_pads_but_probes_as_not_built(probe, monkeypatch):
    window = probe

    def refused(_package):
        raise ValueError("pads overlap")
    monkeypatch.setattr(gui, "build_package", refused)
    window._draw_preview()
    assert window._fp_drawn_pad_items, "the package pads are still drawn"
    window.symbol_tab._select_pins({"2"}, "2")
    assert "non costruito" in window.messages[-1] and "nessun pad numerato" not in window.messages[-1]


def test_a_preview_never_drawn_is_drawn_before_the_pads_are_looked_up(probe):
    window = probe
    # CONTRACT CHANGED (review R1, M2): «never drawn» is the record of the
    # package the preview drew for, not the footprint attribute's absence.
    window._fp_probe_drawn_for = None
    window.symbol_tab._select_pins({"2"}, "2")
    assert set(_probe_pads(window)) == {"2"}
    assert "pad 2 evidenziati" in window.messages[-1]


# ── Probe 3: a pad probe follows its selection through a redraw ──────────

def test_a_new_package_drops_the_pad_probe_with_the_selection(probe):
    window = probe
    window._select_footprint_pad(2)  # pad «3»
    assert window._probe_state() == ("footprint", ("3",)) and window.symbol_tab.probed_pins() == ["3"]
    told = len(window.messages)
    # A new analysis: another package object, even with the same numbers.
    window.package_geometry = _package()
    window._draw_preview()
    assert window._fp_selected_pads() == []
    assert window._probe_state() == (None, ()) and window.symbol_tab.probed_pins() == []
    assert len(window.messages) == told, "a redraw is no selection: nothing said"


def test_a_redraw_of_the_same_package_keeps_the_pad_probe(probe):
    window = probe
    window._select_footprint_pad(2)
    window._draw_preview()
    assert window._fp_selected_pads() == [2]
    assert window._probe_state() == ("footprint", ("3",)) and window.symbol_tab.probed_pins() == ["3"]


# ── Probe 4: the same pad selected again takes the probe back ────────────

def test_reselecting_the_same_pad_after_the_symbol_took_the_probe_takes_it_back(probe):
    window = probe
    window._select_footprint_pad(2)
    window.symbol_tab._select_pins({"2"}, "2")
    assert window._probe_state() == ("symbol", ("2",))
    window._select_footprint_pad(2)  # the selection is unchanged
    assert window._probe_state() == ("footprint", ("3",))
    assert window.symbol_tab.probed_pins() == ["3"] and _probe_pads(window) == {}


def test_a_restyle_or_a_redraw_never_takes_the_probe_back_from_the_symbol(probe):
    window = probe
    window._select_footprint_pad(2)
    window.symbol_tab._select_pins({"2"}, "2")
    window._refresh_drawing_selection()
    window._draw_preview()
    assert window._probe_state() == ("symbol", ("2",))
    assert set(_probe_pads(window)) == {"2"}


# ── Probe 5: a mechanical hole is no pin ──────────────────────────────────

MECHANICAL = [PinSpec("1", -3.0, -2.0, 1.2, .6), PinSpec("2", 3.0, -2.0, 1.2, .6),
              PinSpec("MH", 0.0, 3.0, 1.5, 1.5, pad_type="np_thru_hole", shape="circle", drill_mm=1.0)]


@pytest.fixture
def mechanical(window, qapp, monkeypatch):
    """Two SMD pads and one non-plated mounting hole; the symbol has pins 1, 2 and «MH»."""
    window = _show(window, qapp, monkeypatch, _package(MECHANICAL))
    window.symbol_tab.set_data("X", [{"pin": number, "name": f"N{number}"} for number in ("1", "2", "MH")],
                               pad_ids=["1", "2"])
    return window


def test_a_mechanical_hole_selected_probes_nothing(mechanical):
    window = mechanical
    window._select_footprint_pad(2)  # the hole
    assert window._fp_selected_pads() == [2], "it is selected (movable) all the same"
    assert window._probe_state() == (None, ()) and window.symbol_tab.probed_pins() == []


def test_a_plated_pad_selected_with_the_hole_probes_only_the_pad(mechanical):
    window = mechanical
    window._select_footprint_pad(0)
    window._select_footprint_pad(2, additive=True)
    assert window._probe_state() == ("footprint", ("1",))
    assert window.symbol_tab.probed_pins() == ["1"]


# ── Probe 8: the outlines belong to the copper layer ─────────────────────

def _outlines_visible(window):
    return [item.isVisible() for item in window._fp_probe_items]


def test_hiding_the_copper_hides_the_outlines_and_showing_it_brings_them_back(probe):
    window = probe
    window.symbol_tab._select_pins({"2"}, "2")
    assert _outlines_visible(window) == [True]
    window._on_preview_layer_toggled("pads", False)
    assert _outlines_visible(window) == [False]
    # Drawn again while the layer is off (another pin selected): drawn hidden.
    window.symbol_tab._select_pins({"1"}, "1")
    assert _outlines_visible(window) == [False]
    window._on_preview_layer_toggled("pads", True)
    assert _outlines_visible(window) == [True]


def test_hiding_another_layer_leaves_the_outlines(probe):
    window = probe
    window.symbol_tab._select_pins({"2"}, "2")
    window._on_preview_layer_toggled("F.SilkS", False)
    assert _outlines_visible(window) == [True]


# ── Probe 9: the STEP viewer renders a probe change only while visible ───

@pytest.fixture
def viewer(qapp, tmp_path):
    """A real STEP viewer with one declared terminal «1», shown."""
    pytest.importorskip("pyvistaqt")
    from kicadgen.gui.preview_3d_vtk import Preview3DVtk
    view = Preview3DVtk()
    view.resize(400, 300)
    view.show()
    qapp.processEvents()
    view.render_mesh(_write(tmp_path / "part.preview.json", [
        _part("Body", (0, 4, 0, 4, 0, 2)), _part("Pin1", (0, 1, 0, 1, -3, 0), pin="1")]))
    yield view
    view.close()
    qapp.processEvents()


def _count_renders(view, monkeypatch):
    renders = []
    real = view.render
    monkeypatch.setattr(view, "render", lambda *a, **k: renders.append(1) or real(*a, **k))
    return renders


def test_a_visible_viewer_renders_the_probe_and_its_clear(viewer, monkeypatch):
    renders = _count_renders(viewer, monkeypatch)
    viewer.set_probe_pins(["1"])
    viewer.set_probe_pins(())
    assert len(renders) == 2 and viewer._probe_outlines == []


def test_a_hidden_viewer_forgets_the_probe_without_rendering(viewer, qapp, monkeypatch):
    viewer.set_probe_pins(["1"])
    viewer.hide()
    qapp.processEvents()
    renders = _count_renders(viewer, monkeypatch)
    viewer.set_probe_pins(())
    assert renders == [] and viewer._probe_outlines == [] and viewer.probed_terminals() == ()


# ── Probe 10: pin header and castellated footprints ──────────────────────

def _symbol_for(window, numbers):
    window.symbol_tab.set_data("X", [{"pin": number, "name": f"N{number}"} for number in numbers],
                               pad_ids=list(numbers))


def test_a_pin_header_pad_is_outlined_and_a_number_it_lacks_is_said(probe):
    window = probe
    window.package_geometry = None
    window._draw_preview()
    numbers = [str(pad.number) for pad in window._fp_probe_footprint.pads]
    assert numbers, "a pin header is drawn from the fields"
    _symbol_for(window, [numbers[0], "99"])
    window.symbol_tab._select_pins({numbers[0]}, numbers[0])
    assert set(_probe_pads(window)) == {numbers[0]}
    window.symbol_tab._select_pins({"99"}, "99")
    assert _probe_pads(window) == {} and "nessun pad numerato 99" in window.messages[-1]


def test_a_castellated_contact_is_outlined_on_its_pad(probe):
    from test_contact_style import dev_kit
    from kicadgen.generators.castellated_module import CONTACT_HALF_HOLE
    window = probe
    window._draw_preview_castellated(dev_kit(CONTACT_HALF_HOLE))
    _symbol_for(window, ["1", "23"])
    window.symbol_tab._select_pins({"23"}, "23")
    outlines = _probe_pads(window)
    assert set(outlines) == {"23"}
    pad = next(pad for pad in window._fp_probe_footprint.pads if str(pad.number) == "23")
    centre = outlines["23"]
    assert (round(centre.x() / gui._FP_PREVIEW_MM_TO_PX, 3), round(centre.y() / gui._FP_PREVIEW_MM_TO_PX, 3)) == \
        (round(pad.at[0], 3), round(pad.at[1], 3))


# ── Table 2: a stale symbol editor is reloaded, a pending draft is not ───

def _open_table(window, monkeypatch, while_open=None):
    """Open the pin/pad table from the window; run `while_open(dialog)` while it is up; return what it saw."""
    seen = {}

    def modal(dialog):
        seen["first"] = (list(dialog.rows), dialog.match)
        if while_open is not None:
            while_open(dialog)
        seen["last"] = (list(dialog.rows), dialog.match)
        return 0
    monkeypatch.setattr(window, "_run_modal", modal)
    window._show_pin_pad_table()
    return seen


def test_a_table_opened_on_a_stale_symbol_editor_reads_the_applied_pinout(probe, monkeypatch):
    window = probe
    # The project's pinout names pins 1-4, the editor still shows 1, 2, 3, 9.
    window.pinout = [{"pin": number, "name": f"P{number}"} for number in ("1", "2", "3", "4")]
    assert not window.symbol_tab.has_pending_edits()
    rows, match = _open_table(window, monkeypatch)["first"]
    assert match.matches, "no mismatch the files do not have"
    assert [row.number for row in rows] == ["1", "2", "3", "4"]


def test_a_table_opened_over_a_pending_symbol_draft_lists_the_draft(probe, monkeypatch):
    window = probe
    window.pinout = [{"pin": number, "name": f"P{number}"} for number in ("1", "2", "3", "4")]
    assert window.symbol_tab.set_pin_name("1", "EDITED") == ""
    assert window.symbol_tab.has_pending_edits()
    rows, match = _open_table(window, monkeypatch)["first"]
    # The user's draft is listed as it is: its pin 9 (no pad) is not reloaded away.
    assert not match.matches and match.pins_without_pad == ("9",)
    assert next(row for row in rows if row.number == "1").pin["name"] == "EDITED"


# ── Table 7: an open table follows a worker's change ─────────────────────

def test_an_open_table_lists_the_pads_a_worker_replaced_under_it(probe, monkeypatch):
    window = probe
    window.pinout = [{"pin": number, "name": f"P{number}"} for number in ("1", "2", "3", "4")]

    def analysis_finished(_dialog):
        # What an analysis worker's result does while the modal table is up.
        window.package_geometry = _package(PINS + [PinSpec("5", 0.0, 4.0, 1.2, .6)])
        window._draw_preview()
    seen = _open_table(window, monkeypatch, analysis_finished)
    assert "5" not in [row.number for row in seen["first"][0]]
    assert "5" in [row.number for row in seen["last"][0]], "the new pad is listed without reopening"


def test_the_table_reading_its_lists_does_not_refresh_itself_again(probe, monkeypatch):
    window = probe
    calls = []
    real = window._pin_pad_table_lists
    monkeypatch.setattr(window, "_pin_pad_table_lists", lambda: calls.append(1) or real())
    # The provider reloads the symbol editor and may redraw: no nested table refresh.
    seen = _open_table(window, monkeypatch, lambda dialog: dialog.refresh())
    assert len(calls) == 2, "one read to open, one for the explicit refresh"
    assert seen["last"][1] is not None
