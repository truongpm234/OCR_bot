"""Find and stop the OCR API + Telegram bot processes.

Two jobs:

* default stops **everything** this project runs — the uvicorn API server and
  every ``initbot.py`` — so you can start from a clean slate.
* ``--bots-only`` stops only ``initbot.py``, which is what you want when
  Telegram answers ``409 Conflict`` because a second bot holds the same token.

Also frees port 8000 if a stale process still holds it after the kill.

Usage
-----
    .\\.venv\\Scripts\\python.exe scratch/kill_bots.py                    # list only
    .\\.venv\\Scripts\\python.exe scratch/kill_bots.py --kill             # stop bot + API
    .\\.venv\\Scripts\\python.exe scratch/kill_bots.py --kill --bots-only # stop bot only

The script never kills its own process.
"""

import argparse
import os
import subprocess
import sys

# Windows consoles default to cp1252, which cannot encode emoji, so force UTF-8
# to stop the progress output from raising UnicodeEncodeError mid-run.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Command-line fragments that identify processes belonging to this project.
BOT_MATCHES = ("initbot.py",)
API_MATCHES = ("uvicorn", "app.main")

API_PORT = 8000


def _run_ps(command: str, timeout: int = 30) -> str:
    """Runs a PowerShell snippet and returns stdout (empty string on failure)."""
    try:
        return subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=timeout,
        ).stdout
    except Exception as exc:
        print(f"  [WARN] PowerShell failed: {exc}")
        return ""


def find_processes(include_api: bool = True) -> list:
    """Return ``[(pid, kind, cmdline), ...]`` for this project's processes."""
    if os.name != "nt":
        print("This helper targets Windows. On Linux/macOS use:")
        print("  pkill -f initbot.py; pkill -f 'uvicorn app.main'")
        return []

    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name like '%python%'\" | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Csv -NoTypeInformation"
    )
    raw = _run_ps(ps)

    found = []
    for line in raw.splitlines()[1:]:          # skip the CSV header
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 2:
            continue
        pid_str, cmdline = parts[0].strip('"'), parts[1]

        if any(m in cmdline for m in BOT_MATCHES):
            kind = "BOT"
        elif include_api and any(m in cmdline for m in API_MATCHES):
            kind = "API"
        else:
            continue

        try:
            found.append((int(pid_str), kind, cmdline))
        except ValueError:
            continue
    return found


def find_port_holder(port: int) -> list:
    """PIDs listening on ``port`` — catches stale servers not matched above."""
    ps = (
        f"Get-NetTCPConnection -LocalPort {port} -State Listen "
        "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess"
    )
    raw = _run_ps(ps, timeout=20)
    pids = []
    for token in raw.split():
        try:
            pids.append(int(token))
        except ValueError:
            continue
    return pids


def stop_pid(pid: int) -> bool:
    """Force-stops ``pid`` and reports whether it is really gone."""
    _run_ps(f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue", timeout=15)
    still = _run_ps(f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue).Id", timeout=10)
    return still.strip() == ""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Stop this project's OCR API and Telegram bot processes."
    )
    parser.add_argument("--kill", action="store_true", help="Terminate the processes")
    parser.add_argument(
        "--bots-only",
        action="store_true",
        help="Stop only initbot.py, leave the API server running",
    )
    args = parser.parse_args()

    include_api = not args.bots_only
    processes = find_processes(include_api=include_api)
    self_pid = os.getpid()

    scope = "bot + API" if include_api else "bot only"
    print(f"Scanning for {scope} processes...\n")

    if not processes:
        print("  No matching processes found.")
    else:
        print(f"Found {len(processes)} process(es):")
        for pid, kind, cmdline in processes:
            marker = "   <-- this script" if pid == self_pid else ""
            print(f"  [{kind}] PID {pid}: {cmdline[:100]}{marker}")

    # A stale server can hold 8000 without matching the command line above
    # (uvicorn --reload spawns a reloader parent with a different args string).
    matched_pids = {pid for pid, _, _ in processes}
    port_pids = (
        [p for p in find_port_holder(API_PORT) if p != self_pid and p not in matched_pids]
        if include_api
        else []
    )
    if port_pids:
        print(f"\n  Port {API_PORT} is also held by: {port_pids}")

    if not args.kill:
        print("\n  Dry run. Re-run with --kill to terminate.")
        return 0

    targets = [(pid, kind) for pid, kind, _ in processes if pid != self_pid]
    targets += [(pid, "PORT") for pid in port_pids]

    if not targets:
        print("\n  Nothing to stop.")
        return 0

    print()
    killed, failed = 0, 0
    for pid, kind in targets:
        if stop_pid(pid):
            print(f"  [OK]   Stopped {kind} PID {pid}")
            killed += 1
        else:
            print(f"  [FAIL] Could not stop {kind} PID {pid} (try Administrator)")
            failed += 1

    print()
    if failed:
        print(f"  Stopped {killed}, failed {failed}.")
        return 1
    print(f"  Stopped {killed} process(es). Ready to start fresh: run_local.bat")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

