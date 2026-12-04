"""Embed a generated label PNG into a Google Sheets row.

Two routes, tried in this order
-------------------------------
**Route A — Apps Script (preferred).** A service account has zero Drive storage
quota (``storageQuota.limit == "0"``) and therefore *cannot upload a file
anywhere* — not even into a folder shared with it as Editor. The only way to put
a real image in a cell is to let the spreadsheet create it:
``SpreadsheetApp.newCellImage()``, invoked through the web app in
``apps_script/label_image_endpoint.gs``. It runs as the sheet's owner, so no
quota is involved. Enable with :data:`APPSCRIPT_URL` + :data:`APPSCRIPT_SECRET`.

**Route B — Drive + ``=IMAGE()``.** For accounts that really can upload (a
Workspace Shared Drive, or an OAuth user):

1. upload the PNG to Drive,
2. make that file link-readable, otherwise every operator sees a broken image,
3. point the target cell at the file with an ``=IMAGE(...)`` formula.

Design notes
------------
* **Every function is best-effort.** The label is decoration on top of a saved
  row. If Drive is unavailable, the sheet is read-only, or the account has no
  Drive quota, the row must still be saved — so failures are logged and
  reported as a status string, never raised into the save flow.
* **Route A, when configured, is exclusive.** Drive is not contacted at all, so
  a quota-less account produces no alarming 403s in the log.
* **Drive scope is already granted.** ``app.helpers.get_gspread_client``
  authorises with ``/auth/spreadsheets`` *and* ``/auth/drive``, so the same
  credentials can upload without a second consent step.
* **Drive images go in a dedicated folder** (:data:`DRIVE_FOLDER_NAME`) so an
  account's Drive does not fill up with loose files that are hard to audit.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

#: Name of the Drive folder that holds every uploaded label.
DRIVE_FOLDER_NAME = os.getenv("LABEL_DRIVE_FOLDER", "MMTB_Labels")

#: Shared Drive (Workspace) id that owns the uploads. A **bare service account
#: has zero Drive storage quota** (``storageQuota.limit == '0'``), so uploading
#: into "My Drive" fails with ``storageQuotaExceeded``. Files must therefore go
#: into a Shared Drive, where the quota belongs to the organisation, not to the
#: service account. Set this to the id from the Shared Drive's URL
#: (``drive.google.com/drive/folders/<ID>``) or leave empty for auto-discovery.
DRIVE_SHARED_DRIVE_ID = os.getenv("LABEL_DRIVE_SHARED_ID", "").strip()

#: Optional folder id, owned by a human, that was shared with the service
#: account as **Editor**. This is the fallback when no Shared Drive exists: the
#: bytes are charged to the owner's quota, not the service account's.
DRIVE_PARENT_FOLDER_ID = os.getenv("LABEL_DRIVE_PARENT_FOLDER_ID", "").strip()

#: Sheet column that receives the embedded image (0-based). Uses the existing
#: ``QRCODE`` column (H, index 7) when :data:`USE_QRCODE_COLUMN` is true, so the
#: sheet does not need a new column at all.
EMBED_COLUMN_INDEX = int(os.getenv("LABEL_EMBED_COLUMN_INDEX", "7"))

#: Height in pixels the image is rendered at *inside the cell*. Kept small: a
#: row is ~21 px tall by default, so a tall image makes rows unusable.
EMBED_IMAGE_HEIGHT_PX = int(os.getenv("LABEL_EMBED_IMAGE_HEIGHT", "48"))

#: Master switch, so a deployment can keep the plain ``=HYPERLINK`` QR text.
EMBED_ENABLED = os.getenv("LABEL_EMBED_IN_SHEET", "true").strip().lower() not in (
    "false",
    "0",
    "no",
)

#: Apps Script Web App that stores the image **inside** the sheet.
#:
#: This is the preferred path. A service account has zero Drive quota
#: (``storageQuota.limit == "0"``), so it can never upload a file — even into a
#: folder shared with it as Editor. ``SpreadsheetApp.newCellImage()``, running
#: inside the sheet, creates the image without touching Drive at all. Set
#: ``LABEL_APPSCRIPT_URL`` (the /exec deployment URL) and
#: ``LABEL_APPSCRIPT_SECRET`` (must match ``SHARED_SECRET`` in the script) to
#: switch it on. See ``apps_script/label_image_endpoint.gs``.
APPSCRIPT_URL = os.getenv("LABEL_APPSCRIPT_URL", "").strip()
APPSCRIPT_SECRET = os.getenv("LABEL_APPSCRIPT_SECRET", "").strip()
#: Seconds to wait for the Apps Script round-trip before falling back.
APPSCRIPT_TIMEOUT = float(os.getenv("LABEL_APPSCRIPT_TIMEOUT", "25"))

#: Column letter for the embed column, e.g. 7 -> "H".
def _col_letter(index: int) -> str:
    letters = ""
    n = index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters or "A"


def row_number_from_append_response(response: Any) -> Optional[int]:
    """Extract the 1-based row number Google appended to.

    ``append_rows`` returns ``{"updates": {"updatedRange": "'Tab'!A5:I5"}}``.
    Returns ``None`` when the shape is unexpected, so the caller can skip the
    embed instead of guessing a row and writing into the wrong machine.
    """
    try:
        updates = response.get("updates") if isinstance(response, dict) else None
        if not updates:
            return None
        updated_range = str(updates.get("updatedRange") or "").strip()
        if not updated_range:
            return None
        if "!" in updated_range:
            updated_range = updated_range.rsplit("!", 1)[1]
        # "A5:I5" -> "A5" -> "5"
        first_cell = updated_range.split(":", 1)[0]
        digits = "".join(ch for ch in first_cell if ch.isdigit())
        return int(digits) if digits else None
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug(f"[EMBED] Could not parse append response: {exc}")
        return None


def _build_services():
    """Return ``(drive_service, sheets_service)`` using the shared credentials.

    Note: gspread 6.x does **not** expose its credentials on the client — the
    instance only keeps an ``http_client`` (verified against gspread 6.2.1,
    whose ``Client.__dict__`` is ``{'http_client'}``). Reading ``client.auth``
    therefore always yields ``None`` and silently disables Drive. The
    credentials are rebuilt from :func:`app.helpers.get_google_credentials`
    instead, which is the same loader gspread itself uses, so the scopes match
    exactly (spreadsheets + drive).
    """
    from googleapiclient.discovery import build

    from app.helpers import get_google_credentials

    creds = get_google_credentials()
    if creds is None:
        return None, None

    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
    return drive, sheets


def _find_or_create_folder(drive, parent_id: str = "", shared_drive_id: str = "") -> Optional[str]:
    """Return the id of :data:`DRIVE_FOLDER_NAME` under ``parent_id``.

    ``supportsAllDrives`` and ``includeItemsFromAllDrives`` are required for
    anything living in a Shared Drive; without them the API hides those files
    and we would re-create the folder on every save.
    """
    escaped = DRIVE_FOLDER_NAME.replace("'", "\\'")
    query = f"mimeType = 'application/vnd.google-apps.folder' and name = '{escaped}' and trashed = false"
    if parent_id:
        query += f" and '{parent_id}' in parents"

    list_kwargs = {
        "q": query,
        "fields": "files(id, name)",
        "pageSize": 1,
        "supportsAllDrives": True,
        "includeItemsFromAllDrives": True,
    }
    if shared_drive_id:
        list_kwargs.update(
            corpora="drive",
            driveId=shared_drive_id,
        )

    found = drive.files().list(**list_kwargs).execute()
    files = found.get("files") or []
    if files:
        return files[0]["id"]

    body = {"name": DRIVE_FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        body["parents"] = [parent_id]

    create_kwargs = {"body": body, "fields": "id", "supportsAllDrives": True}
    if shared_drive_id:
        create_kwargs["driveId"] = shared_drive_id

    created = drive.files().create(**create_kwargs).execute()
    return created.get("id")


def _resolve_upload_target(drive):
    """Work out where uploads may live, given the account's quota situation.

    Returns ``(folder_id, shared_drive_id)`` or ``(None, None)``.

    Order of preference:

    1. ``LABEL_DRIVE_PARENT_FOLDER_ID`` — a human-owned folder shared with the
       service account. Cheapest and most predictable: the operator chose it.
    2. A Shared Drive — either ``LABEL_DRIVE_SHARED_ID`` or the first Shared
       Drive the account can see. The organisation owns the quota there.
    3. Otherwise nothing: a bare service account has ``storageQuota.limit = 0``
       and any upload would fail, so we say so up front instead of throwing.
    """
    if DRIVE_PARENT_FOLDER_ID:
        try:
            return _find_or_create_folder(drive, parent_id=DRIVE_PARENT_FOLDER_ID), ""
        except Exception as exc:
            logger.warning(
                f"[EMBED] Shared parent folder {DRIVE_PARENT_FOLDER_ID} unusable: {exc}"
            )

    try:
        shared_id = DRIVE_SHARED_DRIVE_ID
        if not shared_id:
            listed = (
                drive.drives()
                .list(pageSize=1, fields="drives(id,name)")
                .execute()
            )
            drives = listed.get("drives") or []
            if drives:
                shared_id = drives[0]["id"]
                logger.info(
                    f"[EMBED] Using Shared Drive '{drives[0].get('name')}' "
                    f"({shared_id}) for label uploads."
                )

        if shared_id:
            return _find_or_create_folder(drive, shared_drive_id=shared_id), shared_id
    except Exception as exc:
        logger.warning(f"[EMBED] Shared Drive discovery failed: {exc}")

    # Last resort: the service account's own Drive. Only works when the account
    # has quota (workspace accounts or a delegated drive); we try it so a
    # correctly provisioned deployment needs no configuration at all.
    try:
        return _find_or_create_folder(drive), ""
    except Exception as exc:
        logger.warning(f"[EMBED] Own-Drive folder unusable: {exc}")

    return None, None


def _upload_png(
    drive,
    folder_id: str,
    filename: str,
    png_bytes: bytes,
    shared_drive_id: str = "",
) -> Optional[str]:
    """Upload ``png_bytes`` into ``folder_id`` and make it readable by everyone.

    Returns the Drive file id, or ``None`` on failure.
    """
    from googleapiclient.http import MediaIoBaseUpload
    import io

    media = MediaIoBaseUpload(io.BytesIO(png_bytes), mimetype="image/png", resumable=False)
    create_kwargs = {
        "body": {"name": filename, "parents": [folder_id]},
        "media_body": media,
        "fields": "id",
        "supportsAllDrives": True,
    }
    if shared_drive_id:
        create_kwargs["driveId"] = shared_drive_id

    uploaded = drive.files().create(**create_kwargs).execute()
    file_id = uploaded.get("id")
    if not file_id:
        return None

    # Anyone with the link must be able to see it, otherwise =IMAGE() renders
    # as a broken placeholder for every user except the service account.
    drive.permissions().create(
        fileId=file_id,
        body={"role": "reader", "type": "anyone"},
        fields="id",
        supportsAllDrives=True,
    ).execute()
    return file_id


def _set_cell_formula(
    sheets,
    spreadsheet_id: str,
    sheet_title: str,
    row_number: int,
    column_index: int,
    formula: str,
) -> bool:
    """Write ``formula`` into one cell via values.update (USER_ENTERED)."""
    cell = f"{_col_letter(column_index)}{row_number}"
    sheets.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=f"'{sheet_title}'!{cell}",
        valueInputOption="USER_ENTERED",
        body={"values": [[formula]]},
    ).execute()
    return True


def _hint_for_status(response: Any) -> str:
    """Turn a failed Apps Script HTTP status into an actionable remedy.

    Returned as a suffix on the status string (``"skipped: ... — hint"``) so the
    operator sees *what to fix*, not just the number. Three cases matter:

    * **403 + HTML** — Google refuses to run the script. With ``/exec`` this
      means the deployment's "Who has access" is not **Anyone**, or the URL is
      a ``/dev`` URL (which always requires a signed-in browser session).
    * **401/403 + JSON** — the script ran but Google revoked the authorisation,
      e.g. the owner never granted the requested scopes.
    * anything else — a transient Google error; retrying later is enough.
    """
    text = (getattr(response, "text", "") or "").lstrip()
    looks_html = text[:1] == "<"
    status = getattr(response, "status_code", 0)

    if status == 403 and looks_html:
        return (
            " — deployment is not public: run doGet in the Apps Script editor "
            "and click 'Authorize' first, then set 'Who has access' to 'Anyone' "
            "and use the /exec URL, not /dev"
        )
    if status in (401, 403):
        return " — script not authorised: open Apps Script and grant the scopes once"
    if status == 404:
        return " — URL is wrong or the deployment was deleted"
    if status >= 500:
        return " — Google-side error, retry later"
    return ""


def _prepare_cell_for_image(
    sheets, spreadsheet_id: str, sheet_id: int, row_number: int, column_index: int
) -> bool:
    """Mark the target cell as a hyperlink so it can hold a ``CellImage``.

    ``Range.setValue(CellImage)`` in Apps Script only creates the image when the
    cell's ``hyperlinkDisplayType`` is already ``LINKED``. On a plain empty cell
    the call succeeds, stores **nothing**, and the script still answers
    ``ok: true`` — which is why a refresh reported success while the sheet kept
    showing an empty cell.

    Verified against a live sheet: setting this format first turns an empty cell
    into an image cell; skipping it leaves the cell empty.

    Returns ``True`` when the format was applied.
    """
    try:
        sheets.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={
                "requests": [
                    {
                        "repeatCell": {
                            "range": {
                                "sheetId": sheet_id,
                                "startRowIndex": row_number - 1,
                                "endRowIndex": row_number,
                                "startColumnIndex": column_index,
                                "endColumnIndex": column_index + 1,
                            },
                            "cell": {
                                "userEnteredFormat": {
                                    "hyperlinkDisplayType": "LINKED"
                                }
                            },
                            "fields": "userEnteredFormat.hyperlinkDisplayType",
                        }
                    }
                ]
            },
        ).execute()
        return True
    except Exception as exc:
        logger.warning(
            f"[EMBED] Could not prepare row {row_number} for an image: {exc}"
        )
        return False


def _prepare_target_cell(row_number: int, column_index: Optional[int] = None) -> bool:
    """Resolve the sheet and mark ``row_number``'s cell as a hyperlink cell.

    Thin wrapper around :func:`_prepare_cell_for_image` that looks up the
    spreadsheet id and sheet id the same way every other write does, so the
    format lands on the configured tab rather than tab 0.

    Best-effort: a failure is logged and the embed is still attempted, because
    the cell may already be a hyperlink cell from an earlier save.
    """
    try:
        from app.helpers import (
            GOOGLE_SHEETS_NAME,
            get_gspread_client,
            get_target_worksheet,
        )

        client = get_gspread_client()
        if client is None:
            return False

        worksheet = get_target_worksheet(client.open(GOOGLE_SHEETS_NAME))
        _, sheets = _build_services()
        if sheets is None:
            return False

        col = EMBED_COLUMN_INDEX if column_index is None else column_index
        return _prepare_cell_for_image(
            sheets,
            spreadsheet_id=worksheet.spreadsheet.id,
            sheet_id=worksheet._properties["sheetId"],
            row_number=row_number,
            column_index=col,
        )
    except Exception as exc:
        logger.warning(
            f"[EMBED] Could not prepare row {row_number} for an image: {exc}"
        )
        return False


def _post_to_apps_script(png_bytes: bytes, row_number: int, mmtb_code: str) -> str:
    """Send the PNG to the sheet's Apps Script web app.

    Returns ``"ok"`` on success, otherwise ``"skipped: <reason>"``.

    The script runs as the sheet's owner and calls
    ``SpreadsheetApp.newCellImage()``, which stores the image *inside* the
    spreadsheet — no Drive file, therefore no Drive quota needed. That is why
    this path exists: a service account cannot upload anywhere.

    ``redirects`` are followed by ``requests`` and the body is sent as JSON
    (Apps Script's ``doPost`` reads ``e.postData.contents``).
    """
    if not APPSCRIPT_URL or not APPSCRIPT_SECRET:
        return "skipped: apps script not configured"

    import base64

    import requests

    payload = {
        "secret": APPSCRIPT_SECRET,
        "row": row_number,
        "code": mmtb_code,
        "png_base64": base64.b64encode(png_bytes).decode("ascii"),
    }

    try:
        response = requests.post(
            APPSCRIPT_URL,
            json=payload,
            timeout=APPSCRIPT_TIMEOUT,
            # Apps Script answers 302 to googleusercontent.com; following the
            # redirect turns the response into the JSON the script returned.
            allow_redirects=True,
        )
    except Exception as exc:
        logger.warning(f"[EMBED] Apps Script request failed for row {row_number}: {exc}")
        return f"skipped: apps script {type(exc).__name__}"

    if response.status_code != 200:
        logger.warning(
            f"[EMBED] Apps Script returned HTTP {response.status_code}: "
            f"{response.text[:200]}"
        )
        return f"skipped: apps script HTTP {response.status_code}{_hint_for_status(response)}"

    try:
        body = response.json()
    except Exception:
        # A login page (HTML) means the deployment is not "Anyone".
        logger.warning(
            f"[EMBED] Apps Script did not return JSON — check the deployment is "
            f"shared with 'Anyone': {response.text[:200]}"
        )
        return "skipped: apps script returned non-JSON"

    if not body.get("ok"):
        reason = str(body.get("error") or "unknown")
        logger.warning(f"[EMBED] Apps Script rejected the image: {reason}")
        return f"skipped: apps script {reason}"

    return "ok"


def embed_label_image(
    png_bytes: bytes,
    row_number: int,
    mmtb_code: str = "",
    column_index: Optional[int] = None,
) -> str:
    """Store a label PNG into ``row_number``, preferring the Apps Script path.

    Returns a short human-readable status: ``"ok"``, ``"disabled"`` or
    ``"skipped: <reason>"``. Never raises: a Google outage must not roll back a
    save that already succeeded.

    Order of preference:

    1. **Apps Script** (``LABEL_APPSCRIPT_URL``) — the only path that works for
       a service account, because the image is created inside the spreadsheet
       and needs no Drive quota. **When configured it is exclusive:** a failure
       is returned as-is so the real cause (deployment not public, bad secret,
       wrong URL) is not masked by a guaranteed Drive ``403``.
    2. **Drive + =IMAGE()** — only used when Apps Script is *not* configured;
       requires an account that can really upload, e.g. a Workspace Shared
       Drive or an OAuth user.

    ``column_index`` defaults to :data:`EMBED_COLUMN_INDEX`.
    """
    if not EMBED_ENABLED:
        return "disabled"

    if row_number <= 0:
        return "skipped: no row number"

    # ── Preferred: the sheet stores the image itself ───────────────────────
    # When the Apps Script route is configured it is *exclusive*: a failure here
    # is a configuration problem (wrong URL, deployment not public, bad secret),
    # and falling through to Drive would only pile a guaranteed
    # ``storageQuotaExceeded`` 403 on top — hiding the real cause behind a
    # generic "HttpError" and doubling the noise in the log.
    if APPSCRIPT_URL and APPSCRIPT_SECRET:
        # The cell must already be a hyperlink cell, otherwise Apps Script's
        # `setValue(CellImage)` stores nothing and still answers ok. Doing it
        # here keeps the fix in one place and works with the deployment that is
        # already live — no need to re-publish the script.
        _prepare_target_cell(row_number, column_index)

        status = _post_to_apps_script(png_bytes, row_number, mmtb_code)
        if status == "ok":
            logger.info(
                f"[EMBED] Row {row_number} now shows the label image "
                f"(stored by Apps Script)."
            )
        else:
            logger.warning(
                f"[EMBED] Apps Script is configured but failed for row "
                f"{row_number}: {status}. Drive is not attempted (a service "
                f"account has no Drive quota). See apps_script/README.md."
            )
        return status

    try:
        from app.helpers import (
            GOOGLE_SHEETS_NAME,
            get_gspread_client,
            get_target_worksheet,
        )

        drive, sheets = _build_services()
        if drive is None or sheets is None:
            return "skipped: Google client unavailable"

        folder_id, shared_drive_id = _resolve_upload_target(drive)
        if not folder_id:
            return "skipped: no writable Drive location (service account has no quota)"

        safe_code = (mmtb_code or f"row{row_number}").replace("/", "_").replace("|", "_")
        file_id = _upload_png(
            drive, folder_id, f"the_{safe_code}.png", png_bytes, shared_drive_id
        )
        if not file_id:
            return "skipped: upload failed"

        # Resolve the spreadsheet id + tab title the same way every other write
        # does, so the image lands on the configured tab and not tab 0.
        client = get_gspread_client()
        if client is None:
            return "skipped: Google client unavailable"
        spreadsheet = client.open(GOOGLE_SHEETS_NAME)
        worksheet = get_target_worksheet(spreadsheet)

        col = EMBED_COLUMN_INDEX if column_index is None else column_index
        # =IMAGE(url, mode, height, width). Mode 4 fits the image inside the
        # cell, so a tall label never stretches the row. Argument separator is
        # the locale-independent comma form Sheets accepts via the API.
        formula = (
            f'=IMAGE("https://drive.google.com/uc?export=view&id={file_id}", 4, '
            f"{EMBED_IMAGE_HEIGHT_PX}, {EMBED_IMAGE_HEIGHT_PX})"
        )

        _set_cell_formula(
            sheets,
            spreadsheet_id=spreadsheet.id,
            sheet_title=worksheet.title,
            row_number=row_number,
            column_index=col,
            formula=formula,
        )
        logger.info(f"[EMBED] Row {row_number} now shows the label image (file {file_id}).")
        return "ok"

    except Exception as exc:
        logger.warning(f"[EMBED] Could not embed label image for row {row_number}: {exc}")
        return f"skipped: {type(exc).__name__}"
