"""Print the machine types that appear most often in the equipment sheet.

The template tab (``Danh sách các mẫu máy``) is filled in by hand, but counting
rows to decide what belongs there is tedious and easy to get wrong. This script
reads the sheet and prints the ranking, ready to copy into the tab.

It is **read-only**: nothing is written to Google Sheets. That is deliberate —
the tab is the operator's own list, and a script that rewrites it would silently
undo hand edits.

Usage
-----
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py --limit 15
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py --by-name
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py --tsv > out.txt

Why a script and not a bot command: this is a one-off curation step, not
something an operator does from a phone. Keeping it out of the bot also keeps
the sheet read off the polling loop.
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

from bot.services import template_ranking_service  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        default=template_ranking_service.DEFAULT_LIMIT,
        help=f"How many machine types to report (default: {template_ranking_service.DEFAULT_LIMIT})",
    )
    parser.add_argument(
        "--by-name",
        action="store_true",
        help="Group on the name alone and report its most common model",
    )
    parser.add_argument(
        "--tsv",
        action="store_true",
        help="Tab-separated output, for pasting straight into a spreadsheet",
    )
    args = parser.parse_args()

    try:
        records = template_ranking_service.read_sheet_records()
    except Exception as exc:
        print(f"Could not read the equipment sheet: {exc}", file=sys.stderr)
        return 1

    ranked = template_ranking_service.rank_templates(
        records, limit=args.limit, by_name=args.by_name
    )

    if not records:
        print("The equipment sheet has no data rows.", file=sys.stderr)
        return 1

    if args.tsv:
        # Header matches the template tab's own columns, so a paste lands in
        # the right place without any reordering.
        print("TÊN MÁY\tMODEL\tXƯỞNG\tGHI CHÚ")
        for row in ranked:
            print(f"{row['name']}\t{row['model']}\t\t")
        return 0

    grouping = "theo tên máy" if args.by_name else "theo cặp (tên + model)"
    print(f"Đọc {len(records)} dòng từ sheet. Xếp hạng {grouping}.\n")
    print(template_ranking_service.format_table(ranked))
    print()
    print("Copy các dòng trên vào tab 'Danh sách các mẫu máy' (cột A, B, C).")
    print("Sau đó chạy /top10 reload trong bot để nạp lại danh sách.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
