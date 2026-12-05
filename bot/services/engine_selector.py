"""Pick an OCR engine automatically for a batch of photos.

The single-image flow asks the operator which engine to use, because one photo
is cheap to redo. A ten-photo batch is not: asking, waiting, and then failing
halfway through wastes the whole album. So the batch flow picks an engine
itself, in a fixed preference order, and only involves the operator when every
engine is out of quota.

Quota detection
---------------
The OCR API answers **HTTP 503** when every configured Gemini key is exhausted
(see ``app/routes.py``: a 429/RESOURCE_EXHAUSTED from the last key becomes a
503). That status is the only reliable "out of quota" signal the bot gets, so
:func:`is_quota_exhausted` keys off it rather than parsing error text.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional, Sequence

logger = logging.getLogger(__name__)

#: Status the OCR API returns when all Gemini keys are out of quota.
QUOTA_EXHAUSTED_STATUS = 503


@dataclass(frozen=True)
class EngineOption:
    """One selectable OCR engine.

    ``callback_data`` is reused verbatim by the "choose another engine" keyboard,
    so the operator's choice lands in the same handler as an automatic pick.
    """

    key: str
    label: str
    endpoint: str
    callback_data: str


def is_quota_exhausted(status_code: int) -> bool:
    """True when the OCR API says this engine has no quota left."""
    return status_code == QUOTA_EXHAUSTED_STATUS


def build_engine_options(
    *,
    paddle_enabled: bool,
    paddle_endpoint: str,
    gemini_endpoint: str,
    gemini_models: Sequence[str],
    paddle_callback: str,
    gemini_callbacks: Sequence[str],
) -> List[EngineOption]:
    """Build the preference-ordered engine list for the batch flow.

    Paddle comes first when enabled: it is local, so it has no per-key quota to
    run out of, which makes it the safest default for a large album. The Gemini
    models follow in the order they are configured.
    """
    options: List[EngineOption] = []

    if paddle_enabled:
        options.append(
            EngineOption(
                key="paddle",
                label="Paddle OCR",
                endpoint=paddle_endpoint,
                callback_data=paddle_callback,
            )
        )

    for index, model in enumerate(gemini_models):
        callback = gemini_callbacks[index] if index < len(gemini_callbacks) else ""
        options.append(
            EngineOption(
                key=f"gemini{index + 1}",
                label=f"Gemini {model}",
                endpoint=f"{gemini_endpoint}?model_index={index + 1}",
                callback_data=callback,
            )
        )

    return options


def pick_engine(options: Sequence[EngineOption]) -> Optional[EngineOption]:
    """Return the first engine to try, or ``None`` when nothing is configured."""
    return options[0] if options else None


def next_engine(
    options: Sequence[EngineOption], failed: EngineOption
) -> Optional[EngineOption]:
    """The engine to try after ``failed`` ran out of quota.

    Returns ``None`` when ``failed`` was the last one, which is the caller's cue
    to ask the operator instead of silently giving up.
    """
    for index, option in enumerate(options):
        if option.key == failed.key:
            return options[index + 1] if index + 1 < len(options) else None
    return None


def engines_after(
    options: Sequence[EngineOption], failed: EngineOption
) -> List[EngineOption]:
    """Every engine still worth offering once ``failed`` is out of quota.

    The exhausted engine is excluded: offering it again would just fail again.
    """
    return [option for option in options if option.key != failed.key]
