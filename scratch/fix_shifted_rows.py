"""Repair rows that the append bug wrote starting at column H.

When ``append_rows()`` was called without ``table_range``, the Sheets API
sometimes anchored on the dense QRCODE column and wrote a row into H..O
instead of A..H. The rows look normal at a glance because the QRCODE column
looks right, but A..G are empty.

This script finds such rows and moves them back:

    H -> A   (TÊN MMTB)
    I -> B   (Mã MMTB)
    J -> C   (MODEL)
    K -> D   (XƯỞNG)
    L -> E   (VỊ TRÍ)
    M -> F   (TRẠNG THÁI)
    N -> G   (NOTE)
    O -> H   (QRCODE)

Usage (from d:\\EquipmentsOCR, with GOOGLE_SHEETS_CREDENTIALS_JSON configured):

    # 1. Look, change nothing
    python scratch/fix_shifted_rows.py

    # 2. Apply
    python scratch/fix_shifted_rows.py --apply

    # 3. Optional: clear the now-empty H..O cells (same pass as --apply)
    python scratch/fix_shifted_rows.py --apply --clear-source

Safety:
  * Dry-run by default; ``--apply`` is required to write.
  * A row is only touched when A..G are all empty AND H looks like this bot's
    QR deep link, so hand-typed notes in H are never moved.
  * ``--limit`` caps how many rows are fixed in one run.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Windows consoles default to cp1252/cp437 and would raise UnicodeEncodeError
# when printing Vietnamese headers. Reconfigure to UTF-8 before anything prints.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # not a TextIOWrapper (piped/None)
        pass

from app import helpers  # noqa: E402

# Column indices (0-based) for the shifted layout H..O.
SHIFT = 7
BOT_COLUMNS = 8


def _qr_matches_bot(value: str) -> bool:
    username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    value = (value or "").strip()
    if not value.startswith("https://t.me/"):
        return False
    return not username or value.startswith(f"https://t.me/{username}")


def find_shifted_rows(rows):
    """Yield (sheet_row_number, cells_h_to_o) for rows that look shifted."""
    out = []
    for i, row in enumerate(rows[1:], start=2):  # skip header
        lead = [helpers._cell(row, c) for c in range(SHIFT)]
        if any(lead):
            continue  # a normal row

        # With an 8-column row shifted to H, our QRCODE lands in O (H + 7).
        qr_val = helpers._cell(row, SHIFT + helpers.QR_COL_IDX)
        if not qr_val or not _qr_matches_bot(qr_val):
            continue  # empty row, or O holds something we do not own

        shifted = [helpers._cell(row, SHIFT + k) for k in range(BOT_COLUMNS)]
        out.append((i, shifted))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="actually write changes")
    ap.add_argument(
        "--clear-source",
        action="store_true",
        help="also blank H..O after moving the values to A..H",
    )
    ap.add_argument("--limit", type=int, default=50, help="max rows to fix")
    args = ap.parse_args()

    if not helpers.GOOGLE_SHEETS_ENABLED:
        print("[FAIL] Google Sheets is not configured on this machine.")
        print("       Set GOOGLE_SHEETS_CREDENTIALS_JSON and GOOGLE_SHEETS_NAME in .env")
        return 2

    client = helpers.get_gspread_client()
    if not client:
        print("[FAIL] Could not authorize the Google Sheets client.")
        return 2

    spreadsheet = client.open(helpers.GOOGLE_SHEETS_NAME)
    worksheet = helpers.get_target_worksheet(spreadsheet)
    rows = worksheet.get_all_values()

    print(f"Sheet   : {helpers.GOOGLE_SHEETS_NAME}")
    print(f"Tab     : {worksheet.title}")
    print(f"Rows    : {len(rows)} (incl. header)\n")
    print("Header  : " + " | ".join(helpers.SHEET_HEADERS_FULL) + "\n")

    found = find_shifted_rows(rows)
    if not found:
        print("[OK] No rows start at column H — nothing to repair.")
        return 0

    print(f"Found {len(found)} row(s) written from column H:\n")
    for row_num, cells in found[: args.limit]:
        print(f"  row {row_num}:")
        for header, value in zip(helpers.SHEET_HEADERS_FULL, cells):
            print(f"      {header:<12} {value!r}")
        print()

    if len(found) > args.limit:
        print(f"  ... and {len(found) - args.limit} more (raise --limit).\n")

    if not args.apply:
        print("DRY RUN — nothing written. Re-run with --apply to fix these rows.")
        return 0

    last_col = helpers._col_letter(BOT_COLUMNS - 1)          # "H"
    src_last = helpers._col_letter(SHIFT + BOT_COLUMNS - 1)  # "O"

    fixed = 0
    for row_num, cells in found[: args.limit]:
        worksheet.update(
            range_name=f"A{row_num}:{last_col}{row_num}",
            values=[cells],
        )
        if args.clear_source:
            worksheet.update(
                range_name=f"{last_col}{row_num}:{src_last}{row_num}",
                values=[[""] * BOT_COLUMNS],
            )
        fixed += 1
        print(f"[FIXED] row {row_num} -> {cells[helpers.MMTB_COL_IDX]!r}")

    print(f"\nDone. {fixed} row(s) moved into columns A..{last_col}.")
    if args.clear_source:
        print(f"The old {last_col}..{src_last} cells were cleared.")
    else:
        print(f"NOTE: the old {last_col}..{src_last} cells still hold the duplicate")
        print("      data; re-run with --clear-source if you want them blanked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
