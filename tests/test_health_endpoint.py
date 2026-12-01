"""Regression tests for the ``/health`` endpoint.

Production symptom: Render's ``equipment-ocr-api`` health check reported
``"status": "degraded"`` on a deployment that only runs Gemini. The handler
probed **both** engines unconditionally, and PaddleOCR has no credentials on
that host (``render.yaml``: "Only Gemini — PaddleOCR is not used"), so
``check_paddle_connectivity()`` returned ``False`` on every single request.

A health check that is permanently degraded is worse than no health check: it
trains everyone to ignore the one signal that should page someone. An engine
with no credentials is *inactive*, not failing, so it must not be probed.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import routes  # noqa: E402


@pytest.fixture
def engines(monkeypatch):
    """Stub the two connectivity probes and report how often each was called."""
    state = {"paddle": 0, "gemini": 0, "paddle_ok": True, "gemini_ok": True}

    async def fake_paddle():
        state["paddle"] += 1
        return state["paddle_ok"]

    async def fake_gemini():
        state["gemini"] += 1
        return state["gemini_ok"]

    monkeypatch.setattr(routes, "check_paddle_connectivity", fake_paddle)
    monkeypatch.setattr(routes, "check_gemini_connectivity", fake_gemini)
    return state


def _set_paddle_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(routes, "PADDLE_ENABLED", enabled)


# ─────────────────────────────────────────────────────────────────────────────
# Gemini-only deployment (the production setup)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_gemini_only_and_working_reports_healthy(engines, monkeypatch):
    """The exact production case: Paddle absent, Gemini reachable."""
    _set_paddle_enabled(monkeypatch, False)
    engines["paddle_ok"] = False   # would be the value if it were probed
    engines["gemini_ok"] = True

    resp = await routes.health_check()

    assert resp.status == "healthy"
    assert resp.service == "ocr-api"


@pytest.mark.asyncio
async def test_disabled_paddle_is_never_probed(engines, monkeypatch):
    """Not configuring an engine must not cost a network round-trip."""
    _set_paddle_enabled(monkeypatch, False)

    await routes.health_check()

    assert engines["paddle"] == 0, "Paddle must not be probed when disabled"
    assert engines["gemini"] == 1


@pytest.mark.asyncio
async def test_gemini_only_and_broken_reports_degraded(engines, monkeypatch):
    """A real outage must still surface."""
    _set_paddle_enabled(monkeypatch, False)
    engines["gemini_ok"] = False

    resp = await routes.health_check()

    assert resp.status == "degraded"


# ─────────────────────────────────────────────────────────────────────────────
# Both engines configured
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_both_enabled_and_working_reports_healthy(engines, monkeypatch):
    _set_paddle_enabled(monkeypatch, True)
    engines["paddle_ok"] = True
    engines["gemini_ok"] = True

    resp = await routes.health_check()

    assert resp.status == "healthy"
    assert engines["paddle"] == 1 and engines["gemini"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "paddle_ok,gemini_ok",
    [(False, True), (True, False), (False, False)],
)
async def test_an_enabled_engine_failing_degrades(engines, monkeypatch, paddle_ok, gemini_ok):
    """When an engine *is* configured, its failure is a real signal."""
    _set_paddle_enabled(monkeypatch, True)
    engines["paddle_ok"] = paddle_ok
    engines["gemini_ok"] = gemini_ok

    resp = await routes.health_check()

    assert resp.status == "degraded"


# ─────────────────────────────────────────────────────────────────────────────
# Shape contract (render.yaml declares healthCheckPath: /health)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_health_response_keeps_its_shape(engines, monkeypatch):
    """/health is Render's healthCheckPath, so the JSON shape is a contract."""
    _set_paddle_enabled(monkeypatch, False)

    resp = await routes.health_check()

    assert set(resp.model_dump()) == {"status", "service", "version"}
    assert resp.version == "1.0.0"
