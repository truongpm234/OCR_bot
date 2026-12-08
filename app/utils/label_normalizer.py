"""Deterministic clean-up of the values an OCR engine returns for a label.

Why this module exists
----------------------
The shop floor writes updates by hand on a white text box stuck over the old
printed plate: ``ah3 , e18-19 hdbt``. The printed plate underneath still says
``AH3`` / ``RHT1 D10``. An OCR engine that is not told which source wins reads
the printed plate, and the operator gets the *old* workshop and position back.

The prompt now states the priority rule, but a prompt is a request, not a
guarantee: the model may still answer ``ah3`` or ``hdbt``. This module is the
guarantee. It is pure Python — no network, no model, no I/O — so it costs
microseconds and can be unit-tested exhaustively.

Design rules
------------
* **Never invent a value.** An unrecognised status is returned as the operator
  (or the model) wrote it, only tidied. Forcing an unknown code to a default
  would silently record a status nobody chose.
* **Never lose information.** ``normalize_status`` maps a known abbreviation to
  the canonical Vietnamese value; anything else passes through.
* **Idempotent.** Running the normaliser twice gives the same answer, so it is
  safe to apply at every layer (OCR response, sheet write, label render).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

#: Canonical status values stored in the sheet. These are the same five strings
#: the bot's ``STATUS_CHOICES`` offers, so a normalised value always matches a
#: button the operator can see.
STATUS_ACTIVE = "Đang hoạt động"
STATUS_INACTIVE = "Ngưng hoạt động"
STATUS_DISPOSED = "Đã thanh lý"
STATUS_NO_LABEL = "Chưa dán tem"
STATUS_UNKNOWN = "Không xác định"
STATUS_ON_HOLD = "Dừng chờ kế hoạch"

#: Abbreviation -> canonical value.
#:
#: Keys are compared after :func:`_fold` (diacritics stripped, lowercased,
#: whitespace collapsed), so ``HDBT``, ``hdbt``, ``HĐBT`` and ``h d b t`` all
#: resolve to the same entry. The list is deliberately generous: the shop floor
#: writes these by hand, and a missed spelling means a wrong status in the sheet.
STATUS_ALIASES = {
    # Hoạt động bình thường
    "hdbt": STATUS_ACTIVE,
    "hoat dong binh thuong": STATUS_ACTIVE,
    "hoat dong": STATUS_ACTIVE,
    "dang hoat dong": STATUS_ACTIVE,
    "hd": STATUS_ACTIVE,
    "ok": STATUS_ACTIVE,
    # Không hoạt động
    "khd": STATUS_INACTIVE,
    "khong hoat dong": STATUS_INACTIVE,
    "ngung hoat dong": STATUS_INACTIVE,
    "ngung": STATUS_INACTIVE,
    "hong": STATUS_INACTIVE,
    # Không xác định
    "kxd": STATUS_UNKNOWN,
    "khong xac dinh": STATUS_UNKNOWN,
    "chua xac dinh": STATUS_UNKNOWN,
    # Dừng chờ kế hoạch
    "dung cho kh": STATUS_ON_HOLD,
    "dung cho ke hoach": STATUS_ON_HOLD,
    "dckh": STATUS_ON_HOLD,
    "cho kh": STATUS_ON_HOLD,
    # Đã thanh lý
    "thanh ly": STATUS_DISPOSED,
    "da thanh ly": STATUS_DISPOSED,
    "tl": STATUS_DISPOSED,
    # Chưa dán tem
    "chua dan tem": STATUS_NO_LABEL,
    "cdt": STATUS_NO_LABEL,
}

#: Workshop prefixes seen on the plates, mapped to their canonical spelling.
#: Only the prefix is fixed up; the number is kept as written.
WORKSHOP_PREFIXES = {
    "ah": "AH",   # An Hạ
    "la": "LA",   # Long An
    "mt": "MT",   # Miền Trung
    "ns": "NS",   # Nghi Sơn
    "vt": "VT",   # Vũng Tàu
}

_WHITESPACE_RE = re.compile(r"\s+")

#: ``AH3``, ``ah 3``, ``Xưởng AH3``, ``PX AH3`` -> prefix + number.
_WORKSHOP_RE = re.compile(
    r"^(?:xuong|px|phan xuong|nha may|to)\s*[:\-]?\s*([a-z]{2})\s*[-_ ]?\s*(\d{1,3})$"
)

#: A plant coordinate: 1-3 letters, a number, an optional range, an optional
#: parenthesised note. Mirrors ``text_utils._POSITION_RE`` but is kept local so
#: this module stays a leaf (no import cycle with the bot package).
_POSITION_RE = re.compile(
    r"^\s*([A-Za-z]{1,3})\s*[-_ ]?\s*(\d{1,3})"
    r"(?:\s*[-_/]\s*(\d{1,3}))?"
    r"(?:\s*(\([^)]*\)))?"
    r"\s*$"
)


def _fold(value: Optional[str]) -> str:
    """Lowercase, strip diacritics and collapse whitespace for comparison.

    ``Đ``/``đ`` need an explicit mapping: they are *precomposed* letters
    (U+0110/U+0111), so NFD does not decompose them and ``encode('ascii',
    'ignore')`` would silently drop the letter — ``KXĐ`` became ``kx``, which
    matched nothing. Every other Vietnamese diacritic is a combining mark and
    decomposes normally.
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFC", str(value))
    text = text.replace("Đ", "D").replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = text.encode("ascii", "ignore").decode()
    return _WHITESPACE_RE.sub(" ", text).lower().strip()


def _tidy(value: Optional[str]) -> str:
    """Collapse whitespace and strip, without changing case or diacritics."""
    if value is None:
        return ""
    return _WHITESPACE_RE.sub(" ", str(value)).strip()


def normalize_status(value: Optional[str]) -> str:
    """Map a status abbreviation to its canonical Vietnamese value.

    ``hdbt`` -> ``Đang hoạt động``, ``kxđ`` -> ``Không xác định``.

    An unrecognised value is **returned tidied, not replaced**: the operator may
    have written something the table does not know yet (``Chờ phụ tùng``), and
    overwriting it with a default would record a status nobody chose.
    """
    text = _tidy(value)
    if not text:
        return ""

    canonical = STATUS_ALIASES.get(_fold(text))
    if canonical:
        return canonical

    # Already one of the canonical values, possibly with different casing or
    # spacing ("đang hoạt động" typed by hand).
    folded = _fold(text)
    for known in (
        STATUS_ACTIVE, STATUS_INACTIVE, STATUS_DISPOSED,
        STATUS_NO_LABEL, STATUS_UNKNOWN, STATUS_ON_HOLD,
    ):
        if _fold(known) == folded:
            return known

    return text


def normalize_workshop(value: Optional[str]) -> str:
    """Canonicalise a workshop code: ``ah3`` -> ``AH3``.

    Accepts the decorated forms the plates use (``Xưởng AH3``, ``PX AH3``) and
    drops the decoration, because the sheet column is already called XƯỞNG.
    A value that is not a recognised code is returned tidied but unchanged, so
    ``Tổ Bảo trì Miền Trung`` survives intact.
    """
    text = _tidy(value)
    if not text:
        return ""

    match = _WORKSHOP_RE.match(_fold(text))
    if match:
        prefix, number = match.groups()
        canonical = WORKSHOP_PREFIXES.get(prefix)
        if canonical:
            return f"{canonical}{number}"

    # A bare code with no decoration: "ah3", "AH 3", "la12".
    bare = re.match(r"^([a-z]{2})\s*[-_ ]?\s*(\d{1,3})$", _fold(text))
    if bare:
        prefix, number = bare.groups()
        canonical = WORKSHOP_PREFIXES.get(prefix)
        if canonical:
            return f"{canonical}{number}"

    return text


def normalize_position(value: Optional[str]) -> str:
    """Canonicalise a plant coordinate: ``e18-19`` -> ``E18-19``.

    Keeps the range form (``E18-19``) because a machine can span two columns,
    and keeps a trailing note (``C12 (AH2)``) in upper case.
    """
    text = _tidy(value)
    if not text:
        return ""

    match = _POSITION_RE.match(text)
    if not match:
        return text

    letters, first, second, note = match.groups()
    out = f"{letters.upper()}{first}"
    if second:
        out += f"-{second}"
    if note:
        out += f" {note.upper()}"
    return out


def normalize_label_fields(kv: dict) -> dict:
    """Apply every normaliser to a key-value dict, in place, and return it.

    Only the three fields that have a known format are touched. ``Mã MMTB`` and
    ``Model`` are left exactly as read: they are free-form identifiers, and
    "tidying" them would corrupt a legitimate code.
    """
    if not kv:
        return kv

    for key in list(kv.keys()):
        folded = _fold(key)
        if folded in ("xuong", "xuong san xuat", "nha may", "phan xuong", "px"):
            kv[key] = normalize_workshop(kv[key])
        elif folded in ("vi tri", "vitri", "v tri", "tri"):
            kv[key] = normalize_position(kv[key])
        elif folded in ("status", "trang thai"):
            kv[key] = normalize_status(kv[key])

    return kv

