"""Conversation states and multi-image bot state machine."""

from enum import Enum

# ─────────────────────────────────────────────
# Conversation States
# ─────────────────────────────────────────────
#: ``SELECT_STATUS`` used to sit between OCR and confirmation. It was removed:
#: it was the only state that accepted nothing but its own buttons, so typing a
#: status by hand matched no handler and fell through to the global fallback
#: ("Hãy gửi ảnh để bắt đầu"), throwing away the OCR result. The status is now
#: defaulted (see :data:`DEFAULT_STATUS`) and changed from the correction loop.
SELECT_ENGINE, CONFIRM_RESULT, EDIT_FIELD, CONFIRM_SAVE, FIND_ASK_EDIT, MMTB_WARN, DUP_WARN = range(7)
CFG_SELECT_FACTORY, CFG_SELECT_WORKSHOP, CFG_SELECT_LETTER, CFG_SELECT_NUMBER = range(8, 12)
#: Menu listing every editable field, so one tap jumps straight to it.
EDIT_PICK = 12
#: Waiting for the operator to type the free-text NOTE. Kept apart from
#: EDIT_FIELD because that state routes through the FIELDS array, and NOTE is
#: not one of the six OCR fields.
ENTER_NOTE = 13
#: Waiting for the operator to type a machine's MODEL at the start of /n.
MANUAL_ENTER_MODEL = 14
#: Waiting for the operator to type the machine's name after tapping "Thêm model ...".
MANUAL_ENTER_NAME = 15
#: Conversation state while the operator types the Mã MMTB to refresh.
QRREFRESH_ENTER_CODE = 91


# ─────────────────────────────────────────────
# Bot State Machine
# ─────────────────────────────────────────────
class BotState(str, Enum):
    NORMAL                      = "normal"
    MULTI_IMAGE_COLLECTING      = "multi_image_collecting"
    MULTI_IMAGE_SELECTING_MODEL = "multi_image_selecting_model"
    MULTI_IMAGE_PROCESSING      = "multi_image_processing"
    MULTI_IMAGE_REVIEW          = "multi_image_review"
    MULTI_IMAGE_SAVING          = "multi_image_saving"
