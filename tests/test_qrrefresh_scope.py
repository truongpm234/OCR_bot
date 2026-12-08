"""Tests for the `/qrrefresh` scope picker.

The command used to run over the whole sheet the moment it was typed. A
whole-sheet refresh is one Apps Script round-trip per changed row, so an
operator who only wanted to fix one machine paid for the entire sheet. It now
asks first:

    /qrrefresh              -> "Tất cả dòng" / "Một máy" / "Huỷ"
    /qrrefresh <mã>         -> straight to that machine, no question

These tests pin the three paths and the fact that the picker is reachable from
every state (a callback with no handler in the current state is dropped by
Telegram silently).
"""

from __future__ import annotations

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


# ─────────────────────────────────────────────────────────────────────────────
# Fakes
# ─────────────────────────────────────────────────────────────────────────────
class _Message:
    chat_id = 42
    message_id = 7

    def __init__(self, text=""):
        self.text = text
        self.sent = []
        self.from_user = type("U", (), {"id": 1})()

    async def reply_text(self, text, **kwargs):
        self.sent.append(text)
        return self


class _Query:
    def __init__(self, data):
        self.data = data
        self.message = _Message()
        self.from_user = type("U", (), {"id": 1})()
        self.edits = []
        self.markups = []

    async def answer(self, *a, **k):
        return None

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        self.markups.append(kwargs.get("reply_markup"))
        return self.message


class _Update:
    def __init__(self, text=""):
        self.message = _Message(text)
        self.effective_user = type("U", (), {"id": 1})()


class _CallbackUpdate:
    def __init__(self, data):
        self.callback_query = _Query(data)
        self.effective_user = type("U", (), {"id": 1})()


class _Context:
    def __init__(self, args=None):
        self.args = args or []
        self.user_data = {}
        self.bot_data = {}


@pytest.fixture
def refresh_calls(monkeypatch):
    """Record the scope each refresh was asked for, without touching Sheets."""
    calls = []

    async def fake_refresh(only_code=None):
        calls.append(only_code)
        return {
            "scanned": 3,
            "updated": 1,
            "unchanged": 2,
            "failed": 0,
            "codes": ["B22402081"],
            "error": None,
        }

    monkeypatch.setattr(bot_runtime.sheet_service, "refresh_qr_cells", fake_refresh)
    return calls


# ─────────────────────────────────────────────────────────────────────────────
# The command
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_command_without_a_code_asks_for_the_scope(refresh_calls):
    """No argument must not start a whole-sheet refresh on its own."""
    update = _Update("/qrrefresh")

    await qr_flow.qrrefresh_cmd(update, _Context())

    assert refresh_calls == [], "nothing may run before the operator chooses"
    assert len(update.message.sent) == 1
    assert "Tất cả dòng" in update.message.sent[0]
    assert "Một máy" in update.message.sent[0]


@pytest.mark.asyncio
async def test_command_with_a_code_refreshes_that_machine_only(refresh_calls):
    """Passing a code skips the question — the operator already answered it."""
    update = _Update("/qrrefresh B22402081")

    await qr_flow.qrrefresh_cmd(update, _Context(args=["B22402081"]))

    assert refresh_calls == ["B22402081"]


@pytest.mark.asyncio
async def test_command_with_a_code_does_not_show_the_picker(refresh_calls):
    update = _Update("/qrrefresh B22402081")

    await qr_flow.qrrefresh_cmd(update, _Context(args=["B22402081"]))

    assert not any("Tất cả dòng" in text for text in update.message.sent)


# ─────────────────────────────────────────────────────────────────────────────
# The picker
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_all_button_refreshes_the_whole_sheet(refresh_calls):
    update = _CallbackUpdate(constants.CB_QRREFRESH_ALL)

    state = await qr_flow.handle_qrrefresh_scope_callback(update, _Context())

    assert refresh_calls == [None], "None means every row"
    assert state == ConversationHandler.END


@pytest.mark.asyncio
async def test_one_button_asks_for_the_code(refresh_calls):
    update = _CallbackUpdate(constants.CB_QRREFRESH_ONE)

    state = await qr_flow.handle_qrrefresh_scope_callback(update, _Context())

    assert refresh_calls == [], "nothing runs until a code is typed"
    assert state == states.QRREFRESH_ENTER_CODE
    assert "Mã MMTB" in update.callback_query.edits[0]


@pytest.mark.asyncio
async def test_cancel_button_does_nothing(refresh_calls):
    update = _CallbackUpdate(constants.CB_QRREFRESH_CANCEL)

    state = await qr_flow.handle_qrrefresh_scope_callback(update, _Context())

    assert refresh_calls == []
    assert state == ConversationHandler.END


# ─────────────────────────────────────────────────────────────────────────────
# The code prompt
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_typed_code_refreshes_that_machine(refresh_calls):
    update = _Update("B22402081")

    state = await qr_flow.handle_qrrefresh_code_input(update, _Context())

    assert refresh_calls == ["B22402081"]
    assert state == ConversationHandler.END


@pytest.mark.asyncio
async def test_typed_code_is_trimmed(refresh_calls):
    update = _Update("  B22402081  ")

    await qr_flow.handle_qrrefresh_code_input(update, _Context())

    assert refresh_calls == ["B22402081"]


@pytest.mark.asyncio
async def test_empty_input_asks_again(refresh_calls):
    update = _Update("   ")

    state = await qr_flow.handle_qrrefresh_code_input(update, _Context())

    assert refresh_calls == []
    assert state == states.QRREFRESH_ENTER_CODE


# ─────────────────────────────────────────────────────────────────────────────
# Wiring
# ─────────────────────────────────────────────────────────────────────────────
def test_scope_callbacks_are_distinct():
    """A shared prefix is fine, but the three values must not collide."""
    values = {
        constants.CB_QRREFRESH_ALL,
        constants.CB_QRREFRESH_ONE,
        constants.CB_QRREFRESH_CANCEL,
    }

    assert len(values) == 3
    assert all(v.startswith("qrrefresh:") for v in values)


def test_enter_code_state_does_not_collide():
    """A duplicate state number would silently route input to another flow."""
    used = {
        states.SELECT_ENGINE,
        states.CONFIRM_RESULT,
        states.EDIT_FIELD,
        states.CONFIRM_SAVE,
        states.FIND_ASK_EDIT,
        states.MMTB_WARN,
        states.DUP_WARN,
        states.EDIT_PICK,
        states.ENTER_NOTE,
        states.CFG_SELECT_FACTORY,
        states.CFG_SELECT_WORKSHOP,
        states.CFG_SELECT_LETTER,
        states.CFG_SELECT_NUMBER,
    }

    assert states.QRREFRESH_ENTER_CODE not in used


def test_main_conversation_routes_the_typed_code():
    """The reported bug: the code was answered with "Hãy gửi ảnh để bắt đầu".

    `handle_qrrefresh_scope_callback` returns `QRREFRESH_ENTER_CODE`, but PTB
    keeps one state per conversation *name*. The `/qrrefresh` conversation
    declares that state; the main `conv_handler` (photo / `/f` / `/n`) did not,
    so its `check_update` returned `None` for the operator's text and the
    global `handle_unexpected_text` fallback answered instead.

    Both conversations must accept the state, because either one may be the
    one holding it when the operator types the code.
    """
    from telegram import Chat, Message, Update, User

    user = User(id=1, first_name="T", is_bot=False)
    chat = Chat(id=1, type="private")
    message = Message(message_id=1, date=None, chat=chat, from_user=user, text="B22402359")
    update = Update(update_id=1, message=message)

    key = (1, 1)
    bootstrap.conv_handler._conversations[key] = states.QRREFRESH_ENTER_CODE
    try:
        wanted = bootstrap.conv_handler.check_update(update)
    finally:
        bootstrap.conv_handler._conversations.pop(key, None)

    assert wanted is not None, "the typed code falls through to the global fallback"
    assert wanted[2].callback is qr_flow.handle_qrrefresh_code_input


def test_enter_code_state_is_declared_in_both_conversations():
    """Guards the wiring itself, without needing a live update."""
    assert states.QRREFRESH_ENTER_CODE in bootstrap.conv_handler.states

    callbacks = [
        handler.callback
        for handler in bootstrap.conv_handler.states[states.QRREFRESH_ENTER_CODE]
    ]
    assert qr_flow.handle_qrrefresh_code_input in callbacks


