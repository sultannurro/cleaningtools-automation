"""
msr_profiles.py — Save/Load configuration profiles for Multi-Source Reconciler.

Profiles are stored as JSON files in data/msr_profiles/.
Each profile saves all the UI settings (column mappings, modes, fill rules)
so users don't need to reconfigure every month.
"""

import json
import os
import re
from datetime import datetime

PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "msr_profiles")


def _ensure_dir():
    os.makedirs(PROFILE_DIR, exist_ok=True)


def _safe_filename(name: str) -> str:
    """Convert profile name to a safe filename."""
    clean = re.sub(r'[^\w\s\-]', '', name).strip()
    clean = re.sub(r'\s+', '_', clean)
    return clean[:80] or "unnamed"


def list_profiles() -> list[dict]:
    """Return list of {'name': ..., 'filename': ..., 'updated_at': ...} sorted by most recent."""
    _ensure_dir()
    profiles = []
    for fn in os.listdir(PROFILE_DIR):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(PROFILE_DIR, fn), "r", encoding="utf-8") as f:
                    data = json.load(f)
                profiles.append({
                    "name": data.get("name", fn.replace(".json", "")),
                    "filename": fn,
                    "updated_at": data.get("updated_at", ""),
                })
            except (json.JSONDecodeError, OSError):
                continue
    profiles.sort(key=lambda x: x["updated_at"], reverse=True)
    return profiles


def save_profile(name: str, config: dict) -> str:
    """Save a profile. Returns the filename."""
    _ensure_dir()
    fn = _safe_filename(name) + ".json"
    data = {
        "name": name,
        "updated_at": datetime.now().isoformat(),
        "config": config,
    }
    path = os.path.join(PROFILE_DIR, fn)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return fn


def load_profile(filename: str) -> dict | None:
    """Load a profile by filename. Returns the config dict, or None."""
    path = os.path.join(PROFILE_DIR, filename)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("config", {})
    except (json.JSONDecodeError, OSError):
        return None


def delete_profile(filename: str) -> bool:
    """Delete a profile. Returns True if successful."""
    path = os.path.join(PROFILE_DIR, filename)
    try:
        os.remove(path)
        return True
    except OSError:
        return False
