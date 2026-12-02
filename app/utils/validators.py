import re
import logging
from datetime import datetime

logger = logging.getLogger("ocr-api")

MMTB_PATTERN = re.compile(r"^B\d{8}$")

#: Placeholder codes that must never be treated as a real asset number. OCR
#: sometimes returns a dash or the sheet's own empty marker for a blank cell.
_EMPTY_MARKERS = {"", "-", "—", "–", "n/a", "na", "none", "null", "(trống)"}


def validate_mmtb(code: str) -> bool:
    """
    Returns True if code matches B########.
    B followed by exactly 8 digits.
    """
    if not code:
        return False
    stripped = code.strip()
    return bool(MMTB_PATTERN.match(stripped))


def is_blank_mmtb(code: str) -> bool:
    """True when ``code`` carries no real asset number.

    Covers ``None``, whitespace, and the placeholder dashes that both the OCR
    output and the bot's own ``—`` empty marker produce.
    """
    if code is None:
        return True
    return str(code).strip().lower() in _EMPTY_MARKERS


def generate_mmtb_code(now: datetime | None = None) -> str:
    """Build a unique, self-describing placeholder asset number.

    Shape: ``NG`` + ``ddmmyyHHMMSS`` (12 date/time digits), e.g.
    ``NG021226013657`` — day, month, year, hour, minute, second of capture.

    The ``NG`` prefix (Ngày giờ) is deliberate: it can never collide with a real
    ``B########`` code, so a machine saved without a plate is obvious in the
    sheet, and re-running the save at a later second yields a different code
    instead of overwriting the previous row. Callers that need extra safety
    against a same-second collision append a counter (see ``initbot``).
    """
    moment = now or datetime.now()
    return "NG" + moment.strftime("%d%m%y%H%M%S")
