"""Nokia Jobs > Order Repush: one repush at a time for all users, its live status and history."""
import json
import threading
from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.config import load_config
from src.job_runner import RunBusy, Scheduler, active_run, cancel_request, request_run, run_job
from src.jobs import TIME_FMT, jobs_state_dir, load_jobs_config, local_now, results_dir

JOB = "atom_nokia_recon"
P = {"from": "17-NOV-26 01:00:00 PM", "to": "17-NOV-26 02:00:00 PM"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    return load_config(env_file="/nonexistent.env"), load_jobs_config()


def _marker(cfg, jobs, start, **extra):
    f = jobs_state_dir(cfg, jobs.record) / "running" / f"{JOB}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"job_id": JOB, "start": start.strftime(TIME_FMT), "by": "asha",
                             "params": P, "progress": "Checking orders in Nokia: batch 2 of 5", **extra}))
    return f


def test_second_repush_is_refused_while_one_waits(env):
    cfg, jobs = env
    request_run(cfg, jobs, JOB, "asha", P)
    with pytest.raises(RunBusy) as err:
        request_run(cfg, jobs, JOB, "ravi", {**P, "to": "17-NOV-26 03:00:00 PM"})
    assert err.value.active["by"] == "asha" and err.value.active["state"] == "queued"
    assert "started by asha" in str(err.value)
    req = json.loads((jobs_state_dir(cfg, jobs.record) / "requests" / f"{JOB}.json").read_text())
    assert req["by"] == "asha" and req["params"]["to"] == P["to"]          # not overwritten
    assert cancel_request(cfg, jobs, JOB)["by"] == "asha"
    request_run(cfg, jobs, JOB, "ravi", P)                                 # free again


def test_second_repush_is_refused_while_one_runs(env):
    cfg, jobs = env
    _marker(cfg, jobs, local_now(cfg) - timedelta(minutes=5))
    a = active_run(cfg, jobs, JOB)
    assert a["state"] == "running" and a["by"] == "asha" and a["params"]["from"] == P["from"]
    assert "batch 2 of 5" in a["progress"]
    with pytest.raises(RunBusy):
        request_run(cfg, jobs, JOB, "ravi", P)


def test_marker_left_by_a_stopped_app_does_not_block(env):
    cfg, jobs = env
    _marker(cfg, jobs, local_now(cfg) - timedelta(minutes=jobs.job(JOB).timeout_minutes + 1))
    assert active_run(cfg, jobs, JOB) is None
    request_run(cfg, jobs, JOB, "ravi", P)


def test_users_pressing_start_together_start_one_repush(env):
    cfg, jobs = env
    ok, busy = [], []
    go = threading.Barrier(8)

    def press(i):
        go.wait()
        try:
            request_run(cfg, jobs, JOB, f"user{i}", P)
            ok.append(i)
        except RunBusy:
            busy.append(i)
    threads = [threading.Thread(target=press, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 1 and len(busy) == 7


def test_run_is_always_waiting_or_running_and_records_who_and_progress(env, monkeypatch):
    import src.job_tasks as jt
    cfg, jobs = env
    seen = {}
    gate = threading.Event()

    def fake(ctx):
        ctx.progress("Repushing missing orders: 3 of 9")
        seen["active"] = active_run(cfg, jobs, JOB)
        seen["request_left"] = (jobs_state_dir(cfg, jobs.record) / "requests" / f"{JOB}.json").exists()
        gate.wait(5)
        return "done"
    monkeypatch.setitem(jt.TASKS, jobs.job(JOB).task_name, fake)
    request_run(cfg, jobs, JOB, "asha", P)
    sch = Scheduler(lambda: cfg, lambda: jobs)
    assert sch.tick() == [JOB]
    for _ in range(100):
        if "active" in seen:
            break
        threading.Event().wait(0.05)
    assert seen["active"]["state"] == "running" and seen["active"]["by"] == "asha"
    assert seen["active"]["progress"] == "Repushing missing orders: 3 of 9"
    assert not seen["request_left"]                       # request removed once running
    with pytest.raises(RunBusy):
        request_run(cfg, jobs, JOB, "ravi", P)
    gate.set()
    sch.wait_idle()
    assert active_run(cfg, jobs, JOB) is None
    (run,) = list(results_dir(cfg, jobs.record, JOB).iterdir())
    req = json.loads((run / "request.json").read_text())
    assert req["by"] == "asha" and req["params"]["to"] == P["to"]


def test_other_jobs_can_still_be_asked_twice(env):
    cfg, jobs = env
    request_run(cfg, jobs, "scheduler_heartbeat", "asha")
    request_run(cfg, jobs, "scheduler_heartbeat", "ravi")


# ------------------------------------------------------------------ page
pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402
from tests.test_ui_smoke import csv_provider  # noqa: E402,F401  (fixture)
from tests.test_recon import script  # noqa: E402,F401  (fixture)


def _page(username=None):
    from src.auth.context import get_auth_service
    from tests.conftest import TEST_ADMIN, sign_in
    at = AppTest.from_file("../views/12_Nokia_Jobs.py", default_timeout=30)
    sign_in(at, get_auth_service(), username or TEST_ADMIN)
    at.run()
    return at


def test_order_repush_page_starts_a_repush(csv_provider, tmp_path):
    at = _page()
    assert not at.exception, at.exception
    assert any(t.value == "Nokia Jobs" for t in at.title)
    assert [t.label for t in at.tabs] == ["Order Repush"]
    assert any("No order repush is running" in s.value for s in at.success)
    assert at.button(key="rp-run").disabled is False
    at.button(key="rp-run").click().run()
    assert not at.exception, at.exception
    req = json.loads((tmp_path / ".jobs" / "requests" / f"{JOB}.json").read_text())
    assert set(req["params"]) == {"from", "to"} and req["by"]
    # now waiting: the page says who started it and Start is disabled
    at.run()
    html = " ".join(m.value for m in at.markdown)
    assert "Waiting to start" in html
    assert at.button(key="rp-run").disabled
    assert any("Only one repush can run at a time" in e.value for e in at.error)
    at.button(key="rp-cancel").click().run()
    assert not (tmp_path / ".jobs" / "requests" / f"{JOB}.json").exists()


def test_order_repush_page_shows_the_running_repush_and_history(csv_provider, script, tmp_path):
    from src.dashboard_cache import get_config
    from tests.test_recon import save_run
    cfg, jobs = get_config(), load_jobs_config()
    now = local_now(cfg)
    _marker(cfg, jobs, now - timedelta(minutes=3))
    start = (now - timedelta(hours=2)).replace(microsecond=0)
    save_run(script, start)
    pd.DataFrame([{"JOB_ID": JOB, "START_TIME": start.strftime(TIME_FMT),
                   "END_TIME": (start + timedelta(minutes=4)).strftime(TIME_FMT), "STATUS": "SUCCESS",
                   "MESSAGE": "ok", "TRIGGER": "Run now by ravi"}]).to_csv(tmp_path / "job_runs.csv", index=False)
    at = _page()
    assert not at.exception, at.exception
    html = " ".join(m.value for m in at.markdown)
    assert "repush-now" in html and "asha" in html and "batch 2 of 5" in html
    assert at.button(key="rp-run").disabled
    assert any("started by **asha**" in e.value for e in at.error)
    hist = at.dataframe[0].value
    row = hist[hist["Started by"] == "ravi"].iloc[0]
    assert row["From"] == P["from"] and row["To"] == P["to"] and row["Mode"] == "LIVE push"
    assert str(row["Repushed"]) == "1"
    assert any(b.label == "Download Missing in Nokia CSV" for b in at.get("download_button"))
    assert not [c for c in at.checkbox if c.key in ("rp-dry", "rp-confirm")]


def test_l1_sees_repushes_but_cannot_start_one(csv_provider):
    from tests.test_settings import _l1_user
    at = _page(_l1_user())
    assert not at.exception, at.exception
    assert not [b for b in at.button if b.key == "rp-run"]
    assert not at.get("download_button")
