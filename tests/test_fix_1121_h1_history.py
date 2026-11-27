"""@brief Re-review of 2026-11-21 (fixer H1), R7-G2: «Storia dei parametri…» lists a field only when it changes what is built.

Judged on the FINAL inputs (`test_fix_1121_a2_history._inputs`: the
.kicad_mod text and the payload the real STEP generator hands to FreeCAD),
never on an intermediate the generator rewrites:

1. a package never lists «Foro» (its lead diameter comes from
   `single_part_lead_diameter`), a through-hole package lists the lead
   length, an SMD package does not (no lead cylinder);
2. with the «Modello 3D» group off, or a package without its three body
   dimensions, no field that reaches only the STEP is listed;
3. a pin matrix without a declared body lists its grid fields but no body or
   STEP field.

Each condition has a positive and a negative case told apart by structure
(a solid built or not; a lead drawn or not). No AI, no network, no FreeCAD:
`_run_freecad` is replaced by a capture.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.package_geometry import PackageGeometry, PinSpec  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from tests.test_edit_menu_window import fp  # noqa: E402,F401
from tests.test_fix_1121_a2_history import _check_kind, _declared_matrix, _inputs  # noqa: E402
from tests.test_footprint_pad_drag import _show  # noqa: E402

#: The package fields that reach only its STEP model.
STEP_FIELDS = {"field_pin_length_3d", "field_body_color", "field_pin_color"}


@pytest.fixture
def tht(window, qapp, monkeypatch):
    """A through-hole package with its three body dimensions: a solid with lead cylinders."""
    pins = [PinSpec(str(n), (n - 1) * 2.54, 0.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0)
            for n in (1, 2, 3)]
    shown = _show(window, qapp, monkeypatch, PackageGeometry(family="sip", body_length_mm=9.0, body_width_mm=4.0,
                                                             body_height_mm=5.0, pins=pins))
    assert not _inputs(shown).startswith("refused"), "the footprint must build, or nothing is judged"
    return shown


def test_a_through_hole_package_lists_its_lead_length_but_never_the_drill(tht):
    listed = _check_kind(tht, "package")
    assert listed == STEP_FIELDS
    assert "field_drill" not in gui.PARAMETER_HISTORY_KIND_FIELDS["package"]


def test_an_smd_package_does_not_list_the_lead_length(fp):
    """Negative of the lead rule: no lead cylinder, so the lead length reaches no payload; the colour still does."""
    fp._rebind_package(body_height_mm=2.0)
    assert _check_kind(fp, "package") == {"field_body_color", "field_pin_color"}


def test_the_3d_group_off_lists_no_step_field(tht):
    tht.group_3d.setChecked(False)
    assert _check_kind(tht, "package") == set()


def test_a_package_without_its_height_lists_no_step_field(tht):
    tht._rebind_package(body_height_mm=None)
    assert tht._current_body_params(photo_components=False) is None
    assert _check_kind(tht, "package") == set()


def test_a_pin_matrix_without_a_declared_body_lists_only_its_grid(window, monkeypatch):
    window.package_geometry = None
    monkeypatch.setattr(window, "_matrix_body_declared", lambda: False)
    monkeypatch.setattr(window, "_matrix_height_declared", lambda: False)
    assert not _inputs(window).startswith("refused")
    listed = _check_kind(window, "pin_header")
    assert {"field_pitch", "field_row_spacing", "field_drill"} <= listed
    assert not listed & (gui.PARAMETER_HISTORY_STEP_ONLY_FIELDS["pin_header"] | gui.MATRIX_BODY_PLAN_FIELDS)


def test_a_declared_matrix_body_with_the_3d_group_off_lists_no_body_field(window, monkeypatch):
    """The plan outline is drawn only with the group on: off, neither the footprint nor a STEP reads the body."""
    window.package_geometry = None
    _declared_matrix(window, monkeypatch)
    window.group_3d.setChecked(False)
    listed = _check_kind(window, "pin_header")
    assert not listed & (gui.PARAMETER_HISTORY_STEP_ONLY_FIELDS["pin_header"] | gui.MATRIX_BODY_PLAN_FIELDS)


def test_a_declared_matrix_body_with_the_3d_group_on_lists_the_body(window, monkeypatch):
    """Negative of the previous test: the group on, the body plan and the STEP fields drive both files."""
    window.package_geometry = None
    _declared_matrix(window, monkeypatch)
    window.group_3d.setChecked(True)
    assert gui.MATRIX_BODY_PLAN_FIELDS | {"field_body_height"} <= _check_kind(window, "pin_header")
