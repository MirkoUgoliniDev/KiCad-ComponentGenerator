"""@brief Review of 2026-11-21 (fixer A1), generality findings G10-1..G10-3: the pitch «Crea serie…» takes from the documents.

1. G10-1 -- a declared pitch agrees with a row only when the source's run
   stands on its lattice, to the rounding of two centres (never k times it);
   pads of another series (an exposed pad, a mounting hole) neither agree nor
   contradict (CONTRACT CHANGED by the re-review, R1-F1: the run, judged from
   its nearest neighbour, replaced «every neighbour of the series», see
   `test_fix_1121_h1_lattice.py`);
2. G10-2 -- the printing resolution is read from the centres as stored,
   never from the frame shift of a package given from pin 1;
3. G10-3 -- rows are judged in the package's frame: a package turned 90
   degrees reads its rows on the other screen axis, a package turned off
   the axes gives the dialog no declared value, and the dialog says why.

Each rule has a positive and a negative case that differ structurally. The
pure rules run on the window's own methods over a stand-in object; no AI, no
network, no FreeCAD.
"""
import types

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.core.tolerances import TerminalDimensions  # noqa: E402
from kicadgen.gui.main_window import MainWindow  # noqa: E402


def _stand_in(pins, pitch, spacing=None, **package):
    """An object carrying the package and the window methods `_declared_array_pitch` calls."""
    geometry = PackageGeometry(name="P", pins=pins, **package,
                               terminal_dimensions=TerminalDimensions.from_mapping({"pitch": {"nom_mm": pitch}}))
    fake = types.SimpleNamespace(package_geometry=geometry, _declared_row_spacing=spacing)
    fake._printed_half_unit = MainWindow._printed_half_unit
    fake._aligned_neighbours = lambda index: MainWindow._aligned_neighbours(fake, index)
    fake._neighbour_multiple = MainWindow._neighbour_multiple
    return fake


def _row(xs, pitch, size=(1.0, 1.0), spacing=None, extra=(), **package):
    """Pads of one series along X at `xs` (pad 1 first), plus `extra` PinSpecs; the declared values judged for pad 1."""
    pins = [PinSpec(str(n), x, 0.0, *size) for n, x in enumerate(xs, start=1)] + list(extra)
    return MainWindow._declared_array_pitch(_stand_in(pins, pitch, spacing, **package), 0)


# ── G10-1: every neighbour of the series on the lattice ─────────────────────

@pytest.mark.parametrize("xs, pitch, size", [
    ([0, 2, 4, 6, 8, 10], 2.5, (1.0, 1.0)),          # the pad 10 mm away is 4 x 2.5
    ([0, 2, 4, 6, 8], 2.5, (1.0, 1.0)),
    ([0, 2.54, 5.08, 7.62, 10.16], 2.0, (1.0, 1.0)),
    ([0, 1.27, 2.54, 3.81, 5.08], 2.54, (0.6, 0.6)),  # every other pad is on 2.54
])
def test_a_commensurate_row_contradicts_a_pitch_it_only_partly_meets(xs, pitch, size):
    """The reviewer's lattice probe: one far neighbour on the lattice agreed over the nearer ones off it."""
    assert _row(xs, pitch, size)[0] is None


@pytest.mark.parametrize("xs", [[0, 2.54, 5.08, 7.62], [0, 2.54, 7.62, 10.16]])
def test_a_row_on_the_lattice_agrees_gaps_included(xs):
    """Negative: every pad at a whole multiple (a missing pin is a gap, still on the lattice)."""
    assert _row(xs, 2.54)[0] == 2.54


def test_a_pad_of_another_series_in_line_neither_agrees_nor_contradicts():
    """A 3 mm mounting pad in the pins' row, off their lattice: the 2.54 mm pins still agree with 2.54."""
    tab = PinSpec("MP", 9.0, 0.0, 3.0, 3.0)
    assert _row([0, 2.54, 5.08], 2.54, extra=[tab])[0] == 2.54


def test_a_pad_of_the_series_off_the_lattice_contradicts():
    """Negative: the source's nearest neighbour, of the pins' own size, off the lattice is evidence against 2.54.

    CONTRACT CHANGED (re-review of 2026-11-21, R1-F1): the pad stood at 9.0 mm,
    BEYOND the run 0, 2.54, 5.08, and contradicted; a pad past the source's run
    may be another array of the same row (two headers), so it now ends the run
    instead (`test_fix_1121_h1_lattice.py`). The nearest neighbour still decides.
    """
    pin = PinSpec("4", -1.9, 0.0, 1.0, 1.0)
    assert _row([0, 2.54, 5.08], 2.54, extra=[pin])[0] is None


@pytest.mark.parametrize("far, agrees", [(10.16, True), (10.17, True), (10.19, False)])
def test_the_tolerance_is_two_roundings_however_many_pitches_away(far, agrees):
    """Four pitches away: 0.01 mm is two printed half-hundredths (agrees); 0.03 mm was within 4 x 0.01 before, not now."""
    assert (_row([0, far], 2.54)[0] is not None) is agrees


# ── G10-2: the resolution of the centres as stored ──────────────────────────

@pytest.mark.parametrize("origin, xs, extra", [
    ("body_center", [-0.33, 0.33], [(-0.33, 3.0), (0.33, 3.0)]),
    ("pin1", [0.0, 0.66], [(0.0, 3.0), (7.315, 3.0)]),
])
def test_centres_printed_to_hundredths_agree_whatever_the_origin(origin, xs, extra):
    """The reviewer's origin probe: from pin 1 the frame shift wrote four decimals and 0.66 contradicted 0.65."""
    pins = [PinSpec(str(n), x, y, 0.25, 0.8) for n, (x, y) in
            enumerate([(x, 0.0) for x in xs] + list(extra), start=1)]
    fake = _stand_in(pins, 0.65, origin=origin)
    assert MainWindow._declared_array_pitch(fake, 0)[0] == 0.65


def test_centres_printed_to_thousandths_still_contradict_from_pin_1():
    """Negative: 0.508 mm written with three decimals is not 0.5 mm, from pin 1 as from the body centre."""
    pins = [PinSpec("1", 0.0, 0.0, 0.25, 0.8), PinSpec("2", 0.508, 0.0, 0.25, 0.8), PinSpec("3", 7.315, 3.0, 0.25, 0.8)]
    assert MainWindow._declared_array_pitch(_stand_in(pins, 0.5, origin="pin1"), 0)[0] is None


# ── G10-3: the package's own frame ──────────────────────────────────────────

def _dip(orientation):
    """A 2 x 4 THT part, rows along X at 2.54 mm, 7.62 mm apart, turned by `orientation` degrees."""
    pins = [PinSpec(str(i + 1), i * 2.54, 0.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0)
            for i in range(4)]
    pins += [PinSpec(str(8 - i), i * 2.54, 7.62, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0)
             for i in range(4)]
    return _stand_in(pins, 2.54, 7.62, orientation_deg=orientation)


@pytest.mark.parametrize("orientation, expected", [(0, (2.54, 7.62)), (180, (2.54, 7.62)),
                                                   (90, (7.62, 2.54)), (270, (7.62, 2.54))])
def test_a_package_on_the_axes_reads_its_rows_on_the_right_screen_axis(orientation, expected):
    """Negative of the next one: a quarter turn swaps the axes, the values stay where the rows run."""
    assert MainWindow._declared_array_pitch(_dip(orientation), 0) == expected


@pytest.mark.parametrize("orientation", [30, 45, 60, 135])
def test_a_package_off_the_axes_gives_no_declared_value(orientation):
    """The reviewer's rotated probe: no aligned neighbour, so the lone-pad convention put 2.54 on screen X."""
    assert MainWindow._declared_array_pitch(_dip(orientation), 0) == (None, None)


def test_the_dialog_says_why_off_the_axes(window, qapp, monkeypatch):
    """«Crea serie…» on a package turned 30 degrees: the status bar names the turn; on the axes it says nothing."""
    from PyQt6.QtWidgets import QDialog

    from test_footprint_pad_commands import _package
    from test_footprint_pad_drag import _show
    pads = [PinSpec(str(n), (n - 1) * 2.54, 0.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0)
            for n in (1, 2, 3)]
    for orientation, said in ((30.0, True), (0.0, False)):
        package = _package(pads, orientation_deg=orientation,
                           terminal_dimensions=TerminalDimensions(roles={"pitch": {"nom_mm": 2.54}}))
        shown = _show(window, qapp, monkeypatch, package)
        shown.statusBar().clearMessage()
        monkeypatch.setattr(type(shown), "_run_modal", staticmethod(lambda _dialog: QDialog.DialogCode.Rejected))
        assert shown._show_pad_array_dialog(0) is False
        message = shown.statusBar().currentMessage()
        assert ("30°" in message) is said, message
