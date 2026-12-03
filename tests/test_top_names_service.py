"""Tests for the hand-maintained machine-template tab.

The tab exists so the suggestion list costs ten rows to read instead of the
whole equipment sheet. These tests pin the parsing rules — which columns are
read, what happens to blank and duplicate rows, and the ten-row cap — because
those rules are the whole contract between the sheet and the bot.

Everything here runs without Google Sheets: :func:`parse_top_rows` takes the
raw ``get_all_values()`` output as a plain list.
"""

import pytest

from bot.services import top_names_service as svc


def _tab(*rows):
    """Build a raw tab: header row plus ``rows``."""
    return [["TÊN MÁY", "MODEL", "XƯỞNG", "GHI CHÚ"], *rows]


# ── parse_top_rows: the happy path ──────────────────────────────────────────
def test_reads_the_three_columns_and_ignores_the_note_column():
    """Column D is the operator's own notes and must never reach a machine."""
    values = _tab(["Máy hàn HKMG500", "HKMG500", "AH2", "mua 2023"])

    result = svc.parse_top_rows(values)

    assert result == [{"name": "Máy hàn HKMG500", "model": "HKMG500", "workshop": "AH2"}]


def test_header_row_is_not_a_template():
    values = _tab(["Máy hàn HKMG500", "HKMG500", "AH2", ""])

    result = svc.parse_top_rows(values)

    assert len(result) == 1
    assert result[0]["name"] == "Máy hàn HKMG500"


def test_order_is_preserved():
    """The operator's own ordering is the ranking — it is not re-sorted."""
    values = _tab(
        ["Máy C", "M3", "AH2", ""],
        ["Máy A", "M1", "AH2", ""],
        ["Máy B", "M2", "AH2", ""],
    )

    assert [t["name"] for t in svc.parse_top_rows(values)] == ["Máy C", "Máy A", "Máy B"]


# ── parse_top_rows: rows that must be skipped ───────────────────────────────
def test_blank_rows_are_skipped():
    values = _tab(
        ["Máy A", "M1", "AH2", ""],
        ["", "", "", ""],
        ["Máy B", "M2", "AH2", ""],
    )

    assert [t["name"] for t in svc.parse_top_rows(values)] == ["Máy A", "Máy B"]


def test_row_without_a_name_is_skipped():
    """A template with no name has nothing to offer the operator."""
    values = _tab(
        ["", "M1", "AH2", ""],
        ["Máy B", "M2", "AH2", ""],
    )

    assert [t["name"] for t in svc.parse_top_rows(values)] == ["Máy B"]


def test_short_rows_do_not_crash():
    """Google returns ragged rows for trailing empty cells."""
    values = _tab(["Máy A"], ["Máy B", "M2"])

    result = svc.parse_top_rows(values)

    assert result[0] == {"name": "Máy A", "model": "", "workshop": ""}
    assert result[1] == {"name": "Máy B", "model": "M2", "workshop": ""}


def test_empty_tab_yields_nothing():
    assert svc.parse_top_rows([]) == []
    assert svc.parse_top_rows([["TÊN MÁY", "MODEL", "XƯỞNG"]]) == []


# ── parse_top_rows: de-duplication ──────────────────────────────────────────
def test_duplicate_names_keep_the_first_row():
    """The first spelling is the one the operator wrote on purpose."""
    values = _tab(
        ["Máy hàn HKMG500", "HKMG500", "AH2", ""],
        ["Máy hàn HKMG500", "OTHER", "AH3", ""],
    )

    result = svc.parse_top_rows(values)

    assert len(result) == 1
    assert result[0]["model"] == "HKMG500"


def test_duplicates_are_detected_ignoring_case_and_accents():
    """`Máy hàn` and `MAY HAN` are one machine type, not two buttons."""
    values = _tab(
        ["Máy hàn", "M1", "AH2", ""],
        ["MAY HAN", "M2", "AH2", ""],
        ["máy hàn", "M3", "AH2", ""],
    )

    result = svc.parse_top_rows(values)

    assert len(result) == 1
    assert result[0]["name"] == "Máy hàn"


# ── parse_top_rows: the cap ─────────────────────────────────────────────────
def test_at_most_ten_templates():
    values = _tab(*[[f"Máy {i}", f"M{i}", "AH2", ""] for i in range(25)])

    result = svc.parse_top_rows(values)

    assert len(result) == svc.MAX_TEMPLATES == 10
    assert result[0]["name"] == "Máy 0"
    assert result[-1]["name"] == "Máy 9"


def test_the_cap_counts_usable_rows_only():
    """Blank rows must not eat into the ten slots."""
    rows = [["", "", "", ""]] * 5 + [[f"Máy {i}", f"M{i}", "AH2", ""] for i in range(12)]
    values = _tab(*rows)

    assert len(svc.parse_top_rows(values)) == 10


# ── read_top_names: failures are "no templates", never an exception ─────────
def test_read_returns_empty_when_sheets_disabled(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", False)

    assert svc.read_top_names() == []


def test_read_returns_empty_when_no_tab_configured(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_TOP_TAB_NAME", "")

    assert svc.read_top_names() == []


def test_read_returns_empty_when_the_tab_does_not_exist(monkeypatch):
    """The normal state before the operator sets the tab up."""
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_TOP_TAB_NAME", "Danh sách các mẫu máy")

    class _Spreadsheet:
        def worksheet(self, _name):
            raise RuntimeError("WorksheetNotFound")

    class _Client:
        def open(self, _name):
            return _Spreadsheet()

    monkeypatch.setattr(svc, "get_gspread_client", lambda: _Client())

    assert svc.read_top_names() == []


def test_read_returns_empty_when_the_client_is_unavailable(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_TOP_TAB_NAME", "Danh sách các mẫu máy")
    monkeypatch.setattr(svc, "get_gspread_client", lambda: None)

    assert svc.read_top_names() == []


def test_read_parses_the_tab(monkeypatch):
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "GOOGLE_SHEETS_TOP_TAB_NAME", "Danh sách các mẫu máy")

    class _Worksheet:
        def get_all_values(self):
            return _tab(["Máy A", "M1", "AH2", ""])

    class _Spreadsheet:
        def worksheet(self, _name):
            return _Worksheet()

    class _Client:
        def open(self, _name):
            return _Spreadsheet()

    monkeypatch.setattr(svc, "get_gspread_client", lambda: _Client())

    assert svc.read_top_names() == [{"name": "Máy A", "model": "M1", "workshop": "AH2"}]


# ── load_cached: the cache is what makes the list free to show ──────────────
def test_load_cached_reads_once(monkeypatch):
    calls = []

    def _fake_read():
        calls.append(1)
        return [{"name": "Máy A", "model": "M1", "workshop": "AH2"}]

    monkeypatch.setattr(svc, "read_top_names", _fake_read)
    svc.clear_cache()

    first = svc.load_cached()
    second = svc.load_cached()

    assert first == second
    assert len(calls) == 1, "the tab must not be re-read on every prompt"


def test_load_cached_force_rereads(monkeypatch):
    """`/top10 reload` must see an edit without a bot restart."""
    calls = []

    def _fake_read():
        calls.append(1)
        return [{"name": f"Máy {len(calls)}", "model": "", "workshop": ""}]

    monkeypatch.setattr(svc, "read_top_names", _fake_read)
    svc.clear_cache()

    svc.load_cached()
    reloaded = svc.load_cached(force=True)

    assert len(calls) == 2
    assert reloaded[0]["name"] == "Máy 2"


def test_an_empty_result_is_cached_too(monkeypatch):
    """Otherwise a sheet with no tab would be re-read on every single prompt."""
    calls = []

    def _fake_read():
        calls.append(1)
        return []

    monkeypatch.setattr(svc, "read_top_names", _fake_read)
    svc.clear_cache()

    svc.load_cached()
    svc.load_cached()

    assert len(calls) == 1


def test_clear_cache_forces_a_reread(monkeypatch):
    calls = []

    def _fake_read():
        calls.append(1)
        return []

    monkeypatch.setattr(svc, "read_top_names", _fake_read)
    svc.clear_cache()
    svc.load_cached()
    svc.clear_cache()
    svc.load_cached()

    assert len(calls) == 2


# ── template_label: Telegram's 64-byte cap ──────────────────────────────────
def test_label_shows_the_model():
    assert svc.template_label({"name": "Máy A", "model": "M1"}) == "Máy A (M1)"


def test_label_without_a_model_is_just_the_name():
    assert svc.template_label({"name": "Máy A", "model": ""}) == "Máy A"


def test_label_stays_within_telegrams_byte_cap():
    label = svc.template_label({"name": "Máy hàn " * 20, "model": "HKMG500PRO"})

    assert len(label.encode("utf-8")) <= 64
