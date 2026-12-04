"""The append response names two different ranges; only one is the new row.

Google's ``values.append`` returns::

    {
      "tableRange": "'Tab'!A1:I123",          # the table BEFORE the append
      "updates": {"updatedRange": "'Tab'!A124:I124"}   # the cells written
    }

Reading ``tableRange`` points one row too high. That off-by-one is what made a
saved machine's label image land on the *previous* machine's row, so the sheet
showed a plain lookup link until the next save pushed the image into place.

These tests pin the real response shape (captured from a live append) so the
regression cannot come back.
"""

import pytest

from app import helpers


# Captured verbatim from a live `worksheet.append_rows` call on a 123-row sheet.
LIVE_RESPONSE = {
    "spreadsheetId": "1UAwJU0QX2cKnGniSVZs8hfcGW8TNcItk54ElRdPGCDI",
    "tableRange": "'Trang tính 1'!A1:I123",
    "updates": {
        "spreadsheetId": "1UAwJU0QX2cKnGniSVZs8hfcGW8TNcItk54ElRdPGCDI",
        "updatedRange": "'Trang tính 1'!A124:I124",
        "updatedRows": 1,
        "updatedColumns": 9,
        "updatedCells": 9,
    },
}


def test_live_response_reports_the_row_that_was_written():
    """The new row is 124, not the 123 that `tableRange` would suggest."""
    assert helpers._appended_row_numbers(LIVE_RESPONSE, 1) == [124]


def test_table_range_alone_is_not_off_by_one():
    """Without an `updates` block, `tableRange` is shifted by the batch size."""
    response = {"tableRange": "'Tab'!A1:I123"}

    assert helpers._appended_row_numbers(response, 1) == [124]


def test_table_range_fallback_handles_a_batch():
    response = {"tableRange": "'Tab'!A1:I123"}

    assert helpers._appended_row_numbers(response, 3) == [124, 125, 126]


def test_updated_range_wins_over_table_range():
    """Both present and disagreeing: the written cells are authoritative."""
    response = {
        "tableRange": "'Tab'!A1:I123",
        "updates": {"updatedRange": "'Tab'!A124:I124"},
    }

    assert helpers._appended_row_numbers(response, 1) == [124]


def test_batch_updated_range_spans_every_new_row():
    response = {
        "tableRange": "'Tab'!A1:I123",
        "updates": {"updatedRange": "'Tab'!A124:I126"},
    }

    assert helpers._appended_row_numbers(response, 3) == [124, 125, 126]


def test_unqualified_ranges_are_accepted():
    """The sheet name is optional in the response."""
    response = {"updates": {"updatedRange": "A124:I124"}}

    assert helpers._appended_row_numbers(response, 1) == [124]


def test_empty_updates_falls_back_to_table_range():
    response = {"tableRange": "'Tab'!A1:I123", "updates": {}}

    assert helpers._appended_row_numbers(response, 1) == [124]


def test_no_ranges_at_all_reports_nothing():
    """Callers must fall back to a lookup rather than guess a row."""
    assert helpers._appended_row_numbers({}, 1) == []
    assert helpers._appended_row_numbers({"updates": {}}, 1) == []


def test_header_row_is_never_targeted():
    """An empty sheet appends at row 2; row 1 is the header."""
    response = {"updates": {"updatedRange": "'Tab'!A2:I2"}}

    assert helpers._appended_row_numbers(response, 1) == [2]

    # A response that would resolve to the header is rejected outright.
    assert helpers._appended_row_numbers({"updates": {"updatedRange": "A1:I1"}}, 1) == []


def test_non_dict_response_is_ignored():
    assert helpers._appended_row_numbers(None, 1) == []
    assert helpers._appended_row_numbers("nonsense", 1) == []


def test_zero_count_is_ignored():
    assert helpers._appended_row_numbers(LIVE_RESPONSE, 0) == []


@pytest.mark.parametrize("count", [1, 2, 5])
def test_updated_range_is_consistent_for_any_batch_size(count):
    last = 123 + count
    response = {"updates": {"updatedRange": f"'Tab'!A{124}:I{last}"}}

    assert helpers._appended_row_numbers(response, count) == list(
        range(124, last + 1)
    )
