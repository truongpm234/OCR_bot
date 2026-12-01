"""Tests for scratch/fix_shifted_rows.py — the repair script for the
"rows written from column H" bug.

The fixture mirrors the sheet in the bug report: header, two normal rows, then
rows whose data sits in H..O with A..G empty.
"""

import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scratch", "fix_shifted_rows.py")


def _load_script():
    spec = importlib.util.spec_from_file_location("fix_shifted_rows", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fix = _load_script()
HEADERS = [
    "TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG", "VỊ TRÍ", "TRẠNG THÁI", "NOTE", "QRCODE",
]


def make_shifted_row(code="B22402381", name="Nguyên hàn B22402381"):
    """A row that the bug wrote starting at H: A..G empty, data in H..O."""
    return (
        [""] * 7
        + [
            name,
            code,
            "1500TA3 (AH) 3",
            "AH2",
            "B11-11",
            "Đang hoạt động",
            "",
            f"https://t.me/eqparsing_bot?start={code}",  # O — the QR column, shifted
        ]
    )


@pytest.fixture(autouse=True)
def bot_username(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "eqparsing_bot")


def test_finds_only_rows_starting_at_h():
    rows = [
        HEADERS,
        # normal row (bug-free)
        ["MÁY HÀN", "B22402382", "1500TA3", "AH2", "B11-12", "Đang hoạt động", "", "https://t.me/eqparsing_bot?start=B22402382"],
        # shifted row
        make_shifted_row("B22402381"),
        # blank row
        [""] * 15,
    ]

    found = fix.find_shifted_rows(rows)

    assert len(found) == 1
    row_num, cells = found[0]
    assert row_num == 3          # 1-based sheet row (header is row 1)
    assert cells[1] == "B22402381"


def test_normal_rows_are_never_touched():
    rows = [HEADERS, ["MÁY", "B22402382", "M", "AH2", "B1", "OK", "", "https://t.me/x?start=1"]]

    assert fix.find_shifted_rows(rows) == []


def test_hand_typed_note_in_h_is_not_moved():
    """H holds operator text but O has no QR link → not our row, leave it."""
    row = [""] * 7 + ["Ghi chú tay của công nhân"]
    rows = [HEADERS, row]

    assert fix.find_shifted_rows(rows) == []


def test_row_without_qr_link_is_not_moved():
    """A shifted-looking row with no QR in O is not ours."""
    row = [""] * 7 + ["Nguyên hàn", "B22402381", "M", "AH2", "B1", "OK", "", ""]
    rows = [HEADERS, row]

    assert fix.find_shifted_rows(rows) == []


def test_foreign_deep_link_in_o_is_not_moved():
    row = [""] * 14 + ["https://t.me/some_other_bot?start=B1"]
    rows = [HEADERS, row]

    assert fix.find_shifted_rows(rows) == []


def test_no_username_accepts_any_tme_link(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_USERNAME", raising=False)
    rows = [HEADERS, make_shifted_row()]

    assert len(fix.find_shifted_rows(rows)) == 1


def test_shifted_cells_are_read_in_order():
    rows = [HEADERS, make_shifted_row("B22402381")]

    _row, cells = fix.find_shifted_rows(rows)[0]

    assert cells == [
        "Nguyên hàn B22402381",     # A  <- H
        "B22402381",                # B  <- I
        "1500TA3 (AH) 3",           # C  <- J
        "AH2",                      # D  <- K
        "B11-11",                   # E  <- L
        "Đang hoạt động",           # F  <- M
        "",                         # G  <- N
        "https://t.me/eqparsing_bot?start=B22402381",  # H <- O
    ]


def test_short_row_is_handled():
    rows = [HEADERS, [""] * 14 + ["https://t.me/eqparsing_bot?start=B22402381"]]

    _row, cells = fix.find_shifted_rows(rows)[0]

    assert len(cells) == fix.BOT_COLUMNS
    assert cells[1] == ""


def test_header_only_sheet():
    assert fix.find_shifted_rows([HEADERS]) == []
