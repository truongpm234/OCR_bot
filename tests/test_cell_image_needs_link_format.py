"""A CellImage only lands in a cell that is already a hyperlink cell.

`Range.setValue(CellImage)` in Apps Script succeeds on a cell that already holds
an image, but on a plain empty cell it stores **nothing** and still answers
``ok: true``. The bot therefore reported "✅ Đã tạo lại QR" while the sheet kept
showing an empty cell — the reported bug.

Verified against a live sheet:

* empty cell + ``setValue(image)``            → cell stays empty
* ``hyperlinkDisplayType = LINKED`` + setValue → cell holds the image

The Sheets API v4 has no ``image`` field in ``ExtendedValue`` (a
``batchUpdate`` with ``userEnteredValue.image`` is rejected with
``Unknown name "image"``), so the format step is the only way in.
"""

import pytest

from bot.services import sheet_image_service as sis


class _FakeRequest:
    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error

    def execute(self):
        if self._error:
            raise self._error
        return self._response


class _FakeSpreadsheets:
    def __init__(self, error=None):
        self.bodies = []
        self._error = error

    def batchUpdate(self, spreadsheetId, body):  # noqa: N803 - API spelling
        self.bodies.append({"spreadsheetId": spreadsheetId, "body": body})
        return _FakeRequest({}, self._error)


class _FakeSheets:
    def __init__(self, error=None):
        self._spreadsheets = _FakeSpreadsheets(error)

    def spreadsheets(self):
        return self._spreadsheets


def test_the_cell_is_marked_as_a_hyperlink_first():
    """Without this the image is silently dropped."""
    sheets = _FakeSheets()

    ok = sis._prepare_cell_for_image(
        sheets, spreadsheet_id="ss", sheet_id=0, row_number=5, column_index=7
    )

    assert ok is True
    request = sheets._spreadsheets.bodies[0]["body"]["requests"][0]["repeatCell"]
    assert request["cell"]["userEnteredFormat"]["hyperlinkDisplayType"] == "LINKED"
    assert request["fields"] == "userEnteredFormat.hyperlinkDisplayType"


def test_the_range_targets_exactly_one_cell():
    """A wider range would reformat neighbouring cells."""
    sheets = _FakeSheets()

    sis._prepare_cell_for_image(
        sheets, spreadsheet_id="ss", sheet_id=3, row_number=5, column_index=7
    )

    request = sheets._spreadsheets.bodies[0]["body"]["requests"][0]["repeatCell"]
    assert request["range"] == {
        "sheetId": 3,
        "startRowIndex": 4,      # 1-based row 5 → 0-based index 4
        "endRowIndex": 5,
        "startColumnIndex": 7,   # column H
        "endColumnIndex": 8,
    }


def test_a_format_failure_is_reported_not_raised():
    """The embed is best-effort: a format error must not break the save."""
    sheets = _FakeSheets(error=RuntimeError("quota"))

    ok = sis._prepare_cell_for_image(
        sheets, spreadsheet_id="ss", sheet_id=0, row_number=5, column_index=7
    )

    assert ok is False


def test_embed_prepares_the_cell_before_calling_the_script(monkeypatch):
    """Order matters: the format must be in place when the script writes."""
    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")

    order = []

    monkeypatch.setattr(
        sis,
        "_prepare_target_cell",
        lambda row, col=None: order.append(("prepare", row)) or True,
    )
    monkeypatch.setattr(
        sis,
        "_post_to_apps_script",
        lambda png, row, code: order.append(("post", row)) or "ok",
    )

    status = sis.embed_label_image(b"\x89PNG", 7, "B1")

    assert status == "ok"
    assert order == [("prepare", 7), ("post", 7)]


def test_a_failed_prepare_still_attempts_the_script(monkeypatch):
    """The cell may already be a hyperlink cell from an earlier save."""
    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")

    monkeypatch.setattr(sis, "_prepare_target_cell", lambda row, col=None: False)
    monkeypatch.setattr(sis, "_post_to_apps_script", lambda png, row, code: "ok")

    assert sis.embed_label_image(b"\x89PNG", 7, "B1") == "ok"


def test_prepare_target_cell_resolves_the_configured_tab(monkeypatch):
    """The format must land on the configured tab, not tab 0."""
    seen = {}

    class _Worksheet:
        spreadsheet = type("S", (), {"id": "ss-id"})()
        _properties = {"sheetId": 42}

    monkeypatch.setattr(
        "app.helpers.get_gspread_client",
        lambda: type("C", (), {"open": lambda self, name: object()})(),
    )
    monkeypatch.setattr(
        "app.helpers.get_target_worksheet", lambda ss: _Worksheet()
    )
    monkeypatch.setattr(sis, "_build_services", lambda: (None, _FakeSheets()))

    def _capture(sheets, spreadsheet_id, sheet_id, row_number, column_index):
        seen.update(
            spreadsheet_id=spreadsheet_id,
            sheet_id=sheet_id,
            row_number=row_number,
            column_index=column_index,
        )
        return True

    monkeypatch.setattr(sis, "_prepare_cell_for_image", _capture)

    assert sis._prepare_target_cell(9) is True
    assert seen == {
        "spreadsheet_id": "ss-id",
        "sheet_id": 42,
        "row_number": 9,
        "column_index": sis.EMBED_COLUMN_INDEX,
    }


def test_prepare_target_cell_is_best_effort(monkeypatch):
    """A missing client must not raise into the save flow."""
    monkeypatch.setattr("app.helpers.get_gspread_client", lambda: None)

    assert sis._prepare_target_cell(9) is False
