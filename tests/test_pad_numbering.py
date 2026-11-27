"""@brief Pad numbering rules of the footprint editor (`kicadgen.core.pad_numbering`), Qt-free."""
import pytest

from kicadgen.core.pad_numbering import (ARRAY_ALONG_COLUMNS, ARRAY_ALONG_ROWS, ARRAY_SERPENTINE, array_cells,
                                         array_numbering, natural_key, next_free_numbers, pad_renames,
                                         renamed_rows, repeated_numbers, sequence_numbers, split_number,
                                         used_by_others)


def test_natural_order():
    assert sorted(["10", "2", "A10", "A2", "1", ""], key=natural_key) == ["1", "2", "10", "A2", "A10", ""]


def test_split_keeps_the_prefix_and_the_padding():
    assert split_number("A12") == ("A", 12, 0)
    assert split_number(" 7 ") == ("", 7, 0)
    assert split_number("B03") == ("B", 3, 2)
    assert split_number("EP") == ("EP", None, 0)


def test_next_free_numbers_continue_the_series_and_never_reuse():
    assert next_free_numbers(["1", "2", "4"], 2, "2") == ["5", "6"], "the gap 3 is never filled by the program"
    assert next_free_numbers(["A1", "A2", "B7"], 1, "A1") == ["A3"]
    assert next_free_numbers(["B01", "B02"], 1, "B01") == ["B03"], "zero padding kept"
    # A template without digits gives plain numbers; a taken candidate is skipped.
    assert next_free_numbers(["EP", "1", "3"], 2, "EP") == ["4", "5"]
    assert next_free_numbers([], 1) == ["1"]


def test_sequence_and_collisions():
    assert sequence_numbers(9, 3, " A ") == ["A9", "A10", "A11"]
    assert used_by_others(["5", "2", "3"], ["1", "2", "3"]) == ["2", "3"]
    assert used_by_others(["5", "6"], ["1", "2"]) == []
    with pytest.raises(ValueError):
        sequence_numbers(-1, 2)


@pytest.mark.parametrize("scheme, expected", [
    (ARRAY_ALONG_ROWS, [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)]),
    (ARRAY_ALONG_COLUMNS, [(0, 0), (1, 0), (0, 1), (1, 1), (0, 2), (1, 2)]),
    (ARRAY_SERPENTINE, [(0, 0), (1, 0), (1, 1), (0, 1), (0, 2), (1, 2)])])
def test_the_array_cells_follow_the_scheme_from_the_source(scheme, expected):
    assert array_cells(2, 3, scheme) == expected


def test_array_numbering_keeps_the_source_number():
    cells = array_numbering(1, 3, ARRAY_ALONG_ROWS, "4", 7, "")
    assert cells == [(0, 0, "4"), (0, 1, "7"), (0, 2, "8")]
    with pytest.raises(ValueError):
        array_cells(0, 2, ARRAY_ALONG_ROWS)
    with pytest.raises(ValueError):
        array_cells(1, 2, "spiral")


def test_repeated_numbers():
    assert repeated_numbers(["1", "2", "2", "", "", "EP", "EP"]) == ["2", "EP"]
    assert repeated_numbers(["1", "2", ""]) == []


def test_pad_renames_follow_the_same_copper_under_a_new_number():
    before = [("1", "a"), ("2", "b"), ("3", "c")]
    assert pad_renames(before, [("1", "a"), ("7", "b"), ("3", "c")]) == {"2": "7"}
    assert pad_renames(before, [("2", "a"), ("1", "b"), ("3", "c")]) == {"1": "2", "2": "1"}, "a swap"


def test_pad_renames_never_guess():
    before = [("1", "a"), ("2", "b"), ("9", "e1"), ("9", "e2")]
    # The pad moved AND renumbered: its copper changed, nothing is followed.
    assert pad_renames(before, [("1", "a"), ("7", "moved"), ("9", "e1"), ("9", "e2")]) == {}
    # One land of a shared number renumbered: 9 is still carried, nothing is followed.
    assert pad_renames(before, [("1", "a"), ("2", "b"), ("9", "e1"), ("10", "e2")]) == {}
    # Both lands renumbered together: followed.
    assert pad_renames(before, [("1", "a"), ("2", "b"), ("10", "e1"), ("10", "e2")]) == {"9": "10"}
    # A new pad already carries the target number: the target is not only the old pin's.
    assert pad_renames([("1", "a")], [("2", "a"), ("2", "new")]) == {}


def test_renamed_rows_apply_at_once_and_refuse_collisions():
    rows = [{"pin": "1", "name": "A"}, {"pin": 2, "name": "B"}]
    assert renamed_rows(rows, {"1": "2", "2": "1"}) == [{"pin": "2", "name": "A"}, {"pin": "1", "name": "B"}]
    assert rows[0]["pin"] == "1", "the input rows are not modified"
    assert renamed_rows(rows, {"1": "2"}) is None, "two rows on one number"
