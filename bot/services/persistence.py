"""Sheet persistence and QR/label delivery helpers."""

import asyncio
import html
import logging
from typing import Optional

from telegram.ext import ContextTypes

from app.helpers import SheetsUnavailableError, SheetsWriteError
from bot.runtime import sheet_service
from bot.services import label_service, qr_service


async def _persist_and_report(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    ocr_results: list,
    source: str,
    force: bool = False,
) -> list:
    """Append records to Google Sheets and report the real outcome.

    Returns the list of Mã MMTB values that were actually written (empty when
    everything was a duplicate, or when the write failed).

    The row numbers are captured **here**, immediately after the append, and
    stashed in ``context.user_data["saved_rows"]``. ``_LAST_APPEND_ROWS`` is a
    module-level side channel that the next append overwrites, so a caller that
    awaits a slow Telegram upload before reading it would embed the label into
    whatever row was written *next* — which is exactly the "the previous
    machine's link turns into an image only when I save another one" symptom.
    """
    try:
        inserted = await sheet_service.append_results(ocr_results, source, force=force)
    except (SheetsUnavailableError, SheetsWriteError) as exc:
        logging.error(f"[{source}] Write failed: {exc}")
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Lưu vào Google Sheets thất bại</b>\n\n"
                f"<code>{html.escape(str(exc))}</code>\n\n"
                "Vui lòng thử lại hoặc báo quản trị viên kiểm tra quyền truy cập Sheet."
            ),
            parse_mode="HTML",
        )
        return []
    except Exception as exc:  # defensive: never leak a raw traceback to the user
        logging.exception(f"[{source}] Unexpected save error")
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "❌ <b>Lưu vào Google Sheets thất bại</b>\n\n"
                f"<code>{html.escape(str(exc))}</code>"
            ),
            parse_mode="HTML",
        )
        return []

    # Capture the row *now*: the side channel is overwritten by the next append.
    context.user_data["saved_rows"] = _last_saved_row(inserted, {})

    if not inserted:
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "⚠️ <b>Không có dòng nào được ghi.</b>\n\n"
                f"Cả <b>{len(ocr_results)}</b> mã đã tồn tại trong Google Sheets (bị chặn trùng).\n\n"
                "💡 Dùng <code>/f &lt;mã&gt;</code> để xem hoặc sửa bản ghi cũ."
            ),
            parse_mode="HTML",
        )
        return []

    return inserted


def _last_saved_row(inserted: list, kv: dict) -> Optional[int]:
    """Row number of the record just written, or ``None`` when unknown.

    ``inserted`` is the list of codes the append really wrote, in order, and
    ``helpers.last_append_rows()`` gives the matching row numbers. A single
    record therefore maps to the last row of the batch. Anything ambiguous
    (several records, or a response without a usable range) returns ``None`` so
    the caller falls back to a code lookup instead of guessing.

    **Read this immediately after the append.** ``_LAST_APPEND_ROWS`` is a
    module-level side channel that the *next* append overwrites, so a caller
    that awaits anything slow (sending a document, for instance) before calling
    this would read the row of a later save and embed the label into the wrong
    machine. :func:`_persist_and_report` therefore captures the row before it
    returns, and callers pass that value through.
    """
    try:
        from app.helpers import last_append_rows

        rows = last_append_rows()
    except Exception:  # pragma: no cover - helpers always importable in practice
        return None

    if len(inserted or []) != 1 or len(rows) != 1:
        return None
    return rows[0]


async def _send_equipment_qr(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    kv: dict,
    bot_username: str = "",
    row_number: Optional[int] = None,
) -> bool:
    """Send the printable label (with QR) for one record, and store it in the sheet.

    Best-effort: never raises into the save flow. Falls back to the plain QR
    photo when the label cannot be rendered, so the operator always gets a code
    to stick on the machine.

    The same PNG is also uploaded to Drive and linked into the record's row, so
    the sheet shows the card itself instead of only the machine data. That step
    is independent: a Drive/Sheets failure is logged and the Telegram delivery
    still counts as success.

    ``row_number`` is the row the save just appended. Passing it is what keeps
    two untagged machines (both ``CHƯA CÓ MÃ``) from sharing one label image.
    """
    try:
        if not bot_username:
            bot_username = await qr_service.resolve_bot_username_async(context)

        result = label_service.format_equipment_label(kv, bot_username)
        if result:
            buffer, caption = result
            # Embed **before** the Telegram upload. `send_document` can take
            # several seconds on a slow connection, and the operator often saves
            # the next machine while it runs; embedding afterwards meant the
            # image landed in whatever row was written next, so the sheet showed
            # a plain link until the *following* save. Doing it first makes the
            # image appear as soon as the save returns.
            await _embed_label_in_sheet(kv, _label_png_bytes(buffer), row_number)
            await context.bot.send_document(
                chat_id=chat_id,
                document=buffer,
                filename=buffer.name,
                caption=caption,
                parse_mode="HTML",
            )
            return True

        # Label disabled/unavailable — fall back to the plain QR image.
        fallback = qr_service.format_equipment_qr(kv, bot_username)
        if not fallback:
            return False
        buffer, caption = fallback
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=buffer,
            caption=caption,
            parse_mode="HTML",
        )
        return True
    except Exception as exc:
        logging.warning(f"[LABEL] Could not send equipment label: {exc}")
        return False


def _label_png_bytes(buffer) -> bytes:
    """Read PNG bytes from a BytesIO without disturbing its current position."""
    try:
        return buffer.getvalue()
    except Exception:
        return b""


async def _embed_label_in_sheet(
    kv: dict, png_bytes: bytes, row_number: Optional[int] = None
) -> None:
    """Store the label image inside the record's own row.

    The service is an ordinary sync function, so it runs in a worker thread to
    keep the event loop responsive (the Apps Script round-trip can take a
    second or two).

    ``row_number`` is the row the save just appended. It matters for a machine
    with no plate: every untagged machine shares the code ``CHƯA CÓ MÃ``, so a
    lookup by code returns the *first* one and would overwrite that machine's
    image instead of this one's. When the row is unknown the lookup is used as
    a fallback, which is correct for a real ``B########`` code.

    Best-effort by contract: the row is already saved at this point, so nothing
    here may raise. ``LABEL_EMBED_IN_SHEET=false`` turns the feature off without
    touching any other behaviour.
    """
    if not png_bytes:
        return

    from bot.services import sheet_image_service

    if not sheet_image_service.EMBED_ENABLED:
        return

    # Read the code directly: `_get_kv` renders a missing value as "—", which is
    # truthy and would send a meaningless "—" to the lookup.
    code = (kv.get("Mã MMTB") or "").strip()

    try:
        if not row_number:
            # A lookup by code is only safe for a real, unique code. Every
            # untagged machine shares CHƯA CÓ MÃ, so the lookup would return the
            # *first* one and overwrite that machine's image. Without a row
            # number there is nothing safe to do, so skip instead of guessing.
            from app.helpers import is_dedup_exempt

            if not code or is_dedup_exempt(code):
                logging.warning(
                    f"[EMBED] No row number for '{code or '(no code)'}' and the "
                    f"code is not unique; image not embedded."
                )
                return
            found = await sheet_service.lookup_row_by_mmtb(code)
            row_number = (found or {}).get("row_index")

        if not row_number:
            logging.warning(
                f"[EMBED] Row for '{code or '(no code)'}' not found; image not embedded."
            )
            return

        status = await asyncio.to_thread(
            sheet_image_service.embed_label_image, png_bytes, row_number, code
        )
        logging.info(f"[EMBED] '{code or '(no code)'}' row {row_number}: {status}")
    except Exception as exc:
        logging.warning(f"[EMBED] Could not embed label for '{code}': {exc}")


async def _send_batch_qr(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    kv_list: list,
    bot_username: str = "",
) -> bool:
    """Send one grid QR photo for a batch. Best-effort: never raises."""
    records = [kv for kv in (kv_list or []) if kv]
    if not records:
        return False
    try:
        if not bot_username:
            bot_username = await qr_service.resolve_bot_username_async(context)
        result = qr_service.format_batch_qr(records, bot_username)
        if not result:
            return False
        buffer, caption = result
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=buffer,
            caption=caption,
            parse_mode="HTML",
        )
        return True
    except Exception as exc:
        logging.warning(f"[QR] Could not send batch QR: {exc}")
        return False
