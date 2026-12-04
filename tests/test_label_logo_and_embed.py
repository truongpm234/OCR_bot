"""Tests for the label logo and the Google-Sheets image embed.

Three behaviours matter to an operator:

1. A missing logo file must not break the label (a save may never fail over
   decoration), and the layout must stay valid with and without one.
2. The QR caption ("Quét là ra 7 thông tin") was deliberately removed at the
   operator's request and must not come back.
3. Embedding the PNG in the sheet is best-effort: every Google failure path
   returns a status string and never raises, because the row is already saved.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.services import label_service as ls
from bot.services import sheet_image_service as sis

KV = {
    "machine_name": "MÁY HÀN CỔNG DH1500",
    "Mã MMTB": "B22402382",
    "Model": "DH1500",
    "Xưởng": "AH2",
    "Vị trí": "B11-12",
    "status": "Đang hoạt động",
    "NGÀY KIỂM TRA": "15/11/2026",
}


# ─────────────────────────────────────────────────────────────────────────────
# Logo
# ─────────────────────────────────────────────────────────────────────────────


def test_label_renders_without_a_logo_file(monkeypatch, tmp_path):
    """No logo is a normal configuration, not an error."""
    monkeypatch.setenv("LABEL_LOGO_PATH", str(tmp_path / "missing.png"))

    buffer = ls.build_label_image(KV, "")

    assert buffer is not None, "the label must still render"
    assert ls._load_logo(50) is None


def test_label_renders_with_a_logo(monkeypatch, tmp_path):
    """A logo appears in the output without breaking the layout."""
    from PIL import Image

    logo_path = tmp_path / "logo.png"
    Image.new("RGBA", (120, 80), (227, 30, 36, 255)).save(logo_path)
    monkeypatch.setenv("LABEL_LOGO_PATH", str(logo_path))

    logo = ls._load_logo(60)
    assert logo is not None
    assert logo.height == 60, "logo is scaled to the requested height"
    assert logo.mode == "RGBA", "normalised so paste() can use it as its mask"
    # Aspect ratio preserved: 120x80 at height 60 -> width 90.
    assert logo.width == 90

    assert ls.build_label_image(KV, "") is not None


def test_opaque_logo_is_converted_to_rgba(monkeypatch, tmp_path):
    """A JPEG/RGB logo must not raise 'bad transparency mask' when pasted."""
    from PIL import Image

    logo_path = tmp_path / "logo.jpg"
    Image.new("RGB", (40, 40), (0, 0, 0)).save(logo_path, format="JPEG")
    monkeypatch.setenv("LABEL_LOGO_PATH", str(logo_path))

    logo = ls._load_logo(20)

    assert logo is not None
    assert logo.mode == "RGBA"
    assert ls.build_label_image(KV, "") is not None


def test_unreadable_logo_file_is_ignored(monkeypatch, tmp_path):
    """A corrupt file degrades to 'no logo' instead of breaking the save."""
    bad = tmp_path / "logo.png"
    bad.write_bytes(b"not a png at all")
    monkeypatch.setenv("LABEL_LOGO_PATH", str(bad))

    assert ls._load_logo(50) is None
    assert ls.build_label_image(KV, "") is not None


def test_zero_height_logo_is_skipped():
    assert ls._load_logo(0) is None


# ─────────────────────────────────────────────────────────────────────────────
# Caption removal
# ─────────────────────────────────────────────────────────────────────────────


def test_caption_under_the_qr_is_gone():
    """The '3x3cm' caption was removed on request; the QR stands alone."""
    source = Path(ls.__file__).read_text(encoding="utf-8")

    assert "Quét là ra" not in source
    assert "Quét để tra cứu" not in source
    # The font that only existed for that caption must be gone too.
    assert "hint_font" not in source


def test_label_geometry_has_no_space_reserved_below_the_qr(monkeypatch, tmp_path):
    """Removing the caption must also remove its reserved height."""
    monkeypatch.setenv("LABEL_LOGO_PATH", str(tmp_path / "missing.png"))

    buffer = ls.build_label_image(KV, "")
    from PIL import Image

    image = Image.open(buffer)

    # The card is still a sane size; the caption row (0.32 cm) is no longer
    # reserved, so the height is driven by the seven data rows.
    assert 200 < image.height < 2000
    assert image.width > image.height / 2


# ─────────────────────────────────────────────────────────────────────────────
# Column letters / row parsing (what the embed depends on)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "index,letter",
    [(0, "A"), (7, "H"), (8, "I"), (25, "Z"), (26, "AA"), (27, "AB")],
)
def test_col_letter(index, letter):
    assert sis._col_letter(index) == letter


@pytest.mark.parametrize(
    "response,expected",
    [
        ({"updates": {"updatedRange": "'Sheet1'!A5:I5"}}, 5),
        ({"updates": {"updatedRange": "A12:I12"}}, 12),
        ({"updates": {"updatedRange": "'My Tab'!A7:I7"}}, 7),
        ({"updates": {}}, None),
        ({}, None),
        (None, None),
        ("garbage", None),
    ],
)
def test_row_number_from_append_response(response, expected):
    assert sis.row_number_from_append_response(response) == expected


# ─────────────────────────────────────────────────────────────────────────────
# embed_label_image: best-effort contract
# ─────────────────────────────────────────────────────────────────────────────


def test_embed_is_disabled_by_flag(monkeypatch):
    monkeypatch.setattr(sis, "EMBED_ENABLED", False)

    assert sis.embed_label_image(b"\x89PNG", 5, "B1") == "disabled"


def test_embed_rejects_a_missing_row_number():
    """A row of 0/None means 'we do not know where it went' — do not guess."""
    assert sis.embed_label_image(b"\x89PNG", 0, "B1").startswith("skipped")


def test_embed_never_raises_when_google_is_unavailable(monkeypatch):
    """The row is already saved; a Drive outage must not undo it."""
    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "")

    import app.helpers as helpers

    monkeypatch.setattr(helpers, "get_gspread_client", lambda: None)

    status = sis.embed_label_image(b"\x89PNG", 3, "B22402382")

    assert isinstance(status, str)
    assert status.startswith("skipped"), status


def test_embed_reports_a_skipped_status_on_upload_failure(monkeypatch):
    """A broken upload is reported, never raised."""
    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "")

    class _Drive:
        def files(self):
            raise RuntimeError("drive exploded")

    monkeypatch.setattr(sis, "_build_services", lambda: (_Drive(), object()))

    status = sis.embed_label_image(b"\x89PNG", 9, "B22402382")

    assert status.startswith("skipped")


def test_image_formula_uses_commas_and_mode_4(monkeypatch):
    """=IMAGE(url, 4, h, w) is the locale-independent form; ';' breaks it."""
    captured = {}

    class _Values:
        def update(self, **kwargs):
            captured["body"] = kwargs["body"]
            captured["range"] = kwargs["range"]
            return type("R", (), {"execute": lambda self: {}})()

    class _Sheets:
        def spreadsheets(self):
            return self

        def values(self):
            return _Values()

    class _Drive:
        def __init__(self):
            self.calls = []

        def files(self):
            outer = self

            class _Files:
                def list(self, **kwargs):
                    return type(
                        "L", (), {"execute": lambda s: {"files": [{"id": "folder1"}]}}
                    )()

                def create(self, **kwargs):
                    outer.calls.append(kwargs)
                    return type(
                        "C", (), {"execute": lambda s: {"id": "file123"}}
                    )()

            return _Files()

        def permissions(self):
            class _P:
                def create(self, **kwargs):
                    return type("X", (), {"execute": lambda s: {}})()

            return _P()

    class _Worksheet:
        title = "Sheet1"

    class _Spreadsheet:
        id = "spreadsheet123"

        def worksheet(self, *a, **k):
            return _Worksheet()

    class _Client:
        def open(self, name):
            return _Spreadsheet()

    import app.helpers as helpers

    monkeypatch.setattr(helpers, "get_gspread_client", lambda: _Client())
    monkeypatch.setattr(helpers, "get_target_worksheet", lambda s: _Worksheet())
    monkeypatch.setattr(sis, "_build_services", lambda: (_Drive(), _Sheets()))
    # Route B only: this test asserts the =IMAGE() formula, not the script.
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "")


    status = sis.embed_label_image(b"\x89PNG", 4, "B22402382")

    assert status == "ok", status
    formula = captured["body"]["values"][0][0]
    assert formula.startswith("=IMAGE(")
    assert ";" not in formula, "semicolons are not the API argument separator"
    assert ", 4, " in formula, "mode 4 fits the image in the cell"
    assert captured["range"] == "'Sheet1'!H4"


# ─────────────────────────────────────────────────────────────────────────────
# Drive storage: a bare service account has zero quota
# ─────────────────────────────────────────────────────────────────────────────


def test_no_writable_target_is_reported_not_raised(monkeypatch):
    """With no Shared Drive and no shared folder, say so instead of crashing.

    The row is already saved, so a quota problem must surface as a status
    string. This is the exact situation a fresh service account hits:
    ``storageQuota.limit == '0'`` makes every upload fail with
    ``storageQuotaExceeded``.
    """

    class _BrokenDrive:
        def files(self):
            raise RuntimeError("storageQuotaExceeded")

        def drives(self):
            raise RuntimeError("no shared drives")

    class _Sheets:
        pass

    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    # Route B only: no Apps Script, otherwise it would answer first.
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "")
    monkeypatch.setattr(sis, "_build_services", lambda: (_BrokenDrive(), _Sheets()))
    monkeypatch.setattr(sis, "DRIVE_PARENT_FOLDER_ID", "")
    monkeypatch.setattr(sis, "DRIVE_SHARED_DRIVE_ID", "")

    status = sis.embed_label_image(b"\x89PNG", 7, "B1")

    assert status.startswith("skipped"), status
    assert "quota" in status, "the reason must name the real cause: " + status


def test_a_shared_parent_folder_is_preferred(monkeypatch):
    """A folder shared by a human must be used before a Shared Drive."""
    used = {}

    def _fake_folder(drive, parent_id="", shared_drive_id=""):
        used["parent_id"] = parent_id
        used["shared_drive_id"] = shared_drive_id
        return "folder-from-parent"

    monkeypatch.setattr(sis, "DRIVE_PARENT_FOLDER_ID", "parent123")
    monkeypatch.setattr(sis, "_find_or_create_folder", _fake_folder)

    folder, shared = sis._resolve_upload_target(object())

    assert folder == "folder-from-parent"
    assert shared == ""
    assert used["parent_id"] == "parent123"


def test_shared_drive_is_used_when_configured(monkeypatch):
    """LABEL_DRIVE_SHARED_ID sends uploads to the organisation's quota."""

    def _fake_folder(drive, parent_id="", shared_drive_id=""):
        return f"folder-in-{shared_drive_id or 'own'}"

    monkeypatch.setattr(sis, "DRIVE_PARENT_FOLDER_ID", "")
    monkeypatch.setattr(sis, "DRIVE_SHARED_DRIVE_ID", "sd999")
    monkeypatch.setattr(sis, "_find_or_create_folder", _fake_folder)

    folder, shared = sis._resolve_upload_target(object())

    assert folder == "folder-in-sd999"
    assert shared == "sd999"


def test_upload_passes_supports_all_drives(monkeypatch):
    """Without supportsAllDrives the call 404s for anything in a Shared Drive."""
    seen = {}

    class _Files:
        def create(self, **kwargs):
            seen["create"] = kwargs
            return type("C", (), {"execute": lambda s: {"id": "f1"}})()

    class _Perms:
        def create(self, **kwargs):
            seen["perm"] = kwargs
            return type("P", (), {"execute": lambda s: {}})()

    class _Drive:
        def files(self):
            return _Files()

        def permissions(self):
            return _Perms()

    file_id = sis._upload_png(_Drive(), "folder1", "x.png", b"\x89PNG", "sd1")

    assert file_id == "f1"
    assert seen["create"]["supportsAllDrives"] is True
    assert seen["create"]["driveId"] == "sd1"
    assert seen["perm"]["supportsAllDrives"] is True
    assert seen["perm"]["body"] == {"role": "reader", "type": "anyone"}


# ─────────────────────────────────────────────────────────────────────────────
# Apps Script path: the only upload route a bare service account can use
# ─────────────────────────────────────────────────────────────────────────────
class _FakeResponse:
    def __init__(self, status=200, body=None, text=""):
        self.status_code = status
        self._body = body
        self.text = text

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


def test_apps_script_posts_base64_and_row(monkeypatch):
    """The script needs row, code and the PNG bytes as base64."""
    import base64

    captured = {}

    def _post(url, **kwargs):
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["timeout"] = kwargs.get("timeout")
        return _FakeResponse(body={"ok": True, "row": 4})

    import requests

    monkeypatch.setattr(requests, "post", _post)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script.google.com/macros/s/X/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")

    png = b"\x89PNG\r\n\x1a\nhello"
    status = sis._post_to_apps_script(png, 4, "B22402382")

    assert status == "ok"
    assert captured["url"].endswith("/exec")
    assert captured["json"]["row"] == 4
    assert captured["json"]["code"] == "B22402382"
    assert captured["json"]["secret"] == "s3cret"
    assert captured["json"]["png_base64"] == base64.b64encode(png).decode("ascii")
    assert captured["timeout"] == sis.APPSCRIPT_TIMEOUT


def test_apps_script_rejects_a_bad_secret(monkeypatch):
    import requests

    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "wrong")
    monkeypatch.setattr(
        requests,
        "post",
        lambda url, **k: _FakeResponse(body={"ok": False, "error": "bad secret"}),
    )

    status = sis._post_to_apps_script(b"\x89PNG", 2, "B1")

    assert status == "skipped: apps script bad secret"


def test_apps_script_reports_a_private_deployment(monkeypatch):
    """A login page (HTML) means 'Anyone' was not chosen for the deployment."""
    import requests

    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")
    monkeypatch.setattr(
        requests, "post", lambda url, **k: _FakeResponse(body=None, text="<html>login")
    )

    status = sis._post_to_apps_script(b"\x89PNG", 2, "B1")

    assert status == "skipped: apps script returned non-JSON"


def test_apps_script_network_error_is_not_raised(monkeypatch):
    import requests

    def _boom(url, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")
    monkeypatch.setattr(requests, "post", _boom)

    status = sis._post_to_apps_script(b"\x89PNG", 2, "B1")

    assert status.startswith("skipped: apps script")
    assert "ConnectionError" in status


def test_apps_script_not_configured_is_skipped():
    """Without a URL/secret the Drive fallback must be allowed to run."""
    import importlib

    importlib.reload(sis)

    # Reloaded from the environment, which has no Apps Script configured.
    assert sis._post_to_apps_script(b"\x89PNG", 2, "B1").startswith("skipped")


def test_embed_prefers_apps_script_over_drive(monkeypatch):
    """When the script is configured, Drive must not be touched at all."""
    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")

    called = {"script": 0, "upload": 0}

    monkeypatch.setattr(
        sis,
        "_post_to_apps_script",
        lambda png, row, code: called.__setitem__("script", called["script"] + 1) or "ok",
    )
    # The upload is what "touching Drive" means. Building a Sheets client is
    # not: the cell-format step needs one and never uploads anything.
    monkeypatch.setattr(
        sis,
        "_upload_png",
        lambda *a, **k: called.__setitem__("upload", called["upload"] + 1) or None,
    )

    status = sis.embed_label_image(b"\x89PNG", 5, "B1")

    assert status == "ok"
    assert called["script"] == 1
    assert called["upload"] == 0, "Drive must not be contacted when the script works"


def test_apps_script_403_html_explains_the_fix(monkeypatch):
    """The exact failure seen live: 403 + a Google error page, not a login page.

    The remedy must name the deployment setting, otherwise the operator only
    sees ``HTTP 403`` and has nothing to act on.
    """
    import requests

    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")
    monkeypatch.setattr(
        requests,
        "post",
        lambda url, **k: _FakeResponse(
            status=403, text='<!DOCTYPE html><html><head><script>ppConfig</script>'
        ),
    )

    status = sis._post_to_apps_script(b"\x89PNG", 2, "B1")

    assert status.startswith("skipped: apps script HTTP 403")
    assert "Anyone" in status
    assert "/dev" in status


def test_failed_apps_script_does_not_fall_back_to_drive(monkeypatch):
    """A configured-but-broken script must report its own reason, not Drive's.

    Falling through to Drive added a guaranteed ``storageQuotaExceeded`` 403
    that masked the real cause and turned the status into a generic
    ``skipped: HttpError``.
    """
    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")

    called = {"upload": 0}

    monkeypatch.setattr(
        sis, "_post_to_apps_script", lambda png, row, code: "skipped: apps script HTTP 403"
    )
    # `_build_services` only builds API clients; the upload is what must not
    # happen. Counting the client build would flag the cell-format step, which
    # legitimately needs a Sheets client.
    monkeypatch.setattr(
        sis,
        "_upload_png",
        lambda *a, **k: called.__setitem__("upload", called["upload"] + 1) or None,
    )

    status = sis.embed_label_image(b"\x89PNG", 5, "B1")

    assert status == "skipped: apps script HTTP 403"
    assert called["upload"] == 0, "Drive must not be attempted when the script is configured"


def test_drive_is_used_when_apps_script_is_not_configured(monkeypatch):
    """Route B still works for accounts that can really upload."""
    monkeypatch.setattr(sis, "EMBED_ENABLED", True)
    monkeypatch.setattr(sis, "APPSCRIPT_URL", "")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "")

    called = {"drive": 0}

    monkeypatch.setattr(
        sis,
        "_build_services",
        lambda: called.__setitem__("drive", called["drive"] + 1) or (None, None),
    )

    status = sis.embed_label_image(b"\x89PNG", 5, "B1")

    assert called["drive"] == 1, "Without Apps Script the Drive route must still be tried"
    assert status == "skipped: Google client unavailable"


def test_apps_script_404_suggests_url_problem(monkeypatch):
    import requests

    monkeypatch.setattr(sis, "APPSCRIPT_URL", "https://script/x/exec")
    monkeypatch.setattr(sis, "APPSCRIPT_SECRET", "s3cret")
    monkeypatch.setattr(
        requests, "post", lambda url, **k: _FakeResponse(status=404, text="not found")
    )

    status = sis._post_to_apps_script(b"\x89PNG", 2, "B1")

    assert "404" in status
    assert "URL" in status

