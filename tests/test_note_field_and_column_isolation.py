"""Regression tests for the three bugs reported after the NOTE/label release.

1. ``_MessageShim.from_user`` — a note typed as plain text used to crash the
   save with ``AttributeError: '_MessageShim' object has no attribute
   'from_user'`` *after* the row had already been written, so the operator saw an
   error and no label/QR was sent.
2. Editing one column rewritten another — fixing ``Vị trí`` also rewrote
   ``TÊN MMTB`` because the whole A..F block was always sent.
3. NOTE must be a normal choice in the field menu, not a mandatory confirmation
   step on save.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from telegram.ext import ConversationHandler  # noqa: E402
from bot import bootstrap, constants, runtime as bot_runtime, states as bot_states  # noqa: E402
from bot.handlers import edit_flow, field_picker_flow, find_flow, manual_flow, note_flow, qr_flow, save_core  # noqa: E402
from bot.services import settings_service  # noqa: E402
from bot.ui import keyboards  # noqa: E402
from bot.utils import formatting, kv, shims  # noqa: E402
from bot.services import persistence, settings_service  # noqa: E402
from app import helpers  # noqa: E402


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


class _User:
    id = 987654


class _Update:
    """A plain *text* update: it has ``effective_user``, never ``from_user``."""

    def __init__(self, text="", message=None):
        self.message = message or _Message(text)
        self.effective_user = _User()
        self.callback_query = None


class _Context:
    def __init__(self, user_data=None):
        self.user_data = dict(user_data or {})
        self.messages = []
        self.bot = type("B", (), {"send_message": self._send})()

    async def _send(self, chat_id=None, text="", **kwargs):
        self.messages.append((text, kwargs))
        return None


# ─────────────────────────────────────────────────────────────────────────────
# 1. `_MessageShim` must expose `from_user` (the Render traceback)
# ─────────────────────────────────────────────────────────────────────────────
def test_message_shim_exposes_from_user_id():
    """The shim is what `_save_ocr_data` receives after a typed note."""
    shim = shims._MessageShim(_Message(), from_user=_User())

    # Exact line that used to raise:
    #   File "initbot.py", line 1543, in _save_ocr_data
    #     user_id = query.from_user.id
    assert shim.from_user.id == 987654


def test_message_shim_falls_back_to_message_from_user():
    message = _Message()
    message.from_user = _User()

    assert shims._MessageShim(message).from_user.id == 987654


def test_message_shim_never_lacks_from_user():
    """A message with no user must still not raise on `.from_user.id`."""
    shim = shims._MessageShim(_Message())

    assert shim.from_user.id == 0


@pytest.mark.asyncio
async def test_save_after_typed_note_reads_from_user(monkeypatch):
    """End-to-end: a typed note resumes the save without AttributeError."""
    saved = {}
    locations = []

    async def _persist(context, chat_id, results, source, force=False):
        saved["source"] = source
        return [results[0].key_value["Mã MMTB"]]

    monkeypatch.setattr(persistence, "_persist_and_report", _persist)
    monkeypatch.setattr(
        settings_service, "get_user_location", lambda uid: locations.append(uid) or ""
    )

    async def _no_duplicate(code):
        return False

    monkeypatch.setattr(
        bot_runtime.duplicate_service, "check_duplication_code", _no_duplicate
    )

    async def _noop_embed(context, chat_id, kv, bot_username=""):
        return None

    monkeypatch.setattr(persistence, "_send_equipment_qr", _noop_embed)

    ctx = _Context(
        {
            "kv": {"machine_name": "MÁY HÀN", "Mã MMTB": "B22400029"},
            "markdown_text": "",
            "note_source": "TELEGRAM_CORRECTED_CONFIRM",
        }
    )
    update = _Update()

    # No exception must escape: the row is already written at this point.
    await note_flow._resume_save_after_note(ctx, update, message=update.message)

    assert saved["source"] == "TELEGRAM_CORRECTED_CONFIRM"
    # The operator's real id was used for the location lookup, not a stub.
    assert 987654 in locations


# ─────────────────────────────────────────────────────────────────────────────
# 2. Only the edited column is written
# ─────────────────────────────────────────────────────────────────────────────
def test_editing_position_does_not_touch_the_machine_name():
    """Column A must stay byte-identical when only Vị trí is edited."""
    kv = {
        "machine_name": "MÁY HÀN CỔNG TTC-500T",
        "Mã MMTB": "B22401843",
        "Model": "TTC-500T",
        "Xưởng": "AH2",
        "Vị trí": "B6-7",
        "status": "Đang hoạt động",
    }

    payload = helpers.extract_row_data_for_update(kv)

    assert payload[0] == "MÁY HÀN CỔNG TTC-500T"
    assert payload[4] == "B6-7"


def test_changed_keys_map_to_the_right_columns():
    """`Vị trí` -> column E only; `machine_name` -> column A only."""
    assert helpers._normalise_changed_keys(["Vị trí"]) == {4}
    assert helpers._normalise_changed_keys(["machine_name"]) == {0}
    assert helpers._normalise_changed_keys(["Mã MMTB", "status"]) == {1, 5}


def test_changed_keys_accept_alias_spellings():
    """`vi tri` and `TÊN MMTB` must resolve like their canonical keys."""
    assert helpers._normalise_changed_keys(["vi tri"]) == {4}
    assert helpers._normalise_changed_keys(["TÊN MMTB"]) == {0}
    assert helpers._normalise_changed_keys(["tên thiết bị"]) == {0}


def test_write_only_changed_columns_skips_untouched_cells():
    """A Vị trí edit writes E6 and nothing else."""
    calls = []

    class _Worksheet:
        def batch_update(self, cells):
            calls.extend(cells)

        def update(self, *a, **k):  # pragma: no cover - must not be called
            raise AssertionError("full-row update must not be used")

    payload = ["NAME", "B1", "TTC-500T", "AH2", "B9-9", "Đang hoạt động"]

    ok = helpers._write_only_changed_columns(
        _Worksheet(), 6, payload, ["Vị trí"], "TEST"
    )

    assert ok is True
    assert calls == [{"range": "E6", "values": [["B9-9"]]}]


def test_write_only_changed_columns_writes_nothing_when_nothing_changed():
    """No edit means no write at all — the sheet keeps whatever it had."""
    calls = []

    class _Worksheet:
        def batch_update(self, cells):
            calls.extend(cells)

    payload = ["NAME", "B1", "TTC-500T", "AH2", "B6-7", "Đang hoạt động"]

    ok = helpers._write_only_changed_columns(_Worksheet(), 6, payload, [], "TEST")

    assert ok is True
    assert calls == []


@pytest.mark.asyncio
async def test_find_save_passes_only_the_edited_keys(monkeypatch):
    """`handle_find_save_confirmation` must forward the edited set."""
    captured = {}

    async def _lookup(code):
        return {"row_index": 12, "kv": {"Mã MMTB": code}}

    async def _update(row_index, row_data, source="FIND_UPDATE", changed_keys=None, note_value=None):
        captured["row_index"] = row_index
        captured["changed_keys"] = changed_keys
        captured["note_value"] = note_value
        return True

    monkeypatch.setattr(
        bot_runtime.sheet_service, "lookup_row_by_mmtb_raise_errors", _lookup
    )
    monkeypatch.setattr(bot_runtime.sheet_service, "update_row_in_sheet", _update)
    monkeypatch.setattr(settings_service, "get_user_location", lambda uid: "")

    async def _noop(context, chat_id, kv, bot_username=""):
        return None

    monkeypatch.setattr(persistence, "_send_equipment_qr", _noop)

    class _Q:
        data = constants.CB_FIND_SAVE
        from_user = _User()
        message = _Message()

        async def answer(self):
            pass

        async def edit_message_text(self, text=None, **kwargs):
            pass

    class _U:
        callback_query = _Q()

    ctx = _Context(
        {
            "kv": {
                "machine_name": "MÁY HÀN",
                "Mã MMTB": "B22401843",
                "Vị trí": "B9-9",
            },
            "is_find_edit": True,
            "find_mmtb_code": "B22401843",
            "edited_keys": {"Vị trí"},
        }
    )

    await find_flow.handle_find_save_confirmation(_U(), ctx)

    assert captured["row_index"] == 12
    assert captured["changed_keys"] == ["Vị trí"]


# ─────────────────────────────────────────────────────────────────────────────
# 3. NOTE lives in the field menu, not in the save flow
# ─────────────────────────────────────────────────────────────────────────────
def test_picker_offers_note_as_one_more_field():
    kv = {"machine_name": "MÁY HÀN", "note": "thay dầu"}

    rows = keyboards._picker_markup(kv).inline_keyboard
    texts = [btn.text for row in rows for btn in row]

    assert any("Ghi chú" in t and "thay dầu" in t for t in texts)
    # Still one button for "done" — the menu is otherwise unchanged.
    assert any("Xong" in t for t in texts)


def test_note_slot_is_not_in_the_sequential_fields():
    """The OCR review must not stop to ask for a note."""
    keys = [key for _label, key in constants.FIELDS]

    assert constants.NOTE_KEY not in keys
    # ...but it *is* addressable from the menu.
    assert keyboards._picker_slot_key(len(constants.FIELDS)) == constants.NOTE_KEY


# ─────────────────────────────────────────────────────────────────────────────
# 5. NOTE edits reach column G (it lives outside A..F)
# ─────────────────────────────────────────────────────────────────────────────
def test_note_edit_writes_column_g():
    """A note-only edit must write G, and nothing else."""
    calls = []

    class _Worksheet:
        def batch_update(self, cells):
            calls.extend(cells)

    payload = ["NAME", "B1", "TTC-500T", "AH2", "B6-7", "Đang hoạt động"]

    ok = helpers._write_only_changed_columns(
        _Worksheet(), 12, payload, ["note"], "TEST", note_value="đã sửa"
    )

    assert ok is True
    assert calls == [{"range": "G12", "values": [["đã sửa"]]}]


def test_note_and_field_edits_write_both_columns():
    calls = []

    class _Worksheet:
        def batch_update(self, cells):
            calls.extend(cells)

    payload = ["NAME", "B1", "TTC-500T", "AH2", "B9-9", "Đang hoạt động"]

    helpers._write_only_changed_columns(
        _Worksheet(), 12, payload, ["note", "Vị trí"], "TEST", note_value="x"
    )

    assert {"range": "E12", "values": [["B9-9"]]} in calls
    assert {"range": "G12", "values": [["x"]]} in calls
    assert len(calls) == 2


def test_editing_another_field_never_overwrites_the_existing_note():
    """Editing Vị trí must leave column G alone, even though note_value is set."""
    calls = []

    class _Worksheet:
        def batch_update(self, cells):
            calls.extend(cells)

    payload = ["NAME", "B1", "TTC-500T", "AH2", "B9-9", "Đang hoạt động"]

    helpers._write_only_changed_columns(
        _Worksheet(), 12, payload, ["Vị trí"], "TEST", note_value="KHÔNG ĐƯỢC GHI"
    )

    assert calls == [{"range": "E12", "values": [["B9-9"]]}]


def test_wants_note_update_recognises_the_note_spellings():
    assert helpers._wants_note_update(["note"]) is True
    assert helpers._wants_note_update(["NOTE"]) is True
    assert helpers._wants_note_update(["Vị trí"]) is False
    assert helpers._wants_note_update([]) is False


@pytest.mark.asyncio
async def test_typed_note_in_the_menu_returns_to_the_menu():
    """Typing a note from /f must NOT save the row — it goes back to the menu."""
    ctx = _Context(
        {
            "kv": {"machine_name": "MÁY HÀN", "Mã MMTB": "B22401844"},
            "picker_index": 6,
        }
    )

    state = await note_flow.handle_note_input(_Update("đã sửa đầu máy"), ctx)

    assert state == bot_states.EDIT_PICK, "a menu note edit must return to the menu"
    assert ctx.user_data["kv"]["note"] == "đã sửa đầu máy"
    assert ctx.user_data[constants.EDITED_KEYS] == {"note"}
    # The machine name was not touched.
    assert ctx.user_data["kv"]["machine_name"] == "MÁY HÀN"


# ─────────────────────────────────────────────────────────────────────────────
# 6. The printed card always carries an inspection date
# ─────────────────────────────────────────────────────────────────────────────
def test_label_prints_todays_date_when_the_record_has_none():
    """A /f row has no NGÀY KIỂM TRA key, but the card must still show a date."""
    from datetime import datetime

    from bot.services import label_service

    kv = {
        "machine_name": "MÁY HÀN CO2",
        "Mã MMTB": "B22401844",
        "Model": "TTC-500T",
        "Xưởng": "AH2",
        "Vị trí": "B6-7",
        "status": "Đang hoạt động",
    }

    values = dict(label_service._label_values(kv))

    assert values["KIỂM TRA"] != ""
    assert values["KIỂM TRA"] == datetime.now().strftime("%d/%m/%Y")


def test_label_keeps_an_explicit_inspection_date():
    from bot.services import label_service

    kv = {
        "machine_name": "MÁY HÀN",
        "Mã MMTB": "B22401844",
        "NGÀY KIỂM TRA": "15/03/2025",
    }

    values = dict(label_service._label_values(kv))

    assert values["KIỂM TRA"] == "15/03/2025"


def test_label_logo_is_drawn_at_double_the_old_size():
    """The operator asked for the logo at 2x the previous height ratio."""
    from bot.services import label_service

    assert label_service.LOGO_HEIGHT_RATIO == pytest.approx(0.32)


# ─────────────────────────────────────────────────────────────────────────────
# 7. The menu's NOTE buttons must be handled while the picker is open
# ─────────────────────────────────────────────────────────────────────────────
def test_edit_pick_state_handles_note_callbacks():
    """``note:*`` taps arrive in EDIT_PICK; without a handler they vanish silently.

    This is the bug that made \"Nhập / sửa ghi chú\" look dead: Telegram answered
    200 OK, the bot logged nothing, and no prompt appeared.
    """
    from telegram import Update
    from telegram.ext import CallbackQueryHandler

    states = bootstrap.conv_handler.states
    handlers = states.get(bot_states.EDIT_PICK) or []

    note_handlers = [
        h for h in handlers
        if isinstance(h, CallbackQueryHandler) and h.pattern.match("note:write")
    ]

    assert note_handlers, "EDIT_PICK has no handler for note:write"


@pytest.mark.parametrize(
    "callback,expected",
    [
        ("note:nc", "Không mã"),
        ("note:hold", "Dừng chờ kế hoạch"),
        ("note:recheck", "Kiểm tra lại"),
    ],
)
def test_one_tap_note_presets_write_the_expected_phrase(callback, expected):
    assert constants.NOTE_PRESETS[callback] == expected


# ─────────────────────────────────────────────────────────────────────────────
# 8. A machine with no plate gets a generated, unique code
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("blank", [None, "", "  ", "-", "—", "N/A"])
def test_blank_mmtb_is_recognised(blank):
    from app.utils.validators import is_blank_mmtb

    assert is_blank_mmtb(blank) is True


def test_no_synthetic_code_generator_remains():
    """A machine with no plate must not be given an invented asset number."""
    import app.utils.validators as validators

    assert not hasattr(validators, "generate_mmtb_code")


# ─────────────────────────────────────────────────────────────────────────────
# 4. A successful save must still reach the label/QR + sheet embed
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_successful_save_sends_the_label_and_embeds_it(monkeypatch):
    """The image step is what the AttributeError used to prevent entirely.

    Before the fix the traceback happened at the location lookup, *after* the
    row was written, so `_send_equipment_qr` never ran and no `[EMBED]` line
    ever appeared in the log — which is exactly what the operator reported as
    "the QR still isn't on the sheet".
    """
    calls = {"label": 0}

    async def _persist(context, chat_id, results, source, force=False):
        return [results[0].key_value["Mã MMTB"]]

    async def _no_duplicate(code):
        return False

    async def _label(context, chat_id, kv, bot_username="", row_number=None):
        calls["label"] += 1
        calls["row_number"] = row_number
        return True

    monkeypatch.setattr(persistence, "_persist_and_report", _persist)
    monkeypatch.setattr(
        bot_runtime.duplicate_service, "check_duplication_code", _no_duplicate
    )
    monkeypatch.setattr(persistence, "_send_equipment_qr", _label)
    monkeypatch.setattr(settings_service, "get_user_location", lambda uid: "")

    ctx = _Context(
        {
            "kv": {"machine_name": "MÁY HÀN", "Mã MMTB": "B22400029"},
            "markdown_text": "",
            "note_source": "TELEGRAM_CORRECTED_CONFIRM",
        }
    )
    update = _Update()

    await note_flow._resume_save_after_note(ctx, update, message=update.message)

    assert calls["label"] == 1, "the label/QR step must run after a successful save"




