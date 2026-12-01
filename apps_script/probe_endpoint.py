"""Diagnose the Apps Script deployment end-to-end, step by step.

Run with LABEL_APPSCRIPT_URL / LABEL_APPSCRIPT_SECRET set (or in .env).
Prints one clear verdict per check so the next action is obvious.
"""
import base64
import json
import os
import sys
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"d:\EquipmentsOCR")
from dotenv import load_dotenv

load_dotenv(Path(r"d:\EquipmentsOCR\.env"))

URL = os.getenv("LABEL_APPSCRIPT_URL", "").strip()
SECRET = os.getenv("LABEL_APPSCRIPT_SECRET", "").strip()

if not URL:
    print("LABEL_APPSCRIPT_URL is not set - aborting.")
    sys.exit(2)

print("URL:", URL[:80] + "..." if len(URL) > 80 else URL)
print()


def verdict(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    if detail:
        for line in detail.splitlines():
            print(f"         {line}")


# ── Check 1: is the deployment public AND authorised? ────────────────────────
print("1. GET /exec without any session (what the bot sees)")
r = requests.get(URL, allow_redirects=True, timeout=30)
is_json = False
body = None
try:
    body = r.json()
    is_json = True
except Exception:
    pass

if r.status_code == 200 and is_json and body.get("ok"):
    verdict("endpoint reachable and authorised", True)
    print(f"         spreadsheet : {body.get('spreadsheet')!r}")
    print(f"         tab         : {body.get('tab')!r}")
    print(f"         column      : {body.get('column')}")
elif r.status_code == 403:
    verdict("endpoint reachable and authorised", False,
            "HTTP 403. Two causes, in this order:\n"
            "  a) script not authorised -> open the editor, run doGet once,\n"
            "     click 'Uy quyen truy cap' -> Advanced -> Go to ... -> Allow\n"
            "  b) deployment not public -> Deploy > Manage deployments > edit\n"
            "     > 'Who has access' = 'Anyone' > Deploy (URL changes)")
elif is_json:
    verdict("endpoint reachable and authorised", False, f"script answered: {body}")
else:
    verdict("endpoint reachable and authorised", False,
            f"HTTP {r.status_code}, content-type {r.headers.get('content-type')}")

if not is_json:
    print()
    print("Stopping here: the script never ran, so POST cannot work either.")
    print("Open the Apps Script editor, run doGet once, authorise, then redeploy.")
    sys.exit(1)

# ── Check 2: does the secret match? ─────────────────────────────────────────
print()
print("2. POST with the configured secret (row 0 is rejected, nothing written)")

if not SECRET:
    verdict("secret configured", False, "LABEL_APPSCRIPT_SECRET is not set")
    sys.exit(1)

r = requests.post(URL, json={"secret": SECRET, "row": 0, "code": "probe"},
                  timeout=30, allow_redirects=True)
try:
    body = r.json()
except Exception:
    verdict("secret match", False, f"non-JSON reply: {r.text[:160]}")
    sys.exit(1)

error = str(body.get("error", ""))
if error == "bad secret":
    verdict("secret match", False,
            "LABEL_APPSCRIPT_SECRET != SHARED_SECRET inside the script.\n"
            "Expected: Fq0UnYZ4SVlWbWyMPHnaOb6w5LYiCQ2-CLJo5MBykZU")
elif error == "bad row":
    verdict("secret match", True, "rejected row 0 as expected - secret is correct")
else:
    verdict("secret match", True, f"script replied: {body}")

# ── Check 3: real write with a tiny PNG ─────────────────────────────────────
print()
print("3. POST a 1x1 PNG to row 2 (check cell H2 in the sheet afterwards)")

png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVQI12P4//8/AAX+Av4N"
    "X2s/AAAAAElFTkSuQmCC"
)
r = requests.post(
    URL,
    json={"secret": SECRET, "row": 2, "code": "PROBE",
          "png_base64": base64.b64encode(png).decode("ascii")},
    timeout=60,
    allow_redirects=True,
)
try:
    body = r.json()
except Exception:
    verdict("write image", False, f"non-JSON reply: {r.text[:160]}")
    sys.exit(1)

if body.get("ok"):
    verdict("write image", True, json.dumps(body))
    print()
    print("ALL CHECKS PASS - open the sheet and look at cell H2.")
else:
    verdict("write image", False, json.dumps(body, ensure_ascii=False))
    print()
    print("Common causes:")
    print("  'cannot open spreadsheet' -> SPREADSHEET_ID is wrong or empty")
    print("  'tab not found'           -> TAB_NAME must match exactly, incl. spaces")
    print("  TypeError                 -> old script still deployed; paste the new .gs")
    sys.exit(1)
