"""`_load_name_suggestions` must prefer the template tab and fall back safely.

The template tab is an optimisation: it makes the suggestion list free to show.
The fallback is what keeps the feature from being a regression — a sheet with no
template tab must behave exactly as it did before, and a read failure must never
stop the operator from typing a name by hand.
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


class _Context:
    def __init__(self, user_data=None):
        self.user_data = user_data if user_data is not None else {}


def _load(context):
    return asyncio.run(field_picker_flow._load_name_suggestions(context))


@pytest.fixture(autouse=True)
def _clear_template_cache():
    top_names_service.clear_cache()
    yield
    top_names_service.clear_cache()


def test_templates_win_over_the_equipment_sheet(monkeypatch):
    """The whole point: no full sheet read when the tab has templates."""
    monkeypatch.setattr(
        top_names_service,
        "load_cached",
        lambda force=False: [{"name": "Máy A", "model": "M1", "workshop": "AH2"}],
    )

    async def _must_not_be_called():
        raise AssertionError("the equipment sheet must not be read")

    monkeypatch.setattr(bot_runtime.sheet_service, "list_equipment", _must_not_be_called)

    result = _load(_Context())

    assert result == [{"name": "Máy A", "model": "M1", "workshop": "AH2"}]


def test_falls_back_to_the_equipment_sheet_when_the_tab_is_empty(monkeypatch):
    """A sheet with no template tab must behave exactly as before."""
    monkeypatch.setattr(top_names_service, "load_cached", lambda force=False: [])

    async def _records():
        return [{"name": "MÁY HÀN CO2", "model": "TTC-500T", "workshop": "AH2"}]

    monkeypatch.setattr(bot_runtime.sheet_service, "list_equipment", _records)

    result = _load(_Context())

    assert [s["name"] for s in result] == ["MÁY HÀN CO2"]


def test_a_template_read_failure_falls_back_instead_of_raising(monkeypatch):
    def _boom(force=False):
        raise RuntimeError("network down")

    monkeypatch.setattr(top_names_service, "load_cached", _boom)

    async def _records():
        return [{"name": "MÁY TIỆN CNC", "model": "CK6140", "workshop": "AH2"}]

    monkeypatch.setattr(bot_runtime.sheet_service, "list_equipment", _records)

    result = _load(_Context())

    assert [s["name"] for s in result] == ["MÁY TIỆN CNC"]


def test_both_sources_failing_yields_an_empty_list(monkeypatch):
    """The operator must still be able to type the name by hand."""
    monkeypatch.setattr(top_names_service, "load_cached", lambda force=False: [])

    async def _boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(bot_runtime.sheet_service, "list_equipment", _boom)

    assert _load(_Context()) == []


def test_the_result_is_cached_for_the_conversation(monkeypatch):
    """The sheet read must happen once per `/n` run, not once per prompt."""
    calls = []

    def _load_cached(force=False):
        calls.append(1)
        return [{"name": "Máy A", "model": "M1", "workshop": ""}]

    monkeypatch.setattr(top_names_service, "load_cached", _load_cached)
    context = _Context()

    _load(context)
    _load(context)

    assert len(calls) == 1
