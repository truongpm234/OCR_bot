"""End-to-end check: two untagged machines must get their own label image.

Reproduces the reported bug against a fake worksheet:

    save "MÁY KHÔNG TEM 1" (CHƯA CÓ MÃ)  -> row 2
    save "MÁY KHÔNG TEM 2" (CHƯA CÓ MÃ)  -> row 3

Before the fix both embeds targeted row 2, so the second machine's card
overwrote the first one's. Also checks that a blank field leaves an empty cell
instead of a dash.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import helpers
from app.schemas import OCRResult
from bot.services import label_service as ls

HEADERS = list(helpers.SHEET_HEADERS_FULL)
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


class FakeWorksheet:
    def __init__(self, rows=None):
        self.rows = [list(r) for r in (rows or [])]
        self.appended = []

    def get_all_values(self):
        return [list(r) for r in self.rows]

    def append_rows(self, rows, table_range=None):
        for row in rows:
            self.appended.append(list(row))
            self.rows.append(list(row))
        return {"tableRange": f"A1:H{max(len(self.rows), 1)}"}

    def add_cols(self, n):
        return {}


class FakeSpreadsheet:
    def __init__(self, ws):
        self.ws = ws

    def get_worksheet(self, index):
        return self.ws

    def worksheet(self, name):
        return self.ws


class FakeClient:
    def __init__(self, ws):
        self.ws = ws

    def open(self, name):
        return FakeSpreadsheet(self.ws)


def make(code, name):
    return OCRResult(markdown="", key_value={"machine_name": name, "Mã MMTB": code})


def main():
    ws = FakeWorksheet([HEADERS])
    helpers.GOOGLE_SHEETS_ENABLED = True
    helpers.GOOGLE_SHEETS_DEDUP_ENABLED = True
    helpers.get_gspread_client = lambda: FakeClient(ws)

    # ── Machine 1 ─────────────────────────────────────────────────────────
    helpers.append_results_to_sheet_sync([make("CHƯA CÓ MÃ", "MÁY KHÔNG TEM 1")], "T")
    rows1 = helpers.last_append_rows()
    check("machine 1 appended to row 2", rows1 == [2], str(rows1))

    found1 = helpers.lookup_row_by_mmtb_sync("CHƯA CÓ MÃ", row_hint=rows1[0])
    check("machine 1 resolves to its own row", found1["row_index"] == 2,
          f"row={found1['row_index']}")
    check("machine 1 name matches", found1["kv"]["machine_name"] == "MÁY KHÔNG TEM 1",
          found1["kv"]["machine_name"])

    # ── Machine 2 (the bug: used to resolve to row 2 as well) ─────────────
    helpers.append_results_to_sheet_sync([make("CHƯA CÓ MÃ", "MÁY KHÔNG TEM 2")], "T")
    rows2 = helpers.last_append_rows()
    check("machine 2 appended to row 3", rows2 == [3], str(rows2))

    found2 = helpers.lookup_row_by_mmtb_sync("CHƯA CÓ MÃ", row_hint=rows2[0])
    check("machine 2 resolves to its OWN row", found2["row_index"] == 3,
          f"row={found2['row_index']}")
    check("machine 2 name matches", found2["kv"]["machine_name"] == "MÁY KHÔNG TEM 2",
          found2["kv"]["machine_name"])
    check("the two machines do not share a row",
          found1["row_index"] != found2["row_index"],
          f"{found1['row_index']} vs {found2['row_index']}")

    # ── Blank fields leave an empty cell ──────────────────────────────────
    values = dict(ls._label_values({"machine_name": "MÁY HÀN", "Mã MMTB": "B22402382"}))
    check("blank MODEL is empty", values["MODEL"] == "", repr(values["MODEL"]))
    check("blank XƯỞNG is empty", values["XƯỞNG"] == "", repr(values["XƯỞNG"]))
    check("blank VỊ TRÍ is empty", values["VỊ TRÍ"] == "", repr(values["VỊ TRÍ"]))
    check("blank TRẠNG THÁI is empty", values["TRẠNG THÁI"] == "",
          repr(values["TRẠNG THÁI"]))
    check("no dash anywhere", all(v != "—" for v in values.values()), str(values))

    # ── A fully blank record still renders ────────────────────────────────
    buf = ls.build_label_image({"Mã MMTB": "CHƯA CÓ MÃ"}, "")
    check("label renders with every field blank", buf is not None)
    check("output is a PNG", buf.getvalue()[:4] == b"\x89PNG")

    # ── A real code is unaffected ─────────────────────────────────────────
    helpers.append_results_to_sheet_sync([make("B22402081", "MÁY THẬT")], "T")
    rows3 = helpers.last_append_rows()
    found3 = helpers.lookup_row_by_mmtb_sync("B22402081", row_hint=rows3[0])
    check("real code still resolves", found3["row_index"] == 4,
          f"row={found3['row_index']}")

    print()
    passed = sum(1 for r in results if r)
    print(f"RESULT: {passed} passed, {len(results) - passed} failed")
    if passed == len(results):
        print("ALL PASS")
    return 0 if passed == len(results) else 1


sys.exit(asyncio.run(asyncio.to_thread(main)))
