"""End-to-end smoke check for the two features added in this change.

Runs against the real modules (no mocks) so a wiring mistake — a handler that
was never registered, a callback prefix that does not match — shows up here
instead of in Telegram, where a dropped callback is silent.

    python scratch/check_name_and_qrrefresh.py
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = [], []


def check(label, condition, detail=""):
    (PASS if condition else FAIL).append(label)
    mark = "OK  " if condition else "FAIL"
    print(f"  [{mark}] {label}" + (f"  -> {detail}" if detail and not condition else ""))


def main():
    print("\n=== 1. Name suggestions: ranking ===")
    from bot.services import name_suggestion_service as ns

    records = [
        {"name": "MÁY HÀN CO2", "model": "TTC-500T"},
        {"name": "MÁY HÀN CO2", "model": "TTC-500T"},
        {"name": "MÁY HÀN CO2", "model": "MZ-1000"},
        {"name": "MÁY TIỆN CNC", "model": "HAAS ST-10"},
        {"name": "máy hàn co2", "model": "TTC-500T"},
        {"name": "—", "model": ""},
    ]
    suggestions = ns.collect_name_suggestions(records)
    check("gộp tên trùng (case/accents)", len(suggestions) == 2, suggestions)
    check("tên dùng nhiều nhất đứng đầu", suggestions[0]["name"] == "MÁY HÀN CO2")
    check("đếm đúng số lần", suggestions[0]["count"] == 4, suggestions[0])
    check("model phổ biến nhất", suggestions[0]["model"] == "TTC-500T")
    check("bỏ qua ô tên trống", all(s["name"] != "—" for s in suggestions))

    print("\n=== 2. Name suggestions: keyboard ===")
    rows = ns.build_name_keyboard(suggestions)
    check("có nút cho mỗi gợi ý + nút nhập tay", len(rows) == len(suggestions) + 1)
    check("nút cuối là 'Nhập tên khác'", rows[-1][0][1] == "name:new")
    check(
        "mọi callback <= 64 byte",
        all(len(d.encode()) <= 64 for r in rows for _l, d in r),
    )
    check(
        "mọi nhãn <= 64 byte",
        all(len(l.encode()) <= 64 for r in rows for l, _d in r),
    )

    long_name = {"name": "MÁY HÀN CO2 TÂN THÀNH " * 4, "model": "TTC-500T-SIEU-DAI"}
    long_label = ns.suggestion_label(long_name)
    check("nhãn tên dài vẫn <= 64 byte", len(long_label.encode()) <= 64, long_label)

    print("\n=== 3. Name suggestions: callback parsing ===")
    check("name:0 -> pick 0", ns.parse_name_target("name:0") == ("pick", 0))
    check("name:new -> new", ns.parse_name_target("name:new") == ("new", -1))
    check("rác -> invalid", ns.parse_name_target("name:xx") == ("invalid", -1))
    check("index cũ -> None", ns.resolve_suggestion(suggestions, 99) is None)

    print("\n=== 4. QR refresh: payload from row ===")
    from bot.services import qr_refresh_service as qr

    row = [
        "MÁY HÀN CO2", "B22402081", "TTC-500T", "Xưởng AH2",
        "A23", "Đang hoạt động", "", "MMTB|OLD|STALE", "01/12/2026",
    ]
    payload = qr.build_payload_from_row(row)
    check("payload bắt đầu bằng MMTB|", payload.startswith("MMTB|"), payload)
    check("payload chứa dữ liệu dòng", "B22402081" in payload and "A23" in payload)

    edited = list(row)
    edited[4] = "B11"
    check(
        "sửa Vị trí -> payload đổi",
        qr.build_payload_from_row(edited) != payload,
    )

    print("\n=== 5. QR refresh: plan ===")
    plan = qr.plan_refresh([(2, row)])
    check("phát hiện QR cũ", plan and plan[0]["changed"] is True, plan)

    up_to_date = list(row)
    # An image cell reads back as "" from get_all_values() — that is the only
    # state that counts as up to date now.
    up_to_date[7] = ""
    plan2 = qr.plan_refresh([(2, up_to_date)])
    check("ô đã là ảnh -> changed=False", plan2 and plan2[0]["changed"] is False)

    text_payload = list(row)
    text_payload[7] = payload
    plan3 = qr.plan_refresh([(2, text_payload)])
    check("ô còn text payload -> changed=True (phải chuyển thành ảnh)",
          plan3 and plan3[0]["changed"] is True)

    check("bỏ qua dòng không có mã", qr.plan_refresh([(2, ["X", "", "", "", "", "", "", "", ""])]) == [])
    check(
        "lọc theo mã",
        len(qr.plan_refresh([(2, row), (3, ["Y", "B99999999"] + [""] * 7)], only_code="B99999999")) == 1,
    )

    print("\n=== 6. Wiring: handlers registered ===")
    import initbot

    check("có hàm qrrefresh_cmd", hasattr(initbot, "qrrefresh_cmd"))
    check(
        "có hàm handle_name_suggestion_callback",
        hasattr(initbot, "handle_name_suggestion_callback"),
    )
    check("có _load_name_suggestions", hasattr(initbot, "_load_name_suggestions"))
    check("có _name_suggestion_rows", hasattr(initbot, "_name_suggestion_rows"))

    menu = dict(initbot.BOT_COMMANDS)
    check("menu Telegram có /qrrefresh", "qrrefresh" in menu, list(menu))
    check("menu Telegram có /n", "n" in menu)

    print("\n=== 7. Wiring: conversation states ===")
    # A callback with no handler in the current state is dropped by Telegram
    # silently, so both states must list the name handler.
    import inspect

    src = inspect.getsource(initbot)
    edit_field_block = src.split("EDIT_FIELD: [")[1].split("],")[0]
    edit_pick_block = src.split("EDIT_PICK: [")[1].split("],")[0]
    check(
        "name handler trong EDIT_FIELD",
        "handle_name_suggestion_callback" in edit_field_block,
    )
    check(
        "name handler trong EDIT_PICK",
        "handle_name_suggestion_callback" in edit_pick_block,
    )

    print("\n=== 8. Guide mentions the new command ===")
    guide_text = " ".join(
        f"{title} {detail}" for title, detail in initbot.GUIDE_SECTIONS.values()
    )
    check("/qrrefresh có trong /hdsd", "qrrefresh" in guide_text)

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
