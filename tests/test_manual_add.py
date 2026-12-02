"""Tests for the manual "add one machine" flow (``/n``).

The flow exists so an operator can add a machine that has no OCR label to scan.
Three things used to go wrong and are pinned here:

1. ``/n`` promised the placeholder ``CHƯA CÓ MÃ`` for a blank code, but that
   string no longer exists — the real behaviour is a generated ``NG...`` code.
2. The save step skipped :func:`initbot._do_mmtb_validation_check` entirely, so
   a machine saved with an empty ``Mã MMTB`` reached the sheet with a blank
   column B — a row that ``/sua`` could never find again.
3. The generated-code registry lived in ``context.user_data``, which every save
   clears. Two machines added in the same second therefore got the same code.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import initbot  # noqa: E402
from app.helpers import extract_row_data  # noqa: E402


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

    async def edit_text(self, text, **kwargs):
        self.sent.append(text)
        return self


class _Query:
    def __init__(self, data):
        self.data = data
        self.message = _Message()
        self.from_user = type("U", (), {"id": 1})()
        self.edits = []

    async def answer(self, *a, **k):
        return None

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        return self.message


class _Update:
    def __init__(self, text=""):
        self.message = _Message(text)
        self.effective_user = type("U", (), {"id": 1})()


class _CallbackUpdate:
    def __init__(self, data):
        self.callback_query = _Query(data)
        self.effective_user = type("U", (), {"id": 1})()


class _Bot:
    async def send_message(self, **kwargs):
        return _Message(kwargs.get("text", ""))

    async def send_photo(self, **kwargs):
        return _Message()


class _Context:
    def __init__(self, args=None):
        self.args = args or []
        self.user_data = {}
        self.bot_data = {}
        self.bot = _Bot()


@pytest.fixture
def captured(monkeypatch):
    """Capture what would be written to Google Sheets, without network access."""
    box = {}

    async def fake_append(results, source="UNKNOWN", force=False):
        box["results"] = results
        box["source"] = source
        return ["OK"]

    async def no_qr(*a, **k):
        return None

    monkeypatch.setattr(initbot.sheet_service, "append_results", fake_append)
    monkeypatch.setattr(initbot, "_send_equipment_qr", no_qr)
    # Generated codes are process-wide; start every test from a clean slate.
    monkeypatch.setattr(initbot, "_ISSUED_MMTB_CODES", {})
    return box


# ─────────────────────────────────────────────────────────────────────────────
# Starting the flow
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_slash_n_starts_a_manual_record(captured):
    context = _Context()
    await initbot.new_manual_cmd(_Update("/n"), context)

    assert context.user_data["is_manual_add"] is True
    assert context.user_data["field_index"] == 0
    assert context.user_data["kv"] is not None


@pytest.mark.asyncio
async def test_prompt_no_longer_promises_a_removed_placeholder(captured):
    """The intro text used to advertise `CHƯA CÓ MÃ`, which no longer exists."""
    update = _Update("/n")
    await initbot.new_manual_cmd(update, _Context())

    intro = update.message.sent[0]
    assert "CHƯA CÓ MÃ" not in intro.upper()
    assert "NG" in intro


# ─────────────────────────────────────────────────────────────────────────────
# Filling the fields
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_fields_are_collected_in_order(captured):
    context = _Context()
    await initbot.new_manual_cmd(_Update("/n"), context)

    state = None
    context.user_data["field_index"] = 0
    for value in ["MÁY NÉN KHÍ", "B22409999", "GA-75", "AH2", "C1-2", "Đang hoạt động"]:
        state = await initbot.handle_field_input(_Update(value), context)

    assert state == initbot.CONFIRM_SAVE
    assert context.user_data["kv"]["machine_name"] == "MÁY NÉN KHÍ"
    assert context.user_data["kv"]["Mã MMTB"] == "B22409999"


@pytest.mark.asyncio
async def test_blank_code_is_generated_not_left_empty(captured):
    """Slot 1 is Mã MMTB; sending "-" must mint a code rather than store ""."""
    context = _Context()
    await initbot.new_manual_cmd(_Update("/n"), context)

    context.user_data["field_index"] = 1
    state = await initbot.handle_field_input(_Update("-"), context)

    code = context.user_data["kv"].get("Mã MMTB", "")
    assert code.startswith("NG"), code
    assert state == initbot.EDIT_FIELD


@pytest.mark.asyncio
async def test_invalid_code_is_still_rejected(captured):
    context = _Context()
    await initbot.new_manual_cmd(_Update("/n"), context)

    context.user_data["field_index"] = 1
    state = await initbot.handle_field_input(_Update("XXX"), context)

    assert state == initbot.EDIT_FIELD


# ─────────────────────────────────────────────────────────────────────────────
# Saving
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_save_writes_all_columns(captured):
    context = _Context()
    await initbot.new_manual_cmd(_Update("/n"), context)
    context.user_data["kv"] = {
        "machine_name": "MÁY NÉN KHÍ",
        "Mã MMTB": "B22409999",
        "model": "GA-75",
        "Xưởng": "AH2",
        "Vị trí": "C1-2",
        "status": "Đang hoạt động",
    }

    await initbot.handle_manual_save_confirmation(
        _CallbackUpdate(initbot.CB_MANUAL_SAVE), context)

    assert captured["source"] == "TELEGRAM_MANUAL"
    row = extract_row_data(captured["results"][0].key_value)
    assert row[0] == "MÁY NÉN KHÍ"
    assert row[1] == "B22409999"
    assert row[3] == "AH2"
    assert row[8], "inspection date must be stamped"


@pytest.mark.asyncio
async def test_save_mints_a_code_for_a_blank_machine(captured):
    """Regression: a blank code used to reach the sheet as an empty column B."""
    context = _Context()
    await initbot.new_manual_cmd(_Update("/n"), context)
    context.user_data["kv"] = {"machine_name": "MÁY KHÔNG TEM"}

    await initbot.handle_manual_save_confirmation(
        _CallbackUpdate(initbot.CB_MANUAL_SAVE), context)

    row = extract_row_data(captured["results"][0].key_value)
    assert row[1].startswith("NG"), row


# ─────────────────────────────────────────────────────────────────────────────
# Generated codes must be unique even within the same second
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_same_second_codes_do_not_collide(captured, monkeypatch):
    monkeypatch.setattr(initbot, "generate_mmtb_code", lambda now=None: "NG021226013657")

    context = _Context()
    context.user_data["_mmtb_user_id"] = 1

    first = initbot._unique_mmtb_code(context)
    second = initbot._unique_mmtb_code(context)

    assert first == "NG021226013657"
    assert second == "NG021226013657-2"


@pytest.mark.asyncio
async def test_bot_menu_advertises_manual_add(captured):
    """`/n` only helps if the operator can see it in Telegram's "/" menu."""
    registered = {}

    class _Bot:
        async def set_my_commands(self, commands):
            registered["commands"] = commands

    class _App:
        bot = _Bot()

    await initbot._register_bot_commands(_App())

    names = [c.command for c in registered["commands"]]
    assert "n" in names
    # Every advertised command must have a handler, or tapping it does nothing.
    names_in_menu = set(initbot.BOT_COMMANDS[i][0] for i in range(len(initbot.BOT_COMMANDS)))
    assert names_in_menu <= {
        "n", "sua", "list", "x", "qr", "qrrefresh", "hdsd", "cancel", "help"
    }
    descriptions = {c.command: c.description for c in registered["commands"]}
    assert "thủ công" in descriptions["n"].lower()


@pytest.mark.asyncio
async def test_bot_menu_failure_does_not_break_startup(captured):
    """Registering the menu is cosmetic; a network error must not kill polling."""

    class _Bot:
        async def set_my_commands(self, commands):
            raise RuntimeError("telegram unreachable")

    class _App:
        bot = _Bot()

    await initbot._register_bot_commands(_App())      # must not raise


@pytest.mark.asyncio
async def test_registry_survives_user_data_clear(captured, monkeypatch):
    """Regression: the registry lived in user_data, so a save wiped it."""
    monkeypatch.setattr(initbot, "generate_mmtb_code", lambda now=None: "NG021226013657")

    context = _Context()
    context.user_data["_mmtb_user_id"] = 1

    first = initbot._unique_mmtb_code(context)
    context.user_data.clear()          # what every save does
    context.user_data["_mmtb_user_id"] = 1
    second = initbot._unique_mmtb_code(context)

    assert first != second, f"{first} was reused after user_data.clear()"



