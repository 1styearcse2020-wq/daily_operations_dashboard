"""DatabaseManager / QueryService tests with a fake DB-API connection.

These verify fetching, truncation, cleanup and SQL building. They do NOT
verify real Oracle connectivity (that must be checked manually).
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from src.backend.connection_manager import build_connect_args, missing_env_vars
from src.backend.database_manager import DatabaseManager, to_driver_paramstyle
from src.backend.errors import MissingConfigurationError, sanitize_error
from src.backend.query_service import QueryService, build_params, build_sql
from src.config import DatabaseConfig, DateFilter, QueryConfig, load_config
from src.data_provider import build_time_window
from src.models import ConnectionStatus


class FakeCursor:
    def __init__(self, rows, cols, fail=None):
        self.rows, self.cols, self.fail = list(rows), cols, fail
        self.closed = False
        self.executed = None
        self.description = None
        self.arraysize = 100

    def execute(self, sql, params):
        if self.fail:
            raise self.fail
        self.executed = (sql, params)
        self.description = [(c,) for c in self.cols]

    def fetchmany(self, n):
        out, self.rows = self.rows[:n], self.rows[n:]
        return out

    def close(self):
        self.closed = True


class FakeDriverConn:
    call_timeout = 0


class FakeRaw:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False
        self.driver_connection = FakeDriverConn()

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, raw):
        self.raw = raw

    def raw_connection(self):
        return self.raw


class FakeConnections:
    def __init__(self, db, raw):
        self.db, self.engine = db, FakeEngine(raw)

    def config(self, key):
        return self.db

    def get_engine(self, key):
        return self.engine


DB = DatabaseConfig(key="db", display_name="DB", type="oracle", enabled=True,
                    dsn_env="T_DSN", username_env="T_USER", password_env="T_PASS",
                    query_timeout_seconds=120)


def _manager(rows, cols=("A", "B"), fail=None):
    cur = FakeCursor(rows, cols, fail)
    raw = FakeRaw(cur)
    return DatabaseManager(FakeConnections(DB, raw)), cur, raw


def test_execute_returns_frame_and_closes():
    mgr, cur, raw = _manager([(1, "x"), (2, "y")])
    out = mgr.execute("db", "SELECT * FROM t")
    assert list(out.frame.columns) == ["A", "B"] and len(out.frame) == 2
    assert not out.truncated
    assert cur.closed and raw.closed
    assert raw.driver_connection.call_timeout == 120000


def test_execute_truncates():
    mgr, _, _ = _manager([(i, i) for i in range(10)])
    out = mgr.execute("db", "SELECT * FROM t", max_rows=4)
    assert len(out.frame) == 4 and out.truncated


def test_execute_unlimited():
    mgr, _, _ = _manager([(i, i) for i in range(12000)])
    out = mgr.execute("db", "SELECT * FROM t", max_rows=None)
    assert len(out.frame) == 12000 and not out.truncated


def test_execute_closes_on_error():
    mgr, cur, raw = _manager([], fail=RuntimeError("ORA-00942: table or view does not exist"))
    with pytest.raises(RuntimeError):
        mgr.execute("db", "SELECT * FROM t")
    assert cur.closed and raw.closed


def test_only_used_binds_passed():
    mgr, cur, _ = _manager([])
    mgr.execute("db", "SELECT * FROM t WHERE d >= :start_of_day", {"start_of_day": 1, "end_of_day": 2})
    assert cur.executed[1] == {"start_of_day": 1}


def test_paramstyle_conversion():
    assert to_driver_paramstyle("a = :x", "oracle") == "a = :x"
    assert to_driver_paramstyle("a = :x and b = :xy", "mysql") == "a = %(x)s and b = %(xy)s"


def test_build_sql_preserves_original_and_wraps():
    q = QueryConfig(query_id="q", display_name="q", source="db",
                    sql="SELECT *\nFROM ilink.TASK_PERFORMANCE_DAY_REPORT")
    assert build_sql(q) == q.sql
    qf = QueryConfig(query_id="q", display_name="q", source="db", sql=q.sql,
                     date_filter=DateFilter(True, "CREATED_DATE"),
                     allowed_identifiers=("CREATED_DATE",))
    sql = build_sql(qf)
    assert q.sql in sql
    assert "q.CREATED_DATE >= :start_of_day AND q.CREATED_DATE < :end_of_day" in sql
    assert "TRUNC" not in sql.upper()


def test_build_params_naive():
    w = build_time_window("Asia/Kolkata", datetime(2026, 11, 19, 15, 0, tzinfo=ZoneInfo("UTC")))
    q = QueryConfig(query_id="q", display_name="q", source="db", sql="SELECT 1")
    p = build_params(q, w, naive=True)
    assert p["start_of_day"] == datetime(2026, 11, 19, 0, 0)
    assert p["end_of_day"] == datetime(2026, 11, 20, 0, 0)


def test_missing_env_vars_and_connect_args(monkeypatch):
    for n in ("T_DSN", "T_USER", "T_PASS"):
        monkeypatch.delenv(n, raising=False)
    assert set(missing_env_vars(DB)) == {"T_DSN", "T_USER", "T_PASS"}
    with pytest.raises(MissingConfigurationError) as exc:
        build_connect_args(DB)
    assert "T_PASS" in exc.value.summary
    monkeypatch.setenv("T_DSN", "h:1/s")
    monkeypatch.setenv("T_USER", "u")
    monkeypatch.setenv("T_PASS", "secret-value")
    args = build_connect_args(DB)
    assert args["dsn"] == "h:1/s" and args["user"] == "u"


def test_sanitize_error_hides_details():
    msg = sanitize_error(RuntimeError("DPY-6005: cannot connect to 10.0.0.1:1521 user=x password=y"))
    assert "10.0.0.1" not in msg and "password" not in msg and msg.startswith("DPY-6005")
    assert sanitize_error(ValueError("host abc")) == "ValueError (details in log)"


def test_query_service_not_verified_without_env(monkeypatch):
    cfg = load_config(env_file="/nonexistent.env")
    for n in cfg.databases["ilink_reports_db"].env_names():
        monkeypatch.delenv(n, raising=False)
    svc = QueryService(cfg, db_manager=None)  # never reached
    r = svc.run("task_day", build_time_window("Asia/Kolkata"))
    assert r.status == ConnectionStatus.NOT_VERIFIED
    assert "ILINK_DB_USERNAME" in r.error_summary


def test_query_service_failure_is_sanitized(monkeypatch):
    cfg = load_config(env_file="/nonexistent.env")
    monkeypatch.setenv("ILINK_DB_DSN", "h:1/s")
    monkeypatch.setenv("ILINK_DB_USERNAME", "u")
    monkeypatch.setenv("ILINK_DB_PASSWORD", "p")

    class Boom:
        def execute(self, *a, **k):
            raise RuntimeError("ORA-01017: invalid username/password; logon denied host=10.1.1.1")

    r = QueryService(cfg, Boom()).run("task_day", build_time_window("Asia/Kolkata"))
    assert r.status == ConnectionStatus.FAILED
    assert r.error_summary.startswith("ORA-01017") and "10.1.1.1" not in r.error_summary
