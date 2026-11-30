"""Validate render.yaml against Render's official Blueprint JSON Schema.

    .venv\\Scripts\\python.exe scratch/validate_render_yaml.py

Render's dashboard uses the same schema (SchemaStore), so a pass here means the
"must be from group or have a key and value" class of errors is gone.
"""
import json
import sys
import urllib.request
from pathlib import Path

import jsonschema
import yaml

SCHEMA_URL = "https://render.com/schema/render.yaml.json"
ROOT = Path(__file__).resolve().parent.parent


def fetch_schema() -> dict:
    with urllib.request.urlopen(SCHEMA_URL, timeout=30) as resp:
        return json.load(resp)


def main() -> int:
    doc = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))

    try:
        schema = fetch_schema()
        print(f"Validating against {SCHEMA_URL}")
    except Exception as exc:
        print(f"[WARN] Could not download schema ({exc}); doing structural checks only.")
        schema = None

    failures = 0

    if schema is not None:
        validator = jsonschema.Draft7Validator(schema)
        errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
        if errors:
            failures = len(errors)
            for err in errors:
                path = " / ".join(str(p) for p in err.absolute_path) or "<root>"
                print(f"[SCHEMA ERROR] {path}: {err.message}")
        else:
            print("[OK] Schema validation passed")

    # --- Extra guard for the exact error Render reported -------------------
    for si, svc in enumerate(doc.get("services", [])):
        for ei, ev in enumerate(svc.get("envVars", []) or []):
            has_value = "value" in ev or "generateValue" in ev
            has_source = any(
                k in ev for k in ("fromGroup", "fromDatabase", "fromService")
            )
            if not has_value and not has_source:
                # sync:false means "ask me in the Dashboard" -> Render accepts it
                # only when sync is explicitly false.
                if ev.get("sync") is not False:
                    failures += 1
                    print(
                        f"[ENV ERROR] services[{si}].envVars[{ei}] "
                        f"({ev.get('key')}) has no value/fromGroup and sync is not "
                        f"false -> {svc.get('name')}"
                    )
        for key in ("name", "type", "runtime", "startCommand"):
            if not svc.get(key):
                failures += 1
                print(f"[SERVICE ERROR] services[{si}] missing '{key}'")

    for gi, grp in enumerate(doc.get("envVarGroups", []) or []):
        if not grp.get("name"):
            failures += 1
            print(f"[GROUP ERROR] envVarGroups[{gi}] missing 'name'")

    names = [s.get("name") for s in doc.get("services", [])]
    duplicates = {n for n in names if names.count(n) > 1}
    if duplicates:
        failures += len(duplicates)
        print(f"[DUPLICATE SERVICE] {sorted(duplicates)}")

    # --- Cross-service contract checks (runtime failures, not schema ones) ---
    #
    # 1. The bot forwards photos to API_BASE_URL. Free web services cannot
    #    RECEIVE private-network traffic (render.com/docs/free), so an internal
    #    "http://<service>:<port>" value only fails after deploy, with
    #    ConnectError on every photo. A bare docker-style hostname (no dot in the
    #    host part) is the same mistake.
    # 2. GEMINI_MODEL_n must be identical on both services AND match initbot's
    #    fallback; otherwise a key-less engine advertises a model the backend
    #    does not serve.
    #
    # Example: .venv\\Scripts\\python.exe scratch/validate_render_yaml.py
    def env_map(svc):
        return {(ev.get("key") or ""): ev.get("value") for ev in (svc.get("envVars") or [])}

    for si, svc in enumerate(doc.get("services", [])):
        env = env_map(svc)
        base = env.get("API_BASE_URL")
        if base:
            host = base.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0]
            internal = "." not in host
            targets_free = any(
                svc.get("plan") == "free" for svc in doc.get("services", [])
            )
            if internal and targets_free:
                failures += 1
                print(
                    f"[ENV ERROR] services[{si}] ({svc.get('name')}) API_BASE_URL="
                    f"{base} points at the private network, but a Free web service "
                    f"cannot receive private traffic -> use "
                    f"https://<service-name>.onrender.com"
                )
        if svc.get("plan") == "free" and svc.get("type") != "web":
            failures += 1
            print(
                f"[PLAN ERROR] services[{si}] ({svc.get('name')}) plan 'free' is only "
                f"available for 'web' services, got '{svc.get('type')}'"
            )

    # GEMINI_MODEL parity, using initbot.py's own defaults as the source of truth.
    import re

    init_src = (ROOT / "initbot.py").read_text(encoding="utf-8")
    defaults = dict(
        re.findall(
            r'^(GEMINI_MODEL(?:_[2-5])?)\s*=\s*os\.getenv\(\s*"[^"]+"\s*,\s*"([^"]+)"',
            init_src,
            re.MULTILINE,
        )
    )
    if defaults:
        per_service = {
            s.get("name"): env_map(s) for s in doc.get("services", []) if env_map(s)
        }
        for model_key, fallback in defaults.items():
            pinned = {
                name: env[model_key]
                for name, env in per_service.items()
                if env.get(model_key)
            }
            if len(set(pinned.values())) > 1:
                failures += 1
                print(f"[MODEL ERROR] {model_key} differs per service: {pinned}")
            elif pinned and fallback not in pinned.values():
                print(
                    f"[WARN] {model_key}={set(pinned.values())} overrides initbot "
                    f"default '{fallback}' (OK if intentional and identical everywhere)"
                )

    print(f"Services: {names}")
    print(f"Env groups: {[g.get('name') for g in doc.get('envVarGroups', []) or []]}")

    if failures:
        print(f"\n{failures} problem(s) found")
        return 1
    print("\nPASS render.yaml is deployable")
    return 0


if __name__ == "__main__":
    sys.exit(main())
