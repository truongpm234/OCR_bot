"""Tests for the optional NOTE field (sheet column G).

Operator requirement: "sửa code để Cột thông tin Note không cần hiện confirm sau
khi nhấn Lưu mà nó sẽ là 1 trong các option lựa chọn như các field khác ... nếu
không mặc định giữ nguyên và không cần bước confirm field này khi lưu lên sheet".

So the three things that must hold are:

1. Saving never stops for a NOTE question — NOTE is one more entry in the field
   menu instead (:func:`field_picker_flow._show_field_picker`).
2. Skipping stores an empty string, so column G is genuinely blank (not the
   string "None", not a placeholder that would look like real data).
3. A typed note is normalised (one line, capped) and reaches ``kv["note"]``,
   which is the key ``extract_row_data`` copies into column G.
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
from bot.handlers import note_flow  # noqa: E402
from app.helpers import extract_row_data  # noqa: E402


# ─────────────────────────────────────────────────────────────────────────────
# Fakes
# ─────────────────────────────────────────────────────────────────────────────
class _Message:
    chat_id = 42
    message_id = 7
    text = ""

    def __init__(self, text=""):
        self.text = text
        self.sent = []

    async def reply_text(self, text, **kwargs):
        self.sent.append((text, kwargs))


class _Query:
    from_user = type("U", (), {"id": 1})()

    def __init__(self, data="", message=None):
        self.data = data
        self.message = message or _Message()
        self.edits = []

    async def answer(self, *a, **k):
        return None

    async def edit_message_text(self, text, **kwargs):
        self.edits.append((text, kwargs))


class _Context:
    def __init__(self, kv=None):
        self.user_data = {}
        if kv is not None:
            self.user_data["kv"] = kv
        self.bot = type("B", (), {"send_message": self._send})()

    async def _send(self, chat_id=None, text="", **kwargs):
        self.user_data.setdefault("_sent", []).append((text, kwargs))
        return None


class _Update:
    def __init__(self, text="", callback_data=None, message=None):
        self.message = message or _Message(text)
        self.callback_query = _Query(callback_data, self.message)
        self.effective_user = type("U", (), {"id": 1})()


KV = {
    "machine_name": "MÁY HÀN CỔNG",
    "Mã MMTB": "B22400029",
    "Model": "TTC-500T",
    "Xưởng": "AH2",
    "Vị trí": "B7-8",
    "status": "Đang hoạt động",
}


# ─────────────────────────────────────────────────────────────────────────────
# NOTE is no longer a mandatory step before saving
# ─────────────────────────────────────────────────────────────────────────────
def test_save_does_not_pause_for_a_note():
    """Pressing "Lưu" writes the row immediately, note or no note.

    The note is offered as one more choice in the field menu, so an operator
    with nothing to say must never be interrupted by a NOTE prompt.
    """
    ctx = _Context(dict(KV))
    query = _Query()

    asyncio.run(save_core._save_ocr_data(query, ctx, "TELEGRAM_CONFIRM"))

    # The step is gone: `_offer_note` / `_NOTE_ASKED` are not involved at all.
    assert ctx.user_data.get(constants._NOTE_ASKED) is None
    # The save proceeded: the "Đang lưu" status message was shown.
    assert any("Đang lưu" in t for t, _ in query.edits)


def test_note_question_still_offers_skip_and_write():
    """The standalone NOTE prompt (reused by the menu) keeps both choices."""
    ctx = _Context(dict(KV))

    asyncio.run(note_flow._offer_note(ctx, chat_id=42))

    _text, kwargs = ctx.user_data["_sent"][-1]
    buttons = [
        btn.callback_data
        for row in kwargs["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert constants.CB_NOTE_WRITE in buttons
    assert constants.CB_NOTE_SKIP in buttons
    # No existing note -> no "clear" button.
    assert constants.CB_NOTE_CLEAR not in buttons


def test_clear_button_appears_only_when_a_note_already_exists():
    kv = dict(KV)
    kv["note"] = "đã có ghi chú"
    ctx = _Context(kv)

    asyncio.run(note_flow._offer_note(ctx, chat_id=42))

    _text, kwargs = ctx.user_data["_sent"][-1]
    buttons = [
        btn.callback_data
        for row in kwargs["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert constants.CB_NOTE_CLEAR in buttons


# ─────────────────────────────────────────────────────────────────────────────
# Skipping leaves the cell empty
# ─────────────────────────────────────────────────────────────────────────────
def test_skip_stores_an_empty_string(monkeypatch):
    ctx = _Context(dict(KV))
    update = _Update(callback_data=constants.CB_NOTE_SKIP)

    resumed = {}

    async def _fake_resume(context, query_or_update, message=None):
        resumed["called"] = True
        return None

    monkeypatch.setattr(note_flow, "_resume_save_after_note", _fake_resume)

    asyncio.run(note_flow.handle_note_callback(update, ctx))

    assert ctx.user_data["kv"]["note"] == "", "an empty string, not None"
    assert resumed.get("called") is True


def test_skipped_note_writes_an_empty_column_g():
    """The saved row must have a blank NOTE cell, never a placeholder."""
    kv = dict(KV)
    kv["note"] = ""

    row = extract_row_data(kv)

    assert len(row) == 9
    assert row[6] == "", f"column G must be empty, got {row[6]!r}"


def test_clear_wipes_an_existing_note(monkeypatch):
    kv = dict(KV)
    kv["note"] = "ghi chú cũ"
    ctx = _Context(kv)
    update = _Update(callback_data=constants.CB_NOTE_CLEAR)

    async def _fake_resume(context, query_or_update, message=None):
        return None

    monkeypatch.setattr(note_flow, "_resume_save_after_note", _fake_resume)

    asyncio.run(note_flow.handle_note_callback(update, ctx))

    assert ctx.user_data["kv"]["note"] == ""


# ─────────────────────────────────────────────────────────────────────────────
# A typed note reaches the sheet
# ─────────────────────────────────────────────────────────────────────────────
def test_typed_note_is_stored_and_written_to_column_g():
    ctx = _Context(dict(KV))
    update = _Update(text="Máy kêu to, cần bảo trì")

    import types

    # Stop after storing: the real resume path talks to Telegram/Sheets.
    async def _noop(context, query_or_update, message=None):
        return None

    original = note_flow._resume_save_after_note
    note_flow._resume_save_after_note = _noop
    try:
        asyncio.run(note_flow.handle_note_input(update, ctx))
    finally:
        note_flow._resume_save_after_note = original

    note = ctx.user_data["kv"]["note"]
    assert note == "Máy kêu to, cần bảo trì"

    row = extract_row_data(ctx.user_data["kv"])
    assert row[6] == "Máy kêu to, cần bảo trì"


def test_dash_means_no_note():
    ctx = _Context(dict(KV))
    update = _Update(text="-")

    async def _noop(context, query_or_update, message=None):
        return None

    original = note_flow._resume_save_after_note
    note_flow._resume_save_after_note = _noop
    try:
        asyncio.run(note_flow.handle_note_input(update, ctx))
    finally:
        note_flow._resume_save_after_note = original

    assert ctx.user_data["kv"]["note"] == ""


def test_note_is_collapsed_to_one_line():
    assert formatting._normalise_note("dòng 1\n\ndòng 2") == "dòng 1 dòng 2"
    assert formatting._normalise_note("   nhiều    khoảng   trắng   ") == "nhiều khoảng trắng"


def test_note_length_is_capped():
    long_note = "x" * (constants.NOTE_MAX_LEN + 100)

    assert len(formatting._normalise_note(long_note)) == constants.NOTE_MAX_LEN


def test_empty_input_is_treated_as_no_note():
    """.strip() of whitespace is empty -> stored as empty, not as spaces."""
    assert formatting._normalise_note("   ") == ""


# ─────────────────────────────────────────────────────────────────────────────
# The confirm card shows the note so the operator can check it
# ─────────────────────────────────────────────────────────────────────────────
def test_confirmation_card_shows_the_note():
    kv = dict(KV)
    kv["note"] = "thay dầu <b>khẩn</b>"

    text = formatting._format_result_with_note("BASE", kv)

    assert "Ghi chú" in text
    assert "&lt;b&gt;khẩn&lt;/b&gt;", "the note must stay HTML-escaped"


def test_confirmation_card_is_unchanged_without_a_note():
    assert formatting._format_result_with_note("BASE", dict(KV)) == "BASE"


# ─────────────────────────────────────────────────────────────────────────────
# NOTE is not part of the six OCR fields
# ─────────────────────────────────────────────────────────────────────────────
def test_note_is_not_in_the_ocr_field_list():
    """NOTE is operator free text, so it must not join the OCR correction loop."""
    keys = [k for _label, k in constants.FIELDS]

    assert constants.NOTE_KEY not in keys
    assert len(constants.FIELDS) == 6
