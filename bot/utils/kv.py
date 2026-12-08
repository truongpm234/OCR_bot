"""Key-value lookup, normalization, position calculation, and conversation state helpers."""

import re
import unicodedata
from typing import Optional

from telegram.ext import ContextTypes

from bot.constants import EDITED_KEYS, _KEY_ALIASES


def _mark_edited(context: ContextTypes.DEFAULT_TYPE, key: str) -> None:
    """Remember that ``key`` was changed on purpose in this conversation."""
    if not key:
        return
    edited = context.user_data.setdefault(EDITED_KEYS, set())
    edited.add(key)


def _clear_manual_model_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Clear temporary state used by the /n model-lookup step."""
    for key in (
        "manual_model_suggestions",
        "manual_pending_model",
        "manual_model_seq",
        "manual_model_msg_id",
        "manual_model_resolved",
    ):
        context.user_data.pop(key, None)


def _edited_key_list(context: ContextTypes.DEFAULT_TYPE):
    """The edited keys as a list, or ``None`` when nothing was tracked.

    ``None`` preserves the old whole-row behaviour for flows that never call
    :func:`_mark_edited` (e.g. an append, where a full block is correct).
    """
    edited = context.user_data.get(EDITED_KEYS)
    if edited is None:
        return None
    return list(edited)


def _normalize(s: str) -> str:
    """Strips diacritics and lowercases for fuzzy key matching."""
    return unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower().strip()


def _get_kv(kv: dict, key: str) -> str:
    # 1. Exact match
    val = kv.get(key, "").strip()
    if val:
        return val

    # 2. Case-insensitive exact match
    for k, v in kv.items():
        if k.lower().strip() == key.lower().strip():
            return v.strip() or "—"

    # 3. Diacritic-normalized match (handles "Vị Tri" vs "Vị trí", "MODEL" vs "Model")
    norm_key = _normalize(key)
    for k, v in kv.items():
        if _normalize(k) == norm_key:
            return v.strip() or "—"

    # 4. Alias fallback. The aliases are normalised too: comparing a stripped
    # key against a raw list missed every accented alias ("tên mmtb"), so
    # column A resolved to "—" while the writer still wrote the real value.
    aliases = {_normalize(a) for a in _KEY_ALIASES.get(key, [])}
    if aliases:
        for k, v in kv.items():
            if _normalize(k) in aliases:
                return v.strip() or "—"

    return "—"


def get_adjacent_positions(position: str) -> tuple[Optional[str], str, Optional[str]]:
    """
    Given a position string, returns (decrement_pos, keep_pos, increment_pos).
    If it cannot be incremented/decremented (e.g., does not end in a number),
    returns (None, keep_pos, None).
    """
    if not position:
        return None, "", None

    match = re.match(r"^([A-Za-z]+)\s*(\d+)$", position.strip())
    if not match:
        return None, position, None

    prefix = match.group(1).upper()
    num_str = match.group(2)
    num = int(num_str)

    dec_val = num - 1
    dec_pos = f"{prefix}{dec_val}" if dec_val > 0 else None
    inc_pos = f"{prefix}{num + 1}"

    return dec_pos, f"{prefix}{num}", inc_pos
