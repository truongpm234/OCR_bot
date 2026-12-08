"""Shared text normalisation helpers.

Why this module exists
----------------------
``app/helpers.py`` and ``bot/services/qr_service.py`` both needed to compare
messy OCR text ("Xưởng" / "xuong" / "PX") and to tidy plant coordinates
("b3" -> "B3"). The two copies drifted and behaved differently:

* the ``helpers`` copy lowercased *before* stripping combining marks, so an
  NFD-encoded "Xưởng" (what macOS and iOS send) became ``"xuo ng"`` and never
  matched anything — a real matching bug;
* the ``helpers`` copy raised ``TypeError`` on ``None``;
* only the ``qr_service`` copy collapsed internal whitespace.

This module is the single source of truth. It is a **leaf module**: it imports
nothing from ``app`` or ``bot`` and only uses the standard library, so the pure
``qr_service`` can depend on it without pulling in FastAPI, gspread or Telegram.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional

#: Placeholder used when a field has no value (keeps field counts stable).
EMPTY_VALUE = "\u2014"

#: Sentinel codes that legitimately repeat (machine not tagged yet).
DEDUP_EXEMPT = {"ch\u01b0a c\u00f3 m\u00e3", "chua co ma", "", EMPTY_VALUE}

_WHITESPACE_RE = re.compile(r"\s+")
#: A plant coordinate: 1-3 leading letters, then a number, optionally a second
#: number for a range (``B11-12``, ``A1/2``) and an optional trailing note
#: (``C12 (AH2)``). The sheet mixes ``B11-12`` with ``b11-12``; both must
#: normalise to the same text or the printed QR disagrees with the sheet.
_POSITION_RE = re.compile(
    r"^\s*([A-Za-z]{1,3})\s*[-_ ]?\s*(\d{1,3})"
    r"(?:\s*[-_/]\s*(\d{1,3}))?"
    r"(?:\s*(\([^)]*\)))?"
    r"\s*$"
)


def normalize(value: Any) -> str:
    """Strip diacritics, lowercase and collapse whitespace for fuzzy matching.

    Canonicalises to NFC *before* removing combining marks, so both the NFC and
    the NFD spelling of "Xưởng" resolve to ``"xuong"``. ``None`` yields ``""``.
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFC", str(value))
    text = unicodedata.normalize("NFD", text)
    text = text.encode("ascii", "ignore").decode()
    return _WHITESPACE_RE.sub(" ", text).lower().strip()


def sanitize(value: Any) -> str:
    """Make a value safe for a pipe-delimited payload.

    * ``|`` is the field separator -> replaced with ``/``
    * every whitespace run (incl. newlines) collapses to a single space
    * empty / ``None`` becomes :data:`EMPTY_VALUE` so the field count is stable
    """
    if value is None:
        return EMPTY_VALUE
    text = str(value).replace("|", "/")
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text or EMPTY_VALUE


def normalize_position(value: Optional[str]) -> str:
    """Uppercase a plant column coordinate so the QR and the Sheet agree.

    The sheet contains a mix of ``A23`` and ``b3``; encoding the raw OCR text
    would make the label disagree with the sheet. ``b3`` -> ``B3``, ``a 23`` ->
    ``A23``. Values that do not look like a coordinate are returned stripped.
    """
    if value is None:
        return ""
    text = _WHITESPACE_RE.sub(" ", str(value)).strip()
    match = _POSITION_RE.match(text)
    if match:
        letters, first, second, note = match.groups()
        out = f"{letters.upper()}{first}"
        if second:
            # Preserve the separator the operator used only as a plain dash:
            # the sheet does not distinguish '-' from '/', so '-' is canonical.
            out += f"-{second}"
        if note:
            out += f" {note.upper()}"
        return out
    return text


def is_dedup_exempt(code: Optional[str]) -> bool:
    """True for codes that may legitimately appear more than once."""
    return (code or "").strip().lower() in DEDUP_EXEMPT


def truncate_bytes(text: str, limit: int) -> str:
    """Trim ``text`` to at most ``limit`` UTF-8 bytes, appending ``…`` when cut."""
    if len(text.encode("utf-8")) <= limit:
        return text

    suffix = "…"
    budget = limit - len(suffix.encode("utf-8"))
    if budget <= 0:
        return ""
    out = ""
    for ch in text:
        if len(out.encode("utf-8")) + len(ch.encode("utf-8")) > budget:
            break
        out += ch
    return out + suffix
