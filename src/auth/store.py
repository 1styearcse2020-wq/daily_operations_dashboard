"""User store: users and the audit log, kept in a database or in CSV files.

Both stores implement the same small interface (UserStore). Business rules
(lockout, last admin, password policy) live in src/auth/service.py, so the two
stores behave the same. Choose one with USER_STORE_MODE (db | csv).

* DbUserStore  - SQLAlchemy Core tables <prefix>users and <prefix>audit_log in
                 any supported database (Oracle, MySQL, PostgreSQL; SQLite in tests).
* CsvUserStore - users.csv and audit_log.csv in a folder, written atomically.

Only password HASHES are stored. Times are stored in UTC.
"""
from __future__ import annotations

import csv
import json
import os
import tempfile
import threading
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timezone
from pathlib import Path

from src.logger import get_logger

log = get_logger("user_store")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class User:
    username: str                      # stored lower-case; the sign-in name
    full_name: str
    role: str
    email: str = ""
    enabled: bool = True
    must_change_password: bool = True
    password_hash: str = ""
    failed_attempts: int = 0
    locked_until: datetime | None = None
    last_sign_in: datetime | None = None
    session_version: int = 1           # bumped to sign the user out everywhere
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # The person's own ticks that differ from their role's defaults, as JSON:
    # {"page.subtab": "edit" | "view" | "none"}. Empty = the role defaults.
    responsibilities: str = ""

    @property
    def overrides(self) -> dict[str, str]:
        try:
            data = json.loads(self.responsibilities) if self.responsibilities else {}
        except ValueError:
            log.warning("Ignoring unreadable responsibilities for user %s", self.username)
            return {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def set_overrides(self, overrides: dict[str, str]) -> None:
        self.responsibilities = json.dumps(dict(sorted(overrides.items())), separators=(",", ":")) \
            if overrides else ""

    def is_locked(self, now: datetime | None = None) -> bool:
        lu = _aware(self.locked_until)
        return lu is not None and lu > (now or utcnow())

    def status(self, now: datetime | None = None) -> str:
        if not self.enabled:
            return "Disabled"
        if self.is_locked(now):
            return "Locked"
        if self.must_change_password:
            return "Must set password"
        return "Active"

    @property
    def initials(self) -> str:
        parts = [p for p in self.full_name.split() if p]
        return ("".join(p[0] for p in parts[:2]) or self.username[:2]).upper()


@dataclass
class AuditEvent:
    time: datetime
    actor: str          # who did it ("-" when unknown)
    event: str          # e.g. "Signed in", "Role changed"
    target: str = ""    # the user it was done to
    details: str = ""
    ip_address: str = ""


class UserExistsError(Exception):
    pass


class UserStore(ABC):
    @abstractmethod
    def get(self, username: str) -> User | None: ...

    @abstractmethod
    def list_users(self) -> list[User]: ...

    @abstractmethod
    def add(self, user: User) -> None: ...

    @abstractmethod
    def save(self, user: User) -> None: ...

    @abstractmethod
    def add_audit(self, event: AuditEvent) -> None: ...

    @abstractmethod
    def list_audit(self, limit: int = 500) -> list[AuditEvent]: ...

    @abstractmethod
    def purge_audit(self, before: datetime) -> int: ...

    def count(self) -> int:
        return len(self.list_users())


# ---------------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------------
_USER_FIELDS = [f.name for f in fields(User)]
_AUDIT_FIELDS = [f.name for f in fields(AuditEvent)]
_DT_USER = {"locked_until", "last_sign_in", "created_at", "updated_at"}
_BOOL_USER = {"enabled", "must_change_password"}
_INT_USER = {"failed_attempts", "session_version"}


def _dt_out(v: datetime | None) -> str:
    return _aware(v).isoformat() if v else ""


def _dt_in(v: str) -> datetime | None:
    return _aware(datetime.fromisoformat(v)) if v else None


class CsvUserStore(UserStore):
    """users.csv + audit_log.csv. Every write replaces the file atomically."""

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.users_file = self.folder / "users.csv"
        self.audit_file = self.folder / "audit_log.csv"
        self._lock = threading.RLock()

    # ---- helpers
    def _read(self, path: Path) -> list[dict[str, str]]:
        if not path.exists():
            return []
        with path.open("r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def _write(self, path: Path, header: list[str], rows: list[dict[str, str]]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=path.stem, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=header)
                w.writeheader()
                w.writerows(rows)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    @staticmethod
    def _user_from_row(r: dict[str, str]) -> User:
        kw = {}
        for k in _USER_FIELDS:
            v = r.get(k, "") or ""
            if k in _DT_USER:
                kw[k] = _dt_in(v)
            elif k in _BOOL_USER:
                kw[k] = v.strip().lower() in ("1", "true", "yes")
            elif k in _INT_USER:
                kw[k] = int(v or 0)
            else:
                kw[k] = v
        return User(**kw)

    @staticmethod
    def _user_to_row(u: User) -> dict[str, str]:
        row = {}
        for k, v in asdict(u).items():
            if k in _DT_USER:
                row[k] = _dt_out(v)
            elif k in _BOOL_USER:
                row[k] = "1" if v else "0"
            else:
                row[k] = "" if v is None else str(v)
        return row

    # ---- users
    def list_users(self) -> list[User]:
        with self._lock:
            return [self._user_from_row(r) for r in self._read(self.users_file)]

    def get(self, username: str) -> User | None:
        key = username.strip().lower()
        return next((u for u in self.list_users() if u.username == key), None)

    def add(self, user: User) -> None:
        with self._lock:
            users = self.list_users()
            if any(u.username == user.username for u in users):
                raise UserExistsError(user.username)
            users.append(user)
            self._write(self.users_file, _USER_FIELDS, [self._user_to_row(u) for u in users])

    def save(self, user: User) -> None:
        with self._lock:
            users = [user if u.username == user.username else u for u in self.list_users()]
            self._write(self.users_file, _USER_FIELDS, [self._user_to_row(u) for u in users])

    # ---- audit
    def add_audit(self, event: AuditEvent) -> None:
        with self._lock:
            new = not self.audit_file.exists()
            with self.audit_file.open("a", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=_AUDIT_FIELDS)
                if new:
                    w.writeheader()
                row = asdict(event)
                row["time"] = _dt_out(event.time)
                w.writerow(row)

    def list_audit(self, limit: int = 500) -> list[AuditEvent]:
        with self._lock:
            rows = self._read(self.audit_file)
        events = [AuditEvent(**{**r, "time": _dt_in(r["time"])}) for r in rows]
        return list(reversed(events))[:limit]

    def purge_audit(self, before: datetime) -> int:
        with self._lock:
            rows = self._read(self.audit_file)
            keep = [r for r in rows if _dt_in(r["time"]) >= _aware(before)]
            if len(keep) != len(rows):
                self._write(self.audit_file, _AUDIT_FIELDS, keep)
            return len(rows) - len(keep)


# ---------------------------------------------------------------------------------
# Database (SQLAlchemy Core)
# ---------------------------------------------------------------------------------
class DbUserStore(UserStore):
    """Tables <prefix>users and <prefix>audit_log. Works on Oracle, MySQL, PostgreSQL."""

    def __init__(self, engine, table_prefix: str = "DOD_", create_tables: bool = True):
        from sqlalchemy import Column, DateTime, Identity, Integer, MetaData, String, Table
        self.engine = engine
        p = table_prefix.lower()
        self.meta = MetaData()
        self.users = Table(
            f"{p}users", self.meta,
            Column("username", String(50), primary_key=True),
            Column("full_name", String(80), nullable=False),
            Column("email", String(254)),
            # 0/1 integers instead of BOOLEAN so Oracle 12c/19c work too
            Column("user_role", String(30), nullable=False),
            Column("enabled", Integer, nullable=False),
            Column("must_change_password", Integer, nullable=False),
            Column("password_hash", String(255), nullable=False),
            Column("failed_attempts", Integer, nullable=False),
            Column("locked_until", DateTime),
            Column("last_sign_in", DateTime),
            Column("session_version", Integer, nullable=False),
            Column("created_at", DateTime),
            Column("updated_at", DateTime),
            Column("responsibilities", String(4000)),   # JSON, see User.responsibilities
        )
        self.audit = Table(
            f"{p}audit_log", self.meta,
            Column("id", Integer, Identity(), primary_key=True),
            Column("event_time", DateTime, nullable=False, index=True),
            Column("actor", String(50), nullable=False),
            Column("event_name", String(60), nullable=False),
            Column("target", String(50)),
            Column("details", String(500)),
            Column("ip_address", String(64)),
        )
        if create_tables:
            self.meta.create_all(engine, checkfirst=True)
            self._add_missing_columns()

    def _add_missing_columns(self) -> None:
        """Tables created before per-user responsibilities existed get the new column."""
        from sqlalchemy import inspect, text
        try:
            cols = {c["name"].lower() for c in inspect(self.engine).get_columns(self.users.name)}
        except Exception:  # pragma: no cover - table not visible; create_all already reported it
            return
        if "responsibilities" in cols:
            return
        name = self.users.name
        if self.engine.dialect.name == "oracle":
            ddl = f"ALTER TABLE {name} ADD (responsibilities VARCHAR2(4000))"
        else:
            ddl = f"ALTER TABLE {name} ADD COLUMN responsibilities VARCHAR(4000)"
        with self.engine.begin() as c:
            c.execute(text(ddl))
        log.info("Added column responsibilities to %s", name)

    @staticmethod
    def _naive(dt: datetime | None) -> datetime | None:
        """Store UTC without tz info (portable across databases)."""
        return _aware(dt).astimezone(timezone.utc).replace(tzinfo=None) if dt else None

    def _row_to_user(self, r) -> User:
        m = dict(r._mapping)
        m["role"] = m.pop("user_role")
        for k in _DT_USER:
            m[k] = _aware(m.get(k))
        m["email"] = m.get("email") or ""
        m["responsibilities"] = m.get("responsibilities") or ""
        m["enabled"], m["must_change_password"] = bool(m["enabled"]), bool(m["must_change_password"])
        return User(**m)

    def _user_values(self, u: User) -> dict:
        v = asdict(u)
        for k in _DT_USER:
            v[k] = self._naive(v[k])
        v["user_role"] = v.pop("role")
        v["enabled"], v["must_change_password"] = int(u.enabled), int(u.must_change_password)
        return v

    def list_users(self) -> list[User]:
        from sqlalchemy import select
        with self.engine.connect() as c:
            return [self._row_to_user(r) for r in c.execute(select(self.users).order_by(self.users.c.username))]

    def get(self, username: str) -> User | None:
        from sqlalchemy import select
        with self.engine.connect() as c:
            r = c.execute(select(self.users).where(self.users.c.username == username.strip().lower())).first()
        return self._row_to_user(r) if r else None

    def add(self, user: User) -> None:
        from sqlalchemy.exc import IntegrityError
        try:
            with self.engine.begin() as c:
                c.execute(self.users.insert().values(**self._user_values(user)))
        except IntegrityError as exc:
            raise UserExistsError(user.username) from exc

    def save(self, user: User) -> None:
        values = self._user_values(user)
        values.pop("username")
        with self.engine.begin() as c:
            c.execute(self.users.update().where(self.users.c.username == user.username).values(**values))

    def add_audit(self, event: AuditEvent) -> None:
        with self.engine.begin() as c:
            c.execute(self.audit.insert().values(
                event_time=self._naive(event.time), actor=event.actor[:50], event_name=event.event[:60],
                target=event.target[:50], details=event.details[:500], ip_address=event.ip_address[:64]))

    def list_audit(self, limit: int = 500) -> list[AuditEvent]:
        from sqlalchemy import select
        a = self.audit
        q = select(a).order_by(a.c.event_time.desc(), a.c.id.desc()).limit(limit)
        with self.engine.connect() as c:
            return [AuditEvent(_aware(r.event_time), r.actor, r.event_name, r.target or "", r.details or "",
                               r.ip_address or "") for r in c.execute(q)]

    def purge_audit(self, before: datetime) -> int:
        with self.engine.begin() as c:
            return c.execute(self.audit.delete().where(self.audit.c.event_time < self._naive(before))).rowcount or 0


def seed_csv_store(folder: Path, seed_file: Path | None, force: bool = False) -> bool:
    """Copy the starting users into folder/users.csv when it has none yet (or force=True).

    With force=True the current folder is first renamed to <folder>_backup_<time>.
    Returns True when the seed was copied.
    """
    import shutil
    folder = Path(folder)
    if seed_file is None or not Path(seed_file).is_file():
        return False
    if (folder / "users.csv").exists() and not force:
        return False
    if force and folder.exists():
        backup = folder.with_name(f"{folder.name}_backup_{utcnow():%Y%m%d_%H%M%S}")
        folder.rename(backup)
        log.info("Previous user store moved to %s", backup.name)
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(seed_file, folder / "users.csv")
    log.info("Starting users copied from %s", Path(seed_file).name)
    return True


def build_store(settings) -> UserStore:
    """Create the store chosen in config/auth.yaml / USER_STORE_MODE."""
    if settings.user_store == "csv":
        log.info("User store: CSV files in %s", settings.csv_folder.name)
        seed_csv_store(settings.csv_folder, getattr(settings, "seed_file", None))
        return CsvUserStore(settings.csv_folder)
    from src.backend.connection_manager import ConnectionManager
    engine = ConnectionManager({"user_store": settings.database}).get_engine("user_store")
    log.info("User store: database (%s)", settings.database.display_name)
    return DbUserStore(engine, settings.table_prefix, settings.create_tables)


__all__ = ["User", "AuditEvent", "UserStore", "CsvUserStore", "DbUserStore", "UserExistsError",
           "build_store", "utcnow", "replace"]
