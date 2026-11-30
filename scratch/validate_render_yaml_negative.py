"""Negative test for scratch/validate_render_yaml.py.

Feeds a deliberately broken copy of render.yaml to the cross-service checks and
asserts they FAIL. Never touches the real render.yaml.

    .venv\\Scripts\\python.exe scratch/validate_render_yaml_negative.py
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VALIDATOR = ROOT / "scratch" / "validate_render_yaml.py"
ORIGINAL = (ROOT / "render.yaml").read_text(encoding="utf-8")

CASES = {
    "private-network API_BASE_URL": (
        "value: https://equipment-ocr-api.onrender.com",
        "value: http://equipment-ocr-api:8000",
        "private network",
    ),
    "model drift between services": (
        '      - key: GEMINI_MODEL\n        value: "gemini-3.5-flash-lite"\n      - key: GEMINI_MODEL_2\n        value: "gemini-3.6-flash"',
        '      - key: GEMINI_MODEL\n        value: "gemini-3.5-flash-lite"\n      - key: GEMINI_MODEL_2\n        value: "gemini-3.5-flash-lite"',
        "MODEL ERROR",
    ),
    "free plan on a non-web service": (
        "  - type: web\n    name: equipment-ocr-bot",
        "  - type: worker\n    name: equipment-ocr-bot",
        "PLAN ERROR",
    ),
}


def run(doc_text: str) -> subprocess.CompletedProcess:
    tmp = Path(tempfile.mkdtemp())
    try:
        # The validator reads <repo>/render.yaml, so mirror the layout.
        (tmp / "scratch").mkdir()
        shutil.copy(VALIDATOR, tmp / "scratch" / "validate_render_yaml.py")
        shutil.copy(ROOT / "initbot.py", tmp / "initbot.py")
        (tmp / "render.yaml").write_text(doc_text, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(tmp / "scratch" / "validate_render_yaml.py")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    failures = 0

    base = run(ORIGINAL)
    ok = base.returncode == 0 and "PASS" in base.stdout
    print(f"{'PASS' if ok else 'FAIL'}  clean render.yaml is accepted")
    failures += 0 if ok else 1

    for label, (needle, replacement, expect) in CASES.items():
        if needle not in ORIGINAL:
            print(f"FAIL  case '{label}': anchor text not found in render.yaml")
            failures += 1
            continue
        broken = ORIGINAL.replace(needle, replacement, 1)
        out = run(broken)
        ok = out.returncode != 0 and expect in out.stdout
        print(f"{'PASS' if ok else 'FAIL'}  case '{label}' -> expects {expect!r}")
        if not ok:
            failures += 1
            print("        " + out.stdout.replace("\n", "\n        "))

    print(f"\n{'PASS' if not failures else f'{failures} problem(s)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
