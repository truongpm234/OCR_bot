"""Regression tests: editing one field must never touch another field.

Symptom reported in production: opening *Trạng thái* from the field menu and
picking a value overwrote **Vị trí** (or whatever the sequential cursor pointed
at) instead of the status. Root cause: the status callback read
``context.user_data["field_index"]`` -- a cursor left over from the previous
field -- while the menu stored the real index in ``picker_index``.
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
from bot.handlers import field_picker_flow  # noqa: E402


def _chat():
    class _Message:
        chat_id = 1
        message_id = 10

    class _Query:
        data = ""
        message = _Message()
        from_user = type("U", (), {"id": 1})()

        def __init__(self, data=""):
            self.data = data
            self.edits = []

        async def answer(self, *a, **k):
            return True

        async def edit_message_text(self, text=None, **kwargs):
            self.edits.append(text)

    class _Update:
        def __init__(self, data=""):
            self.callback_query = _Query(data)
            self.effective_user = type("U", (), {"id": 1})()

    return _Update


class _Context:
    def __init__(self, **user_data):
        self.user_data = user_data
        self.bot_data = {}
        self.chat_data = {}
        self.bot = _Bot()


class _Bot:
    async def send_message(self, *a, **k):
        return True

    async def send_photo(self, *a, **k):
        return True

    async def send_document(self, *a, **k):
        return True


STATUS_IDX = next(i for i, (_, k) in enumerate(constants.FIELDS) if k == "status")

#: A callback whose value differs from the seeded "Đang hoạt động", so the test
#: can tell "written" from "left alone".
OTHER_STATUS_CB = next(
    cb for cb, label in constants.STATUS_BY_CALLBACK.items() if label != "Đang hoạt động"
)
OTHER_STATUS = constants.STATUS_BY_CALLBACK[OTHER_STATUS_CB]


@pytest.fixture
def no_forward(monkeypatch):
    """Stop the sequential flow from asking for the next field."""
    async def _noop(context, chat_id):
        return states.EDIT_FIELD

    monkeypatch.setattr(field_picker_flow, "_ask_next_field", _noop)
    return monkeypatch


@pytest.fixture
def no_picker(monkeypatch):
    """Stop the menu return from rendering an actual Telegram message."""
    async def _noop(context, chat_id, note=""):
        return states.EDIT_FIELD

    monkeypatch.setattr(field_picker_flow, "_back_to_picker", _noop)
    return monkeypatch


@pytest.mark.asyncio
async def test_status_chosen_from_menu_writes_to_status_not_position(no_picker):
    """The exact reported bug: cursor on Vị trí, menu opens Trạng thái."""
    ctx = _Context(
        kv={"machine_name": "MÁY HÀN", "Vị trí": "B11-12", "status": "Đang hoạt động"},
        field_index=4,          # stale cursor pointing at Vị trí
        picker_index=STATUS_IDX,
    )

    update = _chat()(OTHER_STATUS_CB)
    await edit_flow.handle_status_callback(update, ctx)

    assert ctx.user_data["kv"]["Vị trí"] == "B11-12", "position must be untouched"
    assert ctx.user_data["kv"]["machine_name"] == "MÁY HÀN"
    assert ctx.user_data["kv"]["status"] == OTHER_STATUS, "status must change"


@pytest.mark.asyncio
async def test_sequential_status_flow_still_writes_status(no_forward):
    """With no menu open, the cursor itself decides -- unchanged behaviour."""
    ctx = _Context(
        kv={"machine_name": "MÁY HÀN", "status": "Đang hoạt động"},
        field_index=STATUS_IDX,
        picker_index=None,
    )

    await edit_flow.handle_status_callback(_chat()(OTHER_STATUS_CB), ctx)

    assert ctx.user_data["kv"]["status"] == OTHER_STATUS
    assert ctx.user_data["kv"]["machine_name"] == "MÁY HÀN"


@pytest.mark.asyncio
async def test_unknown_status_callback_is_rejected_not_written_as_dash(no_forward):
    ctx = _Context(kv={"status": "Đang hoạt động"}, field_index=STATUS_IDX, picker_index=None)

    await edit_flow.handle_status_callback(_chat()("status:bogus"), ctx)

    assert ctx.user_data["kv"]["status"] == "Đang hoạt động", "must not become '—'"


@pytest.mark.asyncio
async def test_typed_text_only_changes_the_field_being_edited(no_forward):
    """Typing a new position must leave every other field byte-identical."""
    kv = {
        "machine_name": "MÁY HÀN CỔNG DH1500",
        "Mã MMTB": "B22402364",
        "Model": "DH1500",
        "Xưởng": "AH2",
        "Vị trí": "B11-12",
        "status": "Đang hoạt động",
    }
    before = dict(kv)
    ctx = _Context(kv=kv, field_index=4, picker_index=None)

    class _Update:
        message = type("M", (), {"text": "c13", "reply_text": None})
        effective_user = type("U", (), {"id": 1})()

        class _M:
            text = "c13"
            chat_id = 1

        message = _M()

        async def reply_text(self, *a, **k):  # pragma: no cover - not reached
            return True

    update = _Update()

    async def _reply(*a, **k):
        return True

    update.message.reply_text = _reply

    await edit_flow.handle_field_input(update, ctx)

    after = ctx.user_data["kv"]
    for field in ("machine_name", "Mã MMTB", "Model", "Xưởng", "status"):
        assert after[field] == before[field], f"{field} must not change"
    assert after["Vị trí"] == "C13"


@pytest.mark.asyncio
async def test_typed_machine_name_keeps_its_own_capitalisation(no_forward):
    """Only codes and positions are upper-cased; names are stored as typed."""
    ctx = _Context(kv={"machine_name": "cũ"}, field_index=0, picker_index=None)

    class _M:
        text = "Máy hàn Ehave CM500"
        chat_id = 1

        async def reply_text(self, *a, **k):
            return True

    class _Update:
        message = _M()
        effective_user = type("U", (), {"id": 1})()

    await edit_flow.handle_field_input(_Update(), ctx)

    assert ctx.user_data["kv"]["machine_name"] == "Máy hàn Ehave CM500"


@pytest.mark.asyncio
async def test_chosen_status_survives_until_save(no_forward):
    """A status picked before saving must still be in the payload at save time."""
    ctx = _Context(
        kv={"machine_name": "MÁY HÀN", "Mã MMTB": "B22402364", "Vị trí": "B11-12"},
        field_index=STATUS_IDX,
        picker_index=None,
    )

    await edit_flow.handle_status_callback(_chat()(OTHER_STATUS_CB), ctx)

    # The value is already in kv, i.e. what the save step reads.
    assert ctx.user_data["kv"]["status"] == OTHER_STATUS
