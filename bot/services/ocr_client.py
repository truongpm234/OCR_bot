"""HTTP OCR client helpers and session context overrides."""

import logging

import httpx
from telegram.ext import ContextTypes

from bot.services.settings_service import get_user_location, get_user_workshop


def _apply_context_overrides(kv: dict, context: ContextTypes.DEFAULT_TYPE, user_id: int) -> dict:
    ws = context.user_data.get("workshop") or get_user_workshop(user_id)
    if ws:
        keys_to_remove = [k for k in kv if k.lower().strip() in
                          ["xưởng", "xuong", "xuong san xuat", "nha may", "xương"]]
        for k in keys_to_remove:
            del kv[k]
        kv["Xưởng"] = ws

    pos = context.user_data.get("current_position") or get_user_location(user_id)
    if pos:
        keys_to_remove = [k for k in kv if k.lower().strip() in
                          ["vị trí", "vi tri", "vitri", "vi tri ", "tri"]]
        for k in keys_to_remove:
            del kv[k]
        kv["Vị trí"] = pos

    return kv


async def _ocr_one_image(bot, file_id: str, endpoint: str, index: int) -> dict:
    """
    Downloads a Telegram photo and POSTs it to the OCR endpoint.
    Returns a dict with keys: file_id, kv, markdown, error.
    """
    try:
        telegram_file = await bot.get_file(file_id)
        image_bytes = bytes(await telegram_file.download_as_bytearray())
        logging.info(f"[MULTI] Image {index}: downloaded {len(image_bytes)} bytes → {endpoint}")

        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                endpoint,
                files=[("files", ("image.jpg", image_bytes, "image/jpeg"))],
            )

        if response.status_code != 200:
            logging.error(f"[MULTI] Image {index}: API error {response.status_code}")
            return {"file_id": file_id, "kv": {}, "markdown": "",
                    "error": f"API lỗi {response.status_code}"}

        data = response.json()
        results = data.get("results", [])
        if not results:
            return {"file_id": file_id, "kv": {}, "markdown": "",
                    "error": "Không tìm thấy kết quả OCR"}

        result = results[0]
        kv = dict(result.get("key_value", {}))
        markdown = result.get("markdown", "")
        return {"file_id": file_id, "kv": kv, "markdown": markdown, "error": None}

    except httpx.TimeoutException:
        logging.error(f"[MULTI] Image {index}: timeout")
        return {"file_id": file_id, "kv": {}, "markdown": "", "error": "Timeout"}
    except Exception as e:
        logging.exception(f"[MULTI] Image {index}: unexpected error")
        return {"file_id": file_id, "kv": {}, "markdown": "", "error": str(e)}
