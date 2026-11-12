"""Tests for automatic Gemini API-key rotation.

When a key runs out of quota (429) or is rejected (403), the server must reach
for the next configured key instead of failing the request. Other errors —
a wrong model name (404), a corrupt image, a network fault — are *not*
key-specific, so rotating would burn the remaining keys for nothing.
"""

from unittest.mock import MagicMock, patch

import pytest
from google.genai.errors import APIError

from app.helpers import (
    active_gemini_slots,
    call_gemini_ocr_rotating,
    is_key_exhausted,
)


def _api_error(code: int, status: str = "ERROR", message: str = "boom") -> APIError:
    return APIError(code, {"error": {"message": message, "status": status}})


def _client_ok() -> MagicMock:
    cl = MagicMock()
    cl.models.generate_content.return_value = MagicMock(ok=True)
    return cl


def _client_raises(exc: Exception) -> MagicMock:
    cl = MagicMock()
    cl.models.generate_content.side_effect = exc
    return cl


@pytest.fixture
def slots():
    """Patch clients 1..5 and their model names.

    ``apply({1: client, 3: client})`` sets those slots; omitted slots stay None
    (i.e. that key is not configured).
    """
    model_names = {i: f"gemini-test-{i}" for i in range(1, 6)}
    patchers = [
        patch("app.helpers.GEMINI_MODEL", model_names[1]),
        patch("app.helpers.GEMINI_MODEL_2", model_names[2]),
        patch("app.helpers.GEMINI_MODEL_3", model_names[3]),
        patch("app.helpers.GEMINI_MODEL_4", model_names[4]),
        patch("app.helpers.GEMINI_MODEL_5", model_names[5]),
    ]

    def _apply(clients: dict):
        for i in range(1, 6):
            name = "client" if i == 1 else f"client{i}"
            p = patch(f"app.helpers.{name}", clients.get(i))
            p.start()
            patchers.append(p)

    # Model names are patched up-front; client patchers are added by _apply().
    # Keep the patcher objects (patch().start() returns the patched *value*,
    # not the patcher) so teardown can stop everything.
    for p in patchers:
        p.start()
    try:
        yield _apply, model_names
    finally:
        for p in patchers:
            p.stop()



# ─────────────────────────────────────────────────────────────────────────────
# is_key_exhausted
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "exc,expected",
    [
        (_api_error(429, "RESOURCE_EXHAUSTED"), True),
        (_api_error(429), True),
        (_api_error(403, "PERMISSION_DENIED"), True),
        (_api_error(404, "NOT_FOUND"), False),   # wrong model -> rotating is useless
        (_api_error(400, "INVALID_ARGUMENT"), False),
        (_api_error(500, "INTERNAL"), False),
        (ValueError("not an API error"), False),
        (RuntimeError("boom"), False),
    ],
)
def test_is_key_exhausted(exc, expected):
    assert is_key_exhausted(exc) is expected


# ─────────────────────────────────────────────────────────────────────────────
# active_gemini_slots
# ─────────────────────────────────────────────────────────────────────────────


def test_active_slots_lists_only_configured_keys(slots):
    apply, _ = slots
    apply({1: _client_ok(), 3: _client_ok(), 5: _client_ok()})
    assert active_gemini_slots() == [1, 3, 5]


def test_active_slots_empty_when_no_keys(slots):
    apply, _ = slots
    apply({})
    assert active_gemini_slots() == []


# ─────────────────────────────────────────────────────────────────────────────
# call_gemini_ocr_rotating
# ─────────────────────────────────────────────────────────────────────────────


def test_uses_preferred_key_when_it_works(slots):
    """No rotation needed: the requested key answers, others stay untouched."""
    apply, models = slots
    ok1, ok2 = _client_ok(), _client_ok()
    apply({1: ok1, 2: ok2})

    _, used = call_gemini_ocr_rotating(MagicMock(), preferred_index=1)

    assert used == 1
    ok1.models.generate_content.assert_called_once()
    ok2.models.generate_content.assert_not_called()
    assert ok1.models.generate_content.call_args.kwargs["model"] == models[1]


def test_rotates_to_next_key_on_429(slots):
    """The headline behaviour: key 1 out of quota, key 2 serves the request."""
    apply, models = slots
    exhausted, healthy = _client_raises(_api_error(429, "RESOURCE_EXHAUSTED")), _client_ok()
    apply({1: exhausted, 2: healthy})

    _, used = call_gemini_ocr_rotating(MagicMock(), preferred_index=1)

    assert used == 2
    exhausted.models.generate_content.assert_called_once()
    assert healthy.models.generate_content.call_args.kwargs["model"] == models[2]


def test_rotates_on_403(slots):
    """A disabled or leaked key also triggers failover."""
    apply, _ = slots
    apply({1: _client_raises(_api_error(403, "PERMISSION_DENIED")), 2: _client_ok()})

    _, used = call_gemini_ocr_rotating(MagicMock(), preferred_index=1)
    assert used == 2


def test_skips_unconfigured_keys(slots):
    """Key 2 is blank, so failover goes 1 -> 3."""
    apply, _ = slots
    apply({1: _client_raises(_api_error(429)), 3: _client_ok()})

    _, used = call_gemini_ocr_rotating(MagicMock(), preferred_index=1)
    assert used == 3


def test_preferred_key_tried_first_then_ascending(slots):
    """Picking key 3 must try 3 first, then fall back to 1."""
    apply, _ = slots
    c1, c3 = _client_ok(), _client_raises(_api_error(429))
    apply({1: c1, 3: c3})

    _, used = call_gemini_ocr_rotating(MagicMock(), preferred_index=3)

    assert used == 1
    c3.models.generate_content.assert_called_once()   # preferred tried first
    c1.models.generate_content.assert_called_once()


def test_does_not_rotate_on_non_key_error(slots):
    """A 404 model error must surface immediately, not consume other keys."""
    apply, _ = slots
    bad, spare = _client_raises(_api_error(404, "NOT_FOUND")), _client_ok()
    apply({1: bad, 2: spare})

    with pytest.raises(APIError):
        call_gemini_ocr_rotating(MagicMock(), preferred_index=1)

    spare.models.generate_content.assert_not_called()


def test_raises_last_error_when_every_key_exhausted(slots):
    apply, _ = slots
    apply({1: _client_raises(_api_error(429)), 2: _client_raises(_api_error(403))})

    with pytest.raises(APIError):
        call_gemini_ocr_rotating(MagicMock(), preferred_index=1)


def test_raises_when_no_keys_configured(slots):
    apply, _ = slots
    apply({})
    with pytest.raises(RuntimeError, match="No Gemini API keys"):
        call_gemini_ocr_rotating(MagicMock(), preferred_index=1)


def test_unknown_preferred_index_still_uses_available_keys(slots):
    """model_index out of range (e.g. 9) must not crash the rotation."""
    apply, _ = slots
    apply({1: _client_ok()})

    _, used = call_gemini_ocr_rotating(MagicMock(), preferred_index=9)
    assert used == 1


def test_returns_response_from_fallback_key(slots):
    """The caller must receive the working key's response, not an empty stub."""
    apply, _ = slots
    good_response = MagicMock(name="response-from-key-2")
    healthy = MagicMock()
    healthy.models.generate_content.return_value = good_response
    apply({1: _client_raises(_api_error(429)), 2: healthy})

    response, used = call_gemini_ocr_rotating(MagicMock(), preferred_index=1)

    assert used == 2
    assert response is good_response


def test_rotation_is_stateless_across_calls(slots):
    """A transient 429 must not permanently blacklist a key.

    The next request retries key 1, so a quota that resets (or a blip) recovers
    without restarting the server.
    """
    apply, _ = slots
    c1 = MagicMock()
    c1.models.generate_content.side_effect = [
        _api_error(429),      # first call: exhausted
        MagicMock(ok=True),   # second call: recovered
    ]
    apply({1: c1, 2: _client_ok()})

    _, first = call_gemini_ocr_rotating(MagicMock(), preferred_index=1)
    _, second = call_gemini_ocr_rotating(MagicMock(), preferred_index=1)

    assert first == 2
    assert second == 1

