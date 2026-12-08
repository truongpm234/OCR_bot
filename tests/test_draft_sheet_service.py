"""A ten-photo batch lands in the "Nháp" draft tab, not in the register.

The register tab is the record of truth: every row there has been checked,
deduplicated, and given a QR label. A batch is a first pass the operator has not
reviewed yet, so it goes to a separate tab. These tests pin the two properties
that make that safe:

* the draft tab is created on first use, with the same nine columns;
* nothing is deduplicated, so a re-read of the same machine still lands.
"""

import pytest

from bot.services import draft_sheet_service as svc


# ── Fakes ─────────────────────────────────────────────────────────────────────

class _FakeWorksheet:
    def __init__(self, title):
        self.title = title
        self.appended = []
        self.updates = []

    def append_rows(self, rows, table_range=None):
        self.appended.extend(rows)
        return {"updates": {"updatedRange": f"{self.title}!A2"}}

    def update(self, range_name=None, values=None):
        self.updates.append((range_name, values))


class _FakeSpreadsheet:
    def __init__(self, existing_titles=()):
        self._sheets = {title: _FakeWorksheet(title) for title in existing_titles}
        self.created = []

    def worksheet(self, title):
        if title not in self._sheets:
            raise Exception(f"Worksheet {title} not found")
        return self._sheets[title]

    def add_worksheet(self, title, rows, cols):
        sheet = _FakeWorksheet(title)
        self._sheets[title] = sheet
        self.created.append((title, rows, cols))
        return sheet


class _FakeClient:
    def __init__(self, spreadsheet):
        self._spreadsheet = spreadsheet

    def open(self, name):
        return self._spreadsheet


class _FakeResult:
    def __init__(self, kv):
        self.key_value = kv
        self.markdown = ""


# ── Tab creation ──────────────────────────────────────────────────────────────

def test_the_draft_tab_is_named_nhap():
    assert svc.DRAFT_TAB_NAME == "Nháp"


def test_an_existing_draft_tab_is_reused():
    """A normal write must not touch the spreadsheet's structure."""
    spreadsheet = _FakeSpreadsheet(existing_titles=["Nháp"])

    worksheet = svc.get_or_create_draft_worksheet(spreadsheet)

    assert worksheet.title == "Nháp"
    assert spreadsheet.created == []


def test_a_missing_draft_tab_is_created():
    spreadsheet = _FakeSpreadsheet(existing_titles=["Trang tính 1"])

    worksheet = svc.get_or_create_draft_worksheet(spreadsheet)

    assert worksheet.title == "Nháp"
    assert [c[0] for c in spreadsheet.created] == ["Nháp"]


def test_a_new_draft_tab_gets_the_standard_header():
    """The draft must be copyable into the register without reshaping."""
    from app.helpers import SHEET_HEADERS_FULL

    spreadsheet = _FakeSpreadsheet()

    worksheet = svc.get_or_create_draft_worksheet(spreadsheet)

    assert worksheet.updates, "header was never written"
    range_name, values = worksheet.updates[0]
    assert values == [list(SHEET_HEADERS_FULL)]
    assert range_name.startswith("A1:")


def test_a_new_draft_tab_is_wide_enough_for_every_column():
    from app.helpers import SHEET_COLUMN_COUNT

    spreadsheet = _FakeSpreadsheet()

    svc.get_or_create_draft_worksheet(spreadsheet)

    _, _, cols = spreadsheet.created[0]
    assert cols == SHEET_COLUMN_COUNT


# ── Writing rows ──────────────────────────────────────────────────────────────

def test_every_result_is_written(monkeypatch):
    """Unlike the register writer, the draft never skips a row."""
    spreadsheet = _FakeSpreadsheet(existing_titles=["Nháp"])
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: _FakeClient(spreadsheet))

    results = [
        _FakeResult({"Mã MMTB": "A-01", "machine_name": "Máy 1"}),
        _FakeResult({"Mã MMTB": "A-02", "machine_name": "Máy 2"}),
    ]

    written = svc.append_draft_rows_sync(results)

    assert written == ["A-01", "A-02"]
    assert len(spreadsheet.worksheet("Nháp").appended) == 2


def test_a_duplicate_code_still_lands_in_the_draft(monkeypatch):
    """The draft is a first pass — the operator has not reviewed it yet."""
    spreadsheet = _FakeSpreadsheet(existing_titles=["Nháp"])
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: _FakeClient(spreadsheet))

    results = [
        _FakeResult({"Mã MMTB": "A-01"}),
        _FakeResult({"Mã MMTB": "A-01"}),
    ]

    written = svc.append_draft_rows_sync(results)

    assert written == ["A-01", "A-01"]
    assert len(spreadsheet.worksheet("Nháp").appended) == 2


def test_an_empty_batch_writes_nothing(monkeypatch):
    spreadsheet = _FakeSpreadsheet(existing_titles=["Nháp"])
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: _FakeClient(spreadsheet))

    assert svc.append_draft_rows_sync([]) == []
    assert spreadsheet.worksheet("Nháp").appended == []


# ── Failure modes ─────────────────────────────────────────────────────────────

def test_sheets_disabled_raises(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", False)

    with pytest.raises(svc.SheetsUnavailableError):
        svc.append_draft_rows_sync([_FakeResult({"Mã MMTB": "A-01"})])


def test_no_client_raises(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: None)

    with pytest.raises(svc.SheetsUnavailableError):
        svc.append_draft_rows_sync([_FakeResult({"Mã MMTB": "A-01"})])


def test_a_write_failure_becomes_sheets_write_error(monkeypatch):
    """The caller must be able to tell "failed" from "nothing to write"."""
    class _Broken(_FakeWorksheet):
        def append_rows(self, rows, table_range=None):
            raise RuntimeError("quota exceeded")

    class _BrokenSpreadsheet(_FakeSpreadsheet):
        def worksheet(self, title):
            return _Broken(title)

    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client",
                        lambda: _FakeClient(_BrokenSpreadsheet(["Nháp"])))

    with pytest.raises(svc.SheetsWriteError):
        svc.append_draft_rows_sync([_FakeResult({"Mã MMTB": "A-01"})])
