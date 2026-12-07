"""Typed result objects shared between backend and frontend."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum

import pandas as pd


class ConnectionStatus(str, Enum):
    HEALTHY = "Healthy"
    WARNING = "Warning"
    FAILED = "Failed"
    DISABLED = "Disabled"
    NOT_VERIFIED = "Not Verified"
    CSV_LOADED = "CSV Loaded"  # offline test mode: file read, DB not contacted


class RecordStatus(str, Enum):
    SUCCESSFUL = "Successful"
    FAILED = "Failed"
    PENDING = "Pending"
    OTHER = "Other"
    UNKNOWN = "Unknown"  # status column not configured


class CheckStatus(str, Enum):
    """Outcome of the report conditions (System Highlights)."""

    CORRECT = "Correct"
    NOT_CORRECT = "Not correct"
    CHECK_ERROR = "Check error"          # a condition raised an exception
    NO_CONDITIONS = "No conditions yet"  # nothing defined: never assumed correct
    NOT_PUBLISHED = "Not published"      # report failed to fetch / skipped


STANDARD_COLUMNS = [
    "source_name",
    "source_type",
    "record_date",
    "record_time",
    "category",
    "status",
    "record_count",
    "description",
    "raw_reference",
    "fetched_at",
]


@dataclass(frozen=True)
class TimeWindow:
    start_of_day: datetime
    end_of_day: datetime
    now: datetime
    timezone: str

    @property
    def date_label(self) -> str:
        return self.start_of_day.strftime("%d %b %Y")


@dataclass
class QueryResult:
    """Outcome of one query. Holds only picklable, sanitized data."""

    query_id: str
    display_name: str
    source_name: str  # database source key
    source_type: str  # e.g. oracle
    category: str
    status: ConnectionStatus
    data: pd.DataFrame = field(default_factory=pd.DataFrame)
    row_count: int = 0
    truncated: bool = False
    execution_seconds: float | None = None
    attempted_at: datetime | None = None
    succeeded_at: datetime | None = None
    error_summary: str | None = None
    warnings: list[str] = field(default_factory=list)
    date_filter_applied: bool = False
    status_configured: bool = False
    timestamp_configured: bool = False
    # DB mode, rows served from the CSV cache (data/<query_id>.csv) instead of a new
    # DB query: when that CSV was fetched from the DB.
    saved_copy_at: datetime | None = None
    # When the DB is next queried for this report (None: on the next load)
    next_refresh_at: datetime | None = None
    # True when the DB fetch failed and the last saved CSV is shown instead
    stale: bool = False
    # Set when older CSV data is shown because the latest DB refresh has not
    # happened yet: why (DB failed / still fetching / another user is fetching)
    refresh_pending: str | None = None
    data_day: date | None = None      # the report date of the CSV's data, when known


@dataclass
class SummaryReport:
    """Per-node view of a pre-aggregated report (report_shape: summary)."""

    query_id: str
    display_name: str
    dimension_label: str
    nodes: pd.DataFrame          # one row per source row; duplicates kept and flagged
    buckets: pd.DataFrame        # bucket, record_count (ordered as configured)
    bucket_by_node: pd.DataFrame  # node_label, bucket, record_count
    metric_columns: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)  # data-quality notes


@dataclass
class SourceHealth:
    source_name: str
    display_name: str
    source_type: str
    enabled: bool
    status: ConnectionStatus
    last_successful_fetch: datetime | None = None
    last_attempt: datetime | None = None
    records_received: int = 0
    execution_seconds: float | None = None
    error_summary: str | None = None
    parent: str | None = None  # database key for queries


@dataclass
class ConditionResult:
    name: str
    description: str = ""
    passed: bool | None = None   # None when the check raised an error
    error: str | None = None


@dataclass
class GraphCheck:
    graph_id: str
    title: str
    status: CheckStatus
    conditions: list[ConditionResult] = field(default_factory=list)


@dataclass
class ReportCheck:
    query_id: str
    display_name: str
    status: CheckStatus
    conditions: list[ConditionResult] = field(default_factory=list)
    graphs: list[GraphCheck] = field(default_factory=list)

    @property
    def needs_attention(self) -> bool:
        return self.status in (CheckStatus.NOT_CORRECT, CheckStatus.CHECK_ERROR)

    @property
    def failing_graphs(self) -> list[GraphCheck]:
        return [g for g in self.graphs
                if g.status in (CheckStatus.NOT_CORRECT, CheckStatus.CHECK_ERROR)]


@dataclass
class DashboardData:
    """Everything the UI needs for one refresh. Safe to cache (no connections/secrets)."""

    window: TimeWindow
    refreshed_at: datetime
    standardized: pd.DataFrame
    query_results: dict[str, QueryResult]
    database_health: list[SourceHealth]
    source_health: list[SourceHealth]
    config_warnings: list[str] = field(default_factory=list)
    data_source_mode: str = "db"
    summaries: dict[str, SummaryReport] = field(default_factory=dict)
    report_checks: dict[str, ReportCheck] = field(default_factory=dict)
    # query_id -> src.daily_reports.ReportTable (the one table shown per report)
    report_tables: dict[str, object] = field(default_factory=dict)

    # ---- System Highlights helpers
    def fetch_failed(self) -> list[QueryResult]:
        """Enabled reports that did not load (failed, or not configured), and reports
        whose DB fetch failed so the last saved CSV is shown (stale)."""
        return [r for r in self.query_results.values()
                if r.stale or r.status in (ConnectionStatus.FAILED, ConnectionStatus.NOT_VERIFIED)]

    def published(self) -> list[QueryResult]:
        return [r for r in self.query_results.values() if r.succeeded_at is not None]

    def not_correct(self) -> list[ReportCheck]:
        return [c for c in self.report_checks.values() if c.needs_attention]

    def highlight_count(self) -> int:
        return len(self.fetch_failed()) + len(self.not_correct())
