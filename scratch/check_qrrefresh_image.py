"""End-to-end check for /qrrefresh: the cell must receive an IMAGE, not text.

Reproduces the reported bug:

    /qrrefresh  ->  column H became
                    "MMTB|Máy hàn Mig, Pro 500 Ampe HKMIG500PRO, Hồng|CHƯA CÓ MÃ|—|..."

After the fix the cell receives the label PNG, exactly like a normal save.
Also checks the scope picker: no argument must ask before doing anything.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.services import qr_refresh_service as svc
from bot.services import sheet_image_service

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


HEADER = [
    "TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG", "VỊ TRÍ",
    "TRẠNG THÁI", "NOTE", "QRCODE", "NGÀY KIỂM TRA",
]

# The exact row from the bug report.
BROKEN = [
    "Máy hàn Mig, Pro 500 Ampe HKMIG500PRO, Hồng",
    "CHƯA CÓ MÃ",
    "—", "—", "—", "—", "",
    "MMTB|Máy hàn Mig, Pro 500 Ampe HKMIG500PRO, Hồng|CHƯA CÓ MÃ|—|—|—|—|02/12/2026",
    "02/12/2026",
]


class FakeWorksheet:
    def __init__(self, values):
        self._values = [list(r) for r in values]

    def get_all_values(self):
        return self._values


class FakeSpreadsheet:
    def __init__(self, ws):
        self.ws = ws

    def worksheet(self, _name):
        return self.ws


class FakeClient:
    def __init__(self, ws):
        self.ws = ws

    def open(self, _name):
        return FakeSpreadsheet(self.ws)


def main():
    ws = FakeWorksheet([HEADER, BROKEN])
    svc.GOOGLE_SHEETS_ENABLED = True
    svc.get_gspread_client = lambda: FakeClient(ws)
    svc.get_target_worksheet = lambda _ss: ws

    embeds = []

    def _embed(png_bytes, row_number, code="", column_index=None):
        embeds.append({"row": row_number, "code": code, "png": png_bytes})
        # A CellImage reads back as "" from get_all_values().
        ws._values[row_number - 1][svc.QRCODE_COLUMN_INDEX] = ""
        return "ok"

    sheet_image_service.EMBED_ENABLED = True
    sheet_image_service.embed_label_image = _embed

    # ── The plan sees the text cell as stale ──────────────────────────────
    plan = svc.plan_refresh([(2, BROKEN)])
    check("text cell is detected as stale", plan[0]["changed"] is True)

    # ── The refresh embeds an image ───────────────────────────────────────
    summary = svc.refresh_qr_cells_sync()

    check("one row updated", summary["updated"] == 1, str(summary))
    check("no error", not summary["error"], str(summary["error"]))
    check("embed was called once", len(embeds) == 1, str(len(embeds)))

    if embeds:
        png = embeds[0]["png"]
        check("payload is a PNG, not text", png[:8] == b"\x89PNG\r\n\x1a\n",
              repr(png[:20]))
        check("PNG is not the MMTB| string", not png.startswith(b"MMTB|"))
        check("targets the right row", embeds[0]["row"] == 2, str(embeds[0]["row"]))
        check("carries the code", embeds[0]["code"] == "CHƯA CÓ MÃ",
              embeds[0]["code"])

    # ── A second run must not re-embed (the cell is now an image) ─────────
    embeds.clear()
    summary2 = svc.refresh_qr_cells_sync()
    check("second run finds nothing to do", summary2["updated"] == 0, str(summary2))
    check("second run embeds nothing", embeds == [], str(embeds))

    # ── A real code still refreshes ───────────────────────────────────────
    ws._values = [
        HEADER,
        ["MÁY HÀN", "B22402081", "CM-500", "AH2", "A23", "Đang hoạt động", "",
         "MMTB|OLD", "02/12/2026"],
    ]
    embeds.clear()
    summary3 = svc.refresh_qr_cells_sync("B22402081")
    check("real code refreshes", summary3["updated"] == 1, str(summary3))
    check("real code embeds an image", len(embeds) == 1 and
          embeds[0]["png"][:4] == b"\x89PNG", str(len(embeds)))

    # ── Scope picker: no argument must ask first ──────────────────────────
    import initbot

    calls = []

    async def fake_refresh(only_code=None):
        calls.append(only_code)
        return {"scanned": 0, "updated": 0, "unchanged": 0, "failed": 0,
                "codes": [], "error": None}

    initbot.sheet_service.refresh_qr_cells = fake_refresh

    class Msg:
        chat_id = 1
        message_id = 1

        def __init__(self):
            self.sent = []
            self.from_user = type("U", (), {"id": 1})()

        async def reply_text(self, text, **kw):
            self.sent.append(text)
            return self

    class Upd:
        def __init__(self):
            self.message = Msg()
            self.effective_user = type("U", (), {"id": 1})()

    class Ctx:
        args = []
        user_data = {}
        bot_data = {}

    upd = Upd()
    asyncio.run(initbot.qrrefresh_cmd(upd, Ctx()))
    check("/qrrefresh asks before running", calls == [], str(calls))
    check("picker offers both scopes",
          any("Tất cả dòng" in t for t in upd.message.sent) and
          any("Một máy" in t for t in upd.message.sent),
          str(upd.message.sent))

    print()
    passed = sum(1 for r in results if r)
    print(f"RESULT: {passed} passed, {len(results) - passed} failed")
    if passed == len(results):
        print("ALL PASS")
    return 0 if passed == len(results) else 1


sys.exit(main())
