"""Rank the machine types already in the sheet, for the template tab.

The template tab (``Danh sách các mẫu máy``) is maintained by hand, but the
operator should not have to count rows to fill it in. This module reads the
equipment sheet and reports which machine types appear most often, so the list
can be copied into the tab.

Why a pair, not just a name
---------------------------
``Nguồn hàn`` appears in the sheet with several different models. Grouping by
name alone would collapse them into one row and lose the model, which is the
part that makes a template worth picking. Grouping by ``(name, model)`` keeps
each real machine type separate.

Design notes
------------
* **Pure ranking first.** :func:`rank_templates` takes plain records, so the
  counting and the tie-breaking are unit-testable without a network.
* **Read-only.** Nothing here writes to Google Sheets; the operator copies the
  output into the tab by hand.
"""

from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional, Tuple

from bot.services.text_utils import normalize as _normalize

logger = logging.getLogger(__name__)

#: How many machine types to report. Matches the tab's own cap, so the output
#: can be pasted in one go.
DEFAULT_LIMIT = 10

#: The list service renders a blank cell as this; it is a missing value, not a
#: machine type, and must never become a template.
EMPTY_MARK = "—"

#: Column index of the machine name (column A, "TÊN MMTB").
NAME_COL_IDX = 0
#: Column index of the model (column C, "MODEL").
MODEL_COL_IDX = 2


def _clean(value: str) -> str:
    """Strip a cell and treat the list service's empty marker as blank."""
    text = (value or "").strip()
    return "" if text == EMPTY_MARK else text


def rank_templates(
    records: Iterable[Dict[str, str]],
    *,
    limit: int = DEFAULT_LIMIT,
    by_name: bool = False,
) -> List[Dict[str, object]]:
    """Count the machine types in ``records``, most frequent first.

    ``records`` is what :func:`bot.services.equipment_list_service.read_equipment_rows`
    returns: one dict per row with at least ``name`` and ``model``.

    Grouping is case- and accent-insensitive (``Máy hàn`` and ``MAY HAN`` are
    the same machine type), but the label keeps the spelling found in the sheet
    so the operator recognises it.

    ``by_name=True`` groups on the name alone and reports the most common model
    for it — useful when the sheet spells one model several ways. The default
    groups on ``(name, model)``, which keeps genuinely different machine types
    apart.

    Returns ``[{"name", "model", "count"}, ...]``, at most ``limit`` entries.
    """
    groups: Dict[Tuple[str, str], Dict[str, object]] = {}

    for record in records or []:
        name = _clean(record.get("name"))
        if not name:
            continue

        name_key = _normalize(name)
        if not name_key:
            continue

        model = _clean(record.get("model"))
        model_key = "" if by_name else _normalize(model)

        entry = groups.setdefault(
            (name_key, model_key),
            {"name": name, "models": {}, "count": 0},
        )
        entry["count"] = int(entry["count"]) + 1
        if model:
            models = entry["models"]
            models[model] = models.get(model, 0) + 1

    ranked: List[Dict[str, object]] = []
    for entry in groups.values():
        models = entry["models"]
        # Most frequent model wins; ties break alphabetically so the output is
        # stable between runs (a dict's order depends on insertion).
        model = ""
        if models:
            model = sorted(models.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        ranked.append(
            {"name": entry["name"], "model": model, "count": int(entry["count"])}
        )

    # Most-used first, then alphabetical: the machine type entered every week
    # should be the first row, not the one that happens to sort first.
    ranked.sort(key=lambda r: (-int(r["count"]), _normalize(str(r["name"]))))
    return ranked[: max(0, limit)]


def rows_to_records(values: Optional[Iterable[Iterable[str]]]) -> List[Dict[str, str]]:
    """Turn raw ``get_all_values()`` output into ``{"name", "model"}`` records.

    Row 1 is the header. Blank rows are skipped, and so are rows with no name —
    a row without a name has nothing to rank.

    This exists because :func:`bot.services.equipment_list_service.read_equipment_rows`
    deliberately drops the model column (the ``/list`` output does not print
    it), and the model is exactly what makes a template worth picking.
    """
    if not values:
        return []

    records: List[Dict[str, str]] = []
    for row in list(values)[1:]:
        cells = list(row)
        name = _clean(_cell_at(cells, NAME_COL_IDX))
        if not name:
            continue
        records.append({"name": name, "model": _clean(_cell_at(cells, MODEL_COL_IDX))})

    return records


def _cell_at(row: List[str], index: int) -> str:
    """Read a cell from a possibly ragged row (``get_all_values`` pads nothing)."""
    if 0 <= index < len(row):
        return row[index] or ""
    return ""


def read_sheet_records() -> List[Dict[str, str]]:
    """Read the equipment sheet and return ``{"name", "model"}`` records.

    Raises on configuration or network problems so the caller can show the real
    reason instead of a misleading "no data".
    """
    from app.config import GOOGLE_SHEETS_ENABLED, GOOGLE_SHEETS_NAME
    from app.helpers import get_gspread_client, get_target_worksheet

    if not GOOGLE_SHEETS_ENABLED:
        raise RuntimeError("Google Sheets integration is disabled.")

    client = get_gspread_client()
    if not client:
        raise RuntimeError("Không kết nối được Google Sheets (kiểm tra credential).")

    spreadsheet = client.open(GOOGLE_SHEETS_NAME)
    worksheet = get_target_worksheet(spreadsheet)
    return rows_to_records(worksheet.get_all_values())


def format_table(ranked: List[Dict[str, object]]) -> str:
    """Render the ranking as a plain-text table for the console.

    Plain text on purpose: the operator copies it into a spreadsheet, and box
    drawing or ANSI colour would come along with the copy.
    """
    if not ranked:
        return "(không có dữ liệu)"

    name_width = max(len(str(r["name"])) for r in ranked)
    model_width = max(len(str(r["model"])) for r in ranked)
    name_width = min(max(name_width, 4), 60)
    model_width = min(max(model_width, 5), 30)

    lines = [
        f"{'#':>2}  {'TÊN MÁY':<{name_width}}  {'MODEL':<{model_width}}  SỐ MÁY",
        f"{'-' * 2}  {'-' * name_width}  {'-' * model_width}  {'-' * 5}",
    ]
    for i, row in enumerate(ranked, start=1):
        name = str(row["name"])[:name_width]
        model = str(row["model"])[:model_width]
        lines.append(f"{i:>2}  {name:<{name_width}}  {model:<{model_width}}  {row['count']:>5}")

    return "\n".join(lines)
