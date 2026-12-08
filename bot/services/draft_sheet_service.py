"""Write a multi-photo batch into the "Nháp" (draft) tab.

Why a separate tab
------------------
The main tab is the register of record: every row there is a machine that has
been checked, deduplicated, and given a QR label. A ten-photo batch is a first
pass — the operator has not reviewed each row yet — so it lands in a draft tab
instead. Nothing in the draft tab is deduplicated against the main tab, and
nothing there is printed, so a bad OCR read cannot pollute the register.

The tab is created on first use with the same nine columns as the main tab, so
a row can be copied across later without reshaping it.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from app.helpers import (
    APPEND_TABLE_RANGE,
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_NAME,
    SHEET_HEADERS_FULL,
    SheetsUnavailableError,
    SheetsWriteError,
    extract_row_data,
    get_gspread_client,
)

logger = logging.getLogger(__name__)

#: Name of the draft tab. Kept as a constant so the bot, the tests, and the
#: operator all refer to the same tab.
DRAFT_TAB_NAME = "Nháp"


def get_or_create_draft_worksheet(spreadsheet):
    """Return the "Nháp" tab, creating it with the standard header if missing.

    ``add_worksheet`` is only called when the tab is genuinely absent, so a
    normal write never touches the spreadsheet's structure.
    """
    try:
        return spreadsheet.worksheet(DRAFT_TAB_NAME)
    except Exception:
        logger.info(f"[DRAFT] Tab '{DRAFT_TAB_NAME}' not found — creating it.")
        worksheet = spreadsheet.add_worksheet(
            title=DRAFT_TAB_NAME,
            rows=1000,
            cols=len(SHEET_HEADERS_FULL),
        )
        worksheet.update(
            range_name=f"A1:{chr(ord('A') + len(SHEET_HEADERS_FULL) - 1)}1",
            values=[list(SHEET_HEADERS_FULL)],
        )
        return worksheet


def append_draft_rows_sync(results: List, source: str = "TELEGRAM_BATCH") -> List[str]:
    """Append every result to the draft tab, without deduplication.

    Returns the list of Mã MMTB values written (one per row), so the caller can
    report how many rows landed. Unlike the main-tab writer this never skips a
    row: a draft is allowed to contain a code that already exists, because the
    operator still has to review it.

    Raises:
        SheetsUnavailableError: integration disabled / client not authorized.
        SheetsWriteError:       the Sheets API call failed.
    """
    if not GOOGLE_SHEETS_ENABLED:
        raise SheetsUnavailableError(
            "Google Sheets integration is disabled (no credentials configured)."
        )

    client = get_gspread_client()
    if not client:
        raise SheetsUnavailableError(
            "Failed to initialize or authorize the Google Sheets client."
        )

    try:
        spreadsheet = client.open(GOOGLE_SHEETS_NAME)
        worksheet = get_or_create_draft_worksheet(spreadsheet)

        rows = [extract_row_data(result.key_value) for result in results]
        if not rows:
            return []

        logger.info(
            f"[{source}] Appending {len(rows)} row(s) to tab '{DRAFT_TAB_NAME}'."
        )
        worksheet.append_rows(rows, table_range=APPEND_TABLE_RANGE)

    except (SheetsUnavailableError, SheetsWriteError):
        raise
    except Exception as exc:
        logger.error(
            f"[{source}] Error appending to tab '{DRAFT_TAB_NAME}': {exc}",
            exc_info=True,
        )
        raise SheetsWriteError(
            f"Failed to write to tab '{DRAFT_TAB_NAME}': {exc}"
        ) from exc

    return [row[1] if len(row) > 1 else "" for row in rows]


async def append_draft_rows(results: List, source: str = "TELEGRAM_BATCH") -> List[str]:
    """Async wrapper around :func:`append_draft_rows_sync`."""
    import asyncio

    return await asyncio.to_thread(append_draft_rows_sync, results, source)
