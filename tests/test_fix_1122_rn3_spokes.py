"""@brief Thermal spokes compared by what the copper is (review RN3-F2, RN3-F3, 2026-11-22).

@details Hand-made ``.kicad_mod`` texts only (the GitHub runner has no
KiCad). The rules were measured with kicad-cli 10.0 on a zone fill
(`library_compare._SPOKE_PERIOD_DEG`, `library_compare._spoke_delta`):

- RN3-F2: KiCad draws four spokes a quarter turn apart, so a spoke angle
  θ and θ + 90 are the same copper on every pad shape; θ and θ + 45 (or
  30 and 60) are not.
- RN3-F3: a round pad's rotation is not compared as copper, but it turns
  its spokes: the spoke direction is (rotation + θ) modulo 90.
- A mirror maps a spoke direction θ to -θ, so a mirrored comparison
  compares the negated generated direction.
"""

import pytest

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc
from kicadgen.services.messages import set_translator


@pytest.fixture(autouse=True)
def _italian_after():
    """Back to the Italian sources whatever the test did."""
    yield
    set_translator(None)


#: An asymmetric (chiral) set of pad positions: no turn or mirror maps it
#: onto itself, so a mirrored generated layout is detected as a mirror.
_CHIRAL = (("1", 0.0, 0.0), ("2", 2.54, 0.0), ("3", 5.08, 0.0), ("4", 0.0, 2.54))


def _footprint(pads):
    """A current-version footprint text with the given pad forms."""
    return '(footprint "Test"\n\t(version 20260206)\n\t(layer "F.Cu")\n' + "".join(f"\t{p}\n" for p in pads) + ")\n"


def _pad(number, x, y, *, shape="circle", rotation=0, angle=None, size=(2.0, 2.0), kind="thru_hole", more=""):
    """One copper pad; `angle` an explicit spoke angle or None (KiCad's default); `more` extra sub-forms."""
    spoke = "" if angle is None else f"(thermal_bridge_angle {angle})"
    drill = "(drill 0.8)" if kind != "smd" else ""
    layers = '"F.Cu" "F.Mask"' if kind == "smd" else '"*.Cu" "*.Mask"'
    return (f'(pad "{number}" {kind} {shape} (at {x} {y} {rotation}) (size {size[0]} {size[1]}) {drill} '
            f'(layers {layers}) {more} {spoke})')


def _compare(generated_pad, reference_pad, mirror=False):
    """compare_footprints of the chiral layout whose pad 1 is given on each side, X negated when `mirror`.

    `generated_pad` and `reference_pad` are dicts of `_pad` options; pads 2-4 are plain circles.
    """
    sign = -1 if mirror else 1
    generated = [_pad(n, sign * x, y, **(generated_pad if n == "1" else {})) for n, x, y in _CHIRAL]
    reference = [_pad(n, x, y, **(reference_pad if n == "1" else {})) for n, x, y in _CHIRAL]
    result = lc.compare_footprints(_footprint(generated), _footprint(reference))
    assert result.mirrored == mirror
    return result


def _pad_one(result):
    """The PadDelta of pad 1."""
    (pad,) = [pad for pad in result.pads if pad.number == "1"]
    return pad


_RECT = {"shape": "rect", "size": (3.0, 1.6), "kind": "smd"}
_OVAL = {"shape": "oval", "size": (3.0, 1.6)}


# ── RN3-F2: spokes repeat every quarter turn ────────────────────────────

@pytest.mark.parametrize("shape", [{}, _RECT, _OVAL], ids=["circle", "rect", "oval"])
@pytest.mark.parametrize("first,second", [(0, 90), (30, 120), (45, 135), (-60, 30), (15, 195), (0, 180)])
def test_angles_a_quarter_turn_apart_are_the_same_spokes(shape, first, second):
    """@brief Positive (measured: identical zone fill): θ and θ plus a multiple of 90 degrees give
    the same four spokes, so the pads compare identical on a circle, a rectangle and an oval
    (before: «0 invece di 90»). Negative twin below: angles that are NOT a quarter turn apart."""
    result = _compare(dict(shape, angle=first), dict(shape, angle=second))
    assert result.identical, [pad.settings for pad in result.differing_pads]


@pytest.mark.parametrize("shape", [{}, _RECT, _OVAL], ids=["circle", "rect", "oval"])
@pytest.mark.parametrize("first,second", [(0, 45), (30, 60), (15, 75)])
def test_angles_not_a_quarter_turn_apart_differ(shape, first, second):
    """@brief Negative (measured: spokes moved): 0 against 45, 30 against 60 and 15 against 75 are
    other spoke sets and are reported with the written angles."""
    pad = _pad_one(_compare(dict(shape, angle=first), dict(shape, angle=second)))
    assert pad.differences == ("settings",)
    assert pad.settings == (("thermal_bridge_angle", str(first), str(second)),)


def test_an_explicit_angle_against_an_equivalent_default():
    """@brief Positive: an explicit 0 on a rectangle equals KiCad's default 90 for it, an explicit
    -45 on a circle equals its default 45 (measured: rect 0 against default identical). Negative:
    an explicit 0 on a circle against its default 45 differs, the default named as such."""
    assert _compare(dict(_RECT, angle=0), _RECT).identical
    assert _compare({"angle": -45}, {}).identical
    (triple,) = _pad_one(_compare({"angle": 0}, {})).settings
    assert triple == ("thermal_bridge_angle", "0", "45") and isinstance(triple[2], lc.DefaultValue)


# ── RN3-F3: a round pad's rotation turns its spokes ────────────────────

def test_a_round_pad_rotation_combines_with_its_spoke_angle():
    """@brief Positive (measured): a circle at rotation 30 with angle 0 equals one at rotation 0
    with angle 30, rotation 30 with KiCad's 45 equals rotation 0 with 75, and rotation 45 with the
    default 45 equals rotation 0 with angle 0 (90 = 0 modulo 90). Negative: rotation 30 with
    angle 0 against rotation 0 with angle 60 points 30 against 60: both the angle and the
    rotation are named."""
    assert _compare({"rotation": 30, "angle": 0}, {"angle": 30}).identical
    assert _compare({"rotation": 30}, {"angle": 75}).identical
    assert _compare({"rotation": 45}, {"angle": 0}).identical
    pad = _pad_one(_compare({"rotation": 30, "angle": 0}, {"angle": 60}))
    assert pad.differences == ("rotation", "settings")
    assert pad.rotation == (30.0, 0.0)
    assert pad.settings == (("thermal_bridge_angle", "0", "60"),)


def test_a_rotated_round_pad_with_equal_angles_differs_by_rotation():
    """@brief Negative (measured: circle rotation 30 against 0, both default 45, differ): two
    plated circles with the same default angle at rotations 30 and 0 differ by «rotation» alone,
    told with their real rotations (before: identical, the rotation of a round pad never
    compared). Positive: a quarter turn (90) is the same spokes, and an NPTH hole has no spokes,
    so its rotation stays irrelevant."""
    pad = _pad_one(_compare({"rotation": 30}, {}))
    assert pad.differences == ("rotation",) and pad.rotation == (30.0, 0.0) and pad.settings == ()
    assert _compare({"rotation": 90}, {}).identical
    hole = {"kind": "np_thru_hole", "size": (0.8, 0.8)}
    assert _compare(dict(hole, rotation=30), hole).identical


def test_the_row_names_the_rotation_of_a_round_pad(monkeypatch, tmp_path):
    """@brief Positive: the comparison row tells «rotazione 30° invece di 0°» for the rotated
    circle. Negative: the circle written with the compensating angle (rotation 30, angle 0
    against angle 30) leaves the row without any pad line."""
    def row(generated_pad, reference_pad):
        """The comparison row of the chiral layout, the reference resolved to a file."""
        generated = [_pad(n, x, y, **(generated_pad if n == "1" else {})) for n, x, y in _CHIRAL]
        reference = [_pad(n, x, y, **(reference_pad if n == "1" else {})) for n, x, y in _CHIRAL]
        path = tmp_path / "Ref.kicad_mod"
        path.write_text(_footprint(reference), encoding="utf-8")
        monkeypatch.setattr(lc, "resolve_reference_footprint",
                            lambda lib, name, **_options: lc.ReferenceResolution(path))
        (result,) = check.library_comparison_checks(_footprint(generated), "Lib:Ref")
        return result
    turned = row({"rotation": 30}, {})
    assert "rotazione 30° invece di 0°" in str(turned.detail) and tuple(turned.pins) == ("1",)
    same = row({"rotation": 30, "angle": 0}, {"angle": 30})
    assert "rotazione" not in str(same.detail) and "thermal_bridge_angle" not in str(same.detail)


# ── mirror: the direction is negated ───────────────────────────────────

def _same_mirrored(generated_pad, reference_pad):
    """True when the mirrored comparison finds no differing pad and nothing uncompared.

    A mirrored comparison is never `identical` (the mirror itself is a
    difference of the footprint), so the pads are checked instead.
    """
    result = _compare(generated_pad, reference_pad, mirror=True)
    return not result.differing_pads and not result.uncompared


def test_a_mirror_negates_the_spoke_direction():
    """@brief Positive (measured: mirror images): a mirrored circle at rotation 20 with angle 50
    equals a library circle at rotation -20 with angle -50, a mirrored rectangle at rotation 30
    with angle 20 equals one at -30 with -20, and a mirrored rectangle with angle 30 equals one
    with 60 (-30 + 90). Negative: the same values unmirrored on the library side point elsewhere:
    the mirrored 30 against 30 reads «-30 invece di 30»."""
    assert _same_mirrored({"rotation": 20, "angle": 50}, {"rotation": -20, "angle": -50})
    assert _same_mirrored(dict(_RECT, rotation=30, angle=20), dict(_RECT, rotation=-30, angle=-20))
    assert _same_mirrored(dict(_RECT, angle=30), dict(_RECT, angle=60))
    assert not _same_mirrored({"rotation": 20, "angle": 50}, {"rotation": 20, "angle": 50})
    pad = _pad_one(_compare(dict(_RECT, angle=30), dict(_RECT, angle=30), mirror=True))
    assert pad.settings == (("thermal_bridge_angle", "-30", "30"),)
    assert pad.uncompared == ()


def test_an_unreadable_angle_stays_uncompared_under_a_mirror():
    """@brief Negative: a pad that writes the angle twice has no single direction: under a mirror
    it is still named uncompared (never guessed). Positive: without a mirror the two texts are
    compared as written, as before."""
    twice = "(thermal_bridge_angle 30) (thermal_bridge_angle 40)"
    def footprints(mirror):
        """(generated, reference) with pad 1 writing two angles on the generated side."""
        sign = -1 if mirror else 1
        generated = [_pad(n, sign * x, y) for n, x, y in _CHIRAL]
        # Pad 1's form closes with one parenthesis: the second angle goes just before it.
        generated[0] = generated[0][:-1] + f" {twice})"
        reference = [_pad(n, x, y) for n, x, y in _CHIRAL]
        return _footprint(generated), _footprint(reference)
    mirrored = lc.compare_footprints(*footprints(True))
    assert mirrored.mirrored and "pad:thermal_bridge_angle" in mirrored.uncompared
    plain = lc.compare_footprints(*footprints(False))
    assert _pad_one(plain).settings == (("thermal_bridge_angle", "30, 40", "45"),)


# ── review of the RN3 fix: pads that never get spokes ──────────────────

@pytest.mark.parametrize("kind,connection", [("thru_hole", 0), ("thru_hole", 2), ("smd", 2), ("smd", 3), ("smd", 0)])
def test_a_round_pad_without_spokes_ignores_its_rotation(kind, connection):
    """@brief Positive (measured with kicad-cli: same zone fill at rotation 30 and 0): a round pad
    whose zone connection is none (0), solid (2), or through-hole-only thermal (3) on an SMD pad
    never gets spokes, so its rotation is no difference. Negative twin below: thermal (1), and 3 on
    a through-hole pad, keep spokes that the rotation turns."""
    pad = {"kind": kind, "more": f"(zone_connect {connection})"}
    assert _compare(dict(pad, rotation=30), pad).identical


@pytest.mark.parametrize("kind,connection", [("thru_hole", 1), ("thru_hole", 3), ("smd", 1)])
def test_a_round_pad_with_thermal_spokes_keeps_its_rotation(kind, connection):
    """@brief Negative (measured: spokes turned): with a thermal connection (1, or 3 on a
    through-hole pad) the rotated round pad differs by «rotation»."""
    pad = {"kind": kind, "more": f"(zone_connect {connection})"}
    assert _pad_one(_compare(dict(pad, rotation=30), pad)).differences == ("rotation",)


def test_a_footprint_level_solid_connection_is_inherited():
    """@brief Positive (measured: footprint-level «(zone_connect 2)», same fill at rotation 30 and
    0): a pad that writes no connection inherits the footprint's solid one and gets no spokes.
    Negative: a pad that overrides it with its own thermal connection (1) keeps its spokes, and
    without the footprint setting the rotation turns them too."""
    def compare(footprint_form, pad_more=""):
        """The pad-1 delta of the chiral layout, pad 1 rotated by 30 on the generated side."""
        def text(rotation):
            """One footprint with the footprint-level form and pad 1 at `rotation`."""
            pads = [_pad(n, x, y, rotation=rotation if n == "1" else 0, more=pad_more if n == "1" else "")
                    for n, x, y in _CHIRAL]
            return _footprint(pads).replace('(layer "F.Cu")', f'(layer "F.Cu") {footprint_form}', 1)
        return _pad_one(lc.compare_footprints(text(30), text(0)))
    assert compare("(zone_connect 2)").differences == ()
    assert compare("(zone_connect 2)", "(zone_connect 1)").differences == ("rotation",)
    assert compare("").differences == ("rotation",)


def test_written_angles_on_pads_without_spokes_are_compared_as_written():
    """@brief Positive: on two solid round pads no direction exists, so neither the rotation nor
    the 90-degree period applies: 0 against 90 is a difference of the written texts (as an angle
    written on an NPTH hole, review N3-4). Negative: the same angles on thermal pads are one
    spoke set."""
    solid = {"more": "(zone_connect 2)"}
    pad = _pad_one(_compare(dict(solid, angle=0), dict(solid, angle=90)))
    assert pad.settings == (("thermal_bridge_angle", "0", "90"),)
    assert _compare({"angle": 0}, {"angle": 90}).identical


# ── review of the RN3 fix: each part against the tolerance ─────────────

def test_the_angle_and_the_rotation_are_each_judged_against_the_tolerance():
    """@brief A 2x2 round pad (half diagonal 1.414 mm): 2 degrees move a spoke by 0.049 mm, 4 by
    0.099, 6 by 0.148. Under a 0.07 mm tolerance, positive: an angle 2 degrees off is within it
    (no difference); a rotation of 6 degrees with the same angle names «rotation» only (the angle
    part is 0, never named). Negative: rotation 2 plus angle 2, each within the tolerance, turn
    the spokes by 4 degrees beyond it: both parts are named, never a difference without a cause."""
    tolerance = 0.07

    def pad_one(generated_pad, reference_pad):
        """The pad-1 delta under the tolerance."""
        generated = [_pad(n, x, y, **(generated_pad if n == "1" else {})) for n, x, y in _CHIRAL]
        reference = [_pad(n, x, y, **(reference_pad if n == "1" else {})) for n, x, y in _CHIRAL]
        return _pad_one(lc.compare_footprints(_footprint(generated), _footprint(reference),
                                              tolerance_mm=tolerance))
    assert pad_one({"angle": 47}, {}).differences == ()
    rotated = pad_one({"rotation": 6}, {})
    assert rotated.differences == ("rotation",) and rotated.settings == ()
    assert pad_one({"rotation": 2, "angle": 47}, {}).differences == ("rotation", "settings")


# ── review of the RN3 fix: custom, roundrect and trapezoid pads ────────

#: A 2 x 1 mm filled rectangle as a custom pad's only primitive.
_CUSTOM_POLY = "(primitives (gr_poly (pts (xy -1 -0.5) (xy 1 -0.5) (xy 1 0.5) (xy -1 0.5)) (width 0) (fill yes)))"


def test_a_custom_pad_with_a_circle_anchor_defaults_to_45():
    """@brief Positive: a custom pad with a circular anchor has KiCad's default 45, so no angle
    equals an explicit 135 (45 + 90). Negative: an explicit 0 points elsewhere and the custom
    pad's side reads as KiCad's default 45; with a rectangular anchor the default is 90, so the
    explicit 0 is the same spokes there."""
    circle = {"shape": "custom", "kind": "smd", "size": (1, 1),
              "more": f"(options (clearance outline) (anchor circle)) {_CUSTOM_POLY}"}
    rect = dict(circle, more=f"(options (clearance outline) (anchor rect)) {_CUSTOM_POLY}")
    assert _compare(circle, dict(circle, angle=135)).identical
    (triple,) = _pad_one(_compare(circle, dict(circle, angle=0))).settings
    assert triple == ("thermal_bridge_angle", "45", "0") and isinstance(triple[1], lc.DefaultValue)
    assert _compare(rect, dict(rect, angle=0)).identical


@pytest.mark.parametrize("shape,more", [("roundrect", "(roundrect_rratio 0.25)"), ("trapezoid", "(rect_delta 0 0.6)")])
def test_roundrect_and_trapezoid_spokes_repeat_every_quarter_turn(shape, more):
    """@brief Positive (measured on both shapes: same fill): 30 against 120 and 30 against 210 are
    one spoke set. Negative (measured: 30 against 60 moves the spokes): 30 against 75 differs."""
    pad = {"shape": shape, "kind": "smd", "size": (3.0, 1.6), "more": more}
    assert _compare(dict(pad, angle=30), dict(pad, angle=120)).identical
    assert _compare(dict(pad, angle=30), dict(pad, angle=210)).identical
    assert _pad_one(_compare(dict(pad, angle=30), dict(pad, angle=75))).settings == (
        ("thermal_bridge_angle", "30", "75"),)
