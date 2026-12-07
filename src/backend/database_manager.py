"""Executes read-only SQL against configured sources with safe resource cleanup."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import pandas as pd

from src.backend.connection_manager import ConnectionManager
from src.config import bind_names
from src.logger import get_logger

log = get_logger("database_manager")

_FETCH_CHUNK = 5000


@dataclass
class ExecutionOutput:
    frame: pd.DataFrame
    truncated: bool
    elapsed_seconds: float


def to_driver_paramstyle(sql: str, db_type: str) -> str:
    """Convert :name binds to %(name)s for pyformat drivers (MySQL/PostgreSQL).

    Oracle uses :name natively, so the SQL is passed unchanged.
    """
    if db_type == "oracle":
        return sql
    names = bind_names(sql)
    out = sql
    for name in sorted(names, key=len, reverse=True):
        out = re.sub(rf"(?<![:\w]):{name}\b", f"%({name})s", out)
    return out


class DatabaseManager:
    def __init__(self, connections: ConnectionManager):
        self.connections = connections

    def execute(self, source: str, sql: str, params: dict[str, Any] | None = None,
                max_rows: int | None = None, timeout_seconds: int | None = None) -> ExecutionOutput:
        """Run SQL and return a DataFrame.

        max_rows=None fetches everything (used by the CSV export that preserves
        the original backend behaviour). Column names are taken from the cursor
        exactly as the driver reports them, matching the original pd.read_sql.
        """
        db = self.connections.config(source)
        engine = self.connections.get_engine(source)
        timeout = timeout_seconds or db.query_timeout_seconds
        sql_to_run = to_driver_paramstyle(sql, db.type)
        used = bind_names(sql)
        bind = {k: v for k, v in (params or {}).items() if k in used}

        started = time.perf_counter()
        raw = None
        cursor = None
        try:
            raw = engine.raw_connection()  # pooled; close() returns it to the pool
            if db.type == "oracle":
                raw.driver_connection.call_timeout = int(timeout * 1000)
            cursor = raw.cursor()
            try:
                cursor.arraysize = _FETCH_CHUNK
            except Exception:  # pragma: no cover - driver without arraysize
                pass
            cursor.execute(sql_to_run, bind)
            columns = [d[0] for d in cursor.description or []]
            rows: list = []
            truncated = False
            limit = None if max_rows is None else max_rows + 1
            while True:
                size = _FETCH_CHUNK if limit is None else min(_FETCH_CHUNK, limit - len(rows))
                if size <= 0:
                    break
                chunk = cursor.fetchmany(size)
                if not chunk:
                    break
                rows.extend(chunk)
            if max_rows is not None and len(rows) > max_rows:
                rows = rows[:max_rows]
                truncated = True
            frame = pd.DataFrame.from_records(rows, columns=columns)
            elapsed = time.perf_counter() - started
            log.info("Source '%s': fetched %d rows in %.2fs%s", source, len(frame), elapsed,
                     " (truncated)" if truncated else "")
            return ExecutionOutput(frame=frame, truncated=truncated, elapsed_seconds=elapsed)
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:  # pragma: no cover
                    log.warning("Cursor close failed for source '%s'", source)
            if raw is not None:
                try:
                    raw.close()
                except Exception:  # pragma: no cover
                    log.warning("Connection release failed for source '%s'", source)

    def test_connection(self, source: str) -> float:
        db = self.connections.config(source)
        sql = "SELECT 1 FROM DUAL" if db.type == "oracle" else "SELECT 1"
        return self.execute(source, sql, max_rows=1).elapsed_seconds
