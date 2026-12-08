"""Format-tolerant model matching against master-data strings.

Matching is driven only by the strings already in the sheet. Nothing here
hardcodes a particular model or separator pattern.

Thresholds (tune via the constants below)
-----------------------------------------
``MIN_CANONICAL_LEN = 3``
    Prefix / contains / fuzzy tiers need at least three alphanumeric
    characters after canonicalization. One- and two-character inputs
    (``"M"``, ``"A2"``) otherwise match a large fraction of industrial
    model codes. Empty / punctuation-only input is rejected even earlier.

``MAX_SUGGESTIONS = 10``
    Telegram inline keyboards stay usable around 8–10 rows; 10 is the
    high end of that range so a family of revisions (``…A`` / ``…B`` /
    ``…PRO``) can still all appear.

``FUZZY_RATIO_THRESHOLD = 0.85``
    ``difflib.SequenceMatcher`` ratio (2 * matches / total). High enough
    that unrelated codes stay out; too high alone to catch a single typo
    on a short code (``ab123`` vs ``ab128`` is 0.80).

``FUZZY_MAX_EDIT_DISTANCE = 1``
    Damerau-Levenshtein (insert / delete / substitute / adjacent swap)
    of at most one, used *together with* the 0.85 ratio so the
    “one wrong, missing or swapped character” cases still surface as
    suggestions. Never used for auto-fill.

Confusable folding (``O→0``, ``I/l→1``, ``S→5``, ``B→8``, ``Z→2``) runs
only inside the fuzzy tier, never for auto-selection.
"""

from __future__ import annotations

import logging
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

logger = logging.getLogger(__name__)

MIN_CANONICAL_LEN = 3
MAX_SUGGESTIONS = 10
FUZZY_RATIO_THRESHOLD = 0.85
FUZZY_MAX_EDIT_DISTANCE = 1

#: Applied to already-canonical (lowercase, alnum-only) strings.
_CONFUSABLE_FOLD = str.maketrans(
    {
        "o": "0",
        "i": "1",
        "l": "1",
        "s": "5",
        "b": "8",
        "z": "2",
    }
)

_D_STROKE = str.maketrans({"đ": "d", "Đ": "d"})

_COMBINING_MARK = "Mn"


def canonical(value: Any) -> str:
    """NFKC, lowercase, strip diacritics (including đ→d), keep letters+digits."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = text.casefold()
    text = text.translate(_D_STROKE)
    text = unicodedata.normalize("NFD", text)
    stripped = []
    for ch in text:
        if unicodedata.category(ch) == _COMBINING_MARK:
            continue
        if ch.isalnum():
            stripped.append(ch)
    return "".join(stripped)


def loose_canonical(value: Any) -> str:
    """``canonical`` plus confusable-character folding. Fuzzy tier only."""
    return canonical(value).translate(_CONFUSABLE_FOLD)


@dataclass(frozen=True)
class MatchResult:
    """Outcome of :func:`find_matches`.

    ``kind`` is ``empty`` / ``exact`` / ``partial`` / ``none``.
    Auto-fill is allowed only when ``kind == "exact"`` (tier 1, one hit).
    ``tier`` is 0 (empty), 1, 2, 3, or 4 (no match).
    """

    kind: str
    exact_entry: Optional[Dict[str, str]]
    suggestions: List[Dict[str, str]]
    tier: int = 4

    def __iter__(self):
        yield self.kind
        yield self.exact_entry
        yield self.suggestions


@dataclass
class ModelIndex:
    """``canonical_key -> list of {model, name}`` plus a loose-key view."""

    by_canonical: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    by_loose: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)


def _entry(model: str, name: str) -> Dict[str, str]:
    return {"model": model, "name": name}


def _entry_id(entry: Mapping[str, str]) -> tuple:
    return (entry.get("model") or "", entry.get("name") or "")


def build_index(entries: Sequence[Mapping[str, str]]) -> ModelIndex:
    """Index master rows by canonical (and loose) key.

    Original model strings are kept for display. Several rows may share a
    key; values are lists. Empty canonical keys are skipped.
    """
    index = ModelIndex()
    seen_per_key: Dict[str, set] = {}

    for raw in entries:
        model = (raw.get("model") or "") if raw else ""
        name = (raw.get("name") or "") if raw else ""
        if not model or not name:
            continue
        key = canonical(model)
        if not key:
            continue
        item = _entry(model, name)
        bucket_ids = seen_per_key.setdefault(key, set())
        ident = _entry_id(item)
        if ident in bucket_ids:
            continue
        bucket_ids.add(ident)
        index.by_canonical.setdefault(key, []).append(item)

        loose_key = key.translate(_CONFUSABLE_FOLD)
        if loose_key:
            loose_bucket = index.by_loose.setdefault(loose_key, [])
            if ident not in {_entry_id(e) for e in loose_bucket}:
                loose_bucket.append(item)

    return index


def _damerau_levenshtein(s1: str, s2: str) -> int:
    """Adjacent-transposition Damerau–Levenshtein distance."""
    if s1 == s2:
        return 0
    len1, len2 = len(s1), len(s2)
    if not len1:
        return len2
    if not len2:
        return len1

    prev_prev = [0] * (len2 + 1)
    prev = list(range(len2 + 1))
    current = [0] * (len2 + 1)

    for i, ch1 in enumerate(s1, start=1):
        current[0] = i
        for j, ch2 in enumerate(s2, start=1):
            cost = 0 if ch1 == ch2 else 1
            deletion = prev[j] + 1
            insertion = current[j - 1] + 1
            substitution = prev[j - 1] + cost
            best = deletion if deletion < insertion else insertion
            if substitution < best:
                best = substitution
            if (
                i > 1
                and j > 1
                and ch1 == s2[j - 2]
                and s1[i - 2] == ch2
            ):
                transposed = prev_prev[j - 2] + 1
                if transposed < best:
                    best = transposed
            current[j] = best
        prev_prev, prev, current = prev, current, prev_prev

    return prev[len2]


def _ratio(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _dedupe(entries: Iterable[Mapping[str, str]]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    seen = set()
    for raw in entries:
        item = _entry(raw.get("model") or "", raw.get("name") or "")
        ident = _entry_id(item)
        if ident in seen:
            continue
        seen.add(ident)
        out.append(item)
    return out


def _cap(entries: Sequence[Dict[str, str]], limit: int) -> List[Dict[str, str]]:
    cap = max(0, limit)
    return list(entries[:cap])


def find_matches(
    user_input: str,
    master_entries: Sequence[Mapping[str, str]],
    *,
    index: Optional[ModelIndex] = None,
    limit: int = MAX_SUGGESTIONS,
    min_len: int = MIN_CANONICAL_LEN,
    fuzzy_threshold: float = FUZZY_RATIO_THRESHOLD,
) -> MatchResult:
    """Tiered lookup. Stops at the first tier that returns results.

    Tier 1 — canonical exact (auto-fill only when there is a single hit).
    Tier 2 — prefix / contains, both directions (suggestions only).
    Tier 3 — fuzzy on canonical and loose_canonical (suggestions only).
    Tier 4 — no match.
    """
    if index is None:
        index = build_index(master_entries)

    canon = canonical(user_input)
    if not canon:
        logger.debug("[MODEL_LOOKUP] tier=0 kind=empty input=%r", user_input)
        return MatchResult("empty", None, [], tier=0)

    # ── Tier 1: canonical exact ──────────────────────────────────────────
    exact_hits = list(index.by_canonical.get(canon, ()))
    if exact_hits:
        if len(exact_hits) == 1:
            logger.debug(
                "[MODEL_LOOKUP] tier=1 kind=exact canon=%r model=%r",
                canon,
                exact_hits[0].get("model"),
            )
            return MatchResult("exact", exact_hits[0], [], tier=1)
        suggestions = _cap(_dedupe(exact_hits), limit)
        logger.debug(
            "[MODEL_LOOKUP] tier=1 kind=partial collision canon=%r hits=%d",
            canon,
            len(suggestions),
        )
        return MatchResult("partial", None, suggestions, tier=1)

    if len(canon) < min_len:
        logger.debug(
            "[MODEL_LOOKUP] tier=4 kind=none short canon=%r len=%d",
            canon,
            len(canon),
        )
        return MatchResult("none", None, [], tier=4)

    # ── Tier 2: prefix / contains, both directions ───────────────────────
    prefix_rows: List[tuple] = []
    for key, entries in index.by_canonical.items():
        if canon not in key and key not in canon:
            continue
        if key.startswith(canon):
            group = 0
        elif canon.startswith(key):
            group = 1
        else:
            group = 2
        rank = (group, abs(len(key) - len(canon)), key)
        for entry in entries:
            prefix_rows.append((rank, entry))

    if prefix_rows:
        prefix_rows.sort(key=lambda item: item[0])
        suggestions = _cap(_dedupe(entry for _rank, entry in prefix_rows), limit)
        logger.debug(
            "[MODEL_LOOKUP] tier=2 kind=partial canon=%r hits=%d",
            canon,
            len(suggestions),
        )
        return MatchResult("partial", None, suggestions, tier=2)

    # ── Tier 3: fuzzy (canonical + loose_canonical) ──────────────────────
    loose_in = canon.translate(_CONFUSABLE_FOLD)
    scored: Dict[tuple, tuple] = {}

    def _consider(key: str, entries: Sequence[Mapping[str, str]], folded: bool) -> None:
        target = key.translate(_CONFUSABLE_FOLD) if folded else key
        source = loose_in if folded else canon
        length_gap = abs(len(source) - len(target))
        max_len = max(len(source), len(target), 1)
        if length_gap > max(FUZZY_MAX_EDIT_DISTANCE, int(0.2 * max_len)):
            ratio = _ratio(source, target)
            if ratio < fuzzy_threshold:
                return
            dist = FUZZY_MAX_EDIT_DISTANCE + 1
        else:
            dist = _damerau_levenshtein(source, target)
            ratio = _ratio(source, target)
            if dist > FUZZY_MAX_EDIT_DISTANCE and ratio < fuzzy_threshold:
                return
        score = ratio
        if dist <= FUZZY_MAX_EDIT_DISTANCE:
            score = max(score, 0.90)
        for entry in entries:
            ident = _entry_id(entry)
            prev = scored.get(ident)
            if prev is None or score > prev[0]:
                scored[ident] = (score, _entry(entry.get("model") or "", entry.get("name") or ""))

    for key, entries in index.by_canonical.items():
        _consider(key, entries, folded=False)

    loose_hits = index.by_loose.get(loose_in, ())
    if loose_hits:
        for entry in loose_hits:
            ident = _entry_id(entry)
            prev = scored.get(ident)
            if prev is None or 0.92 > prev[0]:
                scored[ident] = (
                    0.92,
                    _entry(entry.get("model") or "", entry.get("name") or ""),
                )

    for key, entries in index.by_canonical.items():
        loose_key = key.translate(_CONFUSABLE_FOLD)
        if loose_key == key:
            continue
        _consider(key, entries, folded=True)

    if scored:
        ranked = sorted(scored.values(), key=lambda item: (-item[0], item[1]["model"]))
        suggestions = _cap([entry for _score, entry in ranked], limit)
        logger.debug(
            "[MODEL_LOOKUP] tier=3 kind=partial canon=%r loose=%r hits=%d",
            canon,
            loose_in,
            len(suggestions),
        )
        return MatchResult("partial", None, suggestions, tier=3)

    logger.debug("[MODEL_LOOKUP] tier=4 kind=none canon=%r", canon)
    return MatchResult("none", None, [], tier=4)


def canonical_existing(
    user_input: str,
    master_entries: Sequence[Mapping[str, str]],
    *,
    index: Optional[ModelIndex] = None,
) -> List[Dict[str, str]]:
    """Sheet rows whose canonical key equals ``canonical(user_input)``.

    Used when the operator taps “Thêm model” so a near-duplicate row is
    not created. Empty if the input is truly new.
    """
    if index is None:
        index = build_index(master_entries)
    key = canonical(user_input)
    if not key:
        return []
    return list(index.by_canonical.get(key, ()))
