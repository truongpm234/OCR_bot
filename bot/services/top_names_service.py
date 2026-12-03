"""Machine-name templates kept in a dedicated sheet tab, for the manual-add flow.

Why this exists
---------------
:mod:`bot.services.name_suggestion_service` ranks the names already present in
the equipment sheet. That works, but it costs a **full read of the equipment
sheet** every time the suggestion list is built, and the cost grows with the
sheet: a few hundred rows is fine, a few thousand is a visible pause on every
``/n``.

The operator already knows which machine types they enter most often, so the
list is maintained by hand in a small tab (``Danh sách các mẫu máy``) instead of
being derived. Reading ten rows is cheap, and caching them in RAM makes showing
the suggestions free.

Design notes
------------
* **Pure parsing first.** :func:`parse_top_rows` takes the raw
  ``get_all_values()`` output and returns plain dicts, so the column layout and
  the de-duplication rules are unit-testable without a network or a Telegram
  app (``initbot`` starts polling on import).
* **A missing tab is not an error.** The feature is an optimisation; when the
  tab does not exist yet the caller falls back to the equipment sheet and
  nothing breaks.
* **The cache is explicit.** :func:`load_cached` reads once and remembers the
  result; ``force=True`` (behind ``/top10 reload``) re-reads. Without that
  escape hatch, editing the tab would require a bot restart to take effect.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Sequence

from app.config import (
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_NAME,
    GOOGLE_SHEETS_TOP_TAB_NAME,
)
from app.helpers import get_gspread_client, _cell
from bot.services.text_utils import normalize as _normalize

logger = logging.getLogger(__name__)

#: Column layout of the template tab. Only the first three are read; anything
#: to the right is the operator's own notes and is deliberately ignored so a
#: free-text column cannot leak into a machine's fields.
COL_NAME = 0
COL_MODEL = 1
COL_WORKSHOP = 2

#: How many templates to offer. Ten fits on a phone screen without scrolling
#: past the point where the operator loses track of the list.
MAX_TEMPLATES = 10

#: In-memory cache. ``None`` means "not read yet"; an empty list is a valid
#: cached answer (the tab exists but holds no usable row) and must not trigger
#: a re-read on every prompt.
_cache: Optional[List[Dict[str, str]]] = None


def parse_top_rows(values: Sequence[Sequence[str]]) -> List[Dict[str, str]]:
    """Turn the raw tab values into template dicts.

    ``values`` is what ``worksheet.get_all_values()`` returns: row 1 is the
    header, data starts at row 2. Blank rows and rows without a name are
    skipped — a template with no name has nothing to offer.

    Names are de-duplicated case- and accent-insensitively (``Máy hàn`` and
    ``MAY HAN`` are the same machine type) and the **first** spelling wins,
    because that is the one the operator wrote on purpose.

    Returns ``[{"name": ..., "model": ..., "workshop": ...}, ...]`` capped at
    :data:`MAX_TEMPLATES`.
    """
    if not values:
        return []

    templates: List[Dict[str, str]] = []
    seen = set()

    # Row 1 is the header. A tab with only a header yields no templates.
    for row in values[1:]:
        cells = list(row)
        name = _cell(cells, COL_NAME)
        if not name:
            continue

        key = _normalize(name)
        if not key or key in seen:
            continue
        seen.add(key)

        templates.append(
            {
                "name": name,
                "model": _cell(cells, COL_MODEL),
                "workshop": _cell(cells, COL_WORKSHOP),
            }
        )

        if len(templates) >= MAX_TEMPLATES:
            break

    return templates


def read_top_names() -> List[Dict[str, str]]:
    """Read the template tab. Returns ``[]`` when it cannot be read.

    A missing tab, a disabled integration or a network failure all mean the
    same thing to the caller — "no templates" — so they are logged and
    swallowed rather than raised. The manual-add flow must never be blocked by
    a convenience feature.
    """
    if not GOOGLE_SHEETS_ENABLED:
        logger.info("[TOP_NAMES] Google Sheets disabled — no templates")
        return []

    if not GOOGLE_SHEETS_TOP_TAB_NAME:
        logger.info("[TOP_NAMES] No template tab configured — no templates")
        return []

    client = get_gspread_client()
    if not client:
        logger.warning("[TOP_NAMES] No Sheets client — no templates")
        return []

    try:
        spreadsheet = client.open(GOOGLE_SHEETS_NAME)
        worksheet = spreadsheet.worksheet(GOOGLE_SHEETS_TOP_TAB_NAME)
        values = worksheet.get_all_values()
    except Exception as exc:
        # `gspread.WorksheetNotFound` lands here too: the tab simply has not
        # been created yet, which is the normal state before the operator sets
        # it up.
        logger.warning(
            f"[TOP_NAMES] Could not read tab '{GOOGLE_SHEETS_TOP_TAB_NAME}': {exc}"
        )
        return []

    templates = parse_top_rows(values)
    logger.info(
        f"[TOP_NAMES] Read {len(templates)} template(s) from "
        f"'{GOOGLE_SHEETS_TOP_TAB_NAME}'"
    )
    return templates


def load_cached(force: bool = False) -> List[Dict[str, str]]:
    """Templates from the in-memory cache, reading the tab on first use.

    ``force=True`` re-reads the tab — that is what ``/top10 reload`` calls, so
    an edit to the tab does not require restarting the bot.
    """
    global _cache

    if _cache is not None and not force:
        return _cache

    _cache = read_top_names()
    return _cache


def clear_cache() -> None:
    """Forget the cached templates (used by tests and by ``/top10 reload``)."""
    global _cache
    _cache = None


def template_label(template: Dict[str, str]) -> str:
    """Button label for one template: ``TÊN (MODEL)``, byte-capped.

    Telegram rejects labels over 64 bytes, and a Vietnamese machine name plus a
    model reaches that quickly. The formatting lives in
    :mod:`bot.services.name_suggestion_service` so both sources of suggestions
    look identical.
    """
    from bot.services.name_suggestion_service import suggestion_label

    return suggestion_label(template)
