"""Handlers for field correction loop, field picker menu, and MMTB warning callbacks."""

import html
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes, ConversationHandler

from app.utils.validators import is_blank_mmtb, validate_mmtb
from bot.constants import (
    CB_MMTB_BLANK,
    CB_MMTB_EDIT,
    CB_MMTB_FORCE_SAVE,
    CLEARABLE_FIELDS,
    FIELDS,
    NAME_SUGGESTIONS_KEY,
    NO_CODE_PLACEHOLDER,
    NOTE_KEY, PICKER_FIELDS,
    STATUS_BY_CALLBACK,
)
from bot.handlers import field_picker_flow, note_flow, save_core
from bot.states import EDIT_FIELD
from bot.ui import field_picker as _picker
from bot.ui.keyboards import _picker_slot_key
from bot.utils.kv import _get_kv, _mark_edited


async def handle_mmtb_warn_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    data = query.data
    source = context.user_data.get("mmtb_warn_source", "TELEGRAM_CONFIRM")
    
    if data == CB_MMTB_FORCE_SAVE:
        user_id = query.from_user.id
        kv = context.user_data.get("kv", {})
        mmtb = _get_kv(kv, "Mã MMTB")
        logging.warning(
            f"[MMTB_VALIDATION] User force-saved invalid code '{mmtb}' — source={source} user_id={user_id}"
        )
        return await save_core._run_duplication_check_and_save(query, context, source)
        
    elif data == CB_MMTB_BLANK:
        # The machine has no plate at all. Write the sheet's own "no code"
        # phrase and carry on saving — the operator should not have to invent
        # a code for a machine that simply has none.
        kv = context.user_data.setdefault("kv", {})
        kv["Mã MMTB"] = NO_CODE_PLACEHOLDER
        context.user_data["kv"] = kv
        _mark_edited(context, "Mã MMTB")
        logging.info(
            f"[MMTB_VALIDATION] User chose blank → '{NO_CODE_PLACEHOLDER}' "
            f"— source={source} user_id={query.from_user.id}"
        )
        await query.edit_message_text(
            f"⛔ Đã chọn để trống — sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>.",
            parse_mode="HTML",
        )
        return await save_core._run_duplication_check_and_save(query, context, source)

    elif data == CB_MMTB_EDIT:
        context.user_data["field_index"] = 1
        context.user_data["mmtb_single_edit"] = True
        
        await query.edit_message_text(
            "✏️ *Sửa mã MMTB...*\n\n"
            "Nhập giá trị mới hoặc chọn:",
            parse_mode="Markdown",
        )
        return await field_picker_flow._ask_next_field(context, query.message.chat_id)


async def handle_name_suggestion_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """Apply a suggested machine name, or fall back to typing one.

    Registered in both ``EDIT_FIELD`` and ``EDIT_PICK``: the prompt is shown from
    both states, and a callback with no handler in the current state is dropped
    by Telegram silently (200 OK, nothing happens, nothing logged).
    """
    from bot.services import name_suggestion_service

    query = update.callback_query
    await query.answer()

    kind, index = name_suggestion_service.parse_name_target(query.data or "")

    if kind == "new":
        await query.edit_message_text(
            "✏️ <b>Nhập tên thiết bị</b>\n\nGửi tin nhắn chứa tên máy.",
            parse_mode="HTML",
        )
        return EDIT_FIELD

    suggestion = name_suggestion_service.resolve_suggestion(
        context.user_data.get(NAME_SUGGESTIONS_KEY), index
    )
    if suggestion is None:
        # Stale button (the list was rebuilt) — re-ask instead of crashing.
        logging.info(f"[NAME_SUGGEST] Ignoring stale callback: {query.data!r}")
        await query.edit_message_text(
            "⚠️ Danh sách gợi ý đã cũ. Vui lòng nhập tên máy bằng tay.",
            parse_mode="HTML",
        )
        return EDIT_FIELD

    name = suggestion["name"]
    kv = context.user_data.setdefault("kv", {})
    kv["machine_name"] = name
    context.user_data["kv"] = kv
    _mark_edited(context, "machine_name")

    # Prefill the fields that come with the template. Only Model: Mã MMTB and
    # Vị trí are unique to each physical machine, and Xưởng is chosen per
    # machine too, so filling them from a template would be wrong more often
    # than right.
    #
    # A field the operator already typed is never overwritten — the template is
    # a starting point, not an authority.
    filled = []
    model = (suggestion.get("model") or "").strip()
    if model and not (kv.get("Model") or "").strip() and not context.user_data.get("manual_model_skipped"):
        kv["Model"] = model
        # Without this the column is not in `edited_keys`, so the sheet update
        # would skip it and the prefilled model would silently not be saved.
        _mark_edited(context, "Model")
        filled.append(f"Model: <code>{html.escape(model)}</code>")

    note = f"✔️ Đã chọn tên: <code>{html.escape(name)}</code>"
    if filled:
        note += "\n📦 Điền sẵn " + " · ".join(filled)
    await query.edit_message_text(note, parse_mode="HTML")

    # Return to wherever the operator came from: the menu if they jumped here
    # from it, otherwise the next field in the sequential loop.
    if context.user_data.get("picker_index") is not None:
        return await field_picker_flow._back_to_picker(context, query.message.chat_id, note)

    context.user_data["field_index"] = context.user_data.get("field_index", 0) + 1
    return await field_picker_flow._ask_next_field(context, query.message.chat_id)


async def handle_pick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the field menu: jump to a field, finish, or restart."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""
    kind, idx = _picker.parse_pick_target(data)

    if kind == "done":
        # "Xong, lưu lại" must always go straight to the summary. Previously it
        # fell through to the sequential loop when no field was open, so the
        # user had to skip all six fields before the save button appeared.
        context.user_data.pop("picker_index", None)
        return await field_picker_flow._show_correction_summary(context, query.message.chat_id)

    if kind == "restart":
        context.user_data.pop("picker_index", None)
        context.user_data["field_index"] = 0
        # Stay in the menu: "sửa từ đầu" in a menu-driven flow means starting
        # over from the list, not being marched through every field again.
        await query.edit_message_text(
            "🔁 <b>Sửa lại từ đầu.</b> Chọn trường cần sửa:",
            parse_mode="HTML",
        )
        return await field_picker_flow._show_field_picker(context, query.message.chat_id)

    if kind == "menu":
        # Back to the list without saving. `picker_index` must be cleared, or
        # the next typed value would be written into the field the operator
        # just abandoned.
        context.user_data.pop("picker_index", None)
        return await field_picker_flow._show_field_picker(
            context, query.message.chat_id, edit_message=query.edit_message_text
        )

    if kind != "field" or not 0 <= idx < len(PICKER_FIELDS):
        # Stale button (field list changed) — show the menu again rather than crash.
        logging.info(f"[PICKER] Ignoring unknown callback data: {data!r}")
        return await field_picker_flow._show_field_picker(
            context, query.message.chat_id, edit_message=query.edit_message_text
        )

    return await field_picker_flow._prompt_field(
        context, query.message.chat_id, idx, edit_message=query.edit_message_text
    )


async def handle_field_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_input  = update.message.text.strip()
    # `picker_index` wins when the operator jumped here from the menu.
    idx        = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)
    kv         = context.user_data.setdefault("kv", {})

    # The menu offers NOTE as one extra slot. Typing text for it must behave
    # like the NOTE prompt (normalise + cap + mark edited) rather than going
    # through the generic field path, which knows nothing about column G.
    if _picker_slot_key(idx) == NOTE_KEY:
        return await note_flow._store_note_and_return(
            update, context, raw_input, return_to_picker=True
        )

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await update.message.reply_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
        )
        return ConversationHandler.END

    label, key = FIELDS[idx]

    # Only codes and coordinates are upper-cased. Doing it to every field
    # rewrote machine names and models ("Máy hàn" -> "MÁY HÀN"), which is data
    # the operator typed and did not ask to change.
    if key in ("Mã MMTB", "Vị trí"):
        user_input = raw_input.upper()
    else:
        user_input = raw_input

    # Flow 1: manual-add Validation Guard
    if key == "Mã MMTB" and context.user_data.get("is_manual_add"):
        # "-" means "leave it as is". When what is there is blank, the machine
        # has no plate: write the sheet's own "no code" phrase so the row can be
        # saved at all — the old code compared `_get_kv`'s own "—" marker
        # against the B# pattern and rejected it, leaving the operator stuck on
        # a machine that simply has no plate.
        target_val = (kv.get(key) or "").strip() if user_input == "-" else user_input

        if is_blank_mmtb(target_val):
            kv[key] = NO_CODE_PLACEHOLDER
            context.user_data["kv"] = kv
            _mark_edited(context, key)
            blank_note = (
                f"⛔ Chưa có mã — sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>"
            )
            await update.message.reply_text(blank_note, parse_mode="HTML")
            if context.user_data.get("picker_index") is not None:
                return await field_picker_flow._back_to_picker(
                    context, update.message.chat_id, blank_note
                )
            if context.user_data.get("mmtb_single_edit"):
                context.user_data.pop("mmtb_single_edit", None)
                return await field_picker_flow._show_correction_summary(context, update.message.chat_id)
            context.user_data["field_index"] = idx + 1
            return await field_picker_flow._ask_next_field(context, update.message.chat_id)

        if not validate_mmtb(target_val):
            logging.warning(
                f"[MMTB_VALIDATION] Invalid code '{target_val}' — source=manual_add user_id={update.effective_user.id}"
            )
            keyboard = [[InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip")]]
            await update.message.reply_text(
                "❌ <b>Mã MMTB không hợp lệ.</b>\n\n"
                "Định dạng hợp lệ: <code>B########</code> (chữ B in hoa theo sau bởi đúng 8 chữ số)\n"
                "Ví dụ: <code>B22400711</code>\n\n"
                "Vui lòng nhập lại hoặc chọn:",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="HTML",
            )
            return EDIT_FIELD

    if user_input == "-":
        current = _get_kv(kv, key)
        note = f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>"
    else:
        kv[key] = user_input
        context.user_data["kv"] = kv
        # Remember this column as edited so the sheet update writes it — and
        # only it.
        _mark_edited(context, key)
        note = f"✔️ Đã cập nhật <b>{label}</b>: <code>{html.escape(user_input)}</code>"

    # Started from the field menu → go back to it instead of marching forward.
    if context.user_data.get("picker_index") is not None:
        await update.message.reply_text(note, parse_mode="HTML")
        return await field_picker_flow._back_to_picker(context, update.message.chat_id, note)

    await update.message.reply_text(note, parse_mode="HTML")

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await field_picker_flow._show_correction_summary(context, update.message.chat_id)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await field_picker_flow._ask_next_field(context, update.message.chat_id)


async def handle_status_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    status_data = query.data

    # Prefer the menu's index: it is set explicitly when a field prompt is
    # shown, whereas `field_index` is a sequential cursor that may point
    # somewhere else. Falling back keeps the plain sequential flow working.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    if status_data == "status:keep":
        chosen_status = _get_kv(kv, key)
        note = f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(chosen_status)}</code>"
        await query.edit_message_text(text=note, parse_mode="HTML")
    else:
        chosen_status = STATUS_BY_CALLBACK.get(status_data)
        if not chosen_status:
            await query.edit_message_text(
                "⚠️ Trạng thái không hợp lệ. Chọn lại giúp mình nhé.",
            )
            return EDIT_FIELD

        # Write to the key of the field that was actually asked.
        kv[key] = chosen_status
        context.user_data["kv"] = kv
        _mark_edited(context, key)
        note = f"✔️ Đã cập nhật <b>{label}</b>: <code>{html.escape(chosen_status)}</code>"
        await query.edit_message_text(text=note, parse_mode="HTML")

    if context.user_data.get("picker_index") is not None:
        return await field_picker_flow._back_to_picker(context, query.message.chat_id, note)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await field_picker_flow._ask_next_field(context, query.message.chat_id)


async def handle_field_clear_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🚫 Không có thông tin — clear one field on purpose.

    OCR reads what is printed, not what is true: a reflection can look like a
    model number and a smudged line like a workshop. Without this button the
    operator's only options were to keep the wrong value or to retype the whole
    row later, so the sheet slowly filled with plausible-looking nonsense.

    Most fields are set to an empty string, which is what makes the sheet update
    write an empty cell over the old value. **Mã MMTB is the exception**: it
    gets :data:`NO_CODE_PLACEHOLDER` instead, because an empty column B cannot
    be told apart from a half-finished row, and the phrase is already exempt
    from the duplicate check and from the QR deep link.
    """
    query = update.callback_query
    await query.answer()

    # The menu's index is authoritative when the operator jumped here from it;
    # the sequential cursor is only a fallback.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    if key not in CLEARABLE_FIELDS:
        # A stale button from an older message, or a field that must keep a
        # value. Re-ask instead of writing something invalid.
        logging.info(f"[FIELD_CLEAR] Refusing to clear {key!r}")
        await query.edit_message_text(
            f"⚠️ Không thể để trống <b>{label}</b>. Vui lòng chọn giá trị khác.",
            parse_mode="HTML",
        )
        return EDIT_FIELD

    if key == "Mã MMTB":
        # A machine with no plate is a normal case on the shop floor. The
        # sheet's own phrase keeps the row readable and is already exempt from
        # the duplicate check, so several untagged machines can coexist.
        kv[key] = NO_CODE_PLACEHOLDER
        note = (
            f"🚫 <b>{label}</b>: không có mã — sẽ lưu là "
            f"<code>{NO_CODE_PLACEHOLDER}</code>"
        )
    else:
        kv[key] = ""
        note = f"🚫 <b>{label}</b>: để trống (không có thông tin)"

    context.user_data["kv"] = kv
    # Marked edited so the column is written: an untouched field keeps whatever
    # the row already had, and "cleared" must not be confused with "untouched".
    _mark_edited(context, key)

    await query.edit_message_text(note, parse_mode="HTML")

    if context.user_data.get("picker_index") is not None:
        return await field_picker_flow._back_to_picker(context, query.message.chat_id, note)

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await field_picker_flow._show_correction_summary(context, query.message.chat_id)

    context.user_data["field_index"] = idx + 1
    return await field_picker_flow._ask_next_field(context, query.message.chat_id)


async def handle_edit_keep_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # Same rule as the other field callbacks: the menu's index is authoritative.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    current = _get_kv(kv, key)

    # Flow 1: manual-add Validation Guard
    if key == "Mã MMTB" and context.user_data.get("is_manual_add"):
        # "Giữ nguyên" on a blank code is the same case as a machine with no
        # plate: write the sheet's own "no code" phrase instead of blocking the
        # save with a format warning the operator cannot act on.
        if is_blank_mmtb(current):
            kv["Mã MMTB"] = NO_CODE_PLACEHOLDER
            _mark_edited(context, key)
            note = f"⛔ Chưa có mã — sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>"
            await query.edit_message_text(text=note, parse_mode="HTML")
            if context.user_data.get("picker_index") is not None:
                return await field_picker_flow._back_to_picker(context, query.message.chat_id, note)
            context.user_data["field_index"] = idx + 1
            return await field_picker_flow._ask_next_field(context, query.message.chat_id)

        if not validate_mmtb(current):
            logging.warning(
                f"[MMTB_VALIDATION] Invalid code '{current}' kept in manual_add — user_id={query.from_user.id}"
            )
            keyboard = [[InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip")]]
            await query.edit_message_text(
                text="❌ <b>Mã MMTB không hợp lệ.</b>\n\n"
                     "Định dạng hợp lệ: <code>B########</code> (chữ B in hoa theo sau bởi đúng 8 chữ số)\n"
                     "Ví dụ: <code>B22400711</code>\n\n"
                     "Vui lòng nhập lại hoặc chọn:",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="HTML",
            )
            return EDIT_FIELD

    await query.edit_message_text(
        text=f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>",
        parse_mode="HTML",
    )

    if context.user_data.get("picker_index") is not None:
        return await field_picker_flow._back_to_picker(
            context,
            query.message.chat_id,
            f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>",
        )

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await field_picker_flow._show_correction_summary(context, query.message.chat_id)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await field_picker_flow._ask_next_field(context, query.message.chat_id)


async def handle_edit_skip_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """⏭️ Bỏ qua handler: keep value in /f, blank (or CHƯA CÓ MÃ) in /n."""
    query = update.callback_query
    await query.answer()

    # Menu index wins; the sequential cursor is only a fallback.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv  = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    is_manual = context.user_data.get("is_manual_add", False)

    if is_manual:
        # Manual-add flow: Mã MMTB → CHƯA CÓ MÃ; other fields → blank
        if key == "Mã MMTB":
            kv[key] = NO_CODE_PLACEHOLDER
            note = (
                f"⏭️ Bỏ qua <b>{label}</b> → sẽ lưu là "
                f"<code>{NO_CODE_PLACEHOLDER}</code>"
            )
        else:
            kv[key] = ""
            note = f"⏭️ Đã bỏ qua <b>{label}</b>"
        context.user_data["kv"] = kv
        await query.edit_message_text(text=note, parse_mode="HTML")
    else:
        # /f re-edit flow or warning re-edit flow: skip = keep existing value unchanged
        current = _get_kv(kv, key)
        note = f"⏭️ Bỏ qua — giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>"
        await query.edit_message_text(text=note, parse_mode="HTML")

    if context.user_data.get("picker_index") is not None:
        return await field_picker_flow._back_to_picker(context, query.message.chat_id, note)

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await field_picker_flow._show_correction_summary(context, query.message.chat_id)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await field_picker_flow._ask_next_field(context, query.message.chat_id)


