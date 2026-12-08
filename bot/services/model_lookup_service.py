"""Model-based machine-name lookup backed by the master tab (worksheet index 1).

Used at the start of ``/n`` (manual add): the operator enters the short
``Model`` string and the bot derives ``TÊN MÁY`` automatically from the
master tab (``Danh sách các mẫu máy``, 0-based worksheet index 1). When a
model is not yet registered, the operator enters the machine name once and
the bot appends ``[name, model]`` to worksheet index 1 and updates the
in-memory cache immediately.
"""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.config import (
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_NAME,
    GOOGLE_SHEETS_TOP_TAB_NAME,
)
from app.helpers import _cell, get_gspread_client
from bot.services.model_match import (
    MAX_SUGGESTIONS,
    MatchResult,
    ModelIndex,
    build_index,
    canonical_existing,
    find_matches as match_models,
)
from bot.services.text_utils import truncate_bytes

logger = logging.getLogger(__name__)

#: Column layout of the master tab (matches ``top_names_service`` & ``setup_template_tab``).
COL_NAME = 0
COL_MODEL = 1

#: 0-based worksheet index of the master data tab (second tab in the spreadsheet,
#: consistent with ``app.helpers.get_target_worksheet`` where index 0 is the
#: primary equipment tab).
MASTER_SHEET_INDEX = 1

#: Header row written only if the master tab is completely empty.
MASTER_HEADER = ["TÊN MÁY", "MODEL", "XƯỞNG", "GHI CHÚ"]

#: Cap for suggestion buttons (prefix / fuzzy / collisions).
MAX_MODEL_MATCHES = MAX_SUGGESTIONS

#: Telegram visual/byte cap for suggestion button labels.
MAX_BUTTON_LABEL = 64

#: Callback-data prefix for the manual-add model lookup step.
CB_MODEL_PREFIX = "mmodel:"

_WHITESPACE_RE = re.compile(r"\s+")

#: In-memory cache of ``[{"model": ..., "name": ...}, ...]``.
#: ``None`` means not loaded yet; ``[]`` is a valid cached empty sheet.
_cache: Optional[List[Dict[str, str]]] = None

#: Lookup index rebuilt whenever ``_cache`` is replaced.
_index: Optional[ModelIndex] = None

#: Serializes concurrent reads/appends during ``append_model`` and cache updates.
_write_lock = threading.Lock()


def collapse_spaces(value: Any) -> str:
    """Normalize Unicode to NFC, collapse whitespace runs, and trim."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFC", str(value))
    return _WHITESPACE_RE.sub(" ", text).strip()


def normalize_model(value: Any) -> str:
    """Normalize a model string for lookup and duplicate checks.

    Trims whitespace, collapses repeated spaces, canonicalizes Unicode to NFC
    so composed/decomposed Vietnamese diacritics compare identically, and folds
    case while preserving special characters (``/``, ``-``, spaces, diacritics).
    """
    return collapse_spaces(value).casefold()


def parse_model_master_rows(values: Sequence[Sequence[str]]) -> List[Dict[str, str]]:
    """Parse raw ``get_all_values()`` rows into ``[{"model", "name"}, ...]``.

    Row 1 is treated as the header and skipped. Rows missing either a machine
    name (column A) or a model (column B) are skipped. Identical
    ``(collapsed model, collapsed name)`` pairs keep the first occurrence.
    Rows that only collide after :func:`canonical` are kept — the matcher
    will show them as buttons instead of auto-picking.
    """
    if not values or len(values) < 2:
        return []

    entries: List[Dict[str, str]] = []
    seen = set()

    for row in values[1:]:
        cells = list(row)
        name = collapse_spaces(_cell(cells, COL_NAME))
        model = collapse_spaces(_cell(cells, COL_MODEL))
        if not name or not model:
            continue

        ident = (model, name)
        if ident in seen:
            continue
        seen.add(ident)

        entries.append({"model": model, "name": name})

    return entries


def find_matches(
    user_input: str,
    master_entries: Sequence[Dict[str, str]],
    *,
    limit: int = MAX_MODEL_MATCHES,
    index: Optional[ModelIndex] = None,
) -> MatchResult:
    """Look up ``user_input`` in ``master_entries`` (format-tolerant).

    See :func:`bot.services.model_match.find_matches` for the tier rules.
    Auto-fill only when ``result.kind == "exact"``.
    """
    return match_models(
        user_input,
        master_entries,
        index=index if index is not None else _index_for(master_entries),
        limit=limit,
    )


def _index_for(master_entries: Sequence[Dict[str, str]]) -> Optional[ModelIndex]:
    """Reuse the cached index when ``master_entries`` is that cache."""
    if _index is not None and _cache is not None and master_entries is _cache:
        return _index
    if _index is not None and _cache is not None and list(master_entries) == _cache:
        return _index
    return None


def _store_cache(entries: List[Dict[str, str]]) -> List[Dict[str, str]]:
    global _cache, _index
    _cache = entries
    _index = build_index(entries)
    return list(_cache)


def model_suggestion_label(entry: Dict[str, str]) -> str:
    """Button label for one matched model: ``MODEL — TÊN MÁY`` (byte-capped)."""
    model = (entry.get("model") or "").strip()
    name = (entry.get("name") or "").strip()

    if not name:
        return truncate_bytes(model, MAX_BUTTON_LABEL)

    prefix = f"{model} — "
    room = MAX_BUTTON_LABEL - len(prefix.encode("utf-8"))
    if room < 10:
        return truncate_bytes(model, MAX_BUTTON_LABEL)
    return prefix + truncate_bytes(name, room)


def build_model_keyboard(
    suggestions: Sequence[Dict[str, str]],
    user_input_model: str,
    seq: int,
    *,
    include_add: bool = True,
) -> List[List[Tuple[str, str]]]:
    """Build inline keyboard rows of ``(label, callback_data)``.

    Callback data carries only short action codes and list indices (never the
    model string itself), staying well within Telegram's 64-byte limit.
    Suggestion labels use the sheet's original model string.
    """
    rows: List[List[Tuple[str, str]]] = []
    for idx, entry in enumerate(suggestions):
        rows.append(
            [(model_suggestion_label(entry), f"{CB_MODEL_PREFIX}p:{seq}:{idx}")]
        )

    if include_add:
        add_label = truncate_bytes(f"➕ Thêm model {user_input_model}", 96)
        rows.append([(add_label, f"{CB_MODEL_PREFIX}a:{seq}")])
    rows.append([("⏭️ Bỏ qua (không có model)", f"{CB_MODEL_PREFIX}s:{seq}")])
    rows.append(
        [
            ("🔄 Nhập lại", f"{CB_MODEL_PREFIX}r:{seq}"),
            ("✖️ Huỷ", f"{CB_MODEL_PREFIX}c"),
        ]
    )
    return rows


def parse_model_callback(data: str) -> Tuple[str, int, int]:
    """Parse ``mmodel:...`` callback data into ``(action, seq, index)``."""
    if not data or not data.startswith(CB_MODEL_PREFIX):
        return "invalid", -1, -1

    parts = data[len(CB_MODEL_PREFIX):].split(":")
    action = parts[0]

    if action == "c" and len(parts) == 1:
        return "cancel", 0, -1

    if action in ("a", "r", "s") and len(parts) == 2:
        try:
            seq = int(parts[1])
        except ValueError:
            return "invalid", -1, -1
        if seq < 0:
            return "invalid", -1, -1
        action_map = {"a": "add", "r": "retry", "s": "skip"}
        return action_map[action], seq, -1

    if action == "p" and len(parts) == 3:
        try:
            seq = int(parts[1])
            idx = int(parts[2])
        except ValueError:
            return "invalid", -1, -1
        if seq < 0 or idx < 0:
            return "invalid", -1, -1
        return "pick", seq, idx

    return "invalid", -1, -1


def resolve_model_suggestion(
    suggestions: Optional[Sequence[Dict[str, str]]], index: int
) -> Optional[Dict[str, str]]:
    """Return the suggestion at ``index``, or ``None`` if out of bounds."""
    if not suggestions or not isinstance(index, int):
        return None
    if not 0 <= index < len(suggestions):
        return None
    return suggestions[index]


def _open_master_worksheet(client, *, for_write: bool = False):
    """Open the master tab at index 1 (0-based), falling back to tab name if needed."""
    spreadsheet = client.open(GOOGLE_SHEETS_NAME)
    worksheet = spreadsheet.get_worksheet(MASTER_SHEET_INDEX)
    if worksheet is None and GOOGLE_SHEETS_TOP_TAB_NAME:
        worksheet = spreadsheet.worksheet(GOOGLE_SHEETS_TOP_TAB_NAME)
    if for_write and worksheet is None:
        raise RuntimeError(f"Worksheet at index {MASTER_SHEET_INDEX} not found")
    return worksheet


def read_model_master() -> List[Dict[str, str]]:
    """Read all model -> machine-name entries from the master worksheet (index 1)."""
    if not GOOGLE_SHEETS_ENABLED:
        logger.info("[MODEL_LOOKUP] Google Sheets disabled — empty master data")
        return []

    client = get_gspread_client()
    if not client:
        logger.warning("[MODEL_LOOKUP] No Sheets client — empty master data")
        return []

    try:
        worksheet = _open_master_worksheet(client, for_write=False)
        if worksheet is None:
            logger.warning(
                f"[MODEL_LOOKUP] Worksheet at index {MASTER_SHEET_INDEX} not found"
            )
            return []
        values = worksheet.get_all_values()
    except Exception as exc:
        logger.warning(
            f"[MODEL_LOOKUP] Could not read worksheet index {MASTER_SHEET_INDEX}: {exc}"
        )
        return []

    entries = parse_model_master_rows(values)
    logger.info(
        f"[MODEL_LOOKUP] Loaded {len(entries)} model(s) from worksheet index {MASTER_SHEET_INDEX}"
    )
    return entries


def load_cached(force: bool = False) -> List[Dict[str, str]]:
    """Return cached master entries, reading from Google Sheets on first use or ``force=True``."""
    global _cache
    if _cache is not None and not force:
        return list(_cache)

    entries = read_model_master()
    with _write_lock:
        return _store_cache(entries)


def clear_cache() -> None:
    """Clear the in-memory model master cache and its lookup index."""
    global _cache, _index
    with _write_lock:
        _cache = None
        _index = None


def append_model(model: str, name: str) -> Dict[str, Any]:
    """Append a new ``(model, name)`` pair to worksheet index 1 and update the cache.

    Re-reads the sheet under ``_write_lock`` before appending so concurrent users
    adding the same canonical model cannot produce duplicate rows. Existing
    sheet model strings are never rewritten. Never raises on Sheets API
    failures; returns a status dict instead so the caller can warn the
    operator and still continue the manual-add flow.
    """
    global _cache

    clean_model = collapse_spaces(model)
    clean_name = collapse_spaces(name)
    if not clean_model or not clean_name:
        return {
            "saved": False,
            "duplicate": False,
            "error": "Model và tên thiết bị không được để trống",
        }

    if not GOOGLE_SHEETS_ENABLED:
        logger.warning("[MODEL_LOOKUP] Google Sheets disabled — skipping append_model")
        return {
            "saved": False,
            "duplicate": False,
            "error": "Google Sheets chưa được bật",
        }

    client = get_gspread_client()
    if not client:
        logger.warning("[MODEL_LOOKUP] No Sheets client — skipping append_model")
        return {
            "saved": False,
            "duplicate": False,
            "error": "Không kết nối được Google Sheets",
        }

    try:
        with _write_lock:
            worksheet = _open_master_worksheet(client, for_write=True)
            values = worksheet.get_all_values()
            entries = parse_model_master_rows(values)

            existing_hits = canonical_existing(clean_model, entries)
            if existing_hits:
                existing = existing_hits[0]
                _store_cache(entries)
                logger.info(
                    "[MODEL_LOOKUP] Duplicate canonical model %r matches sheet %r — skipping append",
                    clean_model,
                    existing.get("model"),
                )
                return {
                    "saved": False,
                    "duplicate": True,
                    "model": clean_model,
                    "name": clean_name,
                    "existing": existing,
                    "existing_all": existing_hits,
                }

            if not values:
                worksheet.append_row(MASTER_HEADER, table_range="A1:D1")

            worksheet.append_row([clean_name, clean_model], table_range="A1:B1")
            _store_cache(entries + [{"model": clean_model, "name": clean_name}])

        try:
            from bot.services import top_names_service

            top_names_service.clear_cache()
        except Exception:
            pass

        logger.info(
            f"[MODEL_LOOKUP] Appended model '{clean_model}' -> '{clean_name}' to worksheet index {MASTER_SHEET_INDEX}"
        )
        return {
            "saved": True,
            "duplicate": False,
            "model": clean_model,
            "name": clean_name,
        }
    except Exception as exc:
        logger.warning(
            f"[MODEL_LOOKUP] Failed to append model '{clean_model}': {exc}",
            exc_info=True,
        )
        return {
            "saved": False,
            "duplicate": False,
            "error": str(exc),
        }
