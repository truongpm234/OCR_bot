"""Pre-flight check for `.env` — run this BEFORE starting the bot.

Reports, in order:

    1. required variables are present (and not still placeholders)
    2. the Telegram token is valid (calls getMe) and prints the bot @username
    3. Telegram username matches the token
    4. the Google credentials file parses as a Service Account
    5. the service account can actually OPEN the target spreadsheet

Check 5 is the one people skip, and it is the cause of most
``❌ SheetsUnavailableError`` reports: a perfect JSON file still fails until
the spreadsheet is shared with the service account's ``client_email``.

Usage
-----
    .\\.venv\\Scripts\\python.exe scratch/check_env.py

Nothing is written and nothing is sent. Safe to run any time.
Exit code 0 = ready to start, 1 = something needs fixing.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# The emoji/box-drawing output cannot be encoded by the default cp1252 console.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

OK = "  [OK]   "
BAD = "  [FAIL] "
WARN = "  [WARN] "

# Values that look filled-in but are really the template placeholder.
PLACEHOLDERS = {"", "your_token_here", "changeme", "<dan-token-moi-tu-BotFather>"}

_failures = 0


def fail(message: str, hint: str = "") -> None:
    global _failures
    _failures += 1
    print(BAD + message)
    if hint:
        print("         -> " + hint)


def ok(message: str) -> None:
    print(OK + message)


def warn(message: str, hint: str = "") -> None:
    print(WARN + message)
    if hint:
        print("         -> " + hint)


def is_placeholder(value: str) -> bool:
    v = (value or "").strip()
    if v in PLACEHOLDERS:
        return True
    return v.startswith("<") and v.endswith(">")


# ─────────────────────────────────────────────────────────────────────────────
# 1. Required variables
# ─────────────────────────────────────────────────────────────────────────────


def check_required() -> None:
    import os

    print("\n[1/5] Bien bat buoc")

    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if is_placeholder(token):
        fail(
            "TELEGRAM_BOT_TOKEN chua duoc dien",
            "Lay tai @BotFather -> /mybots -> chon bot -> API Token",
        )
    else:
        ok(f"TELEGRAM_BOT_TOKEN da dien ({len(token)} ky tu)")

    # app.config raises ValueError unless at least one engine is configured.
    from app import config

    engines = []
    if config.PADDLE_BASE_URL and config.PADDLE_API_KEY:
        engines.append("PaddleOCR")
    gemini_keys = [
        k
        for k in (
            config.GEMINI_API_KEY,
            config.GEMINI_API_KEY_2,
            config.GEMINI_API_KEY_3,
            config.GEMINI_API_KEY_4,
            config.GEMINI_API_KEY_5,
        )
        if k
    ]
    if gemini_keys:
        engines.append(f"Gemini x{len(gemini_keys)}")

    if engines:
        ok("OCR engine: " + ", ".join(engines))
    else:
        fail(
            "Khong co OCR engine nao",
            "Dien GEMINI_API_KEY hoac PADDLE_BASE_URL + PADDLE_API_KEY",
        )

    if gemini_keys:
        ok(f"Gemini key(s): {len(gemini_keys)}/5 -> rotation active")
        names = ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3",
                 "GEMINI_API_KEY_4", "GEMINI_API_KEY_5")
        values = (config.GEMINI_API_KEY, config.GEMINI_API_KEY_2, config.GEMINI_API_KEY_3,
                  config.GEMINI_API_KEY_4, config.GEMINI_API_KEY_5)
        for name, key in zip(names, values):
            if key:
                print(f"           {name:<18} set   (len={len(key)}, ...{key[-6:]})")
            else:
                print(f"           {name:<18} empty")
        if len(gemini_keys) == 1:
            warn(
                "Chi co 1 Gemini key",
                "Them GEMINI_API_KEY_2..5 vao .env de tu dong xoay vong khi het quota",
            )

    if config.GEMINI_API_KEY:
        # A typo here costs one failed request per photo, so surface it early.
        model = config.GEMINI_MODEL
        if not model.startswith("gemini-"):
            warn(
                f"GEMINI_MODEL='{model}' khong giong ten model Gemini",
                "Vi du hop le: gemini-2.5-flash-lite",
            )
        else:
            ok(f"GEMINI_MODEL = {model}")

    username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip()
    if is_placeholder(username):
        warn(
            "TELEGRAM_BOT_USERNAME trong",
            "QR van tao duoc nhung chi co dong 1, cot QRCODE (H) se trong",
        )
    else:
        ok(f"TELEGRAM_BOT_USERNAME = {username.lstrip('@')}")

# ─────────────────────────────────────────────────────────────────────────────
# 2 + 3. Telegram
# ─────────────────────────────────────────────────────────────────────────────


def check_telegram() -> None:
    import os

    print("\n[2/5] Telegram token")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if is_placeholder(token):
        warn("Bo qua: chua co token")
        return

    try:
        import httpx

        resp = httpx.get(
            f"https://api.telegram.org/bot{token}/getMe", timeout=15.0
        )
        payload = resp.json()
    except Exception as exc:  # network, DNS, timeout
        warn(f"Khong goi duoc Telegram API: {exc}")
        return

    if not payload.get("ok"):
        fail(
            "Token KHONG hop le: " + str(payload.get("description")),
            "Token co the da bi revoke. Tao token moi tai @BotFather",
        )
        return

    me = payload["result"]
    ok(f"Token hop le: @{me.get('username')} ({me.get('first_name')})")

    print("\n[3/5] Telegram username khop")
    configured = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    actual = str(me.get("username", ""))
    if not configured:
        warn("Bo qua: TELEGRAM_BOT_USERNAME dang trong")
    elif configured.lower() == actual.lower():
        ok(f"Khop: @{actual}")
    else:
        fail(
            f"TELEGRAM_BOT_USERNAME='{configured}' nhung token thuoc ve @{actual}",
            "Sua TELEGRAM_BOT_USERNAME cho dung, neu khong deep link trong QR se sai",
        )



# ─────────────────────────────────────────────────────────────────────────────
# 4 + 5. Google Sheets
# ─────────────────────────────────────────────────────────────────────────────


def load_service_account() -> dict | None:
    import os

    raw = os.getenv("GOOGLE_SHEETS_CREDENTIALS_JSON", "").strip()
    if raw:
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            fail(
                f"GOOGLE_SHEETS_CREDENTIALS_JSON khong phai JSON hop le: {exc}",
                "Thu dung GOOGLE_SHEETS_CREDENTIALS_PATH=credentials.json thay the",
            )
            return None

    from app import config

    path = Path(config.GOOGLE_SHEETS_CREDENTIALS_PATH)
    if not path.is_absolute():
        path = ROOT / path
    if not path.exists():
        fail(
            f"Khong tim thay file credentials: {path}",
            "Xem README muc 'Google Sheets' de tao Service Account JSON",
        )
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(
            f"File {path.name} khong phai JSON hop le: {exc}",
            "Tai lai key JSON tu Google Cloud Console",
        )
        return None


def check_sheets() -> None:
    print("\n[4/5] Google credentials")
    info = load_service_account()
    if info is None:
        return

    missing = [k for k in ("client_email", "private_key", "type") if k not in info]
    if missing:
        fail(
            f"Thieu truong {missing} trong credentials",
            "File nay khong phai Service Account key. Tai lai loai JSON dung",
        )
        return
    if info.get("type") != "service_account":
        fail(
            f"type='{info.get('type')}' thay vi 'service_account'",
            "Can dung Service Account key, khong phai OAuth client ID",
        )
        return

    client_email = info["client_email"]
    ok(f"Service account: {client_email}")

    print("\n[5/5] Quyen truy cap Google Sheet")
    from app import config

    try:
        import gspread

        client = gspread.service_account_from_dict(info)
        sheet = client.open(config.GOOGLE_SHEETS_NAME)
    except Exception as exc:
        text = str(exc)
        if "404" in text or "not found" in text.lower():
            fail(
                f"Khong mo duoc file '{config.GOOGLE_SHEETS_NAME}' ({exc})",
                f"Kiem tra GOOGLE_SHEETS_NAME, va nho SHARE file cho {client_email}",
            )
        elif "403" in text or "permission" in text.lower():
            fail(
                f"Khong co quyen doc file ({exc})",
                f"Mo Google Sheet -> Share -> them {client_email} voi quyen Editor",
            )
        else:
            fail(
                f"Loi khi mo Sheet: {exc}",
                "Thu chay lai; neu van loi kiem tra ket noi mang",
            )
        return

    ok(f"Mo duoc file: {sheet.title}")

    try:
        worksheets = sheet.worksheets()
    except Exception as exc:
        warn(f"Khong liet ke duoc cac tab: {exc}")
        return

    names = [ws.title for ws in worksheets]
    ok(f"Co {len(names)} tab: {', '.join(names)}")

    index = config.GOOGLE_SHEETS_TAB_INDEX
    if index >= len(names):
        fail(
            f"GOOGLE_SHEETS_TAB_INDEX={index} nhung chi co {len(names)} tab",
            f"Dat lai trong khoang 0..{len(names) - 1}",
        )
        return
    ok(f"Tab duoc dung: #{index} '{names[index]}'")

    try:
        header = worksheets[index].row_values(1)
    except Exception as exc:
        warn(f"Khong doc duoc dong tieu de: {exc}")
        return

    # Column H is QRCODE — the QR feature writes it, /f must never overwrite it.
    if len(header) >= 8 and header[7].strip().upper() == "QRCODE":
        ok(f"Tieu de day du ({len(header)} cot), cot H = {header[7]}")
    else:
        tail = f" (H='{header[7]}')" if len(header) >= 8 else ""
        warn(
            f"Tieu de chi co {len(header)} cot{tail}",
            "Chay scratch/backfill_qr.py hoac them tieu de cot H = QRCODE",
        )


def main() -> int:
    print("=" * 68)
    print("  Kiem tra cau hinh .env - Equipment OCR Bot")
    print("=" * 68)

    env_file = ROOT / ".env"
    if not env_file.exists():
        print(f"\n{env_file} khong ton tai. Copy .env.example thanh .env truoc.")

    check_required()
    check_telegram()
    check_sheets()

    print("\n" + "=" * 68)
    if _failures:
        print(f"  {_failures} van de can sua. CHUA san sang khoi dong bot.")
        return 1
    print("  Cau hinh hop le. Co the khoi dong bot.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


