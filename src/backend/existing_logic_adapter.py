"""Adapter that preserves the behaviour of the original backend (BE Code Sample).

Original behaviour (kept):
* One Oracle connection with python-oracledb and call_timeout = 120000 ms.
* Four reports: task_day, task_night, task_performance, nonfield_order, each
  "SELECT * FROM ilink.<table>" with no filter (SQL now lives in
  config/queries.yaml, unchanged).
* Each report saved to <DATA_FOLDER>/<report_name>.csv with index=False.
* The connection is always closed at the end.

Changes:
* Credentials and DSN come from environment variables in the protected `.env`,
  never from source code.
* print() replaced by logging; errors are logged per report, so one failing
  report no longer stops the remaining ones.

CLI (run from the project root):
    python -m src.backend.existing_logic_adapter            # export all CSVs
    python -m src.backend.existing_logic_adapter --describe # list columns
"""
from __future__ import annotations

import argparse
import os
import sys

from src.backend.connection_manager import ConnectionManager, build_connect_args
from src.backend.database_manager import DatabaseManager
from src.backend.errors import sanitize_error
from src.config import AppConfig, load_config, resolve_path
from src.logger import get_logger, setup_logging

log = get_logger("existing_logic_adapter")

ORIGINAL_REPORT_IDS = ("task_day", "task_night", "task_performance", "nonfield_order")
ORIGINAL_CALL_TIMEOUT_MS = 120000


def get_oracle_connection(config: AppConfig, source: str = "ilink_reports_db"):
    """Equivalent of the original get_oracle_connection(), using env-based credentials.

    Returns a standalone python-oracledb connection. The caller must close it.
    """
    import oracledb

    db = config.databases[source]
    args = build_connect_args(db)
    connection = oracledb.connect(**args)
    connection.call_timeout = db.query_timeout_seconds * 1000 or ORIGINAL_CALL_TIMEOUT_MS
    return connection


def original_queries(config: AppConfig) -> dict[str, str]:
    """The QUERIES dict from the original file, rebuilt from config."""
    return {qid: config.queries[qid].sql for qid in ORIGINAL_REPORT_IDS if qid in config.queries}


def fetch_and_save_data(config: AppConfig | None = None) -> dict[str, str]:
    """Export every original report to CSV (full table, no row cap), as before.

    Returns {report_name: "<n> records" | "error: <summary>"}.
    """
    config = config or load_config()
    folder = resolve_path(config.settings.data_folder)
    os.makedirs(folder, exist_ok=True)
    manager = DatabaseManager(ConnectionManager(config.databases))
    outcome: dict[str, str] = {}
    try:
        for report_name, sql in original_queries(config).items():
            q = config.queries[report_name]
            log.info("Fetching data for: %s", report_name)
            try:
                out = manager.execute(q.source, sql, max_rows=None)
                csv_file = folder / f"{report_name}.csv"
                out.frame.to_csv(csv_file, index=False)
                log.info("%s: %d records saved to %s", report_name, len(out.frame), csv_file)
                outcome[report_name] = f"{len(out.frame)} records"
            except Exception as exc:
                log.exception("Report '%s' failed", report_name)
                outcome[report_name] = f"error: {sanitize_error(exc)}"
    finally:
        manager.connections.dispose()
        log.info("Database connection closed")
    return outcome


def describe_reports(config: AppConfig | None = None) -> dict[str, list[str]]:
    """List result columns of each report without fetching rows (WHERE 1=0)."""
    config = config or load_config()
    manager = DatabaseManager(ConnectionManager(config.databases))
    cols: dict[str, list[str]] = {}
    try:
        for qid, sql in original_queries(config).items():
            try:
                out = manager.execute(config.queries[qid].source,
                                      f"SELECT * FROM (\n{sql.strip()}\n) q WHERE 1 = 0", max_rows=1)
                cols[qid] = list(out.frame.columns)
            except Exception as exc:
                log.exception("Describe '%s' failed", qid)
                cols[qid] = [f"error: {sanitize_error(exc)}"]
    finally:
        manager.connections.dispose()
    return cols


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--describe", action="store_true", help="list report columns only")
    args = parser.parse_args(argv)
    config = load_config()
    s = config.settings
    setup_logging(resolve_path(s.log_directory), s.log_file_name, s.log_level,
                  s.log_max_bytes, s.log_backup_count)
    if args.describe:
        for qid, columns in describe_reports(config).items():
            print(f"{qid}: {', '.join(columns)}")
        return 0
    results = fetch_and_save_data(config)
    for name, msg in results.items():
        print(f"{name}: {msg}")
    return 1 if any(m.startswith("error") for m in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
