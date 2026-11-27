"""@brief KiCad local overrides through the host-mounting paths (finding L1).

One policy (`host_mounting.header_footprint_params`): a header land is a NEW
pad and takes only the override declared on the header pad; the host
footprint does not inherit the module's footprint-level overrides; a
mechanical hole is the SAME hole and keeps its effective values.
"""
from __future__ import annotations

import pytest

from kicadgen.core.footprint import LocalOverrides, solder_mask_margin
from kicadgen.core.package_geometry import PackageGeometry, PinSpec
from kicadgen.generators.castellated_module import (CONTACT_HALF_AND_THROUGH, CastellatedModuleParams,
                                                    CastellatedSide)
from kicadgen.generators.host_mounting import header_footprint_params
from kicadgen.generators.package import build_package

MODULE_LEVEL = LocalOverrides(solder_mask_margin_mm=0.05, clearance_mm=0.2, zone_connect="solid")


def _module(pin_overrides=None, hole_overrides=None, overrides=None) -> PackageGeometry:
    """A through-hole module with two contacts and one mechanical hole."""
    return PackageGeometry(
        name="HOSTOVR", family="module", body_length_mm=15.0, body_width_mm=5.0,
        pins=[PinSpec("1", 0.0, 0.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0,
                      overrides=pin_overrides),
              PinSpec("2", 2.54, 0.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0),
              PinSpec("MH", 10.0, 0.0, 2.0, 2.0, pad_type="np_thru_hole", shape="circle", drill_mm=2.0,
                      overrides=hole_overrides)],
        overrides=overrides)


def _castellated() -> CastellatedModuleParams:
    """A castellated module whose contacts have a through hole for a header."""
    return CastellatedModuleParams(
        name="CastOvr", body_length=30, body_width=20,
        sides=[CastellatedSide(edge="top", count=4, pitch=2.54, first_pin=1,
                               contact_style=CONTACT_HALF_AND_THROUGH)])


def _by_number(geometry) -> dict:
    """{pin number: pin} of a geometry."""
    return {pin.number: pin for pin in geometry.pins}


def test_a_module_pad_override_does_not_reach_the_header_land():
    """@brief The module pad's own clearance belongs to the module's pad; the land replacing it sets none."""
    host = header_footprint_params(_module(pin_overrides={"clearance_mm": 0.3}), 1.7, 1.0)
    assert _by_number(host)["1"].overrides is None
    assert "(clearance" not in build_package(host).render()


def test_an_override_declared_on_the_header_pad_is_written_on_that_land_only():
    """@brief The "overrides" of a header pad entry reaches the land, and only that one."""
    host = header_footprint_params(_module(), 1.7, 1.0, pad_overrides={
        "1": {"size": 1.7, "shape": "circle", "overrides": {"zone_connect": "solid"}}})
    pins = _by_number(host)
    assert pins["1"].overrides == LocalOverrides(zone_connect="solid")
    assert pins["2"].overrides is None
    assert build_package(host).render().count("(zone_connect 2)") == 1


def test_the_module_footprint_level_override_is_not_inherited_by_the_lands():
    """@brief The host footprint is the header's land pattern: no footprint-level override, plain lands."""
    host = header_footprint_params(_module(overrides=MODULE_LEVEL), 1.7, 1.0)
    assert host.overrides is None
    pins = _by_number(host)
    assert pins["1"].overrides is None and pins["2"].overrides is None
    footprint = build_package(host)
    assert footprint.overrides is None
    by_pad = {pad.number: pad for pad in footprint.pads}
    assert solder_mask_margin(by_pad["1"], footprint.overrides) == 0.0


@pytest.mark.parametrize("make", [_module, _castellated], ids=["package", "castellated"])
def test_a_bad_header_pad_override_is_refused_on_every_path(make):
    """@brief A negative clearance on a header pad entry is refused, as the pin header refuses it."""
    with pytest.raises(ValueError):
        header_footprint_params(make(), 1.7, 1.0, pad_overrides={
            "1": {"size": 1.7, "shape": "circle", "overrides": {"clearance_mm": -0.3}}})


def test_the_castellated_path_writes_the_header_pad_override():
    """@brief Validated AND passed through: the castellated land carries its header pad's override."""
    host = header_footprint_params(_castellated(), 1.7, 1.0, pad_overrides={
        "2": {"size": 1.7, "shape": "circle", "overrides": {"solder_mask_margin_mm": 0.0}}})
    pins = _by_number(host)
    assert pins["2"].overrides == LocalOverrides(solder_mask_margin_mm=0.0)
    assert pins["1"].overrides is None
    assert build_package(host).render().count("(solder_mask_margin 0)") == 1


def test_a_mechanical_hole_keeps_its_effective_values_on_the_host():
    """@brief Inherited footprint values become the hole's own; the hole's own values win field by field."""
    module = _module(hole_overrides={"clearance_mm": 0.4}, overrides=MODULE_LEVEL)
    host = header_footprint_params(module, 1.7, 1.0)
    hole = _by_number(host)["MH"]
    assert hole.overrides == LocalOverrides(solder_mask_margin_mm=0.05, clearance_mm=0.4, zone_connect="solid")
    module_fp, host_fp = build_package(module), build_package(host)
    # A mechanical hole may be written without its number: found by type.
    module_hole = next(pad for pad in module_fp.pads if pad.pad_type == "np_thru_hole")
    host_hole = next(pad for pad in host_fp.pads if pad.pad_type == "np_thru_hole")
    assert host_hole.overrides == hole.overrides
    assert solder_mask_margin(host_hole, host_fp.overrides) == solder_mask_margin(module_hole, module_fp.overrides)


def test_a_mechanical_hole_without_footprint_level_overrides_is_copied_unchanged():
    """@brief Nothing inherited: the hole is the module's own pin, its own overrides included."""
    module = _module(hole_overrides={"clearance_mm": 0.4})
    host = header_footprint_params(module, 1.7, 1.0)
    assert _by_number(host)["MH"] == _by_number(module)["MH"]
    plain = _module()
    assert _by_number(header_footprint_params(plain, 1.7, 1.0))["MH"].overrides is None
