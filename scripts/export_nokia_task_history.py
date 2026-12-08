"""Export one Nokia task report for the last 90 full days to per-day CSV files.

Run from the project root:
    python scripts/export_nokia_task_history.py

The Oracle connection is read from the existing .env/config/databases.yaml setup.
By default, each daily query writes only task_performance.csv (all completed tasks)
under data/task_message_history/YYYY-MM-DD/. Use --report task_day or
--report task_night to export either shift separately. nonfield_order is not
exported because its current report source has no historical date query.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.backend.connection_manager import ConnectionManager, missing_env_vars
from src.backend.database_manager import DatabaseManager
from src.config import AppConfig, load_config, resolve_path

TASKS_FOR_DAY_SQL = """
WITH task_rows AS (
    SELECT
        m.*,
        CAST(m.NE_COMPLETION_TIME AS TIMESTAMP) -
            CAST(m.RECEIVED_TIME AS TIMESTAMP) AS DOD_EXPORT_ELAPSED_INTERVAL
    FROM ILINK.SAS_RE_TASK_MESSAGE m
    WHERE m.RECEIVED_TIME >= :start_of_day
      AND m.RECEIVED_TIME < :end_of_day
      AND m.NE_COMPLETION_TIME IS NOT NULL
)
SELECT
    task_rows.*,
    ROUND(
        (EXTRACT(DAY FROM DOD_EXPORT_ELAPSED_INTERVAL) * 24) +
        EXTRACT(HOUR FROM DOD_EXPORT_ELAPSED_INTERVAL) +
        EXTRACT(MINUTE FROM DOD_EXPORT_ELAPSED_INTERVAL) / 60 +
        EXTRACT(SECOND FROM DOD_EXPORT_ELAPSED_INTERVAL) / 3600,
        2
    ) AS HRS
FROM task_rows
ORDER BY RECEIVED_TIME
"""

ELAPSED_COLUMN = "DOD_EXPORT_ELAPSED_INTERVAL"
REPORT_IDS = ("task_performance", "task_day", "task_night")


def _column_name(frame: pd.DataFrame, name: str) -> str:
    for column in frame.columns:
        if str(column).strip().upper() == name.upper():
            return str(column)
    raise ValueError(f"Query result is missing required column '{name}'")


def _write_csv(frame: pd.DataFrame, path: Path, encoding: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        frame.to_csv(temporary, index=False, encoding=encoding)
        temporary.replace(path)
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise


def export_history(
    config: AppConfig,
    manager: DatabaseManager,
    output_dir: Path,
    days: int = 90,
    today: date | None = None,
    report_id: str = "task_performance",
) -> list[tuple[date, int]]:
    """Fetch one prior date per query and write only the selected report CSV.

    Returns (report date, row count) for each day.
    """
    if days < 1:
        raise ValueError("days must be at least 1")
    if report_id not in REPORT_IDS:
        raise ValueError(f"Unknown report '{report_id}'. Choose from: {', '.join(REPORT_IDS)}")
    if today is None:
        today = datetime.now(ZoneInfo(config.settings.timezone)).date()

    source = config.queries["task_performance"].source
    timeout = config.databases[source].query_timeout_seconds
    results = []

    for offset in range(1, days + 1):
        report_day = today - timedelta(days=offset)
        start = datetime.combine(report_day, time.min)
        end = start + timedelta(days=1)
        fetched = manager.execute(
            source,
            TASKS_FOR_DAY_SQL,
            params={"start_of_day": start, "end_of_day": end},
            max_rows=None,
            timeout_seconds=timeout,
        )
        if fetched.truncated:
            raise RuntimeError(f"Oracle result was truncated for {report_day}")

        frame = fetched.frame
        received_column = _column_name(frame, "RECEIVED_TIME")
        elapsed_column = _column_name(frame, ELAPSED_COLUMN)
        received = pd.to_datetime(frame[received_column], errors="coerce")
        if received.isna().any():
            raise ValueError(f"Invalid RECEIVED_TIME value returned for {report_day}")
        if not received.empty:
            start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
            if ((received < start_ts) | (received >= end_ts)).any():
                raise ValueError(f"Oracle returned rows outside the requested date {report_day}")

        export_frame = frame.drop(columns=[elapsed_column])
        hour = received.dt.hour
        if report_id == "task_day":
            export_frame = export_frame.loc[(hour >= 8) & (hour < 21)].reset_index(drop=True)
        elif report_id == "task_night":
            export_frame = export_frame.loc[(hour >= 21) | (hour < 8)].reset_index(drop=True)
        folder = output_dir / report_day.isoformat()

        _write_csv(export_frame, folder / f"{report_id}.csv", config.settings.csv_encoding)
        results.append((report_day, len(export_frame)))

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=90,
                        help="number of complete prior dates to fetch (default: 90)")
    parser.add_argument("--report", choices=REPORT_IDS, default="task_performance",
                        help="report to export (default: task_performance)")
    parser.add_argument("--output-dir", default="data/task_message_history",
                        help="root for per-date CSVs (default: data/task_message_history)")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")

    config = load_config()
    source = config.queries["task_performance"].source
    database = config.databases[source]
    missing = missing_env_vars(database)
    if missing:
        raise SystemExit("Missing Oracle connection settings: " + ", ".join(missing))
    if not database.enabled:
        raise SystemExit(f"Oracle source '{source}' is disabled in config/databases.yaml")

    connections = ConnectionManager(config.databases)
    manager = DatabaseManager(connections)
    try:
        output_dir = resolve_path(args.output_dir)
        results = export_history(config, manager, output_dir, days=args.days,
                                 report_id=args.report)
    finally:
        connections.dispose()

    for report_day, row_count in results:
        print(f"{report_day}: {args.report}={row_count}")
    print(f"CSV files saved under {output_dir}")
    print("nonfield_order was not exported; its current report source has no historical date filter.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
