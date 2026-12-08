"""Core validation, duplication check, and Google Sheets save helpers."""

import html
import logging
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes, ConversationHandler

from app.schemas import OCRResult
from app.utils.validators import is_blank_mmtb, validate_mmtb
from bot.constants import (
    CB_DUP_CANCEL,
    CB_DUP_FORCE_SAVE,
    CB_MMTB_BLANK,
    CB_MMTB_EDIT,
    CB_MMTB_FORCE_SAVE,
    NO_CODE_PLACEHOLDER,
)
from bot.runtime import duplicate_service
from bot.services import persistence, settings_service
from bot.states import DUP_WARN, MMTB_WARN
from bot.ui.keyboards import get_position_adjustment_keyboard
from bot.utils.kv import _get_kv, _mark_edited


async def _save_ocr_data(query, context, source: str, force_dup: bool = False):
    # Guard: prevent double-save if handler is somehow re-entered
    if context.user_data.get("sheets_saved"):
        await query.edit_message_text(
            "✅ Dữ liệu đã được lưu rồi. Gửi ảnh mới để tiếp tục."
        )
        context.user_data.clear()
        return ConversationHandler.END

    # NOTE (column G) is no longer a mandatory confirmation step: it is offered
    # as one more choice in the field menu (see :func:`_show_field_picker`), so
    # an operator with nothing to say just presses "Lưu". `kv[NOTE_KEY]` is left
    # exactly as loaded, and `extract_row_data` writes it as-is.
    await query.edit_message_text(
        "💾 *Đang lưu dữ liệu vào Google Sheets...*",
        parse_mode="Markdown",
    )
    logging.info(f"[BOT] Saving to Google Sheets triggered from {source}")

    kv = context.user_data["kv"]
    ocr_result = OCRResult(
        markdown=context.user_data.get("markdown_text", ""),
        key_value=kv,
    )

    chat_id = query.message.chat_id
    inserted = await persistence._persist_and_report(
        context, chat_id, [ocr_result], source, force=force_dup
    )

    if inserted:
        context.user_data["sheets_saved"] = True
        logging.info("Machine saved successfully")

        # A NOTE typed as plain text is replayed through a shim that carries
        # from_user; read it defensively so a save that already succeeded is
        # never reported as a failure just because the caller shape differed.
        from_user = getattr(query, "from_user", None)
        user_id = getattr(from_user, "id", 0)
        current_pos = context.user_data.get("current_position") or (
            settings_service.get_user_location(user_id) if user_id else None
        )
        reply_markup = get_position_adjustment_keyboard(current_pos) if current_pos else None

        if force_dup:
            msg_text = "✅ Đã lưu thông tin thiết bị thành công.\n\n(Lưu ý: Mã MMTB này đã tồn tại trong Google Sheet.)"
        else:
            msg_text = "✅ Đã lưu thông tin thiết bị thành công."

        msg_text += (
            "\n\n💡 <b>Nhắc nhở:</b> Đừng quên kiểm tra và cập nhật vị trí mặc định của bạn bằng lệnh <code>/l [vị_trí]</code> (nếu cần thiết) khi đổi khu vực nhé!\n\n"
            "Gửi ảnh mới để tiếp tục."
        )

        await context.bot.send_message(
            chat_id=chat_id,
            text=msg_text,
            reply_markup=reply_markup,
            parse_mode="HTML",
        )

        # QR last, best-effort: a broken QR must never break the save flow.
        # The row the batch just landed in was captured by `_persist_and_report`
        # *before* this slow upload, so an untagged machine's label goes into
        # its own row even if another save lands in the meantime.
        await persistence._send_equipment_qr(
            context, chat_id, kv, row_number=context.user_data.get("saved_rows")
        )

    context.user_data.clear()
    return ConversationHandler.END



async def _do_mmtb_validation_check(query, context, source: str) -> Optional[int]:
    """
    Checks if Mã MMTB is valid.
    If not valid, edits message to show warning and returns MMTB_WARN.
    Otherwise returns None.
    """
    kv = context.user_data.setdefault("kv", {})
    mmtb = (kv.get("Mã MMTB") or "").strip()
    if not mmtb:
        # `_get_kv` renders an empty value as "—"; read the raw dict so a blocked
        # machine is recognised as *blank*, not as the literal dash.
        mmtb = _get_kv(kv, "Mã MMTB").strip()

    # A machine with no asset plate is a normal case on the shop floor (the
    # plate is missing or unreadable). Instead of blocking the save with a
    # warning, write the sheet's own "no code" phrase so the row is still
    # saved and still findable. The operator can fill the real code in later
    # with /sua once the plate is found.
    if is_blank_mmtb(mmtb):
        kv["Mã MMTB"] = NO_CODE_PLACEHOLDER
        _mark_edited(context, "Mã MMTB")
        context.user_data["kv"] = kv
        logging.info(
            f"[MMTB_VALIDATION] Blank code — saved as '{NO_CODE_PLACEHOLDER}' "
            f"source={source} user_id={query.from_user.id}"
        )
        return None

    if validate_mmtb(mmtb):
        return None
        
    user_id = query.from_user.id
    logging.warning(
        f"[MMTB_VALIDATION] Invalid code '{mmtb}' — source={source} user_id={user_id}"
    )
    
    context.user_data["mmtb_warn_source"] = source
    
    warning_text = (
        f"⚠️ <b>Mã MMTB có thể không hợp lệ:</b>\n\n"
        f"Giá trị hiện tại: <code>{html.escape(mmtb) if mmtb else '(Trống)'}</code>\n"
        f"Định dạng mong đợi: <code>B########</code> (Ví dụ: <code>B22400711</code>)\n\n"
        f"Bạn muốn làm gì?"
    )

    # Three ways out, because the three situations are genuinely different:
    # the OCR misread a real plate (fix it), the plate is there but unreadable
    # (keep what was read), or the machine has no plate at all (leave it blank).
    keyboard = [
        [
            InlineKeyboardButton("✏️ Sửa mã MMTB", callback_data=CB_MMTB_EDIT),
            InlineKeyboardButton("⏭️ Vẫn lưu", callback_data=CB_MMTB_FORCE_SAVE),
        ],
        [
            InlineKeyboardButton(
                f"⛔ Để trống ({NO_CODE_PLACEHOLDER})", callback_data=CB_MMTB_BLANK
            ),
        ],
    ]
    
    await query.edit_message_text(
        text=warning_text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )
    return MMTB_WARN


async def _run_duplication_check_and_save(query, context, source: str, force_dup: bool = False):
    kv = context.user_data.get("kv", {})
    machine_code = _get_kv(kv, "Mã MMTB").strip()

    # Remember which flow is saving: the NOTE step resumes through this source.
    context.user_data["note_source"] = source

    logging.info(f"User requested save for machine code: {machine_code}")

    # Immediately reply with the loading message
    await query.edit_message_text(
        "⏳ Xin vui lòng đợi, để mình kiểm tra xem thông tin có bị trùng lặp không nhé!"
    )
    logging.info("Duplication check started")

    try:
        is_duplicate = await duplicate_service.check_duplication_code(machine_code)
        if not is_duplicate:
            logging.info("Duplicate not found")
            return await _save_ocr_data(query, context, source, force_dup=force_dup)
        else:
            logging.info("Duplicate found")
            warning_text = (
                "⚠️ Mình đã tìm thấy thiết bị có cùng Mã MMTB trong Google Sheet.\n\n"
                "Điều này có thể tạo ra dữ liệu trùng lặp.\n\n"
                "Bạn vẫn muốn lưu thiết bị này chứ?"
            )
            keyboard = [
                [
                    InlineKeyboardButton("✅ Vẫn lưu", callback_data=CB_DUP_FORCE_SAVE),
                    InlineKeyboardButton("❌ Hủy", callback_data=CB_DUP_CANCEL),
                ]
            ]
            context.user_data["dup_warn_source"] = source
            
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=warning_text,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            return DUP_WARN

    except Exception as e:
        logging.exception(f"Error checking duplicate equipment code: {machine_code}")
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                "❌ Không thể kiểm tra dữ liệu trên Google Sheet.\n\n"
                "Vui lòng thử lại sau."
            )
        )
        context.user_data.clear()
        return ConversationHandler.END


async def handle_dup_warn_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data
    source = context.user_data.get("dup_warn_source", "TELEGRAM_CONFIRM")

    if data == CB_DUP_FORCE_SAVE:
        logging.info("User selected Force Save")
        return await _save_ocr_data(query, context, source, force_dup=True)

    elif data == CB_DUP_CANCEL:
        logging.info("User cancelled save")
        await query.edit_message_text(
            "❌ Đã hủy thao tác lưu.\n\n"
            "Không có dữ liệu nào được thêm vào Google Sheet."
        )
        context.user_data.clear()
        return ConversationHandler.END


