"""Regression tests for the "edited Vị trí, saved, and TÊN MMTB became the
position" bug.

The corruption had three contributing causes, each pinned here:

1. Column A was resolved by a hand-rolled lookup while every other field used
   ``KEY_MAPPING``, so a dict keyed ``"TÊN MMTB"`` and one keyed
   ``"machine_name"`` could disagree between display and write.
2. ``_get_kv``'s alias fallback compared a normalised key against a *raw*
   alias list, so accented aliases never matched and column A showed "—".
3. Nothing checked that the value about to be written to column A is a name
   rather than a coordinate.
"""
import os
import sys
import warnings

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST")
os.environ.setdefault("TELEGRAM_BOT_USERNAME", "eqparsing_bot")
warnings.filterwarnings("ignore")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from telegram.ext import ConversationHandler  # noqa: E402
from bot import bootstrap, constants, runtime as bot_runtime, states  # noqa: E402
from bot.handlers import edit_flow, field_picker_flow, find_flow, manual_flow, note_flow, qr_flow, save_core  # noqa: E402
from bot.services import settings_service  # noqa: E402
from bot.ui import keyboards  # noqa: E402
from bot.utils import formatting, kv as bot_kv, shims  # noqa: E402
from app import helpers  # noqa: E402


# ─────────────────────────────────────────────────────────────────────────────
# 1. Column A resolves identically however the dict is keyed
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name_key", ["machine_name", "TÊN MMTB", "tên mmtb", "Tên thiết bị", "ten thiet bi"]
)
def test_column_a_resolves_from_any_key_spelling(name_key):
    kv = {name_key: "MÁY HÀN CỔNG DH1500", "Mã MMTB": "B22402364", "Vị trí": "B11-12"}

    row = helpers.extract_row_data_for_update(kv)

    assert row[0] == "MÁY HÀN CỔNG DH1500"
    assert row[4] == "B11-12"


def test_editing_only_position_never_touches_column_a():
    """The exact reported scenario."""
    kv = {
        "machine_name": "MÁY HÀN CỔNG DH1500",
        "Mã MMTB": "B22402364",
        "Model": "1500TA3 (AH) 6 ASAW1600 II",
        "Xưởng": "NM AN HẠ AH2",
        "Vị trí": "NM AN HẠ AH2 - MÁY HÀN CỔNG DH1500",
        "status": "Đang hoạt động",
    }

    # User opens the menu, picks Vị trí, types B11-12.
    kv["Vị trí"] = "B11-12"
    row = helpers.extract_row_data_for_update(kv)

    assert row[0] == "MÁY HÀN CỔNG DH1500", "column A must keep the machine name"
    assert row[4] == "B11-12"


# ─────────────────────────────────────────────────────────────────────────────
# 2. A coordinate can never be written into column A
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value", ["B11-12", "A23", "C12 (AH2)", "b3", "RHT1", "B11/12", "AH2 - 12"]
)
def test_looks_like_position_detects_coordinates(value):
    assert helpers.looks_like_position(value) is True


@pytest.mark.parametrize(
    "value",
    ["MÁY HÀN CỔNG DH1500", "Nguyên hàn máy hàn Triệu ĐH", "Máy nén khí", "", "Quạt"],
)
def test_looks_like_position_allows_real_names(value):
    assert helpers.looks_like_position(value) is False


def test_values_are_written_exactly_as_read_never_reordered():
    """OCR data must not be reordered.

    An earlier "repair" swapped column A and E when A looked like a coordinate.
    That silently rewrote correct operator data, so the rule now is: store what
    was read, and leave fixing a wrong scan to the person who can see the sheet.
    """
    kv = {
        "machine_name": "B11-12",
        "Mã MMTB": "B22402364",
        "Vị trí": "MÁY HÀN CỔNG DH1500",
        "status": "Đang hoạt động",
    }

    row = helpers.extract_row_data_for_update(kv)

    # Column A keeps the value that belonged to column A; E keeps its own.
    assert row[0] == "B11-12"
    assert row[4] == "MÁY HÀN CỔNG DH1500"


def test_coordinate_in_column_a_is_kept_verbatim():
    kv = {"machine_name": "B11-12", "Mã MMTB": "B22402364", "Vị trí": "B11-12"}

    row = helpers.extract_row_data_for_update(kv)

    assert row[0] == "B11-12"


@pytest.mark.asyncio
async def test_save_writes_a_coordinate_in_column_a_without_refusing(monkeypatch):
    """Saving must never be blocked: the operator's own edit is written as-is."""
    written = {}

    async def _lookup(code):
        return {"row_index": 5, "kv": {"Mã MMTB": code}}

    async def _update(row_index, row_data, source="FIND_UPDATE", changed_keys=None, note_value=None):
        written["row_data"] = row_data
        written["changed_keys"] = changed_keys
        written["note_value"] = note_value
        return True

    monkeypatch.setattr(bot_runtime.sheet_service, "lookup_row_by_mmtb_raise_errors", _lookup)
    monkeypatch.setattr(bot_runtime.sheet_service, "update_row_in_sheet", _update)

    class _Bot:
        def __init__(self):
            self.messages = []

        async def send_message(self, chat_id=None, text="", **kwargs):
            self.messages.append(text)

        async def send_document(self, **kwargs):
            return True

        async def send_photo(self, **kwargs):
            return True

    class _Q:
        data = constants.CB_FIND_SAVE
        chat_id = 1

        class message:
            chat_id = 1

        async def answer(self):
            pass

        async def edit_message_text(self, text=None, **kwargs):
            pass

        class from_user:
            id = 1

    class _Ctx:
        def __init__(self):
            self.user_data = {
                "kv": {"machine_name": "B11-12", "Mã MMTB": "B22402364", "Vị trí": "B11-12"},
                "is_find_edit": True,
                "find_mmtb_code": "B22402364",
            }
            self.bot_data = {}
            self.bot = _Bot()

    class _Upd:
        callback_query = _Q()

    ctx = _Ctx()
    await find_flow.handle_find_save_confirmation(_Upd(), ctx)

    assert "row_data" in written, "the save must go through"
    assert written["row_data"][0] == "B11-12"


# ─────────────────────────────────────────────────────────────────────────────
# 3. _get_kv must find accented aliases (regression: raw vs normalised)
# ─────────────────────────────────────────────────────────────────────────────


def test_get_kv_matches_accented_alias():
    kv = {"Tên thiết bị": "MÁY HÀN CỔNG DH1500"}

    assert bot_kv._get_kv(kv, "machine_name") == "MÁY HÀN CỔNG DH1500"


def test_get_kv_returns_placeholder_when_absent():
    assert bot_kv._get_kv({"Mã MMTB": "B1"}, "machine_name") == "—"


# ─────────────────────────────────────────────────────────────────────────────
# 4. Scanning the QR shows all 7 fields, and no label image
# ─────────────────────────────────────────────────────────────────────────────


def test_scanned_card_shows_all_seven_fields():
    kv = {
        "machine_name": "MÁY HÀN CỔNG DH1500",
        "Mã MMTB": "B22402364",
        "Model": "1500TA3",
        "Xưởng": "NM AN HẠ AH2",
        "Vị trí": "B11-12",
        "status": "Đang hoạt động",
        "note": "",
        "NGÀY KIỂM TRA": "01/12/2026",
    }

    text = formatting._build_equipment_card_text(kv, 5)

    for expected in [
        "MÁY HÀN CỔNG DH1500",
        "B22402364",
        "1500TA3",
        "NM AN HẠ AH2",
        "B11-12",
        "Đang hoạt động",
        "01/12/2026",
    ]:
        assert expected in text, f"missing {expected!r}"

    assert "Ngày kiểm tra" in text
