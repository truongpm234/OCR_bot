"""Logging configuration for the Telegram bot."""

import logging


def setup_logging() -> None:
    """Configure root logging for the bot process."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
