"""@brief Review of the third round, 2026-11-21 (fixer J1), M3-L5: a pin matrix lists its lead length only where lead cylinders are built.

«Storia dei parametri…» listed «Lunghezza pin (3D)» for a photographed
populated board although FreeCAD draws no lead cylinder there: with «mostra
pin» on the board connects through male strips of catalogue size
(`step_generator._generate_populated_tht` sends «male_header», and
`freecad_build_body` draws those boxes INSTEAD of the cylinders), with it off
through nothing.

1. the real payload of `_generate_populated_tht` is captured (models matched
   by a stand-in, `_run_freecad` replaced): «male_header», and the effective
   payload (`test_fix_1121_a2_history._effective_payload`) does not move
   with the lead length, «mostra pin» on or off; the plain matrix's payload
   does (negative);
2. the window lists the field for a plain declared matrix and never for a
   populated board, whatever «mostra pin» says (the reviewer suggested
   listing it with the pins on; the generator shows they are strips then).

No AI, no network, no FreeCAD.
"""


import pytest

pytest.importorskip("PyQt6")

from kicadgen.cad3d import step_generator  # noqa: E402
from kicadgen.cad3d.body_params import Body3DParams  # noqa: E402
from kicadgen.generators.pin_header import PinHeaderParams  # noqa: E402
from test_fix_1121_a2_history import _check_kind, _declared_matrix, _effective_payload  # noqa: E402


class _Stop(Exception):
    """Raised by the stand-in of `_run_freecad`: carries the effective payload."""

    def __init__(self, payload):
        super().__init__("captured")
        self.payload = payload


def _payload(monkeypatch, tmp_path, *, populated, show, length):
    """The effective FreeCAD payload a 1 x 4 matrix gets with lead length `length` mm."""
    def capture(*args, **options):
        """`_run_freecad`: stop with what the child would build."""
        raise _Stop(_effective_payload(*args, **options))
    monkeypatch.setattr(step_generator, "_run_freecad", capture)
    monkeypatch.setattr(step_generator, "resolve_or_reuse_models", lambda _reuse, components, *a, **kw: components)
    params = PinHeaderParams(name="M", rows=1, cols=4, pitch=2.54, row_spacing=2.54, pad_diameter=1.7, drill=1.0)
    body = Body3DParams(length_mm=12.0, width_mm=4.0, height_mm=5.0, pin_length_mm=length,
                        populated_board=populated, show_pins_3d=show, pcb_thickness_mm=1.6)
    with pytest.raises(_Stop) as stopped:
        step_generator.generate_3d_model(params, body, tmp_path)
    return stopped.value.payload


@pytest.mark.parametrize("show", [True, False])
def test_a_populated_boards_payload_ignores_the_lead_length(monkeypatch, tmp_path, show):
    first = _payload(monkeypatch, tmp_path, populated=True, show=show, length=3.0)
    assert "male_header" in first
    assert _payload(monkeypatch, tmp_path, populated=True, show=show, length=4.5) == first


def test_a_plain_matrixs_payload_follows_the_lead_length(monkeypatch, tmp_path):
    """Negative: a plain matrix draws lead cylinders of that length."""
    first = _payload(monkeypatch, tmp_path, populated=False, show=True, length=3.0)
    assert "male_header" not in first
    assert _payload(monkeypatch, tmp_path, populated=False, show=True, length=4.5) != first


@pytest.mark.parametrize("show", [True, False])
def test_a_populated_board_never_lists_the_lead_length(window, monkeypatch, show):
    window.package_geometry = None
    _declared_matrix(window, monkeypatch)
    window.group_3d.setChecked(True)
    monkeypatch.setattr(window, "_photo_inventory_family", lambda: True)
    monkeypatch.setattr(window, "_selected_family", lambda: "aggregate_tht")
    monkeypatch.setattr(window, "_show_pins_3d", lambda: show)
    assert not window._parameter_listed("field_pin_length_3d")
    # Every other history field still listed exactly when it drives the files.
    assert "field_pin_length_3d" not in _check_kind(window, "pin_header")


def test_a_plain_declared_matrix_lists_the_lead_length(window, monkeypatch):
    """Negative: a single part's matrix with its body declared builds the cylinders: listed, and driving."""
    window.package_geometry = None
    _declared_matrix(window, monkeypatch)
    window.group_3d.setChecked(True)
    monkeypatch.setattr(window, "_photo_inventory_family", lambda: False)
    assert window._parameter_listed("field_pin_length_3d")
    assert "field_pin_length_3d" in _check_kind(window, "pin_header")


def test_photo_components_make_a_board_too(window, monkeypatch):
    """The generator's other dispatch value: photo components in the table build a populated board."""
    window.package_geometry = None
    _declared_matrix(window, monkeypatch)
    window.group_3d.setChecked(True)
    monkeypatch.setattr(window, "_selected_family", lambda: "single_tht")
    monkeypatch.setattr(window, "_photo_rows", [{"x_mm": 0.0}], raising=False)
    assert window._matrix_solid_is_board()
    monkeypatch.setattr(window, "_photo_rows", [], raising=False)
    assert not window._matrix_solid_is_board()


