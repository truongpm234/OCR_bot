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


def _cell_holds_image(row: List[str]) -> bool:
    """True when the QRCODE cell already holds an embedded image.

    ``get_all_values()`` returns an **empty string** for a cell that contains a
    ``CellImage`` — the image is not text, so the API has nothing to report.
    Without this check every refresh would see "the cell is empty, the payload
    is not" and rewrite the same rows forever, re-uploading an image each time.

    .. warning::
       This is a *guess* from the text alone, and it cannot tell an image cell
       from a genuinely empty one — both read as ``""``. Use
       :func:`read_qr_cell_states` when the answer has to be exact; this helper
       is kept for callers that only have the values array.
    """
    return not _cell(row, QRCODE_COLUMN_INDEX).strip()


#: What a QRCODE cell holds, as far as a refresh is concerned.
QR_CELL_EMPTY = "empty"
QR_CELL_IMAGE = "image"
QR_CELL_TEXT = "text"


def read_qr_cell_states(worksheet) -> Dict[int, str]:
    """Classify every QRCODE cell as ``empty``, ``image`` or ``text``.

    ``get_all_values()`` cannot answer this: a cell holding a ``CellImage`` and
    a cell holding nothing both come back as ``""``. Treating the two as the
    same is what made ``/qrrefresh`` report "không đổi" for every row — an
    image cell looked up to date, and an empty cell looked like an image cell,
    so nothing was ever rewritten.

    ``spreadsheets.get`` with ``includeGridData`` reports the *cell contents*
    instead of the rendered text, so an image cell is distinguishable: it
    carries a ``userEnteredValue`` (an ``image`` or a ``formulaValue`` for the
    ``=IMAGE()`` route), while an empty cell carries none.

    Returns ``{row_number: state}`` with 1-based sheet row numbers. Rows the
    API does not mention are absent, and callers must treat a missing row as
    :data:`QR_CELL_EMPTY` — an unknown cell is one that needs writing.

    Raises on a network/configuration failure so the caller can report the real
    reason rather than silently deciding every row is up to date.
    """
    from googleapiclient.discovery import build

    from app.helpers import get_google_credentials

    creds = get_google_credentials()
    if creds is None:
        raise RuntimeError("Không tạo được credential cho Google Sheets.")

    sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)

    # Only the QRCODE column is needed, and only its contents — asking for the
    # whole grid would be a large response for a sheet with hundreds of rows.
    #
    # `userEnteredFormat.hyperlinkDisplayType` is part of the request on
    # purpose: a CellImage is not reported in `userEnteredValue` at all, so that
    # format field is the only way to tell an image cell from an empty one.
    column = _column_letter(QRCODE_COLUMN_INDEX)
    response = (
        sheets.spreadsheets()
        .get(
            spreadsheetId=worksheet.spreadsheet.id,
            ranges=[f"'{worksheet.title}'!{column}:{column}"],
            includeGridData=True,
            fields=(
                "sheets(data(rowData(values("
                "userEnteredValue,userEnteredFormat(hyperlinkDisplayType)"
                "))))"
            ),
        )
        .execute()
    )

    states: Dict[int, str] = {}
    for sheet in response.get("sheets") or []:
        for data in sheet.get("data") or []:
            for offset, row_data in enumerate(data.get("rowData") or []):
                # The range starts at row 1, so the offset is the row number - 1.
                row_number = offset + 1
                values = (row_data or {}).get("values") or []
                if not values:
                    states[row_number] = QR_CELL_EMPTY
                    continue
                states[row_number] = _classify_cell(values[0] or {})

    return states


def _classify_cell(cell: Dict[str, object]) -> str:
    """Classify one cell from its grid data.

    A ``CellImage`` created by ``newCellImage().setSourceUrl()`` is **not**
    reported in ``userEnteredValue`` — Google returns that as ``{}``, exactly
    like an empty cell. The only trace is
    ``userEnteredFormat.hyperlinkDisplayType == "LINKED"``, which the image
    carries because it is backed by a URL. Verified against a live sheet: a row
    whose label was embedded reports ``{"userEnteredValue": {},
    "userEnteredFormat": {"hyperlinkDisplayType": "LINKED"}}`` while an empty
    row reports ``{"userEnteredValue": {}}``.

    The ``userEnteredValue`` branches are kept for the Drive route
    (``=IMAGE()`` writes a ``formulaValue``) and for the legacy ``MMTB|...``
    text payload.
    """
    entered = cell.get("userEnteredValue") or {}
    if not isinstance(entered, dict):
        entered = {}

    # `image` is an object, and Google may report it as `{}` — testing
    # truthiness would call that an empty cell and skip a row that already has
    # its label. Presence of the key is what matters.
    if "image" in entered:
        return QR_CELL_IMAGE

    formula = str(entered.get("formulaValue") or "")
    if formula:
        # =IMAGE(...) is the Drive route; any other formula is not a QR image.
        return QR_CELL_IMAGE if "IMAGE(" in formula.upper() else QR_CELL_TEXT

    for key in ("stringValue", "numberValue", "boolValue"):
        if entered.get(key) not in (None, ""):
            return QR_CELL_TEXT

    # The Apps Script route: an image cell with no value, only a link format.
    cell_format = cell.get("userEnteredFormat") or {}
    if isinstance(cell_format, dict):
        if str(cell_format.get("hyperlinkDisplayType") or "").upper() == "LINKED":
            return QR_CELL_IMAGE

    return QR_CELL_EMPTY


def _column_letter(index: int) -> str:
    """0-based column index → A1 letter (7 → ``H``)."""
    letters = ""
    n = index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters or "A"


def plan_refresh(
    rows: Iterable[Tuple[int, List[str]]],
    *,
    only_code: Optional[str] = None,
    cell_states: Optional[Dict[int, str]] = None,
) -> List[Dict[str, object]]:
    """Decide which rows need a new QRCODE value, without touching the sheet.

    ``rows`` is ``[(row_number, raw_row), ...]`` with 1-based sheet row numbers.

    ``cell_states`` is what :func:`read_qr_cell_states` reported for the QRCODE
    column. It is the only way to tell an image cell from an empty one, because
    both read as ``""`` through ``get_all_values()``. When it is omitted the
    text is used as a fallback, which cannot distinguish the two — pass it
    whenever the answer matters.

    Returns one dict per row that should be written::

        {"row": 5, "code": "B22402081", "payload": "MMTB|...", "changed": True}

    ``changed`` is False only when the cell already holds an **image**, because
    the image is rendered from the row's own data and cannot go stale on its
    own. Everything else is rewritten:

    * an empty cell — no QR at all yet;
    * a cell holding the old ``MMTB|...`` text — the bug this fixes, even when
      that text happens to equal the freshly built payload;
    * a cell holding some other text — a stale payload from an older edit.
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

        if cell_states is not None:
            # Exact answer: only an image cell is up to date. A row the API did
            # not report is treated as empty, so an unknown cell gets written
            # rather than silently skipped.
            state = cell_states.get(row_number, QR_CELL_EMPTY)
            changed = state != QR_CELL_IMAGE
        else:
            # Fallback: text alone. An empty string is ambiguous, so it is
            # treated as "already an image" to avoid rewriting every row on
            # every run — the behaviour that made the command a no-op.
            changed = not _cell_holds_image(row)

        plan.append(
            {
                "row": row_number,
                "code": code,
                "payload": payload,
                "changed": changed,
            }
        )

    return plan


def _read_rows_and_states() -> Tuple[List[Tuple[int, List[str]]], Dict[int, str]]:
    """Read the data rows **and** the real state of every QRCODE cell.

    Both come from the same worksheet in one pass so the plan is built from a
    consistent snapshot. The cell states are what make the difference between
    "this row already has its image" and "this row has nothing" — the two are
    indistinguishable through ``get_all_values()`` alone, and conflating them is
    what made ``/qrrefresh`` report success while changing nothing.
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
        return [], {}

    rows = [
        (number, row)
        for number, row in enumerate(values[1:], start=2)
        if any((cell or "").strip() for cell in row)
    ]

    try:
        states = read_qr_cell_states(worksheet)
    except Exception as exc:
        # Without the states the plan falls back to guessing from text, which
        # cannot tell an image cell from an empty one. Say so loudly: the
        # refresh will still run, but it may skip rows it should have written.
        logger.warning(
            f"[QR_REFRESH] Could not read the QRCODE cell states ({exc}); "
            f"falling back to text-only detection."
        )
        states = {}

    return rows, states


def _render_label_png(row: List[str]) -> Optional[bytes]:
    """Render the printable label for a row, or ``None`` when it cannot be built.

    The label is built from the row's **current** values, so the image always
    matches the sheet — that is the whole point of a refresh.
    """
    from bot.services import label_service

    try:
        buffer = label_service.build_label_image(row_to_kv(row), "")
        if buffer is None:
            return None
        return buffer.getvalue()
    except Exception as exc:
        logger.warning(f"[QR_REFRESH] Could not render the label: {exc}")
        return None


def refresh_qr_cells_sync(only_code: Optional[str] = None) -> Dict[str, object]:
    """Rewrite the QRCODE cell of one row (or every row) from current data.

    The cell receives the **label image**, exactly like a normal save does — not
    the raw ``MMTB|...`` payload. An earlier version of this command wrote the
    payload text, which turned column H into a wall of pipe-separated text and
    lost the scannable code.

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
        rows, cell_states = _read_rows_and_states()
    except Exception as exc:
        logger.error(f"[QR_REFRESH] Could not read the sheet: {exc}")
        summary["error"] = str(exc)
        return summary

    summary["scanned"] = len(rows)
    plan = plan_refresh(
        rows,
        only_code=only_code,
        cell_states=cell_states if cell_states else None,
    )

    if not plan:
        return summary

    from bot.services import sheet_image_service

    if not sheet_image_service.EMBED_ENABLED:
        summary["error"] = (
            "Tính năng nhúng ảnh vào Sheet đang tắt (LABEL_EMBED_IN_SHEET=false)."
        )
        return summary

    # Row number → raw row, so the label is rendered from the same data the
    # plan was built from.
    rows_by_number = {number: row for number, row in rows}

    for item in plan:
        if not item["changed"]:
            summary["unchanged"] = int(summary["unchanged"]) + 1
            continue

        row_number = int(item["row"])
        code = str(item["code"])

        png = _render_label_png(rows_by_number.get(row_number) or [])
        if not png:
            summary["failed"] = int(summary["failed"]) + 1
            logger.error(f"[QR_REFRESH] {code} row {row_number}: label not rendered")
            continue

        try:
            status = sheet_image_service.embed_label_image(png, row_number, code)
        except Exception as exc:  # embed_label_image is best-effort, but be safe
            status = f"skipped: {exc}"

        if status == "ok":
            summary["updated"] = int(summary["updated"]) + 1
            summary["codes"].append(code)
            logger.info(f"[QR_REFRESH] {code} row {row_number} → label image refreshed")
        else:
            summary["failed"] = int(summary["failed"]) + 1
            logger.error(f"[QR_REFRESH] {code} row {row_number} failed: {status}")

    return summary
