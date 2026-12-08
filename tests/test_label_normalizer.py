"""The label conventions must be enforced in code, not only asked for in a prompt.

A real label carries two conflicting layers: the original printed plate and a
handwritten white text box stuck over it during a stock-take. The prompt tells
the model which one wins, but a prompt is a request. These tests pin the
deterministic half — the normalisers that turn whatever the model returns into
the canonical form the sheet and the QR expect.

The rules under test come from the shop floor:
* workshop = two-letter plant prefix + number, upper case (``AH3``, ``LA2``);
* position = column letter A-F + number, possibly a range (``E18-19``);
* status = an abbreviation (``HDBT``, ``KHĐ``, ``KXĐ``) or free text.
"""

import pytest

from app.utils import label_normalizer as norm


# ── Status: known abbreviations map to the canonical Vietnamese value ────────

@pytest.mark.parametrize("written,expected", [
    ("hdbt", norm.STATUS_ACTIVE),
    ("HDBT", norm.STATUS_ACTIVE),
    ("HĐBT", norm.STATUS_ACTIVE),
    ("hoạt động bình thường", norm.STATUS_ACTIVE),
    ("Đang hoạt động", norm.STATUS_ACTIVE),
    ("khd", norm.STATUS_INACTIVE),
    ("KHĐ", norm.STATUS_INACTIVE),
    ("không hoạt động", norm.STATUS_INACTIVE),
    ("kxd", norm.STATUS_UNKNOWN),
    ("KXĐ", norm.STATUS_UNKNOWN),
    ("không xác định", norm.STATUS_UNKNOWN),
    ("Dừng chờ KH", norm.STATUS_ON_HOLD),
    ("dừng chờ kế hoạch", norm.STATUS_ON_HOLD),
    ("thanh lý", norm.STATUS_DISPOSED),
    ("Đã thanh lý", norm.STATUS_DISPOSED),
])
def test_known_status_abbreviations_are_mapped(written, expected):
    assert norm.normalize_status(written) == expected


def test_the_d_stroke_survives_folding():
    """``Đ`` is precomposed, so a naive ASCII fold drops it entirely.

    ``KXĐ`` used to fold to ``kx`` and match nothing — every status written with
    a Đ was silently left unmapped.
    """
    assert norm._fold("KXĐ") == "kxd"
    assert norm._fold("KHĐ") == "khd"
    assert norm._fold("Đang hoạt động") == "dang hoat dong"


# ── Status: unknown values are kept, never defaulted ─────────────────────────

def test_an_unknown_status_is_kept_as_written():
    """The operator may report something the table does not know yet."""
    assert norm.normalize_status("Chờ phụ tùng") == "Chờ phụ tùng"


def test_an_unknown_status_is_only_tidied():
    assert norm.normalize_status("  Chờ   phụ tùng  ") == "Chờ phụ tùng"


def test_an_empty_status_stays_empty():
    """A blank must not become a default — the bot fills its own default."""
    assert norm.normalize_status("") == ""
    assert norm.normalize_status(None) == ""
    assert norm.normalize_status("   ") == ""


def test_status_normalisation_is_idempotent():
    once = norm.normalize_status("hdbt")
    assert norm.normalize_status(once) == once


# ── Workshop ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("written,expected", [
    ("ah3", "AH3"),
    ("AH3", "AH3"),
    ("Ah 3", "AH3"),
    ("AH 3", "AH3"),
    ("Xưởng AH3", "AH3"),
    ("PX AH3", "AH3"),
    ("la12", "LA12"),
    ("mt1", "MT1"),
    ("ns2", "NS2"),
    ("vt3", "VT3"),
])
def test_workshop_codes_are_canonicalised(written, expected):
    assert norm.normalize_workshop(written) == expected


def test_a_workshop_name_is_not_mangled():
    """Not every workshop is a code; a name must survive untouched."""
    assert norm.normalize_workshop("Tổ Bảo trì Miền Trung") == "Tổ Bảo trì Miền Trung"


def test_an_unknown_prefix_is_left_alone():
    """A prefix the table does not know must not be guessed at."""
    assert norm.normalize_workshop("zz9") == "zz9"


def test_an_empty_workshop_stays_empty():
    assert norm.normalize_workshop("") == ""
    assert norm.normalize_workshop(None) == ""


def test_workshop_normalisation_is_idempotent():
    once = norm.normalize_workshop("ah3")
    assert norm.normalize_workshop(once) == once


# ── Position ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("written,expected", [
    ("e18-19", "E18-19"),
    ("E18-19", "E18-19"),
    ("b3", "B3"),
    ("a 23", "A23"),
    ("c12", "C12"),
    ("f1", "F1"),
    ("A1/2", "A1-2"),
])
def test_positions_are_canonicalised(written, expected):
    assert norm.normalize_position(written) == expected


def test_a_position_note_is_upper_cased():
    assert norm.normalize_position("c12 (ah2)") == "C12 (AH2)"


def test_a_non_coordinate_position_is_kept():
    """The old plate's "RHT1 D10" is not a column coordinate; keep it readable."""
    assert norm.normalize_position("RHT1 D10") == "RHT1 D10"


def test_an_empty_position_stays_empty():
    assert norm.normalize_position("") == ""
    assert norm.normalize_position(None) == ""


# ── Whole-dict helper ────────────────────────────────────────────────────────

def test_normalize_label_fields_fixes_the_three_formatted_fields():
    kv = {
        "machine_name": "MÁY HÀN CO2",
        "Mã MMTB": "B22402379",
        "Model": "MIGMAG-503 ECO",
        "Xưởng": "ah3",
        "Vị trí": "e18-19",
        "status": "hdbt",
    }

    out = norm.normalize_label_fields(kv)

    assert out["Xưởng"] == "AH3"
    assert out["Vị trí"] == "E18-19"
    assert out["status"] == "Đang hoạt động"


def test_normalize_label_fields_never_touches_the_code_or_model():
    """A code is an identifier: "tidying" it would corrupt a real value."""
    kv = {"Mã MMTB": "b22402379", "Model": "migmag-503 eco"}

    out = norm.normalize_label_fields(kv)

    assert out["Mã MMTB"] == "b22402379"
    assert out["Model"] == "migmag-503 eco"


def test_normalize_label_fields_accepts_alternative_key_spellings():
    kv = {"xuong": "ah3", "vi tri": "e18-19", "trang thai": "kxđ"}

    out = norm.normalize_label_fields(kv)

    assert out["xuong"] == "AH3"
    assert out["vi tri"] == "E18-19"
    assert out["trang thai"] == "Không xác định"


def test_normalize_label_fields_handles_an_empty_dict():
    assert norm.normalize_label_fields({}) == {}
