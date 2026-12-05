"""Photos sent in quick succession must be grouped into one batch.

Telegram delivers an album of ten photos as ten separate updates, so the bot
cannot tell "one album" from "ten photos" by looking at a single update. The
batcher groups them by debounce: every photo restarts a short timer, and the
batch is handed over only once the operator stops sending.

These tests drive the real asyncio timer with a tiny delay, so they exercise the
actual cancellation path rather than a mock of it.
"""

import asyncio

import pytest

from bot.services.photo_batch_service import PhotoBatcher


def _run(coro):
    """Run a coroutine on a fresh event loop (no pytest-asyncio dependency)."""
    return asyncio.run(coro)


# ── Grouping ──────────────────────────────────────────────────────────────────

def test_photos_sent_together_become_one_batch():
    """Three photos inside the quiet window arrive as a single batch."""
    batches = []

    async def scenario():
        async def on_batch(user_id, photos):
            batches.append((user_id, list(photos)))

        batcher = PhotoBatcher(on_batch, delay=0.05)
        batcher.add(1, "a")
        batcher.add(1, "b")
        batcher.add(1, "c")
        await asyncio.sleep(0.15)

    _run(scenario())

    assert batches == [(1, ["a", "b", "c"])]


def test_a_lone_photo_is_still_delivered_as_a_batch_of_one():
    """The batcher does not special-case one photo; the caller decides."""
    batches = []

    async def scenario():
        async def on_batch(user_id, photos):
            batches.append(list(photos))

        batcher = PhotoBatcher(on_batch, delay=0.05)
        batcher.add(7, "solo")
        await asyncio.sleep(0.15)

    _run(scenario())

    assert batches == [["solo"]]


def test_a_late_photo_starts_a_second_batch():
    """A photo sent after the window closed is not merged into the first batch."""
    batches = []

    async def scenario():
        async def on_batch(user_id, photos):
            batches.append(list(photos))

        batcher = PhotoBatcher(on_batch, delay=0.05)
        batcher.add(1, "a")
        batcher.add(1, "b")
        await asyncio.sleep(0.15)      # first batch flushes here
        batcher.add(1, "c")
        await asyncio.sleep(0.15)      # second batch flushes here

    _run(scenario())

    assert batches == [["a", "b"], ["c"]]


def test_two_users_never_share_a_batch():
    """Each operator's album is kept separate."""
    batches = []

    async def scenario():
        async def on_batch(user_id, photos):
            batches.append((user_id, list(photos)))

        batcher = PhotoBatcher(on_batch, delay=0.05)
        batcher.add(1, "a1")
        batcher.add(2, "b1")
        batcher.add(1, "a2")
        await asyncio.sleep(0.15)

    _run(scenario())

    assert sorted(batches) == [(1, ["a1", "a2"]), (2, ["b1"])]


# ── Pending count (what the operator sees) ────────────────────────────────────

def test_pending_count_tracks_the_buffer():
    async def scenario():
        batcher = PhotoBatcher(lambda u, p: asyncio.sleep(0), delay=0.05)
        assert batcher.pending_count(1) == 0
        assert batcher.add(1, "a") == 1
        assert batcher.add(1, "b") == 2
        assert batcher.pending_count(1) == 2
        batcher.cancel(1)
        assert batcher.pending_count(1) == 0

    _run(scenario())


def test_cancel_drops_the_pending_photos():
    """Cancelling must not deliver a batch afterwards."""
    batches = []

    async def scenario():
        async def on_batch(user_id, photos):
            batches.append(list(photos))

        batcher = PhotoBatcher(on_batch, delay=0.05)
        batcher.add(1, "a")
        batcher.cancel(1)
        await asyncio.sleep(0.15)

    _run(scenario())

    assert batches == []


# ── Robustness ────────────────────────────────────────────────────────────────

def test_a_failing_handler_does_not_wedge_the_batcher():
    """After a handler raises, the next album must still be delivered."""
    batches = []

    async def scenario():
        async def on_batch(user_id, photos):
            batches.append(list(photos))
            if len(batches) == 1:
                raise RuntimeError("boom")

        batcher = PhotoBatcher(on_batch, delay=0.05)
        batcher.add(1, "a")
        await asyncio.sleep(0.15)
        batcher.add(1, "b")
        await asyncio.sleep(0.15)

    _run(scenario())

    assert batches == [["a"], ["b"]]


def test_the_buffer_is_empty_after_a_flush():
    """A delivered batch must not be re-delivered on the next timer."""
    async def scenario():
        async def on_batch(user_id, photos):
            pass

        batcher = PhotoBatcher(on_batch, delay=0.05)
        batcher.add(1, "a")
        await asyncio.sleep(0.15)
        assert batcher.pending_count(1) == 0

    _run(scenario())
