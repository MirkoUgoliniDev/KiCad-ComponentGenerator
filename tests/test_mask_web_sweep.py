"""@brief The solder mask web searches and the bridge check against brute-force references.

Review 2026-11-19 (local overrides):

- `narrowest_mask_web` and `mask_webs` pruned candidate pairs against the
  best web found, but a box distance bounds only a POSITIVE web: once two
  openings merged (negative web) every other pair whose boxes overlap was
  skipped, deeper merges included. The positive population has merged
  openings of different depth; the negative control has only separate
  openings, where the old pruning was already right -- the two populations
  differ for that structural reason, and the old pruning, kept here, fails
  on the first and never on the second.
- `check_mask_opening` compared every numbered pair as soon as one pad had
  a positive margin (O(n^2) on the GUI thread). It now sweeps; its findings
  must be IDENTICAL to the all-pairs loop, kept here as the reference, and
  the number of pairs it looks at is counted, never timed.
"""
from __future__ import annotations

import random

import pytest

from kicadgen.core.footprint import Footprint, LocalOverrides, Pad
from kicadgen.services import footprint_checks as fc

FRONT = ["F.Cu", "F.Paste", "F.Mask"]
BACK = ["B.Cu", "B.Paste", "B.Mask"]
SHAPES = ("rect", "circle", "roundrect", "oval")


def _pad(number, x, y, size, margin=None, shape="rect", rotation=0.0, layers=FRONT) -> Pad:
    """An SMD pad with an optional own mask margin."""
    overrides = None if margin is None else LocalOverrides(solder_mask_margin_mm=margin)
    return Pad(number, "smd", shape, (x, y), size, layers, rotation=rotation, overrides=overrides,
               roundrect_rratio=0.25 if shape == "roundrect" else None)


def _footprint(pads, margin=None) -> Footprint:
    """A footprint of these pads with an optional footprint-level mask margin."""
    overrides = None if margin is None else LocalOverrides(solder_mask_margin_mm=margin)
    footprint = Footprint(name="WEB", attr="smd", overrides=overrides)
    for pad in pads:
        footprint.add_pad(pad)
    return footprint


def _random_footprint(rng: random.Random, merged: bool) -> Footprint:
    """A random footprint: crowded pads with large margins (merged) or pads on a wide grid (all separate).

    Merged: pads scattered over 5 x 2 mm with margins up to 0.6 mm, so
    several openings merge, by different depths. Separate: one pad per cell
    of a 3 mm grid, pads at most 1.2 mm and margins at most 0.3 mm, so no two
    openings can reach each other whatever the rotation.
    """
    count = rng.randint(3, 10)
    cells = rng.sample(range(16), count)
    pads = []
    for index in range(count):
        if merged:
            x, y = rng.uniform(0.0, 5.0), rng.uniform(0.0, 2.0)
            margin = rng.choice([None, None, rng.uniform(-0.1, 0.6)])
        else:
            x, y = 3.0 * (cells[index] % 4), 3.0 * (cells[index] // 4)
            margin = rng.choice([None, None, rng.uniform(-0.1, 0.3)])
        number = pads[-1].number if pads and rng.random() < 0.1 else str(index + 1)
        pads.append(_pad(number, x, y, (rng.uniform(0.4, 1.2), rng.uniform(0.4, 1.2)), margin,
                         shape=rng.choice(SHAPES), rotation=rng.choice([0.0, 90.0, 30.0]),
                         layers=BACK if rng.random() < 0.15 else FRONT))
    return _footprint(pads, rng.uniform(0.0, 0.3) if merged else rng.uniform(0.0, 0.2))


def _pair_webs(footprint: Footprint) -> dict:
    """{(i, j): web} of every pair the web rules pair (common mask face, different pins), i < j."""
    openings = [fc.mask_opening(pad, footprint.overrides) for pad in footprint.pads]
    webs = {}
    for i in range(len(openings)):
        for j in range(i + 1, len(openings)):
            a, b = footprint.pads[i], footprint.pads[j]
            if (openings[i] is None or openings[j] is None or not fc.pad_mask_sides(a) & fc.pad_mask_sides(b)
                    or fc._same_pin(a, b)):
                continue
            webs[(i, j)] = fc.copper_separation(openings[i], openings[j])
    return webs


def _narrowest_with_the_old_pruning(footprint: Footprint):
    """`narrowest_mask_web` as it was before the fix: pruned against a best web that may be negative."""
    openings = [fc.mask_opening(pad, footprint.overrides) for pad in footprint.pads]
    present = [index for index, opening in enumerate(openings) if opening is not None]
    if len(present) < 2:
        return None
    sides = {index: fc.pad_mask_sides(footprint.pads[index]) for index in present}
    boxes = {index: fc._shape_box(openings[index]) for index in present}
    spread_x = max(box[2] for box in boxes.values()) - min(box[0] for box in boxes.values())
    spread_y = max(box[3] for box in boxes.values()) - min(box[1] for box in boxes.values())
    lo, hi = (0, 2) if spread_x >= spread_y else (1, 3)
    order = sorted(present, key=lambda index: boxes[index][lo])
    best = None
    for position, first in enumerate(order):
        for second in order[position + 1:]:
            if best is not None and boxes[second][lo] - boxes[first][hi] > best[0]:
                break
            if not sides[first] & sides[second] or fc._same_pin(footprint.pads[first], footprint.pads[second]):
                continue
            if best is not None and fc._box_gap(boxes[first], boxes[second]) > best[0]:
                continue
            web = fc.copper_separation(openings[first], openings[second])
            if best is None or web < best[0]:
                best = (web, min(first, second), max(first, second))
    return best


def _assert_matches_the_brute_force(footprint: Footprint) -> None:
    """Both web searches give what testing every pair gives."""
    webs = _pair_webs(footprint)
    narrowest = fc.narrowest_mask_web(footprint)
    listed = fc.mask_webs(footprint)
    if not webs:
        assert narrowest is None and listed == []
        return
    smallest = min(webs.values())
    assert narrowest[0] == pytest.approx(smallest, abs=1e-9)
    assert webs[(narrowest[1], narrowest[2])] == pytest.approx(narrowest[0], abs=1e-9)
    assert listed[0][0] == pytest.approx(smallest, abs=1e-9)
    # Every listed web is its pair's true web, and every pad's nearest web
    # is among the entries that name it (ties may name another pair).
    for web, i, j in listed:
        assert webs[(i, j)] == pytest.approx(web, abs=1e-9)
    pads = {index for pair in webs for index in pair}
    for pad in pads:
        own = min(web for pair, web in webs.items() if pad in pair)
        named = [web for web, i, j in listed if pad in (i, j)]
        assert named and min(named) == pytest.approx(own, abs=1e-9)


def test_the_narrowest_web_is_the_deeper_of_two_merges():
    """@brief Review repro: pads 2-3 merge deeper (-0.15) than pads 1-2 (-0.10); both searches name 2-3."""
    footprint = _footprint([_pad("1", 0.0, 0.0, (1.0, 1.0)), _pad("2", 1.2, 0.0, (1.0, 1.0)),
                            _pad("3", 2.7, 0.0, (1.0, 1.0), margin=0.5)], margin=0.15)
    web, first, second = fc.narrowest_mask_web(footprint)
    assert (first, second) == (1, 2) and web == pytest.approx(-0.15)
    listed = fc.mask_webs(footprint)
    assert [(i, j) for _web, i, j in listed] == [(1, 2), (0, 1)]
    assert [web for web, _i, _j in listed] == pytest.approx([-0.15, -0.10])
    # The defect it pins: the old pruning stopped at the shallower merge.
    assert _narrowest_with_the_old_pruning(footprint)[0] == pytest.approx(-0.10)


def test_the_web_searches_match_the_brute_force_on_merged_openings_of_different_depth():
    """@brief Positive population: openings merge by different depths; both searches equal every-pair testing."""
    rng = random.Random(20261119)
    deep_merges = old_misses = 0
    for _ in range(300):
        footprint = _random_footprint(rng, merged=True)
        _assert_matches_the_brute_force(footprint)
        webs = _pair_webs(footprint)
        negative = {round(web, 9) for web in webs.values() if web < 0}
        deep_merges += len(negative) >= 2
        old = _narrowest_with_the_old_pruning(footprint)
        old_misses += bool(webs) and old[0] > min(webs.values()) + 1e-9
    # The population really holds the case the fix is about, and the old
    # pruning really missed it there.
    assert deep_merges > 50 and old_misses > 0


def test_the_web_searches_match_the_brute_force_on_separate_openings():
    """@brief Negative control: no opening merges, every web is positive, and the old pruning was already right."""
    rng = random.Random(1119)
    for _ in range(200):
        footprint = _random_footprint(rng, merged=False)
        _assert_matches_the_brute_force(footprint)
        webs = _pair_webs(footprint)
        assert all(web > 0 for web in webs.values())
        old = _narrowest_with_the_old_pruning(footprint)
        assert (old is None) == (not webs)
        if webs:
            assert old[0] == pytest.approx(min(webs.values()), abs=1e-9)


# ── check_mask_opening: the sweep against the all-pairs loop ───────────────

def _check_mask_opening_all_pairs(footprint: Footprint) -> list:
    """`check_mask_opening` as it was before the sweep: every numbered pair compared."""
    findings = []
    vanished = [index for index, pad in enumerate(footprint.pads)
                if fc.pad_mask_sides(pad) and fc.mask_opening(pad, footprint.overrides) is None]
    if vanished:
        findings.append(fc._finding('mask_opening', 'warning', fc.tx(
            'Solder mask: con il margine impostato l’apertura si annulla sui pad {numbers}, che restano '
            'coperti dalla maschera.', numbers=fc._pad_numbers(footprint, vanished)), pads=vanished))
    if not any(fc.solder_mask_margin(pad, footprint.overrides) > fc._EPS for pad in footprint.pads):
        return findings
    openings = [fc.mask_opening(pad, footprint.overrides) for pad in footprint.pads]
    sides = [fc.pad_mask_sides(pad) for pad in footprint.pads]
    boxes = [None if opening is None else fc._shape_box(opening) for opening in openings]
    numbered = [index for index, pad in enumerate(footprint.pads)
                if openings[index] is not None and str(pad.number).strip()]
    for position, i in enumerate(numbered):
        for j in numbered[position + 1:]:
            a, b = footprint.pads[i], footprint.pads[j]
            if str(a.number) == str(b.number) or not sides[i] & sides[j]:
                continue
            if fc._box_gap(boxes[i], boxes[j]) > fc._EPS:
                continue
            if fc.copper_separation(openings[i], openings[j]) > fc._EPS:
                continue
            if fc.copper_separation(fc.pad_copper(a), fc.pad_copper(b)) <= fc._EPS:
                continue
            findings.append(fc._finding('mask_bridge', 'warning', fc.tx(
                'Pad {a} e pad {b}: le aperture del solder mask si toccano o si uniscono, tra i due non '
                'resta maschera.', a=a.number, b=b.number), pads=(i, j)))
    return findings


@pytest.mark.parametrize("merged", [True, False], ids=["bridges", "no bridge"])
def test_the_swept_bridge_check_gives_exactly_the_all_pairs_findings(merged):
    """@brief Same findings, same order, on crowded footprints (bridges) and on wide ones (none)."""
    rng = random.Random(4 if merged else 5)
    bridged = 0
    for _ in range(300):
        footprint = _random_footprint(rng, merged)
        if rng.random() < 0.2:
            # Unnumbered pads are never paired: some footprints hold one.
            footprint.pads[0].number = ""
        expected = _check_mask_opening_all_pairs(footprint)
        assert fc.check_mask_opening(footprint) == expected
        bridged += any(finding.code == "mask_bridge" for finding in expected)
    # Structural difference of the two populations: crowded pads bridge,
    # pads on a wide grid never do.
    assert (bridged > 50) if merged else bridged == 0


def _grid(side: int) -> Footprint:
    """A side x side grid of 0.6 mm round pads at 1 mm, every one with a 0.05 mm mask margin: no bridge."""
    return _footprint([_pad(str(row * side + col + 1), float(col), float(row), (0.6, 0.6), shape="circle")
                       for row in range(side) for col in range(side)], margin=0.05)


def _counted_box_gaps(monkeypatch, check, footprint) -> int:
    """How many pairs `check` measures the box distance of (`footprint_checks._box_gap` calls)."""
    calls = []
    original = fc._box_gap

    def counting(first, second):
        """Count one pair, then measure it as before."""
        calls.append(None)
        return original(first, second)

    monkeypatch.setattr(fc, "_box_gap", counting)
    try:
        check(footprint)
    finally:
        monkeypatch.setattr(fc, "_box_gap", original)
    return len(calls)


def test_the_bridge_check_looks_at_one_column_of_a_grid_not_at_every_pair(monkeypatch):
    """@brief Counted, not timed: the sweep looks at the pads of one column, the old loop at every pair."""
    side = 24
    footprint = _grid(side)
    count = side * side
    swept = _counted_box_gaps(monkeypatch, fc.check_mask_opening, footprint)
    every = _counted_box_gaps(monkeypatch, _check_mask_opening_all_pairs, footprint)
    # The reference does compare every pair: the counter counts what the
    # quadratic loop did.
    assert every == count * (count - 1) // 2
    # The sweep: each pad against the later pads of its own column only.
    assert swept <= count * (side - 1) // 2
    assert fc.check_mask_opening(footprint) == []
