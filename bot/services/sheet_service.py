import asyncio
import logging
from typing import Optional, List, Dict
from app.helpers import (
    get_gspread_client,
    get_target_worksheet,
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_NAME,
    _normalize,
    _cell,
    MMTB_COL_IDX,
    append_results_to_sheet_sync,
    update_row_in_sheet_sync,
    lookup_row_by_mmtb_sync,
    SheetsUnavailableError,
)
from app.schemas import OCRResult

logger = logging.getLogger(__name__)


# Canonical mapping: sheet column index → internal kv key (single source of truth)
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



class SheetService:
    async def append_results(
        self,
        results: List[OCRResult],
        source: str = "UNKNOWN",
        force: bool = False,
    ) -> List[str]:
        """Runs append_results_to_sheet_sync in a thread pool."""
        return await asyncio.to_thread(
            append_results_to_sheet_sync, results, source, force
        )

    async def lookup_row_by_mmtb(
        self, mmtb_code: str, row_hint: Optional[int] = None
    ) -> Optional[dict]:
        """Runs lookup_row_by_mmtb_sync in a thread pool.

        ``row_hint`` is the row the caller just wrote. It is what makes a
        sentinel code (``CHƯA CÓ MÃ``) resolve to *this* machine instead of the
        first untagged one in the sheet.
        """
        return await asyncio.to_thread(
            lookup_row_by_mmtb_sync, mmtb_code, row_hint
        )

    async def list_equipment(self) -> List[dict]:
        """Every data row of the sheet, for the ``/list`` command.

        Runs the blocking gspread read in a thread so polling is not stalled
        while the sheet is fetched. Raises on failure: the caller shows the
        reason instead of an empty list that looks like "no equipment".
        """
        from bot.services import equipment_list_service

        return await asyncio.to_thread(equipment_list_service.read_equipment_rows)

    async def refresh_qr_cells(self, only_code: Optional[str] = None) -> Dict[str, object]:
        """Rebuild the QRCODE cell (column H) from each row's current data.

        Runs the blocking gspread read/write in a thread so polling is not
        stalled. ``only_code`` limits the refresh to one machine; ``None``
        refreshes every row. Returns the summary dict described in
        :func:`bot.services.qr_refresh_service.refresh_qr_cells_sync`.
        """
        from bot.services import qr_refresh_service

        return await asyncio.to_thread(
            qr_refresh_service.refresh_qr_cells_sync, only_code
        )

    async def update_row_in_sheet(
        self,
        row_index: int,
        row_data: list,
        source: str = "FIND_UPDATE",
        changed_keys=None,
        note_value=None,
    ) -> bool:
        """Runs update_row_in_sheet_sync in a thread pool.

        ``changed_keys`` restricts the write to the columns the operator
        actually edited, so fixing Vị trí leaves TÊN MMTB exactly as it was.
        ``note_value`` is written to column G only when the note was edited.
        """
        return await asyncio.to_thread(
            update_row_in_sheet_sync,
            row_index,
            row_data,
            source,
            changed_keys,
            note_value,
        )

    async def lookup_row_by_mmtb_raise_errors(self, mmtb_code: str) -> Optional[dict]:
        """
        Looks up a row in the Google Sheet by Mã MMTB value (fuzzy/diacritic-insensitive).
        Unlike lookup_row_by_mmtb_sync, this raises exceptions if Google Sheets cannot be reached
        or is disabled.
        """
        def _lookup():
            if not GOOGLE_SHEETS_ENABLED:
                raise SheetsUnavailableError(
                    "Google Sheets integration is disabled in configuration."
                )

            gsclient = get_gspread_client()
            if not gsclient:
                raise SheetsUnavailableError(
                    "Failed to initialize or authorize Google Sheets client."
                )

            # This can raise gspread.exceptions.APIError, httpx.HTTPError, etc.
            spreadsheet = gsclient.open(GOOGLE_SHEETS_NAME)
            worksheet = get_target_worksheet(spreadsheet)
            all_values = worksheet.get_all_values()

            if not all_values or len(all_values) < 2:
                return None

            norm_search = _normalize(mmtb_code)

            for row_num, row in enumerate(all_values[1:], start=2):  # skip header row
                cell_val = _cell(row, MMTB_COL_IDX)
                if cell_val and _normalize(cell_val) == norm_search:
                    kv = {}
                    for col_idx in range(max(len(row), len(COLUMN_TO_KV_KEY))):
                        key = COLUMN_TO_KV_KEY.get(col_idx, f"col_{col_idx}")
                        kv[key] = _cell(row, col_idx)
                    logger.info(
                        f"[SheetService] Found '{mmtb_code}' at row {row_num}."
                    )
                    return {"row_index": row_num, "kv": kv}

            logger.info(f"[SheetService] '{mmtb_code}' not found in sheet.")
            return None

        return await asyncio.to_thread(_lookup)

