"""The batch flow must not disturb the single-photo flow.

Sending ten photos at once and sending one photo are different jobs, but they
arrive through the same handler. These tests pin the boundary:

* one photo → the original engine picker, exactly once;
* two or more photos → no engine question, automatic OCR;
* an exhausted engine → the next one is tried, and the operator is only asked
  when nothing is left;
* the results go to the "Nháp" tab, never to the register.
"""

import asyncio
from collections import defaultdict

import pytest

import initbot
from bot.services.engine_selector import EngineOption


# ── Fakes ─────────────────────────────────────────────────────────────────────

class _FakeMessage:
    def __init__(self, chat_id=99):
        self.chat_id = chat_id
        self.texts = []
        self.markups = []
        # A callback query exposes ``query.message``; the handlers read
        # ``query.message.chat_id`` to reply, so the fake needs it too.
        self.message = self

    async def reply_text(self, text, reply_markup=None, parse_mode=None):
        self.texts.append(text)
        self.markups.append(reply_markup)
        return self

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.texts.append(text)
        self.markups.append(reply_markup)
        return self

    async def edit_message_text(self, text, reply_markup=None, parse_mode=None):
        self.texts.append(text)
        self.markups.append(reply_markup)
        return self


class _FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id=None, text=None, reply_markup=None,
                           parse_mode=None):
        message = _FakeMessage(chat_id)
        message.texts.append(text)
        message.markups.append(reply_markup)
        self.sent.append(message)
        return message


class _FakeApplication:
    def __init__(self):
        self.bot = _FakeBot()
        # ``CallbackContext.user_data`` indexes this mapping by user id, so it
        # must behave like the real ``defaultdict(dict)``.
        self.user_data = defaultdict(dict)


class _FakeContext:
    def __init__(self, application, user_id=1):
        self.application = application
        self.bot = application.bot
        self.user_data = application.user_data[user_id]


def _options():
    return [
        EngineOption("paddle", "Paddle OCR", "http://api/paddle", "multi_engine:paddle"),
        EngineOption("gemini1", "Gemini m1", "http://api/gemini?model_index=1",
                     "multi_engine:gemini1"),
        EngineOption("gemini2", "Gemini m2", "http://api/gemini?model_index=2",
                     "multi_engine:gemini2"),
    ]


def _raw(kv=None, error=None, status_code=200):
    return {"file_id": "f", "kv": kv or {}, "markdown": "",
            "error": error, "status_code": status_code}


# ── Single photo keeps the old behaviour ──────────────────────────────────────

def test_a_lone_photo_asks_for_an_engine(monkeypatch):
    """One photo must still show the engine picker, as before."""
    application = _FakeApplication()
    monkeypatch.setitem(initbot._batch_handlers, "application", application)
    monkeypatch.setitem(initbot._batch_handlers, "chat_id", {1: 99})

    asyncio.run(initbot._on_photo_batch(1, ["solo"]))

    assert len(application.bot.sent) == 1
    assert "Chọn engine OCR" in application.bot.sent[0].texts[0]


def test_a_lone_photo_does_not_run_ocr(monkeypatch):
    """The single-photo path must not spend an OCR call before the operator picks."""
    called = []

    async def fake_ocr(*args, **kwargs):
        called.append(args)
        return _raw()

    monkeypatch.setattr(initbot, "_ocr_one_image", fake_ocr)
    application = _FakeApplication()
    monkeypatch.setitem(initbot._batch_handlers, "application", application)
    monkeypatch.setitem(initbot._batch_handlers, "chat_id", {1: 99})

    asyncio.run(initbot._on_photo_batch(1, ["solo"]))

    assert called == []


# ── Two or more photos: automatic engine ──────────────────────────────────────

def test_a_batch_runs_ocr_without_asking(monkeypatch):
    """Ten photos must not produce an engine question."""
    async def fake_ocr(bot, file_id, endpoint, index):
        return _raw({"Mã MMTB": f"A-{index:02d}", "machine_name": f"Máy {index}"})

    monkeypatch.setattr(initbot, "_ocr_one_image", fake_ocr)
    monkeypatch.setattr(initbot, "load_user_config", lambda uid, ctx: None)

    application = _FakeApplication()
    context = _FakeContext(application)

    asyncio.run(initbot._run_batch_ocr(
        application.bot, 99, 1, context, ["a", "b", "c"], _options()
    ))

    texts = [t for m in application.bot.sent for t in m.texts]
    assert not any("Chọn engine OCR" in t for t in texts)
    assert any("Kết quả đọc hàng loạt" in t for t in texts)


def test_a_batch_uses_the_first_engine(monkeypatch):
    """Paddle is first in the preference order, so it is the one used."""
    used = []

    async def fake_ocr(bot, file_id, endpoint, index):
        used.append(endpoint)
        return _raw({"Mã MMTB": "A-01"})

    monkeypatch.setattr(initbot, "_ocr_one_image", fake_ocr)
    monkeypatch.setattr(initbot, "load_user_config", lambda uid, ctx: None)

    application = _FakeApplication()
    context = _FakeContext(application)

    asyncio.run(initbot._run_batch_ocr(
        application.bot, 99, 1, context, ["a", "b"], _options()
    ))

    assert used == ["http://api/paddle", "http://api/paddle"]


# ── Quota exhaustion ──────────────────────────────────────────────────────────

def test_an_exhausted_engine_falls_through_to_the_next(monkeypatch):
    """A 503 must move to the next engine automatically, not stop the batch."""
    used = []

    async def fake_ocr(bot, file_id, endpoint, index):
        used.append(endpoint)
        if "paddle" in endpoint:
            return _raw(error="API lỗi 503", status_code=503)
        return _raw({"Mã MMTB": "A-01"})

    monkeypatch.setattr(initbot, "_ocr_one_image", fake_ocr)
    monkeypatch.setattr(initbot, "load_user_config", lambda uid, ctx: None)

    application = _FakeApplication()
    context = _FakeContext(application)

    asyncio.run(initbot._run_batch_ocr(
        application.bot, 99, 1, context, ["a"], _options()
    ))

    assert "http://api/paddle" in used
    assert "http://api/gemini?model_index=1" in used
    assert context.user_data["bot_state"] == initbot.BotState.BATCH_REVIEW


def test_the_last_engine_exhausted_asks_the_operator(monkeypatch):
    """With nothing left to try, the operator must be offered a choice."""
    async def fake_ocr(bot, file_id, endpoint, index):
        return _raw(error="API lỗi 503", status_code=503)

    monkeypatch.setattr(initbot, "_ocr_one_image", fake_ocr)

    application = _FakeApplication()
    context = _FakeContext(application)

    # Only one engine configured: exhausting it leaves nothing to fall back to.
    asyncio.run(initbot._run_batch_ocr(
        application.bot, 99, 1, context, ["a"], _options()[:1]
    ))

    assert context.user_data["bot_state"] == initbot.BotState.BATCH_SELECTING_ENGINE
    assert context.user_data["batch_images"] == ["a"]
    # The prompt is an edit of the progress message, so it is not in ``sent``.
    progress = application.bot.sent[0]
    assert any("hết lượt sử dụng" in t for t in progress.texts)


def test_the_exhausted_engine_is_not_offered_again(monkeypatch):
    """Offering an engine that just returned 503 would only fail again."""
    async def fake_ocr(bot, file_id, endpoint, index):
        return _raw(error="API lỗi 503", status_code=503)

    monkeypatch.setattr(initbot, "_ocr_one_image", fake_ocr)

    application = _FakeApplication()
    context = _FakeContext(application)

    # Two engines, both exhausted: the third was never tried, so it is the only
    # one the operator may still pick.
    asyncio.run(initbot._run_batch_ocr(
        application.bot, 99, 1, context, ["a"], _options()[:2]
    ))

    keyboard = application.bot.sent[-1].markups[-1]
    callbacks = [b.callback_data for row in keyboard.inline_keyboard for b in row]
    assert "batch_engine:paddle" not in callbacks
    assert "batch_engine:gemini1" not in callbacks


def test_a_non_quota_error_does_not_rotate(monkeypatch):
    """A 500 is a broken photo, not an exhausted engine."""
    used = []

    async def fake_ocr(bot, file_id, endpoint, index):
        used.append(endpoint)
        return _raw(error="API lỗi 500", status_code=500)

    monkeypatch.setattr(initbot, "_ocr_one_image", fake_ocr)
    monkeypatch.setattr(initbot, "load_user_config", lambda uid, ctx: None)

    application = _FakeApplication()
    context = _FakeContext(application)

    asyncio.run(initbot._run_batch_ocr(
        application.bot, 99, 1, context, ["a"], _options()
    ))

    assert used == ["http://api/paddle"]
    assert context.user_data["bot_state"] == initbot.BotState.BATCH_REVIEW


# ── Saving goes to the draft tab ──────────────────────────────────────────────

def test_saving_writes_to_the_draft_tab(monkeypatch):
    """The batch must never touch the register tab."""
    written = {}

    async def fake_append(results, source="TELEGRAM_BATCH"):
        written["count"] = len(results)
        written["source"] = source
        return ["A-01"]

    monkeypatch.setattr(initbot.draft_sheet_service, "append_draft_rows", fake_append)

    application = _FakeApplication()
    context = _FakeContext(application)
    context.user_data["bot_state"] = initbot.BotState.BATCH_REVIEW
    context.user_data["batch_classified"] = [
        {"kv": {"Mã MMTB": "A-01"}, "markdown": "", "valid": True, "error": None},
    ]

    query = _FakeMessage()
    query.data = initbot.CB_BATCH_SAVE
    query.from_user = type("U", (), {"id": 1})()

    async def answer():
        return None

    query.answer = answer

    update = type("Upd", (), {"callback_query": query})()

    asyncio.run(initbot.handle_batch_save(update, context))

    assert written == {"count": 1, "source": "TELEGRAM_BATCH"}
    assert context.user_data["bot_state"] == initbot.BotState.NORMAL
    assert "batch_classified" not in context.user_data


def test_a_failed_draft_write_is_reported(monkeypatch):
    """A write failure must be told apart from "nothing to write"."""
    async def fake_append(results, source="TELEGRAM_BATCH"):
        raise initbot.SheetsWriteError("quota exceeded")

    monkeypatch.setattr(initbot.draft_sheet_service, "append_draft_rows", fake_append)

    application = _FakeApplication()
    context = _FakeContext(application)
    context.user_data["bot_state"] = initbot.BotState.BATCH_REVIEW
    context.user_data["batch_classified"] = [
        {"kv": {"Mã MMTB": "A-01"}, "markdown": "", "valid": True, "error": None},
    ]

    query = _FakeMessage()
    query.data = initbot.CB_BATCH_SAVE
    query.from_user = type("U", (), {"id": 1})()

    async def answer():
        return None

    query.answer = answer

    update = type("Upd", (), {"callback_query": query})()

    asyncio.run(initbot.handle_batch_save(update, context))

    assert any("thất bại" in m.texts[0] for m in application.bot.sent)
    assert context.user_data["bot_state"] == initbot.BotState.NORMAL


def test_cancelling_discards_the_batch(monkeypatch):
    """Cancel must clear every key the flow owns."""
    application = _FakeApplication()
    context = _FakeContext(application)
    context.user_data["bot_state"] = initbot.BotState.BATCH_REVIEW
    context.user_data["batch_classified"] = [{"kv": {"Mã MMTB": "A-01"}}]
    context.user_data["batch_images"] = ["a"]

    query = _FakeMessage()
    query.from_user = type("U", (), {"id": 1})()

    async def answer():
        return None

    query.answer = answer

    update = type("Upd", (), {"callback_query": query})()

    asyncio.run(initbot.handle_batch_cancel(update, context))

    assert context.user_data["bot_state"] == initbot.BotState.NORMAL
    assert "batch_classified" not in context.user_data
    assert "batch_images" not in context.user_data
