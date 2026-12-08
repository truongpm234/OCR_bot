"""Optional NOTE step prompt, callback, and typed-input handlers."""

import html

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from bot.constants import (
    CB_NOTE_CLEAR,
    CB_NOTE_SKIP,
    CB_NOTE_WRITE,
    NOTE_KEY,
    NOTE_PRESETS,
    _NOTE_ASKED,
)
from bot.handlers import field_picker_flow, save_core
from bot.states import ENTER_NOTE
from bot.utils.formatting import _normalise_note
from bot.utils.kv import _get_kv, _mark_edited
from bot.utils.shims import _MessageShim


async def _offer_note(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> int:
    """Ask whether this record needs a NOTE, then wait.

    **No longer part of the save flow.** NOTE is now a normal choice in the
    field menu (:func:`_show_field_picker`), so pressing "Lưu" writes the row
    immediately — an operator with nothing to say is never interrupted. This
    helper is kept (and still unit-tested) because it is the standalone
    "write a note" prompt the menu's NOTE button reuses.

    NOTE (column G) is optional by design: the operator ticks it only when the
    machine needs a remark. Skipping writes an **empty string**, not a placeholder,
    so the sheet stays clean and ``extract_row_data`` inserts nothing.

    Returns :data:`ENTER_NOTE` — the caller must not continue the save until the
    operator answers, otherwise the record would be written before the note.
    """
    context.user_data[_NOTE_ASKED] = True

    kv = context.user_data.get("kv", {})
    code = _get_kv(kv, "Mã MMTB") or "chưa có mã"
    # Read the note directly: `_get_kv` renders an empty value as "—", which
    # would make the prompt look like a note already exists.
    existing = (kv.get(NOTE_KEY) or "").strip()

    keyboard: List[List[InlineKeyboardButton]] = [
        [InlineKeyboardButton("📝 Ghi chú", callback_data=CB_NOTE_WRITE)],
        [InlineKeyboardButton("⏭️ Không ghi chú, lưu luôn", callback_data=CB_NOTE_SKIP)],
    ]
    if existing:
        # Only offer "clear" when there is something to clear.
        keyboard.insert(
            1,
            [InlineKeyboardButton("🗑️ Xóa ghi chú cũ", callback_data=CB_NOTE_CLEAR)],
        )

    text = (
        f"📝 <b>Ghi chú cho thiết bị</b> <code>{html.escape(code)}</code>\n\n"
        f"Hiện tại: <code>{html.escape(existing) if existing else '(trống)'}</code>\n\n"
        "Ghi chú là <b>tùy chọn</b> — bỏ qua thì cột <b>NOTE</b> để trống."
    )

    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )
    return ENTER_NOTE


def _note_answered(context: ContextTypes.DEFAULT_TYPE) -> bool:
    """True when this record's NOTE question has already been answered."""
    return bool(context.user_data.get(_NOTE_ASKED))



async def handle_note_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Answer the NOTE question: write one, clear the old one, or skip.

    The note is stored under :data:`NOTE_KEY`; ``extract_row_data`` puts that
    straight into column G. Skipping stores an empty string so the cell is
    genuinely blank rather than holding a placeholder that looks like data.
    """
    query = update.callback_query
    await query.answer()

    data = query.data or ""

    if data == CB_NOTE_WRITE:
        await query.edit_message_text(
            "📝 <b>Nhập nội dung ghi chú</b>\n\n"
            "Gửi tin nhắn chứa ghi chú cho thiết bị này.\n"
            "Gửi <code>-</code> để để trống.",
            parse_mode="HTML",
        )
        return ENTER_NOTE

    if data in NOTE_PRESETS:
        # One-tap notes: store the canned phrase and report it, then go back to
        # wherever the operator came from (menu or save).
        phrase = NOTE_PRESETS[data]
        context.user_data.setdefault("kv", {})[NOTE_KEY] = phrase
        _mark_edited(context, NOTE_KEY)
        await query.edit_message_text(
            f"✔️ Đã ghi chú: <code>{html.escape(phrase)}</code>",
            parse_mode="HTML",
        )
        return await _after_note_answered(context, query)

    if data == CB_NOTE_CLEAR:
        context.user_data.setdefault("kv", {})[NOTE_KEY] = ""
        _mark_edited(context, NOTE_KEY)
        await query.edit_message_text(
            "🗑️ Đã xóa ghi chú — cột <b>NOTE</b> sẽ để trống.",
            parse_mode="HTML",
        )
        return await _after_note_answered(context, query)

    if data == CB_NOTE_SKIP:
        context.user_data.setdefault("kv", {})[NOTE_KEY] = ""
        await query.edit_message_text(
            "⏭️ Không ghi chú — cột <b>NOTE</b> để trống.",
            parse_mode="HTML",
        )
        return await _after_note_answered(context, query)

    # Unknown/expired button: fall through to the save so the operator is never
    # stuck on a dead keyboard.
    return await _after_note_answered(context, query)


async def _after_note_answered(context, query):
    """Return to the menu when NOTE was opened from it, else resume the save.

    Without this split, clearing a note from the *menu* would save the whole
    record — the menu exists precisely so the operator can keep editing.
    """
    if context.user_data.get("picker_index") is not None:
        return await field_picker_flow._back_to_picker(context, query.message.chat_id)
    return await _resume_save_after_note(context, query)


async def _store_note_and_return(
    update,
    context: ContextTypes.DEFAULT_TYPE,
    raw: str,
    *,
    return_to_picker: bool,
):
    """Store a typed NOTE and decide what happens next.

    ``return_to_picker=False`` is the save path: the conversational save was
    paused for the note, so it resumes and writes the row.
    ``return_to_picker=True`` is the menu path: the operator picked NOTE from
    the field menu, so we go back there instead of saving a row they may still
    be editing.

    ``-`` always means "leave the cell blank".
    """
    kv = context.user_data.setdefault("kv", {})

    if raw == "-":
        kv[NOTE_KEY] = ""
        note = "↩️ Để trống ghi chú."
    else:
        value = _normalise_note(raw)
        kv[NOTE_KEY] = value
        note = f"✔️ Đã ghi chú: <code>{html.escape(value)}</code>"

    context.user_data["kv"] = kv
    _mark_edited(context, NOTE_KEY)
    await update.message.reply_text(note, parse_mode="HTML")

    if return_to_picker:
        return await field_picker_flow._back_to_picker(context, update.message.chat_id, note)

    return await _resume_save_after_note(context, update, message=update.message)


async def handle_note_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Store the typed note and continue the flow that asked for it.

    Two flows reach this handler and they must not be conflated:

    * **field menu** (``picker_index`` is set) — the operator is editing a row
      they already opened with ``/f``; typing a note must return to the menu so
      they can keep editing, exactly like the other fields.
    * **save path** (no ``picker_index``) — the conversational save was paused
      for the note, so it resumes and writes the row.

    Reading the flag here (instead of hard-coding ``False``) is what makes
    "sửa ghi chú ở đầu" and "sửa ghi chú ở cuối" behave the same.
    """
    raw = (update.message.text or "").strip()
    return_to_picker = context.user_data.get("picker_index") is not None
    return await _store_note_and_return(
        update, context, raw, return_to_picker=return_to_picker
    )


async def _resume_save_after_note(context, query_or_update, message=None):
    """Continue the save that was paused to ask about the NOTE."""
    source = context.user_data.get("note_source") or "TELEGRAM_CORRECTED_CONFIRM"
    force_dup = bool(context.user_data.pop("force_dup", False))

    # A typed note arrives as a new message and has no callback query, so the
    # helpers below get a shim exposing the same ``.message`` / ``.from_user`` /
    # ``.edit_message_text`` shape instead of a duplicated code path.
    target = message if message is not None else query_or_update.message
    context.user_data[_NOTE_ASKED] = True

    # Carry the operator through: `_save_ocr_data` needs `from_user.id`, and a
    # text update exposes it as `.effective_user` while a callback query exposes
    # it as `.from_user`.
    from_user = (
        getattr(query_or_update, "from_user", None)
        or getattr(query_or_update, "effective_user", None)
        or getattr(target, "from_user", None)
    )

    proxy_query = _MessageShim(target, from_user=from_user)


    # If the operator already chose "vẫn lưu" on the duplicate warning, going
    # through the duplicate check again would warn them a second time about the
    # same row. Resume the write directly instead.
    if force_dup:
        return await save_core._save_ocr_data(proxy_query, context, source, force_dup=True)

    # Re-run the pre-save checks with the note already in `kv`, so the operator
    # can still cancel at the duplicate warning before anything is written.
    warn_state = await save_core._do_mmtb_validation_check(proxy_query, context, source)
    if warn_state is not None:
        return warn_state

    return await save_core._run_duplication_check_and_save(proxy_query, context, source)

