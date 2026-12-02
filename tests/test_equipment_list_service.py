"""Tests for the /list command's pure helpers.

The sheet read itself is mocked: what is worth testing is the grouping,
matching and message rendering, because those decide what an operator actually
sees when they ask "máy gì ở xưởng AH2?".
"""

import pytest

from bot.services import equipment_list_service as svc


def _rec(name, code, workshop, position="A1", status="Đang hoạt động", row=2):
    return {
        "row": str(row),
        "name": name,
        "code": code,
        "workshop": workshop,
        "position": position,
        "status": status,
    }


RECORDS = [
    _rec("MÁY HÀN 1", "B22400001", "AH2", row=2),
    _rec("MÁY HÀN 2", "B22400002", "AH2", row=3),
    _rec("MÁY CẮT", "B22400003", "AH1", row=4),
    _rec("MÁY KHOAN", "B22400004", "AH3", row=5),
]


# ─────────────────────────────────────────────────────────────────────────────
# Grouping
# ─────────────────────────────────────────────────────────────────────────────
def test_group_by_workshop_splits_and_keeps_counts():
    groups = svc.group_by_workshop(RECORDS)

    assert list(groups) == ["AH1", "AH2", "AH3"]
    assert len(groups["AH2"]) == 2
    assert len(groups["AH1"]) == 1


def test_group_by_workshop_merges_case_and_accent_variants():
    """``ah2`` and ``AH2`` are the same workshop as far as an operator is concerned."""
    records = [
        _rec("M1", "B1", "AH2"),
        _rec("M2", "B2", "ah2"),
    ]

    groups = svc.group_by_workshop(records)

    assert len(groups) == 1
    # The label keeps the spelling from the sheet, not the lower-cased variant.
    assert list(groups) == ["AH2"]
    assert len(groups["AH2"]) == 2


def test_blank_workshop_is_grouped_apart_not_hidden():
    records = [_rec("M1", "B1", ""), _rec("M2", "B2", "AH2")]

    groups = svc.group_by_workshop(records)

    assert svc.UNASSIGNED in groups
    assert len(groups[svc.UNASSIGNED]) == 1


# ─────────────────────────────────────────────────────────────────────────────
# Filtering
# ─────────────────────────────────────────────────────────────────────────────
def test_filter_without_argument_returns_everything():
    assert len(svc.filter_by_workshop(RECORDS, "")) == 4
    assert len(svc.filter_by_workshop(RECORDS, None)) == 4


@pytest.mark.parametrize("query", ["AH2", "ah2", " ah2 ", "AH2 "])
def test_filter_is_case_and_whitespace_insensitive(query):
    found = svc.filter_by_workshop(RECORDS, query)

    assert len(found) == 2
    assert all(r["workshop"] == "AH2" for r in found)


def test_filter_matches_a_prefixed_workshop_cell():
    """The sheet may hold "Xưởng AH2"; a bare "AH2" must still find it."""
    records = [_rec("M1", "B1", "Xưởng AH2")]

    assert len(svc.filter_by_workshop(records, "AH2")) == 1


def test_filter_unknown_workshop_returns_empty():
    assert svc.filter_by_workshop(RECORDS, "ZZ9") == []


def test_workshop_names_are_unique_and_ordered():
    names = svc.workshop_names(RECORDS + [_rec("DUP", "B9", "ah2")])

    assert names == ["AH1", "AH2", "AH3"]


# ─────────────────────────────────────────────────────────────────────────────
# Rendering
# ─────────────────────────────────────────────────────────────────────────────
def test_format_workshop_list_shows_every_machine_field():
    text, page, total_pages = svc.format_workshop_list(
        "AH2", svc.filter_by_workshop(RECORDS, "AH2")
    )

    assert page == 0
    assert total_pages == 1
    assert "AH2" in text
    assert "MÁY HÀN 1" in text
    assert "B22400001" in text
    assert "2 thiết bị" in text


def test_format_workshop_list_paginates_instead_of_truncating():
    many = [_rec(f"M{i}", f"B{i}", "AH2") for i in range(1, 46)]

    text, page, total_pages = svc.format_workshop_list("AH2", many, page=0, per_page=20)

    assert total_pages == 3
    assert page == 0
    assert "M1" in text
    assert "1–20 / 45" in text
    # Page 2's first machine must not leak into page 1.
    assert "\n21. " not in text


def test_format_workshop_list_clamps_an_out_of_range_page():
    """A stale pagination button must not raise or show a blank page."""
    text, page, total_pages = svc.format_workshop_list(
        "AH2", [_rec("M1", "B1", "AH2")], page=99, per_page=20
    )

    assert page == 0
    assert total_pages == 1
    assert "M1" in text


def test_format_workshop_list_escapes_html():
    """A machine name containing < would otherwise break parse_mode=HTML."""
    records = [
        {
            "row": "2",
            "name": "MÁY <b>HÀN</b>",
            "code": "B1",
            "workshop": "AH2",
            "position": "A1",
            "status": "OK",
        }
    ]

    text, _page, _total = svc.format_workshop_list("AH2", records)

    assert "&lt;b&gt;" in text


def test_format_workshop_list_handles_an_empty_workshop():
    text, page, total_pages = svc.format_workshop_list("ZZ9", [])

    assert page == 0
    assert total_pages == 1
    assert "chưa có thiết bị" in text.lower() or "0 thiết bị" in text


def test_format_all_workshops_summarises_counts():
    text = svc.format_all_workshops(RECORDS)

    assert "4" in text          # total machines
    assert "3" in text          # total workshops
    assert "AH2" in text
    assert "2 thiết bị" in text


def test_format_all_workshops_on_an_empty_sheet():
    assert "Chưa có thiết bị nào" in svc.format_all_workshops([])


# ─────────────────────────────────────────────────────────────────────────────
# Row parsing
# ─────────────────────────────────────────────────────────────────────────────
def test_row_to_record_maps_the_expected_columns():
    row = ["MÁY HÀN", "B22401844", "TTC-500T", "AH2", "B6-7", "Đang hoạt động", "note", "qr"]

    record = svc._row_to_record(row, 7)

    assert record == {
        "row": "7",
        "name": "MÁY HÀN",
        "code": "B22401844",
        "workshop": "AH2",
        "position": "B6-7",
        "status": "Đang hoạt động",
    }


def test_row_to_record_fills_blanks_with_a_marker():
    record = svc._row_to_record(["MÁY", "", "", "", "", ""], 2)

    assert record["code"] == svc.EMPTY
    assert record["workshop"] == svc.UNASSIGNED


def test_blank_rows_are_skipped():
    assert svc._is_blank_row(["", "  ", None]) is True
    assert svc._is_blank_row(["", "B1"]) is False
