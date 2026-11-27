"""@brief The «file superato» gate sees the local overrides (solder mask, paste, clearance, zone connection).

The gate reads the .kicad_mod back and compares its pad records with the
footprint the applied parameters build (`MainWindow._footprint_alignment_block`).
Its records held geometry only, so an override changed in the parameters
and never written left the file «aligned» while KiCad would get the old
mask and paste openings. Now each record also carries the pad's and the
footprint's override signature (`core.footprint.overrides_signature`, and
`overrides_signature_from_node` for the file).

Positive and negative, told apart by the override and nothing else: a file
written from the model compares equal; the same file against a model whose
override changed (pad level, footprint level) compares different; a file
without any override -- every existing project -- is still aligned; the
STEP record (`step_source_pads`, geometry only) never depends on overrides.
"""
from dataclasses import replace

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.footprint import LocalOverrides  # noqa: E402
from kicadgen.generators.package import build_package  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from tests.local_overrides_fixtures import package_geometry  # noqa: E402


def _write(tmp_path, footprint, name):
    path = tmp_path / f"{name}.kicad_mod"
    path.write_text(footprint.render(), encoding="utf-8")
    return path


def _with_pad_override(geometry, **values):
    pins = list(geometry.pins)
    pins[0] = replace(pins[0], overrides=LocalOverrides(**values))
    return replace(geometry, pins=pins)


def test_a_footprint_without_overrides_is_still_aligned(tmp_path):
    """Every existing project: no override token in the file, none in the model -> () on both sides."""
    footprint = build_package(package_geometry())
    written = gui.read_footprint_pad_records(_write(tmp_path, footprint, "plain"))
    built = gui.footprint_pad_records(footprint)
    assert all(record[gui.PAD_RECORD_GEOMETRY_FIELDS:] == ((), ()) for record in written)
    assert all(record[gui.PAD_RECORD_GEOMETRY_FIELDS:] == ((), ()) for record in built)
    assert not gui._pad_records_differ(written, built)
    assert not gui._pad_records_differ(built, written)


@pytest.mark.parametrize("level", ["pad", "footprint"])
def test_a_file_written_from_overrides_is_aligned_and_a_changed_override_makes_it_stale(tmp_path, level):
    geometry = package_geometry()
    if level == "pad":
        first = _with_pad_override(geometry, solder_mask_margin_mm=0.05)
        second = _with_pad_override(geometry, solder_mask_margin_mm=0.07)
    else:
        first = replace(geometry, overrides=LocalOverrides(clearance_mm=0.2))
        second = replace(geometry, overrides=LocalOverrides(clearance_mm=0.25))
    written = gui.read_footprint_pad_records(_write(tmp_path, build_package(first), level))
    # Positive: the file written from the model compares equal to it.
    assert not gui._pad_records_differ(written, gui.footprint_pad_records(build_package(first)))
    # Negative: another value of the same override, same geometry -> stale.
    assert gui._pad_records_differ(written, gui.footprint_pad_records(build_package(second)))
    # Negative: the override cleared -> stale too.
    assert gui._pad_records_differ(written, gui.footprint_pad_records(build_package(geometry)))


def test_the_pad_level_signature_stays_on_its_pad(tmp_path):
    """The override of pad 1 is pad 1's: moving it to pad 2 is a difference, not a match."""
    geometry = package_geometry()
    on_first = _with_pad_override(geometry, solder_paste_margin_mm=-0.04)
    pins = list(geometry.pins)
    pins[1] = replace(pins[1], overrides=LocalOverrides(solder_paste_margin_mm=-0.04))
    on_second = replace(geometry, pins=pins)
    written = gui.read_footprint_pad_records(_write(tmp_path, build_package(on_first), "first"))
    assert gui._pad_records_differ(written, gui.footprint_pad_records(build_package(on_second)))


def test_the_step_record_ignores_the_overrides():
    """`step_source_pads` keeps the geometry fields: the STEP does not depend on mask or paste."""
    geometry = package_geometry()
    plain = gui.footprint_pad_records(build_package(geometry))
    stored = [tuple(record[:gui.PAD_RECORD_GEOMETRY_FIELDS]) for record in plain]
    with_override = gui.footprint_pad_records(build_package(
        _with_pad_override(geometry, solder_mask_margin_mm=0.05)))
    assert not gui._pad_records_differ(stored, with_override)
    # Negative: a geometry change is still seen through such a record.
    moved = list(with_override)
    moved[0] = moved[0][:2] + (moved[0][2] + 0.01,) + moved[0][3:]
    assert gui._pad_records_differ(stored, moved)


def test_the_window_records_the_step_pads_without_overrides(window, monkeypatch):
    """`_step_pads_for` hands the 3D worker geometry-only records, as the project file saves them."""
    monkeypatch.setattr(window, "_pad_records_of",
                        lambda params: gui.footprint_pad_records(build_package(
                            _with_pad_override(package_geometry(), solder_mask_margin_mm=0.05))))
    records = window._step_pads_for(object())
    assert records and all(len(record) == gui.PAD_RECORD_GEOMETRY_FIELDS for record in records)
    saved = [[r[0], r[1], r[2], r[3], r[4], r[5], r[6], list(r[7]), list(r[8])] for r in records]
    assert gui._valid_pad_records(saved) == records
