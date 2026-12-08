"""Picking a machine template must prefill Model — and nothing else.

Two machines of the same model are entered back to back, and the second one
usually has no plate left. Picking a template fills the name (always) and the
model (when the field is still empty), so the operator types less.

What these tests protect:

* **Model is prefilled, Xưởng / Mã MMTB / Vị trí are not.** Those three differ
  per physical machine, so a template value would be wrong more often than
  right.
* **A value the operator already typed is never overwritten.** The template is
  a starting point, not an authority.
* **The prefilled column is marked edited.** Without that the sheet update
  skips it and the model silently never reaches the sheet.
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
from bot.services import top_names_service  # noqa: E402


class _Message:
    chat_id = 42
    message_id = 7


class _Query:
    def __init__(self, data):
        self.data = data
        self.message = _Message()
        self.edits = []

    async def answer(self, *a, **k):
        return None

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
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


def _pick(context, index):
    """Tap the suggestion button at ``index`` and return the query."""
    query = _Query(f"name:{index}")
    asyncio.run(edit_flow.handle_name_suggestion_callback(_Update(query), context))
    return query


def _context_with(templates, kv=None):
    """A context whose suggestion list is already resolved."""
    return _Context(
        {
            "kv": kv if kv is not None else {},
            "name_suggestions": templates,
            # Keep the flow on the sequential path so it does not try to render
            # the field menu (which needs a real bot).
            "field_index": 0,
        }
    )


# ── What gets filled ────────────────────────────────────────────────────────
def test_picking_a_template_fills_the_name():
    context = _context_with([{"name": "Máy hàn HKMG500", "model": "HKMG500", "workshop": "AH2"}])

    _pick(context, 0)

    assert context.user_data["kv"]["machine_name"] == "Máy hàn HKMG500"


def test_picking_a_template_fills_the_model():
    context = _context_with([{"name": "Máy hàn HKMG500", "model": "HKMG500", "workshop": "AH2"}])

    _pick(context, 0)

    assert context.user_data["kv"]["Model"] == "HKMG500"


def test_the_workshop_is_not_filled():
    """Xưởng differs per machine, so a template value would usually be wrong."""
    context = _context_with([{"name": "Máy A", "model": "M1", "workshop": "AH2"}])

    _pick(context, 0)

    assert "Xưởng" not in context.user_data["kv"]


def test_the_code_and_position_are_not_filled():
    """Mã MMTB and Vị trí are unique to each physical machine."""
    context = _context_with([{"name": "Máy A", "model": "M1", "workshop": "AH2"}])

    _pick(context, 0)

    assert "Mã MMTB" not in context.user_data["kv"]
    assert "Vị trí" not in context.user_data["kv"]


def test_a_template_without_a_model_fills_only_the_name():
    context = _context_with([{"name": "Máy A", "model": "", "workshop": "AH2"}])

    _pick(context, 0)

    assert context.user_data["kv"]["machine_name"] == "Máy A"
    assert "Model" not in context.user_data["kv"]


# ── Never overwrite what the operator typed ─────────────────────────────────
def test_a_model_the_operator_typed_is_kept():
    """The template is a starting point, not an authority."""
    context = _context_with(
        [{"name": "Máy A", "model": "FROM_TEMPLATE", "workshop": ""}],
        kv={"Model": "TYPED_BY_HAND"},
    )

    _pick(context, 0)

    assert context.user_data["kv"]["Model"] == "TYPED_BY_HAND"


def test_a_blank_model_is_treated_as_empty():
    """A whitespace-only cell is empty, not a value worth keeping."""
    context = _context_with(
        [{"name": "Máy A", "model": "HKMG500", "workshop": ""}],
        kv={"Model": "   "},
    )

    _pick(context, 0)

    assert context.user_data["kv"]["Model"] == "HKMG500"


# ── The prefilled column must actually be written ───────────────────────────
def test_the_name_is_marked_edited():
    context = _context_with([{"name": "Máy A", "model": "M1", "workshop": ""}])

    _pick(context, 0)

    assert "machine_name" in context.user_data[constants.EDITED_KEYS]


def test_the_prefilled_model_is_marked_edited():
    """Without this the sheet update skips the column and the model is lost."""
    context = _context_with([{"name": "Máy A", "model": "M1", "workshop": ""}])

    _pick(context, 0)

    assert "Model" in context.user_data[constants.EDITED_KEYS]


def test_an_untouched_model_is_not_marked_edited():
    """A template with no model must not add a column to the write set."""
    context = _context_with([{"name": "Máy A", "model": "", "workshop": ""}])

    _pick(context, 0)

    assert "Model" not in context.user_data.get(constants.EDITED_KEYS, set())


def test_the_workshop_is_never_marked_edited():
    context = _context_with([{"name": "Máy A", "model": "M1", "workshop": "AH2"}])

    _pick(context, 0)

    assert "Xưởng" not in context.user_data.get(constants.EDITED_KEYS, set())


# ── The confirmation message tells the operator what happened ───────────────
def test_the_message_mentions_the_prefilled_model():
    context = _context_with([{"name": "Máy A", "model": "HKMG500", "workshop": ""}])

    query = _pick(context, 0)

    assert "HKMG500" in query.edits[-1]


def test_the_message_does_not_claim_a_model_was_filled_when_it_was_not():
    context = _context_with([{"name": "Máy A", "model": "", "workshop": ""}])

    query = _pick(context, 0)

    assert "Điền sẵn" not in query.edits[-1]


# ── Stale buttons ───────────────────────────────────────────────────────────
def test_a_stale_index_does_not_crash():
    context = _context_with([{"name": "Máy A", "model": "M1", "workshop": ""}])

    query = _pick(context, 99)

    assert "cũ" in query.edits[-1]
    assert "machine_name" not in context.user_data["kv"]
