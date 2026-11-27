"""@brief Local overrides stay the user's declaration: never taken from a model answer, never from a text.

Review 2026-11-19 (local overrides):

- a stray `overrides` key in a paid answer, on a pad or on the geometry,
  made `package_from_mapping` refuse the whole geometry. The answer now
  never delivers the key, whatever it holds -- a scalar or even a
  well-formed mapping, since no model may set a margin -- while a SAVED
  project keeps reading it, valid or refused as before. The two paths
  differ for a structural reason: who declared the value.
- `overrides_signature` turned a numeric text into a signature although the
  model refuses it; it now refuses what cannot be written as the model
  would write it.

Invented parts; no network, no AI call (`_params_from_tool_arguments`
validates an answer already received).
"""
from __future__ import annotations

from dataclasses import asdict

import pytest

from kicadgen.core.footprint import LocalOverrides, normalised_overrides, overrides_signature
from kicadgen.core.package_geometry import package_from_mapping
from kicadgen.gui.project_state import ProjectConfigError, saved_package_geometry
from local_overrides_fixtures import package_geometry
from tests.test_extraction_review_round4 import _by_number, _main, _pin, _run

NOTE = "Campi dei pad fuori contratto"


def _note(params):
    """The one out-of-contract note of a result, or None."""
    return next((line for line in params.notes.splitlines() if line.startswith(NOTE)), None)


@pytest.mark.parametrize("value", ["none", 0, False, {"solder_mask_margin_mm": 0.1}, {"bogus": 1}],
                         ids=["text", "zero", "bool", "valid mapping", "unknown field"])
@pytest.mark.parametrize("level", ["pad", "geometry"])
def test_an_overrides_key_in_an_answer_is_dropped_and_the_geometry_kept(level, value):
    """@brief Whatever an answer puts under «overrides», the geometry survives without it and the note names it."""
    pads = [_pin("1", 0.0), _pin("2", 2.54)]
    data = _main(pads)
    if level == "pad":
        pads[0]["overrides"] = value
    else:
        data["package_geometry"]["overrides"] = value
    params = _run(data)
    assert params.package_geometry is not None and params.unread_pads is None
    assert "overrides" not in params.package_geometry
    assert all("overrides" not in pin for pin in _by_number(params).values())
    geometry = package_from_mapping(params.package_geometry)
    assert geometry.overrides is None and all(pin.overrides is None for pin in geometry.pins)
    note = _note(params)
    assert note is not None and "overrides" in note


@pytest.mark.parametrize("level", ["pad", "geometry"])
def test_a_null_overrides_key_in_an_answer_is_dropped_without_a_note(level):
    """@brief Negative twin of the note: a null key carries nothing, so nothing is said."""
    pads = [_pin("1", 0.0), _pin("2", 2.54)]
    data = _main(pads)
    if level == "pad":
        pads[0]["overrides"] = None
    else:
        data["package_geometry"]["overrides"] = None
    params = _run(data)
    assert params.package_geometry is not None and "overrides" not in params.package_geometry
    assert all("overrides" not in pin for pin in _by_number(params).values())
    assert _note(params) is None


def _saved(pin_overrides, geometry_overrides) -> dict:
    """A saved project's package mapping with these overrides on pad «1» and on the footprint."""
    mapping = asdict(package_geometry())
    mapping["pins"][0]["overrides"] = pin_overrides
    mapping["overrides"] = geometry_overrides
    return mapping


def test_a_saved_project_still_loads_its_local_overrides():
    """@brief The project path is the user's: valid overrides are read at both levels."""
    geometry = saved_package_geometry(_saved({"solder_mask_margin_mm": 0.05, "clearance_mm": 0.2},
                                             {"solder_paste_margin_ratio": -0.1}))
    assert geometry.pins[0].overrides == LocalOverrides(solder_mask_margin_mm=0.05, clearance_mm=0.2)
    assert geometry.overrides == LocalOverrides(solder_paste_margin_ratio=-0.1)


@pytest.mark.parametrize("pin_overrides, geometry_overrides", [
    ("none", None), (None, 0), ({"clearance_mm": -1.0}, None), (None, {"thermal_gap_mm": 0.3}),
], ids=["pad text", "footprint zero", "negative clearance", "pad-only field on the footprint"])
def test_a_saved_project_with_invalid_overrides_still_fails(pin_overrides, geometry_overrides):
    """@brief Negative twin: what the user saved out of contract is refused, as before, never dropped."""
    with pytest.raises(ProjectConfigError):
        saved_package_geometry(_saved(pin_overrides, geometry_overrides))


# ── overrides_signature refuses what the model refuses ─────────────────────

@pytest.mark.parametrize("mapping", [
    {"clearance_mm": "0.2"}, {"solder_paste_margin_ratio": "-0.1"}, {"solder_mask_margin_mm": True},
    {"thermal_gap_mm": float("nan")}, {"clearance_mm": 10 ** 400}, {"zone_connect": "bogus"},
], ids=["numeric text", "ratio text", "bool", "nan", "huge int", "unknown zone"])
def test_the_signature_refuses_a_value_the_model_refuses(mapping):
    """@brief A text, a bool or a non-finite number has no signature, as it has no stored form."""
    with pytest.raises(ValueError):
        overrides_signature(mapping)
    with pytest.raises(ValueError):
        normalised_overrides(mapping)


@pytest.mark.parametrize("mapping, expected", [
    ({"clearance_mm": 0.2}, (("clearance", "0.2"),)),
    ({"clearance_mm": 0}, (("clearance", "0"),)),
    ({"solder_paste_margin_ratio": -0.1, "zone_connect": "solid"},
     (("solder_paste_margin_ratio", "-0.1"), ("zone_connect", "2"))),
], ids=["float", "int zero", "ratio and zone"])
def test_the_signature_of_valid_numbers_is_the_file_text(mapping, expected):
    """@brief Positive twin: finite int/float values give the text the writer puts in the file."""
    assert overrides_signature(mapping) == expected
    assert overrides_signature(normalised_overrides(mapping)) == expected
