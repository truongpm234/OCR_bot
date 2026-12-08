"""Integration tests for the model-based /n (manual add) flow in initbot.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from telegram.ext import ConversationHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from telegram.ext import ConversationHandler  # noqa: E402
from bot import bootstrap, constants, runtime as bot_runtime, states  # noqa: E402
from bot.handlers import edit_flow, field_picker_flow, find_flow, manual_flow, note_flow, qr_flow, save_core  # noqa: E402
from bot.services import settings_service  # noqa: E402
from bot.ui import keyboards  # noqa: E402
from bot.utils import formatting, kv, shims  # noqa: E402
from bot.services import model_lookup_service as msvc  # noqa: E402


class _Message:
    chat_id = 42

    def __init__(self, text="", message_id=10):
        self.text = text
        self.message_id = message_id
        self.sent = []
        self.markups = []
        self.from_user = type("U", (), {"id": 1})()

    async def reply_text(self, text, **kwargs):
        self.sent.append(text)
        self.markups.append(kwargs.get("reply_markup"))
        return _Message(text, message_id=self.message_id + len(self.sent))


class _Query:
    def __init__(self, data, message_id=10):
        self.data = data
        self.message = _Message(message_id=message_id)
        self.from_user = type("U", (), {"id": 1})()
        self.edits = []
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        return self.message


class _Update:
    def __init__(self, text="", message_id=10):
        self.message = _Message(text, message_id=message_id)
        self.effective_user = type("U", (), {"id": 1})()


class _CallbackUpdate:
    def __init__(self, data, message_id=10):
        self.callback_query = _Query(data, message_id=message_id)
        self.effective_user = type("U", (), {"id": 1})()


class _Bot:
    def __init__(self):
        self.messages = []

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)
        return _Message(kwargs.get("text", ""), message_id=100 + len(self.messages))


class _Context:
    def __init__(self):
        self.args = []
        self.user_data = {}
        self.bot_data = {}
        self.bot = _Bot()


@pytest.fixture(autouse=True)
def _reset_master_cache():
    msvc.clear_cache()
    yield
    msvc.clear_cache()


def _button_callbacks(markup):
    return [
        (btn.text, btn.callback_data)
        for row in markup.inline_keyboard
        for btn in row
    ]


@pytest.mark.asyncio
async def test_slash_n_prompts_for_model_and_enters_manual_enter_model():
    ctx = _Context()
    state = await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    assert state == states.MANUAL_ENTER_MODEL
    assert any("Model" in m["text"] for m in ctx.bot.messages)


@pytest.mark.asyncio
async def test_empty_model_input_reprompts():
    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    u = _Update("   ")
    state = await manual_flow.handle_manual_model_input(u, ctx)

    assert state == states.MANUAL_ENTER_MODEL
    assert "chưa nhập" in u.message.sent[-1].lower()


@pytest.mark.asyncio
async def test_case_a_exact_match_skips_name_and_model_steps(monkeypatch):
    monkeypatch.setattr(
        msvc,
        "load_cached",
        lambda force=False: [{"model": "HKMG500", "name": "Máy hàn HKMG500"}],
    )

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    u = _Update("  hkmg500 ")
    state = await manual_flow.handle_manual_model_input(u, ctx)

    assert state == states.EDIT_FIELD
    assert ctx.user_data["kv"]["Model"] == "HKMG500"
    assert ctx.user_data["kv"]["machine_name"] == "Máy hàn HKMG500"
    assert ctx.user_data["field_index"] == 1  # Mã MMTB
    assert "HKMG500" in u.message.sent[-1]
    assert "Máy hàn HKMG500" in u.message.sent[-1]

    # Answering Mã MMTB skips index 2 (Model) and jumps straight to index 3 (Xưởng)
    state = await edit_flow.handle_field_input(_Update("B22409999"), ctx)
    assert state == states.EDIT_FIELD
    assert ctx.user_data["field_index"] == 3


@pytest.mark.asyncio
async def test_separator_and_case_variants_autofill_sheet_original(monkeypatch):
    monkeypatch.setattr(
        msvc,
        "load_cached",
        lambda force=False: [{"model": "HKMG-500", "name": "Máy hàn HKMG500"}],
    )

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    u = _Update("hkmg 500")
    state = await manual_flow.handle_manual_model_input(u, ctx)

    assert state == states.EDIT_FIELD
    assert ctx.user_data["kv"]["Model"] == "HKMG-500"
    assert ctx.user_data["kv"]["machine_name"] == "Máy hàn HKMG500"
    assert "HKMG-500" in u.message.sent[-1]


@pytest.mark.asyncio
async def test_prefix_match_never_autofills_even_with_one_hit(monkeypatch):
    monkeypatch.setattr(
        msvc,
        "load_cached",
        lambda force=False: [{"model": "HKMG500PRO", "name": "Máy hàn Pro"}],
    )

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)
    u = _Update("HKMG500")
    state = await manual_flow.handle_manual_model_input(u, ctx)

    assert state == states.MANUAL_ENTER_MODEL
    assert "machine_name" not in ctx.user_data["kv"]
    buttons = _button_callbacks(u.message.markups[-1])
    assert any("HKMG500PRO" in lbl for lbl, _ in buttons)
    assert any("Thêm model HKMG500" in lbl for lbl, _ in buttons)


@pytest.mark.asyncio
async def test_case_b_partial_match_pick_fills_name_and_continues(monkeypatch):
    monkeypatch.setattr(
        msvc,
        "load_cached",
        lambda force=False: [
            {"model": "HKMG500", "name": "Máy hàn 500"},
            {"model": "HKMG500PRO", "name": "Máy hàn Pro"},
        ],
    )

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    u = _Update("HKMG")
    state = await manual_flow.handle_manual_model_input(u, ctx)

    assert state == states.MANUAL_ENTER_MODEL
    buttons = _button_callbacks(u.message.markups[-1])
    assert any("HKMG500" in lbl for lbl, _ in buttons)
    assert any("Thêm model HKMG" in lbl for lbl, _ in buttons)

    pick_cb = [cb for lbl, cb in buttons if "HKMG500PRO" in lbl][0]
    msg_id = ctx.user_data["manual_model_msg_id"]
    cb_update = _CallbackUpdate(pick_cb, message_id=msg_id)
    state = await manual_flow.handle_manual_model_callback(cb_update, ctx)

    assert state == states.EDIT_FIELD
    assert ctx.user_data["kv"]["Model"] == "HKMG500PRO"
    assert ctx.user_data["kv"]["machine_name"] == "Máy hàn Pro"
    assert ctx.user_data["field_index"] == 1


@pytest.mark.asyncio
async def test_case_c_unknown_model_add_writes_sheet_and_updates_cache(monkeypatch):
    sheet_rows = [["TÊN MÁY", "MODEL"], ["Máy cũ", "OLD-1"]]

    class _Worksheet:
        def get_all_values(self):
            return list(sheet_rows)

        def append_row(self, row, **kwargs):
            sheet_rows.append(list(row))

    class _Spreadsheet:
        def get_worksheet(self, idx):
            return _Worksheet() if idx == 1 else None

    class _Client:
        def open(self, _name):
            return _Spreadsheet()

    monkeypatch.setattr(msvc, "GOOGLE_SHEETS_ENABLED", True)
    monkeypatch.setattr(msvc, "get_gspread_client", lambda: _Client())

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    # Search unknown model -> Case C
    u1 = _Update("NEW-900")
    state = await manual_flow.handle_manual_model_input(u1, ctx)
    assert state == states.MANUAL_ENTER_MODEL
    buttons = _button_callbacks(u1.message.markups[-1])
    add_cbs = [cb for lbl, cb in buttons if "Thêm model NEW-900" in lbl]
    assert len(add_cbs) == 1

    # Tap "Thêm model NEW-900" -> asks for machine name
    msg_id = ctx.user_data["manual_model_msg_id"]
    cb_u = _CallbackUpdate(add_cbs[0], message_id=msg_id)
    state = await manual_flow.handle_manual_model_callback(cb_u, ctx)
    assert state == states.MANUAL_ENTER_NAME

    # Empty name re-prompts
    empty_u = _Update("   ")
    state = await manual_flow.handle_manual_name_input(empty_u, ctx)
    assert state == states.MANUAL_ENTER_NAME

    # Valid name saves to sheet index 1 and updates cache
    name_u = _Update("Máy cắt Laser 900")
    state = await manual_flow.handle_manual_name_input(name_u, ctx)
    assert state == states.EDIT_FIELD
    assert ctx.user_data["kv"]["Model"] == "NEW-900"
    assert ctx.user_data["kv"]["machine_name"] == "Máy cắt Laser 900"
    assert sheet_rows[-1] == ["Máy cắt Laser 900", "NEW-900"]

    # Next /n immediately finds NEW-900 as an exact match without restarting
    ctx2 = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx2)
    u2 = _Update("new-900")
    state2 = await manual_flow.handle_manual_model_input(u2, ctx2)
    assert state2 == states.EDIT_FIELD
    assert ctx2.user_data["kv"]["machine_name"] == "Máy cắt Laser 900"


@pytest.mark.asyncio
async def test_add_model_blocked_when_canonical_row_already_exists(monkeypatch):
    monkeypatch.setattr(
        msvc,
        "load_cached",
        lambda force=False: [
            {"model": "AB-123", "name": "Máy gạch"},
            {"model": "AB123", "name": "Máy liền"},
        ],
    )

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    # Canonical collision -> buttons, never auto-pick
    u1 = _Update("ab_123")
    state = await manual_flow.handle_manual_model_input(u1, ctx)
    assert state == states.MANUAL_ENTER_MODEL
    assert "machine_name" not in ctx.user_data["kv"]
    buttons = _button_callbacks(u1.message.markups[-1])
    assert any("AB-123" in lbl for lbl, _ in buttons)
    assert any("AB123" in lbl for lbl, _ in buttons)
    add_cb = [cb for lbl, cb in buttons if "Thêm model" in lbl][0]

    msg_id = ctx.user_data["manual_model_msg_id"]
    cb_u = _CallbackUpdate(add_cb, message_id=msg_id)
    state = await manual_flow.handle_manual_model_callback(cb_u, ctx)
    assert state == states.MANUAL_ENTER_MODEL
    assert "machine_name" not in ctx.user_data["kv"]
    assert any("đã có" in text.lower() for text in cb_u.callback_query.edits)


@pytest.mark.asyncio
async def test_api_error_on_append_still_continues_flow(monkeypatch):
    monkeypatch.setattr(msvc, "load_cached", lambda force=False: [])
    monkeypatch.setattr(
        msvc,
        "append_model",
        lambda m, n: {"saved": False, "duplicate": False, "error": "API quota exceeded"},
    )

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)
    u1 = _Update("NEW-ERR")
    await manual_flow.handle_manual_model_input(u1, ctx)

    add_cb = [cb for lbl, cb in _button_callbacks(u1.message.markups[-1]) if "Thêm model" in lbl][0]
    await manual_flow.handle_manual_model_callback(
        _CallbackUpdate(add_cb, message_id=ctx.user_data["manual_model_msg_id"]),
        ctx,
    )

    u_name = _Update("Máy mới")
    state = await manual_flow.handle_manual_name_input(u_name, ctx)

    assert state == states.EDIT_FIELD
    assert ctx.user_data["kv"]["Model"] == "NEW-ERR"
    assert ctx.user_data["kv"]["machine_name"] == "Máy mới"
    assert "Không lưu được" in u_name.message.sent[-1]


@pytest.mark.asyncio
async def test_stale_button_from_earlier_search_is_ignored(monkeypatch):
    monkeypatch.setattr(
        msvc,
        "load_cached",
        lambda force=False: [
            {"model": "HK-100", "name": "Máy 1"},
            {"model": "CM-200", "name": "Máy 2"},
        ],
    )

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    # Search 1
    u1 = _Update("HK-10")
    await manual_flow.handle_manual_model_input(u1, ctx)
    old_cb = [cb for lbl, cb in _button_callbacks(u1.message.markups[-1]) if "HK-100" in lbl][0]
    old_msg_id = ctx.user_data["manual_model_msg_id"]

    # Search 2 supersedes Search 1
    u2 = _Update("CM-20")
    await manual_flow.handle_manual_model_input(u2, ctx)

    # Tapping old_cb from Search 1 must NOT apply CM-2
    stale_update = _CallbackUpdate(old_cb, message_id=old_msg_id)
    state = await manual_flow.handle_manual_model_callback(stale_update, ctx)
    assert state == states.MANUAL_ENTER_MODEL
    assert "machine_name" not in ctx.user_data["kv"]
    assert "cũ" in stale_update.callback_query.edits[-1].lower()


@pytest.mark.asyncio
async def test_cancel_and_restart_clean_up_manual_model_state(monkeypatch):
    monkeypatch.setattr(msvc, "load_cached", lambda force=False: [])

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)
    u1 = _Update("ABC")
    await manual_flow.handle_manual_model_input(u1, ctx)
    assert ctx.user_data.get("manual_pending_model") == "ABC"

    # Restart /n clears stale manual model state
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)
    assert "manual_pending_model" not in ctx.user_data
    assert "manual_model_suggestions" not in ctx.user_data

    # Cancel button ends conversation and clears user_data
    state = await manual_flow.handle_manual_model_callback(
        _CallbackUpdate(f"{msvc.CB_MODEL_PREFIX}c"), ctx
    )
    assert state == ConversationHandler.END
    assert ctx.user_data == {}


def test_conv_handler_registers_manual_model_states():
    assert states.MANUAL_ENTER_MODEL in bootstrap.conv_handler.states
    assert states.MANUAL_ENTER_NAME in bootstrap.conv_handler.states


@pytest.mark.asyncio
async def test_skip_button_is_offered_on_the_first_model_prompt():
    """A machine with no readable plate must not be trapped on the model step.

    The old /n went straight to the field loop, so the model step has to offer
    a way past itself from the very first prompt — not only after a failed
    lookup.
    """
    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    callbacks = _button_callbacks(ctx.bot.messages[-1]["reply_markup"])
    assert any(cb == f"{msvc.CB_MODEL_PREFIX}s:0" for _label, cb in callbacks)


@pytest.mark.asyncio
async def test_skip_button_enters_the_field_loop_without_a_model(monkeypatch):
    """Pressing "Bỏ qua" must reach the field loop, not silently do nothing.

    This is the regression the button shipped with: `parse_model_callback`
    returned "skip" but the handler had no branch for it, so the tap fell
    through to a bare `query.answer()` and the operator stayed stuck.
    """
    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)

    # seq 0 is what the first prompt sends, and `manual_model_seq` is unset at
    # that point — the skip branch must run before the staleness check.
    state = await manual_flow.handle_manual_model_callback(
        _CallbackUpdate(f"{msvc.CB_MODEL_PREFIX}s:0"), ctx
    )

    assert state == states.EDIT_FIELD
    assert ctx.user_data.get("manual_model_resolved") is False
    assert ctx.user_data.get("field_index") == 0
    # No model was invented: both fields stay empty for the operator to type.
    assert "Model" not in ctx.user_data["kv"]
    assert "machine_name" not in ctx.user_data["kv"]
    # The field loop really started (it asks for the first field).
    assert any("Tên thiết bị" in m["text"] for m in ctx.bot.messages)


@pytest.mark.asyncio
async def test_skip_after_a_failed_lookup_also_works(monkeypatch):
    """The skip button on the suggestion keyboard must work too."""
    monkeypatch.setattr(msvc, "load_cached", lambda force=False: [])

    ctx = _Context()
    await manual_flow.new_manual_cmd(_Update("/n"), ctx)
    await manual_flow.handle_manual_model_input(_Update("ABC500"), ctx)

    seq = ctx.user_data["manual_model_seq"]
    state = await manual_flow.handle_manual_model_callback(
        _CallbackUpdate(f"{msvc.CB_MODEL_PREFIX}s:{seq}"), ctx
    )

    assert state == states.EDIT_FIELD
    assert "Model" not in ctx.user_data["kv"]
    assert "manual_pending_model" not in ctx.user_data
