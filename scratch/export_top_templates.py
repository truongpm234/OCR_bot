"""Print the machine types that appear most often in the equipment sheet.

The template tab (``Danh sách các mẫu máy``) is filled in by hand, but counting
rows to decide what belongs there is tedious and easy to get wrong. This script
reads the sheet and prints the ranking, ready to copy into the tab.

It is **read-only** with respect to Google Sheets: nothing is written there.
That is deliberate — the tab is the operator's own list, and a script that
rewrote it would silently undo hand edits. It *does* write a local ``.xlsx``
file, because a console window is a poor place to copy a table from.

Usage
-----
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py --limit 15
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py --by-name
    .\\.venv\\Scripts\\python.exe scratch\\export_top_templates.py --no-pause

By default the script writes ``scratch/top_templates.xlsx`` and then **waits for
Enter** before closing, so the table can be read and copied from the console.
``--no-pause`` skips the wait (for scheduled runs); ``--out`` chooses another
file; ``--no-excel`` prints only.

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

#: Where the spreadsheet is written when ``--out`` is not given.
DEFAULT_OUT = ROOT / "scratch" / "top_templates.xlsx"

#: Header of the generated sheet. Matches the template tab's own columns so a
#: copy-paste lands in the right place without any reordering.
EXCEL_HEADER = ["TÊN MÁY", "MODEL", "XƯỞNG", "GHI CHÚ"]


def write_excel(ranked, out_path: Path) -> Path:
    """Write the ranking to ``out_path`` as a spreadsheet.

    Uses ``openpyxl`` and falls back to CSV when it is unavailable, so the
    operator always gets a file they can open. Returns the path actually
    written.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except Exception:
        # No openpyxl: a CSV opens in Excel just as well.
        csv_path = out_path.with_suffix(".csv")
        lines = ["\t".join(EXCEL_HEADER)]
        for row in ranked:
            lines.append(f"{row['name']}\t{row['model']}\t\t")
        csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        return csv_path

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Mẫu máy"

    sheet.append(EXCEL_HEADER)
    for cell in sheet[1]:
        cell.font = Font(bold=True)

    for row in ranked:
        sheet.append([row["name"], row["model"], "", ""])

    # Wide enough to read without dragging columns; the name column is the one
    # that gets truncated in a default-width sheet.
    sheet.column_dimensions["A"].width = 55
    sheet.column_dimensions["B"].width = 22
    sheet.column_dimensions["C"].width = 12
    sheet.column_dimensions["D"].width = 20

    workbook.save(out_path)
    return out_path


def _pause() -> None:
    """Wait for Enter so the console window does not vanish.

    A double-clicked script closes the moment it finishes, which makes the
    output impossible to read or copy. ``input`` raises when stdin is not a
    terminal (a scheduled run, a pipe), so that case is ignored.
    """
    try:
        input("\nNhấn Enter để đóng cửa sổ...")
    except (EOFError, KeyboardInterrupt, OSError):
        pass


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
        help="Tab-separated output on the console, for pasting into a spreadsheet",
    )
    parser.add_argument(
        "--out",
        default=str(DEFAULT_OUT),
        help=f"Where to write the spreadsheet (default: {DEFAULT_OUT})",
    )
    parser.add_argument(
        "--no-excel",
        action="store_true",
        help="Do not write a spreadsheet; print only",
    )
    parser.add_argument(
        "--no-pause",
        action="store_true",
        help="Do not wait for Enter before closing",
    )
    args = parser.parse_args()

    try:
        records = template_ranking_service.read_sheet_records()
    except Exception as exc:
        print(f"Could not read the equipment sheet: {exc}", file=sys.stderr)
        if not args.no_pause:
            _pause()
        return 1

    if not records:
        print("The equipment sheet has no data rows.", file=sys.stderr)
        if not args.no_pause:
            _pause()
        return 1

    ranked = template_ranking_service.rank_templates(
        records, limit=args.limit, by_name=args.by_name
    )

    if args.tsv:
        # Header matches the template tab's own columns, so a paste lands in
        # the right place without any reordering.
        print("\t".join(EXCEL_HEADER))
        for row in ranked:
            print(f"{row['name']}\t{row['model']}\t\t")
    else:
        grouping = "theo tên máy" if args.by_name else "theo cặp (tên + model)"
        print(f"Đọc {len(records)} dòng từ sheet. Xếp hạng {grouping}.\n")
        print(template_ranking_service.format_table(ranked))
        print()

    if not args.no_excel:
        try:
            written = write_excel(ranked, Path(args.out))
            print(f"📄 Đã ghi file: {written}")
            print("   Mở file này, copy các dòng rồi dán vào tab 'Danh sách các mẫu máy'.")
        except Exception as exc:
            print(f"⚠️ Không ghi được file Excel: {exc}", file=sys.stderr)

    print("Sau đó chạy /top10 reload trong bot để nạp lại danh sách.")

    if not args.no_pause:
        _pause()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
