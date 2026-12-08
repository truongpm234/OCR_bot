"""Deployment helpers: reachability probe + keep-alive ASGI endpoint."""

import asyncio
import logging
import os

import httpx

from bot.config import (
    KEEPALIVE_HOST,
    KEEPALIVE_PORT,
    TELEGRAM_API_ROOT,
    _SETTINGS_PATH,
)


def check_telegram_reachable(timeout: float = 10.0) -> bool:
    """Best-effort one-shot TCP/HTTP probe used only to produce a clear log line.

    A True result does not guarantee ``getUpdates`` will work, but a False result
    almost always means TCP to Telegram is blocked (ISP/firewall) — which
    otherwise surfaces as a wall of ``httpx.ConnectTimeout`` tracebacks.
    """
    try:
        httpx.get(TELEGRAM_API_ROOT, timeout=timeout)
        return True
    except Exception as exc:
        logging.error(
            "[BOT] Cannot reach %s (%s). Outbound TCP 443 to Telegram is blocked "
            "— enable a VPN / set TELEGRAM_PROXY, or deploy on a host with free "
            "outbound access (e.g. Render).",
            TELEGRAM_API_ROOT,
            type(exc).__name__,
        )
        return False


async def _keepalive_handler(application):
    """Health payload for uptime pingers (Cloudflare Worker cron, etc.).

    Returns ``(body, status_code)``. Reports 200 only once Telegram polling is
    actually running, so a pinger does not mark the instance healthy while it is
    still booting.
    """
    bot_ready = bool(application is not None and getattr(application, "running", False))
    body = {
        "service": "equipment-ocr-bot",
        "status": "healthy" if bot_ready else "starting",
        "telegram_polling": bot_ready,
        "settings_file": os.path.abspath(_SETTINGS_PATH),
    }
    return body, (200 if bot_ready else 503)


def _build_keepalive_app(application):
    """Tiny ASGI app (no web framework addition beyond uvicorn/starlette deps).

    Implements exactly what an uptime pinger needs: ``GET /`` and ``GET /health``.
    """
    import json

    async def asgi_app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope.get("path", "/")
        if path in ("/", "/health"):
            body, status = await _keepalive_handler(application)
        else:
            body, status = {"error": "not found"}, 404

        payload = json.dumps(body).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": payload})

    return asgi_app


async def _start_keepalive_server(application) -> None:
    """Serve the keep-alive endpoint on ``$PORT`` in a background task."""
    try:
        import uvicorn
    except ImportError as exc:  # never block the bot on a missing dep
        logging.warning(f"[KEEPALIVE] uvicorn unavailable, keep-alive disabled: {exc}")
        return

    config = uvicorn.Config(
        _build_keepalive_app(application),
        host=KEEPALIVE_HOST,
        port=KEEPALIVE_PORT,
        log_level="warning",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # PTB owns the signal handlers

    task = asyncio.create_task(server.serve(), name="keepalive-server")
    application.bot_data["_keepalive_server"] = server
    application.bot_data["_keepalive_task"] = task

    # Give the listener a moment; report the outcome instead of failing silently.
    for _ in range(50):
        if getattr(server, "started", False):
            logging.info(
                f"[KEEPALIVE] Listening on http://{KEEPALIVE_HOST}:{KEEPALIVE_PORT}/health"
            )
            return
        if task.done():
            exc = task.exception()
            logging.warning(f"[KEEPALIVE] Server stopped early: {exc}")
            return
        await asyncio.sleep(0.1)
    logging.warning("[KEEPALIVE] Server did not report 'started' within 5s.")


async def _stop_keepalive_server(application) -> None:
    server = application.bot_data.pop("_keepalive_server", None)
    task = application.bot_data.pop("_keepalive_task", None)
    if server is not None:
        server.should_exit = True
    if task is not None:
        try:
            await asyncio.wait_for(task, timeout=5)
        except Exception:
            task.cancel()
