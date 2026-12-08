"""Printable equipment label: the machine's data plus a scannable QR code.

What the label is for
---------------------
An operator prints it on plain paper, cuts it out and tapes it on the machine.
Anyone can then read the six fields by eye, and scanning the QR opens the bot
on that asset (``https://t.me/<bot>?start=<Mã MMTB>``) or, offline, shows the
payload text embedded in the code.

Layout (black on white — printed on any mono laser printer)
-----------------------------------------------------------
    +--------------------------------------+
    | [LOGO] THẺ THIẾT BỊ                  |
    | TÊN MMTB   Nguyên hàn máy hàn ...    |
    | MÃ MMTB    B22402382                 |   +----------+
    | MODEL      1500TA3 (AH) 4 ASAW1250   |   |          |
    | XƯỞNG AH2        VỊ TRÍ  B11-12      |   |   QR     |
    | TRẠNG THÁI Đang hoạt động            |   |  3 x 3cm |
    | KIỂM TRA   01/12/2026                |   +----------+
    +--------------------------------------+

The logo is optional: drop a PNG at ``assets/logo/logo.png`` (or point
``LABEL_LOGO_PATH`` at it). Without the file the label renders exactly as
before, because a save must never fail over decoration.

Physical size
-------------
The QR box is emitted at exactly :data:`QR_PRINT_CM` centimetres at
:data:`PRINT_DPI`, so "print at 100% scale" yields a 3x3 cm code. A quiet zone
of 4 modules is kept inside the white square, as the QR spec requires.

Contract
--------
Same as :mod:`bot.services.qr_service`: every function is best-effort and
returns ``None`` instead of raising, so a broken label can never break a save.
"""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from bot.services.qr_service import (
    _get_field,
    _is_enabled as _qr_is_enabled,
    build_qr_image,
    resolve_bot_username,
)
from bot.services.text_utils import is_dedup_exempt, normalize_position

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

#: Rendered resolution. 300 DPI is the usual laser-printer setting; printing the
#: image at "100% / actual size" then gives a physically correct 3x3 cm QR.
PRINT_DPI = 300

#: The QR code must measure this many centimetres when printed at PRINT_DPI.
QR_PRINT_CM = float(os.getenv("LABEL_QR_CM", "3.0"))

#: Pixels per centimetre at the configured DPI.
_PX_PER_CM = PRINT_DPI / 2.54

#: QR spec: the quiet zone must be at least 4 modules wide. Small printed codes
#: need it, so we ask qrcode for border=4 explicitly.
QR_BORDER_MODULES = 4

#: Error correction. "Q" (~25% recovery) tolerates a small, scuffed, taped-over
#: printed label far better than the default "M", at ~10% more modules.
QR_ERROR_LEVEL = "Q"

#: Repository fonts (see assets/fonts/README.md for the licence).
_FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"
_DEFAULT_FONT = _FONT_DIR / "OpenSans-Regular.ttf"
_DEFAULT_FONT_BOLD = _FONT_DIR / "OpenSans-Bold.ttf"

#: Optional company logo drawn in the label's top-left corner. Drop a PNG (a
#: transparent background works best) at this path, or point
#: ``LABEL_LOGO_PATH`` somewhere else. A missing file is *not* an error: the
#: label is rendered without a logo, because a save must never fail over
#: decoration.
_LOGO_DIR = Path(__file__).resolve().parents[2] / "assets" / "logo"
_DEFAULT_LOGO = _LOGO_DIR / "logo.png"

#: Logo height as a fraction of the QR box height. Kept modest: the logo
#: identifies the card, it must not compete with the machine data.
LOGO_HEIGHT_RATIO = float(os.getenv("LABEL_LOGO_HEIGHT_RATIO", "0.32"))

#: Fields drawn on the label, in order: (sheet column name, display label).
LABEL_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("machine_name", "TÊN MMTB"),
    ("Mã MMTB", "MÃ MMTB"),
    ("Model", "MODEL"),
    ("Xưởng", "XƯỞNG"),
    ("Vị trí", "VỊ TRÍ"),
    ("status", "TRẠNG THÁI"),
    ("NGÀY KIỂM TRA", "KIỂM TRA"),
)

# NOTE: there is deliberately no ``EMPTY_MARK`` any more. A blank field used to
# print ``—``, which the operator had to erase before writing the real value in
# by hand. A blank field now leaves its cell empty (see ``_label_values``).


def _label_enabled() -> bool:
    """``LABEL_ENABLED`` is re-read per call so it can be toggled at runtime.

    ``QR_ENABLED=false`` also disables the label: it *contains* a QR code, so
    honouring the operator's master switch is the least surprising behaviour
    (one flag turns image sending off everywhere).
    """
    if not _qr_is_enabled():
        return False
    return os.getenv("LABEL_ENABLED", "true").strip().lower() not in ("false", "0", "no")


# ─────────────────────────────────────────────────────────────────────────────
# Fonts
# ─────────────────────────────────────────────────────────────────────────────


def _font_candidates(bold: bool) -> list:
    """Ordered font files to try: env override, bundled, then common system ones."""
    env_key = "LABEL_FONT_BOLD_PATH" if bold else "LABEL_FONT_PATH"
    explicit = os.getenv(env_key, "").strip()

    names = ["OpenSans-Bold.ttf", "OpenSans-Regular.ttf"] if bold else ["OpenSans-Regular.ttf"]
    bundled = [_FONT_DIR / name for name in names]

    # Last resort on a host where the bundled files were not deployed.
    system = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]

    ordered = []
    if explicit:
        ordered.append(Path(explicit))
    ordered.extend(bundled)
    ordered.extend(Path(p) for p in system)
    return ordered


def load_font(size: int, bold: bool = False):
    """Load a TrueType font at ``size``, degrading to Pillow's default font."""
    from PIL import ImageFont

    for path in _font_candidates(bold):
        try:
            if path.is_file():
                return ImageFont.truetype(str(path), size)
        except Exception as exc:
            logger.debug(f"[LABEL] Font {path} unusable: {exc}")

    logger.warning(
        "[LABEL] No TrueType font found — falling back to Pillow's default font. "
        "Vietnamese diacritics will be missing. Deploy assets/fonts/ or set "
        "LABEL_FONT_PATH."
    )
    return ImageFont.load_default()


# ─────────────────────────────────────────────────────────────────────────────
# QR block
# ─────────────────────────────────────────────────────────────────────────────


def _qr_pixel_size() -> int:
    """Side length of the printed QR square, in pixels at PRINT_DPI."""
    return int(round(QR_PRINT_CM * _PX_PER_CM))


def build_qr_block(payload: str) -> Optional[Any]:
    """Render ``payload`` as a square, print-ready, black-on-white RGB image.

    The QR is drawn at the module size that makes it fill ``QR_PRINT_CM``
    centimetres, so no resampling (which blurs module edges and breaks scanning)
    is needed afterwards.
    """
    try:
        import qrcode
        from PIL import Image
    except Exception as exc:  # pragma: no cover - depends on environment
        logger.warning(f"[LABEL] qrcode/Pillow unavailable ({exc}); label disabled.")
        return None

    if not payload or not payload.strip():
        return None

    target_px = _qr_pixel_size()

    try:
        # `get_matrix()` tells us the module count for the chosen error level.
        probe = qrcode.QRCode(error_correction=_error_level(), border=QR_BORDER_MODULES)
        probe.add_data(payload)
        probe.make(fit=True)
        modules = max(probe.modules_count, 21) + QR_BORDER_MODULES * 2

        # Integer box size keeps every module a whole number of pixels.
        box = max(1, target_px // modules)

        qr = qrcode.QRCode(
            version=None,
            error_correction=_error_level(),
            box_size=box,
            border=QR_BORDER_MODULES,
        )
        qr.add_data(payload)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white").convert("RGB")

        # Square it off and scale to the exact printed size (nearest neighbour
        # keeps module edges crisp; LANCZOS would blur them).
        image = image.resize((target_px, target_px), Image.NEAREST)
        return image
    except Exception as exc:
        logger.warning(f"[LABEL] Could not build QR block: {exc}")
        return None


def _error_level():
    import qrcode.constants as qc

    return {
        "L": qc.ERROR_CORRECT_L,
        "M": qc.ERROR_CORRECT_M,
        "Q": qc.ERROR_CORRECT_Q,
        "H": qc.ERROR_CORRECT_H,
    }.get(QR_ERROR_LEVEL, qc.ERROR_CORRECT_Q)


# ─────────────────────────────────────────────────────────────────────────────
# Label rendering
# ─────────────────────────────────────────────────────────────────────────────


def _is_untagged(code: str) -> bool:
    """True when ``code`` is the "no plate" sentinel rather than a real code.

    The sheet stores ``CHƯA CÓ MÃ`` for an untagged machine so an empty column B
    can be told apart from a half-finished row, and that phrase is already
    exempt from the duplicate check and from the QR deep link. On a printed card
    it must not appear at all: it reads like a real Mã MMTB and leaves no room
    to write the real one in by hand.

    Delegates to :func:`is_dedup_exempt`, the single source of truth, so the
    label cannot drift from the rest of the bot (it also covers ``—`` and the
    empty string).
    """
    return is_dedup_exempt(code)


def _label_values(kv: Optional[Dict[str, Any]]) -> list:
    """``[(display label, value), ...]`` in label order, blanks as ``""``.

    A blank field is drawn as an **empty cell**, not as ``—``: the card is
    printed before the machine is fully documented, and the operator fills the
    missing value in by hand once the plate or the model is known. A dash would
    have to be erased first, and it also reads as "not applicable" rather than
    "not recorded yet".

    ``NGÀY KIỂM TRA`` is special: the label is rendered from the bot's working
    ``kv``, which only carries the date when the OCR/insert path put it there.
    A record opened with ``/f`` (or any older row) has no such key, so the cell
    rendered as ``—`` even though the sheet's column I is populated. Falling back
    to today's date means the printed card always carries an inspection date,
    which is what the operator asked for.
    """
    out = []
    for key, display in LABEL_FIELDS:
        value = _get_field(kv, key)
        if key == "Vị trí":
            value = normalize_position(value) or value
        elif key == "NGÀY KIỂM TRA" and not value:
            value = _today_ddmmyyyy()
        elif key == "Mã MMTB" and _is_untagged(value):
            # ``CHƯA CÓ MÃ`` is the sentinel the sheet stores for an untagged
            # machine, so an empty column B stays distinguishable from a
            # half-finished row. It is bookkeeping, not a code: printing it on
            # the card would look like a real Mã MMTB and leave no room to
            # write the real one in. The row is left blank, like any other
            # field the operator still has to fill in by hand.
            value = ""
        out.append((display, value or ""))
    return out


def _today_ddmmyyyy() -> str:
    """Today's date in the sheet's own format, using the factory timezone."""
    try:
        from app.helpers import today_ddmmyyyy

        return today_ddmmyyyy()
    except Exception:  # pragma: no cover - helpers not importable (tests)
        from datetime import datetime

        return datetime.now().strftime("%d/%m/%Y")



def build_label_image(
    kv: Optional[Dict[str, Any]],
    bot_username: str = "",
) -> Optional[io.BytesIO]:
    """Render one equipment label to a PNG buffer, or ``None`` when impossible."""
    if not _label_enabled():
        return None
    if not kv:
        return None

    try:
        from PIL import Image, ImageDraw
    except Exception as exc:  # pragma: no cover
        logger.warning(f"[LABEL] Pillow unavailable ({exc}); label disabled.")
        return None

    payload = _signature_payload(kv, bot_username)
    qr_img = build_qr_block(payload)

    # Geometry, all in pixels at PRINT_DPI (1 cm = 118 px).
    px = _PX_PER_CM
    margin = int(px * 0.45)
    pad = int(px * 0.25)
    qr_px = qr_img.width if qr_img is not None else 0

    title_font = load_font(int(px * 0.42), bold=True)
    label_font = load_font(int(px * 0.30), bold=True)
    value_font = load_font(int(px * 0.36))
    code_font = load_font(int(px * 0.44), bold=True)

    values = _label_values(kv)
    code_value = _get_field(kv, "Mã MMTB")
    # The sentinel is not a code, so it must not end up in the file name either
    # (``the_CHƯA CÓ MÃ.png`` for every untagged machine would collide).
    if _is_untagged(code_value):
        code_value = ""

    # ── Logo (top-left, small) ─────────────────────────────────────────────
    logo_h = int(qr_px * LOGO_HEIGHT_RATIO) if qr_px else int(px * 0.5)
    logo_img = _load_logo(logo_h)
    logo_w = logo_img.width if logo_img is not None else 0
    logo_gap = int(px * 0.18) if logo_img is not None else 0

    # ── Measure the text block ────────────────────────────────────────────
    scratch = Image.new("RGB", (10, 10), "white")
    meas = ImageDraw.Draw(scratch)

    # The header band must be tall enough for the logo *and* the title, because
    # a logo taller than the title would otherwise push into the first field row
    # ("TÊN MMTB") — which is exactly what a 2x logo did.
    title_band = int(px * 0.58)
    header_h = max(logo_img.height if logo_img is not None else 0, title_band)

    # The label column is as wide as the widest field name, plus a gap, so
    # "TRẠNG THÁI" can never overlap its value.
    label_col = max(meas.textlength(d, font=label_font) for d, _v in values)
    label_col = int(label_col + px * 0.28)

    text_width = int(px * 4.7)          # value column width
    line_gap = int(px * 0.14)

    rows = []
    for display, value in values:
        # Wrap long values (machine names are long) instead of clipping them.
        wrapped = _wrap(meas, value, value_font, text_width)
        # A blank field still occupies one row: the label keeps a visible slot
        # for it, so the operator can write the value in by hand.
        rows.append((display, wrapped or [""]))

    text_height = int(px * 0.62)        # title
    for _display, wrapped in rows:
        text_height += len(wrapped) * (int(px * 0.44) + line_gap)

    # A tall logo must not eat into the field rows: reserve its full height plus
    # the separator padding instead of the title's fixed band.
    text_height = max(text_height, header_h + int(px * 0.34))

    qr_gap = int(px * 0.45) if qr_px else 0

    # The title starts to the right of the logo, so the widest thing on the top
    # line is `logo + gap + title`. If that exceeds the data columns, the canvas
    # grows rather than letting the logo overlap the header.
    header_w = logo_w + logo_gap + int(meas.textlength("THẺ THIẾT BỊ", font=title_font))
    content_width = max(label_col + text_width, header_w) + qr_px + qr_gap

    # Height must fit whichever is taller: the text block, or the QR band.
    # No caption is drawn under the QR any more, so the band is the QR alone.
    qr_band = (int(px * 0.75) + qr_px) if qr_px else 0
    # `text_height` now already includes the (possibly taller) header band, so
    # the canvas must follow it or the last row is clipped by the outer border.
    content_height = max(text_height, qr_band, int(px * 1.2)) + int(px * 0.2)

    canvas_w = margin * 2 + content_width
    canvas_h = margin * 2 + content_height
    image = Image.new("RGB", (canvas_w, canvas_h), "white")
    draw = ImageDraw.Draw(image)

    # ── Logo + title ──────────────────────────────────────────────────────
    y = margin
    if logo_img is not None:
        # An RGBA logo is its own mask, so a transparent PNG stays transparent.
        # A plain RGB logo must not be passed as the mask: Pillow raises
        # "bad transparency mask" because the bands do not match.
        if logo_img.mode == "RGBA":
            image.paste(logo_img, (margin, y), logo_img)
        else:
            image.paste(logo_img, (margin, y))

    title_x = margin + logo_w + logo_gap
    draw.text((title_x, margin), "THẺ THIẾT BỊ", font=title_font, fill="black")
    # The separator sits below whichever is taller: the logo or the title.
    y = margin + header_h
    y += int(px * 0.06)

    draw.line(
        [(margin, y), (canvas_w - margin, y)],
        fill="black",
        width=max(1, int(px * 0.03)),
    )
    y += int(px * 0.16)

    # ── Field rows ────────────────────────────────────────────────────────
    for display, wrapped in rows:
        draw.text((margin, y), display, font=label_font, fill="black")
        font = code_font if display == "MÃ MMTB" else value_font
        for i, line in enumerate(wrapped):
            line_y = y + i * (int(px * 0.44) + line_gap)
            draw.text((margin + label_col, line_y), line, font=font, fill="black")
        y += len(wrapped) * (int(px * 0.44) + line_gap)

    # ── QR band (top-right, vertically centred) ───────────────────────────
    if qr_img is not None:
        qr_x = canvas_w - margin - qr_px
        qr_y = margin + int(px * 0.75)
        image.paste(qr_img, (qr_x, qr_y))

    # ── Outer border, so cutting it out is easy and looks deliberate ──────
    draw.rectangle(
        [(1, 1), (canvas_w - 2, canvas_h - 2)],
        outline="black",
        width=max(1, int(px * 0.04)),
    )

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", dpi=(PRINT_DPI, PRINT_DPI))
    buffer.seek(0)
    buffer.name = f"the_{code_value or 'thiet_bi'}.png".replace("/", "_")
    return buffer


def _load_logo(target_height_px: int):
    """Load the company logo, scaled to ``target_height_px``, or ``None``.

    Best-effort by design: a missing file, an unreadable file or a Pillow build
    without the needed decoder all return ``None`` so the label still renders.
    The aspect ratio is preserved, and an RGBA image is returned as-is so a
    transparent PNG keeps its transparency when pasted onto the label.
    """
    if target_height_px <= 0:
        return None

    # An explicit LABEL_LOGO_PATH is authoritative: if the operator pointed the
    # label at a file, silently drawing a *different* logo instead would be
    # worse than drawing none. Only fall back to the bundled logo when the
    # variable is unset.
    explicit = os.getenv("LABEL_LOGO_PATH", "").strip()
    candidates = [Path(explicit)] if explicit else [_DEFAULT_LOGO]

    for path in candidates:
        try:
            if not path.is_file():
                continue
            from PIL import Image

            logo = Image.open(path)
            logo.load()

            # Normalise to RGBA so a transparent PNG keeps its transparency and
            # an opaque JPEG gets an opaque alpha channel; paste() then always
            # accepts the image as its own mask.
            if logo.mode != "RGBA":
                logo = logo.convert("RGBA")

            # Scale to the requested height, preserving aspect ratio.
            width = max(1, int(logo.width * (target_height_px / logo.height)))
            logo = logo.resize((width, target_height_px), Image.LANCZOS)
            logger.info(f"[LABEL] Logo loaded from {path} ({width}x{target_height_px}).")
            return logo
        except Exception as exc:  # pragma: no cover - depends on local files
            logger.warning(f"[LABEL] Could not load logo {path}: {exc}")

    logger.debug("[LABEL] No logo configured; rendering the label without one.")
    return None


def _wrap(draw, text: str, font, max_width: int) -> list:
    """Greedy word wrap that also hard-splits words longer than the line.

    An empty value returns ``[]`` — no line at all — so the label leaves that
    cell blank for the operator to fill in by hand. Returning a placeholder
    line would print a dash that has to be erased before writing.
    """
    if not text:
        return []

    words = str(text).split()
    if not words:
        return []

    lines: list = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
            continue

        if current:
            lines.append(current)
            current = ""

        # A single word longer than the line: break it by characters.
        while draw.textlength(word, font=font) > max_width:
            cut = len(word)
            while cut > 1 and draw.textlength(word[:cut], font=font) > max_width:
                cut -= 1
            lines.append(word[:cut])
            word = word[cut:]
        current = word

    if current:
        lines.append(current)

    return lines


def _signature_payload(kv: Optional[Dict[str, Any]], bot_username: str) -> str:
    """QR payload: the record's own seven fields, readable with no network.

    Scanning this with a plain phone camera (no app, no bot) shows the machine
    data immediately, which is what a label on a shop-floor machine needs.
    ``bot_username`` is ignored; the signature keeps its arity so call-sites and
    tests do not care.
    """
    from bot.services.qr_service import build_qr_payload

    return build_qr_payload(kv)


# ─────────────────────────────────────────────────────────────────────────────
# High-level entry points (never raise)
# ─────────────────────────────────────────────────────────────────────────────


def format_equipment_label(
    kv: Optional[Dict[str, Any]],
    bot_username: str = "",
) -> Optional[Tuple[io.BytesIO, str]]:
    """Return ``(label_png, caption)`` for one record, or ``None``."""
    if not _label_enabled():
        return None
    try:
        buffer = build_label_image(kv, bot_username)
        if buffer is None:
            return None
        return buffer, build_label_caption(kv)
    except Exception as exc:
        logger.warning(f"[LABEL] format_equipment_label failed: {exc}")
        return None


def build_label_caption(kv: Optional[Dict[str, Any]]) -> str:
    """HTML caption sent with the label photo (Telegram, ``parse_mode='HTML'``).

    An untagged machine shows ``chưa có mã`` rather than the stored sentinel
    ``CHƯA CÓ MÃ``: the caption is a message to the operator, and the sentinel
    in capitals reads like a real code — the same reason the printed card
    leaves the row blank.
    """
    import html as _html

    code = _get_field(kv, "Mã MMTB")
    if not code or _is_untagged(code):
        safe = "chưa có mã"
    else:
        safe = _html.escape(code)
    return (
        f"🖨️ <b>Thẻ in thiết bị — <code>{safe}</code></b>\n\n"
        f"In ở <b>khổ 100%</b> (300 DPI) để mã QR đúng "
        f"<b>{QR_PRINT_CM:g}×{QR_PRINT_CM:g} cm</b>.\n"
        "Mã QR chứa sẵn <b>7 thông tin</b> của máy — quét bằng camera "
        "thường là thấy ngay, không cần mở Telegram."
    )
