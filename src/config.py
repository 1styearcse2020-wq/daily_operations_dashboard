"""Configuration loading and startup validation.

Loads .env using the standard library and the YAML files in config/. YAML never contains
secrets: only names of environment variables. Secrets are read lazily by the
backend connection manager and are never stored on these config objects.
"""
from __future__ import annotations

import os
import re
from dataclasses import replace, dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = PROJECT_ROOT / "config"

SUPPORTED_DB_TYPES = {"oracle", "mysql", "postgresql"}
SUPPORTED_SOURCE_MODES = {"db", "csv"}
IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")
_BIND_RE = re.compile(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)")


class ConfigError(ValueError):
    """Raised when configuration is invalid."""


# --------------------------------------------------------------------------- models
@dataclass(frozen=True)
class DatabaseConfig:
    key: str
    display_name: str
    type: str
    enabled: bool
    host_env: str | None = None
    port: int | None = None
    port_env: str | None = None
    service_name_env: str | None = None
    database_name_env: str | None = None
    dsn_env: str | None = None
    username_env: str | None = None
    password_env: str | None = None
    connection_timeout_seconds: int = 10
    query_timeout_seconds: int = 60
    pool_size: int = 4
    max_overflow: int = 2
    pool_recycle_seconds: int = 1800
    options: dict[str, Any] = field(default_factory=dict)

    def env_names(self) -> list[str]:
        return [n for n in (self.host_env, self.port_env, self.service_name_env,
                            self.database_name_env, self.dsn_env, self.username_env,
                            self.password_env) if n]


@dataclass(frozen=True)
class DateFilter:
    enabled: bool = False
    column: str | None = None


@dataclass(frozen=True)
class SummaryConfig:
    """Mapping for pre-aggregated reports (one row per node/dimension).

    Columns are matched case-insensitively and used only in pandas, never in SQL.
    """
    dimension_column: str
    total_column: str
    failed_column: str | None = None
    dimension_label: str = "Node"
    bucket_columns: tuple[str, ...] = ()
    metric_columns: tuple[str, ...] = ()
    check_total: bool = True  # expect sum(buckets) + failed == total per row


@dataclass(frozen=True)
class HighlightRule:
    """Fixed cell highlight: these rows (matched on the first key column) x these columns."""
    rows: tuple[str, ...]
    columns: tuple[str, ...]
    tone: str = "good"          # good (green), warn (orange) or month (yellow)
    # Optional: colour by comparing sums. The sum of these columns (key columns left
    # out) in the matched row is compared with the same sum in the compare_to row:
    # less is orange, equal or more is green. ``tone`` is used when either is missing.
    compare_to: str | None = None


@dataclass(frozen=True)
class TableConfig:
    """How a report is shown: one table, laid out like the daily report image.

    Columns are matched case-insensitively and used only in pandas, never in SQL.
    """
    title: str
    key_columns: tuple[str, ...] = ()              # identify a row (D-1 matching)
    columns: tuple[tuple[str, str], ...] = ()      # (data column, header shown), in order
    percent_columns: tuple[str, ...] = ()          # shown as "12.5%"
    ftd_column: str | None = None                  # FTD / MTD / Failed colouring (task reports)
    mtd_column: str | None = None
    failed_ftd_column: str | None = None
    failed_mtd_column: str | None = None
    highlights: tuple[HighlightRule, ...] = ()
    footer: str = ""
    # Fixed row order, as in the daily report email: one entry per row, the values of
    # key_columns ("GIS | GIS FTTH DB"). Rows not listed are shown after these.
    row_order: tuple[tuple[str, ...], ...] = ()
    # Date columns shown as date_format (e.g. 02-Dec-2026), whatever format the DB/CSV gives.
    date_columns: tuple[str, ...] = ()
    date_format: str = "%d-%b-%Y"
    # Sort the rows on one column (dates and numbers sort by value), e.g. newest date first.
    sort_column: str | None = None
    sort_descending: bool = False

    @property
    def colours_by_rules(self) -> bool:
        return bool(self.ftd_column and self.mtd_column)


@dataclass(frozen=True)
class QueryConfig:
    query_id: str
    display_name: str
    source: str
    sql: str
    category: str = "General"
    enabled: bool = True
    parameters: dict[str, Any] = field(default_factory=dict)
    date_filter: DateFilter = field(default_factory=DateFilter)
    timestamp_column: str | None = None
    status_column: str | None = None
    count_column: str | None = None
    description_column: str | None = None
    reference_column: str | None = None
    max_rows: int = 50000
    expected_columns: tuple[str, ...] = ()
    allowed_identifiers: tuple[str, ...] = ()
    status_mapping: dict[str, tuple[str, ...]] = field(default_factory=dict)
    report_shape: str = "rows"  # "rows" (row-level records) or "summary" (pre-aggregated)
    summary: SummaryConfig | None = None
    table: TableConfig | None = None
    # False: the report is not added to the Overview totals / Detailed Data
    # (Day and Night are parts of the Overall report; Non-field rows are not records)
    in_totals: bool = True
    # How often this report is queried from the DB (overrides app.refresh_frequency)
    refresh_frequency: str | None = None


@dataclass(frozen=True)
class AppSettings:
    title: str = "Daily Operations Dashboard"
    timezone: str = "Asia/Kolkata"
    cache_ttl_seconds: int = 300
    max_display_rows: int = 5000
    max_download_rows: int = 50000
    max_parallel_workers: int = 6
    bind_naive_datetimes: bool = True
    log_directory: str = "logs"
    log_file_name: str = "dashboard.log"
    log_level: str = "INFO"
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 5
    data_folder: str = "data"
    # "db" (default, Oracle via python-oracledb) or "csv" (offline test mode that
    # reads <csv_folder>/<query_id>.csv instead of querying the database)
    data_source_mode: str = "csv"
    csv_folder: str = "data"
    csv_encoding: str = "utf-8-sig"
    csv_required: bool = False  # False: a missing CSV skips that report instead of failing
    theme: str = "airtel"  # folder under themes/; override with THEME in .env
    # D-1 comparison for the report tables (see src/daily_reports.py)
    history_folder: str = "data/history"     # one sub-folder per day: <YYYY-MM-DD>/<report>.csv
    history_keep_days: int = 45              # older day folders are deleted
    # DB mode: every SQL report is written to <csv_folder>/<query_id>.csv and all
    # users read that CSV. The DB is queried again only when refresh_frequency has
    # passed (see src/csv_cache.py). "1d" = once a day, "4h", "30m", "0" = every load.
    refresh_frequency: str = "1d"
    refresh_start_time: str = "00:00"        # refresh windows start at this local time
    refresh_retry_seconds: int = 900         # after a failed / empty fetch, wait this long
    fetch_lock_wait_seconds: int = 60        # how long others wait while one user fetches
    # A page never waits longer than this for the database. Slower fetches carry on
    # in the background and write the CSV; the page shows the last CSV meanwhile.
    fetch_wait_seconds: int = 45
    previous_day_folder: str = "data/previous"  # hand-placed D-1 files, used when history has none
    report_day_offset: int = 1               # the reports show D-1: data date = run date - 1
    data_source_origin: str = "config/ui_config.yaml"  # where data_source_mode came from


def setting(settings, name: str):
    """settings.<name>, or AppSettings' default when the object has no such field (an
    AppSettings built by older code that is still in memory after an update)."""
    try:
        return getattr(settings, name)
    except AttributeError:
        return AppSettings.__dataclass_fields__[name].default


@dataclass(frozen=True)
class AppConfig:
    settings: AppSettings
    databases: dict[str, DatabaseConfig]
    queries: dict[str, QueryConfig]
    warnings: tuple[str, ...] = ()


# --------------------------------------------------------------------------- helpers

def _env_bool(name: str, default) -> bool:
    """An on/off setting that .env may override (true/false, yes/no, 1/0)."""
    raw = os.getenv(name)
    value = default if raw is None or raw.strip() == "" else raw
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")

def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Missing configuration file: {path.name}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must contain a mapping at the top level")
    return data


def validate_identifier(name: str, allowlist: tuple[str, ...] | list[str] | None = None) -> str:
    """Validate a SQL identifier (column/table). Raises ConfigError when unsafe.

    Identifiers are never bound as values; they are validated here and then
    interpolated. When an allowlist is given the name must be in it
    (case-insensitive).
    """
    if not isinstance(name, str) or not IDENTIFIER_RE.match(name):
        raise ConfigError(f"Unsafe or invalid SQL identifier: {name!r}")
    if allowlist:
        if name.upper() not in {a.upper() for a in allowlist}:
            raise ConfigError(f"Identifier {name!r} is not in the allowlist")
    return name


def bind_names(sql: str) -> set[str]:
    """Return bind-variable names (:name) used in SQL, ignoring string literals."""
    no_literals = re.sub(r"'(?:''|[^'])*'", "''", sql)
    return set(_BIND_RE.findall(no_literals))


def _tuple(value: Any) -> tuple:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return (value,)


# --------------------------------------------------------------------------- parsing
def _parse_settings(raw: dict[str, Any]) -> AppSettings:
    app = raw.get("app", {}) or {}
    log = raw.get("logging", {}) or {}
    export = raw.get("export", {}) or {}
    return AppSettings(
        title=str(app.get("title", "Daily Operations Dashboard")),
        timezone=str(os.getenv("DASHBOARD_TIMEZONE") or app.get("timezone", "Asia/Kolkata")),
        cache_ttl_seconds=int(app.get("cache_ttl_seconds", 300)),
        max_display_rows=int(app.get("max_display_rows", 5000)),
        max_download_rows=int(app.get("max_download_rows", 50000)),
        max_parallel_workers=int(app.get("max_parallel_workers", 6)),
        bind_naive_datetimes=bool(app.get("bind_naive_datetimes", True)),
        log_directory=str(log.get("directory", "logs")),
        log_file_name=str(log.get("file_name", "dashboard.log")),
        log_level=str(os.getenv("LOG_LEVEL") or log.get("level", "INFO")),
        log_max_bytes=int(log.get("max_bytes", 5 * 1024 * 1024)),
        log_backup_count=int(log.get("backup_count", 5)),
        data_folder=str(export.get("data_folder", "data")),
        data_source_mode=str(os.getenv("DATA_SOURCE_MODE") or app.get("data_source_mode", "csv"))
        .strip().lower(),
        csv_folder=str(os.getenv("CSV_DATA_FOLDER") or app.get("csv_folder")
                       or export.get("data_folder", "data")),
        csv_encoding=str(app.get("csv_encoding", "utf-8-sig")),
        csv_required=bool(app.get("csv_required", False)),
        theme=str(os.getenv("THEME") or app.get("theme", "airtel")).strip(),
        history_folder=str(os.getenv("HISTORY_FOLDER") or app.get("history_folder", "data/history")),
        history_keep_days=int(app.get("history_keep_days", 45)),
        refresh_frequency=str(os.getenv("DATA_REFRESH_FREQUENCY")
                              or app.get("refresh_frequency", "1d")).strip().lower(),
        refresh_start_time=str(os.getenv("DATA_REFRESH_START_TIME")
                               or app.get("refresh_start_time", "00:00")).strip(),
        refresh_retry_seconds=int(app.get("refresh_retry_seconds", 900)),
        fetch_lock_wait_seconds=int(app.get("fetch_lock_wait_seconds", 60)),
        fetch_wait_seconds=int(os.getenv("FETCH_WAIT_SECONDS") or app.get("fetch_wait_seconds", 45)),
        previous_day_folder=str(os.getenv("PREVIOUS_DAY_FOLDER")
                                or app.get("previous_day_folder", "data/previous")),
        report_day_offset=int(app.get("report_day_offset", 1)),
    )


def _parse_databases(raw: dict[str, Any]) -> dict[str, DatabaseConfig]:
    out: dict[str, DatabaseConfig] = {}
    for key, item in (raw.get("databases") or {}).items():
        if not isinstance(item, dict):
            raise ConfigError(f"Database '{key}' must be a mapping")
        forbidden = {"password", "username", "host", "dsn", "user"} & set(item)
        if forbidden:
            raise ConfigError(
                f"Database '{key}' contains literal credential keys {sorted(forbidden)}; "
                "use *_env references instead")
        db_type = str(item.get("type", "")).lower()
        if db_type not in SUPPORTED_DB_TYPES:
            raise ConfigError(f"Database '{key}' has unsupported type '{db_type}'")
        out[key] = DatabaseConfig(
            key=key,
            display_name=str(item.get("display_name", key)),
            type=db_type,
            enabled=bool(item.get("enabled", True)),
            host_env=item.get("host_env"),
            port=int(item["port"]) if item.get("port") is not None else None,
            port_env=item.get("port_env"),
            service_name_env=item.get("service_name_env"),
            database_name_env=item.get("database_name_env"),
            dsn_env=item.get("dsn_env"),
            username_env=item.get("username_env"),
            password_env=item.get("password_env"),
            connection_timeout_seconds=int(item.get("connection_timeout_seconds", 10)),
            query_timeout_seconds=int(item.get("query_timeout_seconds", 60)),
            pool_size=int(item.get("pool_size", 4)),
            max_overflow=int(item.get("max_overflow", 2)),
            pool_recycle_seconds=int(item.get("pool_recycle_seconds", 1800)),
            options=dict(item.get("options") or {}),
        )
    return out


def _parse_queries(raw: dict[str, Any]) -> dict[str, QueryConfig]:
    defaults = raw.get("defaults", {}) or {}
    default_mapping = defaults.get("status_mapping", {}) or {}
    default_max = int(defaults.get("max_rows", 50000))
    out: dict[str, QueryConfig] = {}
    for qid, item in (raw.get("queries") or {}).items():
        if not isinstance(item, dict):
            raise ConfigError(f"Query '{qid}' must be a mapping")
        df_raw = item.get("date_filter") or {}
        mapping = item.get("status_mapping") or default_mapping
        out[qid] = QueryConfig(
            query_id=qid,
            display_name=str(item.get("display_name", qid)),
            source=str(item.get("source", "")),
            sql=str(item.get("sql", "")).strip(),
            category=str(item.get("category", "General")),
            enabled=bool(item.get("enabled", True)),
            parameters=dict(item.get("parameters") or {}),
            date_filter=DateFilter(enabled=bool(df_raw.get("enabled", False)),
                                   column=df_raw.get("column")),
            timestamp_column=item.get("timestamp_column"),
            status_column=item.get("status_column"),
            count_column=item.get("count_column"),
            description_column=item.get("description_column"),
            reference_column=item.get("reference_column"),
            max_rows=int(item.get("max_rows", default_max)),
            expected_columns=_tuple(item.get("expected_columns")),
            allowed_identifiers=_tuple(item.get("allowed_identifiers")),
            status_mapping={k: tuple(str(v).upper() for v in _tuple(vals))
                            for k, vals in mapping.items()},
            report_shape=str(item.get("report_shape", "rows")).lower(),
            summary=_parse_summary(item.get("summary")),
            table=_parse_table(qid, item.get("table")),
            in_totals=bool(item.get("in_totals", True)),
            refresh_frequency=(str(item["refresh_frequency"]).strip().lower()
                               if item.get("refresh_frequency") not in (None, "") else None),
        )
    return out


def _parse_table(qid: str, raw: Any) -> TableConfig | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ConfigError(f"Query '{qid}': table must be a mapping")
    cols = raw.get("columns") or []
    pairs: list[tuple[str, str]] = []
    for c in cols:
        if isinstance(c, dict) and len(c) == 1:
            (k, v), = c.items()
            pairs.append((str(k), str(v)))
        elif isinstance(c, str):
            pairs.append((c, c))
        else:
            raise ConfigError(f"Query '{qid}': table.columns entries must be "
                              "'COLUMN' or 'COLUMN: Header'")
    rules = []
    for h in raw.get("highlights") or []:
        if not isinstance(h, dict):
            raise ConfigError(f"Query '{qid}': table.highlights entries must be mappings")
        tone = str(h.get("tone", "good")).lower()
        if tone not in ("good", "warn", "month"):
            raise ConfigError(f"Query '{qid}': highlight tone must be good, warn or month")
        cmp = h.get("compare_to")
        rules.append(HighlightRule(tuple(str(r) for r in _tuple(h.get("rows"))),
                                   tuple(str(c) for c in _tuple(h.get("columns"))), tone,
                                   str(cmp).strip() if cmp not in (None, "") else None))
    colour = raw.get("colour_rules") or {}
    sort = raw.get("sort") or {}
    if isinstance(sort, str):
        sort = {"column": sort}
    if not isinstance(sort, dict):
        raise ConfigError(f"Query '{qid}': table.sort must be 'COLUMN' or {{column: X, order: desc}}")
    order = str(sort.get("order") or "asc").lower()
    if order not in ("asc", "desc"):
        raise ConfigError(f"Query '{qid}': table.sort.order must be asc or desc")
    return TableConfig(
        title=str(raw.get("title") or qid),
        key_columns=tuple(str(c) for c in _tuple(raw.get("key_columns"))),
        columns=tuple(pairs),
        percent_columns=tuple(str(c) for c in _tuple(raw.get("percent_columns"))),
        ftd_column=colour.get("ftd_column"),
        mtd_column=colour.get("mtd_column"),
        failed_ftd_column=colour.get("failed_ftd_column"),
        failed_mtd_column=colour.get("failed_mtd_column"),
        highlights=tuple(rules),
        footer=str(raw.get("footer") or ""),
        row_order=tuple(
            tuple(str(v).strip() for v in (r if isinstance(r, (list, tuple)) else str(r).split("|")))
            for r in (raw.get("row_order") or [])),
        date_columns=tuple(str(c) for c in _tuple(raw.get("date_columns"))),
        date_format=str(raw.get("date_format") or "%d-%b-%Y"),
        sort_column=str(sort["column"]) if sort.get("column") else None,
        sort_descending=order == "desc",
    )


def _parse_summary(raw: Any) -> SummaryConfig | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("summary must be a mapping")
    return SummaryConfig(
        dimension_column=str(raw.get("dimension_column", "")),
        total_column=str(raw.get("total_column", "")),
        failed_column=raw.get("failed_column"),
        dimension_label=str(raw.get("dimension_label", "Node")),
        bucket_columns=tuple(str(c) for c in _tuple(raw.get("bucket_columns"))),
        metric_columns=tuple(str(c) for c in _tuple(raw.get("metric_columns"))),
        check_total=bool(raw.get("check_total", True)),
    )


# --------------------------------------------------------------------------- validation
def validate_config(cfg: AppConfig) -> list[str]:
    """Validate cross-references. Raises ConfigError on fatal issues, returns warnings."""
    warnings: list[str] = []
    try:
        ZoneInfo(cfg.settings.timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(f"Unknown timezone '{cfg.settings.timezone}' (install tzdata on Windows)") from exc

    if cfg.settings.data_source_mode not in SUPPORTED_SOURCE_MODES:
        raise ConfigError(f"data_source_mode must be one of {sorted(SUPPORTED_SOURCE_MODES)}, "
                          f"got '{cfg.settings.data_source_mode}'")
    if cfg.settings.data_source_mode == "csv":
        warnings.append("CSV test mode: data is read from CSV files in "
                        f"'{cfg.settings.csv_folder}'. The database is NOT contacted.")

    from src.theme import load_theme  # local import: theme imports config
    load_theme(cfg.settings.theme)  # raises ConfigError for a missing/incomplete theme

    if cfg.settings.cache_ttl_seconds < 0:
        raise ConfigError("cache_ttl_seconds must be >= 0")
    from src.csv_cache import parse_frequency, parse_start_time  # local: csv_cache imports config
    parse_frequency(cfg.settings.refresh_frequency, "app.refresh_frequency")
    parse_start_time(cfg.settings.refresh_start_time)
    if cfg.settings.refresh_retry_seconds < 0:
        raise ConfigError("refresh_retry_seconds must be >= 0")

    for db in cfg.databases.values():
        if db.type == "oracle" and not (db.dsn_env or (db.host_env and db.service_name_env)):
            raise ConfigError(f"Oracle source '{db.key}' needs dsn_env or host_env + service_name_env")
        if db.type in {"mysql", "postgresql"} and not (db.host_env and db.database_name_env):
            raise ConfigError(f"Source '{db.key}' needs host_env and database_name_env")
        if not db.username_env or not db.password_env:
            raise ConfigError(f"Source '{db.key}' needs username_env and password_env")
        if db.pool_size < 1 or db.max_overflow < 0:
            raise ConfigError(f"Source '{db.key}' has invalid pool settings")

    for q in cfg.queries.values():
        if not q.sql:
            raise ConfigError(f"Query '{q.query_id}' has no SQL")
        if q.source not in cfg.databases:
            raise ConfigError(f"Query '{q.query_id}' references unknown source '{q.source}'")
        if q.max_rows < 1:
            raise ConfigError(f"Query '{q.query_id}' max_rows must be >= 1")
        first_word = q.sql.lstrip("( \n\t").split(None, 1)[0].upper() if q.sql.strip() else ""
        if first_word not in {"SELECT", "WITH"}:
            raise ConfigError(f"Query '{q.query_id}' must be a read-only SELECT/WITH statement")
        if ";" in q.sql.rstrip().rstrip(";"):
            raise ConfigError(f"Query '{q.query_id}' must contain a single statement")
        for col_field in ("timestamp_column", "status_column", "count_column",
                          "description_column", "reference_column"):
            col = getattr(q, col_field)
            if col:
                validate_identifier(col)
        if q.date_filter.enabled:
            if not q.date_filter.column:
                raise ConfigError(f"Query '{q.query_id}' enables date_filter but has no column")
            validate_identifier(q.date_filter.column, q.allowed_identifiers or None)
            if not q.allowed_identifiers:
                warnings.append(f"Query '{q.query_id}': date_filter column is not in an "
                                "explicit allowlist (allowed_identifiers is empty)")
        if q.refresh_frequency is not None:
            parse_frequency(q.refresh_frequency, f"Query '{q.query_id}' refresh_frequency")
        if q.report_shape not in {"rows", "summary"}:
            raise ConfigError(f"Query '{q.query_id}' report_shape must be 'rows' or 'summary'")
        if q.report_shape == "summary":
            if q.summary is None or not q.summary.dimension_column or not q.summary.total_column:
                raise ConfigError(f"Query '{q.query_id}' is a summary report and needs "
                                  "summary.dimension_column and summary.total_column")
        needed = bind_names(q.sql)
        reserved = {"start_of_day", "end_of_day"}
        missing = needed - set(q.parameters) - reserved
        if missing:
            raise ConfigError(f"Query '{q.query_id}' has unbound parameters: {sorted(missing)}")
        if q.enabled and not q.date_filter.enabled and q.report_shape == "rows":
            warnings.append(f"Query '{q.query_id}': no today-filter configured; all rows "
                            "returned by the original SQL are shown (TODO: set date_filter)")

    return warnings


_DOTENV_KEYS: set[str] = set()


def _read_env_values(path: Path) -> dict[str, str]:
    """Read KEY=VALUE entries, including quoted values and inline comments."""
    if not path.is_file():
        return {}

    raw_values: dict[str, str] = {}
    key_pattern = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if entry.startswith("export "):
            entry = entry[len("export "):].lstrip()

        key, separator, raw_value = entry.partition("=")
        key = key.strip()
        if not key_pattern.fullmatch(key):
            raise ConfigError(f"Invalid .env variable name at {path}:{line_number}")
        if not separator:
            continue

        raw_value = raw_value.strip()
        if raw_value.startswith(("'", '"')):
            quote = raw_value[0]
            end = 1
            while end < len(raw_value):
                if raw_value[end] == "\\":
                    end += 2
                    continue
                if raw_value[end] == quote:
                    break
                end += 1
            if end >= len(raw_value):
                raise ConfigError(f"Unterminated quoted .env value at {path}:{line_number}")
            trailing = raw_value[end + 1:].strip()
            if trailing and not trailing.startswith("#"):
                raise ConfigError(f"Unexpected text after .env value at {path}:{line_number}")
            value = raw_value[1:end]
            if quote == '"':
                escapes = {"\\": "\\", '"': '"', "$": "$", "n": "\n", "r": "\r", "t": "\t"}
                value = re.sub(r"\\([\\\"$nrt])", lambda m: escapes[m.group(1)], value)
            else:
                value = re.sub(r"\\([\\'])", lambda m: m.group(1), value)
        else:
            value = re.sub(r"\s+#.*$", "", raw_value).strip()
        raw_values[key] = value

    def expand(match: re.Match[str]) -> str:
        name = match.group(1)
        return raw_values.get(name, os.environ.get(name, ""))

    return {key: re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", expand, value)
            for key, value in raw_values.items()}


def _load_env_file(path: Path, *, override: bool = True) -> dict[str, str]:
    """Apply .env values; optionally preserve values already set by the process."""
    global _DOTENV_KEYS
    values = _read_env_values(path)
    if not override:
        for key, value in values.items():
            os.environ.setdefault(key, value)
        return values
    for key in _DOTENV_KEYS - set(values):
        os.environ.pop(key, None)
    if values:
        os.environ.update(values)
    _DOTENV_KEYS = set(values)
    return values


def load_config(config_dir: str | Path | None = None, env_file: str | Path | None = None) -> AppConfig:
    """Load .env and YAML configuration, validate, and return an AppConfig."""
    env_path = Path(env_file) if env_file else PROJECT_ROOT / ".env"
    from_file = _load_env_file(env_path)
    cdir = Path(config_dir) if config_dir else CONFIG_DIR
    settings = _parse_settings(_read_yaml(cdir / "ui_config.yaml"))
    origin = (f"DATA_SOURCE_MODE in {env_path}" if "DATA_SOURCE_MODE" in from_file
              else "DATA_SOURCE_MODE environment variable (set in Windows / the terminal, not in .env)"
              if os.getenv("DATA_SOURCE_MODE") else "config/ui_config.yaml")
    settings = replace(settings, data_source_origin=origin)
    databases = _parse_databases(_read_yaml(cdir / "databases.yaml"))
    queries = _parse_queries(_read_yaml(cdir / "queries.yaml"))
    cfg = AppConfig(settings=settings, databases=databases, queries=queries)
    warnings = validate_config(cfg)
    return AppConfig(settings=settings, databases=databases, queries=queries,
                     warnings=tuple(warnings))


def resolve_path(p: str | Path) -> Path:
    path = Path(p)
    return path if path.is_absolute() else PROJECT_ROOT / path
