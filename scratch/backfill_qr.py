"""Read-only backfill: export a QR PNG for every equipment row in the sheet.

This script NEVER writes to Google Sheets. It only reads, renders a PNG per row,
and saves them into ``scratch/qr_out/`` so they can be printed and stuck on the
machines. Idempotent: safe to run as often as you like.

Usage
-----
    .\.venv\Scripts\python.exe scratch\backfill_qr.py
    .\.venv\Scripts\python.exe scratch\backfill_qr.py --limit 20
    .\.venv\Scripts\python.exe scratch\backfill_qr.py --out D:\labels

Why a script and not the bot: printing labels is a bulk, offline operation; it
does not need Telegram, so it cannot be disrupted by polling conflicts.
"""

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows consoles default to cp1252, which cannot encode the emoji used in the
# progress output. Force UTF-8 so the script never dies on a print().
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from app import helpers  # noqa: E402
from bot.services import qr_service  # noqa: E402



def _safe_filename(code: str) -> str:
    """Turn an asset code into a filename Windows will accept."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (code or "").strip())
    return cleaned or "UNKNOWN"


def _row_to_kv(row, header) -> dict:
    """Map a raw sheet row onto the internal kv keys the QR builder expects."""
    mapping = {
        0: "machine_name",
        1: "Mã MMTB",
        2: "Model",
        3: "Xưởng",
        4: "Vị trí",
        5: "status",
        6: "note",
        7: "qrcode",
    }
    return {key: helpers._cell(row, idx) for idx, key in mapping.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description="Export equipment QR labels (read-only).")
    parser.add_argument("--out", default=str(ROOT / "scratch" / "qr_out"), help="Output folder")
    parser.add_argument("--limit", type=int, default=0, help="Max rows to export (0 = all)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing PNGs")
    args = parser.parse_args()

    username = qr_service.resolve_bot_username()
    if not username:
        print("⚠️  TELEGRAM_BOT_USERNAME is not set — QR codes will contain line 1 only.")

    if not helpers.GOOGLE_SHEETS_ENABLED:
        print("❌ Google Sheets is not configured. Check credentials in .env")
        return 1

    client = helpers.get_gspread_client()
    if not client:
        print("❌ Could not authorize the Google Sheets client.")
        return 1

    print(f"📖 Reading '{helpers.GOOGLE_SHEETS_NAME}' ...")
    spreadsheet = client.open(helpers.GOOGLE_SHEETS_NAME)
    worksheet = helpers.get_target_worksheet(spreadsheet)
    rows = worksheet.get_all_values()

    if len(rows) < 2:
        print("ℹ️  Sheet has no data rows. Nothing to export.")
        return 0

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    data_rows = rows[1:]
    if args.limit:
        data_rows = data_rows[: args.limit]

    written = skipped = failed = 0
    for offset, row in enumerate(data_rows, start=2):
        code = helpers._cell(row, helpers.MMTB_COL_IDX)
        if not code:
            continue

        target = out_dir / f"{_safe_filename(code)}.png"
        if target.exists() and not args.force:
            skipped += 1
            continue

        result = qr_service.format_equipment_qr(_row_to_kv(row, rows[0]), username)
        if not result:
            print(f"   ⚠️  row {offset}: could not render QR for '{code}'")
            failed += 1
            continue

        buffer, _caption = result
        target.write_bytes(buffer.getvalue())
        written += 1
        print(f"   ✅ row {offset}: {target.name}")

    print(
        f"\n📊 Done — written: {written}, skipped (already exists): {skipped}, "
        f"failed: {failed}\n📁 Output: {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
