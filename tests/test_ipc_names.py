"""@brief IPC-7351 land-pattern names (`core.ipc_names`) from a transcribed rule only.

The rule used here is FAKE_NAMING_RULE (tests/ipc7351_fakes.py): an
invented template, scales and level codes for testing the code only, not
the IPC naming rule. Positive and negative cases differ structurally: a
transcribed rule with every field it uses gives a name; an untranscribed
rule, a missing field, an unknown level or an exposed pad the rule cannot
write give None, never a guessed name.
"""
import pytest

from kicadgen.core.ipc7351_tables import NAMING_KEY, NamingRule
from kicadgen.core.ipc_names import ipc7351_name
from tests.ipc7351_fakes import FAKE_TABLES, fake_tables

#: Invented package values, mm.
ARGS = dict(family_code="FAM", pitch=1.27, span=6.0, height_max=1.75, pin_count=8, level="B")


def test_the_fake_rule_writes_every_field_and_the_untranscribed_rule_writes_nothing():
    assert ipc7351_name(**ARGS, tables=FAKE_TABLES) == "FAKE_FAM_127_600_175_8-FB"
    assert ipc7351_name(**ARGS) is None                                # repository rule: not transcribed
    assert ipc7351_name(**ARGS, tables=fake_tables({NAMING_KEY: None})) is None


@pytest.mark.parametrize("change", [{"pitch": None}, {"span": 0.0}, {"height_max": float("nan")},
                                    {"pin_count": 0}, {"pin_count": True}, {"family_code": ""},
                                    {"level": "D"}, {"pitch": "1.27"}])
def test_a_missing_or_invalid_field_gives_no_name(change):
    assert ipc7351_name(**{**ARGS, **change}, tables=FAKE_TABLES) is None


def test_a_field_the_rule_does_not_use_is_not_required():
    rule = NamingRule(template="FAKE_{family}_{pins}{level}", level_codes=(("B", "-FB"),))
    tables = fake_tables({NAMING_KEY: rule})
    assert ipc7351_name(**{**ARGS, "height_max": None, "pitch": None}, tables=tables) == "FAKE_FAM_8-FB"
    assert ipc7351_name(**{**ARGS, "level": "A"}, tables=tables) is None   # no code for A in this rule


def test_an_exposed_pad_is_named_only_when_the_rule_says_how():
    assert ipc7351_name(**ARGS, ep=(3.1, 2.4), tables=FAKE_TABLES) == "FAKE_FAM_127_600_175_8_EP310x240-FB"
    no_ep_rule = NamingRule(template="FAKE_{family}_{pins}{level}", level_codes=(("B", "-FB"),))
    assert ipc7351_name(**ARGS, ep=(3.1, 2.4), tables=fake_tables({NAMING_KEY: no_ep_rule})) is None
    assert ipc7351_name(**ARGS, ep=(3.1, None), tables=FAKE_TABLES) is None


@pytest.mark.parametrize("bad", [
    dict(template="FAKE_{colour}"),                                      # unknown field
    dict(template="FAKE_{pitch}"),                                       # length without its scale
    dict(template="FAKE_{level}"),                                       # level without codes
    dict(template="FAKE_{family:03d}"),                                  # spec a text cannot take
    dict(template="FAKE_{pins", scales=()),                              # malformed
    dict(template="FAKE_{pins}", rounding="outward"),
    dict(template="FAKE_{pins}", scales=(("pins", 100),)),               # pins is a count, not a length
])
def test_a_malformed_rule_is_refused_when_transcribed(bad):
    with pytest.raises(ValueError):
        NamingRule(**bad)
    assert NamingRule(template="FAKE_{pins}").template == "FAKE_{pins}"
