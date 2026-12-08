"""QR deep-link, /qr (/the), and /qrrefresh flow handlers."""

import html
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes, ConversationHandler

from app.helpers import SheetsUnavailableError
from bot.constants import (
    CB_QRREFRESH_ALL,
    CB_QRREFRESH_CANCEL,
    CB_QRREFRESH_ONE,
)
from bot.handlers import field_picker_flow
from bot.runtime import sheet_service
from bot.services import persistence
from bot.states import BotState, QRREFRESH_ENTER_CODE
from bot.ui.keyboards import _build_equipment_card_buttons
from bot.utils.formatting import _build_equipment_card_text


async def _handle_start_deeplink(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str):
    """Show the live sheet record for a code scanned from a QR label."""
    context.user_data["bot_state"] = BotState.NORMAL
    message = update.message

    try:
        record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
    except SheetsUnavailableError as exc:
        await message.reply_text(
            "⚠️ <b>Chưa cấu hình Google Sheets</b>\n\n"
            f"<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return ConversationHandler.END
    except Exception as exc:
        logging.exception("[QR DEEPLINK] Lookup failed")
        await message.reply_text(
            "⚠️ <b>Không truy vấn được Google Sheets</b>\n\n"
            f"<code>{html.escape(str(exc))}</code>\n\nVui lòng thử lại sau.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    if not record:
        await message.reply_text(
            f"🔍 Không tìm thấy thiết bị <code>{html.escape(code)}</code> trong Google Sheets.\n\n"
            "Gửi ảnh để thêm thiết bị mới, hoặc dùng <code>/f &lt;mã&gt;</code> để tìm gần đúng.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = record["kv"]
    row_index = record["row_index"]

    await message.reply_text(
        _build_equipment_card_text(kv, row_index),
        parse_mode="HTML",
        reply_markup=_build_equipment_card_buttons(code),
    )

    # No label image here: scanning the code is a *lookup*, and the operator
    # only wants the 7 fields. The label can be re-printed on demand via the
    # button below (or /the <code>).
    return ConversationHandler.END



async def qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/the <Mã MMTB>` (alias `/qr`) — print the label for one asset."""
    if not context.args:
        await update.message.reply_text(
            "🖨️ <b>In thẻ thiết bị</b>\n\n"
            "<code>/the &lt;Mã MMTB&gt;</code>\n\n"
            "Ví dụ: <code>/the B22402081</code>\n\n"
            "Thẻ gồm 6 trường thông tin + ngày kiểm tra và mã QR "
            "<b>3×3 cm</b>. In ở khổ <b>100%</b> để quét được.\n\n"
            "Mẹo: thẻ cũng được gửi tự động sau mỗi lần lưu thiết bị.",
            parse_mode="HTML",
        )
        return

    code = context.args[0].strip()
    try:
        record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
    except Exception as exc:
        logging.exception("[QR CMD] Lookup failed")
        await update.message.reply_text(
            f"⚠️ Không truy vấn được Google Sheets:\n<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    if not record:
        await update.message.reply_text(
            f"🔍 Không tìm thấy mã <code>{html.escape(code)}</code> trong Google Sheets.",
            parse_mode="HTML",
        )
        return

    sent = await persistence._send_equipment_qr(context, update.message.chat_id, record["kv"])
    if not sent:
        await update.message.reply_text(
            "⚠️ Không tạo được thẻ. Kiểm tra <code>LABEL_ENABLED</code>, "
            "<code>QR_ENABLED</code> và gói <code>qrcode[pil]</code> đã cài đặt chưa.",
            parse_mode="HTML",
        )



# ─────────────────────────────────────────────
# /qrrefresh command — rebuild the QRCODE cell (column H)
# ─────────────────────────────────────────────
async def qrrefresh_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/qrrefresh [mã]` — rebuild the QRCODE cell from the row's current data.

    The QR payload embeds the machine's own fields, so it goes stale as soon as
    a row is edited — from the bot or by hand in Google Sheets. Re-saving the
    machine used to be the only way to refresh it, which is impossible for a row
    someone typed into directly. This command reads the row as it is now and
    rewrites column H only.

    With no argument it **asks for the scope first**: a whole-sheet refresh is
    one Apps Script round-trip per changed row, which is a lot of waiting for an
    operator who only wanted to fix one machine. Passing a code skips the
    question and refreshes just that machine.
    """
    code = (context.args[0].strip() if context.args else "")

    if code:
        await _run_qrrefresh(update.message, code)
        return ConversationHandler.END

    keyboard = [
        [InlineKeyboardButton("🔄 Tất cả dòng", callback_data=CB_QRREFRESH_ALL)],
        [InlineKeyboardButton("🔍 Một máy theo mã MMTB", callback_data=CB_QRREFRESH_ONE)],
        [InlineKeyboardButton("✖️ Huỷ", callback_data=CB_QRREFRESH_CANCEL)],
    ]

    await update.message.reply_text(
        "🔄 <b>Tạo lại QR</b>\n\n"
        "Chọn phạm vi cần tạo lại:\n\n"
        "• <b>Tất cả dòng</b> — quét toàn bộ sheet, chỉ ghi lại những dòng có "
        "dữ liệu thay đổi.\n"
        "• <b>Một máy</b> — chỉ xử lý đúng máy bạn nhập mã.\n\n"
        "<i>Cột QRCODE sẽ nhận ảnh thẻ thiết bị, giống như khi lưu bình thường.</i>",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )
    # Stay in the conversation so the button press is handled by *this*
    # conversation — a plain handler's return value is discarded, so the state
    # would never be stored and the typed code would hit the global fallback.
    return QRREFRESH_ENTER_CODE


async def handle_qrrefresh_scope_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """Scope picker for `/qrrefresh`: whole sheet, one machine, or cancel."""
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == CB_QRREFRESH_CANCEL:
        await query.edit_message_text("✖️ Đã huỷ tạo lại QR.")
        return ConversationHandler.END

    if data == CB_QRREFRESH_ONE:
        await query.edit_message_text(
            "🔍 Nhập <b>Mã MMTB</b> của máy cần tạo lại QR.\n\n"
            "<i>Gửi /cancel để huỷ.</i>",
            parse_mode="HTML",
        )
        return QRREFRESH_ENTER_CODE

    # Whole sheet.
    await query.edit_message_text(
        "🔄 Đang tạo lại QR cho <b>toàn bộ</b> thiết bị…\n"
        "<i>(chỉ ghi lại những dòng có dữ liệu thay đổi)</i>",
        parse_mode="HTML",
    )
    await _run_qrrefresh(query.message, "")
    return ConversationHandler.END


async def handle_qrrefresh_code_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """The Mã MMTB typed after choosing "một máy"."""
    code = (update.message.text or "").strip()
    if not code:
        await update.message.reply_text(
            "⚠️ Chưa nhập mã. Gửi Mã MMTB hoặc /cancel để huỷ."
        )
        return QRREFRESH_ENTER_CODE

    await _run_qrrefresh(update.message, code)
    return ConversationHandler.END


async def _run_qrrefresh(message, code: str) -> None:
    """Run the refresh and report the real outcome to ``message``'s chat.

    Shared by the command, the scope picker and the code prompt so all three
    paths report identically.
    """
    if code:
        await message.reply_text(
            f"🔄 Đang tạo lại QR cho <code>{html.escape(code)}</code>…",
            parse_mode="HTML",
        )

    try:
        summary = await sheet_service.refresh_qr_cells(code or None)
    except Exception as exc:
        logging.exception("[QR_REFRESH] Command failed")
        await message.reply_text(
            f"❌ <b>Không tạo lại được QR</b>\n\n<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    if summary.get("error"):
        await message.reply_text(
            "❌ <b>Không truy cập được Google Sheets</b>\n\n"
            f"<code>{html.escape(str(summary['error']))}</code>",
            parse_mode="HTML",
        )
        return

    scanned = int(summary.get("scanned") or 0)
    updated = int(summary.get("updated") or 0)
    unchanged = int(summary.get("unchanged") or 0)
    failed = int(summary.get("failed") or 0)
    codes = summary.get("codes") or []

    if code and scanned and not updated and not failed:
        # The code was not found at all — say so instead of "0 updated", which
        # reads like the refresh ran and found nothing to do.
        await message.reply_text(
            f"🔍 Không tìm thấy mã <code>{html.escape(code)}</code> trong Google Sheets.",
            parse_mode="HTML",
        )
        return

    lines = ["✅ <b>Đã tạo lại QR</b>", ""]
    lines.append(f"📄 Đã đọc: <b>{scanned}</b> dòng")
    lines.append(f"🖼️ Cập nhật: <b>{updated}</b> dòng")
    if unchanged:
        lines.append(f"⏭️ Không đổi: <b>{unchanged}</b> dòng (QR đã đúng)")
    if failed:
        lines.append(f"⚠️ Lỗi: <b>{failed}</b> dòng (xem log)")

    if codes:
        shown = codes[:15]
        lines.append("")
        lines.append("🔖 Mã đã cập nhật: " + ", ".join(f"<code>{html.escape(c)}</code>" for c in shown))
        if len(codes) > len(shown):
            lines.append(f"<i>… và {len(codes) - len(shown)} mã khác.</i>")

    if not updated and not failed:
        lines.append("")
        lines.append("<i>Tất cả QR đã khớp với dữ liệu hiện tại — không cần làm gì thêm.</i>")

    await message.reply_text("\n".join(lines), parse_mode="HTML")



async def handle_qr_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle "Sửa thiết bị này" / "Gửi lại mã QR" from a scanned label."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""
    action, _, code = data.partition(":")
    code = code.strip()
    if not code:
        return ConversationHandler.END

    if action == "qr_again":
        # Fetch the full record first: the label prints six fields plus the
        # inspection date, so sending only {"Mã MMTB": code} produced a label
        # full of "—".
        try:
            record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
        except Exception:
            logging.exception("[QR CALLBACK] Lookup failed for label re-print")
            record = None

        if not record:
            await query.answer(
                "Không tải được dữ liệu thiết bị để in thẻ.", show_alert=True
            )
            return ConversationHandler.END

        sent = await persistence._send_equipment_qr(context, query.message.chat_id, record["kv"])
        if not sent:
            await query.answer("Không tạo được thẻ.", show_alert=True)
        return ConversationHandler.END

    if action == "qr_edit":
        # Reuse the exact /f lookup + confirm + in-place update flow: seed the
        # conversation state and hand control to the FIND_EDIT step.
        try:
            record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
        except Exception as exc:
            logging.exception("[QR CALLBACK] Lookup failed")
            await query.message.reply_text(
                f"⚠️ Không truy vấn được Google Sheets:\n<code>{html.escape(str(exc))}</code>",
                parse_mode="HTML",
            )
            return ConversationHandler.END

        if not record:
            await query.message.reply_text(
                f"🔍 Không tìm thấy mã <code>{html.escape(code)}</code>.",
                parse_mode="HTML",
            )
            return ConversationHandler.END

        context.user_data["find_kv"] = record["kv"]
        context.user_data["find_row_index"] = record["row_index"]
        context.user_data["find_mmtb_code"] = code

        # Mirror exactly what handle_find_edit_choice() sets up for the shared
        # field-edit loop, so "save" performs an in-place UPDATE, not an append.
        context.user_data["kv"] = dict(record["kv"])
        context.user_data["markdown_text"] = ""
        context.user_data["engine_name"] = "Chỉnh sửa từ QR"
        context.user_data["processing_time"] = "—"
        context.user_data["field_index"] = 0
        context.user_data["is_find_edit"] = True

        await query.edit_message_text(
            "✏️ <b>Bắt đầu sửa thông tin...</b>\n\n"
            "Nhập giá trị mới hoặc bấm nút <b>Giữ nguyên</b> để giữ giá trị cũ.",
            parse_mode="HTML",
        )
        return await field_picker_flow._ask_next_field(context, query.message.chat_id)


    return ConversationHandler.END


