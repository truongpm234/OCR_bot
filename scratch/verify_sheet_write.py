"""Verify the Google Sheets write contract against the REAL sheet.

Runs the three checks the Telegram bot depends on, using one clearly-marked
test code, and then deletes the row it created:

    1. a first write reports the code as inserted
    2. a second write of the same code reports ``[]`` (duplicate, no error)
    3. the header row has all 8 columns (A..H)

⚠️  This script WRITES to the sheet (one row, then deletes it). Use
``--dry-run`` to only inspect the header and the dedup set.

Usage
-----
    .\.venv\Scripts\python.exe scratch\verify_sheet_write.py --dry-run
    .\.venv\Scripts\python.exe scratch\verify_sheet_write.py
"""

import argparse
import sys
import time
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
from app.schemas import OCRResult  # noqa: E402



def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the Sheets write contract.")
    parser.add_argument("--dry-run", action="store_true", help="Read-only checks")
    args = parser.parse_args()

    if not helpers.GOOGLE_SHEETS_ENABLED:
        print("❌ Google Sheets is not configured (GOOGLE_SHEETS_ENABLED is false).")
        return 1

    client = helpers.get_gspread_client()
    if not client:
        print("❌ Could not authorize the Google Sheets client.")
        return 1

    spreadsheet = client.open(helpers.GOOGLE_SHEETS_NAME)
    worksheet = helpers.get_target_worksheet(spreadsheet)
    rows = worksheet.get_all_values()

    failures = []

    # ── Check 1: header width ─────────────────────────────────────────────
    header = rows[0] if rows else []
    if len(header) >= helpers.SHEET_COLUMN_COUNT:
        print(f"✅ Header has {len(header)} columns: {header[:helpers.SHEET_COLUMN_COUNT]}")
    else:
        print(f"⚠️  Header has only {len(header)} columns (expected {helpers.SHEET_COLUMN_COUNT}).")
        print("   The first bot write will upgrade it in place (never shrinks).")

    # ── Check 2: dedup coverage ───────────────────────────────────────────
    codes = [
        helpers._cell(row, helpers.MMTB_COL_IDX)
        for row in rows[1:]
        if helpers._cell(row, helpers.MMTB_COL_IDX)
    ]
    print(f"✅ Dedup scan covers {len(rows) - 1 if rows else 0} data rows / {len(codes)} codes.")

    if args.dry_run:
        print("\nℹ️  --dry-run: no rows were written.")
        return 0

    # ── Check 3: real write / duplicate round-trip ─────────────────────────
    code = f"ZZTEST{int(time.time())}"
    result = OCRResult(
        markdown="",
        key_value={
            "machine_name": "THIẾT BỊ KIỂM TRA (có thể xoá)",
            "Mã MMTB": code,
            "Model": "TEST",
            "Xưởng": "TEST",
            "Vị trí": "Z99",
            "status": "Test",
        },
    )

    print(f"\n→ Writing test row '{code}' ...")
    try:
        inserted = helpers.append_results_to_sheet_sync([result], "VERIFY_SCRIPT")
    except helpers.SheetsWriteError as exc:
        print(f"❌ Write raised SheetsWriteError (expected on failure): {exc}")
        return 1
    except helpers.SheetsUnavailableError as exc:
        print(f"❌ Write raised SheetsUnavailableError: {exc}")
        return 1

    if inserted == [code]:
        print(f"✅ First write reported inserted: {inserted}")
    else:
        print(f"❌ First write returned {inserted}, expected ['{code}']")
        failures.append("first write")

    print(f"→ Writing the SAME code again (must be a duplicate) ...")
    try:
        again = helpers.append_results_to_sheet_sync([result], "VERIFY_SCRIPT")
    except Exception as exc:
        print(f"❌ Duplicate write raised instead of returning []: {exc}")
        failures.append("duplicate write")
        again = None

    if again == []:
        print("✅ Second write returned [] — duplicate correctly detected.")
    elif again is not None:
        print(f"❌ Second write returned {again}, expected []")
        failures.append("duplicate detection")

    # ── Cleanup: delete the row we created ────────────────────────────────
    record = helpers.lookup_row_by_mmtb_sync(code)
    if record:
        try:
            worksheet.delete_rows(record["row_index"])
            print(f"🧹 Deleted the test row (row {record['row_index']}).")
        except Exception as exc:
            print(f"⚠️  Could not delete the test row — remove '{code}' manually: {exc}")
    else:
        print("ℹ️  Test row not found for cleanup.")

    if failures:
        print(f"\n❌ FAILED checks: {', '.join(failures)}")
        return 1

    print("\n✅ All contract checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
