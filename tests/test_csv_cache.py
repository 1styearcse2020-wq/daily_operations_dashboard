"""DB mode: every report is queried on its refresh schedule, saved to data/<report>.csv,
and every user reads that CSV in between (src/csv_cache.py)."""
import os
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from src.backend_data_provider import BackendDataProvider
from src.config import ConfigError, load_config
from src.csv_cache import CsvCache, parse_frequency, window_start
from src.data_provider import build_time_window
from src.models import ConnectionStatus as CS, QueryResult

SAMPLE = Path(__file__).resolve().parent.parent / "sample_data"
REPORTS = {"task_performance", "task_day", "task_night", "nonfield_order"}
TZ = ZoneInfo("Asia/Kolkata")


def at(day, hour=9, minute=0):
    return build_time_window("Asia/Kolkata", datetime(2026, 11, day, hour, minute, tzinfo=TZ))


class CountingQueryService:
    """Pretends to be the DB: returns the sample CSVs and counts every query."""

    def __init__(self, cfg, delay=0.0, value=None, fail=False, empty=False):
        self.cfg, self.delay, self.value, self.fail, self.empty = cfg, delay, value, fail, empty
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def count(self, qid):
        return self.calls.count(qid)

    def run(self, qid, window):
        with self._lock:
            self.calls.append(qid)
        time.sleep(self.delay)
        q = self.cfg.queries[qid]
        r = QueryResult(query_id=qid, display_name=q.display_name, source_name=q.source,
                        source_type="oracle", category=q.category, status=CS.HEALTHY,
                        attempted_at=window.now)
        if self.fail:
            r.status, r.error_summary = CS.FAILED, "ORA-12541: no listener"
            return r
        df = pd.read_csv(SAMPLE / f"{qid}.csv")
        if self.empty:
            df = df.head(0)
        if self.value is not None:
            df.iloc[0, -1] = self.value
        r.data, r.row_count, r.succeeded_at = df, len(df), window.now
        return r


def _cfg(live: bool = False, **settings):
    """DB mode with the four daily reports (live=True: also the Nokia Live reports, 15m)."""
    cfg = load_config(env_file="/nonexistent.env")
    queries = cfg.queries if live else {k: v for k, v in cfg.queries.items() if k in REPORTS}
    return replace(cfg, queries=queries,
                   settings=replace(cfg.settings, data_source_mode="db", **settings))


def _provider(cfg, **kw):
    svc = CountingQueryService(cfg, **kw)
    return BackendDataProvider(cfg, query_service=svc), svc


# ------------------------------------------------------------------ schedule maths
def test_parse_frequency():
    assert parse_frequency("1d") == timedelta(days=1)
    assert parse_frequency("12h") == timedelta(hours=12)
    assert parse_frequency("30m") == timedelta(minutes=30)
    assert parse_frequency("3600") == timedelta(hours=1)
    assert parse_frequency("0") == timedelta(0)
    with pytest.raises(ConfigError):
        parse_frequency("daily")


def test_window_start_is_aligned_to_the_start_time():
    now = datetime(2026, 11, 26, 13, 47, tzinfo=TZ)
    assert window_start(now, timedelta(days=1)) == datetime(2026, 11, 26, 0, 0, tzinfo=TZ)
    assert window_start(now, timedelta(hours=4)) == datetime(2026, 11, 26, 12, 0, tzinfo=TZ)
    assert window_start(now, timedelta(days=1), timedelta(hours=6)) == \
        datetime(2026, 11, 26, 6, 0, tzinfo=TZ)
    early = datetime(2026, 11, 26, 5, 0, tzinfo=TZ)            # before 06:00: yesterday's window
    assert window_start(early, timedelta(days=1), timedelta(hours=6)) == \
        datetime(2026, 11, 25, 6, 0, tzinfo=TZ)


def test_bad_frequency_is_a_config_error(monkeypatch):
    monkeypatch.setenv("DATA_REFRESH_FREQUENCY", "every day")
    with pytest.raises(ConfigError, match="refresh_frequency"):
        load_config(env_file="/nonexistent.env")
    monkeypatch.setenv("DATA_REFRESH_FREQUENCY", "6h")
    assert load_config(env_file="/nonexistent.env").settings.refresh_frequency == "6h"


# ------------------------------------------------------------------ once per window
def test_first_load_queries_and_saves_then_everyone_reads_the_csv(data_env):
    cfg = _cfg()
    first, svc1 = _provider(cfg)
    data = first.load_dashboard_data(at(26, 9))
    assert set(svc1.calls) == REPORTS and len(svc1.calls) == 4
    for q in REPORTS:
        assert (data_env / f"{q}.csv").is_file()
        assert data.query_results[q].saved_copy_at is None       # this one came from the DB
    # other users, other app processes, later the same day: no DB query at all
    for hour in (10, 15, 23):
        p, svc = _provider(cfg)
        later = p.load_dashboard_data(at(26, hour))
        assert svc.calls == []
        for q in REPORTS:
            r = later.query_results[q]
            assert r.status == CS.HEALTHY and r.saved_copy_at is not None and not r.stale
            assert r.row_count == data.query_results[q].row_count
            assert r.next_refresh_at == datetime(2026, 11, 27, 0, 0, tzinfo=TZ)
        assert REPORTS <= set(later.report_tables)


def test_next_day_queries_again_and_moves_yesterday_to_previous(data_env, tmp_path):
    cfg = _cfg()
    p, _ = _provider(cfg)
    p.load_dashboard_data(at(26))
    yesterday = (data_env / "task_day.csv").read_text()
    p2, svc2 = _provider(cfg, value=999999)
    p2.load_dashboard_data(at(27, 0, 5))                          # just after midnight
    assert set(svc2.calls) == REPORTS
    assert "999999" in (data_env / "task_day.csv").read_text()
    assert (tmp_path / "previous" / "task_day.csv").read_text() == yesterday
    # a second fetch on the same day does not overwrite the previous-day copy
    p2.refetch_queries(p2.load_dashboard_data(at(27, 10)), ["task_day"], force=True)
    assert (tmp_path / "previous" / "task_day.csv").read_text() == yesterday


def test_hourly_frequency_and_per_report_override(data_env):
    cfg = _cfg(refresh_frequency="4h")
    cfg = replace(cfg, queries={**cfg.queries,
                                "nonfield_order": replace(cfg.queries["nonfield_order"],
                                                          refresh_frequency="1d")})
    p, svc = _provider(cfg)
    p.load_dashboard_data(at(26, 9))                  # window 08:00-12:00
    p.load_dashboard_data(at(26, 11, 59))
    assert svc.count("task_day") == 1
    p.load_dashboard_data(at(26, 12, 1))              # new window
    assert svc.count("task_day") == 2
    assert svc.count("nonfield_order") == 1           # once a day


def test_fetch_from_database_again_overwrites_the_csv(data_env):
    cfg = _cfg()
    p, _ = _provider(cfg)
    data = p.load_dashboard_data(at(26))
    p2, svc2 = _provider(cfg, value=424242)
    fresh = p2.refetch_queries(data, sorted(REPORTS), force=True)
    assert set(svc2.calls) == REPORTS
    assert "424242" in (data_env / "task_day.csv").read_text()
    assert fresh.query_results["task_day"].saved_copy_at is None
    p3, svc3 = _provider(cfg)
    later = p3.load_dashboard_data(at(26, 11))
    assert svc3.calls == [] and later.query_results["task_day"].data.iloc[0, -1] == 424242


def test_frequency_zero_queries_every_load(data_env):
    p, svc = _provider(_cfg(refresh_frequency="0"))
    p.load_dashboard_data(at(26))
    p.load_dashboard_data(at(26))
    assert svc.count("task_day") == 2


# ------------------------------------------------------------------ concurrency
def test_many_users_at_once_run_each_query_only_once(data_env):
    cfg = _cfg()
    svc = CountingQueryService(cfg, delay=0.3)
    providers = [BackendDataProvider(cfg, query_service=svc) for _ in range(6)]
    threads = [threading.Thread(target=p.load_dashboard_data, args=(at(26),)) for p in providers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for q in REPORTS:
        assert svc.count(q) == 1, q


def test_lock_held_by_another_process_serves_the_existing_csv(data_env):
    cfg = _cfg(fetch_lock_wait_seconds=1)
    p, _ = _provider(cfg)
    p.load_dashboard_data(at(26))
    lock = CsvCache(cfg.settings).lock_path("task_day")
    lock.write_text("other process")                       # someone else is refreshing
    p2, svc2 = _provider(cfg)
    data = p2.load_dashboard_data(at(27))                  # due, but the lock is busy
    assert svc2.count("task_day") == 0
    r = data.query_results["task_day"]
    assert r.saved_copy_at is not None and not r.stale and "another user" in r.warnings[-1]
    assert svc2.count("task_night") == 1                   # other reports are not blocked
    lock.unlink()


def test_stale_lock_file_from_a_crash_is_ignored(data_env):
    cfg = _cfg(fetch_lock_wait_seconds=1)
    lock = CsvCache(cfg.settings).lock_path("task_day")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("crashed")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    p, svc = _provider(cfg)
    p.load_dashboard_data(at(26))
    assert svc.count("task_day") == 1 and not lock.exists()


# ------------------------------------------------------------------ failures
def test_db_failure_serves_the_last_csv_and_waits_before_retrying(data_env):
    cfg = _cfg(refresh_retry_seconds=900)
    p, _ = _provider(cfg)
    good = p.load_dashboard_data(at(26))
    bad, svc = _provider(cfg, fail=True)
    data = bad.load_dashboard_data(at(27, 9))               # new day, DB down
    r = data.query_results["task_day"]
    assert svc.count("task_day") == 1
    assert r.stale and r.status == CS.WARNING and r.row_count == good.query_results["task_day"].row_count
    assert "ORA-12541" in r.error_summary and "last saved data" in r.error_summary
    assert "task_day" in {x.query_id for x in data.fetch_failed()}
    bad.load_dashboard_data(at(27, 9, 10))                  # inside the retry wait: no DB call
    assert svc.count("task_day") == 1
    bad.load_dashboard_data(at(27, 9, 20))                  # after 15 min: try again
    assert svc.count("task_day") == 2
    ok, svc_ok = _provider(cfg)                             # DB back
    back = ok.load_dashboard_data(at(27, 9, 40))
    assert svc_ok.count("task_day") == 1 and not back.query_results["task_day"].stale


def test_db_failure_without_any_csv_is_failed(data_env):
    for f in data_env.glob("*.csv"):
        f.unlink()
    cfg = _cfg()
    p, svc = _provider(cfg, fail=True)
    data = p.load_dashboard_data(at(26))
    r = data.query_results["task_day"]
    assert r.status == CS.FAILED and not r.stale
    p.load_dashboard_data(at(26, 9, 5))                     # retry wait: no DB call
    assert svc.count("task_day") == 1
    assert data.query_results["task_day"] in data.fetch_failed()


def test_forced_refetch_ignores_the_retry_wait(data_env):
    cfg = _cfg()
    p, svc = _provider(cfg, fail=True)
    data = p.load_dashboard_data(at(26))
    p.refetch_queries(data, ["task_day"], force=True)
    assert svc.count("task_day") == 2


def test_empty_result_is_not_saved_and_is_tried_again(data_env):
    cfg = _cfg(refresh_retry_seconds=600)
    p, _ = _provider(cfg)
    p.load_dashboard_data(at(26))
    before = (data_env / "task_day.csv").read_text()
    e, svc = _provider(cfg, empty=True)
    e.load_dashboard_data(at(27, 0, 1))                     # report table not filled yet
    assert (data_env / "task_day.csv").read_text() == before
    e.load_dashboard_data(at(27, 0, 20))
    assert svc.count("task_day") == 2


# ------------------------------------------------------------------ other modes / roles
def test_csv_mode_never_writes_the_cache(monkeypatch, data_env):
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    cfg = load_config(env_file="/nonexistent.env")
    p = BackendDataProvider(cfg)
    data = p.load_dashboard_data(at(26))
    assert not any(p.cache_applies(q) for q in cfg.queries)
    assert data.query_results["task_day"].status == CS.CSV_LOADED
    assert not (data_env / ".refresh").exists()


@pytest.mark.parametrize("role, allowed", [("Admin", True), ("L2", False), ("L1", False),
                                           ("Automation", False)])
def test_fetch_from_database_permission(role, allowed):
    from src.auth.roles import load_roles
    roles = load_roles()
    assert roles[role].can_edit("data_refresh", "database") is allowed


# ------------------------------------------------------------------ never hang (regression)
class HangingQueryService(CountingQueryService):
    """A DB that does not answer until released (dead listener, blocked session...)."""

    def __init__(self, cfg, hang=("task_day",)):
        super().__init__(cfg)
        self.hang, self.release = set(hang), threading.Event()

    def run(self, qid, window):
        if qid in self.hang:
            with self._lock:
                self.calls.append(qid)
            self.release.wait(30)
            with self._lock:
                self.calls.pop()        # counted once below
        return super().run(qid, window)


def test_a_hanging_query_never_blocks_the_page(data_env):
    cfg = _cfg(fetch_wait_seconds=1)
    svc = HangingQueryService(cfg)
    p = BackendDataProvider(cfg, query_service=svc)
    started = time.monotonic()
    data = p.load_dashboard_data(at(26))
    assert time.monotonic() - started < 5
    r = data.query_results["task_day"]
    assert r.row_count > 0 and "Still fetching" in r.warnings[-1]   # last CSV shown
    assert data.query_results["task_night"].saved_copy_at is None     # others fetched normally
    # a second page while the fetch still runs joins it: no second DB query
    p.load_dashboard_data(at(26))
    assert svc.calls.count("task_day") == 1
    t = [th for th in threading.enumerate() if th.name == "fetch-task_day"]
    assert t and all(th.daemon for th in t)          # Ctrl+C is never held up by it
    svc.release.set()
    for th in t:
        th.join(5)
    later = BackendDataProvider(cfg, query_service=CountingQueryService(cfg))
    after = later.load_dashboard_data(at(26, 10))
    assert after.query_results["task_day"].saved_copy_at is not None   # background run saved it
    assert later.query_service.calls == []


def test_hanging_query_without_any_csv_shows_still_fetching(data_env):
    (data_env / "task_day.csv").unlink()
    cfg = _cfg(fetch_wait_seconds=1)
    svc = HangingQueryService(cfg)
    data = BackendDataProvider(cfg, query_service=svc).load_dashboard_data(at(26))
    r = data.query_results["task_day"]
    assert r.status == CS.WARNING and "Still fetching" in r.error_summary
    assert r not in data.fetch_failed()
    svc.release.set()


def test_lock_left_by_a_stopped_app_is_removed_at_once(data_env):
    import socket
    cfg = _cfg(fetch_lock_wait_seconds=30)
    lock = CsvCache(cfg.settings).lock_path("task_day")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(f"{socket.gethostname()}:999999")           # that process is gone
    started = time.monotonic()
    p, svc = _provider(cfg)                                     # start-up clears it
    assert not lock.exists()
    lock.write_text(f"{socket.gethostname()}:999999")           # and so does a fetch
    p.load_dashboard_data(at(26))
    assert time.monotonic() - started < 5
    assert svc.count("task_day") == 1 and not lock.exists()


def test_oracle_engine_sets_call_timeout_on_every_connection(monkeypatch):
    pytest.importorskip("oracledb")
    from src.backend.connection_manager import ConnectionManager
    for k, v in {"ILINK_DB_DSN": "localhost:1/x", "ILINK_DB_USERNAME": "u",
                 "ILINK_DB_PASSWORD": "p"}.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(env_file="/nonexistent.env")
    engine = ConnectionManager(cfg.databases).get_engine("ilink_reports_db")
    assert len(engine.pool.dispatch.connect) >= 1


# ------------------------------------------------------------------ "refresh pending" mark
def test_older_data_is_marked_refresh_pending_with_its_as_of_time(data_env):
    from src.ui_components import refresh_pending_html
    cfg = _cfg()
    p, _ = _provider(cfg)
    fresh = p.load_dashboard_data(at(26))
    assert not any(r.refresh_pending for r in fresh.query_results.values())
    assert refresh_pending_html(fresh.query_results["task_day"]) == ""
    bad, _ = _provider(cfg, fail=True)
    data = bad.load_dashboard_data(at(27, 9))                   # DB down: yesterday's CSV
    r = data.query_results["task_day"]
    assert "database fetch failed" in r.refresh_pending
    mark = refresh_pending_html(r)
    assert "Latest data refresh pending" in mark
    assert "fetched 26 Nov 2026 09:00" in mark and "data for 25 Nov 2026" in mark


def test_still_fetching_is_marked_refresh_pending(data_env):
    cfg = _cfg(fetch_wait_seconds=1)
    svc = HangingQueryService(cfg)
    data = BackendDataProvider(cfg, query_service=svc).load_dashboard_data(at(26))
    assert data.query_results["task_day"].refresh_pending == "still fetching from the database"
    assert data.query_results["task_night"].refresh_pending is None
    svc.release.set()


def test_live_reports_are_queried_again_after_15_minutes(data_env):
    cfg = _cfg(live=True)
    p, svc = _provider(cfg)
    p.load_dashboard_data(at(26, 9))
    assert {"cdfee", "order_count", "non_field_orders"} <= set(svc.calls)
    p2, svc2 = _provider(cfg)
    p2.load_dashboard_data(at(26, 9, 10))
    assert svc2.calls == []                                   # within 15 minutes: the CSV
    p3, svc3 = _provider(cfg)
    p3.load_dashboard_data(at(26, 9, 20))
    assert set(svc3.calls) == {"cdfee", "order_count", "non_field_orders"}        # daily reports: still the CSV
