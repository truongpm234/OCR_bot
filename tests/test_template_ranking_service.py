"""Tests for ranking the machine types already in the sheet.

The ranking feeds the template tab, which the operator fills in by hand. These
tests pin the two decisions that make the output usable:

* **Grouping by (name, model), not by name.** ``Nguồn hàn`` appears with
  several models; collapsing them would lose the model, which is the part that
  makes a template worth picking.
* **Stable ordering.** Most-used first, ties broken alphabetically, so two runs
  over the same sheet produce the same list.
"""

import pytest

from bot.services import template_ranking_service as svc


def _row(name, model="", workshop="AH2"):
    return {"name": name, "model": model, "workshop": workshop}


# ── Grouping ────────────────────────────────────────────────────────────────
def test_counts_each_name_and_model_pair():
    records = [
        _row("MÁY HÀN CO2", "TTC-500T"),
        _row("MÁY HÀN CO2", "TTC-500T"),
        _row("MÁY HÀN CO2", "MZ-1000"),
    ]

    result = svc.rank_templates(records)

    assert len(result) == 2
    assert result[0] == {"name": "MÁY HÀN CO2", "model": "TTC-500T", "count": 2}
    assert result[1] == {"name": "MÁY HÀN CO2", "model": "MZ-1000", "count": 1}


def test_the_same_name_with_different_models_stays_separate():
    """`Nguồn hàn` is several machine types, not one."""
    records = [
        _row("Nguồn hàn", "ASAW1250ACDC"),
        _row("Nguồn hàn", "ASAW1250ACDC"),
        _row("Nguồn hàn", "1500TA3"),
    ]

    result = svc.rank_templates(records)

    assert [r["model"] for r in result] == ["ASAW1250ACDC", "1500TA3"]


def test_by_name_collapses_the_models_and_reports_the_commonest():
    records = [
        _row("Nguồn hàn", "ASAW1250ACDC"),
        _row("Nguồn hàn", "ASAW1250ACDC"),
        _row("Nguồn hàn", "1500TA3"),
    ]

    result = svc.rank_templates(records, by_name=True)

    assert len(result) == 1
    assert result[0]["count"] == 3
    assert result[0]["model"] == "ASAW1250ACDC"


def test_grouping_ignores_case_and_accents():
    records = [_row("Máy hàn", "M1"), _row("MAY HAN", "M1"), _row("máy hàn", "M1")]

    result = svc.rank_templates(records)

    assert len(result) == 1
    assert result[0]["count"] == 3
    # The label keeps the spelling found in the sheet.
    assert result[0]["name"] == "Máy hàn"


# ── Rows that must be skipped ───────────────────────────────────────────────
def test_blank_names_are_skipped():
    records = [_row(""), _row("   "), _row("Máy A", "M1")]

    assert [r["name"] for r in svc.rank_templates(records)] == ["Máy A"]


def test_the_list_services_empty_marker_is_not_a_name():
    """`—` is how the list renders a blank cell, not a machine type."""
    records = [_row("—"), _row("Máy A", "M1")]

    assert [r["name"] for r in svc.rank_templates(records)] == ["Máy A"]


def test_the_empty_marker_is_not_a_model():
    records = [_row("Máy A", "—")]

    result = svc.rank_templates(records)

    assert result[0]["model"] == ""


def test_a_row_without_a_model_still_counts():
    records = [_row("Máy A", ""), _row("Máy A", "")]

    result = svc.rank_templates(records)

    assert result[0]["count"] == 2
    assert result[0]["model"] == ""


# ── Ordering and the cap ────────────────────────────────────────────────────
def test_most_used_comes_first():
    records = [_row("Máy B", "M2")] * 2 + [_row("Máy A", "M1")] * 5

    assert [r["name"] for r in svc.rank_templates(records)] == ["Máy A", "Máy B"]


def test_ties_break_alphabetically():
    """Two runs over the same sheet must produce the same list."""
    records = [_row("Máy C", "M3"), _row("Máy A", "M1"), _row("Máy B", "M2")]

    assert [r["name"] for r in svc.rank_templates(records)] == ["Máy A", "Máy B", "Máy C"]


def test_the_limit_is_respected():
    records = [_row(f"Máy {i}", f"M{i}") for i in range(25)]

    assert len(svc.rank_templates(records, limit=10)) == 10


def test_an_empty_sheet_yields_nothing():
    assert svc.rank_templates([]) == []
    assert svc.rank_templates(None) == []


# ── rows_to_records: the sheet's raw values → rankable records ──────────────
def test_rows_to_records_reads_the_name_and_model_columns():
    values = [
        ["TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG"],
        ["Máy hàn A", "B001", "M1", "AH2"],
    ]

    assert svc.rows_to_records(values) == [{"name": "Máy hàn A", "model": "M1"}]


def test_rows_to_records_skips_the_header_and_blank_rows():
    values = [
        ["TÊN MMTB", "Mã MMTB", "MODEL"],
        ["Máy A", "B001", "M1"],
        ["", "", ""],
        ["Máy B", "B002", "M2"],
    ]

    assert [r["name"] for r in svc.rows_to_records(values)] == ["Máy A", "Máy B"]


def test_rows_to_records_skips_rows_without_a_name():
    values = [["TÊN MMTB", "Mã MMTB", "MODEL"], ["", "B001", "M1"]]

    assert svc.rows_to_records(values) == []


def test_rows_to_records_tolerates_a_ragged_row():
    """`get_all_values` does not pad short rows."""
    values = [["TÊN MMTB", "Mã MMTB", "MODEL"], ["Máy A"]]

    assert svc.rows_to_records(values) == [{"name": "Máy A", "model": ""}]


def test_rows_to_records_handles_no_values():
    assert svc.rows_to_records(None) == []
    assert svc.rows_to_records([]) == []


def test_rows_to_records_feeds_the_ranking():
    values = [
        ["TÊN MMTB", "Mã MMTB", "MODEL"],
        ["Máy A", "B001", "M1"],
        ["Máy A", "B002", "M1"],
        ["Máy A", "B003", "M2"],
    ]

    ranked = svc.rank_templates(svc.rows_to_records(values))

    assert ranked[0] == {"name": "Máy A", "model": "M1", "count": 2}


# ── format_table ────────────────────────────────────────────────────────────
def test_the_table_has_a_header_and_one_line_per_row():
    ranked = [
        {"name": "Máy A", "model": "M1", "count": 5},
        {"name": "Máy B", "model": "M2", "count": 2},
    ]

    lines = svc.format_table(ranked).splitlines()

    assert "TÊN MÁY" in lines[0]
    assert "MODEL" in lines[0]
    assert len(lines) == 4  # header, separator, two rows
    assert "Máy A" in lines[2]
    assert "5" in lines[2]


def test_an_empty_ranking_says_so():
    assert svc.format_table([]) == "(không có dữ liệu)"
