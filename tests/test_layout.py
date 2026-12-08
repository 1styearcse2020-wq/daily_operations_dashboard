"""config/layout.yaml: which reports and graphs appear on which screen."""
import pytest
import yaml

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

import src.dashboard_cache as dc  # noqa: E402
import src.layout as layout_mod  # noqa: E402
from src.backend_data_provider import BackendDataProvider  # noqa: E402
from src.config import ConfigError, load_config  # noqa: E402
from src.layout import load_layout  # noqa: E402


@pytest.fixture()
def cfg():
    return load_config(env_file="/nonexistent.env")


def _write(tmp_path, screens):
    p = tmp_path / "layout.yaml"
    p.write_text(yaml.safe_dump({"screens": screens}))
    return str(p)


def test_shipped_layout_loads(cfg):
    lay = load_layout(cfg)
    tasks = ["task_performance", "task_day", "task_night"]
    four = tasks + ["nonfield_order"]
    assert lay.screen("overview").reports == ()
    live = ["cdfee", "order_count", "non_field_orders"]
    assert [p.report for p in lay.screen("nokia_dashboards").reports] == tasks
    assert lay.screen("nokia_dashboards").ticket_reports == ()
    assert [p.report for p in lay.screen("report_breakdown").reports] == four + live
    assert [p.report for p in lay.screen("nokia_live").reports] == live
    for key in ("nokia_dashboards", "report_breakdown"):
        assert all(p.graphs == () for p in lay.screen(key).reports)   # one table, no graphs
    (dashboards,) = lay.custom_screens()                               # Nokia Graphs removed
    assert (dashboards.title, dashboards.section, dashboards.view) == ("Nokia Dashboards", "Nokia OSS", "stacked")
    assert lay.screens_for_report("nonfield_order") == ["report_breakdown"]
    assert lay.screens_for_report("task_night") == ["nokia_dashboards", "report_breakdown"]


def test_missing_file_means_no_panels(cfg, tmp_path):
    lay = load_layout(cfg, str(tmp_path / "nope.yaml"))
    assert lay.screen("overview").reports == ()


@pytest.mark.parametrize("screens, match", [
    ({"overview": {"reports": [{"report": "no_such_report"}]}}, "unknown report"),
    ({"overview": {"reports": [{"report": "task_performance", "graphs": ["pie"]}]}},
     "unknown graph"),
    ({"overview": {"reports": [{"report": "nonfield_order", "graphs": ["failed_by_node"]}]}},
     "needs a summary report"),
    ({"system_highlights": {"reports": []}}, "reserved"),
    ({"Bad Key": {"title": "x"}}, "invalid screen key"),
    ({"ops_review": {"reports": []}}, "needs a title"),
    ({"ops_review": {"title": "x", "view": "grid"}}, "must be 'stacked' or 'tabs'"),
])
def test_invalid_layout_raises(cfg, tmp_path, screens, match):
    with pytest.raises(ConfigError, match=match):
        load_layout(cfg, _write(tmp_path, screens))


def test_row_graphs_allowed_on_any_report(cfg, tmp_path):
    lay = load_layout(cfg, _write(tmp_path, {"detailed_data": {"reports": [
        {"report": "task_day", "graphs": ["status_breakdown", "hourly_trend"]}, "task_night"]}}))
    panels = lay.screen("detailed_data").reports
    assert panels[0].graphs == ("status_breakdown", "hourly_trend")
    assert panels[1].report == "task_night" and panels[1].graphs == ()


def test_custom_screen(cfg, tmp_path):
    lay = load_layout(cfg, _write(tmp_path, {"ops_review": {
        "title": "Ops Review", "icon": "insights",
        "reports": [{"report": "task_performance", "graphs": ["failed_by_node"]}]}}))
    (s,) = lay.custom_screens()
    assert (s.title, s.url_path, s.builtin) == ("Ops Review", "ops-review", False)


# ---- moving a report is a config change only ----------------------------------------
@pytest.fixture()
def summary_data(monkeypatch, tmp_path):
    from tests.test_csv_mode import SUMMARY_CSV
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    (tmp_path / "task_performance.csv").write_text(SUMMARY_CSV, encoding="utf-8")
    c = load_config(env_file="/nonexistent.env")
    monkeypatch.setattr(dc, "_config", c)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(c))
    dc.clear_cache()
    yield tmp_path
    dc.clear_cache()


def _run(page=None):
    from src.auth.context import get_auth_service
    from tests.conftest import sign_in
    at = AppTest.from_file("../app.py", default_timeout=30)
    sign_in(at, get_auth_service())
    at.run()
    if page:
        at.switch_page(f"views/{page}.py")
        at.run()
    assert not at.exception, at.exception
    return at


def _tables(at):
    """Report ids of the report tables on the page."""
    return {m.split("data-report='")[1].split("'")[0] for m in (x.value for x in at.markdown)
            if "data-report='" in m}


def test_move_report_from_overview_to_db_monitoring(summary_data, monkeypatch):
    monkeypatch.setattr(layout_mod, "LAYOUT_FILE", _write(summary_data, {
        "overview": {"reports": ["task_performance"]}}))
    assert "task_performance" in _tables(_run())
    assert "task_performance" not in _tables(_run("02_DB_Monitoring"))

    monkeypatch.setattr(layout_mod, "LAYOUT_FILE", _write(summary_data, {
        "overview": {"reports": []},
        "db_monitoring": {"reports": [{"report": "task_performance",
                                       "graphs": ["failed_by_node", "status_breakdown"]}]}}))
    assert "task_performance" not in _tables(_run())
    at = _run("02_DB_Monitoring")
    assert "task_performance" in _tables(at)
    assert len(at.get("plotly_chart")) >= 2          # graphs still draw when listed


def test_custom_screen_is_added_to_navigation(summary_data, monkeypatch):
    monkeypatch.setattr(layout_mod, "LAYOUT_FILE", _write(summary_data, {"ops_review": {
        "title": "Ops Review", "reports": [{"report": "task_performance",
                                           "graphs": ["volume_by_node"]}]}}))
    _run()  # app builds navigation with the extra screen without errors
    # (the screen itself is checked in the browser; AppTest cannot switch to
    #  pages defined by a function)


def test_bad_layout_shows_readable_error(summary_data, monkeypatch):
    monkeypatch.setattr(layout_mod, "LAYOUT_FILE", _write(summary_data, {
        "overview": {"reports": [{"report": "typo_report"}]}}))
    at = AppTest.from_file("../app.py", default_timeout=30)
    at.run()
    assert any("unknown report 'typo_report'" in e.value for e in at.error)


def test_breakdown_lists_only_layout_reports(summary_data, monkeypatch):
    monkeypatch.setattr(layout_mod, "LAYOUT_FILE", _write(summary_data, {
        "report_breakdown": {"reports": []}}))
    at = _run("06_Report_Breakdown")
    assert any("screens.report_breakdown" in i.value for i in at.info)


@pytest.mark.parametrize("key, tabs", [("nokia_dashboards", 0)])
def test_nokia_dashboard_renders_only_task_reports(monkeypatch, tmp_path, key, tabs):
    from pathlib import Path
    from src.auth.context import get_auth_service
    from tests.conftest import sign_in
    sample = Path(__file__).resolve().parent.parent / "sample_data"
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(sample))
    monkeypatch.setenv("PREVIOUS_DAY_FOLDER", str(sample / "previous"))
    c = load_config(env_file="/nonexistent.env")
    monkeypatch.setattr(dc, "_config", c)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(c))
    dc.clear_cache()

    def page(key):
        from src.dashboard_cache import get_layout, load_page_data
        from src.report_panels import render_custom_screen
        render_custom_screen(get_layout().screen(key), load_page_data())

    at = AppTest.from_function(page, args=(key,), default_timeout=30)
    sign_in(at, get_auth_service())
    at.run()
    dc.clear_cache()
    assert not at.exception, at.exception
    assert _tables(at) == {"task_performance", "task_day", "task_night"}
    assert len(at.tabs) == tabs
    assert any("MTD compared with" in m.value for m in at.markdown)
