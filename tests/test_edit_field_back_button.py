"""The "đổi ý" escape hatch: back to the field list without saving.

While answering a field prompt the operator could only go forward — the
"↩️ Quay lại danh sách" button sent `pick:done`, which jumps to the save
summary. Someone who opened the wrong field had to either type a value or
save. It now sends `pick:menu`, which returns to the list and clears the
pending field so the next typed value is not written into the abandoned slot.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from telegram.ext import ConversationHandler  # noqa: E402
from bot import bootstrap, constants, runtime as bot_runtime, states  # noqa: E402
from bot.handlers import edit_flow, field_picker_flow, find_flow, manual_flow, note_flow, qr_flow, save_core  # noqa: E402
from bot.services import settings_service  # noqa: E402
from bot.ui import keyboards  # noqa: E402
from bot.utils import formatting, kv, shims  # noqa: E402
from bot.ui import field_picker as _picker  # noqa: E402


class _Message:
    chat_id = 42
    message_id = 7

    def __init__(self):
        self.sent = []


class _Query:
    def __init__(self, data):
        self.data = data
        self.message = _Message()
        self.edits = []
        self.markups = []

    async def answer(self, *a, **k):
        return None

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        self.markups.append(kwargs.get("reply_markup"))
        return self.message


class _Update:
    def __init__(self, query):
        self.callback_query = query
        self.message = None
        self.effective_user = type("U", (), {"id": 1})()


async def _noop_send(*a, **k):
    return None


class _Context:
    def __init__(self, user_data=None):
        self.user_data = user_data if user_data is not None else {}
        self.chat_data = {}
        self.bot = type("B", (), {"send_message": _noop_send})()


def _buttons(markup):
    """Flatten an InlineKeyboardMarkup into (label, callback_data) pairs."""
    if markup is None:
        return []
    return [
        (button.text, button.callback_data)
        for row in markup.inline_keyboard
        for button in row
    ]


def _open_field(key):
    """Tap the menu button for ``key`` and return (context, query)."""
    idx = _picker.field_slot(constants.PICKER_FIELDS, key)
    assert idx >= 0, f"{key} is not in the picker"
    context = _Context({"kv": {}})
    query = _Query(f"{constants.CB_PICK_PREFIX}{idx}")
    asyncio.run(edit_flow.handle_pick_callback(_Update(query), context))
    return context, query


# ─────────────────────────────────────────────────────────────────────────────
# The button itself
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("key", ["machine_name", "status", "Mã MMTB", "Model", "Xưởng", "Vị trí"])
def test_every_field_prompt_offers_a_back_button(key):
    """Whatever field is open, there must be a way out that does not save."""
    _context, query = _open_field(key)

    labels = [label for label, _ in _buttons(query.markups[-1])]
    assert any("Quay lại danh sách" in label for label in labels), labels


def test_the_back_button_returns_to_the_list_not_the_summary():
    """`pick:done` saves; `pick:menu` goes back. The button must use the latter."""
    _context, query = _open_field("machine_name")

    back = [
        data
        for label, data in _buttons(query.markups[-1])
        if "Quay lại danh sách" in label
    ]
    assert back == [constants.CB_PICK_MENU]
    assert back != [constants.CB_PICK_DONE]


def test_the_note_prompt_back_button_also_returns_to_the_list():
    _context, query = _open_field(constants.NOTE_KEY)

    back = [
        data
        for label, data in _buttons(query.markups[-1])
        if "Quay lại danh sách" in label
    ]
    assert back == [constants.CB_PICK_MENU]


# ─────────────────────────────────────────────────────────────────────────────
# What the button does
# ─────────────────────────────────────────────────────────────────────────────
def test_back_clears_the_pending_field():
    """Otherwise the next typed value lands in the field just abandoned."""
    context = _Context({"kv": {}, "picker_index": 3, "field_index": 3})
    query = _Query(constants.CB_PICK_MENU)

    state = asyncio.run(edit_flow.handle_pick_callback(_Update(query), context))

    assert "picker_index" not in context.user_data
    assert state == states.EDIT_PICK


def test_back_shows_the_field_list():
    context = _Context({"kv": {}, "picker_index": 2})
    query = _Query(constants.CB_PICK_MENU)

    asyncio.run(edit_flow.handle_pick_callback(_Update(query), context))

    assert any("Chọn thông tin cần sửa" in text for text in query.edits), query.edits
    labels = [label for label, _ in _buttons(query.markups[-1])]
    assert any("Xong, lưu lại" in label for label in labels), labels


def test_back_does_not_save():
    """The summary is the save screen; going back must not reach it."""
    context = _Context({"kv": {}, "picker_index": 2})
    query = _Query(constants.CB_PICK_MENU)

    asyncio.run(edit_flow.handle_pick_callback(_Update(query), context))

    assert not any("Xác nhận" in text for text in query.edits), query.edits


def test_back_keeps_the_values_already_entered():
    """Going back is not a reset — earlier edits must survive."""
    kv = {"machine_name": "Máy hàn Mig", "model": "HKMG500"}
    context = _Context({"kv": kv, "picker_index": 2})
    query = _Query(constants.CB_PICK_MENU)

    asyncio.run(edit_flow.handle_pick_callback(_Update(query), context))

    assert context.user_data["kv"] == kv


def test_back_is_reachable_from_the_edit_field_state():
    """The prompt is shown from EDIT_FIELD, so the button must be routed there."""
    callbacks = [
        handler.callback
        for handler in bootstrap.conv_handler.states[states.EDIT_FIELD]
    ]
    assert edit_flow.handle_pick_callback in callbacks


def test_back_is_reachable_from_the_edit_pick_state():
    callbacks = [
        handler.callback
        for handler in bootstrap.conv_handler.states[states.EDIT_PICK]
    ]
    assert edit_flow.handle_pick_callback in callbacks
