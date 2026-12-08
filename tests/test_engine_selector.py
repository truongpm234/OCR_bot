"""The batch flow must pick an engine itself and know when one is out of quota.

Asking the operator to choose an engine is fine for one photo. For a ten-photo
album it is not: the answer arrives after the album, and a wrong pick wastes the
whole batch. So the batch flow walks a preference list on its own and only asks
when every engine is exhausted.

The "out of quota" signal is HTTP 503 from the OCR API — that is what
``app/routes.py`` returns once every Gemini key has answered 429.
"""

import pytest

from bot.services import engine_selector as sel


def _options(paddle=True):
    return sel.build_engine_options(
        paddle_enabled=paddle,
        paddle_endpoint="http://api/paddle",
        gemini_endpoint="http://api/gemini",
        gemini_models=["m1", "m2", "m3"],
        paddle_callback="multi_engine:paddle",
        gemini_callbacks=["multi_engine:gemini1", "multi_engine:gemini2",
                          "multi_engine:gemini3"],
    )


# ── Quota detection ───────────────────────────────────────────────────────────

def test_503_means_out_of_quota():
    """The API turns "every key is 429" into a 503."""
    assert sel.is_quota_exhausted(503) is True


@pytest.mark.parametrize("status", [200, 400, 422, 500, 502, 504])
def test_other_statuses_are_not_quota(status):
    """A 500 is a broken photo, not an exhausted engine — do not rotate on it."""
    assert sel.is_quota_exhausted(status) is False


def test_zero_is_not_quota():
    """A missing status code (timeout) must not look like exhaustion."""
    assert sel.is_quota_exhausted(0) is False


# ── Preference order ──────────────────────────────────────────────────────────

def test_paddle_comes_first_when_enabled():
    """Paddle is local, so it has no per-key quota to run out of."""
    options = _options(paddle=True)

    assert options[0].key == "paddle"
    assert options[0].label == "Paddle OCR"


def test_paddle_is_absent_when_disabled():
    options = _options(paddle=False)

    assert [o.key for o in options] == ["gemini1", "gemini2", "gemini3"]


def test_gemini_models_keep_their_configured_order():
    options = _options(paddle=False)

    assert [o.label for o in options] == ["Gemini m1", "Gemini m2", "Gemini m3"]


def test_each_gemini_option_carries_its_model_index():
    """The endpoint must select the matching key, not always key 1."""
    options = _options(paddle=False)

    assert options[0].endpoint == "http://api/gemini?model_index=1"
    assert options[2].endpoint == "http://api/gemini?model_index=3"


def test_each_option_carries_a_callback_for_the_operator_keyboard():
    """The "choose another engine" keyboard reuses these verbatim."""
    options = _options(paddle=True)

    assert options[0].callback_data == "multi_engine:paddle"
    assert options[1].callback_data == "multi_engine:gemini1"


def test_a_missing_callback_is_blank_not_an_index_error():
    """Fewer callbacks than models must not raise."""
    options = sel.build_engine_options(
        paddle_enabled=False,
        paddle_endpoint="http://api/paddle",
        gemini_endpoint="http://api/gemini",
        gemini_models=["m1", "m2"],
        paddle_callback="multi_engine:paddle",
        gemini_callbacks=["multi_engine:gemini1"],
    )

    assert options[1].callback_data == ""


# ── Walking the list ──────────────────────────────────────────────────────────

def test_pick_engine_returns_the_first_option():
    options = _options(paddle=True)

    assert sel.pick_engine(options).key == "paddle"


def test_pick_engine_returns_none_when_nothing_is_configured():
    assert sel.pick_engine([]) is None


def test_next_engine_moves_down_the_list():
    options = _options(paddle=True)

    assert sel.next_engine(options, options[0]).key == "gemini1"


def test_next_engine_returns_none_at_the_end():
    """``None`` is the caller's cue to ask the operator."""
    options = _options(paddle=True)

    assert sel.next_engine(options, options[-1]) is None


def test_next_engine_returns_none_for_an_unknown_engine():
    options = _options(paddle=True)
    stranger = sel.EngineOption("nope", "Nope", "http://x", "cb")

    assert sel.next_engine(options, stranger) is None


def test_engines_after_excludes_the_exhausted_one():
    """Offering an exhausted engine again would just fail again."""
    options = _options(paddle=True)

    remaining = sel.engines_after(options, options[0])

    assert [o.key for o in remaining] == ["gemini1", "gemini2", "gemini3"]


def test_engines_after_the_last_one_still_offers_the_others():
    """Exhausting the last Gemini must still leave Paddle on the keyboard.

    ``engines_after`` removes only the exhausted engine, so the operator keeps
    every other option — including ones earlier in the preference order.
    """
    options = _options(paddle=True)

    remaining = sel.engines_after(options, options[-1])

    assert [o.key for o in remaining] == ["paddle", "gemini1", "gemini2"]


def test_engines_after_a_single_engine_is_empty():
    """With one engine configured, exhausting it leaves nothing to offer."""
    options = _options(paddle=False)[:1]

    assert sel.engines_after(options, options[0]) == []
