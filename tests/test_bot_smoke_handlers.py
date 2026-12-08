"""Smoke test pinning the exact registered handlers, commands, and conversations."""
from __future__ import annotations

import os
import sys
import warnings
from pathlib import Path

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST")
os.environ.setdefault("TELEGRAM_BOT_USERNAME", "eqparsing_bot")
warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import bootstrap, constants  # noqa: E402


EXPECTED_BOT_COMMANDS = [
    ("n", "Thêm 1 thiết bị thủ công (không cần quét)"),
    ("sua", "Sửa thông tin thiết bị theo mã MMTB"),
    ("list", "Danh sách thiết bị theo xưởng"),
    ("x", "Cấu hình xưởng / vị trí mặc định"),
    ("qr", "Xuất QR cho một mã MMTB"),
    ("qrrefresh", "Tạo lại QR trong cột QRCODE (1 máy hoặc toàn bộ)"),
    ("top10", "Xem / nạp lại danh sách mẫu máy (dùng khi thêm máy bằng /n)"),
    ("hdsd", "Hướng dẫn sử dụng"),
    ("cancel", "Huỷ thao tác đang làm"),
    ("help", "Trợ giúp"),
]

EXPECTED_CONFIG_STATES = {8: 1, 9: 1, 10: 1, 11: 2}
EXPECTED_CONV_STATES = {
    14: 2,
    15: 2,
    0: 1,
    1: 1,
    2: 9,
    12: 7,
    3: 5,
    13: 2,
    4: 1,
    5: 1,
    6: 1,
    91: 2,
}


def test_bot_commands_baseline():
    assert constants.BOT_COMMANDS == EXPECTED_BOT_COMMANDS


def test_config_conversation_baseline():
    ch = bootstrap.config_conv_handler
    assert len(ch.entry_points) == 2
    assert {k: len(v) for k, v in ch.states.items()} == EXPECTED_CONFIG_STATES
    assert len(ch.fallbacks) == 2
    assert ch.allow_reentry is True


def test_main_conversation_baseline():
    ch = bootstrap.conv_handler
    assert len(ch.entry_points) == 4
    assert {k: len(v) for k, v in ch.states.items()} == EXPECTED_CONV_STATES
    assert len(ch.fallbacks) == 3
    assert ch.allow_reentry is True


def test_registered_handlers_baseline():
    """Build the live Application (no network) and verify every registered handler."""
    app = bootstrap.build_application(token="123456:TEST")

    assert sorted(app.handlers.keys()) == [-1, 0]
    assert len(app.handlers[-1]) == 1
    assert len(app.handlers[0]) == 27
    assert len(app.error_handlers) == 1

    # Verify registered command names in group 0
    from telegram.ext import CallbackQueryHandler, CommandHandler, ConversationHandler

    commands = set()
    callback_patterns = []
    conv_names = []
    for h in app.handlers[0]:
        if isinstance(h, CommandHandler):
            commands.update(h.commands)
        elif isinstance(h, CallbackQueryHandler) and h.pattern is not None:
            callback_patterns.append(h.pattern.pattern)
        elif isinstance(h, ConversationHandler):
            conv_names.append(h.name)

    assert commands == {
        "start",
        "help",
        "cancel",
        "qr",
        "the",
        "top10",
        "mau",
        "hdsd",
        "huongdan",
        "guide",
        "list",
        "ds",
        "danhsach",
    }
    assert callback_patterns == [
        "^guide:",
        "^list(page)?:",
        "^qr_(edit|again):",
        "^multi_engine:",
        "^multi_save:confirm$",
        "^multi_save:cancel$",
        "^pos_set:",
    ]
    assert "qrrefresh_conversation" in conv_names
    assert bootstrap.config_conv_handler in app.handlers[0]
    assert bootstrap.conv_handler in app.handlers[0]
