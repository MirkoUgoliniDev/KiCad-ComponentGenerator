"""@brief Re-review of 2026-11-21 (fixer H1), call sites of H2's exposed-pad fixes in the main window.

1. R2-M2 -- a pad edit that makes an SMD pad carry a treated number without
   being one of the treatment's lands («joined») is said in the log with the
   way to include it, never with the «removed» wording; the «removed»
   wording no longer claims that no SMD pad carries the number;
2. R2-M1 -- each single pad edit passes its own index map to the
   exposed-pad follow-up: a pad renumbered AND moved in one edit keeps its
   treatment, which the map derived from the two pad lists cannot follow;
3. R7-G7 -- «Crea serie…» refuses numbers equal to a pad's, but numbers
   that only read alike («01» beside «1») are the dialog's warning, not a
   refusal.

Each rule has a positive and a negative case told apart by structure. No AI,
no network, no FreeCAD.
"""
import pytest

pytest.importorskip("PyQt6")

from kicadgen.gui.footprint_pad_dialogs import in_place_index_map  # noqa: E402
from tests.test_exposed_pad_gui import TREATMENT, _ep_index, ep  # noqa: E402,F401


def _logged(window, monkeypatch) -> list:
    """Record the log lines of `window`."""
    lines = []
    monkeypatch.setattr(window, "_append_log", lambda text, *args, **kwargs: lines.append(text))
    return lines


# ── R2-M2: «joined» said with its remedy ────────────────────────────────────

def test_a_pad_renumbered_into_the_ep_number_is_said_joined(ep, monkeypatch):
    window = ep
    monkeypatch.setattr(window, "_confirm_shared_pad_numbers", lambda *_args: True)
    lines = _logged(window, monkeypatch)
    window._select_footprint_pad(0)
    window._fp_property_committed("number", "5")
    assert window.package_geometry.exposed_pads == (TREATMENT,), "the treatment keeps its own land"
    joined = [line for line in lines if "non fa parte del pad esposto 5" in line]
    assert len(joined) == 1 and "Pad esposto…" in joined[0]
    assert not any("rimosso" in line for line in lines), "never the «removed» wording"


def test_a_pad_renumbered_elsewhere_says_nothing_about_the_ep(ep, monkeypatch):
    """Negative: pad 1 renumbered 7 touches no treated number: no exposed-pad line."""
    window = ep
    lines = _logged(window, monkeypatch)
    window._select_footprint_pad(0)
    window._fp_property_committed("number", "7")
    assert window.package_geometry.exposed_pads == (TREATMENT,)
    assert not any("pad esposto" in line for line in lines)


def test_a_dropped_treatment_names_its_lost_parts_not_the_number(ep, monkeypatch):
    window = ep
    lines = _logged(window, monkeypatch)
    assert window._delete_package_pads([_ep_index(window)])
    removed = [line for line in lines if "rimosso" in line]
    assert len(removed) == 1 and "nessuna delle sue parti" in removed[0]
    assert "nessun pad SMD" not in removed[0]


# ── R2-M1: the edit's own index map ─────────────────────────────────────────

def _renumbered_and_moved(window):
    """The pads with the exposed pad renumbered 9 AND moved 0.5 mm right: one edit changing number and copper."""
    from dataclasses import replace
    pins = list(window.package_geometry.pins)
    index = _ep_index(window)
    pins[index] = replace(pins[index], number="9", x_mm=pins[index].x_mm + 0.5)
    return pins


def test_a_field_edit_that_renumbers_and_moves_the_ep_keeps_its_treatment(ep):
    """The multi-pad fields pass the in-place map: the land is the same pad, renumbered and moved."""
    window = ep
    index = _ep_index(window)
    assert window._set_package_pads_fields([index], {"number": "9", "x": 0.5})
    assert [treatment.number for treatment in window.package_geometry.exposed_pads] == ["9"]
    window.package_geometry.validate()


def test_the_derived_map_cannot_follow_such_an_edit(ep):
    """Negative: the same pads without the edit's map: the derived map loses the land, the treatment goes."""
    window = ep
    pins = _renumbered_and_moved(window)
    assert window._edit_footprint_draft({"package_pins": pins})
    assert window.package_geometry.exposed_pads is None
    window._undo_footprint_drawing()
    # With the map the same change follows the land (the plumbing of `_edit_footprint_draft`).
    assert window._edit_footprint_draft({"package_pins": pins, "package_pin_map": in_place_index_map(len(pins))})
    assert [treatment.number for treatment in window.package_geometry.exposed_pads] == ["9"]


def test_the_memo_of_the_pad_check_tells_two_maps_apart(ep):
    """The check is memoised on (package, pads, map): another map follows the treatment elsewhere."""
    window = ep
    package, pins = window.package_geometry, _renumbered_and_moved(window)
    derived = window._checked_pad_edit(package, pins)
    mapped = window._checked_pad_edit(package, pins, in_place_index_map(len(pins)))
    assert derived.exposed_pads is None and [t.number for t in mapped.exposed_pads] == ["9"]


# ── R7-G7: «Crea serie…» refuses equal numbers only ─────────────────────────

_SPEC = {"rows": 1, "columns": 2, "pitch_x": 10.0, "pitch_y": 10.0, "scheme": "rows", "start": 1}


def test_an_array_number_that_only_reads_alike_is_not_refused(ep):
    """«01» beside pad «1»: the dialog warns about it, the array is built."""
    window = ep
    pins = window._pad_array_pins(0, dict(_SPEC, prefix="0"))
    assert [pin.number for pin in pins[len(window.package_geometry.pins):]] == ["01"]


def test_an_array_number_equal_to_a_pads_is_refused(ep):
    """Negative: the same array without the prefix numbers its copy «1», pad 1's number: refused, never reused."""
    window = ep
    with pytest.raises(ValueError) as raised:
        window._pad_array_pins(0, dict(_SPEC, prefix=""))
    assert "già usati da altri pad: 1." in str(raised.value)
