"""Tests for blank label fields and for embedding a label in the *right* row.

Two operator-visible bugs are pinned here.

1. **A blank field printed a dash.** The card is often printed before the
   machine is fully documented, and the operator fills the missing value in by
   hand. ``—`` had to be erased first and read as "not applicable" rather than
   "not recorded yet", so a blank field must now leave the cell empty while
   still occupying its row.

2. **Every untagged machine shared one label image.** ``CHƯA CÓ MÃ`` is a
   sentinel that legitimately repeats, so looking a row up *by code* always
   returned the first untagged machine. Saving a second untagged machine
   overwrote the first one's image in the sheet. The row the save just appended
   must be used instead.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import helpers
from app.schemas import OCRResult
from bot.services import label_service as ls

HEADERS = list(helpers.SHEET_HEADERS_FULL)

FULL_KV = {
    "machine_name": "MÁY HÀN CỔNG DH1500",
    "Mã MMTB": "B22402382",
    "Model": "DH1500",
    "Xưởng": "AH2",
    "Vị trí": "B11-12",
    "status": "Đang hoạt động",
    "NGÀY KIỂM TRA": "15/11/2026",
}


# ─────────────────────────────────────────────────────────────────────────────
# 1. Blank fields leave an empty cell
# ─────────────────────────────────────────────────────────────────────────────


def test_blank_field_is_empty_not_a_dash():
    """A missing value must not print ``—``: the operator writes it in by hand."""
    values = dict(ls._label_values({"machine_name": "MÁY HÀN", "Mã MMTB": "B22402382"}))

    assert values["MODEL"] == ""
    assert values["XƯỞNG"] == ""
    assert values["VỊ TRÍ"] == ""
    assert values["TRẠNG THÁI"] == ""


def test_present_fields_are_untouched():
    """Only blanks change; a real value is still printed verbatim."""
    values = dict(ls._label_values(FULL_KV))

    assert values["TÊN MMTB"] == "MÁY HÀN CỔNG DH1500"
    assert values["MÃ MMTB"] == "B22402382"
    assert values["MODEL"] == "DH1500"
    assert values["XƯỞNG"] == "AH2"
    assert values["VỊ TRÍ"] == "B11-12"
    assert values["TRẠNG THÁI"] == "Đang hoạt động"


def test_wrap_returns_no_line_for_an_empty_value():
    """``[]`` means "draw nothing", which is what leaves the cell blank."""
    from PIL import Image, ImageDraw

    draw = ImageDraw.Draw(Image.new("RGB", (10, 10), "white"))

    assert ls._wrap(draw, "", ls.load_font(12), 200) == []
    assert ls._wrap(draw, "   ", ls.load_font(12), 200) == []


def test_label_still_renders_with_every_field_blank():
    """A card for a machine with no data at all must still be printable."""
    buffer = ls.build_label_image({"Mã MMTB": "CHƯA CÓ MÃ"}, "")

    assert buffer is not None
    assert buffer.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"


def test_blank_field_keeps_its_row_so_the_card_can_be_filled_in():
    """The label must not shrink when a field is blank — the slot stays."""
    from PIL import Image

    full = ls.build_label_image(FULL_KV, "")
    sparse = ls.build_label_image({"machine_name": "MÁY HÀN", "Mã MMTB": "B22402382"}, "")

    # Same number of rows, so the same height.
    assert Image.open(sparse).height == Image.open(full).height


# ─────────────────────────────────────────────────────────────────────────────
# 2. The label goes into the row that was just written
# ─────────────────────────────────────────────────────────────────────────────


class FakeWorksheet:
    """Minimal stand-in for ``gspread.Worksheet`` (see test_sheet_write_contract)."""

    def __init__(self, rows=None):
        self.rows = [list(r) for r in (rows or [])]
        self.appended = []

    def get_all_values(self):
        return [list(r) for r in self.rows]

    def append_rows(self, rows, table_range=None):
        """Mimic the real API: `tableRange` is the table *before* the append.

        Google returns ``tableRange`` describing the table it found, and
        ``updates.updatedRange`` describing the cells it wrote. A fake that
        returns the post-append range hides the off-by-one that put every label
        image on the previous machine's row.
        """
        before = max(len(self.rows), 1)
        first_new = before + 1
        for row in rows:
            self.appended.append(list(row))
            self.rows.append(list(row))
        last_new = len(self.rows)
        return {
            "tableRange": f"A1:H{before}",
            "updates": {"updatedRange": f"A{first_new}:H{last_new}"},
        }

    def add_cols(self, n):
        return {}


class FakeSpreadsheet:
    def __init__(self, worksheet):
        self.worksheet_obj = worksheet

    def get_worksheet(self, index):
        return self.worksheet_obj

    def worksheet(self, name):
        return self.worksheet_obj


class FakeClient:
    def __init__(self, worksheet):
        self.worksheet_obj = worksheet

    def open(self, name):
        return FakeSpreadsheet(self.worksheet_obj)


@pytest.fixture
def fake_ws(monkeypatch):
    ws = FakeWorksheet([HEADERS])
    monkeypatch.setattr(helpers, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(helpers, "GOOGLE_SHEETS_DEDUP_ENABLED", True)
    monkeypatch.setattr(helpers, "get_gspread_client", lambda: FakeClient(ws))
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "eqparsing_bot")
    return ws


def _make(code: str, name: str = "MÁY HÀN") -> OCRResult:
    return OCRResult(markdown="", key_value={"machine_name": name, "Mã MMTB": code})


def test_append_reports_the_row_it_wrote(fake_ws):
    """The row number is what lets the caller target the right machine."""
    helpers.append_results_to_sheet_sync([_make("B22402081")], "TEST")

    assert helpers.last_append_rows() == [2]


def test_append_reports_every_row_of_a_batch(fake_ws):
    helpers.append_results_to_sheet_sync(
        [_make("B22402081"), _make("B22402082")], "TEST"
    )

    assert helpers.last_append_rows() == [2, 3]


def test_append_reports_no_rows_when_nothing_was_written(fake_ws):
    """A duplicate writes nothing, so there is no row to point at."""
    fake_ws.rows = [HEADERS, ["MÁY", "B22402081"]]

    helpers.append_results_to_sheet_sync([_make("B22402081")], "TEST")

    assert helpers.last_append_rows() == []


def test_sentinel_lookup_uses_the_row_hint(fake_ws):
    """Two untagged machines: the hint must pick the second, not the first."""
    fake_ws.rows = [
        HEADERS,
        ["MÁY KHÔNG TEM 1", "CHƯA CÓ MÃ"],
        ["MÁY KHÔNG TEM 2", "CHƯA CÓ MÃ"],
    ]

    found = helpers.lookup_row_by_mmtb_sync("CHƯA CÓ MÃ", row_hint=3)

    assert found["row_index"] == 3
    assert found["kv"]["machine_name"] == "MÁY KHÔNG TEM 2"


def test_sentinel_lookup_without_a_hint_still_finds_the_first(fake_ws):
    """The old behaviour is kept as the fallback, so nothing else changes."""
    fake_ws.rows = [
        HEADERS,
        ["MÁY KHÔNG TEM 1", "CHƯA CÓ MÃ"],
        ["MÁY KHÔNG TEM 2", "CHƯA CÓ MÃ"],
    ]

    found = helpers.lookup_row_by_mmtb_sync("CHƯA CÓ MÃ")

    assert found["row_index"] == 2


def test_a_stale_row_hint_falls_back_to_a_scan(fake_ws):
    """A hint pointing at another machine must never be trusted blindly."""
    fake_ws.rows = [
        HEADERS,
        ["MÁY THẬT", "B22402081"],
        ["MÁY KHÔNG TEM", "CHƯA CÓ MÃ"],
    ]

    found = helpers.lookup_row_by_mmtb_sync("CHƯA CÓ MÃ", row_hint=2)

    assert found["row_index"] == 3
    assert found["kv"]["machine_name"] == "MÁY KHÔNG TEM"


def test_a_real_code_ignores_the_row_hint(fake_ws):
    """A unique code is found by its own value; the hint is only for sentinels."""
    fake_ws.rows = [
        HEADERS,
        ["MÁY A", "B22402081"],
        ["MÁY B", "B22402082"],
    ]

    found = helpers.lookup_row_by_mmtb_sync("B22402082", row_hint=2)

    assert found["row_index"] == 3
    assert found["kv"]["machine_name"] == "MÁY B"


def test_row_hint_outside_the_sheet_is_ignored(fake_ws):
    fake_ws.rows = [HEADERS, ["MÁY KHÔNG TEM", "CHƯA CÓ MÃ"]]

    found = helpers.lookup_row_by_mmtb_sync("CHƯA CÓ MÃ", row_hint=99)

    assert found["row_index"] == 2


