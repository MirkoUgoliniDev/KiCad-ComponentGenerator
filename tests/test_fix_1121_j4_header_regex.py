"""@brief Review 2026-11-21 (round 4), finding D5-M3: the STEP opening's comment pattern never crosses «*/».

The lazy ``/\\*.*?\\*/`` of the opening's gaps could stretch across a ``*/``
when what followed failed: 20 comments and no ``HEADER;`` took 0.5 s, 30 about
8 minutes (reachable from `label_step_file` at a rename and from
`vendor_step.read_vendor_header`), and the text between two comments was read
as part of one, so ``/* a */ DATA; ... /* b */`` passed as the gap before
``HEADER;``.
"""
from __future__ import annotations

import time

import pytest

from kicadgen.cad3d import step_identity as si
from kicadgen.cad3d.step_identity import StepLabelError, read_step_header

#: Wall-clock bound, seconds, for a text the old pattern needed minutes for;
#: generous for a slow runner, the fixed pattern takes milliseconds.
BOUND_S = 2.0

HEADER = ("HEADER;\nFILE_DESCRIPTION(('d'),'2;1');\nFILE_NAME('n','2026-11-21T00:00:00',('a'),('o'),'p','s','');\n"
          "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")


def _comments(count: int) -> str:
    """@brief `count` comments, one per line."""
    return "".join(f"/* c{i} */\n" for i in range(count))


@pytest.mark.parametrize("prefix", ["ISO-10303-21;\n", ""])
def test_many_comments_and_no_header_are_refused_fast(prefix):
    """@brief 40 comments then no HEADER: no match, in milliseconds (the old pattern: exponential)."""
    text = prefix + _comments(40) + "XHEADER;\n"
    start = time.perf_counter()
    assert si._OPENING.match(text) is None
    with pytest.raises(StepLabelError):
        read_step_header(text + HEADER[len("HEADER;"):])
    assert time.perf_counter() - start < BOUND_S


def test_many_comments_before_the_header_are_still_read():
    """@brief Positive: 40 comments (and stars inside them) between ISO-10303-21; and HEADER; are a valid gap."""
    text = "ISO-10303-21;\n" + _comments(40) + "/** starred * note **/\n/***/\n" + HEADER
    start = time.perf_counter()
    header = read_step_header(text)
    assert header.author == ("a",) and header.organization == ("o",)
    assert time.perf_counter() - start < BOUND_S


def test_text_between_two_comments_is_not_a_gap():
    """@brief Negative (the reviewer's sandwich): a DATA section between two comments before HEADER is refused."""
    text = "ISO-10303-21;\n/* a */ DATA; #1=FOO(); /* b */\n" + HEADER
    assert si._OPENING.match(text) is None
    with pytest.raises(StepLabelError):
        read_step_header(text)


@pytest.mark.parametrize("comment", ["/* a */", "/** a **/", "/***/", "/**/", "/* a * b */", "/* a / b */"])
def test_the_comment_pattern_ends_at_the_first_close(comment):
    """@brief Every comment form is one token, and two comments never merge into one."""
    import re
    pattern = re.compile(si._COMMENT, re.DOTALL)
    assert pattern.fullmatch(comment)
    assert pattern.match(comment + " x */").group() == comment
