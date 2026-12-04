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


def test_plan_marks_an_image_row_as_unchanged():
    """An image cell is the only state that counts as up to date.

    ``get_all_values()`` reports an image cell as ``""``, so the row below is
    exactly what the sheet returns for a row whose label is already embedded.
    """
    row = _row()
    row[svc.QRCODE_COLUMN_INDEX] = ""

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

    ``image_rows`` holds the rows whose QRCODE cell contains a ``CellImage``.
    That distinction is the whole point: Google reports an image cell and an
    empty cell identically through ``get_all_values()`` (both ``""``), so a fake
    that only stores text cannot tell them apart — and a refresh built on that
    fake silently skips every row.
    """

    def __init__(self, values, image_rows=()):
        self._values = [list(row) for row in values]
        self.image_rows = set(image_rows)
        self.updates = []
        self.spreadsheet = _FakeSpreadsheetRef()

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


class _FakeSpreadsheetRef:
    """Just the id, which ``read_qr_cell_states`` needs to address the sheet."""

    id = "fake-spreadsheet-id"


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
    """Wire refresh_qr_cells_sync to an in-memory worksheet.

    The embed step is stubbed: the real one talks to Apps Script / Drive, which
    a unit test must never do. ``embeds`` records ``(row, code)`` per call so a
    test can assert *which* row received an image.

    ``read_qr_cell_states`` is stubbed from ``worksheet.image_rows`` so the fake
    reproduces the one thing that matters: an image cell and an empty cell both
    read as ``""`` through ``get_all_values()``, and only the grid data tells
    them apart.
    """
    header = [
        "TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG", "VỊ TRÍ",
        "TRẠNG THÁI", "NOTE", "QRCODE", "NGÀY KIỂM TRA",
    ]
    stale = _row(code="B22402081", qrcode="MMTB|OLD")
    # A row whose label is already embedded: the API reports the cell as "".
    fresh = _row(code="B21600137", qrcode="")

    worksheet = _FakeWorksheet([header, stale, fresh], image_rows={3})
    client = _FakeClient(worksheet)

    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: client)
    monkeypatch.setattr(svc, "get_target_worksheet", lambda _ss: worksheet)

    def _states(_worksheet):
        states = {}
        for row_number, row in enumerate(_worksheet._values, start=1):
            if row_number in _worksheet.image_rows:
                states[row_number] = svc.QR_CELL_IMAGE
            elif svc._cell(row, svc.QRCODE_COLUMN_INDEX).strip():
                states[row_number] = svc.QR_CELL_TEXT
            else:
                states[row_number] = svc.QR_CELL_EMPTY
        return states

    monkeypatch.setattr(svc, "read_qr_cell_states", _states)

    from bot.services import sheet_image_service

    embeds = []

    def _embed(png_bytes, row_number, code="", column_index=None):
        embeds.append({"row": row_number, "code": code, "png": png_bytes})
        # Mirror the real sheet: a cell holding a CellImage reads back as "".
        row = worksheet._values[row_number - 1]
        while len(row) <= svc.QRCODE_COLUMN_INDEX:
            row.append("")
        row[svc.QRCODE_COLUMN_INDEX] = ""
        worksheet.image_rows.add(row_number)
        return "ok"

    monkeypatch.setattr(sheet_image_service, "EMBED_ENABLED", True)
    monkeypatch.setattr(sheet_image_service, "embed_label_image", _embed)
    worksheet.embeds = embeds
    return worksheet


def test_refresh_writes_only_the_stale_row(fake_sheet):
    summary = svc.refresh_qr_cells_sync()

    assert summary["scanned"] == 2
    assert summary["updated"] == 1
    assert summary["unchanged"] == 1
    assert summary["failed"] == 0
    assert summary["codes"] == ["B22402081"]


def test_refresh_embeds_an_image_not_the_payload_text(fake_sheet):
    """The bug: column H used to receive ``MMTB|...`` as plain text."""
    svc.refresh_qr_cells_sync()

    assert len(fake_sheet.embeds) == 1
    embed = fake_sheet.embeds[0]
    assert embed["row"] == 2
    assert embed["code"] == "B22402081"
    # A real PNG, not a string.
    assert embed["png"][:8] == b"\x89PNG\r\n\x1a\n"
    assert fake_sheet.updates == [], "no text may be written to the cell"


def test_refresh_with_no_changes_writes_nothing(fake_sheet):
    svc.refresh_qr_cells_sync()            # first pass fixes the stale row
    fake_sheet.embeds.clear()

    summary = svc.refresh_qr_cells_sync()  # second pass: nothing to do

    assert summary["updated"] == 0
    assert fake_sheet.embeds == []


def test_an_image_cell_counts_as_up_to_date():
    """``get_all_values()`` returns "" for an image cell — not a stale cell."""
    header = ["TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG", "VỊ TRÍ",
              "TRẠNG THÁI", "NOTE", "QRCODE", "NGÀY KIỂM TRA"]
    image_row = _row(code="B22402081", qrcode="")

    plan = svc.plan_refresh([(2, image_row)])

    assert plan[0]["changed"] is False


def test_a_text_cell_is_still_stale():
    """The old text payload must be migrated to an image."""
    text_row = _row(code="B22402081", qrcode="MMTB|MÁY HÀN|B22402081|—|—|—|—|02/12/2026")

    plan = svc.plan_refresh([(2, text_row)])

    assert plan[0]["changed"] is True


def test_text_identical_to_the_payload_is_still_stale():
    """The exact bug: the cell held text that *equalled* the payload.

    Comparing text alone called that row "unchanged", so `/qrrefresh` skipped it
    and column H stayed a wall of pipe-separated text forever. Only an image
    cell may count as up to date.
    """
    row = _row(code="B22402081")
    row[svc.QRCODE_COLUMN_INDEX] = svc.build_payload_from_row(row)

    plan = svc.plan_refresh([(2, row)])

    assert plan[0]["changed"] is True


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


def test_one_failed_write_does_not_abort_the_rest(fake_sheet, monkeypatch):
    """A single bad row must not stop a whole-sheet refresh."""
    from bot.services import sheet_image_service

    calls = {"n": 0}

    def _flaky(png_bytes, row_number, code="", column_index=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return "skipped: quota exceeded"
        return "ok"

    monkeypatch.setattr(sheet_image_service, "embed_label_image", _flaky)

    # Two stale rows so the second write can still succeed.
    header = fake_sheet.get_all_values()[0]
    fake_sheet._values = [
        header,
        _row(code="B1", qrcode="OLD"),
        _row(code="B2", qrcode="OLD"),
    ]
    # Neither row holds an image yet — the fixture's image row is gone.
    fake_sheet.image_rows.clear()

    summary = svc.refresh_qr_cells_sync()

    assert summary["failed"] == 1
    assert summary["updated"] == 1


def test_refresh_reports_when_embedding_is_disabled(fake_sheet, monkeypatch):
    """Without the embed feature there is no way to put an image in the cell."""
    from bot.services import sheet_image_service

    monkeypatch.setattr(sheet_image_service, "EMBED_ENABLED", False)

    summary = svc.refresh_qr_cells_sync()

    assert summary["error"]
    assert summary["updated"] == 0
    assert fake_sheet.embeds == []
