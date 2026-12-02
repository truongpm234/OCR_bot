"""Read the sheet and group equipment by workshop for the ``/list`` command.

The bot already knows how to look up *one* row (:mod:`bot.services.sheet_service`).
This module answers the other question an operator asks constantly — "máy gì đang
ở xưởng AH2?" — without opening Google Sheets on a phone.

Design notes
------------
* **Read-only.** Nothing here writes, so a bad argument can never damage a row.
* **Pure helpers first.** :func:`group_by_workshop` and :func:`filter_by_workshop`
  take plain lists, so the formatting rules are unit-testable without a network
  or a Telegram app (``initbot`` starts polling on import).
* **Diacritic-insensitive matching.** The sheet mixes ``AH2``, ``ah2`` and
  ``Xưởng AH2``; operators type either. :func:`app.helpers._normalize` is the
  same function the rest of the bot uses for Mã MMTB, so the behaviour matches.
"""

from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional

from app.helpers import (
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_NAME,
    MMTB_COL_IDX,
    _cell,
    _normalize,
    get_gspread_client,
    get_target_worksheet,
)

logger = logging.getLogger(__name__)

#: Column index holding the workshop name (column D, "Xưởng").
WORKSHOP_COL_IDX = 3
#: Column index holding the machine name (column A, "TÊN MMTB").
NAME_COL_IDX = 0
#: Column index holding the status (column F).
STATUS_COL_IDX = 5
#: Column index holding the position (column E).
POSITION_COL_IDX = 4

#: Shown when the workshop cell is empty. Grouping them separately beats
#: inventing a workshop name, because the operator then knows to fill it in.
UNASSIGNED = "(Chưa điền xưởng)"

#: Marker for a blank cell in the rendered list.
EMPTY = "—"


def _row_to_record(row: List[str], row_number: int) -> Dict[str, str]:
    """Turn one raw sheet row into the small dict the list needs.

    Only the four columns the list prints are copied: a full row holds the QR
    link and the note, which would blow past Telegram's 4096-character limit
    when a workshop has many machines.
    """
    return {
        "row": str(row_number),
        "name": _cell(row, NAME_COL_IDX) or EMPTY,
        "code": _cell(row, MMTB_COL_IDX) or EMPTY,
        "workshop": _cell(row, WORKSHOP_COL_IDX) or UNASSIGNED,
        "position": _cell(row, POSITION_COL_IDX) or EMPTY,
        "status": _cell(row, STATUS_COL_IDX) or EMPTY,
    }


def _is_blank_row(row: Iterable[str]) -> bool:
    return not any((cell or "").strip() for cell in row)


def read_equipment_rows() -> List[Dict[str, str]]:
    """Read every data row of the target sheet.

    Returns a list of :func:`_row_to_record` dicts. Raises on configuration or
    network problems so the caller can show the real reason instead of a
    misleading "không có thiết bị nào".
    """
    if not GOOGLE_SHEETS_ENABLED:
        raise RuntimeError("Google Sheets integration is disabled.")

    client = get_gspread_client()
    if not client:
        raise RuntimeError("Không kết nối được Google Sheets (kiểm tra credential).")

    spreadsheet = client.open(GOOGLE_SHEETS_NAME)
    worksheet = get_target_worksheet(spreadsheet)
    values = worksheet.get_all_values()

    if not values or len(values) < 2:
        return []

    # Row 1 is the header; data starts at row 2, and `row_number` must stay the
    # real sheet row so "sửa máy này" can point the operator at it.
    return [
        _row_to_record(row, number)
        for number, row in enumerate(values[1:], start=2)
        if not _is_blank_row(row)
    ]


def group_by_workshop(records: Iterable[Dict[str, str]]) -> Dict[str, List[Dict[str, str]]]:
    """Group records by workshop, preserving sheet order inside each group.

    The workshop label keeps the spelling found in the sheet (first occurrence
    wins) so the list matches what the operator sees in Google Sheets; the
    *key* is the diacritic-stripped form so ``AH2`` and ``ah2`` merge.
    """
    groups: Dict[str, List[Dict[str, str]]] = {}
    labels: Dict[str, str] = {}

    for record in records:
        raw = (record.get("workshop") or "").strip() or UNASSIGNED
        key = _normalize(raw)
        labels.setdefault(key, raw)
        groups.setdefault(key, []).append(record)

    return {labels[key]: groups[key] for key in sorted(groups, key=lambda k: labels[k])}


def filter_by_workshop(
    records: Iterable[Dict[str, str]], workshop: Optional[str]
) -> List[Dict[str, str]]:
    """Records in one workshop, or all of them when ``workshop`` is falsy.

    Matching ignores case, accents and surrounding whitespace, and also accepts
    a bare ``AH2`` for a cell holding ``Xưởng AH2``.
    """
    records = list(records)
    if not workshop or not workshop.strip():
        return records

    wanted = _normalize(workshop)
    out = []
    for record in records:
        cell = _normalize(record.get("workshop") or "")
        if cell == wanted or wanted in cell:
            out.append(record)
    return out


def workshop_names(records: Iterable[Dict[str, str]]) -> List[str]:
    """Distinct workshop labels in sheet order, for the keyboard buttons."""
    seen = {}
    for record in records:
        raw = (record.get("workshop") or "").strip() or UNASSIGNED
        seen.setdefault(_normalize(raw), raw)
    return [seen[key] for key in sorted(seen)]


def format_workshop_list(
    workshop: str,
    records: List[Dict[str, str]],
    *,
    page: int = 0,
    per_page: int = 20,
) -> tuple:
    """Render one workshop's page of machines as Telegram HTML.

    Returns ``(text, page, total_pages)`` so the caller can wire the pagination
    buttons without re-counting. A workshop with more machines than ``per_page``
    is split rather than truncated: Telegram rejects a message over 4096
    characters, and silently dropping rows would hide real equipment.
    """
    import html as _html

    total = len(records)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    chunk = records[start:start + per_page]

    header = f"🏭 <b>Xưởng {_html.escape(workshop)}</b> — {total} thiết bị"
    if total_pages > 1:
        header += f" (trang {page + 1}/{total_pages})"

    lines = [header, ""]

    for i, record in enumerate(chunk, start=start + 1):
        code = _html.escape(record.get("code") or EMPTY)
        name = _html.escape(record.get("name") or EMPTY)
        position = _html.escape(record.get("position") or EMPTY)
        status = _html.escape(record.get("status") or EMPTY)
        lines.append(f"{i}. <b>{name}</b>")
        lines.append(f"    🔖 <code>{code}</code> · 📍 {position}")
        lines.append(f"    ⚙️ {status}")

    if total:
        lines.append("")
        lines.append(f"<i>Hiển thị {start + 1}–{start + len(chunk)} / {total} thiết bị.</i>")
        lines.append(
            "<i>Bấm <b>Sửa</b> bên dưới hoặc dùng "
            "<code>/sua &lt;mã&gt;</code> để chỉnh sửa một máy.</i>"
        )
    else:
        lines.append("<i>Xưởng này chưa có thiết bị nào.</i>")

    return "\n".join(lines), page, total_pages


def format_all_workshops(
    records: List[Dict[str, str]], *, max_workshops: int = 30
) -> str:
    """Overview: one line per workshop with its machine count."""
    import html as _html

    groups = group_by_workshop(records)

    if not groups:
        return (
            "📋 <b>Danh sách thiết bị</b>\n\n"
            "Chưa có thiết bị nào trong Google Sheets."
        )

    lines = [
        "📋 <b>Danh sách thiết bị theo xưởng</b>",
        f"Tổng: <b>{len(records)}</b> thiết bị / <b>{len(groups)}</b> xưởng\n",
    ]

    for workshop, items in list(groups.items())[:max_workshops]:
        lines.append(f"• <b>{_html.escape(workshop)}</b> — {len(items)} thiết bị")

    if len(groups) > max_workshops:
        lines.append(f"\n<i>… và {len(groups) - max_workshops} xưởng khác.</i>")

    lines.append("\n<i>Bấm một xưởng bên dưới để xem danh sách chi tiết.</i>")
    return "\n".join(lines)
