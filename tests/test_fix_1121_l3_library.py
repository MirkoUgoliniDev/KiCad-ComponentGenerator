"""@brief Fixes of the review of 2026-11-21 on the KiCad library comparison row (findings RK3-F1..F9).

@details Hand-made ``.kicad_mod`` texts only (the GitHub runner has no
KiCad). The KiCad behaviours below were measured with kicad-cli 10.0 ``fp
upgrade --force`` on 2026-11-21:

- fill (F3): a polygon without a fill token (``gr_poly`` pad primitive,
  ``fp_poly`` on any layer) is re-saved ``(fill yes)`` at every file version
  tried (none, 20211014, 20211015, 20221018, 20240108, 20260206); a
  rectangle or circle is filled when its width is 0 and not otherwise; an
  unfilled primitive of width 0 (a line, arc, curve, unfilled rectangle,
  circle or polygon) is re-saved ``(width 0.1)``;
- fabrication property (F7): the last token KiCad knows wins (also within
  one form), ``none`` clears it, ``PAD_PROP_BGA``, ``Pad_Prop_Mechanical``,
  ``pad_prop_none`` and unknown tokens are dropped without changing it.

- RK3-F1: mounting lands' and copperless pads' fabrication properties reach
  the row on the renumbered path; lands that cannot be paired are said not
  compared.
- RK3-F2: one `pins` rule for fabrication-only differences on every path.
- RK3-F3: fill and width read as KiCad loads them.
- RK3-F4: positions added when a number repeats in the WHOLE footprint, in
  the generated footprint's frame.
- RK3-F5: «possono cambiare» (may change), never «cambiano».
- RK3-F6: KiCad 10's Italian menu path in the remedy.
- RK3-F7: property tokens read as KiCad 10's loader does.
- RK3-F8: an absent spoke angle reads as KiCad's default.
- RK3-F9: the «; » separator follows the language's typography.
"""

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc
from kicadgen.services import messages


def _footprint(pads, extra="", version="20260206", head="footprint"):
    """A footprint text with the given pad forms and extra top-level forms; `version` None writes none."""
    token = "" if version is None else f"\t(version {version})\n"
    return f'({head} "Test"\n{token}\t(layer "F.Cu")\n' + extra + "".join(f"\t{pad}\n" for pad in pads) + ")\n"


def _smd(number, x, y, *, size=(1.0, 0.6), layers='"F.Cu" "F.Mask" "F.Paste"', more=""):
    """One rectangular SMD pad form."""
    return f'(pad "{number}" smd rect (at {x} {y}) (size {size[0]} {size[1]}) (layers {layers}) {more})'


def _tht(number, x, y, *, size=1.7, drill=1.0, more=""):
    """One round plated through-hole pad form."""
    return (f'(pad "{number}" thru_hole circle (at {x} {y}) (size {size} {size}) (drill {drill}) '
            f'(layers "*.Cu" "*.Mask") {more})')


def _npth(x, y, drill=1.2):
    """One unnumbered non-plated hole."""
    return f'(pad "" np_thru_hole circle (at {x} {y}) (size {drill} {drill}) (drill {drill}) (layers "*.Cu" "*.Mask"))'


def _row(monkeypatch, tmp_path, generated, reference):
    """The one comparison row of two footprint texts, the reference resolved to a file holding it."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(reference, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))
    (row,) = check.library_comparison_checks(generated, "Lib:Ref")
    return row


MECH = "(property pad_prop_mechanical)"

#: An asymmetric (chiral) set of pin positions: no turn or mirror maps it
#: onto itself, so a renumbered copy has exactly one correspondence.
_CHIRAL = (("1", 0.0, 0.0), ("2", 2.54, 0.0), ("3", 5.08, 0.0), ("4", 0.0, 2.54))

#: The library's numbering of the same positions (1 and 2 swapped): the
#: by-number comparison fails on positions, the copper corresponds.
_SWAP = {"1": "2", "2": "1", "3": "3", "4": "4"}


def _renumbered(extra_generated=(), extra_reference=()):
    """(generated, reference) texts: the chiral pins, the reference renumbered, plus extra pad forms."""
    generated = _footprint([_tht(n, x, y) for n, x, y in _CHIRAL] + list(extra_generated))
    reference = _footprint([_tht(_SWAP[n], x, y) for n, x, y in _CHIRAL] + list(extra_reference))
    return generated, reference


# ── RK3-F1: mounting lands and copperless pads on the renumbered path ──

def test_a_mounting_land_property_reaches_the_renumbered_row(monkeypatch, tmp_path):
    """@brief Positive: on the renumbered path two «MP» pegs carry ``pad_prop_mechanical`` in the
    library only: the fabrication line names them, the remedy names «meccanico» and «MP» is in
    `pins`. Negative: the same pegs with the property on BOTH sides add no fabrication line, no
    fabrication remedy and leave «MP» out of `pins` -- before the fix both rows were identical."""
    pegs = lambda more: [_tht("MP", -3.0, 6.0, size=2.5, drill=1.5, more=more),
                         _tht("MP", 8.0, 6.0, size=2.5, drill=1.5, more=more)]
    generated, reference = _renumbered(pegs(""), pegs(MECH))
    row = _row(monkeypatch, tmp_path, generated, reference)
    detail, remedy = str(row.detail), str(row.remedy)
    assert "le due numerazioni non coincidono" in detail
    assert "confrontate a parte, ciascuna con la più vicina" in detail
    assert "pad MP in (-3; 6), MP in (8; 6): non impostato invece di meccanico" in detail
    assert "Proprietà di fabbricazione diverse: meccanico." in remedy
    assert "MP" in row.pins
    generated, reference = _renumbered(pegs(MECH), pegs(MECH))
    same = _row(monkeypatch, tmp_path, generated, reference)
    assert "meccanico" not in str(same.detail) and "KiCadGen non scrive" not in str(same.remedy)
    assert "MP" not in same.pins


def test_mounting_lands_of_different_counts_are_said_not_compared(monkeypatch, tmp_path):
    """@brief Positive: one generated «MP» peg against two library pegs cannot be paired: the line
    says they are in different numbers and that neither shape nor fabrication properties were
    compared, and no fabrication line appears even though the library pegs are mechanical.
    Negative: two against two are paired, the line says «confrontate a parte»."""
    one = [_tht("MP", -3.0, 6.0, size=2.5, drill=1.5)]
    two = [_tht("MP", -3.0, 6.0, size=2.5, drill=1.5, more=MECH), _tht("MP", 8.0, 6.0, size=2.5, drill=1.5,
                                                                        more=MECH)]
    generated, reference = _renumbered(one, two)
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert ("fuori dalla corrispondenza: 1 nel footprint generato, 2 in quello della libreria. Sono in numero "
            "diverso: non confrontate (né forma né proprietà di fabbricazione).") in detail
    assert "Proprietà di fabbricazione dei pad" not in detail
    generated, reference = _renumbered(two, two)
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "confrontate a parte" in detail and "non confrontate" not in detail


def test_copperless_pads_are_compared_apart_when_they_pair(monkeypatch, tmp_path):
    """@brief Positive: two NPTH holes on both sides of a renumbered copy, one with another drill:
    the line says they were compared apart and the moved/different hole gets its own line.
    Negative: two holes against one cannot be paired: «non confrontati», no per-hole line."""
    generated, reference = _renumbered([_npth(-2.0, -2.0), _npth(7.0, -2.0, 1.0)],
                                       [_npth(-2.0, -2.0), _npth(7.0, -2.0, 1.2)])
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert ("esclusi dalla corrispondenza: 2 nel footprint generato, 2 in quello della libreria; confrontati "
            "a parte, ciascuno con il più vicino.") in detail
    # CONTRACT CHANGED (review of 2026-11-21, M3-7): a blank number has its own line template,
    # «Pad senza numero in (x; y): …» (before «Pad pad senza numero in (x; y) (nella libreria pad
    # senza numero): …»); the library's number is no longer repeated in brackets (M3-1).
    assert "Pad senza numero in (7; -2): dimensioni 1 invece di 1.2; foro 1 invece di 1.2" in detail
    assert "Pad pad senza numero" not in detail
    generated, reference = _renumbered([_npth(-2.0, -2.0), _npth(7.0, -2.0, 1.0)], [_npth(-2.0, -2.0)])
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "Sono in numero diverso: non confrontati (né forma né proprietà di fabbricazione)." in detail
    assert "foro 1" not in detail


# ── RK3-F2: one pins rule ───────────────────────────────────────────────

def test_a_fabrication_only_pad_is_in_pins_when_the_copper_differs(monkeypatch, tmp_path):
    """@brief Positive: pad 3 has another size and pad 2 a library-only mechanical property: both
    are in `pins` (before, only 3). Negative: the same with an informational BGA property on pad 2
    leaves 2 out."""
    bigger = lambda n: (1.2, 0.6) if n == "3" else (1.0, 0.6)
    generated = _footprint([_smd(n, x, 0, size=bigger(n)) for n, x in (("1", 0), ("2", 3), ("3", 6))])
    reference = lambda token: _footprint([_smd(n, x, 0, more=f"(property {token})" if n == "2" else "")
                                          for n, x in (("1", 0), ("2", 3), ("3", 6))])
    row = _row(monkeypatch, tmp_path, generated, reference("pad_prop_mechanical"))
    assert row.status == "WARN" and set(row.pins) == {"2", "3"}
    row = _row(monkeypatch, tmp_path, generated, reference("pad_prop_bga"))
    assert row.pins == ("3",)


def test_a_fabrication_only_pad_is_in_pins_under_a_mirror(monkeypatch, tmp_path):
    """@brief Positive: the generated footprint is the library's mirrored copy (a WARN with no
    differing pad) and pin 4 carries a library-only mechanical property: `pins` holds 4 (before,
    empty). Negative: without the property `pins` stays empty."""
    generated = _footprint([_tht(n, -x, y) for n, x, y in _CHIRAL])
    reference = lambda more: _footprint([_tht(n, x, y, more=more if n == "4" else "") for n, x, y in _CHIRAL])
    row = _row(monkeypatch, tmp_path, generated, reference(MECH))
    assert "solo specchiato" in str(row.detail) and row.pins == ("4",)
    assert _row(monkeypatch, tmp_path, generated, reference("")).pins == ()


# ── RK3-F3: fill and width as KiCad loads them ─────────────────────────

_SQUARE = "(pts (xy -1 -1) (xy 1 -1) (xy 1 1) (xy -1 1))"


def _custom(primitive):
    """One custom SMD pad with a rectangular anchor and one primitive."""
    return ('(pad "1" smd custom (at 0 0) (size 0.5 0.5) (layers "F.Cu" "F.Paste" "F.Mask") '
            f'(options (clearance outline) (anchor rect)) (primitives {primitive}))')


_OTHER = _smd("2", 4, 0)


def test_a_kicad5_polygon_primitive_equals_its_kicad10_resave():
    """@brief Positive (k5fill reproduction): a KiCad 5 custom pad whose ``gr_poly`` has no fill
    token, and a copper ``fp_poly`` without one, equal the KiCad 10 re-save that writes ``(fill
    yes)``. Negative: the re-save with an explicit ``(fill no)`` differs -- an unfilled outline is
    other copper."""
    copper = f"\t(fp_poly {_SQUARE.replace('-1', '5')} (layer F.Cu) (width 0.1))\n"
    legacy = _footprint([_custom(f"(gr_poly {_SQUARE} (width 0))"), _OTHER], copper, version=None, head="module")
    resaved_copper = copper.replace("(width 0.1))", "(width 0.1) (fill yes))")
    resaved = _footprint([_custom(f"(gr_poly {_SQUARE} (width 0) (fill yes))"), _OTHER], resaved_copper)
    result = lc.compare_footprints(resaved, legacy)
    assert result.identical, (result.differing_pads, result.footprint_differences)
    unfilled = _footprint([_custom(f"(gr_poly {_SQUARE} (width 0.1) (fill no))"), _OTHER], resaved_copper)
    assert [pad.number for pad in lc.compare_footprints(unfilled, legacy).differing_pads] == ["1"]
    open_copper = _footprint([_custom(f"(gr_poly {_SQUARE} (width 0) (fill yes))"), _OTHER],
                             copper.replace("(width 0.1))", "(width 0.1) (fill no))"))
    assert lc.compare_footprints(open_copper, legacy).footprint_differences


def test_rectangles_and_circles_fill_only_at_zero_width():
    """@brief Positive: a circle and a rectangle of width 0 without a fill token are filled (equal
    to ``(fill yes)``). Negative: the same shapes of width 0.2 without the token are outlines
    (different from ``(fill yes)``, equal to ``(fill no)``)."""
    for shape in ("(gr_circle (center 0.5 0) (end 1 0)", "(gr_rect (start -1 -1) (end 1 1)"):
        bare = lambda width, fill="": _footprint([_custom(f"{shape} (width {width}){fill})"), _OTHER])
        assert lc.compare_footprints(bare(0), bare(0, " (fill yes)")).identical
        assert not lc.compare_footprints(bare(0.2), bare(0.2, " (fill yes)")).identical
        assert lc.compare_footprints(bare(0.2), bare(0.2, " (fill no)")).identical


def test_an_unfilled_zero_width_primitive_is_drawn_one_tenth_wide():
    """@brief Positive: a line of width 0 equals the 0.1 mm line KiCad re-saves, and so does an
    unfilled rectangle of width 0 with ``(fill no)``. Negative: a 0.2 mm line differs; a FILLED
    rectangle of width 0 keeps width 0 (it equals ``(fill yes)`` at width 0, not at 0.1)."""
    line = lambda width: _footprint([_custom(f"(gr_line (start 0 0) (end 1 1) (width {width}))"), _OTHER])
    assert lc.compare_footprints(line(0), line(0.1)).identical
    assert not lc.compare_footprints(line(0), line(0.2)).identical
    rect = lambda width, fill: _footprint([_custom(f"(gr_rect (start -1 -1) (end 1 1) (width {width}) "
                                                   f"(fill {fill}))"), _OTHER])
    assert lc.compare_footprints(rect(0, "no"), rect(0.1, "no")).identical
    assert not lc.compare_footprints(rect(0, "yes"), rect(0.1, "yes")).identical


# ── RK3-F4: positions counted across the whole footprint, one frame ───

def _via(x, y, drill=0.3):
    """One plated via numbered 5."""
    return f'(pad "5" thru_hole circle (at {x} {y}) (size 0.6 0.6) (drill {drill}) (layers "*.Cu"))'


def test_a_number_repeated_across_matched_and_unmatched_pads_is_positioned(monkeypatch, tmp_path):
    """@brief Positive (dup2 reproduction): the generated footprint has two vias 5 -- one matched
    with another drill, one without a partner -- so both lists name their positions (before, each
    list counted its own labels and both stayed a bare «5»). Negative: pad 2, unique in the
    footprint, stays bare."""
    reference = _footprint([_smd("1", -3, 0), _smd("2", 3, 0), _via(0, 0)])
    generated = _footprint([_smd("1", -3, 0), _smd("2", 3, 0, size=(1.2, 0.6)), _via(0, 0, 0.25), _via(1, 0)])
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "Pad solo nel footprint generato: 5 in (1; 0)" in detail
    assert "Pad 5 in (0; 0): foro 0.25 invece di 0.3" in detail
    assert "Pad 2: dimensioni" in detail and "Pad 2 in (" not in detail


def test_library_only_positions_are_given_in_the_generated_frame(monkeypatch, tmp_path):
    """@brief Positive (frame2 reproduction): the library's origin is 1 mm higher, so its two
    unmatched vias at (0; 1) and (0; 2) of the library frame are named at (0; 2) and (0; 3), where
    they would lie on the generated footprint -- the frame of every other position of the row.
    Negative: with the same origin the generated frame and the library's coincide and the
    positions are the library's own."""
    reference = _footprint([_smd("1", -3, -1), _smd("2", 3, -1), _via(0, -1), _via(0, 0), _via(0, 1),
                            _via(0, 2)])
    generated = _footprint([_smd("1", -3, 0), _smd("2", 3, 0), _via(0, 0, 0.25), _via(0, 1, 0.35)])
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "Origine diversa" in detail
    assert "Pad solo nel footprint della libreria: 5 in (0; 2), 5 in (0; 3)" in detail
    assert "Pad 5 in (0; 0): foro 0.25" in detail
    same_origin = _footprint([_smd("1", -3, 0), _smd("2", 3, 0), _via(0, 0), _via(0, 1), _via(0, 2), _via(0, 3)])
    detail = str(_row(monkeypatch, tmp_path, generated, same_origin).detail)
    assert "Pad solo nel footprint della libreria: 5 in (0; 2), 5 in (0; 3)" in detail
    assert "Origine diversa" not in detail


def test_to_generated_frame_inverts_every_alignment():
    """@brief Positive: for every mirror and quarter turn, a generated point placed in the library
    frame (mirror, turn, shift) comes back where it was. Negative: a turned point read without
    undoing the turn is elsewhere."""
    point, offset = (1.25, -0.5), (0.3, 2.0)
    for mirrored, quarters in lc._ALIGNMENTS:
        placed = lc._place(*point, mirrored, quarters)
        in_reference = (placed[0] + offset[0], placed[1] + offset[1])
        assert lc.to_generated_frame(in_reference, mirrored, quarters, offset) == point
    turned = lc._place(*point, False, 1)
    assert lc.to_generated_frame((turned[0] + offset[0], turned[1] + offset[1]), False, 0, offset) != point


def test_positioned_labels_with_a_footprint_count():
    """@brief Positive: with the footprint's repeated numbers, a label whose number repeats there is
    positioned even when it occurs once in the list. Negative: a number unique in the footprint
    stays bare even when the list holds it twice (two labels of one number, e.g. «2→3», «2»)."""
    repeated = check._repeated_numbers([lc.PadRecord("5", "smd", "rect", 0, 0, 0, 1, 1, None, (0, 0),
                                                     frozenset(), None)] * 2)
    assert repeated == frozenset({"5"})
    labels = check._positioned_labels([("5", (1.0, 0.0), "5"), ("2", (3.0, 0.0), "2"), ("2", (4.0, 0.0), "2")],
                                      repeated)
    assert [str(label) for label in labels] == ["5 in (1; 0)", "2", "2"]


# ── RK3-F5 / RK3-F6: wording ───────────────────────────────────────────

def test_the_fabrication_line_says_may_change_and_names_kicad_menus(monkeypatch, tmp_path):
    """@brief Positive: a library-only mechanical property gives the line «possono cambiare il DRC
    di KiCad o i file di montaggio» and a remedy naming KiCad 10's own menu path «Proprietà
    piazzola › Proprietà fabbricazione». Negative: neither «che cambiano il DRC» nor the old
    «Proprietà del pad» path appears; an informational BGA difference keeps the other line."""
    generated = _footprint([_smd(n, x, 0) for n, x in (("1", 0), ("2", 3))])
    reference = lambda token: _footprint([_smd("1", 0, 0), _smd("2", 3, 0, more=f"(property {token})")])
    row = _row(monkeypatch, tmp_path, generated, reference("pad_prop_mechanical"))
    assert "che possono cambiare il DRC di KiCad o i file di montaggio" in str(row.detail)
    assert "che cambiano il DRC" not in str(row.detail)
    assert "«Proprietà piazzola › Proprietà fabbricazione»" in str(row.remedy)
    assert "Proprietà del pad" not in str(row.remedy)
    bga = _row(monkeypatch, tmp_path, generated, reference("pad_prop_bga"))
    assert "possono cambiare" not in str(bga.detail) and "non cambiano rame" in str(bga.detail)


# ── RK3-F7: property tokens as KiCad 10 loads them ─────────────────────

def _fabrication(more):
    """The fabrication tuple read from one pad carrying `more`."""
    (pad, _other) = lc.read_footprint_text(_footprint([_smd("1", 0, 0, more=more), _OTHER])).pads
    return pad.fabrication


def test_the_last_known_property_token_wins():
    """@brief Positive: two forms, or two tokens in one form, keep the LAST known token, as KiCad
    re-saves them; ``none`` clears. Negative: an unknown spelling after a known one does not
    replace it (KiCad drops it)."""
    assert _fabrication("(property pad_prop_bga) (property pad_prop_heatsink)") == ("pad_prop_heatsink",)
    assert _fabrication("(property pad_prop_heatsink) (property pad_prop_bga)") == ("pad_prop_bga",)
    assert _fabrication("(property pad_prop_bga pad_prop_heatsink)") == ("pad_prop_heatsink",)
    assert _fabrication("(property pad_prop_bga) (property none)") == ()
    assert _fabrication("(property pad_prop_castellated) (property PAD_PROP_BGA)") == ("pad_prop_castellated",)
    assert _fabrication("(property pad_prop_bga) (property pad_prop_none)") == ("pad_prop_bga",)


def test_a_token_kicad_drops_makes_no_warn(monkeypatch, tmp_path):
    """@brief Positive: library pads with ``PAD_PROP_MECHANICAL`` or ``Pad_Prop_Castellated`` --
    spellings KiCad drops -- against pads without a property keep the row OK with no fabrication
    line. Negative: the lowercase ``pad_prop_mechanical`` makes it a WARN, and a well-formed token
    KiCad 10 does not know (``pad_prop_future_kind``) is kept by the declared fail-safe."""
    generated = _footprint([_smd(n, x, 0) for n, x in (("1", 0), ("2", 3))])
    reference = lambda token: _footprint([_smd("1", 0, 0), _smd("2", 3, 0, more=f"(property {token})")])
    for dropped in ("PAD_PROP_MECHANICAL", "Pad_Prop_Castellated", "pad_prop_none", "mechanical"):
        row = _row(monkeypatch, tmp_path, generated, reference(dropped))
        assert row.status == "OK" and "fabbricazione" not in str(row.detail), dropped
    assert _row(monkeypatch, tmp_path, generated, reference("pad_prop_mechanical")).status == "WARN"
    assert _row(monkeypatch, tmp_path, generated, reference("pad_prop_future_kind")).status == "WARN"


# ── RK3-F8: an absent spoke angle is KiCad's default ───────────────────

def test_an_absent_spoke_angle_reads_as_the_default(monkeypatch, tmp_path):
    """@brief Positive: a circle pad without a spoke angle against the library's explicit 90 reads
    «thermal_bridge_angle 45 (predefinito) invece di 90» (KiCad's default for a circle), never «non
    impostato». Negative: two explicit angles read «30 invece di 90», no «predefinito»."""
    pad = lambda angle: _tht("1", 0, 0, more="" if angle is None else f"(thermal_bridge_angle {angle})")
    detail = str(_row(monkeypatch, tmp_path, _footprint([pad(None), _OTHER]), _footprint([pad(90), _OTHER])).detail)
    assert "thermal_bridge_angle 45 (predefinito) invece di 90" in detail
    assert "non impostato" not in detail
    detail = str(_row(monkeypatch, tmp_path, _footprint([pad(30), _OTHER]), _footprint([pad(90), _OTHER])).detail)
    assert "thermal_bridge_angle 30 invece di 90" in detail and "predefinito" not in detail


def test_an_absent_spoke_angle_on_a_rectangle_defaults_to_90():
    """@brief Positive: on a rectangle the default is 90, so «90 (predefinito)» against an explicit
    45. Negative: a circle's default is 45 (above), structurally another value for another shape."""
    rect = lambda angle: _smd("1", 0, 0, more="" if angle is None else f"(thermal_bridge_angle {angle})")
    (pad,) = lc.compare_footprints(_footprint([rect(None), _OTHER]), _footprint([rect(45), _OTHER])).differing_pads
    assert pad.settings == (("thermal_bridge_angle", "90", "45"),)
    assert isinstance(pad.settings[0][1], lc.DefaultValue) and not isinstance(pad.settings[0][2], lc.DefaultValue)
    assert str(check._setting_texts(pad.settings)[0]) == "thermal_bridge_angle 90 (predefinito) invece di 45"


# ── RK3-F9: the semicolon separator follows the language ───────────────

def _french_translator(key, default=None):
    """A stand-in catalog that writes only the French «; » (with a space before)."""
    return " ; " if key == "ui:; " else default


def test_the_semicolon_separator_is_french_in_french(monkeypatch):
    """@brief Positive: with a translator that writes French typography, ``_join('; ', …)`` gives
    « ; » and a check produced in Italian is recomposed with it after a language switch.
    Negative: without a translator (Italian) and with an English-like one it stays «; », and
    another separator (« , ») never goes through the catalog."""
    plain = check._join("; ", ["a", "b"])
    assert str(plain) == "a; b"
    produced = check.Check("WARN", check.tx("Titolo"), check._join("; ", [check.tx("uno"), check.tx("due")]))
    monkeypatch.setattr(messages, "_translator", _french_translator)
    assert str(check._join("; ", ["a", "b"])) == "a ; b"
    assert str(check._join(", ", ["a", "b"])) == "a, b"
    assert str(check.localized(produced).detail) == "uno ; due"
    monkeypatch.setattr(messages, "_translator", lambda key, default=None: "; " if key == "ui:; " else default)
    assert str(check.localized(produced).detail) == "uno; due"
