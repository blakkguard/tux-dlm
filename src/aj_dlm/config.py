"""Small XDG-aware settings and download-state store."""

from __future__ import annotations

import json
import shutil
import os
from pathlib import Path
from typing import Any


APP_NAME = "tux-dlm"
LEGACY_APP_NAME = "aj-dlm"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / APP_NAME
SETTINGS_FILE = CONFIG_DIR / "settings.json"
DOWNLOADS_FILE = DATA_DIR / "downloads.json"
ACTIVE_TAB_FILE = DATA_DIR / "active-tab.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "system",
    "confirm_browser_downloads": True,
    "completion_notifications": True,
    "close_to_tray": False,
    "download_directory": str(Path.home() / "Downloads"),
    "aria2_port": 16800,
    "extension_port": 56900,
}


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def migrate_legacy_state() -> None:
    """Copy aj-dlm preferences and task state into the renamed app directory."""
    home = Path.home()
    for base in (
        Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")),
        Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")),
    ):
        legacy = base / LEGACY_APP_NAME
        current = base / APP_NAME
        if not legacy.is_dir():
            continue
        try:
            current.mkdir(parents=True, exist_ok=True)
            for item in legacy.iterdir():
                destination = current / item.name
                if destination.exists():
                    continue
                if item.is_dir():
                    shutil.copytree(item, destination, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, destination)
        except OSError:
            # Keep the original files intact; the app can still start with defaults.
            continue


def load_settings() -> dict[str, Any]:
    """Load saved preferences on top of the current defaults."""
    migrate_legacy_state()
    settings = dict(DEFAULT_SETTINGS)
    loaded = _read_json(SETTINGS_FILE, {})
    if isinstance(loaded, dict):
        settings.update(loaded)
    return settings


def save_settings(settings: dict[str, Any]) -> None:
    """Persist preferences in the user's XDG configuration directory."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def load_active_browser_url() -> str:
    """Return the last HTTP(S) tab URL reported by Firefox, if available."""
    value = _read_json(ACTIVE_TAB_FILE, {})
    url = value.get("url", "") if isinstance(value, dict) else ""
    return url if isinstance(url, str) and url.startswith(("http://", "https://")) else ""


def save_active_browser_url(url: str) -> None:
    """Persist a browser tab URL for the Media Downloader shortcut."""
    if not url.startswith(("http://", "https://")):
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = ACTIVE_TAB_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps({"url": url}), encoding="utf-8")
    temporary.replace(ACTIVE_TAB_FILE)


def load_downloads() -> list[dict[str, Any]]:
    """Load saved download rows and migrate paths from the former app name."""
    migrate_legacy_state()
    value = _read_json(DOWNLOADS_FILE, [])
    if not isinstance(value, list):
        return []
    legacy_data = DATA_DIR.parent / LEGACY_APP_NAME
    changed = False
    for record in value:
        if not isinstance(record, dict):
            continue
        for key in ("metadata_directory", "torrent_metadata_path"):
            raw_path = str(record.get(key, ""))
            if not raw_path:
                continue
            try:
                relative = Path(raw_path).relative_to(legacy_data)
            except ValueError:
                continue
            record[key] = str(DATA_DIR / relative)
            changed = True
    if changed:
        save_downloads(value)
    return value


def save_downloads(downloads: list[dict[str, Any]]) -> None:
    """Persist download rows in the user's XDG data directory."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOADS_FILE.write_text(json.dumps(downloads, indent=2), encoding="utf-8")
