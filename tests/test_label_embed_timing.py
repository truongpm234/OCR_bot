"""The label image must reach the sheet on the save that produced it.

The reported bug: after saving a machine the sheet showed the plain Telegram
link, and the image only appeared when the *next* machine was saved. Two
independent causes, both pinned here:

1. **Order.** ``_send_equipment_qr`` embedded the image *after* uploading the
   document to Telegram. That upload takes seconds, and the operator often saves
   the next machine while it runs, so the embed landed on whatever row was
   written next.
2. **A stale row number.** ``_last_saved_row`` reads a module-level side channel
   that the next append overwrites. Reading it after a slow await returns the
   *later* save's row.

The fix is to capture the row immediately after the append and to embed before
the upload. These tests assert both, because either one alone still produces
the symptom.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import constants as bot_constants  # noqa: E402
from bot import runtime as bot_runtime  # noqa: E402
from bot.services import persistence  # noqa: E402
from bot.services import sheet_image_service  # noqa: E402


class _Bot:
    """Records the order of Telegram calls so the embed can be placed."""

    def __init__(self, events):
        self.events = events

    async def send_document(self, **kwargs):
        self.events.append("send_document")

    async def send_photo(self, **kwargs):
        self.events.append("send_photo")

    async def send_message(self, **kwargs):
        self.events.append("send_message")


class _Context:
    def __init__(self, events):
        self.bot = _Bot(events)
        self.user_data = {}


def _stub_label(monkeypatch, events):
    """Make the label render and record when the embed runs."""

    class _Buffer:
        name = "the.png"

        def getvalue(self):
            return b"\x89PNG"

    monkeypatch.setattr(
        persistence.label_service,
        "format_equipment_label",
        lambda kv, username: (_Buffer(), "caption"),
    )

    async def _embed(kv, png, row_number=None):
        events.append(("embed", row_number))

    monkeypatch.setattr(persistence, "_embed_label_in_sheet", _embed)


def test_the_image_is_embedded_before_the_telegram_upload(monkeypatch):
    """Embedding after the upload is what let the next save steal the row."""
    events = []
    _stub_label(monkeypatch, events)
    context = _Context(events)

    asyncio.run(
        persistence._send_equipment_qr(context, 42, {"Mã MMTB": "B1"}, "bot", row_number=7)
    )

    assert events[0] == ("embed", 7), f"embed must come first, got {events}"
    assert events[1] == "send_document"


def test_the_embed_uses_the_row_it_was_given(monkeypatch):
    """The row captured at save time must be the one written, not a lookup."""
    events = []
    _stub_label(monkeypatch, events)
    context = _Context(events)

    asyncio.run(
        persistence._send_equipment_qr(context, 42, {"Mã MMTB": "B1"}, "bot", row_number=99)
    )

    assert ("embed", 99) in events


def test_persist_and_report_captures_the_row_before_returning(monkeypatch):
    """The side channel is overwritten by the next append, so read it early."""
    context = _Context([])

    async def _append(results, source, force=False):
        return ["B1"]

    monkeypatch.setattr(bot_runtime.sheet_service, "append_results", _append)
    monkeypatch.setattr(persistence, "_last_saved_row", lambda inserted, kv: 12)

    asyncio.run(persistence._persist_and_report(context, 42, [object()], "TEST"))

    assert context.user_data["saved_rows"] == 12


def test_persist_and_report_stores_none_when_the_row_is_unknown(monkeypatch):
    """An unknown row must stay unknown; guessing writes into the wrong machine."""
    context = _Context([])

    async def _append(results, source, force=False):
        return ["B1"]

    monkeypatch.setattr(bot_runtime.sheet_service, "append_results", _append)
    monkeypatch.setattr(persistence, "_last_saved_row", lambda inserted, kv: None)

    asyncio.run(persistence._persist_and_report(context, 42, [object()], "TEST"))

    assert context.user_data["saved_rows"] is None


def test_an_untagged_machine_is_never_looked_up_by_code(monkeypatch):
    """Every untagged machine shares CHƯA CÓ MÃ, so a lookup hits the first one.

    Without a row number there is nothing safe to do, so the embed must skip
    rather than overwrite another machine's image.
    """
    called = {"lookup": 0}

    async def _lookup(code):
        called["lookup"] += 1
        return {"row_index": 3}

    monkeypatch.setattr(bot_runtime.sheet_service, "lookup_row_by_mmtb", _lookup)
    monkeypatch.setattr(sheet_image_service, "EMBED_ENABLED", True)

    asyncio.run(
        persistence._embed_label_in_sheet(
            {"Mã MMTB": bot_constants.NO_CODE_PLACEHOLDER}, b"\x89PNG", None
        )
    )

    assert called["lookup"] == 0, "a shared code must not be resolved by lookup"


def test_a_real_code_still_falls_back_to_a_lookup(monkeypatch):
    """A unique B######## code is safe to resolve when the row is unknown."""
    called = {"lookup": 0, "embed": 0}

    async def _lookup(code):
        called["lookup"] += 1
        return {"row_index": 3}

    def _embed(png, row, code):
        called["embed"] += 1
        return "ok"

    monkeypatch.setattr(bot_runtime.sheet_service, "lookup_row_by_mmtb", _lookup)
    monkeypatch.setattr(sheet_image_service, "EMBED_ENABLED", True)
    monkeypatch.setattr(sheet_image_service, "embed_label_image", _embed)

    asyncio.run(
        persistence._embed_label_in_sheet({"Mã MMTB": "B22402382"}, b"\x89PNG", None)
    )

    assert called["lookup"] == 1
    assert called["embed"] == 1
