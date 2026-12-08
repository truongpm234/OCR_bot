"""The OCR prompt must state the rules the shop floor depends on.

The prompt is the only place the label conventions are written down for the
model. If someone trims it back to "extract these fields", the bot silently
returns the *old* printed workshop and position again — the exact bug this
prompt exists to prevent. These tests fail loudly if that happens.

They assert the *rules*, not the wording, so the prompt can be rephrased freely
as long as the meaning survives.
"""

import pytest

from app.helpers import OCR_PROMPT, EquipmentOCRResult


# ── The priority rule ────────────────────────────────────────────────────────

def test_the_prompt_states_a_source_priority_rule():
    """Without this, the model reads the stale printed plate."""
    assert "SOURCE PRIORITY" in OCR_PROMPT


def test_the_prompt_says_handwriting_wins():
    lowered = OCR_PROMPT.lower()
    assert "handwritten" in lowered
    assert "wins" in lowered or "override" in lowered


def test_the_prompt_names_the_text_box_as_newer_data():
    """The operator's update is a white text box stuck over the plate."""
    lowered = OCR_PROMPT.lower()
    assert "text box" in lowered
    assert "newer" in lowered


def test_the_prompt_warns_that_the_printed_plate_is_stale():
    lowered = OCR_PROMPT.lower()
    assert "stale" in lowered or "old data" in lowered


def test_the_prompt_carries_the_worked_example():
    """A concrete example is what makes the rule unambiguous for the model."""
    assert "ah3" in OCR_PROMPT
    assert "e18-19" in OCR_PROMPT
    assert "RHT1 D10" in OCR_PROMPT


# ── Field formats ────────────────────────────────────────────────────────────

def test_the_prompt_lists_the_workshop_prefixes():
    for prefix in ("AH", "LA", "MT", "NS", "VT"):
        assert prefix in OCR_PROMPT


def test_the_prompt_explains_the_position_format():
    lowered = OCR_PROMPT.lower()
    assert "column" in lowered
    assert "E18-19" in OCR_PROMPT


def test_the_prompt_lists_the_status_abbreviations():
    for code in ("HDBT", "KHĐ", "KXĐ"):
        assert code in OCR_PROMPT


def test_the_prompt_tells_the_model_not_to_force_an_unknown_status():
    """Flexibility: a status outside the table must be copied, not coerced."""
    lowered = OCR_PROMPT.lower()
    assert "verbatim" in lowered or "as written" in lowered


def test_the_prompt_forbids_inventing_values():
    assert "NEVER INVENT" in OCR_PROMPT


def test_the_prompt_asks_for_the_handwritten_text_in_the_markdown():
    lowered = OCR_PROMPT.lower()
    assert "markdown" in lowered
    assert "handwritten" in lowered


# ── Schema ───────────────────────────────────────────────────────────────────

def test_the_schema_has_a_status_field():
    """Without it the model has nowhere to put the status it just read."""
    assert "status" in EquipmentOCRResult.model_fields


def test_the_status_field_defaults_to_empty():
    """A label with no status must not force the model to invent one."""
    assert EquipmentOCRResult.model_fields["status"].default == ""


def test_the_schema_documents_the_workshop_format():
    description = EquipmentOCRResult.model_fields["xuong"].description
    assert "AH3" in description


def test_the_schema_documents_the_position_format():
    description = EquipmentOCRResult.model_fields["vi_tri"].description
    assert "E18-19" in description


# ── Cost ─────────────────────────────────────────────────────────────────────

def test_the_prompt_stays_short_enough_to_keep_ocr_fast():
    """The rules must not turn into a wall of text that slows every call.

    ~2.1k characters is a few hundred tokens — negligible next to the image,
    and it adds no extra API call. This bound catches accidental bloat.
    """
    assert len(OCR_PROMPT) < 4000
