"""@brief Review of the third round, 2026-11-21 (fixer J1), M3-M1 and M3-L1: which pads judge the pitch «Crea serie…» takes.

1. M3-M1 -- the source's own series and, when the source is the odd one out
   of its row, the row's series are walked TOGETHER, nearest first: two
   headers in one row, EACH with a square pin 1 among round pins, keep their
   2.54 mm pitch (pin 1's only same-series neighbour, the other header's
   pin 1, stands beyond the row's run), while a real 2.0 mm row with an odd
   pin 1 still contradicts a declared 2.5 mm;
2. M3-L1 -- a pad whose neighbours are ALL of kinds no declared value can be
   judged on (a 1 x 2 header with an odd pin 1) is treated like a lone pad:
   the dialog's convention applies, as for a lone pad and a 1 x 2 header of
   identical pads; a row of two identical pads in line still judges.

Positive and negative cases differ structurally (where the off-lattice pad
stands relative to the run; whether a row of identical pads exists). The
rules run on the window's own methods over a stand-in object; no AI, no
network, no FreeCAD.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PinSpec  # noqa: E402
from kicadgen.gui.main_window import MainWindow  # noqa: E402
from test_fix_1121_a1_lattice import _stand_in  # noqa: E402


def _tht(number, x, size=1.6, shape="circle", y=0.0):
    """A through-hole pad: `size` mm copper, 1.0 mm hole."""
    return PinSpec(str(number), x, y, size, size, pad_type="thru_hole", shape=shape, drill_mm=1.0)


def _two_headers_with_square_pins_1(pitch=2.54, gap=4.06):
    """A 1 x 8 and a 1 x 6 header in one row, `gap` mm apart, each with a square 2.0 mm pin 1 among round 1.6 mm pins."""
    first = [round(i * pitch, 4) for i in range(8)]
    second = [round(first[-1] + gap + i * pitch, 4) for i in range(6)]
    pins = [_tht(1, 0.0, 2.0, "rect")] + [_tht(n, x) for n, x in enumerate(first[1:], start=2)]
    pins += [_tht(9, second[0], 2.0, "rect")] + [_tht(n, x) for n, x in enumerate(second[1:], start=10)]
    return pins


# ── M3-M1: own series and row series walked together ────────────────────────

@pytest.mark.parametrize("source", [0, 8])
def test_each_headers_square_pin_1_keeps_the_pitch(source):
    """The reviewer's probe: from pin 1 the only same-series neighbour (pin 9) is off the lattice: it gave (None, None)."""
    pins = _two_headers_with_square_pins_1()
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.54), source) == (2.54, None)


@pytest.mark.parametrize("source", [0, 8])
def test_square_pins_1_in_rows_of_another_pitch_still_contradict(source):
    """Negative: the same two headers at 2.0 mm with 2.5 declared: the nearest round pin is off 2.5."""
    pins = _two_headers_with_square_pins_1(pitch=2.0, gap=3.3)
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.5), source)[0] is None


def test_a_far_same_series_pad_beyond_the_run_does_not_override_it():
    """Unit form: the row's run (2.54, 5.08) on the lattice, pin 9 of the source's series off it beyond: the run decides."""
    neighbours = [(2.54, 0.01, False, ("round",)), (5.08, 0.01, False, ("round",)),
                  (7.62, 0.01, False, ("round",)), (21.84, 0.01, True, ("square",))]
    assert MainWindow._neighbour_multiple(neighbours, 2.54) == 1
    # Negative: the same far pad of the source's series as the ONLY judged
    # neighbour (no row of other pads) still contradicts.
    assert MainWindow._neighbour_multiple([(21.84, 0.01, True, ("square",))], 2.54) == 0


def test_a_pin_of_a_long_row_ignores_two_odd_pads_in_line():
    """The row's series joins only when it outnumbers the source's: two square pins 1 off the lattice do not judge pin 2."""
    pins = _two_headers_with_square_pins_1()
    # Pin 2 (index 1): its own round series has 11 copies, the squares 2.
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.54), 1) == (2.54, None)
    judged = MainWindow._judged_neighbours(_stand_in(pins, 2.54)._aligned_neighbours(1)[0])
    assert all(item[2] for item in judged), "only pin 2's own series judges"


def test_two_mounting_tabs_nearer_than_the_next_pin_neither_agree_nor_contradict():
    """Negative of the union: a pin with its own copies in line keeps them as judges, a pair of tabs off the lattice stays out."""
    pins = [_tht(n, round((n - 1) * 2.54, 4)) for n in range(1, 6)]
    tabs = [PinSpec("MP", -1.9, 0.0, 3.0, 3.0, pad_type="thru_hole", shape="circle", drill_mm=2.0),
            PinSpec("MP", 12.06, 0.0, 3.0, 3.0, pad_type="thru_hole", shape="circle", drill_mm=2.0)]
    assert MainWindow._declared_array_pitch(_stand_in(pins + tabs, 2.54), 0) == (2.54, None)


def test_equal_copy_counts_leave_the_source_series_alone():
    """Stated fragile case: as many copies of the source's series as of the row's, only the source's series judges."""
    neighbours = [(2.54, 0.01, True, ("sq",)), (5.08, 0.01, False, ("r",)), (7.62, 0.01, False, ("r",))]
    # Source + 1 copy (2) against 2 round pads: not more, so only the square judges.
    assert MainWindow._judged_neighbours(neighbours) == [neighbours[0]]
    # One more round pad and the row outnumbers the source: judged together.
    neighbours.append((10.16, 0.01, False, ("r",)))
    assert len(MainWindow._judged_neighbours(neighbours)) == 4


# ── M3-L1: neighbours that judge nothing are like no neighbour ─────────────

@pytest.mark.parametrize("pins", [
    [_tht(1, 0.0, 2.0, "rect"), _tht(2, 2.54)],      # odd pin 1 (the reviewer's case)
    [_tht(1, 0.0, 1.6, "rect"), _tht(2, 2.54)],      # same copper box: a copy
    [_tht(1, 0.0, 2.0, "rect")],                     # a lone pad
])
def test_a_1x2_header_with_an_odd_pin_1_takes_the_convention_like_a_lone_pad(pins):
    """The three cases agree now: the odd pin 1 gave (None, None)."""
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.54), 0) == (2.54, None)


def test_an_odd_pin_1_beside_a_row_of_another_pitch_is_not_lone():
    """Negative: two identical round pins at 2.0 mm form a row that judges, and contradicts 2.54: no convention."""
    pins = [_tht(1, 0.0, 2.0, "rect"), _tht(2, 2.0), _tht(3, 4.0)]
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.54), 0) == (None, None)


def test_an_odd_pin_1_with_its_one_neighbour_on_y_still_follows_the_convention():
    """Stated limit of the convention: one odd neighbour is no evidence of the row's axis, as for a lone pad."""
    pins = [_tht(1, 0.0, 2.0, "rect"), _tht(2, 0.0, y=2.54)]
    assert MainWindow._judged_neighbours(_stand_in(pins, 2.54)._aligned_neighbours(0)[1]) == []
    assert MainWindow._declared_array_pitch(_stand_in(pins, 2.54), 0) == (2.54, None)
