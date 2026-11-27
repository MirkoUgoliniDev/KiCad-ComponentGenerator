"""@brief Fixes of the review of 2026-11-22 on the KiCad library comparison row (findings N3-1..N3-5).

@details Hand-made ``.kicad_mod`` texts only (the GitHub runner has no
KiCad).

- N3-1: the pad number is part of the pairing cost, so stacked front/back
  lands pair by side on a cost tie.
- N3-2: every pad line with a blank number uses the blank-number template
  (by-number path, renumbered correspondence), in all four languages.
- N3-3: the spoke angle is compared in every pad frame when every
  effective angle is a multiple of 45 degrees, else named uncompared.
- N3-4: no default spoke angle on pads that cannot have spokes (NPTH, no
  copper layer).
- N3-5: on the by-number path, unmatched mounting lands (and copperless
  pads) on both sides are compared apart.
"""

import re

import pytest

from kicadgen.services import component_check as check
from kicadgen.services import library_compare as lc
from kicadgen.services.i18n import DEFAULT_TRANSLATIONS
from kicadgen.services.messages import set_translator


@pytest.fixture(autouse=True)
def _italian_after():
    """Back to the Italian sources whatever the test did."""
    yield
    set_translator(None)


def _footprint(pads):
    """A current-version footprint text with the given pad forms."""
    return '(footprint "Test"\n\t(version 20260206)\n\t(layer "F.Cu")\n' + "".join(f"\t{p}\n" for p in pads) + ")\n"


def _tht(number, x, y, *, size=1.7, drill=1.0, shape="circle", more=""):
    """One plated through-hole pad form."""
    return (f'(pad "{number}" thru_hole {shape} (at {x} {y}) (size {size} {size}) (drill {drill}) '
            f'(layers "*.Cu" "*.Mask") {more})')


def _land(number, side, size, x=-3.0, y=6.0):
    """One SMD land on the `side` («F» or «B») copper."""
    return f'(pad "{number}" smd rect (at {x} {y}) (size {size} {size}) (layers "{side}.Cu" "{side}.Mask"))'


def _row(monkeypatch, tmp_path, generated, reference):
    """The one comparison row of two footprint texts, the reference resolved to a file holding it."""
    path = tmp_path / "Ref.kicad_mod"
    path.write_text(reference, encoding="utf-8")
    monkeypatch.setattr(lc, "resolve_reference_footprint",
                        lambda lib, name, **_options: lc.ReferenceResolution(path))
    (row,) = check.library_comparison_checks(generated, "Lib:Ref")
    return row


#: An asymmetric (chiral) set of pin positions: no turn or mirror maps it
#: onto itself.
_CHIRAL = (("1", 0.0, 0.0), ("2", 2.54, 0.0), ("3", 5.08, 0.0), ("4", 0.0, 2.54))

#: The library's numbering of the same positions (1 and 2 swapped).
_SWAP = {"1": "2", "2": "1", "3": "3", "4": "4"}


def _renumbered(extra_generated=(), extra_reference=(), mirror=False):
    """(generated, reference): the chiral pins renumbered in the library, plus extra pads; X negated when `mirror`."""
    sign = -1 if mirror else 1
    generated = _footprint([_tht(n, sign * x, y) for n, x, y in _CHIRAL] + list(extra_generated))
    reference = _footprint([_tht(_SWAP[n], x, y) for n, x, y in _CHIRAL] + list(extra_reference))
    return generated, reference


def _same_pins(extra_generated=(), extra_reference=()):
    """(generated, reference): the chiral pins numbered alike on both sides, plus extra pads."""
    pins = [_tht(n, x, y) for n, x, y in _CHIRAL]
    return _footprint(pins + list(extra_generated)), _footprint(pins + list(extra_reference))


def _headline(row):
    """The row's headline (the line after the «Differenze rispetto a …» title)."""
    return str(row.detail).split("\n")[1]


# ── N3-1: the number in the pairing cost ───────────────────────────────

@pytest.mark.parametrize("order", ["front first", "back first", "mirrored"])
def test_stacked_front_back_lands_pair_by_side(monkeypatch, tmp_path, order):
    """@brief Positive (p7.py H, H2, H3): a front land «MP» and a back land without number share
    one centre, their sizes crossed against the library's: each pairs with its own side's land
    (one size difference each), in any file order and under a mirror -- never «numero MP invece di
    nessun numero; layer …», and the headline excludes nothing (every land keeps its number)."""
    lands = [_land("MP", "F", 2.4, x=3.0 if order == "mirrored" else -3.0),
             _land("", "B", 2.5, x=3.0 if order == "mirrored" else -3.0)]
    if order == "back first":
        lands.reverse()
    generated, reference = _renumbered(lands, [_land("MP", "F", 2.5), _land("", "B", 2.4)],
                                       mirror=order == "mirrored")
    row = _row(monkeypatch, tmp_path, generated, reference)
    detail = str(row.detail)
    assert "Pad MP: dimensioni 2.4 invece di 2.5" in detail
    assert re.search(r"Pad senza numero in \(-?3; 6\): dimensioni 2.5 invece di 2.4", detail)
    assert "invece di nessun numero" not in detail and "nessun numero invece di" not in detail
    assert "layer" not in detail and "esclus" not in _headline(row)


@pytest.mark.parametrize("order", ["front first", "back first", "mirrored"])
def test_identical_stacked_lands_with_swapped_numbers_pair_by_side(monkeypatch, tmp_path, order):
    """@brief Positive (review O3-F1, q6.py A/B): identical lands stacked at one centre, the
    generated one numbered blank on F.Cu and «MP» on B.Cu, the library the other way: the copper
    agrees side by side, so each land pairs with its own side's and the row names the NUMBER
    difference -- never «layer F.Cu … invece di B.Cu …» -- in any file order and under a mirror.
    Before, the number was summed with the physical aspects and tied with the layers."""
    x = 3.0 if order == "mirrored" else -3.0
    lands = [_land("", "F", 2.5, x=x), _land("MP", "B", 2.5, x=x)]
    if order == "back first":
        lands.reverse()
    generated, reference = _renumbered(lands, [_land("MP", "F", 2.5), _land("", "B", 2.5)],
                                       mirror=order == "mirrored")
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert re.search(r"Pad senza numero in \(-?3; 6\): nessun numero invece di MP\n", detail + "\n"), detail
    assert re.search(r"Pad MP: numero MP invece di nessun numero\n", detail + "\n"), detail
    assert "layer" not in detail


def test_fewer_physical_differences_beat_a_number_match():
    """@brief Negative (review O3-F1): the number only breaks ties of the PHYSICAL count. The
    generated «MP» land on F.Cu is a 3 mm circle, its blank land on B.Cu a 2 mm square; the library
    puts the circle on B.Cu without number and the square on F.Cu as «MP»: same side means two
    physical differences (shape and size), the other side one (layers), so the pads pair across
    the sides despite the number. With the shapes the same on each side (positive) they pair by side."""
    def records(*pads):
        """The PadRecords of the given pad forms."""
        return list(lc.read_footprint_text(_footprint(list(pads))).pads)

    def circle(number, side):
        """A 3 mm circular land on the `side` copper."""
        return f'(pad "{number}" smd circle (at -3 6) (size 3 3) (layers "{side}.Cu" "{side}.Mask"))'

    mine = records(circle("MP", "F"), _land("", "B", 2.0))
    theirs = records(_land("MP", "F", 2.0), circle("", "B"))
    pairs, _left_g, _left_r = lc._pair_group(mine, [lc._board_pad(pad) for pad in mine], theirs)
    assert sorted(pairs) == [(0, 1), (1, 0)]
    theirs = records(circle("", "F"), _land("MP", "B", 2.0))
    pairs, _left_g, _left_r = lc._pair_group(mine, [lc._board_pad(pad) for pad in mine], theirs)
    assert sorted(pairs) == [(0, 0), (1, 1)]


def test_swapped_numbers_at_distinct_positions_are_still_reported(monkeypatch, tmp_path):
    """@brief Negative: the «MP» and blank lands sit at two DIFFERENT positions, swapped between
    the footprints: the distance pairs them by position first, so both number differences are
    named and the headline excludes the mounting lands -- the number only breaks ties."""
    generated, reference = _renumbered([_land("MP", "F", 2.5), _land("", "F", 2.5, x=8.0)],
                                       [_land("", "F", 2.5), _land("MP", "F", 2.5, x=8.0)])
    row = _row(monkeypatch, tmp_path, generated, reference)
    detail = str(row.detail)
    assert "Pad MP: numero MP invece di nessun numero" in detail
    assert "Pad senza numero in (8; 6): nessun numero invece di MP" in detail
    assert "piazzole di montaggio escluse" in _headline(row)


def test_the_pairing_cost_counts_the_number():
    """@brief Unit: two pads at one centre whose other aspects tie (one difference either way)
    pair by number. Negative: with the centres apart the nearest pad wins even against its number."""
    def records(*pads):
        """The PadRecords of the given pad forms."""
        return list(lc.read_footprint_text(_footprint(list(pads))).pads)

    mine = records(_land("MP", "F", 2.4), _land("", "B", 2.5))
    theirs = records(_land("", "B", 2.4), _land("MP", "F", 2.5))
    aligned = [lc._board_pad(pad) for pad in mine]
    pairs, left_g, left_r = lc._pair_group(mine, aligned, theirs)
    assert sorted(pairs) == [(0, 1), (1, 0)] and left_g == left_r == []
    mine = records(_land("MP", "F", 2.5), _land("", "F", 2.5, x=8.0))
    theirs = records(_land("", "F", 2.5), _land("MP", "F", 2.5, x=8.0))
    pairs, _left_g, _left_r = lc._pair_group(mine, [lc._board_pad(pad) for pad in mine], theirs)
    assert sorted(pairs) == [(0, 0), (1, 1)]


# ── N3-2: no «Pad pad senza numero» on any path, in any language ───────

def _translator(language):
    """A translator reading the shipped catalog in `language`, the Italian source when a key is missing."""
    def translate(key, default=None):
        """The catalog text of `key` in the language, else the source."""
        return DEFAULT_TRANSLATIONS.get(key, {}).get(language) or default
    return translate


def _doubled_blank_label(detail, language):
    """The lines holding, ANYWHERE, the word «pad» of the row's templates followed by the blank-number label.

    CONTRACT CHANGED (review of 2026-11-22, O3-F4): the search covers the
    whole line, not only its start, so the fabrication line («… (non il
    rame): pad pad senza numero …») is seen too. The nouns are the first
    words of the catalog's «Pad {pad}: …» and «pad {pads}: … invece di …»
    templates in `language` («Pad», «pastille», …).
    """
    label = DEFAULT_TRANSLATIONS["ui:pad senza numero"][language]
    nouns = {DEFAULT_TRANSLATIONS[key][language].split()[0]
             for key in ("ui:Pad {pad}: {differences}", "ui:pad {pads}: {generated} invece di {reference}")}
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(noun) for noun in sorted(nouns)) + r")\s+"
                         + re.escape(label), re.IGNORECASE)
    return [line for line in detail.split("\n") if pattern.search(line)]


def _blank_cases():
    """(name, generated, reference) of every path that writes a blank-numbered pad line."""
    pins = [_tht(1, 0, 0), _tht(2, 2.54, 0), _tht(3, 5.08, 0)]
    blank = lambda size, x=-3: _tht("", x, 6, size=size, drill=1.5)
    chiral = [(0, 0), (2.54, 0), (5.08, 0), (0, 2.54), (7, 7)]
    return [
        ("by number, repeated blank", _footprint(pins + [blank(2.4), blank(2.5, 8)]),
         _footprint(pins + [blank(2.5), blank(2.5, 8)])),
        ("by number, single blank", _footprint(pins + [blank(2.4)]), _footprint(pins + [blank(2.5)])),
        ("renumbered, blank against numbered",
         _footprint([_tht(str(i + 1), x, y) for i, (x, y) in enumerate(chiral[:4])] + [_tht("", 7, 7, size=2.0)]),
         _footprint([_tht(str([2, 1, 3, 4, 5][i]), x, y) for i, (x, y) in enumerate(chiral)])),
        ("renumbered, numbered against blank",
         _footprint([_tht(str([2, 1, 3, 4, 5][i]), x, y) for i, (x, y) in enumerate(chiral)]),
         _footprint([_tht(str(i + 1), x, y) for i, (x, y) in enumerate(chiral[:4])] + [_tht("", 7, 7, size=2.0)])),
        # Review O3-F4: the fabrication line on the three paths.
        ("fabrication, by number", _footprint(pins + [_tht("", -3, 6, more=_MECHANICAL), _tht("", 8, 6)]),
         _footprint(pins + [_tht("", -3, 6), _tht("", 8, 6)])),
        ("fabrication, apart against MP", _footprint(pins + [_tht("", -3, 6)]),
         _footprint(pins + [_tht("MP", -3, 6, more=_MECHANICAL)])),
        ("fabrication, renumbered",
         _footprint([_tht(str([2, 1, 3, 4][i]), x, y) for i, (x, y) in enumerate(chiral[:4])]
                    + [_tht("", 7, 7, more=_MECHANICAL)]),
         _footprint([_tht(str(i + 1), x, y) for i, (x, y) in enumerate(chiral[:4])] + [_tht("", 7, 7)])),
    ]


#: A pad fabrication property that may change KiCad's outputs (a WARN line).
_MECHANICAL = "(property pad_prop_mechanical)"


@pytest.mark.parametrize("language", ["it", "en", "fr", "de"])
def test_no_doubled_blank_label_on_any_path(monkeypatch, tmp_path, language):
    """@brief Positive: on the by-number path (repeated and single blank lands) and on the
    renumbered path (a blank pad against a numbered one, both ways) no line reads «Pad pad senza
    numero» in any of the four languages, and each case names its blank pad. Negative: the same
    detection does find the doubled label in a line built with the numbered template -- the check
    is not blind."""
    set_translator(_translator(language))
    for name, generated, reference in _blank_cases():
        detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
        assert _doubled_blank_label(detail, language) == [], (name, detail)
    set_translator(_translator(language))
    numbered = str(check.tx("Pad {pad}: {differences}", pad=check._compared_pad_label(""), differences="x"))
    assert _doubled_blank_label(numbered, language) == [numbered]
    # CONTRACT CHANGED (review of 2026-11-22, O3-F4): the detection also
    # finds the doubled word in the middle of a line (the fabrication form).
    inline = "x: " + str(check.tx("pad {pads}: {generated} invece di {reference}",
                                  pads=check._compared_pad_label(""), generated="a", reference="b"))
    assert _doubled_blank_label(inline, language) == [inline]


def test_fabrication_line_never_doubles_the_pad_word(monkeypatch, tmp_path):
    """@brief Positive (review O3-F4, q2.py S1, Italian sources): a blank pad's differing
    fabrication property reads «(non il rame): pad senza numero in (-3; 6): meccanico invece di
    non impostato.» on every path (by number, compared apart, renumbered), and a group mixing a
    numbered pad with a blank one lists the number first under one «pad» («pad 2, pad senza
    numero: …»). Negative: a group of numbered pads keeps the «pad» prefix («pad 1: …»)."""
    pins = [_tht(1, 0, 0), _tht(2, 2.54, 0), _tht(3, 5.08, 0)]
    cases = {name: str(_row(monkeypatch, tmp_path, generated, reference).detail)
             for name, generated, reference in _blank_cases() if name.startswith("fabrication")}
    # Two blank pads by number: the label carries the position; a single
    # blank pad (compared apart, renumbered) is not positioned.
    assert "(non il rame): pad senza numero in (-3; 6): meccanico invece di non impostato." in cases[
        "fabrication, by number"]
    assert "(non il rame): pad senza numero: non impostato invece di meccanico." in cases[
        "fabrication, apart against MP"]
    assert "(non il rame): pad senza numero: meccanico invece di non impostato." in cases[
        "fabrication, renumbered"]
    mixed = str(_row(monkeypatch, tmp_path,
                     _footprint([_tht(1, 0, 0), _tht(2, 2.54, 0, more=_MECHANICAL), _tht(3, 5.08, 0),
                                 _tht("", -3, 6, more=_MECHANICAL)]),
                     _footprint(pins + [_tht("", -3, 6)])).detail)
    assert "(non il rame): pad 2, pad senza numero: meccanico invece di non impostato." in mixed
    numbered = str(_row(monkeypatch, tmp_path,
                        _footprint([_tht(1, 0, 0, more=_MECHANICAL), _tht(2, 2.54, 0), _tht(3, 5.08, 0)]),
                        _footprint(pins)).detail)
    assert "(non il rame): pad 1: meccanico invece di non impostato." in numbered


def test_a_label_names_itself_by_its_recipe_not_its_text():
    """@brief Unit (review O3-F4): the blank-number label, its positioned form and a
    «generated→library» join that starts with it name themselves. Negative: a numbered label, its
    positioned form, a join that starts with a number («5→pad senza numero») and a pad whose number
    is literally the label's text do not -- the decision reads the recipe, not the words."""
    blank = check._compared_pad_label("")
    positioned = check._positioned_labels([(blank, (1.0, 2.0), "")], frozenset({""}))[0]
    assert check._label_names_itself(blank) and check._label_names_itself(positioned)
    assert check._label_names_itself(check._join("→", [blank, check._compared_pad_label("4")]))
    numbered = check._positioned_labels([(check._compared_pad_label("7"), (1.0, 2.0), "7")], frozenset({"7"}))[0]
    assert not check._label_names_itself(check._compared_pad_label("7"))
    assert not check._label_names_itself(numbered)
    assert not check._label_names_itself(check._join("→", [check._compared_pad_label("5"), blank]))
    assert not check._label_names_itself(check._compared_pad_label(str(blank)))


def test_blank_lines_name_their_position_and_partner(monkeypatch, tmp_path):
    """@brief Positive (Italian sources): the renumbered blank pad reads «Pad senza numero in (7; 7)
    (nella libreria 5)», the numbered one against a blank partner «Pad 5 (senza numero nella
    libreria)», the by-number single blank «Pad senza numero in (-3; 6)». Negative: a numbered
    pair keeps «Pad 1: …» on the by-number path."""
    cases = {name: str(_row(monkeypatch, tmp_path, generated, reference).detail)
             for name, generated, reference in _blank_cases()}
    assert "Pad senza numero in (7; 7) (nella libreria 5): dimensioni 2 invece di 1.7" in cases[
        "renumbered, blank against numbered"]
    assert "Pad 5 (senza numero nella libreria): dimensioni 1.7 invece di 2" in cases[
        "renumbered, numbered against blank"]
    assert "Pad senza numero in (-3; 6): dimensioni 2.4 invece di 2.5" in cases["by number, single blank"]
    pins = [_tht(1, 0, 0, size=1.6), _tht(2, 2.54, 0), _tht(3, 5.08, 0)]
    detail = str(_row(monkeypatch, tmp_path, _footprint(pins),
                      _footprint([_tht(1, 0, 0), _tht(2, 2.54, 0), _tht(3, 5.08, 0)])).detail)
    assert "Pad 1: dimensioni 1.6 invece di 1.7" in detail and "senza numero" not in detail


# ── N3-3: the spoke angle in every pad frame ───────────────────────────

def _framed(shape_generated, shape_reference, transform, angle=None):
    """compare_footprints of the chiral pins, pad 1 of two shapes, the generated one transformed.

    `transform` is «none», «turn» (a quarter turn) or «mirror» (X negated);
    `angle` an explicit spoke angle on the generated pad 1, or None.
    """
    def place(x, y):
        """A generated position under the transform."""
        return {"none": (x, y), "turn": (-y, x), "mirror": (-x, y)}[transform]

    more = "" if angle is None else f"(thermal_bridge_angle {angle})"
    generated = [_tht(n, *place(x, y), shape=shape_generated if n == "1" else "circle",
                      more=more if n == "1" else "") for n, x, y in _CHIRAL]
    reference = [_tht(n, x, y, shape=shape_reference if n == "1" else "circle") for n, x, y in _CHIRAL]
    return lc.compare_footprints(_footprint(generated), _footprint(reference))


@pytest.mark.parametrize("transform", ["none", "turn", "mirror"])
def test_default_spoke_angles_are_compared_in_every_frame(transform):
    """@brief Positive (review N3-3): a rectangle (KiCad 90) against a circle (KiCad 45), neither
    writing an angle, reads «90 (predefinito) invece di 45 (predefinito)» with no turn, a quarter
    turn or a mirror alike, and the angle is never named uncompared (before: only at 0 degrees).
    Negative: two circles have the same default in every frame: no setting difference."""
    result = _framed("rect", "circle", transform)
    assert (result.rotation_deg != 0) == (transform == "turn")
    assert result.mirrored == (transform == "mirror")
    (pad,) = [pad for pad in result.pads if pad.number == "1"]
    assert pad.settings == (("thermal_bridge_angle", "90", "45"),)
    assert "pad:thermal_bridge_angle" not in result.uncompared
    same = _framed("circle", "circle", transform)
    assert all(pad.settings == () for pad in same.pads) and "pad:thermal_bridge_angle" not in same.uncompared


def test_an_angle_off_the_45_degree_grid_is_compared_mirrored():
    """@brief CONTRACT CHANGED 2026-11-22 (review RN3-F2/F3): a mirror maps the spoke direction
    θ to -θ (measured with kicad-cli), so an explicit 30 under a mirror is compared as -30 in the
    reference's frame, never left uncompared: against KiCad's 45 it reads «-30 invece di 45
    (predefinito)» (the same-copper twin, 30 mirrored against 60, is in
    test_fix_1122_rn3_spokes.py). Before, any off-grid angle under a mirror was named
    uncompared. Positive: without a mirror the same 30
    is compared as written, and an explicit 90 (on the 45-degree grid) keeps its text under the
    mirror too."""
    mirrored = _framed("rect", "circle", "mirror", angle=30)
    assert "pad:thermal_bridge_angle" not in mirrored.uncompared
    (pad,) = [pad for pad in mirrored.pads if pad.number == "1"]
    assert pad.settings == (("thermal_bridge_angle", "-30", "45"),)
    assert isinstance(pad.settings[0][2], lc.DefaultValue)
    plain = _framed("rect", "circle", "none", angle=30)
    (pad,) = [pad for pad in plain.pads if pad.number == "1"]
    assert pad.settings == (("thermal_bridge_angle", "30", "45"),) and plain.uncompared == ()
    grid = _framed("circle", "circle", "mirror", angle=90)
    (pad,) = [pad for pad in grid.pads if pad.number == "1"]
    assert pad.settings == (("thermal_bridge_angle", "90", "45"),)
    assert "pad:thermal_bridge_angle" not in grid.uncompared


# ── N3-4: no spoke angle where no spoke can be ─────────────────────────

def _pad_one(generated, reference):
    """The PadDelta of pad 1 between two one-extra-pad footprints (pad 2 shared)."""
    other = _tht("2", 2.54, 0)
    result = lc.compare_footprints(_footprint([generated, other]), _footprint([reference, other]))
    (pad,) = [pad for pad in result.pads if pad.number == "1"]
    return pad


def test_pads_without_spokes_have_no_default_angle():
    """@brief Positive (p6.py): an NPTH circle against an NPTH oval, and a paste-only circle
    against a paste-only rectangle, differ by shape only -- no «45 (predefinito) invece di 90
    (predefinito)». Negative: the same shapes as plated pads differ by their default angles too
    (a zone can join them with spokes), and an angle written on an NPTH hole is still reported."""
    npth = lambda shape, more="": (f'(pad "1" np_thru_hole {shape} (at 0 0) (size 1.2 1.2) (drill 1.2) '
                                   f'(layers "*.Cu" "*.Mask") {more})')
    paste = lambda shape: f'(pad "1" smd {shape} (at 0 0) (size 0.5 0.5) (layers "F.Paste"))'
    assert _pad_one(npth("circle"), npth("oval")).differences == ("shape",)
    assert _pad_one(paste("circle"), paste("rect")).differences == ("shape",)
    plated = _pad_one(_tht("1", 0, 0), _tht("1", 0, 0, shape="oval"))
    assert plated.settings == (("thermal_bridge_angle", "45", "90"),)
    written = _pad_one(npth("circle", "(thermal_bridge_angle 90)"), npth("circle"))
    assert written.settings == (("thermal_bridge_angle", "90", None),)


# ── N3-5: unmatched mounting lands compared apart on the by-number path ─

def _peg(number, x=-3.0, more=""):
    """One plated mounting peg."""
    return _tht(number, x, 6.0, size=2.5, drill=1.5, more=more)


def test_blank_pegs_against_mp_are_compared_apart(monkeypatch, tmp_path):
    """@brief Positive (p4.py G, G2): the pins keep their numbers, the generated pegs are blank and
    the library's «MP» at the same positions: one count line, «nessun numero invece di MP» for
    both pegs, no «Pad solo nel …» list; the other way round «numero MP invece di nessun numero»
    with «MP» in `pins`. A ``pad_prop_mechanical`` on a library «MP» reaches the fabrication line
    and the remedy (before, it vanished)."""
    mechanical = "(property pad_prop_mechanical)"
    generated, reference = _same_pins([_peg(""), _peg("", 8.0)], [_peg("MP", more=mechanical), _peg("MP", 8.0)])
    row = _row(monkeypatch, tmp_path, generated, reference)
    detail = str(row.detail)
    assert "senza un pad dello stesso numero nell'altro footprint: 2 nel footprint generato, 2" in detail
    assert "2 pad (pad senza numero in (-3; 6), pad senza numero in (8; 6)): nessun numero invece di MP" in detail
    assert "Pad solo nel" not in detail
    assert "meccanico" in detail and "meccanico" in str(row.remedy)
    generated, reference = _same_pins([_peg("MP")], [_peg("")])
    row = _row(monkeypatch, tmp_path, generated, reference)
    assert "Pad MP: numero MP invece di nessun numero" in str(row.detail) and row.pins == ("MP",)
    assert "Pad solo nel" not in str(row.detail)


def test_unmatched_pegs_on_one_side_or_uneven_stay_listed(monkeypatch, tmp_path):
    """@brief Negative: the generated footprint lacks the library's «MP» pegs: only the «Pad solo
    nel footprint della libreria» list, no apart line. Uneven counts (two blank pegs against one
    «MP») say they were not compared and keep both lists -- only as many on both sides pair."""
    generated, reference = _same_pins([], [_peg("MP"), _peg("MP", 8.0)])
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "Pad solo nel footprint della libreria: MP in (-3; 6), MP in (8; 6)" in detail
    assert "confrontate a parte" not in detail and "non confrontate" not in detail
    generated, reference = _same_pins([_peg(""), _peg("", 8.0)], [_peg("MP")])
    detail = str(_row(monkeypatch, tmp_path, generated, reference).detail)
    assert "Sono in numero diverso: non confrontate" in detail
    assert "Pad solo nel footprint generato:" in detail and "Pad solo nel footprint della libreria: MP" in detail
    assert "nessun numero invece di MP" not in detail


def test_unmatched_indices_follow_the_pad_lists():
    """@brief Unit: `only_generated_indices` and `only_reference_indices` name each unmatched pad's
    index in its own record, also for two lands stacked at one position. Negative: matched pads
    are in neither list."""
    generated = lc.read_footprint_text(_footprint([_tht("1", 0, 0), _land("", "F", 2), _land("", "B", 2)]))
    reference = lc.read_footprint_text(_footprint([_tht("1", 0, 0), _land("MP", "F", 2)]))
    result = lc.compare_footprints(generated, reference)
    assert result.only_generated_indices == (1, 2) and result.only_reference_indices == (1,)
    assert 0 not in result.only_generated_indices + result.only_reference_indices
