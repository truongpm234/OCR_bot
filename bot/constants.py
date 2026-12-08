"""Callback data, field definitions, status choices, and command menu constants."""

from typing import Dict, List, Tuple

from bot.ui import field_picker as _picker

#: Text button → the same handler as the command it mirrors.
MENU_TEXT_LIST = "📋 Danh sách thiết bị"
MENU_TEXT_GUIDE = "📖 Hướng dẫn"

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

#: ``user_data`` key holding the resolved suggestion list for this conversation.
#:
#: The callback carries only an index (Telegram caps ``callback_data`` at 64
#: bytes, far too small for a Vietnamese machine name), so the list has to be
#: kept here to resolve it. It is per-conversation on purpose: the sheet may
#: change between two `/n` runs and a stale list would offer a deleted name.
NAME_SUGGESTIONS_KEY = "name_suggestions"

#: NOTE is deliberately **not** in :data:`FIELDS`. Those six fields are the OCR
#: card the operator confirms; NOTE is free text that belongs to the human, not
#: to the photo. It is offered in the field menu (:data:`PICKER_FIELDS`) so the
#: operator can write or clear column G on demand, and pressing "Lưu" never
#: stops to ask about it — an untouched note keeps whatever the row already had.
NOTE_KEY = "note"
NOTE_LABEL = "📝 Ghi chú"
#: Hard cap, matching the sheet cell's practical limit for a one-line note.
NOTE_MAX_LEN = 500

#: Set once the operator has answered the NOTE question for the current record.
#: Without it the save would ask again after a duplicate warning round-trip.
_NOTE_ASKED = "note_asked"

#: Fields the **menu** offers. NOTE is appended because the operator may want to
#: write or clear it there, but it is absent from :data:`FIELDS` so the
#: sequential OCR review never stops to ask for one.
PICKER_FIELDS = FIELDS + [(NOTE_LABEL, NOTE_KEY)]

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
