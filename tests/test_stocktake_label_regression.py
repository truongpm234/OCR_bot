"""Regression: the stock-take label from the shop floor must read correctly.

The photo shows a MÁY HÀN CO2-MIG MAG 503-ECOPOWER plate with a white text box
stuck over it reading ``ah3 , e18-19 hdbt``. The printed plate underneath says
``Xưởng: AH3`` and ``Vị trí: RHT1 D10``.

Before the fix the bot stored the *printed* position (``RHT1 D10``) and no
status at all, because:
* the prompt never said the text box outranks the plate, and
* the response schema had no ``status`` field, so the status was dropped.

These tests drive the real pipeline (normalise -> row) with the values an OCR
engine actually returns, so a regression in either half fails here.
"""

import pytest

from app.helpers import extract_row_data
from app.utils.label_normalizer import (
    STATUS_ACTIVE,
    normalize_label_fields,
    normalize_position,
    normalize_status,
    normalize_workshop,
)

#: What the model returns when it follows the prompt.
OCR_FOLLOWED_PROMPT = {
    "machine_name": "MÁY HÀN CO2-MIG MAG 503-ECOPOWER",
    "Mã MMTB": "B22402379",
    "Model": "MIGMAG-503 ECO",
    "Xưởng": "AH3",
    "Vị trí": "E18-19",
    "status": "HDBT",
}

#: What the model returns when it ignores the prompt and copies the text box
#: verbatim, lower case and all. The normaliser must still produce the same row.
OCR_VERBATIM = {
    "machine_name": "MÁY HÀN CO2-MIG MAG 503-ECOPOWER",
    "Mã MMTB": "B22402379",
    "Model": "MIGMAG-503 ECO",
    "Xưởng": "ah3",
    "Vị trí": "e18-19",
    "status": "hdbt",
}


def test_the_text_box_values_are_normalised():
    assert normalize_workshop("ah3") == "AH3"
    assert normalize_position("e18-19") == "E18-19"
    assert normalize_status("hdbt") == STATUS_ACTIVE


def test_the_verbatim_reading_produces_the_correct_row():
    """Lower-case handwriting must land in the sheet in canonical form."""
    row = extract_row_data(OCR_VERBATIM)

    assert row[3] == "AH3"          # XƯỞNG
    assert row[4] == "E18-19"       # VỊ TRÍ
    assert row[5] == STATUS_ACTIVE  # TRẠNG THÁI


def test_the_prompt_following_reading_produces_the_same_row():
    """Both readings must converge — the normaliser is the safety net."""
    assert extract_row_data(OCR_FOLLOWED_PROMPT)[:6] == extract_row_data(OCR_VERBATIM)[:6]


def test_the_stale_printed_position_is_not_what_we_store():
    """``RHT1 D10`` is the old plate; it must not reach the sheet."""
    row = extract_row_data(OCR_VERBATIM)

    assert row[4] != "RHT1 D10"
    assert row[4] == "E18-19"


def test_the_code_and_model_are_untouched():
    """Identifiers are copied exactly; normalising them would corrupt them."""
    row = extract_row_data(OCR_VERBATIM)

    assert row[1] == "B22402379"
    assert row[2] == "MIGMAG-503 ECO"


def test_a_label_without_a_status_leaves_the_column_empty():
    """The bot fills its own default; the OCR layer must not guess."""
    kv = dict(OCR_VERBATIM)
    kv.pop("status")

    row = extract_row_data(kv)

    assert row[5] == ""


def test_an_unusual_status_survives_the_whole_pipeline():
    """Flexibility: a status outside the table is recorded, not discarded."""
    kv = dict(OCR_VERBATIM)
    kv["status"] = "Chờ phụ tùng"

    row = extract_row_data(kv)

    assert row[5] == "Chờ phụ tùng"


def test_normalize_label_fields_is_safe_to_apply_twice():
    """The normaliser runs at the API boundary *and* at the sheet writer."""
    once = normalize_label_fields(dict(OCR_VERBATIM))
    twice = normalize_label_fields(dict(once))

    assert once == twice
