import re
import logging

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


# NOTE: there is deliberately no ``generate_mmtb_code`` any more. A machine with
# no plate used to be given a synthetic ``NG<ddmmyyHHMMSS>`` code, which looked
# like a real asset number in the sheet and had to be cleaned up by hand later.
# The bot now writes the literal ``CHƯA CÓ MÃ`` instead (see
# ``initbot.NO_CODE_PLACEHOLDER``), which the duplicate check already exempts.
