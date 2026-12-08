"""Single-image OCR scan, engine selection, and confirmation handlers."""

import json
import logging

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes, ConversationHandler

from bot.config import (
    GEMINI_ENDPOINT,
    GEMINI_MODEL,
    GEMINI_MODEL_2,
    GEMINI_MODEL_3,
    GEMINI_MODEL_4,
    GEMINI_MODEL_5,
    PADDLE_ENABLED,
    PADDLE_ENDPOINT,
)
from bot.constants import (
    CB_CONFIRM_EDIT,
    CB_CONFIRM_YES,
    CB_GEMINI_1,
    CB_GEMINI_2,
    CB_GEMINI_3,
    CB_GEMINI_4,
    CB_GEMINI_5,
    CB_PADDLE,
    CB_SAVE_CONFIRM,
    CB_SAVE_EDIT,
    DEFAULT_STATUS,
)
from bot.handlers import field_picker_flow, save_core
from bot.services.settings_service import (
    get_user_location,
    get_user_workshop,
    load_user_config,
)
from bot.states import CONFIRM_RESULT, SELECT_ENGINE
from bot.utils.formatting import _format_result
from bot.utils.kv import _clear_manual_model_state


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _clear_manual_model_state(context)
    context.user_data.pop("is_manual_add", None)
    photo = update.message.photo[-1]          # largest available resolution
    context.user_data["pending_file_id"] = photo.file_id

    keyboard = []
    if PADDLE_ENABLED:
        keyboard.append([InlineKeyboardButton("🔵 Paddle OCR", callback_data=CB_PADDLE)])
    keyboard += [
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL}", callback_data=CB_GEMINI_1)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_2}", callback_data=CB_GEMINI_2)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_3}", callback_data=CB_GEMINI_3)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_4}", callback_data=CB_GEMINI_4)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_5}", callback_data=CB_GEMINI_5)]
    ]
    await update.message.reply_text(
        "🖼️ Ảnh đã nhận! Chọn engine OCR để xử lý:",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return SELECT_ENGINE


# ═════════════════════════════════════════════
# STEP 2 — Engine chosen → run OCR → show result + confirm buttons
# ═════════════════════════════════════════════
async def handle_engine_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    engine      = query.data
    file_id     = context.user_data.get("pending_file_id")
    if engine == CB_PADDLE:
        engine_name = "Paddle OCR"
        endpoint    = PADDLE_ENDPOINT
    else:
        model_index = 1
        model_name = GEMINI_MODEL
        if engine == CB_GEMINI_2:
            model_index = 2
            model_name = GEMINI_MODEL_2
        elif engine == CB_GEMINI_3:
            model_index = 3
            model_name = GEMINI_MODEL_3
        elif engine == CB_GEMINI_4:
            model_index = 4
            model_name = GEMINI_MODEL_4
        elif engine == CB_GEMINI_5:
            model_index = 5
            model_name = GEMINI_MODEL_5
        engine_name = f"Gemini {model_name}"
        endpoint    = f"{GEMINI_ENDPOINT}?model_index={model_index}"

    context.user_data["engine_name"] = engine_name

    await query.edit_message_text(
        f"⏳ Đang xử lý với *{engine_name}*...",
        parse_mode="Markdown",
    )

    try:
        # ── Download image from Telegram ──────────────
        telegram_file = await context.bot.get_file(file_id)
        image_bytes   = bytes(await telegram_file.download_as_bytearray())
        logging.info(f"Downloaded image ({len(image_bytes)} bytes) → {endpoint}")

        # ── POST to FastAPI OCR endpoint (async, non-blocking) ─────────
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                endpoint,
                files=[("files", ("image.jpg", image_bytes, "image/jpeg"))],
            )
        logging.info(f"API status: {response.status_code}")

        if response.status_code != 200:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=(
                    f"❌ API lỗi `{response.status_code}`:\n"
                    f"```\n{response.text[:400]}\n```"
                ),
                parse_mode="Markdown",
            )
            return ConversationHandler.END

        data            = response.json()
        results         = data.get("results", [])
        processing_time = data.get("processing_time", "?")

        if not results:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="⚠️ Không tìm thấy kết quả OCR trong phản hồi.",
            )
            return ConversationHandler.END

        # Store OCR result in user_data for the correction loop
        result        = results[0]
        kv            = dict(result.get("key_value", {}))
        markdown_text = result.get("markdown", "")

        # Load user configuration defaults
        user_id = update.effective_user.id
        load_user_config(user_id, context)

        # ── Apply Persistent Workshop Overwrite ───────
        ws = context.user_data.get("workshop") or get_user_workshop(user_id)
        if ws:
            keys_to_remove = []
            for k in kv:
                if k.lower().strip() in ["xưởng", "xuong", "xuong san xuat", "nha may", "xương"]:
                    keys_to_remove.append(k)
            for k in keys_to_remove:
                del kv[k]
            kv["Xưởng"] = ws
            logging.info(f"Overwrote workshop with value: {ws} for user {user_id}")

        # ── Apply Persistent Location Overwrite ────────
        pos = context.user_data.get("current_position") or get_user_location(user_id)
        if pos:
            keys_to_remove = []
            for k in kv:
                if k.lower().strip() in ["vị trí", "vi tri", "vitri", "vi tri ", "tri"]:
                    keys_to_remove.append(k)
            for k in keys_to_remove:
                del kv[k]
            kv["Vị trí"] = pos
            logging.info(f"Overwrote location with value: {pos} for user {user_id}")

        context.user_data["kv"]              = kv
        context.user_data["markdown_text"]   = markdown_text
        context.user_data["processing_time"] = processing_time

        # ── Status default ─────────────────────────────
        # The status picker used to be a mandatory step right after OCR, before
        # the operator could even see the extracted values. It was the only
        # state in this conversation that accepted *nothing but* its own
        # buttons: typing a status by hand matched no handler and fell through
        # to the global fallback ("Hãy gửi ảnh để bắt đầu"), losing the whole
        # OCR result. The picker still exists — it is the `status` field in the
        # correction loop, which is where the operator reviews the row anyway —
        # so the step is gone and a sensible default is filled in here.
        #
        # "Đang hoạt động" is what the multi-image flow already hardcodes, and
        # it is the value that needs no follow-up work on the machine.
        if not (kv.get("status") or "").strip():
            kv["status"] = DEFAULT_STATUS

        # ── Send formatted summary ─────────────────────
        formatted   = _format_result(kv, markdown_text, engine_name, processing_time)
        pretty_json = json.dumps(result, ensure_ascii=False, indent=2)
        if len(pretty_json) > 3000:
            pretty_json = pretty_json[:3000] + "\n... (truncated)"

        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=formatted,
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"🗂️ *Raw JSON:*\n```json\n{pretty_json}\n```",
            parse_mode="Markdown",
        )

        # Straight to confirmation: the status is already set and can still be
        # changed from "✏️ Sai, sửa lại" → ⚡ Trạng thái.
        confirm_kb = [[
            InlineKeyboardButton("✅ Đúng, lưu lại", callback_data=CB_CONFIRM_YES),
            InlineKeyboardButton("✏️ Sai, sửa lại",  callback_data=CB_CONFIRM_EDIT),
        ]]
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                "❓ *Thông tin trên có chính xác không?*\n\n"
                f"⚡ Trạng thái mặc định: *{DEFAULT_STATUS}* "
                "— bấm *Sai, sửa lại* nếu cần đổi."
            ),
            reply_markup=InlineKeyboardMarkup(confirm_kb),
            parse_mode="Markdown",
        )
        return CONFIRM_RESULT

    except httpx.TimeoutException:
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="❌ API timeout. Hãy thử lại sau.",
        )
        return ConversationHandler.END
    except Exception as e:
        logging.exception(e)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"❌ Lỗi không xác định:\n`{str(e)}`",
            parse_mode="Markdown",
        )
        return ConversationHandler.END


# ═════════════════════════════════════════════
# SAVE HELPERS — one place that knows the 3 outcomes
#
#   exception            -> ❌ "Lưu thất bại: <lý do>"
#   inserted == []       -> ⚠️ "Không có dòng nào được ghi (trùng mã)"

# ─────────────────────────────────────────────
# OCR validation & Save helpers
# ─────────────────────────────────────────────


# ─────────────────────────────────────────────
# NOTE step handlers (callback + typed text)

async def handle_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_CONFIRM_YES:
        # Check validation
        warn_state = await save_core._do_mmtb_validation_check(query, context, "TELEGRAM_CONFIRM")
        if warn_state is not None:
            return warn_state

        return await save_core._run_duplication_check_and_save(query, context, "TELEGRAM_CONFIRM")

    # ── CB_CONFIRM_EDIT: start field-by-field correction ──
    await query.edit_message_text(
        "✏️ *Bắt đầu sửa thông tin...*\n\n"
        "Nhập giá trị mới hoặc bấm nút *Giữ nguyên* để giữ giá trị cũ.",
        parse_mode="Markdown",
    )
    context.user_data["field_index"] = 0
    return await field_picker_flow._ask_next_field(context, query.message.chat_id)


# ─────────────────────────────────────────────
# Helper: send prompt for the current field
# ─────────────────────────────────────────────
# ─────────────────────────────────────────────
# Machine-name templates (template tab, then the equipment sheet)
# ─────────────────────────────────────────────


# ─────────────────────────────────────────────

async def handle_save_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_SAVE_EDIT:
        # Restart field loop from the beginning
        context.user_data["field_index"] = 0
        await query.edit_message_text(
            "🔁 *Sửa lại từ đầu...*\n\nGửi `-` nếu muốn giữ nguyên.",
            parse_mode="Markdown",
        )
        return await field_picker_flow._ask_next_field(context, query.message.chat_id)

    if query.data == CB_SAVE_CONFIRM:
        # Check validation
        warn_state = await save_core._do_mmtb_validation_check(query, context, "TELEGRAM_CORRECTED_CONFIRM")
        if warn_state is not None:
            return warn_state

        return await save_core._run_duplication_check_and_save(query, context, "TELEGRAM_CORRECTED_CONFIRM")

