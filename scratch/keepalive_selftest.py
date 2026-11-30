"""Self-test for the bot keep-alive ASGI app (initbot.py).

Starts _build_keepalive_app on an ephemeral port and asserts the HTTP contract an
uptime pinger relies on: 200 + healthy JSON once polling runs, 503 before, 404
for unknown paths. Run with:

    .venv\\Scripts\\python.exe scratch\\keepalive_selftest.py

No Telegram token or network access is needed.
"""
import asyncio
import os
import sys

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

import initbot  # noqa: E402
from initbot import _build_keepalive_app  # noqa: E402


class _FakeApplication:
    def __init__(self, running: bool):
        self.running = running
        self.bot_data = {}


async def _serve(app, port):
    config = uvicorn.Config(
        _build_keepalive_app(app),
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            return server, task
        await asyncio.sleep(0.05)
    raise RuntimeError("keep-alive server did not start")


async def main() -> int:
    failures = []

    # --- 1. Bot still booting -> 503 "starting" ---------------------------
    app = _FakeApplication(running=False)
    server, task = await _serve(app, 8799)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get("http://127.0.0.1:8799/health")
            assert r.status_code == 503, f"expected 503, got {r.status_code}"
            assert r.json()["status"] == "starting", r.json()

            # --- 2. Bot polling -> 200 "healthy" --------------------------
            app.running = True
            r = await client.get("http://127.0.0.1:8799/health")
            assert r.status_code == 200, f"expected 200, got {r.status_code}"
            body = r.json()
            assert body["telegram_polling"] is True, body

            # --- 3. Root path works too -----------------------------------
            r = await client.get("http://127.0.0.1:8799/")
            assert r.status_code == 200, f"expected 200, got {r.status_code}"

            # --- 4. Unknown path -> 404 -----------------------------------
            r = await client.get("http://127.0.0.1:8799/nope")
            assert r.status_code == 404, f"expected 404, got {r.status_code}"

        print("PASS keep-alive: 503 while starting, 200 when polling, /, 404")
    except AssertionError as exc:
        failures.append(f"keep-alive: {exc}")
        print(f"FAIL keep-alive: {exc}")
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=5)

    # --- 5. Settings store: atomic write + read round-trip ----------------
    import json
    import tempfile

    tmpdir = tempfile.mkdtemp(prefix="settings_selftest_")
    original = initbot._SETTINGS_PATH
    try:
        initbot._SETTINGS_PATH = os.path.join(tmpdir, "nested", "workshops.json")
        initbot._SettingsBootstrapped.done = True  # skip seed copy
        initbot._save_settings({"42": "Xưởng LA1"})
        loaded = initbot._load_settings()
        assert loaded == {"42": "Xưởng LA1"}, loaded
        assert not os.path.exists(initbot._SETTINGS_PATH + ".tmp"), "temp file left behind"
        with open(initbot._SETTINGS_PATH, encoding="utf-8") as fh:
            assert json.load(fh) == {"42": "Xưởng LA1"}
        print("PASS settings: atomic save creates missing dir + round-trips")
    except AssertionError as exc:
        failures.append(f"settings: {exc}")
        print(f"FAIL settings: {exc}")
    finally:
        initbot._SETTINGS_PATH = original

    # --- 6. Volume seeding from the repo snapshot -------------------------
    tmpdir2 = tempfile.mkdtemp(prefix="settings_seed_")
    original = initbot._SETTINGS_PATH
    original_volume = initbot._SETTINGS_VOLUME_MANAGED
    try:
        initbot._SETTINGS_PATH = os.path.join(tmpdir2, "workshops.json")
        initbot._SETTINGS_VOLUME_MANAGED = True   # simulate BOT_DATA_DIR on a disk
        initbot._SettingsBootstrapped.done = False
        initbot._bootstrap_settings_file()
        assert os.path.exists(initbot._SETTINGS_PATH), "seed file not created"
        seeded = initbot._load_settings()
        assert seeded.get("8044721002") == "Xưởng LA1", seeded
        print("PASS settings: volume seed bootstrap from repo snapshot")
    except AssertionError as exc:
        failures.append(f"seed: {exc}")
        print(f"FAIL seed: {exc}")
    finally:
        initbot._SETTINGS_PATH = original
        initbot._SETTINGS_VOLUME_MANAGED = original_volume
        initbot._SettingsBootstrapped.done = False

    if failures:
        print(f"\n{len(failures)} failure(s)")
        return 1
    print("\nAll keep-alive / settings self-tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
