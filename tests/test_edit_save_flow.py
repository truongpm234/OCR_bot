"""Tests for the two bot-flow fixes:

1. "Không xác định" is offered as a status everywhere.
2. Saving after editing must not require walking through the skipped fields:
   ``pick:done`` goes straight to the summary, and the save step resolves the
   target row from the sheet instead of trusting stashed state.
"""
import os
import sys
import warnings

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST")
os.environ.setdefault("TELEGRAM_BOT_USERNAME", "eqparsing_bot")
warnings.filterwarnings("ignore")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from telegram.ext import ConversationHandler  # noqa: E402
from bot import bootstrap, constants, runtime as bot_runtime, states  # noqa: E402
from bot.handlers import edit_flow, field_picker_flow, find_flow, manual_flow, note_flow, qr_flow, save_core  # noqa: E402
from bot.services import settings_service  # noqa: E402
from bot.ui import keyboards  # noqa: E402
from bot.utils import formatting, kv, shims  # noqa: E402
from bot.handlers import field_picker_flow  # noqa: E402


# ─────────────────────────────────────────────────────────────────────────────
# 1. Status choices
# ─────────────────────────────────────────────────────────────────────────────


def test_unknown_status_is_offered():
    values = [value for _label, _cb, value in constants.STATUS_CHOICES]
    assert "Không xác định" in values

    callbacks = [cb for _label, cb, _value in constants.STATUS_CHOICES]
    assert "status:unknown" in callbacks

    assert constants.STATUS_BY_CALLBACK["status:unknown"] == "Không xác định"


def test_every_status_button_fits_telegram_label_limit():
    """Button labels are capped at 64 *bytes*, not characters."""
    for label, callback, _value in constants.STATUS_CHOICES:
        assert len(label.encode("utf-8")) <= 64, label
        assert len(callback.encode("utf-8")) <= 64, callback


def test_status_keyboard_contains_every_choice():
    keyboard = keyboards.status_keyboard()

    rendered = [button.callback_data for row in keyboard for button in row]
    expected = [cb for _label, cb, _value in constants.STATUS_CHOICES]
    assert rendered == expected


def test_status_choices_all_distinct():
    labels = [label for label, _cb, _value in constants.STATUS_CHOICES]
    callbacks = [cb for _label, cb, _value in constants.STATUS_CHOICES]
    values = [value for _label, _cb, value in constants.STATUS_CHOICES]

    assert len(set(labels)) == len(labels)
    assert len(set(callbacks)) == len(callbacks)
    assert len(set(values)) == len(values)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Save-after-edit must not depend on hidden state
# ─────────────────────────────────────────────────────────────────────────────


class _Bot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id=None, text="", **kwargs):
        self.messages.append(text)
        return True

    async def send_document(self, **kwargs):
        return True

    async def send_photo(self, **kwargs):
        return True


class _Message:
    chat_id = 42


class _Query:
    def __init__(self, data):
        self.data = data
        self.message = _Message()
        self.edits = []

    async def answer(self):
        return None

    async def edit_message_text(self, text="", **kwargs):
        self.edits.append(text)

    @property
    def from_user(self):
        class U:
            id = 1

        return U()


class _Context:
    def __init__(self, user_data):
        self.user_data = user_data
        self.bot_data = {}
        self.bot = _Bot()


class _Update:
    def __init__(self, data):
        self.callback_query = _Query(data)


@pytest.mark.asyncio
async def test_pick_done_goes_to_summary_without_an_open_field(monkeypatch):
    """«Xong, lưu lại» used to fall back into the sequential loop.

    That is the reported bug: the save button only appeared after the user
    pressed "bỏ qua" through every remaining field.
    """
    called = {}

    async def _fake_summary(context, chat_id):
        called["summary"] = True
        return "SUMMARY"

    async def _fake_ask_next(context, chat_id):
        called["asked_next"] = True
        return "ASK_NEXT"

    monkeypatch.setattr(field_picker_flow, "_show_correction_summary", _fake_summary)
    monkeypatch.setattr(field_picker_flow, "_ask_next_field", _fake_ask_next)

    ctx = _Context({"kv": {"Mã MMTB": "B1"}, "field_index": 0})
    update = _Update(constants.CB_PICK_DONE)

    result = await edit_flow.handle_pick_callback(update, ctx)

    assert result == "SUMMARY"
    assert called.get("summary") is True
    assert "asked_next" not in called


@pytest.mark.asyncio
async def test_save_resolves_row_from_sheet_when_index_is_missing(monkeypatch):
    """The update must find its row at save time, not trust early state.

    ``find_row_index`` is stashed by /f; flows that rebuild ``user_data`` lost
    it and the write failed with "Cập nhật thất bại".
    """
    updates = {}

    async def _lookup(code):
        updates["looked_up"] = code
        return {"row_index": 77, "kv": {"Mã MMTB": code}}

    async def _update_row(row_index, row_data, source="FIND_UPDATE", changed_keys=None, note_value=None):
        updates["row_index"] = row_index
        updates["row_data"] = row_data
        updates["changed_keys"] = changed_keys
        updates["note_value"] = note_value
        return True

    monkeypatch.setattr(
        bot_runtime.sheet_service, "lookup_row_by_mmtb_raise_errors", _lookup
    )
    monkeypatch.setattr(bot_runtime.sheet_service, "update_row_in_sheet", _update_row)
    monkeypatch.setattr(settings_service, "get_user_location", lambda _uid: "")

    ctx = _Context(
        {
            "kv": {"Mã MMTB": "B22402081", "machine_name": "MÁY HÀN"},
            "is_find_edit": True,
            "find_mmtb_code": "B22402081",
            # note: no "find_row_index" -- exactly the failing case
        }
    )
    update = _Update(constants.CB_FIND_SAVE)

    await find_flow.handle_find_save_confirmation(update, ctx)

    assert updates["looked_up"] == "B22402081"
    assert updates["row_index"] == 77, "row must be resolved, not None"
    assert updates["row_data"][1] == "B22402081"


@pytest.mark.asyncio
async def test_save_reports_clearly_when_row_cannot_be_found(monkeypatch):
    """No silent "failed" — tell the user what to do instead."""

    async def _lookup(code):
        return None

    monkeypatch.setattr(
        bot_runtime.sheet_service, "lookup_row_by_mmtb_raise_errors", _lookup
    )

    ctx = _Context(
        {"kv": {"Mã MMTB": "KHONGCO"}, "is_find_edit": True, "find_mmtb_code": "KHONGCO"}
    )
    update = _Update(constants.CB_FIND_SAVE)

    await find_flow.handle_find_save_confirmation(update, ctx)

    assert any("Không xác định được dòng" in m for m in ctx.bot.messages)


@pytest.mark.asyncio
async def test_find_edit_choice_preserves_row_bookkeeping(monkeypatch):
    """Entering the edit flow must carry over the data the save step needs."""
    ctx = _Context(
        {
            "find_kv": {"Mã MMTB": "B22402081"},
            "find_row_index": 12,
            "find_mmtb_code": "B22402081",
        }
    )
    update = _Update(constants.CB_FIND_EDIT_YES)

    async def _fake_picker(context, chat_id, edit_message=None):
        return "PICK"

    monkeypatch.setattr(field_picker_flow, "_show_field_picker", _fake_picker)

    await find_flow.handle_find_edit_choice(update, ctx)

    assert ctx.user_data["kv"]["Mã MMTB"] == "B22402081"
    assert ctx.user_data["find_row_index"] == 12
    assert ctx.user_data["find_mmtb_code"] == "B22402081"
    assert ctx.user_data["is_find_edit"] is True
