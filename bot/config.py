"""Environment loading and runtime configuration for the Telegram bot."""

import os

from dotenv import load_dotenv

# ─────────────────────────────────────────────
# ENV
# ─────────────────────────────────────────────
load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_2 = os.getenv("GEMINI_MODEL_2", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_3 = os.getenv("GEMINI_MODEL_3", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_4 = os.getenv("GEMINI_MODEL_4", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_5 = os.getenv("GEMINI_MODEL_5", "gemini-3.5-flash-lite").strip()

# Build API base URL.
# Priority: API_BASE_URL > OCR_API_URL (legacy, path stripped automatically)
API_BASE_URL = os.getenv("API_BASE_URL", "").strip().rstrip("/")
if not API_BASE_URL:
    _ocr_url = os.getenv("OCR_API_URL", "").strip().rstrip("/")
    for _suffix in ["/parse-text-gemini", "/parse-text"]:
        if _ocr_url.endswith(_suffix):
            _ocr_url = _ocr_url[: -len(_suffix)]
            break
    API_BASE_URL = _ocr_url

PADDLE_ENDPOINT = f"{API_BASE_URL}/parse-text"
GEMINI_ENDPOINT = f"{API_BASE_URL}/parse-text-gemini"

# PaddleOCR buttons are only offered when the backend actually has Paddle
# credentials. Without them /parse-text can only answer 503, so showing the
# button just wastes a tap. Set PADDLE_BASE_URL + PADDLE_API_KEY to re-enable.
PADDLE_ENABLED = bool(
    os.getenv("PADDLE_BASE_URL", os.getenv("JOB_URL", "")).strip()
    and os.getenv("PADDLE_API_KEY", os.getenv("TOKEN", "")).strip()
)

# Optional outbound proxy for Telegram only (ISP/firewall blocking 149.154.0.0/16).
# Leave empty to connect directly. Reachability is verified at startup instead.
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "").strip()

# Per-user settings store (workshop / location defaults). BOT_DATA_DIR lets
# hosts with an ephemeral filesystem point this at a mounted persistent disk.
BOT_DATA_DIR = os.getenv("BOT_DATA_DIR", "").strip()

# Exposed by the tiny aiohttp server so external uptime pingers can keep an
# always-on instance from spinning down.
KEEPALIVE_HOST = os.getenv("KEEPALIVE_HOST", "0.0.0.0").strip() or "0.0.0.0"
try:
    KEEPALIVE_PORT = int(os.getenv("PORT", "8080") or 8080)
except ValueError:
    KEEPALIVE_PORT = 8080

# ─────────────────────────────────────────────
# Persistent User Settings  (workshops.json)
# Key layout:
#   "<user_id>"       → workshop name  (legacy flat string)
#   "loc_<user_id>"   → location / Vị trí value
# ─────────────────────────────────────────────
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSHOP_FILE = "workshops.json"

# Resolved location of the settings file.
#   BOT_DATA_DIR set  -> <BOT_DATA_DIR>/workshops.json  (e.g. /var/data on Render)
#   else              -> ./workshops.json               (project root, as before)
#
# On a host with an EPHEMERAL filesystem (Render/Fly/Heroku) the project root is
# recreated from the git checkout on every deploy, so runtime writes are lost.
# To keep user preferences we either read/write the committed file in place
# (repo baked into the image, writable) or point BOT_DATA_DIR at a persistent
# disk. Volume usage is detected so the seed file is not re-copied over changes.
_SETTINGS_PATH = (
    os.path.join(BOT_DATA_DIR, WORKSHOP_FILE) if BOT_DATA_DIR else WORKSHOP_FILE
)
_SETTINGS_VOLUME_MANAGED = bool(BOT_DATA_DIR)

#: Machines shown per page. Kept low so the message stays far below Telegram's
#: 4096-character ceiling even with long Vietnamese machine names.
LIST_PER_PAGE = 15

TELEGRAM_API_ROOT = "https://api.telegram.org"
