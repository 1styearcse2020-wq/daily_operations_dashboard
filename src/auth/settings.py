"""Settings for sign-in and the user store (config/auth.yaml + env overrides)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from src.config import (PROJECT_ROOT, ConfigError, DatabaseConfig, _parse_databases, _read_yaml,
                        resolve_path)

AUTH_FILE = PROJECT_ROOT / "config" / "auth.yaml"
STORE_MODES = ("db", "csv")


@dataclass(frozen=True)
class AuthSettings:
    user_store: str = "csv"
    csv_folder: Path = PROJECT_ROOT / "data" / "user_accounts"
    seed_file: Path | None = PROJECT_ROOT / "config" / "users_seed.csv"   # starting users
    idle_timeout_minutes: int = 15
    max_failed_attempts: int = 5
    lockout_minutes: int = 15
    password_min_length: int = 12
    password_max_length: int = 50
    audit_retention_days: int = 365
    table_prefix: str = "DOD_"
    create_tables: bool = True
    database: DatabaseConfig | None = None


def load_auth_settings(path: str | Path | None = None) -> AuthSettings:
    file = Path(path) if path else AUTH_FILE
    raw = (_read_yaml(file).get("auth") or {}) if file.is_file() else {}
    mode = (os.getenv("USER_STORE_MODE") or raw.get("user_store") or "csv").strip().lower()
    if mode not in STORE_MODES:
        raise ConfigError(f"USER_STORE_MODE / auth.user_store must be one of {STORE_MODES}, got '{mode}'")
    db_raw = (raw.get("db") or {})
    database = None
    if db_raw.get("database"):
        database = _parse_databases({"databases": {"user_store": db_raw["database"]}})["user_store"]
    if mode == "db" and database is None:
        raise ConfigError("auth.user_store is 'db' but auth.db.database is not configured")
    prefix = str(db_raw.get("table_prefix", "DOD_"))
    if not prefix.replace("_", "").isalnum():
        raise ConfigError("auth.db.table_prefix may only contain letters, digits and _")
    s = AuthSettings(
        user_store=mode,
        csv_folder=resolve_path(os.getenv("USER_STORE_CSV_FOLDER") or raw.get("csv_folder")
                                or "data/user_accounts"),
        seed_file=resolve_path(raw["seed_users_file"]) if raw.get("seed_users_file") else None,
        idle_timeout_minutes=int(raw.get("idle_timeout_minutes", 15)),
        max_failed_attempts=int(raw.get("max_failed_attempts", 5)),
        lockout_minutes=int(raw.get("lockout_minutes", 15)),
        password_min_length=int(raw.get("password_min_length", 12)),
        password_max_length=int(raw.get("password_max_length", 50)),
        audit_retention_days=int(raw.get("audit_retention_days", 365)),
        table_prefix=prefix,
        create_tables=bool(db_raw.get("create_tables", True)),
        database=database,
    )
    if s.password_min_length < 8 or s.password_max_length < s.password_min_length:
        raise ConfigError("auth: password_min_length must be >= 8 and <= password_max_length")
    return s
