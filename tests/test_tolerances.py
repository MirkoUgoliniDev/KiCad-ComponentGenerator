"""@brief Min/nom/max dimensions (`core.tolerances`) and their place in the package model.

Each rule has a positive and a negative case that differ for a structural
reason: a dimension printed with its limits has limits, one printed with
only its nominal has none (a tolerance is never assumed); a minimum above
its maximum is a misreading, not a range; a geometry without toleranced
dimensions is the same analysed data as before the field existed, one with
them is a different reading.
"""
from dataclasses import asdict
import json

import pytest

from kicadgen.core.package_geometry import PackageGeometry, PinSpec, analysed_geometry_mapping, package_from_mapping
from kicadgen.core.tolerances import DIMENSION_ROLES, TerminalDimensions, ToleranceMissing, Toleranced


# ── Toleranced ─────────────────────────────────────────────────────────────

def test_printed_limits_give_limits_and_a_nominal_alone_raises_instead_of_assuming():
    ranged = Toleranced.from_mapping({"min_mm": 4.8, "nom_mm": 4.9, "max_mm": 5.0}, "body_x")
    assert ranged.limits("body_x") == (4.8, 5.0)
    assert ranged.tolerance_mm() == pytest.approx(0.2)
    nominal_only = Toleranced.from_mapping({"nom_mm": 4.9}, "body_x")
    with pytest.raises(ToleranceMissing) as caught:
        nominal_only.limits("body_x")
    assert caught.value.role == "body_x" and caught.value.side == "both"
    with pytest.raises(ToleranceMissing):
        nominal_only.tolerance_mm("body_x")
    assert not nominal_only.has_limits() and ranged.has_limits()


def test_a_max_only_quote_has_a_maximum_and_no_minimum():
    height = Toleranced.from_mapping({"max_mm": 1.75, "label": "A"}, "height_max")
    assert height.maximum() == 1.75 and height.nom_mm is None
    with pytest.raises(ToleranceMissing) as caught:
        height.minimum("height_max")
    assert caught.value.side == "min"
    with pytest.raises(ToleranceMissing) as caught:
        height.limits()
    assert caught.value.side == "min" and caught.value.role == "A"     # the label names it when no role


def test_a_printed_plus_minus_gives_read_limits_and_two_limits_give_a_derived_nominal():
    printed = Toleranced.from_mapping({"nom_mm": 5.0, "tol_mm": 0.1}, "span_x")
    assert (printed.min_mm, printed.nom_mm, printed.max_mm) == (4.9, 5.0, 5.1)
    assert printed.source == "read" and printed.nom_source == ""        # all three printed
    limits_only = Toleranced.from_mapping({"min_mm": 0.31, "max_mm": 0.51}, "terminal_width")
    assert limits_only.nom_mm == pytest.approx(0.41)
    assert limits_only.source == "read" and limits_only.nom_source == "derived"


@pytest.mark.parametrize("bad", [
    {"min_mm": 5.1, "max_mm": 4.9},                    # min above max: a misreading, not a range
    {"min_mm": 4.8, "nom_mm": 5.2, "max_mm": 5.0},     # nominal outside its own limits
    {"nom_mm": float("nan")},                          # not finite
    {"nom_mm": float("inf")},
    {"nom_mm": True},                                  # a boolean is not a length
    {"nom_mm": "5.0"},                                 # nor is a text
    {"nom_mm": -1.0},                                  # a length is not negative
    {},                                                # nothing declared
    {"min_mm": None, "nom_mm": None, "max_mm": None},
    {"nom_mm": 5.0, "tolerance": 0.1},                 # unknown key: never dropped in silence
    {"tol_mm": 0.1},                                   # ± without the value it applies to
    {"nom_mm": 5.0, "tol_mm": 0.1, "max_mm": 5.1},     # ± together with a limit: two sources
    {"nom_mm": 0.05, "tol_mm": 0.1},                   # ± wider than the value: negative minimum
    {"nom_mm": 1.27, "basic": True, "max_mm": 1.3},    # a basic dimension has no own limits
    {"min_mm": 1.0, "max_mm": 1.2, "basic": True},     # nor is it basic without a nominal
    {"nom_mm": 5.0, "basic": "yes"},
    {"nom_mm": 5.0, "source": "guessed"},              # unknown provenance would hide an estimate
    {"nom_mm": 5.0, "label": 7},
    [4.9, 5.0, 5.1],                                   # not a mapping
])
def test_out_of_contract_dimensions_are_refused(bad):
    with pytest.raises(ValueError):
        Toleranced.from_mapping(bad, "body_x")


def test_a_basic_dimension_is_exact_and_a_plain_nominal_is_not():
    pitch = Toleranced.from_mapping({"nom_mm": 1.27, "basic": True, "label": "e"}, "pitch")
    assert pitch.limits() == (1.27, 1.27) and pitch.tolerance_mm() == 0.0
    with pytest.raises(ToleranceMissing):
        Toleranced.from_mapping({"nom_mm": 1.27}, "pitch").limits()


def test_the_saved_form_is_asdict_and_reads_back_unchanged():
    value = Toleranced.from_mapping({"min_mm": 0.31, "max_mm": 0.51, "label": "b"}, "terminal_width")
    assert value.to_dict() == asdict(value)
    assert Toleranced.from_mapping(json.loads(json.dumps(value.to_dict()))) == value
    # A zero minimum (a standoff printed 0.00 min) is a value, not «absent».
    standoff = Toleranced.from_mapping({"min_mm": 0, "max_mm": 0.1}, "standoff")
    assert standoff.limits() == (0.0, 0.1)


# ── TerminalDimensions ─────────────────────────────────────────────────────

def test_roles_are_validated_and_kept_in_role_order():
    dims = TerminalDimensions.from_mapping({"pitch": {"nom_mm": 1.27, "basic": True},
                                            "span_x": {"min_mm": 5.8, "max_mm": 6.2}})
    assert list(dims.roles) == ["span_x", "pitch"]                     # DIMENSION_ROLES order
    assert dims.limits("span_x") == (5.8, 6.2)
    assert dims.to_dict() == asdict(dims)
    assert TerminalDimensions.from_mapping(dims.to_dict()) == dims    # the saved form reads back
    assert hash(dims) == hash(TerminalDimensions.from_mapping(dims.to_dict()))
    with pytest.raises(ToleranceMissing) as caught:
        dims.limits("standoff")
    assert caught.value.side == "absent"


def test_an_unknown_role_is_refused_and_nothing_declared_is_none():
    with pytest.raises(ValueError):
        TerminalDimensions.from_mapping({"L": {"nom_mm": 1.0}})        # a drawing letter is not a role
    with pytest.raises(ValueError):
        TerminalDimensions.from_mapping("span_x")
    assert TerminalDimensions.from_mapping(None) is None
    assert TerminalDimensions.from_mapping({}) is None
    assert TerminalDimensions.from_mapping({"roles": {}}) is None
    assert set(DIMENSION_ROLES) >= {"span_x", "lead_diameter", "pullback", "ep_y"}


# ── in the package model ───────────────────────────────────────────────────

def _mapping(**extra):
    pins = [{"number": "1", "x_mm": -1.0, "y_mm": 0.0, "pad_length_mm": 1.0, "pad_width_mm": 0.6},
            {"number": "2", "x_mm": 1.0, "y_mm": 0.0, "pad_length_mm": 1.0, "pad_width_mm": 0.6}]
    return {"name": "PART", "family": "custom", "body_length_mm": 3.0, "body_width_mm": 1.5, "pins": pins,
            **extra}


#: The keys `analysed_geometry_mapping` gave before toleranced dimensions
#: existed (2026-11-18): a geometry without them must hash exactly as then.
_KEYS_BEFORE = ["name", "family", "body_length_mm", "body_width_mm", "body_height_mm", "origin", "source_view",
                "orientation_deg", "mirrored", "confidence", "needs_review", "pins", "lead_form"]


def test_a_geometry_without_dimensions_is_the_same_analysed_data_as_before_the_field():
    geometry = package_from_mapping(_mapping())
    assert geometry.terminal_dimensions is None
    assert list(analysed_geometry_mapping(geometry)) == _KEYS_BEFORE
    # An empty declaration is the same «nothing»: same key, same hash.
    empty = package_from_mapping(_mapping(terminal_dimensions={}))
    assert empty.terminal_dimensions is None
    assert analysed_geometry_mapping(empty) == analysed_geometry_mapping(geometry)


def test_a_geometry_with_dimensions_is_a_different_analysis_and_survives_a_save():
    plain = package_from_mapping(_mapping())
    dims = {"body_x": {"min_mm": 2.9, "nom_mm": 3.0, "max_mm": 3.1, "label": "D"}}
    toleranced = package_from_mapping(_mapping(terminal_dimensions=dims))
    assert isinstance(toleranced.terminal_dimensions, TerminalDimensions)
    assert "terminal_dimensions" in analysed_geometry_mapping(toleranced)
    assert analysed_geometry_mapping(toleranced) != analysed_geometry_mapping(plain)
    # The project saves `asdict(geometry)` as JSON and reloads it.
    reloaded = package_from_mapping(json.loads(json.dumps(asdict(toleranced))))
    assert reloaded.terminal_dimensions == toleranced.terminal_dimensions
    assert reloaded.terminal_dimensions.limits("body_x") == (2.9, 3.1)


def test_dimensions_out_of_contract_refuse_the_geometry():
    with pytest.raises(ValueError):
        package_from_mapping(_mapping(terminal_dimensions={"body_x": {"min_mm": 3.1, "max_mm": 2.9}}))
    with pytest.raises(ValueError):
        package_from_mapping(_mapping(terminal_dimensions={"body_length": {"nom_mm": 3.0}}))


def test_lead_limits_travel_with_the_pin_and_a_lead_without_them_is_unchanged():
    lead = {"shape": "round", "diameter_mm": 0.5, "diameter_max_mm": 0.55}
    mapping = _mapping()
    mapping["pins"] = [dict(pin, pad_type="thru_hole", shape="circle", drill_mm=0.8, pad_length_mm=1.6,
                            pad_width_mm=1.6, x_mm=pin["x_mm"] * 2) for pin in mapping["pins"]]
    mapping["pins"][0]["lead"] = lead
    mapping["pins"][1]["lead"] = {"shape": "round", "diameter_mm": 0.5}
    geometry = package_from_mapping(mapping)
    assert geometry.pins[0].lead == lead
    assert list(geometry.pins[1].lead) == ["shape", "diameter_mm"]     # no limit key added
    assert geometry.pins_seen_from_top()[0].lead == lead
    reloaded = package_from_mapping(json.loads(json.dumps(asdict(geometry))))
    assert reloaded.pins[0].lead == lead
    with pytest.raises(ValueError):                                    # a maximum below its nominal
        PinSpec("1", 0, 0, 1.6, 1.6, pad_type="thru_hole", drill_mm=0.8,
                lead={"shape": "round", "diameter_mm": 0.5, "diameter_max_mm": 0.45}).validate()
    with pytest.raises(ValueError):
        package_from_mapping(dict(mapping, pins=[dict(mapping["pins"][0], lead={
            "shape": "round", "diameter_mm": 0.5, "diameter_max_mm": 0.45})]))


def test_a_new_geometry_has_no_dimensions():
    assert PackageGeometry().terminal_dimensions is None
