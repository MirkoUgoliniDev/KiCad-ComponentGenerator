"""@brief Exposed (thermal) pad toolkit: paste windows and thermal vias declared, written and checked.

The user declares, per EP number, a grid of paste windows and a grid of
thermal vias (`core.exposed_pad.ExposedPadTreatment`); `build_package` writes
them as KiCad's own library does (EP on F.Cu + F.Mask, unnumbered F.Paste
windows, vias numbered like the EP on "*.Cu"); `footprint_checks` judges any
footprint holding such pads. The library numbers quoted here were read in
KiCad 10's Package_DFN_QFN.pretty (2026-11-19, see the module docstring of
`core.exposed_pad`). Every rule has a positive and a negative case that
differ for a structural reason. The kicad-cli tests skip where KiCad is not
installed (the GitHub runner).
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from collections import Counter
from dataclasses import asdict, replace

import pytest

from kicadgen.core.exposed_pad import (DEFAULT_VIA_PASTE_CLEARANCE_MM, ExposedPadTreatment, PasteWindows, ThermalVias,
                                       exposed_pad_layout, normalised_exposed_pads)
from kicadgen.core.footprint import Footprint, Pad
from kicadgen.core.package_geometry import PackageGeometry, PinSpec, analysed_geometry_mapping, package_from_mapping
from kicadgen.generators.package import THERMAL_VIA_FILL_NOTE, build_package, exposed_pad_layouts
from kicadgen.services import footprint_checks as fc
from kicadgen.services.system_dependencies import find_kicad_cli
from tests.test_extraction_review_round4 import _main, _pin, _run

#: The library's QFN-48 EP vias: 5 x 5 at 1.275 mm, drill 0.2, pad 0.5
#: (QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm_ThermalVias).
LIBRARY_VIAS = ThermalVias(rows=5, columns=5, pitch_x_mm=1.275, pitch_y_mm=1.275, drill_mm=0.2, diameter_mm=0.5)


def _strip_uuids(text: str) -> str:
    """The rendered footprint without its random uuids."""
    return re.sub(r'\(uuid "[^"]*"\)', "(uuid)", text)


def _qfn(ep_shape="rect", ep_size=(5.6, 5.6), exposed_pads=None, orientation=0.0, ep_rotation=0.0) -> PackageGeometry:
    """A QFN-like package: two rows of signal pads and one exposed pad «49»."""
    pins = [PinSpec(str(i + 1), -3.4375, -2.75 + 0.5 * i, 0.875, 0.25) for i in range(12)]
    pins += [PinSpec(str(i + 13), 3.4375, 2.75 - 0.5 * i, 0.875, 0.25) for i in range(12)]
    pins.append(PinSpec("49", 0.0, 0.0, ep_size[0], ep_size[1], shape=ep_shape, rotation_deg=ep_rotation))
    return PackageGeometry(name="EPQ", family="qfn", body_length_mm=7.0, body_width_mm=7.0, pins=pins,
                           exposed_pads=exposed_pads, orientation_deg=orientation)


def _treated(paste=None, vias=None, bottom_land=False, **geometry):
    """`_qfn` with one treatment of pad «49»."""
    return _qfn(exposed_pads=[ExposedPadTreatment("49", paste=paste, vias=vias, bottom_land=bottom_land)],
                **geometry)


def _roles(footprint, role):
    """Indices of the pads the writer added with `role`."""
    return [i for i, pad in enumerate(footprint.pads) if pad.exposed_pad_role and pad.exposed_pad_role[0] == role]


def _codes(findings):
    """The rule codes of a finding list."""
    return [finding.code for finding in findings]


# ── Data model ─────────────────────────────────────────────────────────────

def test_coverage_or_explicit_size_but_never_both_nor_neither():
    """@brief A grid is sized by a coverage XOR an explicit window size."""
    PasteWindows(2, 2, coverage=0.65).validate("49")
    PasteWindows(2, 2, window_x_mm=0.6, window_y_mm=0.5, gap_mm=0.2).validate("49")
    for bad in (PasteWindows(2, 2), PasteWindows(2, 2, coverage=0.65, window_x_mm=0.6, window_y_mm=0.6, gap_mm=0.1),
                PasteWindows(2, 2, window_x_mm=0.6, gap_mm=0.1), PasteWindows(2, 2, coverage=1.2),
                PasteWindows(2, 2, coverage=0.0), PasteWindows(2, 2, coverage=True)):
        with pytest.raises(ValueError):
            bad.validate("49")


def test_the_gap_belongs_to_the_explicit_size_only():
    """@brief Cells fix the gap of a coverage grid; an explicit size needs its gap."""
    with pytest.raises(ValueError):
        PasteWindows(2, 2, coverage=0.65, gap_mm=0.2).validate("49")
    with pytest.raises(ValueError):
        PasteWindows(2, 2, window_x_mm=0.6, window_y_mm=0.6).validate("49")
    PasteWindows(2, 2, window_x_mm=0.6, window_y_mm=0.6, gap_mm=0.0).validate("49")


def test_a_via_needs_copper_around_its_hole():
    """@brief Diameter above the drill is a via; at or below it there is no ring."""
    replace(LIBRARY_VIAS, diameter_mm=0.21).validate("49")
    with pytest.raises(ValueError):
        replace(LIBRARY_VIAS, diameter_mm=0.2).validate("49")


def test_holes_that_would_merge_are_refused_only_where_there_is_a_neighbour():
    """@brief A pitch at or below the drill merges two holes; one column has no neighbour on X."""
    with pytest.raises(ValueError):
        replace(LIBRARY_VIAS, pitch_x_mm=0.2).validate("49")
    replace(LIBRARY_VIAS, columns=1, pitch_x_mm=0.2).validate("49")


def test_unknown_mask_or_fill_words_are_refused():
    """@brief Only the declared words: «tented»/«open» and the three fills."""
    replace(LIBRARY_VIAS, mask="open", fill="filled_capped").validate("49")
    for bad in (replace(LIBRARY_VIAS, mask="half"), replace(LIBRARY_VIAS, fill="glued")):
        with pytest.raises(ValueError):
            bad.validate("49")


def test_back_copper_needs_vias_and_a_treatment_needs_something():
    """@brief A B.Cu copy without vias is copper joined by its number only; an empty treatment declares nothing."""
    ExposedPadTreatment("49", vias=LIBRARY_VIAS, bottom_land=True).validate()
    for bad in (ExposedPadTreatment("49", paste=PasteWindows(2, 2, coverage=0.5), bottom_land=True),
                ExposedPadTreatment("49"), ExposedPadTreatment("", vias=LIBRARY_VIAS)):
        with pytest.raises(ValueError):
            bad.validate()


def test_two_treatments_of_one_number_are_refused_and_an_empty_list_is_none():
    """@brief One treatment per EP number; «nothing declared» has one form."""
    one = ExposedPadTreatment("49", vias=LIBRARY_VIAS)
    assert normalised_exposed_pads([one]) == (one,)
    assert normalised_exposed_pads([]) is None and normalised_exposed_pads(None) is None
    with pytest.raises(ValueError):
        normalised_exposed_pads([one, one])
    with pytest.raises(ValueError):
        normalised_exposed_pads([{"number": "49", "vias": asdict(LIBRARY_VIAS), "colour": "red"}])


def test_a_treatment_must_name_an_smd_land_of_the_geometry():
    """@brief «49» is an SMD land: accepted; «1» exists but «77» does not, and a plated pin is no land."""
    _treated(vias=LIBRARY_VIAS).validate()
    with pytest.raises(ValueError):
        _qfn(exposed_pads=[ExposedPadTreatment("77", vias=LIBRARY_VIAS)]).validate()
    geometry = _qfn(exposed_pads=[ExposedPadTreatment("50", vias=LIBRARY_VIAS)])
    geometry.pins.append(PinSpec("50", 0.0, 6.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0))
    with pytest.raises(ValueError):
        geometry.validate()


def test_a_treatment_survives_a_save_and_a_reload_and_stays_out_of_the_analysis_key():
    """@brief asdict -> JSON -> package_from_mapping gives the same geometry and file; the analysed mapping ignores it."""
    geometry = _treated(paste=PasteWindows(4, 4, coverage=0.65), vias=replace(LIBRARY_VIAS, fill="plugged"),
                        bottom_land=True)
    geometry.validate()
    reloaded = package_from_mapping(json.loads(json.dumps(asdict(geometry))))
    assert reloaded == geometry
    assert _strip_uuids(build_package(reloaded).render()) == _strip_uuids(build_package(geometry).render())
    assert analysed_geometry_mapping(geometry) == analysed_geometry_mapping(_qfn())
    assert "exposed_pads" not in analysed_geometry_mapping(geometry)


def test_without_a_treatment_the_file_is_the_one_written_before():
    """@brief No field, None and an empty list write the same bytes (the pinned digests are in test_footprint_local_overrides)."""
    plain = _strip_uuids(build_package(_qfn()).render())
    assert _strip_uuids(build_package(_qfn(exposed_pads=[])).render()) == plain
    assert '"F.Paste"' in plain and "thru_hole" not in plain


@pytest.mark.parametrize("value", [[{"number": "1", "vias": asdict(LIBRARY_VIAS)}], "none"], ids=["mapping", "text"])
def test_an_answer_never_delivers_a_treatment(value):
    """@brief A model's «exposed_pads», well-formed or not, is dropped and named; a saved project keeps it."""
    pads = [_pin("1", 0.0), _pin("2", 2.54)]
    data = _main(pads)
    data["package_geometry"]["exposed_pads"] = value
    params = _run(data)
    assert params.package_geometry is not None and "exposed_pads" not in params.package_geometry
    assert any("exposed_pads" in line for line in params.notes.splitlines())


def test_an_answer_without_a_treatment_has_no_note_about_it():
    """@brief Negative of the above: nothing dropped, nothing named."""
    params = _run(_main([_pin("1", 0.0), _pin("2", 2.54)]))
    assert "exposed_pads" not in params.notes


# ── Layout: the KiCad library's own numbers ────────────────────────────────

def test_coverage_windows_reproduce_the_library_qfn48_ep():
    """@brief 4 x 4 at 65 % on a 5.6 mm rect EP: 1.13 mm windows at ±0.7 / ±2.1, as QFN-48-1EP_7x7mm."""
    layout = exposed_pad_layout("rect", 5.6, 5.6, ExposedPadTreatment("49", paste=PasteWindows(4, 4, coverage=0.65)))
    assert {(w.size_x, w.size_y) for w in layout.windows} == {(1.13, 1.13)}
    assert sorted({round(w.x, 6) for w in layout.windows}) == [-2.1, -0.7, 0.7, 2.1]
    assert layout.windows[0].corner_ratio == pytest.approx(0.221239, abs=1e-6)
    assert layout.coverage == pytest.approx(16 * (1.13 ** 2 - (4 - math.pi) * 0.25 ** 2) / 5.6 ** 2)
    assert layout.reduced_windows == layout.omitted_windows == 0


@pytest.mark.parametrize("size, grid, expected", [
    ((1.7, 1.7), (2, 2), (0.69, 0.69)),     # QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm
    ((1.3, 2.2), (2, 2), (0.52, 0.89)),     # DFN-10-1EP_2.6x2.6mm_P0.5mm_EP1.3x2.2mm
])
def test_coverage_windows_reproduce_small_library_eps(size, grid, expected):
    """@brief Cells scaled by sqrt(0.65) and rounded to 0.01 mm, ratio 0.25 below a 1 mm side."""
    layout = exposed_pad_layout("rect", *size, ExposedPadTreatment("1", paste=PasteWindows(*grid, coverage=0.65)))
    assert {(w.size_x, w.size_y) for w in layout.windows} == {expected}
    assert all(w.corner_ratio == 0.25 for w in layout.windows)


def test_with_the_library_vias_the_inner_windows_shrink_to_its_108():
    """@brief The 0.05 mm clearance from the drills gives the library's 1.08 inside; the edge windows give way more."""
    layout = exposed_pad_layout("rect", 5.6, 5.6, ExposedPadTreatment(
        "49", paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS))
    inner = [w for w in layout.windows if abs(w.x) < 1 and abs(w.y) < 1]
    assert {(w.size_x, w.size_y) for w in inner} == {(1.08, 1.08)}
    assert len(layout.vias) == 25 and layout.omitted_vias == 0          # flush with the 2.8 mm edge
    assert layout.reduced_windows == 16 and layout.coverage < 0.65
    # Every window keeps the clearance from every hole.
    for window in layout.windows:
        radius = min(0.25 * min(window.size_x, window.size_y), 0.25)
        hx, hy = window.size_x / 2 - radius, window.size_y / 2 - radius
        for vx, vy in layout.vias:
            gap = math.hypot(max(abs(vx - window.x) - hx, 0), max(abs(vy - window.y) - hy, 0)) - radius - 0.1
            assert gap >= DEFAULT_VIA_PASTE_CLEARANCE_MM - 1e-6


def test_no_clearance_keeps_the_asked_windows_over_the_vias():
    """@brief via_clearance_mm None: the windows keep 1.13 mm (the check then reports the holes)."""
    layout = exposed_pad_layout("rect", 5.6, 5.6, ExposedPadTreatment(
        "49", paste=PasteWindows(4, 4, coverage=0.65, via_clearance_mm=None), vias=LIBRARY_VIAS))
    assert {(w.size_x, w.size_y) for w in layout.windows} == {(1.13, 1.13)} and layout.reduced_windows == 0


def test_a_rounded_land_drops_the_corner_vias_a_square_one_keeps():
    """@brief Same grid: the roundrect corner (radius 1.4 mm) leaves the four corner vias out, the rect keeps 25."""
    treatment = ExposedPadTreatment("49", vias=LIBRARY_VIAS)
    assert len(exposed_pad_layout("rect", 5.6, 5.6, treatment).vias) == 25
    rounded = exposed_pad_layout("roundrect", 5.6, 5.6, treatment)
    assert rounded.omitted_vias == 4 and (2.55, 2.55) not in rounded.vias


def test_explicit_windows_sit_on_their_pitch_centred_on_the_land():
    """@brief 1.0 x 0.8 windows with 0.3 mm gap: centres 1.3 / 1.1 mm apart, symmetric about 0."""
    layout = exposed_pad_layout("rect", 4.0, 3.0, ExposedPadTreatment(
        "9", paste=PasteWindows(2, 3, window_x_mm=1.0, window_y_mm=0.8, gap_mm=0.3)))
    assert sorted({round(w.x, 6) for w in layout.windows}) == [-1.3, 0.0, 1.3]
    assert sorted({round(w.y, 6) for w in layout.windows}) == [-0.55, 0.55]
    assert layout.reduced_windows == 0


def test_windows_that_do_not_fit_the_copper_are_reduced_symmetrically():
    """@brief Explicit windows wider than the land: the outer two shrink alike, the middle one stays."""
    layout = exposed_pad_layout("rect", 3.0, 1.0, ExposedPadTreatment(
        "9", paste=PasteWindows(1, 3, window_x_mm=0.9, window_y_mm=0.6, gap_mm=0.2)))
    by_x = {round(w.x, 6): (w.size_x, w.size_y) for w in layout.windows}
    assert by_x[0.0] == (0.9, 0.6) and by_x[-1.1] == by_x[1.1] and by_x[1.1][0] < 0.9
    assert layout.reduced_windows == 2


# ── Writer ────────────────────────────────────────────────────────────────

def test_the_writer_follows_the_library_convention():
    """@brief EP on F.Cu + F.Mask, windows "" on F.Paste, vias «49» on *.Cu, B.Cu copy; all after the pins."""
    geometry = _treated(paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS, bottom_land=True)
    footprint = build_package(geometry)
    count = len(geometry.pins)
    assert [pad.number for pad in footprint.pads[:count]] == [pin.number for pin in geometry.pins]
    assert all(pad.exposed_pad_role is None for pad in footprint.pads[:count])
    assert list(footprint.pads[count - 1].layers) == ["F.Cu", "F.Mask"]
    windows, vias, back = (_roles(footprint, role) for role in ("paste_window", "thermal_via", "bottom_land"))
    assert min(windows + vias + back) == count and len(windows) == 16 and len(vias) == 25 and len(back) == 1
    assert all(footprint.pads[i].number == "" and list(footprint.pads[i].layers) == ["F.Paste"] for i in windows)
    assert all(footprint.pads[i].number == "49" and list(footprint.pads[i].layers) == ["*.Cu"]
               and footprint.pads[i].drill == 0.2 for i in vias)
    assert list(footprint.pads[back[0]].layers) == ["B.Cu"]
    text = footprint.render()
    assert "(roundrect_rratio 0.231481)" in text          # 0.25 / 1.08, as the library
    assert footprint.attr == "smd"                        # vias do not make the part through-hole


def test_vias_alone_keep_the_land_paste_and_open_vias_open_the_mask():
    """@brief Without windows the land keeps F.Paste; «open» vias add *.Mask, «tented» do not."""
    footprint = build_package(_treated(vias=replace(LIBRARY_VIAS, mask="open")))
    land = next(pad for pad in footprint.pads if pad.number == "49" and pad.pad_type == "smd")
    assert "F.Paste" in land.layers
    assert all(list(footprint.pads[i].layers) == ["*.Cu", "*.Mask"] for i in _roles(footprint, "thermal_via"))


def test_a_declared_fill_is_noted_in_the_description_and_only_then():
    """@brief «plugged» goes in the descr (KiCad refuses it in a pad); no fill, no note."""
    noted = build_package(_treated(vias=replace(LIBRARY_VIAS, fill="plugged")))
    assert THERMAL_VIA_FILL_NOTE.format(number="49", fill="plugged") in noted.description
    assert "thermal vias" not in build_package(_treated(vias=LIBRARY_VIAS)).description


def test_a_rotated_land_turns_its_grids_with_it():
    """@brief A package turned by 30 degrees: every window and via is the unturned one turned about the centre."""
    treatment = dict(paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS)
    flat = build_package(_treated(**treatment))
    turned = build_package(_treated(**treatment, orientation=30.0))
    angle = math.radians(30.0)
    for a, b in zip(flat.pads, turned.pads):
        if a.exposed_pad_role is None:
            continue
        x, y = a.at
        expected = (x * math.cos(angle) + y * math.sin(angle), -x * math.sin(angle) + y * math.cos(angle))
        assert b.at == pytest.approx(expected, abs=2e-6) and b.size == a.size
    assert fc.check_exposed_pad(turned) == []
    # Symmetric about the land centre (0, 0): the windows' centres cancel.
    windows = [turned.pads[i].at for i in _roles(turned, "paste_window")]
    assert sum(x for x, _ in windows) == pytest.approx(0, abs=1e-5)


def test_a_split_ep_gets_its_windows_per_land_never_across_the_gap():
    """@brief Two lands «49» side by side: each gets its own 2 x 2 grid inside its own copper."""
    geometry = _qfn(exposed_pads=[ExposedPadTreatment("49", paste=PasteWindows(2, 2, coverage=0.65))])
    geometry.pins[-1] = PinSpec("49", -1.4, 0.0, 2.6, 5.6, shape="rect")
    geometry.pins.append(PinSpec("49", 1.4, 0.0, 2.6, 5.6, shape="rect"))
    footprint = build_package(geometry)
    windows = _roles(footprint, "paste_window")
    assert len(windows) == 8
    assert sum(footprint.pads[i].at[0] < 0 for i in windows) == 4
    assert all(abs(footprint.pads[i].at[0]) > 0.1 for i in windows)
    assert fc.check_exposed_pad(footprint) == []
    lands = sorted(fc.paste_windows_by_land(footprint))
    assert [footprint.pads[i].number for i in lands] == ["49", "49"]


def test_a_declaration_that_yields_nothing_is_refused():
    """@brief One window over a central via with a clearance: refused; without the clearance: written."""
    via = ThermalVias(1, 1, 1.0, 1.0, 0.3, 0.6)
    with pytest.raises(ValueError):
        build_package(_treated(paste=PasteWindows(1, 1, coverage=0.65), vias=via, ep_size=(2.0, 2.0)))
    build_package(_treated(paste=PasteWindows(1, 1, coverage=0.65, via_clearance_mm=None), vias=via,
                           ep_size=(2.0, 2.0)))
    with pytest.raises(ValueError):
        build_package(_treated(vias=replace(via, diameter_mm=2.5), ep_size=(2.0, 2.0)))


def test_the_interface_layouts_match_what_is_written():
    """@brief `exposed_pad_layouts` gives the land's index and the same windows the file holds."""
    geometry = _treated(paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS)
    [(number, index, layout)] = exposed_pad_layouts(geometry)
    assert number == "49" and geometry.pins[index].number == "49"
    footprint = build_package(geometry)
    assert len(_roles(footprint, "paste_window")) == len(layout.windows)
    [(land, coverage, _windows)] = fc.exposed_pad_coverage(footprint)
    assert footprint.pads[land].number == "49" and coverage == pytest.approx(layout.coverage, rel=1e-4)


# ── Checks ────────────────────────────────────────────────────────────────

def _bare(*pads) -> Footprint:
    """A footprint holding `pads`."""
    footprint = Footprint(name="T", attr="smd")
    for pad in pads:
        footprint.add_pad(pad)
    return footprint


EP = Pad("9", "smd", "rect", (0.0, 0.0), (3.0, 3.0), ["F.Cu", "F.Mask"])


def _window(x, y, size=0.8):
    """A paste-only window at (x, y)."""
    return Pad("", "smd", "roundrect", (x, y), (size, size), ["F.Paste"], roundrect_rratio=0.25)


def _via(x, y, number="9", diameter=0.5, drill=0.2):
    """A tented via."""
    return Pad(number, "thru_hole", "circle", (x, y), (diameter, diameter), ["*.Cu"], drill=drill)


def test_a_window_reaching_beyond_its_land_is_an_error_one_inside_is_not():
    """@brief Same window, inside the EP or half over its edge."""
    assert fc.check_exposed_pad(_bare(EP, _window(0.5, 0.5))) == []
    findings = fc.check_exposed_pad(_bare(EP, _window(1.4, 0.0)))
    assert _codes(findings) == ["paste_window_outside"] and findings[0].severity == "error"
    assert findings[0].pads == (0, 1)


def test_a_paste_only_pad_on_no_land_is_not_judged():
    """@brief A pin-in-paste overprint around a plated pin overlaps no SMD land: no finding."""
    pin = Pad("1", "thru_hole", "circle", (5.0, 0.0), (1.7, 1.7), ["*.Cu", "*.Mask"], drill=1.0)
    assert fc.check_exposed_pad(_bare(EP, pin, _window(5.0, 0.0, size=2.2))) == []
    assert fc.paste_windows_by_land(_bare(EP, pin, _window(5.0, 0.0, size=2.2))) == {}


def test_a_via_sticking_out_of_its_land_is_a_warning_a_flush_one_is_not():
    """@brief The via copper flush with the EP edge (library) passes; 0.1 mm further it widens the land."""
    assert fc.check_exposed_pad(_bare(EP, _via(1.25, 0.0))) == []
    assert _codes(fc.check_exposed_pad(_bare(EP, _via(1.35, 0.0)))) == ["thermal_via_edge"]


def test_a_plated_pin_numbered_otherwise_or_beside_the_land_is_no_thermal_via():
    """@brief The via rule reads «numbered like the land and inside it»: another number, or outside, is a pin."""
    assert fc.thermal_vias(_bare(EP, _via(1.35, 0.0, number="10"))) == {}
    assert fc.thermal_vias(_bare(EP, _via(1.8, 0.0))) == {}
    assert fc.thermal_vias(_bare(EP, _via(0.0, 0.0))) == {1: [0]}


def test_paste_over_a_via_hole_is_a_warning_paste_beside_it_is_not():
    """@brief A window covering the hole (or the land's own paste) warns; a window clear of it does not."""
    assert fc.check_exposed_pad(_bare(EP, _window(0.6, 0.6), _via(-0.6, -0.6))) == []
    findings = fc.check_exposed_pad(_bare(EP, _window(0.6, 0.6), _via(0.6, 0.6)))
    assert _codes(findings) == ["thermal_via_paste"] and set(findings[0].pads) == {1, 2}
    own_paste = replace(EP, layers=["F.Cu", "F.Paste", "F.Mask"])
    assert _codes(fc.check_exposed_pad(_bare(own_paste, _via(0.6, 0.6)))) == ["thermal_via_paste"]


def test_the_generated_footprint_is_clean_unless_the_clearance_is_dropped():
    """@brief Library grids with the default clearance: no finding; with none, the windows cover the edge holes."""
    clean = build_package(_treated(paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS, bottom_land=True))
    assert not {"paste_window_outside", "thermal_via_edge", "thermal_via_paste", "pads_overlap"} & set(
        _codes(fc.check_footprint_geometry(clean)))
    covered = build_package(_treated(paste=PasteWindows(4, 4, coverage=0.65, via_clearance_mm=None),
                                     vias=LIBRARY_VIAS))
    assert "thermal_via_paste" in _codes(fc.check_footprint_geometry(covered))


def test_the_via_ring_is_judged_by_the_existing_ring_rule():
    """@brief The library's 0.5 / 0.2 via keeps the 0.15 mm ring; a 0.4 / 0.2 via (0.1 mm) is flagged."""
    assert "annular_ring" not in _codes(fc.check_footprint_geometry(build_package(_treated(vias=LIBRARY_VIAS))))
    thin = build_package(_treated(vias=replace(LIBRARY_VIAS, diameter_mm=0.4)))
    assert "annular_ring" in _codes(fc.check_footprint_geometry(thin))


def test_coverage_is_reported_only_for_lands_with_windows():
    """@brief A land with windows has a coverage value; a footprint without windows has none."""
    assert fc.exposed_pad_coverage(build_package(_qfn())) == []
    [(_land, coverage, windows)] = fc.exposed_pad_coverage(_bare(EP, _window(0.5, 0.5, size=1.0)))
    assert windows == (1,) and coverage == pytest.approx((1.0 - (4 - math.pi) * 0.25 ** 2) / 9.0)


# ── KiCad acceptance (skipped without kicad-cli) ────────────────────────────

def _cli():
    """kicad-cli, or skip the test."""
    cli = find_kicad_cli()
    if not cli:
        pytest.skip("KiCad CLI not installed")
    return cli


def _run_cli(*args):
    """Run kicad-cli without a console window."""
    return subprocess.run([_cli(), *args], capture_output=True, timeout=300,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def test_kicad_plots_one_paste_shape_per_window_and_none_for_the_land(tmp_path):
    """@brief fp export svg exits 0; F.Paste holds the 16 windows only, while the untreated EP plots its own."""
    _cli()
    library = tmp_path / "ep.pretty"
    build_package(_treated(paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS, bottom_land=True)
                  ).save(str(library / "EPQ.kicad_mod"))
    plain = _qfn()
    plain.name = "EPN"
    build_package(plain).save(str(library / "EPN.kicad_mod"))
    # kicad-cli writes into an existing folder only (as `plot_layers` does).
    (tmp_path / "svg").mkdir()
    done = _run_cli("fp", "export", "svg", "-o", str(tmp_path / "svg"), "-l", "F.Paste", str(library))
    assert done.returncode == 0, done.stderr
    from local_overrides_fixtures import plotted_shapes
    treated = plotted_shapes((tmp_path / "svg" / "EPQ.svg").read_text(encoding="utf-8"))
    untreated = plotted_shapes((tmp_path / "svg" / "EPN.svg").read_text(encoding="utf-8"))
    # The plot marks every drilled hole on every layer (a disc of the drill
    # radius, as on the mask plots of tests/test_footprint_openings_kicad.py):
    # the 25 via holes are those marks, not paste.
    holes = [shape for shape in treated if shape[0] == "disc" and abs(shape[2] - 0.1) < 1e-6]
    paste = [shape for shape in treated if shape not in holes]
    assert len(holes) == 25
    # 24 signal pads in both; 16 windows instead of one EP.
    assert len(paste) == 24 + 16 and len(untreated) == 24 + 1


def test_kicad_refuses_a_malformed_pad_token_in_the_same_footprint(tmp_path):
    """@brief Control: the export above is a real acceptance -- one unknown token in a via fails it."""
    _cli()
    library = tmp_path / "bad.pretty"
    library.mkdir()
    text = build_package(_treated(vias=LIBRARY_VIAS)).render().replace("(drill 0.2)", "(drill_bogus 0.2)", 1)
    (library / "BAD.kicad_mod").write_text(text, encoding="utf-8")
    (tmp_path / "svg").mkdir()
    done = _run_cli("fp", "export", "svg", "-o", str(tmp_path / "svg"), str(library))
    assert done.returncode != 0


_BOARD_LAYERS = ('(0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user "F.Silkscreen") '
                 '(7 "B.SilkS" user "B.Silkscreen") (1 "F.Mask" user) (3 "B.Mask" user) (13 "F.Paste" user) '
                 '(15 "B.Paste" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user "F.Courtyard") '
                 '(29 "B.CrtYd" user "B.Courtyard") (35 "F.Fab" user) (33 "B.Fab" user)')


def _drc(footprint, tmp_path):
    """kicad-cli's DRC violation types for `footprint` alone on a two-layer board."""
    placed = footprint.render().rstrip().rstrip(")") + "\t(at 100 100)\n)\n"
    board = ('(kicad_pcb (version 20260206) (generator "kicadgen_tool") (generator_version "10.0")\n'
             f'\t(general (thickness 1.6)) (paper "A4") (layers {_BOARD_LAYERS})\n'
             "\t(setup (pad_to_mask_clearance 0))\n" + placed +
             '\t(gr_rect (start 80 80) (end 180 140) (stroke (width 0.05) (type default)) (fill none)'
             ' (layer "Edge.Cuts") (uuid "55555555-5555-5555-5555-555555555555"))\n)\n')
    path = tmp_path / "b.kicad_pcb"
    path.write_text(board, encoding="utf-8")
    report = tmp_path / "drc.json"
    done = _run_cli("pcb", "drc", "--format", "json", "-o", str(report), str(path))
    assert done.returncode == 0, done.stderr
    return Counter(v["type"] for v in json.loads(report.read_text(encoding="utf-8"))["violations"])


def test_kicad_drc_finds_nothing_in_the_generated_footprint_and_flags_crowded_holes(tmp_path):
    """@brief A 0.3 mm via grid passes KiCad's DRC; the library's 0.2 mm drill and a crowded grid do not.

    Measured with kicad-cli 10.0 `pcb drc` (2026-11-19) on a board with
    KiCad's default constraints: the library's own 0.2 mm via drill is
    reported «drill_out_of_range» (the board's default minimum through hole
    is larger) and nothing else, so a user keeping it must lower the
    board's minimum; vias 0.1 mm apart break the default hole-to-hole.
    """
    _cli()
    clean = build_package(_treated(paste=PasteWindows(4, 4, coverage=0.65),
                                   vias=replace(LIBRARY_VIAS, drill_mm=0.3, diameter_mm=0.6), bottom_land=True))
    (tmp_path / "a").mkdir()
    assert _drc(clean, tmp_path / "a") == Counter()
    library = build_package(_treated(paste=PasteWindows(4, 4, coverage=0.65), vias=LIBRARY_VIAS, bottom_land=True))
    (tmp_path / "c").mkdir()
    assert _drc(library, tmp_path / "c") == Counter({"drill_out_of_range": 25})
    crowded = build_package(_treated(paste=PasteWindows(4, 4, coverage=0.65),
                                     vias=replace(LIBRARY_VIAS, pitch_x_mm=0.4, pitch_y_mm=0.4, drill_mm=0.3,
                                                  diameter_mm=0.35)))
    (tmp_path / "b").mkdir()
    assert _drc(crowded, tmp_path / "b")["hole_to_hole"] > 0
