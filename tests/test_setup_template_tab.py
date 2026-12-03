"""Verify scratch/setup_template_tab.py against a fake spreadsheet.

The script writes to a real Google Sheet, so its logic is checked here with a
stub client instead: creating a missing tab, writing the header, filling the
starter rows, and — the part that matters most — leaving an existing header and
existing data rows untouched when it is run a second time.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scratch import setup_template_tab as script  # noqa: E402


class _Worksheet:
    def __init__(self, values=None):
        self.values = values or []
        self.writes = []

    def get_all_values(self):
        return self.values

    def update(self, values=None, range_name=None):
        self.writes.append((range_name, values))
        # Reflect the write so a second run sees it, like the real sheet does.
        if range_name == "A1":
            self.values = [values] + self.values[1:]
        elif range_name == "A2":
            self.values = self.values[:1] + values


class _Spreadsheet:
    def __init__(self, worksheet=None):
        self.worksheet_obj = worksheet
        self.created = []

    def worksheet(self, _name):
        if self.worksheet_obj is None:
            raise RuntimeError("WorksheetNotFound")
        return self.worksheet_obj

    def add_worksheet(self, title, rows, cols):
        self.created.append((title, rows, cols))
        self.worksheet_obj = _Worksheet()
        return self.worksheet_obj


@pytest.fixture
def fake_sheets(monkeypatch):
    """Point the script at a fake spreadsheet and enable Sheets."""
    state = {"spreadsheet": _Spreadsheet()}

    class _Client:
        def open(self, _name):
            return state["spreadsheet"]

    monkeypatch.setattr(script, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(script.helpers, "get_gspread_client", lambda: _Client())
    return state


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["setup_template_tab.py", *args])
    return script.main()


def test_creates_the_tab_when_missing(fake_sheets, monkeypatch):
    assert _run(monkeypatch) == 0

    created = fake_sheets["spreadsheet"].created
    assert created and created[0][0] == script.GOOGLE_SHEETS_TOP_TAB_NAME


def test_writes_the_header(fake_sheets, monkeypatch):
    _run(monkeypatch)

    writes = fake_sheets["spreadsheet"].worksheet_obj.writes
    assert ("A1", [script.HEADER]) in writes


def test_writes_the_starter_rows(fake_sheets, monkeypatch):
    _run(monkeypatch)

    writes = fake_sheets["spreadsheet"].worksheet_obj.writes
    assert ("A2", script.STARTER_ROWS) in writes


def test_no_starter_rows_flag_writes_only_the_header(fake_sheets, monkeypatch):
    _run(monkeypatch, "--no-starter-rows")

    ranges = [r for r, _v in fake_sheets["spreadsheet"].worksheet_obj.writes]
    assert ranges == ["A1"]


def test_dry_run_writes_nothing(fake_sheets, monkeypatch):
    _run(monkeypatch, "--dry-run")

    assert fake_sheets["spreadsheet"].worksheet_obj is None
    assert fake_sheets["spreadsheet"].created == []


def test_an_existing_header_is_left_alone(fake_sheets, monkeypatch):
    """Re-running must not rewrite a header the operator may have edited."""
    fake_sheets["spreadsheet"].worksheet_obj = _Worksheet(
        [script.HEADER, ["Máy A", "M1", "AH2", ""]]
    )

    _run(monkeypatch)

    assert fake_sheets["spreadsheet"].worksheet_obj.writes == []


def test_existing_data_rows_are_never_overwritten(fake_sheets, monkeypatch):
    """The operator's own list is the whole point — it must survive a re-run."""
    fake_sheets["spreadsheet"].worksheet_obj = _Worksheet(
        [script.HEADER, ["Máy của tôi", "CUSTOM", "AH3", "ghi chú"]]
    )

    _run(monkeypatch)

    assert fake_sheets["spreadsheet"].worksheet_obj.writes == []
    assert fake_sheets["spreadsheet"].worksheet_obj.values[1][0] == "Máy của tôi"


def test_a_missing_header_is_repaired_without_touching_data(fake_sheets, monkeypatch):
    fake_sheets["spreadsheet"].worksheet_obj = _Worksheet(
        [["sai", "tiêu", "đề"], ["Máy A", "M1", "AH2", ""]]
    )

    _run(monkeypatch)

    writes = fake_sheets["spreadsheet"].worksheet_obj.writes
    assert ("A1", [script.HEADER]) in writes
    # Data rows exist, so the starter rows must not be added on top of them.
    assert not any(r == "A2" for r, _v in writes)


def test_sheets_disabled_exits_with_a_clear_message(monkeypatch):
    monkeypatch.setattr(script, "GOOGLE_SHEETS_ENABLED", False)
    monkeypatch.setattr(sys, "argv", ["setup_template_tab.py"])

    with pytest.raises(SystemExit) as exc:
        script.main()

    assert "GOOGLE_SHEETS_CREDENTIALS" in str(exc.value)


def test_an_empty_tab_name_exits(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["setup_template_tab.py", "--tab", ""])

    with pytest.raises(SystemExit) as exc:
        script.main()

    assert "tab name" in str(exc.value).lower()
