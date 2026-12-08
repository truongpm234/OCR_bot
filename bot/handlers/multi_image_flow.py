"""Multi-image batch OCR collection, review, and save handlers."""

import html
import logging
import asyncio

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationHandlerStop, ContextTypes

from app.helpers import SheetsUnavailableError, SheetsWriteError
from app.schemas import OCRResult
from app.utils.validators import validate_mmtb
from bot.config import (
    GEMINI_ENDPOINT,
    GEMINI_MODEL,
    GEMINI_MODEL_2,
    GEMINI_MODEL_3,
    GEMINI_MODEL_4,
    GEMINI_MODEL_5,
    PADDLE_ENDPOINT,
)
from bot.constants import (
    CB_MULTI_CANCEL,
    CB_MULTI_GEMINI_1,
    CB_MULTI_GEMINI_2,
    CB_MULTI_GEMINI_3,
    CB_MULTI_GEMINI_4,
    CB_MULTI_GEMINI_5,
    CB_MULTI_PADDLE,
    CB_MULTI_SAVE,
    DEFAULT_STATUS,
)
from bot.runtime import duplicate_service, sheet_service
from bot.services import persistence
from bot.services.ocr_client import _apply_context_overrides, _ocr_one_image
from bot.services.settings_service import load_user_config
from bot.states import BotState
from bot.ui.keyboards import (
    MULTI_IMAGE_KEYBOARD,
    _multi_engine_keyboard,
    hide_bottom_menu,
    show_main_menu,
    show_multi_image_menu,
)
from bot.utils.formatting import _format_multi_results
from bot.utils.kv import _get_kv, _normalize


async def handle_main_menu_single(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User selected 📷 Đọc 1 hình from the main menu."""
    # Clear any lingering multi-image state
    for key in ["bot_state", "multi_images", "multi_selected_engine",
                "multi_ocr_results", "multi_classified"]:
        context.user_data.pop(key, None)
    context.user_data["bot_state"] = BotState.NORMAL

    user_id = update.effective_user.id
    load_user_config(user_id, context)

    await show_main_menu(
        update.message,
        "📷 <b>Chế độ đọc 1 hình</b>\n\n"
        "Hãy gửi ảnh nhãn thiết bị vào chat để bắt đầu OCR."
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "📚 Đọc nhiều hình" — enter multi-image mode
# ─────────────────────────────────────────────
async def handle_enter_multi_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User selected 📚 Đọc nhiều hình from the main menu."""
    user_id = update.effective_user.id
    load_user_config(user_id, context)

    # Initialise multi-image session
    context.user_data["bot_state"]   = BotState.MULTI_IMAGE_COLLECTING
    context.user_data["multi_images"] = []
    context.user_data.pop("multi_selected_engine", None)
    context.user_data.pop("multi_ocr_results", None)
    context.user_data.pop("multi_classified", None)

    await show_multi_image_menu(
        update.message,
        "📚 <b>Chế độ đọc nhiều hình</b>\n\n"
        "Hãy gửi các ảnh nhãn thiết bị vào chat.\n"
        "Sau khi gửi đủ ảnh, nhấn <b>▶️ Tiến hành đọc</b> để bắt đầu OCR.\n\n"
        "Nhấn <b>↩️ Trở về</b> để hủy và quay lại menu chính."
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: photo received during collecting state
# (Registered at group=-1 so it runs before conv_handler)
# ─────────────────────────────────────────────
async def handle_multi_image_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Collect photos while in MULTI_IMAGE_COLLECTING state."""
    if context.user_data.get("bot_state") != BotState.MULTI_IMAGE_COLLECTING:
        # Not in multi-collect mode — let conv_handler take over
        return

    photo = update.message.photo[-1]
    images: list = context.user_data.setdefault("multi_images", [])
    images.append(photo.file_id)
    count = len(images)

    logging.info(f"[MULTI] User {update.effective_user.id} uploaded image #{count}: {photo.file_id}")

    await update.message.reply_text(
        f"📷 Đã nhận <b>{count}</b> hình.\n"
        "Tiếp tục gửi ảnh hoặc nhấn <b>▶️ Tiến hành đọc</b> khi đã đủ.",
        parse_mode="HTML",
    )
    # Mark update as handled so conv_handler does NOT also process this photo
    raise ApplicationHandlerStop


# ─────────────────────────────────────────────
# MULTI-IMAGE: "↩️ Trở về" — cancel and return to main menu
# ─────────────────────────────────────────────
async def handle_multi_go_back(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancel multi-image mode and return to main menu."""
    bot_state = context.user_data.get("bot_state")
    if bot_state not in (
        BotState.MULTI_IMAGE_COLLECTING,
        BotState.MULTI_IMAGE_SELECTING_MODEL,
        BotState.MULTI_IMAGE_PROCESSING,
        BotState.MULTI_IMAGE_REVIEW,
        BotState.MULTI_IMAGE_SAVING,
    ):
        # Not in a multi-image state — ignore or show main menu
        context.user_data["bot_state"] = BotState.NORMAL
        await show_main_menu(update.message, "📋 Menu chính:")
        return

    # Clear all multi-image temporary state
    for key in ["multi_images", "multi_selected_engine",
                "multi_ocr_results", "multi_classified"]:
        context.user_data.pop(key, None)
    context.user_data["bot_state"] = BotState.NORMAL

    logging.info(f"[MULTI] User {update.effective_user.id} returned to main menu")

    await show_main_menu(
        update.message,
        "↩️ Đã hủy và quay về menu chính.\n\n"
        "Chọn chức năng bên dưới:"
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "▶️ Tiến hành đọc" — verify images, show model selector
# ─────────────────────────────────────────────
async def handle_multi_proceed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User pressed Tiến hành đọc — validate image count then show model picker."""
    bot_state = context.user_data.get("bot_state")
    if bot_state != BotState.MULTI_IMAGE_COLLECTING:
        # Not in collecting state — silently ignore
        return

    images = context.user_data.get("multi_images", [])
    if not images:
        await update.message.reply_text(
            "⚠️ Vui lòng gửi ít nhất một hình trước khi tiến hành đọc."
        )
        return

    context.user_data["bot_state"] = BotState.MULTI_IMAGE_SELECTING_MODEL
    logging.info(f"[MULTI] User {update.effective_user.id} proceeding with {len(images)} image(s)")

    # Hide bottom keyboard, then show inline model selector
    await hide_bottom_menu(
        update.message,
        f"🤖 Đã nhận <b>{len(images)}</b> hình.\n\n"
        "Vui lòng chọn model OCR:",
    )
    await update.message.reply_text(
        "Chọn model:",
        reply_markup=_multi_engine_keyboard(),
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: OCR model selected → run OCR concurrently
# ─────────────────────────────────────────────
async def handle_multi_engine_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle multi-image OCR model callback → run OCR on all images concurrently."""
    query = update.callback_query
    await query.answer()

    if context.user_data.get("bot_state") != BotState.MULTI_IMAGE_SELECTING_MODEL:
        await query.edit_message_text("⚠️ Trạng thái không hợp lệ. Vui lòng bắt đầu lại.")
        return

    engine = query.data  # e.g. "multi_engine:gemini2"
    if engine == CB_MULTI_PADDLE:
        engine_name = "Paddle OCR"
        endpoint    = PADDLE_ENDPOINT
    else:
        model_map = {
            CB_MULTI_GEMINI_1: (GEMINI_MODEL,   1),
            CB_MULTI_GEMINI_2: (GEMINI_MODEL_2, 2),
            CB_MULTI_GEMINI_3: (GEMINI_MODEL_3, 3),
            CB_MULTI_GEMINI_4: (GEMINI_MODEL_4, 4),
            CB_MULTI_GEMINI_5: (GEMINI_MODEL_5, 5),
        }
        model_name, model_index = model_map.get(engine, (GEMINI_MODEL, 1))
        engine_name = f"Gemini {model_name}"
        endpoint    = f"{GEMINI_ENDPOINT}?model_index={model_index}"

    context.user_data["multi_selected_engine"] = engine_name
    context.user_data["bot_state"] = BotState.MULTI_IMAGE_PROCESSING

    images: list = context.user_data.get("multi_images", [])
    user_id = query.from_user.id

    # Show a single progress message (edit it as we go)
    await query.edit_message_text(
        f"⏳ Đang đọc <b>{len(images)}</b> hình ảnh với <b>{html.escape(engine_name)}</b>...\n\n"
        "Vui lòng đợi trong giây lát.",
        parse_mode="HTML",
    )

    logging.info(f"[MULTI] Starting concurrent OCR for {len(images)} images | engine={engine_name}")

    # ── Concurrent OCR (timed) ───────────────────────────────────────────────
    import time as _time
    tasks = [
        _ocr_one_image(context.bot, file_id, endpoint, i + 1)
        for i, file_id in enumerate(images)
    ]
    _ocr_start = _time.perf_counter()
    try:
        raw_results = await asyncio.gather(*tasks)
        _ocr_elapsed = round(_time.perf_counter() - _ocr_start, 1)
        logging.info(f"[MULTI] OCR finished in {_ocr_elapsed}s for {len(images)} images")
    except Exception:
        _ocr_elapsed = round(_time.perf_counter() - _ocr_start, 1)
        logging.exception(f"[MULTI] Unexpected error during asyncio.gather after {_ocr_elapsed}s")
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="❌ Không thể đọc hình ảnh.\n\nVui lòng thử lại."
        )
        context.user_data["bot_state"] = BotState.MULTI_IMAGE_COLLECTING
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="Quay lại thu thập ảnh:",
            reply_markup=MULTI_IMAGE_KEYBOARD,
        )
        return

    # ── Apply overrides & classification ────────────────────────────────────
    load_user_config(user_id, context)
    classified = []
    seen_codes: set[str] = set()

    for raw in raw_results:
        kv = raw["kv"]
        error = raw["error"]

        if error or not kv:
            classified.append({
                "kv": kv, "markdown": raw.get("markdown", ""),
                "valid": False, "duplicate": False, "within_batch_dup": False,
                "error": error or "OCR trả về rỗng",
            })
            continue

        # Apply workshop/location from session
        kv = _apply_context_overrides(kv, context, user_id)
        # Keep the status the label actually showed (the OCR layer already
        # normalised "hdbt" -> "Đang hoạt động"). Only fall back to the default
        # when the label carried no status at all — overwriting a real reading
        # with a hardcoded value would lose information the operator needs.
        if not (kv.get("status") or "").strip():
            kv["status"] = DEFAULT_STATUS

        mmtb = _get_kv(kv, "Mã MMTB").strip()
        is_valid = (
            validate_mmtb(mmtb)
            and mmtb not in ("", "—", "CHƯA CÓ MÃ")
        )

        # Within-batch duplicate check
        within_batch_dup = False
        if is_valid:
            norm_code = mmtb.upper()
            if norm_code in seen_codes:
                within_batch_dup = True
            else:
                seen_codes.add(norm_code)

        classified.append({
            "kv": kv, "markdown": raw.get("markdown", ""),
            "valid": is_valid,
            "duplicate": False,       # Google Sheet check happens next
            "within_batch_dup": within_batch_dup,
            "error": None,
        })

    # ── Google Sheet duplication check (sequential to avoid rate-limits) ─────
    try:
        for m in classified:
            if not m["valid"] or m["within_batch_dup"]:
                continue
            mmtb = _get_kv(m["kv"], "Mã MMTB").strip()
            m["duplicate"] = await duplicate_service.check_duplication_code(mmtb)
    except Exception as e:
        logging.exception("[MULTI] Error during duplication check")
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="❌ Không thể kiểm tra dữ liệu trên Excel.\n\nVui lòng thử lại sau."
        )
        context.user_data["bot_state"] = BotState.MULTI_IMAGE_COLLECTING
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="Quay lại thu thập ảnh:",
            reply_markup=MULTI_IMAGE_KEYBOARD,
        )
        return

    context.user_data["multi_classified"] = classified
    context.user_data["bot_state"] = BotState.MULTI_IMAGE_REVIEW

    # ── Show results ─────────────────────────────────────────────────────────
    result_text = _format_multi_results(classified, _ocr_elapsed)

    valid_saveable = sum(
        1 for m in classified
        if m["valid"] and not m["duplicate"] and not m["within_batch_dup"]
    )

    # Edit the progress message to show summary
    try:
        await query.edit_message_text(
            result_text,
            parse_mode="HTML",
        )
    except Exception:
        # If edit fails (e.g. message too old), send a new one
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=result_text,
            parse_mode="HTML",
        )

    # Confirmation message with inline buttons (keyboard stays hidden)
    if valid_saveable > 0:
        confirm_text = (
            f"Bạn có muốn lưu <b>{valid_saveable}</b> thiết bị hợp lệ vào Google Sheets không?"
        )
    else:
        confirm_text = (
            "⚠️ Không có thiết bị hợp lệ nào để lưu.\n"
            "Tất cả đều không hợp lệ hoặc đã tồn tại."
        )

    save_kb = [
        [InlineKeyboardButton("💾 Lưu dữ liệu máy", callback_data=CB_MULTI_SAVE)],
        [InlineKeyboardButton("❌ Hủy",              callback_data=CB_MULTI_CANCEL)],
    ]
    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text=confirm_text,
        reply_markup=InlineKeyboardMarkup(save_kb),
        parse_mode="HTML",
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "💾 Lưu dữ liệu máy" — save valid machines
# ─────────────────────────────────────────────
async def handle_multi_save_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if context.user_data.get("bot_state") != BotState.MULTI_IMAGE_REVIEW:
        await query.edit_message_text("⚠️ Trạng thái không hợp lệ. Vui lòng bắt đầu lại.")
        return

    context.user_data["bot_state"] = BotState.MULTI_IMAGE_SAVING
    classified: list = context.user_data.get("multi_classified", [])

    valid_machines = [
        m for m in classified
        if m["valid"] and not m["duplicate"] and not m["within_batch_dup"]
    ]

    if not valid_machines:
        await query.edit_message_text(
            "⚠️ Không có thiết bị hợp lệ nào để lưu.\n"
            "Quay lại thu thập ảnh:",
        )
        context.user_data["bot_state"] = BotState.MULTI_IMAGE_COLLECTING
        context.user_data["multi_images"] = []
        context.user_data.pop("multi_classified", None)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="Sẵn sàng nhận ảnh mới:",
            reply_markup=MULTI_IMAGE_KEYBOARD,
        )
        return

    await query.edit_message_text(
        f"💾 Đang lưu <b>{len(valid_machines)}</b> thiết bị vào Google Sheets...",
        parse_mode="HTML",
    )
    logging.info(f"[MULTI] Saving {len(valid_machines)} valid machines")

    chat_id = query.message.chat_id
    try:
        ocr_results = [
            OCRResult(markdown=m["markdown"], key_value=m["kv"])
            for m in valid_machines
        ]
        inserted = await sheet_service.append_results(
            ocr_results, "TELEGRAM_MULTI", force=False
        )
    except (SheetsUnavailableError, SheetsWriteError) as exc:
        logging.error(f"[MULTI] Write failed: {exc}")
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Lưu vào Google Sheets thất bại</b>\n\n"
                f"<code>{html.escape(str(exc))}</code>"
            ),
            parse_mode="HTML",
        )
        inserted = []
    except Exception as exc:
        logging.exception("[MULTI] Failed to save to Google Sheets")
        await context.bot.send_message(
            chat_id=chat_id,
            text="❌ Không thể lưu dữ liệu.\n\nVui lòng thử lại.",
        )
        inserted = []

    if inserted:
        skipped = len(valid_machines) - len(inserted)
        note = f"\n\n⚠️ Bỏ qua <b>{skipped}</b> mã đã tồn tại trong Sheet." if skipped > 0 else ""

        logging.info(f"[MULTI] Saved {len(inserted)} machines successfully")

        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"✅ <b>Đã lưu thành công {len(inserted)} thiết bị vào Google Sheets!</b>{note}\n\n"
                "Bạn có thể tiếp tục gửi ảnh để đọc lô tiếp theo."
            ),
            parse_mode="HTML",
        )

        # Batch QR only for codes that were really written, so we never print a
        # QR for a row that was skipped as a duplicate.
        inserted_set = {code.strip().lower() for code in inserted}
        qr_records = [
            m["kv"] for m in valid_machines
            if _normalize(_get_kv(m["kv"], "Mã MMTB")) in inserted_set
        ]
        await persistence._send_batch_qr(context, chat_id, qr_records)
    elif valid_machines:
        # Nothing written because every code already existed (or the write failed,
        # in which case the user was already told above).
        pass


    # ── Restore multi-image state for next batch ──────────────────────────
    context.user_data["bot_state"]   = BotState.MULTI_IMAGE_COLLECTING
    context.user_data["multi_images"] = []
    context.user_data.pop("multi_classified", None)
    context.user_data.pop("multi_selected_engine", None)

    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text="📚 Sẵn sàng nhận lô ảnh mới. Gửi ảnh hoặc nhấn <b>↩️ Trở về</b> để về menu chính.",
        reply_markup=MULTI_IMAGE_KEYBOARD,
        parse_mode="HTML",
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "❌ Hủy" — cancel review, return to collecting
# ─────────────────────────────────────────────
async def handle_multi_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "❌ Đã hủy. Không có dữ liệu nào được lưu."
    )

    # Clear batch but stay in multi-image mode
    context.user_data["bot_state"]   = BotState.MULTI_IMAGE_COLLECTING
    context.user_data["multi_images"] = []
    context.user_data.pop("multi_classified", None)
    context.user_data.pop("multi_selected_engine", None)

    logging.info(f"[MULTI] User {query.from_user.id} cancelled review; returning to collecting")

    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text="📚 Sẵn sàng nhận lô ảnh mới. Gửi ảnh hoặc nhấn <b>↩️ Trở về</b> để về menu chính.",
        reply_markup=MULTI_IMAGE_KEYBOARD,
        parse_mode="HTML",
    )


