"""Offline CSV source (DATA_SOURCE_MODE=csv).

A controlled replacement for QueryService used for testing the dashboard
without a database connection. For each configured query it reads
<csv_folder>/<query_id>.csv, which are the files the original backend's
fetch_and_save_data() wrote (task_day.csv, task_night.csv,
task_performance.csv, nonfield_order.csv).

Results are marked with status "CSV Loaded" and source type "csv", never
"Healthy", so CSV data cannot be mistaken for a verified DB fetch.
The same per-query settings apply as in DB mode: date_filter (applied in
pandas with the same >= start / < end rule), max_rows and column checks.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from src.backend.errors import BackendError, sanitize_error
from src.backend.query_service import QueryService
from src.config import AppConfig, resolve_path
from src.data_transformer import _find_column
from src.logger import get_logger
from src.models import ConnectionStatus, QueryResult, TimeWindow

log = get_logger("csv_source_service")


class CsvSourceService:
    """Same interface as QueryService.run(query_id, window)."""

    def __init__(self, config: AppConfig, folder: str | Path | None = None):
        self.config = config
        self.folder = resolve_path(folder or config.settings.csv_folder)

    def path_for(self, query_id: str) -> Path:
        return self.folder / f"{query_id}.csv"

    def _read(self, path: Path) -> pd.DataFrame:
        try:
            return pd.read_csv(path, encoding=self.config.settings.csv_encoding, low_memory=False)
        except UnicodeDecodeError:
            # Files re-saved from Excel on Windows are often cp1252.
            log.warning("File '%s' is not %s; retrying with cp1252", path.name,
                        self.config.settings.csv_encoding)
            return pd.read_csv(path, encoding="cp1252", low_memory=False)

    def run(self, query_id: str, window: TimeWindow, apply_date_filter: bool = True) -> QueryResult:
        q = self.config.queries[query_id]
        result = QueryResult(
            query_id=q.query_id, display_name=q.display_name, source_name=q.source,
            source_type="csv", category=q.category, status=ConnectionStatus.NOT_VERIFIED,
            date_filter_applied=q.date_filter.enabled,
            status_configured=bool(q.status_column),
            timestamp_configured=bool(q.timestamp_column or q.date_filter.column),
        )
        if not q.enabled:
            result.status = ConnectionStatus.DISABLED
            result.error_summary = "Query disabled"
            return result

        path = self.path_for(query_id)
        result.attempted_at = datetime.now(window.now.tzinfo)
        started = time.perf_counter()
        try:
            if not path.is_file():
                if self.config.settings.csv_required:
                    raise BackendError(f"CSV file not found: {path.name} (expected in "
                                       f"'{self.config.settings.csv_folder}' folder)")
                # Optional in test mode: you can test with only the files you have.
                result.status = ConnectionStatus.DISABLED
                result.error_summary = (f"Skipped: no {path.name} in "
                                        f"'{self.config.settings.csv_folder}' (optional in CSV mode)")
                result.attempted_at = None
                log.info("CSV mode: %s not present, report skipped", path.name)
                return result
            df = self._read(path)
            if q.date_filter.enabled and apply_date_filter:
                col = _find_column(df, q.date_filter.column)
                if col is None:
                    raise BackendError(f"Date filter column '{q.date_filter.column}' "
                                       f"not found in {path.name}")
                ts = pd.to_datetime(df[col], errors="coerce")
                start = window.start_of_day.replace(tzinfo=None)
                end = window.end_of_day.replace(tzinfo=None)
                df = df[(ts >= start) & (ts < end)].reset_index(drop=True)
            truncated = len(df) > q.max_rows
            if truncated:
                df = df.head(q.max_rows)
            result.data = df
            result.row_count = len(df)
            result.truncated = truncated
            result.succeeded_at = datetime.now(window.now.tzinfo)
            result.status = ConnectionStatus.CSV_LOADED
            QueryService._check_columns(q, result)  # adds warnings only
            if truncated:
                result.warnings.append(f"Result truncated to max_rows={q.max_rows}")
            # keep the CSV label even when column warnings exist
            result.status = ConnectionStatus.CSV_LOADED
            log.info("Read %d rows for '%s' from %s", len(df), query_id, path)
        except Exception as exc:
            result.status = ConnectionStatus.FAILED
            result.error_summary = sanitize_error(exc)
            log.exception("CSV mode: loading '%s' failed", query_id)
        result.execution_seconds = round(time.perf_counter() - started, 3)
        return result
