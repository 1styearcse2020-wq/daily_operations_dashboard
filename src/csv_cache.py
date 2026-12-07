"""Scheduled CSV cache for the SQL reports (DB mode).

Every SQL report is saved as <csv_folder>/<query_id>.csv (the data/ folder by
default, the same files CSV mode reads). All users read those CSVs; the
database is queried again only when the report's refresh window has passed:

    refresh_frequency: "1d"   ->  one DB query per report per day
                       "4h"   ->  at 00:00, 04:00, 08:00, ... (from refresh_start_time)
                       "30m"  ->  every half hour
                       "0"    ->  every load (no caching)

Windows are aligned to refresh_start_time (local time, default 00:00), so "1d"
means "the first load after midnight queries the DB, every later load that day
reads the CSV", no matter when the app was started.

Safety:
* One fetch at a time per report, across browser sessions (thread lock) and app
  processes (lock file in <csv_folder>/.refresh/, created with O_EXCL). Users who
  arrive while a fetch runs wait for it and then read the new CSV.
* If the DB fetch fails (or returns no rows), the last CSV is served and marked
  stale; the DB is tried again after refresh_retry_seconds, not on every click.
* When a new day's data replaces the CSV, the old one is moved to
  <previous_day_folder>/<query_id>.csv (data/previous) as the backup / D-1 copy.
* Writes are atomic (temp file + rename), so a reader never sees half a file.

Bookkeeping (when each report was last fetched, last error) lives in
<csv_folder>/.refresh/<query_id>.json. A CSV without that file (for example
a hand-placed sample) is treated as never fetched, so DB mode queries it once.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import socket
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from src.config import AppSettings, ConfigError, resolve_path, setting
from src.logger import get_logger

log = get_logger("csv_cache")

STATE_DIR = ".refresh"
_LOCK_STALE_SECONDS = 600    # a lock file older than this was left by a crashed run
_HOST = socket.gethostname()
_held_lock_files: set[str] = set()   # removed at exit, also after Ctrl+C
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_FREQ_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*$")
_DAY = timedelta(days=1)

_thread_locks: dict[str, threading.Lock] = {}
_thread_locks_guard = threading.Lock()


# --------------------------------------------------------------------------- settings
def parse_frequency(text: str | int | None, what: str = "refresh_frequency") -> timedelta:
    """'1d', '12h', '30m', '45s', '1w' or a number of seconds. '0' = every load."""
    if text is None:
        raise ConfigError(f"{what} is empty")
    m = _FREQ_RE.match(str(text).lower())
    if not m:
        raise ConfigError(f"{what} must look like 1d, 12h, 30m or 0, got {text!r}")
    return timedelta(seconds=float(m.group(1)) * _UNITS[m.group(2) or "s"])


def parse_start_time(text: str) -> timedelta:
    """'HH:MM' -> offset from midnight."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(text))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ConfigError(f"refresh_start_time must be HH:MM (24h), got {text!r}")
    return timedelta(hours=int(m.group(1)), minutes=int(m.group(2)))


def window_start(now: datetime, freq: timedelta, start_time: timedelta = timedelta(0)) -> datetime:
    """Start of the refresh window that contains `now` (timezone-aware, local).

    Windows are aligned to local midnight + start_time. Frequencies that divide a
    day (1h, 4h, 30m...) or are whole days (1d, 2d, 1w) are aligned; any other
    frequency gives a window that started exactly `freq` ago (rolling).
    """
    if freq <= timedelta(0):
        return now
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    base = (midnight.replace(tzinfo=None) + start_time).replace(tzinfo=now.tzinfo)
    if base > now:
        base = (base.replace(tzinfo=None) - _DAY).replace(tzinfo=now.tzinfo)
    secs = freq.total_seconds()
    if secs < 86400 and 86400 % secs == 0:
        steps = int((now - base).total_seconds() // secs)
        return base + timedelta(seconds=steps * secs)
    if secs % 86400 == 0:
        days = int(secs // 86400)
        back = base.date().toordinal() % days
        return (base.replace(tzinfo=None) - timedelta(days=back)).replace(tzinfo=now.tzinfo)
    return now - freq


# --------------------------------------------------------------------------- lock
def _release_all_at_exit() -> None:
    for p in list(_held_lock_files):
        try:
            os.unlink(p)
        except OSError:
            pass


atexit.register(_release_all_at_exit)


def _pid_alive(pid: int) -> bool:
    if os.name != "posix":          # os.kill(pid, 0) would END the process on Windows
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def lock_is_stale(path: Path) -> bool:
    """A lock file left behind by a stopped app (Ctrl+C, crash): same host and its
    process is gone, or older than _LOCK_STALE_SECONDS."""
    try:
        if time.time() - path.stat().st_mtime > _LOCK_STALE_SECONDS:
            return True
        host, _, pid = path.read_text("utf-8").strip().partition(":")
        if host == _HOST and pid.isdigit() and int(pid) != os.getpid():
            return not _pid_alive(int(pid))
        if host == _HOST and pid.isdigit() and int(pid) == os.getpid():
            return str(path) not in _held_lock_files   # ours, from a thread that was killed
    except FileNotFoundError:
        return False
    except Exception:
        return False
    return False


def clear_stale_locks(folder: Path) -> int:
    """Delete lock files left by a stopped app. Called when the app starts."""
    n = 0
    for p in folder.glob("*.lock") if folder.is_dir() else []:
        if lock_is_stale(p):
            try:
                p.unlink()
                n += 1
                log.warning("Removed lock file %s left by a stopped app", p.name)
            except OSError:
                pass
    return n


@contextmanager
def refresh_lock(path: Path, wait_seconds: float):
    """One refresh at a time per report, across users and app processes.

    Yields True when this caller holds the lock, False when another fetch still
    held it after wait_seconds (the caller then serves the existing CSV if any).
    """
    key = str(path)
    with _thread_locks_guard:
        tlock = _thread_locks.setdefault(key, threading.Lock())
    deadline = time.monotonic() + max(0.0, wait_seconds)
    got_thread = tlock.acquire(timeout=max(0.0, wait_seconds))
    fd = None
    held = False
    try:
        if got_thread:
            path.parent.mkdir(parents=True, exist_ok=True)
            while True:
                try:
                    fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.write(fd, f"{_HOST}:{os.getpid()}".encode())
                    _held_lock_files.add(str(path))
                    held = True
                    break
                except FileExistsError:
                    if lock_is_stale(path):
                        log.warning("Removing lock file %s left by a stopped app", path.name)
                        try:
                            path.unlink()
                        except FileNotFoundError:
                            pass
                        except OSError:
                            pass
                        continue
                    if time.monotonic() >= deadline:
                        log.warning("Refresh lock %s still held after %ss", path.name, wait_seconds)
                        break
                    time.sleep(0.2)
                except OSError:
                    # read-only folder etc.: the thread lock still protects this process
                    log.exception("Could not create refresh lock %s; using the process lock only",
                                  path.name)
                    held = True
                    break
        yield held
    finally:
        if fd is not None:
            os.close(fd)
            try:
                path.unlink()
            except OSError:
                pass
            _held_lock_files.discard(str(path))
        if got_thread:
            tlock.release()


# --------------------------------------------------------------------------- state
@dataclass
class RefreshState:
    fetched_at: datetime | None = None       # last successful DB fetch (CSV written)
    data_day: date | None = None             # report date of the CSV's data
    rows: int = 0
    last_attempt_at: datetime | None = None
    last_error: str | None = None            # set when the last attempt did not write the CSV

    def to_json(self) -> dict:
        return {"fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
                "data_day": self.data_day.isoformat() if self.data_day else None,
                "rows": self.rows,
                "last_attempt_at": self.last_attempt_at.isoformat() if self.last_attempt_at else None,
                "last_error": self.last_error}

    @classmethod
    def from_json(cls, raw: dict) -> "RefreshState":
        def dt(v):
            return datetime.fromisoformat(v) if v else None
        return cls(fetched_at=dt(raw.get("fetched_at")),
                   data_day=date.fromisoformat(raw["data_day"]) if raw.get("data_day") else None,
                   rows=int(raw.get("rows") or 0), last_attempt_at=dt(raw.get("last_attempt_at")),
                   last_error=raw.get("last_error"))


class CsvCache:
    """The CSV files and their refresh bookkeeping. No DB access here."""

    def __init__(self, settings: AppSettings):
        self.settings = settings
        self.folder = resolve_path(settings.csv_folder)
        self.state_dir = self.folder / STATE_DIR
        self.previous_folder = resolve_path(settings.previous_day_folder)
        self.start_time = parse_start_time(settings.refresh_start_time)

    # paths
    def csv_path(self, qid: str) -> Path:
        return self.folder / f"{qid}.csv"

    def state_path(self, qid: str) -> Path:
        return self.state_dir / f"{qid}.json"

    def lock_path(self, qid: str) -> Path:
        return self.state_dir / f"{qid}.lock"

    # state
    def read_state(self, qid: str) -> RefreshState:
        try:
            return RefreshState.from_json(json.loads(self.state_path(qid).read_text("utf-8")))
        except FileNotFoundError:
            return RefreshState()
        except Exception:
            log.warning("Refresh state for '%s' is unreadable; treating it as never fetched", qid)
            return RefreshState()

    def _write_state(self, qid: str, state: RefreshState) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path(qid).with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state.to_json(), indent=2), "utf-8")
            tmp.replace(self.state_path(qid))
        except Exception:
            log.exception("Could not save the refresh state for '%s'", qid)

    # decisions
    def next_refresh(self, state: RefreshState, freq: timedelta, now: datetime) -> datetime | None:
        """When this report is next due (None = due now / every load)."""
        if freq <= timedelta(0) or state.fetched_at is None:
            return None
        start = window_start(now, freq, self.start_time)
        if state.fetched_at < start:
            return None
        secs = freq.total_seconds()
        aligned = (secs < 86400 and 86400 % secs == 0) or secs % 86400 == 0
        return (start + freq) if aligned else state.fetched_at + freq

    def is_due(self, qid: str, freq: timedelta, now: datetime,
               state: RefreshState | None = None) -> bool:
        state = state or self.read_state(qid)
        if not self.csv_path(qid).is_file() or state.fetched_at is None or freq <= timedelta(0):
            return True
        return state.fetched_at < window_start(now, freq, self.start_time)

    def retry_after(self, state: RefreshState) -> datetime | None:
        """After a failed / empty attempt: the earliest time to try the DB again."""
        if not state.last_error or state.last_attempt_at is None:
            return None
        return state.last_attempt_at + timedelta(seconds=setting(self.settings, "refresh_retry_seconds"))

    # writes
    def save(self, qid: str, df: pd.DataFrame, now: datetime, data_day: date) -> RefreshState:
        """Write a fresh DB result to the CSV (atomically) and record it.

        If the CSV being replaced holds an earlier day's data, it is first copied to
        the previous-day folder as the backup / D-1 copy.
        """
        old = self.read_state(qid)
        path = self.csv_path(qid)
        if path.is_file() and old.data_day is not None and old.data_day != data_day:
            try:
                self.previous_folder.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, self.previous_folder / f"{qid}.csv")
                log.info("'%s': data for %s moved to %s as the previous-day copy",
                         qid, old.data_day, self.previous_folder.name)
            except Exception:
                log.exception("Could not back up %s to the previous-day folder", path.name)
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".csv.tmp")
        df.to_csv(tmp, index=False, encoding="utf-8")
        tmp.replace(path)
        state = RefreshState(fetched_at=now, data_day=data_day, rows=len(df),
                             last_attempt_at=now, last_error=None)
        self._write_state(qid, state)
        return state

    def record_failure(self, qid: str, now: datetime, error: str) -> RefreshState:
        state = self.read_state(qid)
        state.last_attempt_at, state.last_error = now, error
        self._write_state(qid, state)
        return state
