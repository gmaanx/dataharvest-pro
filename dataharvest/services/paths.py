"""Predictable per-user application data paths and runtime environment detection."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def get_app_data_dir() -> Path:
    """Resolve per-user DataHarvest Pro storage directory (%LOCALAPPDATA%\\DataHarvestPro on Windows)."""
    override = os.environ.get("DATAHARVEST_HOME")
    if override:
        base = Path(override).expanduser().resolve()
    elif os.name == "nt":
        local_appdata = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local_appdata) / "DataHarvestPro"
    else:
        base = Path.home() / ".local" / "share" / "DataHarvestPro"

    base.mkdir(parents=True, exist_ok=True)
    return base


def get_default_db_path() -> Path:
    d = get_app_data_dir() / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d / "dataharvest.db"


def get_default_exports_dir() -> Path:
    d = get_app_data_dir() / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_default_logs_dir() -> Path:
    d = get_app_data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_credentials_vault_dir() -> Path:
    d = get_app_data_dir() / "credentials"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_presets_dir() -> Path:
    d = get_app_data_dir() / "presets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_user_settings_path() -> Path:
    return get_app_data_dir() / "user_settings.json"


def load_user_settings() -> dict[str, Any]:
    path = get_user_settings_path()
    defaults: dict[str, Any] = {
        "reduced_motion": False,
        "storage_dir": str(get_app_data_dir()),
        "default_export_format": "google_sheets",
        "global_max_concurrency": 32,
        "safe_rate_limit_rps": 15.0,
        "max_retries": 3,
        "min_free_disk_mb": 100.0,
        "credentials_file_path": "",
        "default_spreadsheet_id": "",
    }
    if not path.exists():
        return defaults
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            defaults.update(loaded)
    except Exception:
        pass
    return defaults


def save_user_settings(settings: dict[str, Any]) -> None:
    path = get_user_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Ensure raw private keys are never persisted in settings JSON
    safe_copy = {k: v for k, v in settings.items() if "private_key" not in k.lower() and "secret" not in k.lower()}
    path.write_text(json.dumps(safe_copy, indent=2, ensure_ascii=False), encoding="utf-8")
    cred_file = str(safe_copy.get("credentials_file_path") or "").strip()
    if cred_file and Path(cred_file).exists():
        os.environ["DATAHARVEST_SHEETS_CREDENTIALS_PATH"] = cred_file


def is_playwright_chromium_available() -> bool:
    """Return True if Playwright and a Chromium headless binary are installed locally."""
    try:
        import importlib.util

        if importlib.util.find_spec("playwright") is None:
            return False
        ms_pw = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or (Path.home() / "AppData" / "Local" / "ms-playwright"))
        if ms_pw.exists() and any(ms_pw.glob("chromium*")):
            return True
        linux_pw = Path.home() / ".cache" / "ms-playwright"
        if linux_pw.exists() and any(linux_pw.glob("chromium*")):
            return True
        return False
    except Exception:
        return False
