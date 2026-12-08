"""ReplyKeyboard and InlineKeyboardMarkup builders for the Telegram bot."""

from typing import List, Optional

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from app.config.factory_structure import FACTORY_STRUCTURE
from bot.config import (
    GEMINI_MODEL,
    GEMINI_MODEL_2,
    GEMINI_MODEL_3,
    GEMINI_MODEL_4,
    GEMINI_MODEL_5,
    PADDLE_ENABLED,
)
from bot.constants import (
    CB_MULTI_GEMINI_1,
    CB_MULTI_GEMINI_2,
    CB_MULTI_GEMINI_3,
    CB_MULTI_GEMINI_4,
    CB_MULTI_GEMINI_5,
    CB_MULTI_PADDLE,
    FIELDS,
    NOTE_KEY,
    NOTE_LABEL,
    PICKER_FIELDS,
    STATUS_CHOICES,
)
from bot.ui import field_picker as _picker
from bot.ui.messages import GUIDE_SECTIONS
from bot.utils.kv import _get_kv, get_adjacent_positions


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




def status_keyboard(rows: int = 2) -> List[List[InlineKeyboardButton]]:
    """Build the status buttons, ``rows`` per line (last line may be short)."""
    choices = [InlineKeyboardButton(label, callback_data=cb) for label, cb, _v in STATUS_CHOICES]
    rows = max(1, rows)
    return [choices[i:i + rows] for i in range(0, len(choices), rows)]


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


def _build_equipment_card_buttons(code: str) -> InlineKeyboardMarkup:
    buttons = []
    if code:
        buttons.append(
            [InlineKeyboardButton("✏️ Sửa thiết bị này", callback_data=f"qr_edit:{code}")]
        )
    buttons.append([InlineKeyboardButton("🖨️ In lại thẻ (QR 3×3cm)", callback_data=f"qr_again:{code}")])
    return InlineKeyboardMarkup(buttons)


def _guide_keyboard(active: str = "") -> InlineKeyboardMarkup:
    """Buttons for every guide section, marking the one currently open."""
    rows = []
    for key, (title, _detail) in GUIDE_SECTIONS.items():
        label = f"• {title}" if key == active else title
        rows.append([InlineKeyboardButton(label, callback_data=f"guide:{key}")])
    return InlineKeyboardMarkup(rows)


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


def _name_suggestion_rows(suggestions: list) -> list:
    """Inline-keyboard rows for the suggestions, as Telegram buttons."""
    from bot.services import name_suggestion_service

    return [
        [InlineKeyboardButton(label, callback_data=data) for label, data in row]
        for row in name_suggestion_service.build_name_keyboard(suggestions)
    ]


def _field_slot(key: str) -> int:
    """Index of ``key`` inside :data:`FIELDS`, or -1."""
    return _picker.field_slot(FIELDS, key)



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

