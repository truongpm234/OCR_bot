"""Global Telegram error handler."""

import logging

from telegram.error import Conflict, NetworkError, TelegramError
from telegram.ext import ContextTypes


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Keep the bot alive on transient network / polling conflicts.

    A 409 ``Conflict`` (two instances polling the same token) is logged once
    instead of flooding the log with a traceback every few seconds.
    """
    error = context.error

    if isinstance(error, Conflict):
        if not context.bot_data.get("_conflict_logged"):
            context.bot_data["_conflict_logged"] = True
            logging.error(
                "[BOT] 409 Conflict — another instance is polling with this token. "
                "Stop the duplicate process (see scratch/kill_bots.py)."
            )
        return

    if isinstance(error, NetworkError):
        logging.warning(f"[BOT] Network error (retried automatically): {error}")
        return

    if isinstance(error, TelegramError):
        logging.warning(f"[BOT] Telegram error: {error}")
        return

    logging.error("[BOT] Unhandled exception", exc_info=error)
