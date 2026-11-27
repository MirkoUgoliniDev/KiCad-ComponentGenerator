"""@brief A paid answer never delivers `terminal_dimensions`; a saved project keeps reading it.

Review 2026-11-19 (M3): the extraction schema does not ask for the
geometry's toleranced dimensions yet, but `_pads_with_the_fields_read` kept
any unknown SCALAR key of the geometry, and `package_from_mapping` then read
a stray `"terminal_dimensions": "none"` and refused the whole paid geometry
(«deve essere un oggetto»). The key is now dropped from an answer like
`overrides`, whatever it holds, with the one «fuori contratto» note (none for
a null value, which carries nothing). A SAVED project keeps it: the two paths
differ for a structural reason, who produced the value -- the user's own
saved reading against a model answer the schema never asked for.

Invented parts; no network, no AI call (`_params_from_tool_arguments`
validates an answer already received).
"""
from __future__ import annotations

from dataclasses import asdict

import pytest

from kicadgen.core.package_geometry import package_from_mapping
from kicadgen.core.tolerances import TerminalDimensions
from kicadgen.gui.project_state import ProjectConfigError, saved_package_geometry
from local_overrides_fixtures import package_geometry
from tests.test_extraction_review_round4 import _main, _pin, _run

NOTE = "Campi dei pad fuori contratto"

#: A well-formed reading of one role (a basic pitch), the saved form.
VALID = {"roles": {"pitch": {"nom_mm": 2.54, "basic": True}}}


def _note(params):
    """The one out-of-contract note of a result, or None."""
    return next((line for line in params.notes.splitlines() if line.startswith(NOTE)), None)


@pytest.mark.parametrize("value", ["none", 0, True, 1.27, VALID, {"bogus": 1}, [1, 2]],
                         ids=["text", "zero", "bool", "number", "valid mapping", "unknown role", "list"])
def test_terminal_dimensions_in_an_answer_is_dropped_and_the_geometry_kept(value):
    """@brief Scalar, mapping or list: the paid geometry survives without the key and the note names it."""
    data = _main([_pin("1", 0.0), _pin("2", 2.54)])
    data["package_geometry"]["terminal_dimensions"] = value
    params = _run(data)
    assert params.package_geometry is not None and params.unread_pads is None
    assert "terminal_dimensions" not in params.package_geometry
    geometry = package_from_mapping(params.package_geometry)
    assert geometry.terminal_dimensions is None and len(geometry.pins) == 2
    note = _note(params)
    assert note is not None and "terminal_dimensions" in note


def test_a_null_terminal_dimensions_in_an_answer_is_dropped_without_a_note():
    """@brief Negative twin of the note: a null key carries nothing, so nothing is said."""
    data = _main([_pin("1", 0.0), _pin("2", 2.54)])
    data["package_geometry"]["terminal_dimensions"] = None
    params = _run(data)
    assert params.package_geometry is not None and "terminal_dimensions" not in params.package_geometry
    assert _note(params) is None


def test_an_answer_without_the_key_gets_no_note():
    """@brief Control: the same answer without the key is unchanged and silent (the note is caused by the key)."""
    params = _run(_main([_pin("1", 0.0), _pin("2", 2.54)]))
    assert params.package_geometry is not None and _note(params) is None


def _saved(terminal_dimensions) -> dict:
    """A saved project's package mapping carrying these toleranced dimensions."""
    mapping = asdict(package_geometry())
    mapping["terminal_dimensions"] = terminal_dimensions
    return mapping


def test_a_saved_project_still_loads_its_terminal_dimensions():
    """@brief The project path is the user's: a valid saved reading is read back, role and value."""
    geometry = saved_package_geometry(_saved(VALID))
    assert geometry.terminal_dimensions == TerminalDimensions.from_mapping(VALID)
    assert geometry.terminal_dimensions.get("pitch") is not None


@pytest.mark.parametrize("value", ["none", {"bogus": {"nom_mm": 1.0}}],
                         ids=["text", "unknown role"])
def test_a_saved_project_with_invalid_terminal_dimensions_still_fails(value):
    """@brief Negative twin: what a saved project holds out of contract is refused, as before, never dropped."""
    with pytest.raises(ProjectConfigError):
        saved_package_geometry(_saved(value))
