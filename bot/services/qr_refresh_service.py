"""Rebuild the QRCODE cell (column H) from the row's *current* data.

Why this exists
---------------
The QR payload embeds the machine's own fields, so it goes stale the moment a
row is edited — whether the edit came from the bot (``/sua``) or from someone
typing directly into Google Sheets. Until now the only way to refresh it was to
re-save the machine, which is not possible for a row edited by hand.

``/qrrefresh <mã>`` (and ``/qrrefresh`` with no argument, for every row) rebuilds
the cell from what the sheet holds right now.

Design notes
------------
* **Read, then write, one cell.** The payload is derived from the row as it is
  read, never from a cached copy, so a hand edit in Sheets is picked up.
* **Column H only.** Nothing else in the row is touched: a refresh must never be
  able to damage operator data.
* **Pure helpers first.** :func:`build_payload_from_row` and
  :func:`plan_refresh` take plain dicts, so the decision logic is unit-testable
  without a network or a Telegram app.
"""

from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional, Tuple

from app.helpers import (
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_NAME,
    QR_COL_IDX,
    _cell,
    _col_letter,
    get_gspread_client,
    get_target_worksheet,
)

logger = logging.getLogger(__name__)

#: Sheet column holding the QRCODE deep link (0-based; H).
QRCODE_COLUMN_INDEX = QR_COL_IDX

#: ``kv`` keys the QR payload is built from, in the order the payload uses.
#: Mirrors ``qr_service._PAYLOAD_FIELD_ORDER``; kept here as plain strings so
#: this module stays importable without the ``qrcode`` package.
PAYLOAD_KEYS: Tuple[str, ...] = (
    "machine_name",
    "Mã MMTB",
    "Model",
    "Xưởng",
    "Vị trí",
    "status",
    "NGÀY KIỂM TRA",
)

#: Sheet column index → ``kv`` key, for reading a row back into a payload dict.
COLUMN_TO_KV_KEY: Dict[int, str] = {
    0: "machine_name",
    1: "Mã MMTB",
    2: "Model",
    3: "Xưởng",
    4: "Vị trí",
    5: "status",
    6: "note",
    7: "qrcode",
    8: "NGÀY KIỂM TRA",
}


def row_to_kv(row: List[str]) -> Dict[str, str]:
    """Turn one raw sheet row into the ``kv`` dict the QR builder expects."""
    kv: Dict[str, str] = {}
    for index, key in COLUMN_TO_KV_KEY.items():
        kv[key] = _cell(row, index)
    return kv


def build_payload_from_row(row: List[str]) -> str:
    """The QR payload for a row, built from the row's current values.

    Delegates to :func:`bot.services.qr_service.build_qr_payload` so a refreshed
    code is byte-identical to the one a fresh save would produce — two builders
    would drift and the printed label would stop matching the sheet.
    """
    from bot.services import qr_service

    return qr_service.build_qr_payload(row_to_kv(row))


def plan_refresh(
    rows: Iterable[Tuple[int, List[str]]],
    *,
    only_code: Optional[str] = None,
) -> List[Dict[str, object]]:
    """Decide which rows need a new QRCODE value, without touching the sheet.

    ``rows`` is ``[(row_number, raw_row), ...]`` with 1-based sheet row numbers.

    Returns one dict per row that should be written::

        {"row": 5, "code": "B22402081", "payload": "MMTB|...", "changed": True}

    ``changed`` is False when the cell already holds the right value, so a
    refresh over the whole sheet reports "already up to date" instead of
    rewriting every row and burning the API quota.
    """
    from bot.services import qr_service

    wanted = (only_code or "").strip()
    plan: List[Dict[str, object]] = []

    for row_number, row in rows:
        kv = row_to_kv(row)
        code = (kv.get("Mã MMTB") or "").strip()

        if wanted and code.lower() != wanted.lower():
            continue
        # A row with no code has nothing to encode; skipping it keeps the
        # summary honest instead of listing rows that cannot be refreshed.
        if not code:
            continue

        payload = qr_service.build_qr_payload(kv)
        current = _cell(row, QRCODE_COLUMN_INDEX).strip()
        plan.append(
            {
                "row": row_number,
                "code": code,
                "payload": payload,
                "changed": current != payload,
            }
        )

    return plan


def _read_rows() -> List[Tuple[int, List[str]]]:
    """Every data row of the target sheet as ``(row_number, row)``.

    Raises on configuration or network problems so the caller can show the real
    reason instead of a misleading "nothing to refresh".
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

    # Row 1 is the header; data starts at row 2 and the number must stay the
    # real sheet row so the write lands on the right line.
    return [
        (number, row)
        for number, row in enumerate(values[1:], start=2)
        if any((cell or "").strip() for cell in row)
    ]


def refresh_qr_cells_sync(only_code: Optional[str] = None) -> Dict[str, object]:
    """Rewrite the QRCODE cell of one row (or every row) from current data.

    Returns a summary dict::

        {"scanned": 120, "updated": 3, "unchanged": 117, "failed": 0,
         "codes": ["B22402081", ...], "error": None}

    ``codes`` lists the machines actually rewritten, so the caller can tell the
    operator exactly what changed. A per-row write failure is counted and
    logged rather than raised: one bad row must not abort a whole-sheet refresh.
    """
    summary: Dict[str, object] = {
        "scanned": 0,
        "updated": 0,
        "unchanged": 0,
        "failed": 0,
        "codes": [],
        "error": None,
    }

    try:
        rows = _read_rows()
    except Exception as exc:
        logger.error(f"[QR_REFRESH] Could not read the sheet: {exc}")
        summary["error"] = str(exc)
        return summary

    summary["scanned"] = len(rows)
    plan = plan_refresh(rows, only_code=only_code)

    if not plan:
        return summary

    client = get_gspread_client()
    if not client:
        summary["error"] = "Không kết nối được Google Sheets (kiểm tra credential)."
        return summary

    worksheet = get_target_worksheet(client.open(GOOGLE_SHEETS_NAME))
    letter = _col_letter(QRCODE_COLUMN_INDEX)

    for item in plan:
        if not item["changed"]:
            summary["unchanged"] = int(summary["unchanged"]) + 1
            continue

        cell_range = f"{letter}{item['row']}"
        try:
            worksheet.update(cell_range, [[item["payload"]]])
            summary["updated"] = int(summary["updated"]) + 1
            summary["codes"].append(item["code"])
            logger.info(
                f"[QR_REFRESH] {item['code']} row {item['row']} → {cell_range} refreshed"
            )
        except Exception as exc:
            summary["failed"] = int(summary["failed"]) + 1
            logger.error(
                f"[QR_REFRESH] {item['code']} row {item['row']} failed: {exc}"
            )

    return summary
