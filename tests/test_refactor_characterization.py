"""Characterization tests pinning down initbot behavior before refactoring."""
from __future__ import annotations

import os
import sys
import warnings
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST")
os.environ.setdefault("TELEGRAM_BOT_USERNAME", "eqparsing_bot")
warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import constants, states  # noqa: E402
from bot.services import ocr_client, settings_service  # noqa: E402
from bot.ui import keyboards, messages  # noqa: E402
from bot.utils import formatting, kv  # noqa: E402
from app.config.factory_structure import FACTORY_STRUCTURE  # noqa: E402


# ── States & Enums ────────────────────────────────────────────────────────────
def test_conversation_state_values_are_pinned():
    assert states.SELECT_ENGINE == 0
    assert states.CONFIRM_RESULT == 1
    assert states.EDIT_FIELD == 2
    assert states.CONFIRM_SAVE == 3
    assert states.FIND_ASK_EDIT == 4
    assert states.MMTB_WARN == 5
    assert states.DUP_WARN == 6
    assert states.CFG_SELECT_FACTORY == 8
    assert states.CFG_SELECT_WORKSHOP == 9
    assert states.CFG_SELECT_LETTER == 10
    assert states.CFG_SELECT_NUMBER == 11
    assert states.EDIT_PICK == 12
    assert states.ENTER_NOTE == 13
    assert states.MANUAL_ENTER_MODEL == 14
    assert states.MANUAL_ENTER_NAME == 15
    assert states.QRREFRESH_ENTER_CODE == 91


def test_bot_state_enum_values():
    assert states.BotState.NORMAL == "normal"
    assert states.BotState.MULTI_IMAGE_COLLECTING == "multi_image_collecting"
    assert states.BotState.MULTI_IMAGE_SELECTING_MODEL == "multi_image_selecting_model"
    assert states.BotState.MULTI_IMAGE_PROCESSING == "multi_image_processing"
    assert states.BotState.MULTI_IMAGE_REVIEW == "multi_image_review"
    assert states.BotState.MULTI_IMAGE_SAVING == "multi_image_saving"


# ── KV Normalization & Formatting ─────────────────────────────────────────────
def test_normalize_strips_diacritics_and_lowercases():
    assert kv._normalize("  Vị Trí  ") == "vi tri"
    assert kv._normalize("TÊN MMTB") == "ten mmtb"
    assert kv._normalize("Xưởng Sản Xuất") == "xuong san xuat"


def test_get_kv_resolution_order():
    assert kv._get_kv({"machine_name": "  Máy cắt  "}, "machine_name") == "Máy cắt"
    assert kv._get_kv({"model": "ABC-1"}, "Model") == "ABC-1"
    assert kv._get_kv({"Vị Tri": "A5"}, "Vị trí") == "A5"
    assert kv._get_kv({"Tên thiết bị": "Máy hàn"}, "machine_name") == "Máy hàn"
    assert kv._get_kv({"ten mmtb": "   "}, "machine_name") == "—"
    assert kv._get_kv({}, "Model") == "—"


def test_format_result_includes_fields_and_optional_note():
    kv = {
        "machine_name": "Máy tiện",
        "Mã MMTB": "B22400711",
        "Model": "M-100",
        "Xưởng": "AH2",
        "Vị trí": "B4",
        "status": "Đang hoạt động",
    }
    text_no_note = formatting._format_result(kv, "", "Gemini", 1.2)
    assert "Máy tiện" in text_no_note
    assert "B22400711" in text_no_note
    assert "1.2s" in text_no_note
    assert "Ghi chú" not in text_no_note

    kv["note"] = "Kiểm tra lại"
    text_with_note = formatting._format_result(kv, "", "Gemini", 1.2)
    assert "📝 Ghi chú: *Kiểm tra lại*" in text_with_note


def test_format_multi_results_summary_and_badges():
    classified = [
        {
            "kv": {
                "machine_name": "Máy 1",
                "Mã MMTB": "B22400001",
                "Model": "M1",
                "Xưởng": "AH2",
                "Vị trí": "A1",
                "status": "Đang hoạt động",
            },
            "valid": True,
            "duplicate": False,
            "within_batch_dup": False,
            "error": None,
        },
        {
            "kv": {"machine_name": "Máy 2", "Mã MMTB": "B22400001"},
            "valid": True,
            "duplicate": False,
            "within_batch_dup": True,
            "error": None,
        },
        {
            "kv": {"machine_name": "Máy 3", "Mã MMTB": "BAD"},
            "valid": False,
            "duplicate": False,
            "within_batch_dup": False,
            "error": "Timeout",
        },
    ]
    out = formatting._format_multi_results(classified)
    assert "Đã nhận diện: <b>3 thiết bị</b>" in out
    assert "✅ Có thể lưu: <b>1</b>" in out
    assert "⚠️ Đã tồn tại / trùng lặp: <b>1</b>" in out
    assert "❌ Không hợp lệ: <b>1</b>" in out
    assert "Trùng lặp trong lô hiện tại" in out
    assert "Lỗi OCR: Timeout" in out


def test_build_equipment_card_text_and_buttons():
    kv = {
        "machine_name": "Máy nén & <khí>",
        "Mã MMTB": "B22402081",
        "Model": "K-1",
        "Xưởng": "AH2",
        "Vị trí": "A3",
        "status": "Đang hoạt động",
        "NGÀY KIỂM TRA": "01/12/2026",
        "note": "OK",
    }
    text = formatting._build_equipment_card_text(kv, 12)
    assert "(dòng 12 trong Google Sheets)" in text
    assert "Máy nén &amp; &lt;khí&gt;" in text
    assert "<code>B22402081</code>" in text

    kb_with_code = keyboards._build_equipment_card_buttons("B22402081")
    cbs = [b.callback_data for row in kb_with_code.inline_keyboard for b in row]
    assert cbs == ["qr_edit:B22402081", "qr_again:B22402081"]

    kb_no_code = keyboards._build_equipment_card_buttons("")
    cbs_no_code = [b.callback_data for row in kb_no_code.inline_keyboard for b in row]
    assert cbs_no_code == ["qr_again:"]


# ── Position & Keyboards ──────────────────────────────────────────────────────
def test_get_adjacent_positions():
    assert kv.get_adjacent_positions("") == (None, "", None)
    assert kv.get_adjacent_positions("b5") == ("B4", "B5", "B6")
    assert kv.get_adjacent_positions("A1") == (None, "A1", "A2")
    assert kv.get_adjacent_positions("B6-7") == (None, "B6-7", None)


def test_get_position_adjustment_keyboard():
    assert keyboards.get_position_adjustment_keyboard("") is None
    kb = keyboards.get_position_adjustment_keyboard("A1")
    cbs = [b.callback_data for b in kb.inline_keyboard[0]]
    assert cbs == ["pos_set:A1", "pos_set:A2"]

    kb2 = keyboards.get_position_adjustment_keyboard("c3")
    cbs2 = [b.callback_data for b in kb2.inline_keyboard[0]]
    assert cbs2 == ["pos_set:C2", "pos_set:C3", "pos_set:C4"]


def test_config_keyboards():
    f_kb = keyboards.get_factory_keyboard()
    f_cbs = [b.callback_data for row in f_kb.inline_keyboard for b in row]
    assert f_cbs == [f"cf_f:{k}" for k in FACTORY_STRUCTURE.keys()]

    first_factory = next(iter(FACTORY_STRUCTURE.keys()))
    w_kb = keyboards.get_workshop_keyboard(first_factory)
    w_cbs = [b.callback_data for row in w_kb.inline_keyboard for b in row]
    assert w_cbs == [f"cf_w:{w}" for w in FACTORY_STRUCTURE[first_factory]]

    l_kb = keyboards.get_letter_keyboard()
    assert [b.callback_data for row in l_kb.inline_keyboard for b in row] == [
        f"cf_l:{c}" for c in "ABCDEF"
    ]

    n_kb = keyboards.get_number_keyboard()
    n_cbs = [b.callback_data for row in n_kb.inline_keyboard for b in row]
    assert n_cbs == [f"cf_n:{i}" for i in range(1, 26)] + ["cf_back"]


def test_guide_and_list_keyboards():
    assert list(messages.GUIDE_SECTIONS.keys()) == [
        "OCR", "ADD", "SUA", "LIST", "THE", "CFG", "TEMPLATE"
    ]
    g_kb = keyboards._guide_keyboard(active="OCR")
    assert g_kb.inline_keyboard[0][0].text.startswith("• ")
    assert g_kb.inline_keyboard[0][0].callback_data == "guide:OCR"

    l_kb = keyboards._list_workshop_keyboard(
        ["AH1", "AH2", "AH3"], page=1, total_pages=3, active="AH2"
    )
    all_cbs = [b.callback_data for row in l_kb.inline_keyboard for b in row]
    assert "list:AH1" in all_cbs
    assert "listpage:AH2:0" in all_cbs
    assert "list:noop" in all_cbs
    assert "listpage:AH2:2" in all_cbs
    assert all_cbs[-1] == "list:__all__"


def test_picker_slot_helpers():
    assert keyboards._picker_slot_key(0) == "machine_name"
    assert keyboards._picker_slot_key(len(constants.FIELDS)) == constants.NOTE_KEY
    assert keyboards._picker_slot_key(99) is None
    assert keyboards._picker_slot_label(99) == ""
    assert keyboards._picker_slot_label(len(constants.FIELDS)) == constants.NOTE_LABEL


# ── Context & Settings Helpers ────────────────────────────────────────────────
def test_edited_key_tracking_and_manual_clear():
    ctx = MagicMock()
    ctx.user_data = {}
    assert kv._edited_key_list(ctx) is None
    kv._mark_edited(ctx, "")
    assert kv._edited_key_list(ctx) is None
    kv._mark_edited(ctx, "Model")
    assert kv._edited_key_list(ctx) == ["Model"]

    ctx.user_data["manual_pending_model"] = "X"
    ctx.user_data["manual_model_resolved"] = True
    kv._clear_manual_model_state(ctx)
    assert "manual_pending_model" not in ctx.user_data
    assert "manual_model_resolved" not in ctx.user_data


def test_apply_context_overrides():
    ctx = MagicMock()
    ctx.user_data = {"workshop": "AH2", "current_position": "B9"}
    kv = {"xuong san xuat": "OLD", "vi tri": "A1", "Model": "M1"}
    out = ocr_client._apply_context_overrides(kv, ctx, user_id=1)
    assert out == {"Model": "M1", "Xưởng": "AH2", "Vị trí": "B9"}


def test_user_settings_persistence(tmp_path, monkeypatch):
    settings_file = tmp_path / "workshops.json"
    monkeypatch.setattr(settings_service, "_SETTINGS_PATH", str(settings_file))
    monkeypatch.setattr(settings_service, "_SETTINGS_VOLUME_MANAGED", False)
    monkeypatch.setattr(settings_service._SettingsBootstrapped, "done", True)

    ctx = MagicMock()
    ctx.user_data = {}
    settings_service.save_user_config(42, "F1", "AH2", "A7", ctx)
    assert settings_service.get_user_workshop(42) == "AH2"
    assert settings_service.get_user_location(42) == "A7"

    ctx2 = MagicMock()
    ctx2.user_data = {}
    settings_service.load_user_config(42, ctx2)
    assert ctx2.user_data == {
        "factory": "F1",
        "workshop": "AH2",
        "current_position": "A7",
    }


# ── Mocked OCR HTTP Client ────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_ocr_one_image_success_and_errors(monkeypatch):
    tg_file = MagicMock()
    tg_file.download_as_bytearray = AsyncMock(return_value=bytearray(b"imgbytes"))
    bot = MagicMock()
    bot.get_file = AsyncMock(return_value=tg_file)

    class _Resp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class _Client:
        def __init__(self, response=None, exc=None):
            self._response = response
            self._exc = exc

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, endpoint, files=None):
            if self._exc:
                raise self._exc
            return self._response

    # Success
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda timeout=120.0: _Client(
            _Resp(200, {"results": [{"key_value": {"Model": "X1"}, "markdown": "md"}]})
        ),
    )
    res = await ocr_client._ocr_one_image(bot, "fid", "http://localhost/ocr", 1)
    assert res == {"file_id": "fid", "kv": {"Model": "X1"}, "markdown": "md", "error": None}

    # HTTP 500
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda timeout=120.0: _Client(_Resp(500, {})),
    )
    res_err = await ocr_client._ocr_one_image(bot, "fid", "http://localhost/ocr", 1)
    assert res_err["error"] == "API lỗi 500"

    # Empty results
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda timeout=120.0: _Client(_Resp(200, {"results": []})),
    )
    res_empty = await ocr_client._ocr_one_image(bot, "fid", "http://localhost/ocr", 1)
    assert res_empty["error"] == "Không tìm thấy kết quả OCR"

    # Timeout
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda timeout=120.0: _Client(exc=httpx.ReadTimeout("slow")),
    )
    res_to = await ocr_client._ocr_one_image(bot, "fid", "http://localhost/ocr", 1)
    assert res_to["error"] == "Timeout"
