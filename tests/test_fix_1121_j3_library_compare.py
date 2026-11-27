"""@brief Fixes of the fourth review of the KiCad library comparison (2026-11-21, findings L4-1..L4-8).

@details Hand-made ``.kicad_mod`` texts only (the GitHub runner has no
KiCad). The KiCad 5 fixture `_K5_ORIGINAL` was re-saved with kicad-cli 10.0
``fp upgrade --force`` on 2026-11-21 and the re-save is kept as text
(`_K5_RESAVED`, identifiers and empty properties dropped); a live re-save
with kicad-cli runs only where KiCad is installed.

- L4-1: pads of one number paired by cost, never by file order.
- L4-2: the corner radius of a rectangle graphic is compared.
- L4-3: pad-frame settings named as uncompared when a quarter is dropped.
- L4-4: castellated / fiducial / test point / press-fit make the row WARN.
- L4-5: lengths rounded as KiCad loads them, compared exactly by default.
- L4-6: the roundrect ratio clamped to [0, 0.5] as KiCad does.
- L4-7: structural differences first, kinds named, singular and plural,
  «Pad solo nel …» capped.
- L4-8: KiCad 5 arcs rebuilt as pcbnew loads them.
"""

import itertools
import random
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


def _smd(number, x, y, *, shape="rect", size=(1.0, 0.6), rotation=None, layers='"F.Cu" "F.Mask" "F.Paste"',
         more=""):
    """One SMD pad form."""
    angle = "" if rotation is None else f" {rotation}"
    return (f'(pad "{number}" smd {shape} (at {x} {y}{angle}) (size {size[0]} {size[1]}) '
            f'(layers {layers}) {more})')


def _declared(monkeypatch, tmp_path, text):
    """Declare a reference whose resolution gives a file holding `text`."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))


def _row(monkeypatch, tmp_path, generated, reference, **options):
    """The one comparison row of two footprint texts."""
    _declared(monkeypatch, tmp_path, reference)
    (row,) = check.library_comparison_checks(generated, "Lib:Ref", **options)
    return row


#: Four signal pads around a QFN-like exposed pad.
_PINS = [_smd(n, x, y) for n, x, y in (("1", -3.4, -1.0), ("2", -3.4, 1.0), ("3", 3.4, 1.0), ("4", 3.4, -1.0))]


def _exposed(*, ep_size=5.6, centre_via=True):
    """Pad 49 as KiCad's ThermalVias QFNs draw it: F.Cu land, B.Cu land, vias, one AT THE CENTRE."""
    pads = [_smd("49", 0, 0, size=(ep_size, ep_size), layers='"F.Cu" "F.Mask"'),
            _smd("49", 0, 0, size=(4.6, 4.6), layers='"B.Cu"'),
            _smd("49", 0, 0, size=(2.0, 2.0), layers='"F.Paste"')]
    vias = [(0, 0)] if centre_via else []
    vias += [(-1.2, -1.2), (1.2, -1.2), (-1.2, 1.2), (1.2, 1.2)]
    pads += [f'(pad "49" thru_hole circle (at {x} {y}) (size 0.5 0.5) (drill 0.2) (layers "*.Cu"))'
             for x, y in vias]
    return pads


def _shuffled(pads, seed):
    """The pad forms in a shuffled order."""
    pads = list(pads)
    random.Random(seed).shuffle(pads)
    return pads


def _signature(result):
    """What a comparison says about each pad, to check it does not depend on the file order."""
    return [(pad.number, pad.differences, pad.size, pad.drill, pad.layers) for pad in result.pads]


# ── L4-1: pairing by cost ───────────────────────────────────────────────

def test_shuffled_coincident_pads_stay_identical():
    """@brief Positive: an exposed pad with its back land, paste window and a via AT THE CENTRE,
    all numbered 49, compared with itself in several shuffled pad orders: identical every time,
    and the same per-pad list. Before (review L4-1, reproduced by the coordinator): 9 of 10
    shuffles read «Pad 49: dimensioni 5.6 invece di 0.5»."""
    pads = _PINS + _exposed()
    reference = _footprint(pads)
    signatures = []
    for seed in range(8):
        result = lc.compare_footprints(_footprint(_shuffled(pads, seed)), reference)
        assert result.identical, (seed, [(p.number, p.differences) for p in result.differing_pads])
        signatures.append(_signature(result))
        # The other way round too: the reference shuffled.
        assert lc.compare_footprints(reference, _footprint(_shuffled(pads, seed + 100))).identical
    assert all(signature == signatures[0] for signature in signatures)


def test_a_missing_centre_via_is_still_reported_whatever_the_order():
    """@brief Negative: the generated pad 49 without its centre via is ONE reference pad without a
    partner, and no land is paired with a via (no size, drill or layer difference), in every
    order. Second negative: a smaller exposed land is exactly one size difference on pad 49."""
    reference = _footprint(_PINS + _exposed())
    without = _PINS + _exposed(centre_via=False)
    smaller = _PINS + _exposed(ep_size=5.0)
    for seed in range(6):
        result = lc.compare_footprints(_footprint(_shuffled(without, seed)), reference)
        assert result.only_reference == ("49",) and not result.only_generated
        assert not result.differing_pads, [(p.number, p.differences) for p in result.differing_pads]
        result = lc.compare_footprints(_footprint(_shuffled(smaller, seed)), _footprint(_shuffled(
            _PINS + _exposed(), seed + 7)))
        assert [(p.number, p.differences) for p in result.differing_pads] == [("49", ("size",))]
        assert result.differing_pads[0].size == ((5.0, 5.0), (5.6, 5.6))


def test_the_pairing_is_independent_of_the_order_of_both_files():
    """@brief Positive: every permutation of three coincident pads of one number (land, back
    land, via) on both sides gives the same per-pad result. Negative twin: in
    `test_a_missing_centre_via_is_still_reported_whatever_the_order`."""
    three = _exposed()[:2] + [_exposed()[3]]
    results = {repr(_signature(lc.compare_footprints(_footprint(list(mine)), _footprint(list(theirs)))))
               for mine in itertools.permutations(three) for theirs in itertools.permutations(three)}
    assert len(results) == 1


def test_the_component_check_row_of_a_shuffled_copy_is_ok(monkeypatch, tmp_path):
    """@brief Positive: the row of a shuffled copy is OK. Negative: without the centre via it is a
    WARN naming only the pad present in the library alone."""
    pads = _PINS + _exposed()
    assert _row(monkeypatch, tmp_path, _footprint(_shuffled(pads, 3)), _footprint(pads)).status == "OK"
    row = _row(monkeypatch, tmp_path, _footprint(_PINS + _exposed(centre_via=False)), _footprint(pads))
    assert row.status == "WARN" and "Pad solo nel footprint della libreria: 49" in row.detail
    assert "dimensioni" not in row.detail


# ── L4-2: rounded rectangles ────────────────────────────────────────────

def _rect(layer, radius=None, end=(4, 2)):
    """A filled rectangle graphic on `layer`, with a corner radius when given."""
    corner = "" if radius is None else f" (radius {radius})"
    return (f'\t(fp_rect (start 0 5) (end {end[0]} {end[1] + 5}){corner} (stroke (width 0) (type solid)) '
            f'(fill yes) (layer "{layer}"))\n')


@pytest.mark.parametrize("layer", ["F.Cu", "Edge.Cuts", "F.Mask"])
def test_a_rounded_rectangle_is_not_a_sharp_one(layer):
    """@brief Negative: a rectangle with ``(radius 0.8)`` against the same rectangle without it is one
    item without a partner on each side (before: identical). Positive: the same radius spelled
    «0.80» is the same rectangle, also turned by a quarter with the pads."""
    pads = _PINS
    sharp, rounded = _footprint(pads, _rect(layer)), _footprint(pads, _rect(layer, 0.8))
    assert lc.compare_footprints(sharp, rounded).footprint_differences == ((layer, "1", "1"),)
    assert lc.compare_footprints(_footprint(pads, _rect(layer, "0.80")), rounded).identical


def test_a_custom_pad_primitive_keeps_its_corner_radius():
    """@brief Negative: a custom pad whose ``gr_rect`` primitive is rounded against a sharp one is a
    «primitives» difference. Positive: the same radius on both sides is the same pad."""
    def custom(radius):
        """One custom pad with one rectangle primitive."""
        corner = "" if radius is None else f" (radius {radius})"
        return (f'(pad "1" smd custom (at 0 0) (size 0.5 0.5) (layers "F.Cu") (options (clearance outline) '
                f'(anchor rect)) (primitives (gr_rect (start -1 -1) (end 1 1){corner} (width 0) (fill yes))))')
    pads = lambda radius: [custom(radius), _smd("2", 5, 0)]
    result = lc.compare_footprints(_footprint(pads(None)), _footprint(pads(0.3)))
    assert [(p.number, p.differences) for p in result.differing_pads] == [("1", ("primitives",))]
    assert lc.compare_footprints(_footprint(pads(0.3)), _footprint(pads(0.3))).identical


# ── L4-3: pad-frame settings and the quarter normalisation ──────────────

_PADSTACK = '(padstack (mode front_inner_back) (layer "Inner" (shape rect) (size 0.4 0.8) (offset 0.1 0)))'


def test_pad_frame_settings_are_uncompared_when_a_quarter_is_dropped():
    """@brief Negative: a 1 x 2 rect pad at 0 degrees and the same copper written 2 x 1 at 90 degrees,
    both with one padstack text: the main sizes are swapped to compare, the padstack's are not, so
    «pad:padstack» is named as uncompared and the comparison is not identical. Positive: both
    written at 90 degrees with the padstack compare it and are identical."""
    def pads(size, rotation):
        """Two pads of one copper spelling, each with the padstack."""
        return _footprint([_smd(n, x, 0, size=size, rotation=rotation, more=_PADSTACK)
                           for n, x in (("1", 0), ("2", 3))])
    turned = lc.compare_footprints(pads((1, 2), None), pads((2, 1), 90))
    assert "pad:padstack" in turned.uncompared and not turned.identical
    assert not turned.differing_pads
    same = lc.compare_footprints(pads((2, 1), 90), pads((2, 1), 90))
    assert same.identical and same.uncompared == ()


# ── L4-4: fabrication properties that change outputs ────────────────────

@pytest.mark.parametrize("token, label", [("pad_prop_castellated", "castellato"),
                                          ("pad_prop_fiducial_glob", "fiducial globale"),
                                          ("pad_prop_fiducial_loc", "fiducial locale"),
                                          ("pad_prop_testpoint", "punto di test"),
                                          ("pad_prop_pressfit", "press-fit")])
def test_a_fabrication_property_that_changes_outputs_makes_the_row_warn(monkeypatch, tmp_path, token, label):
    """@brief Negative: library pads with a castellated, fiducial, test-point or press-fit property
    against generated pads without it are the SAME copper (identical) but the row is a WARN that
    says so («Rame uguale», the DRC/assembly line) and names the pads. Positive twin below:
    ``pad_prop_bga`` and ``pad_prop_heatsink`` stay information on an OK row.

    CONTRACT CHANGED (review of 2026-11-21, LIB4-F1): the line and the remedy name the property
    by its label (`component_check._fabrication_property_label`), no longer by its KiCad token,
    and the remedy names only the property that differs (before, a fixed list beginning with
    «castellato» whatever differed)."""
    property_form = f"(property {token})"
    reference = _footprint([_smd(n, x, 0, more=property_form if n == "2" else "") for n, x in
                            (("1", 0), ("2", 3), ("3", 6))])
    generated = _footprint([_smd(n, x, 0) for n, x in (("1", 0), ("2", 3), ("3", 6))])
    result = lc.compare_footprints(generated, reference)
    assert result.identical and [pad.number for pad in result.output_fabrication_pads] == ["2"]
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert row.status == "WARN" and row.pins == ("2",)
    lines = str(row.detail).split("\n")
    assert lines[0].startswith("Rame uguale a Lib:Ref alla risoluzione dei file KiCad")
    # CONTRACT CHANGED (review of 2026-11-21, LIB4-F1): the property is named by its label, and
    # the remedy names the property that differs, not a fixed example list.
    # CONTRACT CHANGED (review of 2026-11-21, RK3-F5): user decision -- such properties «possono
    # cambiare» (may change) the DRC or the assembly files, never «cambiano» (change): a kicad-cli 10
    # test showed no effect of «meccanico» on DRC, IPC-D-356, position or drill files.
    assert "possono cambiare il DRC di KiCad o i file di montaggio" in lines[1] and label in lines[1]
    assert "che cambiano il DRC" not in lines[1]
    assert f"Proprietà di fabbricazione diverse: {label}." in str(row.remedy)


@pytest.mark.parametrize("token", ["pad_prop_bga", "pad_prop_heatsink"])
def test_informational_fabrication_properties_keep_the_row_ok(monkeypatch, tmp_path, token):
    """@brief Positive: ``pad_prop_bga`` / ``pad_prop_heatsink`` alone keep the row OK with the
    informational line. Negative: the same pad with a castellated property added on one side only
    makes it a WARN carrying both kinds of line apart."""
    reference = _footprint([_smd(n, x, 0, more=f"(property {token})") for n, x in (("1", 0), ("2", 3))])
    generated = _footprint([_smd(n, x, 0) for n, x in (("1", 0), ("2", 3))])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert row.status == "OK" and "non cambiano rame" in row.detail and "DRC" not in row.detail
    assert not lc.compare_footprints(generated, reference).output_fabrication_pads
    mixed = _footprint([_smd("1", 0, 0, more=f"(property {token})"),
                        _smd("2", 3, 0, more="(property pad_prop_castellated)")])
    row = _row(monkeypatch, tmp_path, generated, mixed)
    assert row.status == "WARN" and row.pins == ("2",)
    assert "DRC di KiCad" in row.detail and "non cambiano rame" in row.detail


def test_fabrication_changes_outputs_reads_the_symmetric_difference():
    """@brief Positive: a token on one side only that is not informational changes outputs.
    Negative: equal sets, or a difference of informational tokens only, do not."""
    assert lc.fabrication_changes_outputs(((), ("pad_prop_castellated",)))
    assert lc.fabrication_changes_outputs((("pad_prop_bga",), ("pad_prop_bga", "pad_prop_testpoint")))
    assert not lc.fabrication_changes_outputs((("pad_prop_castellated",), ("pad_prop_castellated",)))
    assert not lc.fabrication_changes_outputs(((), ("pad_prop_bga", "pad_prop_heatsink")))


# ── L4-5: one resolution ────────────────────────────────────────────────

def _two(size_a, size_b=(1, 1), x=3):
    """Two pads, the first of the given size, the second at X `x`."""
    return _footprint([_smd("1", 0, 0, size=size_a), _smd("2", x, 0, size=size_b)])


def test_lengths_are_compared_at_the_resolution_kicad_loads():
    """@brief Negative: 1 and 1.000001 mm differ (KiCad loads 1000000 and 1000001 nm), so do 1.0000005
    and 1.0000015 (1000001 vs 1000002 nm, measured with kicad-cli 10.0); before both pairs were
    identical. Positive: 1.0000005 and 1.000001 are the same length once KiCad loads them; a
    DECLARED 1e-6 mm tolerance still accepts 1 against 1.000001."""
    assert not lc.compare_footprints(_two((1, 1)), _two((1.000001, 1))).identical
    assert not lc.compare_footprints(_two((1.0000005, 1)), _two((1.0000015, 1))).identical
    assert lc.compare_footprints(_two((1.0000005, 1)), _two((1.000001, 1))).identical
    assert lc.compare_footprints(_two((1, 1)), _two((1.000001, 1)), tolerance_mm=1e-6).identical
    # Positions and courtyards follow the same rule.
    assert not lc.compare_footprints(_two((1, 1), x=3), _two((1, 1), x=3.000001)).identical
    courtyard = lambda x: f'\t(fp_rect (start -1 -1) (end {x} 1) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))\n'
    pads = [_smd("1", 0, 0), _smd("2", 3, 0)]
    # 2.0000005 is 2000000.5 nm in a double, which KiROUND (and so KiCad) loads as 2000001 nm.
    assert lc.compare_footprints(_footprint(pads, courtyard(2.0000005)), _footprint(pads, courtyard(2.000001))).identical
    assert not lc.compare_footprints(_footprint(pads, courtyard(2)), _footprint(pads, courtyard(2.000001))).identical


def test_the_exact_row_says_so_and_a_declared_tolerance_is_printed(monkeypatch, tmp_path):
    """@brief Positive: an exact copy reads «alla risoluzione dei file KiCad». Negative: a 1 nm
    larger pad is a WARN by default; with a declared 0.001 mm the row is OK and prints it."""
    assert "risoluzione dei file KiCad" in _row(monkeypatch, tmp_path, _two((1, 1)), _two((1, 1))).detail
    assert _row(monkeypatch, tmp_path, _two((1.000001, 1)), _two((1, 1))).status == "WARN"
    declared = _row(monkeypatch, tmp_path, _two((1.000001, 1)), _two((1, 1)), tolerance_mm=0.001)
    assert declared.status == "OK" and "0.001 mm" in declared.detail


# ── L4-6: the roundrect ratio clamp ─────────────────────────────────────

def test_the_roundrect_ratio_is_clamped_like_kicad():
    """@brief Positive: ``roundrect_rratio 0.7`` is KiCad's 0.5 and ``-0.2`` its 0 (measured re-saves).
    Negative: 0.7 against 0.4 is a corner-radius difference."""
    def roundrect(ratio):
        """Two roundrect pads with the given ratio."""
        return _footprint([_smd(n, x, 0, shape="roundrect", size=(1, 2), more=f"(roundrect_rratio {ratio})")
                           for n, x in (("1", 0), ("2", 3))])
    assert lc.compare_footprints(roundrect(0.7), roundrect(0.5)).identical
    assert lc.compare_footprints(roundrect(-0.2), roundrect(0)).identical
    result = lc.compare_footprints(roundrect(0.7), roundrect(0.4))
    assert {p.differences for p in result.differing_pads} == {("corner_radius",)}


# ── L4-7: pad lines ─────────────────────────────────────────────────────

def _grid(count, dx_of=lambda index: 0.0, drill_of=lambda index: None):
    """`count` round pads on a 1 mm grid of 10 columns, per-pad X shifts and optional drills."""
    pads = []
    for index in range(count):
        x, y = (index % 10) * 3 + dx_of(index), (index // 10) * 3
        drill = drill_of(index)
        if drill is None:
            pads.append(_smd(str(index + 1), x, y, shape="circle", size=(0.5, 0.5)))
        else:
            pads.append(f'(pad "{index + 1}" thru_hole circle (at {x} {y}) (size 1.5 1.5) (drill {drill}) '
                        f'(layers "*.Cu" "*.Mask"))')
    return _footprint(pads)


def _items(result):
    """The (label, line, texts, names) items of the differing pads, as the row builds them."""
    return [(check._compared_pad_label(pad.number), f"Pad {pad.number}: …", check._pad_difference_texts(pad),
             pad.differences) for pad in result.differing_pads]


def test_structural_differences_come_before_offsets():
    """@brief Positive: 30 pads moved each by its own amount and ONE pad, the last in the file, with
    another drill: the drill pad is among the lines shown (first), the closing line names
    «centro» only. Negative: before, groups beyond 16 were the last in pad order, so the drill
    pad survived only as a label in the closing line."""
    drill = lambda index: 1.0 if index == 39 else (0.8 if index >= 30 else None)
    reference = _grid(40, drill_of=drill)
    generated = _grid(40, dx_of=lambda index: 0.01 * (index + 1) if index < 30 else 0.0,
                      drill_of=lambda index: 0.9 if index == 39 else drill(index))
    lines = check._grouped_pad_lines(_items(lc.compare_footprints(generated, reference)))
    assert len(lines) == check.PAD_LINES_SHOWN + 1
    assert lines[0] == "Pad 40: …"
    assert lines[-1].startswith("Altri 15 pad con altre differenze (centro): ")


def test_the_closing_line_has_a_singular_and_names_every_kind():
    """@brief Positive: exactly one group beyond the cap reads «Un altro pad …» with its kind.
    Negative: several groups of different kinds beyond the cap are plural and name each kind,
    structural first."""
    reference = lc.read_footprint_text(_grid(17))
    moved = lc.read_footprint_text(_grid(17, dx_of=lambda index: 0.01 * (index + 1)))
    lines = check._grouped_pad_lines(_items(lc.compare_footprints(moved, reference)))
    assert lines[-1] == "Un altro pad con altre differenze (centro): 17."
    items = [("18", "Pad 18", ["c"], ("centre",)), ("17", "Pad 17", ["s"], ("rotation",))]
    items += [(str(index), f"Pad {index}", [f"t{index}"], ("size",)) for index in range(1, 17)]
    lines = check._grouped_pad_lines(items)
    assert lines[:2] == ["Pad 1", "Pad 2"], "structural groups first, whatever their place in the file"
    assert lines[-1] == "Altri 2 pad con altre differenze (rotazione, centro): 17, 18."


def test_the_pads_on_one_side_only_are_capped(monkeypatch, tmp_path):
    """@brief Negative: 40 library pads the generated footprint lacks are listed up to the cap,
    «… e altri 24». Positive: three are listed in full."""
    generated = _grid(2)
    row = _row(monkeypatch, tmp_path, generated, _grid(42))
    (line,) = [line for line in str(row.detail).split("\n") if line.startswith("Pad solo nel footprint della libreria")]
    assert line.endswith("e altri 24") and "3, 4" in line
    row = _row(monkeypatch, tmp_path, generated, _grid(5))
    assert "Pad solo nel footprint della libreria: 3, 4, 5" in row.detail


# ── L4-8: KiCad 5 arcs ──────────────────────────────────────────────────

_K5_ORIGINAL = """(module "K" (layer F.Cu) (tedit 5A02E8C2)
 (fp_arc (start 0 10) (end 3 10) (angle 37.3) (layer F.Cu) (width 0.2))
 (fp_arc (start 1.1 2.2) (end 3.3 -0.7) (angle -123.456) (layer Edge.Cuts) (width 0.1))
 (fp_arc (start 0 0) (end 0.0000005 1) (angle 200) (layer F.CrtYd) (width 0.05))
 (pad 1 smd rect (at 10 0) (size 1 1) (layers F.Cu))
 (pad 2 smd rect (at 12 0) (size 1 1) (layers F.Cu))
)
"""

#: `_K5_ORIGINAL` as kicad-cli 10.0 ``fp upgrade --force`` re-saved it (2026-11-21), uuids and the
#: four empty Reference/Value/Datasheet/Description properties dropped.
_K5_RESAVED = """(footprint "K" (version 20260206) (generator "pcbnew") (generator_version "10.0") (layer "F.Cu")
 (fp_arc (start 3 10) (mid 2.842469 10.959359) (end 2.38642 11.817965) (stroke (width 0.2) (type solid)) (layer "F.Cu"))
 (fp_arc (start -2.53235 1.963279) (mid -0.412009 -1.111168) (end 3.3 -0.7) (stroke (width 0.1) (type solid))
  (layer "Edge.Cuts"))
 (fp_arc (start 0.000001 1) (mid -0.984808 -0.173647) (end 0.342019 -0.939693) (stroke (width 0.05) (type solid))
  (layer "F.CrtYd"))
 (pad "1" smd rect (at 10 0) (size 1 1) (layers "F.Cu"))
 (pad "2" smd rect (at 12 0) (size 1 1) (layers "F.Cu"))
 (embedded_fonts no)
)
"""


def test_a_kicad5_arc_is_the_arc_kicad_loads():
    """@brief Positive: a KiCad 5 footprint with legacy arcs (centre, first point, sweep, both signs)
    on copper, Edge.Cuts and the courtyard compares identical to KiCad 10's re-save (before: one
    copper and one Edge.Cuts item without a partner, and the courtyard arc ignored). Negative:
    another sweep is a different arc."""
    result = lc.compare_footprints(_K5_RESAVED, _K5_ORIGINAL)
    assert result.identical, (result.footprint_differences, result.courtyards)
    other = _K5_ORIGINAL.replace("(angle 37.3)", "(angle 37.4)").replace("(angle 200)", "(angle 201)")
    different = lc.compare_footprints(_K5_RESAVED, other)
    assert different.footprint_differences == (("F.Cu", "1", "1"),)
    assert any(courtyard.different for courtyard in different.courtyards)
    assert lc._legacy_arc_points((0, 0), (2, 0), 90) == ((2.0, 0.0), (1.414214, 1.414214), (0.0, 2.0))


def test_the_kicad5_round_trip_holds_with_the_installed_kicad(tmp_path):
    """@brief Positive: kicad-cli's own re-save of the KiCad 5 fixture compares identical to it
    (skipped without kicad-cli). Negative twin: in `test_a_kicad5_arc_is_the_arc_kicad_loads`."""
    from kicadgen.services.system_dependencies import find_kicad_cli
    cli = find_kicad_cli()
    if not cli or not (Path(str(cli)).is_file() or shutil.which(str(cli))):
        pytest.skip("kicad-cli not installed")
    source = tmp_path / "A.pretty"
    source.mkdir()
    (source / "K.kicad_mod").write_text(_K5_ORIGINAL, encoding="utf-8")
    done = subprocess.run([str(cli), "fp", "upgrade", "--force", "-o", str(tmp_path / "B.pretty"), str(source)],
                          capture_output=True, timeout=120)
    if done.returncode != 0:
        pytest.skip(f"kicad-cli fp upgrade exit code {done.returncode}")
    resaved = (tmp_path / "B.pretty" / "K.kicad_mod").read_text(encoding="utf-8")
    assert lc.compare_footprints(resaved, _K5_ORIGINAL).identical
