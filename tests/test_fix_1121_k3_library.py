"""@brief Fixes of the review of 2026-11-21 on the KiCad library comparison row (findings LIB4-F1..F4).

@details Hand-made ``.kicad_mod`` texts only (the GitHub runner has no
KiCad). The legacy spoke-angle default (F3) was measured with kicad-cli 10.0
``fp upgrade --force`` on 2026-11-21: a custom pad with a circular anchor
and no ``thermal_bridge_angle`` is re-saved with ``(thermal_bridge_angle
90)`` from a file without a version or of version up to 20211014, without
it from 20211015 on.

- LIB4-F1 (user decision 2026-11-21, option b): a fabrication property the
  generators cannot write (``pad_prop_mechanical`` among them) keeps the row
  a WARN, is named by its own label and the remedy sends the user to KiCad.
- LIB4-F2: a pad label is named once per list.
- LIB4-F3: a KiCad 5 custom pad with a circular anchor gets the old default
  spoke angle.
- LIB4-F4: labels of pads sharing a number carry the pad's position.
"""

import pytest

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc


def _footprint(pads, version="20260206", head="footprint"):
    """A footprint text with the given pad forms; `version` None writes no version token."""
    token = "" if version is None else f"\t(version {version})\n"
    return f'({head} "Test"\n{token}\t(layer "F.Cu")\n' + "".join(f"\t{pad}\n" for pad in pads) + ")\n"


def _smd(number, x, y, *, size=(1.0, 0.6), layers='"F.Cu" "F.Mask" "F.Paste"', more=""):
    """One rectangular SMD pad form."""
    return f'(pad "{number}" smd rect (at {x} {y}) (size {size[0]} {size[1]}) (layers {layers}) {more})'


def _row(monkeypatch, tmp_path, generated, reference):
    """The one comparison row of two footprint texts, the reference resolved to a file holding it."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(reference, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))
    (row,) = check.library_comparison_checks(generated, "Lib:Ref")
    return row


_PLACES = (("1", 0), ("2", 3), ("3", 6))


def _with_property(token, number="2", size_of=lambda number: (1.0, 0.6)):
    """Three pads, pad `number` carrying ``(property <token>)`` when `token` is given."""
    return _footprint([_smd(n, x, 0, size=size_of(n), more=f"(property {token})" if token and n == number else "")
                       for n, x in _PLACES])


# ── LIB4-F1: named properties, remedy in KiCad ──────────────────────────

def test_a_mechanical_pad_is_a_warn_named_meccanico_with_a_kicad_remedy(monkeypatch, tmp_path):
    """@brief Positive: a library pad «(property pad_prop_mechanical)» against the generated pad
    without it is the same copper but a WARN (user decision, option b): the detail names
    «meccanico» (never the raw token), the remedy names it too, says KiCadGen writes no pad
    fabrication property and points to KiCad's footprint editor; the old remedy, which listed
    other properties and asked to set it «nel pad», is gone."""
    row = _row(monkeypatch, tmp_path, _with_property(None), _with_property("pad_prop_mechanical"))
    assert row.status == "WARN" and row.pins == ("2",)
    detail, remedy = str(row.detail), str(row.remedy)
    assert "non impostato invece di meccanico" in detail and "pad_prop_mechanical" not in detail
    assert "Proprietà di fabbricazione diverse: meccanico." in remedy
    assert "KiCadGen non scrive le proprietà di fabbricazione dei pad" in remedy
    assert "editor di footprint di KiCad" in remedy
    assert "castellato" not in remedy and "impostala nel pad" not in remedy


def test_a_bga_pad_alone_stays_information_on_an_ok_row(monkeypatch, tmp_path):
    """@brief Negative: the same difference with ``pad_prop_bga`` (declared informational) keeps the
    row OK with no remedy; the informational line names it by its label «BGA»."""
    row = _row(monkeypatch, tmp_path, _with_property(None), _with_property("pad_prop_bga"))
    assert row.status == "OK" and str(row.remedy) == ""
    assert "non impostato invece di BGA" in str(row.detail) and "pad_prop_bga" not in str(row.detail)


@pytest.mark.parametrize("token, label", [("pad_prop_castellated", "castellato"),
                                          ("pad_prop_fiducial_glob", "fiducial globale"),
                                          ("pad_prop_fiducial_loc", "fiducial locale"),
                                          ("pad_prop_testpoint", "punto di test"),
                                          ("pad_prop_pressfit", "press-fit"),
                                          ("pad_prop_future_kind", "pad_prop_future_kind")])
def test_every_unwritable_property_is_named_by_its_own_label(monkeypatch, tmp_path, token, label):
    """@brief Positive: each property that makes the row a WARN is named in the remedy by ITS label
    (an unknown token as written). Negative within the case: no other property is named, so the
    remedy says what differs, not a fixed example list."""
    row = _row(monkeypatch, tmp_path, _with_property(None), _with_property(token))
    remedy = str(row.remedy)
    assert row.status == "WARN" and f"Proprietà di fabbricazione diverse: {label}." in remedy
    others = {"castellato", "meccanico", "punto di test", "press-fit", "fiducial globale"} - {label}
    assert not any(other in remedy for other in others)


def test_the_fabrication_remedy_follows_a_copper_difference(monkeypatch, tmp_path):
    """@brief Positive: a mechanical property AND a different copper size: the copper remedy comes
    first and the fabrication sentence naming «meccanico» follows. Negative: the same size
    difference without the property has the copper remedy alone."""
    bigger = lambda number: (1.2, 0.6) if number == "3" else (1.0, 0.6)
    row = _row(monkeypatch, tmp_path, _with_property(None, size_of=bigger), _with_property("pad_prop_mechanical"))
    remedy = str(row.remedy)
    assert row.status == "WARN" and remedy.startswith("La libreria ufficiale può differire")
    assert "Proprietà di fabbricazione diverse: meccanico." in remedy
    plain = _row(monkeypatch, tmp_path, _with_property(None, size_of=bigger), _with_property(None))
    assert "KiCadGen non scrive" not in str(plain.remedy)


def test_fabrication_remedy_names_only_non_informational_tokens():
    """@brief Positive: a mechanical and a BGA difference name only «meccanico». Negative: BGA and
    heatsink alone give no remedy."""
    entries = [("1", ((), ("pad_prop_mechanical",))), ("2", ((), ("pad_prop_bga",))),
               ("3", ((), ("pad_prop_mechanical",)))]
    remedy = str(check._fabrication_remedy(entries))
    assert "diverse: meccanico." in remedy and "BGA" not in remedy
    assert check._fabrication_remedy([("1", ((), ("pad_prop_bga", "pad_prop_heatsink")))]) == ""


# ── LIB4-F2 and LIB4-F4: labels of pads sharing a number ───────────────

def test_pads_sharing_a_number_carry_their_position(monkeypatch, tmp_path):
    """@brief Positive: two vias numbered 5 whose drills differ in different ways get labels with
    their positions (so a swap is visible). Negative: pad 1, unique, differing too, stays a bare
    number."""
    def via(x, drill):
        """One plated via numbered 5."""
        return f'(pad "5" thru_hole circle (at {x} 0) (size 0.6 0.6) (drill {drill}) (layers "*.Cu"))'
    reference = _footprint([_smd("1", -3, 0), via(0, 0.3), via(1, 0.3)])
    generated = _footprint([_smd("1", -3, 0, size=(1.2, 0.6)), via(0, 0.25), via(1, 0.35)])
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "Pad 5 in (0; 0): foro 0.25 invece di 0.3" in detail
    assert "Pad 5 in (1; 0): foro 0.35 invece di 0.3" in detail
    assert "Pad 1: dimensioni" in detail and "Pad 1 in (" not in detail


def test_a_label_is_named_once_per_list(monkeypatch, tmp_path):
    """@brief Positive: two lands numbered 7 at the SAME centre (front and back copper) with the
    same fabrication difference read «pad 7 in (2; 0)» once, not twice. Negative: two lands
    numbered 7 at different centres are both named."""
    mech = "(property pad_prop_mechanical)"
    stacked = lambda more: _footprint([_smd("1", -2, 0), _smd("7", 2, 0, layers='"F.Cu"', more=more),
                                       _smd("7", 2, 0, layers='"B.Cu"', more=more)])
    detail = str(_row(monkeypatch, tmp_path, stacked(""), stacked(mech)).detail)
    assert detail.count("7 in (2; 0)") == 1
    apart = lambda more: _footprint([_smd("1", -2, 0), _smd("7", 2, 0, more=more), _smd("7", 4, 0, more=more)])
    detail = str(_row(monkeypatch, tmp_path, apart(""), apart(mech)).detail)
    assert "pad 7 in (2; 0), 7 in (4; 0): non impostato invece di meccanico" in detail


def test_positioned_and_unique_labels_helpers():
    """@brief Positive: a repeated label gets its position, a missing position keeps it bare.
    Negative: a unique label never gets a position; repeats are removed in order."""
    labels = check._positioned_labels([("2", (0.0, 1.5)), ("3", (4.0, 0.0)), ("2", (1.0, -1.5)), ("4", None)])
    assert [str(label) for label in labels] == ["2 in (0; 1.5)", "3", "2 in (1; -1.5)", "4"]
    assert [str(label) for label in check._positioned_labels([("9", None), ("9", None)])] == ["9", "9"]
    assert check._unique_labels(["2", "3", "2", "3", "4"]) == ["2", "3", "4"]


def test_unmatched_pads_of_one_number_carry_their_position(monkeypatch, tmp_path):
    """@brief Positive: two reference vias numbered 5 without a generated partner are listed with
    their positions in the library's frame. Negative: a single unmatched pad 9 stays bare."""
    via = lambda x: f'(pad "5" thru_hole circle (at {x} 0) (size 0.6 0.6) (drill 0.3) (layers "*.Cu"))'
    reference = _footprint([_smd("1", -3, 0), _smd("2", 3, 0), via(0), via(1), _smd("9", 0, 4)])
    generated = _footprint([_smd("1", -3, 0), _smd("2", 3, 0)])
    result = lc.compare_footprints(generated, reference)
    assert result.only_reference_positions == ((0.0, 0.0), (1.0, 0.0), (0.0, 4.0))
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "Pad solo nel footprint della libreria: 5 in (0; 0), 5 in (1; 0), 9" in detail


# ── LIB4-F3: legacy default spoke angle ─────────────────────────────────

def _custom(angle=None, anchor="circle"):
    """One custom SMD pad with the given anchor and, when given, an explicit spoke angle."""
    spoke = "" if angle is None else f"(thermal_bridge_angle {angle}) "
    return (f'(pad "1" smd custom (at 0 0) (size 0.5 0.5) (layers "F.Cu" "F.Paste" "F.Mask") {spoke}'
            f'(options (clearance outline) (anchor {anchor})) '
            '(primitives (gr_line (start 0 0) (end 1 1) (width 0.1))))')


_OTHER = _smd("2", 4, 0)


def test_a_kicad5_custom_pad_equals_its_kicad10_resave():
    """@brief Positive: a KiCad 5 ``(module ...)`` custom pad with a circular anchor and no spoke
    angle equals the KiCad 10 form with the explicit ``(thermal_bridge_angle 90)`` that kicad-cli
    writes on re-save; so does a file of version 20211014. Negative: the KiCad 10 form WITHOUT the
    angle (the current default, 45) differs from the KiCad 5 pad by its spoke angle, and so does a
    version-20211015 file without it."""
    legacy = _footprint([_custom(), _OTHER], version=None, head="module")
    resaved = _footprint([_custom(90), _OTHER])
    assert lc.compare_footprints(legacy, resaved).identical
    assert lc.compare_footprints(_footprint([_custom(), _OTHER], version="20211014"), resaved).identical
    modern = _footprint([_custom(), _OTHER])
    differing = lc.compare_footprints(legacy, modern).differing_pads
    # CONTRACT CHANGED (review of 2026-11-21, RK3-F8): the modern pad's absent angle is KiCad's
    # default for a circular-anchor custom pad, 45, a `DefaultValue` -- never None («non impostato»).
    assert [(pad.number, pad.settings) for pad in differing] == [("1", (("thermal_bridge_angle", "90", "45"),))]
    assert isinstance(differing[0].settings[0][2], lc.DefaultValue)
    assert not lc.compare_footprints(_footprint([_custom(), _OTHER], version="20211015"), resaved).identical


def test_a_real_spoke_angle_difference_is_still_reported_in_a_legacy_file():
    """@brief Negative: a KiCad 5 custom pad with an explicit 30-degree spoke against the KiCad 10
    re-save with 90 differs. Positive: the legacy default applies only where it differs from the
    current one -- a rectangular-anchor custom pad and a circle pad from KiCad 5 equal their
    modern forms without the angle."""
    legacy = _footprint([_custom(30), _OTHER], version=None, head="module")
    differing = lc.compare_footprints(legacy, _footprint([_custom(90), _OTHER])).differing_pads
    assert [(pad.number, pad.settings) for pad in differing] == [("1", (("thermal_bridge_angle", "30", "90"),))]
    rect_anchor = lambda version, head: _footprint([_custom(anchor="rect"), _OTHER], version=version, head=head)
    assert lc.compare_footprints(rect_anchor(None, "module"), rect_anchor("20260206", "footprint")).identical
    circle = '(pad "1" thru_hole circle (at 0 0) (size 1.7 1.7) (drill 1) (layers "*.Cu" "*.Mask"))'
    assert lc.compare_footprints(_footprint([circle, _OTHER], version=None, head="module"),
                                 _footprint([circle, _OTHER])).identical
