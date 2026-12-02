"""End-to-end smoke check for the "no plate" option on Mã MMTB.

Verifies the ways an operator can end up with CHƯA CÓ MÃ, and that the
placeholder behaves correctly downstream (dedup, QR link, sheet column).

    python scratch/check_no_code_option.py
"""

import asyncio
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = [], []


def check(label, condition, detail=""):
    (PASS if condition else FAIL).append(label)
    mark = "OK  " if condition else "FAIL"
    print(f"  [{mark}] {label}" + (f"  -> {detail}" if detail and not condition else ""))


class _User:
    id = 42
    first_name = "Tester"


class _Message:
    def __init__(self):
        self.chat_id = 1
        self.sent = []
        self.text = ""

    async def reply_text(self, text, **kw):
        self.sent.append(text)


class _Update:
    def __init__(self, text=""):
        self.message = _Message()
        self.effective_user = _User()
        self.callback_query = None
        self.message.text = text


class _Query:
    def __init__(self, data):
        self.data = data
        self.from_user = _User()
        self.message = _Message()
        self.edited = []

    async def answer(self):
        pass

    async def edit_message_text(self, text="", **kw):
        self.edited.append(text)


class _CallbackUpdate:
    def __init__(self, data):
        self.callback_query = _Query(data)
        self.effective_user = _User()
        self.message = None


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id=None, text="", **kw):
        self.sent.append(text)


class _Context:
    def __init__(self):
        self.user_data = {}
        self.bot = _Bot()


def main():
    import initbot
    from app.helpers import build_qr_lookup_url, extract_row_data
    from bot.services.text_utils import is_dedup_exempt

    print("\n=== 1. The placeholder constant ===")
    check("NO_CODE_PLACEHOLDER == 'CHƯA CÓ MÃ'", initbot.NO_CODE_PLACEHOLDER == "CHƯA CÓ MÃ")
    check("CB_MMTB_BLANK defined", initbot.CB_MMTB_BLANK == "mmtb_warn:blank")

    print("\n=== 2. Downstream behaviour of the placeholder ===")
    check("không bị chặn trùng", is_dedup_exempt(initbot.NO_CODE_PLACEHOLDER))
    check("không tạo link QR", build_qr_lookup_url(initbot.NO_CODE_PLACEHOLDER) == "")
    row = extract_row_data(
        {"machine_name": "MÁY KHÔNG TEM", "Mã MMTB": initbot.NO_CODE_PLACEHOLDER}
    )
    check("cột B = CHƯA CÓ MÃ", row[1] == initbot.NO_CODE_PLACEHOLDER, row)
    check("cột H (QRCODE) trống", row[7] == "", row)

    print("\n=== 3. Way 1: bấm nút 'Để trống' trên màn cảnh báo ===")
    ctx = _Context()
    ctx.user_data["kv"] = {"machine_name": "MÁY KHÔNG TEM", "Mã MMTB": "B2240"}
    ctx.user_data["mmtb_warn_source"] = "TELEGRAM_MANUAL"

    saved = {}

    async def _fake_save(query, context, source, force_dup=False):
        saved["kv"] = dict(context.user_data.get("kv") or {})
        saved["edited"] = set(context.user_data.get(initbot.EDITED_KEYS) or set())
        return initbot.CONFIRM_SAVE

    original = initbot._run_duplication_check_and_save
    initbot._run_duplication_check_and_save = _fake_save
    try:
        asyncio.run(
            initbot.handle_mmtb_warn_callback(_CallbackUpdate(initbot.CB_MMTB_BLANK), ctx)
        )
    finally:
        initbot._run_duplication_check_and_save = original

    check(
        "kv['Mã MMTB'] = CHƯA CÓ MÃ",
        saved.get("kv", {}).get("Mã MMTB") == initbot.NO_CODE_PLACEHOLDER,
        saved,
    )
    check("cột B được đánh dấu đã sửa", "Mã MMTB" in saved.get("edited", set()), saved.get("edited"))

    print("\n=== 4. Way 2: gõ '-' ở bước Mã MMTB ===")
    ctx = _Context()
    asyncio.run(initbot.new_manual_cmd(_Update("/n"), ctx))
    ctx.user_data["field_index"] = 1
    asyncio.run(initbot.handle_field_input(_Update("-"), ctx))
    check(
        "kv['Mã MMTB'] = CHƯA CÓ MÃ",
        ctx.user_data["kv"].get("Mã MMTB") == initbot.NO_CODE_PLACEHOLDER,
        ctx.user_data["kv"],
    )

    print("\n=== 5. Way 3: bấm 'Giữ nguyên' khi mã trống ===")
    ctx = _Context()
    asyncio.run(initbot.new_manual_cmd(_Update("/n"), ctx))
    ctx.user_data["field_index"] = 1
    ctx.user_data["kv"] = {"machine_name": "MÁY KHÔNG TEM"}
    asyncio.run(initbot.handle_edit_keep_callback(_CallbackUpdate("edit:keep"), ctx))
    check(
        "kv['Mã MMTB'] = CHƯA CÓ MÃ",
        ctx.user_data["kv"].get("Mã MMTB") == initbot.NO_CODE_PLACEHOLDER,
        ctx.user_data["kv"],
    )

    return _part_two(initbot)


def _part_two(initbot):
    print("\n=== 6. Way 4: lưu thẳng khi mã trống (validation lúc lưu) ===")
    ctx = _Context()
    asyncio.run(initbot.new_manual_cmd(_Update("/n"), ctx))
    ctx.user_data["kv"] = {"machine_name": "MÁY KHÔNG TEM"}
    captured = {}

    async def _fake_append(results, source, force=False):
        captured["kv"] = dict(results[0].key_value)
        return ["OK"]

    async def _no_qr(*a, **k):
        return None

    orig_append = initbot.sheet_service.append_results
    orig_qr = initbot._send_equipment_qr
    initbot.sheet_service.append_results = _fake_append
    initbot._send_equipment_qr = _no_qr
    try:
        asyncio.run(
            initbot.handle_manual_save_confirmation(
                _CallbackUpdate(initbot.CB_MANUAL_SAVE), ctx
            )
        )
    finally:
        initbot.sheet_service.append_results = orig_append
        initbot._send_equipment_qr = orig_qr

    check(
        "lưu với CHƯA CÓ MÃ",
        captured.get("kv", {}).get("Mã MMTB") == initbot.NO_CODE_PLACEHOLDER,
        captured,
    )

    print("\n=== 7. Wiring: nút hiện ở đúng chỗ ===")
    src = inspect.getsource(initbot)
    check("nút có trên màn cảnh báo", "CB_MMTB_BLANK" in src.split("warning_text = (")[1][:1200])
    check("nút có trên prompt Mã MMTB", "Máy không có tem" in src)

    edit_field = src.split("EDIT_FIELD: [")[1].split("],")[0]
    edit_pick = src.split("EDIT_PICK: [")[1].split("],")[0]
    mmtb_warn = src.split("MMTB_WARN: [")[1].split("],")[0]
    check("handler ở EDIT_FIELD", "CB_MMTB_BLANK" in edit_field)
    check("handler ở EDIT_PICK", "CB_MMTB_BLANK" in edit_pick)
    check("handler ở MMTB_WARN", "CB_MMTB_BLANK" in mmtb_warn)

    print("\n=== 8. Không còn sinh mã NG... ===")
    check("_unique_mmtb_code đã gỡ", not hasattr(initbot, "_unique_mmtb_code"))
    check("_ISSUED_MMTB_CODES đã gỡ", not hasattr(initbot, "_ISSUED_MMTB_CODES"))
    check("không còn import generate_mmtb_code", "generate_mmtb_code" not in src)

    print("\n" + "=" * 60)
    print(f"RESULT: {len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        for name in FAIL:
            print(f"  FAILED: {name}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
