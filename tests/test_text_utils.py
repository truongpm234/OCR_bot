"""Tests for the shared text-normalisation module.

These lock the behaviour that ``app/helpers.py`` and ``bot/services/qr_service.py``
both depend on, and pin the two bugs that existed while the logic was duplicated:

* an NFD-encoded "Xưởng" (what macOS/iOS send) used to normalise to ``"xuo ng"``
  and never matched anything;
* ``None`` used to raise ``TypeError``.
"""

import unicodedata

import pytest

from bot.services.text_utils import (
    DEDUP_EXEMPT,
    EMPTY_VALUE,
    is_dedup_exempt,
    normalize,
    normalize_position,
    sanitize,
)


# NFC "Xưởng" — one precomposed character per accented letter.
XUONG_NFC = unicodedata.normalize("NFC", "Xưởng")
# NFD "Xưởng" — base letter + separate combining marks.
XUONG_NFD = unicodedata.normalize("NFD", "Xưởng")


def test_nfc_and_nfd_inputs_are_two_different_strings():
    """Guard the fixture itself: if these were equal the tests below prove nothing."""
    assert XUONG_NFC != XUONG_NFD
    assert len(XUONG_NFD) > len(XUONG_NFC)


def test_normalize_handles_nfc():
    assert normalize(XUONG_NFC) == "xuong"


def test_normalize_handles_nfd():
    """Regression: NFD used to produce 'xuo ng' (stray space from split marks)."""
    assert normalize(XUONG_NFD) == "xuong"


def test_nfc_and_nfd_resolve_to_the_same_key():
    """The whole point: both spellings must be comparable."""
    assert normalize(XUONG_NFC) == normalize(XUONG_NFD)


def test_normalize_returns_empty_for_none():
    """Regression: ``None`` used to raise TypeError."""
    assert normalize(None) == ""


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("MÁY HÀN", "may han"),
        ("  Đang   hoạt   động  ", "ang hoat ong"),   # whitespace collapsed
        ("Đã thanh lý", "a thanh ly"),
        ("", ""),
        ("B22402081", "b22402081"),
    ],
)
def test_normalize_examples(raw, expected):
    """Pin current behaviour, including the ``Đ``/``đ`` limitation.

    ``encode("ascii", "ignore")`` drops ``Đ``/``đ`` entirely (they have no ASCII
    decomposition), so "Đang" -> "ang". This is pre-existing behaviour shared by
    the old ``helpers`` and ``qr_service`` copies, kept as-is by this refactor.
    It is harmless for matching because *both* sides of every comparison go
    through the same function, so "Đang hoạt động" still matches itself.
    """
    assert normalize(raw) == expected


def test_dropped_d_still_matches_itself():
    """The Đ/đ quirk must not break equality matching, which is all we use it for."""
    assert normalize("Đang hoạt động") == normalize("Đang hoạt động")
    assert normalize("Đang hoạt động") != normalize("Ngưng hoạt động")



def test_normalize_is_idempotent():
    once = normalize(XUONG_NFD)
    assert normalize(once) == once


# ─────────────────────────────────────────────────────────────────────────────
# sanitize (QR payload safety)
# ─────────────────────────────────────────────────────────────────────────────


def test_sanitize_replaces_pipe_separator():
    assert "|" not in sanitize("A|B")


def test_sanitize_collapses_newlines():
    assert sanitize("MÁY\nA\tB") == "MÁY A B"


def test_sanitize_replaces_empty_values():
    assert sanitize(None) == EMPTY_VALUE
    assert sanitize("   ") == EMPTY_VALUE


# ─────────────────────────────────────────────────────────────────────────────
# normalize_position
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("b3", "B3"),
        ("a 23", "A23"),
        (" A23 ", "A23"),
        ("a-12", "A12"),
        ("C12 (AH2)", "C12 (AH2)"),   # not a bare coordinate -> unchanged
        ("RHT1", "RHT1"),
        ("", ""),
        (None, ""),
    ],
)
def test_normalize_position(raw, expected):
    assert normalize_position(raw) == expected


# ─────────────────────────────────────────────────────────────────────────────
# dedup sentinel
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("code", ["", None, "CHƯA CÓ MÃ", "chua co ma", EMPTY_VALUE])
def test_dedup_exempt_codes(code):
    assert is_dedup_exempt(code) is True


@pytest.mark.parametrize("code", ["B22402081", "b22402081", "ABC"])
def test_real_codes_are_not_dedup_exempt(code):
    assert is_dedup_exempt(code) is False


def test_sentinel_set_contains_expected_members():
    assert "" in DEDUP_EXEMPT
    assert EMPTY_VALUE in DEDUP_EXEMPT


# ─────────────────────────────────────────────────────────────────────────────
# The consumers must agree with each other
# ─────────────────────────────────────────────────────────────────────────────


def test_helpers_and_qr_service_share_one_implementation():
    """``app.helpers`` and ``qr_service`` must not drift apart again."""
    from app import helpers
    from bot.services import qr_service

    assert helpers._normalize(XUONG_NFD) == qr_service._normalize(XUONG_NFD)
    assert helpers.normalize_position("b3") == qr_service.normalize_position("b3")
    assert helpers._normalize is normalize
    assert qr_service.normalize_position is normalize_position
