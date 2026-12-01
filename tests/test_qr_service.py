"""Unit tests for ``bot/services/qr_service.py``.

The module is pure, so these exercise payload shape, link building, field
resolution, and PNG rendering without touching Telegram or Google Sheets.
"""

from datetime import datetime

import pytest

from bot.services import qr_service


KV = {
    "machine_name": "MÁY HÀN EHAVE, CM500 DC",
    "Mã MMTB": "B22402081",
    "Model": "CM-500",
    "Xưởng": "Xưởng AH2",
    "Vị trí": "A23",
    "status": "Đang hoạt động",
}

STAMP = datetime(2026, 11, 12, 9, 15)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in (
        "QR_ENABLED",
        "QR_BOX_SIZE",
        "QR_BORDER",
        "QR_ERROR_CORRECTION",
        "QR_TZ",
        "TELEGRAM_BOT_USERNAME",
    ):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


# ─────────────────────────────────────────────────────────────────────────────
# Payload
# ─────────────────────────────────────────────────────────────────────────────


def test_payload_carries_all_seven_fields_and_no_link(clean_env):
    """The code must be self-contained: scanning it shows data, not a URL.

    ``bot_username`` is still accepted so old call-sites keep working, but it
    must not leak a Telegram deep link into the printed code.
    """
    payload = qr_service.build_qr_payload(KV, bot_username="eqparsing_bot", timestamp=STAMP)

    assert "\n" not in payload
    assert "t.me" not in payload
    assert payload == (
        "MMTB|MÁY HÀN EHAVE, CM500 DC|B22402081|CM-500|Xưởng AH2|A23|Đang hoạt động|12/11/2026"
    )


def test_payload_without_username_has_one_line(clean_env):
    payload = qr_service.build_qr_payload(KV, bot_username="", timestamp=STAMP)

    assert "\n" not in payload
    assert payload.startswith("MMTB|")


def test_empty_fields_become_placeholder(clean_env):
    payload = qr_service.build_qr_payload({"Mã MMTB": "B1"}, timestamp=STAMP)
    parts = payload.split("|")

    # MMTB + 7 fields (name, code, model, plant, position, status, date)
    assert len(parts) == 8
    assert parts[1] == qr_service.EMPTY_VALUE          # machine_name missing
    assert parts[2] == "B1"
    assert parts[6] == qr_service.EMPTY_VALUE          # status missing


def test_pipe_separator_is_sanitised(clean_env):
    kv = dict(KV, machine_name="MÁY A|B\nC")

    payload = qr_service.build_qr_payload(kv, timestamp=STAMP)

    assert "|" in payload                       # separators still present
    assert payload.count("|") == 7              # exactly the 7 field separators
    assert "MÁY A/B C" in payload               # pipe -> "/", newline -> space


def test_none_value_becomes_placeholder(clean_env):
    payload = qr_service.build_qr_payload({"Mã MMTB": "B1", "Model": None}, timestamp=STAMP)

    assert qr_service.EMPTY_VALUE in payload


def test_position_is_uppercased(clean_env):
    payload = qr_service.build_qr_payload(dict(KV, **{"Vị trí": "b3"}), timestamp=STAMP)

    assert "|B3|" in payload


@pytest.mark.parametrize(
    "raw,expected",
    [("b3", "B3"), ("a 23", "A23"), (" A23 ", "A23"), ("B16", "B16"), ("RHT1", "RHT1"), ("", "")],
)
def test_normalize_position(raw, expected):
    assert qr_service.normalize_position(raw) == expected


# ─────────────────────────────────────────────────────────────────────────────
# Field resolution
# ─────────────────────────────────────────────────────────────────────────────


def test_get_field_resolves_aliases(clean_env):
    assert qr_service._get_field({"xuong": "Xưởng AH2"}, "Xưởng") == "Xưởng AH2"
    assert qr_service._get_field({"PX": "Xưởng AH6"}, "Xưởng") == "Xưởng AH6"
    assert qr_service._get_field({"ma mmtb": "B1"}, "Mã MMTB") == "B1"
    assert qr_service._get_field({"Vi Tri": "A1"}, "Vị trí") == "A1"


def test_get_field_missing_returns_empty(clean_env):
    assert qr_service._get_field({}, "Model") == ""
    assert qr_service._get_field(None, "Model") == ""


# ─────────────────────────────────────────────────────────────────────────────
# Links
# ─────────────────────────────────────────────────────────────────────────────


def test_build_telegram_link(clean_env):
    assert (
        qr_service.build_telegram_link("@eqparsing_bot", "B22402081")
        == "https://t.me/eqparsing_bot?start=B22402081"
    )


@pytest.mark.parametrize("username,code", [("", "B1"), ("bot", ""), ("", "")])
def test_build_telegram_link_incomplete(username, code):
    assert qr_service.build_telegram_link(username, code) == ""


def test_link_skipped_for_sentinel_code(clean_env):
    assert qr_service.build_telegram_link("bot", "CHƯA CÓ MÃ") == ""


def test_payload_omits_link_for_sentinel_code(clean_env):
    payload = qr_service.build_qr_payload(
        {"Mã MMTB": "CHƯA CÓ MÃ"}, bot_username="bot", timestamp=STAMP
    )
    assert "\n" not in payload


# ─────────────────────────────────────────────────────────────────────────────
# Image rendering
# ─────────────────────────────────────────────────────────────────────────────

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_build_qr_image_returns_png(clean_env):
    buffer = qr_service.build_qr_image("hello")

    assert buffer is not None
    assert buffer.getvalue()[:8] == PNG_MAGIC
    assert buffer.name.endswith(".png")


def test_build_qr_image_empty_payload(clean_env):
    assert qr_service.build_qr_image("") is None
    assert qr_service.build_qr_image("   ") is None


def test_qr_disabled_returns_none(clean_env):
    clean_env.setenv("QR_ENABLED", "false")

    assert qr_service.build_qr_image("hello") is None
    assert qr_service.format_equipment_qr(KV, "bot") is None
    assert qr_service.format_batch_qr([KV], "bot") is None


@pytest.mark.parametrize("value", ["0", "no", "FALSE", "False"])
def test_qr_disabled_variants(clean_env, value):
    clean_env.setenv("QR_ENABLED", value)
    assert qr_service.build_qr_image("hello") is None


def test_long_payload_enlarges_box_size(clean_env):
    clean_env.setenv("QR_BOX_SIZE", "4")
    short = qr_service.build_qr_image("x" * 100)
    long = qr_service.build_qr_image("x" * (qr_service.QR_LONG_PAYLOAD_THRESHOLD + 50))

    assert short is not None and long is not None
    from PIL import Image
    import io

    short.seek(0)
    long.seek(0)
    # A longer payload needs more modules, so the image must be bigger.
    assert Image.open(long).width > Image.open(short).width


@pytest.mark.parametrize("level", ["L", "M", "Q", "H", "bogus"])
def test_error_correction_levels_are_accepted(clean_env, level):
    clean_env.setenv("QR_ERROR_CORRECTION", level)
    assert qr_service.build_qr_image("hello") is not None


def test_batch_image_is_a_grid(clean_env):
    buffer = qr_service.build_batch_qr_image(["a" * 40, "b" * 40, "c" * 40])

    assert buffer is not None
    assert buffer.getvalue()[:8] == PNG_MAGIC


def test_batch_image_empty_input(clean_env):
    assert qr_service.build_batch_qr_image([]) is None
    assert qr_service.build_batch_qr_image(["", "  "]) is None


# ─────────────────────────────────────────────────────────────────────────────
# High-level entry points
# ─────────────────────────────────────────────────────────────────────────────


def test_format_equipment_qr_returns_buffer_and_caption(clean_env):
    result = qr_service.format_equipment_qr(KV, "eqparsing_bot")

    assert result is not None
    buffer, caption = result
    assert buffer.getvalue()[:8] == PNG_MAGIC
    assert "B22402081" in caption
    assert "Quét mã QR" in caption


def test_format_batch_qr_lists_codes(clean_env):
    result = qr_service.format_batch_qr([KV, {"Mã MMTB": "B2"}], "eqparsing_bot")

    assert result is not None
    _, caption = result
    assert "B22402081" in caption
    assert "B2" in caption


def test_format_batch_qr_ignores_empty_records(clean_env):
    assert qr_service.format_batch_qr([], "bot") is None
    assert qr_service.format_batch_qr([{}, None], "bot") is None


def test_caption_escapes_html(clean_env):
    result = qr_service.format_equipment_qr(
        {"machine_name": "<script>x</script>", "Mã MMTB": "B1"}, "bot"
    )

    assert result is not None
    _, caption = result
    assert "<script>" not in caption
    assert "&lt;script&gt;" in caption


def test_format_never_raises_on_bad_input(clean_env):
    # Non-string values, missing keys and None records must degrade gracefully.
    assert qr_service.format_equipment_qr(None, "bot") is not None
    assert qr_service.format_equipment_qr({"Mã MMTB": object()}, "bot") is not None
    assert qr_service.format_batch_qr(None, "bot") is None



# ─────────────────────────────────────────────────────────────────────────────
# Bot username resolution
# ─────────────────────────────────────────────────────────────────────────────


def test_username_from_env(clean_env):
    clean_env.setenv("TELEGRAM_BOT_USERNAME", "@my_bot")
    assert qr_service.resolve_bot_username() == "my_bot"


def test_username_from_context_cache(clean_env):
    class Ctx:
        bot_data = {"bot_username": "cached_bot"}

    assert qr_service.resolve_bot_username(Ctx()) == "cached_bot"


def test_username_unknown_returns_empty(clean_env):
    assert qr_service.resolve_bot_username() == ""


async def test_username_async_falls_back_to_get_me(clean_env):
    calls = []

    class Bot:
        async def get_me(self):
            calls.append(1)

            class Me:
                username = "runtime_bot"

            return Me()

    class Ctx:
        bot = Bot()
        bot_data = {}

    assert await qr_service.resolve_bot_username_async(Ctx()) == "runtime_bot"
    assert Ctx.bot_data["bot_username"] == "runtime_bot"
    # Second call must use the cache, not hit the API again.
    assert await qr_service.resolve_bot_username_async(Ctx()) == "runtime_bot"
    assert len(calls) == 1


async def test_username_async_never_raises(clean_env):
    class Bot:
        async def get_me(self):
            raise RuntimeError("network down")

    class Ctx:
        bot = Bot()
        bot_data = {}

    assert await qr_service.resolve_bot_username_async(Ctx()) == ""

