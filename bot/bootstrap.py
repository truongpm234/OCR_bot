"""Application builder, handler registration, lifecycle hooks, and bot runner."""

import logging
import os
import re
from typing import Optional

import httpx
from telegram import BotCommand
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    MessageHandler,
    filters,
)

from bot.config import (
    BOT_TOKEN,
    GEMINI_ENDPOINT,
    PADDLE_ENABLED,
    PADDLE_ENDPOINT,
    TELEGRAM_PROXY,
    _SETTINGS_PATH,
)
from bot.constants import (
    BOT_COMMANDS,
    CB_DUP_CANCEL,
    CB_DUP_FORCE_SAVE,
    CB_FIELD_CLEAR,
    CB_MMTB_BLANK,
    CB_MMTB_EDIT,
    CB_MMTB_FORCE_SAVE,
    CB_MULTI_CANCEL,
    CB_MULTI_SAVE,
    CB_PICK_PREFIX,
    MENU_TEXT_GUIDE,
    MENU_TEXT_LIST,
)
from bot.handlers.commands import (
    cancel,
    handle_guide_callback,
    handle_list_callback,
    handle_menu_guide_button,
    handle_menu_list_button,
    handle_position_adjustment_callback,
    handle_unexpected_text,
    hdsd_cmd,
    help_cmd,
    list_cmd,
    set_location_cmd,
    start,
    top10_cmd,
    ws_redirect_cmd,
)
from bot.handlers.config_flow import (
    cancel_config,
    handle_cfg_back,
    handle_cfg_factory_choice,
    handle_cfg_letter_choice,
    handle_cfg_number_choice,
    handle_cfg_workshop_choice,
    start_config_cmd,
)
from bot.handlers.edit_flow import (
    handle_edit_keep_callback,
    handle_edit_skip_callback,
    handle_field_clear_callback,
    handle_field_input,
    handle_mmtb_warn_callback,
    handle_name_suggestion_callback,
    handle_pick_callback,
    handle_status_callback,
)
from bot.handlers.errors import handle_error
from bot.handlers.find_flow import (
    find_mmtb_cmd,
    handle_find_edit_choice,
    handle_find_save_confirmation,
)
from bot.handlers.manual_flow import (
    handle_manual_model_callback,
    handle_manual_model_input,
    handle_manual_name_input,
    handle_manual_save_confirmation,
    handle_stale_model_callback,
    new_manual_cmd,
)
from bot.handlers.multi_image_flow import (
    handle_enter_multi_image,
    handle_main_menu_single,
    handle_multi_cancel,
    handle_multi_engine_choice,
    handle_multi_go_back,
    handle_multi_image_photo,
    handle_multi_proceed,
    handle_multi_save_confirm,
)
from bot.handlers.note_flow import handle_note_callback, handle_note_input
from bot.handlers.qr_flow import (
    handle_qr_callback,
    handle_qrrefresh_code_input,
    handle_qrrefresh_scope_callback,
    qr_cmd,
    qrrefresh_cmd,
)
from bot.handlers.save_core import handle_dup_warn_callback
from bot.handlers.scan_flow import (
    handle_confirmation,
    handle_engine_choice,
    handle_photo,
    handle_save_confirmation,
)
from bot.keepalive import (
    _start_keepalive_server,
    _stop_keepalive_server,
    check_telegram_reachable,
)
from bot.logging_config import setup_logging
from bot.services import model_lookup_service as _model_lookup
from bot.services.settings_service import _bootstrap_settings_file
from bot.states import (
    CFG_SELECT_FACTORY,
    CFG_SELECT_LETTER,
    CFG_SELECT_NUMBER,
    CFG_SELECT_WORKSHOP,
    CONFIRM_RESULT,
    CONFIRM_SAVE,
    DUP_WARN,
    EDIT_FIELD,
    EDIT_PICK,
    ENTER_NOTE,
    FIND_ASK_EDIT,
    MANUAL_ENTER_MODEL,
    MANUAL_ENTER_NAME,
    MMTB_WARN,
    QRREFRESH_ENTER_CODE,
    SELECT_ENGINE,
)

setup_logging()

# ─────────────────────────────────────────────
# Conversation Handlers
# ─────────────────────────────────────────────
config_conv_handler = ConversationHandler(
    entry_points=[
        CommandHandler("x", start_config_cmd),
        MessageHandler(filters.Regex(r'^/(x)\b'), start_config_cmd),
    ],
    states={
        CFG_SELECT_FACTORY: [
            CallbackQueryHandler(handle_cfg_factory_choice, pattern="^cf_f:"),
        ],
        CFG_SELECT_WORKSHOP: [
            CallbackQueryHandler(handle_cfg_workshop_choice, pattern="^cf_w:"),
        ],
        CFG_SELECT_LETTER: [
            CallbackQueryHandler(handle_cfg_letter_choice, pattern="^cf_l:"),
        ],
        CFG_SELECT_NUMBER: [
            CallbackQueryHandler(handle_cfg_number_choice, pattern="^cf_n:"),
            CallbackQueryHandler(handle_cfg_back, pattern="^cf_back$"),
        ],
    },
    fallbacks=[
        CommandHandler("cancel", cancel_config),
        CommandHandler("start", start),
    ],
    allow_reentry=True,
)

conv_handler = ConversationHandler(
    entry_points=[
        MessageHandler(filters.PHOTO, handle_photo),
        CommandHandler("f", find_mmtb_cmd),      # /f <mã> — find & edit flow
        # Vietnamese alias: operators kept asking which command edits a machine,
        # and "/f" says nothing to them. Same handler, same argument, so both
        # spellings stay in step by construction.
        CommandHandler(["sua", "edit"], find_mmtb_cmd),
        CommandHandler("n", new_manual_cmd),      # /n — manual add flow
    ],
    states={
        MANUAL_ENTER_MODEL: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_manual_model_input),
            CallbackQueryHandler(
                handle_manual_model_callback,
                pattern=f"^{_model_lookup.CB_MODEL_PREFIX}",
            ),
        ],
        MANUAL_ENTER_NAME: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_manual_name_input),
            CallbackQueryHandler(
                handle_stale_model_callback,
                pattern=f"^{_model_lookup.CB_MODEL_PREFIX}",
            ),
        ],
        SELECT_ENGINE: [
            CallbackQueryHandler(handle_engine_choice, pattern="^engine:"),
        ],
        CONFIRM_RESULT: [
            CallbackQueryHandler(handle_confirmation, pattern="^confirm:"),
        ],
        EDIT_FIELD: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_field_input),
            CallbackQueryHandler(handle_status_callback,    pattern="^status:"),
            CallbackQueryHandler(handle_edit_keep_callback, pattern="^edit:keep"),
            CallbackQueryHandler(handle_edit_skip_callback, pattern="^edit:skip"),
            # "🚫 Không có thông tin" — blank the field on purpose.
            CallbackQueryHandler(handle_field_clear_callback, pattern=f"^{CB_FIELD_CLEAR}$"),
            CallbackQueryHandler(handle_pick_callback,      pattern=f"^{CB_PICK_PREFIX}"),
            # Name suggestions are shown from this state too (see
            # `_ask_next_field`); without this line the buttons are dropped.
            CallbackQueryHandler(handle_name_suggestion_callback, pattern="^name:"),
            CallbackQueryHandler(handle_stale_model_callback, pattern=f"^{_model_lookup.CB_MODEL_PREFIX}"),
            # "Máy không có tem" is offered on the Mã MMTB prompt itself, which
            # is shown from this state — not only from the warning screen.
            CallbackQueryHandler(handle_mmtb_warn_callback, pattern=f"^{CB_MMTB_BLANK}$"),
        ],
        # Field menu: jump straight to one field, or finish / restart.
        EDIT_PICK: [
            CallbackQueryHandler(handle_pick_callback, pattern=f"^{CB_PICK_PREFIX}"),
            # The NOTE prompt is *shown* from this state (see `_prompt_field`), so
            # its buttons land here too. Without this line the menu's
            # "📝 Nhập / sửa ghi chú" button matched no handler and Telegram
            # silently dropped it — nothing happened and nothing was logged.
            CallbackQueryHandler(handle_note_callback, pattern="^note:"),
            # Same reasoning for the machine-name suggestions.
            CallbackQueryHandler(handle_name_suggestion_callback, pattern="^name:"),
            CallbackQueryHandler(handle_stale_model_callback, pattern=f"^{_model_lookup.CB_MODEL_PREFIX}"),
            # ...and for the "no plate" button on the Mã MMTB prompt.
            CallbackQueryHandler(handle_mmtb_warn_callback, pattern=f"^{CB_MMTB_BLANK}$"),
            # The "🚫 Không có thông tin" button is shown from this state too
            # (see `_prompt_field`); without this line it would be dropped.
            CallbackQueryHandler(handle_field_clear_callback, pattern=f"^{CB_FIELD_CLEAR}$"),
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_field_input),
        ],
        CONFIRM_SAVE: [
            CallbackQueryHandler(handle_save_confirmation,        pattern="^save:"),
            CallbackQueryHandler(handle_find_save_confirmation,   pattern="^find_save:"),
            CallbackQueryHandler(handle_manual_save_confirmation, pattern="^manual_save:"),
            CallbackQueryHandler(handle_stale_model_callback, pattern=f"^{_model_lookup.CB_MODEL_PREFIX}"),
            # The NOTE step pauses the save mid-way, so its buttons arrive while
            # the conversation still sits in CONFIRM_SAVE.
            CallbackQueryHandler(handle_note_callback, pattern="^note:"),
        ],
        # Waiting for the operator to answer the NOTE question.
        ENTER_NOTE: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_note_input),
            CallbackQueryHandler(handle_note_callback, pattern="^note:"),
        ],
        # ── /f find-and-edit states ───────────────────────────────────────
        FIND_ASK_EDIT: [
            CallbackQueryHandler(handle_find_edit_choice, pattern="^find:"),
        ],
        MMTB_WARN: [
            CallbackQueryHandler(
                handle_mmtb_warn_callback,
                pattern=f"^({CB_MMTB_FORCE_SAVE}|{CB_MMTB_EDIT}|{CB_MMTB_BLANK})$",
            ),
        ],
        DUP_WARN: [
            CallbackQueryHandler(handle_dup_warn_callback, pattern=f"^({CB_DUP_FORCE_SAVE}|{CB_DUP_CANCEL})$"),
        ],
        # ── /qrrefresh "một máy" state ────────────────────────────────────
        # `handle_qrrefresh_scope_callback` returns this state, but the state
        # only exists in the `/qrrefresh` ConversationHandler — and PTB keeps
        # one state per conversation *name*. The operator's next message is a
        # plain text code, which that conversation does not accept while it
        # sits in its entry-point state, so `check_update` returned None and
        # the text fell through to `handle_unexpected_text` ("Hãy gửi ảnh để
        # bắt đầu"). Declaring the state here too means whichever conversation
        # holds it, the code is routed to the same handler.
        QRREFRESH_ENTER_CODE: [
            MessageHandler(
                filters.TEXT & ~filters.COMMAND, handle_qrrefresh_code_input
            ),
            CallbackQueryHandler(
                handle_qrrefresh_scope_callback, pattern="^qrrefresh:"
            ),
        ],
    },
    fallbacks=[
        CommandHandler("cancel", cancel),
        CommandHandler("start",  start),
        MessageHandler(filters.PHOTO, handle_photo),  # allow sending a new photo mid-flow
    ],
    allow_reentry=True,
)


async def _post_init(application) -> None:
    """PTB hook: runs after ``initialize()`` succeeded and before polling starts."""
    _bootstrap_settings_file()
    logging.info(f"[SETTINGS] User settings store: {os.path.abspath(_SETTINGS_PATH)}")
    if TELEGRAM_PROXY:
        logging.info(f"[BOT] Using outbound proxy for Telegram: {TELEGRAM_PROXY}")
    await _start_keepalive_server(application)
    await _register_bot_commands(application)


async def _register_bot_commands(application) -> None:
    """Publish :data:`BOT_COMMANDS` to Telegram's command menu.

    Best-effort: a failure here only costs the menu, so it must never stop
    polling from starting.
    """
    try:
        await application.bot.set_my_commands(
            [BotCommand(command, description) for command, description in BOT_COMMANDS]
        )
        logging.info(f"[BOT] Registered {len(BOT_COMMANDS)} commands in the menu")
    except Exception as exc:  # pragma: no cover - network dependent
        logging.warning(f"[BOT] Could not register the command menu: {exc}")


async def _post_shutdown(application) -> None:
    await _stop_keepalive_server(application)


def register_handlers(app) -> None:
    """Register all Telegram command, message, callback, and error handlers."""
    # ── Priority group -1: intercept multi-image photos BEFORE conv_handler ──
    app.add_handler(
        MessageHandler(filters.PHOTO, handle_multi_image_photo),
        group=-1,
    )

    # ── Priority group 0 (default) ────────────────────────────────────────────
    app.add_handler(CommandHandler("start",  start))
    app.add_handler(CommandHandler("help",   help_cmd))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("qr",     qr_cmd))
    # Rebuild the QRCODE cell (column H) from the row's current data — the only
    # way to refresh a row that was edited directly in Google Sheets.
    # `/qrrefresh` with no argument asks for the scope first (whole sheet or one
    # machine), so the picker and the code prompt live in a conversation.
    #
    # The picker buttons must be handled *inside* this conversation: a plain
    # handler's return value is discarded, so a global `CallbackQueryHandler`
    # answering `qrrefresh:one` would show the prompt but never store
    # `QRREFRESH_ENTER_CODE` — the operator's next message then matched no
    # handler and the global fallback replied "Hãy gửi ảnh để bắt đầu".
    # `allow_reentry` lets the command be re-typed while the conversation is
    # already waiting for a code.
    app.add_handler(ConversationHandler(
        entry_points=[
            CommandHandler(["qrrefresh", "taoqrcode", "refreshqr"], qrrefresh_cmd),
        ],
        states={
            QRREFRESH_ENTER_CODE: [
                CallbackQueryHandler(
                    handle_qrrefresh_scope_callback, pattern="^qrrefresh:"
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, handle_qrrefresh_code_input
                ),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
        allow_reentry=True,
        name="qrrefresh_conversation",
    ))
    app.add_handler(CommandHandler("the",    qr_cmd))
    # Machine-name templates: `/top10` shows the cached list, `/top10 reload`
    # re-reads the tab. Registered as a plain handler because it never needs to
    # wait for a follow-up message.
    #
    # Only ASCII aliases: Telegram rejects a command name outside `[a-z0-9_]`,
    # and `CommandHandler` raises at import time — which crashed the whole bot
    # on startup when `/mẫu` was registered. `/mau` is the unaccented spelling
    # operators type anyway.
    app.add_handler(CommandHandler(["top10", "mau"], top10_cmd))

    # ── Guide + equipment list ────────────────────────────────────────────────
    # `/hdsd` is the Vietnamese spelling operators actually type; `/huongdan` and
    # `/guide` are kept so an English speaker is not stranded.
    app.add_handler(CommandHandler(["hdsd", "huongdan", "guide"], hdsd_cmd))
    app.add_handler(CallbackQueryHandler(handle_guide_callback, pattern="^guide:"))
    app.add_handler(CommandHandler(["list", "ds", "danhsach"], list_cmd))
    app.add_handler(CallbackQueryHandler(handle_list_callback, pattern="^list(page)?:"))

    # ── QR deep-link inline buttons (edit / re-send label) ────────────────────
    app.add_handler(CallbackQueryHandler(handle_qr_callback, pattern="^qr_(edit|again):"))

    # ── Global error handler: keeps 409/NetworkError noise out of the log ─────
    app.add_error_handler(handle_error)

    # ── Main menu ReplyKeyboard text buttons ──────────────────────────────────
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^📚 Đọc nhiều hình$'),
        handle_enter_multi_image,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(f'^{re.escape(MENU_TEXT_LIST)}$'),
        handle_menu_list_button,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(f'^{re.escape(MENU_TEXT_GUIDE)}$'),
        handle_menu_guide_button,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^📷 Đọc 1 hình$'),
        handle_main_menu_single,
    ))

    # ── Multi-image flow text buttons ─────────────────────────────────────────
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^↩️ Trở về$'),
        handle_multi_go_back,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^▶️ Tiến hành đọc$'),
        handle_multi_proceed,
    ))

    # ── Multi-image inline callbacks ──────────────────────────────────────────
    app.add_handler(CallbackQueryHandler(handle_multi_engine_choice,  pattern="^multi_engine:"))
    app.add_handler(CallbackQueryHandler(handle_multi_save_confirm,    pattern=f"^{CB_MULTI_SAVE}$"))
    app.add_handler(CallbackQueryHandler(handle_multi_cancel,          pattern=f"^{CB_MULTI_CANCEL}$"))

    # ── Existing handlers (unchanged) ─────────────────────────────────────────
    app.add_handler(config_conv_handler)
    app.add_handler(MessageHandler(filters.Regex(r'^/ws\b'), ws_redirect_cmd))
    app.add_handler(MessageHandler(filters.Regex(r'^/(l)\b'), set_location_cmd))
    app.add_handler(conv_handler)
    app.add_handler(CallbackQueryHandler(handle_position_adjustment_callback, pattern="^pos_set:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_unexpected_text))


def build_application(token: Optional[str] = None):
    """Build the Telegram Application and register all handlers without starting polling."""
    effective_token = token or BOT_TOKEN
    builder = ApplicationBuilder().token(effective_token)
    if TELEGRAM_PROXY:
        # Telegram-only proxy. Do NOT export HTTPS_PROXY globally — that would
        # also reroute Gemini/Google and localhost API calls.
        telegram_proxy = httpx.Proxy(TELEGRAM_PROXY)
        builder = builder.proxy(telegram_proxy).get_updates_proxy(telegram_proxy)
    app = builder.post_init(_post_init).post_shutdown(_post_shutdown).build()
    register_handlers(app)
    return app


def run_bot() -> None:
    """Validate startup requirements, build the application, and start polling."""
    if not BOT_TOKEN:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN is not set. Add it to .env (local) or to the "
            "service's environment variables (Render) before starting the bot."
        )

    # ── Startup diagnostics: one clear log line instead of a traceback wall ──
    if not check_telegram_reachable():
        raise SystemExit(
            "Aborting startup: Telegram API is unreachable from this machine. "
            "See the [BOT] error above."
        )

    app = build_application(BOT_TOKEN)
    logging.info(
        f"Bot running | Paddle: {PADDLE_ENDPOINT if PADDLE_ENABLED else 'disabled (no credentials)'} | Gemini: {GEMINI_ENDPOINT}"
    )
    app.run_polling(
        # A container/deploy host may take a few seconds before outbound DNS and
        # routing settle. The default (bootstrap_retries=0) aborts immediately
        # with "Failed run number 0 of 0"; retry instead of dying.
        bootstrap_retries=10,
        # Never drop queued updates: an operator photo sent while the bot was
        # restarting must still be parsed once polling resumes.
        drop_pending_updates=False,
    )
