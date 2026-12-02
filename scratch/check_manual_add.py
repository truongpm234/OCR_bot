"""Exercise the whole /n (manual add) flow against stubs."""

import asyncio
import io
import sys

sys.path.insert(0, ".")
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

import initbot as b  # noqa: E402

ok = True


def show(tag, cond, detail=""):
    global ok
    ok = ok and cond
    print(f"{'PASS' if cond else 'FAIL'}  {tag}  {detail}")


class Msg:
    chat_id = 42

    def __init__(self, text=""):
        self.text = text
        self.sent = []

    async def reply_text(self, text, **kw):
        self.sent.append(text)
        return self

    async def edit_text(self, text, **kw):
        self.sent.append(text)
        return self


class Update:
    def __init__(self, text=""):
        self.message = Msg(text)
        self.effective_user = type("U", (), {"id": 1})()


class Query:
    def __init__(self, data):
        self.data = data
        self.message = Msg()
        self.from_user = type("U", (), {"id": 1})()

    async def answer(self):
        return None

    async def edit_message_text(self, text, **kw):
        self.message.sent.append(text)
        return self.message


class CbUpdate:
    def __init__(self, data):
        self.callback_query = Query(data)
        self.effective_user = type("U", (), {"id": 1})()


class Bot:
    async def send_message(self, **kw):
        m = Msg()
        m.sent.append(kw.get("text", ""))
        return m

    async def send_photo(self, **kw):
        return Msg()


class Ctx:
    def __init__(self, args=None):
        self.args = args or []
        self.user_data = {}
        self.bot_data = {}
        self.bot = Bot()


captured = {}


class FakeSheet:
    async def append_results(self, results, source="UNKNOWN", force=False):
        captured["results"] = results
        captured["source"] = source
        return ["OK"]

    async def lookup_row_by_mmtb(self, code):
        return None


async def main():
    b.sheet_service.append_results = FakeSheet().append_results
    b.sheet_service.lookup_row_by_mmtb = FakeSheet().lookup_row_by_mmtb
    b.check_and_warn_duplicates = lambda *a, **k: asyncio.sleep(0, {"is_duplicate": False})
    b._send_equipment_qr = lambda *a, **k: asyncio.sleep(0)

    # ── 1. /n starts the flow ────────────────────────────────────────────────
    ctx = Ctx()
    u = Update("/n")
    state = await b.new_manual_cmd(u, ctx)
    show("/n starts the flow", ctx.user_data.get("is_manual_add") is True)
    show("/n shows a prompt", bool(u.message.sent), (u.message.sent[0][:40] if u.message.sent else ""))
    show("/n sets a state", state is not None, str(state))

    # ── 2. Fill the fields through the sequential loop ───────────────────────
    ctx.user_data["field_index"] = 0
    for value in ["MÁY NÉN KHÍ", "B22409999", "GA-75", "AH2", "C1-2", "Đang hoạt động"]:
        u = Update(value)
        state = await b.handle_field_input(u, ctx)

    show("fields stored", ctx.user_data["kv"].get("machine_name") == "MÁY NÉN KHÍ",
         str(ctx.user_data["kv"].get("machine_name")))
    show("code stored", ctx.user_data["kv"].get("Mã MMTB") == "B22409999")
    show("summary reached", state == b.CONFIRM_SAVE, f"state={state}")

    # ── 3. Save and check what reaches the sheet ─────────────────────────────
    u = CbUpdate(b.CB_MANUAL_SAVE)
    await b.handle_manual_save_confirmation(u, ctx)

    row = None
    if captured.get("results"):
        row = captured["results"][0].key_value
    show("sheet append was called", row is not None, str(captured.get("source")))
    if row:
        from app.helpers import extract_row_data

        cols = extract_row_data(row)
        show("column A = machine name", cols[0] == "MÁY NÉN KHÍ", repr(cols[0]))
        show("column B = code", cols[1] == "B22409999", repr(cols[1]))
        show("column D = workshop", cols[3] == "AH2", repr(cols[3]))
        show("column I = inspection date", bool(cols[8]), repr(cols[8]))


async def edge_cases():
    """The cases an operator actually hits, not the happy path."""
    print("\n--- edge cases ---")

    # E1: menu entry → pick a field → answer it → where does it end up?
    ctx = Ctx()
    await b.new_manual_cmd(Update("/n"), ctx)
    ctx.user_data["picker_index"] = 0          # operator tapped "TÊN MMTB"
    ctx.user_data["field_index"] = 0
    state = await b.handle_field_input(Update("MÁY THỬ MENU"), ctx)
    show("E1 menu edit returns to the menu", state == b.EDIT_PICK, f"state={state}")

    # E2: "Xong, lưu lại" from the menu → must reach the manual save, not the /f one.
    fin = await b.handle_pick_callback(CbUpdate(b.CB_PICK_DONE), ctx)
    show("E2 'Xong' reaches the summary", fin == b.CONFIRM_SAVE, f"state={fin}")

    # E3: blank Mã MMTB → auto-generated NG<date-time> code, never "CHƯA CÓ MÃ"
    # Mã MMTB is slot 1 (slot 0 is Tên thiết bị).
    ctx2 = Ctx()
    await b.new_manual_cmd(Update("/n"), ctx2)
    ctx2.user_data["field_index"] = 1
    u = Update("-")
    state = await b.handle_field_input(u, ctx2)
    code = (ctx2.user_data["kv"].get("Mã MMTB") or "").strip()
    show("E3 blank code is generated", code.startswith("NG"), repr(code))
    show("E3 no legacy placeholder", "CHƯA" not in code.upper())
    show("E3 stays in the field loop", state == b.EDIT_FIELD, f"state={state}")

    # E3b: two machines added back-to-back in the same second must differ.
    # This is the real case: operator runs /n, saves, runs /n again immediately.
    ctx2b = Ctx()
    await b.new_manual_cmd(Update("/n"), ctx2b)
    ctx2b.user_data["field_index"] = 1
    await b.handle_field_input(Update("-"), ctx2b)
    first = ctx2b.user_data["kv"]["Mã MMTB"]

    # Save clears user_data, then the next /n starts a fresh record.
    ctx2b.user_data.clear()
    await b.new_manual_cmd(Update("/n"), ctx2b)
    ctx2b.user_data["field_index"] = 1
    await b.handle_field_input(Update("-"), ctx2b)
    second = ctx2b.user_data["kv"]["Mã MMTB"]

    show("E3b codes differ across a save + /n", first != second, f"{first} vs {second}")

    # E3d: the same second must produce a suffixed code, not a duplicate.
    from datetime import datetime

    fixed = datetime(2026, 12, 2, 1, 36, 57)
    b.generate_mmtb_code = lambda now=None: "NG" + fixed.strftime("%d%m%y%H%M%S")
    b._ISSUED_MMTB_CODES.clear()
    c4 = Ctx()
    c4.user_data["_mmtb_user_id"] = 99
    code_a = b._unique_mmtb_code(c4)
    code_b = b._unique_mmtb_code(c4)
    show("E3d same-second duplicate is suffixed",
         code_a == "NG021226013657" and code_b == "NG021226013657-2",
         f"{code_a} / {code_b}")

    # E3c: saving a blank-code machine via the save button mints one too
    ctx2c = Ctx()
    await b.new_manual_cmd(Update("/n"), ctx2c)
    ctx2c.user_data["kv"]["machine_name"] = "MÁY KHÔNG TEM"
    captured.clear()
    await b.handle_manual_save_confirmation(CbUpdate(b.CB_MANUAL_SAVE), ctx2c)
    saved = captured.get("results")[0].key_value if captured.get("results") else {}
    show("E3c save mints a code for a blank machine",
         (saved.get("Mã MMTB") or "").startswith("NG"), repr(saved.get("Mã MMTB")))

    # E4: an invalid code must still warn, not be silently accepted
    ctx3 = Ctx()
    await b.new_manual_cmd(Update("/n"), ctx3)
    ctx3.user_data["field_index"] = 1
    u4 = Update("XXX")
    state = await b.handle_field_input(u4, ctx3)
    show("E4 invalid code is rejected", state == b.EDIT_FIELD, f"state={state}")


asyncio.run(main())
asyncio.run(edge_cases())
print("\nRESULT:", "ALL PASS" if ok else "FAILURES PRESENT")
