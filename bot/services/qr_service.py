"""Pure QR-code generation service for equipment (MMTB) records.

Design contract
---------------
This module is intentionally **pure / dependency-light**:

    kv dict  ->  payload (str)  ->  PNG bytes  ->  Telegram caption (str)

It knows **nothing** about Telegram, Google Sheets, or any application state.
Its only third-party dependencies are ``qrcode`` and ``Pillow``, and ``qrcode``
is imported **lazily** inside :func:`build_qr_image` so that a deployment
missing the package still runs (it simply produces no QR + one warning).

Payload format
--------------
One self-contained line of plain text, readable by **any phone camera with no
network, no app and no backend**:

    MMTB|MÁY HÀN EHAVE, CM500|B22402081|CM-500|Xưởng AH2|A23|Đang hoạt động|12/11/2026

The ``MMTB`` prefix is followed by the seven fields — machine name, code, model,
plant, position, status and inspection date. Scanning a printed label therefore
shows the machine's data immediately; nothing is fetched from Telegram or from
Google Sheets.

A Telegram deep link is **not** part of this payload. :func:`build_telegram_link`
is still exported because the sheet's ``QRCODE`` column uses it to open the bot
from the spreadsheet itself.

Every function here is best-effort: it returns ``None`` instead of raising when
QR generation is impossible, so a broken QR can never break the save flow.
"""

from __future__ import annotations

import io
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Single source of truth for text normalisation (see text_utils module docstring).
from bot.services.text_utils import (
    EMPTY_VALUE,
    is_dedup_exempt,
    normalize,
    normalize_position,
    sanitize,
)

logger = logging.getLogger(__name__)

#: Backwards-compatible private aliases (kept so existing call-sites and tests
#: keep working while the real implementation lives in ``text_utils``).
_normalize = normalize
_sanitize = sanitize

# ─────────────────────────────────────────────────────────────────────────────
# Configuration (read lazily from the environment so tests can monkeypatch it)
# ─────────────────────────────────────────────────────────────────────────────

QR_PREFIX = "MMTB"


#: Payloads longer than this get a larger ``box_size`` so the printed QR stays
#: scannable from a distance instead of becoming a dense, unreadable block.
QR_LONG_PAYLOAD_THRESHOLD = 900

#: Default number of columns used by :func:`build_batch_qr_image`.
DEFAULT_BATCH_COLUMNS = 3
BATCH_GAP_PX = 16
BATCH_MARGIN_PX = 16

#: Field order used for line 1 of the payload. Includes the inspection date so
#: the code is self-contained: scanning it shows all seven fields with no
#: network, no bot and no backend.
_PAYLOAD_FIELD_ORDER: Tuple[str, ...] = (
    "machine_name",
    "Mã MMTB",
    "Model",
    "Xưởng",
    "Vị trí",
    "status",
    "NGÀY KIỂM TRA",
)

#: Human labels used when building the Telegram caption.
_FIELD_LABELS: Dict[str, str] = {
    "machine_name": "🏷️ Tên thiết bị",
    "Mã MMTB": "🔢 Mã MMTB",
    "Model": "📦 Model",
    "Xưởng": "🏭 Xưởng",
    "Vị trí": "📍 Vị trí",
    "status": "⚡ Trạng thái",
    "NGÀY KIỂM TRA": "📅 Ngày kiểm tra",
}

#: Accepted spelling variants for each canonical key. OCR output is noisy, so
#: we resolve field values in several passes (see :func:`_get_field`).
_FIELD_ALIASES: Dict[str, Tuple[str, ...]] = {
    "machine_name": ("machine_name", "tên mmtb", "ten mmtb", "tên thiết bị", "machine name"),
    "Mã MMTB": ("mã mmtb", "ma mmtb", "mã máy", "ma may", "mammtb", "má"),
    "Model": ("model", "mô hình", "mo hinh"),
    "Xưởng": ("xưởng", "xuong", "xương", "px", "phân xưởng", "phan xuong", "nhà máy"),
    "Vị trí": ("vị trí", "vi tri", "vitri", "tri", "v tri"),
    "status": ("status", "trạng thái", "trang thai"),
    "NGÀY KIỂM TRA": (
        "ngày kiểm tra",
        "ngay kiem tra",
        "ngày kt",
        "ngay kt",
        "kiểm tra",
        "kiem tra",
    ),
}

#: Sentinel codes that are allowed to repeat (machine not tagged yet).
#: Imported from ``text_utils`` above; re-exported here for backwards compatibility.



def _is_enabled() -> bool:
    """``QR_ENABLED`` is re-read on every call so it can be toggled at runtime."""
    return os.getenv("QR_ENABLED", "true").strip().lower() not in ("false", "0", "no")


def _box_size() -> int:
    try:
        return max(1, int(os.getenv("QR_BOX_SIZE", "8").strip()))
    except ValueError:
        return 8


def _border() -> int:
    try:
        return max(0, int(os.getenv("QR_BORDER", "2").strip()))
    except ValueError:
        return 2


def _error_correction_level():
    """Return a ``qrcode.constants.ERROR_CORRECT_*`` value from ``QR_ERROR_CORRECTION``.

    ``M`` (~15% recovery) is the default. Use ``Q`` (~25%) or ``H`` (~30%) when
    the label will be printed very small (< 3 cm) or will get dirty.
    """
    import qrcode.constants as qc

    level = os.getenv("QR_ERROR_CORRECTION", "M").strip().upper()
    return {
        "L": qc.ERROR_CORRECT_L,
        "M": qc.ERROR_CORRECT_M,
        "Q": qc.ERROR_CORRECT_Q,
        "H": qc.ERROR_CORRECT_H,
    }.get(level, qc.ERROR_CORRECT_M)


def _now() -> datetime:
    """Timezone-aware ``now()`` so printed labels match the factory clock.

    Falls back to local time when the tz database is unavailable (Windows
    without ``tzdata``) instead of raising.
    """
    tz_name = os.getenv("QR_TZ", "Asia/Ho_Chi_Minh").strip()
    if tz_name:
        try:
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(tz_name))
        except Exception as exc:  # pragma: no cover - depends on host tz data
            logger.debug(f"[QR] ZoneInfo('{tz_name}') unavailable ({exc}); using local time.")
    return datetime.now()


# ─────────────────────────────────────────────────────────────────────────────
# Value helpers
#
# ``normalize`` / ``sanitize`` / ``normalize_position`` now live in
# ``bot.services.text_utils`` and are imported above, so this module and
# ``app/helpers.py`` can never drift apart again.
# ─────────────────────────────────────────────────────────────────────────────


def _get_field(kv: Optional[Dict[str, Any]], key: str) -> str:
    """Resolve a field from a messy OCR ``kv`` dict in three passes.

    1. exact key
    2. diacritic/case-insensitive key match
    3. alias match (``"Xưởng"`` vs ``"xuong"`` / ``"px"`` ...)
    """
    if not kv:
        return ""

    if key in kv and kv[key] is not None:
        return str(kv[key]).strip()

    target = _normalize(key)
    for candidate, value in kv.items():
        if _normalize(candidate) == target:
            return "" if value is None else str(value).strip()

    aliases = {_normalize(alias) for alias in _FIELD_ALIASES.get(key, ())}
    if aliases:
        for candidate, value in kv.items():
            if _normalize(candidate) in aliases:
                return "" if value is None else str(value).strip()

    return ""


# ─────────────────────────────────────────────────────────────────────────────
# Payload / links
# ─────────────────────────────────────────────────────────────────────────────


def resolve_bot_username(context=None) -> str:
    """Resolve the bot username in three escalating steps.

    1. ``TELEGRAM_BOT_USERNAME`` env var (no ``@``)
    2. value cached on ``context.bot_data["bot_username"]`` (see async variant)
    3. empty string -> the QR simply contains line 1 only
    """
    env_username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    if env_username:
        return env_username
    if context is None:
        return ""

    bot_data = getattr(context, "bot_data", None)
    if isinstance(bot_data, dict):
        return str(bot_data.get("bot_username") or "").strip().lstrip("@")
    return ""


async def resolve_bot_username_async(context=None) -> str:
    """Async variant of :func:`resolve_bot_username` that may call ``get_me()``.

    The result is cached on ``context.bot_data`` so we pay at most one
    ``get_me()`` round-trip per application lifetime instead of one per save.
    Never raises: a network failure degrades to line-1-only QR codes.
    """
    cached = resolve_bot_username(context)
    if cached:
        return cached
    if context is None:
        return ""

    try:
        me = await context.bot.get_me()
        username = str(getattr(me, "username", "") or "").strip().lstrip("@")
        if username and isinstance(getattr(context, "bot_data", None), dict):
            context.bot_data["bot_username"] = username
        return username
    except Exception as exc:
        logger.warning(f"[QR] Could not resolve bot username via get_me(): {exc}")
        return ""


def build_telegram_link(username: str, code: str) -> str:
    """Build ``https://t.me/<username>?start=<code>`` (``""`` when incomplete).

    Telegram limits the ``start`` parameter to ~64 characters; only the asset
    code is sent, so the data is always fetched live from the sheet.
    """
    username = (username or "").strip().lstrip("@")
    code = (code or "").strip()
    if not username or not code or is_dedup_exempt(code):
        return ""
    return f"https://t.me/{username}?start={code}"



def build_qr_payload(
    kv: Optional[Dict[str, Any]],
    bot_username: str = "",          # kept for API compatibility, unused
    timestamp: Optional[datetime] = None,
) -> str:
    """Build the self-contained, human-readable single-line payload.

    The code holds the machine's own data, so a phone camera shows the seven
    fields immediately — no bot, no link, no network round-trip:

        MMTB|MÁY HÀN EHAVE, CM500|B22402081|CM-500|Xưởng AH2|A23|Đang hoạt động|01/12/2026

    ``bot_username`` is accepted (and ignored) so older call-sites keep working.
    """
    parts: List[str] = [QR_PREFIX]
    for key in _PAYLOAD_FIELD_ORDER:
        value = _get_field(kv, key)
        if key == "Vị trí":
            value = normalize_position(value)
        # An untagged machine is stored as the sentinel ``CHƯA CÓ MÃ`` so an
        # empty column B can be told apart from a half-finished row. That
        # sentinel is bookkeeping, not data: printing it inside the QR would
        # make the code claim a code that does not exist, and the operator
        # fills the real one in by hand later. The field is left blank instead.
        if key == "Mã MMTB" and is_dedup_exempt(value):
            value = ""
        parts.append(_sanitize(value))

    # Fall back to "today" only when the record carries no inspection date, so
    # the field is never blank on a freshly printed label.
    if parts[-1] in ("", EMPTY_VALUE):
        parts[-1] = (timestamp or _now()).strftime("%d/%m/%Y")

    return "|".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# Image rendering
# ─────────────────────────────────────────────────────────────────────────────


def build_qr_image(payload: str, box_size: Optional[int] = None) -> Optional[io.BytesIO]:
    """Render ``payload`` to a PNG buffer, or ``None`` when it cannot be built.

    ``qrcode`` is imported here (lazily) so a deployment without the package
    still starts; it only loses the QR feature.
    """
    if not _is_enabled():
        return None
    if not payload or not payload.strip():
        return None

    try:
        import qrcode
    except Exception as exc:  # pragma: no cover - depends on environment
        logger.warning(f'[QR] qrcode unavailable ({exc}). pip install "qrcode[pil]"')
        return None

    size = box_size or _box_size()
    if len(payload) > QR_LONG_PAYLOAD_THRESHOLD:
        size = max(size, 10)

    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=_error_correction_level(),
            box_size=size,
            border=_border(),
        )
        qr.add_data(payload)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")

        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        buffer.seek(0)
        buffer.name = "equipment_qr.png"  # Bot API needs a filename to upload
        return buffer
    except Exception as exc:
        logger.warning(f"[QR] Could not render QR image: {exc}")
        return None


def build_batch_qr_image(
    payloads: Sequence[str],
    columns: int = DEFAULT_BATCH_COLUMNS,
    box_size: Optional[int] = None,
) -> Optional[io.BytesIO]:
    """Render several payloads into one PNG grid (used for batch saves)."""
    if not _is_enabled():
        return None

    payloads = [p for p in (payloads or []) if p and p.strip()]
    if not payloads:
        return None

    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - depends on environment
        logger.warning(f"[QR] Pillow unavailable ({exc}); batch QR disabled.")
        return None

    tiles = []
    for payload in payloads:
        buffer = build_qr_image(payload, box_size=box_size)
        if buffer is None:
            continue
        try:
            buffer.seek(0)
            tiles.append(Image.open(buffer).convert("RGB"))
        except Exception as exc:
            logger.warning(f"[QR] Could not open rendered tile: {exc}")

    if not tiles:
        return None

    cols = max(1, int(columns or DEFAULT_BATCH_COLUMNS))
    rows = (len(tiles) + cols - 1) // cols
    tile_w = max(tile.width for tile in tiles)
    tile_h = max(tile.height for tile in tiles)

    canvas_w = BATCH_MARGIN_PX * 2 + cols * tile_w + (cols - 1) * BATCH_GAP_PX
    canvas_h = BATCH_MARGIN_PX * 2 + rows * tile_h + (rows - 1) * BATCH_GAP_PX

    canvas = Image.new("RGB", (canvas_w, canvas_h), "white")
    for index, tile in enumerate(tiles):
        row, col = divmod(index, cols)
        x = BATCH_MARGIN_PX + col * (tile_w + BATCH_GAP_PX) + (tile_w - tile.width) // 2
        y = BATCH_MARGIN_PX + row * (tile_h + BATCH_GAP_PX) + (tile_h - tile.height) // 2
        canvas.paste(tile, (x, y))

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    buffer.seek(0)
    buffer.name = "equipment_qr_batch.png"
    return buffer


# ─────────────────────────────────────────────────────────────────────────────
# Telegram captions
# ─────────────────────────────────────────────────────────────────────────────


def _escape(value: Any) -> str:
    """HTML-escape a value for ``parse_mode="HTML"`` captions."""
    import html as _html

    return _html.escape(str(value), quote=False)


def build_qr_caption(kv: Optional[Dict[str, Any]], payload: str = "") -> str:
    """HTML caption for a single QR photo (use with ``parse_mode="HTML"``)."""
    code = _get_field(kv, "Mã MMTB")
    title = code if code and not is_dedup_exempt(code) else "chưa có mã"

    lines = [f"<b>🔳 QR thiết bị — <code>{_escape(title)}</code></b>"]
    for key in _PAYLOAD_FIELD_ORDER:
        value = _get_field(kv, key)
        if not value:
            continue
        lines.append(f"{_FIELD_LABELS[key]}: <b>{_escape(value)}</b>")

    lines.append("")
    lines.append(
        "📷 <i>Quét mã QR để đọc thông tin trực tiếp (không cần mạng).</i>\n"
        "🔗 <i>Dòng 2 trong QR mở bot để tra cứu dữ liệu mới nhất.</i>"
    )
    return "\n".join(lines)


def build_batch_qr_caption(kv_list: Sequence[Dict[str, Any]]) -> str:
    """HTML caption for a batch (grid) QR photo."""
    records = [kv for kv in (kv_list or []) if kv]
    codes = []
    for kv in records:
        code = _get_field(kv, "Mã MMTB").strip()
        codes.append(code or EMPTY_VALUE)

    header = f"<b>🔳 QR {len(codes)} thiết bị vừa lưu</b>"
    body = ", ".join(f"<code>{_escape(c)}</code>" for c in codes)
    return f"{header}\n\n{body}\n\n<i>Quét từng mã để in/dán tem lên máy.</i>"


# ─────────────────────────────────────────────────────────────────────────────
# High-level entry points (never raise)
# ─────────────────────────────────────────────────────────────────────────────


def format_equipment_qr(
    kv: Optional[Dict[str, Any]],
    bot_username: str = "",
) -> Optional[Tuple[io.BytesIO, str]]:
    """Return ``(png_buffer, caption)`` for one record, or ``None``."""
    if not _is_enabled():
        return None
    try:
        payload = build_qr_payload(kv, bot_username=bot_username)
        buffer = build_qr_image(payload)
        if buffer is None:
            return None
        return buffer, build_qr_caption(kv, payload=payload)
    except Exception as exc:
        logger.warning(f"[QR] format_equipment_qr failed: {exc}")
        return None


def format_batch_qr(
    kv_list: Sequence[Dict[str, Any]],
    bot_username: str = "",
) -> Optional[Tuple[io.BytesIO, str]]:
    """Return ``(grid_png_buffer, caption)`` for several records, or ``None``."""
    if not _is_enabled():
        return None
    records = [kv for kv in (kv_list or []) if kv]
    if not records:
        return None
    try:
        payloads = [build_qr_payload(kv, bot_username=bot_username) for kv in records]
        buffer = build_batch_qr_image(payloads)
        if buffer is None:
            return None
        return buffer, build_batch_qr_caption(records)
    except Exception as exc:
        logger.warning(f"[QR] format_batch_qr failed: {exc}")
        return None

