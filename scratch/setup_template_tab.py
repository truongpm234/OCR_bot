"""Create / repair the machine-template tab the bot reads for name suggestions.

The bot offers the templates in ``Danh sách các mẫu máy`` when the operator adds
a machine with ``/n``. This script writes the header row and a few starter rows
so the tab is usable immediately, and it is safe to run more than once: an
existing header is left alone and existing data rows are never overwritten.

Usage
-----
    .\\.venv\\Scripts\\python.exe scratch\\setup_template_tab.py
    .\\.venv\\Scripts\\python.exe scratch\\setup_template_tab.py --dry-run
    .\\.venv\\Scripts\\python.exe scratch\\setup_template_tab.py --tab "Mẫu máy"

Why a script and not the bot: creating a tab and writing a header is a one-off
setup step. Doing it from the bot would mean shipping a write path that runs
once in the project's lifetime, with all the permission and rollback questions
that come with it.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows consoles default to cp1252, which cannot encode Vietnamese names.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from app import helpers  # noqa: E402
from app.config import (  # noqa: E402
    GOOGLE_SHEETS_ENABLED,
    GOOGLE_SHEETS_NAME,
    GOOGLE_SHEETS_TOP_TAB_NAME,
)

#: Header row. Column D onwards is free for the operator's own notes; the bot
#: only reads A..C, so anything written there is ignored.
HEADER = ["TÊN MÁY", "MODEL", "XƯỞNG", "GHI CHÚ"]

#: Starter rows, taken from the machine types already in the equipment sheet.
#: They are only written when the tab has no data rows yet, so re-running the
#: script never duplicates or overwrites the operator's own list.
STARTER_ROWS = [
    ["Máy hàn HKMG500", "HKMG500", "AH2", ""],
    ["MÁY HÀN CO2 TÂN THÀNH - TTC-500T", "TTC-500T", "AH2", ""],
    ["Máy hàn Mig, Pro 500 Ampe", "HKMG500PRO", "AH2", ""],
    ["Máy hàn Mig, Inverter 500 Ampe", "HKMG500", "AH2", ""],
    ["Máy hàn Mig, Pro 500 Ampe 380V - HKMG500PRO, Hồng", "HKMG500PRO", "AH2", ""],
    ["Máy hàn Aotai", "ASAW1250ACDC", "AH2", ""],
    ["MÁY HÀN AOTAI ASAW 1250ACDC", "ASAW-1250 ACDC", "AH2", ""],
    ["Máy hàn tự động Weldcom ZD7-1000 IGBT", "ZD7-1000 IGBT", "AH2", ""],
    ["Máy hàn Meomeet Ehave CM500", "CM500", "AH2", ""],
    ["MÁY HÀN EHAVE, CM500", "CM500", "AH2", ""],
]


def _open_worksheet(tab_name: str, dry_run: bool):
    """Return ``(spreadsheet, worksheet)``, creating the tab when missing."""
    if not GOOGLE_SHEETS_ENABLED:
        raise SystemExit(
            "Google Sheets is disabled — set GOOGLE_SHEETS_CREDENTIALS_PATH "
            "or GOOGLE_SHEETS_CREDENTIALS_JSON in .env first.\n"
            "Hint: GOOGLE_SHEETS_CREDENTIALS_PATH must be a *file path*. If you "
            "pasted the JSON itself, put it in GOOGLE_SHEETS_CREDENTIALS_JSON "
            "instead, or leave the path unset so credentials.json is used."
        )

    client = helpers.get_gspread_client()
    if not client:
        raise SystemExit("Could not authorize the Google Sheets client.")

    spreadsheet = client.open(GOOGLE_SHEETS_NAME)

    try:
        worksheet = spreadsheet.worksheet(tab_name)
        print(f"[OK] Tab '{tab_name}' already exists.")
        return spreadsheet, worksheet
    except Exception:
        if dry_run:
            print(f"[DRY] Tab '{tab_name}' does not exist — would create it.")
            return spreadsheet, None

    worksheet = spreadsheet.add_worksheet(
        title=tab_name, rows=100, cols=len(HEADER)
    )
    print(f"[NEW] Created tab '{tab_name}'.")
    return spreadsheet, worksheet


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tab",
        default=GOOGLE_SHEETS_TOP_TAB_NAME,
        help="Template tab name (default: the configured GOOGLE_SHEETS_TOP_TAB_NAME)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would change without writing anything",
    )
    parser.add_argument(
        "--no-starter-rows",
        action="store_true",
        help="Write only the header, leaving the list empty",
    )
    args = parser.parse_args()

    if not args.tab:
        raise SystemExit(
            "No tab name: pass --tab or set GOOGLE_SHEETS_TOP_TAB_NAME in .env"
        )

    print(f"Spreadsheet : {GOOGLE_SHEETS_NAME}")
    print(f"Template tab: {args.tab}")
    print(f"Dry run     : {args.dry_run}")
    print()

    _spreadsheet, worksheet = _open_worksheet(args.tab, args.dry_run)
    if worksheet is None:
        return 0

    existing = worksheet.get_all_values()
    header_ok = bool(existing) and [
        (c or "").strip() for c in existing[0][: len(HEADER)]
    ] == HEADER

    if header_ok:
        print("[OK] Header row already correct — left untouched.")
    elif args.dry_run:
        print(f"[DRY] Would write header: {HEADER}")
    else:
        worksheet.update(values=[HEADER], range_name="A1")
        print(f"[SET] Header written: {HEADER}")

    data_rows = [row for row in existing[1:] if any((c or "").strip() for c in row)]
    if data_rows:
        print(f"[OK] {len(data_rows)} data row(s) already present — left untouched.")
        return 0

    if args.no_starter_rows:
        print("[OK] No starter rows requested — the list stays empty.")
        return 0

    if args.dry_run:
        print(f"[DRY] Would write {len(STARTER_ROWS)} starter row(s).")
        return 0

    worksheet.update(values=STARTER_ROWS, range_name="A2")
    print(f"[SET] {len(STARTER_ROWS)} starter row(s) written from A2.")
    print()
    print("Done. Run /top10 reload in the bot to pick up the new list.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
