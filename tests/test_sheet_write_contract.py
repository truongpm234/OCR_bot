"""Contract tests for the Google Sheets write path.

These lock the guarantees the Telegram UI relies on:

* an empty list means **only** "nothing was written" (duplicate / no code)
* a real API failure **raises** ``SheetsWriteError``
* a disabled/misconfigured integration **raises** ``SheetsUnavailableError``
* duplicate detection scans the **whole** sheet and also the current batch
* the header is upgraded to 8 columns in-place and never shrinks
* an in-place row update never touches ``NOTE`` (G) or ``QRCODE`` (H)

Everything runs against ``FakeWorksheet`` — four methods are enough to pin the
contract without Google credentials.
"""

import pytest

from app import helpers
from app.schemas import OCRResult


HEADERS = list(helpers.SHEET_HEADERS_FULL)


def make(code: str, name: str = "MÁY HÀN", **extra) -> OCRResult:
    kv = {"machine_name": name, "Mã MMTB": code, "Model": "CM-500"}
    kv.update(extra)
    return OCRResult(markdown="", key_value=kv)


class FakeWorksheet:
    """Minimal stand-in for ``gspread.Worksheet``."""

    def __init__(self, rows=None):
        self.rows = [list(r) for r in (rows or [])]
        self.appended = []
        self.updated = []
        self.added_cols = 0
        self.raise_on_append = None
        self.raise_on_update = None
        self.raise_on_get = None
        self.raise_on_add_cols = None

    # ── gspread surface ────────────────────────────────────────────────────
    def get_all_values(self):
        if self.raise_on_get:
            raise self.raise_on_get
        return [list(r) for r in self.rows]

    def append_rows(self, rows):
        if self.raise_on_append:
            raise self.raise_on_append
        for row in rows:
            self.appended.append(list(row))
            self.rows.append(list(row))

    def append_row(self, row):
        self.append_rows([row])

    def update(self, values=None, range_name=None, **kwargs):
        if self.raise_on_update:
            raise self.raise_on_update
        # Accept both calling conventions:
        #   update(values, range_name)   <- positional (helpers.update_row_*)
        #   update(range_name=..., values=...)  <- keyword
        if isinstance(values, str):
            values, range_name = range_name, values
        self.updated.append({
            "values": [list(v) if not isinstance(v, str) else v for v in (values or [])],
            "range_name": range_name,
        })
        return {}



    def add_cols(self, n):
        if self.raise_on_add_cols:
            raise self.raise_on_add_cols
        self.added_cols += n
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
def fake_ws():
    return FakeWorksheet([HEADERS])


@pytest.fixture(autouse=True)
def patch_sheet_env(monkeypatch, fake_ws):
    """Point helpers at the fake worksheet and enable everything by default."""
    monkeypatch.setattr(helpers, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(helpers, "GOOGLE_SHEETS_DEDUP_ENABLED", True)
    monkeypatch.setattr(helpers, "get_gspread_client", lambda: FakeClient(fake_ws))
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "eqparsing_bot")
    return fake_ws


# ─────────────────────────────────────────────────────────────────────────────
# Three distinct outcomes
# ─────────────────────────────────────────────────────────────────────────────


def test_insert_returns_written_codes(fake_ws):
    inserted = helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")
    assert inserted == ["B22402081"]
    assert len(fake_ws.appended) == 1


def test_duplicate_returns_empty_list_not_error(fake_ws):
    fake_ws.rows = [HEADERS, ["MÁY", "B22402081", "CM-500", "Xưởng AH2", "A23", "Đang hoạt động"]]

    inserted = helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    assert inserted == []          # "nothing written", NOT a failure
    assert fake_ws.appended == []


def test_api_failure_raises_write_error(fake_ws):
    fake_ws.raise_on_append = RuntimeError("quota exceeded")

    with pytest.raises(helpers.SheetsWriteError, match="quota exceeded"):
        helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")


def test_read_failure_raises_write_error(fake_ws):
    fake_ws.raise_on_get = RuntimeError("permission denied")

    with pytest.raises(helpers.SheetsWriteError):
        helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")


def test_disabled_integration_raises_unavailable(monkeypatch):
    monkeypatch.setattr(helpers, "GOOGLE_SHEETS_ENABLED", False)

    with pytest.raises(helpers.SheetsUnavailableError):
        helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")


def test_missing_client_raises_unavailable(monkeypatch, fake_ws):
    monkeypatch.setattr(helpers, "get_gspread_client", lambda: None)

    with pytest.raises(helpers.SheetsUnavailableError):
        helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")


# ─────────────────────────────────────────────────────────────────────────────
# Duplicate detection
# ─────────────────────────────────────────────────────────────────────────────


def test_code_far_above_last_100_rows_is_detected(fake_ws):
    """The old windowed scan (last 100 rows) let duplicates through."""
    fake_ws.rows = [HEADERS, ["MÁY", "B22402081"]] + [
        ["X", f"ZZ{i:06d}"] for i in range(600)
    ]

    assert helpers.append_results_to_sheet_sync([make("B22402081")], "TEST") == []
    assert fake_ws.appended == []


def test_duplicate_within_same_batch_is_blocked(fake_ws):
    batch = [make("B22402081"), make("B22402081"), make("B22402082")]

    inserted = helpers.append_results_to_sheet_sync(batch, "TEST")

    assert inserted == ["B22402081", "B22402082"]
    assert len(fake_ws.appended) == 2


def test_duplicate_check_is_case_insensitive(fake_ws):
    fake_ws.rows = [HEADERS, ["MÁY", "b22402081"]]

    assert helpers.append_results_to_sheet_sync([make("B22402081")], "TEST") == []


def test_sentinel_code_is_allowed_to_repeat(fake_ws):
    fake_ws.rows = [HEADERS, ["MÁY", "CHƯA CÓ MÃ"]]

    inserted = helpers.append_results_to_sheet_sync([make("CHƯA CÓ MÃ")], "TEST")

    assert inserted == ["CHƯA CÓ MÃ"]
    assert len(fake_ws.appended) == 1


def test_force_bypasses_duplicate_check(fake_ws):
    fake_ws.rows = [HEADERS, ["MÁY", "B22402081"]]

    inserted = helpers.append_results_to_sheet_sync([make("B22402081")], "TEST", force=True)

    assert inserted == ["B22402081"]
    assert len(fake_ws.appended) == 1


def test_dedup_disabled_writes_everything(monkeypatch, fake_ws):
    monkeypatch.setattr(helpers, "GOOGLE_SHEETS_DEDUP_ENABLED", False)
    fake_ws.rows = [HEADERS, ["MÁY", "B22402081"]]

    inserted = helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    assert inserted == ["B22402081"]
    assert len(fake_ws.appended) == 1



# ─────────────────────────────────────────────────────────────────────────────
# Header handling
# ─────────────────────────────────────────────────────────────────────────────


def test_empty_sheet_writes_full_8_column_header(fake_ws):
    fake_ws.rows = []

    helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    assert fake_ws.updated[0]["range_name"] == "A1:H1"
    assert fake_ws.updated[0]["values"] == [HEADERS]


def test_legacy_6_column_header_is_upgraded_in_place(fake_ws):
    legacy = ["TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG", "VỊ TRÍ", "TRẠNG THÁI"]
    fake_ws.rows = [legacy]

    helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    assert fake_ws.updated[0]["range_name"] == "A1:H1"
    assert fake_ws.updated[0]["values"] == [HEADERS]


def test_header_is_never_shrunk(fake_ws):
    fake_ws.rows = [HEADERS + ["EXTRA"]]

    helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    assert fake_ws.updated == []          # header already wide enough


def test_add_cols_failure_does_not_break_write(fake_ws):
    """A sheet whose column limit is reached must still get its rows appended."""
    fake_ws.rows = []
    fake_ws.raise_on_add_cols = RuntimeError("column limit")

    inserted = helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    assert inserted == ["B22402081"]


# ─────────────────────────────────────────────────────────────────────────────
# Row shape
# ─────────────────────────────────────────────────────────────────────────────


def test_appended_row_has_8_columns_with_qrcode(fake_ws):
    helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    row = fake_ws.appended[0]
    assert len(row) == helpers.SHEET_COLUMN_COUNT
    assert row[helpers.MMTB_COL_IDX] == "B22402081"
    assert row[helpers.NOTE_COL_IDX] == ""
    assert row[helpers.QR_COL_IDX] == "https://t.me/eqparsing_bot?start=B22402081"


def test_ragged_existing_rows_do_not_raise(fake_ws):
    fake_ws.rows = [HEADERS, ["MÁY"]]

    inserted = helpers.append_results_to_sheet_sync([make("B22402081")], "TEST")

    assert inserted == ["B22402081"]


def test_position_is_normalised_in_stored_row(fake_ws):
    helpers.append_results_to_sheet_sync(
        [make("B22402081", **{"Vị trí": "b3"})], "TEST"
    )

    assert fake_ws.appended[0][4] == "B3"


# ─────────────────────────────────────────────────────────────────────────────
# In-place update must preserve operator columns
# ─────────────────────────────────────────────────────────────────────────────


def test_update_only_writes_bot_owned_columns(fake_ws):
    ok = helpers.update_row_in_sheet_sync(
        5, ["MÁY", "B22402081", "CM-500", "Xưởng AH2", "A23", "Đang hoạt động"], "TEST"
    )

    assert ok is True
    assert fake_ws.updated[0]["range_name"] == "A5:F5"


def test_update_truncates_extra_columns(fake_ws):
    """Even if a caller passes 8 cells, G/H must not be overwritten."""
    helpers.update_row_in_sheet_sync(
        7, ["MÁY", "B22402081", "CM", "X", "A1", "OK", "NOTE", "https://x"], "TEST"
    )

    payload = fake_ws.updated[0]["values"][0]
    assert fake_ws.updated[0]["range_name"] == "A7:F7"
    assert payload == ["MÁY", "B22402081", "CM", "X", "A1", "OK"]


def test_update_failure_returns_false(fake_ws):
    fake_ws.raise_on_update = RuntimeError("boom")

    assert helpers.update_row_in_sheet_sync(2, ["a", "b"], "TEST") is False

