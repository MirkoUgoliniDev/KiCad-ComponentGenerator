"""@brief Fixes of the re-review of the KiCad library comparison (2026-11-21, findings E-R1..E-R11, R7-G1).

@details Hand-made ``.kicad_mod`` texts only (the GitHub runner has no
KiCad). The round-trip fixture `_ROUND_TRIP_ORIGINAL` was re-saved with
kicad-cli 10.0 ``fp upgrade --force`` on 2026-11-21 and the re-save is kept
as text (`_ROUND_TRIP_RESAVED`, identifiers and empty properties dropped);
a live re-save with kicad-cli runs only where KiCad is installed.

- E-R1: fabrication properties apart from the copper; identical
  differences grouped; pad lines capped.
- E-R2: zones by layer set, rules, settings and outline.
- E-R3: KiCad-equivalent spellings are the same pad or footprint.
- E-R4: ``Edge.Cuts`` compared by geometry.
- E-R5: copper graphics by geometry; counts after their noun.
- E-R6: the uncompared line never claims the footprints coincide.
- E-R7: lengths with KiROUND to 1 nm, pure numbers at ten digits.
- E-R8: chamfered pads normalised under quarter and half turns.
- E-R9: pad-frame settings named as uncompared under a mirror.
- E-R10: jumper groups compared.
- E-R11: an installation without a readable version named in the row.
- R7-G1: a circle with a slot repeats only every half turn.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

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


def _tht(number, x, y, *, shape="circle", size=(3, 3), drill="1", rotation=None, more=""):
    """One plated through-hole pad form."""
    angle = "" if rotation is None else f" {rotation}"
    return (f'(pad "{number}" thru_hole {shape} (at {x} {y}{angle}) (size {size[0]} {size[1]}) '
            f'(drill {drill}) (layers "*.Cu" "*.Mask") {more})')


#: Two rows of two pads, chiral numbering (a turn or mirror is detectable).
_PLACES = [("1", -2.0, -1.0), ("2", -2.0, 1.0), ("3", 2.0, 1.0), ("4", 2.0, -1.0)]


def _four(more=None, extra="", **options):
    """The four-pad footprint, `more` {number: extra sub-forms} on chosen pads."""
    more = more or {}
    return _footprint([_smd(n, x, y, more=more.get(n, ""), **options) for n, x, y in _PLACES], extra)


def _grid(count, more_of=lambda index: "", size_of=lambda index: (0.5, 0.5), dx_of=lambda index: 0.0):
    """`count` round SMD pads on a 1 mm grid of 10 columns, per-pad extras, sizes and X shifts."""
    return _footprint([_smd(str(index + 1), (index % 10) + dx_of(index), index // 10, shape="circle",
                            size=size_of(index), more=more_of(index)) for index in range(count)])


def _declared(monkeypatch, tmp_path, text):
    """Declare a reference whose resolution gives a file holding `text`."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))


# ── E-R1: fabrication properties, grouping, cap ─────────────────────────

def test_a_fabrication_property_never_makes_the_copper_differ(monkeypatch, tmp_path):
    """@brief Positive: library balls with «(property pad_prop_bga)» against generated balls without
    it are the same copper (identical, row OK) and ONE fabrication line names them. Negative: the
    same pads with another copper size are a WARN, the fabrication line apart from the size line.

    CONTRACT CHANGED (review of 2026-11-21, LIB4-F1): the fabrication line names the property by
    its label «BGA» (`component_check._fabrication_property_label`), no longer by the KiCad token
    ``pad_prop_bga``."""
    bga = "(property pad_prop_bga)"
    reference = _grid(30, more_of=lambda index: bga)
    result = lc.compare_footprints(_grid(30), reference)
    assert result.identical and len(result.fabrication_pads) == 30
    assert result.fabrication_pads[0].fabrication == ((), ("pad_prop_bga",))
    _declared(monkeypatch, tmp_path, reference)
    (row,) = check.library_comparison_checks(_grid(30), "Lib:Ref")
    assert row.status == "OK"
    lines = str(row.detail).split("\n")
    # CONTRACT CHANGED (review of 2026-11-21, LIB4-F1): the property is named by its label «BGA»,
    # no longer by its KiCad token.
    assert len(lines) == 2 and "invece di BGA" in lines[1] and "non cambiano rame" in lines[1]
    (bigger,) = check.library_comparison_checks(_grid(30, size_of=lambda index: (0.6, 0.6)), "Lib:Ref")
    assert bigger.status == "WARN"
    size_lines = [line for line in str(bigger.detail).split("\n") if "dimensioni" in line]
    assert len(size_lines) == 1 and "BGA" not in size_lines[0]
    assert any("invece di BGA" in line for line in str(bigger.detail).split("\n"))
    # The same property on both sides is no fabrication difference.
    assert not lc.compare_footprints(reference, reference).fabrication_pads


def test_pads_with_the_same_differences_share_one_line(monkeypatch, tmp_path):
    """@brief Positive: 30 pads with the SAME mask margin difference are one line «30 pad (…)», the
    list shortened. Negative: a pad with another difference keeps a line of its own."""
    margin = "(solder_mask_margin 0.05)"
    _declared(monkeypatch, tmp_path, _grid(30, more_of=lambda index: margin))
    generated = _grid(30, size_of=lambda index: (0.6, 0.6) if index == 4 else (0.5, 0.5))
    (row,) = check.library_comparison_checks(generated, "Lib:Ref")
    lines = str(row.detail).split("\n")[1:]
    grouped = [line for line in lines if line.startswith("29 pad (")]
    assert len(grouped) == 1 and "solder_mask_margin non impostato invece di 0.05" in grouped[0]
    assert "e altri 13" in grouped[0]
    alone = [line for line in lines if line.startswith("Pad 5:")]
    assert len(alone) == 1 and "dimensioni" in alone[0]
    assert len(row.pins) == 30


def test_pad_lines_are_capped():
    """@brief Negative: 40 pads each moved by a different amount are 40 different groups: at most
    `PAD_LINES_SHOWN` lines, then ONE line naming the other pads. Positive: fewer groups than the
    cap are all spelled out.

    CONTRACT CHANGED 2026-11-21 (review L4-7): the items carry the difference names
    (`PadDelta.differences`) and the closing line names the kinds left out («(centro)»)."""
    reference = lc.read_footprint_text(_grid(40))
    moved = lc.read_footprint_text(_grid(40, dx_of=lambda index: 0.01 * (index + 1) * (-1) ** index))
    result = lc.compare_footprints(moved, reference)
    items = [(check._compared_pad_label(pad.number), f"Pad {pad.number}", check._pad_difference_texts(pad),
              pad.differences) for pad in result.differing_pads]
    lines = check._grouped_pad_lines(items)
    assert len(lines) == check.PAD_LINES_SHOWN + 1
    assert lines[-1].startswith(f"Altri {len(items) - check.PAD_LINES_SHOWN} pad con altre differenze (centro): ")
    assert len(check._grouped_pad_lines(items[:5])) == 5


# ── E-R2: zones ─────────────────────────────────────────────────────────

_ZONE_OLD = ('\t(zone (net 0) (net_name "") (layers "F.Cu") (hatch edge 0.5) (connect_pads (clearance 0)) '
             '(min_thickness 0.25) (filled_areas_thickness no) (keepout (tracks not_allowed) (vias not_allowed) '
             '(copperpour not_allowed)) (fill (thermal_gap 0.5) (thermal_bridge_width 0.5)) '
             '(polygon (pts (xy -1 2) (xy 1 2) (xy 1 3) (xy -1 3))))\n')
#: The same zone as KiCad 10 writes it (measured spellings), from another vertex in the other winding.
_ZONE_NEW = ('\t(zone (layer "F.Cu") (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25) '
             '(keepout (tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour not_allowed) '
             '(footprints allowed)) (placement (enabled no) (sheetname "")) (fill (thermal_gap 0.5) '
             '(thermal_bridge_width 0.5) (island_removal_mode 0)) (polygon (pts (xy 1 3) (xy 1 2) (xy -1 2) '
             '(xy -1 3))))\n')


def test_zones_are_compared_on_their_meaning_not_their_spelling():
    """@brief Positive: a KiCad 5-style keepout and its KiCad 10 spelling, outline from another vertex
    in the other winding, are the same zone. Negative: another forbidden rule, another layer or a
    moved outline is a zone difference naming that aspect."""
    reference = _four(extra=_ZONE_OLD)
    assert lc.compare_footprints(_four(extra=_ZONE_NEW), reference).identical
    cases = {"keepout": _ZONE_NEW.replace("(pads allowed)", "(pads not_allowed)"),
             "layers": _ZONE_NEW.replace('(layer "F.Cu")', '(layers "F.Cu" "B.Cu")'),
             "outline": _ZONE_NEW.replace("(xy 1 3) (xy 1 2)", "(xy 1.5 3) (xy 1 2)")}
    for aspect, zone in cases.items():
        result = lc.compare_footprints(_four(extra=zone), reference)
        assert result.footprint_differences == (("zone", "1", "1"),) and result.zone_aspects == (aspect,)
        lines = check._footprint_level_lines(result.footprint_differences, result.uncompared, result.zone_aspects)
        assert any("differiscono in:" in line for line in lines)


def test_a_zone_follows_the_alignment_of_the_pads():
    """@brief Positive: a footprint turned by a quarter with its zone turned too has no zone
    difference. Negative: the same turn with the zone left unturned has one."""
    turned_zone = _ZONE_NEW.replace("(xy 1 3) (xy 1 2) (xy -1 2) (xy -1 3)", "(xy 3 -1) (xy 2 -1) (xy 2 1) (xy 3 1)")
    turned = _footprint([_smd(n, y, -x, rotation=90) for n, x, y in _PLACES], turned_zone)
    result = lc.compare_footprints(turned, _four(extra=_ZONE_OLD))
    assert result.rotation_deg != 0 and result.footprint_differences == () and result.uncompared == ()
    unturned = _footprint([_smd(n, y, -x, rotation=90) for n, x, y in _PLACES], _ZONE_NEW)
    assert lc.compare_footprints(unturned, _four(extra=_ZONE_OLD)).footprint_differences == (("zone", "1", "1"),)


# ── E-R3: KiCad-equivalent spellings, round trip ────────────────────────

_ROUND_TRIP_ORIGINAL = """(footprint "RT" (version 20241229) (generator "pcbnew") (layer "F.Cu")
 (zone_connect -1) (solder_paste_ratio -0.05) (attr smd)
 (pad "1" smd rect (at 0 0) (size 1 2) (layers "F.Cu" "F.Mask" "F.Paste") (zone_connect -1) (thermal_bridge_angle 90))
 (pad "2" thru_hole circle (at 3 0) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask") (thermal_bridge_angle 45))
 (pad "3" thru_hole circle (at 6 0 90) (size 2 2) (drill oval 0.6 1.2) (layers "*.Cu" "*.Mask") (thermal_bridge_angle 45))
 (pad "4" smd rect (at 9 0) (size 1 2) (layers "F.Cu" "F.Mask" "F.Paste") (chamfer top_left))
 (pad "5" smd circle (at 12 0) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste") (chamfer_ratio 0.3) (chamfer bottom_right))
 (pad "6" smd custom (at 15 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask" "F.Paste") (thermal_bridge_angle 45)
  (options (clearance outline) (anchor circle)) (primitives (gr_circle (center 0 0) (end 0.5 0) (width 0) (fill yes))))
 (pad "7" smd rect (at 18 0) (size 1 2) (layers "F.Cu" "F.Mask" "F.Paste") (solder_mask_margin 0.0000005)
  (solder_paste_margin_ratio -0.123456789012))
 (pad "8" smd circle (at 21 0) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste") (die_length 0) (die_delay 0) (property pad_prop_bga))
 (pad "9" smd trapezoid (at 24 0) (size 1 2) (rect_delta 0.2 0) (layers "F.Cu" "F.Mask" "F.Paste") (thermal_bridge_angle 90))
 (zone (net 0) (net_name "") (layers "*.Cu") (hatch edge 0.5) (priority 0) (connect_pads (clearance 0)) (min_thickness 0.25)
  (filled_areas_thickness no) (keepout (tracks not_allowed) (vias not_allowed) (copperpour not_allowed))
  (fill (thermal_gap 0.5) (thermal_bridge_width 0.5)) (polygon (pts (xy 0 5) (xy 2 5) (xy 2 7) (xy 0 7))))
 (fp_poly (pts (xy 0 3) (xy 1 3) (xy 1 4)) (stroke (width 0) (type solid)) (fill solid) (layer "F.Cu"))
 (fp_rect (start 0 -3) (end 3 -1) (stroke (width 0.1) (type default)) (fill none) (layer "Edge.Cuts"))
 (fp_text user "X" (at 0 0) (layer "F.Cu") (effects (font (size 1 1) (thickness 0.15))))
 (fp_line (start -1 -4) (end 25 -4) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))
)
"""

#: `_ROUND_TRIP_ORIGINAL` as kicad-cli 10.0 ``fp upgrade --force`` re-saved it (2026-11-21),
#: uuids and the four empty Reference/Value/Datasheet/Description properties dropped.
_ROUND_TRIP_RESAVED = """(footprint "RT" (version 20260206) (generator "pcbnew") (generator_version "10.0") (layer "F.Cu")
 (solder_paste_margin_ratio -0.05) (attr smd) (duplicate_pad_numbers_are_jumpers no)
 (fp_poly (pts (xy 0 3) (xy 1 3) (xy 1 4)) (stroke (width 0) (type solid)) (fill yes) (layer "F.Cu"))
 (fp_rect (start 0 -3) (end 3 -1) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts"))
 (fp_line (start -1 -4) (end 25 -4) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))
 (fp_text user "X" (at 0 0 0) (layer "F.Cu") (effects (font (size 1 1) (thickness 0.15))))
 (pad "1" smd rect (at 0 0) (size 1 2) (layers "F.Cu" "F.Mask" "F.Paste"))
 (pad "2" thru_hole circle (at 3 0) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask") (remove_unused_layers no))
 (pad "3" thru_hole circle (at 6 0 90) (size 2 2) (drill oval 0.6 1.2) (layers "*.Cu" "*.Mask") (remove_unused_layers no))
 (pad "4" smd roundrect (at 9 0) (size 1 2) (layers "F.Cu" "F.Mask" "F.Paste") (roundrect_rratio 0.25) (chamfer_ratio 0.2)
  (chamfer top_left))
 (pad "5" smd roundrect (at 12 0) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste") (roundrect_rratio 0.25) (chamfer_ratio 0.3)
  (chamfer bottom_right))
 (pad "6" smd custom (at 15 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask" "F.Paste") (options (clearance outline) (anchor circle))
  (primitives (gr_circle (center 0 0) (end 0.5 0) (width 0) (fill yes))))
 (pad "7" smd rect (at 18 0) (size 1 2) (layers "F.Cu" "F.Mask" "F.Paste") (solder_mask_margin 0.000001)
  (solder_paste_margin_ratio -0.123456789))
 (pad "8" smd circle (at 21 0) (size 1 1) (property pad_prop_bga) (layers "F.Cu" "F.Mask" "F.Paste"))
 (pad "9" smd trapezoid (at 24 0) (size 1 2) (rect_delta 0.2 0) (layers "F.Cu" "F.Mask" "F.Paste"))
 (zone (layers "F.Cu" "B.Cu" "In1.Cu" "In2.Cu" "In3.Cu" "In4.Cu" "In5.Cu" "In6.Cu" "In7.Cu" "In8.Cu" "In9.Cu" "In10.Cu"
   "In11.Cu" "In12.Cu" "In13.Cu" "In14.Cu" "In15.Cu" "In16.Cu" "In17.Cu" "In18.Cu" "In19.Cu" "In20.Cu" "In21.Cu"
   "In22.Cu" "In23.Cu" "In24.Cu" "In25.Cu" "In26.Cu" "In27.Cu" "In28.Cu" "In29.Cu" "In30.Cu")
  (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25)
  (keepout (tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour not_allowed) (footprints allowed))
  (placement (enabled no) (sheetname "")) (fill (thermal_gap 0.5) (thermal_bridge_width 0.5) (island_removal_mode 0))
  (polygon (pts (xy 0 5) (xy 2 5) (xy 2 7) (xy 0 7))))
 (embedded_fonts no)
)
"""


def test_a_kicad_resave_is_the_same_footprint():
    """@brief Positive: the hand-made fixture and KiCad 10's re-save of it -- legacy paste ratio,
    inherited zone connection, default spoke angles per shape, zero die length and delay, chamfered
    rect/circle read as roundrect, nanometre and ten-digit rounding, KiCad 5 keepout, ``(fill
    solid)``, omitted text angle -- compare identical. Negative: removing one spelling KiCad does NOT
    drop (an explicit 45 degree spoke on a rectangle, a real 0.3 chamfer ratio) makes them differ."""
    result = lc.compare_footprints(_ROUND_TRIP_RESAVED, _ROUND_TRIP_ORIGINAL)
    assert result.identical, (result.differing_pads, result.footprint_differences, result.uncompared)
    assert not result.fabrication_pads
    spoke = _ROUND_TRIP_ORIGINAL.replace('(thermal_bridge_angle 90))\n (pad "2"', '(thermal_bridge_angle 45))\n (pad "2"')
    differing = lc.compare_footprints(_ROUND_TRIP_RESAVED, spoke).differing_pads
    # CONTRACT CHANGED (review of 2026-11-21, RK3-F8): the absent spoke angle is KiCad's default for
    # that pad (90 on a rectangle), a `DefaultValue`, never None («non impostato»).
    assert [(pad.number, pad.settings) for pad in differing] == [("1", (("thermal_bridge_angle", "90", "45"),))]
    assert isinstance(differing[0].settings[0][1], lc.DefaultValue)
    assert not isinstance(differing[0].settings[0][2], lc.DefaultValue)
    ratio = _ROUND_TRIP_RESAVED.replace("(chamfer_ratio 0.3)", "(chamfer_ratio 0.2)")
    assert [pad.number for pad in lc.compare_footprints(ratio, _ROUND_TRIP_ORIGINAL).differing_pads] == ["5"]


def test_the_round_trip_holds_with_the_installed_kicad(tmp_path):
    """@brief Positive: kicad-cli's own re-save of the fixture compares identical to it (skipped
    without kicad-cli). Negative twin: in `test_a_kicad_resave_is_the_same_footprint`."""
    from kicadgen.services.system_dependencies import find_kicad_cli
    cli = find_kicad_cli()
    if not cli or not (Path(str(cli)).is_file() or shutil.which(str(cli))):
        pytest.skip("kicad-cli not installed")
    source = tmp_path / "A.pretty"
    source.mkdir()
    (source / "RT.kicad_mod").write_text(_ROUND_TRIP_ORIGINAL, encoding="utf-8")
    done = subprocess.run([str(cli), "fp", "upgrade", "--force", "-o", str(tmp_path / "B.pretty"), str(source)],
                          capture_output=True, timeout=120)
    if done.returncode != 0:
        pytest.skip(f"kicad-cli fp upgrade exit code {done.returncode}")
    resaved = (tmp_path / "B.pretty" / "RT.kicad_mod").read_text(encoding="utf-8")
    assert lc.compare_footprints(resaved, _ROUND_TRIP_ORIGINAL).identical


def test_the_legacy_footprint_paste_ratio_is_the_current_token():
    """@brief Positive: footprint-level «solder_paste_ratio» equals «solder_paste_margin_ratio» of the
    same value (`core.footprint.LEGACY_OVERRIDE_TOKENS`). Negative: another value differs."""
    assert lc.compare_footprints(_four(extra="\t(solder_paste_ratio -0.1)\n"),
                                 _four(extra="\t(solder_paste_margin_ratio -0.1)\n")).identical
    result = lc.compare_footprints(_four(extra="\t(solder_paste_ratio -0.1)\n"),
                                   _four(extra="\t(solder_paste_margin_ratio -0.2)\n"))
    assert result.footprint_differences == (("solder_paste_margin_ratio", "-0.1", "-0.2"),)


# ── E-R4 / E-R5: graphics by geometry ───────────────────────────────────

_EDGE = ('\t(fp_line (start -3 -2) (end 3 -2) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))\n'
         '\t(fp_arc (start -3 2) (mid 0 3) (end 3 2) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))\n')


def test_edge_cuts_are_compared_by_geometry():
    """@brief Negative: an ``Edge.Cuts`` item removed is one reference item without a partner (before:
    «Uguale»). Positive: the same outline drawn the other way round with another line width is the
    same cut (KiCad cuts along the centre line)."""
    reference = _four(extra=_EDGE)
    removed = lc.compare_footprints(_four(extra=_EDGE.split("\n")[1] + "\n"), reference)
    assert removed.footprint_differences == (("Edge.Cuts", "0", "1"),)
    respelled = ('\t(fp_line (start 3 -2) (end -3 -2) (stroke (width 0.05) (type solid)) (layer "Edge.Cuts"))\n'
                 '\t(fp_arc (start 3 2) (mid 0 3) (end -3 2) (stroke (width 0.2) (type default)) (layer "Edge.Cuts"))\n')
    assert lc.compare_footprints(_four(extra=respelled), reference).identical


def test_copper_graphics_are_compared_by_geometry_and_counted_after_their_noun():
    """@brief Positive: a copper polygon from another vertex in the other winding with «(fill yes)»
    instead of «(fill solid)» is the same copper. Negative: one vertex moved is one item without a
    partner on each side, and the line reads «elementi senza corrispondenza … 1», never «1 elementi»."""
    poly = '\t(fp_poly (pts (xy 0 3) (xy 1 3) (xy 1 4)) (stroke (width 0) (type solid)) (fill solid) (layer "F.Cu"))\n'
    same = '\t(fp_poly (pts (xy 1 4) (xy 1 3) (xy 0 3)) (stroke (width 0) (type solid)) (fill yes) (layer "F.Cu"))\n'
    moved = '\t(fp_poly (pts (xy 0 3) (xy 1 3) (xy 1.2 4)) (stroke (width 0) (type solid)) (fill yes) (layer "F.Cu"))\n'
    assert lc.compare_footprints(_four(extra=same), _four(extra=poly)).identical
    result = lc.compare_footprints(_four(extra=moved), _four(extra=poly))
    assert result.footprint_differences == (("F.Cu", "1", "1"),)
    (line,) = check._footprint_level_lines(result.footprint_differences, result.uncompared)
    assert "1 elementi" not in line and "elementi senza corrispondenza" in line


# ── E-R6: the uncompared wording ────────────────────────────────────────

def test_the_uncompared_line_never_claims_the_footprints_coincide():
    """@brief Negative: in the renumbered path, with positions that do NOT coincide (a pitch error),
    an unreadable copper item under a shift is named as uncompared without «coincidono solo». Positive
    twin: the line names the aspect."""
    text = '\t(fp_text user "X" (at 0 0) (layer "F.Cu") (effects (font (size 1 1) (thickness 0.15))))\n'
    reference = lc.read_footprint_text(_footprint([_smd(n, x, y) for n, x, y in _PLACES], text))
    swapped = {"1": "2", "2": "1"}
    generated = lc.read_footprint_text(_footprint(
        [_smd(swapped.get(n, n), x * 1.02 + 1.0, y) for n, x, y in _PLACES], text))
    lines, _pins = check._renumbered_comparison_lines(generated, reference, "Lib:Ref", 1e-6)
    uncompared = [line for line in lines if line.startswith("Non confrontati")]
    assert len(uncompared) == 1 and "coincidono" not in uncompared[0] and "grafica su F.Cu" in uncompared[0]


# ── E-R7: resolution of numbers ─────────────────────────────────────────

def test_lengths_round_half_away_from_zero_and_ratios_at_ten_digits():
    """@brief Positive: KiCad's KiROUND -- 0.0000005 mm is 1 nm on both signs, as kicad-cli re-saves
    it -- and ten significant digits for ratios (0.12345678949 = 0.1234567895). Negative: 0.0000004 mm
    is 0 nm, and two ratios differing at the eighth digit stay different."""
    assert lc._kicad_length(0.0000005) == 0.000001 and lc._kicad_length(-0.0000005) == -0.000001
    assert lc._kicad_length(0.0000004) == 0.0
    assert lc.compare_footprints(_four({"1": "(solder_mask_margin 0.0000005)"}),
                                 _four({"1": "(solder_mask_margin 0.000001)"})).identical
    assert not lc.compare_footprints(_four({"1": "(solder_mask_margin 0.0000004)"}),
                                     _four({"1": "(solder_mask_margin 0.000001)"})).identical
    assert lc.compare_footprints(_four({"1": "(solder_paste_margin_ratio 0.12345678949)"}),
                                 _four({"1": "(solder_paste_margin_ratio 0.1234567895)"})).identical
    assert not lc.compare_footprints(_four({"1": "(solder_paste_margin_ratio 0.1234567)"}),
                                     _four({"1": "(solder_paste_margin_ratio 0.1234568)"})).identical


# ── E-R8: chamfers under turns ──────────────────────────────────────────

def test_a_chamfered_pad_is_the_same_copper_however_it_is_turned():
    """@brief Positive: a pad chamfered on every corner at 180 degrees, a pad chamfered top-left at 180
    degrees against bottom-right at 0, and a 1x0.6 pad at 90 degrees chamfered top-left against a
    0.6x1 pad at 0 chamfered bottom-left are the same copper. Negative: the quarter turn with the
    corner NOT moved differs in «chamfer»."""
    def pads(rotation, corners, size=(1.0, 0.6)):
        """The four-pad footprint, every pad chamfered on `corners` at `rotation`."""
        more = f"(roundrect_rratio 0) (chamfer_ratio 0.2) (chamfer {corners})"
        return _footprint([_smd(n, x, y, size=size, rotation=rotation, more=more) for n, x, y in _PLACES])
    every = "top_left top_right bottom_left bottom_right"
    assert lc.compare_footprints(pads(180, every), pads(0, every)).identical
    assert lc.compare_footprints(pads(180, "top_left"), pads(0, "bottom_right")).identical
    assert lc.compare_footprints(pads(90, "top_left"), pads(0, "bottom_left", size=(0.6, 1.0))).identical
    wrong = lc.compare_footprints(pads(90, "top_left"), pads(0, "top_left", size=(0.6, 1.0)))
    assert {pad.differences for pad in wrong.differing_pads} == {("chamfer",)}


# ── E-R9: pad-frame settings under a mirror ─────────────────────────────

_PADSTACK = '(padstack (mode front_inner_back) (layer "Inner" (shape circle) (size 0.5 0.5) (offset 0.1 0)))'


def test_pad_frame_settings_are_named_uncompared_under_a_mirror():
    """@brief Negative: a mirrored copy whose pads carry a padstack lists «pad:padstack» as
    uncompared (never identical, never compared unmirrored). Positive: without a mirror the same
    padstack is compared and the footprints are identical."""
    def footprint(mirror):
        """The four pads, X negated when `mirror`, each with the padstack."""
        sign = -1 if mirror else 1
        return _footprint([_smd(n, sign * x, y, more=_PADSTACK) for n, x, y in _PLACES])
    mirrored = lc.compare_footprints(footprint(True), footprint(False))
    assert mirrored.mirrored and "pad:padstack" in mirrored.uncompared and not mirrored.identical
    lines = check._footprint_level_lines(mirrored.footprint_differences, mirrored.uncompared)
    assert any("padstack dei pad" in line for line in lines)
    plain = lc.compare_footprints(footprint(False), footprint(False))
    assert plain.identical and plain.uncompared == ()


# ── E-R10: jumper groups ────────────────────────────────────────────────

def test_jumper_groups_are_compared():
    """@brief Negative: «jumper_pad_groups» only in the library, or «duplicate_pad_numbers_are_jumpers
    yes» only in the generated footprint, is a footprint difference. Positive: the same groups in
    another order, and an explicit «duplicate_pad_numbers_are_jumpers no», are the same."""
    groups = '\t(jumper_pad_groups ("1" "2") ("3" "4"))\n'
    reordered = '\t(jumper_pad_groups ("4" "3") ("2" "1"))\n'
    assert lc.compare_footprints(_four(extra=reordered), _four(extra=groups)).identical
    missing = lc.compare_footprints(_four(), _four(extra=groups))
    assert [item[0] for item in missing.footprint_differences] == ["jumper_pad_groups"]
    assert lc.compare_footprints(_four(extra="\t(duplicate_pad_numbers_are_jumpers no)\n"), _four()).identical
    yes = lc.compare_footprints(_four(extra="\t(duplicate_pad_numbers_are_jumpers yes)\n"), _four())
    assert yes.footprint_differences == (("duplicate_pad_numbers_are_jumpers", "yes", None),)


# ── E-R11: installation without a readable version ──────────────────────

def test_an_unversioned_installation_is_named_as_the_reason(tmp_path, monkeypatch):
    """@brief Positive: a ``KICAD10_FOOTPRINT_DIR`` left unresolved while an installation without a
    readable version exists is flagged, and the row says why. Negative: without such an installation
    the flag is off and the row keeps the plain «variabile … non risolta» text."""
    table = tmp_path / "settings" / "fp-lib-table"
    table.parent.mkdir(parents=True)
    table.write_text('(fp_lib_table\n\t(version 7)\n\t(lib (name "Package_SO")(type "KiCad")'
                     '(uri "${KICAD10_FOOTPRINT_DIR}/Package_SO.pretty"))\n)\n', encoding="utf-8")
    options = dict(global_table=table, footprint_root=tmp_path / "none", environ={}, installations={})
    flagged = lc.resolve_reference_footprint("Package_SO", "Part", unversioned=[tmp_path / "kicad"], **options)
    assert flagged.path is None and flagged.unversioned_installation
    plain = lc.resolve_reference_footprint("Package_SO", "Part", unversioned=[], **options)
    assert plain.unresolved == ("KICAD10_FOOTPRINT_DIR",) and not plain.unversioned_installation
    for resolution, expected in ((flagged, "non si legge la versione"), (plain, "(impostala in KiCad")):
        monkeypatch.setattr(lc, "resolve_reference_footprint", lambda *a, _r=resolution, **k: _r)
        (row,) = check.library_comparison_checks(_four(), "Package_SO:Part")
        assert row.status == "SKIP" and expected in str(row.detail)
    assert "non si legge la versione" not in str(row.detail)


# ── R7-G1: a circle with a slot ─────────────────────────────────────────

def test_a_circle_with_a_slot_repeats_only_every_half_turn():
    """@brief Negative: a 3x3 circle with a 1x2 oval drill at 0 against 90 degrees is a «drill»
    difference (before: identical). Positive: 0 against 180 degrees is the same pad, and a circle
    with a ROUND hole is the same copper at any rotation.
    CONTRACT CHANGED 2026-11-22 (review RN3-F3): the plated round circle's rotation turns its
    thermal spokes (measured with kicad-cli), so at 37 degrees it differs by «rotation» alone,
    while a quarter turn (spokes repeat every 90 degrees) and an NPTH hole (no spokes) stay
    identical. Before, every rotation of the round-hole circle compared identical."""
    def pads(rotation, drill="oval 1 2"):
        """Two circular pads with the given drill at `rotation`."""
        return _footprint([_tht("1", 0, 0, drill=drill, rotation=rotation),
                           _tht("2", 5, 0, drill=drill, rotation=rotation)])
    quarter = lc.compare_footprints(pads(0), pads(90))
    assert not quarter.identical and {pad.differences for pad in quarter.differing_pads} == {("drill",)}
    assert lc.compare_footprints(pads(0), pads(180)).identical
    assert lc.compare_footprints(pads(0, "1"), pads(90, "1")).identical
    turned = lc.compare_footprints(pads(0, "1"), pads(37, "1"))
    assert {pad.differences for pad in turned.differing_pads} == {("rotation",)}
    npth = lambda rotation: pads(rotation, "1").replace("thru_hole", "np_thru_hole")
    assert lc.compare_footprints(npth(0), npth(37)).identical
