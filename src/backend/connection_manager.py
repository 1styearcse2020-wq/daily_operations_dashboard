"""Pooled SQLAlchemy engines per configured database source.

* Credentials are read from environment variables only when an engine is built
  and are passed to the driver as connect args (never in a logged URL).
* Engines (connection pools) live in this process-level manager. They are NOT
  stored in Streamlit's data cache.
"""
from __future__ import annotations

import os
import threading
from typing import Any

from src.backend.errors import DriverNotInstalledError, MissingConfigurationError
from src.config import DatabaseConfig
from src.logger import get_logger

log = get_logger("connection_manager")

_DIALECTS = {
    "oracle": ("oracle+oracledb://", "oracledb", "python-oracledb"),
    "mysql": ("mysql+pymysql://", "pymysql", "PyMySQL"),
    "postgresql": ("postgresql+psycopg://", "psycopg", "psycopg"),
}


def _env(name: str | None) -> str | None:
    if not name:
        return None
    value = os.getenv(name)
    return value.strip() if value and value.strip() else None


def missing_env_vars(db: DatabaseConfig) -> list[str]:
    """Names (never values) of required environment variables that are not set."""
    missing: list[str] = []
    for name in (db.username_env, db.password_env):
        if name and not _env(name):
            missing.append(name)
    if db.type == "oracle":
        if not _env(db.dsn_env):
            if db.host_env and db.service_name_env:
                parts = [n for n in (db.host_env, db.service_name_env) if not _env(n)]
                if parts and db.dsn_env:
                    missing.append(f"{db.dsn_env} (or {' + '.join(parts)})")
                else:
                    missing.extend(parts)
            else:
                missing.append(db.dsn_env or "dsn_env")
    else:
        for name in (db.host_env, db.database_name_env):
            if name and not _env(name):
                missing.append(name)
    return missing


def _port(db: DatabaseConfig) -> int | None:
    raw = _env(db.port_env)
    if raw:
        try:
            return int(raw)
        except ValueError as exc:
            raise MissingConfigurationError(f"{db.port_env} must be an integer") from exc
    return db.port


def build_connect_args(db: DatabaseConfig) -> dict[str, Any]:
    """Build driver connect args from env vars. Raises MissingConfigurationError."""
    missing = missing_env_vars(db)
    if missing:
        raise MissingConfigurationError(
            "Missing environment variables: " + ", ".join(sorted(set(missing))))
    user = _env(db.username_env)
    password = _env(db.password_env)
    args: dict[str, Any] = dict(db.options)
    if db.type == "oracle":
        dsn = _env(db.dsn_env)
        if not dsn:
            host = _env(db.host_env)
            service = _env(db.service_name_env)
            port = _port(db) or 1521
            dsn = f"{host}:{port}/{service}"
        args.update(user=user, password=password, dsn=dsn,
                    tcp_connect_timeout=float(db.connection_timeout_seconds))
    elif db.type == "mysql":
        args.update(host=_env(db.host_env), port=_port(db) or 3306, user=user,
                    password=password, database=_env(db.database_name_env),
                    connect_timeout=db.connection_timeout_seconds,
                    read_timeout=db.query_timeout_seconds)
    elif db.type == "postgresql":
        args.update(host=_env(db.host_env), port=_port(db) or 5432, user=user,
                    password=password, dbname=_env(db.database_name_env),
                    connect_timeout=db.connection_timeout_seconds,
                    options=f"-c statement_timeout={db.query_timeout_seconds * 1000}")
    return args


class ConnectionManager:
    """Thread-safe lazy engine registry."""

    def __init__(self, databases: dict[str, DatabaseConfig]):
        self._databases = databases
        self._engines: dict[str, Any] = {}
        self._lock = threading.Lock()

    def config(self, key: str) -> DatabaseConfig:
        return self._databases[key]

    def get_engine(self, key: str):
        with self._lock:
            engine = self._engines.get(key)
            if engine is not None:
                return engine
            db = self._databases[key]
            url, module, pkg = _DIALECTS[db.type]
            try:
                __import__(module)
            except ImportError as exc:
                raise DriverNotInstalledError(f"Database driver '{pkg}' is not installed") from exc
            from sqlalchemy import create_engine  # local import keeps UI import-light

            connect_args = build_connect_args(db)
            engine = create_engine(
                url,
                connect_args=connect_args,
                pool_size=db.pool_size,
                max_overflow=db.max_overflow,
                pool_pre_ping=True,
                pool_recycle=db.pool_recycle_seconds,
                pool_timeout=max(db.connection_timeout_seconds, 5),
                hide_parameters=True,
            )
            del connect_args  # do not keep a reference to secrets here
            if db.type == "oracle":
                # Bound every round trip, including the pool's pre-ping on checkout,
                # so a dead connection can never block a fetch thread forever.
                from sqlalchemy import event
                ms = int(max(db.query_timeout_seconds, db.connection_timeout_seconds) * 1000)

                @event.listens_for(engine, "connect")
                def _set_call_timeout(dbapi_conn, _record, ms=ms):
                    try:
                        dbapi_conn.call_timeout = ms
                    except Exception:  # pragma: no cover - driver without call_timeout
                        pass
            self._engines[key] = engine
            log.info("Created connection pool for source '%s' (%s, pool_size=%s, max_overflow=%s)",
                     key, db.type, db.pool_size, db.max_overflow)
            return engine

    def dispose(self, key: str | None = None) -> None:
        with self._lock:
            keys = [key] if key else list(self._engines)
            for k in keys:
                engine = self._engines.pop(k, None)
                if engine is not None:
                    engine.dispose()
                    log.info("Disposed connection pool for source '%s'", k)
