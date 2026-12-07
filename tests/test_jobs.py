"""Nokia Jobs: cron schedules, job statuses from the run log, the page and the Overview card."""
from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.config import ConfigError
from src.jobs import (FAILED, MISSED, NOT_DUE, RECORD_COLUMNS, RUNNING, SUCCEEDED, DISABLED, JobsConfig,
                      fmt_duration, job_status, load_jobs_config, normalize_runs, parse_cron,
                      parse_jobs, sample_runs, scheduler_status, summarize)

NOW = datetime(2026, 12, 2, 11, 40)          # a Wednesday


# ------------------------------------------------------------------ cron
@pytest.mark.parametrize("expr,text", [
    ("*/15 * * * *", "Every 15 min"), ("0 6 * * *", "Daily 06:00"), ("0 9 * * 1-6", "Mon–Sat 09:00"),
    ("0 */2 * * *", "Every 2 h"), ("0 * * * *", "Hourly"), ("30 7 * * 1,3", "Mon, Wed 07:30"),
    ("@daily", "Daily 00:00"), ("5 4 1 * *", "5 4 1 * *"),
])
def test_cron_describe(expr, text):
    assert parse_cron(expr).describe() == text


def test_cron_previous_and_next():
    c = parse_cron("0 */2 * * *")
    assert c.previous(NOW) == datetime(2026, 12, 2, 10, 0)
    assert c.next(NOW) == datetime(2026, 12, 2, 12, 0)
    weekly = parse_cron("0 7 * * MON")
    assert weekly.previous(NOW) == datetime(2026, 11, 30, 7, 0)
    assert weekly.next(NOW) == datetime(2026, 12, 7, 7, 0)
    # day of month and day of week both set: either matches (standard cron)
    both = parse_cron("0 0 1 * 3")
    assert both.matches(datetime(2026, 12, 2, 0, 0)) and both.matches(datetime(2026, 12, 1, 0, 0))
    assert parse_cron("*/15 * * * *").count_between(NOW.replace(hour=0, minute=0), NOW) == 47


@pytest.mark.parametrize("bad", ["* * * *", "61 * * * *", "*/0 * * * *", "a b c d e", "5-1 * * * *"])
def test_cron_rejects_bad_expressions(bad):
    with pytest.raises(ValueError):
        parse_cron(bad)


# ------------------------------------------------------------------ config
def test_project_jobs_yaml_is_valid_and_every_task_exists():
    cfg = load_jobs_config()
    assert cfg.jobs and cfg.scheduler.enabled and cfg.record.file == "job_runs.csv"
    assert {j.job_type for j in cfg.jobs} == {"cron", "automated"}


@pytest.mark.parametrize("raw,msg", [
    ({"jobs": [{"name": "x"}]}, "needs an 'id'"),
    ({"jobs": [{"id": "a", "schedule": "0 6 * * *"}, {"id": "a", "schedule": "0 6 * * *"}]}, "twice"),
    ({"jobs": [{"id": "a", "type": "cron"}]}, "needs a schedule"),
    ({"jobs": [{"id": "a", "type": "weekly", "schedule": "0 6 * * *"}]}, "type must be"),
    ({"jobs": [{"id": "a", "schedule": "0 25 * * *"}]}, "out of range"),
    ({"jobs": [{"id": "a", "schedule": "0 6 * * *", "task": "nope"}]}, "no task 'nope'"),
    ({"scheduler": {"poll_seconds": 1}}, "5 or more"),
])
def test_bad_config_is_a_clear_error(raw, msg):
    with pytest.raises(ConfigError, match=msg):
        parse_jobs(raw, tasks={"a", "scheduler_heartbeat"})


# ------------------------------------------------------------------ statuses
def _cfg(**schedules) -> JobsConfig:
    jobs = [{"id": k, "type": "automated" if v is None else "cron", **({"schedule": v} if v else {})}
            for k, v in schedules.items()]
    return parse_jobs({"jobs": jobs})


def _runs(*rows) -> pd.DataFrame:
    df = pd.DataFrame([(*r, "schedule") for r in rows], columns=RECORD_COLUMNS)
    return normalize_runs(df)


def test_each_status():
    cfg = _cfg(ok="*/15 * * * *", bad="30 5 * * *", miss="0 */2 * * *", run=None, later="0 23 * * *",
               never="0 23 * * *")
    runs = _runs(
        ("ok", "2026-12-02 11:30:02", "2026-12-02 11:31:00", "SUCCESS", "22 rows"),
        ("ok", "2026-12-02 11:15:00", "2026-12-02 11:16:00", "FAILED", "x"),
        ("bad", "2026-12-02 05:30:00", "2026-12-02 05:40:00", "FAILED", "ORA-01013"),
        ("miss", "2026-12-02 08:00:00", "2026-12-02 08:06:12", "SUCCESS", ""),
        ("run", "2026-12-02 11:32:00", "", "RUNNING", ""),
        ("later", "2026-12-01 23:00:00", "2026-12-01 23:01:05", "SUCCESS", ""),
    )
    s = {x.job.job_id: x for x in summarize(cfg, runs, NOW).statuses}
    assert s["ok"].status == SUCCEEDED and (s["ok"].runs_ok_today, s["ok"].runs_failed_today) == (1, 1)
    assert s["ok"].next_run == datetime(2026, 12, 2, 11, 45) and fmt_duration(s["ok"].duration) == "0m 58s"
    assert s["bad"].status == FAILED and s["bad"].message == "ORA-01013"
    assert s["miss"].status == MISSED and "10:00" in s["miss"].message
    assert s["run"].status == RUNNING and s["run"].duration == timedelta(minutes=8)
    assert s["later"].status == NOT_DUE and s["never"].status == NOT_DUE
    assert [x.status for x in summarize(cfg, runs, NOW).statuses][:2] == [FAILED, MISSED]


def test_grace_period_and_early_start():
    cfg = _cfg(sync="*/15 * * * *")
    runs = _runs(("sync", "2026-12-02 11:29:30", "2026-12-02 11:30:10", "SUCCESS", ""))
    assert job_status(cfg.jobs[0], runs, NOW).status == SUCCEEDED
    runs = _runs(("sync", "2026-12-02 11:15:00", "2026-12-02 11:15:40", "SUCCESS", ""))
    assert job_status(cfg.jobs[0], runs, NOW.replace(minute=46)).status == MISSED
    assert job_status(cfg.jobs[0], runs, NOW).status == SUCCEEDED      # still within grace


def test_disabled_jobs_and_unknown_status():
    cfg = parse_jobs({"jobs": [{"id": "a", "schedule": "0 6 * * *"},
                               {"id": "b", "schedule": "0 6 * * *", "enabled": False}]})
    runs = _runs(("a", "2026-12-02 06:00:00", "2026-12-02 06:01:00", "WEIRD", "boom"))
    s = {x.job.job_id: x for x in summarize(cfg, runs, NOW).statuses}
    assert s["a"].status == FAILED and s["b"].status == DISABLED
    assert summarize(cfg, runs, NOW).scheduled == 1


def test_sample_run_record_shows_failed_and_missed():
    cfg = load_jobs_config()
    runs = normalize_runs(sample_runs(cfg, NOW))
    got = {x.status for x in summarize(cfg, runs, NOW).statuses}
    assert {SUCCEEDED, FAILED, MISSED} <= got


# ------------------------------------------------------------------ scheduler and run record
@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Config with a temp CSV folder (run record + .jobs) and a fixed set of jobs."""
    from src.config import load_config
    from src.job_tasks import TASKS
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    cfg = load_config(env_file="/nonexistent.env")
    calls = []

    def ok(ctx):
        calls.append(ctx.job_id)
        return f"done {ctx.options.get('n', 0)}"

    def boom(ctx):
        raise RuntimeError("database not reachable")

    monkeypatch.setitem(TASKS, "t_ok", ok)
    monkeypatch.setitem(TASKS, "t_boom", boom)
    jobs = parse_jobs({"jobs": [
        {"id": "every15", "schedule": "*/15 * * * *", "task": "t_ok", "options": {"n": 3}},
        {"id": "daily", "schedule": "0 6 * * *", "task": "t_ok"},
        {"id": "broken", "schedule": "*/15 * * * *", "task": "t_boom"},
        {"id": "manual", "type": "automated", "task": "t_ok"},
    ]}, tasks=set(TASKS))
    return cfg, jobs, calls


def _sched(cfg, jobs, now):
    import src.job_runner as jr
    return jr.Scheduler(config_loader=lambda: cfg, jobs_loader=lambda: jobs)


def test_due_jobs_only_within_grace_and_once_per_start(env):
    cfg, jobs, _ = env
    s = _sched(cfg, jobs, NOW)
    due = {j.job_id: slot for j, slot in s.due_jobs(jobs, NOW, {})}
    assert due == {"every15": datetime(2026, 12, 2, 11, 30), "broken": datetime(2026, 12, 2, 11, 30)}
    assert not s.due_jobs(jobs, NOW, {"every15": "2026-12-02 11:30:00", "broken": "2026-12-02 11:30:00"})


def test_tick_runs_due_and_requested_jobs_and_records_them(env, monkeypatch):
    import src.job_runner as jr
    from src.jobs import load_summary, record_path
    cfg, jobs, calls = env
    monkeypatch.setattr(jr, "local_now", lambda c: NOW)
    jr.request_run(cfg, jobs, "manual", "p.sharma")
    s = _sched(cfg, jobs, NOW)
    assert sorted(s.tick()) == ["broken", "every15", "manual"]
    s.wait_idle()
    assert s.tick() == []                                   # 11:30 start already run
    rec = pd.read_csv(record_path(cfg, jobs.record))
    assert list(rec.columns) == RECORD_COLUMNS and len(rec) == 3
    row = rec.set_index("JOB_ID")
    assert row.loc["every15", "STATUS"] == "SUCCESS" and row.loc["every15", "MESSAGE"] == "done 3"
    assert row.loc["broken", "STATUS"] == "FAILED" and "database not reachable" in row.loc["broken", "MESSAGE"]
    assert row.loc["manual", "TRIGGER"] == "Run now by p.sharma"
    summary, runs = load_summary(cfg, "Nokia OSS", jobs, now=NOW)
    st_ = {x.job.job_id: x.status for x in summary.statuses}
    assert st_ == {"every15": SUCCEEDED, "broken": FAILED, "manual": SUCCEEDED,
                   "daily": MISSED}                         # 06:00 passed with no run
    ok, text = scheduler_status(cfg, jobs, NOW)
    assert ok and "Scheduler running" in text


def test_only_one_process_runs_jobs(env, monkeypatch):
    import src.job_runner as jr
    cfg, jobs, _ = env
    monkeypatch.setattr(jr, "local_now", lambda c: NOW)
    first = _sched(cfg, jobs, NOW)
    first.tick()
    first.wait_idle()
    other = _sched(cfg, jobs, NOW)
    other.ident = "otherhost:1"
    jr.request_run(cfg, jobs, "manual", "x")
    assert other.tick() == []                               # first holds a fresh lock
    monkeypatch.setattr(jr, "local_now", lambda c: NOW + timedelta(minutes=3))
    assert other.tick() == ["manual"]                       # lock went stale: takes over
    other.wait_idle()


def test_running_marker_and_a_stale_one(env):
    import json
    from src.jobs import jobs_state_dir, read_runs
    cfg, jobs, _ = env
    folder = jobs_state_dir(cfg, jobs.record) / "running"
    folder.mkdir(parents=True)
    (folder / "every15.json").write_text(json.dumps({"job_id": "every15", "start": "2026-12-02 11:35:00"}))
    (folder / "daily.json").write_text(json.dumps({"job_id": "daily", "start": "2026-12-02 06:00:00"}))
    runs = read_runs(cfg, jobs, NOW).set_index("job_id")
    assert runs.loc["every15", "status"] == RUNNING
    assert runs.loc["daily", "status"] == FAILED and "No result after 60 min" in runs.loc["daily", "message"]


def test_scheduler_not_running_and_off(env):
    cfg, jobs, _ = env
    assert scheduler_status(cfg, jobs, NOW) == (False, "Scheduler is not running yet (it starts with the app)")
    off = parse_jobs({"scheduler": {"enabled": False}})
    assert not scheduler_status(cfg, off, NOW)[0]
    assert _sched(cfg, off, NOW).tick() == []


def test_prune_record(env):
    from src.job_runner import append_run, prune_record
    cfg, jobs, _ = env
    for day in ("2026-10-01", "2026-12-01"):
        append_run(cfg, jobs, {"JOB_ID": "daily", "START_TIME": f"{day} 06:00:00", "END_TIME": f"{day} 06:01:00",
                               "STATUS": "SUCCESS", "MESSAGE": "", "TRIGGER": "schedule"})
    assert prune_record(cfg, jobs, NOW) == (1, 1)


def test_builtin_jobs_run(env):
    from src.job_runner import run_job
    cfg, _, _ = env
    jobs = load_jobs_config()
    import shutil
    from tests.conftest import ROOT
    for f in (ROOT / "sample_data").glob("*.csv"):
        shutil.copy(f, cfg.settings.csv_folder)
    for job in jobs.jobs:
        if job.inputs:
            continue                                  # needs user input (tests/test_recon.py)
        row = run_job(cfg, jobs, job, "test")
        assert row["STATUS"] == "SUCCESS", (job.job_id, row["MESSAGE"])


# ------------------------------------------------------------------ navigation and pages
def test_nokia_pages_follow_nokia_dashboards_in_the_side_panel():
    from src.config import load_config
    from src.layout import load_layout, nav_entries
    e = [x for x in nav_entries(load_layout(load_config())) if x.section == "Nokia OSS"]
    assert [x.key for x in e] == ["nokia_dashboards", "nokia_live", "nokia_jobs_v2",
                                  "nokia_jobs"]   # Nokia Jobs, then Nokia Jobs (Backup)


pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.test_ui_smoke import csv_provider  # noqa: E402,F401  (fixture)


@pytest.fixture()
def run_log(csv_provider, tmp_path):
    """Sample run record for 'now' in the temp CSV folder used by csv_provider."""
    from src.jobs import local_now
    from src.dashboard_cache import get_config
    cfg = load_jobs_config()
    sample_runs(cfg, local_now(get_config())).to_csv(tmp_path / "job_runs.csv", index=False)
    yield tmp_path


def _app(page, username=None):
    from src.auth.context import get_auth_service
    from tests.conftest import TEST_ADMIN, sign_in
    at = AppTest.from_file("../app.py", default_timeout=30)
    sign_in(at, get_auth_service(), username or TEST_ADMIN)
    at.run()
    at.switch_page(page)
    at.run()
    return at


def test_nokia_jobs_page(run_log):
    at = _app("views/10_Nokia_Jobs.py")
    assert not at.exception, at.exception
    assert any(t.value == "Nokia Jobs (Backup)" for t in at.title)
    assert [t.label for t in at.tabs] == ["Jobs today", "Job results", "Run history"]
    html = " ".join(m.value for m in at.markdown)
    assert "jobs-table" in html and "Nokia daily reports load" in html and "Jobs scheduled" in html
    assert any("Scheduler is not running" in w.value for w in at.warning)
    assert len(at.dataframe) == 1                          # Run history table
    assert any(b.label == "Download run history as CSV" for b in at.get("download_button"))


def test_run_now_requests_a_run_and_is_audited(run_log):
    from src.auth.context import get_auth_service
    at = _app("views/10_Nokia_Jobs.py")
    at.selectbox(key="jobs-run-pick").set_value("scheduler_heartbeat").run()
    at.button(key="jobs-run-now-btn").click().run()
    assert not at.exception, at.exception
    assert (run_log / ".jobs" / "requests" / "scheduler_heartbeat.json").is_file()
    svc = get_auth_service()
    assert "Ran a job now" in [e.event for e in svc.list_audit(svc.store.get("test.admin"))]


def test_page_without_any_run_yet(csv_provider):
    at = _app("views/10_Nokia_Jobs.py")
    assert not at.exception, at.exception
    assert not any("could not be read" in e.value for e in at.error)
    assert "Not due yet" in " ".join(m.value for m in at.markdown) or \
        "Missed" in " ".join(m.value for m in at.markdown)


def test_l1_sees_jobs_but_cannot_run_or_download(run_log):
    from tests.test_settings import _l1_user
    at = _app("views/10_Nokia_Jobs.py", _l1_user())
    assert not at.exception, at.exception
    assert any(t.value == "Nokia Jobs (Backup)" for t in at.title)
    assert not at.get("download_button")
    assert not [b for b in at.button if b.key == "jobs-run-now-btn"]


def test_nokia_live_shows_cdfee_and_order_count(monkeypatch, tmp_path):
    import shutil
    import src.dashboard_cache as dc
    from src.backend_data_provider import BackendDataProvider
    from src.config import load_config
    from tests.conftest import ROOT
    for f in ("cdfee.csv", "order_count.csv", "non_field_orders.csv"):
        shutil.copy(ROOT / "sample_data" / f, tmp_path / f)
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    cfg = load_config(env_file="/nonexistent.env")
    monkeypatch.setattr(dc, "_config", cfg)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(cfg))
    dc.clear_cache()
    at = _app("views/11_Nokia_Live.py")
    assert not at.exception, at.exception
    html = " ".join(m.value for m in at.markdown)
    assert "data-report='cdfee'" in html and "data-report='order_count'" in html
    assert "COMPLETE ORDER COUNT FOR DAY STATUS" in html and ">CDFEE<" in html
    assert html.index("02-Dec-2026") < html.index("18-Nov-2026")      # newest day first
    assert "data-report='non_field_orders'" in html and "NON-FIELD ORDERS" in html
    nf = html[html.index("data-report='non_field_orders'"):]
    assert "RECEIVED_TIME" in nf and "CHANGE_OWNER" in nf
    assert nf.index("02-Dec-2026 08:39") < nf.index("02-Dec-2026 00:")   # newest request first
    dc.clear_cache()


def test_overview_shows_the_nokia_program_card(run_log):
    at = _app("views/01_Overview.py")
    assert not at.exception, at.exception
    assert any(s.value == "Programs" for s in at.subheader)
    html = " ".join(m.value for m in at.markdown)
    assert "Nokia Jobs (today)" in html and "Reports fetched" in html and "Missed" in html


def test_hidden_jobs_page_drops_jobs_from_the_overview_card(run_log):
    from src.app_settings import AppSettings, save_settings
    save_settings(AppSettings(frozenset({"nokia_jobs"})))
    at = _app("views/01_Overview.py")
    assert not at.exception, at.exception
    html = " ".join(m.value for m in at.markdown)
    assert "Reports fetched" in html and "Nokia Jobs (today)" not in html
