"""Field-picker menu and sequential correction-loop prompt helpers."""

import html
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from bot.constants import (
    CB_FIELD_CLEAR,
    CB_FIND_EDIT_AGAIN,
    CB_FIND_SAVE,
    CB_MANUAL_EDIT,
    CB_MANUAL_SAVE,
    CB_NOTE_CLEAR,
    CB_NOTE_NO_CODE,
    CB_NOTE_ON_HOLD,
    CB_NOTE_REINSPECT,
    CB_NOTE_WRITE,
    CB_PICK_MENU,
    CB_SAVE_CONFIRM,
    CB_SAVE_EDIT,
    CLEARABLE_FIELDS,
    FIELDS,
    NAME_SUGGESTIONS_KEY,
    NO_CODE_PLACEHOLDER,
    NOTE_KEY,
    NOTE_LABEL,
    PICKER_FIELDS,
)
from bot.runtime import sheet_service
from bot.states import CONFIRM_SAVE, EDIT_FIELD, EDIT_PICK
from bot.ui.keyboards import (
    _name_suggestion_rows,
    _picker_markup,
    _picker_shortcut_row,
    _picker_slot_key,
    status_keyboard,
)
from bot.utils.formatting import _format_result
from bot.utils.kv import _get_kv


async def _load_name_suggestions(context: ContextTypes.DEFAULT_TYPE) -> list:
    """Machine-name templates, most useful first; ``[]`` on any failure.

    Two sources, in order:

    1. The hand-maintained template tab (``Danh sách các mẫu máy``), read once
       and cached in RAM — showing the list costs nothing after the first call.
    2. The names already in the equipment sheet, ranked by how often they are
       used. This is the fallback for a sheet that has no template tab yet, and
       it is what the feature did before the tab existed.

    Cached for the conversation so the fallback sheet read happens once per
    ``/n`` run rather than once per field prompt. A read failure is logged and
    swallowed: the operator must still be able to type the name by hand.
    """
    cached = context.user_data.get(NAME_SUGGESTIONS_KEY)
    if cached is not None:
        return cached

    from bot.services import name_suggestion_service, top_names_service

    suggestions = []
    try:
        suggestions = top_names_service.load_cached()
    except Exception as exc:
        logging.warning(f"[NAME_SUGGEST] Could not read the template tab: {exc}")

    if not suggestions:
        try:
            records = await sheet_service.list_equipment()
            suggestions = name_suggestion_service.collect_name_suggestions(records)
        except Exception as exc:
            logging.warning(f"[NAME_SUGGEST] Could not read the sheet: {exc}")
            suggestions = []

    context.user_data[NAME_SUGGESTIONS_KEY] = suggestions
    return suggestions



async def _ask_next_field(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    idx = context.user_data["field_index"]
    kv  = context.user_data["kv"]

    # The "pick another field" shortcut is offered everywhere except the
    # single-field MMTB fix (that flow must stay on one field by design).
    picker_allowed = not context.user_data.get("mmtb_single_edit")

    # In /n, Model and machine_name were already filled during the initial model
    # lookup step, so skip asking Model a second time in the sequential loop.
    while (
        idx < len(FIELDS)
        and context.user_data.get("manual_model_resolved")
        and FIELDS[idx][1] == "Model"
        and not context.user_data.get("mmtb_single_edit")
    ):
        idx += 1
        context.user_data["field_index"] = idx

    if idx >= len(FIELDS):
        # All fields processed → show corrected summary
        return await _show_correction_summary(context, chat_id)

    label, key = FIELDS[idx]
    current    = _get_kv(kv, key)
    progress   = f"{idx + 1}/{len(FIELDS)}"

    if key == "status":
        keyboard = status_keyboard()
        keyboard.append(
            [
                InlineKeyboardButton("↩️ Giữ nguyên", callback_data="status:keep"),
                InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip"),
            ]
        )
        if picker_allowed:
            keyboard += _picker_shortcut_row()
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"📝 <b>({progress}) {label}</b>\n\n"
                f"Hiện tại: <code>{html.escape(current)}</code>\n\n"
                "Chọn trạng thái mới:"
            ),
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )
    else:
        keyboard = [[
            InlineKeyboardButton("↩️ Giữ nguyên", callback_data="edit:keep"),
            InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip"),
        ]]
        # "Không có thông tin" — clear the field on purpose. OCR sometimes reads
        # a value that is not on the plate at all, and the operator needs a way
        # to say "this field is genuinely unknown" instead of keeping a wrong
        # value or retyping the row later.
        #
        # Mã MMTB is labelled for what it really does: it writes the sheet's own
        # "no code" phrase, not an empty cell. One button, one meaning — the
        # separate ⛔ button that used to sit above this one is gone, because
        # two buttons writing CHƯA CÓ MÃ is worse than one.
        if key in CLEARABLE_FIELDS:
            clear_label = (
                f"⛔ Máy không có tem ({NO_CODE_PLACEHOLDER})"
                if key == "Mã MMTB"
                else "🚫 Không có thông tin"
            )
            keyboard.append(
                [InlineKeyboardButton(clear_label, callback_data=CB_FIELD_CLEAR)]
            )
        if picker_allowed:
            keyboard += _picker_shortcut_row()

        # Machine name: offer the names already in the sheet. Two machines of
        # the same model are entered back to back, and the second one usually
        # has no plate left — retyping a long Vietnamese name on a phone is
        # slow and invites a typo that splits one machine type into two.
        suggestions = []
        if key == "machine_name":
            suggestions = await _load_name_suggestions(context)
            if suggestions:
                keyboard = _name_suggestion_rows(suggestions) + keyboard

        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"📝 <b>({progress}) {label}</b>\n\n"
                f"Hiện tại: <code>{html.escape(current)}</code>\n\n"
                + (
                    "Bấm một tên có sẵn bên dưới, hoặc nhập tên mới:"
                    if suggestions
                    else "Nhập giá trị mới, hoặc bấm nút để giữ nguyên:"
                )
            ),
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )
    return EDIT_FIELD


# ─────────────────────────────────────────────
# Field-picker menu — jump straight to the field you want to fix
#
# The sequential loop above asks for all six fields in order, which is right
# during OCR review but wrong when you already know which value is wrong: you
# had to press "skip" for every preceding field. The picker shows all six at
# once and jumps to the chosen one.
# ─────────────────────────────────────────────

async def _show_field_picker(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    *,
    edit_message=None,
    note: str = "",
):
    """Render the field menu; ``edit_message`` rewrites an existing message."""
    kv = context.user_data.get("kv", {})
    text = (
        "✏️ <b>Chọn thông tin cần sửa</b>\n\n"
        "Bấm vào trường muốn sửa — không cần đi qua các trường khác.\n"
        "Sửa xong, bấm <b>✅ Xong, lưu lại</b>."
    )
    if note:
        text = f"{note}\n\n{text}"

    markup = _picker_markup(kv)
    if edit_message is not None:
        await edit_message(text=text, reply_markup=markup, parse_mode="HTML")
    else:
        await context.bot.send_message(
            chat_id=chat_id, text=text, reply_markup=markup, parse_mode="HTML"
        )
    return EDIT_PICK


async def _prompt_field(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, idx: int, edit_message=None
) -> int:
    """Ask for one field's value, remembering which slot to return to.

    Unlike :func:`_ask_next_field` this does not advance a cursor: once the
    value is answered the flow returns to the field menu.
    """
    if not isinstance(idx, int) or not 0 <= idx < len(PICKER_FIELDS):
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
        )
        return EDIT_FIELD

    # Read the label/key from the menu's own list: NOTE only exists there.
    label, key = PICKER_FIELDS[idx]
    current = html.escape(_get_kv(context.user_data.get("kv", {}), key))
    # The menu is the source of truth for which field is being answered.
    # `field_index` is the sequential cursor and is stale when the operator
    # jumped here from the menu -- reading it wrote the chosen status into
    # whatever field the cursor happened to point at.
    context.user_data["picker_index"] = idx
    context.user_data["field_index"] = idx

    # NOTE is free text with its own state, so it is asked through the NOTE
    # prompt (which knows how to clear it) instead of the generic field prompt.
    if _picker_slot_key(idx) == NOTE_KEY:
        current_note = (context.user_data.get("kv", {}).get(NOTE_KEY) or "").strip()
        # Three one-tap answers cover the cases the shop floor reports, so the
        # operator usually does not have to type on a phone at all; "Nhập ghi
        # chú khác" is the free-text escape hatch.
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("⛔ Không mã", callback_data=CB_NOTE_NO_CODE),
                    InlineKeyboardButton("⏸️ Dừng chờ kế hoạch", callback_data=CB_NOTE_ON_HOLD),
                ],
                [InlineKeyboardButton("🔁 Kiểm tra lại", callback_data=CB_NOTE_REINSPECT)],
                [InlineKeyboardButton("📝 Nhập ghi chú khác", callback_data=CB_NOTE_WRITE)],
                [InlineKeyboardButton("🗑️ Xóa ghi chú", callback_data=CB_NOTE_CLEAR)],
                # `pick:menu` returns to the list *without* saving; `pick:done`
                # would jump straight to the save summary, which is not what
                # "quay lại danh sách" means when the operator changed their
                # mind about editing this field at all.
                [InlineKeyboardButton("↩️ Quay lại danh sách", callback_data=CB_PICK_MENU)],
            ]
        )
        text = (
            f"{NOTE_LABEL}\n\n"
            f"Hiện tại: <code>{html.escape(current_note) if current_note else '(trống)'}</code>\n\n"
            "Chọn nhanh một ghi chú bên dưới, hoặc bấm "
            "<b>📝 Nhập ghi chú khác</b> để tự viết.\n"
            "Ghi chú là <b>tùy chọn</b> — bỏ trống thì cột NOTE để nguyên."
        )
        if edit_message is not None:
            await edit_message(text=text, reply_markup=keyboard, parse_mode="HTML")
        else:
            await context.bot.send_message(
                chat_id=chat_id, text=text, reply_markup=keyboard, parse_mode="HTML"
            )
        return EDIT_PICK

    text = f"📝 <b>{label}</b>\n\nHiện tại: <code>{current}</code>\n\nNhập giá trị mới:"

    if key == "status":
        keyboard = status_keyboard()
        keyboard.append(
            [InlineKeyboardButton("↩️ Quay lại danh sách", callback_data=CB_PICK_MENU)]
        )
        markup = InlineKeyboardMarkup(keyboard)
    else:
        rows = []
        # Machine name: offer the names already in the sheet, so a second
        # machine of the same model is one tap instead of a retyped name.
        if key == "machine_name":
            suggestions = await _load_name_suggestions(context)
            if suggestions:
                rows += _name_suggestion_rows(suggestions)
                text = (
                    f"📝 <b>{label}</b>\n\nHiện tại: <code>{current}</code>\n\n"
                    "Bấm một tên có sẵn bên dưới, hoặc nhập tên mới:"
                )
        rows.append(
            [InlineKeyboardButton("↩️ Quay lại danh sách", callback_data=CB_PICK_MENU)]
        )
        # Same "genuinely unknown" escape hatch as the sequential prompt.
        #
        # Mã MMTB gets the sheet's own phrase rather than an empty cell, so the
        # button is labelled for what it really does. It is offered here even in
        # the /n flow: the sequential prompt hides it because the ⛔ button
        # already covers that case, but the field menu has no ⛔ button, and
        # without this the operator had no way to turn a misread code into
        # CHƯA CÓ MÃ without walking to the end of the flow.
        if key in CLEARABLE_FIELDS:
            clear_label = (
                f"⛔ Máy không có tem ({NO_CODE_PLACEHOLDER})"
                if key == "Mã MMTB"
                else "🚫 Không có thông tin"
            )
            rows.insert(
                len(rows) - 1,
                [InlineKeyboardButton(clear_label, callback_data=CB_FIELD_CLEAR)],
            )
        markup = InlineKeyboardMarkup(rows)

    if edit_message is not None:
        await edit_message(text=text, reply_markup=markup, parse_mode="HTML")
    else:
        await context.bot.send_message(
            chat_id=chat_id, text=text, reply_markup=markup, parse_mode="HTML"
        )
    return EDIT_FIELD


async def _back_to_picker(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, note: str = ""
) -> int:
    """Return to the field menu after a value was applied."""
    context.user_data.pop("picker_index", None)
    context.user_data.pop("mmtb_single_edit", None)
    return await _show_field_picker(context, chat_id, note=note)


# ═════════════════════════════════════════════

async def _show_correction_summary(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    kv            = context.user_data["kv"]
    markdown_text = context.user_data.get("markdown_text", "")
    engine_name   = context.user_data.get("engine_name", "OCR")
    proc_time     = context.user_data.get("processing_time", "?")

    formatted = "✏️ *Thông tin đã sửa:*\n\n" + _format_result(
        kv, markdown_text, engine_name, proc_time
    )

    # Route save/edit buttons to the correct callback prefix depending on flow
    is_find_edit  = context.user_data.get("is_find_edit", False)
    is_manual_add = context.user_data.get("is_manual_add", False)
    if is_find_edit:
        save_cb, edit_cb = CB_FIND_SAVE, CB_FIND_EDIT_AGAIN
    elif is_manual_add:
        save_cb, edit_cb = CB_MANUAL_SAVE, CB_MANUAL_EDIT
    else:
        save_cb, edit_cb = CB_SAVE_CONFIRM, CB_SAVE_EDIT

    save_kb = [[
        InlineKeyboardButton("💾 Xác nhận & Lưu", callback_data=save_cb),
        InlineKeyboardButton("🔁 Sửa lại từ đầu",  callback_data=edit_cb),
    ]]

    await context.bot.send_message(
        chat_id=chat_id,
        text=formatted,
        reply_markup=InlineKeyboardMarkup(save_kb),
        parse_mode="Markdown",
    )
    return CONFIRM_SAVE


