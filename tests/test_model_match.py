"""Data-driven tests for format-tolerant model matching.

Every assertion is generated from a fixture of diverse master-data strings.
No test hardcodes a one-off production model as the *only* case it covers.
"""

from __future__ import annotations

import random
import unicodedata

import pytest

from bot.services.model_match import (
    FUZZY_RATIO_THRESHOLD,
    MIN_CANONICAL_LEN,
    canonical,
    canonical_existing,
    find_matches,
    loose_canonical,
)


# Letters only, digits only, mixed, -, /, ., spaces, suffix letters,
# Vietnamese, plus a few industrial-looking codes.
FIXTURE_MODELS = [
    "ABCDEFG",
    "12345",
    "HKMG500",
    "TTC-500T",
    "CM/500",
    "AB.123",
    "NK MG 700",
    "MẪU-Đ1",
    "ASAW1250ACDC",
    "1500TA3",
    "TTC-500T / A",
    "X123Y",
    "PRO-MAX-2",
    "RHT-11",
    "B11-12",
    "ZX-90B",
]


def _master_from_fixture(models=FIXTURE_MODELS):
    return [{"model": m, "name": f"Máy {m}"} for m in models]


def _is_separator(ch: str) -> bool:
    return not ch.isalnum() and unicodedata.category(ch) != "Mn"


def _replace_separators(model: str, repl: str, *, doubled: bool = False) -> str:
    out = []
    in_sep = False
    for ch in model:
        if _is_separator(ch):
            if not in_sep:
                piece = repl * 2 if doubled and repl else (repl if repl else "")
                if doubled and not repl:
                    piece = ch + ch
                out.append(piece if repl or doubled else "")
            in_sep = True
        else:
            out.append(ch)
            in_sep = False
    return "".join(out)


def _alnum_positions(model: str) -> list[int]:
    return [i for i, ch in enumerate(model) if ch.isalnum()]


def _tier1_variants(model: str) -> list[str]:
    """Auto-generated spellings that must still be a canonical exact match."""
    variants = [
        model.lower(),
        model.upper(),
        _replace_separators(model, ""),
        _replace_separators(model, " "),
        _replace_separators(model, "_"),
        "  " + model.replace(" ", "   ") + "  ",
        _replace_separators(model, "", doubled=False),
        unicodedata.normalize("NFD", model),
    ]

    doubled = []
    in_sep = False
    for ch in model:
        if _is_separator(ch):
            doubled.append(ch if in_sep else ch + ch)
            in_sep = True
        else:
            doubled.append(ch)
            in_sep = False
    variants.append("".join(doubled))

    extra_spaces = []
    for ch in model:
        if _is_separator(ch):
            extra_spaces.append("  " + ch + "  ")
        else:
            extra_spaces.append(ch)
    variants.append("".join(extra_spaces))

    # Full-width ASCII letters/digits (phone-keyboard NFKC case).
    fw = []
    for ch in model:
        o = ord(ch)
        if 0x21 <= o <= 0x7E:
            fw.append(chr(o + 0xFEE0))
        else:
            fw.append(ch)
    variants.append("".join(fw))

    # Diacritics stripped but separators kept.
    nfd = unicodedata.normalize("NFD", model).translate(str.maketrans({"đ": "d", "Đ": "D"}))
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    variants.append(stripped)

    out = []
    seen = set()
    for item in variants:
        if not item or item in seen:
            continue
        if not canonical(item):
            continue
        seen.add(item)
        out.append(item)
    return out


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("AB-123", "ab123"),
        ("AB 123", "ab123"),
        ("AB_123", "ab123"),
        ("AB.123", "ab123"),
        ("AB/123", "ab123"),
        ("  AB--123  ", "ab123"),
        ("ab-123", "ab123"),
        (None, ""),
        ("---", ""),
        ("MẪU-Đ1", "maud1"),
        ("ＭＡ-１２３", "ma123"),  # full-width via NFKC
    ],
)
def test_canonical_examples(raw, expected):
    assert canonical(raw) == expected


def test_canonical_is_pure_and_idempotent():
    sample = "  TTC-500T / A  "
    once = canonical(sample)
    assert canonical(once) == once
    assert canonical(sample) == once


def test_loose_canonical_folds_confusables_after_canonical():
    assert loose_canonical("AB-I23") == loose_canonical("AB-123")
    assert loose_canonical("S0S") == "505"
    assert loose_canonical("OIL") == "011"
    assert canonical("AB-I23") != canonical("AB-123")


@pytest.mark.parametrize("model", FIXTURE_MODELS)
def test_every_format_variant_is_tier1_exact(model):
    master = _master_from_fixture()
    for variant in _tier1_variants(model):
        result = find_matches(variant, master)
        assert result.tier == 1, (model, variant, result)
        assert result.kind == "exact"
        assert result.exact_entry is not None
        assert result.exact_entry["model"] == model
        assert result.suggestions == []


def _partial_inputs(model: str) -> list[str]:
    """Shorter inputs that should be Tier 2 suggestions, not auto-fill."""
    out = []
    if len(model) > 1:
        dropped_one = model[:-1]
        if len(canonical(dropped_one)) >= MIN_CANONICAL_LEN:
            out.append(dropped_one)
    if len(model) > 2:
        dropped_two = model[:-2]
        if len(canonical(dropped_two)) >= MIN_CANONICAL_LEN:
            out.append(dropped_two)

    # Drop a trailing letter suffix after digits (revision / size letter).
    i = len(model) - 1
    while i >= 0 and model[i].isalpha():
        i -= 1
    if i >= 0 and i < len(model) - 1:
        stem = model[: i + 1].rstrip("-_/ .")
        if (
            stem
            and stem != model
            and len(canonical(stem)) >= MIN_CANONICAL_LEN
            and canonical(stem) != canonical(model)
        ):
            out.append(stem)
    return out


@pytest.mark.parametrize("model", FIXTURE_MODELS)
def test_partial_input_is_tier2_suggestion_not_autofill(model):
    master = _master_from_fixture()
    partials = _partial_inputs(model)
    if not partials:
        pytest.skip("model too short to form a qualifying partial")
    for partial in partials:
        result = find_matches(partial, master)
        models = [e["model"] for e in result.suggestions]
        if result.kind == "exact":
            # A shorter typing may coincide with another fixture row
            # (canonical collision with a different stored string).
            continue
        assert result.kind == "partial", (model, partial, result)
        assert result.exact_entry is None
        assert result.tier == 2, (model, partial, result.tier, models)
        assert model in models


def _typo_variants(model: str) -> list[str]:
    """Single substitute / delete / adjacent-swap of an alphanumeric char."""
    positions = _alnum_positions(model)
    if not positions:
        return []
    rng = random.Random(model)
    variants = []

    pos = positions[len(positions) // 2]
    original = model[pos]
    replacement = "Q" if original.upper() != "Q" else "W"
    substituted = model[:pos] + replacement + model[pos + 1 :]
    if canonical(substituted) != canonical(model):
        variants.append(substituted)

    if len(positions) >= 2:
        del_pos = positions[-1]
        deleted = model[:del_pos] + model[del_pos + 1 :]
        if (
            len(canonical(deleted)) >= MIN_CANONICAL_LEN
            and canonical(deleted) != canonical(model)
        ):
            variants.append(deleted)

        a, b = positions[-2], positions[-1]
        if b == a + 1 and model[a] != model[b]:
            swapped = model[:a] + model[b] + model[a] + model[b + 1 :]
            if canonical(swapped) != canonical(model):
                variants.append(swapped)
        elif len(positions) >= 2:
            # Swap two adjacent alnum chars even if a separator sits between
            # them: operate on the canonical string and re-insert as a typed form.
            canon = canonical(model)
            if len(canon) >= 2:
                i = len(canon) - 2
                if canon[i] != canon[i + 1]:
                    swapped_c = canon[:i] + canon[i + 1] + canon[i] + canon[i + 2 :]
                    variants.append(swapped_c)

    rng.shuffle(variants)
    return variants


@pytest.mark.parametrize("model", FIXTURE_MODELS)
def test_single_char_typos_are_tier3_suggestions(model):
    master = _master_from_fixture()
    typos = _typo_variants(model)
    if not typos:
        pytest.skip("could not derive a typo that changes the canonical key")
    for typo in typos:
        result = find_matches(typo, master)
        if result.kind == "exact":
            continue
        if result.tier == 2 and model in [e["model"] for e in result.suggestions]:
            # A deletion of a suffix letter is a prefix of the original —
            # that is correctly Tier 2, not 3.
            continue
        models = [e["model"] for e in result.suggestions]
        assert result.kind == "partial", (model, typo, result)
        assert result.exact_entry is None
        assert result.tier == 3, (model, typo, result.tier, models)
        assert model in models


def test_canonical_collision_never_autopicks():
    master = [
        {"model": "AB-123", "name": "Máy gạch"},
        {"model": "AB123", "name": "Máy liền"},
        {"model": "OTHER-9", "name": "Khác"},
    ]
    result = find_matches("ab_123", master)
    assert result.kind == "partial"
    assert result.tier == 1
    assert result.exact_entry is None
    assert [e["model"] for e in result.suggestions] == ["AB-123", "AB123"]


def test_very_short_or_empty_input_does_not_flood():
    master = _master_from_fixture()
    empty = find_matches("   ", master)
    assert empty.kind == "empty"
    assert empty.suggestions == []
    assert empty.tier == 0

    punct = find_matches("---", master)
    assert punct.kind == "empty"

    short = find_matches("A", master)
    assert short.kind == "none"
    assert short.suggestions == []

    two = find_matches("AB", master)
    assert two.kind in ("none", "exact")
    if two.kind == "none":
        assert two.suggestions == []


def test_unknown_model_yields_no_suggestions():
    master = _master_from_fixture()
    result = find_matches("ZZZNOMATCH999", master)
    assert result.kind == "none"
    assert result.exact_entry is None
    assert result.suggestions == []
    assert result.tier == 4


def test_adding_a_canonically_existing_model_is_blocked():
    master = _master_from_fixture()
    hits = canonical_existing("hkmg-500", master)
    assert hits
    assert hits[0]["model"] == "HKMG500"

    unknown = canonical_existing("BRAND-NEW-999", master)
    assert unknown == []


def test_loose_confusable_never_autofills():
    master = [{"model": "AB-123", "name": "Máy A"}]
    result = find_matches("AB-I23", master)
    assert result.kind == "partial"
    assert result.tier == 3
    assert result.exact_entry is None
    assert result.suggestions[0]["model"] == "AB-123"


def test_suggestion_cap():
    master = [{"model": f"MOD-{i:02d}", "name": f"Máy {i}"} for i in range(25)]
    result = find_matches("MOD", master)
    assert result.kind == "partial"
    assert result.tier == 2
    assert len(result.suggestions) == 10


def test_thresholds_are_the_documented_defaults():
    assert MIN_CANONICAL_LEN == 3
    assert FUZZY_RATIO_THRESHOLD == 0.85
