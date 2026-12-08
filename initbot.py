import os
import json
import logging
import asyncio
import httpx
from typing import Dict, List, Optional, Tuple

from dotenv import load_dotenv

from telegram import (
    BotCommand,
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from telegram.ext import (
    ApplicationBuilder,
    ApplicationHandlerStop,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

from bot.services.sheet_service import SheetService
from bot.services.duplicate_service import DuplicateService
from bot.services import equipment_list_service as _list_service
from bot.services import label_service, qr_service
from bot.services import draft_sheet_service
from bot.services.engine_selector import (
    build_engine_options,
    is_quota_exhausted,
)
from bot.services.photo_batch_service import PhotoBatcher
from bot.ui import field_picker as _picker
from app import helpers
from app.helpers import (
    extract_row_data_for_update,
    SheetsUnavailableError,
    SheetsWriteError,
)
from app.schemas import OCRResult
from telegram.error import Conflict, NetworkError, TelegramError


sheet_service = SheetService()
duplicate_service = DuplicateService(sheet_service=sheet_service)
from app.config.factory_structure import FACTORY_STRUCTURE
import unicodedata
import re
import html
from app.utils.validators import (
    is_blank_mmtb,
    validate_mmtb,
)



# ─────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

# ─────────────────────────────────────────────
# ENV
# ─────────────────────────────────────────────
load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_2 = os.getenv("GEMINI_MODEL_2", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_3 = os.getenv("GEMINI_MODEL_3", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_4 = os.getenv("GEMINI_MODEL_4", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_5 = os.getenv("GEMINI_MODEL_5", "gemini-3.5-flash-lite").strip()

# Build API base URL.
# Priority: API_BASE_URL > OCR_API_URL (legacy, path stripped automatically)
API_BASE_URL = os.getenv("API_BASE_URL", "").strip().rstrip("/")
if not API_BASE_URL:
    _ocr_url = os.getenv("OCR_API_URL", "").strip().rstrip("/")
    for _suffix in ["/parse-text-gemini", "/parse-text"]:
        if _ocr_url.endswith(_suffix):
            _ocr_url = _ocr_url[: -len(_suffix)]
            break
    API_BASE_URL = _ocr_url

PADDLE_ENDPOINT = f"{API_BASE_URL}/parse-text"
GEMINI_ENDPOINT = f"{API_BASE_URL}/parse-text-gemini"

# PaddleOCR buttons are only offered when the backend actually has Paddle
# credentials. Without them /parse-text can only answer 503, so showing the
# button just wastes a tap. Set PADDLE_BASE_URL + PADDLE_API_KEY to re-enable.
PADDLE_ENABLED = bool(
    os.getenv("PADDLE_BASE_URL", os.getenv("JOB_URL", "")).strip()
    and os.getenv("PADDLE_API_KEY", os.getenv("TOKEN", "")).strip()
)

# Optional outbound proxy for Telegram only (ISP/firewall blocking 149.154.0.0/16).
# Leave empty to connect directly. Reachability is verified at startup instead.
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "").strip()

# Per-user settings store (workshop / location defaults). BOT_DATA_DIR lets
# hosts with an ephemeral filesystem point this at a mounted persistent disk.
BOT_DATA_DIR = os.getenv("BOT_DATA_DIR", "").strip()

# Exposed by the tiny aiohttp server so external uptime pingers can keep an
# always-on instance from spinning down.
KEEPALIVE_HOST = os.getenv("KEEPALIVE_HOST", "0.0.0.0").strip() or "0.0.0.0"
try:
    KEEPALIVE_PORT = int(os.getenv("PORT", "8080") or 8080)
except ValueError:
    KEEPALIVE_PORT = 8080

# ─────────────────────────────────────────────
# Conversation States
# ─────────────────────────────────────────────
#: ``SELECT_STATUS`` used to sit between OCR and confirmation. It was removed:
#: it was the only state that accepted nothing but its own buttons, so typing a
#: status by hand matched no handler and fell through to the global fallback
#: ("Hãy gửi ảnh để bắt đầu"), throwing away the OCR result. The status is now
#: defaulted (see :data:`DEFAULT_STATUS`) and changed from the correction loop.
SELECT_ENGINE, CONFIRM_RESULT, EDIT_FIELD, CONFIRM_SAVE, FIND_ASK_EDIT, MMTB_WARN, DUP_WARN = range(7)
#: Menu listing every editable field, so one tap jumps straight to it.
EDIT_PICK = 12
#: Waiting for the operator to type the free-text NOTE. Kept apart from
#: EDIT_FIELD because that state routes through the FIELDS array, and NOTE is
#: not one of the six OCR fields.
ENTER_NOTE = 13

# ─────────────────────────────────────────────
# Bot State Machine
# ─────────────────────────────────────────────
from enum import Enum

class BotState(str, Enum):
    NORMAL                      = "normal"
    MULTI_IMAGE_COLLECTING      = "multi_image_collecting"
    MULTI_IMAGE_SELECTING_MODEL = "multi_image_selecting_model"
    MULTI_IMAGE_PROCESSING      = "multi_image_processing"
    MULTI_IMAGE_REVIEW          = "multi_image_review"
    MULTI_IMAGE_SAVING          = "multi_image_saving"
    # Auto-engine batch flow: 2+ photos sent in one go, no engine question.
    BATCH_PROCESSING            = "batch_processing"
    BATCH_REVIEW                = "batch_review"
    BATCH_SAVING                = "batch_saving"
    BATCH_SELECTING_ENGINE      = "batch_selecting_engine"

# ─────────────────────────────────────────────
# Persistent ReplyKeyboard definitions
# (Pattern from testmenu.py)
# ─────────────────────────────────────────────
#: The two OCR modes stay on the top row (they are the daily action); the list
#: and the guide sit below them so a new operator can find them without knowing
#: any command.
MAIN_MENU_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["📷 Đọc 1 hình", "📚 Đọc nhiều hình"],
        ["📋 Danh sách thiết bị", "📖 Hướng dẫn"],
    ],
    resize_keyboard=True,
    is_persistent=True,
)

#: Text button → the same handler as the command it mirrors.
MENU_TEXT_LIST = "📋 Danh sách thiết bị"
MENU_TEXT_GUIDE = "📖 Hướng dẫn"

MULTI_IMAGE_KEYBOARD = ReplyKeyboardMarkup(
    [["↩️ Trở về", "▶️ Tiến hành đọc"]],
    resize_keyboard=True,
    is_persistent=True,
)

REMOVE_KEYBOARD = ReplyKeyboardRemove()


async def show_main_menu(message, text: str):
    """Send a message with the persistent main menu keyboard attached."""
    await message.reply_text(
        text,
        reply_markup=MAIN_MENU_KEYBOARD,
        parse_mode="HTML",
    )


async def show_multi_image_menu(message, text: str):
    """Send a message with the multi-image keyboard attached."""
    await message.reply_text(
        text,
        reply_markup=MULTI_IMAGE_KEYBOARD,
        parse_mode="HTML",
    )


async def hide_bottom_menu(message, text: str, parse_mode: str = "HTML"):
    """Send a message that removes the persistent ReplyKeyboard."""
    await message.reply_text(
        text,
        reply_markup=REMOVE_KEYBOARD,
        parse_mode=parse_mode,
    )


# Callback data for multi-image engine selection
CB_MULTI_PADDLE   = "multi_engine:paddle"
CB_MULTI_GEMINI_1 = "multi_engine:gemini1"
CB_MULTI_GEMINI_2 = "multi_engine:gemini2"
CB_MULTI_GEMINI_3 = "multi_engine:gemini3"
CB_MULTI_GEMINI_4 = "multi_engine:gemini4"
CB_MULTI_GEMINI_5 = "multi_engine:gemini5"

# Callback data for multi-image save confirmation
CB_MULTI_SAVE   = "multi_save:confirm"
CB_MULTI_CANCEL = "multi_save:cancel"

# Callback data for the auto-engine batch flow (10 photos in one send).
# The prefix is distinct from "multi_engine:" so the two flows never collide.
CB_BATCH_ENGINE_PREFIX = "batch_engine:"
CB_BATCH_SAVE          = "batch_save:confirm"
CB_BATCH_CANCEL        = "batch_save:cancel"
CFG_SELECT_FACTORY, CFG_SELECT_WORKSHOP, CFG_SELECT_LETTER, CFG_SELECT_NUMBER = range(8, 12)

# Callback data constants
CB_PADDLE          = "engine:paddle"
CB_GEMINI          = "engine:gemini"
CB_GEMINI_1        = "engine:gemini1"
CB_GEMINI_2        = "engine:gemini2"
CB_GEMINI_3        = "engine:gemini3"
CB_GEMINI_4        = "engine:gemini4"
CB_GEMINI_5        = "engine:gemini5"
CB_CONFIRM_YES     = "confirm:yes"
CB_CONFIRM_EDIT    = "confirm:edit"
CB_SAVE_CONFIRM    = "save:confirm"
CB_SAVE_EDIT       = "save:edit_again"
# /f find-and-edit flow
CB_FIND_EDIT_YES   = "find:edit_yes"
CB_FIND_EDIT_NO    = "find:edit_no"
CB_FIND_SAVE       = "find_save:confirm"
CB_FIND_EDIT_AGAIN = "find_save:edit_again"
# /n manual-add flow
CB_MANUAL_SAVE     = "manual_save:confirm"
CB_MANUAL_EDIT     = "manual_save:edit_again"
CB_SKIP_FIELD      = "edit:skip"
# Field-picker menu (logic lives in bot/ui/field_picker.py so it is unit-tested
# without booting the bot): pick:<field index>, then done / restart.
CB_PICK_PREFIX     = _picker.CB_PICK_PREFIX
CB_PICK_DONE       = _picker.CB_PICK_DONE
CB_PICK_RESTART    = _picker.CB_PICK_RESTART
#: Back to the field list *without* saving — the "đổi ý" escape hatch.
CB_PICK_MENU       = _picker.CB_PICK_MENU
# OCR validation warning flow
CB_MMTB_FORCE_SAVE = "mmtb_warn:force_save"
CB_MMTB_EDIT       = "mmtb_warn:edit"
#: "Leave it blank" — writes :data:`NO_CODE_PLACEHOLDER` instead of a code.
CB_MMTB_BLANK      = "mmtb_warn:blank"

#: What column B holds when a machine genuinely has no asset plate.
#:
#: A machine with no tag is a normal case on the shop floor, and the operator
#: must be able to say so in one tap instead of being forced to invent a code.
#: The phrase is already the sheet's own convention: ``bot.services.text_utils``
#: lists it in ``DEDUP_EXEMPT``, so several untagged machines can coexist without
#: tripping the duplicate check, and ``build_qr_lookup_url`` refuses to build a
#: deep link for it (there is nothing to look up).
NO_CODE_PLACEHOLDER = "CHƯA CÓ MÃ"
# Duplication validation flow
CB_DUP_FORCE_SAVE  = "dup_warn:force_save"
CB_DUP_CANCEL      = "dup_warn:cancel"
# NOTE opt-in step: write a note, or save with column G left empty.
CB_NOTE_WRITE      = "note:write"
CB_NOTE_SKIP       = "note:skip"
CB_NOTE_CLEAR      = "note:clear"
#: One-tap notes for the three situations the shop floor actually reports.
#: They write a fixed phrase instead of making the operator type on a phone.
CB_NOTE_NO_CODE    = "note:nc"      # Không mã
CB_NOTE_ON_HOLD    = "note:hold"    # Dừng chờ kế hoạch
CB_NOTE_REINSPECT  = "note:recheck" # Kiểm tra lại

#: Text written to column G by each one-tap note button.
NOTE_PRESETS = {
    CB_NOTE_NO_CODE: "Không mã",
    CB_NOTE_ON_HOLD: "Dừng chờ kế hoạch",
    CB_NOTE_REINSPECT: "Kiểm tra lại",
}

# /qrrefresh scope picker. The command used to run over the whole sheet the
# moment it was typed, which is a lot of Apps Script round-trips for an operator
# who only wanted to fix one machine. It now asks first.
CB_QRREFRESH_ALL = "qrrefresh:all"
CB_QRREFRESH_ONE = "qrrefresh:one"
CB_QRREFRESH_CANCEL = "qrrefresh:cancel"
#: Conversation state while the operator types the Mã MMTB to refresh.
QRREFRESH_ENTER_CODE = 91

# Fields to loop through during correction: (display label, key_value dict key)
FIELDS = [
    ("🏷️ Tên thiết bị", "machine_name"),
    ("🔢 Mã MMTB",      "Mã MMTB"),
    ("📦 Model",        "Model"),
    ("🏭 Xưởng",        "Xưởng"),
    ("📍 Vị trí",       "Vị trí"),
    ("⚡ Trạng thái",    "status"),
]

#: ``user_data`` key holding the set of ``kv`` keys the operator actually
#: edited during this conversation. The sheet update writes only these columns,
#: so fixing Vị trí can no longer rewrite TÊN MMTB (which the old code did
#: because it always wrote the full A..F block, re-deriving every value).
EDITED_KEYS = "edited_keys"


def _mark_edited(context: ContextTypes.DEFAULT_TYPE, key: str) -> None:
    """Remember that ``key`` was changed on purpose in this conversation."""
    if not key:
        return
    edited = context.user_data.setdefault(EDITED_KEYS, set())
    edited.add(key)


def _edited_key_list(context: ContextTypes.DEFAULT_TYPE):
    """The edited keys as a list, or ``None`` when nothing was tracked.

    ``None`` preserves the old whole-row behaviour for flows that never call
    :func:`_mark_edited` (e.g. an append, where a full block is correct).
    """
    edited = context.user_data.get(EDITED_KEYS)
    if edited is None:
        return None
    return list(edited)


#: NOTE is deliberately **not** in :data:`FIELDS`. Those six fields are the OCR
#: card the operator confirms; NOTE is free text that belongs to the human, not
#: to the photo. It is offered in the field menu (:data:`PICKER_FIELDS`) so the
#: operator can write or clear column G on demand, and pressing "Lưu" never
#: stops to ask about it — an untouched note keeps whatever the row already had.
NOTE_KEY = "note"
NOTE_LABEL = "📝 Ghi chú"
#: Hard cap, matching the sheet cell's practical limit for a one-line note.
NOTE_MAX_LEN = 500

#: Every equipment status the operator can pick: (button label, callback, value).
#: Single source of truth — the sequential prompt, the field menu and the
#: callback map are all built from this, so adding a status is a one-line change.
STATUS_CHOICES: List[Tuple[str, str, str]] = [
    ("🟢 Đang hoạt động", "status:active",    "Đang hoạt động"),
    ("🔴 Ngưng hoạt động", "status:inactive",  "Ngưng hoạt động"),
    ("⚠️ Đã thanh lý",    "status:disposed",  "Đã thanh lý"),
    ("🏷️ Chưa dán tem",   "status:no_label",  "Chưa dán tem"),
    ("❔ Không xác định",  "status:unknown",   "Không xác định"),
]

#: callback_data -> Vietnamese value stored in the sheet.
STATUS_BY_CALLBACK: Dict[str, str] = {cb: value for _l, cb, value in STATUS_CHOICES}

#: Status written when the operator never picks one.
#:
#: The status picker is no longer a mandatory step after OCR (it used to be the
#: only state that accepted nothing but its own buttons, so typing a status by
#: hand dropped the whole OCR result). The value is filled in here instead and
#: can still be changed from the correction loop. "Đang hoạt động" is what the
#: multi-image flow already hardcodes and the value that needs no follow-up.
DEFAULT_STATUS = "Đang hoạt động"

#: "Không có thông tin" — clear one field on purpose.
#:
#: OCR sometimes reads a field that is not actually on the plate (a smudged
#: label, a reflection read as a model number). The operator then has to either
#: keep a wrong value or retype the whole row later. This button blanks the
#: field instead, so the cell is left empty and can be filled in by hand
#: whenever the real value turns up.
#:
#: Mã MMTB is clearable too, but it is **not** blanked: a machine with no plate
#: gets :data:`NO_CODE_PLACEHOLDER` instead. An empty column B is
#: indistinguishable from a half-finished row, and the phrase is already exempt
#: from the duplicate check and from the QR deep link.
CB_FIELD_CLEAR = "field:clear"

#: Fields that may be cleared with :data:`CB_FIELD_CLEAR`.
#:
#: ``status`` is excluded because it is a picker with its own "Không xác định"
#: choice, so a second "unknown" button would just be a duplicate.
CLEARABLE_FIELDS = ("machine_name", "Mã MMTB", "Model", "Xưởng", "Vị trí")


def status_keyboard(rows: int = 2) -> List[List[InlineKeyboardButton]]:
    """Build the status buttons, ``rows`` per line (last line may be short)."""
    choices = [InlineKeyboardButton(label, callback_data=cb) for label, cb, _v in STATUS_CHOICES]
    rows = max(1, rows)
    return [choices[i:i + rows] for i in range(0, len(choices), rows)]


# ─────────────────────────────────────────────
# Helper: get value from kv dict
# Tries exact key first, then case-insensitive fallback
# ─────────────────────────────────────────────
# def _get_kv(kv: dict, key: str) -> str:
#     val = kv.get(key, "").strip()
#     if not val:
#         for k, v in kv.items():
#             if k.lower().strip() == key.lower().strip():
#                 val = v.strip()
#                 break
#     return val or "—"

_KEY_ALIASES: dict[str, list[str]] = {
    # Column A is keyed "machine_name" in the sheet and in FIELDS, but older
    # dicts spell it "TÊN MMTB"/"tên thiết bị". Without these aliases the value
    # resolved to "—" here while the writer still found it, which is how a
    # field could be displayed from one source and written from another.
    "machine_name": ["ten mmtb", "tên mmtb", "ten thiet bi", "tên thiết bị", "machine name"],
    "Model":   ["model", "mo hinh"],
    "Xưởng":  ["xuong", "xuong san xuat", "nha may"],
    "Vị trí": ["vi tri", "vi tri ", "vitri", "tri"],
    "Mã MMTB": ["ma mmtb", "ma may", "ma mmtb"],
}

def _normalize(s: str) -> str:
    """Strips diacritics and lowercases for fuzzy key matching."""
    return unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower().strip()


def _get_kv(kv: dict, key: str) -> str:
    # 1. Exact match
    val = kv.get(key, "").strip()
    if val:
        return val

    # 2. Case-insensitive exact match
    for k, v in kv.items():
        if k.lower().strip() == key.lower().strip():
            return v.strip() or "—"

    # 3. Diacritic-normalized match (handles "Vị Tri" vs "Vị trí", "MODEL" vs "Model")
    norm_key = _normalize(key)
    for k, v in kv.items():
        if _normalize(k) == norm_key:
            return v.strip() or "—"

    # 4. Alias fallback. The aliases are normalised too: comparing a stripped
    # key against a raw list missed every accented alias ("tên mmtb"), so
    # column A resolved to "—" while the writer still wrote the real value.
    aliases = {_normalize(a) for a in _KEY_ALIASES.get(key, [])}
    if aliases:
        for k, v in kv.items():
            if _normalize(k) in aliases:
                return v.strip() or "—"

    return "—"


# ─────────────────────────────────────────────
# Persistent User Settings  (workshops.json)
# Key layout:
#   "<user_id>"       → workshop name  (legacy flat string)
#   "loc_<user_id>"   → location / Vị trí value
# ─────────────────────────────────────────────
WORKSHOP_FILE = "workshops.json"

# Resolved location of the settings file.
#   BOT_DATA_DIR set  -> <BOT_DATA_DIR>/workshops.json  (e.g. /var/data on Render)
#   else              -> ./workshops.json               (project root, as before)
#
# On a host with an EPHEMERAL filesystem (Render/Fly/Heroku) the project root is
# recreated from the git checkout on every deploy, so runtime writes are lost.
# To keep user preferences we either read/write the committed file in place
# (repo baked into the image, writable) or point BOT_DATA_DIR at a persistent
# disk. Volume usage is detected so the seed file is not re-copied over changes.
_SETTINGS_PATH = (
    os.path.join(BOT_DATA_DIR, WORKSHOP_FILE) if BOT_DATA_DIR else WORKSHOP_FILE
)
_SETTINGS_VOLUME_MANAGED = bool(BOT_DATA_DIR)


class _SettingsBootstrapped:
    """One-shot guard so the seed copy runs at most once per process."""

    done = False


def _bootstrap_settings_file() -> None:
    """Seed ``_SETTINGS_PATH`` with the repo snapshot if it does not exist yet.

    Runs once. Only matters when ``BOT_DATA_DIR`` points at a persistent disk:
    the committed ``workshops.json`` is copied in so existing operators keep
    their defaults after the first deploy.
    """
    if _SettingsBootstrapped.done:
        return
    _SettingsBootstrapped.done = True

    if os.path.exists(_SETTINGS_PATH):
        return
    if not _SETTINGS_VOLUME_MANAGED:
        return

    seed = os.path.join(os.path.dirname(os.path.abspath(__file__)), WORKSHOP_FILE)
    try:
        os.makedirs(os.path.dirname(_SETTINGS_PATH), exist_ok=True)
        if os.path.exists(seed):
            with open(seed, "r", encoding="utf-8") as src, \
                    open(_SETTINGS_PATH, "w", encoding="utf-8") as dst:
                dst.write(src.read())
            logging.info(f"[SETTINGS] Seeded {_SETTINGS_PATH} from repo snapshot.")
        else:
            with open(_SETTINGS_PATH, "w", encoding="utf-8") as dst:
                dst.write("{}")
            logging.warning(f"[SETTINGS] No seed file found; created empty {_SETTINGS_PATH}.")
    except Exception as e:
        logging.error(f"[SETTINGS] Could not bootstrap {_SETTINGS_PATH}: {e}")


def _load_settings() -> dict:
    _bootstrap_settings_file()
    if os.path.exists(_SETTINGS_PATH):
        try:
            with open(_SETTINGS_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error reading {_SETTINGS_PATH}: {e}")
    return {}


def _save_settings(data: dict):
    """Write settings atomically: temp file + os.replace avoids truncating the
    store when the target directory is missing (container deploys) or the
    process dies mid-write.
    """
    tmp_path = f"{_SETTINGS_PATH}.tmp"
    try:
        _bootstrap_settings_file()
        parent = os.path.dirname(_SETTINGS_PATH)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, _SETTINGS_PATH)
    except Exception as e:
        logging.error(f"Error writing to {_SETTINGS_PATH}: {e}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


# ── Workshop (Xưởng) ──────────────────────────
def save_user_workshop(user_id: int, workshop: str, context: Optional[ContextTypes.DEFAULT_TYPE] = None):
    data = _load_settings()
    data[str(user_id)] = workshop
    _save_settings(data)
    if context is not None:
        context.user_data["workshop"] = workshop

def get_user_workshop(user_id: int) -> str:
    return _load_settings().get(str(user_id), "")

# ── Location (Vị trí) ─────────────────────────
def save_user_location(user_id: int, location: str, context: Optional[ContextTypes.DEFAULT_TYPE] = None):
    data = _load_settings()
    data[f"loc_{user_id}"] = location
    _save_settings(data)
    if context is not None:
        context.user_data["current_position"] = location

def get_user_location(user_id: int) -> str:
    return _load_settings().get(f"loc_{user_id}", "")

# ── Configuration flow settings helper ───────
def save_user_config(user_id: int, factory: str, workshop: str, position: str, context: ContextTypes.DEFAULT_TYPE):
    data = _load_settings()
    data[f"fac_{user_id}"] = factory
    data[str(user_id)] = workshop
    data[f"loc_{user_id}"] = position
    _save_settings(data)
    
    context.user_data["factory"] = factory
    context.user_data["workshop"] = workshop
    context.user_data["current_position"] = position

def load_user_config(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    """Loads configured factory, workshop and location into context.user_data if missing."""
    if "workshop" not in context.user_data or "current_position" not in context.user_data:
        data = _load_settings()
        context.user_data["factory"] = data.get(f"fac_{user_id}", "")
        context.user_data["workshop"] = data.get(str(user_id), "")
        context.user_data["current_position"] = data.get(f"loc_{user_id}", "")


# ─────────────────────────────────────────────
# Helper: format OCR result as readable message
# ─────────────────────────────────────────────
def _format_result(kv: dict, markdown_text: str, engine_name: str, processing_time) -> str:
    msg  = f"📋 *Kết quả OCR* — _{engine_name}_\n"
    msg += f"⏱ Thời gian xử lý: `{processing_time}s`\n\n"
    for label, key in FIELDS:
        msg += f"{label}: *{_get_kv(kv, key)}*\n"
    # NOTE (column G) is operator free text, not OCR output, so it is shown only
    # when one was actually written — an empty note would print "—" and look
    # like a failed extraction.
    note = (kv.get(NOTE_KEY) or "").strip()
    if note:
        msg += f"{NOTE_LABEL}: *{note}*\n"
    # if markdown_text:
    #     snippet = markdown_text[:600]
    #     if len(markdown_text) > 600:
    #         snippet += "\n... (truncated)"
    #     msg += f"\n📝 *Văn bản gốc:*\n```\n{snippet}\n```"
    return msg


# ─────────────────────────────────────────────
# /ws command redirect
# ─────────────────────────────────────────────
async def ws_redirect_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏭 Lệnh <code>/ws</code> đã được thay thế. Vui lòng sử dụng lệnh <code>/x</code> để thiết lập cấu hình Xưởng chính, Tổ/Xưởng và Vị trí thông qua màn hình lựa chọn.",
        parse_mode="HTML"
    )

# ─────────────────────────────────────────────
# /col or /l command — set persistent Vị trí
# ─────────────────────────────────────────────
async def set_location_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    match = re.match(r'^/(?:col|l)(?:\s+(.+))?$', text, re.IGNORECASE)

    location_value = match.group(1).strip() if (match and match.group(1)) else ""
    user_id = update.effective_user.id

    if location_value:
        save_user_location(user_id, location_value, context)
        safe_val = html.escape(location_value)
        await update.message.reply_text(
            f"📍 Đã thiết lập vị trí mặc định là: <b>{safe_val}</b>\n"
            "Giá trị này sẽ được tự động áp dụng và ghi đè lên vị trí khi OCR kết thúc.",
            parse_mode="HTML",
        )
        return ConversationHandler.END
    else:
        current_location = get_user_location(user_id)
        if current_location:
            safe_curr = html.escape(current_location)
            await update.message.reply_text(
                f"📍 Vị trí mặc định hiện tại của bạn: <b>{safe_curr}</b>\n\n"
                "Vui lòng nhập vị trí mới muốn thiết lập (hoặc gửi /cancel để huỷ):",
                parse_mode="HTML",
            )
        else:
            await update.message.reply_text(
                "📍 Bạn chưa thiết lập vị trí mặc định.\n\n"
                "Vui lòng nhập vị trí mới muốn thiết lập (hoặc gửi /cancel để huỷ):",
                parse_mode="HTML",
            )
        context.user_data["waiting_for_location"] = True
        return ConversationHandler.END


# ─────────────────────────────────────────────
# Location Adjustment Buttons Helpers & Callback
# ─────────────────────────────────────────────
def get_adjacent_positions(position: str) -> tuple[Optional[str], str, Optional[str]]:
    """
    Given a position string, returns (decrement_pos, keep_pos, increment_pos).
    If it cannot be incremented/decremented (e.g., does not end in a number),
    returns (None, keep_pos, None).
    """
    if not position:
        return None, "", None
    
    match = re.match(r"^([A-Za-z]+)\s*(\d+)$", position.strip())
    if not match:
        return None, position, None
        
    prefix = match.group(1).upper()
    num_str = match.group(2)
    num = int(num_str)
    
    dec_val = num - 1
    dec_pos = f"{prefix}{dec_val}" if dec_val > 0 else None
    inc_pos = f"{prefix}{num + 1}"
    
    return dec_pos, f"{prefix}{num}", inc_pos

def get_position_adjustment_keyboard(position: str) -> Optional[InlineKeyboardMarkup]:
    dec_pos, keep_pos, inc_pos = get_adjacent_positions(position)
    if not keep_pos:
        return None
        
    buttons = []
    if dec_pos:
        buttons.append(InlineKeyboardButton(f"⬅️ {dec_pos}", callback_data=f"pos_set:{dec_pos}"))
    buttons.append(InlineKeyboardButton(f"🆗 Giữ {keep_pos}", callback_data=f"pos_set:{keep_pos}"))
    if inc_pos:
        buttons.append(InlineKeyboardButton(f"➡️ {inc_pos}", callback_data=f"pos_set:{inc_pos}"))
        
    return InlineKeyboardMarkup([buttons])

async def handle_position_adjustment_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    chosen_pos = query.data.split(":", 1)[1]
    user_id = query.from_user.id
    
    save_user_location(user_id, chosen_pos, context)
    
    original_text = query.message.text
    
    success_header = "✅ <b>Đã lưu thông tin vào Google Sheets!</b>"
    if "Thông tin đã xác nhận" in original_text:
        success_header = "✅ <b>Thông tin đã xác nhận và lưu vào Google Sheets!</b>"
    elif "Dữ liệu đã sửa" in original_text:
        success_header = "✅ <b>Dữ liệu đã sửa được lưu thành công vào Google Sheets!</b>"
    elif "Đã cập nhật thành công mã MMTB" in original_text:
        match = re.search(r"mã MMTB (\S+)", original_text)
        if match:
            success_header = f"✅ <b>Đã cập nhật thành công mã MMTB <code>{html.escape(match.group(1))}</code> vào Google Sheets!</b>"
        else:
            success_header = "✅ <b>Đã cập nhật thành công mã MMTB vào Google Sheets!</b>"
            
    suffix = "Gửi ảnh mới hoặc dùng /f để tiếp tục." if "/f" in original_text else "Gửi ảnh mới để tiếp tục."
    
    safe_val = html.escape(chosen_pos)
    await query.edit_message_text(
        text=(
            f"{success_header}\n\n"
            f"📍 <b>Đã thiết lập vị trí mặc định mới:</b> <code>{safe_val}</code>\n\n"
            f"{suffix}"
        ),
        parse_mode="HTML"
    )


# ─────────────────────────────────────────────
# Structured Selection Flow keyboard builders
# ─────────────────────────────────────────────
from telegram import InlineKeyboardMarkup

def get_factory_keyboard() -> InlineKeyboardMarkup:
    """Generate Inline Keyboard for Factory selection."""
    buttons = []
    factories = list(FACTORY_STRUCTURE.keys())
    row = []
    for f in factories:
        row.append(InlineKeyboardButton(f, callback_data=f"cf_f:{f}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    return InlineKeyboardMarkup(buttons)

def get_workshop_keyboard(factory: str) -> InlineKeyboardMarkup:
    """Generate Inline Keyboard for Workshop selection dynamically based on Factory."""
    workshops = FACTORY_STRUCTURE.get(factory, [])
    buttons = []
    row = []
    for w in workshops:
        row.append(InlineKeyboardButton(w, callback_data=f"cf_w:{w}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    return InlineKeyboardMarkup(buttons)

def get_letter_keyboard() -> InlineKeyboardMarkup:
    """Generate Inline Keyboard for Column Letter selection."""
    buttons = [
        [InlineKeyboardButton("A", callback_data="cf_l:A"), InlineKeyboardButton("B", callback_data="cf_l:B")],
        [InlineKeyboardButton("C", callback_data="cf_l:C"), InlineKeyboardButton("D", callback_data="cf_l:D")],
        [InlineKeyboardButton("E", callback_data="cf_l:E"), InlineKeyboardButton("F", callback_data="cf_l:F")],
    ]
    return InlineKeyboardMarkup(buttons)

def get_number_keyboard() -> InlineKeyboardMarkup:
    """Generate 5x5 Inline Keyboard for Column Number selection + back button."""
    buttons = []
    for r in range(5):
        row = []
        for c in range(1, 6):
            num = r * 5 + c
            row.append(InlineKeyboardButton(str(num), callback_data=f"cf_n:{num}"))
        buttons.append(row)
    buttons.append([InlineKeyboardButton("⬅️ Chọn lại chữ cái", callback_data="cf_back")])
    return InlineKeyboardMarkup(buttons)


# ─────────────────────────────────────────────
# Structured Selection Flow handler callbacks
# ─────────────────────────────────────────────
async def start_config_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for /x configuration flow."""
    context.user_data.pop("temp_factory", None)
    context.user_data.pop("temp_workshop", None)
    context.user_data.pop("temp_letter", None)

    await update.message.reply_text(
        "🏭 <b>Chọn Xưởng chính (Factory):</b>",
        reply_markup=get_factory_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_FACTORY

async def handle_cfg_factory_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Factory choice and prompts Workshop choice."""
    query = update.callback_query
    await query.answer()

    factory = query.data.split(":", 1)[1]
    context.user_data["temp_factory"] = factory
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} selected Factory: {factory}")

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n\n🏢 <b>Chọn Tổ/Xưởng:</b>",
        reply_markup=get_workshop_keyboard(factory),
        parse_mode="HTML"
    )
    return CFG_SELECT_WORKSHOP

async def handle_cfg_workshop_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Workshop choice and prompts Column Letter choice."""
    query = update.callback_query
    await query.answer()

    workshop = query.data.split(":", 1)[1]
    context.user_data["temp_workshop"] = workshop
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} selected Workshop: {workshop}")

    factory = context.user_data["temp_factory"]

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n🏢 Tổ/Xưởng: <b>{html.escape(workshop)}</b>\n\n🔠 <b>Chọn chữ cái cho Cột:</b>",
        reply_markup=get_letter_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_LETTER

async def handle_cfg_letter_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Column Letter choice and prompts Column Number choice."""
    query = update.callback_query
    await query.answer()

    letter = query.data.split(":", 1)[1]
    context.user_data["temp_letter"] = letter
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} selected Column Letter: {letter}")

    factory = context.user_data["temp_factory"]
    workshop = context.user_data["temp_workshop"]

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n🏢 Tổ/Xưởng: <b>{html.escape(workshop)}</b>\n🔠 Chữ cái cột: <b>{html.escape(letter)}</b>\n\n🔢 <b>Chọn số thứ tự cho Cột:</b>",
        reply_markup=get_number_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_NUMBER

async def handle_cfg_back(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles back action from Number selection back to Letter selection."""
    query = update.callback_query
    await query.answer()

    factory = context.user_data["temp_factory"]
    workshop = context.user_data["temp_workshop"]
    context.user_data.pop("temp_letter", None)
    logging.info(f"[CONFIG FLOW] User {query.from_user.id} clicked back to Letter selection")

    await query.edit_message_text(
        text=f"🏭 Xưởng chính: <b>{html.escape(factory)}</b>\n🏢 Tổ/Xưởng: <b>{html.escape(workshop)}</b>\n\n🔠 <b>Chọn chữ cái cho Cột:</b>",
        reply_markup=get_letter_keyboard(),
        parse_mode="HTML"
    )
    return CFG_SELECT_LETTER

async def handle_cfg_number_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stores Column Number choice, confirms and saves the configuration."""
    query = update.callback_query
    await query.answer()

    number = query.data.split(":", 1)[1]
    letter = context.user_data["temp_letter"]
    current_position = f"{letter}{number}"
    
    factory = context.user_data.pop("temp_factory")
    workshop = context.user_data.pop("temp_workshop")
    context.user_data.pop("temp_letter", None)

    user_id = query.from_user.id
    save_user_config(user_id, factory, workshop, current_position, context)
    logging.info(f"[CONFIG FLOW] User {user_id} configured factory={factory}, workshop={workshop}, position={current_position}")

    await query.edit_message_text(
        text=(
            "✅ <b>Đã cấu hình thành công!</b>\n\n"
            f"🏭 <b>Xưởng chính:</b> {html.escape(factory)}\n"
            f"🏢 <b>Tổ/Xưởng:</b> {html.escape(workshop)}\n"
            f"📍 <b>Vị trí cột:</b> {html.escape(current_position)}\n\n"
            "📸 Hãy gửi hình ảnh để xử lý OCR."
        ),
        parse_mode="HTML"
    )
    return ConversationHandler.END

async def cancel_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancels the /x config flow."""
    context.user_data.pop("temp_factory", None)
    context.user_data.pop("temp_workshop", None)
    context.user_data.pop("temp_letter", None)
    await update.message.reply_text("🚫 Đã huỷ cấu hình. Thiết lập cũ vẫn được giữ nguyên.")
    return ConversationHandler.END


# ═════════════════════════════════════════════
# QR deep-link handling — /start <Mã MMTB>
#
# A scan of the printed label opens:
#     https://t.me/<bot>?start=B22402081
# Telegram delivers "B22402081" as context.args[0]. We then show the LIVE row
# from Google Sheets and offer the same buttons as the /f flow.
# ═════════════════════════════════════════════
async def _handle_start_deeplink(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str):
    """Show the live sheet record for a code scanned from a QR label."""
    context.user_data["bot_state"] = BotState.NORMAL
    message = update.message

    try:
        record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
    except SheetsUnavailableError as exc:
        await message.reply_text(
            "⚠️ <b>Chưa cấu hình Google Sheets</b>\n\n"
            f"<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return ConversationHandler.END
    except Exception as exc:
        logging.exception("[QR DEEPLINK] Lookup failed")
        await message.reply_text(
            "⚠️ <b>Không truy vấn được Google Sheets</b>\n\n"
            f"<code>{html.escape(str(exc))}</code>\n\nVui lòng thử lại sau.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    if not record:
        await message.reply_text(
            f"🔍 Không tìm thấy thiết bị <code>{html.escape(code)}</code> trong Google Sheets.\n\n"
            "Gửi ảnh để thêm thiết bị mới, hoặc dùng <code>/f &lt;mã&gt;</code> để tìm gần đúng.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = record["kv"]
    row_index = record["row_index"]

    await message.reply_text(
        _build_equipment_card_text(kv, row_index),
        parse_mode="HTML",
        reply_markup=_build_equipment_card_buttons(code),
    )

    # No label image here: scanning the code is a *lookup*, and the operator
    # only wants the 7 fields. The label can be re-printed on demand via the
    # button below (or /the <code>).
    return ConversationHandler.END


def _build_equipment_card_text(kv: dict, row_index: int) -> str:
    """Render a sheet row as an HTML card — all 7 fields the label carries.

    Scanning the QR on a machine's label opens the bot with the asset code, and
    the operator must see exactly what is printed on that label (6 data fields
    plus the inspection date), read live from the sheet.
    """
    def field(label: str, key: str) -> str:
        value = _get_kv(kv, key)
        value = "" if value == "—" else value
        return f"{label}: <b>{html.escape(value) if value else '—'}</b>\n"

    code = _get_kv(kv, "Mã MMTB")
    code = "" if code == "—" else code
    return (
        "🔳 <b>THÔNG TIN THIẾT BỊ</b>\n"
        f"<i>(dòng {row_index} trong Google Sheets)</i>\n\n"
        + field("🏷️ Tên MMTB", "machine_name")
        + field("🔢 Mã MMTB", "Mã MMTB")
        + field("📦 Model", "Model")
        + field("🏭 Xưởng", "Xưởng")
        + field("📍 Vị trí", "Vị trí")
        + field("⚡ Trạng thái", "status")
        + field("📅 Ngày kiểm tra", "NGÀY KIỂM TRA")
        + field("📝 Ghi chú", "note")
        + f"\n🔗 <code>{html.escape(code) if code else '—'}</code>"
    )


def _build_equipment_card_buttons(code: str) -> InlineKeyboardMarkup:
    buttons = []
    if code:
        buttons.append(
            [InlineKeyboardButton("✏️ Sửa thiết bị này", callback_data=f"qr_edit:{code}")]
        )
    buttons.append([InlineKeyboardButton("🖨️ In lại thẻ (QR 3×3cm)", callback_data=f"qr_again:{code}")])
    return InlineKeyboardMarkup(buttons)


async def qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/the <Mã MMTB>` (alias `/qr`) — print the label for one asset."""
    if not context.args:
        await update.message.reply_text(
            "🖨️ <b>In thẻ thiết bị</b>\n\n"
            "<code>/the &lt;Mã MMTB&gt;</code>\n\n"
            "Ví dụ: <code>/the B22402081</code>\n\n"
            "Thẻ gồm 6 trường thông tin + ngày kiểm tra và mã QR "
            "<b>3×3 cm</b>. In ở khổ <b>100%</b> để quét được.\n\n"
            "Mẹo: thẻ cũng được gửi tự động sau mỗi lần lưu thiết bị.",
            parse_mode="HTML",
        )
        return

    code = context.args[0].strip()
    try:
        record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
    except Exception as exc:
        logging.exception("[QR CMD] Lookup failed")
        await update.message.reply_text(
            f"⚠️ Không truy vấn được Google Sheets:\n<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    if not record:
        await update.message.reply_text(
            f"🔍 Không tìm thấy mã <code>{html.escape(code)}</code> trong Google Sheets.",
            parse_mode="HTML",
        )
        return

    sent = await _send_equipment_qr(context, update.message.chat_id, record["kv"])
    if not sent:
        await update.message.reply_text(
            "⚠️ Không tạo được thẻ. Kiểm tra <code>LABEL_ENABLED</code>, "
            "<code>QR_ENABLED</code> và gói <code>qrcode[pil]</code> đã cài đặt chưa.",
            parse_mode="HTML",
        )



# ─────────────────────────────────────────────
# /qrrefresh command — rebuild the QRCODE cell (column H)
# ─────────────────────────────────────────────
async def qrrefresh_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/qrrefresh [mã]` — rebuild the QRCODE cell from the row's current data.

    The QR payload embeds the machine's own fields, so it goes stale as soon as
    a row is edited — from the bot or by hand in Google Sheets. Re-saving the
    machine used to be the only way to refresh it, which is impossible for a row
    someone typed into directly. This command reads the row as it is now and
    rewrites column H only.

    With no argument it **asks for the scope first**: a whole-sheet refresh is
    one Apps Script round-trip per changed row, which is a lot of waiting for an
    operator who only wanted to fix one machine. Passing a code skips the
    question and refreshes just that machine.
    """
    code = (context.args[0].strip() if context.args else "")

    if code:
        await _run_qrrefresh(update.message, code)
        return ConversationHandler.END

    keyboard = [
        [InlineKeyboardButton("🔄 Tất cả dòng", callback_data=CB_QRREFRESH_ALL)],
        [InlineKeyboardButton("🔍 Một máy theo mã MMTB", callback_data=CB_QRREFRESH_ONE)],
        [InlineKeyboardButton("✖️ Huỷ", callback_data=CB_QRREFRESH_CANCEL)],
    ]

    await update.message.reply_text(
        "🔄 <b>Tạo lại QR</b>\n\n"
        "Chọn phạm vi cần tạo lại:\n\n"
        "• <b>Tất cả dòng</b> — quét toàn bộ sheet, chỉ ghi lại những dòng có "
        "dữ liệu thay đổi.\n"
        "• <b>Một máy</b> — chỉ xử lý đúng máy bạn nhập mã.\n\n"
        "<i>Cột QRCODE sẽ nhận ảnh thẻ thiết bị, giống như khi lưu bình thường.</i>",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )
    # Stay in the conversation so the button press is handled by *this*
    # conversation — a plain handler's return value is discarded, so the state
    # would never be stored and the typed code would hit the global fallback.
    return QRREFRESH_ENTER_CODE


async def top10_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/top10 [reload]` — show or reload the machine-name templates.

    The templates live in their own sheet tab and are cached in RAM, which is
    what makes the suggestion list free to show. The cost of that cache is that
    an edit to the tab is invisible until the bot restarts — this command is
    the escape hatch, so the operator never has to.

    ``/top10`` alone only reads the cache (no network call); ``/top10 reload``
    re-reads the tab.
    """
    from bot.services import top_names_service

    arg = (context.args[0].strip().lower() if context.args else "")

    if arg in ("reload", "nap", "nạp", "tailai", "tải lại"):
        templates = top_names_service.load_cached(force=True)
        header = "🔄 <b>Đã nạp lại danh sách mẫu máy</b>"
    else:
        templates = top_names_service.load_cached()
        header = "📋 <b>Danh sách mẫu máy</b>"

    if not templates:
        await update.message.reply_text(
            f"{header}\n\n"
            "Chưa có mẫu máy nào.\n\n"
            "Mở tab <b>Danh sách các mẫu máy</b> trong Google Sheets và điền:\n"
            "<code>A</code> = TÊN MÁY · <code>B</code> = MODEL · "
            "<code>C</code> = XƯỞNG\n"
            "Dòng 1 là tiêu đề, dữ liệu từ dòng 2.\n\n"
            "Điền xong chạy <code>/top10 reload</code> để bot đọc lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    lines = [header, ""]
    for i, template in enumerate(templates, start=1):
        name = html.escape(template.get("name") or "")
        model = (template.get("model") or "").strip()
        workshop = (template.get("workshop") or "").strip()
        detail = " · ".join(
            part for part in (f"<code>{html.escape(model)}</code>" if model else "",
                              html.escape(workshop) if workshop else "")
            if part
        )
        lines.append(f"{i}. <b>{name}</b>" + (f" — {detail}" if detail else ""))

    lines += [
        "",
        f"<i>{len(templates)} mẫu. Khi thêm máy bằng /n, bấm một mẫu để điền "
        "sẵn tên và model.</i>",
        "",
        "Sửa tab xong, chạy <code>/top10 reload</code> để bot đọc lại.",
    ]

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")
    return ConversationHandler.END


async def handle_qrrefresh_scope_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """Scope picker for `/qrrefresh`: whole sheet, one machine, or cancel."""
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == CB_QRREFRESH_CANCEL:
        await query.edit_message_text("✖️ Đã huỷ tạo lại QR.")
        return ConversationHandler.END

    if data == CB_QRREFRESH_ONE:
        await query.edit_message_text(
            "🔍 Nhập <b>Mã MMTB</b> của máy cần tạo lại QR.\n\n"
            "<i>Gửi /cancel để huỷ.</i>",
            parse_mode="HTML",
        )
        return QRREFRESH_ENTER_CODE

    # Whole sheet.
    await query.edit_message_text(
        "🔄 Đang tạo lại QR cho <b>toàn bộ</b> thiết bị…\n"
        "<i>(chỉ ghi lại những dòng có dữ liệu thay đổi)</i>",
        parse_mode="HTML",
    )
    await _run_qrrefresh(query.message, "")
    return ConversationHandler.END


async def handle_qrrefresh_code_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """The Mã MMTB typed after choosing "một máy"."""
    code = (update.message.text or "").strip()
    if not code:
        await update.message.reply_text(
            "⚠️ Chưa nhập mã. Gửi Mã MMTB hoặc /cancel để huỷ."
        )
        return QRREFRESH_ENTER_CODE

    await _run_qrrefresh(update.message, code)
    return ConversationHandler.END


async def _run_qrrefresh(message, code: str) -> None:
    """Run the refresh and report the real outcome to ``message``'s chat.

    Shared by the command, the scope picker and the code prompt so all three
    paths report identically.
    """
    if code:
        await message.reply_text(
            f"🔄 Đang tạo lại QR cho <code>{html.escape(code)}</code>…",
            parse_mode="HTML",
        )

    try:
        summary = await sheet_service.refresh_qr_cells(code or None)
    except Exception as exc:
        logging.exception("[QR_REFRESH] Command failed")
        await message.reply_text(
            f"❌ <b>Không tạo lại được QR</b>\n\n<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    if summary.get("error"):
        await message.reply_text(
            "❌ <b>Không truy cập được Google Sheets</b>\n\n"
            f"<code>{html.escape(str(summary['error']))}</code>",
            parse_mode="HTML",
        )
        return

    scanned = int(summary.get("scanned") or 0)
    updated = int(summary.get("updated") or 0)
    unchanged = int(summary.get("unchanged") or 0)
    failed = int(summary.get("failed") or 0)
    codes = summary.get("codes") or []

    if code and scanned and not updated and not failed:
        # The code was not found at all — say so instead of "0 updated", which
        # reads like the refresh ran and found nothing to do.
        await message.reply_text(
            f"🔍 Không tìm thấy mã <code>{html.escape(code)}</code> trong Google Sheets.",
            parse_mode="HTML",
        )
        return

    lines = ["✅ <b>Đã tạo lại QR</b>", ""]
    lines.append(f"📄 Đã đọc: <b>{scanned}</b> dòng")
    lines.append(f"🖼️ Cập nhật: <b>{updated}</b> dòng")
    if unchanged:
        lines.append(f"⏭️ Không đổi: <b>{unchanged}</b> dòng (QR đã đúng)")
    if failed:
        lines.append(f"⚠️ Lỗi: <b>{failed}</b> dòng (xem log)")

    if codes:
        shown = codes[:15]
        lines.append("")
        lines.append("🔖 Mã đã cập nhật: " + ", ".join(f"<code>{html.escape(c)}</code>" for c in shown))
        if len(codes) > len(shown):
            lines.append(f"<i>… và {len(codes) - len(shown)} mã khác.</i>")

    if not updated and not failed:
        lines.append("")
        lines.append("<i>Tất cả QR đã khớp với dữ liệu hiện tại — không cần làm gì thêm.</i>")

    await message.reply_text("\n".join(lines), parse_mode="HTML")


# ─────────────────────────────────────────────
# /start command
# ─────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Read the deep-link payload BEFORE clearing user_data: a QR scan opens
    # https://t.me/<bot>?start=<Mã MMTB> and Telegram hands us the code in
    # context.args.
    deep_link_code = (context.args[0] if context.args else "").strip()

    context.user_data.clear()
    user_id = update.effective_user.id
    load_user_config(user_id, context)
    context.user_data["bot_state"] = BotState.NORMAL

    if deep_link_code:
        return await _handle_start_deeplink(update, context, deep_link_code)


    current_factory = html.escape(context.user_data.get("factory") or "Chưa thiết lập ❌")
    current_workshop = html.escape(context.user_data.get("workshop") or "Chưa thiết lập ❌")
    current_position = html.escape(context.user_data.get("current_position") or "Chưa thiết lập ❌")
    
    await show_main_menu(
        update.message,
        "👋 <b>Chào mừng đến với Equipment OCR Bot!</b>\n\n"
        "⚙️ <b>Cấu hình mặc định hiện tại của bạn:</b>\n"
        f"🏭 Xưởng chính: <b>{current_factory}</b>\n"
        f"🏢 Tổ/Xưởng: <b>{current_workshop}</b>\n"
        f"📍 Vị trí cột: <b>{current_position}</b>\n"
        "<i>(Sử dụng lệnh <code>/x</code> để thay đổi xưởng/vị trí hoặc <code>/l [vị_trí]</code> để đổi nhanh vị trí cột)</i>\n\n"
        "📋 <b>Hướng dẫn sử dụng:</b>\n"
        "📷 <b>Đọc 1 hình</b> — Xử lý OCR từng ảnh riêng lẻ\n"
        "📚 <b>Đọc nhiều hình</b> — Thu thập nhiều ảnh rồi đọc cùng lúc\n\n"
        "<i>Sử dụng lệnh <code>/x</code> để thiết lập Xưởng & Vị trí trước khi bắt đầu.</i>",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /hdsd — hướng dẫn theo từng nhóm chức năng
# ─────────────────────────────────────────────
#: One section per topic, so the guide is a tap away instead of one huge wall
#: of text that no one reads on a phone. ``detail`` is rendered on demand.
GUIDE_SECTIONS: dict = {
    "OCR": (
        "📷 Đọc & lưu thiết bị",
        "<b>📷 Đọc 1 hình</b> — gửi ảnh nhãn máy → chọn engine OCR → kiểm tra "
        "kết quả → xác nhận. Bot lưu vào Google Sheets và gửi kèm <b>thẻ in</b> "
        "+ <b>mã QR</b>.\n\n"
        "Trạng thái mặc định là <b>Đang hoạt động</b>. Cần đổi thì bấm "
        "<b>✏️ Sai, sửa lại</b> rồi chọn <b>⚡ Trạng thái</b>.\n\n"
        "<b>📚 Đọc nhiều hình</b> — gom nhiều ảnh rồi đọc một lượt.\n\n"
        "Trong bước kiểm tra bạn có thể bấm <b>📋 Chọn field khác để sửa</b> để "
        "nhảy thẳng tới đúng trường cần sửa, không phải đi qua hết các trường.\n"
        "Đổi ý giữa chừng? Bấm <b>↩️ Quay lại danh sách</b> — bot về menu trường, "
        "<b>không lưu</b> và không ghi gì vào trường đang mở.\n\n"
        "<b>Ghi chú (cột NOTE)</b> có 3 nút chọn nhanh:\n"
        "• ⛔ Không mã\n• ⏸️ Dừng chờ kế hoạch\n• 🔁 Kiểm tra lại\n"
        "hoặc bấm <b>📝 Nhập ghi chú khác</b> để tự viết."
    ),
    "ADD": (
        "✍️ Thêm máy mới (không cần quét)",
        "<code>/n</code> — thêm <b>một máy</b> bằng tay, không cần chụp ảnh nhãn.\n\n"
        "Bot hỏi lần lượt từng trường: Tên thiết bị → Mã MMTB → Model → "
        "Xưởng → Vị trí → Trạng thái.\n"
        "• Gửi <code>-</code> để bỏ qua một trường.\n"
        "• Bấm <b>📋 Chọn field khác để sửa</b> để nhảy thẳng tới trường cần nhập, "
        "không phải đi qua hết.\n"
        "• Đổi ý? Bấm <b>↩️ Quay lại danh sách</b> — về menu trường, không lưu "
        "trường đang mở.\n\n"
        "💡 <b>Mẫu máy</b>: ở bước Tên thiết bị, bot hiện sẵn các mẫu đã khai "
        "trong tab <b>Danh sách các mẫu máy</b>. Bấm một mẫu là điền luôn tên "
        "và model — xem mục <b>📋 Danh sách mẫu máy</b>.\n\n"
        "🚫 <b>Không có thông tin</b>: OCR đọc sai một trường (hoặc đọc ra thứ "
        "không có trên tem)? Bấm nút này để <b>để trống</b> trường đó — ô trong "
        "Sheets sẽ trống và bạn điền tay sau. Riêng <b>Mã MMTB</b> thì nút có "
        f"tên <b>⛔ Máy không có tem</b> và bot lưu là "
        f"<code>{NO_CODE_PLACEHOLDER}</code> (ô trống ở cột mã khó phân biệt "
        "với dòng nhập dở). Nút này có ở <b>mọi bước</b>, kể cả menu chọn "
        "trường — không cần đi hết các bước mới sửa được mã sai.\n\n"
        f"💡 Máy <b>chưa có tem</b>? Bấm <b>⛔ Máy không có tem</b> — bot lưu "
        f"là <code>{NO_CODE_PLACEHOLDER}</code>. Nhiều máy cùng chưa có mã vẫn "
        f"lưu được (không bị coi là trùng). Khi tìm lại tem, dùng "
        f"<code>/sua</code> để điền mã thật.\n\n"
        "Lưu xong có thể chạy <code>/n</code> tiếp để nhập máy kế tiếp."
    ),
    "SUA": (
        "✏️ Sửa một thiết bị đã có",
        "<code>/sua &lt;Mã MMTB&gt;</code> — mở đúng dòng trong Sheets và sửa "
        "tại chỗ.\n"
        "Ví dụ: <code>/sua B22401844</code>\n\n"
        "<code>/f &lt;Mã MMTB&gt;</code> — lệnh cũ, chức năng y hệt.\n\n"
        "Bot chỉ ghi <b>đúng những cột bạn đã sửa</b>, nên sửa <i>Vị trí</i> "
        "không làm thay đổi <i>TÊN MMTB</i>, và sửa trường khác không xoá ghi chú.\n\n"
        "Mẹo: quét mã QR trên máy rồi bấm <b>✏️ Sửa thiết bị này</b> cũng mở "
        "được luồng này."
    ),
    "LIST": (
        "📋 Xem danh sách thiết bị",
        "<code>/list</code> — tổng quan số lượng theo từng xưởng.\n"
        "<code>/list &lt;xưởng&gt;</code> — chi tiết máy của một xưởng.\n"
        "Ví dụ: <code>/list AH2</code>\n\n"
        "Danh sách hiện <b>tên máy, mã MMTB, vị trí và trạng thái</b>. Xưởng "
        "nhiều máy sẽ được chia trang, bấm ‹ › để xem tiếp.\n\n"
        "Chọn xưởng bằng nút bên dưới cũng được — bot tự dò các xưởng đang có "
        "trong Sheets, không cần gõ tay."
    ),
    "THE": (
        "🖨️ In thẻ & mã QR",
        "<code>/the &lt;Mã MMTB&gt;</code> — in lại thẻ cho một máy.\n"
        "<code>/qr &lt;Mã MMTB&gt;</code> — lệnh cũ, chức năng y hệt.\n\n"
        "Thẻ gồm 6 trường + ngày kiểm tra + QR <b>3×3 cm</b>. In ở khổ "
        "<b>100%</b> (300 DPI) thì mã QR mới quét được.\n\n"
        "📷 Dòng 1 của QR chứa toàn bộ thông tin máy → quét bằng camera "
        "thường là thấy ngay, <b>không cần mạng</b>.\n"
        "🔗 Dòng 2 là link mở bot để tra cứu dữ liệu <b>mới nhất</b> trên Sheets.\n\n"
        "<b>🔄 Tạo lại QR sau khi sửa dữ liệu</b>\n"
        "<code>/qrrefresh</code> — bot hỏi phạm vi trước: <b>tất cả dòng</b> "
        "hoặc <b>một máy</b> theo mã MMTB.\n"
        "<code>/qrrefresh &lt;Mã MMTB&gt;</code> — tạo lại ngay cho một máy, "
        "không cần hỏi.\n\n"
        "Mã QR chứa sẵn thông tin máy, nên khi bạn sửa dữ liệu — bằng bot "
        "hoặc sửa tay trực tiếp trong Google Sheets — mã QR cũ sẽ <b>sai</b>. "
        "Chạy <code>/qrrefresh</code> để bot đọc lại dòng đó và ghi <b>ảnh thẻ "
        "thiết bị</b> mới vào cột <b>QRCODE</b>. Bot chỉ ghi những dòng thật sự "
        "thay đổi."
    ),
    "CFG": (
        "⚙️ Cấu hình xưởng & vị trí",
        "<code>/x</code> — màn hình chọn <b>Xưởng / Tổ / Vị trí</b> mặc định.\n"
        "<code>/l &lt;vị_trí&gt;</code> — đổi nhanh vị trí cột.\n"
        "Ví dụ: <code>/l B6-7</code>\n\n"
        "Cấu hình này được điền sẵn mỗi khi OCR, đỡ phải nhập lại nhiều lần.\n\n"
        "<code>/start</code> — xem lại cấu hình hiện tại\n"
        "<code>/cancel</code> — huỷ thao tác đang dở"
    ),
    "TEMPLATE": (
        "📋 Danh sách mẫu máy",
        "Khi thêm máy bằng <code>/n</code>, bot hiện sẵn các <b>mẫu máy</b> để "
        "bấm chọn thay vì gõ lại tên dài trên điện thoại.\n\n"
        "<b>Cách khai báo mẫu</b>\n"
        "Mở tab <b>Danh sách các mẫu máy</b> trong Google Sheets:\n"
        "• Cột <code>A</code> — TÊN MÁY\n"
        "• Cột <code>B</code> — MODEL\n"
        "• Cột <code>C</code> — XƯỞNG\n"
        "Dòng 1 là tiêu đề, dữ liệu từ dòng 2. Tối đa <b>10 mẫu</b>.\n\n"
        "<b>Bấm một mẫu thì bot điền gì?</b>\n"
        "• Tên máy — luôn điền\n"
        "• Model — điền nếu ô đó đang trống\n"
        "• Mã MMTB, Xưởng, Vị trí — <b>không</b> điền, vì mỗi máy một khác\n\n"
        "<code>/top10</code> — xem danh sách mẫu đang dùng\n"
        "<code>/top10 reload</code> — nạp lại sau khi sửa tab\n\n"
        "<i>Bot giữ danh sách trong bộ nhớ nên hiện rất nhanh. Sửa tab xong "
        "nhớ chạy <code>/top10 reload</code>, không cần khởi động lại bot.</i>"
    ),
}


def _guide_keyboard(active: str = "") -> InlineKeyboardMarkup:
    """Buttons for every guide section, marking the one currently open."""
    rows = []
    for key, (title, _detail) in GUIDE_SECTIONS.items():
        label = f"• {title}" if key == active else title
        rows.append([InlineKeyboardButton(label, callback_data=f"guide:{key}")])
    return InlineKeyboardMarkup(rows)


async def hdsd_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/hdsd` (alias `/huongdan`) — the full operator guide, one topic per tap."""
    engine_hint = "Paddle hoặc Gemini" if PADDLE_ENABLED else "Gemini"
    text = (
        "📖 <b>Hướng dẫn sử dụng Equipment OCR Bot</b>\n\n"
        "Bot đọc nhãn máy, lưu vào Google Sheets và in thẻ có mã QR.\n"
        f"Engine OCR đang bật: <b>{engine_hint}</b>\n\n"
        "👇 Chọn nhóm chức năng bên dưới để xem chi tiết.\n\n"
        "<b>Toàn bộ lệnh:</b>\n"
        "/hdsd          — Hướng dẫn này\n"
        "/list [xưởng]  — Danh sách thiết bị theo xưởng\n"
        "/sua &lt;mã&gt;     — Sửa một thiết bị\n"
        "/the &lt;mã&gt;     — In lại thẻ / mã QR\n"
        "/x             — Cấu hình xưởng & vị trí\n"
        "/l &lt;vị_trí&gt;   — Đổi nhanh vị trí cột\n"
        "/n             — Thêm thiết bị thủ công\n"
        "/top10         — Xem danh sách mẫu máy\n"
        "/cancel        — Huỷ thao tác hiện tại"
    )
    await update.message.reply_text(
        text, reply_markup=_guide_keyboard(), parse_mode="HTML"
    )
    return ConversationHandler.END


async def handle_menu_list_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The 📋 button in the bottom keyboard behaves like ``/list``.

    The reply keyboard sends plain text, not a command, so it needs its own
    entry point. ``context.args`` is empty here (that is populated for commands
    only), so this always shows the workshop overview.
    """
    context.args = []
    return await list_cmd(update, context)


async def handle_menu_guide_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The 📖 button in the bottom keyboard behaves like ``/hdsd``."""
    return await hdsd_cmd(update, context)


async def handle_guide_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show one guide section in place, keeping the topic buttons reachable."""
    query = update.callback_query
    await query.answer()

    key = (query.data or "").partition(":")[2]
    section = GUIDE_SECTIONS.get(key)

    if section is None:
        # Section list changed under an old button: reopen the index rather than
        # leaving the operator with a dead message.
        await query.edit_message_text(
            "📖 Chọn nhóm chức năng muốn xem:",
            reply_markup=_guide_keyboard(),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    title, detail = section
    await query.edit_message_text(
        f"📖 <b>{title}</b>\n\n{detail}",
        reply_markup=_guide_keyboard(active=key),
        parse_mode="HTML",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /list — danh sách thiết bị theo xưởng
# ─────────────────────────────────────────────
#: Machines shown per page. Kept low so the message stays far below Telegram's
#: 4096-character ceiling even with long Vietnamese machine names.
LIST_PER_PAGE = 15


def _list_workshop_keyboard(
    workshops: list, *, page: int = 0, total_pages: int = 1, active: str = ""
) -> InlineKeyboardMarkup:
    """Workshop shortcuts (two per row) plus pagination when it is needed."""
    rows = []
    for i in range(0, len(workshops), 2):
        pair = workshops[i:i + 2]
        rows.append(
            [InlineKeyboardButton(f"🏭 {name}", callback_data=f"list:{name[:40]}") for name in pair]
        )

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(
                InlineKeyboardButton("‹ Trang trước", callback_data=f"listpage:{active}:{page - 1}")
            )
        nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="list:noop"))
        if page < total_pages - 1:
            nav.append(
                InlineKeyboardButton("Trang sau ›", callback_data=f"listpage:{active}:{page + 1}")
            )
        rows.append(nav)

    rows.append([InlineKeyboardButton("🔄 Xem tất cả xưởng", callback_data="list:__all__")])
    return InlineKeyboardMarkup(rows)


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/list [xưởng]` — equipment on the sheet, grouped by workshop."""
    workshop = " ".join(context.args).strip() if context.args else ""

    try:
        records = await sheet_service.list_equipment()
    except Exception as exc:
        logging.exception("[LIST] Could not read the sheet")
        await update.message.reply_text(
            "⚠️ Không đọc được Google Sheets.\n\n"
            f"<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    all_workshops = _list_service.workshop_names(records)

    if not workshop:
        await update.message.reply_text(
            _list_service.format_all_workshops(records),
            reply_markup=_list_workshop_keyboard(all_workshops),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    selected = _list_service.filter_by_workshop(records, workshop)

    if not selected:
        hint = ", ".join(all_workshops[:10]) or "(chưa có xưởng nào)"
        await update.message.reply_text(
            f"🔍 Không tìm thấy thiết bị nào ở xưởng "
            f"<b>{html.escape(workshop)}</b>.\n\n"
            f"Các xưởng đang có: {html.escape(hint)}",
            reply_markup=_list_workshop_keyboard(all_workshops),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    # Use the sheet's own spelling for the heading, so "ah2" prints "AH2".
    label = workshop
    for name in all_workshops:
        if _normalize(name) == _normalize(workshop) or _normalize(workshop) in _normalize(name):
            label = name
            break

    text, page, total_pages = _list_service.format_workshop_list(
        label, selected, per_page=LIST_PER_PAGE
    )
    await update.message.reply_text(
        text,
        reply_markup=_list_workshop_keyboard(
            all_workshops, page=page, total_pages=total_pages, active=label
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END


async def handle_list_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Workshop buttons and pagination on a /list message."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""

    if data == "list:noop":
        return ConversationHandler.END

    try:
        records = await sheet_service.list_equipment()
    except Exception as exc:
        logging.exception("[LIST] Could not read the sheet")
        await query.edit_message_text(
            "⚠️ Không đọc được Google Sheets.\n\n"
            f"<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    all_workshops = _list_service.workshop_names(records)

    if data == "list:__all__":
        await query.edit_message_text(
            _list_service.format_all_workshops(records),
            reply_markup=_list_workshop_keyboard(all_workshops),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    if data.startswith("listpage:"):
        # listpage:<workshop>:<page> — a workshop may itself contain ':',
        # so split the page number from the right.
        _, payload = data.split(":", 1)
        workshop, _, page_raw = payload.rpartition(":")
        try:
            page = int(page_raw)
        except ValueError:
            page = 0
    else:
        workshop = data.partition(":")[2]
        page = 0

    selected = _list_service.filter_by_workshop(records, workshop)
    total_pages = max(1, (len(selected) + LIST_PER_PAGE - 1) // LIST_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    text, page, total_pages = _list_service.format_workshop_list(
        workshop, selected, page=page, per_page=LIST_PER_PAGE
    )
    await query.edit_message_text(
        text,
        reply_markup=_list_workshop_keyboard(
            all_workshops, page=page, total_pages=total_pages, active=workshop
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /help command
# ─────────────────────────────────────────────
async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    engine_hint = "Paddle hoặc Gemini" if PADDLE_ENABLED else "Gemini"
    await update.message.reply_text(
        "📖 <b>Hướng dẫn sử dụng</b>\n\n"
        "1. Gửi ảnh nhãn máy/thiết bị vào chat\n"
        f"2. Chọn engine OCR ({engine_hint})\n"
        "3. Kiểm tra kết quả và xác nhận hoặc sửa\n"
        "4. Dữ liệu được lưu vào Google Sheets\n"
        "5. Bot gửi kèm <b>mã QR</b> của thiết bị để in/dán lên máy\n\n"
        "<b>Lệnh:</b>\n"
        "/start  — Bắt đầu lại\n"
        "/cancel — Huỷ thao tác hiện tại\n"
        "/x      — Màn hình cấu hình Xưởng & Vị trí\n"
        "/l [vị_trí]   — Thiết lập vị trí cột nhanh\n"
        "/sua &lt;mã&gt;  — Sửa một thiết bị đã có (/f cũng được)\n"
        "/list [xưởng] — Danh sách thiết bị theo xưởng\n"
        "/the &lt;mã&gt;   — Gửi lại mã QR của thiết bị (/qr cũng được)\n"
        "/n      — Thêm thiết bị thủ công\n"
        "/hdsd   — Hướng dẫn chi tiết theo từng chức năng\n"
        "/help   — Xem hướng dẫn này\n\n"
        "<b>Về mã QR:</b>\n"
        "📷 Dòng 1 chứa toàn bộ thông tin máy → quét được <b>không cần mạng</b>.\n"
        "🔗 Dòng 2 là link mở bot để tra cứu dữ liệu <b>mới nhất</b> trên Sheet.",

        parse_mode="HTML",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /cancel command  (available at any state)
# ─────────────────────────────────────────────
async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "🚫 Đã huỷ thao tác. Gửi ảnh mới để bắt đầu lại."
    )
    return ConversationHandler.END


# ═════════════════════════════════════════════
# STEP 1 — Photo received → ask engine
# ═════════════════════════════════════════════
async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # The batch collector (group -2) already buffered this photo. It will decide
    # after a short quiet gap whether this is a lone photo (→ ask for an engine)
    # or part of an album (→ pick an engine automatically). Prompting here as
    # well would show the engine keyboard twice for a single photo.
    batcher = _batch_handlers.get("batcher")
    if batcher is not None and batcher.pending_count(update.effective_user.id) > 0:
        return

    photo = update.message.photo[-1]          # largest available resolution
    context.user_data["pending_file_id"] = photo.file_id

    keyboard = []
    if PADDLE_ENABLED:
        keyboard.append([InlineKeyboardButton("🔵 Paddle OCR", callback_data=CB_PADDLE)])
    keyboard += [
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL}", callback_data=CB_GEMINI_1)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_2}", callback_data=CB_GEMINI_2)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_3}", callback_data=CB_GEMINI_3)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_4}", callback_data=CB_GEMINI_4)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_5}", callback_data=CB_GEMINI_5)]
    ]
    await update.message.reply_text(
        "🖼️ Ảnh đã nhận! Chọn engine OCR để xử lý:",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return SELECT_ENGINE


# ═════════════════════════════════════════════
# STEP 2 — Engine chosen → run OCR → show result + confirm buttons
# ═════════════════════════════════════════════
async def handle_engine_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    engine      = query.data
    file_id     = context.user_data.get("pending_file_id")
    if engine == CB_PADDLE:
        engine_name = "Paddle OCR"
        endpoint    = PADDLE_ENDPOINT
    else:
        model_index = 1
        model_name = GEMINI_MODEL
        if engine == CB_GEMINI_2:
            model_index = 2
            model_name = GEMINI_MODEL_2
        elif engine == CB_GEMINI_3:
            model_index = 3
            model_name = GEMINI_MODEL_3
        elif engine == CB_GEMINI_4:
            model_index = 4
            model_name = GEMINI_MODEL_4
        elif engine == CB_GEMINI_5:
            model_index = 5
            model_name = GEMINI_MODEL_5
        engine_name = f"Gemini {model_name}"
        endpoint    = f"{GEMINI_ENDPOINT}?model_index={model_index}"

    context.user_data["engine_name"] = engine_name

    await query.edit_message_text(
        f"⏳ Đang xử lý với *{engine_name}*...",
        parse_mode="Markdown",
    )

    try:
        # ── Download image from Telegram ──────────────
        telegram_file = await context.bot.get_file(file_id)
        image_bytes   = bytes(await telegram_file.download_as_bytearray())
        logging.info(f"Downloaded image ({len(image_bytes)} bytes) → {endpoint}")

        # ── POST to FastAPI OCR endpoint (async, non-blocking) ─────────
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                endpoint,
                files=[("files", ("image.jpg", image_bytes, "image/jpeg"))],
            )
        logging.info(f"API status: {response.status_code}")

        if response.status_code != 200:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=(
                    f"❌ API lỗi `{response.status_code}`:\n"
                    f"```\n{response.text[:400]}\n```"
                ),
                parse_mode="Markdown",
            )
            return ConversationHandler.END

        data            = response.json()
        results         = data.get("results", [])
        processing_time = data.get("processing_time", "?")

        if not results:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="⚠️ Không tìm thấy kết quả OCR trong phản hồi.",
            )
            return ConversationHandler.END

        # Store OCR result in user_data for the correction loop
        result        = results[0]
        kv            = dict(result.get("key_value", {}))
        markdown_text = result.get("markdown", "")

        # Load user configuration defaults
        user_id = update.effective_user.id
        load_user_config(user_id, context)

        # ── Apply Persistent Workshop Overwrite ───────
        ws = context.user_data.get("workshop") or get_user_workshop(user_id)
        if ws:
            keys_to_remove = []
            for k in kv:
                if k.lower().strip() in ["xưởng", "xuong", "xuong san xuat", "nha may", "xương"]:
                    keys_to_remove.append(k)
            for k in keys_to_remove:
                del kv[k]
            kv["Xưởng"] = ws
            logging.info(f"Overwrote workshop with value: {ws} for user {user_id}")

        # ── Apply Persistent Location Overwrite ────────
        pos = context.user_data.get("current_position") or get_user_location(user_id)
        if pos:
            keys_to_remove = []
            for k in kv:
                if k.lower().strip() in ["vị trí", "vi tri", "vitri", "vi tri ", "tri"]:
                    keys_to_remove.append(k)
            for k in keys_to_remove:
                del kv[k]
            kv["Vị trí"] = pos
            logging.info(f"Overwrote location with value: {pos} for user {user_id}")

        context.user_data["kv"]              = kv
        context.user_data["markdown_text"]   = markdown_text
        context.user_data["processing_time"] = processing_time

        # ── Status default ─────────────────────────────
        # The status picker used to be a mandatory step right after OCR, before
        # the operator could even see the extracted values. It was the only
        # state in this conversation that accepted *nothing but* its own
        # buttons: typing a status by hand matched no handler and fell through
        # to the global fallback ("Hãy gửi ảnh để bắt đầu"), losing the whole
        # OCR result. The picker still exists — it is the `status` field in the
        # correction loop, which is where the operator reviews the row anyway —
        # so the step is gone and a sensible default is filled in here.
        #
        # "Đang hoạt động" is what the multi-image flow already hardcodes, and
        # it is the value that needs no follow-up work on the machine.
        if not (kv.get("status") or "").strip():
            kv["status"] = DEFAULT_STATUS

        # ── Send formatted summary ─────────────────────
        formatted   = _format_result(kv, markdown_text, engine_name, processing_time)
        pretty_json = json.dumps(result, ensure_ascii=False, indent=2)
        if len(pretty_json) > 3000:
            pretty_json = pretty_json[:3000] + "\n... (truncated)"

        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=formatted,
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"🗂️ *Raw JSON:*\n```json\n{pretty_json}\n```",
            parse_mode="Markdown",
        )

        # Straight to confirmation: the status is already set and can still be
        # changed from "✏️ Sai, sửa lại" → ⚡ Trạng thái.
        confirm_kb = [[
            InlineKeyboardButton("✅ Đúng, lưu lại", callback_data=CB_CONFIRM_YES),
            InlineKeyboardButton("✏️ Sai, sửa lại",  callback_data=CB_CONFIRM_EDIT),
        ]]
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                "❓ *Thông tin trên có chính xác không?*\n\n"
                f"⚡ Trạng thái mặc định: *{DEFAULT_STATUS}* "
                "— bấm *Sai, sửa lại* nếu cần đổi."
            ),
            reply_markup=InlineKeyboardMarkup(confirm_kb),
            parse_mode="Markdown",
        )
        return CONFIRM_RESULT

    except httpx.TimeoutException:
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="❌ API timeout. Hãy thử lại sau.",
        )
        return ConversationHandler.END
    except Exception as e:
        logging.exception(e)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"❌ Lỗi không xác định:\n`{str(e)}`",
            parse_mode="Markdown",
        )
        return ConversationHandler.END


# ═════════════════════════════════════════════
# SAVE HELPERS — one place that knows the 3 outcomes
#
#   exception            -> ❌ "Lưu thất bại: <lý do>"
#   inserted == []       -> ⚠️ "Không có dòng nào được ghi (trùng mã)"
#   inserted non-empty   -> ✅ "Đã lưu n thiết bị"  (+ QR, best-effort)
#
# Every save call-site MUST go through here so the bot can never report a
# success that did not touch the sheet.
# ═════════════════════════════════════════════
async def _persist_and_report(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    ocr_results: list,
    source: str,
    force: bool = False,
) -> list:
    """Append records to Google Sheets and report the real outcome.

    Returns the list of Mã MMTB values that were actually written (empty when
    everything was a duplicate, or when the write failed).

    The row numbers are captured **here**, immediately after the append, and
    stashed in ``context.user_data["saved_rows"]``. ``_LAST_APPEND_ROWS`` is a
    module-level side channel that the next append overwrites, so a caller that
    awaits a slow Telegram upload before reading it would embed the label into
    whatever row was written *next* — which is exactly the "the previous
    machine's link turns into an image only when I save another one" symptom.
    """
    try:
        inserted = await sheet_service.append_results(ocr_results, source, force=force)
    except (SheetsUnavailableError, SheetsWriteError) as exc:
        logging.error(f"[{source}] Write failed: {exc}")
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Lưu vào Google Sheets thất bại</b>\n\n"
                f"<code>{html.escape(str(exc))}</code>\n\n"
                "Vui lòng thử lại hoặc báo quản trị viên kiểm tra quyền truy cập Sheet."
            ),
            parse_mode="HTML",
        )
        return []
    except Exception as exc:  # defensive: never leak a raw traceback to the user
        logging.exception(f"[{source}] Unexpected save error")
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Lưu vào Google Sheets thất bại</b>\n\n"
                f"<code>{html.escape(str(exc))}</code>"
            ),
            parse_mode="HTML",
        )
        return []

    # Capture the row *now*: the side channel is overwritten by the next append.
    context.user_data["saved_rows"] = _last_saved_row(inserted, {})

    if not inserted:
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "⚠️ <b>Không có dòng nào được ghi.</b>\n\n"
                f"Cả <b>{len(ocr_results)}</b> mã đã tồn tại trong Google Sheets (bị chặn trùng).\n\n"
                "💡 Dùng <code>/f &lt;mã&gt;</code> để xem hoặc sửa bản ghi cũ."
            ),
            parse_mode="HTML",
        )
        return []

    return inserted


def _last_saved_row(inserted: list, kv: dict) -> Optional[int]:
    """Row number of the record just written, or ``None`` when unknown.

    ``inserted`` is the list of codes the append really wrote, in order, and
    ``helpers.last_append_rows()`` gives the matching row numbers. A single
    record therefore maps to the last row of the batch. Anything ambiguous
    (several records, or a response without a usable range) returns ``None`` so
    the caller falls back to a code lookup instead of guessing.

    **Read this immediately after the append.** ``_LAST_APPEND_ROWS`` is a
    module-level side channel that the *next* append overwrites, so a caller
    that awaits anything slow (sending a document, for instance) before calling
    this would read the row of a later save and embed the label into the wrong
    machine. :func:`_persist_and_report` therefore captures the row before it
    returns, and callers pass that value through.
    """
    try:
        from app.helpers import last_append_rows

        rows = last_append_rows()
    except Exception:  # pragma: no cover - helpers always importable in practice
        return None

    if len(inserted or []) != 1 or len(rows) != 1:
        return None
    return rows[0]


async def _send_equipment_qr(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    kv: dict,
    bot_username: str = "",
    row_number: Optional[int] = None,
) -> bool:
    """Send the printable label (with QR) for one record, and store it in the sheet.

    Best-effort: never raises into the save flow. Falls back to the plain QR
    photo when the label cannot be rendered, so the operator always gets a code
    to stick on the machine.

    The same PNG is also uploaded to Drive and linked into the record's row, so
    the sheet shows the card itself instead of only the machine data. That step
    is independent: a Drive/Sheets failure is logged and the Telegram delivery
    still counts as success.

    ``row_number`` is the row the save just appended. Passing it is what keeps
    two untagged machines (both ``CHƯA CÓ MÃ``) from sharing one label image.
    """
    try:
        if not bot_username:
            bot_username = await qr_service.resolve_bot_username_async(context)

        result = label_service.format_equipment_label(kv, bot_username)
        if result:
            buffer, caption = result
            # Embed **before** the Telegram upload. `send_document` can take
            # several seconds on a slow connection, and the operator often saves
            # the next machine while it runs; embedding afterwards meant the
            # image landed in whatever row was written next, so the sheet showed
            # a plain link until the *following* save. Doing it first makes the
            # image appear as soon as the save returns.
            await _embed_label_in_sheet(kv, _label_png_bytes(buffer), row_number)
            await context.bot.send_document(
                chat_id=chat_id,
                document=buffer,
                filename=buffer.name,
                caption=caption,
                parse_mode="HTML",
            )
            return True

        # Label disabled/unavailable — fall back to the plain QR image.
        fallback = qr_service.format_equipment_qr(kv, bot_username)
        if not fallback:
            return False
        buffer, caption = fallback
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=buffer,
            caption=caption,
            parse_mode="HTML",
        )
        return True
    except Exception as exc:
        logging.warning(f"[LABEL] Could not send equipment label: {exc}")
        return False


def _label_png_bytes(buffer) -> bytes:
    """Read PNG bytes from a BytesIO without disturbing its current position."""
    try:
        return buffer.getvalue()
    except Exception:
        return b""


async def _embed_label_in_sheet(
    kv: dict, png_bytes: bytes, row_number: Optional[int] = None
) -> None:
    """Store the label image inside the record's own row.

    The service is an ordinary sync function, so it runs in a worker thread to
    keep the event loop responsive (the Apps Script round-trip can take a
    second or two).

    ``row_number`` is the row the save just appended. It matters for a machine
    with no plate: every untagged machine shares the code ``CHƯA CÓ MÃ``, so a
    lookup by code returns the *first* one and would overwrite that machine's
    image instead of this one's. When the row is unknown the lookup is used as
    a fallback, which is correct for a real ``B########`` code.

    Best-effort by contract: the row is already saved at this point, so nothing
    here may raise. ``LABEL_EMBED_IN_SHEET=false`` turns the feature off without
    touching any other behaviour.
    """
    if not png_bytes:
        return

    from bot.services import sheet_image_service

    if not sheet_image_service.EMBED_ENABLED:
        return

    # Read the code directly: `_get_kv` renders a missing value as "—", which is
    # truthy and would send a meaningless "—" to the lookup.
    code = (kv.get("Mã MMTB") or "").strip()

    try:
        if not row_number:
            # A lookup by code is only safe for a real, unique code. Every
            # untagged machine shares CHƯA CÓ MÃ, so the lookup would return the
            # *first* one and overwrite that machine's image. Without a row
            # number there is nothing safe to do, so skip instead of guessing.
            from app.helpers import is_dedup_exempt

            if not code or is_dedup_exempt(code):
                logging.warning(
                    f"[EMBED] No row number for '{code or '(no code)'}' and the "
                    f"code is not unique; image not embedded."
                )
                return
            found = await sheet_service.lookup_row_by_mmtb(code)
            row_number = (found or {}).get("row_index")

        if not row_number:
            logging.warning(
                f"[EMBED] Row for '{code or '(no code)'}' not found; image not embedded."
            )
            return

        status = await asyncio.to_thread(
            sheet_image_service.embed_label_image, png_bytes, row_number, code
        )
        logging.info(f"[EMBED] '{code or '(no code)'}' row {row_number}: {status}")
    except Exception as exc:
        logging.warning(f"[EMBED] Could not embed label for '{code}': {exc}")


async def _send_batch_qr(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    kv_list: list,
    bot_username: str = "",
) -> bool:
    """Send one grid QR photo for a batch. Best-effort: never raises."""
    records = [kv for kv in (kv_list or []) if kv]
    if not records:
        return False
    try:
        if not bot_username:
            bot_username = await qr_service.resolve_bot_username_async(context)
        result = qr_service.format_batch_qr(records, bot_username)
        if not result:
            return False
        buffer, caption = result
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=buffer,
            caption=caption,
            parse_mode="HTML",
        )
        return True
    except Exception as exc:
        logging.warning(f"[QR] Could not send batch QR: {exc}")
        return False



# ─────────────────────────────────────────────
# OCR validation & Save helpers
# ─────────────────────────────────────────────

#: Set once the operator has answered the NOTE question for the current record.
#: Without it the save would ask again after a duplicate warning round-trip.
_NOTE_ASKED = "note_asked"


async def _offer_note(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> int:
    """Ask whether this record needs a NOTE, then wait.

    **No longer part of the save flow.** NOTE is now a normal choice in the
    field menu (:func:`_show_field_picker`), so pressing "Lưu" writes the row
    immediately — an operator with nothing to say is never interrupted. This
    helper is kept (and still unit-tested) because it is the standalone
    "write a note" prompt the menu's NOTE button reuses.

    NOTE (column G) is optional by design: the operator ticks it only when the
    machine needs a remark. Skipping writes an **empty string**, not a placeholder,
    so the sheet stays clean and ``extract_row_data`` inserts nothing.

    Returns :data:`ENTER_NOTE` — the caller must not continue the save until the
    operator answers, otherwise the record would be written before the note.
    """
    context.user_data[_NOTE_ASKED] = True

    kv = context.user_data.get("kv", {})
    code = _get_kv(kv, "Mã MMTB") or "chưa có mã"
    # Read the note directly: `_get_kv` renders an empty value as "—", which
    # would make the prompt look like a note already exists.
    existing = (kv.get(NOTE_KEY) or "").strip()

    keyboard: List[List[InlineKeyboardButton]] = [
        [InlineKeyboardButton("📝 Ghi chú", callback_data=CB_NOTE_WRITE)],
        [InlineKeyboardButton("⏭️ Không ghi chú, lưu luôn", callback_data=CB_NOTE_SKIP)],
    ]
    if existing:
        # Only offer "clear" when there is something to clear.
        keyboard.insert(
            1,
            [InlineKeyboardButton("🗑️ Xóa ghi chú cũ", callback_data=CB_NOTE_CLEAR)],
        )

    text = (
        f"📝 <b>Ghi chú cho thiết bị</b> <code>{html.escape(code)}</code>\n\n"
        f"Hiện tại: <code>{html.escape(existing) if existing else '(trống)'}</code>\n\n"
        "Ghi chú là <b>tùy chọn</b> — bỏ qua thì cột <b>NOTE</b> để trống."
    )

    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )
    return ENTER_NOTE


def _note_answered(context: ContextTypes.DEFAULT_TYPE) -> bool:
    """True when this record's NOTE question has already been answered."""
    return bool(context.user_data.get(_NOTE_ASKED))


def _normalise_note(raw: str) -> str:
    """Collapse a typed note onto one line and cap its length.

    Sheets cells hold newlines fine, but a note is a short remark on a label
    row; collapsing keeps the sheet readable and stops a pasted paragraph from
    destroying the row height.
    """
    note = " ".join((raw or "").split())
    return note[:NOTE_MAX_LEN]


def _format_result_with_note(base_text: str, kv: dict) -> str:
    """Append the note to a confirmation card, when one was written.

    Reads ``kv`` directly instead of going through :func:`_get_kv`, which turns
    an empty value into ``—``. Printing "Ghi chú: —" would suggest a note
    exists, which is exactly the confusion the empty-string skip avoids.
    """
    note = (kv.get(NOTE_KEY) or "").strip()
    if not note:
        return base_text
    return f"{base_text}\n\n📝 <b>Ghi chú:</b> {html.escape(note)}"


async def _save_ocr_data(query, context, source: str, force_dup: bool = False):
    # Guard: prevent double-save if handler is somehow re-entered
    if context.user_data.get("sheets_saved"):
        await query.edit_message_text(
            "✅ Dữ liệu đã được lưu rồi. Gửi ảnh mới để tiếp tục."
        )
        context.user_data.clear()
        return ConversationHandler.END

    # NOTE (column G) is no longer a mandatory confirmation step: it is offered
    # as one more choice in the field menu (see :func:`_show_field_picker`), so
    # an operator with nothing to say just presses "Lưu". `kv[NOTE_KEY]` is left
    # exactly as loaded, and `extract_row_data` writes it as-is.
    await query.edit_message_text(
        "💾 *Đang lưu dữ liệu vào Google Sheets...*",
        parse_mode="Markdown",
    )
    logging.info(f"[BOT] Saving to Google Sheets triggered from {source}")

    kv = context.user_data["kv"]
    ocr_result = OCRResult(
        markdown=context.user_data.get("markdown_text", ""),
        key_value=kv,
    )

    chat_id = query.message.chat_id
    inserted = await _persist_and_report(
        context, chat_id, [ocr_result], source, force=force_dup
    )

    if inserted:
        context.user_data["sheets_saved"] = True
        logging.info("Machine saved successfully")

        # A NOTE typed as plain text is replayed through a shim that carries
        # from_user; read it defensively so a save that already succeeded is
        # never reported as a failure just because the caller shape differed.
        from_user = getattr(query, "from_user", None)
        user_id = getattr(from_user, "id", 0)
        current_pos = context.user_data.get("current_position") or (
            get_user_location(user_id) if user_id else None
        )
        reply_markup = get_position_adjustment_keyboard(current_pos) if current_pos else None

        if force_dup:
            msg_text = "✅ Đã lưu thông tin thiết bị thành công.\n\n(Lưu ý: Mã MMTB này đã tồn tại trong Google Sheet.)"
        else:
            msg_text = "✅ Đã lưu thông tin thiết bị thành công."

        msg_text += (
            "\n\n💡 <b>Nhắc nhở:</b> Đừng quên kiểm tra và cập nhật vị trí mặc định của bạn bằng lệnh <code>/l [vị_trí]</code> (nếu cần thiết) khi đổi khu vực nhé!\n\n"
            "Gửi ảnh mới để tiếp tục."
        )

        await context.bot.send_message(
            chat_id=chat_id,
            text=msg_text,
            reply_markup=reply_markup,
            parse_mode="HTML",
        )

        # QR last, best-effort: a broken QR must never break the save flow.
        # The row the batch just landed in was captured by `_persist_and_report`
        # *before* this slow upload, so an untagged machine's label goes into
        # its own row even if another save lands in the meantime.
        await _send_equipment_qr(
            context, chat_id, kv, row_number=context.user_data.get("saved_rows")
        )

    context.user_data.clear()
    return ConversationHandler.END


# ─────────────────────────────────────────────
# NOTE step handlers (callback + typed text)
# ─────────────────────────────────────────────
async def handle_note_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Answer the NOTE question: write one, clear the old one, or skip.

    The note is stored under :data:`NOTE_KEY`; ``extract_row_data`` puts that
    straight into column G. Skipping stores an empty string so the cell is
    genuinely blank rather than holding a placeholder that looks like data.
    """
    query = update.callback_query
    await query.answer()

    data = query.data or ""

    if data == CB_NOTE_WRITE:
        await query.edit_message_text(
            "📝 <b>Nhập nội dung ghi chú</b>\n\n"
            "Gửi tin nhắn chứa ghi chú cho thiết bị này.\n"
            "Gửi <code>-</code> để để trống.",
            parse_mode="HTML",
        )
        return ENTER_NOTE

    if data in NOTE_PRESETS:
        # One-tap notes: store the canned phrase and report it, then go back to
        # wherever the operator came from (menu or save).
        phrase = NOTE_PRESETS[data]
        context.user_data.setdefault("kv", {})[NOTE_KEY] = phrase
        _mark_edited(context, NOTE_KEY)
        await query.edit_message_text(
            f"✔️ Đã ghi chú: <code>{html.escape(phrase)}</code>",
            parse_mode="HTML",
        )
        return await _after_note_answered(context, query)

    if data == CB_NOTE_CLEAR:
        context.user_data.setdefault("kv", {})[NOTE_KEY] = ""
        _mark_edited(context, NOTE_KEY)
        await query.edit_message_text(
            "🗑️ Đã xóa ghi chú — cột <b>NOTE</b> sẽ để trống.",
            parse_mode="HTML",
        )
        return await _after_note_answered(context, query)

    if data == CB_NOTE_SKIP:
        context.user_data.setdefault("kv", {})[NOTE_KEY] = ""
        await query.edit_message_text(
            "⏭️ Không ghi chú — cột <b>NOTE</b> để trống.",
            parse_mode="HTML",
        )
        return await _after_note_answered(context, query)

    # Unknown/expired button: fall through to the save so the operator is never
    # stuck on a dead keyboard.
    return await _after_note_answered(context, query)


async def _after_note_answered(context, query):
    """Return to the menu when NOTE was opened from it, else resume the save.

    Without this split, clearing a note from the *menu* would save the whole
    record — the menu exists precisely so the operator can keep editing.
    """
    if context.user_data.get("picker_index") is not None:
        return await _back_to_picker(context, query.message.chat_id)
    return await _resume_save_after_note(context, query)


async def _store_note_and_return(
    update,
    context: ContextTypes.DEFAULT_TYPE,
    raw: str,
    *,
    return_to_picker: bool,
):
    """Store a typed NOTE and decide what happens next.

    ``return_to_picker=False`` is the save path: the conversational save was
    paused for the note, so it resumes and writes the row.
    ``return_to_picker=True`` is the menu path: the operator picked NOTE from
    the field menu, so we go back there instead of saving a row they may still
    be editing.

    ``-`` always means "leave the cell blank".
    """
    kv = context.user_data.setdefault("kv", {})

    if raw == "-":
        kv[NOTE_KEY] = ""
        note = "↩️ Để trống ghi chú."
    else:
        value = _normalise_note(raw)
        kv[NOTE_KEY] = value
        note = f"✔️ Đã ghi chú: <code>{html.escape(value)}</code>"

    context.user_data["kv"] = kv
    _mark_edited(context, NOTE_KEY)
    await update.message.reply_text(note, parse_mode="HTML")

    if return_to_picker:
        return await _back_to_picker(context, update.message.chat_id, note)

    return await _resume_save_after_note(context, update, message=update.message)


async def handle_note_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Store the typed note and continue the flow that asked for it.

    Two flows reach this handler and they must not be conflated:

    * **field menu** (``picker_index`` is set) — the operator is editing a row
      they already opened with ``/f``; typing a note must return to the menu so
      they can keep editing, exactly like the other fields.
    * **save path** (no ``picker_index``) — the conversational save was paused
      for the note, so it resumes and writes the row.

    Reading the flag here (instead of hard-coding ``False``) is what makes
    "sửa ghi chú ở đầu" and "sửa ghi chú ở cuối" behave the same.
    """
    raw = (update.message.text or "").strip()
    return_to_picker = context.user_data.get("picker_index") is not None
    return await _store_note_and_return(
        update, context, raw, return_to_picker=return_to_picker
    )


async def _resume_save_after_note(context, query_or_update, message=None):
    """Continue the save that was paused to ask about the NOTE."""
    source = context.user_data.get("note_source") or "TELEGRAM_CORRECTED_CONFIRM"
    force_dup = bool(context.user_data.pop("force_dup", False))

    # A typed note arrives as a new message and has no callback query, so the
    # helpers below get a shim exposing the same ``.message`` / ``.from_user`` /
    # ``.edit_message_text`` shape instead of a duplicated code path.
    target = message if message is not None else query_or_update.message
    context.user_data[_NOTE_ASKED] = True

    # Carry the operator through: `_save_ocr_data` needs `from_user.id`, and a
    # text update exposes it as `.effective_user` while a callback query exposes
    # it as `.from_user`.
    from_user = (
        getattr(query_or_update, "from_user", None)
        or getattr(query_or_update, "effective_user", None)
        or getattr(target, "from_user", None)
    )

    proxy_query = _MessageShim(target, from_user=from_user)


    # If the operator already chose "vẫn lưu" on the duplicate warning, going
    # through the duplicate check again would warn them a second time about the
    # same row. Resume the write directly instead.
    if force_dup:
        return await _save_ocr_data(proxy_query, context, source, force_dup=True)

    # Re-run the pre-save checks with the note already in `kv`, so the operator
    # can still cancel at the duplicate warning before anything is written.
    warn_state = await _do_mmtb_validation_check(proxy_query, context, source)
    if warn_state is not None:
        return warn_state

    return await _run_duplication_check_and_save(proxy_query, context, source)


class _MessageShim:
    """Minimal stand-in for a callback query holding only ``.message``.

    The validation/save helpers expect a ``CallbackQuery`` so they can call
    ``query.edit_message_text``, read ``query.message.chat_id`` **and**
    ``query.from_user.id`` (used for per-user location defaults). A note typed
    as plain text has no callback query, so this adapts the message without
    duplicating those helpers.
    """

    def __init__(self, message, from_user=None):
        self.message = message
        # ``_save_ocr_data`` reads ``query.from_user.id`` to look up the
        # operator's default position. Borrow it from the chat when no explicit
        # user was passed, and fall back to a stub so a missing user can never
        # turn a successful save into an AttributeError.
        self.from_user = from_user or getattr(message, "from_user", None) or _AnonymousUser()

    async def edit_message_text(self, *args, **kwargs):
        # The save flow only needs the *chat*; sending a fresh message keeps
        # behaviour identical from the operator's point of view.
        return await self.message.reply_text(*args, **kwargs)


class _AnonymousUser:
    """Placeholder for ``from_user`` when the origin is not a real user.

    Only ``.id`` is ever read (to look up a saved default position). ``0`` means
    "no user", so the lookup returns nothing instead of raising.
    """

    id = 0


async def _do_mmtb_validation_check(query, context, source: str) -> Optional[int]:
    """
    Checks if Mã MMTB is valid.
    If not valid, edits message to show warning and returns MMTB_WARN.
    Otherwise returns None.
    """
    kv = context.user_data.setdefault("kv", {})
    mmtb = (kv.get("Mã MMTB") or "").strip()
    if not mmtb:
        # `_get_kv` renders an empty value as "—"; read the raw dict so a blocked
        # machine is recognised as *blank*, not as the literal dash.
        mmtb = _get_kv(kv, "Mã MMTB").strip()

    # A machine with no asset plate is a normal case on the shop floor (the
    # plate is missing or unreadable). Instead of blocking the save with a
    # warning, write the sheet's own "no code" phrase so the row is still
    # saved and still findable. The operator can fill the real code in later
    # with /sua once the plate is found.
    if is_blank_mmtb(mmtb):
        kv["Mã MMTB"] = NO_CODE_PLACEHOLDER
        _mark_edited(context, "Mã MMTB")
        context.user_data["kv"] = kv
        logging.info(
            f"[MMTB_VALIDATION] Blank code — saved as '{NO_CODE_PLACEHOLDER}' "
            f"source={source} user_id={query.from_user.id}"
        )
        return None

    if validate_mmtb(mmtb):
        return None
        
    user_id = query.from_user.id
    logging.warning(
        f"[MMTB_VALIDATION] Invalid code '{mmtb}' — source={source} user_id={user_id}"
    )
    
    context.user_data["mmtb_warn_source"] = source
    
    warning_text = (
        f"⚠️ <b>Mã MMTB có thể không hợp lệ:</b>\n\n"
        f"Giá trị hiện tại: <code>{html.escape(mmtb) if mmtb else '(Trống)'}</code>\n"
        f"Định dạng mong đợi: <code>B########</code> (Ví dụ: <code>B22400711</code>)\n\n"
        f"Bạn muốn làm gì?"
    )

    # Three ways out, because the three situations are genuinely different:
    # the OCR misread a real plate (fix it), the plate is there but unreadable
    # (keep what was read), or the machine has no plate at all (leave it blank).
    keyboard = [
        [
            InlineKeyboardButton("✏️ Sửa mã MMTB", callback_data=CB_MMTB_EDIT),
            InlineKeyboardButton("⏭️ Vẫn lưu", callback_data=CB_MMTB_FORCE_SAVE),
        ],
        [
            InlineKeyboardButton(
                f"⛔ Để trống ({NO_CODE_PLACEHOLDER})", callback_data=CB_MMTB_BLANK
            ),
        ],
    ]
    
    await query.edit_message_text(
        text=warning_text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML",
    )
    return MMTB_WARN


async def handle_mmtb_warn_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    data = query.data
    source = context.user_data.get("mmtb_warn_source", "TELEGRAM_CONFIRM")
    
    if data == CB_MMTB_FORCE_SAVE:
        user_id = query.from_user.id
        kv = context.user_data.get("kv", {})
        mmtb = _get_kv(kv, "Mã MMTB")
        logging.warning(
            f"[MMTB_VALIDATION] User force-saved invalid code '{mmtb}' — source={source} user_id={user_id}"
        )
        return await _run_duplication_check_and_save(query, context, source)
        
    elif data == CB_MMTB_BLANK:
        # The machine has no plate at all. Write the sheet's own "no code"
        # phrase and carry on saving — the operator should not have to invent
        # a code for a machine that simply has none.
        kv = context.user_data.setdefault("kv", {})
        kv["Mã MMTB"] = NO_CODE_PLACEHOLDER
        context.user_data["kv"] = kv
        _mark_edited(context, "Mã MMTB")
        logging.info(
            f"[MMTB_VALIDATION] User chose blank → '{NO_CODE_PLACEHOLDER}' "
            f"— source={source} user_id={query.from_user.id}"
        )
        await query.edit_message_text(
            f"⛔ Đã chọn để trống — sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>.",
            parse_mode="HTML",
        )
        return await _run_duplication_check_and_save(query, context, source)

    elif data == CB_MMTB_EDIT:
        context.user_data["field_index"] = 1
        context.user_data["mmtb_single_edit"] = True
        
        await query.edit_message_text(
            "✏️ *Sửa mã MMTB...*\n\n"
            "Nhập giá trị mới hoặc chọn:",
            parse_mode="Markdown",
        )
        return await _ask_next_field(context, query.message.chat_id)


async def _run_duplication_check_and_save(query, context, source: str, force_dup: bool = False):
    kv = context.user_data.get("kv", {})
    machine_code = _get_kv(kv, "Mã MMTB").strip()

    # Remember which flow is saving: the NOTE step resumes through this source.
    context.user_data["note_source"] = source

    logging.info(f"User requested save for machine code: {machine_code}")

    # Immediately reply with the loading message
    await query.edit_message_text(
        "⏳ Xin vui lòng đợi, để mình kiểm tra xem thông tin có bị trùng lặp không nhé!"
    )
    logging.info("Duplication check started")

    try:
        is_duplicate = await duplicate_service.check_duplication_code(machine_code)
        if not is_duplicate:
            logging.info("Duplicate not found")
            return await _save_ocr_data(query, context, source, force_dup=force_dup)
        else:
            logging.info("Duplicate found")
            warning_text = (
                "⚠️ Mình đã tìm thấy thiết bị có cùng Mã MMTB trong Google Sheet.\n\n"
                "Điều này có thể tạo ra dữ liệu trùng lặp.\n\n"
                "Bạn vẫn muốn lưu thiết bị này chứ?"
            )
            keyboard = [
                [
                    InlineKeyboardButton("✅ Vẫn lưu", callback_data=CB_DUP_FORCE_SAVE),
                    InlineKeyboardButton("❌ Hủy", callback_data=CB_DUP_CANCEL),
                ]
            ]
            context.user_data["dup_warn_source"] = source
            
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=warning_text,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            return DUP_WARN

    except Exception as e:
        logging.exception(f"Error checking duplicate equipment code: {machine_code}")
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                "❌ Không thể kiểm tra dữ liệu trên Google Sheet.\n\n"
                "Vui lòng thử lại sau."
            )
        )
        context.user_data.clear()
        return ConversationHandler.END


async def handle_dup_warn_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data
    source = context.user_data.get("dup_warn_source", "TELEGRAM_CONFIRM")

    if data == CB_DUP_FORCE_SAVE:
        logging.info("User selected Force Save")
        return await _save_ocr_data(query, context, source, force_dup=True)

    elif data == CB_DUP_CANCEL:
        logging.info("User cancelled save")
        await query.edit_message_text(
            "❌ Đã hủy thao tác lưu.\n\n"
            "Không có dữ liệu nào được thêm vào Google Sheet."
        )
        context.user_data.clear()
        return ConversationHandler.END


# ═════════════════════════════════════════════
# STEP 3 — Confirmation response
# ═════════════════════════════════════════════
async def handle_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_CONFIRM_YES:
        # Check validation
        warn_state = await _do_mmtb_validation_check(query, context, "TELEGRAM_CONFIRM")
        if warn_state is not None:
            return warn_state

        return await _run_duplication_check_and_save(query, context, "TELEGRAM_CONFIRM")

    # ── CB_CONFIRM_EDIT: start field-by-field correction ──
    await query.edit_message_text(
        "✏️ *Bắt đầu sửa thông tin...*\n\n"
        "Nhập giá trị mới hoặc bấm nút *Giữ nguyên* để giữ giá trị cũ.",
        parse_mode="Markdown",
    )
    context.user_data["field_index"] = 0
    return await _ask_next_field(context, query.message.chat_id)


# ─────────────────────────────────────────────
# Helper: send prompt for the current field
# ─────────────────────────────────────────────
# ─────────────────────────────────────────────
# Machine-name templates (template tab, then the equipment sheet)
# ─────────────────────────────────────────────
#: ``user_data`` key holding the resolved suggestion list for this conversation.
#:
#: The callback carries only an index (Telegram caps ``callback_data`` at 64
#: bytes, far too small for a Vietnamese machine name), so the list has to be
#: kept here to resolve it. It is per-conversation on purpose: the sheet may
#: change between two `/n` runs and a stale list would offer a deleted name.
NAME_SUGGESTIONS_KEY = "name_suggestions"


async def _load_name_suggestions(context: ContextTypes.DEFAULT_TYPE) -> list:
    """Machine-name templates, most useful first; ``[]`` on any failure.

    Two sources, in order:

    1. The hand-maintained template tab (``Danh sách các mẫu máy``), read once
       and cached in RAM — showing the list costs nothing after the first call.
    2. The names already in the equipment sheet, ranked by how often they are
       used. This is the fallback for a sheet that has no template tab yet, and
       it is what the feature did before the tab existed.

    Cached for the conversation so the fallback sheet read happens once per
    ``/n`` run rather than once per field prompt. A read failure is logged and
    swallowed: the operator must still be able to type the name by hand.
    """
    cached = context.user_data.get(NAME_SUGGESTIONS_KEY)
    if cached is not None:
        return cached

    from bot.services import name_suggestion_service, top_names_service

    suggestions = []
    try:
        suggestions = top_names_service.load_cached()
    except Exception as exc:
        logging.warning(f"[NAME_SUGGEST] Could not read the template tab: {exc}")

    if not suggestions:
        try:
            records = await sheet_service.list_equipment()
            suggestions = name_suggestion_service.collect_name_suggestions(records)
        except Exception as exc:
            logging.warning(f"[NAME_SUGGEST] Could not read the sheet: {exc}")
            suggestions = []

    context.user_data[NAME_SUGGESTIONS_KEY] = suggestions
    return suggestions


def _name_suggestion_rows(suggestions: list) -> list:
    """Inline-keyboard rows for the suggestions, as Telegram buttons."""
    from bot.services import name_suggestion_service

    return [
        [InlineKeyboardButton(label, callback_data=data) for label, data in row]
        for row in name_suggestion_service.build_name_keyboard(suggestions)
    ]


async def handle_name_suggestion_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """Apply a suggested machine name, or fall back to typing one.

    Registered in both ``EDIT_FIELD`` and ``EDIT_PICK``: the prompt is shown from
    both states, and a callback with no handler in the current state is dropped
    by Telegram silently (200 OK, nothing happens, nothing logged).
    """
    from bot.services import name_suggestion_service

    query = update.callback_query
    await query.answer()

    kind, index = name_suggestion_service.parse_name_target(query.data or "")

    if kind == "new":
        await query.edit_message_text(
            "✏️ <b>Nhập tên thiết bị</b>\n\nGửi tin nhắn chứa tên máy.",
            parse_mode="HTML",
        )
        return EDIT_FIELD

    suggestion = name_suggestion_service.resolve_suggestion(
        context.user_data.get(NAME_SUGGESTIONS_KEY), index
    )
    if suggestion is None:
        # Stale button (the list was rebuilt) — re-ask instead of crashing.
        logging.info(f"[NAME_SUGGEST] Ignoring stale callback: {query.data!r}")
        await query.edit_message_text(
            "⚠️ Danh sách gợi ý đã cũ. Vui lòng nhập tên máy bằng tay.",
            parse_mode="HTML",
        )
        return EDIT_FIELD

    name = suggestion["name"]
    kv = context.user_data.setdefault("kv", {})
    kv["machine_name"] = name
    context.user_data["kv"] = kv
    _mark_edited(context, "machine_name")

    # Prefill the fields that come with the template. Only Model: Mã MMTB and
    # Vị trí are unique to each physical machine, and Xưởng is chosen per
    # machine too, so filling them from a template would be wrong more often
    # than right.
    #
    # A field the operator already typed is never overwritten — the template is
    # a starting point, not an authority.
    filled = []
    model = (suggestion.get("model") or "").strip()
    if model and not (kv.get("Model") or "").strip():
        kv["Model"] = model
        # Without this the column is not in `edited_keys`, so the sheet update
        # would skip it and the prefilled model would silently not be saved.
        _mark_edited(context, "Model")
        filled.append(f"Model: <code>{html.escape(model)}</code>")

    note = f"✔️ Đã chọn tên: <code>{html.escape(name)}</code>"
    if filled:
        note += "\n📦 Điền sẵn " + " · ".join(filled)
    await query.edit_message_text(note, parse_mode="HTML")

    # Return to wherever the operator came from: the menu if they jumped here
    # from it, otherwise the next field in the sequential loop.
    if context.user_data.get("picker_index") is not None:
        return await _back_to_picker(context, query.message.chat_id, note)

    context.user_data["field_index"] = context.user_data.get("field_index", 0) + 1
    return await _ask_next_field(context, query.message.chat_id)


async def _ask_next_field(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    idx = context.user_data["field_index"]
    kv  = context.user_data["kv"]

    # The "pick another field" shortcut is offered everywhere except the
    # single-field MMTB fix (that flow must stay on one field by design).
    picker_allowed = not context.user_data.get("mmtb_single_edit")

    if idx >= len(FIELDS):
        # All fields processed → show corrected summary
        return await _show_correction_summary(context, chat_id)

    label, key = FIELDS[idx]
    current    = _get_kv(kv, key)
    progress   = f"{idx + 1}/{len(FIELDS)}"

    if key == "status":
        keyboard = status_keyboard()
        keyboard.append(
            [
                InlineKeyboardButton("↩️ Giữ nguyên", callback_data="status:keep"),
                InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip"),
            ]
        )
        if picker_allowed:
            keyboard += _picker_shortcut_row()
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"📝 <b>({progress}) {label}</b>\n\n"
                f"Hiện tại: <code>{html.escape(current)}</code>\n\n"
                "Chọn trạng thái mới:"
            ),
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )
    else:
        keyboard = [[
            InlineKeyboardButton("↩️ Giữ nguyên", callback_data="edit:keep"),
            InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip"),
        ]]
        # "Không có thông tin" — clear the field on purpose. OCR sometimes reads
        # a value that is not on the plate at all, and the operator needs a way
        # to say "this field is genuinely unknown" instead of keeping a wrong
        # value or retyping the row later.
        #
        # Mã MMTB is labelled for what it really does: it writes the sheet's own
        # "no code" phrase, not an empty cell. One button, one meaning — the
        # separate ⛔ button that used to sit above this one is gone, because
        # two buttons writing CHƯA CÓ MÃ is worse than one.
        if key in CLEARABLE_FIELDS:
            clear_label = (
                f"⛔ Máy không có tem ({NO_CODE_PLACEHOLDER})"
                if key == "Mã MMTB"
                else "🚫 Không có thông tin"
            )
            keyboard.append(
                [InlineKeyboardButton(clear_label, callback_data=CB_FIELD_CLEAR)]
            )
        if picker_allowed:
            keyboard += _picker_shortcut_row()

        # Machine name: offer the names already in the sheet. Two machines of
        # the same model are entered back to back, and the second one usually
        # has no plate left — retyping a long Vietnamese name on a phone is
        # slow and invites a typo that splits one machine type into two.
        suggestions = []
        if key == "machine_name":
            suggestions = await _load_name_suggestions(context)
            if suggestions:
                keyboard = _name_suggestion_rows(suggestions) + keyboard

        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"📝 <b>({progress}) {label}</b>\n\n"
                f"Hiện tại: <code>{html.escape(current)}</code>\n\n"
                + (
                    "Bấm một tên có sẵn bên dưới, hoặc nhập tên mới:"
                    if suggestions
                    else "Nhập giá trị mới, hoặc bấm nút để giữ nguyên:"
                )
            ),
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )
    return EDIT_FIELD


# ─────────────────────────────────────────────
# Field-picker menu — jump straight to the field you want to fix
#
# The sequential loop above asks for all six fields in order, which is right
# during OCR review but wrong when you already know which value is wrong: you
# had to press "skip" for every preceding field. The picker shows all six at
# once and jumps to the chosen one.
# ─────────────────────────────────────────────
def _field_slot(key: str) -> int:
    """Index of ``key`` inside :data:`FIELDS`, or -1."""
    return _picker.field_slot(FIELDS, key)


#: Fields the **menu** offers. NOTE is appended because the operator may want to
#: write or clear it there, but it is absent from :data:`FIELDS` so the
#: sequential OCR review never stops to ask for one.
PICKER_FIELDS = FIELDS + [(NOTE_LABEL, NOTE_KEY)]


def _picker_slot_key(idx: int) -> Optional[str]:
    """``kv`` key behind a ``pick:<idx>`` slot, or ``None`` when out of range."""
    if not isinstance(idx, int) or not 0 <= idx < len(PICKER_FIELDS):
        return None
    return PICKER_FIELDS[idx][1]


def _picker_slot_label(idx: int) -> str:
    if not isinstance(idx, int) or not 0 <= idx < len(PICKER_FIELDS):
        return ""
    return PICKER_FIELDS[idx][0]


def _short_value(value: str, limit: int = 22) -> str:
    """Trim a value for a button label (Telegram caps labels at 64 bytes)."""
    return _picker.short_value(value, limit)


def _picker_shortcut_row():
    """One row offering the field menu from inside the sequential loop."""
    return [
        [
            InlineKeyboardButton(label, callback_data=data)
            for label, data in _picker.picker_shortcut_row()
        ]
    ]


def _picker_markup(kv: dict) -> InlineKeyboardMarkup:
    """One button per field (showing its current value), then Done / Restart."""
    rows = _picker.picker_rows(FIELDS, kv, lambda key: _get_kv(kv, key))

    # NOTE (column G) is offered as one more row so the operator can add or
    # clear it on demand instead of being interrupted by a prompt on every save.
    # The value comes from `kv` directly: `_get_kv` renders an empty value as
    # "—", which would look like a note already exists.
    note_value = (kv.get(NOTE_KEY) or "").strip()
    rows.insert(
        len(FIELDS),
        [
            (
                _picker.truncate_label(
                    f"{NOTE_LABEL}: {_short_value(note_value)}"
                ),
                f"{_picker.CB_PICK_PREFIX}{len(FIELDS)}",
            )
        ],
    )

    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(label, callback_data=data) for label, data in row]
            for row in rows
        ]
    )


async def _show_field_picker(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    *,
    edit_message=None,
    note: str = "",
):
    """Render the field menu; ``edit_message`` rewrites an existing message."""
    kv = context.user_data.get("kv", {})
    text = (
        "✏️ <b>Chọn thông tin cần sửa</b>\n\n"
        "Bấm vào trường muốn sửa — không cần đi qua các trường khác.\n"
        "Sửa xong, bấm <b>✅ Xong, lưu lại</b>."
    )
    if note:
        text = f"{note}\n\n{text}"

    markup = _picker_markup(kv)
    if edit_message is not None:
        await edit_message(text=text, reply_markup=markup, parse_mode="HTML")
    else:
        await context.bot.send_message(
            chat_id=chat_id, text=text, reply_markup=markup, parse_mode="HTML"
        )
    return EDIT_PICK


async def _prompt_field(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, idx: int, edit_message=None
) -> int:
    """Ask for one field's value, remembering which slot to return to.

    Unlike :func:`_ask_next_field` this does not advance a cursor: once the
    value is answered the flow returns to the field menu.
    """
    if not isinstance(idx, int) or not 0 <= idx < len(PICKER_FIELDS):
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
        )
        return EDIT_FIELD

    # Read the label/key from the menu's own list: NOTE only exists there.
    label, key = PICKER_FIELDS[idx]
    current = html.escape(_get_kv(context.user_data.get("kv", {}), key))
    # The menu is the source of truth for which field is being answered.
    # `field_index` is the sequential cursor and is stale when the operator
    # jumped here from the menu -- reading it wrote the chosen status into
    # whatever field the cursor happened to point at.
    context.user_data["picker_index"] = idx
    context.user_data["field_index"] = idx

    # NOTE is free text with its own state, so it is asked through the NOTE
    # prompt (which knows how to clear it) instead of the generic field prompt.
    if _picker_slot_key(idx) == NOTE_KEY:
        current_note = (context.user_data.get("kv", {}).get(NOTE_KEY) or "").strip()
        # Three one-tap answers cover the cases the shop floor reports, so the
        # operator usually does not have to type on a phone at all; "Nhập ghi
        # chú khác" is the free-text escape hatch.
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("⛔ Không mã", callback_data=CB_NOTE_NO_CODE),
                    InlineKeyboardButton("⏸️ Dừng chờ kế hoạch", callback_data=CB_NOTE_ON_HOLD),
                ],
                [InlineKeyboardButton("🔁 Kiểm tra lại", callback_data=CB_NOTE_REINSPECT)],
                [InlineKeyboardButton("📝 Nhập ghi chú khác", callback_data=CB_NOTE_WRITE)],
                [InlineKeyboardButton("🗑️ Xóa ghi chú", callback_data=CB_NOTE_CLEAR)],
                # `pick:menu` returns to the list *without* saving; `pick:done`
                # would jump straight to the save summary, which is not what
                # "quay lại danh sách" means when the operator changed their
                # mind about editing this field at all.
                [InlineKeyboardButton("↩️ Quay lại danh sách", callback_data=CB_PICK_MENU)],
            ]
        )
        text = (
            f"{NOTE_LABEL}\n\n"
            f"Hiện tại: <code>{html.escape(current_note) if current_note else '(trống)'}</code>\n\n"
            "Chọn nhanh một ghi chú bên dưới, hoặc bấm "
            "<b>📝 Nhập ghi chú khác</b> để tự viết.\n"
            "Ghi chú là <b>tùy chọn</b> — bỏ trống thì cột NOTE để nguyên."
        )
        if edit_message is not None:
            await edit_message(text=text, reply_markup=keyboard, parse_mode="HTML")
        else:
            await context.bot.send_message(
                chat_id=chat_id, text=text, reply_markup=keyboard, parse_mode="HTML"
            )
        return EDIT_PICK

    text = f"📝 <b>{label}</b>\n\nHiện tại: <code>{current}</code>\n\nNhập giá trị mới:"

    if key == "status":
        keyboard = status_keyboard()
        keyboard.append(
            [InlineKeyboardButton("↩️ Quay lại danh sách", callback_data=CB_PICK_MENU)]
        )
        markup = InlineKeyboardMarkup(keyboard)
    else:
        rows = []
        # Machine name: offer the names already in the sheet, so a second
        # machine of the same model is one tap instead of a retyped name.
        if key == "machine_name":
            suggestions = await _load_name_suggestions(context)
            if suggestions:
                rows += _name_suggestion_rows(suggestions)
                text = (
                    f"📝 <b>{label}</b>\n\nHiện tại: <code>{current}</code>\n\n"
                    "Bấm một tên có sẵn bên dưới, hoặc nhập tên mới:"
                )
        rows.append(
            [InlineKeyboardButton("↩️ Quay lại danh sách", callback_data=CB_PICK_MENU)]
        )
        # Same "genuinely unknown" escape hatch as the sequential prompt.
        #
        # Mã MMTB gets the sheet's own phrase rather than an empty cell, so the
        # button is labelled for what it really does. It is offered here even in
        # the /n flow: the sequential prompt hides it because the ⛔ button
        # already covers that case, but the field menu has no ⛔ button, and
        # without this the operator had no way to turn a misread code into
        # CHƯA CÓ MÃ without walking to the end of the flow.
        if key in CLEARABLE_FIELDS:
            clear_label = (
                f"⛔ Máy không có tem ({NO_CODE_PLACEHOLDER})"
                if key == "Mã MMTB"
                else "🚫 Không có thông tin"
            )
            rows.insert(
                len(rows) - 1,
                [InlineKeyboardButton(clear_label, callback_data=CB_FIELD_CLEAR)],
            )
        markup = InlineKeyboardMarkup(rows)

    if edit_message is not None:
        await edit_message(text=text, reply_markup=markup, parse_mode="HTML")
    else:
        await context.bot.send_message(
            chat_id=chat_id, text=text, reply_markup=markup, parse_mode="HTML"
        )
    return EDIT_FIELD


async def handle_pick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the field menu: jump to a field, finish, or restart."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""
    kind, idx = _picker.parse_pick_target(data)

    if kind == "done":
        # "Xong, lưu lại" must always go straight to the summary. Previously it
        # fell through to the sequential loop when no field was open, so the
        # user had to skip all six fields before the save button appeared.
        context.user_data.pop("picker_index", None)
        return await _show_correction_summary(context, query.message.chat_id)

    if kind == "restart":
        context.user_data.pop("picker_index", None)
        context.user_data["field_index"] = 0
        # Stay in the menu: "sửa từ đầu" in a menu-driven flow means starting
        # over from the list, not being marched through every field again.
        await query.edit_message_text(
            "🔁 <b>Sửa lại từ đầu.</b> Chọn trường cần sửa:",
            parse_mode="HTML",
        )
        return await _show_field_picker(context, query.message.chat_id)

    if kind == "menu":
        # Back to the list without saving. `picker_index` must be cleared, or
        # the next typed value would be written into the field the operator
        # just abandoned.
        context.user_data.pop("picker_index", None)
        return await _show_field_picker(
            context, query.message.chat_id, edit_message=query.edit_message_text
        )

    if kind != "field" or not 0 <= idx < len(PICKER_FIELDS):
        # Stale button (field list changed) — show the menu again rather than crash.
        logging.info(f"[PICKER] Ignoring unknown callback data: {data!r}")
        return await _show_field_picker(
            context, query.message.chat_id, edit_message=query.edit_message_text
        )

    return await _prompt_field(
        context, query.message.chat_id, idx, edit_message=query.edit_message_text
    )


async def _back_to_picker(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, note: str = ""
) -> int:
    """Return to the field menu after a value was applied."""
    context.user_data.pop("picker_index", None)
    context.user_data.pop("mmtb_single_edit", None)
    return await _show_field_picker(context, chat_id, note=note)


# ═════════════════════════════════════════════
# STEP 4 — Receive text input for each field
# ═════════════════════════════════════════════
async def handle_field_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_input  = update.message.text.strip()
    # `picker_index` wins when the operator jumped here from the menu.
    idx        = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)
    kv         = context.user_data.setdefault("kv", {})

    # The menu offers NOTE as one extra slot. Typing text for it must behave
    # like the NOTE prompt (normalise + cap + mark edited) rather than going
    # through the generic field path, which knows nothing about column G.
    if _picker_slot_key(idx) == NOTE_KEY:
        return await _store_note_and_return(
            update, context, raw_input, return_to_picker=True
        )

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await update.message.reply_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
        )
        return ConversationHandler.END

    label, key = FIELDS[idx]

    # Only codes and coordinates are upper-cased. Doing it to every field
    # rewrote machine names and models ("Máy hàn" -> "MÁY HÀN"), which is data
    # the operator typed and did not ask to change.
    if key in ("Mã MMTB", "Vị trí"):
        user_input = raw_input.upper()
    else:
        user_input = raw_input

    # Flow 1: manual-add Validation Guard
    if key == "Mã MMTB" and context.user_data.get("is_manual_add"):
        # "-" means "leave it as is". When what is there is blank, the machine
        # has no plate: write the sheet's own "no code" phrase so the row can be
        # saved at all — the old code compared `_get_kv`'s own "—" marker
        # against the B# pattern and rejected it, leaving the operator stuck on
        # a machine that simply has no plate.
        target_val = (kv.get(key) or "").strip() if user_input == "-" else user_input

        if is_blank_mmtb(target_val):
            kv[key] = NO_CODE_PLACEHOLDER
            context.user_data["kv"] = kv
            _mark_edited(context, key)
            blank_note = (
                f"⛔ Chưa có mã — sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>"
            )
            await update.message.reply_text(blank_note, parse_mode="HTML")
            if context.user_data.get("picker_index") is not None:
                return await _back_to_picker(
                    context, update.message.chat_id, blank_note
                )
            if context.user_data.get("mmtb_single_edit"):
                context.user_data.pop("mmtb_single_edit", None)
                return await _show_correction_summary(context, update.message.chat_id)
            context.user_data["field_index"] = idx + 1
            return await _ask_next_field(context, update.message.chat_id)

        if not validate_mmtb(target_val):
            logging.warning(
                f"[MMTB_VALIDATION] Invalid code '{target_val}' — source=manual_add user_id={update.effective_user.id}"
            )
            keyboard = [[InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip")]]
            await update.message.reply_text(
                "❌ <b>Mã MMTB không hợp lệ.</b>\n\n"
                "Định dạng hợp lệ: <code>B########</code> (chữ B in hoa theo sau bởi đúng 8 chữ số)\n"
                "Ví dụ: <code>B22400711</code>\n\n"
                "Vui lòng nhập lại hoặc chọn:",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="HTML",
            )
            return EDIT_FIELD

    if user_input == "-":
        current = _get_kv(kv, key)
        note = f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>"
    else:
        kv[key] = user_input
        context.user_data["kv"] = kv
        # Remember this column as edited so the sheet update writes it — and
        # only it.
        _mark_edited(context, key)
        note = f"✔️ Đã cập nhật <b>{label}</b>: <code>{html.escape(user_input)}</code>"

    # Started from the field menu → go back to it instead of marching forward.
    if context.user_data.get("picker_index") is not None:
        await update.message.reply_text(note, parse_mode="HTML")
        return await _back_to_picker(context, update.message.chat_id, note)

    await update.message.reply_text(note, parse_mode="HTML")

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await _show_correction_summary(context, update.message.chat_id)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await _ask_next_field(context, update.message.chat_id)


async def handle_status_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    status_data = query.data

    # Prefer the menu's index: it is set explicitly when a field prompt is
    # shown, whereas `field_index` is a sequential cursor that may point
    # somewhere else. Falling back keeps the plain sequential flow working.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    if status_data == "status:keep":
        chosen_status = _get_kv(kv, key)
        note = f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(chosen_status)}</code>"
        await query.edit_message_text(text=note, parse_mode="HTML")
    else:
        chosen_status = STATUS_BY_CALLBACK.get(status_data)
        if not chosen_status:
            await query.edit_message_text(
                "⚠️ Trạng thái không hợp lệ. Chọn lại giúp mình nhé.",
            )
            return EDIT_FIELD

        # Write to the key of the field that was actually asked.
        kv[key] = chosen_status
        context.user_data["kv"] = kv
        _mark_edited(context, key)
        note = f"✔️ Đã cập nhật <b>{label}</b>: <code>{html.escape(chosen_status)}</code>"
        await query.edit_message_text(text=note, parse_mode="HTML")

    if context.user_data.get("picker_index") is not None:
        return await _back_to_picker(context, query.message.chat_id, note)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await _ask_next_field(context, query.message.chat_id)


async def handle_field_clear_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🚫 Không có thông tin — clear one field on purpose.

    OCR reads what is printed, not what is true: a reflection can look like a
    model number and a smudged line like a workshop. Without this button the
    operator's only options were to keep the wrong value or to retype the whole
    row later, so the sheet slowly filled with plausible-looking nonsense.

    Most fields are set to an empty string, which is what makes the sheet update
    write an empty cell over the old value. **Mã MMTB is the exception**: it
    gets :data:`NO_CODE_PLACEHOLDER` instead, because an empty column B cannot
    be told apart from a half-finished row, and the phrase is already exempt
    from the duplicate check and from the QR deep link.
    """
    query = update.callback_query
    await query.answer()

    # The menu's index is authoritative when the operator jumped here from it;
    # the sequential cursor is only a fallback.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    if key not in CLEARABLE_FIELDS:
        # A stale button from an older message, or a field that must keep a
        # value. Re-ask instead of writing something invalid.
        logging.info(f"[FIELD_CLEAR] Refusing to clear {key!r}")
        await query.edit_message_text(
            f"⚠️ Không thể để trống <b>{label}</b>. Vui lòng chọn giá trị khác.",
            parse_mode="HTML",
        )
        return EDIT_FIELD

    if key == "Mã MMTB":
        # A machine with no plate is a normal case on the shop floor. The
        # sheet's own phrase keeps the row readable and is already exempt from
        # the duplicate check, so several untagged machines can coexist.
        kv[key] = NO_CODE_PLACEHOLDER
        note = (
            f"🚫 <b>{label}</b>: không có mã — sẽ lưu là "
            f"<code>{NO_CODE_PLACEHOLDER}</code>"
        )
    else:
        kv[key] = ""
        note = f"🚫 <b>{label}</b>: để trống (không có thông tin)"

    context.user_data["kv"] = kv
    # Marked edited so the column is written: an untouched field keeps whatever
    # the row already had, and "cleared" must not be confused with "untouched".
    _mark_edited(context, key)

    await query.edit_message_text(note, parse_mode="HTML")

    if context.user_data.get("picker_index") is not None:
        return await _back_to_picker(context, query.message.chat_id, note)

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await _show_correction_summary(context, query.message.chat_id)

    context.user_data["field_index"] = idx + 1
    return await _ask_next_field(context, query.message.chat_id)


async def handle_edit_keep_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # Same rule as the other field callbacks: the menu's index is authoritative.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    current = _get_kv(kv, key)

    # Flow 1: manual-add Validation Guard
    if key == "Mã MMTB" and context.user_data.get("is_manual_add"):
        # "Giữ nguyên" on a blank code is the same case as a machine with no
        # plate: write the sheet's own "no code" phrase instead of blocking the
        # save with a format warning the operator cannot act on.
        if is_blank_mmtb(current):
            kv["Mã MMTB"] = NO_CODE_PLACEHOLDER
            _mark_edited(context, key)
            note = f"⛔ Chưa có mã — sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>"
            await query.edit_message_text(text=note, parse_mode="HTML")
            if context.user_data.get("picker_index") is not None:
                return await _back_to_picker(context, query.message.chat_id, note)
            context.user_data["field_index"] = idx + 1
            return await _ask_next_field(context, query.message.chat_id)

        if not validate_mmtb(current):
            logging.warning(
                f"[MMTB_VALIDATION] Invalid code '{current}' kept in manual_add — user_id={query.from_user.id}"
            )
            keyboard = [[InlineKeyboardButton("⏭️ Bỏ qua", callback_data="edit:skip")]]
            await query.edit_message_text(
                text="❌ <b>Mã MMTB không hợp lệ.</b>\n\n"
                     "Định dạng hợp lệ: <code>B########</code> (chữ B in hoa theo sau bởi đúng 8 chữ số)\n"
                     "Ví dụ: <code>B22400711</code>\n\n"
                     "Vui lòng nhập lại hoặc chọn:",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="HTML",
            )
            return EDIT_FIELD

    await query.edit_message_text(
        text=f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>",
        parse_mode="HTML",
    )

    if context.user_data.get("picker_index") is not None:
        return await _back_to_picker(
            context,
            query.message.chat_id,
            f"↩️ Giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>",
        )

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await _show_correction_summary(context, query.message.chat_id)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await _ask_next_field(context, query.message.chat_id)


async def handle_edit_skip_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """⏭️ Bỏ qua handler: keep value in /f, blank (or CHƯA CÓ MÃ) in /n."""
    query = update.callback_query
    await query.answer()

    # Menu index wins; the sequential cursor is only a fallback.
    idx = context.user_data.get("picker_index")
    if idx is None:
        idx = context.user_data.get("field_index", 0)

    if not isinstance(idx, int) or not 0 <= idx < len(FIELDS):
        await query.edit_message_text(
            "⚠️ Không xác định được trường cần sửa. Dùng /f để mở lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    kv  = context.user_data.setdefault("kv", {})
    label, key = FIELDS[idx]

    is_manual = context.user_data.get("is_manual_add", False)

    if is_manual:
        # Manual-add flow: Mã MMTB → CHƯA CÓ MÃ; other fields → blank
        if key == "Mã MMTB":
            kv[key] = NO_CODE_PLACEHOLDER
            note = (
                f"⏭️ Bỏ qua <b>{label}</b> → sẽ lưu là "
                f"<code>{NO_CODE_PLACEHOLDER}</code>"
            )
        else:
            kv[key] = ""
            note = f"⏭️ Đã bỏ qua <b>{label}</b>"
        context.user_data["kv"] = kv
        await query.edit_message_text(text=note, parse_mode="HTML")
    else:
        # /f re-edit flow or warning re-edit flow: skip = keep existing value unchanged
        current = _get_kv(kv, key)
        note = f"⏭️ Bỏ qua — giữ nguyên <b>{label}</b>: <code>{html.escape(current)}</code>"
        await query.edit_message_text(text=note, parse_mode="HTML")

    if context.user_data.get("picker_index") is not None:
        return await _back_to_picker(context, query.message.chat_id, note)

    if context.user_data.get("mmtb_single_edit"):
        context.user_data.pop("mmtb_single_edit", None)
        return await _show_correction_summary(context, query.message.chat_id)

    # Advance to next field
    context.user_data["field_index"] = idx + 1
    return await _ask_next_field(context, query.message.chat_id)


# ─────────────────────────────────────────────
# Helper: show corrected summary + save / edit-again buttons
# ─────────────────────────────────────────────
async def _show_correction_summary(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    kv            = context.user_data["kv"]
    markdown_text = context.user_data.get("markdown_text", "")
    engine_name   = context.user_data.get("engine_name", "OCR")
    proc_time     = context.user_data.get("processing_time", "?")

    formatted = "✏️ *Thông tin đã sửa:*\n\n" + _format_result(
        kv, markdown_text, engine_name, proc_time
    )

    # Route save/edit buttons to the correct callback prefix depending on flow
    is_find_edit  = context.user_data.get("is_find_edit", False)
    is_manual_add = context.user_data.get("is_manual_add", False)
    if is_find_edit:
        save_cb, edit_cb = CB_FIND_SAVE, CB_FIND_EDIT_AGAIN
    elif is_manual_add:
        save_cb, edit_cb = CB_MANUAL_SAVE, CB_MANUAL_EDIT
    else:
        save_cb, edit_cb = CB_SAVE_CONFIRM, CB_SAVE_EDIT

    save_kb = [[
        InlineKeyboardButton("💾 Xác nhận & Lưu", callback_data=save_cb),
        InlineKeyboardButton("🔁 Sửa lại từ đầu",  callback_data=edit_cb),
    ]]

    await context.bot.send_message(
        chat_id=chat_id,
        text=formatted,
        reply_markup=InlineKeyboardMarkup(save_kb),
        parse_mode="Markdown",
    )
    return CONFIRM_SAVE


# ═════════════════════════════════════════════
# STEP 5 — Final save confirmation
# ═════════════════════════════════════════════
async def handle_save_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_SAVE_EDIT:
        # Restart field loop from the beginning
        context.user_data["field_index"] = 0
        await query.edit_message_text(
            "🔁 *Sửa lại từ đầu...*\n\nGửi `-` nếu muốn giữ nguyên.",
            parse_mode="Markdown",
        )
        return await _ask_next_field(context, query.message.chat_id)

    if query.data == CB_SAVE_CONFIRM:
        # Check validation
        warn_state = await _do_mmtb_validation_check(query, context, "TELEGRAM_CORRECTED_CONFIRM")
        if warn_state is not None:
            return warn_state

        return await _run_duplication_check_and_save(query, context, "TELEGRAM_CORRECTED_CONFIRM")


# ═════════════════════════════════════════════
# /n command — manual equipment add flow
# ═════════════════════════════════════════════
async def new_manual_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for /n. Starts a manual field-by-field equipment add flow."""
    user_id = update.effective_user.id
    load_user_config(user_id, context)

    # Pre-fill kv with the user's saved workshop and location as defaults
    kv: dict = {}
    ws  = context.user_data.get("workshop") or get_user_workshop(user_id)
    pos = context.user_data.get("current_position") or get_user_location(user_id)
    if ws:
        kv["Xưởng"] = ws
    if pos:
        kv["Vị trí"] = pos

    context.user_data["kv"]              = kv
    context.user_data["markdown_text"]   = ""
    context.user_data["engine_name"]     = "Nhập tay"
    context.user_data["processing_time"] = "—"
    context.user_data["field_index"]     = 0
    context.user_data["is_manual_add"]   = True

    await update.message.reply_text(
        "✍️ <b>Thêm thiết bị thủ công</b>\n\n"
        "Trả lời lần lượt 6 trường, hoặc bấm <b>📋 Chọn field khác để sửa</b> "
        "để nhảy thẳng tới trường cần nhập.\n"
        "Gửi <code>-</code> để bỏ qua một trường.\n\n"
        f"💡 Máy chưa có tem? Bấm <b>⛔ Máy không có tem</b> ở bước Mã MMTB — "
        f"bot sẽ lưu là <code>{NO_CODE_PLACEHOLDER}</code>.",
        parse_mode="HTML",
    )
    await _show_field_picker(context, update.message.chat_id, note="Chọn trường để nhập:")
    return await _ask_next_field(context, update.message.chat_id)


# ─────────────────────────────────────────────
# /n flow — final save confirmation
# ─────────────────────────────────────────────
async def handle_manual_save_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_MANUAL_EDIT:
        # Back to the field menu (same reasoning as the /f flow).
        await query.edit_message_text(
            "🔁 <b>Sửa lại.</b> Chọn trường cần sửa:",
            parse_mode="HTML",
        )
        return await _show_field_picker(context, query.message.chat_id)

    # ── CB_MANUAL_SAVE: append new row to Google Sheets ──
    if context.user_data.get("sheets_saved"):
        await query.edit_message_text(
            "✅ Dữ liệu đã được lưu rồi. Gửi ảnh hoặc dùng /n để tiếp tục."
        )
        context.user_data.clear()
        return ConversationHandler.END

    # The manual flow used to skip validation entirely, so a machine added with
    # an empty Mã MMTB reached the sheet with a blank column B — a row that can
    # never be found again with /sua. Validate here exactly like the OCR paths
    # do: a blank code is minted, a malformed one opens the warning step.
    warn_state = await _do_mmtb_validation_check(query, context, "TELEGRAM_MANUAL")
    if warn_state is not None:
        return warn_state

    await query.edit_message_text(
        "💾 *Đang lưu dữ liệu vào Google Sheets...*",
        parse_mode="Markdown",
    )
    logging.info("[BOT] Saving to Google Sheets triggered from TELEGRAM_MANUAL step")

    kv = context.user_data["kv"]
    ocr_result = OCRResult(
        markdown=context.user_data.get("markdown_text", ""),
        key_value=kv,
    )

    chat_id = query.message.chat_id
    inserted = await _persist_and_report(
        context, chat_id, [ocr_result], "TELEGRAM_MANUAL"
    )

    if inserted:
        context.user_data["sheets_saved"] = True
        logging.info("Machine saved successfully")

        # A NOTE typed as plain text is replayed through a shim that carries
        # from_user; read it defensively so a save that already succeeded is
        # never reported as a failure just because the caller shape differed.
        from_user = getattr(query, "from_user", None)
        user_id = getattr(from_user, "id", 0)
        current_pos = context.user_data.get("current_position") or (
            get_user_location(user_id) if user_id else None
        )
        reply_markup = get_position_adjustment_keyboard(current_pos) if current_pos else None

        await context.bot.send_message(
            chat_id=chat_id,
            text="✅ <b>Đã thêm thiết bị mới vào Google Sheets!</b>\n\n"
                 "💡 <b>Nhắc nhở:</b> Đừng quên kiểm tra và cập nhật vị trí mặc định của bạn bằng lệnh <code>/l [vị_trí]</code> (nếu cần thiết) khi đổi khu vực nhé!\n\n"
                 "Gửi ảnh hoặc dùng /n để thêm thiết bị tiếp theo.",
            reply_markup=reply_markup,
            parse_mode="HTML",
        )

        # QR last, best-effort. The row was captured by `_persist_and_report`
        # before this slow upload, so an untagged machine's label lands in its
        # own row even if another save happens in the meantime.
        await _send_equipment_qr(
            context, chat_id, kv, row_number=context.user_data.get("saved_rows")
        )

    context.user_data.clear()
    return ConversationHandler.END



# ═════════════════════════════════════════════
# /f command — look up Mã MMTB in Google Sheets
# ═════════════════════════════════════════════
async def find_mmtb_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point for /f <mã>. Searches the sheet and offers an edit option."""
    text  = update.message.text.strip()
    # Accept every spelling that reaches this handler: /f, /sua and /edit. The
    # old pattern only matched "/f", so /sua would have fallen through with an
    # empty code and never found the machine.
    match = re.match(r'^/(?:f|sua|edit)(?:\s+(.+))?$', text, re.IGNORECASE)
    mmtb_code = match.group(1).strip() if (match and match.group(1)) else ""

    if not mmtb_code:
        await update.message.reply_text(
            "🔍 Vui lòng nhập mã MMTB cần sửa.\n"
            "Ví dụ: `/sua B22401844` (hoặc `/f B22401844`)\n\n"
            "Chưa biết mã? Xem danh sách theo xưởng bằng `/list`.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    await update.message.reply_text(
        f"🔍 Đang tìm kiếm mã MMTB: `{mmtb_code}`...",
        parse_mode="Markdown",
    )

    try:
        result = await sheet_service.lookup_row_by_mmtb(mmtb_code)
    except Exception as e:
        logging.exception(e)
        await update.message.reply_text(
            f"❌ Lỗi khi tìm kiếm:\n`{str(e)}`",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    if not result:
        await update.message.reply_text(
            f"⚠️ Không tìm thấy mã MMTB `{mmtb_code}` trong Google Sheets.\n"
            "Kiểm tra lại mã hoặc thêm thiết bị bằng cách gửi ảnh.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    kv        = result["kv"]
    row_index = result["row_index"]

    # Stash for the edit flow
    context.user_data["find_kv"]        = kv
    context.user_data["find_row_index"] = row_index
    context.user_data["find_mmtb_code"] = mmtb_code

    # Build display summary
    msg = f"✅ *Tìm thấy — Mã MMTB: `{mmtb_code}`*\n\n"
    for label, key in FIELDS:
        msg += f"{label}: *{_get_kv(kv, key)}*\n"
    msg += "\n❓ *Bạn có muốn chỉnh sửa thông tin này không?*"

    edit_kb = [[
        InlineKeyboardButton("✏️ Sửa thông tin", callback_data=CB_FIND_EDIT_YES),
        InlineKeyboardButton("❌ Không, đóng",   callback_data=CB_FIND_EDIT_NO),
    ]]

    await update.message.reply_text(
        msg,
        reply_markup=InlineKeyboardMarkup(edit_kb),
        parse_mode="Markdown",
    )
    return FIND_ASK_EDIT


# ─────────────────────────────────────────────
# /f flow — user answers Yes / No to edit prompt
# ─────────────────────────────────────────────
async def handle_find_edit_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_FIND_EDIT_NO:
        await query.edit_message_text(
            "❌ Đã đóng. Gửi ảnh hoặc dùng /f để tìm kiếm tiếp."
        )
        context.user_data.clear()
        return ConversationHandler.END

    # ── CB_FIND_EDIT_YES: enter the shared field-edit loop ────────────
    context.user_data["kv"]             = dict(context.user_data.get("find_kv", {}))
    context.user_data["markdown_text"]  = ""
    context.user_data["engine_name"]    = "Chỉnh sửa"
    context.user_data["processing_time"] = "—"
    context.user_data["field_index"]    = 0
    context.user_data["is_find_edit"]   = True   # signals save → update, not append
    # Keep everything the save step needs. `find_row_index` was set by /f but the
    # edit flow used to carry over only `find_kv`, so a rebuild lost the target
    # row and "Lưu" failed until the user walked the whole field list.
    context.user_data.setdefault("find_row_index", None)
    context.user_data.setdefault("find_mmtb_code", _get_kv(context.user_data["kv"], "Mã MMTB"))

    # Straight to the field menu: the record already exists, so the user knows
    # which value is wrong and should not have to skip the other five.
    await query.edit_message_text(
        "✏️ <b>Sửa thông tin thiết bị</b>\n\nChọn trường cần sửa:",
        parse_mode="HTML",
    )
    return await _show_field_picker(context, query.message.chat_id)


# ─────────────────────────────────────────────
# /f flow — final save: update the existing row
# ─────────────────────────────────────────────
async def handle_find_save_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == CB_FIND_EDIT_AGAIN:
        # Back to the field menu — the record exists, so re-editing means
        # picking a field, not being walked through all six again.
        await query.edit_message_text(
            "🔁 <b>Sửa lại.</b> Chọn trường cần sửa:",
            parse_mode="HTML",
        )
        return await _show_field_picker(context, query.message.chat_id)

    # ── CB_FIND_SAVE: write corrected data back to the same sheet row ──
    if context.user_data.get("sheets_saved"):
        await query.edit_message_text(
            "✅ Dữ liệu đã được cập nhật rồi. Gửi ảnh mới hoặc dùng /f để tiếp tục."
        )
        context.user_data.clear()
        return ConversationHandler.END

    await query.edit_message_text(
        "💾 *Đang cập nhật dữ liệu vào Google Sheets...*",
        parse_mode="Markdown",
    )

    kv        = context.user_data["kv"]
    mmtb_code = context.user_data.get("find_mmtb_code", "")

    # Resolve the row at save time instead of trusting a value stashed much
    # earlier. `find_row_index` is only set by /f; flows that rebuild kv (e.g.
    # "sửa từ đầu", or a menu edit) could reach here with it missing, and the
    # update then failed with "Cập nhật thất bại" — which looked like the save
    # button doing nothing until the user pressed "bỏ qua" through all fields.
    row_index = context.user_data.get("find_row_index")
    if not row_index:
        try:
            fresh = await sheet_service.lookup_row_by_mmtb_raise_errors(
                _get_kv(kv, "Mã MMTB") or mmtb_code
            )
        except Exception:
            logging.exception("[FIND_UPDATE] Row lookup failed")
            fresh = None

        if fresh:
            row_index = fresh.get("row_index")
            context.user_data["find_row_index"] = row_index
            mmtb_code = mmtb_code or fresh.get("kv", {}).get("Mã MMTB", "")
            context.user_data["find_mmtb_code"] = mmtb_code
            logging.info(f"[FIND_UPDATE] Resolved row {row_index} from sheet at save time.")

    if not row_index:
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                f"⚠️ Không xác định được dòng cần cập nhật cho mã "
                f"<code>{html.escape(mmtb_code or '—')}</code>.\n\n"
                "Kiểm tra lại mã MMTB rồi dùng /f để sửa."
            ),
            parse_mode="HTML",
        )
        context.user_data.clear()
        return ConversationHandler.END

    logging.info(
        f"[BOT] Updating sheet row {row_index} for Mã MMTB '{mmtb_code}' "
        "from FIND_UPDATE step"
    )

    try:
        # Only the 6 bot-owned columns are written, so operator data living in
        # NOTE (G) and QRCODE (H) survives the edit. Within those 6, only the
        # columns the operator actually edited are sent: writing the whole
        # A..F block re-derived every value from `kv`, which is how fixing
        # Vị trí also rewrote TÊN MMTB.
        row_data = extract_row_data_for_update(kv)
        changed_keys = _edited_key_list(context)

        success = await sheet_service.update_row_in_sheet(
            row_index,
            row_data,
            "FIND_UPDATE",
            changed_keys=changed_keys,
            note_value=(kv.get(NOTE_KEY) or "").strip(),
        )

        if success:
            context.user_data["sheets_saved"] = True

            user_id = query.from_user.id
            current_pos = context.user_data.get("current_position") or get_user_location(user_id)
            reply_markup = get_position_adjustment_keyboard(current_pos) if current_pos else None

            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=(
                    f"✅ <b>Đã cập nhật thành công mã MMTB <code>{html.escape(mmtb_code)}</code> vào Google Sheets!</b>\n\n"
                    "💡 <b>Nhắc nhở:</b> Đừng quên kiểm tra và cập nhật vị trí mặc định của bạn bằng lệnh <code>/l [vị_trí]</code> (nếu cần thiết) khi đổi khu vực nhé!\n\n"
                    "Gửi ảnh mới hoặc dùng /f để tiếp tục."
                ),
                reply_markup=reply_markup,
                parse_mode="HTML",
            )

            # QR reflects the values that were just written. Best-effort.
            await _send_equipment_qr(context, query.message.chat_id, kv)
        else:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="⚠️ Cập nhật Google Sheets thất bại. Vui lòng thử lại.",
            )
    except Exception as e:
        logging.exception(e)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"⚠️ Lỗi khi cập nhật:\n<code>{html.escape(str(e))}</code>",
            parse_mode="HTML",
        )

    context.user_data.clear()
    return ConversationHandler.END



# ═════════════════════════════════════════════
# MULTI-IMAGE FLOW HANDLERS
# ═════════════════════════════════════════════

# ─────────────────────────────────────────────
# Helper: build OCR engine inline keyboard (reused from single-image flow)
# ─────────────────────────────────────────────
def _multi_engine_keyboard() -> InlineKeyboardMarkup:
    rows = []
    if PADDLE_ENABLED:
        rows.append([InlineKeyboardButton("🔵 Paddle OCR", callback_data=CB_MULTI_PADDLE)])
    rows += [
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL}",   callback_data=CB_MULTI_GEMINI_1)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_2}", callback_data=CB_MULTI_GEMINI_2)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_3}", callback_data=CB_MULTI_GEMINI_3)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_4}", callback_data=CB_MULTI_GEMINI_4)],
        [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_5}", callback_data=CB_MULTI_GEMINI_5)],
    ]
    return InlineKeyboardMarkup(rows)


# ─────────────────────────────────────────────
# Helper: apply workshop/location overrides to a kv dict
# (mirrors the logic in handle_engine_choice)
# ─────────────────────────────────────────────
def _apply_context_overrides(kv: dict, context: ContextTypes.DEFAULT_TYPE, user_id: int) -> dict:
    ws = context.user_data.get("workshop") or get_user_workshop(user_id)
    if ws:
        keys_to_remove = [k for k in kv if k.lower().strip() in
                          ["xưởng", "xuong", "xuong san xuat", "nha may", "xương"]]
        for k in keys_to_remove:
            del kv[k]
        kv["Xưởng"] = ws

    pos = context.user_data.get("current_position") or get_user_location(user_id)
    if pos:
        keys_to_remove = [k for k in kv if k.lower().strip() in
                          ["vị trí", "vi tri", "vitri", "vi tri ", "tri"]]
        for k in keys_to_remove:
            del kv[k]
        kv["Vị trí"] = pos

    return kv


# ─────────────────────────────────────────────
# Helper: OCR a single image against an endpoint (async)
# ─────────────────────────────────────────────
async def _ocr_one_image(bot, file_id: str, endpoint: str, index: int) -> dict:
    """
    Downloads a Telegram photo and POSTs it to the OCR endpoint.
    Returns a dict with keys: file_id, kv, markdown, error, status_code.

    ``status_code`` is carried out so the batch flow can tell "this engine is out
    of quota" (HTTP 503) apart from "this one photo failed" — the two need very
    different handling.
    """
    try:
        telegram_file = await bot.get_file(file_id)
        image_bytes = bytes(await telegram_file.download_as_bytearray())
        logging.info(f"[MULTI] Image {index}: downloaded {len(image_bytes)} bytes → {endpoint}")

        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                endpoint,
                files=[("files", ("image.jpg", image_bytes, "image/jpeg"))],
            )

        if response.status_code != 200:
            logging.error(f"[MULTI] Image {index}: API error {response.status_code}")
            return {"file_id": file_id, "kv": {}, "markdown": "",
                    "error": f"API lỗi {response.status_code}",
                    "status_code": response.status_code}

        data = response.json()
        results = data.get("results", [])
        if not results:
            return {"file_id": file_id, "kv": {}, "markdown": "",
                    "error": "Không tìm thấy kết quả OCR", "status_code": 200}

        result = results[0]
        kv = dict(result.get("key_value", {}))
        markdown = result.get("markdown", "")
        return {"file_id": file_id, "kv": kv, "markdown": markdown,
                "error": None, "status_code": 200}

    except httpx.TimeoutException:
        logging.error(f"[MULTI] Image {index}: timeout")
        return {"file_id": file_id, "kv": {}, "markdown": "",
                "error": "Timeout", "status_code": None}
    except Exception as e:
        logging.exception(f"[MULTI] Image {index}: unexpected error")
        return {"file_id": file_id, "kv": {}, "markdown": "",
                "error": str(e), "status_code": None}


# ─────────────────────────────────────────────
# Helper: format a multi-image OCR result list as a message
# ─────────────────────────────────────────────
def _format_multi_results(classified: list, elapsed: float = 0.0) -> str:
    """classified is a list of dicts with keys: kv, valid, duplicate, within_batch_dup, error.

    ``elapsed`` is optional so existing callers that pass only the list keep
    working; when given it is shown as a timing hint under the header.
    """
    valid_count   = sum(1 for m in classified if m["valid"] and not m["duplicate"] and not m["within_batch_dup"])
    dup_count     = sum(1 for m in classified if m["duplicate"] or m["within_batch_dup"])
    invalid_count = sum(1 for m in classified if not m["valid"])

    msg  = "📋 <b>Kết quả đọc OCR</b>\n"
    if elapsed:
        msg += f"<i>Thời gian: {elapsed}s</i>\n"
    msg += "\n"
    msg += f"Đã nhận diện: <b>{len(classified)} thiết bị</b>\n"
    msg += f"✅ Có thể lưu: <b>{valid_count}</b>\n"
    msg += f"⚠️ Đã tồn tại / trùng lặp: <b>{dup_count}</b>\n"
    msg += f"❌ Không hợp lệ: <b>{invalid_count}</b>\n\n"

    for i, m in enumerate(classified, 1):
        kv = m["kv"]
        badge = (
            "✅" if (m["valid"] and not m["duplicate"] and not m["within_batch_dup"])
            else "⚠️" if (m["duplicate"] or m["within_batch_dup"])
            else "❌"
        )
        msg += f"{badge} <b>{i}. {html.escape(_get_kv(kv, 'machine_name') or '(Không rõ tên)')}</b>\n"
        msg += f"   🔢 Mã MMTB: <code>{html.escape(_get_kv(kv, 'Mã MMTB'))}</code>\n"
        msg += f"   📦 Model: {html.escape(_get_kv(kv, 'Model'))}\n"
        msg += f"   🏭 Xưởng: {html.escape(_get_kv(kv, 'Xưởng'))}\n"
        msg += f"   📍 Vị trí: {html.escape(_get_kv(kv, 'Vị trí'))}\n"
        msg += f"   ⚡ Trạng thái: {html.escape(_get_kv(kv, 'status'))}\n"
        if m.get("error"):
            msg += f"   ⚠️ Lỗi OCR: {html.escape(m['error'])}\n"
        if m["within_batch_dup"]:
            msg += f"   ⚠️ <i>Trùng lặp trong lô hiện tại</i>\n"
        elif m["duplicate"]:
            msg += f"   ⚠️ <i>Đã tồn tại trong Google Sheets</i>\n"
        elif not m["valid"]:
            msg += f"   ❌ <i>Mã MMTB không hợp lệ — sẽ không được lưu</i>\n"
        msg += "\n"

    return msg.strip()


# ─────────────────────────────────────────────
# MULTI-IMAGE: "📷 Đọc 1 hình" — enter single-image mode
# ─────────────────────────────────────────────
async def handle_main_menu_single(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User selected 📷 Đọc 1 hình from the main menu."""
    # Clear any lingering multi-image state
    for key in ["bot_state", "multi_images", "multi_selected_engine",
                "multi_ocr_results", "multi_classified"]:
        context.user_data.pop(key, None)
    context.user_data["bot_state"] = BotState.NORMAL

    user_id = update.effective_user.id
    load_user_config(user_id, context)

    await show_main_menu(
        update.message,
        "📷 <b>Chế độ đọc 1 hình</b>\n\n"
        "Hãy gửi ảnh nhãn thiết bị vào chat để bắt đầu OCR."
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "📚 Đọc nhiều hình" — enter multi-image mode
# ─────────────────────────────────────────────
async def handle_enter_multi_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User selected 📚 Đọc nhiều hình from the main menu."""
    user_id = update.effective_user.id
    load_user_config(user_id, context)

    # Initialise multi-image session
    context.user_data["bot_state"]   = BotState.MULTI_IMAGE_COLLECTING
    context.user_data["multi_images"] = []
    context.user_data.pop("multi_selected_engine", None)
    context.user_data.pop("multi_ocr_results", None)
    context.user_data.pop("multi_classified", None)

    await show_multi_image_menu(
        update.message,
        "📚 <b>Chế độ đọc nhiều hình</b>\n\n"
        "Hãy gửi các ảnh nhãn thiết bị vào chat.\n"
        "Sau khi gửi đủ ảnh, nhấn <b>▶️ Tiến hành đọc</b> để bắt đầu OCR.\n\n"
        "Nhấn <b>↩️ Trở về</b> để hủy và quay lại menu chính."
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: photo received during collecting state
# (Registered at group=-1 so it runs before conv_handler)
# ─────────────────────────────────────────────
async def handle_multi_image_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Collect photos while in MULTI_IMAGE_COLLECTING state."""
    if context.user_data.get("bot_state") != BotState.MULTI_IMAGE_COLLECTING:
        # Not in multi-collect mode — let conv_handler take over
        return

    photo = update.message.photo[-1]
    images: list = context.user_data.setdefault("multi_images", [])
    images.append(photo.file_id)
    count = len(images)

    logging.info(f"[MULTI] User {update.effective_user.id} uploaded image #{count}: {photo.file_id}")

    await update.message.reply_text(
        f"📷 Đã nhận <b>{count}</b> hình.\n"
        "Tiếp tục gửi ảnh hoặc nhấn <b>▶️ Tiến hành đọc</b> khi đã đủ.",
        parse_mode="HTML",
    )
    # Mark update as handled so conv_handler does NOT also process this photo
    raise ApplicationHandlerStop


# ─────────────────────────────────────────────
# MULTI-IMAGE: "↩️ Trở về" — cancel and return to main menu
# ─────────────────────────────────────────────
async def handle_multi_go_back(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancel multi-image mode and return to main menu."""
    bot_state = context.user_data.get("bot_state")
    if bot_state not in (
        BotState.MULTI_IMAGE_COLLECTING,
        BotState.MULTI_IMAGE_SELECTING_MODEL,
        BotState.MULTI_IMAGE_PROCESSING,
        BotState.MULTI_IMAGE_REVIEW,
        BotState.MULTI_IMAGE_SAVING,
    ):
        # Not in a multi-image state — ignore or show main menu
        context.user_data["bot_state"] = BotState.NORMAL
        await show_main_menu(update.message, "📋 Menu chính:")
        return

    # Clear all multi-image temporary state
    for key in ["multi_images", "multi_selected_engine",
                "multi_ocr_results", "multi_classified"]:
        context.user_data.pop(key, None)
    context.user_data["bot_state"] = BotState.NORMAL

    logging.info(f"[MULTI] User {update.effective_user.id} returned to main menu")

    await show_main_menu(
        update.message,
        "↩️ Đã hủy và quay về menu chính.\n\n"
        "Chọn chức năng bên dưới:"
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "▶️ Tiến hành đọc" — verify images, show model selector
# ─────────────────────────────────────────────
async def handle_multi_proceed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User pressed Tiến hành đọc — validate image count then show model picker."""
    bot_state = context.user_data.get("bot_state")
    if bot_state != BotState.MULTI_IMAGE_COLLECTING:
        # Not in collecting state — silently ignore
        return

    images = context.user_data.get("multi_images", [])
    if not images:
        await update.message.reply_text(
            "⚠️ Vui lòng gửi ít nhất một hình trước khi tiến hành đọc."
        )
        return

    context.user_data["bot_state"] = BotState.MULTI_IMAGE_SELECTING_MODEL
    logging.info(f"[MULTI] User {update.effective_user.id} proceeding with {len(images)} image(s)")

    # Hide bottom keyboard, then show inline model selector
    await hide_bottom_menu(
        update.message,
        f"🤖 Đã nhận <b>{len(images)}</b> hình.\n\n"
        "Vui lòng chọn model OCR:",
    )
    await update.message.reply_text(
        "Chọn model:",
        reply_markup=_multi_engine_keyboard(),
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: OCR model selected → run OCR concurrently
# ─────────────────────────────────────────────
async def handle_multi_engine_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle multi-image OCR model callback → run OCR on all images concurrently."""
    query = update.callback_query
    await query.answer()

    if context.user_data.get("bot_state") != BotState.MULTI_IMAGE_SELECTING_MODEL:
        await query.edit_message_text("⚠️ Trạng thái không hợp lệ. Vui lòng bắt đầu lại.")
        return

    engine = query.data  # e.g. "multi_engine:gemini2"
    if engine == CB_MULTI_PADDLE:
        engine_name = "Paddle OCR"
        endpoint    = PADDLE_ENDPOINT
    else:
        model_map = {
            CB_MULTI_GEMINI_1: (GEMINI_MODEL,   1),
            CB_MULTI_GEMINI_2: (GEMINI_MODEL_2, 2),
            CB_MULTI_GEMINI_3: (GEMINI_MODEL_3, 3),
            CB_MULTI_GEMINI_4: (GEMINI_MODEL_4, 4),
            CB_MULTI_GEMINI_5: (GEMINI_MODEL_5, 5),
        }
        model_name, model_index = model_map.get(engine, (GEMINI_MODEL, 1))
        engine_name = f"Gemini {model_name}"
        endpoint    = f"{GEMINI_ENDPOINT}?model_index={model_index}"

    context.user_data["multi_selected_engine"] = engine_name
    context.user_data["bot_state"] = BotState.MULTI_IMAGE_PROCESSING

    images: list = context.user_data.get("multi_images", [])
    user_id = query.from_user.id

    # Show a single progress message (edit it as we go)
    await query.edit_message_text(
        f"⏳ Đang đọc <b>{len(images)}</b> hình ảnh với <b>{html.escape(engine_name)}</b>...\n\n"
        "Vui lòng đợi trong giây lát.",
        parse_mode="HTML",
    )

    logging.info(f"[MULTI] Starting concurrent OCR for {len(images)} images | engine={engine_name}")

    # ── Concurrent OCR (timed) ───────────────────────────────────────────────
    import time as _time
    tasks = [
        _ocr_one_image(context.bot, file_id, endpoint, i + 1)
        for i, file_id in enumerate(images)
    ]
    _ocr_start = _time.perf_counter()
    try:
        raw_results = await asyncio.gather(*tasks)
        _ocr_elapsed = round(_time.perf_counter() - _ocr_start, 1)
        logging.info(f"[MULTI] OCR finished in {_ocr_elapsed}s for {len(images)} images")
    except Exception:
        _ocr_elapsed = round(_time.perf_counter() - _ocr_start, 1)
        logging.exception(f"[MULTI] Unexpected error during asyncio.gather after {_ocr_elapsed}s")
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="❌ Không thể đọc hình ảnh.\n\nVui lòng thử lại."
        )
        context.user_data["bot_state"] = BotState.MULTI_IMAGE_COLLECTING
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="Quay lại thu thập ảnh:",
            reply_markup=MULTI_IMAGE_KEYBOARD,
        )
        return

    # ── Apply overrides & classification ────────────────────────────────────
    load_user_config(user_id, context)
    classified = []
    seen_codes: set[str] = set()

    for raw in raw_results:
        kv = raw["kv"]
        error = raw["error"]

        if error or not kv:
            classified.append({
                "kv": kv, "markdown": raw.get("markdown", ""),
                "valid": False, "duplicate": False, "within_batch_dup": False,
                "error": error or "OCR trả về rỗng",
            })
            continue

        # Apply workshop/location from session
        kv = _apply_context_overrides(kv, context, user_id)
        # Hardcode status for multi-image flow
        kv["status"] = "Đang hoạt động"

        mmtb = _get_kv(kv, "Mã MMTB").strip()
        is_valid = (
            validate_mmtb(mmtb)
            and mmtb not in ("", "—", "CHƯA CÓ MÃ")
        )

        # Within-batch duplicate check
        within_batch_dup = False
        if is_valid:
            norm_code = mmtb.upper()
            if norm_code in seen_codes:
                within_batch_dup = True
            else:
                seen_codes.add(norm_code)

        classified.append({
            "kv": kv, "markdown": raw.get("markdown", ""),
            "valid": is_valid,
            "duplicate": False,       # Google Sheet check happens next
            "within_batch_dup": within_batch_dup,
            "error": None,
        })

    # ── Google Sheet duplication check (sequential to avoid rate-limits) ─────
    try:
        for m in classified:
            if not m["valid"] or m["within_batch_dup"]:
                continue
            mmtb = _get_kv(m["kv"], "Mã MMTB").strip()
            m["duplicate"] = await duplicate_service.check_duplication_code(mmtb)
    except Exception as e:
        logging.exception("[MULTI] Error during duplication check")
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="❌ Không thể kiểm tra dữ liệu trên Excel.\n\nVui lòng thử lại sau."
        )
        context.user_data["bot_state"] = BotState.MULTI_IMAGE_COLLECTING
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="Quay lại thu thập ảnh:",
            reply_markup=MULTI_IMAGE_KEYBOARD,
        )
        return

    context.user_data["multi_classified"] = classified
    context.user_data["bot_state"] = BotState.MULTI_IMAGE_REVIEW

    # ── Show results ─────────────────────────────────────────────────────────
    result_text = _format_multi_results(classified, _ocr_elapsed)

    valid_saveable = sum(
        1 for m in classified
        if m["valid"] and not m["duplicate"] and not m["within_batch_dup"]
    )

    # Edit the progress message to show summary
    try:
        await query.edit_message_text(
            result_text,
            parse_mode="HTML",
        )
    except Exception:
        # If edit fails (e.g. message too old), send a new one
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=result_text,
            parse_mode="HTML",
        )

    # Confirmation message with inline buttons (keyboard stays hidden)
    if valid_saveable > 0:
        confirm_text = (
            f"Bạn có muốn lưu <b>{valid_saveable}</b> thiết bị hợp lệ vào Google Sheets không?"
        )
    else:
        confirm_text = (
            "⚠️ Không có thiết bị hợp lệ nào để lưu.\n"
            "Tất cả đều không hợp lệ hoặc đã tồn tại."
        )

    save_kb = [
        [InlineKeyboardButton("💾 Lưu dữ liệu máy", callback_data=CB_MULTI_SAVE)],
        [InlineKeyboardButton("❌ Hủy",              callback_data=CB_MULTI_CANCEL)],
    ]
    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text=confirm_text,
        reply_markup=InlineKeyboardMarkup(save_kb),
        parse_mode="HTML",
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "💾 Lưu dữ liệu máy" — save valid machines
# ─────────────────────────────────────────────
async def handle_multi_save_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if context.user_data.get("bot_state") != BotState.MULTI_IMAGE_REVIEW:
        await query.edit_message_text("⚠️ Trạng thái không hợp lệ. Vui lòng bắt đầu lại.")
        return

    context.user_data["bot_state"] = BotState.MULTI_IMAGE_SAVING
    classified: list = context.user_data.get("multi_classified", [])

    valid_machines = [
        m for m in classified
        if m["valid"] and not m["duplicate"] and not m["within_batch_dup"]
    ]

    if not valid_machines:
        await query.edit_message_text(
            "⚠️ Không có thiết bị hợp lệ nào để lưu.\n"
            "Quay lại thu thập ảnh:",
        )
        context.user_data["bot_state"] = BotState.MULTI_IMAGE_COLLECTING
        context.user_data["multi_images"] = []
        context.user_data.pop("multi_classified", None)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="Sẵn sàng nhận ảnh mới:",
            reply_markup=MULTI_IMAGE_KEYBOARD,
        )
        return

    await query.edit_message_text(
        f"💾 Đang lưu <b>{len(valid_machines)}</b> thiết bị vào Google Sheets...",
        parse_mode="HTML",
    )
    logging.info(f"[MULTI] Saving {len(valid_machines)} valid machines")

    chat_id = query.message.chat_id
    try:
        ocr_results = [
            OCRResult(markdown=m["markdown"], key_value=m["kv"])
            for m in valid_machines
        ]
        inserted = await sheet_service.append_results(
            ocr_results, "TELEGRAM_MULTI", force=False
        )
    except (SheetsUnavailableError, SheetsWriteError) as exc:
        logging.error(f"[MULTI] Write failed: {exc}")
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Lưu vào Google Sheets thất bại</b>\n\n"
                f"<code>{html.escape(str(exc))}</code>"
            ),
            parse_mode="HTML",
        )
        inserted = []
    except Exception as exc:
        logging.exception("[MULTI] Failed to save to Google Sheets")
        await context.bot.send_message(
            chat_id=chat_id,
            text="❌ Không thể lưu dữ liệu.\n\nVui lòng thử lại.",
        )
        inserted = []

    if inserted:
        skipped = len(valid_machines) - len(inserted)
        note = f"\n\n⚠️ Bỏ qua <b>{skipped}</b> mã đã tồn tại trong Sheet." if skipped > 0 else ""

        logging.info(f"[MULTI] Saved {len(inserted)} machines successfully")

        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"✅ <b>Đã lưu thành công {len(inserted)} thiết bị vào Google Sheets!</b>{note}\n\n"
                "Bạn có thể tiếp tục gửi ảnh để đọc lô tiếp theo."
            ),
            parse_mode="HTML",
        )

        # Batch QR only for codes that were really written, so we never print a
        # QR for a row that was skipped as a duplicate.
        inserted_set = {code.strip().lower() for code in inserted}
        qr_records = [
            m["kv"] for m in valid_machines
            if _normalize(_get_kv(m["kv"], "Mã MMTB")) in inserted_set
        ]
        await _send_batch_qr(context, chat_id, qr_records)
    elif valid_machines:
        # Nothing written because every code already existed (or the write failed,
        # in which case the user was already told above).
        pass


    # ── Restore multi-image state for next batch ──────────────────────────
    context.user_data["bot_state"]   = BotState.MULTI_IMAGE_COLLECTING
    context.user_data["multi_images"] = []
    context.user_data.pop("multi_classified", None)
    context.user_data.pop("multi_selected_engine", None)

    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text="📚 Sẵn sàng nhận lô ảnh mới. Gửi ảnh hoặc nhấn <b>↩️ Trở về</b> để về menu chính.",
        reply_markup=MULTI_IMAGE_KEYBOARD,
        parse_mode="HTML",
    )


# ─────────────────────────────────────────────
# MULTI-IMAGE: "❌ Hủy" — cancel review, return to collecting
# ─────────────────────────────────────────────
async def handle_multi_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "❌ Đã hủy. Không có dữ liệu nào được lưu."
    )

    # Clear batch but stay in multi-image mode
    context.user_data["bot_state"]   = BotState.MULTI_IMAGE_COLLECTING
    context.user_data["multi_images"] = []
    context.user_data.pop("multi_classified", None)
    context.user_data.pop("multi_selected_engine", None)

    logging.info(f"[MULTI] User {query.from_user.id} cancelled review; returning to collecting")

    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text="📚 Sẵn sàng nhận lô ảnh mới. Gửi ảnh hoặc nhấn <b>↩️ Trở về</b> để về menu chính.",
        reply_markup=MULTI_IMAGE_KEYBOARD,
        parse_mode="HTML",
    )


# ═════════════════════════════════════════════
# AUTO-ENGINE BATCH FLOW (2+ photos sent in one go)
# ═════════════════════════════════════════════
#
# Sending ten photos at once is a different job from reading one: the operator
# does not want ten engine pickers, and a half-finished album is worse than no
# album. So this flow
#   1. groups the photos (PhotoBatcher),
#   2. picks an engine itself (engine_selector),
#   3. only asks the operator when every engine is out of quota,
#   4. shows the results, then
#   5. writes them to the "Nháp" draft tab instead of the register.
#
# A batch of exactly one photo is handed back to the single-image flow, so
# "đọc 1 ảnh" behaves exactly as before.

#: Process-wide wiring for the batch flow: the batcher, the application, and the
#: chat id per user (the batcher only knows user ids).
_batch_handlers: dict = {}


def _batch_engine_options() -> list:
    """The engines the batch flow may use, in preference order."""
    return build_engine_options(
        paddle_enabled=PADDLE_ENABLED,
        paddle_endpoint=PADDLE_ENDPOINT,
        gemini_endpoint=GEMINI_ENDPOINT,
        gemini_models=[GEMINI_MODEL, GEMINI_MODEL_2, GEMINI_MODEL_3,
                       GEMINI_MODEL_4, GEMINI_MODEL_5],
        paddle_callback=CB_MULTI_PADDLE,
        gemini_callbacks=[CB_MULTI_GEMINI_1, CB_MULTI_GEMINI_2, CB_MULTI_GEMINI_3,
                          CB_MULTI_GEMINI_4, CB_MULTI_GEMINI_5],
    )


def _batch_engine_keyboard(options: list) -> InlineKeyboardMarkup:
    """Keyboard offering the engines that still have quota."""
    rows = [
        [InlineKeyboardButton(
            f"✨ {option.label}",
            callback_data=f"{CB_BATCH_ENGINE_PREFIX}{option.key}",
        )]
        for option in options
    ]
    return InlineKeyboardMarkup(rows)


def _format_batch_results(classified: list, engine_name: str, elapsed: float) -> str:
    """Render the batch OCR results as one HTML message."""
    ok_count      = sum(1 for m in classified if m["valid"])
    invalid_count = sum(1 for m in classified if not m["valid"])

    msg  = "📋 <b>Kết quả đọc hàng loạt</b>\n"
    msg += f"<i>Engine: {html.escape(engine_name)} · {elapsed}s</i>\n\n"
    msg += f"Đã nhận diện: <b>{len(classified)} thiết bị</b>\n"
    msg += f"✅ Đọc được mã: <b>{ok_count}</b>\n"
    msg += f"❌ Không đọc được mã: <b>{invalid_count}</b>\n\n"

    for i, m in enumerate(classified, 1):
        kv = m["kv"]
        badge = "✅" if m["valid"] else "❌"
        name = _get_kv(kv, "machine_name") or "(Không rõ tên)"
        msg += f"{badge} <b>{i}. {html.escape(name)}</b>\n"
        msg += f"   🔢 Mã MMTB: <code>{html.escape(_get_kv(kv, 'Mã MMTB'))}</code>\n"
        msg += f"   📦 Model: {html.escape(_get_kv(kv, 'Model'))}\n"
        msg += f"   🏭 Xưởng: {html.escape(_get_kv(kv, 'Xưởng'))}\n"
        msg += f"   📍 Vị trí: {html.escape(_get_kv(kv, 'Vị trí'))}\n"
        if m.get("error"):
            msg += f"   ⚠️ Lỗi OCR: {html.escape(m['error'])}\n"
        msg += "\n"

    return msg.strip()


def _classify_batch(raw_results: list, context: ContextTypes.DEFAULT_TYPE,
                    user_id: int) -> list:
    """Turn raw OCR output into the rows the review message and the draft need."""
    classified = []
    for raw in raw_results:
        kv = raw.get("kv") or {}
        error = raw.get("error")

        if error or not kv:
            classified.append({
                "kv": kv,
                "markdown": raw.get("markdown", ""),
                "valid": False,
                "error": error or "OCR trả về rỗng",
            })
            continue

        kv = _apply_context_overrides(kv, context, user_id)
        kv["status"] = "Đang hoạt động"

        mmtb = _get_kv(kv, "Mã MMTB").strip()
        is_valid = bool(validate_mmtb(mmtb)) and mmtb not in ("", "—", "CHƯA CÓ MÃ")

        classified.append({
            "kv": kv,
            "markdown": raw.get("markdown", ""),
            "valid": is_valid,
            "error": None,
        })

    return classified


async def _run_batch_ocr(bot, chat_id: int, user_id: int,
                         context: ContextTypes.DEFAULT_TYPE,
                         images: list, options: list,
                         start_index: int = 0) -> None:
    """OCR every photo with the first engine that still has quota.

    Walks ``options`` from ``start_index``. A 503 means that engine is out of
    quota, so the next one is tried automatically; if none is left, the operator
    is asked to choose (the exhausted ones are not offered again).
    """
    if start_index >= len(options):
        await bot.send_message(
            chat_id=chat_id,
            text=(
                "⚠️ <b>Tất cả engine đã hết lượt sử dụng.</b>\n\n"
                "Vui lòng thêm API key mới hoặc thử lại sau."
            ),
            parse_mode="HTML",
        )
        context.user_data["bot_state"] = BotState.NORMAL
        return

    option = options[start_index]
    context.user_data["bot_state"] = BotState.BATCH_PROCESSING

    progress = await bot.send_message(
        chat_id=chat_id,
        text=(
            f"⏳ Đang đọc <b>{len(images)}</b> hình với <b>{html.escape(option.label)}</b>...\n\n"
            "Vui lòng đợi trong giây lát."
        ),
        parse_mode="HTML",
    )

    logging.info(
        f"[BATCH] User {user_id}: OCR {len(images)} image(s) with {option.label}"
    )

    import time as _time
    started = _time.perf_counter()
    tasks = [
        _ocr_one_image(bot, file_id, option.endpoint, i + 1)
        for i, file_id in enumerate(images)
    ]
    raw_results = await asyncio.gather(*tasks)
    elapsed = round(_time.perf_counter() - started, 1)

    # ── Out of quota? Move to the next engine, or ask the operator ──────────
    quota_hit = any(
        is_quota_exhausted(r.get("status_code") or 0) for r in raw_results
    )
    if quota_hit:
        remaining = options[start_index + 1:]
        logging.warning(
            f"[BATCH] {option.label} is out of quota; "
            f"{len(remaining)} engine(s) left to try."
        )

        if remaining:
            try:
                await progress.edit_text(
                    f"⚠️ <b>{html.escape(option.label)}</b> đã hết lượt sử dụng.\n\n"
                    f"🔄 Tự động chuyển sang <b>{html.escape(remaining[0].label)}</b>...",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            await _run_batch_ocr(
                bot, chat_id, user_id, context, images, options, start_index + 1
            )
            return

        # Nothing left — the operator has to pick.
        context.user_data["bot_state"] = BotState.BATCH_SELECTING_ENGINE
        context.user_data["batch_images"] = images
        context.user_data["batch_options"] = options

        # Every engine up to and including this one has already answered 503, so
        # none of them may be offered again — only the ones never tried.
        exhausted = {o.key for o in options[:start_index + 1]}
        still_available = [o for o in options if o.key not in exhausted]

        ask_text = (
            f"⚠️ <b>{html.escape(option.label)}</b> đã hết lượt sử dụng "
            "và không còn engine nào khác.\n\n"
            "Vui lòng chọn engine khác để tiếp tục:"
        )
        keyboard = _batch_engine_keyboard(still_available)
        try:
            await progress.edit_text(ask_text, reply_markup=keyboard, parse_mode="HTML")
        except Exception:
            await bot.send_message(
                chat_id=chat_id, text=ask_text,
                reply_markup=keyboard, parse_mode="HTML",
            )
        return

    # ── Results ────────────────────────────────────────────────────────────
    load_user_config(user_id, context)
    classified = _classify_batch(raw_results, context, user_id)

    context.user_data["batch_classified"] = classified
    context.user_data["batch_engine_name"] = option.label
    context.user_data["bot_state"] = BotState.BATCH_REVIEW

    result_text = _format_batch_results(classified, option.label, elapsed)
    try:
        await progress.edit_text(result_text, parse_mode="HTML")
    except Exception:
        await bot.send_message(chat_id=chat_id, text=result_text, parse_mode="HTML")

    saveable = sum(1 for m in classified if m["valid"])
    if saveable:
        confirm_text = (
            f"Bạn có muốn lưu <b>{saveable}</b> thiết bị vào sheet "
            f"<b>{draft_sheet_service.DRAFT_TAB_NAME}</b> không?"
        )
    else:
        confirm_text = (
            "⚠️ Không có thiết bị nào đọc được mã MMTB.\n"
            "Bạn vẫn có thể lưu vào sheet Nháp để xem lại sau."
        )

    await bot.send_message(
        chat_id=chat_id,
        text=confirm_text,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(
                f"💾 Lưu vào {draft_sheet_service.DRAFT_TAB_NAME}",
                callback_data=CB_BATCH_SAVE,
            )],
            [InlineKeyboardButton("❌ Hủy", callback_data=CB_BATCH_CANCEL)],
        ]),
        parse_mode="HTML",
    )


async def _on_photo_batch(user_id: int, images: list) -> None:
    """Called by the batcher once the operator has stopped sending photos.

    A single photo is not a batch: it goes back to the original flow, which asks
    the operator to pick an engine. Two or more photos take the automatic path.
    """
    application = _batch_handlers.get("application")
    if application is None:
        logging.error("[BATCH] No application registered — dropping batch")
        return

    bot = application.bot
    chat_id = _batch_handlers.get("chat_id", {}).get(user_id, user_id)

    # ``user_data`` lives on the application and is keyed by user id, so the
    # context must be built with that id — otherwise ``user_data`` is ``None``
    # and every state write below would be lost.
    from telegram.ext import CallbackContext
    context = CallbackContext(application, chat_id=chat_id, user_id=user_id)

    if len(images) == 1:
        logging.info(f"[BATCH] User {user_id}: single photo → single-image flow")
        context.user_data["pending_file_id"] = images[0]
        context.user_data["bot_state"] = BotState.NORMAL

        keyboard = []
        if PADDLE_ENABLED:
            keyboard.append([InlineKeyboardButton("🔵 Paddle OCR", callback_data=CB_PADDLE)])
        keyboard += [
            [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL}", callback_data=CB_GEMINI_1)],
            [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_2}", callback_data=CB_GEMINI_2)],
            [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_3}", callback_data=CB_GEMINI_3)],
            [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_4}", callback_data=CB_GEMINI_4)],
            [InlineKeyboardButton(f"✨ Gemini {GEMINI_MODEL_5}", callback_data=CB_GEMINI_5)],
        ]
        await bot.send_message(
            chat_id=chat_id,
            text="🖼️ Ảnh đã nhận! Chọn engine OCR để xử lý:",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return

    options = _batch_engine_options()
    if not options:
        await bot.send_message(
            chat_id=chat_id,
            text="⚠️ Chưa cấu hình engine OCR nào. Vui lòng kiểm tra lại cấu hình.",
        )
        return

    try:
        await _run_batch_ocr(bot, chat_id, user_id, context, images, options)
    except Exception:
        # The batcher swallows handler errors so it never wedges, which would
        # leave the operator staring at "đã nhận N hình" forever. Say something.
        logging.exception(f"[BATCH] OCR run failed for user {user_id}")
        context.user_data["bot_state"] = BotState.NORMAL
        await bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Đọc lô ảnh thất bại.</b>\n\n"
                "Vui lòng gửi lại ảnh hoặc thử lại sau."
            ),
            parse_mode="HTML",
        )


async def handle_batch_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Collect every photo into the batcher; the batch runs after a quiet gap.

    Registered in group -2 so it sees photos before the multi-image collector
    and before ``conv_handler``. It never stops propagation: the single-image
    flow still needs to see the photo when the batch turns out to be one image.
    """
    message = update.message
    if not message or not message.photo:
        return

    user_id = update.effective_user.id
    file_id = message.photo[-1].file_id

    batcher = _batch_handlers.get("batcher")
    if batcher is None:
        return

    # The explicit "📚 Đọc nhiều hình" mode has its own collector and its own
    # engine picker. Buffering here as well would run a second, automatic OCR
    # pass over the same photos, so that mode keeps full control.
    if context.user_data.get("bot_state") in (
        BotState.MULTI_IMAGE_COLLECTING,
        BotState.MULTI_IMAGE_SELECTING_MODEL,
        BotState.MULTI_IMAGE_PROCESSING,
        BotState.MULTI_IMAGE_REVIEW,
        BotState.MULTI_IMAGE_SAVING,
    ):
        return

    _batch_handlers.setdefault("chat_id", {})[user_id] = message.chat_id
    count = batcher.add(user_id, file_id)

    logging.info(f"[BATCH] User {user_id}: photo #{count} buffered")

    # Only speak up from the second photo: a lone photo is handled by the
    # existing single-image flow, which sends its own prompt.
    if count >= 2:
        await message.reply_text(
            f"📚 Đã nhận <b>{count}</b> hình — sẽ tự động đọc khi bạn gửi xong.",
            parse_mode="HTML",
        )


async def handle_batch_engine_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Operator picked an engine after every automatic option ran out of quota."""
    query = update.callback_query
    await query.answer()

    if context.user_data.get("bot_state") != BotState.BATCH_SELECTING_ENGINE:
        await query.edit_message_text("⚠️ Trạng thái không hợp lệ. Vui lòng gửi lại ảnh.")
        return

    key = query.data[len(CB_BATCH_ENGINE_PREFIX):]
    options = context.user_data.get("batch_options") or _batch_engine_options()
    images = context.user_data.get("batch_images") or []

    chosen = next((o for o in options if o.key == key), None)
    if chosen is None or not images:
        await query.edit_message_text("⚠️ Không tìm thấy engine hoặc ảnh. Vui lòng gửi lại.")
        context.user_data["bot_state"] = BotState.NORMAL
        return

    # Start from the chosen engine and keep the rest as fallbacks.
    ordered = [chosen] + [o for o in options if o.key != chosen.key]
    await _run_batch_ocr(
        context.bot, query.message.chat_id, query.from_user.id,
        context, images, ordered,
    )


async def handle_batch_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Write the reviewed batch into the "Nháp" draft tab."""
    query = update.callback_query
    await query.answer()

    if context.user_data.get("bot_state") != BotState.BATCH_REVIEW:
        await query.edit_message_text("⚠️ Trạng thái không hợp lệ. Vui lòng gửi lại ảnh.")
        return

    context.user_data["bot_state"] = BotState.BATCH_SAVING
    classified = context.user_data.get("batch_classified") or []
    chat_id = query.message.chat_id

    if not classified:
        await query.edit_message_text("⚠️ Không có dữ liệu để lưu.")
        context.user_data["bot_state"] = BotState.NORMAL
        return

    await query.edit_message_text(
        f"💾 Đang lưu <b>{len(classified)}</b> thiết bị vào sheet "
        f"<b>{draft_sheet_service.DRAFT_TAB_NAME}</b>...",
        parse_mode="HTML",
    )

    results = [
        OCRResult(markdown=m.get("markdown", ""), key_value=m["kv"])
        for m in classified
    ]

    try:
        written = await draft_sheet_service.append_draft_rows(results, "TELEGRAM_BATCH")
    except (SheetsUnavailableError, SheetsWriteError) as exc:
        logging.error(f"[BATCH] Draft write failed: {exc}")
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Lưu vào sheet Nháp thất bại</b>\n\n"
                f"<code>{html.escape(str(exc))}</code>"
            ),
            parse_mode="HTML",
        )
        context.user_data["bot_state"] = BotState.NORMAL
        return
    except Exception:
        logging.exception("[BATCH] Unexpected error writing draft rows")
        await context.bot.send_message(
            chat_id=chat_id,
            text="❌ Không thể lưu dữ liệu. Vui lòng thử lại.",
        )
        context.user_data["bot_state"] = BotState.NORMAL
        return

    logging.info(
        f"[BATCH] Wrote {len(written)} row(s) to '{draft_sheet_service.DRAFT_TAB_NAME}'"
    )

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"✅ <b>Đã lưu {len(written)} thiết bị vào sheet "
            f"{draft_sheet_service.DRAFT_TAB_NAME}.</b>\n\n"
            "Dữ liệu trong sheet Nháp <i>chưa</i> được kiểm tra trùng mã và "
            "<i>chưa</i> có tem QR. Hãy xem lại rồi nhập chính thức khi cần."
        ),
        parse_mode="HTML",
    )

    _reset_batch_state(context)
    await context.bot.send_message(
        chat_id=chat_id,
        text="📷 Sẵn sàng nhận lô ảnh mới.",
        reply_markup=MAIN_MENU_KEYBOARD,
    )


async def handle_batch_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Discard the reviewed batch."""
    query = update.callback_query
    await query.answer()

    await query.edit_message_text("❌ Đã hủy. Không có dữ liệu nào được lưu.")

    _reset_batch_state(context)
    logging.info(f"[BATCH] User {query.from_user.id} cancelled the batch")

    await context.bot.send_message(
        chat_id=query.message.chat_id,
        text="📷 Sẵn sàng nhận lô ảnh mới.",
        reply_markup=MAIN_MENU_KEYBOARD,
    )


def _reset_batch_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Drop every key the batch flow owns and return to the normal state."""
    for key in ("batch_images", "batch_classified", "batch_options",
                "batch_engine_name"):
        context.user_data.pop(key, None)
    context.user_data["bot_state"] = BotState.NORMAL


# ─────────────────────────────────────────────
# Fallback: unexpected text outside EDIT_FIELD state
# ─────────────────────────────────────────────
async def handle_unexpected_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get("waiting_for_location"):
        location_value = update.message.text.strip()
        if not location_value:
            await update.message.reply_text("⚠️ Vị trí không được để trống. Vui lòng nhập lại:")
            return

        user_id = update.effective_user.id
        save_user_location(user_id, location_value, context)
        context.user_data["waiting_for_location"] = False
        safe_val = html.escape(location_value)
        await update.message.reply_text(
            f"📍 Đã thiết lập vị trí mặc định là: <b>{safe_val}</b>\n"
            "Giá trị này sẽ được tự động áp dụng và ghi đè lên vị trí khi OCR kết thúc.",
            parse_mode="HTML"
        )
        return

    await update.message.reply_text(
        "⚠️ Hãy gửi ảnh để bắt đầu, hoặc dùng /cancel để huỷ thao tác hiện tại."
    )


# Main
# ─────────────────────────────────────────────
config_conv_handler = ConversationHandler(
    entry_points=[
        CommandHandler("x", start_config_cmd),
        MessageHandler(filters.Regex(r'^/(x)\b'), start_config_cmd),
    ],
    states={
        CFG_SELECT_FACTORY: [
            CallbackQueryHandler(handle_cfg_factory_choice, pattern="^cf_f:"),
        ],
        CFG_SELECT_WORKSHOP: [
            CallbackQueryHandler(handle_cfg_workshop_choice, pattern="^cf_w:"),
        ],
        CFG_SELECT_LETTER: [
            CallbackQueryHandler(handle_cfg_letter_choice, pattern="^cf_l:"),
        ],
        CFG_SELECT_NUMBER: [
            CallbackQueryHandler(handle_cfg_number_choice, pattern="^cf_n:"),
            CallbackQueryHandler(handle_cfg_back, pattern="^cf_back$"),
        ],
    },
    fallbacks=[
        CommandHandler("cancel", cancel_config),
        CommandHandler("start", start),
    ],
    allow_reentry=True,
)

conv_handler = ConversationHandler(
    entry_points=[
        MessageHandler(filters.PHOTO, handle_photo),
        CommandHandler("f", find_mmtb_cmd),      # /f <mã> — find & edit flow
        # Vietnamese alias: operators kept asking which command edits a machine,
        # and "/f" says nothing to them. Same handler, same argument, so both
        # spellings stay in step by construction.
        CommandHandler(["sua", "edit"], find_mmtb_cmd),
        CommandHandler("n", new_manual_cmd),      # /n — manual add flow
    ],
    states={
        SELECT_ENGINE: [
            CallbackQueryHandler(handle_engine_choice, pattern="^engine:"),
        ],
        CONFIRM_RESULT: [
            CallbackQueryHandler(handle_confirmation, pattern="^confirm:"),
        ],
        EDIT_FIELD: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_field_input),
            CallbackQueryHandler(handle_status_callback,    pattern="^status:"),
            CallbackQueryHandler(handle_edit_keep_callback, pattern="^edit:keep"),
            CallbackQueryHandler(handle_edit_skip_callback, pattern="^edit:skip"),
            # "🚫 Không có thông tin" — blank the field on purpose.
            CallbackQueryHandler(handle_field_clear_callback, pattern=f"^{CB_FIELD_CLEAR}$"),
            CallbackQueryHandler(handle_pick_callback,      pattern=f"^{CB_PICK_PREFIX}"),
            # Name suggestions are shown from this state too (see
            # `_ask_next_field`); without this line the buttons are dropped.
            CallbackQueryHandler(handle_name_suggestion_callback, pattern="^name:"),
            # "Máy không có tem" is offered on the Mã MMTB prompt itself, which
            # is shown from this state — not only from the warning screen.
            CallbackQueryHandler(handle_mmtb_warn_callback, pattern=f"^{CB_MMTB_BLANK}$"),
        ],
        # Field menu: jump straight to one field, or finish / restart.
        EDIT_PICK: [
            CallbackQueryHandler(handle_pick_callback, pattern=f"^{CB_PICK_PREFIX}"),
            # The NOTE prompt is *shown* from this state (see `_prompt_field`), so
            # its buttons land here too. Without this line the menu's
            # "📝 Nhập / sửa ghi chú" button matched no handler and Telegram
            # silently dropped it — nothing happened and nothing was logged.
            CallbackQueryHandler(handle_note_callback, pattern="^note:"),
            # Same reasoning for the machine-name suggestions.
            CallbackQueryHandler(handle_name_suggestion_callback, pattern="^name:"),
            # ...and for the "no plate" button on the Mã MMTB prompt.
            CallbackQueryHandler(handle_mmtb_warn_callback, pattern=f"^{CB_MMTB_BLANK}$"),
            # The "🚫 Không có thông tin" button is shown from this state too
            # (see `_prompt_field`); without this line it would be dropped.
            CallbackQueryHandler(handle_field_clear_callback, pattern=f"^{CB_FIELD_CLEAR}$"),
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_field_input),
        ],
        CONFIRM_SAVE: [
            CallbackQueryHandler(handle_save_confirmation,        pattern="^save:"),
            CallbackQueryHandler(handle_find_save_confirmation,   pattern="^find_save:"),
            CallbackQueryHandler(handle_manual_save_confirmation, pattern="^manual_save:"),
            # The NOTE step pauses the save mid-way, so its buttons arrive while
            # the conversation still sits in CONFIRM_SAVE.
            CallbackQueryHandler(handle_note_callback, pattern="^note:"),
        ],
        # Waiting for the operator to answer the NOTE question.
        ENTER_NOTE: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_note_input),
            CallbackQueryHandler(handle_note_callback, pattern="^note:"),
        ],
        # ── /f find-and-edit states ───────────────────────────────────────
        FIND_ASK_EDIT: [
            CallbackQueryHandler(handle_find_edit_choice, pattern="^find:"),
        ],
        MMTB_WARN: [
            CallbackQueryHandler(
                handle_mmtb_warn_callback,
                pattern=f"^({CB_MMTB_FORCE_SAVE}|{CB_MMTB_EDIT}|{CB_MMTB_BLANK})$",
            ),
        ],
        DUP_WARN: [
            CallbackQueryHandler(handle_dup_warn_callback, pattern=f"^({CB_DUP_FORCE_SAVE}|{CB_DUP_CANCEL})$"),
        ],
        # ── /qrrefresh "một máy" state ────────────────────────────────────
        # `handle_qrrefresh_scope_callback` returns this state, but the state
        # only exists in the `/qrrefresh` ConversationHandler — and PTB keeps
        # one state per conversation *name*. The operator's next message is a
        # plain text code, which that conversation does not accept while it
        # sits in its entry-point state, so `check_update` returned None and
        # the text fell through to `handle_unexpected_text` ("Hãy gửi ảnh để
        # bắt đầu"). Declaring the state here too means whichever conversation
        # holds it, the code is routed to the same handler.
        QRREFRESH_ENTER_CODE: [
            MessageHandler(
                filters.TEXT & ~filters.COMMAND, handle_qrrefresh_code_input
            ),
            CallbackQueryHandler(
                handle_qrrefresh_scope_callback, pattern="^qrrefresh:"
            ),
        ],
    },
    fallbacks=[
        CommandHandler("cancel", cancel),
        CommandHandler("start",  start),
        MessageHandler(filters.PHOTO, handle_photo),  # allow sending a new photo mid-flow
    ],
    allow_reentry=True,
)

# ═════════════════════════════════════════════
# QR deep-link inline buttons
# ═════════════════════════════════════════════
async def handle_qr_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle "Sửa thiết bị này" / "Gửi lại mã QR" from a scanned label."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""
    action, _, code = data.partition(":")
    code = code.strip()
    if not code:
        return ConversationHandler.END

    if action == "qr_again":
        # Fetch the full record first: the label prints six fields plus the
        # inspection date, so sending only {"Mã MMTB": code} produced a label
        # full of "—".
        try:
            record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
        except Exception:
            logging.exception("[QR CALLBACK] Lookup failed for label re-print")
            record = None

        if not record:
            await query.answer(
                "Không tải được dữ liệu thiết bị để in thẻ.", show_alert=True
            )
            return ConversationHandler.END

        sent = await _send_equipment_qr(context, query.message.chat_id, record["kv"])
        if not sent:
            await query.answer("Không tạo được thẻ.", show_alert=True)
        return ConversationHandler.END

    if action == "qr_edit":
        # Reuse the exact /f lookup + confirm + in-place update flow: seed the
        # conversation state and hand control to the FIND_EDIT step.
        try:
            record = await sheet_service.lookup_row_by_mmtb_raise_errors(code)
        except Exception as exc:
            logging.exception("[QR CALLBACK] Lookup failed")
            await query.message.reply_text(
                f"⚠️ Không truy vấn được Google Sheets:\n<code>{html.escape(str(exc))}</code>",
                parse_mode="HTML",
            )
            return ConversationHandler.END

        if not record:
            await query.message.reply_text(
                f"🔍 Không tìm thấy mã <code>{html.escape(code)}</code>.",
                parse_mode="HTML",
            )
            return ConversationHandler.END

        context.user_data["find_kv"] = record["kv"]
        context.user_data["find_row_index"] = record["row_index"]
        context.user_data["find_mmtb_code"] = code

        # Mirror exactly what handle_find_edit_choice() sets up for the shared
        # field-edit loop, so "save" performs an in-place UPDATE, not an append.
        context.user_data["kv"] = dict(record["kv"])
        context.user_data["markdown_text"] = ""
        context.user_data["engine_name"] = "Chỉnh sửa từ QR"
        context.user_data["processing_time"] = "—"
        context.user_data["field_index"] = 0
        context.user_data["is_find_edit"] = True

        await query.edit_message_text(
            "✏️ <b>Bắt đầu sửa thông tin...</b>\n\n"
            "Nhập giá trị mới hoặc bấm nút <b>Giữ nguyên</b> để giữ giá trị cũ.",
            parse_mode="HTML",
        )
        return await _ask_next_field(context, query.message.chat_id)


    return ConversationHandler.END


# ═════════════════════════════════════════════
# Global error handler
# ═════════════════════════════════════════════
async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Keep the bot alive on transient network / polling conflicts.

    A 409 ``Conflict`` (two instances polling the same token) is logged once
    instead of flooding the log with a traceback every few seconds.
    """
    error = context.error

    if isinstance(error, Conflict):
        if not context.bot_data.get("_conflict_logged"):
            context.bot_data["_conflict_logged"] = True
            logging.error(
                "[BOT] 409 Conflict — another instance is polling with this token. "
                "Stop the duplicate process (see scratch/kill_bots.py)."
            )
        return

    if isinstance(error, NetworkError):
        logging.warning(f"[BOT] Network error (retried automatically): {error}")
        return

    if isinstance(error, TelegramError):
        logging.warning(f"[BOT] Telegram error: {error}")
        return

    logging.error("[BOT] Unhandled exception", exc_info=error)


# ═════════════════════════════════════════════
# Deployment helpers: reachability probe + keep-alive endpoint
# ═════════════════════════════════════════════
TELEGRAM_API_ROOT = "https://api.telegram.org"


def check_telegram_reachable(timeout: float = 10.0) -> bool:
    """Best-effort one-shot TCP/HTTP probe used only to produce a clear log line.

    A True result does not guarantee ``getUpdates`` will work, but a False result
    almost always means TCP to Telegram is blocked (ISP/firewall) — which
    otherwise surfaces as a wall of ``httpx.ConnectTimeout`` tracebacks.
    """
    try:
        httpx.get(TELEGRAM_API_ROOT, timeout=timeout)
        return True
    except Exception as exc:
        logging.error(
            "[BOT] Cannot reach %s (%s). Outbound TCP 443 to Telegram is blocked "
            "— enable a VPN / set TELEGRAM_PROXY, or deploy on a host with free "
            "outbound access (e.g. Render).",
            TELEGRAM_API_ROOT,
            type(exc).__name__,
        )
        return False


async def _keepalive_handler(application):
    """Health payload for uptime pingers (Cloudflare Worker cron, etc.).

    Returns ``(body, status_code)``. Reports 200 only once Telegram polling is
    actually running, so a pinger does not mark the instance healthy while it is
    still booting.
    """
    bot_ready = bool(application is not None and getattr(application, "running", False))
    body = {
        "service": "equipment-ocr-bot",
        "status": "healthy" if bot_ready else "starting",
        "telegram_polling": bot_ready,
        "settings_file": os.path.abspath(_SETTINGS_PATH),
    }
    return body, (200 if bot_ready else 503)


def _build_keepalive_app(application):
    """Tiny ASGI app (no web framework addition beyond uvicorn/starlette deps).

    Implements exactly what an uptime pinger needs: ``GET /`` and ``GET /health``.
    """
    import json

    async def asgi_app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope.get("path", "/")
        if path in ("/", "/health"):
            body, status = await _keepalive_handler(application)
        else:
            body, status = {"error": "not found"}, 404

        payload = json.dumps(body).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": payload})

    return asgi_app


async def _start_keepalive_server(application) -> None:
    """Serve the keep-alive endpoint on ``$PORT`` in a background task."""
    try:
        import uvicorn
    except ImportError as exc:  # never block the bot on a missing dep
        logging.warning(f"[KEEPALIVE] uvicorn unavailable, keep-alive disabled: {exc}")
        return

    config = uvicorn.Config(
        _build_keepalive_app(application),
        host=KEEPALIVE_HOST,
        port=KEEPALIVE_PORT,
        log_level="warning",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # PTB owns the signal handlers

    task = asyncio.create_task(server.serve(), name="keepalive-server")
    application.bot_data["_keepalive_server"] = server
    application.bot_data["_keepalive_task"] = task

    # Give the listener a moment; report the outcome instead of failing silently.
    for _ in range(50):
        if getattr(server, "started", False):
            logging.info(
                f"[KEEPALIVE] Listening on http://{KEEPALIVE_HOST}:{KEEPALIVE_PORT}/health"
            )
            return
        if task.done():
            exc = task.exception()
            logging.warning(f"[KEEPALIVE] Server stopped early: {exc}")
            return
        await asyncio.sleep(0.1)
    logging.warning("[KEEPALIVE] Server did not report 'started' within 5s.")


async def _stop_keepalive_server(application) -> None:
    server = application.bot_data.pop("_keepalive_server", None)
    task = application.bot_data.pop("_keepalive_task", None)
    if server is not None:
        server.should_exit = True
    if task is not None:
        try:
            await asyncio.wait_for(task, timeout=5)
        except Exception:
            task.cancel()



async def _post_init(application) -> None:
    """PTB hook: runs after ``initialize()`` succeeded and before polling starts."""
    _bootstrap_settings_file()
    logging.info(f"[SETTINGS] User settings store: {os.path.abspath(_SETTINGS_PATH)}")
    if TELEGRAM_PROXY:
        logging.info(f"[BOT] Using outbound proxy for Telegram: {TELEGRAM_PROXY}")
    await _start_keepalive_server(application)
    await _register_bot_commands(application)


#: The command menu Telegram shows when an operator types "/".
#:
#: ``/n`` in particular was reachable only for someone who already knew it
#: existed — the handler worked, but nothing advertised it.
BOT_COMMANDS = [
    ("n",       "Thêm 1 thiết bị thủ công (không cần quét)"),
    ("sua",     "Sửa thông tin thiết bị theo mã MMTB"),
    ("list",    "Danh sách thiết bị theo xưởng"),
    ("x",       "Cấu hình xưởng / vị trí mặc định"),
    ("qr",      "Xuất QR cho một mã MMTB"),
    ("qrrefresh", "Tạo lại QR trong cột QRCODE (1 máy hoặc toàn bộ)"),
    ("top10",   "Xem / nạp lại danh sách mẫu máy (dùng khi thêm máy bằng /n)"),
    ("hdsd",    "Hướng dẫn sử dụng"),
    ("cancel",  "Huỷ thao tác đang làm"),
    ("help",    "Trợ giúp"),
]


async def _register_bot_commands(application) -> None:
    """Publish :data:`BOT_COMMANDS` to Telegram's command menu.

    Best-effort: a failure here only costs the menu, so it must never stop
    polling from starting.
    """
    try:
        await application.bot.set_my_commands(
            [BotCommand(command, description) for command, description in BOT_COMMANDS]
        )
        logging.info(f"[BOT] Registered {len(BOT_COMMANDS)} commands in the menu")
    except Exception as exc:  # pragma: no cover - network dependent
        logging.warning(f"[BOT] Could not register the command menu: {exc}")


async def _post_shutdown(application) -> None:
    await _stop_keepalive_server(application)

from bot.bootstrap import run_bot

if __name__ == "__main__":
    run_bot()
    # `run_bot()` owns the whole lifecycle: it validates the token, builds the
    # application from `bot.bootstrap` and blocks in `run_polling()`. Everything
    # below this line is the pre-refactor implementation, kept only because
    # `tests/test_batch_flow.py` still imports this module for the batch
    # handlers that were never ported to `bot/`. Without this exit, a graceful
    # shutdown of `run_polling()` would fall through and start a *second*
    # application with the old handler set — two pollers on one token, which
    # Telegram answers with 409 Conflict and duplicated replies.
    raise SystemExit(0)

    if not BOT_TOKEN:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN is not set. Add it to .env (local) or to the "
            "service's environment variables (Render) before starting the bot."
        )

    # ── Startup diagnostics: one clear log line instead of a traceback wall ──
    if not check_telegram_reachable():
        raise SystemExit(
            "Aborting startup: Telegram API is unreachable from this machine. "
            "See the [BOT] error above."
        )

    builder = ApplicationBuilder().token(BOT_TOKEN)
    if TELEGRAM_PROXY:
        # Telegram-only proxy. Do NOT export HTTPS_PROXY globally — that would
        # also reroute Gemini/Google and localhost API calls.
        telegram_proxy = httpx.Proxy(TELEGRAM_PROXY)
        builder = builder.proxy(telegram_proxy).get_updates_proxy(telegram_proxy)
    app = builder.post_init(_post_init).post_shutdown(_post_shutdown).build()


    # ── Priority group -2: batch collector sees every photo first ────────────
    # It only buffers the photo and never stops propagation, so the single-image
    # flow still receives it when the "batch" turns out to be one photo.
    _batch_handlers["application"] = app
    _batch_handlers["batcher"] = PhotoBatcher(_on_photo_batch)
    app.add_handler(
        MessageHandler(filters.PHOTO, handle_batch_photo),
        group=-2,
    )

    # ── Priority group -1: intercept multi-image photos BEFORE conv_handler ──
    app.add_handler(
        MessageHandler(filters.PHOTO, handle_multi_image_photo),
        group=-1,
    )

    # ── Priority group 0 (default) ────────────────────────────────────────────
    app.add_handler(CommandHandler("start",  start))
    app.add_handler(CommandHandler("help",   help_cmd))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("qr",     qr_cmd))
    # Rebuild the QRCODE cell (column H) from the row's current data — the only
    # way to refresh a row that was edited directly in Google Sheets.
    # `/qrrefresh` with no argument asks for the scope first (whole sheet or one
    # machine), so the picker and the code prompt live in a conversation.
    #
    # The picker buttons must be handled *inside* this conversation: a plain
    # handler's return value is discarded, so a global `CallbackQueryHandler`
    # answering `qrrefresh:one` would show the prompt but never store
    # `QRREFRESH_ENTER_CODE` — the operator's next message then matched no
    # handler and the global fallback replied "Hãy gửi ảnh để bắt đầu".
    # `allow_reentry` lets the command be re-typed while the conversation is
    # already waiting for a code.
    app.add_handler(ConversationHandler(
        entry_points=[
            CommandHandler(["qrrefresh", "taoqrcode", "refreshqr"], qrrefresh_cmd),
        ],
        states={
            QRREFRESH_ENTER_CODE: [
                CallbackQueryHandler(
                    handle_qrrefresh_scope_callback, pattern="^qrrefresh:"
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, handle_qrrefresh_code_input
                ),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
        allow_reentry=True,
        name="qrrefresh_conversation",
    ))
    app.add_handler(CommandHandler("the",    qr_cmd))
    # Machine-name templates: `/top10` shows the cached list, `/top10 reload`
    # re-reads the tab. Registered as a plain handler because it never needs to
    # wait for a follow-up message.
    #
    # Only ASCII aliases: Telegram rejects a command name outside `[a-z0-9_]`,
    # and `CommandHandler` raises at import time — which crashed the whole bot
    # on startup when `/mẫu` was registered. `/mau` is the unaccented spelling
    # operators type anyway.
    app.add_handler(CommandHandler(["top10", "mau"], top10_cmd))

    # ── Guide + equipment list ────────────────────────────────────────────────
    # `/hdsd` is the Vietnamese spelling operators actually type; `/huongdan` and
    # `/guide` are kept so an English speaker is not stranded.
    app.add_handler(CommandHandler(["hdsd", "huongdan", "guide"], hdsd_cmd))
    app.add_handler(CallbackQueryHandler(handle_guide_callback, pattern="^guide:"))
    app.add_handler(CommandHandler(["list", "ds", "danhsach"], list_cmd))
    app.add_handler(CallbackQueryHandler(handle_list_callback, pattern="^list(page)?:"))

    # ── QR deep-link inline buttons (edit / re-send label) ────────────────────
    app.add_handler(CallbackQueryHandler(handle_qr_callback, pattern="^qr_(edit|again):"))

    # ── Global error handler: keeps 409/NetworkError noise out of the log ─────
    app.add_error_handler(handle_error)


    # ── Main menu ReplyKeyboard text buttons ──────────────────────────────────
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^📚 Đọc nhiều hình$'),
        handle_enter_multi_image,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(f'^{re.escape(MENU_TEXT_LIST)}$'),
        handle_menu_list_button,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(f'^{re.escape(MENU_TEXT_GUIDE)}$'),
        handle_menu_guide_button,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^📷 Đọc 1 hình$'),
        handle_main_menu_single,
    ))

    # ── Multi-image flow text buttons ─────────────────────────────────────────
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^↩️ Trở về$'),
        handle_multi_go_back,
    ))
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^▶️ Tiến hành đọc$'),
        handle_multi_proceed,
    ))

    # ── Multi-image inline callbacks ──────────────────────────────────────────
    app.add_handler(CallbackQueryHandler(handle_multi_engine_choice,  pattern="^multi_engine:"))
    app.add_handler(CallbackQueryHandler(handle_multi_save_confirm,    pattern=f"^{CB_MULTI_SAVE}$"))
    app.add_handler(CallbackQueryHandler(handle_multi_cancel,          pattern=f"^{CB_MULTI_CANCEL}$"))

    # ── Auto-engine batch flow callbacks ──────────────────────────────────────
    app.add_handler(CallbackQueryHandler(
        handle_batch_engine_choice, pattern=f"^{CB_BATCH_ENGINE_PREFIX}"))
    app.add_handler(CallbackQueryHandler(
        handle_batch_save,   pattern=f"^{CB_BATCH_SAVE}$"))
    app.add_handler(CallbackQueryHandler(
        handle_batch_cancel, pattern=f"^{CB_BATCH_CANCEL}$"))

    # ── Existing handlers (unchanged) ─────────────────────────────────────────
    app.add_handler(config_conv_handler)
    app.add_handler(MessageHandler(filters.Regex(r'^/ws\b'), ws_redirect_cmd))
    app.add_handler(MessageHandler(filters.Regex(r'^/(l)\b'), set_location_cmd))
    app.add_handler(conv_handler)
    app.add_handler(CallbackQueryHandler(handle_position_adjustment_callback, pattern="^pos_set:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_unexpected_text))

    logging.info(f"Bot running | Paddle: {PADDLE_ENDPOINT if PADDLE_ENABLED else 'disabled (no credentials)'} | Gemini: {GEMINI_ENDPOINT}")
    app.run_polling(
        # A container/deploy host may take a few seconds before outbound DNS and
        # routing settle. The default (bootstrap_retries=0) aborts immediately
        # with "Failed run number 0 of 0"; retry instead of dying.
        bootstrap_retries=10,
        # Never drop queued updates: an operator photo sent while the bot was
        # restarting must still be parsed once polling resumes.
        drop_pending_updates=False,
    )