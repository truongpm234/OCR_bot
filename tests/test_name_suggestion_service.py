"""Tests for the machine-name suggestions offered during manual add.

The feature exists because two machines of the same model are entered back to
back and the second one usually has no plate left. These tests pin the two
things that make it useful rather than annoying: the ranking (the machine type
used most often comes first) and the button layout (Telegram rejects labels over
64 bytes, and a Vietnamese name plus a model gets there quickly).
"""

import pytest

from bot.services import name_suggestion_service as svc


def _row(name, model="", workshop="Xưởng AH2"):
    return {"name": name, "model": model, "workshop": workshop}


# ── collect_name_suggestions ────────────────────────────────────────────────


def test_most_used_name_comes_first():
    records = [
        _row("MÁY HÀN CO2"),
        _row("MÁY TIỆN CNC"),
        _row("MÁY HÀN CO2"),
        _row("MÁY HÀN CO2"),
        _row("MÁY TIỆN CNC"),
    ]
    result = svc.collect_name_suggestions(records)

    assert [s["name"] for s in result] == ["MÁY HÀN CO2", "MÁY TIỆN CNC"]
    assert result[0]["count"] == 3
    assert result[1]["count"] == 2


def test_names_grouped_ignoring_case_and_accents():
    """`Máy hàn` and `MAY HAN` are one machine type, not two buttons."""
    records = [_row("Máy hàn"), _row("MAY HAN"), _row("máy hàn")]
    result = svc.collect_name_suggestions(records)

    assert len(result) == 1
    assert result[0]["count"] == 3
    # The label keeps the spelling found in the sheet so the operator
    # recognises it.
    assert result[0]["name"] == "Máy hàn"


def test_model_is_the_most_common_one_for_that_name():
    records = [
        _row("MÁY HÀN CO2", "TTC-500T"),
        _row("MÁY HÀN CO2", "TTC-500T"),
        _row("MÁY HÀN CO2", "MZ-1000"),
    ]
    result = svc.collect_name_suggestions(records)

    assert result[0]["model"] == "TTC-500T"


def test_blank_and_dash_names_are_skipped():
    """The list service renders an empty cell as "—"; that is not a name."""
    records = [_row(""), _row("—"), _row("   "), _row("MÁY NÉN KHÍ")]
    result = svc.collect_name_suggestions(records)

    assert [s["name"] for s in result] == ["MÁY NÉN KHÍ"]


def test_limit_is_respected():
    records = [_row(f"MÁY SỐ {i}") for i in range(30)]
    result = svc.collect_name_suggestions(records, limit=5)

    assert len(result) == 5


def test_empty_input_returns_empty_list():
    assert svc.collect_name_suggestions([]) == []
    assert svc.collect_name_suggestions(None) == []


def test_ties_break_alphabetically_for_stable_output():
    records = [_row("MÁY B"), _row("MÁY A")]
    result = svc.collect_name_suggestions(records)

    assert [s["name"] for s in result] == ["MÁY A", "MÁY B"]


# ── suggestion_label ────────────────────────────────────────────────────────


def test_label_includes_model():
    label = svc.suggestion_label({"name": "MÁY HÀN CO2", "model": "TTC-500T"})
    assert label == "MÁY HÀN CO2 (TTC-500T)"


def test_label_without_model_is_just_the_name():
    assert svc.suggestion_label({"name": "MÁY HÀN CO2", "model": ""}) == "MÁY HÀN CO2"


def test_long_vietnamese_label_stays_within_telegram_limit():
    """Telegram counts bytes, and Vietnamese characters are 2-3 bytes each."""
    label = svc.suggestion_label(
        {
            "name": "MÁY HÀN CO2 TÂN THÀNH CÔNG NGHIỆP CỠ LỚN ĐẶC BIỆT",
            "model": "TTC-500T-SIEU-DAI",
        }
    )
    assert len(label.encode("utf-8")) <= svc.MAX_BUTTON_LABEL


def test_label_drops_model_when_model_alone_eats_the_budget():
    label = svc.suggestion_label(
        {"name": "MÁY HÀN", "model": "X" * 80}
    )
    assert len(label.encode("utf-8")) <= svc.MAX_BUTTON_LABEL
    assert label.startswith("MÁY HÀN")


# ── build_name_keyboard ─────────────────────────────────────────────────────


def test_keyboard_has_one_button_per_suggestion_plus_escape_hatch():
    suggestions = [
        {"name": "MÁY HÀN CO2", "model": "TTC-500T", "count": 3},
        {"name": "MÁY TIỆN CNC", "model": "", "count": 1},
    ]
    rows = svc.build_name_keyboard(suggestions)

    assert len(rows) == 3
    assert rows[0][0][1] == "name:0"
    assert rows[1][0][1] == "name:1"
    assert rows[2][0][1] == "name:new"


def test_callback_data_carries_only_an_index():
    """A Vietnamese name plus model exceeds Telegram's 64-byte callback cap."""
    suggestions = [{"name": "MÁY HÀN CO2 TÂN THÀNH", "model": "TTC-500T", "count": 1}]
    rows = svc.build_name_keyboard(suggestions)

    for row in rows:
        for _label, data in row:
            assert len(data.encode("utf-8")) <= 64
            assert data.startswith("name:")


def test_every_button_label_fits_telegram_limit():
    suggestions = [
        {"name": "MÁY " + "X" * 60, "model": "MODEL-" + "Y" * 40, "count": 1}
    ]
    rows = svc.build_name_keyboard(suggestions)

    for row in rows:
        for label, _data in row:
            assert len(label.encode("utf-8")) <= svc.MAX_BUTTON_LABEL


# ── parse_name_target / resolve_suggestion ──────────────────────────────────


@pytest.mark.parametrize(
    "data,expected",
    [
        ("name:0", ("pick", 0)),
        ("name:7", ("pick", 7)),
        ("name:new", ("new", -1)),
        ("name:-1", ("invalid", -1)),
        ("name:abc", ("invalid", -1)),
        ("pick:0", ("invalid", -1)),
        ("", ("invalid", -1)),
    ],
)
def test_parse_name_target(data, expected):
    assert svc.parse_name_target(data) == expected


def test_resolve_suggestion_returns_the_right_entry():
    suggestions = [{"name": "A"}, {"name": "B"}]
    assert svc.resolve_suggestion(suggestions, 1)["name"] == "B"


def test_resolve_suggestion_handles_stale_index():
    """A button from an older message must not crash the handler."""
    assert svc.resolve_suggestion([{"name": "A"}], 5) is None
    assert svc.resolve_suggestion([], 0) is None
    assert svc.resolve_suggestion(None, 0) is None
