"""Persistent per-user settings backed by workshops.json."""

import json
import logging
import os
from typing import Optional

from telegram.ext import ContextTypes

from bot.config import (
    PROJECT_ROOT,
    WORKSHOP_FILE,
    _SETTINGS_PATH,
    _SETTINGS_VOLUME_MANAGED,
)


class _SettingsBootstrapped:
    """One-shot guard so the seed copy runs at most once per process."""

    done = False


def _bootstrap_settings_file() -> None:
    """Seed ``_SETTINGS_PATH`` with the repo snapshot if it does not exist yet.

    Runs once. Only matters when ``BOT_DATA_DIR`` points at a persistent disk:
    the committed ``workshops.json`` is copied in so existing operators keep
    their defaults after the first deploy.
    """
    if _SettingsBootstrapped.done:
        return
    _SettingsBootstrapped.done = True

    if os.path.exists(_SETTINGS_PATH):
        return
    if not _SETTINGS_VOLUME_MANAGED:
        return

    seed = os.path.join(PROJECT_ROOT, WORKSHOP_FILE)
    try:
        os.makedirs(os.path.dirname(_SETTINGS_PATH), exist_ok=True)
        if os.path.exists(seed):
            with open(seed, "r", encoding="utf-8") as src, \
                    open(_SETTINGS_PATH, "w", encoding="utf-8") as dst:
                dst.write(src.read())
            logging.info(f"[SETTINGS] Seeded {_SETTINGS_PATH} from repo snapshot.")
        else:
            with open(_SETTINGS_PATH, "w", encoding="utf-8") as dst:
                dst.write("{}")
            logging.warning(f"[SETTINGS] No seed file found; created empty {_SETTINGS_PATH}.")
    except Exception as e:
        logging.error(f"[SETTINGS] Could not bootstrap {_SETTINGS_PATH}: {e}")


def _load_settings() -> dict:
    _bootstrap_settings_file()
    if os.path.exists(_SETTINGS_PATH):
        try:
            with open(_SETTINGS_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error reading {_SETTINGS_PATH}: {e}")
    return {}


def _save_settings(data: dict):
    """Write settings atomically: temp file + os.replace avoids truncating the
    store when the target directory is missing (container deploys) or the
    process dies mid-write.
    """
    tmp_path = f"{_SETTINGS_PATH}.tmp"
    try:
        _bootstrap_settings_file()
        parent = os.path.dirname(_SETTINGS_PATH)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, _SETTINGS_PATH)
    except Exception as e:
        logging.error(f"Error writing to {_SETTINGS_PATH}: {e}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


# ── Workshop (Xưởng) ──────────────────────────
def save_user_workshop(user_id: int, workshop: str, context: Optional[ContextTypes.DEFAULT_TYPE] = None):
    data = _load_settings()
    data[str(user_id)] = workshop
    _save_settings(data)
    if context is not None:
        context.user_data["workshop"] = workshop


def get_user_workshop(user_id: int) -> str:
    return _load_settings().get(str(user_id), "")


# ── Location (Vị trí) ─────────────────────────
def save_user_location(user_id: int, location: str, context: Optional[ContextTypes.DEFAULT_TYPE] = None):
    data = _load_settings()
    data[f"loc_{user_id}"] = location
    _save_settings(data)
    if context is not None:
        context.user_data["current_position"] = location


def get_user_location(user_id: int) -> str:
    return _load_settings().get(f"loc_{user_id}", "")


# ── Configuration flow settings helper ───────
def save_user_config(user_id: int, factory: str, workshop: str, position: str, context: ContextTypes.DEFAULT_TYPE):
    data = _load_settings()
    data[f"fac_{user_id}"] = factory
    data[str(user_id)] = workshop
    data[f"loc_{user_id}"] = position
    _save_settings(data)

    context.user_data["factory"] = factory
    context.user_data["workshop"] = workshop
    context.user_data["current_position"] = position


def load_user_config(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    """Loads configured factory, workshop and location into context.user_data if missing."""
    if "workshop" not in context.user_data or "current_position" not in context.user_data:
        data = _load_settings()
        context.user_data["factory"] = data.get(f"fac_{user_id}", "")
        context.user_data["workshop"] = data.get(str(user_id), "")
        context.user_data["current_position"] = data.get(f"loc_{user_id}", "")
