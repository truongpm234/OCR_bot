"""The "🚫 Không có thông tin" button: blank one field on purpose.

OCR reads what is printed, not what is true — a reflection can look like a
model number and a smudged line like a workshop. Before this button the
operator's only options were to keep the wrong value or retype the whole row
later, so the sheet slowly filled with plausible-looking nonsense.

What these tests protect:

* The field is set to an **empty string** and marked edited, which is what makes
  the sheet update write an empty cell over the old value.
* Mã MMTB is **not** clearable: a blank code breaks the duplicate check and the
  QR lookup, and a machine with no plate already has its own phrase.
* The button is offered on every clearable field prompt, in both the sequential
  loop and the field menu.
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


# ── The button is offered where it makes sense ──────────────────────────────
@pytest.mark.parametrize("key", ["machine_name", "Mã MMTB", "Model", "Xưởng", "Vị trí"])
def test_clearable_fields_offer_the_button(key):
    _context, query = _open_field(key)

    data = [d for _label, d in _buttons(query.markups[-1])]
    assert constants.CB_FIELD_CLEAR in data


def test_status_does_not_offer_the_button():
    """Status has its own "Không xác định" choice, so a second one is noise."""
    _context, query = _open_field("status")

    data = [d for _label, d in _buttons(query.markups[-1])]
    assert constants.CB_FIELD_CLEAR not in data


def test_the_button_label_says_what_it_does():
    _context, query = _open_field("Model")

    labels = [label for label, d in _buttons(query.markups[-1]) if d == constants.CB_FIELD_CLEAR]
    assert labels and "Không có thông tin" in labels[0]


# ── What the button does ────────────────────────────────────────────────────
def test_clearing_blanks_the_field():
    context = _Context({"kv": {"Model": "WRONG_VALUE"}, "picker_index": 2, "field_index": 2})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert context.user_data["kv"]["Model"] == ""


def test_clearing_marks_the_field_edited():
    """Otherwise the sheet update skips the column and the old value survives."""
    context = _Context({"kv": {"Model": "WRONG_VALUE"}, "picker_index": 2, "field_index": 2})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert "Model" in context.user_data[constants.EDITED_KEYS]


def test_clearing_the_name_works():
    context = _Context({"kv": {"machine_name": "WRONG"}, "picker_index": 0, "field_index": 0})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert context.user_data["kv"]["machine_name"] == ""
    assert "machine_name" in context.user_data[constants.EDITED_KEYS]


def test_clearing_the_position_works():
    context = _Context({"kv": {"Vị trí": "B6-7"}, "picker_index": 4, "field_index": 4})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert context.user_data["kv"]["Vị trí"] == ""


def test_the_message_says_the_field_is_blank():
    context = _Context({"kv": {"Model": "WRONG"}, "picker_index": 2, "field_index": 2})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert "trống" in query.edits[-1]


# ── Mã MMTB: cleared to the sheet's own phrase, not to an empty cell ────────
def test_the_code_is_cleared_to_the_no_code_phrase():
    """An empty column B cannot be told apart from a half-finished row."""
    context = _Context({"kv": {"Mã MMTB": "B22402359"}, "picker_index": 1, "field_index": 1})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert context.user_data["kv"]["Mã MMTB"] == constants.NO_CODE_PLACEHOLDER


def test_clearing_the_code_marks_it_edited():
    context = _Context({"kv": {"Mã MMTB": "B22402359"}, "picker_index": 1, "field_index": 1})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert "Mã MMTB" in context.user_data[constants.EDITED_KEYS]


def test_the_code_message_names_the_phrase_that_will_be_saved():
    context = _Context({"kv": {"Mã MMTB": "B22402359"}, "picker_index": 1, "field_index": 1})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert constants.NO_CODE_PLACEHOLDER in query.edits[-1]


def test_the_code_button_is_offered_in_manual_add_and_writes_the_phrase():
    """One button, one meaning: it writes CHƯA CÓ MÃ, so it is labelled for it.

    The separate ⛔ button that used to sit above this one is gone — two
    buttons writing the same phrase is worse than one.
    """
    context = _Context({"kv": {}, "field_index": 1, "is_manual_add": True})
    sent = []

    async def _capture(*a, **k):
        sent.append(k.get("reply_markup"))
        return None

    context.bot = type("B", (), {"send_message": _capture})()

    asyncio.run(field_picker_flow._ask_next_field(context, 42))

    buttons = _buttons(sent[-1])
    data = [d for _label, d in buttons]
    assert constants.CB_FIELD_CLEAR in data
    assert constants.CB_MMTB_BLANK not in data, "the duplicate ⛔ button must be gone"
    label = [lbl for lbl, d in buttons if d == constants.CB_FIELD_CLEAR][0]
    assert constants.NO_CODE_PLACEHOLDER in label, "the label must say what it writes"


def test_the_clear_button_is_offered_for_the_code_outside_manual_add():
    """In the /f edit flow there is no "no plate" button, so this one shows."""
    context = _Context({"kv": {}, "field_index": 1})
    sent = []

    async def _capture(*a, **k):
        sent.append(k.get("reply_markup"))
        return None

    context.bot = type("B", (), {"send_message": _capture})()

    asyncio.run(field_picker_flow._ask_next_field(context, 42))

    data = [d for _label, d in _buttons(sent[-1])]
    assert constants.CB_FIELD_CLEAR in data


def test_the_field_menu_offers_the_code_button_in_manual_add():
    """The menu has no ⛔ button, so it must offer this one or the operator is stuck.

    This is the reported bug: from the field menu in /n there was no way to turn
    a misread code into CHƯA CÓ MÃ without walking to the end of the flow.
    """
    context = _Context({"kv": {"Mã MMTB": "B22402359"}, "is_manual_add": True})
    sent = []

    async def _capture(*a, **k):
        sent.append(k.get("reply_markup"))
        return None

    context.bot = type("B", (), {"send_message": _capture})()

    asyncio.run(field_picker_flow._prompt_field(context, 42, 1))

    buttons = _buttons(sent[-1])
    data = [d for _label, d in buttons]
    assert constants.CB_FIELD_CLEAR in data
    label = [lbl for lbl, d in buttons if d == constants.CB_FIELD_CLEAR][0]
    assert constants.NO_CODE_PLACEHOLDER in label


def test_an_out_of_range_index_does_not_crash():
    context = _Context({"kv": {}, "field_index": 99})
    query = _Query(constants.CB_FIELD_CLEAR)

    asyncio.run(edit_flow.handle_field_clear_callback(_Update(query), context))

    assert "Không xác định" in query.edits[-1]


# ── The sequential prompt offers it too ─────────────────────────────────────
def test_the_sequential_prompt_offers_the_button():
    """`_ask_next_field` is the OCR-review path, not just the menu."""
    context = _Context({"kv": {}, "field_index": 2})
    sent = []

    async def _capture(*a, **k):
        sent.append(k.get("reply_markup"))
        return None

    context.bot = type("B", (), {"send_message": _capture})()

    asyncio.run(field_picker_flow._ask_next_field(context, 42))

    data = [d for _label, d in _buttons(sent[-1])]
    assert constants.CB_FIELD_CLEAR in data
