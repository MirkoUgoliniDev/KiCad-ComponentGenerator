"""@brief Fixes of the review of 2026-11-21 on the KiCad library comparison row (findings M3-1..M3-7).

@details Hand-made ``.kicad_mod`` texts only (the GitHub runner has no
KiCad). The KiCad behaviours below were measured with kicad-cli 10.0 ``fp
upgrade --force`` on 2026-11-22:

- custom-pad options (M3-5): a custom pad without ``(options ...)``, with an
  empty one or one lacking ``anchor`` is re-saved ``(options (clearance
  outline) (anchor circle))`` at the file versions none, 20211014 and
  20260206; a legacy file's absent spoke angle on it becomes an explicit
  90; a non-custom pad loses its ``options``;
- fills and widths (M3-6): ``(fill hatch|reverse_hatch|cross_hatch)`` on a
  footprint graphic is kept with its width (0 stays 0); on a custom-pad
  primitive it is re-saved ``(fill no)`` with the width as written; an
  unfilled graphic or primitive of negative width is re-saved ``(width
  0.1)`` (a rectangle or circle of negative width is unfilled); a filled
  pad primitive of negative width gets width 0, a filled footprint polygon
  keeps it; ``gr_bbox`` is re-saved without its width and with a derived
  fill.

- M3-1: a land blank in the generated footprint and «MP» in the library is
  a difference on the renumbered path.
- M3-2: moved, renumbered or missing copperless pads qualify the headline.
- M3-3: pads compared apart share the row's grouped, capped pad list.
- M3-4: spoke angles compared by their effective values.
- M3-5: a custom pad without an anchor has KiCad's circular one.
- M3-6: hatched fills, negative widths and ``gr_bbox`` as KiCad loads them.
- M3-7: a blank number has its own line template.
"""

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc


def _footprint(pads, extra="", version="20260206", head="footprint"):
    """A footprint text with the given pad forms and extra top-level forms; `version` None writes none."""
    token = "" if version is None else f"\t(version {version})\n"
    return f'({head} "Test"\n{token}\t(layer "F.Cu")\n' + extra + "".join(f"\t{pad}\n" for pad in pads) + ")\n"


def _tht(number, x, y, *, size=1.7, drill=1.0, shape="circle", more=""):
    """One plated through-hole pad form."""
    return (f'(pad "{number}" thru_hole {shape} (at {x} {y}) (size {size} {size}) (drill {drill}) '
            f'(layers "*.Cu" "*.Mask") {more})')


def _npth(x, y, drill=1.2):
    """One unnumbered non-plated hole."""
    return f'(pad "" np_thru_hole circle (at {x} {y}) (size {drill} {drill}) (drill {drill}) (layers "*.Cu" "*.Mask"))'


def _paste(x, y, size=0.3):
    """One unnumbered paste-only aperture."""
    return f'(pad "" smd rect (at {x} {y}) (size {size} {size}) (layers "F.Paste"))'


def _row(monkeypatch, tmp_path, generated, reference):
    """The one comparison row of two footprint texts, the reference resolved to a file holding it."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(reference, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))
    (row,) = check.library_comparison_checks(generated, "Lib:Ref")
    return row


#: An asymmetric (chiral) set of pin positions: no turn or mirror maps it
#: onto itself, so a renumbered copy has exactly one correspondence.
_CHIRAL = (("1", 0.0, 0.0), ("2", 2.54, 0.0), ("3", 5.08, 0.0), ("4", 0.0, 2.54))

#: The library's numbering of the same positions (1 and 2 swapped).
_SWAP = {"1": "2", "2": "1", "3": "3", "4": "4"}


def _renumbered(extra_generated=(), extra_reference=()):
    """(generated, reference) texts: the chiral pins, the reference renumbered, plus extra pad forms."""
    generated = _footprint([_tht(n, x, y) for n, x, y in _CHIRAL] + list(extra_generated))
    reference = _footprint([_tht(_SWAP[n], x, y) for n, x, y in _CHIRAL] + list(extra_reference))
    return generated, reference


def _pegs(number):
    """Two plated mounting pegs carrying `number`."""
    return [_tht(number, -3.0, 6.0, size=2.5, drill=1.5), _tht(number, 8.0, 6.0, size=2.5, drill=1.5)]


def _headline(row):
    """The row's headline (the line after the «Differenze rispetto a …» title)."""
    return str(row.detail).split("\n")[1]


# ── M3-1 / M3-7: a different number of a land compared apart ───────────

def test_a_blank_land_against_mp_is_a_number_difference(monkeypatch, tmp_path):
    """@brief Positive (lands.py case e): the generated pegs are unnumbered, the library's «MP»:
    each reads «nessun numero invece di MP» with its own blank-number template «Pad senza numero
    in (x; y)» (never «Pad pad senza numero»), the headline excludes the mounting lands and no
    blank number enters `pins`. Negative: «MP» on both sides adds no number text, the headline is
    the plain one -- the two cases differ only by the lands' declared numbers."""
    generated, reference = _renumbered(_pegs(""), _pegs("MP"))
    row = _row(monkeypatch, tmp_path, generated, reference)
    detail = str(row.detail)
    # Both pegs have the same difference: one group line naming each by its position.
    assert ("2 pad (pad senza numero in (-3; 6), pad senza numero in (8; 6)): nessun numero invece di MP"
            in detail)
    assert "Pad pad senza numero" not in detail
    assert "piazzole di montaggio escluse" in _headline(row)
    assert "" not in row.pins and "MP" not in row.pins
    generated, reference = _renumbered(_pegs("MP"), _pegs("MP"))
    same = _row(monkeypatch, tmp_path, generated, reference)
    assert "invece di MP" not in str(same.detail) and "nessun numero" not in str(same.detail)
    assert "Stessa disposizione dei pad di Lib:Ref, ma" in _headline(same)


def test_a_numbered_land_against_a_blank_one_is_in_pins(monkeypatch, tmp_path):
    """@brief Positive: one generated peg «MP», its library partner unnumbered: «numero MP invece
    di nessun numero», «MP» in `pins` (a generated pad the user can find), the land not in place.
    Negative: both unnumbered: no number line, `pins` holds only the renumbered pins."""
    generated, reference = _renumbered([_tht("MP", -3.0, 6.0, size=2.5, drill=1.5)],
                                       [_tht("", -3.0, 6.0, size=2.5, drill=1.5)])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Pad MP: numero MP invece di nessun numero" in str(row.detail)
    assert "MP" in row.pins and "piazzole di montaggio escluse" in _headline(row)
    generated, reference = _renumbered([_tht("", -3.0, 6.0, size=2.5, drill=1.5)],
                                       [_tht("", -3.0, 6.0, size=2.5, drill=1.5)])
    same = _row(monkeypatch, tmp_path, generated, reference)
    assert "nessun numero" not in str(same.detail) and "Pad senza numero" not in str(same.detail)
    assert set(same.pins) == {"1", "2"}


def test_the_blank_number_line_template():
    """@brief Positive: a blank number reads «Pad senza numero in (x; y): …» with the generated
    pad's position. Negative: a numbered pad keeps «Pad <label>: …» and no «senza numero»."""
    blank = str(check._apart_pad_line("", "pad senza numero", (1.5, -2.0), ["centro spostato di (0.1; 0)"]))
    assert blank == "Pad senza numero in (1.5; -2): centro spostato di (0.1; 0)"
    numbered = str(check._apart_pad_line("MP", "MP in (1.5; -2)", (1.5, -2.0), ["foro 1 invece di 1.2"]))
    assert numbered == "Pad MP in (1.5; -2): foro 1 invece di 1.2" and "senza numero" not in numbered


# ── M3-2: copperless pads qualify the headline ─────────────────────────

def test_a_moved_npth_hole_qualifies_the_headline(monkeypatch, tmp_path):
    """@brief Positive (lands.py case b): one NPTH hole moved 0.3 mm: the headline says «pad senza
    rame esclusi» and the hole's line tells the shift. Negative: holes in place keep the plain
    «Stessa disposizione dei pad di Lib:Ref, ma» headline."""
    generated, reference = _renumbered([_npth(-2.3, -2.0), _npth(7.0, -2.0)],
                                       [_npth(-2.0, -2.0), _npth(7.0, -2.0)])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Stessa disposizione dei pad di Lib:Ref, pad senza rame esclusi, ma" in _headline(row)
    assert "Pad senza numero in (-2.3; -2): centro spostato di (+0.3; 0)" in str(row.detail)
    generated, reference = _renumbered([_npth(-2.0, -2.0), _npth(7.0, -2.0)],
                                       [_npth(-2.0, -2.0), _npth(7.0, -2.0)])
    same = _row(monkeypatch, tmp_path, generated, reference)
    assert "Stessa disposizione dei pad di Lib:Ref, ma" in _headline(same)
    assert "esclusi" not in _headline(same)


def test_missing_npth_holes_qualify_the_headline(monkeypatch, tmp_path):
    """@brief Positive (lands2.py): the generated footprint lacks the library's two NPTH holes:
    not as many on both sides, so «pad senza rame esclusi». Negative: also a moved peg gives
    «piazzole di montaggio e pad senza rame esclusi» -- each excluded kind is named for its own
    reason."""
    generated, reference = _renumbered([], [_npth(-2.0, -2.0), _npth(7.0, -2.0)])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Stessa disposizione dei pad di Lib:Ref, pad senza rame esclusi, ma" in _headline(row)
    generated, reference = _renumbered([_tht("MP", -3.2, 6.0, size=2.5, drill=1.5)],
                                       [_tht("MP", -3.0, 6.0, size=2.5, drill=1.5), _npth(-2.0, -2.0)])
    both = _row(monkeypatch, tmp_path, generated, reference)
    assert ("Stessa disposizione dei pad di Lib:Ref, piazzole di montaggio e pad senza rame esclusi, ma"
            in _headline(both))


def test_the_excluded_clause():
    """@brief Unit: None when both kinds are in place, else the kinds NOT in place by name."""
    assert check._excluded_from_layout_text(True, True) is None
    assert str(check._excluded_from_layout_text(False, True)) == "piazzole di montaggio escluse"
    assert str(check._excluded_from_layout_text(True, False)) == "pad senza rame esclusi"
    assert str(check._excluded_from_layout_text(False, False)) == "piazzole di montaggio e pad senza rame esclusi"


# ── M3-3: the pads compared apart share the line cap ───────────────────

def _apertures(count, shift=lambda index: 0.0, size=0.3):
    """`count` paste apertures 5 mm apart on a row below the pins, each moved by `shift(index)` in X."""
    return [_paste(-10.0 + 5.0 * index + shift(index), 10.0, size) for index in range(count)]


def test_many_moved_apertures_are_capped(monkeypatch, tmp_path):
    """@brief Positive (perf.py): 30 apertures each moved by its own distance give 30 different
    difference texts, more groups than `PAD_LINES_SHOWN`: the row spells out at most that many pad
    lines and closes with one «Altri N pad con altre differenze» line (before, one line each).
    Negative: 3 moved apertures fit below the cap: three own lines, no closing line."""
    moved = lambda index: 0.01 * (index + 1)
    generated, reference = _renumbered(_apertures(30, moved), _apertures(30))
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    lines = [line for line in detail.split("\n") if line.startswith("Pad senza numero in (")]
    assert len(lines) == check.PAD_LINES_SHOWN
    assert "Altri 14 pad con altre differenze (centro)" in detail
    generated, reference = _renumbered(_apertures(3, moved), _apertures(3))
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert len([line for line in detail.split("\n") if line.startswith("Pad senza numero in (")]) == 3
    assert "Altri" not in detail and "Un altro pad" not in detail


def test_apertures_with_the_same_difference_share_one_line(monkeypatch, tmp_path):
    """@brief Positive: 30 apertures all resized alike are ONE group line «30 pad (…)». Negative:
    apertures of the library's size write no pad line at all."""
    generated, reference = _renumbered(_apertures(30, size=0.25), _apertures(30))
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "30 pad (pad senza numero in (-10; 10)" in detail and "dimensioni 0.25 invece di 0.3" in detail
    assert len(detail.split("\n")) < 12
    generated, reference = _renumbered(_apertures(30), _apertures(30))
    assert "dimensioni" not in str(_row(monkeypatch, tmp_path, generated, reference).detail)


# ── M3-4: spoke angles by effective value ──────────────────────────────

_OTHER = _tht("2", 2.54, 0)


def _spoke_pad(shape, angle):
    """Pad 1 of `shape` with an explicit spoke angle, or none when `angle` is None."""
    return _tht("1", 0, 0, shape=shape, more="" if angle is None else f"(thermal_bridge_angle {angle})")


def _settings(generated, reference):
    """The setting triples of pad 1 between two footprints, () when pad 1 has none."""
    pads = [pad for pad in lc.compare_footprints(_footprint([generated, _OTHER]),
                                                 _footprint([reference, _OTHER])).pads if pad.number == "1"]
    return pads[0].settings


def test_equal_explicit_angles_on_different_shapes_are_equal():
    """@brief Positive (spoke.py): an explicit 45 on a circle (KiCad drops it, the default) and an
    explicit 45 on a rectangle (kept) have the same effective angle: no setting difference (before,
    «45 (predefinito) invece di 45»). Negative: 45 on the circle against 30 on the rectangle
    differs, the circle's side said as KiCad's default."""
    assert _settings(_spoke_pad("circle", 45), _spoke_pad("rect", 45)) == ()
    assert _settings(_spoke_pad("rect", 90), _spoke_pad("circle", 90)) == ()
    (triple,) = _settings(_spoke_pad("circle", 45), _spoke_pad("rect", 30))
    assert triple == ("thermal_bridge_angle", "45", "30") and isinstance(triple[1], lc.DefaultValue)


def test_absent_angles_with_different_defaults_differ():
    """@brief Positive (spoke.py): no angle on a circle (KiCad 45) and none on a rectangle (KiCad
    90) differ: «45 (predefinito) invece di 90 (predefinito)» (before, nothing). Negative: no angle
    on two rectangles is equal -- same shape class, same default."""
    (triple,) = _settings(_spoke_pad("circle", None), _spoke_pad("rect", None))
    assert triple == ("thermal_bridge_angle", "45", "90")
    assert all(isinstance(value, lc.DefaultValue) for value in triple[1:])
    assert str(check._setting_texts((triple,))[0]) == "thermal_bridge_angle 45 (predefinito) invece di 90 (predefinito)"
    assert _settings(_spoke_pad("rect", None), _spoke_pad("oval", None)) == ()


# ── M3-5: a custom pad without an anchor is circular ───────────────────

_SQUARE = "(pts (xy -1 -1) (xy 1 -1) (xy 1 1) (xy -1 1))"


def _custom(options="", more="", primitive=f"(gr_poly {_SQUARE} (width 0) (fill yes))"):
    """Custom SMD pad 1 with the given options form, extra forms and one primitive."""
    return (f'(pad "1" smd custom (at 0 0) (size 0.5 0.5) (layers "F.Cu" "F.Paste" "F.Mask") {options} '
            f'{more} (primitives {primitive}))')


_SMD2 = '(pad "2" smd rect (at 4 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))'


def _same(first, second, **options):
    """Whether two pad-1 forms (with pad 2 beside them) compare identical."""
    return lc.compare_footprints(_footprint([first, _SMD2], **options), _footprint([second, _SMD2])).identical


def test_a_custom_pad_without_options_equals_its_resave():
    """@brief Positive (measured): no ``options``, an empty one and one without ``anchor`` equal
    the KiCad 10 re-save ``(options (clearance outline) (anchor circle))``, also with an explicit
    45 (KiCad drops it: the circular anchor's default). Negative: a rectangular anchor differs, and
    there an explicit 45 is kept (no longer the default)."""
    resaved = _custom("(options (clearance outline) (anchor circle))")
    for options in ("", "(options)", "(options (clearance outline))", "(options (anchor circle))"):
        assert _same(_custom(options), resaved), options
        assert _same(_custom(options, "(thermal_bridge_angle 45)"), resaved), options
    rect = _custom("(options (clearance outline) (anchor rect))")
    assert not _same(_custom(), rect)
    assert not _same(_custom("(options (anchor rect))", "(thermal_bridge_angle 45)"), rect)
    assert _same(_custom("(options (anchor rect))"), rect)


def test_a_legacy_custom_pad_without_anchor_reads_the_old_spoke_default():
    """@brief Positive (measured): a version-less KiCad 5 custom pad without ``options`` and without
    an angle is re-saved with an explicit 90 (the legacy default of a circular anchor): the two
    compare equal. Negative: the same pad in a current file is 45, so it differs from the explicit
    90."""
    resaved = _custom("(options (clearance outline) (anchor circle))", "(thermal_bridge_angle 90)")
    assert _same(_custom(), resaved, version=None, head="module")
    assert not _same(_custom(), resaved)


def test_options_of_a_non_custom_pad_are_ignored():
    """@brief Positive (measured: KiCad drops them): a rectangle pad with ``options`` equals one
    without. Negative: on a custom pad another clearance mode is a setting difference."""
    plain = '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))'
    with_options = plain.replace("))", ") (options (clearance convexhull) (anchor rect)))", 1)
    assert "options" in with_options and _same(with_options, plain)
    assert not _same(_custom("(options (clearance convexhull) (anchor circle))"), _custom())


# ── M3-6: fills and widths as KiCad loads them ─────────────────────────

def _graphic(text):
    """A footprint with pads 1-2 and one extra top-level graphic."""
    return _footprint([_tht("1", 0, 0), _OTHER], f"\t{text}\n")


def _graphics_equal(first, second):
    """Whether two footprint graphics compare equal (no footprint-level difference)."""
    return not lc.compare_footprints(_graphic(first), _graphic(second)).footprint_differences


_RECT = '(fp_rect (start -1 -1) (end 1 1) (layer "F.Cu") (stroke (width {w}) (type solid)){fill})'


def test_a_hatched_footprint_graphic_is_its_own_fill():
    """@brief Positive (spoke.py hatch case): a hatched rectangle of width 0 is NOT the 0.1 mm
    outline rectangle (before, read unfilled and widened, they compared equal) nor the filled
    one, and hatch differs from cross-hatch. Negative: the same hatched rectangle equals itself
    (its KiCad re-save keeps it as written)."""
    hatched = _RECT.format(w=0, fill=" (fill hatch)")
    assert not _graphics_equal(hatched, _RECT.format(w=0.1, fill=" (fill no)"))
    assert not _graphics_equal(hatched, _RECT.format(w=0, fill=" (fill yes)"))
    assert not _graphics_equal(hatched, _RECT.format(w=0, fill=" (fill cross_hatch)"))
    assert _graphics_equal(hatched, _RECT.format(w=0, fill=" (fill hatch)"))


def test_a_hatched_pad_primitive_reads_as_kicad_rewrites_it():
    """@brief Positive (measured): a hatched pad primitive is re-saved ``(fill no)`` with its
    width as written, so at width 0.2 it equals the ``(fill no)`` primitive of width 0.2, and at
    width 0 the 0.1 mm outline that re-save becomes (declared choice: the record follows the file
    KiCad writes, so a file and its re-save are equal). Negative: the same token on a FOOTPRINT
    graphic is kept as a hatch, so there it differs from ``(fill no)`` -- the context, not the
    token, decides."""
    rect = lambda width, fill: f"(gr_rect (start -1 -1) (end 1 1) (width {width}) (fill {fill}))"
    assert _same(_custom(primitive=rect(0.2, "hatch")), _custom(primitive=rect(0.2, "no")))
    assert _same(_custom(primitive=rect(0, "cross_hatch")), _custom(primitive=rect(0.1, "no")))
    assert not _same(_custom(primitive=rect(0.2, "hatch")), _custom(primitive=rect(0.2, "yes")))
    assert not _graphics_equal(_RECT.format(w=0.2, fill=" (fill hatch)"), _RECT.format(w=0.2, fill=" (fill no)"))


def test_a_line_is_never_filled():
    """@brief Positive (measured: KiCad writes no fill on a line, and the re-save loads 0.1 mm
    wide): a line with ``(fill yes)`` and width -0.2 equals the 0.1 mm line. Negative: a
    rectangle with ``(fill yes)`` keeps its fill, so it differs from the 0.1 mm outline."""
    line = '(fp_line (start 0 0) (end 1 0) (layer "F.Cu") (stroke (width {w}) (type solid)){fill})'
    assert _graphics_equal(line.format(w=-0.2, fill=" (fill yes)"), line.format(w=0.1, fill=""))
    assert not _graphics_equal(_RECT.format(w=0.1, fill=" (fill yes)"), _RECT.format(w=0.1, fill=" (fill no)"))


def test_negative_widths_follow_kicads_loader():
    """@brief Positive (measured): an unfilled line or rectangle of width -0.2 equals the 0.1 mm
    outline KiCad re-saves, on a footprint and in a pad; a pad polygon of width -0.2 without a fill
    token is the filled polygon of width 0. Negative: a FOOTPRINT polygon of width -0.2 keeps its
    width (filled, measured), so it differs from the filled polygon of width 0."""
    line = '(fp_line (start 0 0) (end 1 0) (layer "F.Cu") (stroke (width {w}) (type solid)))'
    assert _graphics_equal(line.format(w=-0.2), line.format(w=0.1))
    assert _graphics_equal(_RECT.format(w=-0.2, fill=""), _RECT.format(w=0.1, fill=" (fill no)"))
    assert _same(_custom(primitive="(gr_line (start 0 0) (end 1 0) (width -0.2))"),
                 _custom(primitive="(gr_line (start 0 0) (end 1 0) (width 0.1))"))
    assert _same(_custom(primitive=f"(gr_poly {_SQUARE} (width -0.2))"),
                 _custom(primitive=f"(gr_poly {_SQUARE} (width 0) (fill yes))"))
    poly = '(fp_poly ' + _SQUARE + ' (layer "F.Cu") (stroke (width {w}) (type solid)){fill})'
    assert not _graphics_equal(poly.format(w=-0.2, fill=""), poly.format(w=0, fill=" (fill yes)"))


def test_a_bounding_box_primitive_ignores_width_and_fill():
    """@brief Positive (measured: KiCad drops its width and derives its fill): ``gr_bbox`` of width
    0, width 0.2 and ``(fill yes)`` are one primitive. Negative: a box with other corners differs."""
    box = lambda end, rest: _custom(primitive=f"(gr_poly {_SQUARE} (width 0) (fill yes)) "
                                              f"(gr_bbox (start -1 -1) (end {end} {end}){rest})")
    assert _same(box(1, " (width 0)"), box(1, " (fill yes)"))
    assert _same(box(1, " (width 0.2)"), box(1, " (width 0) (fill no)"))
    assert not _same(box(1, " (width 0)"), box(2, " (width 0)"))
