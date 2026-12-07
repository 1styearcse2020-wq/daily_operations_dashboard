"""Admin settings that apply to every user (Settings page, Admin only).

Stored in config/app_settings.yaml, so a choice survives restarts and is shared
by every app process. The file is re-read when it changes, so a save shows for
everyone on their next click. It is not part of the config stamp in
src/dashboard_cache.py: saving a setting does not reload the data.

Settings:
  navigation.hidden_pages  pages removed from the left navigation for everyone
                           (admins too). A hidden page cannot be opened by link
                           either. The Settings page itself can never be hidden.
"""
from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.config import PROJECT_ROOT, ConfigError, _read_yaml

SETTINGS_FILE = PROJECT_ROOT / "config" / "app_settings.yaml"
SETTINGS_PAGE = "settings"
ALWAYS_SHOWN = frozenset({SETTINGS_PAGE})

HEADER = """\
# Admin settings, changed on the Settings page (Admin only). This file is rewritten
# when an admin saves; edits by hand apply on the next click.
#
# navigation.hidden_pages: pages removed from the left navigation for every user,
#   admins included. A hidden page cannot be opened from a link either. Role
#   permissions (config/roles.yaml) still apply to the pages that are shown.
#   Page keys: overview, order_status, db_monitoring, detailed_data, source_health,
#   report_breakdown, nokia_live, nokia_jobs_v2, nokia_jobs, system_highlights, user_management,
#   and any screen key from config/layout.yaml (e.g. nokia_dashboards).
#   'settings' cannot be hidden.

"""


@dataclass(frozen=True)
class AppSettings:
    hidden_pages: frozenset[str] = field(default_factory=frozenset)

    def shows(self, page: str) -> bool:
        return page in ALWAYS_SHOWN or page not in self.hidden_pages


_lock = threading.Lock()
_cache: tuple[str, AppSettings] | None = None


def settings_file() -> Path:
    """config/app_settings.yaml, or APP_SETTINGS_FILE from the environment (tests use a temp file)."""
    env = os.environ.get("APP_SETTINGS_FILE", "").strip()
    return Path(env) if env else SETTINGS_FILE


def _stamp(file: Path) -> str:
    try:
        s = file.stat()
        return f"{s.st_size}:{s.st_mtime_ns}"
    except OSError:
        return "-"


def parse_settings(raw: dict | None) -> AppSettings:
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ConfigError("config/app_settings.yaml must be a mapping")
    nav = raw.get("navigation") or {}
    if not isinstance(nav, dict):
        raise ConfigError("config/app_settings.yaml: 'navigation' must be a mapping")
    hidden = nav.get("hidden_pages") or []
    if isinstance(hidden, str):
        hidden = [hidden]
    if not isinstance(hidden, list):
        raise ConfigError("config/app_settings.yaml: navigation.hidden_pages must be a list of page keys")
    return AppSettings(frozenset(str(k).strip() for k in hidden if str(k).strip()) - ALWAYS_SHOWN)


def load_settings(path: str | Path | None = None) -> AppSettings:
    """The saved settings (defaults when the file does not exist). Cached until the file changes."""
    global _cache
    file = Path(path) if path else settings_file()
    stamp = f"{file}|{_stamp(file)}"
    with _lock:
        if _cache is not None and _cache[0] == stamp:
            return _cache[1]
        settings = parse_settings(_read_yaml(file) if file.is_file() else {})
        _cache = (stamp, settings)
        return settings


def save_settings(settings: AppSettings, path: str | Path | None = None) -> None:
    """Write the settings atomically (a reader never sees half a file)."""
    global _cache
    file = Path(path) if path else settings_file()
    data = {"navigation": {"hidden_pages": sorted(settings.hidden_pages - ALWAYS_SHOWN)}}
    text = HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix="app_settings", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, file)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    with _lock:
        _cache = None


def page_shown(page: str) -> bool:
    """True unless an admin hid this page from the left navigation."""
    return load_settings().shows(page)
