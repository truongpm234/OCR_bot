"""Tests for the bot-facing save/report contract in ``initbot``.

These pin the guarantee that the user is told the truth about what happened:

* a write failure  -> "❌ ... thất bại"
* nothing written   -> "⚠️ Không có dòng nào được ghi"
* a real write      -> "✅ ... thành công" and **no** premature message

``_persist_and_report`` and ``_send_*_qr`` are exactly the seams that used to
lie, so they are tested directly against a fake ``context.bot``.
"""

import os
import sys
import warnings

import pytest

# initbot is a script-style module; it needs a token to import.
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST")
os.environ.setdefault("TELEGRAM_BOT_USERNAME", "eqparsing_bot")
warnings.filterwarnings("ignore")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import runtime as bot_runtime  # noqa: E402
from bot.services import persistence  # noqa: E402
from app import helpers  # noqa: E402


class FakeBot:
    """Captures what the handlers would send to Telegram."""

    def __init__(self):
        self.messages = []
        self.photos = []
        self.documents = []

    async def send_message(self, chat_id=None, text="", **kwargs):
        self.messages.append({"chat_id": chat_id, "text": text, **kwargs})

    async def send_photo(self, chat_id=None, photo=None, caption="", **kwargs):
        self.photos.append({"chat_id": chat_id, "caption": caption})
        return True

    async def send_document(self, chat_id=None, document=None, caption="", **kwargs):
        self.documents.append(
            {"chat_id": chat_id, "caption": caption, "name": kwargs.get("filename")}
        )
        return True

    async def get_me(self):
        class Me:
            username = "eqparsing_bot"

        return Me()


class FakeContext:
    def __init__(self):
        self.bot = FakeBot()
        self.bot_data = {}
        self.user_data = {}


@pytest.fixture
def ctx():
    return FakeContext()


@pytest.fixture
def fake_sheet(monkeypatch):
    """Replace sheet_service.append_results with a controllable stub."""
    calls = []

    async def _append(results, source="UNKNOWN", force=False):
        outcome = calls.pop(0) if calls else []
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(bot_runtime.sheet_service, "append_results", _append)
    return calls


KV = {"machine_name": "MÁY HÀN", "Mã MMTB": "B22402081", "Model": "CM-500"}


def _result():
    from app.schemas import OCRResult

    return OCRResult(markdown="", key_value=KV)


async def test_write_failure_reports_error_and_returns_empty(ctx, fake_sheet):
    fake_sheet.append(helpers.SheetsWriteError("quota exceeded"))

    inserted = await persistence._persist_and_report(ctx, 1, [_result()], "TEST")

    assert inserted == []
    assert len(ctx.bot.messages) == 1
    assert "thất bại" in ctx.bot.messages[0]["text"]
    assert "quota exceeded" in ctx.bot.messages[0]["text"]


async def test_unavailable_sheet_reports_error(ctx, fake_sheet):
    fake_sheet.append(helpers.SheetsUnavailableError("no credentials"))

    inserted = await persistence._persist_and_report(ctx, 1, [_result()], "TEST")

    assert inserted == []
    assert "thất bại" in ctx.bot.messages[0]["text"]


async def test_unexpected_exception_reports_error(ctx, fake_sheet):
    fake_sheet.append(RuntimeError("boom"))

    inserted = await persistence._persist_and_report(ctx, 1, [_result()], "TEST")

    assert inserted == []
    assert "thất bại" in ctx.bot.messages[0]["text"]


async def test_duplicate_only_reports_warning_not_success(ctx, fake_sheet):
    fake_sheet.append([])          # [] == nothing written

    inserted = await persistence._persist_and_report(ctx, 1, [_result()], "TEST")

    assert inserted == []
    text = ctx.bot.messages[0]["text"]
    assert "Không có dòng nào được ghi" in text
    assert "thành công" not in text


async def test_success_is_silent_and_returns_codes(ctx, fake_sheet):
    """On success the helper must NOT send anything: the caller owns the ✅."""
    fake_sheet.append(["B22402081"])

    inserted = await persistence._persist_and_report(ctx, 1, [_result()], "TEST")

    assert inserted == ["B22402081"]
    assert ctx.bot.messages == []      # exactly one message, sent by the caller


async def test_force_flag_is_forwarded(ctx, fake_sheet, monkeypatch):
    seen = {}

    async def _append(results, source="UNKNOWN", force=False):
        seen["force"] = force
        return ["B22402081"]

    monkeypatch.setattr(bot_runtime.sheet_service, "append_results", _append)

    await persistence._persist_and_report(ctx, 1, [_result()], "TEST", force=True)

    assert seen["force"] is True


# ─────────────────────────────────────────────────────────────────────────────
# QR senders must never break the save flow
# ─────────────────────────────────────────────────────────────────────────────


async def test_send_equipment_qr_sends_the_printable_label(ctx):
    """The save flow must deliver the printable label, not a bare QR."""
    ok = await persistence._send_equipment_qr(ctx, 1, KV)

    assert ok is True
    assert len(ctx.bot.documents) == 1
    assert "B22402081" in ctx.bot.documents[0]["caption"]
    assert ctx.bot.documents[0]["name"].endswith(".png")


async def test_send_equipment_qr_falls_back_to_photo_when_label_disabled(
    ctx, monkeypatch
):
    """LABEL_ENABLED=false keeps the old QR-only behaviour."""
    monkeypatch.setenv("LABEL_ENABLED", "false")

    ok = await persistence._send_equipment_qr(ctx, 1, KV)

    assert ok is True
    assert len(ctx.bot.documents) == 0
    assert len(ctx.bot.photos) == 1


async def test_send_equipment_qr_survives_send_photo_failure(ctx, monkeypatch):
    monkeypatch.setenv("LABEL_ENABLED", "false")

    async def _boom(**kwargs):
        raise RuntimeError("telegram down")

    ctx.bot.send_photo = _boom

    assert await persistence._send_equipment_qr(ctx, 1, KV) is False


async def test_send_equipment_qr_disabled_returns_false(ctx, monkeypatch):
    monkeypatch.setenv("QR_ENABLED", "false")

    assert await persistence._send_equipment_qr(ctx, 1, KV) is False
    assert ctx.bot.photos == []


async def test_send_batch_qr_empty_returns_false(ctx):
    assert await persistence._send_batch_qr(ctx, 1, []) is False
    assert ctx.bot.photos == []


async def test_send_batch_qr_sends_one_photo(ctx):
    ok = await persistence._send_batch_qr(ctx, 1, [KV, {"Mã MMTB": "B2"}])

    assert ok is True
    assert len(ctx.bot.photos) == 1
