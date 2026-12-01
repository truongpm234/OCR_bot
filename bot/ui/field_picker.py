"""Pure helpers for the Telegram field-picker menu.

Kept free of Telegram/network imports so the layout can be unit-tested without
starting the bot (``initbot`` runs polling on import).
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Sequence, Tuple

#: Callback-data prefix for picking a field: ``pick:0`` .. ``pick:5``,
#: plus the pseudo-targets ``pick:menu``, ``pick:done``, ``pick:restart``.
CB_PICK_PREFIX = "pick:"
CB_PICK_DONE = "pick:done"
CB_PICK_RESTART = "pick:restart"
CB_PICK_MENU = "pick:menu"

#: Telegram rejects button labels longer than 64 bytes.
MAX_BUTTON_LABEL = 64
#: Room kept for the "label: " prefix when trimming the displayed value.
SHORT_VALUE_LIMIT = 22


def field_slot(fields: Sequence[Tuple[str, str]], key: str) -> int:
    """Index of ``key`` inside ``fields``, or -1."""
    for i, (_label, k) in enumerate(fields):
        if k == key:
            return i
    return -1


def short_value(value: str, limit: int = SHORT_VALUE_LIMIT) -> str:
    """One-line, length-capped preview of a value for a button label."""
    value = " ".join((value or "").split())
    if not value or value == "—":
        return "—"
    return value if len(value) <= limit else value[: limit - 1] + "…"


def truncate_label(label: str, limit_bytes: int = MAX_BUTTON_LABEL) -> str:
    """Trim ``label`` to ``limit_bytes`` UTF-8 bytes, keeping the ─ suffix.

    Telegram counts button labels in bytes, and Vietnamese characters plus the
    emoji prefixes are 2-4 bytes each, so a 40-character value can exceed the
    64-byte cap while looking short.
    """
    if len(label.encode("utf-8")) <= limit_bytes:
        return label

    suffix = "…"
    budget = limit_bytes - len(suffix.encode("utf-8"))
    out = ""
    for ch in label:
        if len(out.encode("utf-8")) + len(ch.encode("utf-8")) > budget:
            break
        out += ch
    return out + suffix


def parse_pick_target(data: str) -> Tuple[str, int]:
    """Classify a ``pick:`` callback.

    Returns ``(kind, index)`` where ``kind`` is ``"field"``, ``"menu"``,
    ``"done"``, ``"restart"`` or ``"invalid"``. ``index`` is only meaningful
    for ``"field"``.
    """
    if not data or not data.startswith(CB_PICK_PREFIX):
        return "invalid", -1

    raw = data[len(CB_PICK_PREFIX):]
    if raw == "menu":
        return "menu", -1
    if raw == "done":
        return "done", -1
    if raw == "restart":
        return "restart", -1

    try:
        index = int(raw)
    except ValueError:
        return "invalid", -1

    # "-1" parses fine but is not a slot; treat it as a stale button, not a field.
    if index < 0:
        return "invalid", -1
    return "field", index


def picker_rows(
    fields: Iterable[Tuple[str, str]],
    values: Dict[str, str],
    resolve,
    extra_fields: Sequence[Tuple[str, str]] = (),
) -> List[List[Tuple[str, str]]]:
    """Build the menu as ``[[(label, callback_data), ...], ...]`` rows.

    One row per field (so a long machine name cannot squeeze its neighbours),
    then a final row with Done / Restart. ``resolve(key) -> current value``
    hides how the kv dict is keyed.

    ``extra_fields`` are appended **after** ``fields`` and get the next
    ``pick:<index>`` slots. NOTE uses this: it belongs in the menu (the operator
    may want to write or clear it) but must not be asked during the sequential
    OCR review, where it would force a prompt for every photo.
    """
    rows: List[List[Tuple[str, str]]] = []
    slots: List[Tuple[str, str]] = list(fields) + list(extra_fields)

    for i, (label, key) in enumerate(slots):
        text = truncate_label(f"{label}: {short_value(resolve(key))}")
        rows.append([(text, f"{CB_PICK_PREFIX}{i}")])

    rows.append(
        [
            ("✅ Xong, lưu lại", CB_PICK_DONE),
            ("🔄 Sửa từ đầu", CB_PICK_RESTART),
        ]
    )
    return rows


def picker_shortcut_row() -> List[Tuple[str, str]]:
    """The single "open the menu" button shown inside the sequential loop."""
    return [("📋 Chọn field khác để sửa", CB_PICK_MENU)]


def buttons_exceed_limit(rows: Sequence[Sequence[Tuple[str, str]]]) -> List[str]:
    """Labels that Telegram would reject (defensive check, used by tests)."""
    bad = []
    for row in rows:
        for label, data in row:
            if len(label.encode("utf-8")) > MAX_BUTTON_LABEL:
                bad.append(label)
            if len(data.encode("utf-8")) > MAX_BUTTON_LABEL:
                bad.append(data)
    return bad
