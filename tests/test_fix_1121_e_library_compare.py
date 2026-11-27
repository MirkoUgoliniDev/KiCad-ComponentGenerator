"""@brief Fixes of the 2026-11-21 review of the KiCad library comparison (K7-2, K7-3, K7-4, K7-6, K7-7).

@details Hand-made ``.kicad_mod`` texts and folders only (the GitHub runner
has no KiCad):

- K7-2: custom-pad primitives, chamfers, trapezoid deltas, pad settings
  (mask, paste, zone connection) and footprint-level settings and
  copper/mask/paste graphics are compared; a chamfered pad is not half-turn
  symmetric; an aspect that cannot be compared is named, never «OK».
- K7-3: a declared ``Library:Name`` resolves only with the exact case of the
  nickname's ``.pretty`` folder and of the footprint's file name.
- K7-4: the comparison row's numbers are pads of the generated footprint and
  the dialog labels them «pad».
- K7-6: ``KICAD<N>_*_DIR`` of a table not shipped with KiCad expands into
  the installation of major N only.
- K7-7: a correspondence with no turn, no mirror and no shift is not called
  «solo spostata» (only moved).
"""

from pathlib import Path

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc


def _footprint(pads, extra=""):
    """A footprint text with the given pad forms and extra top-level forms."""
    return ('(footprint "Test"\n\t(version 20260206)\n\t(generator "test")\n\t(layer "F.Cu")\n'
            + extra + "".join(f"\t{pad}\n" for pad in pads) + ")\n")


def _smd(number, x, y, *, shape="roundrect", size=(1.0, 0.6), rotation=None, more=""):
    """One SMD pad form with optional extra sub-forms."""
    angle = "" if rotation is None else f" {rotation}"
    return (f'(pad "{number}" smd {shape} (at {x} {y}{angle}) (size {size[0]} {size[1]}) '
            f'(layers "F.Cu" "F.Mask" "F.Paste") {more})')


#: Two rows of two pads, chiral numbering (a turn or mirror is detectable).
_PLACES = [("1", -2.0, -1.0), ("2", -2.0, 1.0), ("3", 2.0, 1.0), ("4", 2.0, -1.0)]


def _four(more=None, shape="roundrect", rotation=None):
    """The four-pad footprint, `more` {number: extra sub-forms} on chosen pads."""
    more = more or {}
    return _footprint([_smd(n, x, y, shape=shape, rotation=rotation, more=more.get(n, ""))
                       for n, x, y in _PLACES])


def _custom(number, x, y, primitives, rotation=None):
    """A custom SMD pad with a circular anchor and the given primitive forms."""
    angle = "" if rotation is None else f" {rotation}"
    return (f'(pad "{number}" smd custom (at {x} {y}{angle}) (size 0.5 0.5) (layers "F.Cu" "F.Mask") '
            f'(options (clearance outline) (anchor circle)) (primitives {primitives}))')


_POLY = '(gr_poly (pts (xy -1 -0.5) (xy 1 -0.5) (xy 1 0.5) (xy -0.2 0.5)) (width 0) (fill yes))'
#: The same polygon from another start vertex and in the opposite winding.
_POLY_RESPELLED = '(gr_poly (pts (xy 1 -0.5) (xy -1 -0.5) (xy -0.2 0.5) (xy 1 0.5)) (width 0) (fill yes))'
#: The same polygon with one vertex moved by 0.1 mm.
_POLY_MOVED = '(gr_poly (pts (xy -1 -0.5) (xy 1 -0.5) (xy 1 0.5) (xy -0.3 0.5)) (width 0) (fill yes))'


def _customs(primitives_of, mirror=False):
    """Four custom pads at `_PLACES` (X negated when `mirror`), primitives per number."""
    sign = -1 if mirror else 1
    return _footprint([_custom(n, sign * x, y, primitives_of(n)) for n, x, y in _PLACES])


# ── K7-2: custom primitives ─────────────────────────────────────────────

def test_custom_pad_primitives_are_compared_by_geometry():
    """@brief Positive: the same polygon spelled from another vertex in the other winding is the same
    copper. Negative: one vertex moved by 0.1 mm, or the primitive removed, is a «primitives»
    difference and the comparison is not identical (before: identical, primitives never read)."""
    reference = _customs(lambda n: _POLY)
    assert lc.compare_footprints(_customs(lambda n: _POLY_RESPELLED), reference).identical
    moved = lc.compare_footprints(_customs(lambda n: _POLY_MOVED if n == "3" else _POLY), reference)
    assert not moved.identical
    assert [(pad.number, pad.differences) for pad in moved.differing_pads] == [("3", ("primitives",))]
    removed = lc.compare_footprints(_customs(lambda n: "" if n == "2" else _POLY), reference)
    assert [pad.number for pad in removed.differing_pads] == ["2"]
    assert removed.differing_pads[0].primitives == (0, 1)


def test_mirrored_custom_primitives_follow_the_mirror():
    """@brief Positive: a mirrored copy whose primitives are mirrored too reports the mirror and no
    primitive difference (the pad-frame X is negated with the footprint). Negative: a mirrored
    footprint whose primitives were NOT mirrored has a primitive difference on the asymmetric
    polygon."""
    reference = _customs(lambda n: _POLY)
    mirrored_poly = '(gr_poly (pts (xy 1 -0.5) (xy -1 -0.5) (xy -1 0.5) (xy 0.2 0.5)) (width 0) (fill yes))'
    good = lc.compare_footprints(_customs(lambda n: mirrored_poly, mirror=True), reference)
    assert good.mirrored and not good.differing_pads
    bad = lc.compare_footprints(_customs(lambda n: _POLY, mirror=True), reference)
    assert bad.mirrored and all("primitives" in pad.differences for pad in bad.differing_pads)
    assert len(bad.differing_pads) == 4


# ── K7-2: chamfers and half-turn symmetry ───────────────────────────────

_CHAMFER = "(roundrect_rratio 0) (chamfer_ratio 0.2) (chamfer top_left)"


def test_a_chamfer_is_compared():
    """@brief Positive: the same chamfer on both sides is identical. Negative: a chamfered pad
    against a plain one, or another corner, or another ratio, is a «chamfer» difference."""
    reference = _four({"1": _CHAMFER})
    assert lc.compare_footprints(_four({"1": _CHAMFER}), reference).identical
    for generated in (_four({"1": "(roundrect_rratio 0)"}),
                      _four({"1": "(roundrect_rratio 0) (chamfer_ratio 0.2) (chamfer top_right)"}),
                      _four({"1": "(roundrect_rratio 0) (chamfer_ratio 0.3) (chamfer top_left)"})):
        result = lc.compare_footprints(generated, reference)
        assert [(pad.number, pad.differences) for pad in result.differing_pads] == [("1", ("chamfer",))]


def test_a_ratio_without_corners_or_a_zero_ratio_is_no_chamfer():
    """@brief Positive: «chamfer_ratio 0.2» without corners, and corners with ratio 0, cut nothing
    and equal a plain pad. Negative twin: corners with a positive ratio do differ (above)."""
    plain = _four({"1": "(roundrect_rratio 0)"})
    assert lc.compare_footprints(_four({"1": "(roundrect_rratio 0) (chamfer_ratio 0.2)"}), plain).identical
    assert lc.compare_footprints(_four({"1": "(roundrect_rratio 0) (chamfer_ratio 0) (chamfer top_left)"}),
                                 plain).identical


def test_a_chamfered_pad_is_not_half_turn_symmetric():
    """@brief Positive: a plain roundrect at 180 degrees equals one at 0 (half-turn symmetric).
    Negative: a chamfered one at 180 degrees moved its cut corner: a «chamfer» difference.

    CONTRACT CHANGED 2026-11-21 (review E-R8): chamfered pads are brought to a rotation in
    [0, 90) with their corners moved, so the turned pad reads as its cut corner on ANOTHER
    corner («chamfer») instead of a «rotation» difference; the verdict (not identical) is the
    same. The equivalent spelling (180 degrees with the opposite corner) is identical, see
    tests/test_fix_1121_h4_library_compare.py."""
    plain = lc.compare_footprints(_four(rotation=180), _four(rotation=0))
    assert plain.identical
    chamfered = lc.compare_footprints(
        _footprint([_smd(n, x, y, rotation=180, more=_CHAMFER) for n, x, y in _PLACES]),
        _footprint([_smd(n, x, y, rotation=0, more=_CHAMFER) for n, x, y in _PLACES]))
    assert not chamfered.identical
    assert all("chamfer" in pad.differences for pad in chamfered.differing_pads)


def test_mirrored_chamfer_corners_swap_left_and_right():
    """@brief Positive: a mirrored copy with «top_right» against «top_left» has no chamfer
    difference (the mirror swaps left and right). Negative: a mirrored copy keeping «top_left»
    does."""
    reference = _four({n: _CHAMFER for n, _x, _y in _PLACES})

    def mirrored(corner):
        """The footprint mirrored (X negated) with `corner` chamfered on every pad."""
        more = f"(roundrect_rratio 0) (chamfer_ratio 0.2) (chamfer {corner})"
        return _footprint([_smd(n, -x, y, more=more) for n, x, y in _PLACES])
    good = lc.compare_footprints(mirrored("top_right"), reference)
    assert good.mirrored and not any("chamfer" in pad.differences for pad in good.pads)
    bad = lc.compare_footprints(mirrored("top_left"), reference)
    assert bad.mirrored and all("chamfer" in pad.differences for pad in bad.pads)


# ── K7-2: trapezoid, pad settings, footprint level ──────────────────────

def test_a_trapezoid_delta_is_compared():
    """@brief Positive: the same «rect_delta» is identical. Negative: a zeroed delta (a plain
    rectangle for KiCad) is a «rect_delta» difference."""
    def trapezoids(delta):
        """Four trapezoid pads with the given delta."""
        return _footprint([_smd(n, x, y, shape="trapezoid", more=f"(rect_delta {delta})")
                           for n, x, y in _PLACES])
    assert lc.compare_footprints(trapezoids("0.2 0"), trapezoids("0.2 0")).identical
    result = lc.compare_footprints(trapezoids("0 0"), trapezoids("0.2 0"))
    assert {pad.differences for pad in result.differing_pads} == {("rect_delta",)}
    assert result.differing_pads[0].rect_delta == ((0.0, 0.0), (0.2, 0.0))


def test_pad_mask_paste_and_zone_settings_are_compared():
    """@brief Negative: a pad's solder mask margin, paste margin or zone connection that differs is
    a «settings» difference naming it. Positive: KiCad's written default «(remove_unused_layers no)»
    equals a pad without the form, and the same setting on both sides is identical."""
    for setting in ("(solder_mask_margin 0.05)", "(solder_paste_margin -0.03)", "(zone_connect 2)"):
        result = lc.compare_footprints(_four(), _four({"2": setting}))
        (pad,) = result.differing_pads
        assert pad.number == "2" and pad.differences == ("settings",)
        name = setting[1:].split()[0]
        assert pad.settings[0][0] == name and pad.settings[0][1] is None
        assert lc.compare_footprints(_four({"2": setting}), _four({"2": setting})).identical
    assert lc.compare_footprints(_four(), _four({"2": "(remove_unused_layers no)"})).identical
    assert not lc.compare_footprints(_four(), _four({"2": "(remove_unused_layers yes)"})).identical


def test_footprint_level_settings_and_copper_graphics_are_compared():
    """@brief Negative: a footprint-level paste margin, or a copper graphic only the library draws,
    is a footprint difference. Positive: the same forms on both sides are identical."""
    pads = [_smd(n, x, y) for n, x, y in _PLACES]
    margin = "\t(solder_paste_margin -0.05)\n"
    copper = ('\t(fp_poly (pts (xy -0.5 -0.5) (xy 0.5 -0.5) (xy 0.5 0.5)) (stroke (width 0) (type solid)) '
              '(fill yes) (layer "F.Cu") (uuid "00000000-0000-0000-0000-000000000001"))\n')
    same_copper = copper.replace("0001", "0002")  # another uuid only: the same copper
    assert lc.compare_footprints(_footprint(pads, margin + copper), _footprint(pads, margin + same_copper)).identical
    result = lc.compare_footprints(_footprint(pads), _footprint(pads, margin + copper))
    assert not result.identical
    assert ("solder_paste_margin", None, "-0.05") in result.footprint_differences
    assert ("F.Cu", "0", "1") in result.footprint_differences


def test_graphics_under_a_turn_are_named_as_not_compared():
    """@brief Negative: a copper item whose geometry cannot be read (a text) cannot be compared when
    the footprint must be turned: it is listed in `uncompared` and the row names it. Positive twin:
    without a turn it is compared by text and nothing is left uncompared.

    CONTRACT CHANGED 2026-11-21 (review E-R5): a READABLE graphic (a line) is now compared by
    geometry under the turn -- turned with the pads it matches, left unturned it is one item
    without a partner on each side -- so only unreadable items stay uncompared."""
    text = '\t(fp_text user "X" (at 0 0) (layer "F.Cu") (effects (font (size 1 1) (thickness 0.15))))\n'
    turned = _footprint([_smd(n, y, -x, rotation=90) for n, x, y in _PLACES], text)
    result = lc.compare_footprints(turned, _footprint([_smd(n, x, y) for n, x, y in _PLACES], text))
    assert result.rotation_deg != 0 and result.uncompared == ("F.Cu",)
    plain = lc.compare_footprints(_footprint([_smd(n, x, y) for n, x, y in _PLACES], text),
                                  _footprint([_smd(n, x, y) for n, x, y in _PLACES], text))
    assert plain.identical and plain.uncompared == ()
    lines = check._footprint_level_lines(result.footprint_differences, result.uncompared)
    assert any("Non confrontati" in line and "F.Cu" in line for line in lines)
    line = '\t(fp_line (start 0 0) (end 1 0) (stroke (width 0.2) (type solid)) (layer "F.Cu"))\n'
    line_turned = '\t(fp_line (start 0 0) (end 0 -1) (stroke (width 0.2) (type solid)) (layer "F.Cu"))\n'
    reference = _footprint([_smd(n, x, y) for n, x, y in _PLACES], line)
    good = lc.compare_footprints(_footprint([_smd(n, y, -x, rotation=90) for n, x, y in _PLACES], line_turned),
                                 reference)
    assert good.rotation_deg != 0 and good.footprint_differences == () and good.uncompared == ()
    bad = lc.compare_footprints(_footprint([_smd(n, y, -x, rotation=90) for n, x, y in _PLACES], line),
                                reference)
    assert bad.footprint_differences == (("F.Cu", "1", "1"),)


def _declared(monkeypatch, tmp_path, text):
    """Declare a reference whose resolution gives a file holding `text`."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))


def test_the_row_is_never_ok_when_the_copper_differs(monkeypatch, tmp_path):
    """@brief Negative: a library pad with a chamfer, a mask margin or custom primitives makes the
    row a WARN naming the aspect (before: «Uguale ... alla risoluzione dei file KiCad»). Positive:
    the same text is still OK."""
    _declared(monkeypatch, tmp_path, _four({"1": _CHAMFER, "2": "(solder_mask_margin 0.05)"}))
    (row,) = check.library_comparison_checks(_four(), "Lib:Ref")
    assert row.status == "WARN"
    assert "smussi — invece di 0.2 top_left" in row.detail
    assert "solder_mask_margin non impostato invece di 0.05" in row.detail
    assert set(row.pins) == {"1", "2"}
    (same,) = check.library_comparison_checks(_four({"1": _CHAMFER, "2": "(solder_mask_margin 0.05)"}),
                                              "Lib:Ref")
    assert same.status == "OK"
    _declared(monkeypatch, tmp_path, _customs(lambda n: _POLY))
    (custom,) = check.library_comparison_checks(_customs(lambda n: _POLY_MOVED), "Lib:Ref")
    assert custom.status == "WARN" and "forma personalizzata diversa (1 primitive" in custom.detail


# ── K7-4: pad numbers ───────────────────────────────────────────────────

def test_row_pins_are_pads_of_the_generated_footprint(monkeypatch, tmp_path):
    """@brief Positive: a pad only the generated footprint has is in `pins`. Negative: a pad only the
    library has is no pad of the component: named in the detail, absent from `pins`."""
    _declared(monkeypatch, tmp_path, _footprint([_smd(n, x, y) for n, x, y in _PLACES]
                                                + [_smd("9", 0.0, 3.0)]))
    # Six generated pads against five: no one-to-one pairing by position, so the row
    # stays the by-number report.
    generated = _footprint([_smd(n, x, y) for n, x, y in _PLACES]
                           + [_smd("7", 0.0, -3.0), _smd("8", 4.0, -3.0)])
    (row,) = check.library_comparison_checks(generated, "Lib:Ref")
    assert row.status == "WARN" and "7" in row.pins and "9" not in row.pins
    assert "Pad solo nel footprint della libreria: 9" in row.detail


def test_the_dialog_labels_the_comparison_numbers_as_pads(qapp, monkeypatch):
    """@brief Positive: the «library_compare» row reads «(pad …)». Negative twin: a pin-numbered row
    still reads «(pin …)»."""
    from kicadgen.gui import component_check_dialog as ccd
    from tests.test_component_check_document import _dialog, _release_dialogs  # noqa: F401
    compare = check.Check('WARN', 'Confronto con la libreria KiCad', 'Pad 1: smussi.', 'final', 3,
                          'Confronta le differenze con il disegno quotato.', None, 'library_compare', ('1', '2'))
    pin_row = check.Check('WARN', 'Pinout del documento', 'Etichette su altri contatti.', 'final', 2,
                          'Rivedi i nomi dei pin.', None, 'document_label_placement', ('3', '4'))
    assert 'library_compare' in ccd.PAD_NUMBER_CODES
    dialog = _dialog(qapp, monkeypatch, [compare, pin_row])
    texts = {item.results[0].code: item.text for item in dialog.items}
    assert texts['library_compare'].endswith('(pad 1–2)')
    assert texts['document_label_placement'].endswith('(pin 3–4)')
    dialog.close()


# ── K7-3: exact case ────────────────────────────────────────────────────

def _library(folder, nickname, *names):
    """A ``<nickname>.pretty`` folder under `folder` holding minimal footprints `names`."""
    pretty = Path(folder) / f"{nickname}.pretty"
    pretty.mkdir(parents=True, exist_ok=True)
    for name in names or ("Part",):
        (pretty / f"{name}.kicad_mod").write_text(_four(), encoding="utf-8")
    return pretty


def _table(path, rows):
    """A hand-written fp-lib-table at `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"(fp_lib_table\n\t(version 7)\n{rows})\n", encoding="utf-8")
    return path


def test_the_official_layout_needs_the_exact_case(tmp_path):
    """@brief Positive: «Package_SO:SOIC-8» resolves in ``<root>/Package_SO.pretty``. Negative: a
    nickname or a name spelled in another case resolves nothing, also on a case-insensitive file
    system (KiCad's nicknames and footprint names are case-sensitive)."""
    pretty = _library(tmp_path / "footprints", "Package_SO", "SOIC-8")
    options = dict(global_table=tmp_path / "missing" / "fp-lib-table",
                   footprint_root=tmp_path / "footprints", environ={}, installations={})
    assert lc.reference_footprint_path("Package_SO", "SOIC-8", **options) == pretty / "SOIC-8.kicad_mod"
    assert lc.reference_footprint_path("package_so", "SOIC-8", **options) is None
    assert lc.reference_footprint_path("Package_SO", "soic-8", **options) is None


def test_a_table_row_needs_the_exact_footprint_name(tmp_path):
    """@brief Positive: a table row's library gives the footprint spelled exactly. Negative: the same
    name in another case is not that footprint."""
    mine = _library(tmp_path / "mine", "Lib", "Part_A")
    glob = _table(tmp_path / "settings" / "fp-lib-table",
                  f'\t(lib (name "Lib")(type "KiCad")(uri "{mine.as_posix()}"))\n')
    options = dict(global_table=glob, footprint_root=tmp_path / "none", environ={}, installations={})
    assert lc.reference_footprint_path("Lib", "Part_A", **options) == mine / "Part_A.kicad_mod"
    assert lc.reference_footprint_path("Lib", "part_a", **options) is None
    assert lc.reference_footprint_path("lib", "Part_A", **options) is None


# ── K7-6: installation variables by major ───────────────────────────────

def test_install_variables_expand_into_the_installation_of_their_major(tmp_path):
    """@brief Positive: in a user table, ``${KICAD10_FOOTPRINT_DIR}`` expands into the KiCad 10
    installation and ``${KICAD9_FOOTPRINT_DIR}`` into the KiCad 9 one. Negative: with only KiCad 9
    installed, the KiCad 10 variable stays unresolved (named), never the KiCad 9 folder."""
    share9 = tmp_path / "KiCad" / "9.0" / "share" / "kicad"
    share10 = tmp_path / "KiCad" / "10.0" / "share" / "kicad"
    lib9 = _library(share9 / "footprints", "Package_SO")
    lib10 = _library(share10 / "footprints", "Package_SO")
    glob = _table(tmp_path / "settings" / "10.0" / "fp-lib-table",
                  '\t(lib (name "Package_SO")(type "KiCad")(uri "${KICAD10_FOOTPRINT_DIR}/Package_SO.pretty"))\n'
                  '\t(lib (name "Old_SO")(type "KiCad")(uri "${KICAD9_FOOTPRINT_DIR}/Package_SO.pretty"))\n')
    both = dict(global_table=glob, footprint_root=tmp_path / "none", environ={},
                installations={9: share9, 10: share10})
    assert lc.reference_footprint_path("Package_SO", "Part", **both) == lib10 / "Part.kicad_mod"
    assert lc.reference_footprint_path("Old_SO", "Part", **both) == lib9 / "Part.kicad_mod"
    only9 = dict(both, installations={9: share9})
    missing = lc.resolve_reference_footprint("Package_SO", "Part", **only9)
    assert missing.path is None and missing.unresolved == ("KICAD10_FOOTPRINT_DIR",)
    assert lc.reference_footprint_path("Old_SO", "Part", **only9) == lib9 / "Part.kicad_mod"


def test_installed_kicad_shares_keys_each_installation_by_its_major(tmp_path, monkeypatch):
    """@brief Positive: KiCad 9.0 and 10.0 folders under a program root are keyed 9 and 10, the newest
    of a major first. Negative: a folder without a numeric version is left out."""
    from kicadgen.cad3d import kicad_models
    base = tmp_path / "Programs" / "KiCad"
    for version in ("9.0", "10.0", "10.0.1", "nightly"):
        (base / version / "share" / "kicad").mkdir(parents=True)
    monkeypatch.setattr(kicad_models, "_install_bases", lambda: [base])
    monkeypatch.setattr(kicad_models, "_registered_model_roots", lambda: [])
    shares = lc.installed_kicad_shares()
    assert shares == {9: base / "9.0" / "share" / "kicad", 10: base / "10.0.1" / "share" / "kicad"}


# ── K7-7: neutral wording without a shift ───────────────────────────────

def test_a_correspondence_without_turn_mirror_or_shift_is_not_called_moved():
    """@brief Positive: two pads renumbered in place on a symmetric layout list the plain
    correspondence as «né ruotata né specchiata». Negative: the same renumbering shifted by 1 mm
    is «solo spostata»."""
    reference = lc.read_footprint_text(_footprint([_smd(n, x, y) for n, x, y in _PLACES]))
    swapped = {"1": "2", "2": "1"}

    def renumbered(dx):
        """Pads 1 and 2 swapped, every pad shifted by `dx` mm on X."""
        return lc.read_footprint_text(_footprint([_smd(swapped.get(n, n), x + dx, y) for n, x, y in _PLACES]))
    lines, _pins = check._renumbered_comparison_lines(renumbered(0.0), reference, "Lib:Ref", 1e-6)
    text = "\n".join(lines)
    assert "né ruotata né specchiata:" in text and "solo spostata" not in text
    lines, _pins = check._renumbered_comparison_lines(renumbered(1.0), reference, "Lib:Ref", 1e-6)
    text = "\n".join(lines)
    assert "solo spostata:" in text and "né ruotata né specchiata" not in text
