"""@brief Fixes of 2026-11-20 (G3): library comparison by position, family-name suggestions, ERC of a lone symbol.

@details Real run of 2026-11-20 (HANDOFF «RIPRESA 20/11», agent B):
- defect 2: the «Confronto con la libreria KiCad» row compared pads BY NUMBER
  only, so the same layout numbered another way (a library footprint with
  its own numbering) read as «positions differ». The COPPER pad sets are now
  also matched by position under the rigid symmetries of a footprint.
  CONTRACT CHANGED 2026-11-20 (generality audit G3): «each centre on the
  other pad's copper» only PROPOSES the pairs; «same layout» needs every
  hole to contain the other's hole centre (both ways) and every pad without
  a drill to share its centre within the comparison's tolerance; otherwise
  the row says the pads correspond by position but differ by up to X mm.
  Both outcomes say the numberings differ and leave the drawing to decide
  which is right. NPTH holes and paste-only apertures are left out.
  CONTRACT CHANGED 2026-11-20 (generality audit of G3b): the hole-radius
  verdict is gone -- it called 2.50 vs 2.54 mm pitch rows the same layout.
  ONE criterion for every pad type: «same layout» only when every paired
  centre agrees within the by-number comparison's tolerance; a systematic
  scale of the centres gets a «Passo diverso» / «Interasse delle file
  diverso» line along its axis; the map lists only renumbered pairs (natural
  order, bounded) and counts the others; mounting lands (blank or «MP») are
  paired apart and counted.
  CONTRACT CHANGED 2026-11-20 (generality audit of G3c): «same layout» is the
  tolerance test alone, the scale is looked for only when it fails, and its
  lengths are printed at six decimals; «Passo» / «Interasse» are named only
  from structure (aligned rows, the longer lines), neutral otherwise (2x2,
  staggered, circle), and one factor on both axes is one «Tutta la
  disposizione» line; mounting lands not in place make the headline say
  «piazzole di montaggio escluse»; the map counts NUMBERS («numeri
  invariati: N»).
  Positive cases (a chiral layout with one map, a DIP-8 numbered zigzag, a
  QFN with paste apertures, the same pitch with other drills, a scaled row,
  a library footprint with plated pegs the generated one lacks) and negative
  ones (another pitch with the same drills, another row spacing, one pad
  moved at the end of a row, another layout, the same numbering, another
  copper pad count, extra NUMBERED lands).
- defect 2, second part: «Scegli…» found no footprint for a part number whose
  family the library names «<stem>_Series»; `find_family_footprints` finds
  it as a SUGGESTION, never as a geometry witness. CONTRACT CHANGED
  2026-11-20 (G3): a stem holds a letter and may end at a letter-to-digit
  boundary.
- defect 10: the ERC of the symbol alone on its sheet reported «Input pin not
  driven»; that type is now a preview artefact, judged by TYPE, and every
  other type still reports.
All offline except the real-KiCad tests, skipped without kicad-cli, the KiCad
footprint library or the untracked generated component.
"""

import math
import os
import random
import time
from pathlib import Path

import pytest

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc
from kicadgen.services import library_footprints as lf
from test_library_compare import _footprint, _pad

REPO = Path(__file__).resolve().parent.parent


# ── library comparison by position ──────────────────────────────────────

def _tht(number, x, y, size=1.6, drill=0.8, shape="circle"):
    """One plated through-hole pad line, round by default."""
    sizes = size if isinstance(size, tuple) else (size, size)
    return _pad(number, x, y, kind="thru_hole", shape=shape, size=sizes, drill=drill)


#: A chiral four-pad layout: no mirror and no quarter turn maps it onto itself.
CHIRAL = [("1", 0.0, 0.0), ("2", 4.0, 0.0), ("3", 4.0, 2.0), ("4", 0.0, 5.0)]


def _declared(monkeypatch, tmp_path, text):
    """Declare a reference whose resolution gives a file holding `text`."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))


def _row(monkeypatch, tmp_path, generated, reference):
    """The one comparison row of two footprint texts."""
    _declared(monkeypatch, tmp_path, reference)
    (row,) = check.library_comparison_checks(generated, "Lib:Ref")
    return row


def _neutral_remedy(row):
    """Assert the remedy leaves the choice of numbering to the drawing and never calls it harmless."""
    assert "disegno quotato" in row.remedy and "non dice quale sia giusta" in row.remedy
    assert "non è un errore di geometria" not in row.remedy
    assert "corrispondenza dei pad" not in row.remedy


def test_the_same_copper_mirrored_and_renumbered_is_said_with_its_one_map(monkeypatch, tmp_path):
    """@brief Positive: the reference is the chiral layout mirrored in X, shifted and renumbered
    (1->3, 2->1, 3->4, 4->2). The row says «same layout», mirrored, that the two numberings
    differ, with that ONE map (a chiral layout admits no other), and not the by-number
    «positions differ».

    CONTRACT CHANGED 2026-11-20 (G3): the headline was «Stessa disposizione del rame …, con
    un'altra numerazione» and the remedy said «non è un errore di geometria … collega i pin del
    simbolo secondo la corrispondenza dei pad»; copper cannot tell which numbering is right, so
    the remedy now leaves it to the dimensioned drawing."""
    renumber = {"1": "3", "2": "1", "3": "4", "4": "2"}
    generated = _footprint([_tht(n, x, y) for n, x, y in CHIRAL])
    reference = _footprint([_tht(renumber[n], -x + 10.0, y + 1.0) for n, x, y in CHIRAL])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert row.status == "WARN" and row.code == "library_compare"
    assert "Stessa disposizione dei pad" in row.detail and "(specchiata)" in row.detail
    assert "le due numerazioni non coincidono" in row.detail
    assert "1→3, 2→1, 3→4, 4→2" in row.detail
    assert "simmetrica" not in row.detail
    assert "Posizioni dei pad diverse" not in row.detail
    assert row.pins == ("1", "2", "3", "4")
    _neutral_remedy(row)


#: A five-pad relay-like layout symmetric about its X axis (the SRD relay's generated pads).
RELAY = [("1", 6.15, -6.1, 1.65, 0.85), ("2", -6.05, -6.1, 2.15, 1.35), ("3", -6.05, 6.1, 2.15, 1.35),
         ("4", 8.15, 0.0, 2.2, 1.4), ("5", 6.15, 6.1, 1.65, 0.85)]


def test_a_symmetric_layout_lists_every_map_the_copper_allows(monkeypatch, tmp_path):
    """@brief A five-pad relay-like layout symmetric about its X axis (the SRD relay's generated
    and library pads), numbered another way, with centres up to 0.15 mm apart and other land
    sizes. The positions cannot tell which coil and contact pad is which: BOTH maps are listed (a
    180° turn and a mirror), each with only its renumbered pairs and the count of the others, and
    the per-pad differences follow the first one. The centres differ by more than the tolerance,
    and not by a common scale (no pitch or spacing line): the pads only CORRESPOND by position.
    Positive twin: the library pads exactly on the generated positions, renumbered, are the same
    layout.

    CONTRACT CHANGED 2026-11-20 (G3): the closing line no longer asks to choose the map by the
    library symbol's pin functions.
    CONTRACT CHANGED 2026-11-20 (audit of G3b): «Stessa disposizione» rested on «each centre
    inside the partner's hole», a hole radius used as a tolerance; the maps listed unchanged pairs
    («5→5»)."""
    generated = _footprint([_tht(n, x, y, size, drill) for n, x, y, size, drill in RELAY])
    reference = _footprint([_tht("1", 0.0, 0.0, 3.0, 1.3), _tht("2", 1.95, 6.05, 2.5, 1.0),
                            _tht("3", 14.15, 6.05, 3.0, 1.3), _tht("4", 14.2, -6.0, 3.0, 1.3),
                            _tht("5", 1.95, -5.95, 2.5, 1.0)])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Stessa disposizione" not in row.detail
    assert "I pad corrispondono uno a uno per posizione" in row.detail
    assert "differiscono fino a 0.15 mm e le due numerazioni non coincidono" in row.detail
    assert "La disposizione è simmetrica" in row.detail
    # CONTRACT CHANGED 2026-11-20 (generality audit of G3c, finding 4): the count names NUMBERS
    # («numeri invariati: N»), not pads -- a number on several lands is counted once.
    # CONTRACT CHANGED 2026-11-22 (real run, D2): the unchanged numbers are NAMED -- a bare
    # count «(numeri invariati: 1)» beside pad numbers read as «pad 1». Pad 5 keeps its number
    # under the half turn, pad 3 under the mirror.
    assert "ruotata di 180°: 1→2, 2→3, 3→4, 4→1 (numeri invariati: 5)" in row.detail
    assert "specchiata: 1→5, 2→4, 4→1, 5→2 (numeri invariati: 3)" in row.detail
    assert "Le differenze qui sotto seguono la prima corrispondenza." in row.detail
    assert "Passo" not in row.detail and "Interasse" not in row.detail
    assert "simbolo della libreria" not in row.detail
    assert "Pad 4 (nella libreria 1)" in row.detail and "dimensioni 2.2 invece di 3" in row.detail
    assert "Posizioni dei pad diverse" not in row.detail
    _neutral_remedy(row)
    renumber = {"1": "2", "2": "3", "3": "4", "4": "1", "5": "5"}
    exact = _footprint([_tht(renumber[n], x, y, 3.0, 1.3) for n, x, y, _size, _drill in RELAY])
    same = _row(monkeypatch, tmp_path, generated, exact)
    assert "Stessa disposizione dei pad" in same.detail and "differiscono fino a" not in same.detail


#: JST JWPF 1x03 P2.00 mm vertical, KiCad 10 (Connector_JST): three 2 x 1.3 mm lands, 1 mm
#: holes, in a column, plus an NPTH peg (left out of the correspondence).
JWPF = [_tht("1", 0, 0, (2.0, 1.3), 1.0, "roundrect"), _tht("2", 0, 2, (2.0, 1.3), 1.0, "oval"),
        _tht("3", 0, 4, (2.0, 1.3), 1.0, "oval"),
        _pad("", -1.5, 6.05, kind="np_thru_hole", shape="circle", size=(1.15, 1.15), drill=1.15)]


def _xh(pitch, numbers):
    """JST XH 1x03 vertical, KiCad 10: 1.7 x 1.95 mm lands, 0.95 mm holes, in a row at `pitch`."""
    return [_tht(number, index * pitch, 0, (1.7, 1.95), 0.95, "oval")
            for index, number in enumerate(numbers)]


def test_another_pitch_is_never_the_same_layout(monkeypatch, tmp_path):
    """@brief Negative (generality audit G3): JWPF at 2.00 mm pitch against an XH-like row at
    2.50 mm, numbered 2, 1, 3. Each centre lies on the other land (the PROPOSAL pairs them), but
    the centres differ by up to 0.5 mm, and by a common scale: the row says the pads correspond by
    position and names the other pitch along the library's X axis (the generated column is turned
    onto it) -- never «same layout». Positive twin: the SAME lands at 2.00 mm, numbered the same
    way, ARE the same layout, though the drills differ (1 vs 0.95 mm), with no pitch line."""
    row = _row(monkeypatch, tmp_path, _footprint(JWPF), _footprint(_xh(2.5, ["2", "1", "3"])))
    assert "Stessa disposizione" not in row.detail
    assert "I pad corrispondono uno a uno per posizione" in row.detail
    assert "differiscono fino a 0.5 mm" in row.detail
    assert "le due numerazioni non coincidono" in row.detail
    assert ("Passo diverso lungo X: circa 2 mm nel footprint generato invece di 2.5 mm nella libreria; "
            "scarto cumulato 1 mm su 4 mm.") in row.detail
    _neutral_remedy(row)
    same = _row(monkeypatch, tmp_path, _footprint(JWPF), _footprint(_xh(2.0, ["2", "1", "3"])))
    assert "Stessa disposizione dei pad" in same.detail
    assert "differiscono fino a" not in same.detail and "Passo" not in same.detail
    assert "foro 1 invece di 0.95" in same.detail


def _row_of_three(pitch, numbers, drill, size=1.7):
    """Three round plated lands in a row along X at `pitch`, `drill` holes, numbered by `numbers`."""
    return _footprint([_tht(n, index * pitch, 0.0, size, drill) for index, n in enumerate(numbers)])


def test_the_pitch_decides_never_the_drill(monkeypatch, tmp_path):
    """@brief ONE criterion for every pad type (audit of G3b). Negative: rows at 2.50 and 2.54 mm
    with IDENTICAL 1 mm drills, renumbered -- the old hole-radius verdict called them the same
    (0.04 mm inside a 0.5 mm radius); now the pads only correspond and the pitch line gives
    2.5 vs 2.54 mm. Positive twin: the SAME pitch with drills of 0.8 and 1.2 mm is the same layout:
    the drills are a per-pad difference, never part of the verdict."""
    row = _row(monkeypatch, tmp_path, _row_of_three(2.5, "123", 1.0), _row_of_three(2.54, "213", 1.0))
    assert "Stessa disposizione" not in row.detail and "corrispondono uno a uno" in row.detail
    assert "Passo diverso lungo X: circa 2.5 mm nel footprint generato invece di 2.54 mm" in row.detail
    assert "scarto cumulato 0.08 mm su 5 mm" in row.detail
    same = _row(monkeypatch, tmp_path, _row_of_three(2.54, "123", 0.8), _row_of_three(2.54, "213", 1.2))
    assert "Stessa disposizione dei pad" in same.detail and "Passo" not in same.detail
    assert "foro 0.8 invece di 1.2" in same.detail


def test_pin_headers_at_2_00_and_2_54_mm_are_never_the_same_layout(monkeypatch, tmp_path):
    """@brief Negative: KiCad 10's 1x03 vertical pin headers, 2.00 mm (1.35 mm lands, 0.8 mm
    drills) against 2.54 mm (1.7 mm lands, 1 mm drills), along Y, renumbered: a pitch line along
    Y with the accumulated 1.08 mm. Positive twin: the 2.54 mm header renumbered against itself
    is the same layout."""
    def header(pitch, size, drill, numbers):
        """A 1x03 header along Y at `pitch`."""
        return _footprint([_tht(n, 0.0, index * pitch, size, drill) for index, n in enumerate(numbers)])
    row = _row(monkeypatch, tmp_path, header(2.0, 1.35, 0.8, "213"), header(2.54, 1.7, 1.0, "123"))
    assert "Stessa disposizione" not in row.detail
    assert ("Passo diverso lungo Y: circa 2 mm nel footprint generato invece di 2.54 mm nella libreria; "
            "scarto cumulato 1.08 mm su 4 mm.") in row.detail
    same = _row(monkeypatch, tmp_path, header(2.54, 1.7, 1.0, "213"), header(2.54, 1.7, 1.0, "123"))
    assert "Stessa disposizione dei pad" in same.detail and "Passo" not in same.detail


def test_one_pad_moved_at_the_end_of_a_row_is_no_other_pitch(monkeypatch, tmp_path):
    """@brief Negative: a 1x5 row at 2.54 mm whose last pad sits 0.3 mm further out, renumbered.
    The least-squares scale leans (the moved pad pulls it), but the centres are no scaled copy
    within the tolerance: no pitch line, only «differ by up to» and the per-pad delta. Positive
    twin: the whole row at 2.60 mm IS a scaled copy and names the other pitch."""
    def row_of_five(pitch, numbers, last=0.0):
        """Five round plated lands along X at `pitch`, the last one moved by `last` mm."""
        return _footprint([_tht(n, index * pitch + (last if index == 4 else 0.0), 0.0)
                           for index, n in enumerate(numbers)])
    moved = _row(monkeypatch, tmp_path, row_of_five(2.54, "12345"), row_of_five(2.54, "21345", last=0.3))
    assert "corrispondono uno a uno" in moved.detail
    assert "Passo" not in moved.detail and "Interasse" not in moved.detail
    scaled = _row(monkeypatch, tmp_path, row_of_five(2.54, "12345"), row_of_five(2.6, "21345"))
    assert "Passo diverso lungo X: circa 2.54 mm nel footprint generato invece di 2.6 mm" in scaled.detail


def test_another_row_spacing_of_smd_pads_is_never_the_same_layout(monkeypatch, tmp_path):
    """@brief Negative: two rows of SMD lands 7.62 vs 8.89 mm apart, renumbered. The lands
    overlap, but SMD centres must agree within the tolerance: the row gives the 0.635 mm
    difference. Two by two lands, either line could be the row: the X step is named NEITHER pitch
    nor row spacing, only «Distanza fra i centri diversa». Positive twin: two rows of THREE lands
    (2x3) -- the rows are the longer lines, aligned at one pitch -- name the ROW SPACING along X.
    The same spacing renumbered is the same layout.

    CONTRACT CHANGED 2026-11-20 (generality audit of G3c, finding 1): the 2x2 was called a row
    spacing because its X step (7.62 mm) is longer than its Y step (2.54 mm); a step's length is
    no structure, so a 2x2 is now named neutrally."""
    def rows(spacing, numbers, per_row=2):
        """Two rows of `per_row` 2 x 1 mm SMD lands, 2.54 mm pitch along Y, `spacing` between the rows."""
        spots = ([(-spacing / 2, 2.54 * index) for index in range(per_row)]
                 + [(spacing / 2, 2.54 * index) for index in range(per_row)])
        return _footprint([_pad(n, x, y, size=(2.0, 1.0)) for n, (x, y) in zip(numbers, spots)])
    row = _row(monkeypatch, tmp_path, rows(7.62, "1234"), rows(8.89, "2134"))
    assert "Stessa disposizione" not in row.detail
    assert "differiscono fino a 0.635 mm" in row.detail
    assert ("Distanza fra i centri diversa lungo X: circa 7.62 mm nel footprint generato invece di "
            "8.89 mm nella libreria") in row.detail
    assert "Passo" not in row.detail and "Interasse" not in row.detail
    longer = _row(monkeypatch, tmp_path, rows(7.62, "123456", 3), rows(8.89, "213456", 3))
    assert ("Interasse delle file diverso lungo X: circa 7.62 mm nel footprint generato invece di "
            "8.89 mm nella libreria") in longer.detail
    assert "Passo" not in longer.detail
    same = _row(monkeypatch, tmp_path, rows(7.62, "1234"), rows(7.62, "2134"))
    assert "Stessa disposizione dei pad" in same.detail


def _dip8(numbers):
    """A DIP-8, W7.62 mm, P2.54 mm; `numbers` name the left column top-down, then the right one top-down."""
    spots = [(0.0, 2.54 * row) for row in range(4)] + [(7.62, 2.54 * row) for row in range(4)]
    return _footprint([_tht(n, x, y, 1.6, 0.8) for n, (x, y) in zip(numbers, spots)])


def test_a_zigzag_numbering_of_the_generated_footprint_is_never_called_harmless(monkeypatch, tmp_path):
    """@brief Positive (generality audit G3): the GENERATED DIP-8 numbered zigzag (1 2 / 3 4 / …
    across the rows) against KiCad's U-shaped numbering. The holes are the same, the row says so
    and that the numberings differ, and the remedy leaves the choice to the drawing: a wrong
    numbering of the generated footprint is never presented as «not a geometry error».
    Negative twin: the same numbering on both sides gives the plain OK."""
    standard = _dip8(["1", "2", "3", "4", "8", "7", "6", "5"])
    zigzag = _dip8(["1", "3", "5", "7", "2", "4", "6", "8"])
    row = _row(monkeypatch, tmp_path, zigzag, standard)
    assert row.status == "WARN"
    assert "Stessa disposizione dei pad" in row.detail
    assert "le due numerazioni non coincidono" in row.detail
    _neutral_remedy(row)
    assert _row(monkeypatch, tmp_path, standard, standard).status == "OK"


def test_a_dip_row_spacing_is_named_by_the_rows_not_as_a_pitch(monkeypatch, tmp_path):
    """@brief Negative: the generated DIP-8 at W7.62 mm, numbered zigzag, against a W8.89 mm one
    with KiCad's numbering. Four positions along the rows, two across: the difference is the ROW
    SPACING along X (7.62 vs 8.89 mm), and the pitch along Y is untouched -- no pitch line.
    Positive twin: the same rows at another PITCH (2.54 vs 2.60 mm along Y) name the pitch."""
    def dip8(width, pitch, numbers):
        """A DIP-8 of row spacing `width` and `pitch`, numbered as `_dip8`."""
        spots = [(0.0, pitch * row) for row in range(4)] + [(width, pitch * row) for row in range(4)]
        return _footprint([_tht(n, x, y) for n, (x, y) in zip(numbers, spots)])
    zigzag, standard = ["1", "3", "5", "7", "2", "4", "6", "8"], ["1", "2", "3", "4", "8", "7", "6", "5"]
    row = _row(monkeypatch, tmp_path, dip8(7.62, 2.54, zigzag), dip8(8.89, 2.54, standard))
    assert "Stessa disposizione" not in row.detail
    assert ("Interasse delle file diverso lungo X: circa 7.62 mm nel footprint generato invece di "
            "8.89 mm nella libreria") in row.detail
    assert "Passo" not in row.detail
    pitch = _row(monkeypatch, tmp_path, dip8(7.62, 2.54, zigzag), dip8(7.62, 2.6, standard))
    assert "Passo diverso lungo Y: circa 2.54 mm nel footprint generato invece di 2.6 mm" in pitch.detail
    assert "Interasse" not in pitch.detail


def _qfn(numbers, paste=True, paste_layers='"F.Paste"', paste_number=""):
    """A QFN-like footprint: eight perimeter lands named by `numbers`, an exposed pad «9» in two
    copper lands, and four paste apertures (no copper by default, numbered `paste_number`) over it."""
    spots = [(-1.5, -0.5), (-1.5, 0.5), (-0.5, 1.5), (0.5, 1.5), (1.5, 0.5), (1.5, -0.5),
             (0.5, -1.5), (-0.5, -1.5)]
    pads = [_pad(n, x, y, size=(0.8, 0.3) if abs(x) > 1 else (0.3, 0.8)) for n, (x, y) in zip(numbers, spots)]
    pads += [_pad("9", 0.0, -0.4, size=(1.6, 0.75), layers='"F.Cu" "F.Mask"'),
             _pad("9", 0.0, 0.4, size=(1.6, 0.75), layers='"F.Cu" "F.Mask"')]
    if paste:
        pads += [_pad(paste_number, x, y, size=(0.6, 0.6), layers=paste_layers)
                 for x, y in ((-0.4, -0.4), (0.4, -0.4), (-0.4, 0.4), (0.4, 0.4))]
    return _footprint(pads)


def test_a_qfn_with_paste_apertures_pairs_its_copper_only(monkeypatch, tmp_path):
    """@brief Positive (generality audit G3): a QFN with an exposed pad in two lands and four
    paste-only apertures against a renumbered copy WITHOUT apertures. Only the copper lands are
    paired: the layout is the same, the exposed pad is ONE pin (one «9→9» in the map, so the map
    line counts 7 pins keeping their number, not 8), and the apertures are named as left out.
    Negative twin: the same apertures declared on copper AND numbered «9» in the reference only are
    lands of a pin, so the copper pad counts differ and no correspondence is claimed. Declared on
    copper but unnumbered they are mounting lands: paired apart and counted.

    CONTRACT CHANGED 2026-11-20 (audit of G3b): the map line lists only renumbered pairs and
    counts the others, so «9→9» is checked in the map itself and through the count; unnumbered
    copper apertures were lands that broke the correspondence, they are now mounting lands
    (blank number), so the negative twin numbers them «9»."""
    generated = _qfn(["1", "2", "3", "4", "5", "6", "7", "8"])
    reference = _qfn(["2", "1", "3", "4", "5", "6", "7", "8"], paste=False)
    row = _row(monkeypatch, tmp_path, generated, reference)
    # Paste apertures carry no copper: they are no mounting lands.
    # CONTRACT CHANGED (review of 2026-11-21, M3-2): four apertures against none are copperless
    # pads that are NOT in place, so the headline no longer claims the whole layout: it says
    # «pad senza rame esclusi» (the copper lands alone are the same layout); before, the plain
    # headline sat above the line saying the apertures were not compared.
    assert "Stessa disposizione dei pad di Lib:Ref, pad senza rame esclusi, ma" in row.detail
    assert "piazzole di montaggio" not in str(row.detail).split("\n")[1]
    found = check.copper_correspondences(lc.read_footprint_text(generated), lc.read_footprint_text(reference),
                                         lc.DEFAULT_TOLERANCE_MM)
    assert all(c.pin_map.count(("9", "9")) == 1 for c in found)
    # CONTRACT CHANGED 2026-11-20 (audit of G3c, finding 4): seven NUMBERS keep theirs (eight
    # unchanged lands: «9» has two); the text says numbers, as the count always was.
    # CONTRACT CHANGED 2026-11-22 (real run, D2): the seven numbers are named, «9» once.
    assert "1→2, 2→1 (numeri invariati: 3, 4, 5, 6, 7, 8, 9)" in row.detail
    assert "esclusi dalla corrispondenza: 4 nel footprint generato, 0 in quello della libreria" in row.detail
    copper = _qfn(["2", "1", "3", "4", "5", "6", "7", "8"], paste_layers='"F.Cu" "F.Paste"', paste_number="9")
    assert check.copper_correspondences(lc.read_footprint_text(generated), lc.read_footprint_text(copper),
                                        lc.DEFAULT_TOLERANCE_MM) == []
    row = _row(monkeypatch, tmp_path, generated, copper)
    assert "Stessa disposizione" not in row.detail and "corrispondono uno a uno" not in row.detail
    blank = _qfn(["2", "1", "3", "4", "5", "6", "7", "8"], paste_layers='"F.Cu" "F.Paste"')
    row = _row(monkeypatch, tmp_path, generated, blank)
    # The four library lands have no partner: the headline says so (audit of G3c, finding 2).
    # CONTRACT CHANGED (review of 2026-11-21, M3-2): the generated footprint's four paste-only
    # apertures have no partner either (the library's are on copper), so both kinds are named.
    assert ("Stessa disposizione dei pad di Lib:Ref, piazzole di montaggio e pad senza rame esclusi, ma"
            in row.detail)
    assert "fuori dalla corrispondenza: 0 nel footprint generato, 4 in quello della libreria" in row.detail


def test_another_layout_with_the_same_pad_count_keeps_the_by_number_report(monkeypatch, tmp_path):
    """@brief Negative: the chiral layout at TWICE its spacing, renumbered. No rigid placement
    puts every position on the other pad's copper, so the row keeps the by-number «positions
    differ» report and claims no correspondence."""
    renumber = {"1": "3", "2": "1", "3": "4", "4": "2"}
    generated = _footprint([_tht(n, x, y) for n, x, y in CHIRAL])
    reference = _footprint([_tht(renumber[n], 2 * x, 2 * y) for n, x, y in CHIRAL])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Stessa disposizione" not in row.detail and "corrispondono uno a uno" not in row.detail
    assert "Posizioni dei pad diverse" in row.detail


def test_copper_that_keeps_the_numbering_is_left_to_the_by_number_report(monkeypatch, tmp_path):
    """@brief Negative: one pad moved by 0.1 mm, numbers unchanged. The positions correspond with
    the SAME numbers, so the by-number pad delta stands and no «other numbering» is said."""
    generated = _footprint([_tht(n, x, y) for n, x, y in CHIRAL])
    reference = _footprint([_tht(n, x + (0.1 if n == "3" else 0.0), y) for n, x, y in CHIRAL])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Stessa disposizione" not in row.detail and "numerazioni" not in row.detail
    assert "Pad 3: centro spostato di (+0.1; 0)" in row.detail


def test_correspondences_need_the_same_pad_count_and_positions_on_the_copper():
    """@brief Unit: the chiral layout renumbered is found under exactly one placement, the same
    layout, not keeping the numbers; with one pad more, or with one pad moved off its partner's
    copper (2 mm on a 1.6 mm land: 1.5 mm after the centroid shift, beyond its 0.8 mm radius),
    none. The same layout with the same numbers stops at the first placement that keeps them."""
    generated = lc.read_footprint_text(_footprint([_tht(n, x, y) for n, x, y in CHIRAL]))
    turned = lc.read_footprint_text(_footprint([_tht(str(5 - int(n)), -y, x) for n, x, y in CHIRAL]))
    found = check.copper_correspondences(generated, turned, lc.DEFAULT_TOLERANCE_MM)
    assert [(c.mirrored, c.quarters) for c in found] == [(False, 3)]
    assert found[0].same_layout and not found[0].keeps_numbers
    assert found[0].pin_map == (("1", "4"), ("2", "3"), ("3", "2"), ("4", "1"))
    extra = lc.read_footprint_text(_footprint([_tht(n, x, y) for n, x, y in CHIRAL]
                                              + [_tht("5", 9.0, 9.0)]))
    assert check.copper_correspondences(generated, extra, lc.DEFAULT_TOLERANCE_MM) == []
    off = lc.read_footprint_text(_footprint([_tht(n, x + (2.0 if n == "4" else 0.0), y)
                                             for n, x, y in CHIRAL]))
    assert check.copper_correspondences(generated, off, lc.DEFAULT_TOLERANCE_MM) == []
    (kept,) = check.copper_correspondences(generated, generated, lc.DEFAULT_TOLERANCE_MM)
    assert kept.keeps_numbers and (kept.mirrored, kept.quarters) == (False, 0)


@pytest.mark.parametrize("shape, size, point, inside", [
    ("oval", (3.0, 1.0), (1.4, 0.0), True),     # in the stadium's straight part
    ("oval", (3.0, 1.0), (1.4, 0.45), False),   # beyond the rounded end
    ("rect", (3.0, 1.0), (1.4, 0.45), True),    # the same point is on a rectangle
    ("circle", (1.0, 1.0), (0.45, 0.0), True),
    ("circle", (1.0, 1.0), (0.4, 0.4), False),
])
def test_the_copper_test_follows_the_pad_shape(shape, size, point, inside):
    """@brief Unit: a point on or off one pad's copper, by its declared shape."""
    board = {"x": 0.0, "y": 0.0, "copper": (0.0, 0.0), "rotation": 0.0, "size": size}
    assert check._inside_copper(point, board, shape, lc.DEFAULT_TOLERANCE_MM) is inside


# CONTRACT CHANGED 2026-11-20 (audit of G3b): the hole test (`_inside_drill`) and its
# parametrised unit test are gone with the hole-radius verdict; the verdict is the tolerance
# test of the by-number comparison for every pad type.

@pytest.mark.parametrize("values, step", [
    ([0.0, 7.62], 7.62),                       # two positions: their distance
    ([0.0, 2.54, 5.08, 7.62], 2.54),           # a regular row
    ([0.0, 2.54, 5.08, 10.16], 2.54),          # a row with one position missing keeps its pitch
    ([-6.0, -5.95, 0.0, 6.05], None),          # irregular (the SRD library rows): no step
    ([0.0, 2.54, 5.08, 6.35], None),           # a gap that is no multiple of the smallest
    ([0.0, 2.54, 7.62], None),                 # the smallest gap seen once: no repeat shown
    ([-2.92, -2.064752, 0.0, 2.064752, 2.92], None),  # positions on a circle (TO-5-8)
    ([0.0, 1.7, 3.4, 5.1, 6.8], 1.7),          # a staggered union: half the in-row pitch
])
def test_a_step_needs_a_regular_layout(values, step):
    """@brief Unit: the step of positions along one axis, or None when they are not on a regular
    grid of their smallest gap, seen at least twice.

    CONTRACT CHANGED 2026-11-20 (generality audit of G3c, finding 1): the step was the most
    frequent gap whatever the others; on a circle that gave a «pitch» of 0.855 mm. Every gap must
    now be a multiple of the step."""
    found = check._regular_step(check._clusters(values, lc.DEFAULT_TOLERANCE_MM), lc.DEFAULT_TOLERANCE_MM)
    assert found == (None if step is None else pytest.approx(step))


def test_a_scale_line_needs_a_scaled_copy_within_the_tolerance():
    """@brief Unit: a row at 2.50 against 2.54 mm is a scaled copy along X (factor 1.016, 0.08 mm
    over 5 mm, pitch 2.54 -> 2.5) and nothing along Y (no spread); the same row with its middle
    pad moved 0.1 mm across (Y) is still a scaled copy along X; with its LAST pad moved 0.1 mm
    along X it is not (the fit leaves that pad out of tolerance): no scale at all."""
    tolerance = lc.DEFAULT_TOLERANCE_MM
    mine = [(0.0, 0.0), (2.5, 0.0), (5.0, 0.0)]
    theirs = [(0.0, 0.0), (2.54, 0.0), (5.08, 0.0)]
    (scale,) = check._axis_scales(mine, theirs, tolerance)
    assert scale.axis == "X" and scale.kind == "pitch"
    assert scale.factor == pytest.approx(1.016) and scale.accumulated_mm == pytest.approx(0.08)
    assert scale.reference_step_mm == pytest.approx(2.54) and scale.generated_step_mm == pytest.approx(2.5)
    across = [(0.0, 0.0), (2.54, 0.1), (5.08, 0.0)]
    assert [s.axis for s in check._axis_scales(mine, across, tolerance)] == ["X"]
    moved = [(0.0, 0.0), (2.5, 0.0), (5.1, 0.0)]
    assert check._axis_scales(mine, moved, tolerance) == ()


# ── naming of the scale line from structure (generality audit of G3c, finding 1) ──

def _swapped(pads):
    """`pads` ((number, x, y), ...) as round plated lands with numbers 1 and 2 swapped (the position path)."""
    swap = {"1": "2", "2": "1"}
    return _footprint([_tht(swap.get(n, n), x, y) for n, x, y in pads])


def _grid(columns, rows, dx, dy):
    """A `columns` x `rows` lattice of pads numbered 1.. row by row, `dx` mm between columns, `dy` between rows."""
    return [(str(1 + r * columns + c), c * dx, r * dy) for r in range(rows) for c in range(columns)]


def _ring(count, radius):
    """`count` pads on a circle of `radius` mm (a TO-5 can), pad 1 at 0 degrees."""
    return [(str(k + 1), round(radius * math.cos(2 * math.pi * k / count), 6),
             round(radius * math.sin(2 * math.pi * k / count), 6)) for k in range(count)]


def _scale_detail(monkeypatch, tmp_path, generated, reference):
    """The comparison row's detail of two (number, x, y) layouts, the generated one renumbered."""
    return _row(monkeypatch, tmp_path, _swapped(generated),
                _footprint([_tht(n, x, y) for n, x, y in reference])).detail


def test_a_square_2x2_is_named_neither_pitch_nor_row_spacing(monkeypatch, tmp_path):
    """@brief Negative: a 2x2 header (2.54 mm both ways) whose column distance is 2.794 mm in the
    generated footprint. Two lines of two either way: which one is the row is not in the
    positions, so the X step is the neutral «Distanza fra i centri diversa», never «Passo» (the
    audit's case: a row spacing called a pitch). Positive twin: a 2x3 header with the same change
    -- its rows are the two lines of three, aligned -- names the ROW SPACING along X."""
    detail = _scale_detail(monkeypatch, tmp_path, _grid(2, 2, 2.794, 2.54), _grid(2, 2, 2.54, 2.54))
    assert ("Distanza fra i centri diversa lungo X: circa 2.794 mm nel footprint generato invece di "
            "2.54 mm nella libreria") in detail
    assert "Passo" not in detail and "Interasse" not in detail
    detail = _scale_detail(monkeypatch, tmp_path, _grid(2, 3, 2.794, 2.54), _grid(2, 3, 2.54, 2.54))
    assert ("Interasse delle file diverso lungo X: circa 2.794 mm nel footprint generato invece di "
            "2.54 mm nella libreria") in detail
    assert "Passo" not in detail


def test_a_staggered_layout_names_no_half_pitch(monkeypatch, tmp_path):
    """@brief Negative: an eleven-pad staggered layout (TO-220-11 StaggerOdd: 1.7 mm between
    neighbouring pins, alternate pins 5.08 mm lower, so 3.4 mm inside each row) generated at
    1.75 mm. The rows interleave: no common columns, so the X step is neither the row pitch nor
    a pin pitch -- only «Distanza fra i centri diversa», 1.75 vs 1.7 mm (before: «Passo diverso»
    with the half pitch). Positive twin: two ALIGNED rows of six at 3.4 mm generated at 3.5 mm
    name the pitch along X."""
    stagger = lambda pitch: [(str(k + 1), k * pitch, 5.08 * (k % 2)) for k in range(11)]
    detail = _scale_detail(monkeypatch, tmp_path, stagger(1.75), stagger(1.7))
    assert ("Distanza fra i centri diversa lungo X: circa 1.75 mm nel footprint generato invece di "
            "1.7 mm nella libreria") in detail
    assert "Passo" not in detail and "Interasse" not in detail
    detail = _scale_detail(monkeypatch, tmp_path, _grid(6, 2, 3.5, 5.08), _grid(6, 2, 3.4, 5.08))
    assert "Passo diverso lungo X: circa 3.5 mm nel footprint generato invece di 3.4 mm" in detail
    assert "Interasse" not in detail


def test_a_circle_of_another_diameter_is_the_whole_layout_scaled(monkeypatch, tmp_path):
    """@brief Negative: TO-5-8 (eight pins on a 5.84 mm circle) against TO-5-8_PD5.08 (5.08 mm),
    numbered 1 and 2 swapped. Before: «Passo diverso lungo X: 0.855 invece di 0.744» on both axes.
    Now ONE line: the whole layout is scaled (factor 5.08 / 5.84), naming no pitch or spacing.
    Positive twin: the same circle stretched along X only is no uniform scale and has no regular
    step along X: the per-axis factor line, again naming neither pitch nor spacing."""
    detail = _scale_detail(monkeypatch, tmp_path, _ring(8, 2.92), _ring(8, 2.54))
    assert "Tutta la disposizione è in scala diversa (fattore 0.8699)" in detail
    # Six decimals of a fit on six-decimal coordinates: 0.76 mm, give or take a micrometre.
    assert "scarto cumulato 0.76" in detail and "mm su 5.84 mm." in detail
    assert "lungo X" not in detail and "lungo Y" not in detail
    assert "Passo" not in detail and "Interasse" not in detail
    stretched = [(n, round(x * 1.1, 6), y) for n, x, y in _ring(8, 2.54)]
    detail = _scale_detail(monkeypatch, tmp_path, stretched, _ring(8, 2.54))
    assert "Tutta la disposizione" not in detail
    assert "Distanze fra i centri in scala diversa lungo X (fattore 0.9091)" in detail
    assert "Passo" not in detail and "Interasse" not in detail


def test_a_single_land_between_or_beside_the_rows_is_no_row(monkeypatch, tmp_path):
    """@brief Final audit of G3d: a single land (a centred exposed pad, a TO-252 tab) counted as a
    «row», so «Interasse delle file» printed HALF the spacing, or the lead-to-tab distance. Now a
    row needs at least two lands: with a single land across the rows that axis is named neutrally.
    Positive twin: the same two rows of five WITHOUT the centred land name the row spacing, 2.55
    vs 1.85 mm. TO-252-like: three leads and a tab, never «Interasse»."""
    rows = lambda half: ([(str(k + 1), -half, -1.0 + 0.5 * k) for k in range(5)]
                         + [(str(k + 6), half, 1.0 - 0.5 * k) for k in range(5)])
    with_ep = lambda half: rows(half) + [("11", 0.0, 0.0)]
    detail = _scale_detail(monkeypatch, tmp_path, with_ep(1.275), with_ep(0.925))
    assert "Interasse" not in detail and "Passo diverso lungo X" not in detail
    assert "Distanza fra i centri diversa lungo X" in detail
    detail = _scale_detail(monkeypatch, tmp_path, rows(1.275), rows(0.925))
    assert ("Interasse delle file diverso lungo X: circa 2.55 mm nel footprint generato invece di "
            "1.85 mm nella libreria") in detail
    tab = lambda distance: [("1", 0.0, -2.28), ("2", 0.0, 0.0), ("3", 0.0, 2.28), ("4", distance, 0.0)]
    detail = _scale_detail(monkeypatch, tmp_path, tab(6.3), tab(9.15))
    assert "Interasse" not in detail


def test_unchanged_numbers_count_only_numbers_with_every_pair_kept():
    """@brief Final audit of G3d (low): a number on two lands mapped to itself AND to another
    number is changed, not «invariato». Twin: a number kept on every pair counts once."""
    from kicadgen.services.component_check import _number_map_text
    assert "numeri invariati" not in _number_map_text([("5", "5"), ("5", "6")])
    assert _number_map_text([("1", "1"), ("5", "5"), ("5", "6")]) == "5→6 (numeri invariati: 1)"


def test_a_row_and_a_dip_keep_their_names_and_scale_together(monkeypatch, tmp_path):
    """@brief Positive: a 1x8 row at 2.50 vs 2.54 mm names the pitch; a DIP-8 whose pitch AND
    row spacing are both 2 % larger is one uniform scale (one line, no pitch, no spacing). Negative
    twin: the DIP-8 with the pitch alone changed names only the pitch along Y."""
    detail = _scale_detail(monkeypatch, tmp_path, _grid(8, 1, 2.5, 0.0), _grid(8, 1, 2.54, 0.0))
    assert "Passo diverso lungo X: circa 2.5 mm nel footprint generato invece di 2.54 mm" in detail
    dip = lambda width, pitch: _grid(2, 4, width, pitch)
    detail = _scale_detail(monkeypatch, tmp_path, dip(7.7724, 2.5908), dip(7.62, 2.54))
    assert "Tutta la disposizione è in scala diversa (fattore 0.9804)" in detail
    assert "Passo" not in detail and "Interasse" not in detail
    detail = _scale_detail(monkeypatch, tmp_path, dip(7.62, 2.6), dip(7.62, 2.54))
    assert "Passo diverso lungo Y: circa 2.6 mm nel footprint generato invece di 2.54 mm" in detail
    assert "Interasse" not in detail and "Tutta la disposizione" not in detail


def test_a_scale_within_the_tolerance_is_the_same_layout(monkeypatch, tmp_path):
    """@brief The audit's band case (finding 3): every centre within the 1e-6 mm tolerance, but the
    least-squares scale moves the outer pad by more than it. Before: «not the same» and «Passo
    diverso lungo X: circa 1 mm ... invece di 1 mm; scarto cumulato 0 mm». Now the tolerance alone
    decides: the same layout, and no scale is computed. Negative twins on a 1x20 row at 1.27 mm
    (positions at full float precision): scaled by 1 + 4e-7 the outer pads leave the tolerance and
    the steps differ at six decimals (1.270001 vs 1.27); scaled by 1 - 2e-7 they also leave it but
    the steps read the same at six decimals, so the factor line is printed instead -- no line
    ever reads one length «instead of» the same length.

    CONTRACT CHANGED 2026-11-21 (review L4-5): the default comparison is now EXACT on lengths
    rounded to KiCad's 1 nm unit, so centres 1 nm apart are no longer «the same layout» by default
    (KiCad loads 1 and 1.000001 mm as different lengths). The band case keeps its rule under a
    DECLARED 1e-6 mm tolerance: within it, the same layout and no scale computed."""
    generated = _footprint([_tht("1", 0, 0), _tht("2", 1.0, 0), _tht("3", 2.0, 0), _tht("4", 0, 3.0)])
    reference = _footprint([_tht("2", 0, 0), _tht("1", 1.000001, 0), _tht("3", 2.000002, 0),
                            _tht("4", 0.000001, 3.0)])
    (found,) = check.copper_correspondences(lc.read_footprint_text(generated), lc.read_footprint_text(reference),
                                            1e-6)
    assert found.same_layout and found.scales == ()
    _declared(monkeypatch, tmp_path, reference)
    (row,) = check.library_comparison_checks(generated, "Lib:Ref", tolerance_mm=1e-6)
    assert "Stessa disposizione dei pad di Lib:Ref, ma" in row.detail and "invece di" not in row.detail
    # At the default exact comparison 1 nm is a difference: no longer the same layout.
    (exact,) = check.copper_correspondences(lc.read_footprint_text(generated), lc.read_footprint_text(reference),
                                            lc.DEFAULT_TOLERANCE_MM)
    assert not exact.same_layout
    row = _grid(1, 20, 0.0, 1.27)
    scaled = lambda factor: [(n, x, y * factor) for n, x, y in row]
    detail = _scale_detail(monkeypatch, tmp_path, scaled(1.0000004), row)
    assert "Passo diverso lungo Y: circa 1.270001 mm nel footprint generato invece di 1.27 mm" in detail
    detail = _scale_detail(monkeypatch, tmp_path, scaled(0.9999998), row)
    assert "Distanze fra i centri in scala diversa lungo Y (fattore 1.0000002)" in detail
    assert "circa" not in detail


def test_mounting_lands_are_paired_apart_from_the_numbered_copper(monkeypatch, tmp_path):
    """@brief Positive: the generated chiral layout WITHOUT the plated pegs of the library
    footprint, renumbered; the library adds two plated «MP» lands and one blank SMD land. The
    numbered copper is paired first: same layout, with the three mounting lands counted apart.
    Negative twin: the same two pegs NUMBERED «5» and «6» in the library are pins, so the copper
    counts differ and no correspondence is claimed (the by-number report names them). Fallback:
    a generated footprint numbering its pegs «5» and «6» against the library's «MP» lands pairs
    every copper land together, the pegs mapped «5→MP», «6→MP».

    CONTRACT CHANGED 2026-11-20 (generality audit of G3c, finding 2): the headline said a plain
    «Stessa disposizione dei pad» though three library lands had no partner; it now says
    «piazzole di montaggio escluse». The fallback pairs every land: nothing is excluded."""
    renumber = {"1": "3", "2": "1", "3": "4", "4": "2"}
    chiral = [_tht(renumber[n], x, y) for n, x, y in CHIRAL]
    pegs = [_tht("MP", -3.0, 8.0, 2.5, 1.5), _tht("MP", 7.0, 8.0, 2.5, 1.5)]
    generated = _footprint([_tht(n, x, y) for n, x, y in CHIRAL])
    row = _row(monkeypatch, tmp_path, generated, _footprint(chiral + pegs + [_pad("", 2.0, -3.0)]))
    assert "Stessa disposizione dei pad di Lib:Ref, piazzole di montaggio escluse, ma" in row.detail
    assert ("Piazzole di montaggio (rame senza numero o «MP») fuori dalla corrispondenza: 0 nel "
            "footprint generato, 3 in quello della libreria.") in row.detail
    numbered = [_tht("5", -3.0, 8.0, 2.5, 1.5), _tht("6", 7.0, 8.0, 2.5, 1.5)]
    row = _row(monkeypatch, tmp_path, generated, _footprint(chiral + numbered))
    assert "Stessa disposizione" not in row.detail and "corrispondono uno a uno" not in row.detail
    assert "Pad solo nel footprint della libreria: 5, 6" in row.detail
    row = _row(monkeypatch, tmp_path, _footprint([_tht(n, x, y) for n, x, y in CHIRAL] + numbered),
               _footprint(chiral + pegs))
    assert "Stessa disposizione dei pad di Lib:Ref, ma" in row.detail and "5→MP, 6→MP" in row.detail
    assert "piazzole di montaggio escluse" not in row.detail


def test_mounting_lands_of_both_sides_are_compared_nearest_first(monkeypatch, tmp_path):
    """@brief Positive: both footprints have two «MP» pegs, one moved 0.2 mm in the generated
    one: the numbered copper is the same layout, but the headline says «piazzole di montaggio
    escluse», the pegs are counted and the moved one gets its own per-pad line. Negative twin:
    pegs in place (as many, every centre within the tolerance) give the plain «Stessa
    disposizione dei pad», the count and no peg line; a peg with only another SIZE is still in
    place (the layout is about centres; the size is its per-pad line).

    CONTRACT CHANGED 2026-11-20 (generality audit of G3c, finding 2): the moved peg left a plain
    «Stessa disposizione dei pad» headline above the line that told it."""
    renumber = {"1": "3", "2": "1", "3": "4", "4": "2"}
    chiral = [_tht(renumber[n], x, y) for n, x, y in CHIRAL]
    pegs = lambda dx, size=2.5: [_tht("MP", -3.0 + dx, 8.0, size, 1.5), _tht("MP", 7.0, 8.0, 2.5, 1.5)]
    generated = lambda dx, size=2.5: _footprint([_tht(n, x, y) for n, x, y in CHIRAL] + pegs(dx, size))
    moved = _row(monkeypatch, tmp_path, generated(0.2), _footprint(chiral + pegs(0.0)))
    assert "Stessa disposizione dei pad di Lib:Ref, piazzole di montaggio escluse, ma" in moved.detail
    assert "fuori dalla corrispondenza: 2 nel footprint generato, 2 in quello della libreria" in moved.detail
    # CONTRACT CHANGED (review of 2026-11-21, LIB4-F4): the two pegs share the number «MP», so
    # each peg line names the generated peg's position, «MP in (x; y)».
    # CONTRACT CHANGED (review of 2026-11-21, M3-1): a land compared apart no longer repeats the
    # library's number in brackets -- a different number is now a difference of its own
    # («nessun numero invece di MP»), so the line reads «Pad MP in (x; y): …».
    assert "Pad MP in (-2.8; 8): centro spostato di (-0.2; 0)" in moved.detail
    kept = _row(monkeypatch, tmp_path, generated(0.0), _footprint(chiral + pegs(0.0)))
    assert "Stessa disposizione dei pad di Lib:Ref, ma" in kept.detail
    assert "piazzole di montaggio escluse" not in kept.detail
    assert "fuori dalla corrispondenza: 2" in kept.detail and "Pad MP" not in kept.detail
    larger = _row(monkeypatch, tmp_path, generated(0.0, 3.0), _footprint(chiral + pegs(0.0)))
    assert "Stessa disposizione dei pad di Lib:Ref, ma" in larger.detail
    assert "Pad MP in (-3; 8): dimensioni 3 invece di 2.5" in larger.detail


def test_the_grid_finds_the_same_nearest_point_as_a_full_scan():
    """@brief Unit: the grid lookup returns exactly the brute-force nearest point (lowest index on
    a tie) for random queries inside, around and far outside a random set, and for a lattice
    with exact ties."""
    rng = random.Random(1120)
    points = [(rng.uniform(-10, 10), rng.uniform(-3, 3)) for _ in range(300)]
    lattice = [(float(x), float(y)) for x in range(6) for y in range(6)]
    for cloud in (points, lattice, [(1.0, 1.0)], [(0.0, 0.0), (0.0, 0.0)]):
        grid = check._NearestGrid(cloud)
        queries = [(rng.uniform(-40, 40), rng.uniform(-40, 40)) for _ in range(300)]
        queries += [(x + 0.5, y + 0.5) for x, y in lattice]
        for query in queries:
            expected = min(range(len(cloud)),
                           key=lambda i: (math.hypot(cloud[i][0] - query[0], cloud[i][1] - query[1]), i))
            assert grid.nearest(query) == expected


def test_one_far_point_does_not_coarsen_the_grid():
    """@brief Unit (generality audit of G3c, finding 5): a 30 x 30 lattice at 1 mm plus ONE point
    1000 mm away. The cell side follows the central half of the points, so it is the same as
    without the far point (before: the bounding box made one cell of the whole lattice, a full
    scan per query); every lookup -- from the lattice, from beside the far point, from between --
    is still exactly the brute-force nearest. Negative twin: the lattice alone has that cell."""
    lattice = [(float(x), float(y)) for x in range(30) for y in range(30)]
    far = lattice + [(1000.0, 1000.0)]
    assert check._NearestGrid(far).cell == pytest.approx(check._NearestGrid(lattice).cell, rel=0.05)
    assert check._NearestGrid(far).cell < 2.0
    grid = check._NearestGrid(far)
    for query in [(3.2, 7.9), (999.0, 999.5), (500.0, 500.0), (29.4, -3.0), (1200.0, -50.0)]:
        expected = min(range(len(far)),
                       key=lambda i: (math.hypot(far[i][0] - query[0], far[i][1] - query[1]), i))
        assert grid.nearest(query) == expected


def _bga(columns, moved=None):
    """A square BGA of `columns` x `columns` balls at 1 mm, «A1».. numbering; `moved` {number: dx}."""
    letters = "ABCDEFGHJKLMNPRTUVWY"
    names = [letters[i] if i < len(letters) else letters[i // len(letters) - 1] + letters[i % len(letters)]
             for i in range(columns)]
    moved = moved or {}
    return _footprint([_pad(f"{row}{col + 1}", col + moved.get(f"{row}{col + 1}", 0.0), index,
                            shape="circle", size=(0.5, 0.5))
                       for index, row in enumerate(names) for col in range(columns)])


def test_a_large_grid_with_one_moved_ball_stays_a_by_number_report(monkeypatch, tmp_path):
    """@brief A 34 x 34 BGA with one ball moved by 0.2 mm (on its land) and by 0.8 mm (off it):
    the placement that keeps every number ends the search at once, or no placement pairs the
    balls; either way the by-number delta of that ball is the report. The time is printed
    (measured, not asserted: a timing bound would fail on a slow runner)."""
    reference = _bga(34)
    for shift in (0.2, 0.8):
        start = time.perf_counter()
        row = _row(monkeypatch, tmp_path, _bga(34, {"A1": shift}), reference)
        print(f"BGA 34x34, A1 moved {shift} mm: {time.perf_counter() - start:.2f} s")
        assert "Stessa disposizione" not in row.detail and "corrispondono uno a uno" not in row.detail
        assert f"Pad A1: centro spostato di (-{shift:g}; 0)" in row.detail


def test_a_symmetric_grid_with_two_balls_swapped_keeps_its_map_text_short(monkeypatch, tmp_path):
    """@brief A 34 x 34 BGA with balls A1 and A2 swapped in the generated numbering: the square
    grid admits eight placements, so eight maps are listed -- the plain one names the two swapped
    balls and counts the 1154 others, the turned ones spell out at most `MAP_PAIRS_SHOWN` pairs
    each and count the rest (before: 86 481 characters). The pairs follow the natural order
    («A2» before «A10»). Negative twin: a 3 x 3 grid with the same swap lists every renumbered
    pair of its turned maps in full (fewer than the limit)."""
    reference = _bga(34)
    generated = _bga(34).replace('(pad "A1" ', '(pad "TMP" ').replace('(pad "A2" ', '(pad "A1" ').replace(
        '(pad "TMP" ', '(pad "A2" ')
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Stessa disposizione dei pad" in row.detail
    # CONTRACT CHANGED 2026-11-20 (audit of G3c, finding 4): the count says numbers.
    # CONTRACT CHANGED 2026-11-21 (review K7-7): the plain placement has no shift here
    # (offset 0, 0), so it is «né ruotata né specchiata», no longer «solo spostata»
    # (moved only); a shifted one keeps «solo spostata» (tests/test_fix_1121_e_library_compare.py).
    # CONTRACT CHANGED 2026-11-22 (real run, D2): the unchanged numbers are named up to
    # `MAP_PAIRS_SHOWN`, the rest counted with the same «e altri N» as the changed pairs.
    plain = next(line for line in row.detail.split("\n") if line.startswith("né ruotata né specchiata"))
    assert plain.startswith("né ruotata né specchiata: A1→A2, A2→A1 (numeri invariati: A3, A4, ")
    assert plain.endswith(" e altri {})".format(1154 - check.MAP_PAIRS_SHOWN))
    assert plain.count(", ") == 1 + check.MAP_PAIRS_SHOWN - 1
    map_lines = [line for line in row.detail.split("\n") if "→" in line and not line.startswith("Stessa")]
    assert len(map_lines) == 8
    assert all(line.count("→") <= check.MAP_PAIRS_SHOWN for line in map_lines)
    # The plain map now counts its unchanged numbers beyond the cap too (D2): eight lines.
    assert sum(" e altri " in line for line in map_lines) == 8
    assert len(row.detail) < 4000
    turned = next(line for line in map_lines if line.startswith("ruotata di 90°"))
    assert turned.index("A2→") < turned.index("A10→")
    small = _row(monkeypatch, tmp_path, _bga(3).replace('(pad "A1" ', '(pad "TMP" ').replace(
        '(pad "A2" ', '(pad "A1" ').replace('(pad "TMP" ', '(pad "A2" '), _bga(3))
    assert " e altri " not in small.detail and "né ruotata né specchiata: A1→A2, A2→A1 (numeri invariati: A3, B1, B2, B3, C1, C2, C3)" in small.detail


def _kicad_footprints():
    """KiCad 10's footprint folder when installed (its variable, then the default place), else None."""
    for folder in (os.environ.get("KICAD10_FOOTPRINT_DIR"), r"C:\Program Files\KiCad\10.0\share\kicad\footprints"):
        if folder and Path(folder, "Relay_THT.pretty").is_dir():
            return Path(folder)
    return None


def _real_row(monkeypatch, root, text, library, name):
    """The comparison row of `text` against one real KiCad library footprint."""
    path = root / f"{library}.pretty" / f"{name}.kicad_mod"
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, footprint, **_options: lc.ReferenceResolution(path))
    (row,) = check.library_comparison_checks(text, "Lib:Ref")
    return row


def test_real_srd_relay_corresponds_by_position_and_real_schrack_relays_too(monkeypatch):
    """@brief Real files (skipped without KiCad 10's library or the untracked generated SRD): the
    generated SRD-05VDC-SL-C against Relay_SPDT_SANYOU_SRD_Series_Form_C corresponds one to one by
    position, centres up to 0.15 mm apart, numberings different -- the library's own rows are not
    exactly 12 mm apart (6.05 / -5.95 / -6), so no common scale is named either. Schrack RYII RM5
    against RT1 RM3.5 also only corresponds by position (1.42 mm apart: another contact spacing).

    CONTRACT CHANGED 2026-11-20 (audit of G3b): the SRD was called «Stessa disposizione» because
    every centre lay inside the partner's hole -- a hole radius used as a tolerance."""
    root = _kicad_footprints()
    generated = REPO / "generated" / "SRD-05VDC-SL-C" / "SRD-05VDC-SL-C.pretty" / "SRD-05VDC-SL-C.kicad_mod"
    if root is None or not generated.is_file():
        pytest.skip("KiCad 10 footprint library or the generated SRD component not present")
    row = _real_row(monkeypatch, root, generated.read_text(encoding="utf-8"), "Relay_THT",
                    "Relay_SPDT_SANYOU_SRD_Series_Form_C")
    assert "Stessa disposizione" not in row.detail
    assert ("I pad corrispondono uno a uno per posizione a quelli di Lib:Ref, ma le posizioni differiscono "
            "fino a 0.15 mm e le due numerazioni non coincidono") in row.detail
    schrack = (root / "Relay_THT.pretty" / "Relay_1-Form-B_Schrack-RYII_RM5mm.kicad_mod").read_text(encoding="utf-8")
    row = _real_row(monkeypatch, root, schrack, "Relay_THT", "Relay_SPST_Schrack-RT1-FormA_RM3.5mm")
    assert "Stessa disposizione" not in row.detail and "corrispondono uno a uno" in row.detail


def test_real_long_rows_at_2_50_and_2_54_mm_are_never_the_same_layout(monkeypatch):
    """@brief Real files (skipped without KiCad 10's library), the audit's example: JST XA 1x20 at
    2.50 mm, its pins 1 and 2 swapped so the by-number comparison fails and the position path is
    taken, against Molex SL 1x20 at 2.54 mm. Before: «Stessa disposizione» (each centre within a
    hole radius, the median offset spreading 0.76 mm over the row). Now the pads only correspond,
    up to 0.38 mm, and the pitch line names 2.5 vs 2.54 mm with 0.76 mm accumulated over 47.5 mm.
    Positive twin: the same renumbered XA against the XA itself is the same layout, its NPTH peg
    counted apart."""
    root = _kicad_footprints()
    if root is None:
        pytest.skip("KiCad 10 footprint library not present")
    xa = (root / "Connector_JST.pretty" / "JST_XA_B20B-XASK-1-A_1x20_P2.50mm_Vertical.kicad_mod")
    swapped = (xa.read_text(encoding="utf-8").replace('(pad "1" ', '(pad "TMP" ')
               .replace('(pad "2" ', '(pad "1" ').replace('(pad "TMP" ', '(pad "2" '))
    row = _real_row(monkeypatch, root, swapped, "Connector_Molex", "Molex_SL_171971-0020_1x20_P2.54mm_Vertical")
    assert "Stessa disposizione" not in row.detail
    assert "corrispondono uno a uno per posizione" in row.detail and "fino a 0.38 mm" in row.detail
    assert ("Passo diverso lungo X: circa 2.5 mm nel footprint generato invece di 2.54 mm nella libreria; "
            "scarto cumulato 0.76 mm su 47.5 mm.") in row.detail
    same = _real_row(monkeypatch, root, swapped, "Connector_JST", xa.stem)
    assert "Stessa disposizione dei pad" in same.detail and "Passo" not in same.detail
    assert "esclusi dalla corrispondenza: 1 nel footprint generato, 1 in quello della libreria" in same.detail


# ── family-name suggestions ─────────────────────────────────────────────

def _library(tmp_path, *names):
    """A footprint folder with empty footprint files of the given names in one library."""
    pretty = tmp_path / "Relay_THT.pretty"
    pretty.mkdir()
    for name in names:
        (pretty / f"{name}.kicad_mod").write_text("(footprint)", encoding="utf-8")
    return tmp_path


def test_a_family_named_with_series_is_suggested_for_a_part_number_it_opens(tmp_path):
    """@brief Positive: «ABC_Series» and «HF3Series» are found for part numbers OPENED by their
    stem up to a separator, or up to a letter followed by a digit. Negative: the stem followed by
    another letter, a digit stem followed by another digit, the stem not at the start, a
    one-character stem: nothing.

    CONTRACT CHANGED 2026-11-20 (generality audit G3): «ABC05VDC» found nothing (only a
    separator ended a stem); a maker writes its variant digits with or without a separator, so a
    letter-to-digit boundary ends a stem too."""
    root = _library(tmp_path, "Relay_SPDT_Maker_ABC_Series_Form_C", "Relay_SPDT_Maker_HF3Series_50ohms",
                    "Relay_Maker_A_Series")
    names = lambda part: [path.stem for path in lf.find_family_footprints(part, root)]
    assert names("ABC-05VDC-SL-C") == ["Relay_SPDT_Maker_ABC_Series_Form_C"]
    assert names("HF3-51") == ["Relay_SPDT_Maker_HF3Series_50ohms"]
    assert names("ABC05VDC") == ["Relay_SPDT_Maker_ABC_Series_Form_C"]
    assert names("ABCD-1") == []
    assert names("HF351") == []
    assert names("XABC-1") == []
    assert names("A-1") == []


def test_a_two_letter_family_opens_part_numbers_written_without_a_separator(tmp_path):
    """@brief Positive (generality audit G3): «IMSeries» is found for «IM06GR» (letters, then the
    variant digits, no separator). Negative: «IMP809» (the stem runs into another letter) finds
    nothing."""
    root = _library(tmp_path, "Relay_DPDT_Maker_IMSeries_Pitch3.2mm", "Relay_DPDT_Maker_IMSeries_JLeg")
    names = lambda part: [path.stem for path in lf.find_family_footprints(part, root)]
    assert names("IM06GR") == ["Relay_DPDT_Maker_IMSeries_JLeg", "Relay_DPDT_Maker_IMSeries_Pitch3.2mm"]
    assert names("IMP809") == []
    # DECLARED LIMIT (module note of library_footprints): any «IM» + digits part number of
    # another maker gets the family too -- a known false suggestion, pinned so a change shows.
    assert names("IM1234") == ["Relay_DPDT_Maker_IMSeries_JLeg", "Relay_DPDT_Maker_IMSeries_Pitch3.2mm"]


def test_a_number_before_series_is_no_family_name(tmp_path):
    """@brief Negative (generality audit G3): «100_series», «395Series», «1400series» are
    catalogue numbers, not family names: «100-1234», «395-1» and «1400-2» get no suggestion.
    Positive twin in the same library: a stem with a letter («R100_Series») is still found."""
    root = _library(tmp_path, "Fuseholder_Maker_100_series_5x20mm", "Fuse_Maker_395Series",
                    "L_Radial_Maker_1400series", "Fuse_Maker_R100_Series")
    names = lambda part: [path.stem for path in lf.find_family_footprints(part, root)]
    assert names("100-1234") == [] and names("395-1") == [] and names("1400-2") == []
    assert names("R100-2") == ["Fuse_Maker_R100_Series"]


def test_family_names_are_suggestions_never_witnesses(tmp_path):
    """@brief Negative: `find_footprints` (the geometry witness) does not see family names;
    `suggestion_footprints` falls back on them only when no series code matches -- a part
    number with a series code keeps the series code's footprint alone."""
    root = _library(tmp_path, "Relay_SPDT_Maker_ABC_Series_Form_C", "Relay_DPDT_Maker_ABC-2")
    assert lf.find_footprints("ABC-05VDC-SL-C", root) == []
    assert [p.stem for p in lf.suggestion_footprints("ABC-05VDC-SL-C", root)] == [
        "Relay_SPDT_Maker_ABC_Series_Form_C"]
    assert [p.stem for p in lf.suggestion_footprints("ABC-2-H1", root)] == ["Relay_DPDT_Maker_ABC-2"]


# ── ERC of the symbol alone on its sheet ────────────────────────────────

def _violation(kind, *uuids, description="KiCad says so"):
    """One ERC violation of a kicad-cli JSON report."""
    return {"type": kind, "severity": "error", "description": description,
            "items": [{"uuid": uuid, "pos": {"x": 0, "y": 0}} for uuid in uuids]}


PINS = {"u1": "1", "u2": "2"}


def test_undriven_inputs_of_a_lone_symbol_are_an_artefact():
    """@brief Positive: «pin_not_driven» on the preview sheet gives no row: the ERC is one OK."""
    report = {"sheets": [{"violations": [
        _violation("pin_not_driven", "u1", "u2",
                   description="Input pin not driven by any Output pins")]}]}
    rows, power = check.erc_checks(report, PINS)
    assert [(r.status, r.code) for r in rows] == [("OK", "erc")] and power == []


def test_other_erc_types_still_report_whatever_their_text():
    """@brief Negative: the filter reads the TYPE. A pin conflict still gives its row, even with
    the undriven-input sentence as its description, beside a filtered «pin_not_driven»."""
    report = {"sheets": [{"violations": [
        _violation("pin_not_driven", "u1"),
        _violation("pin_to_pin", "u1", "u2", description="Input pin not driven by any Output pins")]}]}
    rows, _power = check.erc_checks(report, PINS)
    assert [(r.status, r.code, r.pins) for r in rows] == [("WARN", "erc_pin_to_pin", ("1", "2"))]


def test_real_kicad_erc_of_lone_input_pins_is_ok(tmp_path):
    """@brief Positive, real kicad-cli (skipped without it): two input pins and an output pin on
    the preview sheet -- KiCad reports «pin_not_driven» on the inputs, the check shows ERC OK."""
    if not check.find_kicad_cli():
        pytest.skip("KiCad CLI not installed")
    folder = tmp_path / "P"
    (folder / "P.pretty").mkdir(parents=True)
    pads = "".join(f'  (pad "{n}" thru_hole circle (at {2.54 * (n - 1)} 0) (size 1.8 1.8) (drill 1.0) '
                   f'(layers "*.Cu" "*.Mask"))\n' for n in (1, 2, 3))
    (folder / "P.pretty" / "P.kicad_mod").write_text(
        '(footprint "P" (version 20241229) (generator "t") (layer "F.Cu") (attr through_hole)\n'
        + pads + ")\n", encoding="utf-8")
    rows = [{"pin": "1", "name": "IN", "electrical_type": "input", "electrical_type_reviewed": True},
            {"pin": "2", "name": "IN2", "electrical_type": "input", "electrical_type_reviewed": True},
            {"pin": "3", "name": "OUT", "electrical_type": "output", "electrical_type_reviewed": True}]
    results = check.verify_component(folder, "P", rows)
    assert [(r.status, r.code) for r in results if str(r.code).startswith("erc")] == [("OK", "erc")]
