import os
import re
import io
import json
import unicodedata

import time
import asyncio
import httpx
import logging
from typing import Optional, Dict, List, Tuple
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

# --- PaddleOCR Validation Limits ---
PADDLE_MAX_FILE_SIZE = 20 * 1024 * 1024  # 20MB limit
PADDLE_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".pdf"}
PADDLE_ALLOWED_MIME_TYPES = {"image/png", "image/jpeg", "application/pdf"}

# --- Gemini Validation Limits ---
GEMINI_MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB limit
GEMINI_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
GEMINI_ALLOWED_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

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
    xuong: str = Field(description="Workshop / xưởng value")
    vi_tri: str = Field(description="Location value labelled 'Vị trí'")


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


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception(is_rate_limit_error),
    reraise=True
)
def call_gemini_ocr(image: Image.Image, model_index: int = 1) -> genai.types.GenerateContentResponse:
    """Synchronous Gemini model call. Wrapped in tenacity retry policy."""
    selected_client = client
    selected_model = GEMINI_MODEL

    if model_index == 2:
        selected_client = client2
        selected_model = GEMINI_MODEL_2
    elif model_index == 3:
        selected_client = client3
        selected_model = GEMINI_MODEL_3
    elif model_index == 4:
        selected_client = client4
        selected_model = GEMINI_MODEL_4
    elif model_index == 5:
        selected_client = client5
        selected_model = GEMINI_MODEL_5

    if not selected_client:
        logger.error(f"Attempted to call Gemini OCR but client {model_index} is not initialized.")
        raise RuntimeError(f"Gemini Client {model_index} is not initialized due to missing API key.")

    logger.info(f"Executing Gemini {selected_model} structured OCR request...")
    response = selected_client.models.generate_content(
        model=selected_model,
        contents=[
            image,
            "Perform OCR on this equipment label image. "
            "Extract the following fields: markdown, machine_name, ma_mmtb, model, xuong, vi_tri. "
            "For 'markdown', reproduce all visible text preserving line breaks. "
            "Extract all other fields exactly as they appear on the label."
        ],
        config={
            "response_mime_type": "application/json",
            "response_schema": EquipmentOCRResult,
        }
    )
    return response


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


def get_gspread_client():
    """Lazily initializes and returns the authorized gspread client."""
    global _gspread_client
    if not GOOGLE_SHEETS_ENABLED:
        return None
    if _gspread_client is None:
        try:
            logger.info("Initializing Google Sheets client...")
            scopes = [
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive"
            ]
            
            if GOOGLE_SHEETS_CREDENTIALS_JSON:
                logger.info("Loading credentials from GOOGLE_SHEETS_CREDENTIALS_JSON environment variable...")
                creds_info = json.loads(GOOGLE_SHEETS_CREDENTIALS_JSON)
                creds = service_account.Credentials.from_service_account_info(
                    creds_info,
                    scopes=scopes
                )
            elif os.path.exists(GOOGLE_SHEETS_CREDENTIALS_PATH):
                logger.info(f"Loading credentials from file: {GOOGLE_SHEETS_CREDENTIALS_PATH}...")
                creds = service_account.Credentials.from_service_account_file(
                    GOOGLE_SHEETS_CREDENTIALS_PATH,
                    scopes=scopes
                )
            else:
                raise ValueError("No Google Sheets credentials found (neither env variable nor file).")
                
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
    "Mã MMTB": ["mã mmtb", "mã máy", "ma mmtb", "ma may", "má"],
    "Model": ["model", "mô hình"],
    "Xưởng": ["xưởng", "xương", "xuong"],
    "Vị trí": ["vị trí", "vị tri", "vi tri", "vị tri"],
}


def _normalize(s: str) -> str:
    """Strips diacritics and lowercases for fuzzy key matching."""
    return unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower().strip()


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
    """Robustly standardizes key-value mappings for Google Sheets columns."""
    if not kv:
        return ["", "", "", "", "", ""]
        
    # Extract machine name using robust standard fallbacks
    machine_name = ""
    for k in ["machine_name", "TÊN MMTB", "tên mmtb", "tên thiết bị", "machine name"]:
        if k in kv:
            machine_name = kv[k]
            break
        # Case insensitive fallback
        matched = False
        for ok in kv:
            if ok.lower().strip() == k.lower().strip():
                machine_name = kv[ok]
                matched = True
                break
        if matched:
            break

    # Standardize other fields using the key mapping Aliases
    ma_mmtb = get_standardized_value(kv, "Mã MMTB")
    model = get_standardized_value(kv, "Model")
    xuong = get_standardized_value(kv, "Xưởng")
    vi_tri = get_standardized_value(kv, "Vị trí")
    status_val = kv.get("status", "")

    # If Model is empty but is written in the machine name, extract it
    if not model and machine_name and "model" in machine_name.lower():
        parts = re.split(r'(?i)model', machine_name)
        if len(parts) > 1:
            model = parts[1].strip()
            # Clean up leading punctuation/separators
            model = re.sub(r'^[:：\-=\s]+', '', model).strip()

    return [machine_name, ma_mmtb, model, xuong, vi_tri, status_val]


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
        List of Mã MMTB values that were actually inserted
        (skipped duplicates are excluded).
    """
    # ── Guard: sheets integration must be enabled ──────────────────────────
    if not GOOGLE_SHEETS_ENABLED:
        logger.warning(
            f"[{source}] Google Sheets integration is disabled. Save skipped."
        )
        return []

    client = get_gspread_client()
    if not client:
        logger.warning(
            f"[{source}] gspread client unavailable. Save skipped."
        )
        return []

    inserted_ids: List[str] = []

    try:
        logger.info(f"[{source}] Opening Google Sheet: '{GOOGLE_SHEETS_NAME}'...")
        spreadsheet = client.open(GOOGLE_SHEETS_NAME)
        worksheet   = get_target_worksheet(spreadsheet)

        # ── Ensure header row exists ───────────────────────────────────────
        existing = worksheet.get_all_values()
        if not existing:
            headers = ["TÊN MMTB", "Mã MMTB", "MODEL", "XƯỞNG", "VỊ TRÍ", "TRẠNG THÁI"]
            logger.info(f"[{source}] Sheet is empty — writing headers.")
            worksheet.append_row(headers)
            existing = [headers]

        # ── Build set of existing Mã MMTB values (col index 1, 0-based) ───
        # Scan up to the last 100 data rows to catch recent duplicates.
        DEDUP_WINDOW = 100
        data_rows  = existing[1:]          # skip header
        recent_rows = data_rows[-DEDUP_WINDOW:] if len(data_rows) > DEDUP_WINDOW else data_rows
        existing_ma_mmtb = {
            row[1].strip().lower()
            for row in recent_rows
            if len(row) > 1 and row[1].strip()
        }
        logger.debug(
            f"[{source}] Dedup window contains {len(existing_ma_mmtb)} unique Mã MMTB values."
        )

        # Sentinel values that can appear multiple times (no real code assigned yet)
        DEDUP_EXEMPT = {"chưa có mã", "chua co ma"}

        # ── Filter out duplicates and build insert batch ───────────────────
        rows_to_insert = []
        for result in results:
            row     = extract_row_data(result.key_value)
            ma_mmtb = row[1].strip().lower() if len(row) > 1 else ""

            if GOOGLE_SHEETS_DEDUP_ENABLED and not force:
                if ma_mmtb and ma_mmtb not in DEDUP_EXEMPT and ma_mmtb in existing_ma_mmtb:
                    logger.warning(
                        f"[{source}] DUPLICATE SKIPPED — Mã MMTB '{row[1]}' "
                        f"already exists in the last {DEDUP_WINDOW} rows."
                    )
                    continue
                # Only track real codes in the dedup set (not sentinel values)
                if ma_mmtb and ma_mmtb not in DEDUP_EXEMPT:
                    existing_ma_mmtb.add(ma_mmtb)  # guard within same batch
            else:
                logger.debug(f"[{source}] Dedup disabled or forced — skipping duplicate check for '{row[1]}'.")

            rows_to_insert.append(row)
            if ma_mmtb:
                inserted_ids.append(row[1])

        # ── Batch append ───────────────────────────────────────────────────
        if rows_to_insert:
            logger.info(
                f"[{source}] Appending {len(rows_to_insert)} row(s) "
                f"to '{GOOGLE_SHEETS_NAME}'..."
            )
            worksheet.append_rows(rows_to_insert)
            logger.info(
                f"[{source}] Successfully saved {len(rows_to_insert)} row(s): "
                f"{[r[1] for r in rows_to_insert]}"
            )
        else:
            logger.info(f"[{source}] No new rows to insert (all duplicates skipped).")

    except Exception as exc:
        logger.error(
            f"[{source}] Error appending to '{GOOGLE_SHEETS_NAME}': {exc}",
            exc_info=True,
        )

    return inserted_ids


async def append_results_to_sheet(
    results: List[OCRResult],
    source: str = "UNKNOWN",
    force: bool = False,
) -> List[str]:
    """Async wrapper — runs append_results_to_sheet_sync in a thread pool.

    NOTE: This function is intentionally NOT called by any route handler.
    It exists only for external callers (e.g. the Telegram bot) that need
    an async interface. Routes must NEVER call this directly.
    """
    if not GOOGLE_SHEETS_ENABLED:
        logger.debug(
            f"[{source}] Google Sheets integration disabled. Async dispatch skipped."
        )
        return []
    return await asyncio.to_thread(append_results_to_sheet_sync, results, source, force)



def lookup_row_by_mmtb_sync(mmtb_code: str) -> Optional[dict]:
    """Looks up a row in the Google Sheet by Mã MMTB value (fuzzy/diacritic-insensitive).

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

        # Column index for Mã MMTB is 1 (second column) per sheet convention
        MMTB_COL_IDX = 1

        # Canonical mapping: sheet column index → internal kv key
        col_to_key = {
            0: "machine_name",
            1: "Mã MMTB",
            2: "Model",
            3: "Xưởng",
            4: "Vị trí",
            5: "status",
        }

        for row_num, row in enumerate(all_values[1:], start=2):  # skip header row
            if len(row) > MMTB_COL_IDX:
                cell_val = row[MMTB_COL_IDX].strip()
                if _normalize(cell_val) == norm_search:
                    kv = {}
                    for col_idx, val in enumerate(row):
                        key = col_to_key.get(col_idx, f"col_{col_idx}")
                        kv[key] = val.strip()
                    logger.info(
                        f"[lookup_row_by_mmtb] Found '{mmtb_code}' at row {row_num}."
                    )
                    return {"row_index": row_num, "kv": kv}

        logger.info(f"[lookup_row_by_mmtb] '{mmtb_code}' not found in sheet.")
        return None

    except Exception as exc:
        logger.error(f"[lookup_row_by_mmtb] Error: {exc}", exc_info=True)
        return None


def update_row_in_sheet_sync(
    row_index: int,
    row_data: list,
    source: str = "FIND_UPDATE",
) -> bool:
    """Updates a specific row in the Google Sheet in-place.

    Args:
        row_index: 1-based row number in the sheet (row 1 = header row).
        row_data:  List of cell values ordered as
                   [machine_name, ma_mmtb, model, xuong, vi_tri, status].
        source:    Human-readable caller label used in log messages.

    Returns:
        True on success, False on error or when sheets are disabled.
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

        num_cols  = len(row_data)
        col_end   = chr(ord('A') + num_cols - 1)          # e.g. 6 cols → 'F'
        cell_range = f"A{row_index}:{col_end}{row_index}"

        worksheet.update(cell_range, [row_data])
        logger.info(
            f"[{source}] Row {row_index} updated successfully → {row_data}"
        )
        return True

    except Exception as exc:
        logger.error(
            f"[{source}] Error updating row {row_index}: {exc}", exc_info=True
        )
        return False
