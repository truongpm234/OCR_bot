"""Collect the photos of one Telegram album into a single batch.

Why this exists
---------------
Telegram does **not** deliver ten photos as one update. Sending an album of ten
produces ten separate updates, a few hundred milliseconds apart, and the bot
sees each one on its own. Handling them one by one would run the single-image
flow ten times — ten engine pickers, ten confirmations — which is exactly what
the operator is trying to avoid.

The batch is therefore assembled by **debounce**: every photo joins the pending
buffer and restarts a short timer; when the timer finally expires (no new photo
arrived), the whole buffer is handed to the caller as one batch.

Design notes
------------
* **Pure timing, no Telegram types.** :class:`PhotoBatcher` takes a callback and
  a delay, so the grouping logic is unit-testable without a bot or a clock.
* **One batch per user.** The buffer is keyed by user id, so two operators
  sending albums at the same time never mix their photos.
* **A single photo still goes through the batch.** The caller decides what to do
  with a batch of one; the batcher does not special-case it, because "how many
  photos is a batch" is a product decision, not a timing one.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

#: How long to wait for another photo before treating the buffer as complete.
#:
#: Telegram delivers album items within a few hundred milliseconds of each
#: other, so 2.5 s is comfortably longer than the gap inside an album while
#: still feeling immediate for a single photo. Too short and a ten-photo album
#: is split into several batches; too long and a single photo feels stuck.
DEFAULT_DEBOUNCE_SECONDS = 2.5


class PhotoBatcher:
    """Group the photos a user sends in quick succession into one batch.

    ``on_batch`` is awaited with ``(user_id, [file_id, ...])`` once the user has
    stopped sending photos for ``delay`` seconds. It runs as its own task, so a
    slow OCR pass never blocks the next album.
    """

    def __init__(
        self,
        on_batch: Callable[[int, List[str]], Awaitable[None]],
        delay: float = DEFAULT_DEBOUNCE_SECONDS,
    ) -> None:
        self._on_batch = on_batch
        self._delay = delay
        self._pending: Dict[int, List[str]] = {}
        self._timers: Dict[int, asyncio.Task] = {}

    def add(self, user_id: int, file_id: str) -> int:
        """Add one photo and restart the timer. Returns the pending count.

        The count is what the caller shows as "đã nhận N hình", so the operator
        sees the album being assembled instead of silence.
        """
        photos = self._pending.setdefault(user_id, [])
        photos.append(file_id)

        previous = self._timers.pop(user_id, None)
        if previous is not None and not previous.done():
            previous.cancel()

        self._timers[user_id] = asyncio.create_task(self._flush_after_delay(user_id))
        return len(photos)

    def pending_count(self, user_id: int) -> int:
        """How many photos are waiting for this user right now."""
        return len(self._pending.get(user_id, []))

    def cancel(self, user_id: int) -> None:
        """Drop the pending photos and the timer for one user."""
        timer = self._timers.pop(user_id, None)
        if timer is not None and not timer.done():
            timer.cancel()
        self._pending.pop(user_id, None)

    async def _flush_after_delay(self, user_id: int) -> None:
        """Wait out the quiet period, then hand the batch over."""
        try:
            await asyncio.sleep(self._delay)
        except asyncio.CancelledError:
            # Another photo arrived and restarted the timer; that task owns the
            # buffer now, so this one must not flush it.
            return

        photos = self._pending.pop(user_id, [])
        self._timers.pop(user_id, None)
        if not photos:
            return

        logger.info(f"[BATCH] User {user_id}: {len(photos)} photo(s) collected")
        try:
            await self._on_batch(user_id, photos)
        except Exception:
            # A failure in the handler must not leave the batcher wedged: the
            # buffer is already cleared, so the next album starts clean.
            logger.exception(f"[BATCH] Handler failed for user {user_id}")
