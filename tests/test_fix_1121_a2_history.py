"""@brief «Storia dei parametri…» lists and restores only the inputs of the open project's kind (review 2026-11-21, GA-3).

`main_window.PARAMETER_HISTORY_KIND_FIELDS` declares which history fields
each footprint generator reads, and `MainWindow._parameter_listed` adds the
two conditions the builders state (a castellated module-wide size only while
declared, the board thickness of a pin matrix only on a photographed board).
This file keeps both honest against the builders themselves: every history
field is changed once and must be listed EXACTLY when the change moves the
inputs the files are built from: the footprint text and what FreeCAD builds
(`_inputs`; CONTRACT CHANGED by the re-review, R7-G2: the STEP side was the
intermediate `Body3DParams`). A hidden field that drives the
files fails (negative), a listed field that drives nothing fails (positive).
Measured for the package, the pin header (single part and photographed
board) and the castellated module (sizes undeclared and declared).
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.gui import main_window as gui  # noqa: E402
from kicadgen.gui.component_state import BoundedValue, TextValue  # noqa: E402
from tests.test_edit_menu_window import fp  # noqa: E402,F401


class _Captured(Exception):
    """Raised by the stand-in of `_run_freecad`: carries the payload and stops the generator before any file."""

    def __init__(self, payload):
        super().__init__("captured")
        self.payload = payload


def _effective_payload(name, pins, body, output_dir, **options) -> str:
    """What the FreeCAD child really builds from one `_run_freecad` call, as text.

    Mirrors `freecad_build_body`: the lead diameter and length shape only the
    lead cylinders it draws (none without pins, or with the pins switched
    off), the lead colour those cylinders and the plated edge contacts; every
    other value of the payload (body box and colour, extra boxes with their
    own colour, notches, texts, fillets, the extra payload) is kept as passed.
    """
    shown = pins if getattr(body, "show_pins_3d", True) else []
    extra = options.get("extra_payload") or {}
    # CONTRACT CHANGED (review of the third round, 2026-11-21, M3-L5): a
    # «male_header» payload gets catalogue-size strips INSTEAD of the lead
    # cylinders (`freecad_build_body` empties its pin list after drawing
    # them), so the lead diameter and length shape nothing there.
    cylinders = shown if extra.get("pin_style") != "male_header" else []
    payload = {
        "body": (body.length_mm, body.width_mm, body.height_mm, body.offset_x_mm, body.offset_y_mm,
                 body.color_hex, options.get("body_rotation_deg")),
        "pins": pins, "notches": options.get("notches"), "extra_boxes": options.get("extra_boxes"),
        "edge_contacts": options.get("edge_contacts"), "extra_payload": options.get("extra_payload"),
        "face_texts": [vars(text) for text in options.get("face_texts") or ()],
        "fillets": [vars(fillet) for fillet in options.get("fillets") or ()],
        "show_markings_3d": bool(body.show_markings_3d)}
    if cylinders:
        payload["lead"] = (body.pin_diameter_mm, body.pin_length_mm)
    if shown or options.get("edge_contacts"):
        payload["pin_color"] = body.pin_color_hex
    return repr(payload)


def _inputs(window, tmp_path=None) -> str:
    """The files' FINAL inputs as comparable text: the footprint text and what FreeCAD builds.

    CONTRACT CHANGED (re-review of 2026-11-21, R7-G2): the STEP side was
    `vars(Body3DParams)`, an intermediate the package generator rewrites
    (`single_part_lead_diameter` replaces the lead diameter derived from
    «Foro»), so a field that changes nothing in the STEP «drove» it. Now:
    - footprint: the .kicad_mod text the generators write (uuids dropped,
      they are new at every build);
    - STEP: for a package and a single-part pin matrix, the payload the real
      generator hands to `_run_freecad` (`_effective_payload`); for a
      castellated module or a populated board, whose generators also match
      library models, the body and the module parameters (an intermediate,
      declared: those kinds are outside R7-G2).
    """
    import re
    from kicadgen.cad3d import step_generator
    from kicadgen.core.package_geometry import PackageGeometry
    try:
        params, host = window._footprint_inputs_now()
        footprint = re.sub(r'\(uuid "?[^)]*\)', "", window._build_footprint(host).render())
    except (ValueError, TypeError, ArithmeticError) as exc:      # fields that cannot form parameters
        params, footprint = None, f"refused: {exc}"
    body = window._current_body_params(photo_components=False)
    if body is None or params is None:
        return footprint + "|no STEP"
    direct = isinstance(params, PackageGeometry) or (window._footprint_kind() == "pin_header"
                                                     and not (body.populated_board or body.components))
    if not direct:
        values = vars(body)
        if window._footprint_kind() == "pin_header":
            # CONTRACT CHANGED (review of the third round, 2026-11-21, M3-L5):
            # a populated board's pins are male strips of catalogue size, or
            # nothing with «mostra pin» off; the lead length reaches neither
            # (`test_fix_1121_j1_listing.py` captures the real payload of
            # `_generate_populated_tht` and checks it through
            # `_effective_payload`). The other values stay an intermediate.
            values = {key: value for key, value in values.items() if key != "pin_length_mm"}
        return footprint + "|" + repr(values) + repr(params)

    def capture(*args, **options):
        raise _Captured(_effective_payload(*args, **options))
    original = step_generator._run_freecad
    step_generator._run_freecad = capture
    try:
        gui._generation_target(params)(params, body, tmp_path or window._project_dir())
    except _Captured as captured:
        return footprint + "|" + captured.payload
    finally:
        step_generator._run_freecad = original
    raise AssertionError("the generator never reached FreeCAD")


def _change(field) -> None:
    """Give a field another valid value (a bounded value moved inside its range, a text replaced)."""
    if isinstance(field, BoundedValue):
        step = 1 if isinstance(field.value(), int) else 0.37
        target = field.value() + step
        if target > field.maximum():
            target = field.value() - step
        field.setValue(target)
    elif isinstance(field, TextValue):
        field.setText("#123456" if field.text().startswith("#") else "1,2")


def _declared_matrix(window, monkeypatch) -> None:
    """A pin matrix whose body and height are documented, so the STEP side has a body to compare."""
    monkeypatch.setattr(window, "_matrix_body_declared", lambda: True)
    monkeypatch.setattr(window, "_matrix_height_declared", lambda: True)


def _check_kind(window, kind) -> set:
    """Change every history field once: listed exactly when it changes the files' inputs.

    @return The keys found listed (and driving).
    """
    assert window._footprint_kind() == kind
    listed = set()
    for key in sorted(gui.PARAMETER_HISTORY_FIELDS):
        shown = window._parameter_listed(key)
        before = _inputs(window)
        _change(getattr(window, key))
        drives = _inputs(window) != before
        assert shown == drives, (f"{key} in a {kind}: listed {shown} but "
                                 f"{'drives' if drives else 'does not drive'} the files")
        if shown:
            listed.add(key)
    assert listed <= gui.PARAMETER_HISTORY_KIND_FIELDS[kind]
    return listed


def test_the_package_lists_only_the_fields_the_package_reads(fp):
    # A body with its three dimensions, so the package has a STEP side to compare.
    fp._rebind_package(body_height_mm=2.0)
    # CONTRACT CHANGED (re-review of 2026-11-21, R7-G2): judged on the final
    # payload, an SMD package lists neither «Foro» (never reaches FreeCAD)
    # nor the lead length (no lead cylinder); the lead colour stays, the SMD
    # terminal boxes take it. A through-hole package: test_fix_1121_h1_history.
    assert _check_kind(fp, "package") == {"field_body_color", "field_pin_color"}


def test_the_pin_header_lists_only_the_fields_the_pin_header_reads(window, monkeypatch):
    window.package_geometry = None
    _declared_matrix(window, monkeypatch)
    listed = _check_kind(window, "pin_header")
    assert "field_cast_pcb" not in listed, "a single component's matrix ignores the board thickness field"
    assert {"field_pitch", "field_row_spacing", "field_body_height"} <= listed


def test_the_board_thickness_is_listed_for_a_photographed_board(window, monkeypatch):
    """Positive of the pin-header condition: on a photographed board the thickness drives the STEP."""
    window.package_geometry = None
    _declared_matrix(window, monkeypatch)
    monkeypatch.setattr(window, "_photo_inventory_family", lambda: True)
    # CONTRACT CHANGED (re-review of 2026-11-21, R7-G2): judged on what FreeCAD
    # builds, the board must be what a photographed pin matrix is, a populated
    # through-hole aggregate: its generator draws the PCB at that thickness
    # (`_generate_populated_tht`); the plain matrix payload carries none.
    monkeypatch.setattr(window, "_selected_family", lambda: "aggregate_tht")
    assert "field_cast_pcb" in _check_kind(window, "pin_header")


def _castellated(window, monkeypatch, declared) -> None:
    window.package_geometry = None
    window.group_castellated.setChecked(True)
    # A documented board size, so neither side is refused for a placeholder.
    monkeypatch.setattr(window, "_castellated_board_size_block", lambda: "")
    window._cast_declared_sizes = set(declared)


def test_the_castellated_module_lists_its_sizes_only_while_declared(window, monkeypatch):
    _castellated(window, monkeypatch, ())
    undeclared = _check_kind(window, "castellated")
    assert not undeclared & set(window.CAST_MODULE_SIZE_REFERENCES), "an estimate drives the generator"
    assert {"field_cast_body_length", "field_cast_inset"} <= undeclared


def test_a_declared_castellated_size_is_listed(window, monkeypatch):
    _castellated(window, monkeypatch, window.CAST_MODULE_SIZE_REFERENCES)
    assert set(window.CAST_MODULE_SIZE_REFERENCES) <= _check_kind(window, "castellated")


def test_an_option_is_listed_in_every_kind(fp):
    assert fp._parameter_listed(gui.OPTION_HISTORY_PREFIX + "include_nc_pins")
    assert not fp._parameter_listed(gui.OPTION_HISTORY_PREFIX + "show_pins_3d"), "not a history option"
