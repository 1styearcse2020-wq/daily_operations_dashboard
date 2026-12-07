"""Data cache and provider lifecycle for the Streamlit pages.

* Only DashboardData is cached (DataFrames + sanitized status objects).
  Connections, engines, passwords and tokens are never cached here.
* The cache is process-wide (shared by all browser sessions, like
  st.cache_data) and keyed by today's date, so it rolls over at midnight.
  The key also holds each CSV's size and modification time, so a CSV that was
  edited, or refreshed from the DB by another app process, shows on the next click.
* This in-memory copy only saves re-reading the CSVs. The database itself is
  queried by src/csv_cache.py rules: once per refresh_frequency window per report.
* "Refetch failed reports" replaces the cached entry in place, so every page
  sees the refreshed reports without re-running the ones that worked.
"""
from __future__ import annotations

import threading
import time

import streamlit as st

from src.backend_data_provider import BackendDataProvider
from src.config import AppConfig, load_config, resolve_path
from src.data_provider import DataProvider, build_time_window
from src.layout import Layout, load_layout
from src.logger import setup_logging
from src.models import DashboardData
from src.theme import Theme, get_theme

_lock = threading.RLock()
_config: AppConfig | None = None
_provider: DataProvider | None = None
_cache: dict[str, tuple[float, DashboardData]] = {}  # day_key -> (stored_at, data)

FORCE_KEY = "_force_refresh"


_config_stamp: str | None = None


def _config_files_stamp() -> str:
    """Size + modification time of .env, config/*.yaml and the app's code (src/*.py),
    so copying a new version over a running app rebuilds the config and data objects
    instead of mixing objects made by the old code with the new code."""
    from src.config import CONFIG_DIR, PROJECT_ROOT
    parts = []
    for f in sorted((PROJECT_ROOT / "src").rglob("*.py")):
        try:
            st_ = f.stat()
            parts.append(f"{f.name}:{st_.st_size}:{st_.st_mtime_ns}")
        except OSError:
            continue
    # app_settings.yaml (Settings page) is left out: saving a setting must not reload the data.
    for f in [PROJECT_ROOT / ".env", *sorted(f for f in CONFIG_DIR.glob("*.yaml")
                                             if f.name != "app_settings.yaml")]:
        try:
            st_ = f.stat()
            parts.append(f"{f.name}:{st_.st_size}:{st_.st_mtime_ns}")
        except OSError:
            parts.append(f"{f.name}:-")
    return "|".join(parts)


def get_config() -> AppConfig:
    """The configuration. Re-read automatically when .env or a config/*.yaml file
    changes, so an edit applies on the next click without restarting Streamlit."""
    global _config, _provider, _config_stamp
    with _lock:
        stamp = _config_files_stamp()
        from src.config import AppSettings
        stale = _config is not None and type(_config.settings) is not AppSettings   # code reloaded
        if _config is not None and (stale or (_config_stamp is not None and stamp != _config_stamp)):
            _config, _provider = None, None      # settings changed: rebuild everything
            _cache.clear()
        if _config is None:
            _config_stamp = stamp
            cfg = load_config()
            s = cfg.settings
            setup_logging(resolve_path(s.log_directory), s.log_file_name, s.log_level,
                          s.log_max_bytes, s.log_backup_count)
            _config = cfg
        return _config


def get_active_theme() -> Theme:
    return get_theme(get_config().settings.theme)


def get_layout() -> Layout:
    """Screen layout from config/layout.yaml (re-read each run, so edits apply on refresh)."""
    return load_layout(get_config())


def get_provider() -> DataProvider:
    global _provider
    cfg = get_config()
    with _lock:
        if _provider is None:
            _provider = BackendDataProvider(cfg)
        return _provider


def _csv_fingerprint() -> str:
    """Size + modification time of every CSV the app reads (both modes)."""
    s = get_config().settings
    parts = []
    for folder in (resolve_path(s.csv_folder), resolve_path(s.previous_day_folder)):
        try:
            for f in sorted(folder.glob("*.csv")):
                st_ = f.stat()
                parts.append(f"{f.name}:{st_.st_size}:{st_.st_mtime_ns}")
        except OSError:
            continue
    return "|".join(parts)


def _day_key() -> str:
    day = build_time_window(get_config().settings.timezone).start_of_day.date().isoformat()
    fp = _csv_fingerprint()
    return f"{day}#{fp}" if fp else day


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def get_dashboard_data(force: bool = False) -> DashboardData:
    """Return today's data; reuse it while younger than cache_ttl_seconds."""
    cfg = get_config()
    key = _day_key()
    ttl = cfg.settings.cache_ttl_seconds
    with _lock:
        if force:
            _cache.clear()
        hit = _cache.get(key)
        if hit and (time.monotonic() - hit[0]) < ttl:
            return hit[1]
        with st.spinner("Loading today's operational data..."):
            window = build_time_window(cfg.settings.timezone)
            data = get_provider().load_dashboard_data(window)
        _cache.clear()  # drop older days
        _cache[key] = (time.monotonic(), data)
        return data


def refetch_failed() -> DashboardData:
    """Re-run only the reports that failed to fetch (now, ignoring the retry wait)."""
    data = get_dashboard_data()
    ids = [r.query_id for r in data.fetch_failed()]
    with _lock, st.spinner(f"Refetching {len(ids)} report(s)..."):
        fresh = get_provider().refetch_queries(data, ids, force=True)
        _cache[_day_key()] = (time.monotonic(), fresh)
    return fresh


def refetch_one(query_id: str) -> DashboardData:
    data = get_dashboard_data()
    with _lock, st.spinner("Refetching report..."):
        fresh = get_provider().refetch_queries(data, [query_id], force=True)
        _cache[_day_key()] = (time.monotonic(), fresh)
    return fresh


def db_report_ids() -> list[str]:
    """Reports served from the CSV cache and refreshed from the DB (DB mode only)."""
    provider = get_provider()
    check = getattr(provider, "cache_applies", None)
    return [q for q in get_config().queries if check and check(q)]


def refetch_db_reports() -> DashboardData:
    """Query every report from the DB now and overwrite the CSVs (outside the schedule)."""
    data = get_dashboard_data()
    ids = db_report_ids()
    with _lock, st.spinner(f"Fetching {len(ids)} report(s) from the database..."):
        fresh = get_provider().refetch_queries(data, ids, force=True)
        _cache[_day_key()] = (time.monotonic(), fresh)
    return fresh


def request_refresh(force: bool) -> None:
    """Called by the sidebar. Normal refresh reruns and may reuse valid cache."""
    if force:
        st.session_state[FORCE_KEY] = True


def load_page_data() -> DashboardData:
    force = bool(st.session_state.pop(FORCE_KEY, False))
    return get_dashboard_data(force=force)
