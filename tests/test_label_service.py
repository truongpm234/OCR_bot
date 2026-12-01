"""Tests for the printable equipment label (``bot.services.label_service``).

Deliberately narrow: the label must be printable (correct physical QR size),
readable in Vietnamese, and must never break a save. One test per guarantee.
"""
import io

import pytest
import qrcode
from PIL import Image

from bot.services import label_service as ls

KV = {
    "machine_name": "Nguyên hàn máy hàn Triệu ĐH",
    "Mã MMTB": "B22402382",
    "Model": "1500TA3 (AH)",
    "Xưởng": "AH2",
    "Vị trí": "B11-12",
    "status": "Không xác định",
    "NGÀY KIỂM TRA": "01/12/2026",
}


# ─────────────────────────────────────────────────────────────────────────────
# Physical size — the whole point of the label
# ─────────────────────────────────────────────────────────────────────────────


def test_qr_is_exactly_three_centimetres_at_print_dpi():
    """A 3 cm QR at 300 DPI is what makes the label scannable once printed."""
    qr = ls.build_qr_block("https://t.me/eqparsing_bot?start=B22402382")

    assert qr is not None
    assert qr.width == qr.height, "QR must be square"

    cm = qr.width / (ls.PRINT_DPI / 2.54)
    assert cm == pytest.approx(3.0, abs=0.02)


def test_label_png_carries_print_dpi_metadata():
    """"Print at 100%" only yields 3 cm when the PNG declares its DPI."""
    buf = ls.build_label_image(KV, "eqparsing_bot")

    image = Image.open(buf)
    dpi = image.info.get("dpi")
    assert dpi is not None
    assert dpi[0] == pytest.approx(300, abs=1)


def test_rendered_qr_matches_expected_matrix():
    """Sample every module centre: any mismatch means a real scanner fails.

    This catches the classic bugs — resizing with interpolation, a wrong quiet
    zone, or a one-pixel offset — none of which change the file size.
    """
    payload = "https://t.me/eqparsing_bot?start=B22402382"
    img = ls.build_qr_block(payload)

    expected = qrcode.QRCode(
        error_correction=ls._error_level(), border=ls.QR_BORDER_MODULES
    )
    expected.add_data(payload)
    expected.make(fit=True)
    matrix = expected.get_matrix()

    n = len(matrix)
    module = img.width / n
    px = img.load()

    mismatches = 0
    for row in range(n):
        for col in range(n):
            cx = min(int((col + 0.5) * module), img.width - 1)
            cy = min(int((row + 0.5) * module), img.height - 1)
            if (px[cx, cy][0] < 128) != matrix[row][col]:
                mismatches += 1

    assert mismatches == 0, f"{mismatches}/{n * n} modules render wrong"


def test_quiet_zone_is_white():
    """Printers and scanners need the blank margin around the code."""
    img = ls.build_qr_block("https://t.me/eqparsing_bot?start=B22402382")
    w, h = img.size

    for corner in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
        assert img.getpixel(corner)[0] > 200


# ─────────────────────────────────────────────────────────────────────────────
# Vietnamese text
# ─────────────────────────────────────────────────────────────────────────────


def test_vietnamese_diacritics_render_with_bundled_font():
    """The bundled font must be used, not Pillow's glyph-less default."""
    font = ls.load_font(32)
    font_file = getattr(font, "path", "") or ""

    assert font_file.endswith(".ttf"), "fell back to Pillow's default bitmap font"

    # Compare the glyph the font maps a Vietnamese character to against the
    # glyph it uses for a codepoint no font provides (.notdef). If "ộ" maps to
    # .notdef the character is missing and would print as a box/blank.
    notdef = font.getmask("\U000E0FFF")
    odot = font.getmask("ộ")

    assert odot.getbbox() is not None, "ộ rendered nothing"
    assert bytes(odot) != bytes(notdef), "ộ fell back to the .notdef glyph"

    # And it must be a real, non-empty mark narrower than a wide Latin letter.
    assert 0 < font.getbbox("ộ")[2] < font.getbbox("W")[2]


def test_label_draws_diacritics_not_blank_boxes():
    """Two different accented values must produce different pixels."""
    a = ls.build_label_image({**KV, "Model": "Máy hàn"}, "bot")
    b = ls.build_label_image({**KV, "Model": "Máy tiện"}, "bot")

    assert a.getvalue() != b.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
# Contracts: never raise, degrade gracefully
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kv", [None, {}, {"Mã MMTB": ""}])
def test_missing_fields_do_not_crash(kv):
    """A half-empty OCR result still produces a printable label."""
    buf = ls.build_label_image(kv, "bot")
    if kv:
        assert buf is not None
        assert buf.getvalue().startswith(b"\x89PNG")
    else:
        assert buf is None


def test_missing_font_falls_back_instead_of_raising(monkeypatch):
    """Render (Linux) must not explode if assets/fonts is not deployed."""
    monkeypatch.setattr(ls, "_FONT_DIR", ls.Path("Z:/definitely/not/here"))
    monkeypatch.setenv("LABEL_FONT_PATH", "")
    monkeypatch.setattr(ls, "_font_candidates", lambda bold: [])

    font = ls.load_font(20)
    assert font is not None  # Pillow default, plus a logged warning

    buf = ls.build_label_image(KV, "bot")
    assert buf is not None, "label must still render without the bundled font"


def test_label_disabled_returns_none(monkeypatch):
    monkeypatch.setenv("LABEL_ENABLED", "false")

    assert ls.build_label_image(KV, "bot") is None
    assert ls.format_equipment_label(KV, "bot") is None


def test_qr_enabled_false_also_disables_the_label(monkeypatch):
    """The label contains a QR, so the master switch must turn it off too."""
    monkeypatch.setenv("LABEL_ENABLED", "true")
    monkeypatch.setenv("QR_ENABLED", "false")

    assert ls.build_label_image(KV, "bot") is None
    assert ls.format_equipment_label(KV, "bot") is None


def test_format_returns_buffer_and_html_caption():
    result = ls.format_equipment_label(KV, "eqparsing_bot")

    assert result is not None
    buffer, caption = result
    assert isinstance(buffer, io.BytesIO)
    assert buffer.name.endswith(".png")
    assert "B22402382" in caption
    assert "3×3 cm" in caption


def test_telegram_size_limits():
    """Telegram photos must be <= 10 MB and <= 4096 px per side."""
    image = Image.open(ls.build_label_image(KV, "bot"))

    assert image.width <= 4096 and image.height <= 4096
    assert len(ls.build_label_image(KV, "bot").getvalue()) < 10 * 1024 * 1024


def test_signature_payload_embeds_the_fields_not_a_deep_link():
    """Printing a label must yield a self-contained code, with or without a bot."""
    for username in ("eqparsing_bot", ""):
        payload = ls._signature_payload(KV, username)

        assert "t.me" not in payload
        assert payload.startswith("MMTB|")
        assert "B22402382" in payload
        # All seven fields are present.
        assert len(payload.split("|")) == 8
