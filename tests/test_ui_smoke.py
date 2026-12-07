"""Render every Streamlit page with Streamlit's AppTest.

The provider is replaced by a test double that returns fixed data, so this
checks page code paths (KPIs, charts, filters, tables) only. It does NOT
verify database connectivity.
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

import src.dashboard_cache as dc  # noqa: E402
from src.backend_data_provider import BackendDataProvider  # noqa: E402
from src.config import load_config  # noqa: E402
from src.models import ConnectionStatus as CS, QueryResult  # noqa: E402

PAGES = ["01_Overview", "02_DB_Monitoring", "04_Detailed_Data",
         "05_Source_Health", "06_Report_Breakdown", "07_System_Highlights"]


def _render(page: str, username: str | None = None) -> AppTest:
    """Run the app shell (header, navigation, theme) and open one page.

    Pages are opened through app.py rather than on their own, because the
    header and the System Highlights links use st.page_link, which only works
    for pages registered with st.navigation.
    """
    from src.auth.context import get_auth_service
    from tests.conftest import TEST_ADMIN, sign_in
    at = AppTest.from_file("../app.py", default_timeout=30)
    sign_in(at, get_auth_service(), username or TEST_ADMIN)
    at.run()
    if page != "01_Overview":
        at.switch_page(f"views/{page}.py")
        at.run()
    return at


class _QS:
    def __init__(self, cfg):
        self.cfg = cfg

    def run(self, qid, w):
        q = self.cfg.queries[qid]
        r = QueryResult(query_id=qid, display_name=q.display_name, source_name=q.source,
                        source_type="oracle", category=q.category, status=CS.HEALTHY,
                        attempted_at=w.now, succeeded_at=w.now, execution_seconds=0.2)
        if qid == "task_night":
            r.status, r.succeeded_at, r.error_summary = CS.FAILED, None, "ORA-00942: x"
            return r
        r.data = pd.DataFrame({"CREATED": [datetime(2026, 11, 19, h) for h in (1, 5, 9)],
                               "STATE": ["SUCCESS", "FAILED", "PENDING"]})
        r.row_count = 3
        return r


@pytest.fixture()
def fake_provider(monkeypatch):
    cfg = load_config(env_file="/nonexistent.env")
    from dataclasses import replace
    queries = {k: replace(v, timestamp_column="CREATED", status_column="STATE")
               for k, v in cfg.queries.items()}
    cfg = replace(cfg, queries=queries)
    monkeypatch.setattr(dc, "_config", cfg)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(cfg, query_service=_QS(cfg)))
    dc.clear_cache()
    yield
    dc.clear_cache()


@pytest.mark.parametrize("page", PAGES)
def test_page_renders(fake_provider, page):
    at = _render(page)
    assert not at.exception, at.exception


@pytest.fixture()
def csv_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    cfg = load_config(env_file="/nonexistent.env")
    for qid in cfg.queries:
        pd.DataFrame({"A": [1, 2], "B": ["x", "y"]}).to_csv(tmp_path / f"{qid}.csv", index=False)
    monkeypatch.setattr(dc, "_config", cfg)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(cfg))
    dc.clear_cache()
    yield
    dc.clear_cache()


@pytest.fixture()
def summary_only(monkeypatch, tmp_path):
    from tests.test_csv_mode import SUMMARY_CSV
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    (tmp_path / "task_performance.csv").write_text(SUMMARY_CSV, encoding="utf-8")
    cfg = load_config(env_file="/nonexistent.env")
    monkeypatch.setattr(dc, "_config", cfg)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(cfg))
    dc.clear_cache()
    yield
    dc.clear_cache()


@pytest.mark.parametrize("page", PAGES)
def test_page_renders_with_only_task_performance(summary_only, page):
    at = _render(page)
    assert not at.exception, at.exception
    if page == "06_Report_Breakdown":
        # one table per report, no graphs
        assert any("data-report='task_performance'" in m.value for m in at.markdown)
        assert not at.get("plotly_chart")


@pytest.mark.parametrize("page", PAGES)
def test_page_renders_in_csv_mode(csv_provider, page):
    at = _render(page)
    assert not at.exception, at.exception
    assert any("CSV test mode" in i.value for i in at.info)


def test_highlights_page_lists_failed_report(fake_provider):
    at = _render("07_System_Highlights")
    assert not at.exception, at.exception
    labels = [b.label for b in at.button]
    assert any(lbl.startswith("Refetch failed reports (1)") for lbl in labels), labels
    text = " ".join(m.value for m in at.markdown)
    assert "ORA-00942" in text or "Task" in text


def test_overview_shows_report_fetch_status(csv_provider):
    at = _render("01_Overview")
    assert not at.exception, at.exception
    html_ = " ".join(m.value for m in at.markdown)
    for label in ("Reports", "Fetched successfully", "Pending", "Failed"):
        assert f"<div class='kpi-label'>{label}</div>" in html_
    assert any(s.value == "Report fetch status" for s in at.subheader)
    assert at.dataframe


def test_report_fetch_counts():
    from datetime import datetime
    from importlib import util
    from pathlib import Path
    import pandas as pd
    from src.models import ConnectionStatus as CS, QueryResult
    spec = util.spec_from_file_location("ov", Path(__file__).resolve().parent.parent / "views" / "01_Overview.py")
    src_text = spec.loader.get_source("ov")
    fn_src = src_text[src_text.index("def report_fetch_counts"):src_text.index("def _report_status")]
    ns = {"ConnectionStatus": CS}
    exec(fn_src, ns)

    def qr(qid, status, ok=False, err=None):
        r = QueryResult(query_id=qid, display_name=qid, source_name="s", source_type="csv",
                        category="c", status=status, error_summary=err)
        if ok:
            r.succeeded_at = datetime.now()
        return r

    class D:
        query_results = {"a": qr("a", CS.CSV_LOADED, ok=True), "b": qr("b", CS.FAILED),
                         "c": qr("c", CS.DISABLED, err="Skipped: no c.csv"),
                         "d": qr("d", CS.DISABLED, err="Query disabled")}

        def fetch_failed(self):
            return [r for r in self.query_results.values() if r.status in (CS.FAILED, CS.NOT_VERIFIED)]
    assert ns["report_fetch_counts"](D()) == {"total": 3, "fetched": 1, "failed": 1, "pending": 1}


# ---------------------------------------------------------------- fetch from database (DB mode)
@pytest.fixture()
def db_provider(monkeypatch):
    from dataclasses import replace
    cfg = load_config(env_file="/nonexistent.env")
    cfg = replace(cfg, settings=replace(cfg.settings, data_source_mode="db"))
    qs = _QS(cfg)
    calls = []
    real = qs.run
    qs.run = lambda qid, w: (calls.append(qid), real(qid, w))[1]
    monkeypatch.setattr(dc, "_config", cfg)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(cfg, query_service=qs))
    dc.clear_cache()
    yield calls
    dc.clear_cache()


def _fetch_button(at):
    return [b for b in at.sidebar.button if b.label == "Fetch reports from database"]


def test_admin_can_fetch_reports_from_database(db_provider):
    from src.auth.context import get_auth_service
    at = _render("01_Overview")
    assert not at.exception, at.exception
    first = db_provider.count("task_day")
    assert first == 1
    btn = _fetch_button(at)
    assert btn, [b.label for b in at.sidebar.button]
    btn[0].click().run()
    assert not at.exception, at.exception
    assert db_provider.count("task_day") == 2           # queried again, not from the saved copy
    events = [e for e in get_auth_service().store.list_audit()
              if e.event == "Fetched reports from database"]
    assert events and events[0].actor == "test.admin"


def test_other_roles_do_not_see_fetch_from_database(db_provider):
    from src.auth.context import get_auth_service
    from tests.conftest import TEST_ADMIN
    svc = get_auth_service()
    svc.create_user(svc.store.get(TEST_ADMIN), "Priya Sharma", "p.sharma", "L2")
    at = _render("01_Overview", "p.sharma")
    assert not at.exception, at.exception
    assert not _fetch_button(at)


def test_no_fetch_button_in_csv_mode(csv_provider):
    at = _render("01_Overview")
    assert not at.exception, at.exception
    assert not _fetch_button(at)


def test_refresh_pending_banner_when_older_csv_is_shown(db_provider):
    # task_night fails in the fake DB, so its last CSV is shown and marked
    at = _render("01_Overview")
    assert not at.exception, at.exception
    banners = [w.value for w in at.warning if "Latest data refresh pending" in w.value]
    assert banners and "Showing older data" in banners[0]
