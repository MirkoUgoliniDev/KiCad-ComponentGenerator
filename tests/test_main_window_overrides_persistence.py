"""@brief Local overrides in the main window's persistence: doubt-answer keys and host pad overrides (2026-11-19).

Two defects of the round that added KiCad's local overrides:

- `_geometry_doubt_data_key` hashed `asdict(geometry)`; the new `overrides`
  fields changed the key of EVERY existing project, so each saved doubt
  answer was asked again. It now hashes
  `package_geometry.analysed_geometry_mapping` (asdict without the
  overrides), which for a geometry without overrides is the dict of the
  program before them.
- `_valid_pad_overrides` rebuilt each host pad entry as {"shape", "size"}
  only: an entry's local overrides were lost on save/reopen and on the
  footprint draft recovery. It now merges the valid ones
  (`pin_header.validated_pad_override_entry`) and logs why refused ones were
  dropped.
"""
import hashlib
import json
from dataclasses import asdict, replace

import pytest

pytest.importorskip("PyQt6")

from kicadgen.core.footprint import LocalOverrides  # noqa: E402
from kicadgen.gui import main_window as gui  # noqa: E402
from tests.local_overrides_fixtures import package_geometry  # noqa: E402


# ── doubt-answer key ────────────────────────────────────────────────────

def _key_before_overrides(geometry) -> str:
    """The key as the program computed it before the overrides existed.

    The dict `asdict` gave then had no "overrides" key, neither on the
    package nor on its pins, and no "terminal_dimensions" key (added in the
    same round, item 22): removing them reproduces that shape exactly.
    CONTRACT CHANGED 2026-11-19: `terminal_dimensions` is removed too, but
    only while it is None, exactly as `analysed_geometry_mapping` does.
    """
    data = asdict(geometry)
    data.pop("overrides", None)
    # CONTRACT CHANGED 2026-11-19: the fields added later in the same round
    # (item 22 `terminal_dimensions`, item 11 `exposed_pads`) did not exist
    # either; they are removed only while None, as the analysed mapping does.
    for added in ("terminal_dimensions", "exposed_pads"):
        if data.get(added) is None:
            data.pop(added, None)
    for pin in data["pins"]:
        pin.pop("overrides", None)
    data.pop("name", None)
    text = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def test_the_doubt_key_of_a_geometry_without_overrides_is_the_old_one():
    geometry = package_geometry()
    assert geometry.overrides is None and all(pin.overrides is None for pin in geometry.pins)
    assert gui.MainWindow._geometry_doubt_data_key(geometry) == _key_before_overrides(geometry)
    # Today's plain asdict has the new keys, hence another key: the defect.
    data = asdict(geometry)
    data.pop("name", None)
    plain = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]
    assert plain != _key_before_overrides(geometry)


def test_an_override_does_not_change_the_doubt_key_an_analysed_value_does():
    geometry = package_geometry()
    key = gui.MainWindow._geometry_doubt_data_key(geometry)
    pins = list(geometry.pins)
    pins[0] = replace(pins[0], overrides=LocalOverrides(solder_mask_margin_mm=0.05))
    declared = replace(geometry, pins=pins, overrides=LocalOverrides(clearance_mm=0.2))
    assert gui.MainWindow._geometry_doubt_data_key(declared) == key, "the user's declaration"
    # Negative: analysed data changed -> another key; the name alone does not count.
    assert gui.MainWindow._geometry_doubt_data_key(replace(geometry, body_length_mm=4.5)) != key
    assert gui.MainWindow._geometry_doubt_data_key(replace(geometry, name="OTHER")) == key


# ── host pad overrides ──────────────────────────────────────────────────

MASK = LocalOverrides(solder_mask_margin_mm=0.05).to_dict()


def _entries():
    """Pad 1 with KiCad local overrides, pad 2 without (the form saved before them)."""
    return {"1": {"shape": "circle", "size": 2.4, "overrides": dict(MASK)},
            "2": {"shape": "rect", "size": 2.0}}


def test_the_local_overrides_of_a_host_pad_survive_a_project_save_and_reopen(window, monkeypatch):
    monkeypatch.setattr(gui, "save_config", lambda config: None)
    window.header_pad_overrides = _entries()
    state = json.loads(json.dumps(window._project_state()))
    assert state["host_mounting"]["pad_overrides"] == _entries()
    window.header_pad_overrides = {}
    window._restore_mounting_state(state["host_mounting"])
    assert window.header_pad_overrides == _entries()
    # Negative: an entry without overrides gains none.
    assert "overrides" not in window.header_pad_overrides["2"]


def test_the_local_overrides_of_a_host_pad_survive_the_draft_recovery(window):
    state = dict(window._footprint_edit_state())
    state["pad_overrides"] = _entries()
    recovered = window._footprint_state_from_json(gui.MainWindow._footprint_state_json(state))
    assert recovered["pad_overrides"] == _entries()


def test_refused_local_overrides_are_dropped_with_the_reason_and_the_land_kept(window, monkeypatch):
    """Negative: an unknown token is not carried; the shape and size of the pad are."""
    lines = []
    monkeypatch.setattr(window, "_append_log", lambda text, *args, **kwargs: lines.append(str(text)))
    raw = {"1": {"shape": "circle", "size": 2.4, "overrides": {"no_such_field": 1.0}},
           "2": {"shape": "rect", "size": 2.0, "overrides": dict(MASK)}}
    kept = window._valid_pad_overrides(raw)
    assert kept == {"1": {"shape": "circle", "size": 2.4},
                    "2": {"shape": "rect", "size": 2.0, "overrides": dict(MASK)}}
    assert len(lines) == 1 and lines[0]
    # An entry refused for its land (unknown shape) is dropped whole, as before, without a line.
    lines.clear()
    assert window._valid_pad_overrides({"3": {"shape": "star", "size": 2.0,
                                              "overrides": dict(MASK)}}) == {}
    assert lines == []
