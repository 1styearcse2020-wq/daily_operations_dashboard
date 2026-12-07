"""BackendDataProvider: runs the SQL reports in parallel through the CSV cache.

DB mode: each report is served from <csv_folder>/<query_id>.csv; the database is
queried only when the report's refresh window has passed (src/csv_cache.py).
CSV mode: the CSV files are read as they are; the database is never contacted.
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta

import pandas as pd

from src.backend.connection_manager import ConnectionManager
from src.backend.csv_source_service import CsvSourceService
from src.backend.database_manager import DatabaseManager
from src.backend.errors import sanitize_error
from src.backend.query_service import QueryService
from src.config import AppConfig, setting
from src.csv_cache import CsvCache, clear_stale_locks, parse_frequency, refresh_lock
from src.daily_reports import build_report_table, load_previous, prune_history, report_date, save_snapshot
from src.data_provider import DataProvider
from src.data_transformer import (build_summary, combine, standardize_query_result,
                                  standardize_summary)
from src.logger import get_logger
from src.report_checks import CheckContext, run_checks
from src.report_rules import REPORT_RULES
from src.models import ConnectionStatus, DashboardData, QueryResult, SourceHealth, TimeWindow

log = get_logger("backend_data_provider")

class _Job:
    """One report fetch running on a daemon thread (never blocks app shutdown)."""

    def __init__(self):
        self.done = threading.Event()
        self.result: QueryResult | None = None


# Fetches running in this process, by (csv folder, report id). A second user who
# asks for a report that is already being fetched waits for that fetch instead of
# starting another one.
_inflight: dict[tuple[str, str], _Job] = {}
_inflight_guard = threading.Lock()


class HealthRegistry:
    """Remembers last successful fetch per source across refreshes (process memory)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last_success: dict[str, datetime] = {}

    def record(self, key: str, succeeded_at: datetime | None) -> datetime | None:
        with self._lock:
            if succeeded_at is not None:
                self._last_success[key] = succeeded_at
            return self._last_success.get(key)


def aggregate_database_status(statuses: list[ConnectionStatus]) -> ConnectionStatus:
    active = [s for s in statuses if s != ConnectionStatus.DISABLED]
    if not active:
        return ConnectionStatus.DISABLED
    if all(s == ConnectionStatus.HEALTHY for s in active):
        return ConnectionStatus.HEALTHY
    if all(s == ConnectionStatus.FAILED for s in active):
        return ConnectionStatus.FAILED
    if all(s == ConnectionStatus.NOT_VERIFIED for s in active):
        return ConnectionStatus.NOT_VERIFIED
    if any(s == ConnectionStatus.FAILED for s in active):
        return ConnectionStatus.WARNING
    if any(s == ConnectionStatus.HEALTHY for s in active) or \
            any(s == ConnectionStatus.WARNING for s in active):
        return ConnectionStatus.WARNING
    return ConnectionStatus.NOT_VERIFIED


class BackendDataProvider(DataProvider):
    def __init__(self, config: AppConfig, query_service: QueryService | None = None):
        self.config = config
        self.mode = config.settings.data_source_mode
        if query_service is None:
            if self.mode == "csv":
                # Offline test mode: read CSV files, never open a DB connection.
                query_service = CsvSourceService(config)
            else:
                query_service = QueryService(config,
                                             DatabaseManager(ConnectionManager(config.databases)))
        self.query_service = query_service
        self.cache = CsvCache(config.settings)
        self._slots = threading.BoundedSemaphore(max(1, config.settings.max_parallel_workers))
        if self.mode != "csv":
            clear_stale_locks(self.cache.state_dir)   # left by an app stopped with Ctrl+C
        self.health = HealthRegistry()

    # ------------------------------------------------------------------ fetch
    def cache_applies(self, qid: str) -> bool:
        """DB mode: every enabled report is served from its CSV between refreshes."""
        q = self.config.queries.get(qid)
        return self.mode != "csv" and q is not None and q.enabled

    def refresh_frequency(self, qid: str):
        q = self.config.queries[qid]
        return parse_frequency(q.refresh_frequency or self.config.settings.refresh_frequency)

    def _from_csv(self, qid: str, window: TimeWindow, state) -> QueryResult | None:
        """The report's cached CSV as a QueryResult, or None if it cannot be read."""
        q = self.config.queries[qid]
        if not self.cache.csv_path(qid).is_file():
            return None
        res = CsvSourceService(self.config, folder=self.cache.folder).run(
            qid, window, apply_date_filter=False)   # rows were filtered when fetched
        if res.succeeded_at is None:
            log.warning("Cached CSV for '%s' could not be read (%s)", qid, res.error_summary)
            return None
        res.source_name = q.source
        res.source_type = self.config.databases[q.source].type
        res.status = ConnectionStatus.HEALTHY
        res.date_filter_applied = q.date_filter.enabled
        path = self.cache.csv_path(qid)
        res.saved_copy_at = (state.fetched_at.astimezone(window.now.tzinfo) if state.fetched_at
                             else datetime.fromtimestamp(path.stat().st_mtime, window.now.tzinfo))
        res.succeeded_at = res.saved_copy_at
        res.data_day = state.data_day
        res.attempted_at = state.last_attempt_at or res.saved_copy_at
        res.next_refresh_at = self.cache.next_refresh(state, self.refresh_frequency(qid), window.now)
        return res

    def _stale(self, qid: str, window: TimeWindow, state, why: str) -> QueryResult | None:
        """Fallback: the last CSV, marked stale, when the DB could not give new data."""
        res = self._from_csv(qid, window, state)
        if res is None:
            return None
        res.status = ConnectionStatus.WARNING
        res.stale = True
        res.error_summary = f"{why} Showing the last saved data ({res.saved_copy_at:%d %b %H:%M})."
        retry = self.cache.retry_after(state)
        res.next_refresh_at = retry if retry and retry > window.now else None
        res.refresh_pending = "the database fetch failed" + (
            f"; next try at {retry.astimezone(window.now.tzinfo):%H:%M}"
            if res.next_refresh_at else "")
        log.warning("'%s': %s Serving the last CSV.", qid, why)
        return res

    def _waiting(self, qid: str, window: TimeWindow, state, retry: datetime) -> QueryResult:
        """No CSV yet and the last DB attempt failed or was empty: wait for the retry."""
        q = self.config.queries[qid]
        failed = not (state.last_error or "").startswith("Database returned no rows")
        res = QueryResult(query_id=qid, display_name=q.display_name, source_name=q.source,
                          source_type=self.config.databases[q.source].type, category=q.category,
                          status=ConnectionStatus.FAILED if failed else ConnectionStatus.HEALTHY,
                          attempted_at=state.last_attempt_at,
                          succeeded_at=None if failed else state.last_attempt_at,
                          error_summary=(f"{state.last_error}. Next database try at "
                                         f"{retry.astimezone(window.now.tzinfo):%H:%M}."
                                         if failed else None),
                          date_filter_applied=q.date_filter.enabled)
        res.next_refresh_at = retry
        return res

    def _cached_query(self, qid: str, window: TimeWindow, force: bool) -> QueryResult:
        """Serve the CSV; query the DB only when the refresh window has passed."""
        freq = self.refresh_frequency(qid)
        now = window.now
        state = self.cache.read_state(qid)
        if not force and not self.cache.is_due(qid, freq, now, state):
            hit = self._from_csv(qid, window, state)
            if hit is not None:
                return hit
        with refresh_lock(self.cache.lock_path(qid),
                          setting(self.config.settings, "fetch_lock_wait_seconds")) as held:
            # Someone else may have refreshed it while this user waited for the lock.
            state = self.cache.read_state(qid)
            if not force and not self.cache.is_due(qid, freq, now, state):
                hit = self._from_csv(qid, window, state)
                if hit is not None:
                    return hit
            if not held:
                # Another user / app process is still refreshing it: show the current CSV.
                hit = self._from_csv(qid, window, state)
                if hit is not None:
                    hit.warnings.append("Being refreshed from the database by another user; "
                                        "the new data shows on a later load.")
                    hit.refresh_pending = "another user is fetching it from the database now"
                    return hit
            retry = self.cache.retry_after(state)
            if not force and retry is not None and now < retry and freq > timedelta(0):
                # The DB failed (or had no rows) a moment ago: don't hit it on every click.
                stale = self._stale(qid, window, state, f"{state.last_error}.")
                return stale if stale is not None else self._waiting(qid, window, state, retry)
            log.info("'%s': refresh window passed, querying the database", qid)
            res = self.query_service.run(qid, window)
            stamp = res.attempted_at or now
            if res.succeeded_at is not None and not res.data.empty:
                day = report_date(self.config.settings, window.start_of_day.date())
                try:
                    new_state = self.cache.save(qid, res.data, res.succeeded_at or stamp, day)
                    res.next_refresh_at = self.cache.next_refresh(new_state, freq, now)
                except Exception:
                    log.exception("Could not write the CSV for '%s'", qid)
                    res.warnings.append("Fetched, but the CSV could not be saved; the next load "
                                        "queries the database again.")
                if self.config.queries[qid].table is not None:
                    save_snapshot(self.config.settings, qid, res.data, day)   # dated D-1 copy
                return res
            why = ("Database fetch failed: " + (res.error_summary or "unknown error")
                   if res.succeeded_at is None else "Database returned no rows")
            state = self.cache.record_failure(qid, stamp, why)
            stale = self._stale(qid, window, state, why + ".")
            return stale if stale is not None else res

    def _safe_query(self, qid: str, window: TimeWindow, force: bool = False) -> QueryResult:
        try:
            if self.cache_applies(qid):
                return self._cached_query(qid, window, force)
            return self.query_service.run(qid, window)
        except Exception as exc:  # defensive: QueryService already catches
            q = self.config.queries[qid]
            log.exception("Unexpected failure in query '%s'", qid)
            return QueryResult(query_id=qid, display_name=q.display_name, source_name=q.source,
                               source_type=self.config.databases[q.source].type,
                               category=q.category, status=ConnectionStatus.FAILED,
                               attempted_at=window.now, error_summary=sanitize_error(exc))

    def _start(self, qid: str, window: TimeWindow, force: bool) -> _Job:
        """Start (or join) the fetch of one report on a daemon thread."""
        key = (str(self.cache.folder), qid)
        with _inflight_guard:
            job = _inflight.get(key)
            if job is not None and not job.done.is_set():
                return job
            job = _inflight[key] = _Job()

        def run():
            try:
                with self._slots:
                    job.result = self._safe_query(qid, window, force)
            finally:
                job.done.set()
                with _inflight_guard:
                    if _inflight.get(key) is job:
                        del _inflight[key]

        threading.Thread(target=run, name=f"fetch-{qid}", daemon=True).start()
        return job

    def _still_fetching(self, qid: str, window: TimeWindow, waited: float) -> QueryResult:
        """The page stopped waiting; the fetch carries on in the background."""
        msg = (f"Still fetching from the database after {waited:.0f}s. It carries on in the "
               "background; the new data shows on a later load.")
        log.warning("'%s': %s", qid, msg)
        if self.cache_applies(qid):
            hit = self._from_csv(qid, window, self.cache.read_state(qid))
            if hit is not None:
                hit.warnings.append(msg)
                hit.next_refresh_at = None
                hit.refresh_pending = "still fetching from the database"
                return hit
        q = self.config.queries[qid]
        return QueryResult(query_id=qid, display_name=q.display_name, source_name=q.source,
                           source_type=self.config.databases[q.source].type, category=q.category,
                           status=ConnectionStatus.WARNING, attempted_at=window.now,
                           error_summary=msg, date_filter_applied=q.date_filter.enabled)

    def _fetch(self, window: TimeWindow, query_ids: list[str],
               force: bool = False) -> dict[str, QueryResult]:
        """Run the given queries in parallel; never raises, never waits forever.

        Each report runs on a daemon thread. The page waits at most
        fetch_wait_seconds; a report still running then is shown from its last CSV
        (or as "still fetching") and finishes in the background.
        """
        jobs = {qid: self._start(qid, window, force) for qid in query_ids}
        wait = max(1.0, float(setting(self.config.settings, "fetch_wait_seconds")))
        deadline = time.monotonic() + wait
        results: dict[str, QueryResult] = {}
        for qid, job in jobs.items():
            job.done.wait(max(0.0, deadline - time.monotonic()))
            if job.done.is_set() and job.result is not None:
                # a copy: two pages may share one fetch, and assemble() edits warnings
                results[qid] = replace(job.result, warnings=list(job.result.warnings))
            else:
                results[qid] = self._still_fetching(qid, window, wait)
        return results

    def load_dashboard_data(self, window: TimeWindow) -> DashboardData:
        return self.assemble(window, self._fetch(window, list(self.config.queries)))

    def refetch_queries(self, data: DashboardData, query_ids: list[str],
                        force: bool = False) -> DashboardData:
        """Fetch only the given reports again and rebuild the dashboard data.

        force=True queries the DB even inside the refresh window, and replaces the CSV.
        """
        ids = [q for q in query_ids if q in self.config.queries]
        log.info("Refetching reports%s: %s", " from the DB" if force else "",
                 ", ".join(ids) or "(none)")
        merged = dict(data.query_results)
        merged.update(self._fetch(data.window, ids, force=force))
        return self.assemble(data.window, merged)

    def assemble(self, window: TimeWindow, query_results: dict[str, QueryResult]) -> DashboardData:
        # Keep config order for stable display.
        query_results = {k: query_results[k] for k in self.config.queries if k in query_results}

        std_frames = []
        summaries = {}
        per_report_std = {}
        for qid, res in query_results.items():
            q = self.config.queries[qid]
            try:
                frame = None
                if q.report_shape == "summary" and not res.data.empty:
                    summary = build_summary(res, q)
                    if summary is not None:
                        summaries[qid] = summary
                        frame = standardize_summary(res, summary)
                if frame is None:
                    frame = standardize_query_result(res, q)
                per_report_std[qid] = frame
                if q.in_totals:   # Day/Night are parts of Overall: never count them twice
                    std_frames.append(frame)
            except Exception as exc:
                log.exception("Standardization failed for '%s'", qid)
                res.warnings.append(f"Standardization failed: {sanitize_error(exc)}")
                res.status = ConnectionStatus.WARNING
            res.warnings = list(dict.fromkeys(res.warnings))  # no duplicates on re-assemble
        standardized = combine(std_frames)
        report_tables = self._report_tables(window, query_results)

        checks = {}
        for qid, res in query_results.items():
            ctx = CheckContext(query_id=qid, data=res.data,
                               standardized=per_report_std.get(qid, pd.DataFrame()),
                               summary=summaries.get(qid), window=window)
            checks[qid] = run_checks(res, REPORT_RULES.get(qid), ctx)

        source_health = self._source_health(query_results)
        database_health = self._database_health(query_results)
        return DashboardData(window=window, refreshed_at=datetime.now(window.now.tzinfo),
                             standardized=standardized, query_results=query_results,
                             database_health=database_health, source_health=source_health,
                             config_warnings=list(self.config.warnings),
                             data_source_mode=self.mode, summaries=summaries,
                             report_checks=checks, report_tables=report_tables)

    # ------------------------------------------------------------------ report tables
    def _report_tables(self, window: TimeWindow, query_results: dict[str, QueryResult]) -> dict:
        """One display table per report, coloured against D-1 (saved locally)."""
        settings = self.config.settings
        today = report_date(settings, window.start_of_day.date())   # reports show D-1
        save = self.mode != "csv"   # CSV files don't change by themselves: never snapshot them
        # (DB mode: the dated D-1 copy is written by _cached_query when the DB is queried)
        tables = {}
        for qid, res in query_results.items():
            q = self.config.queries[qid]
            if q.table is None or res.succeeded_at is None or res.data.empty:
                continue
            try:
                tables[qid] = build_report_table(qid, res.data, q.table,
                                                 load_previous(settings, qid, today))
            except Exception as exc:
                log.exception("Building the report table failed for '%s'", qid)
                res.warnings.append(f"Report table failed: {sanitize_error(exc)}")
        if save:
            prune_history(settings, today)
        return tables

    # ------------------------------------------------------------------ health
    def _source_health(self, qr: dict[str, QueryResult]) -> list[SourceHealth]:
        out: list[SourceHealth] = []
        for qid, r in qr.items():
            q = self.config.queries[qid]
            db = self.config.databases[q.source]
            last_ok = self.health.record(f"query:{qid}", r.succeeded_at)
            summary = r.error_summary or ("; ".join(r.warnings) if r.warnings else None)
            stype = (f"CSV file ({qid}.csv)" if r.source_type == "csv"
                     else f"database ({r.source_type})")
            out.append(SourceHealth(source_name=qid, display_name=r.display_name,
                                    source_type=stype,
                                    enabled=q.enabled and db.enabled, status=r.status,
                                    last_successful_fetch=last_ok, last_attempt=r.attempted_at,
                                    records_received=r.row_count,
                                    execution_seconds=r.execution_seconds,
                                    error_summary=summary, parent=q.source))
        return out

    def _database_health(self, qr: dict[str, QueryResult]) -> list[SourceHealth]:
        out: list[SourceHealth] = []
        for key, db in self.config.databases.items():
            results = [r for r in qr.values() if r.source_name == key]
            if self.mode == "csv":
                # The database was not contacted; never report it as healthy.
                out.append(SourceHealth(
                    source_name=key, display_name=db.display_name, source_type=db.type,
                    enabled=db.enabled, status=ConnectionStatus.NOT_VERIFIED,
                    records_received=0,
                    error_summary="CSV test mode: database not contacted"))
                continue
            statuses = [r.status for r in results] if db.enabled else [ConnectionStatus.DISABLED]
            status = aggregate_database_status(statuses) if results else (
                ConnectionStatus.DISABLED if not db.enabled else ConnectionStatus.NOT_VERIFIED)
            attempts = [r.attempted_at for r in results if r.attempted_at]
            successes = [r.succeeded_at for r in results if r.succeeded_at]
            last_ok = self.health.record(f"db:{key}", max(successes) if successes else None)
            times = [r.execution_seconds for r in results if r.execution_seconds is not None]
            errors = sorted({r.error_summary for r in results if r.error_summary})
            out.append(SourceHealth(source_name=key, display_name=db.display_name,
                                    source_type=db.type, enabled=db.enabled, status=status,
                                    last_successful_fetch=last_ok,
                                    last_attempt=max(attempts) if attempts else None,
                                    records_received=sum(r.row_count for r in results),
                                    execution_seconds=round(sum(times), 3) if times else None,
                                    error_summary="; ".join(errors) if errors else None))
        return out

    # ------------------------------------------------------------------ misc
    def source_detail(self, data: DashboardData, query_id: str) -> pd.DataFrame:
        res = data.query_results.get(query_id)
        return res.data if res is not None else pd.DataFrame()

    def configuration_summary(self) -> pd.DataFrame:
        rows = []
        for qid, q in self.config.queries.items():
            rows.append({"query_id": qid, "display_name": q.display_name, "source": q.source,
                         "category": q.category, "enabled": q.enabled,
                         "today_filter": q.date_filter.column if q.date_filter.enabled else "not configured",
                         "status_column": q.status_column or "not configured",
                         "timestamp_column": q.timestamp_column or "not configured",
                         "count_column": q.count_column or "1 per row",
                         "max_rows": q.max_rows})
        return pd.DataFrame(rows)
