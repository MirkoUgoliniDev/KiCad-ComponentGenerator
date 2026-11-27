"""@brief Re-review of 2026-11-21 (fixer H1), R1-F1 and R1-F2: which pads judge the pitch «Crea serie…» takes from the documents.

1. R1-F1 -- only the source's own run judges a declared pitch: walking the
   neighbours outward, the nearest one must stand on the lattice and the
   first one off it ends the run (another array of the same row), so two
   headers in one row keep their 2.54 mm pitch while a 2.0 mm row still
   contradicts 2.5 mm and a 1.27 mm row still contradicts 2.54 mm;
2. R1-F2 -- a source unlike its row (a square pin 1 among round pins) is
   judged by the row's own series, the nearest group of two or more identical
   pads; a lone odd pad, without such a group, still judges nothing.

Positive and negative cases differ structurally (where the off-lattice pad
stands relative to the source's run; whether a row of identical pads exists).
The rules run on the window's own methods over a stand-in object; no AI, no
network, no FreeCAD.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from kicadgen.gui.main_window import MainWindow  # noqa: E402
from tests.test_fix_1121_a1_lattice import _row, _stand_in  # noqa: E402


def _tht(number, x, size=1.6, shape="circle", y=0.0):
    """A through-hole pad of one series: `size` mm copper, 1.0 mm hole."""
    return PinSpec(str(number), x, y, size, size, pad_type="thru_hole", shape=shape, drill_mm=1.0)


# ── R1-F1: the source's own run ─────────────────────────────────────────────

def _two_headers(gap):
    """A 1 x 8 and a 1 x 6 header at 2.54 mm in one row, the second `gap` mm after the first's last pin."""
    first = [round(i * 2.54, 4) for i in range(8)]
    return first + [round(first[-1] + gap + i * 2.54, 4) for i in range(6)]


@pytest.mark.parametrize("source", [0, 3, 7, 8, 13])
def test_two_headers_in_one_row_keep_their_pitch(source):
    """The reviewer's probe: the second header (160 mil after the first) cancelled 2.54 for every pad."""
    xs = _two_headers(4.06)
    pins = [_tht(n, x) for n, x in enumerate(xs, start=1)]
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.54), source)[0] == 2.54


@pytest.mark.parametrize("xs, pitch, size", [
    ([0, 2, 4, 6, 8, 10], 2.5, (1.0, 1.0)),           # the nearest pad, 2 mm away, is off 2.5
    ([0, 1.27, 2.54, 3.81, 5.08], 2.54, (0.6, 0.6)),  # the nearest pad, 1.27 mm away, is off 2.54
])
def test_a_row_of_another_pitch_still_contradicts(xs, pitch, size):
    """Negative: the source's nearest neighbour is off the lattice, so its own run contradicts the value."""
    assert _row(xs, pitch, size)[0] is None


def test_the_walk_stops_at_the_first_pad_off_the_lattice():
    """Farther pads off the lattice beyond the run say nothing; a whole-pitch gap continues the run."""
    assert MainWindow._neighbour_multiple([(2.54, 0.01, True), (7.62, 0.01, True), (9.0, 0.01, True)], 2.54) == 1
    # Negative: the same off-lattice pad as the NEAREST neighbour contradicts.
    assert MainWindow._neighbour_multiple([(1.9, 0.01, True), (2.54, 0.01, True)], 2.54) == 0


def test_the_verdict_is_the_multiple_of_the_nearest_neighbour():
    """A run across a missing pin: the nearest pad two pitches away gives k = 2 (weaker evidence than k = 1)."""
    assert MainWindow._neighbour_multiple([(5.08, 0.01, True), (7.62, 0.01, True)], 2.54) == 2


# ── R1-F2: a source unlike its row ──────────────────────────────────────────

def _pin1_row(pitch_of_row):
    """A square 2.0 mm pin 1 at 0, then seven round 1.6 mm pins at `pitch_of_row`."""
    pins = [_tht(1, 0.0, 2.0, "rect")]
    return pins + [_tht(n, round((n - 1) * pitch_of_row, 4)) for n in range(2, 9)]


def test_a_square_pin_1_is_judged_by_its_row():
    """The reviewer's probe: no neighbour of pin 1's own series, so the declared 2.54 was dropped."""
    assert MainWindow._declared_array_pitch(_stand_in(_pin1_row(2.54), 2.54), 0)[0] == 2.54


def test_a_square_pin_1_in_a_row_of_another_pitch_contradicts():
    """Negative: the row judges, and a 1.27 mm row contradicts 2.54 from pin 1 too."""
    pins = [PinSpec("1", 0.0, 0.0, 1.0, 1.0, shape="rect")]
    pins += [PinSpec(str(n), round((n - 1) * 1.27, 4), 0.0, 0.6, 0.6) for n in range(2, 9)]
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.54), 0)[0] is None


def test_a_lone_odd_pad_still_judges_nothing():
    """Negative of the row rule: one pad of another kind in line is no row, the verdict stays silent."""
    neighbours = [(2.54, 0.01, False, (1.6, 1.6, "thru_hole"))]
    assert MainWindow._neighbour_multiple(neighbours, 2.54) is None
    # Two identical neighbours form a row and judge.
    neighbours.append((5.08, 0.01, False, (1.6, 1.6, "thru_hole")))
    assert MainWindow._neighbour_multiple(neighbours, 2.54) == 1


def test_the_nearest_row_judges_when_two_rows_of_other_kinds_are_in_line():
    """The group whose nearest pad is nearest decides: a far row of tabs on another lattice is not judged."""
    pins = [(2.54, 0.01, False, ("a",)), (5.08, 0.01, False, ("a",)),
            (20.3, 0.01, False, ("b",)), (23.3, 0.01, False, ("b",))]
    assert MainWindow._neighbour_multiple(pins, 2.54) == 1
    # Negative: with the tab row nearer, its 3.0 mm spacing contradicts 2.54.
    pins = [(3.0, 0.01, False, ("b",)), (6.0, 0.01, False, ("b",)),
            (12.7, 0.01, False, ("a",)), (15.24, 0.01, False, ("a",))]
    assert MainWindow._neighbour_multiple(pins, 2.54) == 0
