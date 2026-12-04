"""Verify scratch/export_top_templates.py: the file it writes and the pause.

The script reads a real Google Sheet, so its logic is checked here with the
reader stubbed out. Two behaviours matter to the operator:

* **The window must not vanish.** A double-clicked script used to close the
  moment it finished, so the table could not be read or copied.
* **A file must be written.** Copying a table out of a console is painful; the
  script writes a spreadsheet instead.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scratch import export_top_templates as script  # noqa: E402

RECORDS = [
    {"name": "Máy A", "model": "M1"},
    {"name": "Máy A", "model": "M1"},
    {"name": "Máy B", "model": "M2"},
]


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["export_top_templates.py", *args])
    return script.main()


@pytest.fixture
def stubbed(monkeypatch):
    """Stub the sheet read and the pause so the test never blocks."""
    monkeypatch.setattr(script.template_ranking_service, "read_sheet_records", lambda: RECORDS)
    paused = {"count": 0}
    monkeypatch.setattr(script, "_pause", lambda: paused.__setitem__("count", paused["count"] + 1))
    return paused


# ── The pause ───────────────────────────────────────────────────────────────
def test_the_window_waits_for_enter_by_default(stubbed, tmp_path, monkeypatch):
    """Without this the console closes and the output is unreadable."""
    monkeypatch.setattr(script, "DEFAULT_OUT", tmp_path / "out.xlsx")

    assert _run(monkeypatch, "--out", str(tmp_path / "out.xlsx")) == 0
    assert stubbed["count"] == 1


def test_no_pause_skips_the_wait(stubbed, tmp_path, monkeypatch):
    """A scheduled run must not block on stdin."""
    assert _run(monkeypatch, "--out", str(tmp_path / "out.xlsx"), "--no-pause") == 0
    assert stubbed["count"] == 0


def test_the_pause_survives_a_closed_stdin(monkeypatch):
    """`input` raises when stdin is not a terminal; that must not crash."""

    def _boom(*a, **k):
        raise EOFError

    monkeypatch.setattr("builtins.input", _boom)

    script._pause()  # must not raise


# ── The spreadsheet ─────────────────────────────────────────────────────────
def test_a_spreadsheet_is_written_by_default(stubbed, tmp_path, monkeypatch):
    out = tmp_path / "top.xlsx"

    assert _run(monkeypatch, "--out", str(out), "--no-pause") == 0
    assert out.exists(), "the operator needs a file to copy from"


def test_the_spreadsheet_has_the_template_tabs_columns(stubbed, tmp_path, monkeypatch):
    """A paste must land in the right columns without reordering."""
    out = tmp_path / "top.xlsx"

    _run(monkeypatch, "--out", str(out), "--no-pause")

    from openpyxl import load_workbook

    rows = list(load_workbook(out).active.iter_rows(values_only=True))
    assert list(rows[0]) == script.EXCEL_HEADER
    assert rows[1][0] == "Máy A"
    assert rows[1][1] == "M1"


def test_the_spreadsheet_holds_every_ranked_row(stubbed, tmp_path, monkeypatch):
    out = tmp_path / "top.xlsx"

    _run(monkeypatch, "--out", str(out), "--no-pause")

    from openpyxl import load_workbook

    rows = list(load_workbook(out).active.iter_rows(values_only=True))
    assert len(rows) == 3, "header + two machine types"


def test_no_excel_writes_nothing(stubbed, tmp_path, monkeypatch):
    out = tmp_path / "top.xlsx"

    assert _run(monkeypatch, "--out", str(out), "--no-pause", "--no-excel") == 0
    assert not out.exists()


def test_the_limit_is_passed_through(stubbed, tmp_path, monkeypatch):
    out = tmp_path / "top.xlsx"

    _run(monkeypatch, "--out", str(out), "--no-pause", "--limit", "1")

    from openpyxl import load_workbook

    rows = list(load_workbook(out).active.iter_rows(values_only=True))
    assert len(rows) == 2, "header + one machine type"


def test_write_excel_falls_back_to_csv_without_openpyxl(monkeypatch, tmp_path):
    """A deployment without openpyxl still gets a file it can open."""
    import builtins

    real_import = builtins.__import__

    def _no_openpyxl(name, *a, **k):
        if name.startswith("openpyxl"):
            raise ImportError("no openpyxl")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", _no_openpyxl)

    written = script.write_excel(
        [{"name": "Máy A", "model": "M1", "count": 2}], tmp_path / "top.xlsx"
    )

    assert written.suffix == ".csv"
    assert written.exists()
    assert "Máy A" in written.read_text(encoding="utf-8-sig")


# ── Failure paths ───────────────────────────────────────────────────────────
def test_an_unreadable_sheet_exits_nonzero_and_still_pauses(monkeypatch):
    def _boom():
        raise RuntimeError("no credentials")

    monkeypatch.setattr(script.template_ranking_service, "read_sheet_records", _boom)
    paused = {"count": 0}
    monkeypatch.setattr(script, "_pause", lambda: paused.__setitem__("count", paused["count"] + 1))

    assert _run(monkeypatch) == 1
    assert paused["count"] == 1, "the reason must stay on screen"


def test_an_empty_sheet_exits_nonzero(monkeypatch):
    monkeypatch.setattr(script.template_ranking_service, "read_sheet_records", lambda: [])
    monkeypatch.setattr(script, "_pause", lambda: None)

    assert _run(monkeypatch, "--no-pause") == 1
