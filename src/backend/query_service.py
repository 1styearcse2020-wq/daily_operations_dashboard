"""Builds and runs configured queries, producing sanitized QueryResult objects."""
from __future__ import annotations

from datetime import datetime

from src.backend.connection_manager import missing_env_vars
from src.backend.database_manager import DatabaseManager
from src.backend.errors import sanitize_error
from src.config import AppConfig, QueryConfig, validate_identifier
from src.logger import get_logger
from src.models import ConnectionStatus, QueryResult, TimeWindow

log = get_logger("query_service")


def build_sql(query: QueryConfig) -> str:
    """Return the SQL to execute.

    Without a date filter the original SQL is returned unchanged. With a date
    filter, the original SQL is wrapped so its logic is untouched, and a
    sargable range predicate (no TRUNC/CAST on the column) is added with bind
    parameters. The column name is validated against the identifier rules and
    the query's allowlist before being interpolated.
    """
    sql = query.sql.strip().rstrip(";").strip()
    if not query.date_filter.enabled:
        return sql
    col = validate_identifier(query.date_filter.column or "", query.allowed_identifiers or None)
    return (f"SELECT * FROM (\n{sql}\n) q\n"
            f"WHERE q.{col} >= :start_of_day AND q.{col} < :end_of_day")


def build_params(query: QueryConfig, window: TimeWindow, naive: bool = True) -> dict:
    start, end = window.start_of_day, window.end_of_day
    if naive:
        # Oracle DATE/TIMESTAMP columns carry no timezone: bind wall-clock time
        # in the configured timezone.
        start, end = start.replace(tzinfo=None), end.replace(tzinfo=None)
    params = dict(query.parameters)
    params.update(start_of_day=start, end_of_day=end)
    return params


class QueryService:
    def __init__(self, config: AppConfig, db_manager: DatabaseManager):
        self.config = config
        self.db = db_manager

    def run(self, query_id: str, window: TimeWindow) -> QueryResult:
        q = self.config.queries[query_id]
        db_cfg = self.config.databases[q.source]
        result = QueryResult(
            query_id=q.query_id, display_name=q.display_name, source_name=q.source,
            source_type=db_cfg.type, category=q.category, status=ConnectionStatus.NOT_VERIFIED,
            date_filter_applied=q.date_filter.enabled,
            status_configured=bool(q.status_column),
            timestamp_configured=bool(q.timestamp_column or q.date_filter.column),
        )
        if not q.enabled or not db_cfg.enabled:
            result.status = ConnectionStatus.DISABLED
            result.error_summary = "Query disabled" if not q.enabled else "Source disabled"
            return result

        missing = missing_env_vars(db_cfg)
        if missing:
            result.status = ConnectionStatus.NOT_VERIFIED
            result.error_summary = "Not configured. Missing environment variables: " + \
                ", ".join(sorted(set(missing)))
            log.warning("Query '%s' skipped: %s", query_id, result.error_summary)
            return result

        result.attempted_at = datetime.now(window.now.tzinfo)
        try:
            sql = build_sql(q)
            params = build_params(q, window, self.config.settings.bind_naive_datetimes)
            out = self.db.execute(q.source, sql, params, max_rows=q.max_rows,
                                  timeout_seconds=db_cfg.query_timeout_seconds)
            result.data = out.frame
            result.row_count = len(out.frame)
            result.truncated = out.truncated
            result.execution_seconds = round(out.elapsed_seconds, 3)
            result.succeeded_at = datetime.now(window.now.tzinfo)
            result.status = ConnectionStatus.HEALTHY
            self._check_columns(q, result)
            if out.truncated:
                result.warnings.append(f"Result truncated to max_rows={q.max_rows}")
                result.status = ConnectionStatus.WARNING
        except Exception as exc:  # each query fails independently
            result.status = ConnectionStatus.FAILED
            result.error_summary = sanitize_error(exc)
            log.exception("Query '%s' on source '%s' failed", query_id, q.source)
        return result

    @staticmethod
    def _check_columns(q: QueryConfig, result: QueryResult) -> None:
        cols = {c.upper() for c in result.data.columns}
        configured = [c for c in (q.timestamp_column, q.status_column, q.count_column,
                                  q.description_column, q.reference_column) if c]
        missing_cfg = [c for c in configured if c.upper() not in cols]
        missing_expected = [c for c in q.expected_columns if c.upper() not in cols]
        if missing_cfg:
            result.warnings.append("Configured columns not in result: " + ", ".join(missing_cfg))
            result.status = ConnectionStatus.WARNING
        if missing_expected:
            result.warnings.append("Expected columns missing: " + ", ".join(missing_expected))
            result.status = ConnectionStatus.WARNING
