"""@brief Component-check rows corrected after the offline real run of 2026-11-22 (D1, D2).

@details D1: every footprint with an exposed-pad treatment got the WARN
«Pad senza numero — Pad di rame senza numero esclusi dalla corrispondenza
elettrica», counted on the paste-only windows («F.Paste») KiCadGen writes
itself, which carry no copper. The row now counts only unnumbered COPPER
lands. D2: the library-compare map ended with «(numeri invariati: 1)», a
count that, beside pad numbers, read as «pad 1 unchanged»; the unchanged
numbers are now named, the ones beyond `MAP_PAIRS_SHOWN` counted. D3: a DRC
hole finding on the DECLARED thermal vias of an exposed pad names «Pad
esposto…» (the pad dialog of an SMD land has no drill); the same geometry
without a declared treatment, or a finding that also names another hole,
keeps the general remedy. Offline, no KiCad needed.
"""

from kicadgen.services import component_check
from kicadgen.services.component_check import MAP_PAIRS_SHOWN, _number_map_text, verify_component


def _smd(number, x, layers):
    """One rectangular SMD pad of the file at (x, 0) mm on `layers`."""
    return f'  (pad "{number}" smd rect (at {x} 0) (size 1 1) (layers {layers}))\n'


def _footprint(*pads):
    """A minimal .kicad_mod text with `pads`."""
    return '(footprint "X"\n  (layer "F.Cu")\n' + "".join(pads) + ")\n"


def _blank_pad_rows(tmp_path, monkeypatch, text):
    """The «Pad senza numero» rows of a component check run on `text` written as X.kicad_mod."""
    monkeypatch.setattr(component_check, "find_kicad_cli", lambda: None)
    folder = tmp_path / "X.pretty"
    folder.mkdir(exist_ok=True)
    (folder / "X.kicad_mod").write_text(text, encoding="utf-8")
    rows = [{"pin": "1", "name": "A"}, {"pin": "2", "name": "B"}]
    return [r for r in verify_component(tmp_path, "X", rows) if str(r.title) == "Pad senza numero"]


def test_paste_only_windows_without_a_number_give_no_copper_warning(tmp_path, monkeypatch):
    """@brief Negative (D1): two numbered copper pads plus unnumbered paste-only windows -> no row.

    The windows list no copper layer, so they are not «pad di rame»."""
    text = _footprint(_smd("1", 0, '"F.Cu" "F.Mask"'), _smd("2", 3, '"F.Cu" "F.Mask"'),
                      _smd("", 6, '"F.Paste"'), _smd("", 7.5, '"F.Paste"'))
    assert _blank_pad_rows(tmp_path, monkeypatch, text) == []


def test_an_unnumbered_copper_land_still_gives_the_warning(tmp_path, monkeypatch):
    """@brief Positive (D1): the same file with one unnumbered window ON copper -> the WARN row.

    The pad differs from the negative case only by its copper layer: the
    rule is the layer, not the number or the pad type."""
    text = _footprint(_smd("1", 0, '"F.Cu" "F.Mask"'), _smd("2", 3, '"F.Cu" "F.Mask"'),
                      _smd("", 6, '"F.Cu" "F.Paste"'), _smd("", 7.5, '"F.Paste"'))
    found = _blank_pad_rows(tmp_path, monkeypatch, text)
    assert [r.status for r in found] == ["WARN"]


def test_unchanged_numbers_are_named_not_counted():
    """@brief Positive (D2): a single unchanged number is written as the number itself.

    Negative twin: when no number keeps its own, no parenthesis is written."""
    assert _number_map_text([("1", "2"), ("2", "1"), ("5", "5")]) == "1→2, 2→1 (numeri invariati: 5)"
    assert _number_map_text([("1", "2"), ("2", "1")]) == "1→2, 2→1"
    # A blank kept blank is no number kept (review of D2): never listed as «invariato».
    assert _number_map_text([("1", "2"), ("2", "1"), ("", "")]) == "1→2, 2→1"
    assert _number_map_text([("1", "2"), ("2", "1"), ("", ""), ("5", "5")]) == "1→2, 2→1 (numeri invariati: 5)"


def test_unchanged_numbers_beyond_the_cap_are_counted_after_the_named_ones():
    """@brief Positive (D2): more than `MAP_PAIRS_SHOWN` unchanged numbers -> the first named,
    the rest counted with «e altri N». Negative twin: exactly `MAP_PAIRS_SHOWN` -> all named."""
    many = [("1", "2"), ("2", "1")] + [(str(n), str(n)) for n in range(3, 3 + MAP_PAIRS_SHOWN + 4)]
    text = _number_map_text(many)
    named = ", ".join(str(n) for n in range(3, 3 + MAP_PAIRS_SHOWN))
    assert text == f"1→2, 2→1 (numeri invariati: {named} e altri 4)"
    exact = [("1", "2"), ("2", "1")] + [(str(n), str(n)) for n in range(3, 3 + MAP_PAIRS_SHOWN)]
    assert _number_map_text(exact) == f"1→2, 2→1 (numeri invariati: {named})"


def _board_pad(number, kind, x, size, index, hole=None, layers=None):
    """One pad as `preview_board_pads` gives it, at (x, 0) mm, uuid «u<index>»."""
    from types import SimpleNamespace
    return SimpleNamespace(number=number, pad_type=kind, shape='rect' if kind == 'smd' else 'circle',
                           at=(x, 0.0), rotation=0.0, size=(size, size),
                           layers=layers or (['F.Cu', 'F.Mask'] if kind == 'smd' else ['*.Cu', '*.Mask']),
                           rect_delta=None, roundrect_rratio=None, drill_offset=(0.0, 0.0), hole=hole,
                           index=index, uuid=f'u{index}', board_xy=(100.0 + x, 100.0))


def _drill_report(*uuids):
    """A DRC report with one «drill_out_of_range» error naming `uuids`."""
    return {'violations': [{'type': 'drill_out_of_range', 'severity': 'error', 'description': 'x',
                            'items': [{'uuid': uuid, 'description': 'x', 'pos': {'x': 0, 'y': 0}}
                                      for uuid in uuids]}]}


def _exposed_pad_with_vias():
    """Pin «1», the SMD land «5» and two plated holes «5» on it (indices 2 and 3)."""
    return [_board_pad('1', 'smd', -6.0, 1.0, 0), _board_pad('5', 'smd', 0.0, 4.0, 1),
            _board_pad('5', 'thru_hole', -1.0, 0.4, 2, hole=(0.2, 0.2)),
            _board_pad('5', 'thru_hole', 1.0, 0.4, 3, hole=(0.2, 0.2))]


def test_a_hole_finding_on_declared_thermal_vias_names_the_exposed_pad_dialog():
    """@brief Positive (D3): the treatment of «5» declares vias and the holes sit on its land ->
    the remedy names «Pad esposto…»."""
    rows = component_check.drc_checks(_drill_report('u2', 'u3'), _exposed_pad_with_vias(),
                                      via_numbers=frozenset({'5'}))
    assert [r.code for r in rows] == ['drc_drill_out_of_range']
    assert 'Pad esposto…' in rows[0].remedy and 'via termiche' in rows[0].remedy


def test_the_same_holes_without_a_declared_treatment_keep_the_general_remedy():
    """@brief Negative (D3, review): the SAME geometry with no declared via treatment -- a hybrid
    SMD+THT terminal, an imported library part -- keeps the general remedy: «Pad esposto…»
    edits only a declared treatment, so geometry alone never triggers it."""
    rows = component_check.drc_checks(_drill_report('u2', 'u3'), _exposed_pad_with_vias())
    assert 'Pad esposto' not in rows[0].remedy and 'scheda Footprint' in rows[0].remedy
    other = component_check.drc_checks(_drill_report('u2', 'u3'), _exposed_pad_with_vias(),
                                       via_numbers=frozenset({'7'}))
    assert 'Pad esposto' not in other[0].remedy


def test_a_finding_naming_a_via_and_a_mounting_hole_keeps_the_general_remedy():
    """@brief Negative (D3, review): a `hole_to_hole` between a declared via and an unnumbered
    NPTH mounting hole names the mounting hole too (it may be the one to move): judged on the
    pad instances, not on the row's number labels, it keeps the general remedy."""
    pads = _exposed_pad_with_vias() + [_board_pad('', 'np_thru_hole', 1.3, 0.5, 4, hole=(0.5, 0.5),
                                                  layers=['*.Cu', '*.Mask'])]
    report = {'violations': [{'type': 'hole_to_hole', 'severity': 'error', 'description': 'x',
                              'items': [{'uuid': 'u3', 'description': 'x', 'pos': {'x': 0, 'y': 0}},
                                        {'uuid': 'u4', 'description': 'x', 'pos': {'x': 0, 'y': 0}}]}]}
    rows = component_check.drc_checks(report, pads, via_numbers=frozenset({'5'}))
    assert rows[0].code == 'drc_hole_to_hole' and 'Pad esposto' not in rows[0].remedy


def test_a_declared_number_on_a_hole_off_its_land_keeps_the_general_remedy():
    """@brief Negative (D3): «5» declares vias, but the flagged plated hole «5» stands OFF the land
    (a pin sharing the number): the geometric cross-check fails -> general remedy."""
    pads = [_board_pad('5', 'smd', 0.0, 4.0, 0), _board_pad('5', 'thru_hole', 8.0, 1.6, 1, hole=(0.2, 0.2))]
    rows = component_check.drc_checks(_drill_report('u1'), pads, via_numbers=frozenset({'5'}))
    assert 'Pad esposto' not in rows[0].remedy
