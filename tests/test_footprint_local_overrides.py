"""@brief KiCad local overrides of pads and footprints: model, writer, persistence, effective openings.

The numbers of the opening tests are the ones kicad-cli 10.0 plotted
(`fp export svg` on F.Paste and F.Mask, 2026-11-18) for pads of 2 x 1 mm.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import hashlib
import json
import re
import subprocess

import pytest

from kicadgen.core.footprint import (KICAD_OVERRIDE_LIMIT_MM, LOCAL_OVERRIDE_TOKENS, ZONE_CONNECT_TOKENS,
                                     Footprint, LocalOverrides, Pad, mask_opening_size, normalised_overrides,
                                     overrides_signature, overrides_signature_from_node, pad_takes_margins,
                                     paste_opening_size, solder_mask_margin, solder_paste_margins)
from kicadgen.core.package_geometry import (PackageGeometry, PinSpec, analysed_geometry_mapping,
                                            package_from_mapping)
from kicadgen.generators.package import build_package
from kicadgen.generators.pin_header import PinHeaderParams, build_pin_header, validated_pad_override_entry
from kicadgen.services import footprint_draft
from kicadgen.services.symbol_draft import fingerprint
from kicadgen.services.system_dependencies import find_kicad_cli
from local_overrides_fixtures import (FOOTPRINT_MARGINS, SIZE_CASES, direct_footprint, package_geometry,
                                      reference_footprints)

SMD = ["F.Cu", "F.Paste", "F.Mask"]

#: SHA-256 of the rendered text, uuids blanked, of `reference_footprints()`
#: as the writer produced it at commit 841e03f, BEFORE the overrides existed
#: (computed on 2026-11-18 by rendering the three footprints with the
#: untouched core/footprint.py, generators/package.py and pin_header.py).
PINNED_WITHOUT_OVERRIDES = {
    "package": "3f1a9e8ab21e3cbab8a2f735090cb0015e53551cefb98034fa5a7e6fd4df90e6",
    "header": "50ad571c459f206e352562f45678446bad255b153a48eb41101eacb58d258419",
    "direct": "761916ba4b328ddbffb08f9dfb64c9ffcf7ba0ac8a56ac46e38f01a40c044626",
}

EVERY_PAD_OVERRIDE = LocalOverrides(
    solder_mask_margin_mm=-0.05, solder_paste_margin_mm=-0.01, solder_paste_margin_ratio=-0.2,
    clearance_mm=0.15, zone_connect="thermal_relief", thermal_bridge_width_mm=0.3, thermal_gap_mm=0.4)

EVERY_FOOTPRINT_OVERRIDE = LocalOverrides(
    solder_mask_margin_mm=0.03, solder_paste_margin_mm=-0.02, solder_paste_margin_ratio=-0.1,
    clearance_mm=0.2, zone_connect="solid")


def _uuidless(footprint) -> str:
    """The rendered footprint with every uuid blanked."""
    return re.sub(r'\(uuid "[^"]*"\)', "(uuid)", footprint.render())


def _pad(overrides=None, layers=SMD, shape="rect", number="1", at=(0.0, 0.0), size=(2.0, 1.0)) -> Pad:
    """A 2 x 1 mm SMD pad, the one measured with kicad-cli."""
    return Pad(number, "smd", shape, at, size, layers, overrides=overrides,
               roundrect_rratio=0.25 if shape == "roundrect" else None)


# ── Writer: nothing set writes nothing ─────────────────────────────────────

@pytest.mark.parametrize("name", sorted(PINNED_WITHOUT_OVERRIDES))
def test_a_footprint_without_overrides_is_byte_identical_to_the_writer_before_them(name):
    """@brief No override set: the file is the one written before the overrides existed."""
    text = _uuidless(reference_footprints()[name])
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == PINNED_WITHOUT_OVERRIDES[name]


def test_one_override_changes_the_file_and_an_empty_object_does_not():
    """@brief An empty `LocalOverrides` means «none»; a set field, zero included, is written."""
    plain = _uuidless(direct_footprint())
    empty = direct_footprint()
    empty.overrides = LocalOverrides()
    empty.pads[0].overrides = LocalOverrides()
    assert _uuidless(empty) == plain
    zero = direct_footprint()
    zero.pads[0].overrides = LocalOverrides(solder_paste_margin_mm=0.0)
    assert _uuidless(zero) != plain
    assert "(solder_paste_margin 0)" in _uuidless(zero)


# ── Writer: KiCad's tokens, order and place ────────────────────────────────

def _token_lines(text: str) -> list:
    """The stripped lines of a rendered node, one token per line."""
    return [line.strip() for line in text.splitlines()]


def test_pad_overrides_are_written_in_kicads_order_between_the_shape_options_and_the_uuid():
    """@brief The order kicad-cli 10.0 re-saves: mask, paste, ratio, clearance, zone, spoke, gap."""
    pad = _pad(EVERY_PAD_OVERRIDE, shape="roundrect")
    lines = _token_lines(re.sub(r'\(uuid "[^"]*"\)', "(uuid)", pad.to_sexpr().render(0)))
    start = lines.index("(roundrect_rratio 0.25)")
    assert lines[start + 1:start + 9] == [
        "(solder_mask_margin -0.05)", "(solder_paste_margin -0.01)", "(solder_paste_margin_ratio -0.2)",
        "(clearance 0.15)", "(zone_connect 1)", "(thermal_bridge_width 0.3)", "(thermal_gap 0.4)", "(uuid)"]


def test_footprint_overrides_are_written_between_the_properties_and_the_attribute():
    """@brief Footprint level: after the Description property, before `(attr ...)`."""
    footprint = direct_footprint()
    footprint.overrides = EVERY_FOOTPRINT_OVERRIDE
    lines = _token_lines(_uuidless(footprint))
    first = lines.index("(solder_mask_margin 0.03)")
    assert lines[first:first + 6] == [
        "(solder_mask_margin 0.03)", "(solder_paste_margin -0.02)", "(solder_paste_margin_ratio -0.1)",
        "(clearance 0.2)", "(zone_connect 2)", "(attr smd)"]
    description = max(i for i, line in enumerate(lines) if line.startswith('(property "Description"'))
    assert description < first


def test_every_zone_connection_name_has_kicads_integer():
    """@brief none 0, thermal relief 1, solid 2, thermal relief for PTH 3; inherit is absent."""
    assert ZONE_CONNECT_TOKENS == {"none": 0, "thermal_relief": 1, "solid": 2, "tht_thermal_relief": 3}
    for name, number in ZONE_CONNECT_TOKENS.items():
        assert f"(zone_connect {number})" in _pad(LocalOverrides(zone_connect=name)).to_sexpr().render(0)
    assert "zone_connect" not in _pad().to_sexpr().render(0)


# ── Validation ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("fields", [
    {"solder_mask_margin_mm": -0.05}, {"solder_mask_margin_mm": 0.0}, {"solder_paste_margin_mm": -0.2},
    {"solder_paste_margin_ratio": -0.5}, {"solder_paste_margin_ratio": -1.0}, {"clearance_mm": 0.0},
    {"clearance_mm": 0.35}, {"zone_connect": "none"}, {"thermal_bridge_width_mm": 0.3, "thermal_gap_mm": 0.2},
    # Thermal values without a thermal connection are kept, as KiCad keeps them.
    {"zone_connect": "solid", "thermal_gap_mm": 0.2},
])
def test_values_kicad_can_hold_are_accepted_on_a_pad(fields):
    """@brief Negative margins, zero and a paste-removing ratio are real values."""
    assert _pad(fields).overrides == LocalOverrides(**fields)


@pytest.mark.parametrize("fields", [
    {"solder_mask_margin_mm": float("nan")}, {"solder_mask_margin_mm": float("inf")},
    {"solder_paste_margin_mm": "0.1"}, {"solder_paste_margin_ratio": True}, {"clearance_mm": -0.01},
    {"zone_connect": 2}, {"zone_connect": "inherit"}, {"thermal_bridge_width_mm": 0.0},
    {"thermal_gap_mm": -0.2}, {"paste_margin": -0.1},
])
def test_values_out_of_contract_are_refused_on_a_pad(fields):
    """@brief Non-finite, wrong type, negative clearance, non-positive thermal value, unknown name."""
    with pytest.raises(ValueError):
        _pad(fields)
    with pytest.raises(ValueError):
        PinSpec("1", 0, 0, 2, 1, overrides=fields).validate()


def test_thermal_values_belong_to_pads_and_are_refused_on_a_footprint():
    """@brief The same value is valid on a pad and refused at footprint level, where KiCad has no such token."""
    thermal = {"thermal_bridge_width_mm": 0.3}
    assert normalised_overrides(thermal, "pad") == LocalOverrides(thermal_bridge_width_mm=0.3)
    with pytest.raises(ValueError):
        normalised_overrides(thermal, "footprint")
    footprint = direct_footprint()
    footprint.overrides = thermal
    with pytest.raises(ValueError):
        footprint.render()
    geometry = replace(package_geometry(), overrides=thermal)
    with pytest.raises(ValueError):
        geometry.validate()
    with pytest.raises(ValueError):
        PinHeaderParams(overrides=thermal).validate()


def test_an_override_assigned_after_construction_is_validated_when_written():
    """@brief The writer never emits a value the constructor would have refused."""
    pad = _pad()
    pad.overrides = LocalOverrides(clearance_mm=-1.0)
    with pytest.raises(ValueError):
        pad.to_sexpr()
    pad.overrides = LocalOverrides(clearance_mm=1.0)
    assert "(clearance 1)" in pad.to_sexpr().render(0)


# ── Effective openings: precedence and formula, as kicad-cli plotted them ──

@pytest.mark.parametrize("pad_overrides, paste, mask", SIZE_CASES)
def test_effective_openings_match_what_kicad_plots(pad_overrides, paste, mask):
    """@brief Pad overrides footprint, margin and ratio are inherited apart and added.

    The typed sizes are the ones kicad-cli plotted; where KiCad is installed
    tests/test_footprint_openings_kicad.py plots them again and checks them.
    """
    pad = _pad(pad_overrides)
    assert paste_opening_size(pad, FOOTPRINT_MARGINS) == pytest.approx(paste)
    assert mask_opening_size(pad, FOOTPRINT_MARGINS) == pytest.approx(mask)


def test_margin_and_ratio_are_inherited_independently():
    """@brief A pad margin does not hide the footprint's ratio; a pad ratio of 0 does."""
    footprint_ratio = LocalOverrides(solder_paste_margin_ratio=-0.1)
    assert paste_opening_size(_pad(), footprint_ratio) == pytest.approx((1.6, 0.8))
    assert paste_opening_size(_pad({"solder_paste_margin_mm": -0.1}), footprint_ratio) == pytest.approx((1.4, 0.6))
    assert paste_opening_size(_pad({"solder_paste_margin_ratio": 0.0}), footprint_ratio) == pytest.approx((2.0, 1.0))


def test_a_margin_beyond_half_the_pad_closes_the_opening_and_a_smaller_one_does_not():
    """@brief The opening vanishes at minus half the side; just above it still exists."""
    assert paste_opening_size(_pad({"solder_paste_margin_ratio": -0.6})) == (0.0, 0.0)
    assert mask_opening_size(_pad({"solder_mask_margin_mm": -0.6})) == pytest.approx((1.0, 0.0))
    assert solder_mask_margin(_pad({"solder_mask_margin_mm": -0.6})) == -0.5
    assert min(paste_opening_size(_pad({"solder_paste_margin_ratio": -0.4}))) > 0
    assert mask_opening_size(_pad({"solder_mask_margin_mm": -0.4})) == pytest.approx((1.2, 0.2))


def test_an_aperture_pad_without_copper_takes_no_margin_and_a_copper_pad_does():
    """@brief KiCad plots a paste/mask-only pad as it is, whatever margin it or its footprint sets."""
    own = {"solder_paste_margin_mm": -0.1, "solder_mask_margin_mm": 0.1}
    aperture = _pad(own, layers=["F.Paste", "F.Mask"])
    assert not pad_takes_margins(aperture)
    assert paste_opening_size(aperture, FOOTPRINT_MARGINS) == (2.0, 1.0)
    assert mask_opening_size(aperture, FOOTPRINT_MARGINS) == (2.0, 1.0)
    copper = _pad(own)
    assert pad_takes_margins(copper)
    assert paste_opening_size(copper, FOOTPRINT_MARGINS) == pytest.approx((1.8, 0.8))


def test_a_pad_without_the_layer_has_no_opening():
    """@brief No paste layer, no paste aperture; no mask layer, no mask opening."""
    through = Pad("1", "thru_hole", "circle", (0, 0), (1.7, 1.7), ["*.Cu", "*.Mask"], drill=1.0)
    assert paste_opening_size(through) is None
    assert mask_opening_size(through) == (1.7, 1.7)
    covered = _pad(layers=["F.Cu"])
    assert mask_opening_size(covered) is None and paste_opening_size(covered) is None


def test_the_board_values_apply_only_when_neither_pad_nor_footprint_sets_one():
    """@brief Board default last in the chain: pad, then footprint, then board."""
    assert solder_mask_margin(_pad(), None, board_margin_mm=0.05) == 0.05
    assert solder_mask_margin(_pad(), LocalOverrides(solder_mask_margin_mm=0.0), board_margin_mm=0.05) == 0.0
    assert solder_paste_margins(_pad(), None, board_margin_mm=-0.02, board_ratio=-0.1) == pytest.approx(
        (-0.22, -0.12))
    assert solder_paste_margins(_pad({"solder_paste_margin_ratio": 0.0}), None, board_ratio=-0.1) == (0.0, 0.0)


# ── Model and persistence ──────────────────────────────────────────────────

def _geometry_with_overrides() -> PackageGeometry:
    """The reference package with a footprint-level override and one on two pads."""
    geometry = package_geometry()
    pins = list(geometry.pins)
    pins[0] = replace(pins[0], overrides=LocalOverrides(solder_mask_margin_mm=0.0, zone_connect="solid"))
    pins[5] = replace(pins[5], overrides={"solder_paste_margin_ratio": -0.2})
    return replace(geometry, pins=pins, overrides={"solder_paste_margin_mm": -0.025})


def test_a_geometry_survives_the_project_round_trip_with_its_overrides():
    """@brief `asdict` -> JSON -> `package_from_mapping` gives back the same pins and footprint overrides."""
    geometry = _geometry_with_overrides()
    geometry.validate()
    restored = package_from_mapping(json.loads(json.dumps(asdict(geometry))))
    assert restored.pins == geometry.pins
    assert restored.overrides == LocalOverrides(solder_paste_margin_mm=-0.025)
    assert restored.pins[5].overrides == LocalOverrides(solder_paste_margin_ratio=-0.2)
    # Zero survives as zero, not as «unset».
    assert restored.pins[0].overrides.solder_mask_margin_mm == 0.0
    assert restored.pins[1].overrides is None


def test_a_project_saved_before_the_overrides_loads_unchanged():
    """@brief A mapping without the key, or with null, is a geometry without overrides."""
    geometry = package_geometry()
    mapping = json.loads(json.dumps(asdict(geometry)))
    old = {key: value for key, value in mapping.items() if key != "overrides"}
    old["pins"] = [{key: value for key, value in pin.items() if key != "overrides"} for pin in mapping["pins"]]
    assert package_from_mapping(old) == geometry
    assert package_from_mapping(mapping) == geometry
    assert all(pin.overrides is None for pin in package_from_mapping(old).pins)


def test_an_empty_override_object_and_none_are_one_pin():
    """@brief «No override» has one stored form, so equal pads compare and hash equal."""
    plain = PinSpec("1", 0, 0, 2, 1)
    empty = PinSpec("1", 0, 0, 2, 1, overrides=LocalOverrides())
    nulls = PinSpec("1", 0, 0, 2, 1, overrides={"clearance_mm": None})
    assert plain == empty == nulls and hash(plain) == hash(empty)
    assert PinSpec("1", 0, 0, 2, 1, overrides={"clearance_mm": 0.0}) != plain


def test_the_overrides_follow_the_pad_through_view_and_orientation():
    """@brief A bottom view turned by 90 degrees moves the pad, not its margins."""
    geometry = replace(_geometry_with_overrides(), source_view="bottom", orientation_deg=90.0)
    seen = geometry.pins_seen_from_top()
    assert [pin.overrides for pin in seen] == [pin.overrides for pin in geometry.pins]


def test_the_package_generator_writes_the_pad_and_footprint_overrides():
    """@brief Each pad carries its pin's overrides, the footprint the geometry's; the others stay plain."""
    footprint = build_package(_geometry_with_overrides())
    assert footprint.overrides == LocalOverrides(solder_paste_margin_mm=-0.025)
    by_number = {pad.number: pad for pad in footprint.pads}
    assert by_number["EP"].overrides == LocalOverrides(solder_paste_margin_ratio=-0.2)
    assert by_number["2"].overrides is None
    text = _uuidless(footprint)
    assert text.count("(solder_paste_margin_ratio -0.2)") == 1
    assert text.count("(solder_paste_margin -0.025)") == 1
    assert text.count("(zone_connect 2)") == 1


def test_the_pin_header_writes_a_pads_overrides_and_the_footprints():
    """@brief The entry "overrides" of a header pad override reaches that pad only."""
    params = PinHeaderParams(
        name="OVR_HDR", rows=2, cols=3, overrides={"solder_mask_margin_mm": 0.05},
        pad_overrides={2: {"shape": "circle", "size": 1.7,
                           "overrides": {"zone_connect": "solid", "clearance_mm": 0.3}}})
    footprint = build_pin_header(params)
    by_number = {pad.number: pad for pad in footprint.pads}
    assert by_number["2"].overrides == LocalOverrides(clearance_mm=0.3, zone_connect="solid")
    assert by_number["1"].overrides is None
    assert footprint.overrides == LocalOverrides(solder_mask_margin_mm=0.05)
    bad = PinHeaderParams(rows=2, cols=3, pad_overrides={
        2: {"shape": "circle", "size": 1.7, "overrides": {"clearance_mm": -0.3}}})
    with pytest.raises(ValueError):
        bad.validate()


# ── Recovery draft written before the pin key existed ──────────────────────

def _state(pins) -> dict:
    """A footprint edit state (JSON form) holding these pin mappings."""
    return {"drawings": [], "texts": {}, "pad_overrides": {}, "package_pins": pins,
            "package_body": None, "anchor": [0.0, 0.0]}


def _old_form(pins) -> list:
    """Pin mappings as the version before the overrides wrote them: without the key."""
    return [{key: value for key, value in pin.items() if key != "overrides"} for pin in pins]


def test_a_draft_written_before_the_overrides_is_still_offered(tmp_path):
    """@brief Old pins lack the key: the draft binds to the same baseline and is completed with null."""
    pins = json.loads(json.dumps([asdict(pin) for pin in package_geometry().pins]))
    moved = [dict(pin) for pin in pins]
    moved[0]["x_mm"] = -2.6
    path = tmp_path / footprint_draft.FOOTPRINT_DRAFT_FILE
    # What the previous version wrote: baseline fingerprint and draft, both without the pin key.
    path.write_text(json.dumps({"version": 1, "baseline": fingerprint(_state(_old_form(pins))),
                                "draft": _state(_old_form(moved))}), encoding="utf-8")
    assert footprint_draft.load_footprint_draft(path, _state(pins)) == _state(moved)


def test_an_old_draft_is_not_bound_to_a_baseline_that_sets_an_override(tmp_path):
    """@brief A baseline holding an override is a state no older version could have fingerprinted."""
    pins = json.loads(json.dumps([asdict(pin) for pin in package_geometry().pins]))
    moved = [dict(pin) for pin in pins]
    moved[0]["x_mm"] = -2.6
    path = tmp_path / footprint_draft.FOOTPRINT_DRAFT_FILE
    path.write_text(json.dumps({"version": 1, "baseline": fingerprint(_state(_old_form(pins))),
                                "draft": _state(_old_form(moved))}), encoding="utf-8")
    with_override = [dict(pin) for pin in pins]
    with_override[1]["overrides"] = asdict(LocalOverrides(clearance_mm=0.2))
    assert footprint_draft.load_footprint_draft(path, _state(with_override)) is None


def test_a_draft_that_edits_an_override_round_trips(tmp_path):
    """@brief The current version's draft: the override edit is the difference that keeps it offered."""
    pins = json.loads(json.dumps([asdict(pin) for pin in package_geometry().pins]))
    edited = [dict(pin) for pin in pins]
    edited[5]["overrides"] = asdict(LocalOverrides(solder_paste_margin_ratio=-0.2))
    path = tmp_path / footprint_draft.FOOTPRINT_DRAFT_FILE
    assert footprint_draft.save_footprint_draft(path, _state(pins), _state(edited))
    assert footprint_draft.load_footprint_draft(path, _state(pins)) == _state(edited)
    # Nothing edited: nothing to offer.
    assert footprint_draft.save_footprint_draft(path, _state(pins), _state(pins))
    assert footprint_draft.load_footprint_draft(path, _state(pins)) is None


# ── KiCad itself (skipped where it is not installed) ───────────────────────

def _every_override_footprint() -> Footprint:
    """A footprint setting every override at both levels."""
    footprint = Footprint(name="OVR_ALL", description="all overrides", attr="smd",
                          overrides=EVERY_FOOTPRINT_OVERRIDE)
    footprint.add_pad(_pad(EVERY_PAD_OVERRIDE, shape="roundrect", at=(-2.0, 0.0)))
    for index, name in enumerate(ZONE_CONNECT_TOKENS):
        footprint.add_pad(_pad(LocalOverrides(zone_connect=name, solder_mask_margin_mm=0.0),
                               number=str(index + 2), at=(2.0 + 3.0 * index, 0.0)))
    return footprint


def _kicad_cli(*arguments):
    """Run kicad-cli; skips the test without KiCad."""
    cli = find_kicad_cli()
    if not cli:
        pytest.skip("KiCad CLI not installed")
    return subprocess.run([cli, *arguments], capture_output=True, timeout=180,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def test_kicad_loads_every_override_and_refuses_a_made_up_token(tmp_path):
    """@brief `fp export svg` exits 0 on the written footprint and fails on a control with an unknown token."""
    library = tmp_path / "ok.pretty"
    footprint = _every_override_footprint()
    footprint.save(str(library / "OVR_ALL.kicad_mod"))
    assert _kicad_cli("fp", "export", "svg", "-o", str(tmp_path / "ok"), str(library)).returncode == 0
    control = tmp_path / "bad.pretty"
    control.mkdir()
    text = (library / "OVR_ALL.kicad_mod").read_text(encoding="utf-8")
    assert "(solder_mask_margin -0.05)" in text
    (control / "OVR_ALL.kicad_mod").write_text(
        text.replace("(solder_mask_margin -0.05)", "(solder_mask_made_up -0.05)"), encoding="utf-8")
    assert _kicad_cli("fp", "export", "svg", "-o", str(tmp_path / "bad"), str(control)).returncode != 0


def test_kicad_resaves_the_overrides_in_the_order_they_were_written(tmp_path):
    """@brief A round trip through `fp upgrade --force` keeps every override token, in the same order."""
    library = tmp_path / "in.pretty"
    footprint = _every_override_footprint()
    footprint.save(str(library / "OVR_ALL.kicad_mod"))
    done = _kicad_cli("fp", "upgrade", "--force", "-o", str(tmp_path / "out.pretty"), str(library))
    assert done.returncode == 0, done.stderr
    tokens = "|".join(token for _name, token in LOCAL_OVERRIDE_TOKENS)
    pattern = re.compile(rf"^\s*\((?:{tokens}) [^()]*\)\s*$", re.MULTILINE)

    def override_lines(path):
        return [line.strip() for line in pattern.findall(path.read_text(encoding="utf-8"))]

    written = override_lines(library / "OVR_ALL.kicad_mod")
    assert len(written) == 5 + 7 + 2 * len(ZONE_CONNECT_TOKENS)
    assert override_lines(tmp_path / "out.pretty" / "OVR_ALL.kicad_mod") == written


# ── Values KiCad cannot hold (finding L3) ──────────────────────────────────

@pytest.mark.parametrize("fields", [
    {"clearance_mm": 2147.4}, {"solder_mask_margin_mm": -KICAD_OVERRIDE_LIMIT_MM},
    # Rounds to the limit at the file's 6 decimals: the file holds the limit.
    {"thermal_gap_mm": 2147.4836374},
])
def test_lengths_kicad_keeps_as_written_are_accepted(fields):
    """@brief Up to the bound kicad-cli 10 re-saves unchanged (2147.483637 mm), the value is the user's."""
    assert _pad(fields).overrides == LocalOverrides(**fields)


@pytest.mark.parametrize("fields", [
    # KiCad would save each of these as +-2147.483637: a silent change.
    {"clearance_mm": 3000.0}, {"solder_mask_margin_mm": -3000.0}, {"solder_paste_margin_mm": 1e12},
    {"thermal_bridge_width_mm": 2147.48364},
])
def test_lengths_kicad_would_saturate_are_refused(fields):
    """@brief Beyond the measured saturation bound the value is refused, not written to be changed by KiCad."""
    with pytest.raises(ValueError):
        _pad(fields)


def test_a_thermal_value_the_file_writes_as_zero_is_refused_and_one_it_writes_is_kept():
    """@brief 1e-9 mm is written «0» (KiCad's zero, refused for a spoke or a gap); 1e-6 mm is written «0.000001»."""
    with pytest.raises(ValueError):
        _pad({"thermal_gap_mm": 1e-9})
    with pytest.raises(ValueError):
        _pad({"thermal_bridge_width_mm": 4e-7})
    assert "(thermal_gap 0.000001)" in _pad({"thermal_gap_mm": 1e-6}).to_sexpr().render(0)


def test_an_integer_no_float_can_hold_is_a_value_error_everywhere():
    """@brief A JSON 10**400 raises ValueError (never OverflowError) at construction and along the inheritance chain."""
    huge = 10 ** 400
    with pytest.raises(ValueError):
        _pad({"clearance_mm": huge})
    with pytest.raises(ValueError):
        normalised_overrides({"solder_paste_margin_ratio": huge}, "footprint")
    pad = _pad()
    with pytest.raises(ValueError):
        solder_mask_margin(pad, {"solder_mask_margin_mm": huge})
    with pytest.raises(ValueError):
        solder_paste_margins(pad, None, board_ratio=huge)
    # The same chain with a value KiCad can hold answers normally.
    assert solder_mask_margin(pad, {"solder_mask_margin_mm": 0.05}) == 0.05


@pytest.mark.parametrize("bad", [{"clearance_mm": float("nan")}, {"zone_connect": "fast"},
                                 {"thermal_gap_mm": 0.2}, {"solder_mask_margin_mm": "0.1"}])
def test_a_footprint_refuses_bad_overrides_at_construction(bad):
    """@brief A Footprint holds its overrides to the footprint-level contract when it is built (NaN included)."""
    with pytest.raises(ValueError):
        Footprint(name="BAD", overrides=bad)


def test_overrides_assigned_later_make_the_checks_raise_value_error_not_a_raw_error():
    """@brief The checks validate what they read: ValueError for a bad value, normal findings for a good one."""
    from kicadgen.services import footprint_checks as fc
    footprint = direct_footprint()
    footprint.overrides = {"solder_mask_margin_mm": "0.1"}
    with pytest.raises(ValueError):
        fc.check_footprint_geometry(footprint)
    footprint.overrides = {"solder_mask_margin_mm": float("nan")}
    with pytest.raises(ValueError):
        fc.check_mask_opening(footprint)
    footprint.overrides = {"solder_mask_margin_mm": 0.01}
    assert isinstance(fc.check_footprint_geometry(footprint), list)


# ── One stored form ────────────────────────────────────────────────────────

def test_zero_negative_zero_and_integer_zero_are_one_value():
    """@brief 0, 0.0 and -0.0 give the same object, mapping, JSON and token; 1e-6 does not."""
    forms = [LocalOverrides(solder_mask_margin_mm=value, solder_paste_margin_ratio=value)
             for value in (0, 0.0, -0.0)]
    assert forms[0] == forms[1] == forms[2]
    assert len({json.dumps(asdict(form)) for form in forms}) == 1
    assert len({json.dumps(form.to_dict()) for form in forms}) == 1
    assert len({form.signature() for form in forms}) == 1
    assert all(isinstance(form.solder_mask_margin_mm, float) for form in forms)
    assert LocalOverrides(solder_mask_margin_mm=1e-6) != forms[0]
    assert overrides_signature({"solder_mask_margin_mm": 1e-6}) != overrides_signature(forms[0])


# ── Helpers for the window: comparable signature, analysis key, saved entry ─

def _parsed_root(footprint):
    """The parsed `(footprint ...)` node of a rendered footprint, as the window parses a file."""
    from kicadgen.generators.symbol_glyphs import parse_sexpr
    return next(form for form in parse_sexpr(footprint.render()) if form and form[0] == "footprint")


def _parsed_pads(root) -> dict:
    """{pad number: parsed pad node} of a parsed footprint node."""
    return {str(form[1]): form for form in root if isinstance(form, list) and form and form[0] == "pad"}


def test_the_model_signature_equals_the_one_read_from_the_written_file():
    """@brief Pad and footprint level: the object and the node written from it give one value; none gives ()."""
    footprint = _every_override_footprint()
    footprint.add_pad(_pad(number="99", at=(20.0, 0.0)))
    root = _parsed_root(footprint)
    assert overrides_signature(footprint.overrides) == overrides_signature_from_node(root) != ()
    nodes = _parsed_pads(root)
    for pad in footprint.pads:
        assert overrides_signature(pad.overrides) == overrides_signature_from_node(nodes[pad.number])
    assert overrides_signature(None) == overrides_signature_from_node(nodes["99"]) == ()
    # The root never reports its pads' overrides: the thermal ones are pad-only.
    assert "thermal_gap" not in dict(overrides_signature_from_node(root))


def test_a_change_at_the_files_resolution_changes_the_signature_and_a_finer_one_does_not():
    """@brief 1e-6 mm is a different file; 1e-8 mm writes the same token and is the same value."""
    base = overrides_signature({"clearance_mm": 0.2})
    assert overrides_signature({"clearance_mm": 0.200001}) != base
    assert overrides_signature({"clearance_mm": 0.20000001}) == base
    assert overrides_signature_from_node(["pad", "1", ["clearance", 0.2]]) == base
    assert overrides_signature_from_node(["pad", "1", ["clearance", 0.200001]]) != base


def test_the_legacy_paste_ratio_token_is_read_at_footprint_level_only():
    """@brief Footprint `(solder_paste_ratio x)` is KiCad's margin ratio; inside a pad it is no override."""
    expected = overrides_signature({"solder_paste_margin_ratio": -0.15})
    assert overrides_signature_from_node(["footprint", "X", ["solder_paste_ratio", -0.15]]) == expected
    assert overrides_signature_from_node(["pad", "1", ["solder_paste_ratio", -0.15]]) == ()


def test_a_foreign_node_never_raises_and_never_equals_a_model_value():
    """@brief An unreadable number is «?»; KiCad's «inherited» zone connection (-1) is no token."""
    assert overrides_signature_from_node(["pad", "1", ["clearance", "abc"]]) == (("clearance", "?"),)
    assert overrides_signature_from_node(["pad", "1", ["zone_connect", -1.0]]) == ()
    assert overrides_signature_from_node("not a node") == ()


def test_the_analysed_geometry_mapping_ignores_the_overrides_and_nothing_else():
    """@brief Setting an override keeps the analysis key; moving a pad changes it."""
    plain = package_geometry()
    with_overrides = _geometry_with_overrides()
    assert analysed_geometry_mapping(with_overrides) == analysed_geometry_mapping(plain)
    expected = asdict(plain)
    expected.pop("overrides")
    # Contract of 2026-11-19 (`core.tolerances`): toleranced dimensions not
    # declared (None) are dropped too, so the mapping stays the one of the
    # program before either field existed; declared ones are analysed data
    # and stay (tests/test_tolerances.py).
    assert expected.pop("terminal_dimensions") is None
    # Contract of 2026-11-19 (`core.exposed_pad`): the user's exposed-pad
    # treatments are a declaration like the overrides, always dropped.
    assert expected.pop("exposed_pads") is None
    for pin in expected["pins"]:
        pin.pop("overrides")
    assert analysed_geometry_mapping(plain) == expected
    assert list(analysed_geometry_mapping(plain)) == list(expected)
    pins = list(plain.pins)
    pins[0] = replace(pins[0], x_mm=pins[0].x_mm + 0.1)
    assert analysed_geometry_mapping(replace(plain, pins=pins)) != analysed_geometry_mapping(plain)
    # The geometry itself is not modified.
    assert with_overrides.overrides is not None


def test_a_saved_header_pad_entry_keeps_valid_overrides_and_drops_invalid_ones_with_a_reason():
    """@brief Valid: kept in `to_dict` form; invalid: dropped with the reason naming the pad; absent: nothing."""
    extra, reason = validated_pad_override_entry(
        {"shape": "circle", "size": 1.7, "overrides": {"clearance_mm": 0, "zone_connect": "solid"}}, 3)
    assert extra == {"overrides": {"clearance_mm": 0.0, "zone_connect": "solid"}} and reason == ""
    assert json.loads(json.dumps(extra)) == extra
    extra, reason = validated_pad_override_entry(
        {"shape": "circle", "size": 1.7, "overrides": {"clearance_mm": -0.3}}, 3)
    assert extra == {} and "3" in reason and "clearance" in reason
    assert validated_pad_override_entry({"shape": "circle", "size": 1.7, "overrides": {"bogus": 1}}, 3)[0] == {}
    assert validated_pad_override_entry({"shape": "circle", "size": 1.7}, 3) == ({}, "")
    assert validated_pad_override_entry({"overrides": {"clearance_mm": None}}, 3) == ({}, "")
    assert validated_pad_override_entry("garbage", 3) == ({}, "")
