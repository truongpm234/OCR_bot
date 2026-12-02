"""Tests for rebuilding the QRCODE cell (column H) from a row's current data.

The QR payload embeds the machine's own fields, so it goes stale as soon as a
row is edited — including edits made by hand in Google Sheets, which the bot
never sees. `/qrrefresh` re-derives the cell from what the sheet holds now.

These tests pin the two properties that make the command safe to run on a whole
sheet: it writes **only** column H, and it writes **only** rows whose value
actually changed (so a routine refresh does not burn the API quota rewriting
hundreds of identical cells).
"""

import pytest

from bot.services import qr_refresh_service as svc


def _row(
    name="MÁY HÀN CO2",
    code="B22402081",
    model="TTC-500T",
    workshop="Xưởng AH2",
    position="A23",
    status="Đang hoạt động",
    note="",
    qrcode="",
    inspected="01/12/2026",
):
    """A raw sheet row in A..I order."""
    return [name, code, model, workshop, position, status, note, qrcode, inspected]


# ── row_to_kv ───────────────────────────────────────────────────────────────


def test_row_to_kv_maps_every_column():
    kv = svc.row_to_kv(_row())

    assert kv["machine_name"] == "MÁY HÀN CO2"
    assert kv["Mã MMTB"] == "B22402081"
    assert kv["Model"] == "TTC-500T"
    assert kv["Xưởng"] == "Xưởng AH2"
    assert kv["Vị trí"] == "A23"
    assert kv["status"] == "Đang hoạt động"
    assert kv["NGÀY KIỂM TRA"] == "01/12/2026"


def test_row_to_kv_tolerates_short_rows():
    """A row that stops before column I must not raise IndexError."""
    kv = svc.row_to_kv(["MÁY HÀN", "B22402081"])

    assert kv["machine_name"] == "MÁY HÀN"
    assert kv["Model"] == ""
    assert kv["NGÀY KIỂM TRA"] == ""


# ── build_payload_from_row ──────────────────────────────────────────────────


def test_payload_contains_the_row_data():
    payload = svc.build_payload_from_row(_row())

    assert payload.startswith("MMTB|")
    assert "MÁY HÀN CO2" in payload
    assert "B22402081" in payload
    assert "TTC-500T" in payload


def test_payload_reflects_an_edited_row():
    """The whole point: a hand edit in Sheets must change the rebuilt payload."""
    before = svc.build_payload_from_row(_row(position="A23"))
    after = svc.build_payload_from_row(_row(position="B11"))

    assert before != after
    assert "B11" in after


def test_payload_matches_what_a_fresh_save_would_produce():
    """Two builders would drift and the label would stop matching the sheet."""
    from bot.services import qr_service

    row = _row()
    assert svc.build_payload_from_row(row) == qr_service.build_qr_payload(
        svc.row_to_kv(row)
    )


# ── plan_refresh ────────────────────────────────────────────────────────────


def test_plan_marks_a_row_whose_qr_is_stale():
    stale = _row(qrcode="MMTB|OLD|DATA")
    plan = svc.plan_refresh([(2, stale)])

    assert len(plan) == 1
    assert plan[0]["row"] == 2
    assert plan[0]["code"] == "B22402081"
    assert plan[0]["changed"] is True


def test_plan_marks_an_up_to_date_row_as_unchanged():
    row = _row()
    row[svc.QRCODE_COLUMN_INDEX] = svc.build_payload_from_row(row)
    plan = svc.plan_refresh([(2, row)])

    assert len(plan) == 1
    assert plan[0]["changed"] is False


def test_plan_skips_rows_without_a_code():
    """A row with no Mã MMTB has nothing to encode."""
    plan = svc.plan_refresh([(2, _row(code="")), (3, _row(code="   "))])

    assert plan == []


def test_plan_filters_by_code():
    rows = [
        (2, _row(code="B22402081")),
        (3, _row(code="B21600137")),
    ]
    plan = svc.plan_refresh(rows, only_code="B21600137")

    assert len(plan) == 1
    assert plan[0]["code"] == "B21600137"
    assert plan[0]["row"] == 3


def test_plan_code_filter_ignores_case():
    plan = svc.plan_refresh([(2, _row(code="B22402081"))], only_code="b22402081")

    assert len(plan) == 1


def test_plan_keeps_the_real_sheet_row_number():
    """The write must land on the row the operator sees in Google Sheets."""
    rows = [(2, _row(code="A1")), (3, _row(code="A2")), (7, _row(code="A3"))]
    plan = svc.plan_refresh(rows)

    assert [item["row"] for item in plan] == [2, 3, 7]


def test_plan_on_empty_input():
    assert svc.plan_refresh([]) == []


# ── refresh_qr_cells_sync (write path, with a fake worksheet) ───────────────


class _FakeWorksheet:
    """In-memory worksheet that actually applies writes.

    A fake that only records the call would make a second refresh look like it
    still had work to do, which is exactly the behaviour the "no changes" test
    is meant to catch.
    """

    def __init__(self, values):
        self._values = [list(row) for row in values]
        self.updates = []

    def get_all_values(self):
        return self._values

    def update(self, cell_range, values):
        self.updates.append((cell_range, values))
        # "H2" -> column H, row 2
        letters = "".join(ch for ch in cell_range if ch.isalpha())
        row_number = int("".join(ch for ch in cell_range if ch.isdigit()))
        col_index = ord(letters) - ord("A")

        row = self._values[row_number - 1]
        while len(row) <= col_index:
            row.append("")
        row[col_index] = values[0][0]


class _FakeSpreadsheet:
    def __init__(self, worksheet):
        self._worksheet = worksheet

    def worksheet(self, _name):
        return self._worksheet


class _FakeClient:
    def __init__(self, worksheet):
        self._worksheet = worksheet

    def open(self, _name):
        return _FakeSpreadsheet(self._worksheet)


@pytest.fixture
def fake_sheet(monkeypatch):
    """Wire refresh_qr_cells_sync to an in-memory worksheet."""
    header = [
        "TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG", "VỊ TRÍ",
        "TRẠNG THÁI", "NOTE", "QRCODE", "NGÀY KIỂM TRA",
    ]
    stale = _row(code="B22402081", qrcode="MMTB|OLD")
    fresh = _row(code="B21600137")
    fresh[svc.QRCODE_COLUMN_INDEX] = svc.build_payload_from_row(fresh)

    worksheet = _FakeWorksheet([header, stale, fresh])
    client = _FakeClient(worksheet)

    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: client)
    monkeypatch.setattr(svc, "get_target_worksheet", lambda _ss: worksheet)
    return worksheet


def test_refresh_writes_only_the_stale_row(fake_sheet):
    summary = svc.refresh_qr_cells_sync()

    assert summary["scanned"] == 2
    assert summary["updated"] == 1
    assert summary["unchanged"] == 1
    assert summary["failed"] == 0
    assert summary["codes"] == ["B22402081"]


def test_refresh_writes_column_h_only(fake_sheet):
    """A refresh must never be able to damage operator data in A..G."""
    svc.refresh_qr_cells_sync()

    assert len(fake_sheet.updates) == 1
    cell_range, values = fake_sheet.updates[0]
    assert cell_range == "H2"
    assert values[0][0].startswith("MMTB|")


def test_refresh_with_no_changes_writes_nothing(fake_sheet):
    svc.refresh_qr_cells_sync()            # first pass fixes the stale row
    fake_sheet.updates.clear()

    summary = svc.refresh_qr_cells_sync()  # second pass: nothing to do

    assert summary["updated"] == 0
    assert fake_sheet.updates == []


def test_refresh_reports_a_read_failure_instead_of_raising(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)

    def _boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(svc, "get_gspread_client", _boom)

    summary = svc.refresh_qr_cells_sync()

    assert summary["error"]
    assert summary["updated"] == 0


def test_refresh_reports_sheets_disabled(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", False)

    summary = svc.refresh_qr_cells_sync()

    assert summary["error"]
    assert "disabled" in summary["error"].lower()


def test_one_failed_write_does_not_abort_the_rest(fake_sheet):
    """A single bad row must not stop a whole-sheet refresh."""
    calls = {"n": 0}
    original = fake_sheet.update

    def _flaky(cell_range, values):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("quota exceeded")
        return original(cell_range, values)

    fake_sheet.update = _flaky

    # Two stale rows so the second write can still succeed.
    header = fake_sheet.get_all_values()[0]
    fake_sheet._values = [
        header,
        _row(code="B1", qrcode="OLD"),
        _row(code="B2", qrcode="OLD"),
    ]

    summary = svc.refresh_qr_cells_sync()

    assert summary["failed"] == 1
    assert summary["updated"] == 1
