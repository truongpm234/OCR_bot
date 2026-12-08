import os
import re
import io
import json

import time
import asyncio
import httpx
import logging
from datetime import datetime
from typing import Optional, Dict, List, Tuple, Iterable, Set
from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from PIL import Image, UnidentifiedImageError
from google import genai
from google.genai.errors import APIError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception
import gspread
from google.oauth2 import service_account

from app.config import (
    PADDLE_BASE_URL,
    PADDLE_API_KEY,
    PADDLE_MODEL,
    POLL_INTERVAL,
    MAX_WAIT_SECONDS,
    IMAGE_MAX_DIMENSION,
    IMAGE_JPEG_QUALITY,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    GEMINI_API_KEY_2,
    GEMINI_MODEL_2,
    GEMINI_API_KEY_3,
    GEMINI_MODEL_3,
    GEMINI_API_KEY_4,
    GEMINI_MODEL_4,
    GEMINI_API_KEY_5,
    GEMINI_MODEL_5,
    GOOGLE_SHEETS_CREDENTIALS_JSON,
    GOOGLE_SHEETS_CREDENTIALS_PATH,
    GOOGLE_SHEETS_NAME,
    GOOGLE_SHEETS_TAB_NAME,
    GOOGLE_SHEETS_TAB_INDEX,
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_DEDUP_ENABLED,
    logger,
)
from app.schemas import OCRResult
from app.paddle_transformer import transform_paddleocr_result
from app.http_client import get_http_client

# Single source of truth for text normalisation (shared with bot/services/qr_service).
from bot.services.text_utils import (
    DEDUP_EXEMPT,
    is_dedup_exempt,
    normalize as _normalize,
    normalize_position,
)
# Label-specific clean-up: workshop codes, column coordinates, status codes.
# Kept separate from text_utils because these rules are about the *label*
# conventions, not about comparing text.
from app.utils.label_normalizer import (
    normalize_status,
    normalize_workshop,
)



# --- PaddleOCR Validation Limits ---
PADDLE_MAX_FILE_SIZE = 20 * 1024 * 1024  # 20MB limit
PADDLE_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".pdf"}
PADDLE_ALLOWED_MIME_TYPES = {"image/png", "image/jpeg", "application/pdf"}

# --- Gemini Validation Limits ---
GEMINI_MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB limit
GEMINI_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
GEMINI_ALLOWED_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

# ─────────────────────────────────────────────────────────────────────────────
# Google Sheets write outcomes
#
# The functions below distinguish THREE outcomes, and every caller must handle
# all three. Conflating them is what produced the historical "✅ saved" lie
# (bot reported success while the sheet was unchanged).
#
#   • list of inserted ids (non-empty) -> rows were really written
#   • []                               -> ONLY "nothing to write" (duplicate/empty)
#   • raise SheetsUnavailableError      -> integration off / client not authorized
#   • raise SheetsWriteError            -> the write API itself failed
# ─────────────────────────────────────────────────────────────────────────────


class SheetsUnavailableError(RuntimeError):
    """Google Sheets integration is disabled or the client could not be authorized."""


class SheetsWriteError(RuntimeError):
    """The Google Sheets write API call failed at runtime."""


#: Column layout of the inventory sheet (A..I).
SHEET_HEADERS_FULL: List[str] = [
    "TÊN MMTB",      # A
    "Mã MMTB",       # B
    "MODEL",         # C
    "XƯỞNG",         # D
    "VỊ TRÍ",        # E
    "TRẠNG THÁI",    # F
    "NOTE",          # G — operator-maintained, never overwritten by the bot
    "QRCODE",        # H — Telegram deep link for this asset
    "NGÀY KIỂM TRA",  # I — last inspection date (dd/mm/yyyy), printed on the label
]

#: Column index of the unique asset code (0-based).
MMTB_COL_IDX = 1
#: Column index of the operator NOTE (0-based).
NOTE_COL_IDX = 6
#: Column index of the QRCODE deep link (0-based).
QR_COL_IDX = 7
#: Column index of the inspection date (0-based).
INSPECT_DATE_COL_IDX = 8
#: Number of columns written on INSERT (all of them).
SHEET_COLUMN_COUNT = len(SHEET_HEADERS_FULL)
#: Number of columns the bot is allowed to overwrite on an in-place UPDATE.
#: NOTE (G) and QRCODE (H) belong to the operator / other tooling.
SHEET_UPDATE_COLUMN_COUNT = 6

#: Sentinel codes that legitimately repeat (machine has no tag yet).
#: Defined once in ``bot.services.text_utils`` and re-exported here; use
#: :func:`is_dedup_exempt` rather than comparing against this set directly.



# Initialize Gemini Clients if API keys are present
client: Optional[genai.Client] = None
if GEMINI_API_KEY:
    logger.info(f"Initializing Google GenAI client 1 for model {GEMINI_MODEL}...")
    client = genai.Client(api_key=GEMINI_API_KEY)
else:
    logger.warning("GEMINI_API_KEY not configured. Client 1 will be initialized as None.")

client2: Optional[genai.Client] = None
if GEMINI_API_KEY_2:
    logger.info(f"Initializing Google GenAI client 2 for model {GEMINI_MODEL_2}...")
    client2 = genai.Client(api_key=GEMINI_API_KEY_2)
else:
    logger.warning("GEMINI_API_KEY_2 not configured. Client 2 will be initialized as None.")

client3: Optional[genai.Client] = None
if GEMINI_API_KEY_3:
    logger.info(f"Initializing Google GenAI client 3 for model {GEMINI_MODEL_3}...")
    client3 = genai.Client(api_key=GEMINI_API_KEY_3)
else:
    logger.warning("GEMINI_API_KEY_3 not configured. Client 3 will be initialized as None.")

client4: Optional[genai.Client] = None
if GEMINI_API_KEY_4:
    logger.info(f"Initializing Google GenAI client 4 for model {GEMINI_MODEL_4}...")
    client4 = genai.Client(api_key=GEMINI_API_KEY_4)
else:
    logger.warning("GEMINI_API_KEY_4 not configured. Client 4 will be initialized as None.")

client5: Optional[genai.Client] = None
if GEMINI_API_KEY_5:
    logger.info(f"Initializing Google GenAI client 5 for model {GEMINI_MODEL_5}...")
    client5 = genai.Client(api_key=GEMINI_API_KEY_5)
else:
    logger.warning("GEMINI_API_KEY_5 not configured. Client 5 will be initialized as None.")


class EquipmentOCRResult(BaseModel):
    """Structured response schema returned directly from the Gemini OCR generation call."""
    markdown: str = Field(
        description=(
            "All extracted text formatted as a markdown string, "
            "preserving the label's line structure. "
            "Example: 'MÁY HÀN CO2\\n\\nMã MMTB : B001\\n\\nModel : X1'"
        )
    )
    machine_name: str = Field(description="Full machine/equipment name as it appears on the label")
    ma_mmtb: str = Field(description="Equipment ID code labelled 'Mã MMTB'")
    model: str = Field(description="Model number labelled 'Model'")
    xuong: str = Field(
        description=(
            "Workshop code, upper case with no space: 'AH3', 'LA2'. "
            "Handwritten updates override the printed plate."
        )
    )
    vi_tri: str = Field(
        description=(
            "Plant column coordinate, upper case: 'A1', 'E18-19', 'C12'. "
            "Handwritten updates override the printed plate."
        )
    )
    status: str = Field(
        default="",
        description=(
            "Operating status. Copy the abbreviation written on the label "
            "('HDBT', 'KHĐ', 'KXĐ', 'Dừng chờ KH') or the full Vietnamese text. "
            "Empty when the label shows no status."
        )
    )


# ── PaddleOCR Helper Functions ──────────────────────────────────────────────

def parse_markdown_to_key_value(markdown_text: str) -> Dict[str, str]:
    """Extracts structured key-value maps from PaddleOCR's page markdown output."""
    key_value = {}
    if not markdown_text:
        return key_value

    lines = [line.strip() for line in markdown_text.split("\n") if line.strip()]
    if not lines:
        return key_value

    # 1. Heading/Title identification on first line
    first_line = lines[0]
    first_line_clean = re.sub(r"^#+\s*", "", first_line).strip()
    
    if first_line_clean and ":" not in first_line_clean and "：" not in first_line_clean:
        key_value["machine_name"] = first_line_clean

    # 2. Key-Value pairs capture
    kv_pattern = re.compile(r"^\s*(?:\*\*)?\s*([^*：:]+?)\s*(?:\*\*)?\s*[:：]\s*(.*)$")

    for line in lines:
        match = kv_pattern.match(line)
        if match:
            k = match.group(1).strip()
            v = match.group(2).strip()

            k = re.sub(r"^\*+\s*|\s*\*+$", "", k).strip()
            v = re.sub(r"^\*+\s*|\s*\*+$", "", v).strip()

            if k and v:
                key_value[k] = v

    return key_value


def validate_upload_paddle(filename: str, content_type: str, file_size: int):
    """Checks uploaded file extensions, MIME-types, and size limits for PaddleOCR."""
    import os

    if not filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file has an empty filename."
        )

    ext = os.path.splitext(filename.lower())[1]
    if ext not in PADDLE_ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file extension '{ext}'. Allowed extensions: {', '.join(PADDLE_ALLOWED_EXTENSIONS)}"
        )

    if content_type not in PADDLE_ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported MIME type '{content_type}'. Allowed types: {', '.join(PADDLE_ALLOWED_MIME_TYPES)}"
        )

    if file_size > PADDLE_MAX_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File exceeds maximum allowed size. Size: {file_size} bytes, Max: {PADDLE_MAX_FILE_SIZE} bytes (20MB)."
        )


def optimize_image_bytes(file_bytes: bytes, max_dim: int = IMAGE_MAX_DIMENSION, quality: int = IMAGE_JPEG_QUALITY) -> Tuple[bytes, bool, float]:
    """Optimizes image bytes in memory: if width or height > max_dim, resizes proportionally
    and re-encodes to JPEG with specified quality.
    Returns: (optimized_bytes, was_resized, elapsed_seconds)
    """
    t0 = time.perf_counter()
    try:
        with Image.open(io.BytesIO(file_bytes)) as img:
            w, h = img.size
            if w <= max_dim and h <= max_dim and img.format in ("JPEG", "MPO"):
                return file_bytes, False, round(time.perf_counter() - t0, 4)
            
            if w > max_dim or h > max_dim:
                ratio = min(max_dim / w, max_dim / h)
                new_w, new_h = max(1, int(w * ratio)), max(1, int(h * ratio))
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                was_resized = True
            else:
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                was_resized = False

            out_buf = io.BytesIO()
            img.save(out_buf, format="JPEG", quality=quality, optimize=True)
            optimized_bytes = out_buf.getvalue()
            elapsed = round(time.perf_counter() - t0, 4)
            logger.info(f"Image optimized: {len(file_bytes)} -> {len(optimized_bytes)} bytes (resized={was_resized}) in {elapsed:.3f}s")
            return optimized_bytes, was_resized, elapsed
    except Exception as exc:
        logger.warning(f"Image optimization skipped due to error: {exc}")
        return file_bytes, False, round(time.perf_counter() - t0, 4)


async def submit_ocr_job(filename: str, file_bytes: bytes, content_type: str) -> str:
    """Uploads file bytes directly to the Paddle OCR API in memory using shared HTTP client."""
    # Guard before the request: an unset PADDLE_BASE_URL used to reach httpx as ""
    # and surface as the cryptic "Request URL is missing an 'http://' or 'https://'
    # protocol". Fail with an actionable message instead.
    if not PADDLE_BASE_URL:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "PaddleOCR is not configured (PADDLE_BASE_URL is empty). "
                "Set PADDLE_BASE_URL and PADDLE_API_KEY in .env, "
                "or use /parse-text-gemini instead."
            )
        )
    if not PADDLE_API_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "PaddleOCR is not configured (PADDLE_API_KEY is empty). "
                "Set PADDLE_BASE_URL and PADDLE_API_KEY in .env, "
                "or use /parse-text-gemini instead."
            )
        )

    headers = {
        "Authorization": f"bearer {PADDLE_API_KEY}"
    }
    files = {
        "file": (filename, file_bytes, content_type)
    }
    data = {
        "model": PADDLE_MODEL,
        "optionalPayload": json.dumps({
            "useDocOrientationClassify": False,
            "useDocUnwarping": False,
            "useChartRecognition": False,
        })
    }

    logger.info(f"Submitting in-memory OCR job for file '{filename}'...")
    client = get_http_client()
    try:
        r = await client.post(
            PADDLE_BASE_URL,
            headers=headers,
            data=data,
            files=files,
            timeout=120.0
        )
    except httpx.TimeoutException:
        logger.error("Timeout occurred while submitting file to Paddle API")
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Paddle API request timed out during submission."
        )
    except httpx.RequestError as exc:
        logger.error(f"HTTP request error during submission: {exc}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to communicate with Paddle API: {exc}"
        )

    if r.status_code == 401:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Paddle API authentication failure. Please check your token."
        )
    
    if r.status_code != 200:
        logger.error(f"Paddle API submission returned status {r.status_code}: {r.text}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Downstream Paddle API submission failed with status {r.status_code}."
        )

    try:
        response_json = r.json()
        job_id = response_json["data"]["jobId"]
        logger.info(f"OCR Job submitted successfully. Job ID: {job_id}")
        return job_id
    except (KeyError, ValueError) as exc:
        logger.error(f"Malformed submission response from Paddle: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Malformed OCR submission response from Paddle API."
        )


async def poll_ocr_job(job_id: str) -> str:
    """Polls the Paddle API status using shared client and fast adaptive interval until 'done' or 'failed'."""
    headers = {
        "Authorization": f"bearer {PADDLE_API_KEY}"
    }
    status_url = f"{PADDLE_BASE_URL}/{job_id}"
    start_time = time.time()
    client = get_http_client()

    logger.info(f"Starting polling loop for Job ID {job_id}...")
    poll_count = 0
    while time.time() - start_time < MAX_WAIT_SECONDS:
        poll_count += 1
        try:
            r = await client.get(status_url, headers=headers, timeout=30.0)
        except httpx.TimeoutException:
            logger.warning(f"Timeout checking status for Job {job_id}, retrying...")
            await asyncio.sleep(POLL_INTERVAL)
            continue
        except httpx.RequestError as exc:
            logger.error(f"Error querying status for Job {job_id}: {exc}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to communicate with Paddle status API: {exc}"
            )

        if r.status_code == 401:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Paddle API authentication failed during status polling."
            )

        if r.status_code != 200:
            logger.error(f"Downstream Paddle status query returned status {r.status_code}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Downstream Paddle API status check failed: Status {r.status_code}."
            )

        try:
            res_data = r.json()
            data = res_data["data"]
            state = data["state"]
        except (KeyError, ValueError) as exc:
            logger.error(f"Malformed status response for Job {job_id}: {exc}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Malformed status response from Paddle API."
            )

        if state == "done":
            elapsed = round(time.time() - start_time, 3)
            logger.info(f"Job {job_id} done after {elapsed}s ({poll_count} status checks)")
            return data["resultUrl"]["jsonUrl"]

        if state == "failed":
            error_msg = data.get("errorMsg", "OCR job failed")
            logger.error(f"OCR Job {job_id} failed on Paddle server: {error_msg}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Downstream Paddle OCR job failed: {error_msg}"
            )

        await asyncio.sleep(POLL_INTERVAL)

    logger.error(f"Polling timed out for Job ID {job_id} after {MAX_WAIT_SECONDS} seconds.")
    raise HTTPException(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        detail="Paddle OCR job polling timed out."
    )


async def download_and_parse_jsonl(jsonl_url: str) -> List[OCRResult]:
    """Downloads JSONL layout result from Paddle and parses structured pages using shared HTTP client."""
    logger.info(f"Downloading OCR result from: {jsonl_url}")
    client = get_http_client()
    try:
        r = await client.get(jsonl_url, timeout=60.0)
        r.raise_for_status()
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Timeout downloading results from Paddle storage."
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to download results from Paddle: Status {exc.response.status_code}."
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Network error downloading results from Paddle: {exc}"
        )

    pages = []
    try:
        lines = r.text.strip().split("\n")
        for line in lines:
            if not line.strip():
                continue

            line_data = json.loads(line)
            result = line_data.get("result", {})

            for res in result.get("layoutParsingResults", []):
                markdown_text = res.get("markdown", {}).get("text", "")

                # Use the dedicated PaddleOCR transformer
                parsed    = transform_paddleocr_result(res)
                key_value = parsed.key_value

                pages.append(
                    OCRResult(
                        markdown=markdown_text,
                        key_value=key_value
                    )
                )
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        logger.error(f"Error parsing final JSONL results: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to parse malformed OCR JSONL result from Paddle."
        )

    return pages


async def check_paddle_connectivity() -> bool:
    """Validates external endpoint availability for PaddleOCR using shared client."""
    if not PADDLE_API_KEY or not PADDLE_BASE_URL:
        return False
    headers = {"Authorization": f"bearer {PADDLE_API_KEY}"}
    client = get_http_client()
    try:
        await client.get(PADDLE_BASE_URL, headers=headers, timeout=2.0)
        return True
    except Exception as exc:
        logger.warning(f"Paddle connection check failed: {exc}")
        return False


# ── Gemini OCR Helper Functions ─────────────────────────────────────────────

def validate_upload_gemini(filename: str, content_type: str, file_size: int):
    """Validates the uploaded file extension, MIME type, and size restrictions for Gemini OCR."""
    import os

    if not filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file has an empty filename."
        )

    ext = os.path.splitext(filename.lower())[1]
    if ext not in GEMINI_ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file extension '{ext}'. Allowed extensions: {', '.join(GEMINI_ALLOWED_EXTENSIONS)}"
        )

    if content_type not in GEMINI_ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported MIME type '{content_type}'. Allowed types: {', '.join(GEMINI_ALLOWED_MIME_TYPES)}"
        )

    if file_size > GEMINI_MAX_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File exceeds maximum allowed size. Size: {file_size} bytes, Max: {GEMINI_MAX_FILE_SIZE} bytes (5MB)."
        )


def verify_image_bytes(content: bytes) -> Image.Image:
    """Attempts to parse and verify the image bytes using PIL."""
    try:
        image = Image.open(io.BytesIO(content))
        image.verify()
        image = Image.open(io.BytesIO(content))
        return image
    except (UnidentifiedImageError, Exception) as img_err:
        logger.error(f"Image verification failed: {img_err}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is not a valid image."
        )


def is_rate_limit_error(exception: Exception) -> bool:
    """Helper filter for tenacity to retry on 429/RESOURCE_EXHAUSTED API errors."""
    if isinstance(exception, APIError):
        is_429 = exception.code == 429 or exception.status == "RESOURCE_EXHAUSTED"
        if is_429:
            logger.warning("Gemini API rate limit hit (429/RESOURCE_EXHAUSTED). Triggering tenacity retry...")
            return True
    return False


#: Instructions sent with every Gemini OCR request.
#:
#: Kept as a module constant so the rules can be asserted in a test: a prompt is
#: the only place these conventions are written down, and an accidental edit
#: would silently bring back the "reads the old printed plate" bug.
#:
#: The rules exist because a real label carries **two conflicting sources**: the
#: original printed plate and a handwritten white text box stuck over it during
#: a stock-take. Without an explicit priority rule the model reads the plate and
#: returns the workshop/position the machine no longer has.
OCR_PROMPT = """\
Perform OCR on this equipment label image and return the structured fields.

SOURCE PRIORITY — this is the most important rule:
The label may carry more than one layer of information:
  1. the original printed plate (old data),
  2. a white text box, sticker, or handwritten note stuck over it (new data),
  3. handwritten corrections written directly on the plate.
Layers 2 and 3 are ALWAYS newer than layer 1. When they disagree, the
handwritten / stuck-on value WINS for every field it mentions. Read the printed
plate only for fields the newer layer does not cover.
Example: the plate prints "Xưởng: AH3" and "Vị trí: RHT1 D10", while a white
text box says "ah3 , e18-19 hdbt" — the answer is Xưởng=AH3, Vị trí=E18-19,
status=HDBT. The printed "RHT1 D10" is stale and must NOT be returned.

FIELD FORMATS:
- xuong (workshop): two-letter plant prefix + workshop number, upper case, no
  space. AH=An Hạ, LA=Long An, MT=Miền Trung, NS=Nghi Sơn, VT=Vũng Tàu.
  "ah3" -> "AH3", "Xưởng AH 3" -> "AH3". If the label shows a workshop name
  instead of a code (e.g. "Tổ Bảo trì Miền Trung"), copy it as written.
- vi_tri (position): column letter A-F followed by the column number, upper
  case. A machine may span two columns, written with a dash: "E18-19".
  "e18-19" -> "E18-19", "b3" -> "B3", "a 23" -> "A23".
- status: copy the abbreviation exactly as written, or the full Vietnamese text
  if that is what the label shows. Known abbreviations:
  HDBT = hoạt động bình thường, KHĐ = không hoạt động,
  KXĐ = không xác định, Dừng chờ KH = dừng chờ kế hoạch.
  If the label shows a status that is not in this list, copy it verbatim —
  do not force it into one of the above.
- ma_mmtb and model: copy exactly as printed. Do not reformat, do not add or
  remove characters.
- machine_name: the full machine name as written on the label.

NEVER INVENT A VALUE. If a field is not visible anywhere on the image, return
an empty string for it. A guessed value is worse than a blank one, because the
operator cannot tell it apart from a real reading.

For 'markdown', reproduce all visible text preserving line breaks, including
the handwritten text box.
"""


def _generate_ocr_once(selected_client: genai.Client, selected_model: str, image: Image.Image) -> genai.types.GenerateContentResponse:
    """Single structured-OCR call against one already-selected client/model.

    Deliberately *not* wrapped in the 429 retry policy: a 429 usually means this
    particular key is out of quota, so the caller rotates to another key
    immediately instead of sleeping ~14s retrying a key that will keep failing.
    """
    logger.info(f"Executing Gemini {selected_model} structured OCR request...")
    return selected_client.models.generate_content(
        model=selected_model,
        contents=[image, OCR_PROMPT],
        config={
            "response_mime_type": "application/json",
            "response_schema": EquipmentOCRResult,
        }
    )


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception(is_rate_limit_error),
    reraise=True
)
def _generate_ocr_with(selected_client: genai.Client, selected_model: str, image: Image.Image) -> genai.types.GenerateContentResponse:
    """Single-key call *with* retries — used only when no other key remains."""
    return _generate_ocr_once(selected_client, selected_model, image)


def _client_slot(model_index: int):
    """Maps a 1-based model_index to (client, model) or (None, model) when unset."""
    slots = {
        1: (client, GEMINI_MODEL),
        2: (client2, GEMINI_MODEL_2),
        3: (client3, GEMINI_MODEL_3),
        4: (client4, GEMINI_MODEL_4),
        5: (client5, GEMINI_MODEL_5),
    }
    return slots.get(model_index, (client, GEMINI_MODEL))


def call_gemini_ocr(image: Image.Image, model_index: int = 1) -> genai.types.GenerateContentResponse:
    """Synchronous Gemini model call. Wrapped in tenacity retry policy."""
    selected_client, selected_model = _client_slot(model_index)

    if not selected_client:
        logger.error(f"Attempted to call Gemini OCR but client {model_index} is not initialized.")
        raise RuntimeError(f"Gemini Client {model_index} is not initialized due to missing API key.")

    return _generate_ocr_with(selected_client, selected_model, image)


def is_key_exhausted(exception: Exception) -> bool:
    """True when the failure means *this key* is used up, so another key may work.

    Covers 429 (quota / rate limit) and 403 (key disabled, leaked, or the project
    is not allowed). Anything else — a 404 model error, a bad image, a network
    fault — is not key-specific, so rotating would just waste the other keys.
    """
    if not isinstance(exception, APIError):
        return False
    if exception.code == 429 or exception.status == "RESOURCE_EXHAUSTED":
        return True
    return exception.code == 403


def active_gemini_slots() -> List[int]:
    """1-based indexes of the Gemini keys that are actually configured."""
    return [i for i in (1, 2, 3, 4, 5) if _client_slot(i)[0] is not None]


def call_gemini_ocr_rotating(image: Image.Image, preferred_index: int = 1) -> tuple[genai.types.GenerateContentResponse, int]:
    """OCR with automatic failover across every configured key.

    Tries ``preferred_index`` first (so the model the user tapped is honoured),
    then every other configured key in order. Returns the response plus the
    1-based index of the key that actually produced it.

    Raises the last error if every key fails, so the caller still sees why.
    """
    order = active_gemini_slots()
    if not order:
        raise RuntimeError("No Gemini API keys are configured. Set GEMINI_API_KEY in .env.")

    # Honour the user's pick, then fall back to the rest in ascending order.
    if preferred_index in order:
        order.remove(preferred_index)
        order.insert(0, preferred_index)

    last_error: Optional[Exception] = None
    for position, slot in enumerate(order):
        slot_client, slot_model = _client_slot(slot)
        is_last_key = position == len(order) - 1
        try:
            # Intermediate keys get one attempt only: a 429 means "out of
            # quota", so move on rather than sleeping on a doomed retry.
            # The final key keeps the retry policy, since there is nothing
            # left to rotate to and a transient blip may still clear.
            if is_last_key:
                response = _generate_ocr_with(slot_client, slot_model, image)
            else:
                response = _generate_ocr_once(slot_client, slot_model, image)
            if slot != preferred_index:
                logger.warning(
                    f"Gemini key {preferred_index} unavailable; succeeded with key {slot} ({slot_model})."
                )
            return response, slot
        except Exception as exc:
            if is_key_exhausted(exc) and not is_last_key:
                logger.warning(
                    f"Gemini key {slot} ({slot_model}) exhausted or forbidden "
                    f"(code={getattr(exc, 'code', '?')}). Trying next key..."
                )
                last_error = exc
                continue
            # Either not a key problem, or every key has now been tried.
            raise


async def check_gemini_connectivity() -> bool:
    """Asynchronously checks Gemini credentials and network connectivity."""
    active_clients = []
    if client:
        active_clients.append(client)
    if client2:
        active_clients.append(client2)
    if client3:
        active_clients.append(client3)
    if client4:
        active_clients.append(client4)
    if client5:
        active_clients.append(client5)

    if not active_clients:
        return False
    try:
        def _check():
            for _ in active_clients[0].models.list(config={"page_size": 1}):
                return True
            return False
        return await asyncio.to_thread(_check)
    except Exception as exc:
        logger.warning(f"Gemini connection health check failed: {exc}")
        return False


# ── Google Sheets Helper Functions ───────────────────────────────────────────

_gspread_client = None


def get_google_credentials():
    """Return the authorised Google service-account credentials, or ``None``.

    Single source of truth for Google auth. Both the Sheets client
    (:func:`get_gspread_client`) and the Drive/Sheets REST clients (used to
    embed label images, see :mod:`bot.services.sheet_image_service`) call this,
    so there is exactly one place that knows how credentials are loaded and
    which scopes are requested.

    The scopes cover both products: ``/auth/spreadsheets`` for reading and
    writing cells, ``/auth/drive`` for uploading the label PNG that an
    ``=IMAGE()`` cell points at.

    Returns ``None`` (never raises) when Sheets is disabled or auth fails, so
    callers can degrade instead of crashing a save.
    """
    if not GOOGLE_SHEETS_ENABLED:
        return None

    try:
        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]

        if GOOGLE_SHEETS_CREDENTIALS_JSON:
            logger.info(
                "Loading credentials from GOOGLE_SHEETS_CREDENTIALS_JSON environment variable..."
            )
            creds_info = json.loads(GOOGLE_SHEETS_CREDENTIALS_JSON)
            return service_account.Credentials.from_service_account_info(
                creds_info, scopes=scopes
            )

        if os.path.exists(GOOGLE_SHEETS_CREDENTIALS_PATH):
            logger.info(
                f"Loading credentials from file: {GOOGLE_SHEETS_CREDENTIALS_PATH}..."
            )
            return service_account.Credentials.from_service_account_file(
                GOOGLE_SHEETS_CREDENTIALS_PATH, scopes=scopes
            )

        logger.error(
            "No Google Sheets credentials found (neither "
            "GOOGLE_SHEETS_CREDENTIALS_JSON nor a file at "
            f"{GOOGLE_SHEETS_CREDENTIALS_PATH})."
        )
        return None
    except Exception as exc:
        logger.error(f"Failed to build Google credentials: {exc}")
        return None


def get_gspread_client():
    """Lazily initializes and returns the authorized gspread client."""
    global _gspread_client
    if not GOOGLE_SHEETS_ENABLED:
        return None
    if _gspread_client is None:
        try:
            logger.info("Initializing Google Sheets client...")
            creds = get_google_credentials()
            if creds is None:
                return None
            _gspread_client = gspread.authorize(creds)
            logger.info("Google Sheets client authorized successfully.")
        except Exception as exc:
            logger.error(f"Failed to authorize Google Sheets client: {exc}")
            return None
    return _gspread_client


def get_target_worksheet(spreadsheet: gspread.Spreadsheet) -> gspread.Worksheet:
    """Return the configured worksheet based on GOOGLE_SHEETS_TAB_NAME or GOOGLE_SHEETS_TAB_INDEX."""
    if GOOGLE_SHEETS_TAB_NAME:
        return spreadsheet.worksheet(GOOGLE_SHEETS_TAB_NAME)
    return spreadsheet.get_worksheet(GOOGLE_SHEETS_TAB_INDEX)


# ── Google Sheets Normalization Maps ─────────────────────────────────────────
KEY_MAPPING = {
    "Mã MMTB": ["mã mmtb", "mã máy", "ma mmtb", "ma may", "má", "mammtb"],
    "Model": ["model", "mô hình", "mo hinh"],
    "Xưởng": ["xưởng", "xương", "xuong", "px", "phân xưởng", "phan xuong", "nhà máy"],
    "Vị trí": ["vị trí", "vị tri", "vi tri", "vị tri", "vitri", "tri", "v tri"],
    "status": ["status", "trạng thái", "trang thai"],
    "NOTE": ["note", "ghi chú", "ghi chu"],
}



# ``_normalize`` / ``normalize_position`` are imported from ``bot.services.text_utils``
# at the top of this module so the bot and the sheet writer share one implementation.


def _col_letter(index: int) -> str:
    """Convert a 0-based column index to its A1 letter (0 -> 'A', 25 -> 'Z', 26 -> 'AA')."""
    if index < 0:
        raise ValueError(f"Column index must be >= 0, got {index}")
    letters = ""
    current = index
    while True:
        letters = chr(ord("A") + current % 26) + letters
        current = current // 26 - 1
        if current < 0:
            return letters


def _cell(row: List[str], index: int) -> str:
    """Safely read a cell from a possibly ragged row returned by ``get_all_values()``.

    Google returns short rows for trailing empty cells, so ``row[7]`` raises
    ``IndexError`` unless guarded.
    """
    if index < 0 or index >= len(row):
        return ""
    value = row[index]
    return "" if value is None else str(value).strip()


#: A1 range pinning ``values.append`` to the sheet's own 8-column table.
#:
#: ``append_rows()`` without ``table_range`` defaults to ``A1``, and the Sheets
#: API then *searches* that range to guess where the logical table lives. On a
#: sheet where A..F are sparse (a blank row in the middle, or leftover test rows
#: deleted) but column H is dense with QR links, that guess anchors on H and the
#: new row is written from column H instead of A — silently, with HTTP 200.
#: Naming ``A1:H1`` (header row, every bot column) removes the guesswork.
APPEND_TABLE_RANGE = f"A1:{_col_letter(SHEET_COLUMN_COUNT - 1)}1"


def _verify_append_anchor(response: dict, source: str) -> None:
    """Raise if Google appended to a table that does not start at column A.

    The response carries ``tableRange`` — the table the API found *before*
    appending. A mismatch means the row landed in the wrong columns while the
    request still succeeded, which is exactly the failure this guards against.

    Only the starting column matters here, so this check is unaffected by the
    ``tableRange`` / ``updates.updatedRange`` distinction that
    :func:`_appended_row_numbers` has to make.
    """
    table_range = ""
    if isinstance(response, dict):
        table_range = str(response.get("tableRange") or "").strip()

    # Empty tableRange means "no table found": Google then appends at the first
    # free row of the requested range, which is correct for us.
    if not table_range:
        return

    # The API may qualify the range with the sheet name ('Tab'!A1:H4 or Tab!A1:H4).
    if "!" in table_range:
        table_range = table_range.rsplit("!", 1)[1].strip()

    # Keep the column letters of the first cell only: 'A1:H4' -> 'A', 'H:H' -> 'H'.
    first_cell = table_range.split(":", 1)[0]
    start = "".join(ch for ch in first_cell if ch.isalpha()).upper()

    if start != "A":
        raise SheetsWriteError(
            f"Appended to the wrong columns: Google reported table "
            f"'{table_range}' instead of one starting at column A. The row was "
            f"written outside A..{_col_letter(SHEET_COLUMN_COUNT - 1)}; check the "
            f"sheet for a stray block of data to the right of the table."
        )
    logger.debug(f"[{source}] append anchored at '{table_range}'.")


def _appended_row_numbers(response: dict, count: int) -> List[int]:
    """1-based row numbers of the ``count`` rows just appended, or ``[]``.

    ``append_rows`` returns **two** ranges and they are not the same thing:

    * ``tableRange`` — the table *before* the append, e.g. ``'Tab'!A1:I123``.
      Its last row is the last row that already existed.
    * ``updates.updatedRange`` — the cells that were actually written, e.g.
      ``'Tab'!A124:I124``.

    Reading ``tableRange`` therefore points one row too high: the image for a
    new machine landed on the *previous* machine's row, which is why the sheet
    showed a plain link until the next save "pushed" it into place. The
    ``updatedRange`` is the authoritative answer.

    ``tableRange`` is still used as a fallback for a response that carries no
    ``updates`` block, but its last row is then treated as the last row
    *written* only when it is consistent with ``count``.

    Returns ``[]`` when neither range is usable, so callers fall back to a
    lookup instead of guessing a row and writing an image into the wrong
    machine.
    """
    if not isinstance(response, dict) or count <= 0:
        return []

    def _rows_from(range_text: str) -> List[int]:
        text = str(range_text or "").strip()
        if not text:
            return []
        if "!" in text:
            text = text.rsplit("!", 1)[1].strip()
        last_cell = text.split(":", 1)[-1]
        digits = "".join(ch for ch in last_cell if ch.isdigit())
        if not digits:
            return []
        last_row = int(digits)
        first_row = last_row - count + 1
        if first_row < 2:  # never point at the header row
            return []
        return list(range(first_row, last_row + 1))

    # Preferred: the cells the API says it wrote.
    updates = response.get("updates")
    if isinstance(updates, dict):
        rows = _rows_from(updates.get("updatedRange"))
        if rows:
            return rows

    # Fallback: `tableRange` describes the table *before* the append, so its
    # last row is the row just before the new block.
    table_range = str(response.get("tableRange") or "").strip()
    if not table_range:
        return []
    if "!" in table_range:
        table_range = table_range.rsplit("!", 1)[1].strip()
    last_cell = table_range.split(":", 1)[-1]
    digits = "".join(ch for ch in last_cell if ch.isdigit())
    if not digits:
        return []
    last_row = int(digits) + count
    first_row = last_row - count + 1
    if first_row < 2:
        return []
    return list(range(first_row, last_row + 1))


def today_ddmmyyyy() -> str:
    """Today's date as ``dd/mm/yyyy`` in the factory timezone.

    Mirrors :func:`bot.services.qr_service._now` so the date written to the
    sheet and the date printed on the label can never disagree. Falls back to
    local time when the tz database is missing (Windows without ``tzdata``).
    """
    tz_name = os.getenv("QR_TZ", "Asia/Ho_Chi_Minh").strip()
    if tz_name:
        try:
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(tz_name)).strftime("%d/%m/%Y")
        except Exception:  # pragma: no cover - depends on host tz data
            pass
    return datetime.now().strftime("%d/%m/%Y")


def build_qr_lookup_url(code: str) -> str:
    """Value written to the ``QRCODE`` column: a Telegram deep link for the asset.

    Text (not an image) keeps the sheet independent of any local uptime: scanning
    the cell opens the bot, which fetches the *live* row from the sheet.
    Returns ``""`` when the bot username or the code is unknown.
    """
    username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    code = (code or "").strip()
    if not username or not code or is_dedup_exempt(code):
        return ""
    return f"https://t.me/{username}?start={code}"




def get_standardized_value(key_value_dict: Dict[str, str], standard_key: str) -> str:
    """Finds value from a key-value dictionary using primary key or fuzzy aliases."""
    if not key_value_dict:
        return ""
        
    # Step 1: Try exact match first
    if standard_key in key_value_dict:
        return key_value_dict[standard_key]
        
    # Step 2: Try case-insensitive exact match
    for k, v in key_value_dict.items():
        if k.lower().strip() == standard_key.lower().strip():
            return v
            
    # Step 3: Try diacritic-insensitive normalization match
    norm_standard = _normalize(standard_key)
    for k, v in key_value_dict.items():
        if _normalize(k) == norm_standard:
            return v
            
    # Step 4: Try spelling variation aliases (case, whitespace, and diacritic insensitive)
    aliases = [_normalize(a) for a in KEY_MAPPING.get(standard_key, [])]
    for key, val in key_value_dict.items():
        if _normalize(key) in aliases:
            return val
            
    return ""


def extract_row_data(kv: Dict[str, str]) -> List[str]:
    """Standardise a key-value mapping into the 9 sheet columns (A..I).

    Layout: ``[TÊN MMTB, Mã MMTB, MODEL, XƯỞNG, VỊ TRÍ, TRẠNG THÁI, NOTE,
    QRCODE, NGÀY KIỂM TRA]``

    * ``NOTE`` (G) is written empty on insert — it is operator-maintained.
    * ``QRCODE`` (H) holds the Telegram deep link for the asset.
    * ``NGÀY KIỂM TRA`` (I) defaults to today (dd/mm/yyyy) so every new row has
      a date to print on its label; the operator can edit it later.
    """
    row = extract_row_data_for_update(kv)
    if not row:
        return [""] * SHEET_COLUMN_COUNT

    note = get_standardized_value(kv, "NOTE") if kv else ""
    code = row[MMTB_COL_IDX]
    inspected = get_standardized_value(kv, "NGÀY KIỂM TRA") if kv else ""
    return row + [note, build_qr_lookup_url(code), inspected or today_ddmmyyyy()]


#: Canonical key for column A. ``extract_row_data*`` and the bot's ``FIELDS``
#: must agree, otherwise a value is read from one key and written from another.
MACHINE_NAME_KEY = "machine_name"
#: Spellings accepted when *reading* column A from an OCR or UI dict.
MACHINE_NAME_ALIASES = (
    MACHINE_NAME_KEY,
    "TÊN MMTB",
    "tên mmtb",
    "tên thiết bị",
    "ten thiet bi",
    "machine name",
)

#: A value shaped like a plant coordinate ("B11-12", "C12 (AH2)", "A23").
#: Column A holds a machine *name*, so such a value means the columns were
#: mixed up somewhere upstream.
_POSITION_LIKE = re.compile(
    r"^[A-Z]{1,4}\s?\d{1,4}(?:\s?[-/]\s?\d{1,4})?(?:\s*\([^)]{1,20}\))?$"
)


def looks_like_position(value: str) -> bool:
    """True when ``value`` is shaped like a plant coordinate, not a name."""
    if not value:
        return False
    return bool(_POSITION_LIKE.match(str(value).strip().upper()))


def _resolve_machine_name(kv: Dict[str, str]) -> str:
    """Read column A with the same alias rules as ``get_standardized_value``.

    The old implementation hand-rolled its own lookup (trying ``machine_name``
    and then a few hard-coded spellings), so column A resolved differently from
    every other field. That asymmetry is what let a dict keyed one way be
    written from a value read the other way.
    """
    if not kv:
        return ""

    aliases = {_normalize(a) for a in MACHINE_NAME_ALIASES}

    # Pass 1: exact key.
    for key in MACHINE_NAME_ALIASES:
        if key in kv and kv[key] is not None:
            value = str(kv[key]).strip()
            if value:
                return value

    # Pass 2/3: case- and diacritic-insensitive key match.
    for key, value in kv.items():
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        if _normalize(key) in aliases:
            return text

    return ""


def extract_row_data_for_update(kv: Dict[str, str]) -> List[str]:
    """Standardise a key-value mapping into the 6 bot-owned columns (A..F).

    Used by the ``/f`` in-place edit flow so that operator data living in
    ``NOTE`` (G) and ``QRCODE`` (H) is never overwritten.
    """
    if not kv:
        return [""] * SHEET_UPDATE_COLUMN_COUNT

    machine_name = _resolve_machine_name(kv)

    ma_mmtb = get_standardized_value(kv, "Mã MMTB")
    model = get_standardized_value(kv, "Model")
    # The OCR engine may return "ah3" / "e18-19" / "hdbt" verbatim. Normalise
    # here so every caller (single photo, album, /sua, draft tab) stores the
    # same canonical form, and so the sheet and the printed QR never disagree.
    xuong = normalize_workshop(get_standardized_value(kv, "Xưởng"))
    # Normalise the column coordinate (the sheet mixes "A23" and "b3") so what
    # we store and what we encode into the QR always agree.
    vi_tri = normalize_position(get_standardized_value(kv, "Vị trí"))

    # Status is stored under the plain "status" key by the bot, but OCR may
    # return a Vietnamese label or an abbreviation instead, so resolve it with
    # the same pipeline. An unknown status is kept as written, never defaulted.
    status_val = normalize_status(get_standardized_value(kv, "status"))

    # A coordinate in column A is logged but NOT reordered: the operator
    # asked for the OCR values to be stored as read. Silently swapping A and E
    # rewrote correct data, which is worse than the symptom it tried to hide.
    if looks_like_position(machine_name):
        logger.warning(
            f"[SHEET] Column A value {machine_name!r} looks like a plant "
            "coordinate rather than a machine name. Writing as given."
        )

    # If Model is empty but is written in the machine name, extract it
    if not model and machine_name and "model" in machine_name.lower():
        parts = re.split(r'(?i)model', machine_name)
        if len(parts) > 1:
            model = parts[1].strip()
            # Clean up leading punctuation/separators
            model = re.sub(r'^[:：\-=\s]+', '', model).strip()

    return [machine_name, ma_mmtb, model, xuong, vi_tri, status_val]



def ensure_sheet_header(worksheet, source: str = "UNKNOWN") -> List[List[str]]:
    """Read all values and guarantee an 8-column header row.

    The upgrade is **in-place and never shrinks**: a legacy 6-column sheet gains
    ``NOTE``/``QRCODE`` on its first write and keeps working immediately.

    Returns the full value matrix (header first).
    """
    existing = worksheet.get_all_values()

    if not existing or not "".join(existing[0]).strip():
        logger.info(f"[{source}] Sheet is empty — writing {SHEET_COLUMN_COUNT}-column header.")
        try:
            worksheet.add_cols(SHEET_COLUMN_COUNT)
        except Exception as exc:
            logger.debug(f"[{source}] add_cols() skipped: {exc}")
        worksheet.update(
            range_name=f"A1:{_col_letter(SHEET_COLUMN_COUNT - 1)}1",
            values=[SHEET_HEADERS_FULL],
        )
        return [list(SHEET_HEADERS_FULL)]

    if len(existing[0]) < SHEET_COLUMN_COUNT:
        logger.info(
            f"[{source}] Upgrading header from {len(existing[0])} to "
            f"{SHEET_COLUMN_COUNT} columns."
        )
        try:
            worksheet.add_cols(SHEET_COLUMN_COUNT - len(existing[0]))
        except Exception as exc:
            logger.debug(f"[{source}] add_cols() skipped: {exc}")
        worksheet.update(
            range_name=f"A1:{_col_letter(SHEET_COLUMN_COUNT - 1)}1",
            values=[SHEET_HEADERS_FULL],
        )
        existing[0] = list(SHEET_HEADERS_FULL)

    return existing


#: Row numbers written by the most recent append, keyed for :func:`last_append_rows`.
#: A module-level side channel keeps ``append_results_to_sheet_sync``'s return
#: type (``List[str]``) unchanged for its many existing callers.
_LAST_APPEND_ROWS: dict = {}


def append_results_to_sheet_sync(
    results: List[OCRResult],
    source: str = "UNKNOWN",
    force: bool = False,
) -> List[str]:
    """Synchronous implementation to append OCR results to Google Sheets.

    Args:
        results:  List of OCRResult objects to persist.
        source:   Human-readable caller label used in log messages
                  (e.g. 'TELEGRAM_CONFIRM', 'TELEGRAM_CORRECTED_CONFIRM').
        force:    If True, bypasses sheet-level duplication validation check.

    Returns:
        List of Mã MMTB values that were **really** inserted.

    Raises:
        SheetsUnavailableError: integration disabled / client not authorized.
        SheetsWriteError:       the Sheets API call failed.

    An empty list therefore means **exactly one thing**: nothing was written
    because every record was a duplicate or had no usable code. Callers must
    never report success for ``[]``, and must never catch-and-ignore the
    exceptions above.
    """
    # ── Guard: sheets integration must be enabled ──────────────────────────
    if not GOOGLE_SHEETS_ENABLED:
        raise SheetsUnavailableError(
            "Google Sheets integration is disabled (no credentials configured)."
        )

    client = get_gspread_client()
    if not client:
        raise SheetsUnavailableError("Failed to initialize or authorize the Google Sheets client.")

    inserted_ids: List[str] = []
    skipped_duplicates: List[str] = []
    appended_rows: List[int] = []

    try:
        logger.info(f"[{source}] Opening Google Sheet: '{GOOGLE_SHEETS_NAME}'...")
        spreadsheet = client.open(GOOGLE_SHEETS_NAME)
        worksheet = get_target_worksheet(spreadsheet)

        existing = ensure_sheet_header(worksheet, source)

        # ── Build the set of existing Mã MMTB values over the WHOLE sheet ──
        # A windowed scan (e.g. last 100 rows) silently misses codes at the top
        # of a long sheet, which lets real duplicates through.
        existing_ma_mmtb = {
            _cell(row, MMTB_COL_IDX).lower()
            for row in existing[1:]
            if _cell(row, MMTB_COL_IDX)
        }
        logger.debug(
            f"[{source}] Dedup set contains {len(existing_ma_mmtb)} unique Mã MMTB values."
        )

        # ── Filter out duplicates and build the insert batch ───────────────
        rows_to_insert: List[List[str]] = []
        for result in results:
            row = extract_row_data(result.key_value)
            code = _cell(row, MMTB_COL_IDX)
            key = code.lower()
            is_real_code = bool(key) and not is_dedup_exempt(code)

            if GOOGLE_SHEETS_DEDUP_ENABLED and not force:
                if is_real_code and key in existing_ma_mmtb:
                    logger.warning(
                        f"[{source}] DUPLICATE SKIPPED — Mã MMTB '{code}' already exists."
                    )
                    skipped_duplicates.append(code)
                    continue
                if is_real_code:
                    # Guards against duplicates *within the same batch*.
                    existing_ma_mmtb.add(key)
            else:
                logger.debug(
                    f"[{source}] Dedup disabled or forced — skipping check for '{code}'."
                )

            rows_to_insert.append(row)
            inserted_ids.append(code)

        # ── Batch append (single request) ───────────────────────────────────
        if rows_to_insert:
            logger.info(
                f"[{source}] Appending {len(rows_to_insert)} row(s) "
                f"to '{GOOGLE_SHEETS_NAME}'..."
            )
            response = worksheet.append_rows(
                rows_to_insert, table_range=APPEND_TABLE_RANGE
            )
            _verify_append_anchor(response, source)
            appended_rows = _appended_row_numbers(response, len(rows_to_insert))
            logger.info(
                f"[{source}] Successfully saved {len(rows_to_insert)} row(s): "
                f"{[r[MMTB_COL_IDX] for r in rows_to_insert]}"
            )
        else:
            logger.warning(
                f"[{source}] No rows written — every record was a duplicate or had no code "
                f"({len(skipped_duplicates)} duplicate(s))."
            )

    except (SheetsUnavailableError, SheetsWriteError):
        raise
    except Exception as exc:
        logger.error(
            f"[{source}] Error appending to '{GOOGLE_SHEETS_NAME}': {exc}",
            exc_info=True,
        )
        raise SheetsWriteError(f"Failed to write to '{GOOGLE_SHEETS_NAME}': {exc}") from exc

    # Remember where the batch landed so the caller can embed each label image
    # in its *own* row. The return value stays ``List[str]`` for the many
    # existing callers; this side channel only carries the row numbers.
    _LAST_APPEND_ROWS.clear()
    _LAST_APPEND_ROWS.update(
        {"codes": list(inserted_ids), "rows": appended_rows, "source": source}
    )

    return inserted_ids


def last_append_rows() -> List[int]:
    """Row numbers written by the most recent :func:`append_results_to_sheet_sync`.

    Empty when the response carried no usable range (or nothing was written),
    in which case callers must fall back to a code lookup.
    """
    return list(_LAST_APPEND_ROWS.get("rows") or [])


async def append_results_to_sheet(
    results: List[OCRResult],
    source: str = "UNKNOWN",
    force: bool = False,
) -> List[str]:
    """Async wrapper — runs append_results_to_sheet_sync in a thread pool.

    NOTE: This function is intentionally NOT called by any route handler.
    It exists only for external callers (e.g. the Telegram bot) that need
    an async interface. Routes must NEVER call this directly.

    Propagates ``SheetsUnavailableError`` / ``SheetsWriteError`` so callers can
    tell "nothing to write" (``[]``) from "the write failed" (exception).
    """
    return await asyncio.to_thread(append_results_to_sheet_sync, results, source, force)




def lookup_row_by_mmtb_sync(
    mmtb_code: str,
    row_hint: Optional[int] = None,
) -> Optional[dict]:
    """Looks up a row in the Google Sheet by Mã MMTB value (fuzzy/diacritic-insensitive).

    Args:
        mmtb_code: The asset code to find.
        row_hint: 1-based row number the caller already knows is the right one
            (typically the row it just appended). Required for sentinel codes
            such as ``CHƯA CÓ MÃ``: those legitimately repeat, so a plain scan
            returns the *first* untagged machine and every later untagged save
            would overwrite that machine's label image instead of its own.

    Returns:
        A dict with:
            'row_index' – 1-based sheet row number (header = row 1, data starts at 2)
            'kv'        – dict mapping standard field keys to their cell values
        or None if not found or on error.
    """
    if not GOOGLE_SHEETS_ENABLED:
        logger.warning("[lookup_row_by_mmtb] Google Sheets disabled.")
        return None

    gsclient = get_gspread_client()
    if not gsclient:
        return None

    try:
        spreadsheet = gsclient.open(GOOGLE_SHEETS_NAME)
        worksheet   = get_target_worksheet(spreadsheet)
        all_values  = worksheet.get_all_values()

        if not all_values or len(all_values) < 2:
            return None

        norm_search = _normalize(mmtb_code)

        # Canonical mapping: sheet column index → internal kv key
        col_to_key = {
            0: "machine_name",
            1: "Mã MMTB",
            2: "Model",
            3: "Xưởng",
            4: "Vị trí",
            5: "status",
            6: "note",
            7: "qrcode",
        }

        def _row_to_result(row_num: int, row: List[str]) -> dict:
            kv = {}
            for col_idx in range(max(len(row), len(col_to_key))):
                key = col_to_key.get(col_idx, f"col_{col_idx}")
                kv[key] = _cell(row, col_idx)
            return {"row_index": row_num, "kv": kv}

        # A sentinel code (``CHƯA CÓ MÃ``) is shared by every untagged machine, so
        # scanning for it would always return the first one. When the caller
        # knows which row it just wrote, trust that row — but still verify the
        # code matches, so a stale hint can never point at the wrong machine.
        if row_hint and is_dedup_exempt(mmtb_code):
            hint_idx = int(row_hint)
            if 2 <= hint_idx <= len(all_values):
                hint_row = all_values[hint_idx - 1]
                if _normalize(_cell(hint_row, MMTB_COL_IDX)) == norm_search:
                    logger.info(
                        f"[lookup_row_by_mmtb] Sentinel '{mmtb_code}' resolved to "
                        f"the caller's row {hint_idx}."
                    )
                    return _row_to_result(hint_idx, hint_row)
                logger.warning(
                    f"[lookup_row_by_mmtb] Row hint {hint_idx} does not hold "
                    f"'{mmtb_code}'; falling back to a scan."
                )

        for row_num, row in enumerate(all_values[1:], start=2):  # skip header row
            cell_val = _cell(row, MMTB_COL_IDX)
            if cell_val and _normalize(cell_val) == norm_search:
                logger.info(
                    f"[lookup_row_by_mmtb] Found '{mmtb_code}' at row {row_num}."
                )
                return _row_to_result(row_num, row)

        logger.info(f"[lookup_row_by_mmtb] '{mmtb_code}' not found in sheet.")
        return None

    except Exception as exc:
        logger.error(f"[lookup_row_by_mmtb] Error: {exc}", exc_info=True)
        return None


def update_row_in_sheet_sync(
    row_index: int,
    row_data: list,
    source: str = "FIND_UPDATE",
    changed_keys: Optional[Iterable[str]] = None,
    note_value: Optional[str] = None,
) -> bool:
    """Updates a specific row in the Google Sheet in-place.

    Args:
        row_index: 1-based row number in the sheet (row 1 = header row).
        row_data:  List of cell values ordered as
                   [machine_name, ma_mmtb, model, xuong, vi_tri, status].
        source:    Human-readable caller label used in log messages.
        changed_keys: When supplied, only the columns whose ``kv`` key is in
                   this set are written. This is what keeps "edit Vị trí" from
                   rewriting column A: an untouched column is left exactly as the
                   sheet already has it, instead of being re-derived from ``kv``
                   (where a missing/renamed key used to resolve to ``""`` or to a
                   value borrowed from another column).

    Returns:
        True on success, False on error or when sheets are disabled.

    IMPORTANT: only the bot-owned columns (A..F) are written. ``NOTE`` (G) and
    ``QRCODE`` (H) hold operator data and must survive an edit, so they are
    never included in the update range.
    """
    if not GOOGLE_SHEETS_ENABLED:
        logger.warning(f"[{source}] Google Sheets disabled. Update skipped.")
        return False

    gsclient = get_gspread_client()
    if not gsclient:
        return False

    try:
        spreadsheet = gsclient.open(GOOGLE_SHEETS_NAME)
        worksheet   = get_target_worksheet(spreadsheet)

        # Never touch columns beyond the bot-owned range.
        payload = list(row_data)[:SHEET_UPDATE_COLUMN_COUNT]

        if changed_keys is not None:
            written = _write_only_changed_columns(
                worksheet, row_index, payload, changed_keys, source,
                note_value=note_value,
            )
            return written

        col_end = _col_letter(len(payload) - 1)
        cell_range = f"A{row_index}:{col_end}{row_index}"

        worksheet.update(cell_range, [payload])
        logger.info(
            f"[{source}] Row {row_index} updated successfully → {payload}"
        )
        return True

    except Exception as exc:
        logger.error(
            f"[{source}] Error updating row {row_index}: {exc}", exc_info=True
        )
        return False


#: ``kv`` keys that own each of the 6 bot-written columns, in A..F order.
#: A single source of truth so a column can never be matched to the wrong key.
UPDATE_COLUMN_KEYS: tuple = (
    "machine_name",
    "Mã MMTB",
    "Model",
    "Xưởng",
    "Vị trí",
    "status",
)

#: ``kv`` key holding the operator note. It lives outside A..F (column G), so an
#: edit to it is handled separately instead of being folded into the
#: ``UPDATE_COLUMN_KEYS`` list — otherwise ``_normalise_changed_keys(['note'])``
#: silently resolves to nothing and the note is never written.
NOTE_KV_KEY = "note"
#: Sheet column that holds the note (0-based; G).
NOTE_COLUMN_INDEX = 6


def _normalise_changed_keys(changed_keys: Iterable[str]) -> set:
    """Normalise an operator-supplied set of edited ``kv`` keys.

    Accepts both canonical keys (``machine_name``) and the spellings the bot
    allows in ``kv`` (``TÊN MMTB``, ``vi tri``, ``MÁY`` ...) so a caller cannot
    accidentally miss a column by using a different-but-equivalent name.
    """
    aliases = {}
    for index, canonical in enumerate(UPDATE_COLUMN_KEYS):
        names = {canonical, *KEY_MAPPING.get(canonical, [])}
        if canonical == "machine_name":
            names.update(MACHINE_NAME_ALIASES)
        for name in names:
            aliases[_normalize(name)] = index

    changed = set()
    for key in changed_keys:
        if key is None:
            continue
        index = aliases.get(_normalize(str(key)))
        if index is not None:
            changed.add(index)
    return changed


def _wants_note_update(changed_keys) -> bool:
    """True when the operator edited the NOTE (column G).

    NOTE is outside ``A..F``, so it cannot be represented in
    :func:`_normalise_changed_keys`; the caller writes that cell separately.
    """
    if not changed_keys:
        return False
    wanted = {_normalize(NOTE_KV_KEY), _normalize("NOTE"), _normalize("ghi chu")}
    return any(_normalize(str(k)) in wanted for k in changed_keys if k)


def _write_only_changed_columns(
    worksheet,
    row_index: int,
    payload: list,
    changed_keys: Iterable[str],
    source: str,
    note_value: Optional[str] = None,
) -> bool:
    """Write just the columns the operator actually edited.

    Columns are written one at a time so an untouched one is never even
    addressed. A single ``update`` over a contiguous block would require
    sending a value for every column in between, which is exactly how an edit
    to ``Vị trí`` used to rewrite ``TÊN MMTB``.

    ``note_value`` (column G) is written only when the operator edited the note,
    detected by :func:`_wants_note_update`. Passing ``None`` means "the note was
    not touched", so an existing note always survives an edit to another field.

    Returns True when the writes succeeded (including the "nothing changed"
    case, which intentionally writes nothing).
    """
    wanted = _normalise_changed_keys(changed_keys)
    write_note = _wants_note_update(changed_keys)

    if not wanted and not write_note:
        # Nothing was edited: rewriting the row would only risk clobbering it.
        logger.info(
            f"[{source}] Row {row_index}: no column marked as changed — nothing written."
        )
        return True

    cells = []
    written_columns = []
    for index in sorted(wanted):
        if index >= len(payload):
            continue
        letter = _col_letter(index)
        cells.append(
            {
                "range": f"{letter}{row_index}",
                "values": [[payload[index]]],
            }
        )
        written_columns.append(f"{letter}={payload[index]!r}")

    if write_note:
        letter = _col_letter(NOTE_COLUMN_INDEX)
        cells.append(
            {
                "range": f"{letter}{row_index}",
                "values": [[note_value or ""]],
            }
        )
        written_columns.append(f"{letter}={note_value or ''!r}")

    if not cells:
        logger.warning(
            f"[{source}] Row {row_index}: changed columns are outside the "
            f"bot-owned range A..{_col_letter(SHEET_UPDATE_COLUMN_COUNT - 1)}."
        )
        return False

    worksheet.batch_update(cells)
    logger.info(
        f"[{source}] Row {row_index} updated (changed columns only) → "
        + ", ".join(written_columns)
    )
    return True

