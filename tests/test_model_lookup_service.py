"""Unit tests for bot.services.model_lookup_service."""

from __future__ import annotations

import threading
import unicodedata

import pytest

from bot.services import model_lookup_service as svc


def _master(*pairs):
    return [{"model": m, "name": n} for m, n in pairs]


@pytest.fixture(autouse=True)
def _reset_cache():
    svc.clear_cache()
    yield
    svc.clear_cache()


# ── Normalization ─────────────────────────────────────────────────────────────


def test_normalize_trims_collapses_spaces_and_lowercases():
    assert svc.normalize_model("  HKMG   500  Pro ") == "hkmg 500 pro"
    assert svc.normalize_model(None) == ""
    assert svc.normalize_model("   \t\n  ") == ""


def test_normalize_preserves_special_chars_and_vietnamese_diacritics():
    assert svc.normalize_model("TTC / 500-T") == "ttc / 500-t"
    nfc = unicodedata.normalize("NFC", "MẪU-Đ1")
    nfd = unicodedata.normalize("NFD", "Mẫu-đ1")
    assert svc.normalize_model(nfc) == svc.normalize_model(nfd) == "mẫu-đ1"
    # 'đ' must not be dropped into 'h-500'
    assert svc.normalize_model("ĐH-500") != svc.normalize_model("H-500")


# ── Parsing master rows ───────────────────────────────────────────────────────


def test_parse_model_master_rows_skips_header_blanks_and_dups_uncapped():
    rows = [["TÊN MÁY", "MODEL", "XƯỞNG", "GHI CHÚ"]]
    rows.append(["", "NO-NAME", "AH2"])
    rows.append(["No Model", "", "AH2"])
    rows.append(["Máy hàn HKMG500", "HKMG500", "AH2"])
    rows.append(["Duplicate Lower", "  hkmg500  ", "AH3"])
    for i in range(15):
        rows.append([f"Máy {i}", f"MOD-{i}", "AH2"])

    parsed = svc.parse_model_master_rows(rows)

    # Header/blanks skipped; the case-variant of HKMG500 is kept (canonical
    # collision, not a byte-identical duplicate).
    assert len(parsed) == 17  # no 10-row cap
    assert parsed[0] == {"model": "HKMG500", "name": "Máy hàn HKMG500"}
    assert parsed[1] == {"model": "hkmg500", "name": "Duplicate Lower"}


# ── Matching: exact, partial, none, diacritics, ranking, cap ──────────────────


def test_find_matches_empty_input():
    master = _master(("HKMG500", "Máy hàn"))
    result = svc.find_matches("   ", master)
    assert result.kind == "empty"
    assert result.exact_entry is None
    assert result.suggestions == []


def test_find_matches_exact_match_case_space_and_special_chars():
    master = _master(
        ("TTC-500T / A", "Máy hàn CO2 Tân Thành"),
        ("HKMG500", "Máy hàn Mig"),
    )
    kind, exact, partial = svc.find_matches("  ttc-500t  /  a ", master)
    assert kind == "exact"
    assert exact == {"model": "TTC-500T / A", "name": "Máy hàn CO2 Tân Thành"}
    assert partial == []


def test_find_matches_exact_ignores_separator_differences():
    master = _master(("AB-123", "Máy A"), ("HKMG500", "Máy hàn Mig"))
    kind, exact, partial = svc.find_matches("ab 123", master)
    assert kind == "exact"
    assert exact == {"model": "AB-123", "name": "Máy A"}
    assert partial == []


def test_find_matches_exact_with_vietnamese_diacritics_nfd_vs_nfc():
    master = _master((unicodedata.normalize("NFC", "Mẫu-Đ1"), "Máy đục lỗ"))
    nfd_input = unicodedata.normalize("NFD", "mẫu-đ1")

    kind, exact, partial = svc.find_matches(nfd_input, master)
    assert kind == "exact"
    assert exact["name"] == "Máy đục lỗ"
    assert partial == []


def test_find_matches_bidirectional_contains_and_ranking():
    master = _master(
        ("MY-HKMG-OLD", "Máy cũ"),          # tier 2: input in key
        ("HKMG500PRO", "Máy hàn Pro"),       # tier 0: key starts with input (len diff 6)
        ("HKMG500", "Máy hàn 500"),          # tier 0: key starts with input (len diff 3)
        ("HK", "Máy mini"),                  # tier 1: input starts with key
        ("OTHER", "Máy khác"),               # no match
    )
    kind, exact, partial = svc.find_matches("HKMG", master)
    assert kind == "partial"
    assert exact is None
    assert [e["model"] for e in partial] == [
        "HKMG500",
        "HKMG500PRO",
        "HK",
        "MY-HKMG-OLD",
    ]


def test_find_matches_reverse_contains_when_input_is_longer_than_key():
    master = _master(
        ("CM500", "Máy hàn Ehave CM500"),
        ("500", "Máy 500 chung"),
    )
    kind, _exact, partial = svc.find_matches("NEW-CM500-V2", master)
    assert kind == "partial"
    assert [e["model"] for e in partial] == ["CM500", "500"]


def test_find_matches_caps_results_and_rejects_tiny_input():
    master = _master(*[(f"MOD-{i:02d}", f"Máy {i}") for i in range(25)])
    tiny = svc.find_matches("M", master)
    assert tiny.kind == "none"
    assert tiny.suggestions == []

    kind, _exact, partial = svc.find_matches("MOD", master)
    assert kind == "partial"
    assert len(partial) == svc.MAX_MODEL_MATCHES == 10


def test_find_matches_no_match():
    master = _master(("HKMG500", "Máy hàn"))
    result = svc.find_matches("UNKNOWN-999", master)
    assert result.kind == "none"
    assert result.exact_entry is None
    assert result.suggestions == []


# ── Keyboard & Callback data ──────────────────────────────────────────────────


def test_keyboard_callback_data_under_64_bytes_and_has_add_button():
    long_model = "MÁY-HÀN-TỰ-ĐỘNG-SIÊU-DÀI-" + "X" * 60
    suggestions = [{"model": long_model, "name": "Tên rất dài " * 5}]
    rows = svc.build_model_keyboard(suggestions, long_model, seq=3)

    for row in rows:
        for _label, cb in row:
            assert len(cb.encode("utf-8")) <= 64

    labels = [lbl for row in rows for lbl, _ in row]
    assert any("Thêm model" in lbl for lbl in labels)
    assert svc.parse_model_callback(rows[0][0][1]) == ("pick", 3, 0)
    assert svc.parse_model_callback(rows[1][0][1]) == ("add", 3, -1)


# ── Google Sheet index 1 read / write / dedup / concurrency / error handling ──


def test_append_model_writes_to_worksheet_index_1_and_updates_cache(monkeypatch):
    sheet_rows = [["TÊN MÁY", "MODEL", "XƯỞNG", "GHI CHÚ"], ["Máy A", "M-1"]]
    seen_indexes = []

    class _Worksheet:
        def get_all_values(self):
            return list(sheet_rows)

        def append_row(self, row, **kwargs):
            sheet_rows.append(list(row))

    class _Spreadsheet:
        def get_worksheet(self, idx):
            seen_indexes.append(idx)
            return _Worksheet() if idx == 1 else None

    class _Client:
        def open(self, _name):
            return _Spreadsheet()

    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: _Client())

    # Prime cache first
    initial = svc.load_cached()
    assert initial == [{"model": "M-1", "name": "Máy A"}]

    res = svc.append_model("  M-2  ", "  Máy B  ")
    assert res["saved"] is True
    assert seen_indexes == [1, 1]
    assert sheet_rows[-1] == ["Máy B", "M-2"]

    # Immediately searchable in cache without restarting
    assert {"model": "M-2", "name": "Máy B"} in svc.load_cached()


def test_append_model_prevents_duplicates_on_recheck(monkeypatch):
    sheet_rows = [["TÊN MÁY", "MODEL"], ["Máy A", "HKMG-500"]]
    appends = []

    class _Worksheet:
        def get_all_values(self):
            return list(sheet_rows)

        def append_row(self, row, **kwargs):
            appends.append(row)
            sheet_rows.append(list(row))

    class _Spreadsheet:
        def get_worksheet(self, idx):
            return _Worksheet() if idx == 1 else None

    class _Client:
        def open(self, _name):
            return _Spreadsheet()

    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: _Client())

    res = svc.append_model("  hkmg-500 ", "Tên khác")
    assert res["saved"] is False
    assert res["duplicate"] is True
    assert appends == []

    # Same letters/digits with a different separator must not create a row.
    res2 = svc.append_model("HKMG500", "Tên khác nữa")
    assert res2["saved"] is False
    assert res2["duplicate"] is True
    assert res2["existing"]["model"] == "HKMG-500"
    assert appends == []


def test_append_model_concurrent_users_do_not_create_duplicate_rows(monkeypatch):
    sheet_rows = [["TÊN MÁY", "MODEL"]]

    class _Worksheet:
        def get_all_values(self):
            return list(sheet_rows)

        def append_row(self, row, **kwargs):
            sheet_rows.append(list(row))

    class _Spreadsheet:
        def get_worksheet(self, idx):
            return _Worksheet() if idx == 1 else None

    class _Client:
        def open(self, _name):
            return _Spreadsheet()

    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: _Client())

    results = []
    barrier = threading.Barrier(2)

    def _worker(name):
        barrier.wait()
        results.append(svc.append_model("NEW-500", name))

    t1 = threading.Thread(target=_worker, args=("Máy 1",))
    t2 = threading.Thread(target=_worker, args=("Máy 2",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(sheet_rows) == 2  # header + exactly 1 appended row
    assert sum(1 for r in results if r.get("saved")) == 1
    assert sum(1 for r in results if r.get("duplicate")) == 1


def test_append_model_api_error_returns_gracefully(monkeypatch):
    class _Worksheet:
        def get_all_values(self):
            raise RuntimeError("503 Service Unavailable")

    class _Spreadsheet:
        def get_worksheet(self, idx):
            return _Worksheet()

    class _Client:
        def open(self, _name):
            return _Spreadsheet()

    monkeypatch.setattr(svc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(svc, "get_gspread_client", lambda: _Client())

    res = svc.append_model("M-ERR", "Máy lỗi")
    assert res["saved"] is False
    assert res["duplicate"] is False
    assert "503" in res["error"]
