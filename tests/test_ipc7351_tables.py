"""@brief IPC-7351 table keys and citations (`core.ipc7351_tables`): no value without its source.

Every number in this file comes from FAKE tables (tests/ipc7351_fakes.py:
FAKE_TABLES -- invented values for testing the formula only, not IPC
values). Each rule has a positive and a negative case that differ for a
structural reason: a value entered with its citation, transcriber and date
is accepted, the same value without them is refused; a transcribed key
answers, an untranscribed one raises; tables whose levels grow from C to A
pass the density check, a table with one triplet reversed fails it.
"""
import json

import pytest

from kicadgen.core import ipc7351_tables as tables_module
from kicadgen.core.ipc7351_tables import (CHIP_AT_BOUNDARY_KEY, CHIP_BOUNDARY_KEY, DOCUMENT, FABRICATION_KEY,
                                          LEAD_FORMS, LEVELS, NAMING_KEY, PITCH_BOUNDARY_KEY, REAL_TABLES,
                                          REQUIRED_KEYS, ROUND_KINDS, TABLES_DIGEST, TERMINAL_ROWS, Citation,
                                          IpcTableNotTranscribed, NamingRule, TableEntry, Tables, TextEntry,
                                          courtyard_key, density_order_violations, fillet_key, round_to_increment,
                                          tables_digest)
from tests.ipc7351_fakes import FAKE_TABLES, fake_tables

#: A complete FAKE citation (not a place in the standard).
FAKE_CITATION = Citation(document="FAKE-NOT-IPC", edition="fake", section="fake", page="0", row="r", column="c",
                         what="FAKE")


# ── citations and transcription record ─────────────────────────────────────

def test_every_real_entry_has_a_citation_with_the_labels_a_transcriber_looks_for():
    assert [entry.key for entry in REAL_TABLES.entries()] == list(REQUIRED_KEYS)
    for entry in REAL_TABLES.entries():
        citation = entry.citation
        assert isinstance(citation, Citation), entry.key
        assert citation.document == DOCUMENT, entry.key
        assert citation.row.strip() and citation.column.strip() and citation.what.strip(), entry.key
        if entry.transcribed:
            # A transcribed value must be findable again and attributed.
            assert citation.is_complete() and entry.transcribed_by and entry.transcribed_on, entry.key


def test_the_key_set_covers_every_row_level_fillet_and_rule():
    assert len(set(REQUIRED_KEYS)) == len(REQUIRED_KEYS)
    for row in TERMINAL_ROWS:
        for level in LEVELS:
            for fillet in ("Jt", "Jh", "Js"):
                assert fillet_key(row, fillet, level) in REQUIRED_KEYS
    for form in LEAD_FORMS:
        for level in LEVELS:
            assert courtyard_key(form, level) in REQUIRED_KEYS
    for key in (PITCH_BOUNDARY_KEY, CHIP_BOUNDARY_KEY, CHIP_AT_BOUNDARY_KEY, FABRICATION_KEY, NAMING_KEY,
                "tolerance.placement_P", "courtyard.grid_mm", "thermal_pad.rule"):
        assert key in REQUIRED_KEYS
    for kind in ROUND_KINDS:
        assert f"round_off.{kind}.increment_mm" in REQUIRED_KEYS and f"round_off.{kind}.direction" in REQUIRED_KEYS


def test_a_value_is_accepted_only_with_a_complete_citation_a_transcriber_and_an_iso_date():
    accepted = TableEntry("k", 0.5, FAKE_CITATION, "someone", "2000-01-01", domain="signed")
    assert accepted.transcribed and accepted.value_mm == 0.5
    incomplete = Citation(row="r", column="c")                      # no edition, section, page
    with pytest.raises(ValueError):
        TableEntry("k", 0.5, incomplete, "someone", "2000-01-01")
    with pytest.raises(ValueError):
        TableEntry("k", 0.5, FAKE_CITATION, "", "2000-01-01")       # nobody transcribed it
    with pytest.raises(ValueError):
        TableEntry("k", 0.5, FAKE_CITATION, "someone", "yesterday")  # no ISO date
    # The same incomplete citation is fine while the value is not entered.
    assert not TableEntry("k", None, incomplete).transcribed


def test_value_domains_are_physical_and_fillet_goals_may_be_negative():
    assert TableEntry("k", -0.05, FAKE_CITATION, "x", "2000-01-01", domain="signed").value_mm == -0.05
    with pytest.raises(ValueError):
        TableEntry("k", -0.05, FAKE_CITATION, "x", "2000-01-01", domain="non_negative")
    with pytest.raises(ValueError):
        TableEntry("k", 0.0, FAKE_CITATION, "x", "2000-01-01", domain="positive")
    with pytest.raises(ValueError):
        TableEntry("k", True, FAKE_CITATION, "x", "2000-01-01", domain="signed")
    with pytest.raises(ValueError):
        TextEntry("k", "sideways", FAKE_CITATION, "x", "2000-01-01", allowed=("up", "down"))
    assert TextEntry("k", "up", FAKE_CITATION, "x", "2000-01-01", allowed=("up", "down")).value == "up"


def test_tables_refuse_a_missing_duplicate_or_mistyped_key():
    entries = list(FAKE_TABLES.entries())
    assert Tables(entries).digest() == FAKE_TABLES.digest()
    with pytest.raises(ValueError):
        Tables(entries[1:])                                          # one key missing
    with pytest.raises(ValueError):
        Tables(entries + [entries[0]])                               # one key twice
    mistyped = [TextEntry(entry.key, None, entry.citation, allowed=("x",)) if entry.key == FABRICATION_KEY
                else entry for entry in entries]
    with pytest.raises(ValueError):
        Tables(mistyped)                                             # a number stored as a word


# ── digest ─────────────────────────────────────────────────────────────────

def test_the_recomputed_digest_equals_the_declared_one():
    assert tables_digest() == TABLES_DIGEST == REAL_TABLES.digest()
    assert len(TABLES_DIGEST) == 64


def test_the_digest_changes_with_a_value_and_with_a_citation():
    changed_value = fake_tables({FABRICATION_KEY: 0.06})            # FAKE
    assert changed_value.digest() != FAKE_TABLES.digest()
    entries = [TableEntry(entry.key, entry.value_mm,
                          Citation(**{**entry.citation.to_dict(), "page": "1"}), entry.transcribed_by,
                          entry.transcribed_on, entry.cross_check, entry.domain)
               if entry.key == FABRICATION_KEY else entry for entry in FAKE_TABLES.entries()]
    assert Tables(entries).digest() != FAKE_TABLES.digest()
    assert fake_tables().digest() == FAKE_TABLES.digest()            # deterministic
    assert FAKE_TABLES.digest() != TABLES_DIGEST


# ── untranscribed values ───────────────────────────────────────────────────

@pytest.mark.parametrize("lookup, key", [
    (lambda: tables_module.fillet_goals("j_lead", "B"), fillet_key("j_lead", "Jt", "B")),
    (tables_module.fabrication_tolerance, FABRICATION_KEY),
    (tables_module.placement_tolerance, "tolerance.placement_P"),
    (lambda: tables_module.round_off("Z"), "round_off.Z.increment_mm"),
    (lambda: tables_module.courtyard_excess("chip", "A"), courtyard_key("chip", "A")),
    (tables_module.naming_rule, NAMING_KEY),
])
def test_an_untranscribed_lookup_raises_with_its_key_and_citation(lookup, key):
    if REAL_TABLES.entry(key).transcribed:
        pytest.skip("value transcribed: the refusal no longer applies to this key")
    with pytest.raises(IpcTableNotTranscribed) as caught:
        lookup()
    assert caught.value.key == key
    assert caught.value.citation is REAL_TABLES.entry(key).citation
    assert key in str(caught.value)


def test_the_same_lookups_answer_on_transcribed_fake_tables():
    goals = FAKE_TABLES.fillet_goals("j_lead", "B")
    assert (goals.jt, goals.jh, goals.js) == tuple(FAKE_TABLES.value(fillet_key("j_lead", f, "B"))
                                                   for f in ("Jt", "Jh", "Js"))
    assert FAKE_TABLES.round_off("G").direction == "down"
    assert isinstance(FAKE_TABLES.naming_rule(), NamingRule)
    untranscribed = fake_tables({fillet_key("j_lead", "Js", "B"): None})
    with pytest.raises(IpcTableNotTranscribed) as caught:
        untranscribed.fillet_goals("j_lead", "B")
    assert caught.value.key == fillet_key("j_lead", "Js", "B")


# ── row choice ─────────────────────────────────────────────────────────────

def test_a_pitch_just_above_the_boundary_and_one_at_it_choose_different_rows():
    boundary = FAKE_TABLES.value(PITCH_BOUNDARY_KEY)
    assert FAKE_TABLES.terminal_row("gull_wing", pitch_mm=boundary + 0.01) == "gull_wing_pitch_above"
    assert FAKE_TABLES.terminal_row("gull_wing", pitch_mm=boundary) == "gull_wing_pitch_at_or_below"
    assert FAKE_TABLES.terminal_row("gull_wing", pitch_mm=boundary - 0.01) == "gull_wing_pitch_at_or_below"
    with pytest.raises(ValueError):
        FAKE_TABLES.terminal_row("gull_wing")                          # no pitch, no row


def test_a_chip_at_the_boundary_takes_the_transcribed_side():
    boundary = FAKE_TABLES.value(CHIP_BOUNDARY_KEY)
    assert FAKE_TABLES.terminal_row("chip", chip_size_mm=boundary + 0.01) == "chip_above"
    assert FAKE_TABLES.terminal_row("chip", chip_size_mm=boundary - 0.01) == "chip_below"
    assert FAKE_TABLES.terminal_row("chip", chip_size_mm=boundary) == "chip_above"        # FAKE word «above»
    below = fake_tables({CHIP_AT_BOUNDARY_KEY: "below"})
    assert below.terminal_row("chip", chip_size_mm=boundary) == "chip_below"
    untranscribed = fake_tables({CHIP_AT_BOUNDARY_KEY: None})
    assert untranscribed.terminal_row("chip", chip_size_mm=boundary + 0.01) == "chip_above"
    with pytest.raises(IpcTableNotTranscribed):
        untranscribed.terminal_row("chip", chip_size_mm=boundary)      # only the boundary case needs the word


def test_flat_no_lead_rows_follow_the_pullback_and_need_it_declared():
    assert FAKE_TABLES.terminal_row("flat_no_lead", has_pullback=True) == "flat_no_lead_pullback"
    assert FAKE_TABLES.terminal_row("flat_no_lead", has_pullback=False) == "flat_no_lead_no_pullback"
    with pytest.raises(ValueError):
        FAKE_TABLES.terminal_row("flat_no_lead")
    assert FAKE_TABLES.terminal_row("j_lead") == "j_lead"


# ── density order A >= B >= C ──────────────────────────────────────────────

def test_the_real_tables_keep_the_density_order_once_transcribed():
    violations, checked = density_order_violations(REAL_TABLES)
    if not checked:
        pytest.skip("no fillet or courtyard triplet transcribed yet: nothing to compare")
    assert violations == ()


def test_the_density_check_passes_ordered_fake_tables_and_fails_a_reversed_triplet():
    violations, checked = density_order_violations(FAKE_TABLES)
    assert violations == () and checked == len(TERMINAL_ROWS) * 3 + len(LEAD_FORMS)
    a_key, c_key = fillet_key("j_lead", "Jh", "A"), fillet_key("j_lead", "Jh", "C")
    reversed_heel = fake_tables({a_key: FAKE_TABLES.value(c_key), c_key: FAKE_TABLES.value(a_key)})
    assert density_order_violations(reversed_heel)[0] == ("fillet.j_lead.Jh",)
    reversed_courtyard = fake_tables({courtyard_key("chip", "B"): 0.9})              # FAKE, above level A
    assert density_order_violations(reversed_courtyard)[0] == ("courtyard.excess.chip",)
    partial = fake_tables({a_key: None})
    assert density_order_violations(partial)[1] == checked - 1                         # skipped, not failed


# ── round-off ──────────────────────────────────────────────────────────────

def test_round_off_follows_its_direction_and_keeps_values_on_the_grid():
    assert round_to_increment(2.41, 0.05, "up") == 2.45
    assert round_to_increment(2.41, 0.05, "down") == 2.40
    assert round_to_increment(2.43, 0.05, "nearest") == 2.45
    assert round_to_increment(2.42, 0.05, "nearest") == 2.40
    # A value already on the grid is not pushed by float noise.
    assert round_to_increment(2.4, 0.05, "up") == 2.4 and round_to_increment(2.4, 0.05, "down") == 2.4
    with pytest.raises(ValueError):
        round_to_increment(2.4, 0.05, "outward")
    with pytest.raises(ValueError):
        round_to_increment(2.4, 0.0, "up")


def test_the_citation_text_marks_every_unfilled_part():
    text = REAL_TABLES.entry(FABRICATION_KEY).citation.text()
    assert text.startswith("IPC-7351 ? §? table ? p. ?")
    assert "?" not in FAKE_CITATION.text().replace("table ?", "")
    json.dumps(FAKE_CITATION.to_dict())
