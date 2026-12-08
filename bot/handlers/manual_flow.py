"""Manual equipment entry flow (/n) handlers."""

import asyncio
import html
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes, ConversationHandler

from app.schemas import OCRResult
from bot.constants import (
    CB_MANUAL_EDIT,
    CB_MANUAL_SAVE,
    EDITED_KEYS,
    NO_CODE_PLACEHOLDER,
    _NOTE_ASKED,
)
from bot.handlers import field_picker_flow, save_core
from bot.services import model_lookup_service as _model_lookup
from bot.services import persistence, settings_service
from bot.services.settings_service import (
    get_user_location,
    get_user_workshop,
    load_user_config,
)
from bot.states import MANUAL_ENTER_MODEL, MANUAL_ENTER_NAME
from bot.ui.keyboards import get_position_adjustment_keyboard
from bot.utils.kv import _clear_manual_model_state, _mark_edited


async def new_manual_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for /n. Starts a manual field-by-field equipment add flow."""
    _clear_manual_model_state(context)
    for key in (
        "sheets_saved",
        "picker_index",
        EDITED_KEYS,
        _NOTE_ASKED,
        "force_dup",
        "mmtb_single_edit",
    ):
        context.user_data.pop(key, None)
    user_id = update.effective_user.id
    load_user_config(user_id, context)

    # Pre-fill kv with the user's saved workshop and location as defaults
    kv: dict = {}
    ws  = context.user_data.get("workshop") or get_user_workshop(user_id)
    pos = context.user_data.get("current_position") or settings_service.get_user_location(user_id)
    if ws:
        kv["Xưởng"] = ws
    if pos:
        kv["Vị trí"] = pos

    context.user_data["kv"]              = kv
    context.user_data["markdown_text"]   = ""
    context.user_data["engine_name"]     = "Nhập tay"
    context.user_data["processing_time"] = "—"
    context.user_data["field_index"]     = 0
    context.user_data["is_manual_add"]   = True

    await update.message.reply_text(
        "✍️ <b>Thêm thiết bị thủ công</b>\n\n"
        "Trả lời lần lượt 6 trường, hoặc bấm <b>📋 Chọn field khác để sửa</b> "
        "để nhảy thẳng tới trường cần nhập.\n"
        "Gửi <code>-</code> để bỏ qua một trường.\n\n"
        f"💡 Máy chưa có tem? Bấm <b>⛔ Máy không có tem</b> ở bước Mã MMTB — "
        f"bot sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>.",
        parse_mode="HTML",
    )
    return await _ask_manual_model(context, update.message.chat_id)


def _apply_resolved_model(
    context: ContextTypes.DEFAULT_TYPE, model: str, name: str
) -> None:
    """Store the resolved (model, machine_name) pair and advance to Mã MMTB."""
    kv = context.user_data.setdefault("kv", {})
    kv["Model"] = model
    kv["machine_name"] = name
    context.user_data["kv"] = kv
    _mark_edited(context, "Model")
    _mark_edited(context, "machine_name")
    context.user_data["manual_model_resolved"] = True
    for key in (
        "manual_model_suggestions",
        "manual_pending_model",
        "manual_model_msg_id",
    ):
        context.user_data.pop(key, None)
    context.user_data["field_index"] = 1


async def _ask_manual_model(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> int:
    """Prompt the operator to enter the machine's MODEL at the start of /n."""
    # "Bỏ qua" is offered from the very first prompt, not only after a failed
    # lookup: a machine whose plate is missing or unreadable has no model to
    # type, and without this button the operator would be stuck on this step
    # with nothing but "Huỷ" — the old /n went straight to the field loop, so
    # removing that escape hatch would be a regression.
    keyboard = [
        [
            InlineKeyboardButton(
                "⏭️ Bỏ qua (không có model)",
                callback_data=f"{_model_lookup.CB_MODEL_PREFIX}s:0",
            )
        ],
        [InlineKeyboardButton("✖️ Huỷ", callback_data=f"{_model_lookup.CB_MODEL_PREFIX}c")],
    ]
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "📦 <b>Nhập Model thiết bị</b>\n\n"
            "Nhập <b>Model</b> của máy để bot tự động điền tên thiết bị "
            "(ví dụ: <code>HKMG500</code>, <code>TTC-500T</code>).\n\n"
            "<i>Gửi /cancel để huỷ.</i>"
        ),
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )
    return MANUAL_ENTER_MODEL


async def handle_manual_model_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Look up the typed MODEL in master data (Cases A, B, C)."""
    user_input_model = _model_lookup.collapse_spaces(update.message.text or "")
    if not user_input_model:
        await update.message.reply_text(
            "⚠️ Bạn chưa nhập Model. Vui lòng nhập <b>Model</b> của thiết bị "
            "(hoặc gửi /cancel để huỷ):",
            parse_mode="HTML",
        )
        return MANUAL_ENTER_MODEL

    master_entries = await asyncio.to_thread(_model_lookup.load_cached)
    result = _model_lookup.find_matches(user_input_model, master_entries)
    kind = result.kind
    exact_entry = result.exact_entry
    suggestions = result.suggestions

    # Tier 1, single canonical hit: auto-fill using the sheet's original model.
    if kind == "exact" and exact_entry is not None:
        _apply_resolved_model(context, exact_entry["model"], exact_entry["name"])
        await update.message.reply_text(
            f"✔️ Model: <code>{html.escape(exact_entry['model'])}</code> → "
            f"Tên máy: <b>{html.escape(exact_entry['name'])}</b>",
            parse_mode="HTML",
        )
        return await field_picker_flow._ask_next_field(context, update.message.chat_id)

    # Tier 1 collision / Tier 2 / Tier 3: buttons only, never auto-pick.
    seq = context.user_data.get("manual_model_seq", 0) + 1
    context.user_data["manual_model_seq"] = seq
    context.user_data["manual_model_suggestions"] = suggestions
    context.user_data["manual_pending_model"] = user_input_model

    include_add = True
    kb_rows = _model_lookup.build_model_keyboard(
        suggestions, user_input_model, seq, include_add=include_add
    )
    markup = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(label, callback_data=cb) for label, cb in row]
            for row in kb_rows
        ]
    )

    safe_input = html.escape(user_input_model)
    if kind == "partial":
        text = (
            f"🔍 Tìm thấy các model gần giống <code>{safe_input}</code>:\n\n"
            f"Chọn một model bên dưới, bấm <b>➕ Thêm model {safe_input}</b> "
            "nếu là model mới, hoặc nhập lại model khác."
        )
    else:
        text = (
            f"❓ Không tìm thấy model <code>{safe_input}</code> trong bảng mẫu.\n\n"
            f"Bấm <b>➕ Thêm model {safe_input}</b> để nhập tên máy, "
            "hoặc nhập lại model khác:"
        )

    sent = await update.message.reply_text(
        text, reply_markup=markup, parse_mode="HTML"
    )
    context.user_data["manual_model_msg_id"] = getattr(sent, "message_id", None)
    return MANUAL_ENTER_MODEL


async def handle_manual_model_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle suggestion picks, 'Thêm model ...', retry, and cancel buttons."""
    query = update.callback_query
    action, seq, index = _model_lookup.parse_model_callback(query.data or "")

    if action == "cancel":
        await query.answer()
        _clear_manual_model_state(context)
        context.user_data.clear()
        await query.edit_message_text(
            "🚫 Đã huỷ thao tác. Gửi ảnh mới hoặc dùng /n để bắt đầu lại."
        )
        return ConversationHandler.END

    # "Bỏ qua (không có model)" — the operator has no model to give (missing or
    # unreadable plate). Handled *before* the staleness check on purpose: the
    # button on the very first prompt carries seq 0 while `manual_model_seq` is
    # still unset, so the generic check would reject it as stale and the button
    # would silently do nothing. Skipping leaves Model and machine_name empty
    # and drops the operator into the normal field loop, where both can be
    # typed by hand — exactly what /n did before the model step existed.
    if action == "skip":
        await query.answer()
        _clear_manual_model_state(context)
        context.user_data["manual_model_resolved"] = False
        context.user_data["field_index"] = 0
        await query.edit_message_text(
            "⏭️ <b>Bỏ qua bước Model.</b>\n\n"
            "Bot sẽ hỏi lần lượt từng trường — nhập tay như bình thường.",
            parse_mode="HTML",
        )
        return await field_picker_flow._ask_next_field(context, query.message.chat_id)

    current_seq = context.user_data.get("manual_model_seq")
    expected_msg_id = context.user_data.get("manual_model_msg_id")
    msg_id = getattr(query.message, "message_id", None)
    is_stale = (
        current_seq is None
        or seq != current_seq
        or (
            expected_msg_id is not None
            and msg_id is not None
            and msg_id != expected_msg_id
        )
    )

    if action == "invalid" or is_stale:
        logging.info(f"[MODEL_LOOKUP] Ignoring stale/invalid callback: {query.data!r}")
        await query.answer("⚠️ Danh sách gợi ý đã cũ.", show_alert=False)
        await query.edit_message_text(
            "⚠️ Danh sách gợi ý đã cũ. Vui lòng nhập lại model hoặc chọn ở tin nhắn mới nhất.",
            parse_mode="HTML",
        )
        return MANUAL_ENTER_MODEL

    if action == "retry":
        await query.answer()
        await query.edit_message_text(
            "📦 <b>Nhập Model thiết bị</b>\n\n"
            "Vui lòng gửi lại Model cần tìm (hoặc gửi /cancel để huỷ):",
            parse_mode="HTML",
        )
        return MANUAL_ENTER_MODEL

    if action == "pick":
        entry = _model_lookup.resolve_model_suggestion(
            context.user_data.get("manual_model_suggestions"), index
        )
        if entry is None:
            logging.info(f"[MODEL_LOOKUP] Out-of-bounds suggestion index: {index}")
            await query.answer("⚠️ Danh sách gợi ý đã cũ.", show_alert=False)
            await query.edit_message_text(
                "⚠️ Danh sách gợi ý đã cũ. Vui lòng nhập lại model.",
                parse_mode="HTML",
            )
            return MANUAL_ENTER_MODEL

        await query.answer()
        _apply_resolved_model(context, entry["model"], entry["name"])
        await query.edit_message_text(
            f"✔️ Model: <code>{html.escape(entry['model'])}</code> → "
            f"Tên máy: <b>{html.escape(entry['name'])}</b>",
            parse_mode="HTML",
        )
        return await field_picker_flow._ask_next_field(context, query.message.chat_id)

    if action == "add":
        pending_model = (context.user_data.get("manual_pending_model") or "").strip()
        if not pending_model:
            await query.answer("⚠️ Phiên tìm model đã cũ.", show_alert=False)
            await query.edit_message_text(
                "⚠️ Phiên tìm model đã cũ. Vui lòng nhập lại model.",
                parse_mode="HTML",
            )
            return MANUAL_ENTER_MODEL

        await query.answer()
        existing = await asyncio.to_thread(
            lambda: _model_lookup.canonical_existing(
                pending_model, _model_lookup.load_cached()
            )
        )
        if existing:
            context.user_data["manual_model_suggestions"] = existing
            kb_rows = _model_lookup.build_model_keyboard(
                existing, pending_model, seq, include_add=False
            )
            markup = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton(label, callback_data=cb) for label, cb in row]
                    for row in kb_rows
                ]
            )
            labels = ", ".join(
                f"<code>{html.escape(e['model'])}</code>" for e in existing[:10]
            )
            await query.edit_message_text(
                f"ℹ️ Model <code>{html.escape(pending_model)}</code> đã có trong "
                f"bảng mẫu (cùng ký tự sau khi chuẩn hoá): {labels}.\n\n"
                "Chọn model có sẵn bên dưới — không tạo dòng trùng.",
                reply_markup=markup,
                parse_mode="HTML",
            )
            return MANUAL_ENTER_MODEL

        await query.edit_message_text(
            f"➕ <b>Thêm model mới:</b> <code>{html.escape(pending_model)}</code>\n\n"
            "✏️ Nhập <b>tên thiết bị</b> cho model này (gửi /cancel để huỷ):",
            parse_mode="HTML",
        )
        return MANUAL_ENTER_NAME

    await query.answer()
    return MANUAL_ENTER_MODEL


async def handle_manual_name_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Receive the machine name for a new model, save to sheet index 1, and continue."""
    pending_model = (context.user_data.get("manual_pending_model") or "").strip()
    if not pending_model:
        return await _ask_manual_model(context, update.message.chat_id)

    machine_name = _model_lookup.collapse_spaces(update.message.text or "")
    if not machine_name:
        await update.message.reply_text(
            "⚠️ Tên thiết bị không được để trống. Vui lòng nhập tên máy "
            "(hoặc gửi /cancel để huỷ):",
            parse_mode="HTML",
        )
        return MANUAL_ENTER_NAME

    result = await asyncio.to_thread(
        _model_lookup.append_model, pending_model, machine_name
    )

    saved_model = pending_model
    saved_name = machine_name
    if result.get("duplicate") and result.get("existing"):
        saved_model = result["existing"]["model"]
        saved_name = result["existing"]["name"]

    _apply_resolved_model(context, saved_model, saved_name)

    safe_model = html.escape(saved_model)
    safe_name = html.escape(saved_name)
    if result.get("saved"):
        msg = f"✔️ Đã lưu model mới: <code>{safe_model}</code> → <b>{safe_name}</b>"
    elif result.get("duplicate"):
        msg = (
            f"ℹ️ Model <code>{html.escape(pending_model)}</code> đã có trong bảng mẫu "
            f"dưới dạng <code>{safe_model}</code>. "
            f"Tiếp tục với tên: <b>{safe_name}</b>"
        )
    else:
        err = html.escape(str(result.get("error") or "lỗi không xác định"))
        msg = (
            f"⚠️ Không lưu được model mới vào Google Sheets ({err}), "
            "nhưng bạn vẫn tiếp tục với:\n"
            f"Model: <code>{safe_model}</code> → Tên máy: <b>{safe_name}</b>"
        )

    await update.message.reply_text(msg, parse_mode="HTML")
    return await field_picker_flow._ask_next_field(context, update.message.chat_id)


async def handle_stale_model_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Politely ignore model-lookup buttons pressed after leaving that step."""
    query = update.callback_query
    await query.answer("⚠️ Bước chọn model đã kết thúc.", show_alert=False)
    return None


# ─────────────────────────────────────────────
# /n flow — final save confirmation
# ─────────────────────────────────────────────
async def handle_manual_save_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_MANUAL_EDIT:
        # Back to the field menu (same reasoning as the /f flow).
        await query.edit_message_text(
            "🔁 <b>Sửa lại.</b> Chọn trường cần sửa:",
            parse_mode="HTML",
        )
        return await field_picker_flow._show_field_picker(context, query.message.chat_id)

    # ── CB_MANUAL_SAVE: append new row to Google Sheets ──
    if context.user_data.get("sheets_saved"):
        await query.edit_message_text(
            "✅ Dữ liệu đã được lưu rồi. Gửi ảnh hoặc dùng /n để tiếp tục."
        )
        context.user_data.clear()
        return ConversationHandler.END

    # The manual flow used to skip validation entirely, so a machine added with
    # an empty Mã MMTB reached the sheet with a blank column B — a row that can
    # never be found again with /sua. Validate here exactly like the OCR paths
    # do: a blank code is minted, a malformed one opens the warning step.
    warn_state = await save_core._do_mmtb_validation_check(query, context, "TELEGRAM_MANUAL")
    if warn_state is not None:
        return warn_state

    await query.edit_message_text(
        "💾 *Đang lưu dữ liệu vào Google Sheets...*",
        parse_mode="Markdown",
    )
    logging.info("[BOT] Saving to Google Sheets triggered from TELEGRAM_MANUAL step")

    kv = context.user_data["kv"]
    ocr_result = OCRResult(
        markdown=context.user_data.get("markdown_text", ""),
        key_value=kv,
    )

    chat_id = query.message.chat_id
    inserted = await persistence._persist_and_report(
        context, chat_id, [ocr_result], "TELEGRAM_MANUAL"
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

        await context.bot.send_message(
            chat_id=chat_id,
            text="✅ <b>Đã thêm thiết bị mới vào Google Sheets!</b>\n\n"
                 "💡 <b>Nhắc nhở:</b> Đừng quên kiểm tra và cập nhật vị trí mặc định của bạn bằng lệnh <code>/l [vị_trí]</code> (nếu cần thiết) khi đổi khu vực nhé!\n\n"
                 "Gửi ảnh hoặc dùng /n để thêm thiết bị tiếp theo.",
            reply_markup=reply_markup,
            parse_mode="HTML",
        )

        # QR last, best-effort. The row was captured by `_persist_and_report`
        # before this slow upload, so an untagged machine's label lands in its
        # own row even if another save happens in the meantime.
        await persistence._send_equipment_qr(
            context, chat_id, kv, row_number=context.user_data.get("saved_rows")
        )

    context.user_data.clear()
    return ConversationHandler.END


