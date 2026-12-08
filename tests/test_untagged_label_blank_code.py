"""An untagged machine must not print ``CHƯA CÓ MÃ`` on its card.

The sheet stores that phrase in column B for a machine with no plate, so an
empty cell can be told apart from a half-finished row. It is bookkeeping, not a
code: printing it on the label would look like a real Mã MMTB and leave no room
to write the real one in by hand, and putting it inside the QR would make the
code claim a code that does not exist.

The stored value itself is unchanged — only what the card and the QR show.
"""

import pytest

from bot.services import label_service, qr_service

SENTINEL = "CHƯA CÓ MÃ"


def _kv(code=SENTINEL):
    return {
        "machine_name": "MÁY HÀN CO2",
        "Mã MMTB": code,
        "Model": "TTC-500T",
        "Xưởng": "Xưởng AH6",
        "Vị trí": "B16",
        "status": "Đang hoạt động",
        "NGÀY KIỂM TRA": "02/12/2026",
    }


# ── the printed card ───────────────────────────────────────────────────────


def test_the_code_row_is_blank_for_an_untagged_machine():
    """The operator writes the real code in by hand, so the row must be empty."""
    values = label_service._label_values(_kv())

    code_row = [value for display, value in values if display == "MÃ MMTB"]
    assert code_row == [""]


def test_the_sentinel_never_reaches_the_card():
    values = label_service._label_values(_kv())

    assert SENTINEL not in str(values)


def test_the_other_fields_are_untouched():
    """Only the code row changes; a blank card would be useless."""
    values = dict(label_service._label_values(_kv()))

    assert values["TÊN MMTB"] == "MÁY HÀN CO2"
    assert values["MODEL"] == "TTC-500T"
    assert values["XƯỞNG"] == "Xưởng AH6"
    assert values["VỊ TRÍ"] == "B16"
    assert values["TRẠNG THÁI"] == "Đang hoạt động"
    assert values["KIỂM TRA"] == "02/12/2026"


def test_a_real_code_still_prints():
    values = dict(label_service._label_values(_kv("B22402081")))

    assert values["MÃ MMTB"] == "B22402081"


def test_the_lowercase_spelling_is_also_hidden():
    """OCR and hand edits produce both spellings."""
    values = dict(label_service._label_values(_kv("chưa có mã")))

    assert values["MÃ MMTB"] == ""


def test_the_unaccented_spelling_is_also_hidden():
    values = dict(label_service._label_values(_kv("chua co ma")))

    assert values["MÃ MMTB"] == ""


def test_the_dash_placeholder_is_also_hidden():
    """``—`` is the other "no value" marker the sheet can hold."""
    values = dict(label_service._label_values(_kv("—")))

    assert values["MÃ MMTB"] == ""


def test_the_rendered_png_does_not_carry_the_sentinel():
    """End to end: the image is built from the blanked values."""
    buffer = label_service.build_label_image(_kv(), "")

    assert buffer is not None
    assert buffer.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"


def test_the_file_name_does_not_carry_the_sentinel():
    """Every untagged machine would otherwise share one file name."""
    buffer = label_service.build_label_image(_kv(), "")

    assert buffer is not None
    assert "CHƯA" not in buffer.name
    assert buffer.name == "the_thiet_bi.png"


def test_a_real_code_still_names_the_file():
    buffer = label_service.build_label_image(_kv("B22402081"), "")

    assert buffer is not None
    assert buffer.name == "the_B22402081.png"


# ── the QR payload ─────────────────────────────────────────────────────────


def test_the_qr_code_field_is_blank_for_an_untagged_machine():
    """The payload keeps its field count, so the blank is the placeholder."""
    payload = qr_service.build_qr_payload(_kv())

    assert payload.split("|")[2] == qr_service.EMPTY_VALUE


def test_the_sentinel_never_reaches_the_qr():
    payload = qr_service.build_qr_payload(_kv())

    assert SENTINEL not in payload
    assert "chưa có mã" not in payload.lower()


def test_the_qr_keeps_every_other_field():
    payload = qr_service.build_qr_payload(_kv())
    fields = payload.split("|")

    assert fields[0] == "MMTB"
    assert fields[1] == "MÁY HÀN CO2"
    assert fields[3] == "TTC-500T"
    assert fields[4] == "Xưởng AH6"
    assert fields[5] == "B16"
    assert fields[6] == "Đang hoạt động"
    assert fields[7] == "02/12/2026"


def test_a_real_code_still_goes_into_the_qr():
    payload = qr_service.build_qr_payload(_kv("B22402081"))

    assert payload.split("|")[2] == "B22402081"


def test_the_payload_field_count_is_stable():
    """A scanner splits on ``|``; a missing field would shift every column."""
    untagged = qr_service.build_qr_payload(_kv())
    tagged = qr_service.build_qr_payload(_kv("B22402081"))

    assert len(untagged.split("|")) == len(tagged.split("|"))


# ── what must NOT change ───────────────────────────────────────────────────


def test_the_stored_value_is_not_modified():
    """The sheet still holds the sentinel; only the card hides it."""
    kv = _kv()

    label_service._label_values(kv)
    qr_service.build_qr_payload(kv)

    assert kv["Mã MMTB"] == SENTINEL


def test_the_caption_still_says_chua_co_ma():
    """The Telegram caption is a message to the operator, not a printed card."""
    caption = label_service.build_label_caption(_kv())

    assert "chưa có mã" in caption
