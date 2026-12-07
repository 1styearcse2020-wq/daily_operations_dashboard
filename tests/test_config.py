import shutil
from pathlib import Path

import pytest
import yaml

from src.config import (CONFIG_DIR, ConfigError, bind_names, load_config, validate_identifier)


def _copy_config(tmp_path: Path) -> Path:
    dst = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, dst)
    return dst


def _edit(path: Path, fn):
    data = yaml.safe_load(path.read_text())
    fn(data)
    path.write_text(yaml.safe_dump(data))


def test_shipped_config_loads():
    cfg = load_config(env_file="/nonexistent.env")
    assert set(cfg.queries) == {"task_day", "task_night", "task_performance", "nonfield_order",
                                "cdfee", "order_count", "non_field_orders"}   # last three: Nokia Live
    assert cfg.queries["cdfee"].refresh_frequency == "15m"
    assert cfg.settings.timezone == "Asia/Kolkata"
    assert cfg.settings.cache_ttl_seconds == 300
    assert cfg.databases["ilink_reports_db"].query_timeout_seconds == 120


def test_original_sql_preserved():
    cfg = load_config(env_file="/nonexistent.env")
    expected = {
        "task_day": "ilink.TASK_PERFORMANCE_DAY_REPORT",
        "task_night": "ilink.TASK_PERFORMANCE_NIGHT_REPORT",
        "task_performance": "ilink.TASK_PERFORMANCE_REPORT_NEW",
        "nonfield_order": "ilink.nonfield_order_report",
    }
    for qid, table in expected.items():
        sql = " ".join(cfg.queries[qid].sql.split())
        assert sql == f"SELECT * FROM {table}"


def test_no_hosts_or_credentials_in_yaml():
    import re
    ip = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b")
    for f in CONFIG_DIR.glob("*.yaml"):
        data = yaml.safe_load(f.read_text())
        assert not ip.search(f.read_text()), f"IP address found in {f.name}"
        for db in (data.get("databases") or {}).values():
            assert not {"password", "username", "host", "dsn", "user"} & set(db)


def test_literal_credentials_rejected(tmp_path):
    cdir = _copy_config(tmp_path)
    _edit(cdir / "databases.yaml",
          lambda d: d["databases"]["ilink_reports_db"].update(password="x"))
    with pytest.raises(ConfigError, match="literal credential"):
        load_config(cdir, env_file="/nonexistent.env")


def test_unknown_source_rejected(tmp_path):
    cdir = _copy_config(tmp_path)
    _edit(cdir / "queries.yaml", lambda d: d["queries"]["task_day"].update(source="nope"))
    with pytest.raises(ConfigError, match="unknown source"):
        load_config(cdir, env_file="/nonexistent.env")


def test_non_select_rejected(tmp_path):
    cdir = _copy_config(tmp_path)
    _edit(cdir / "queries.yaml", lambda d: d["queries"]["task_day"].update(sql="DELETE FROM t"))
    with pytest.raises(ConfigError, match="read-only"):
        load_config(cdir, env_file="/nonexistent.env")


def test_date_filter_requires_allowlisted_column(tmp_path):
    cdir = _copy_config(tmp_path)

    def bad(d):
        q = d["queries"]["task_day"]
        q["date_filter"] = {"enabled": True, "column": "CREATED_DATE"}
        q["allowed_identifiers"] = ["OTHER_COL"]
    _edit(cdir / "queries.yaml", bad)
    with pytest.raises(ConfigError, match="allowlist"):
        load_config(cdir, env_file="/nonexistent.env")


def test_unbound_parameter_rejected(tmp_path):
    cdir = _copy_config(tmp_path)
    _edit(cdir / "queries.yaml", lambda d: d["queries"]["task_day"].update(
        sql="SELECT * FROM ilink.TASK_PERFORMANCE_DAY_REPORT WHERE region = :region"))
    with pytest.raises(ConfigError, match="unbound"):
        load_config(cdir, env_file="/nonexistent.env")


def test_bad_timezone(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_TIMEZONE", "Mars/Olympus")
    with pytest.raises(ConfigError, match="timezone"):
        load_config(env_file="/nonexistent.env")


@pytest.mark.parametrize("name", ["CREATED_DATE", "a1", "COL$X"])
def test_valid_identifiers(name):
    assert validate_identifier(name) == name


@pytest.mark.parametrize("name", ["1abc", "a b", "x;drop", "a--", "", "q.col"])
def test_invalid_identifiers(name):
    with pytest.raises(ConfigError):
        validate_identifier(name)


def test_bind_names_ignores_literals():
    assert bind_names("SELECT ':x' FROM t WHERE a = :a AND b >= :start_of_day") == {"a", "start_of_day"}
    assert bind_names("SELECT TO_CHAR(d, 'HH24:MI') FROM t") == set()
