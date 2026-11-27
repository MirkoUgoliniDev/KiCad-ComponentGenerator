"""@brief Re-review fix E-R1 in the check panel: a row's title lists a bounded number of pad ranges.

@details A generated 1924-ball BGA differing from the library put every
ball («A3», «A4» … never a decimal range) in the row's title. The title now
spells out `component_check_dialog.ROW_RANGES_SHOWN` ranges and says how
many pads the rest stand for; the full list stays in `Check.pins`.
"""

from kicadgen.services import component_check as check
from tests.test_component_check_document import _dialog, _release_dialogs  # noqa: F401


def _row(pins):
    """A «library_compare» WARN row naming `pins`."""
    return check.Check('WARN', 'Confronto con la libreria KiCad', 'Pad diversi.', 'final', 3,
                       'Confronta le differenze con il disegno quotato.', None, 'library_compare',
                       tuple(pins))


def test_a_long_pad_list_is_capped_in_the_row_title(qapp, monkeypatch):
    """@brief Negative: 40 alphanumeric pads (40 ranges) show 16 then «e altri 24». Positive: 10
    pads, or 300 decimal pads that make ONE range, are listed in full."""
    from kicadgen.gui import component_check_dialog as ccd
    balls = [f"A{index}" for index in range(1, 41)]
    dialog = _dialog(qapp, monkeypatch, [_row(balls)])
    (text,) = [item.text for item in dialog.items if item.results and item.results[0].code == 'library_compare']
    assert text.endswith('e altri 24)') and 'A16' in text and 'A40' not in text
    assert ccd.ROW_RANGES_SHOWN == 16
    dialog.close()
    for pins, expected in ((balls[:10], 'A9)'), ([str(n) for n in range(1, 301)], '(pad 1–300)')):
        dialog = _dialog(qapp, monkeypatch, [_row(pins)])
        (text,) = [item.text for item in dialog.items
                   if item.results and item.results[0].code == 'library_compare']
        assert text.endswith(expected) and 'altri' not in text
        dialog.close()


def test_the_count_after_the_cap_counts_pads_not_ranges(qapp, monkeypatch):
    """@brief Positive: past the cap, a decimal range «a–b» counts b - a + 1 pads (17 lone odd pads
    and the range 40–49: 16 shown, the 17th lone pad and the range left = 11). Negative twin: lone
    pads count one each (Z1, Z2 after the cap = 2)."""
    pins = [str(n) for n in range(1, 35, 2)] + [str(n) for n in range(40, 50)]
    dialog = _dialog(qapp, monkeypatch, [_row(pins)])
    text = dialog._capped_ranges(pins)
    assert text.startswith('1, 3, ') and text.endswith('e altri 11') and '40' not in text
    lone = [f"Z{index}" for index in range(1, 19)]
    assert dialog._capped_ranges(lone).endswith('e altri 2')
    dialog.close()
