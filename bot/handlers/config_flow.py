"""Structured configuration flow handlers (/x)."""

import html
import logging

from telegram import Update
from telegram.ext import ContextTypes, ConversationHandler

from bot.services.settings_service import save_user_config
from bot.states import (
    CFG_SELECT_FACTORY,
    CFG_SELECT_LETTER,
    CFG_SELECT_NUMBER,
    CFG_SELECT_WORKSHOP,
)
from bot.ui.keyboards import (
    get_factory_keyboard,
    get_letter_keyboard,
    get_number_keyboard,
    get_workshop_keyboard,
)


async def start_config_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for /x configuration flow."""
    context.user_data.pop("temp_factory", None)
    context.user_data.pop("temp_workshop", None)
    context.user_data.pop("temp_letter", None)

    await update.message.reply_text(
        "🏭 <b>Chọn Xưởng chính (Factory):</b>",
        reply_markup=get_factory_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_FACTORY


async def handle_cfg_factory_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Factory choice and prompts Workshop choice."""
    query = update.callback_query
    await query.answer()

    factory = query.data.split(":", 1)[1]
    context.user_data["temp_factory"] = factory
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} selected Factory: {factory}")

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n\n🏢 <b>Chọn Tổ/Xưởng:</b>",
        reply_markup=get_workshop_keyboard(factory),
        parse_mode="HTML"
    )
    return CFG_SELECT_WORKSHOP


async def handle_cfg_workshop_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Workshop choice and prompts Column Letter choice."""
    query = update.callback_query
    await query.answer()

    workshop = query.data.split(":", 1)[1]
    context.user_data["temp_workshop"] = workshop
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} selected Workshop: {workshop}")

    factory = context.user_data["temp_factory"]

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n🏢 Tổ/Xưởng: <b>{html.escape(workshop)}</b>\n\n🔠 <b>Chọn chữ cái cho Cột:</b>",
        reply_markup=get_letter_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_LETTER


async def handle_cfg_letter_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Column Letter choice and prompts Column Number choice."""
    query = update.callback_query
    await query.answer()

    letter = query.data.split(":", 1)[1]
    context.user_data["temp_letter"] = letter
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} selected Column Letter: {letter}")

    factory = context.user_data["temp_factory"]
    workshop = context.user_data["temp_workshop"]

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n🏢 Tổ/Xưởng: <b>{html.escape(workshop)}</b>\n🔠 Chữ cái cột: <b>{html.escape(letter)}</b>\n\n🔢 <b>Chọn số thứ tự cho Cột:</b>",
        reply_markup=get_number_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_NUMBER


async def handle_cfg_back(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles back action from Number selection back to Letter selection."""
    query = update.callback_query
    await query.answer()

    factory = context.user_data["temp_factory"]
    workshop = context.user_data["temp_workshop"]
    context.user_data.pop("temp_letter", None)
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} clicked back to Letter selection")

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n🏢 Tổ/Xưởng: <b>{html.escape(workshop)}</b>\n\n🔠 <b>Chọn chữ cái cho Cột:</b>",
        reply_markup=get_letter_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_LETTER


async def handle_cfg_number_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Column Number choice, confirms and saves the configuration."""
    query = update.callback_query
    await query.answer()

    number = query.data.split(":", 1)[1]
    letter = context.user_data["temp_letter"]
    current_position = f"{letter}{number}"

    factory = context.user_data.pop("temp_factory")
    workshop = context.user_data.pop("temp_workshop")
    context.user_data.pop("temp_letter", None)

    user_id = query.from_user.id
    save_user_config(user_id, factory, workshop, current_position, context)
    logging.info(f"[CONFIG FLOW] User {user_id} configured factory={factory}, workshop={workshop}, position={current_position}")

    await query.edit_message_text(
        text=(
            "✅ <b>Đã cấu hình thành công!</b>\n\n"
            f"🏭 <b>Xưởng chính:</b> {html.escape(factory)}\n"
            f"🏢 <b>Tổ/Xưởng:</b> {html.escape(workshop)}\n"
            f"📍 <b>Vị trí cột:</b> {html.escape(current_position)}\n\n"
            "📸 Hãy gửi hình ảnh để xử lý OCR."
        ),
        parse_mode="HTML"
    )
    return ConversationHandler.END


async def cancel_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancels the /x config flow."""
    context.user_data.pop("temp_factory", None)
    context.user_data.pop("temp_workshop", None)
    context.user_data.pop("temp_letter", None)
    await update.message.reply_text("🚫 Đã huỷ cấu hình. Thiết lập cũ vẫn được giữ nguyên.")
    return ConversationHandler.END
