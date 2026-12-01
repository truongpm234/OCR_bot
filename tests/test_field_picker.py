"""Tests for the field-picker menu helpers.

The menu exists so an operator can jump straight to the one value OCR read
wrong, instead of pressing "skip" through every preceding field. These tests
lock the layout and the callback parsing (both are cheap to break when the
field list changes).
"""

import pytest

from bot.ui import field_picker as fp


FIELDS = [
    ("🏷️ Tên thiết bị", "machine_name"),
    ("🔢 Mã MMTB", "Mã MMTB"),
    ("📦 Model", "Model"),
    ("🏭 Xưởng", "Xưởng"),
    ("📍 Vị trí", "Vị trí"),
    ("⚡ Trạng thái", "status"),
]


def resolve_factory(kv):
    return lambda key: kv.get(key, "")


# ─────────────────────────────────────────────────────────────────────────────
# Callback parsing
# ─────────────────────────────────────────────────────────────────────────────


def test_parse_field_index():
    assert fp.parse_pick_target("pick:0") == ("field", 0)
    assert fp.parse_pick_target("pick:5") == ("field", 5)


@pytest.mark.parametrize(
    "data,kind",
    [
        ("pick:menu", "menu"),
        ("pick:done", "done"),
        ("pick:restart", "restart"),
    ],
)
def test_parse_pseudo_targets(data, kind):
    assert fp.parse_pick_target(data) == (kind, -1)


@pytest.mark.parametrize(
    "data", ["", "pick:", "pick:abc", "pick:-1", "pick:1.5", "edit:skip", "status:active"]
)
def test_parse_rejects_nonsense_without_raising(data):
    """A stale/tampered button must never crash the handler."""
    assert fp.parse_pick_target(data) == ("invalid", -1)


def test_parse_rejects_non_numeric_suffix():
    """'pick:0abc' is not a field index."""
    assert fp.parse_pick_target("pick:0abc")[0] == "invalid"


# ─────────────────────────────────────────────────────────────────────────────
# Layout
# ─────────────────────────────────────────────────────────────────────────────


def test_one_row_per_field_then_done_row():
    rows = fp.picker_rows(FIELDS, {}, resolve_factory({}))

    assert len(rows) == len(FIELDS) + 1
    assert [len(r) for r in rows[:-1]] == [1] * len(FIELDS)
    assert rows[-1] == [
        ("✅ Xong, lưu lại", fp.CB_PICK_DONE),
        ("🔄 Sửa từ đầu", fp.CB_PICK_RESTART),
    ]


def test_every_field_gets_a_unique_callback():
    rows = fp.picker_rows(FIELDS, {}, resolve_factory({}))
    datas = [r[0][1] for r in rows[:-1]]

    assert datas == [f"pick:{i}" for i in range(len(FIELDS))]
    assert len(set(datas)) == len(datas)


def test_labels_show_current_value():
    kv = {"machine_name": "MÁY HÀN TRIỆU ĐH", "Mã MMTB": "B22402382"}
    rows = fp.picker_rows(FIELDS, kv, resolve_factory(kv))

    assert rows[0][0][0].startswith("🏷️ Tên thiết bị: MÁY HÀN")
    assert rows[1][0][0] == "🔢 Mã MMTB: B22402382"


def test_missing_value_shows_dash():
    rows = fp.picker_rows(FIELDS, {}, resolve_factory({}))

    assert rows[2][0][0] == "📦 Model: —"


def test_no_button_exceeds_telegram_length_limit():
    """A very long machine name must not break the keyboard."""
    kv = {"machine_name": "MÁY " * 60, "Model": "X" * 500}
    rows = fp.picker_rows(FIELDS, kv, resolve_factory(kv))

    assert fp.buttons_exceed_limit(rows) == []


def test_rewritten_fields_stay_within_limit():
    """Unicode labels count in bytes, not characters — verify the real payload."""
    kv = {k: "Đ" * 40 for _l, k in FIELDS}
    rows = fp.picker_rows(FIELDS, kv, resolve_factory(kv))

    assert fp.buttons_exceed_limit(rows) == []


# ─────────────────────────────────────────────────────────────────────────────
# Value preview
# ─────────────────────────────────────────────────────────────────────────────


def test_short_value_collapses_whitespace_and_newlines():
    assert fp.short_value("  MÁY\n HÀN \t 3 ") == "MÁY HÀN 3"


def test_short_value_truncates_with_ellipsis():
    out = fp.short_value("A" * 100)

    assert len(out) == fp.SHORT_VALUE_LIMIT
    assert out.endswith("…")


def test_short_value_keeps_short_values():
    assert fp.short_value("AH2") == "AH2"


@pytest.mark.parametrize("value", ["", "   ", None, "—"])
def test_short_value_blank_forms_render_as_dash(value):
    assert fp.short_value(value) == "—"


# ─────────────────────────────────────────────────────────────────────────────
# Sequential-loop shortcut
# ─────────────────────────────────────────────────────────────────────────────


def test_shortcut_row_opens_the_menu():
    row = fp.picker_shortcut_row()

    assert row == [("📋 Chọn field khác để sửa", fp.CB_PICK_MENU)]
    assert fp.parse_pick_target(row[0][1]) == ("menu", -1)


def test_field_slot_finds_keys():
    assert fp.field_slot(FIELDS, "Mã MMTB") == 1
    assert fp.field_slot(FIELDS, "status") == 5
    assert fp.field_slot(FIELDS, "không tồn tại") == -1
