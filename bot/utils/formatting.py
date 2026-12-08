"""Message and card formatting helpers."""

import html

from bot.constants import FIELDS, NOTE_KEY, NOTE_LABEL, NOTE_MAX_LEN
from bot.utils.kv import _get_kv


def _format_result(kv: dict, markdown_text: str, engine_name: str, processing_time) -> str:
    msg  = f"📋 *Kết quả OCR* — _{engine_name}_\n"
    msg += f"⏱ Thời gian xử lý: `{processing_time}s`\n\n"
    for label, key in FIELDS:
        msg += f"{label}: *{_get_kv(kv, key)}*\n"
    # NOTE (column G) is operator free text, not OCR output, so it is shown only
    # when one was actually written — an empty note would print "—" and look
    # like a failed extraction.
    note = (kv.get(NOTE_KEY) or "").strip()
    if note:
        msg += f"{NOTE_LABEL}: *{note}*\n"
    # if markdown_text:
    #     snippet = markdown_text[:600]
    #     if len(markdown_text) > 600:
    #         snippet += "\n... (truncated)"
    #     msg += f"\n📝 *Văn bản gốc:*\n```\n{snippet}\n```"
    return msg


def _normalise_note(raw: str) -> str:
    """Collapse a typed note onto one line and cap its length.

    Sheets cells hold newlines fine, but a note is a short remark on a label
    row; collapsing keeps the sheet readable and stops a pasted paragraph from
    destroying the row height.
    """
    note = " ".join((raw or "").split())
    return note[:NOTE_MAX_LEN]


def _format_result_with_note(base_text: str, kv: dict) -> str:
    """Append the note to a confirmation card, when one was written.

    Reads ``kv`` directly instead of going through :func:`_get_kv`, which turns
    an empty value into ``—``. Printing "Ghi chú: —" would suggest a note
    exists, which is exactly the confusion the empty-string skip avoids.
    """
    note = (kv.get(NOTE_KEY) or "").strip()
    if not note:
        return base_text
    return f"{base_text}\n\n📝 <b>Ghi chú:</b> {html.escape(note)}"


def _build_equipment_card_text(kv: dict, row_index: int) -> str:
    """Render a sheet row as an HTML card — all 7 fields the label carries.

    Scanning the QR on a machine's label opens the bot with the asset code, and
    the operator must see exactly what is printed on that label (6 data fields
    plus the inspection date), read live from the sheet.
    """
    def field(label: str, key: str) -> str:
        value = _get_kv(kv, key)
        value = "" if value == "—" else value
        return f"{label}: <b>{html.escape(value) if value else '—'}</b>\n"

    code = _get_kv(kv, "Mã MMTB")
    code = "" if code == "—" else code
    return (
        "🔳 <b>THÔNG TIN THIẾT BỊ</b>\n"
        f"<i>(dòng {row_index} trong Google Sheets)</i>\n\n"
        + field("🏷️ Tên MMTB", "machine_name")
        + field("🔢 Mã MMTB", "Mã MMTB")
        + field("📦 Model", "Model")
        + field("🏭 Xưởng", "Xưởng")
        + field("📍 Vị trí", "Vị trí")
        + field("⚡ Trạng thái", "status")
        + field("📅 Ngày kiểm tra", "NGÀY KIỂM TRA")
        + field("📝 Ghi chú", "note")
        + f"\n🔗 <code>{html.escape(code) if code else '—'}</code>"
    )


def _format_multi_results(classified: list) -> str:
    """classified is a list of dicts with keys: kv, valid, duplicate, within_batch_dup, error."""
    valid_count   = sum(1 for m in classified if m["valid"] and not m["duplicate"] and not m["within_batch_dup"])
    dup_count     = sum(1 for m in classified if m["duplicate"] or m["within_batch_dup"])
    invalid_count = sum(1 for m in classified if not m["valid"])

    msg  = "📋 <b>Kết quả đọc OCR</b>\n\n"
    msg += f"Đã nhận diện: <b>{len(classified)} thiết bị</b>\n"
    msg += f"✅ Có thể lưu: <b>{valid_count}</b>\n"
    msg += f"⚠️ Đã tồn tại / trùng lặp: <b>{dup_count}</b>\n"
    msg += f"❌ Không hợp lệ: <b>{invalid_count}</b>\n\n"

    for i, m in enumerate(classified, 1):
        kv = m["kv"]
        badge = (
            "✅" if (m["valid"] and not m["duplicate"] and not m["within_batch_dup"])
            else "⚠️" if (m["duplicate"] or m["within_batch_dup"])
            else "❌"
        )
        msg += f"{badge} <b>{i}. {html.escape(_get_kv(kv, 'machine_name') or '(Không rõ tên)')}</b>\n"
        msg += f"   🔢 Mã MMTB: <code>{html.escape(_get_kv(kv, 'Mã MMTB'))}</code>\n"
        msg += f"   📦 Model: {html.escape(_get_kv(kv, 'Model'))}\n"
        msg += f"   🏭 Xưởng: {html.escape(_get_kv(kv, 'Xưởng'))}\n"
        msg += f"   📍 Vị trí: {html.escape(_get_kv(kv, 'Vị trí'))}\n"
        msg += f"   ⚡ Trạng thái: {html.escape(_get_kv(kv, 'status'))}\n"
        if m.get("error"):
            msg += f"   ⚠️ Lỗi OCR: {html.escape(m['error'])}\n"
        if m["within_batch_dup"]:
            msg += f"   ⚠️ <i>Trùng lặp trong lô hiện tại</i>\n"
        elif m["duplicate"]:
            msg += f"   ⚠️ <i>Đã tồn tại trong Google Sheets</i>\n"
        elif not m["valid"]:
            msg += f"   ❌ <i>Mã MMTB không hợp lệ — sẽ không được lưu</i>\n"
        msg += "\n"

    return msg.strip()
