"""Find-and-edit equipment flow (/f, /sua, /edit) handlers."""

import html
import logging
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes, ConversationHandler

from app.helpers import extract_row_data_for_update
from bot.constants import (
    CB_FIND_EDIT_AGAIN,
    CB_FIND_EDIT_NO,
    CB_FIND_EDIT_YES,
    CB_FIND_SAVE,
    FIELDS,
    NOTE_KEY,
)
from bot.handlers import field_picker_flow
from bot.runtime import sheet_service
from bot.services import persistence, settings_service
from bot.states import FIND_ASK_EDIT
from bot.ui.keyboards import get_position_adjustment_keyboard
from bot.utils.kv import _edited_key_list, _get_kv


async def find_mmtb_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for /f <mã>. Searches the sheet and offers an edit option."""
    text  = update.message.text.strip()
    # Accept every spelling that reaches this handler: /f, /sua and /edit. The
    # old pattern only matched "/f", so /sua would have fallen through with an
    # empty code and never found the machine.
    match = re.match(r'^/(?:f|sua|edit)(?:\s+(.+))?$', text, re.IGNORECASE)
    mmtb_code = match.group(1).strip() if (match and match.group(1)) else ""

    if not mmtb_code:
        await update.message.reply_text(
            "🔍 Vui lòng nhập mã MMTB cần sửa.\n"
            "Ví dụ: `/sua B22401844` (hoặc `/f B22401844`)\n\n"
            "Chưa biết mã? Xem danh sách theo xưởng bằng `/list`.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    await update.message.reply_text(
        f"🔍 Đang tìm kiếm mã MMTB: `{mmtb_code}`...",
        parse_mode="Markdown",
    )

    try:
        result = await sheet_service.lookup_row_by_mmtb(mmtb_code)
    except Exception as e:
        logging.exception(e)
        await update.message.reply_text(
            f"❌ Lỗi khi tìm kiếm:\n`{str(e)}`",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    if not result:
        await update.message.reply_text(
            f"⚠️ Không tìm thấy mã MMTB `{mmtb_code}` trong Google Sheets.\n"
            "Kiểm tra lại mã hoặc thêm thiết bị bằng cách gửi ảnh.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    kv        = result["kv"]
    row_index = result["row_index"]

    # Stash for the edit flow
    context.user_data["find_kv"]        = kv
    context.user_data["find_row_index"] = row_index
    context.user_data["find_mmtb_code"] = mmtb_code

    # Build display summary
    msg = f"✅ *Tìm thấy — Mã MMTB: `{mmtb_code}`*\n\n"
    for label, key in FIELDS:
        msg += f"{label}: *{_get_kv(kv, key)}*\n"
    msg += "\n❓ *Bạn có muốn chỉnh sửa thông tin này không?*"

    edit_kb = [[
        InlineKeyboardButton("✏️ Sửa thông tin", callback_data=CB_FIND_EDIT_YES),
        InlineKeyboardButton("❌ Không, đóng",   callback_data=CB_FIND_EDIT_NO),
    ]]

    await update.message.reply_text(
        msg,
        reply_markup=InlineKeyboardMarkup(edit_kb),
        parse_mode="Markdown",
    )
    return FIND_ASK_EDIT


# ─────────────────────────────────────────────
# /f flow — user answers Yes / No to edit prompt
# ─────────────────────────────────────────────
async def handle_find_edit_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_FIND_EDIT_NO:
        await query.edit_message_text(
            "❌ Đã đóng. Gửi ảnh hoặc dùng /f để tìm kiếm tiếp."
        )
        context.user_data.clear()
        return ConversationHandler.END

    # ── CB_FIND_EDIT_YES: enter the shared field-edit loop ────────────
    context.user_data["kv"]             = dict(context.user_data.get("find_kv", {}))
    context.user_data["markdown_text"]  = ""
    context.user_data["engine_name"]    = "Chỉnh sửa"
    context.user_data["processing_time"] = "—"
    context.user_data["field_index"]    = 0
    context.user_data["is_find_edit"]   = True   # signals save → update, not append
    # Keep everything the save step needs. `find_row_index` was set by /f but the
    # edit flow used to carry over only `find_kv`, so a rebuild lost the target
    # row and "Lưu" failed until the user walked the whole field list.
    context.user_data.setdefault("find_row_index", None)
    context.user_data.setdefault("find_mmtb_code", _get_kv(context.user_data["kv"], "Mã MMTB"))

    # Straight to the field menu: the record already exists, so the user knows
    # which value is wrong and should not have to skip the other five.
    await query.edit_message_text(
        "✏️ <b>Sửa thông tin thiết bị</b>\n\nChọn trường cần sửa:",
        parse_mode="HTML",
    )
    return await field_picker_flow._show_field_picker(context, query.message.chat_id)


# ─────────────────────────────────────────────
# /f flow — final save: update the existing row
# ─────────────────────────────────────────────
async def handle_find_save_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_FIND_EDIT_AGAIN:
        # Back to the field menu — the record exists, so re-editing means
        # picking a field, not being walked through all six again.
        await query.edit_message_text(
            "🔁 <b>Sửa lại.</b> Chọn trường cần sửa:",
            parse_mode="HTML",
        )
        return await field_picker_flow._show_field_picker(context, query.message.chat_id)

    # ── CB_FIND_SAVE: write corrected data back to the same sheet row ──
    if context.user_data.get("sheets_saved"):
        await query.edit_message_text(
            "✅ Dữ liệu đã được cập nhật rồi. Gửi ảnh mới hoặc dùng /f để tiếp tục."
        )
        context.user_data.clear()
        return ConversationHandler.END

    await query.edit_message_text(
        "💾 *Đang cập nhật dữ liệu vào Google Sheets...*",
        parse_mode="Markdown",
    )

    kv        = context.user_data["kv"]
    mmtb_code = context.user_data.get("find_mmtb_code", "")

    # Resolve the row at save time instead of trusting a value stashed much
    # earlier. `find_row_index` is only set by /f; flows that rebuild kv (e.g.
    # "sửa từ đầu", or a menu edit) could reach here with it missing, and the
    # update then failed with "Cập nhật thất bại" — which looked like the save
    # button doing nothing until the user pressed "bỏ qua" through all fields.
    row_index = context.user_data.get("find_row_index")
    if not row_index:
        try:
            fresh = await sheet_service.lookup_row_by_mmtb_raise_errors(
                _get_kv(kv, "Mã MMTB") or mmtb_code
            )
        except Exception:
            logging.exception("[FIND_UPDATE] Row lookup failed")
            fresh = None

        if fresh:
            row_index = fresh.get("row_index")
            context.user_data["find_row_index"] = row_index
            mmtb_code = mmtb_code or fresh.get("kv", {}).get("Mã MMTB", "")
            context.user_data["find_mmtb_code"] = mmtb_code
            logging.info(f"[FIND_UPDATE] Resolved row {row_index} from sheet at save time.")

    if not row_index:
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                f"⚠️ Không xác định được dòng cần cập nhật cho mã "
                f"<code>{html.escape(mmtb_code or '—')}</code>.\n\n"
                "Kiểm tra lại mã MMTB rồi dùng /f để sửa."
            ),
            parse_mode="HTML",
        )
        context.user_data.clear()
        return ConversationHandler.END

    logging.info(
        f"[BOT] Updating sheet row {row_index} for Mã MMTB '{mmtb_code}' "
        "from FIND_UPDATE step"
    )

    try:
        # Only the 6 bot-owned columns are written, so operator data living in
        # NOTE (G) and QRCODE (H) survives the edit. Within those 6, only the
        # columns the operator actually edited are sent: writing the whole
        # A..F block re-derived every value from `kv`, which is how fixing
        # Vị trí also rewrote TÊN MMTB.
        row_data = extract_row_data_for_update(kv)
        changed_keys = _edited_key_list(context)

        success = await sheet_service.update_row_in_sheet(
            row_index,
            row_data,
            "FIND_UPDATE",
            changed_keys=changed_keys,
            note_value=(kv.get(NOTE_KEY) or "").strip(),
        )

        if success:
            context.user_data["sheets_saved"] = True

            user_id = query.from_user.id
            current_pos = context.user_data.get("current_position") or settings_service.get_user_location(user_id)
            reply_markup = get_position_adjustment_keyboard(current_pos) if current_pos else None

            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=(
                    f"✅ <b>Đã cập nhật thành công mã MMTB <code>{html.escape(mmtb_code)}</code> vào Google Sheets!</b>\n\n"
                    "💡 <b>Nhắc nhở:</b> Đừng quên kiểm tra và cập nhật vị trí mặc định của bạn bằng lệnh <code>/l [vị_trí]</code> (nếu cần thiết) khi đổi khu vực nhé!\n\n"
                    "Gửi ảnh mới hoặc dùng /f để tiếp tục."
                ),
                reply_markup=reply_markup,
                parse_mode="HTML",
            )

            # QR reflects the values that were just written. Best-effort.
            await persistence._send_equipment_qr(context, query.message.chat_id, kv)
        else:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="⚠️ Cập nhật Google Sheets thất bại. Vui lòng thử lại.",
            )
    except Exception as e:
        logging.exception(e)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"⚠️ Lỗi khi cập nhật:\n<code>{html.escape(str(e))}</code>",
            parse_mode="HTML",
        )

    context.user_data.clear()
    return ConversationHandler.END



