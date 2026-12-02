"""Suggest machine names already present in the sheet, for the manual-add flow.

Why this exists
---------------
Two machines of the same model are usually entered back to back: the first one
still has its plate and is scanned, the second one has lost it and must be typed
by hand. Retyping ``MÁY HÀN CO2 TÂN THÀNH`` on a phone is slow, and — worse —
typing it *slightly differently* leaves the sheet with two near-identical names
for one kind of machine, which makes ``/list`` look wrong.

Design notes
------------
* **The sheet is the memory.** Suggestions are read from the rows that already
  exist, not from a per-session cache: a machine entered last year is just as
  valid a suggestion as one entered five minutes ago, and nothing is lost when
  the bot restarts.
* **Pure helpers first.** :func:`collect_name_suggestions` and
  :func:`build_name_keyboard` take plain lists, so the ranking and the button
  layout are unit-testable without a network or a Telegram app (``initbot``
  starts polling on import).
* **Never block the flow.** Every caller treats a failure here as "no
  suggestions" and falls back to the plain text prompt. A convenience feature
  must not be able to stop an operator from saving a machine.
"""

from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from app.helpers import _normalize

logger = logging.getLogger(__name__)

#: Callback-data prefix for picking a suggested name: ``name:0`` .. ``name:9``.
#:
#: Only the *index* travels in the callback: Telegram caps ``callback_data`` at
#: 64 bytes, and a Vietnamese machine name plus its model easily exceeds that.
#: The caller keeps the resolved list in ``user_data`` and looks the index up.
CB_NAME_PREFIX = "name:"

#: How many suggestions to offer. Ten fits on a phone screen without scrolling
#: past the point where the operator loses track of the list.
MAX_SUGGESTIONS = 10

#: Telegram rejects button labels longer than 64 bytes.
MAX_BUTTON_LABEL = 64


def _truncate_bytes(text: str, limit: int) -> str:
    """Trim ``text`` to ``limit`` UTF-8 bytes, appending ``…`` when cut.

    Telegram counts button labels in bytes, and Vietnamese characters plus the
    emoji prefix are 2-4 bytes each, so a 30-character name can exceed the cap
    while looking short.
    """
    if len(text.encode("utf-8")) <= limit:
        return text

    suffix = "…"
    budget = limit - len(suffix.encode("utf-8"))
    out = ""
    for ch in text:
        if len(out.encode("utf-8")) + len(ch.encode("utf-8")) > budget:
            break
        out += ch
    return out + suffix


def collect_name_suggestions(
    records: Iterable[Dict[str, str]],
    *,
    limit: int = MAX_SUGGESTIONS,
) -> List[Dict[str, str]]:
    """Rank the machine names already in the sheet, most-used first.

    ``records`` is what :func:`bot.services.equipment_list_service.read_equipment_rows`
    returns: one dict per row with at least ``name`` and ``model``.

    Names are grouped case- and accent-insensitively (``Máy hàn`` and
    ``MAY HAN`` are the same machine type), but the label keeps the spelling
    found in the sheet so the operator recognises it. The model shown next to a
    name is the most common one seen for it, which is what makes the button
    useful when two machines share a model.

    Returns ``[{"name": ..., "model": ..., "count": ...}, ...]``.
    """
    groups: Dict[str, Dict[str, object]] = {}

    for record in records or []:
        name = (record.get("name") or "").strip()
        # The list service renders a blank cell as "—"; that is a missing name,
        # not a machine type, and suggesting it would be nonsense.
        if not name or name == "—":
            continue

        key = _normalize(name)
        if not key:
            continue

        entry = groups.setdefault(key, {"name": name, "count": 0, "models": {}})
        entry["count"] = int(entry["count"]) + 1

        model = (record.get("model") or "").strip()
        if model and model != "—":
            models = entry["models"]
            models[model] = models.get(model, 0) + 1

    suggestions = []
    for entry in groups.values():
        models = entry["models"]
        # Most frequent model wins; ties break alphabetically so the output is
        # stable between runs (a dict's order depends on insertion).
        model = ""
        if models:
            model = sorted(models.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        suggestions.append(
            {"name": entry["name"], "model": model, "count": int(entry["count"])}
        )

    # Most-used first, then alphabetical: the machine type an operator enters
    # every week should be the first button, not the one that happens to sort
    # first.
    suggestions.sort(key=lambda s: (-s["count"], _normalize(s["name"])))
    return suggestions[: max(0, limit)]


def suggestion_label(suggestion: Dict[str, str]) -> str:
    """Button label for one suggestion: ``TÊN (MODEL)``, byte-capped."""
    name = (suggestion.get("name") or "").strip()
    model = (suggestion.get("model") or "").strip()

    if not model:
        return _truncate_bytes(name, MAX_BUTTON_LABEL)

    suffix = f" ({model})"
    room = MAX_BUTTON_LABEL - len(suffix.encode("utf-8"))
    if room < 8:
        # The model alone eats the budget; the name is what the operator is
        # choosing between, so drop the model rather than show a bare "…".
        return _truncate_bytes(name, MAX_BUTTON_LABEL)
    return _truncate_bytes(name, room) + suffix


def build_name_keyboard(
    suggestions: Sequence[Dict[str, str]],
) -> List[List[Tuple[str, str]]]:
    """Rows of ``(label, callback_data)`` for the suggestion keyboard.

    One button per row: a long machine name would otherwise squeeze its
    neighbour and Telegram would truncate both. The final row is the escape
    hatch for a machine type that is not in the sheet yet.
    """
    rows: List[List[Tuple[str, str]]] = []
    for index, suggestion in enumerate(suggestions):
        rows.append([(suggestion_label(suggestion), f"{CB_NAME_PREFIX}{index}")])
    rows.append([("✏️ Nhập tên khác", f"{CB_NAME_PREFIX}new")])
    return rows


def parse_name_target(data: str) -> Tuple[str, int]:
    """Classify a ``name:`` callback as ``("pick", index)`` or ``("new", -1)``.

    Anything unrecognised returns ``("invalid", -1)`` so a stale button from an
    older message re-renders the prompt instead of crashing the handler.
    """
    if not data or not data.startswith(CB_NAME_PREFIX):
        return "invalid", -1

    raw = data[len(CB_NAME_PREFIX):]
    if raw == "new":
        return "new", -1

    try:
        index = int(raw)
    except ValueError:
        return "invalid", -1

    if index < 0:
        return "invalid", -1
    return "pick", index


def resolve_suggestion(
    suggestions: Optional[Sequence[Dict[str, str]]], index: int
) -> Optional[Dict[str, str]]:
    """The suggestion at ``index``, or ``None`` when the list is stale."""
    if not suggestions or not isinstance(index, int):
        return None
    if not 0 <= index < len(suggestions):
        return None
    return suggestions[index]
