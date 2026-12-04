"""`/qrrefresh` must tell an image cell from an empty one.

Google reports both as ``""`` through ``get_all_values()``. The refresh used to
read that as "already an image", so:

* a row whose QRCODE cell was **empty** was skipped — it never got a QR at all;
* a row whose image was **stale** was skipped too, because the cell still read
  as ``""``.

The command therefore answered "✅ Đã tạo lại QR … Không đổi: N dòng" no matter
what the operator had edited. Only ``spreadsheets.get`` with
``includeGridData`` can tell the two apart, which is what
:func:`read_qr_cell_states` uses.
"""

import pytest

from bot.services import qr_refresh_service as svc


# ── _classify_cell: what the grid data says about one cell ──────────────────


def test_an_image_cell_is_an_image():
    """``newCellImage()`` reports an ``image`` value."""
    cell = {"userEnteredValue": {"image": {"imageType": "IMAGE"}}}

    assert svc._classify_cell(cell) == svc.QR_CELL_IMAGE


def test_an_image_formula_is_an_image():
    """The Drive route writes ``=IMAGE(...)``, which reports a formula."""
    cell = {"userEnteredValue": {"formulaValue": '=IMAGE("https://x/y.png", 4, 48, 48)'}}

    assert svc._classify_cell(cell) == svc.QR_CELL_IMAGE


def test_a_lowercase_image_formula_is_still_an_image():
    cell = {"userEnteredValue": {"formulaValue": '=image("https://x/y.png")'}}

    assert svc._classify_cell(cell) == svc.QR_CELL_IMAGE


def test_an_empty_cell_is_empty():
    """The case that was silently skipped: no value at all."""
    assert svc._classify_cell({}) == svc.QR_CELL_EMPTY
    assert svc._classify_cell({"userEnteredValue": {}}) == svc.QR_CELL_EMPTY


def test_the_old_text_payload_is_text():
    """The legacy ``MMTB|...`` cell must be migrated to an image."""
    cell = {"userEnteredValue": {"stringValue": "MMTB|MÁY HÀN|B22402081"}}

    assert svc._classify_cell(cell) == svc.QR_CELL_TEXT


def test_an_unrelated_formula_is_text_not_an_image():
    """A formula that is not ``=IMAGE()`` is not a QR code."""
    cell = {"userEnteredValue": {"formulaValue": '=HYPERLINK("https://x")'}}

    assert svc._classify_cell(cell) == svc.QR_CELL_TEXT


def test_a_number_cell_is_text():
    cell = {"userEnteredValue": {"numberValue": 42}}

    assert svc._classify_cell(cell) == svc.QR_CELL_TEXT


# ── plan_refresh with real cell states ─────────────────────────────────────


def _row(code="B22402081", qrcode=""):
    return ["MÁY HÀN CO2", code, "TTC-500T", "Xưởng AH6", "B16",
            "Đang hoạt động", "", qrcode, "02/12/2026"]


def test_an_empty_cell_is_planned_for_writing():
    """The reported bug: an empty QRCODE cell was treated as up to date."""
    plan = svc.plan_refresh(
        [(2, _row(qrcode=""))],
        cell_states={2: svc.QR_CELL_EMPTY},
    )

    assert plan[0]["changed"] is True


def test_an_image_cell_is_not_planned():
    plan = svc.plan_refresh(
        [(2, _row(qrcode=""))],
        cell_states={2: svc.QR_CELL_IMAGE},
    )

    assert plan[0]["changed"] is False


def test_a_text_cell_is_planned():
    plan = svc.plan_refresh(
        [(2, _row(qrcode="MMTB|OLD"))],
        cell_states={2: svc.QR_CELL_TEXT},
    )

    assert plan[0]["changed"] is True


def test_a_row_missing_from_the_states_is_treated_as_empty():
    """An unknown cell must be written, not silently skipped."""
    plan = svc.plan_refresh([(2, _row(qrcode=""))], cell_states={})

    assert plan[0]["changed"] is True


def test_without_states_the_text_fallback_is_used():
    """Callers that only have the values array keep the old behaviour."""
    plan = svc.plan_refresh([(2, _row(qrcode="MMTB|OLD"))])

    assert plan[0]["changed"] is True


def test_an_image_cell_is_left_alone_even_after_an_edit():
    """Documents the limit of a refresh: an image cannot be compared.

    The payload embeds the row's fields, but the cell holds a picture, so there
    is nothing to diff. An image cell is therefore treated as up to date; a row
    edited in place is refreshed by re-saving the machine.
    """
    plan = svc.plan_refresh(
        [(2, _row(qrcode=""))],
        cell_states={2: svc.QR_CELL_IMAGE},
    )

    assert plan[0]["changed"] is False


# ── read_qr_cell_states: the API call itself ───────────────────────────────


class _FakeRequest:
    def __init__(self, response):
        self._response = response

    def execute(self):
        return self._response


class _FakeSpreadsheets:
    def __init__(self, response):
        self._response = response
        self.calls = []

    def get(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeRequest(self._response)


class _FakeSheetsService:
    def __init__(self, response):
        self._spreadsheets = _FakeSpreadsheets(response)

    def spreadsheets(self):
        return self._spreadsheets


class _FakeWorksheetRef:
    title = "Trang tính 1"
    spreadsheet = type("S", (), {"id": "sheet-id"})()


def _install(monkeypatch, response):
    service = _FakeSheetsService(response)

    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: service)
    monkeypatch.setattr("app.helpers.get_google_credentials", lambda: object())
    return service


def test_states_are_read_from_the_qrcode_column_only(monkeypatch):
    """Asking for the whole grid would be a huge response for no reason."""
    service = _install(monkeypatch, {"sheets": [{"data": [{"rowData": []}]}]})

    svc.read_qr_cell_states(_FakeWorksheetRef())

    call = service._spreadsheets.calls[0]
    assert call["ranges"] == ["'Trang tính 1'!H:H"]
    assert call["includeGridData"] is True


def test_states_map_row_numbers_to_cell_kinds(monkeypatch):
    response = {
        "sheets": [
            {
                "data": [
                    {
                        "rowData": [
                            {"values": [{"userEnteredValue": {"stringValue": "QRCODE"}}]},
                            {"values": [{"userEnteredValue": {"image": {}}}]},
                            {"values": [{}]},
                            {"values": [{"userEnteredValue": {"stringValue": "MMTB|OLD"}}]},
                        ]
                    }
                ]
            }
        ]
    }
    _install(monkeypatch, response)

    states = svc.read_qr_cell_states(_FakeWorksheetRef())

    assert states[1] == svc.QR_CELL_TEXT
    assert states[2] == svc.QR_CELL_IMAGE
    assert states[3] == svc.QR_CELL_EMPTY
    assert states[4] == svc.QR_CELL_TEXT


def test_a_row_with_no_values_is_empty(monkeypatch):
    response = {"sheets": [{"data": [{"rowData": [{}, {"values": []}]}]}]}
    _install(monkeypatch, response)

    states = svc.read_qr_cell_states(_FakeWorksheetRef())

    assert states[1] == svc.QR_CELL_EMPTY
    assert states[2] == svc.QR_CELL_EMPTY


def test_a_missing_credential_raises(monkeypatch):
    """The caller must be able to report the real reason."""
    monkeypatch.setattr("app.helpers.get_google_credentials", lambda: None)

    with pytest.raises(RuntimeError):
        svc.read_qr_cell_states(_FakeWorksheetRef())


def test_column_letter_matches_the_qrcode_column():
    assert svc._column_letter(svc.QRCODE_COLUMN_INDEX) == "H"
