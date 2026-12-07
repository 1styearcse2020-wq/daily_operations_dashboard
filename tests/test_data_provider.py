from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

from src.backend_data_provider import BackendDataProvider, aggregate_database_status
from src.config import load_config
from src.data_provider import DataProvider, build_time_window
from src.models import ConnectionStatus as CS, QueryResult


class FakeQueryService:
    """task_night fails, task_day raises unexpectedly, others succeed."""

    def __init__(self, cfg):
        self.cfg = cfg

    def run(self, qid, window):
        q = self.cfg.queries[qid]
        if qid == "task_day":
            raise RuntimeError("unexpected boom with password=abc")
        r = QueryResult(query_id=qid, display_name=q.display_name, source_name=q.source,
                        source_type="oracle", category=q.category, status=CS.HEALTHY,
                        attempted_at=window.now)
        if qid == "task_night":
            r.status = CS.FAILED
            r.error_summary = "ORA-00942: Table or view does not exist (details in log)"
            return r
        r.data = pd.DataFrame({"X": [1, 2, 3]})
        r.row_count = 3
        r.succeeded_at = window.now
        r.execution_seconds = 0.5
        return r


def _provider():
    import tempfile
    from dataclasses import replace
    cfg = load_config(env_file="/nonexistent.env")
    # Query on every load, empty CSV folder; the CSV cache is tested in test_csv_cache.py.
    cfg = replace(cfg, settings=replace(cfg.settings, data_source_mode="db",
                                        refresh_frequency="0", csv_folder=tempfile.mkdtemp()))
    return BackendDataProvider(cfg, query_service=FakeQueryService(cfg)), cfg


def test_provider_is_dataprovider():
    p, _ = _provider()
    assert isinstance(p, DataProvider)


def test_one_failure_does_not_stop_others():
    p, cfg = _provider()
    data = p.load_dashboard_data(build_time_window("Asia/Kolkata"))
    qr = data.query_results
    assert qr["task_day"].status == CS.FAILED
    assert "password" not in (qr["task_day"].error_summary or "")
    assert qr["task_night"].status == CS.FAILED
    assert qr["task_performance"].status == CS.HEALTHY
    # 4 queries succeed (3 rows each: task_performance, nonfield_order and the two Nokia
    # Live reports); only task_performance counts in totals
    assert len(data.standardized) == 3
    db = data.database_health[0]
    assert db.status == CS.WARNING and db.records_received == 15
    keys = {h.source_name for h in data.source_health}
    assert {"task_day", "nonfield_order"} <= keys


def test_last_success_persists_across_refreshes():
    p, _ = _provider()
    first = p.load_dashboard_data(build_time_window("Asia/Kolkata"))
    ok_time = next(h for h in first.source_health if h.source_name == "nonfield_order").last_successful_fetch
    p.query_service.run = lambda qid, w: QueryResult(
        query_id=qid, display_name=qid, source_name="ilink_reports_db", source_type="oracle",
        category="c", status=CS.FAILED, attempted_at=w.now, error_summary="x")
    second = p.load_dashboard_data(build_time_window("Asia/Kolkata"))
    h = next(h for h in second.source_health if h.source_name == "nonfield_order")
    # the DB failed: the last saved CSV is shown, marked stale, last success unchanged
    assert h.status == CS.WARNING and h.last_successful_fetch == ok_time
    assert second.query_results["nonfield_order"].stale
    assert "nonfield_order" in {r.query_id for r in second.fetch_failed()}


def test_aggregate_status():
    assert aggregate_database_status([CS.HEALTHY, CS.HEALTHY]) == CS.HEALTHY
    assert aggregate_database_status([CS.FAILED, CS.FAILED]) == CS.FAILED
    assert aggregate_database_status([CS.HEALTHY, CS.FAILED]) == CS.WARNING
    assert aggregate_database_status([CS.NOT_VERIFIED]) == CS.NOT_VERIFIED
    assert aggregate_database_status([CS.DISABLED]) == CS.DISABLED


def test_time_window():
    w = build_time_window("Asia/Kolkata", datetime(2026, 11, 19, 20, 0, tzinfo=ZoneInfo("UTC")))
    assert w.start_of_day.isoformat() == "2026-11-20T00:00:00+05:30"
    assert w.end_of_day.isoformat() == "2026-11-21T00:00:00+05:30"
    assert w.now.tzinfo is not None


def test_configuration_summary_has_no_env_values(monkeypatch):
    monkeypatch.setenv("ILINK_DB_PASSWORD", "very-secret")
    p, _ = _provider()
    summary = p.configuration_summary()
    assert "very-secret" not in summary.to_csv()
