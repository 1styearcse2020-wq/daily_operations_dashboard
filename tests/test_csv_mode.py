"""CSV test mode (DATA_SOURCE_MODE=csv): no database is contacted."""
import os
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from src.backend.csv_source_service import CsvSourceService
from src.backend_data_provider import BackendDataProvider
from src.config import ConfigError, DateFilter, load_config
from src.data_provider import build_time_window
from src.models import ConnectionStatus as CS

WINDOW = build_time_window("Asia/Kolkata", datetime(2026, 11, 19, 12, tzinfo=ZoneInfo("Asia/Kolkata")))


def _write(folder, name, df, **kw):
    df.to_csv(folder / f"{name}.csv", index=False, **kw)


@pytest.fixture()
def csv_cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    for n in ("ILINK_DB_DSN", "ILINK_DB_HOST", "ILINK_DB_USERNAME", "ILINK_DB_PASSWORD"):
        monkeypatch.delenv(n, raising=False)
    return load_config(env_file="/nonexistent.env"), tmp_path


def test_mode_from_env(csv_cfg):
    cfg, folder = csv_cfg
    assert cfg.settings.data_source_mode == "csv"
    assert any("CSV test mode" in w for w in cfg.warnings)


def test_invalid_mode(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_MODE", "excel")
    with pytest.raises(ConfigError, match="data_source_mode"):
        load_config(env_file="/nonexistent.env")


def test_default_mode_is_csv(monkeypatch):
    monkeypatch.delenv("DATA_SOURCE_MODE", raising=False)
    assert load_config(env_file="/nonexistent.env").settings.data_source_mode == "csv"


def test_provider_reads_csvs_and_never_reports_db_healthy(csv_cfg):
    cfg, folder = csv_cfg
    _write(folder, "task_day", pd.DataFrame({"A": [1, 2, 3]}))
    _write(folder, "task_performance", pd.DataFrame({"A": [1]}))
    # Excel-style cp1252 file
    _write(folder, "nonfield_order", pd.DataFrame({"NAME": ["Café"]}), encoding="cp1252")
    # task_night.csv is missing on purpose
    p = BackendDataProvider(cfg)
    assert isinstance(p.query_service, CsvSourceService)
    data = p.load_dashboard_data(WINDOW)
    qr = data.query_results
    assert qr["task_day"].status == CS.CSV_LOADED and qr["task_day"].row_count == 3
    assert qr["nonfield_order"].data["NAME"].iloc[0] == "Café"
    # missing files are optional in CSV mode: skipped, not Failed
    assert qr["task_night"].status == CS.DISABLED
    assert "task_night.csv" in qr["task_night"].error_summary
    # only the Overall report counts in totals (Day/Night are parts of it)
    assert len(data.standardized) == 1
    assert set(data.standardized["source_type"]) == {"csv"}
    db = data.database_health[0]
    assert db.status == CS.NOT_VERIFIED and "not contacted" in db.error_summary
    assert all(h.status != CS.HEALTHY for h in data.source_health)
    assert data.data_source_mode == "csv"
    assert any("CSV file" in h.source_type for h in data.source_health)


def test_csv_date_filter_and_max_rows(csv_cfg):
    cfg, folder = csv_cfg
    _write(folder, "task_day", pd.DataFrame({
        "CREATED_DATE": ["2026-11-18 23:59:59", "2026-11-19 00:00:00",
                         "2026-11-19 18:30:00", "2026-11-20 00:00:00", "bad"]}))
    q = replace(cfg.queries["task_day"], date_filter=DateFilter(True, "created_date"))
    cfg = replace(cfg, queries={**cfg.queries, "task_day": q})
    r = CsvSourceService(cfg).run("task_day", WINDOW)
    assert r.status == CS.CSV_LOADED and r.row_count == 2

    q2 = replace(cfg.queries["task_day"], date_filter=DateFilter(), max_rows=2)
    cfg2 = replace(cfg, queries={**cfg.queries, "task_day": q2})
    r2 = CsvSourceService(cfg2).run("task_day", WINDOW)
    assert r2.row_count == 2 and r2.truncated


def test_csv_missing_date_column(csv_cfg):
    cfg, folder = csv_cfg
    _write(folder, "task_day", pd.DataFrame({"A": [1]}))
    q = replace(cfg.queries["task_day"], date_filter=DateFilter(True, "NOPE"))
    cfg = replace(cfg, queries={**cfg.queries, "task_day": q})
    r = CsvSourceService(cfg).run("task_day", WINDOW)
    assert r.status == CS.FAILED and "NOPE" in r.error_summary


def test_missing_csv_fails_when_required(csv_cfg):
    cfg, folder = csv_cfg
    cfg = replace(cfg, settings=replace(cfg.settings, csv_required=True))
    r = CsvSourceService(cfg).run("task_day", WINDOW)
    assert r.status == CS.FAILED and "task_day.csv" in r.error_summary


SUMMARY_CSV = """NODES,FTD%,MTD%,<1_Sec,1-5 Sec,6-10 Sec,11-15 Sec,16-30 Sec,31-60 Sec,1-5 Min,5-30 Min,>30Min,Failed,Failed_FTD%,Failed_MTD%,TOTAL
ZTE NMS,66.77,65.49,25837,9694,1991,574,350,187,5,0,0,59,0.15,0.18,38697
FO_DB,99.05,98.97,45573,139,52,34,52,94,64,0,0,0,0.0,,46008
BRAS,0.0,,0,0,0,0,0,2,112,323,9,61,12.03,7.49,507
ALTIPLANO_EMS,0.0,24.24,0,1,0,0,0,1,0,0,0,0,0.0,13.64,2
ALTIPLANO_EMS,18.24,23.75,12000,31604,7737,5007,2621,1893,4374,365,0,187,0.28,0.29,65788
"""


def test_task_performance_summary_only_file(csv_cfg):
    """Only task_performance.csv present: the other reports are skipped, KPIs come from TOTAL/Failed."""
    cfg, folder = csv_cfg
    (folder / "task_performance.csv").write_text(SUMMARY_CSV, encoding="utf-8")
    data = BackendDataProvider(cfg).load_dashboard_data(WINDOW)
    statuses = {q: r.status for q, r in data.query_results.items()}
    assert statuses == {"task_day": CS.DISABLED, "task_night": CS.DISABLED,
                        "task_performance": CS.CSV_LOADED, "nonfield_order": CS.DISABLED,
                        "cdfee": CS.DISABLED, "order_count": CS.DISABLED,
                        "non_field_orders": CS.DISABLED}
    assert not any(h.status == CS.FAILED for h in data.source_health)

    s = data.summaries["task_performance"]
    n = s.nodes
    assert len(n) == 5  # duplicate kept, not merged
    assert n["total"].sum() == 38697 + 46008 + 507 + 2 + 65788
    assert n["failed"].sum() == 59 + 0 + 61 + 0 + 187
    assert (n["successful"] == n["total"] - n["failed"]).all()
    assert {"ALTIPLANO_EMS (row 4)", "ALTIPLANO_EMS (row 5)"} <= set(n["node_label"])
    assert any("Duplicate node 'ALTIPLANO_EMS' appears 2 times" in i for i in s.issues)
    assert any("Blank 'MTD%' for: BRAS" in i for i in s.issues)
    assert any("Blank 'Failed_MTD%' for: FO_DB" in i for i in s.issues)
    assert pd.isna(n.loc[n["node_label"] == "BRAS", "MTD%"]).all()  # not recomputed
    assert not any("does not equal" in i for i in s.issues)
    assert list(s.buckets["bucket"])[0] == "<1_Sec"
    assert s.buckets["record_count"].sum() + n["failed"].sum() == n["total"].sum()

    from src.data_transformer import compute_kpis
    k = compute_kpis(data.standardized, pending_supported=False)
    assert k.total_records == n["total"].sum()
    assert k.failed == 307 and k.successful == k.total_records - 307 and k.pending is None
    assert data.standardized["record_time"].isna().all()  # no fake timestamps


def test_summary_total_mismatch_flagged(csv_cfg):
    cfg, folder = csv_cfg
    bad = SUMMARY_CSV.replace(",38697", ",40000")
    (folder / "task_performance.csv").write_text(bad, encoding="utf-8")
    data = BackendDataProvider(cfg).load_dashboard_data(WINDOW)
    assert any("does not equal" in i and "ZTE NMS" in i
               for i in data.summaries["task_performance"].issues)


def test_summary_falls_back_when_columns_missing(csv_cfg):
    cfg, folder = csv_cfg
    _write(folder, "task_performance", pd.DataFrame({"X": [1, 2]}))
    data = BackendDataProvider(cfg).load_dashboard_data(WINDOW)
    assert "task_performance" not in data.summaries
    assert len(data.standardized) == 2
    assert any("Summary mapping not applied" in w
               for w in data.query_results["task_performance"].warnings)


def test_edited_csv_shows_without_waiting_for_the_cache(monkeypatch, tmp_path):
    """Saving a CSV changes the cache key, so the next click reloads it."""
    import os
    import src.dashboard_cache as dc
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    (tmp_path / "task_performance.csv").write_text(SUMMARY_CSV, encoding="utf-8")
    cfg = load_config(env_file="/nonexistent.env")
    monkeypatch.setattr(dc, "_config", cfg)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(cfg))
    dc.clear_cache()
    try:
        first = dc.get_dashboard_data()
        assert dc.get_dashboard_data() is first                    # cached
        path = tmp_path / "task_performance.csv"
        path.write_text(SUMMARY_CSV.replace("38697", "38698").replace(",59,", ",60,"), encoding="utf-8")
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
        second = dc.get_dashboard_data()
        assert second is not first
        assert second.summaries["task_performance"].nodes["total"].iloc[0] == 38698
    finally:
        dc.clear_cache()


def test_env_file_wins_over_a_stale_process_variable(monkeypatch, tmp_path):
    """A DATA_SOURCE_MODE left in the process (old .env, terminal, Windows) must not
    beat the .env file as it is now; removing the key from .env drops it again."""
    import src.config as config_mod
    monkeypatch.setattr(config_mod, "_DOTENV_KEYS", set())
    monkeypatch.setenv("DATA_SOURCE_MODE", "db")
    env = tmp_path / ".env"
    env.write_text("DATA_SOURCE_MODE=csv\n", encoding="utf-8")
    s = load_config(env_file=env).settings
    assert s.data_source_mode == "csv" and str(env) in s.data_source_origin
    env.write_text("THEME=airtel\n", encoding="utf-8")       # key removed from .env
    s = load_config(env_file=env).settings
    assert s.data_source_mode == "csv" and s.data_source_origin == "config/ui_config.yaml"
    monkeypatch.delenv("THEME", raising=False)


def test_env_file_reads_quotes_comments_and_interpolation(monkeypatch, tmp_path):
    import src.config as config_mod
    monkeypatch.setattr(config_mod, "_DOTENV_KEYS", set())
    for key in ("THEME", "CSV_DATA_FOLDER", "USER_STORE_CSV_FOLDER"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EXTERNAL_VALUE", "from-process")
    env = tmp_path / ".env"
    env.write_text(
        'THEME="airtel" # theme comment\n'
        "CSV_DATA_FOLDER=folder#name\n"
        "USER_STORE_CSV_FOLDER=${EXTERNAL_VALUE}/users\n",
        encoding="utf-8",
    )

    load_config(env_file=env)

    assert os.environ["THEME"] == "airtel"
    assert os.environ["CSV_DATA_FOLDER"] == "folder#name"
    assert os.environ["USER_STORE_CSV_FOLDER"] == "from-process/users"


def test_editing_env_reloads_the_config(monkeypatch, tmp_path):
    import src.config as config_mod
    import src.dashboard_cache as dc
    monkeypatch.setattr(config_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(dc, "_config", None)
    monkeypatch.setattr(dc, "_config_stamp", None)
    monkeypatch.setattr(config_mod, "_DOTENV_KEYS", set())
    monkeypatch.delenv("DATA_SOURCE_MODE", raising=False)
    env = tmp_path / ".env"
    env.write_text("DATA_SOURCE_MODE=db\n", encoding="utf-8")
    import os
    real_load = config_mod.load_config
    monkeypatch.setattr(dc, "load_config", lambda: real_load(env_file=env))
    assert dc.get_config().settings.data_source_mode == "db"
    env.write_text("DATA_SOURCE_MODE=csv\n", encoding="utf-8")
    os.utime(env, ns=(env.stat().st_atime_ns, env.stat().st_mtime_ns + 10**9))
    assert dc.get_config().settings.data_source_mode == "csv"
    monkeypatch.delenv("DATA_SOURCE_MODE", raising=False)
    dc._config = None
