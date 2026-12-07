"""Nokia Jobs (Backup): the first Nokia Jobs page, kept unchanged as a backup. The jobs the app runs on a schedule and their results (Nokia OSS section).

The jobs are coded in src/job_tasks.py and listed in config/jobs.yaml; the in-app
scheduler (src/job_runner.py) runs them and records every run, which this page reads.
Sub-tabs: Jobs today (key figures, one row per job; View & edit: Run now), Run
history (every run of the last days; View & edit may download it).
"""
from __future__ import annotations

import html

import pandas as pd
import streamlit as st

from src.auth.session import audit_action, can_edit, current_user, require_edit, require_view, subtabs
from src.config import ConfigError
from src.dashboard_cache import get_config
from src.jobs import (DISABLED, FAILED, MISSED, NOT_DUE, RUNNING, SUCCEEDED,
                      fmt_duration, load_jobs_config, load_summary, scheduler_status)
from src.job_runner import RunBusy, pending_requests, request_run
from src.ui_components import download_csv, kpi_card

require_view("nokia_jobs")  # server-side check: this role may open this screen

PROGRAM = "Nokia OSS"
PILL = {SUCCEEDED: "healthy", FAILED: "failed", MISSED: "warning", RUNNING: "info",
        NOT_DUE: "disabled", DISABLED: "disabled"}

cfg = get_config()
try:
    jobs_cfg = load_jobs_config()
except ConfigError as exc:
    st.title("Nokia Jobs (Backup)")
    st.error(f"Configuration error: {exc}")
    st.stop()

summary, runs = load_summary(cfg, PROGRAM, jobs_cfg)
now = summary.now

st.title("Nokia Jobs (Backup)")
st.caption(f"{PROGRAM} · Jobs run by this app · Today **{now:%d-%b-%Y}**, updated **{now:%H:%M}**")
if "jobs_toast" in st.session_state:
    st.toast(st.session_state.pop("jobs_toast"))
_ok, _text = scheduler_status(cfg, jobs_cfg, now)
if _ok:
    st.success(_text, icon="✅")
else:
    st.warning(_text + ". Scheduled jobs do not run until it is running again.", icon="⏸️")
if summary.error:
    st.error(f"**The run record could not be read:** {summary.error}. Jobs are shown without results.",
             icon="⚠️")
if not summary.statuses:
    st.info(f"No jobs are set up for {PROGRAM}. Add them under `jobs:` in config/jobs.yaml.")
    st.stop()


def _fmt(t) -> str:
    return "—" if t is None or pd.isna(t) else f"{t:%d %b %H:%M}"


def _tab_jobs() -> None:
    # ---- filters: job type and status (counts follow the type filter)
    f1, f2 = st.columns([1, 2.4])
    types = {"All": None, "Cron": "cron", "Automated": "automated"}
    pick_type = f1.segmented_control(
        "Type", list(types), default="All", key="jobs-type",
        format_func=lambda t: f"{t} {len(summary.by_type(types[t]).statuses)}")
    view = summary.by_type(types.get(pick_type or "All"))
    statuses = ["All", SUCCEEDED, FAILED, MISSED, RUNNING, NOT_DUE] + (
        [DISABLED] if view.count(DISABLED) else [])
    pick_status = f2.segmented_control(
        "Status", statuses, default="All", key="jobs-status",
        format_func=lambda s: f"{s} {len(view.statuses) if s == 'All' else view.count(s)}")

    # ---- key figures for the jobs of the picked type
    c = st.columns(5)
    n_cron = sum(1 for s in view.statuses if s.job.job_type == "cron" and s.status != DISABLED)
    kpi_card(c[0], "Jobs scheduled", str(view.scheduled), "info",
             f"{n_cron} cron · {view.scheduled - n_cron} automated")
    kpi_card(c[1], "Succeeded", str(view.count(SUCCEEDED)), "healthy", "last run succeeded")
    kpi_card(c[2], "Failed", str(view.count(FAILED)), "failed",
             f"last run failed · {view.runs_failed_today} failed runs today")
    kpi_card(c[3], "Missed", str(view.count(MISSED)), "warning", "expected run not recorded")
    kpi_card(c[4], "Running / not due yet", str(view.count(RUNNING) + view.count(NOT_DUE)), "disabled",
             f"{view.count(RUNNING)} running · {view.count(NOT_DUE)} not due yet")

    bad, missed = view.count(FAILED), view.count(MISSED)
    if bad or missed:
        st.error(f"{bad} job{'s' if bad != 1 else ''} failed and {missed} missed "
                 f"{'their' if missed != 1 else 'its'} run. {view.runs_ok_today:,} runs succeeded today.",
                 icon="⚠️")

    shown = [s for s in view.statuses if pick_status in (None, "All") or s.status == pick_status]
    if not shown:
        st.info("No jobs match these filters.")
        return
    rows = []
    for s in shown:
        j = s.job
        rows.append(
            "<tr>"
            f"<td><strong>{html.escape(j.name)}</strong><br><span class='resp-note'>"
            f"{html.escape(j.job_id)}</span></td>"
            f"<td>{html.escape(j.type_label)}</td>"
            f"<td>{html.escape(j.when)}<br><code>{html.escape(j.schedule.expr) if j.schedule else '—'}</code></td>"
            f"<td><span class='pill {PILL[s.status]}'>{html.escape(s.status)}</span></td>"
            f"<td>{_fmt(s.last_start)}</td>"
            f"<td>{fmt_duration(s.duration)}{' (running)' if s.status == RUNNING else ''}</td>"
            f"<td>{s.runs_ok_today} ok · {s.runs_failed_today} failed</td>"
            f"<td>{_fmt(s.next_run)}</td>"
            f"<td>{html.escape(s.message or j.description)}</td></tr>")
    head = "".join(f"<th>{h}</th>" for h in ("Job", "Type", "Schedule", "Status", "Last run",
                                              "Duration", "Runs today", "Next run", "Message"))
    st.markdown(f"<div class='jobs-table-wrap'><table class='jobs-table'><thead><tr>{head}</tr></thead>"
                f"<tbody>{''.join(rows)}</tbody></table></div>", unsafe_allow_html=True)
    _run_now(view)
    st.caption(f"Failed and missed jobs are listed first. **Missed**: the schedule says the job "
               f"should have started more than {jobs_cfg.grace_minutes} minutes ago, but no run was "
               "recorded (e.g. the app was stopped then).")


def _range_inputs(job) -> dict | None:
    """From / To for a job with inputs: datetime_range (the repush script). None until valid."""
    from src.ui_repush import range_inputs
    st.markdown("**Time range** · Atom orders started between From and To")
    return range_inputs(now, "jobs-in")


def _run_now(view) -> None:
    # ---- View & edit on Jobs today: start a job now (the scheduler picks it up within seconds)
    if not can_edit("nokia_jobs", "jobs"):
        return
    jobs = [s.job for s in view.statuses if s.status != DISABLED]
    if not jobs:
        return
    waiting = pending_requests(cfg, jobs_cfg)
    with st.container(border=True, key="jobs-run-now"):
        jid = st.selectbox("Run a job now", [j.job_id for j in jobs], key="jobs-run-pick",
                           format_func=lambda k: jobs_cfg.job(k).name)
        job = jobs_cfg.job(jid)
        params: dict | None = {}
        if job.inputs == "datetime_range":
            params = _range_inputs(job)
        busy = jid in waiting or any(s.job.job_id == jid and s.status == RUNNING for s in view.statuses)
        b, c = st.columns([1, 4], vertical_alignment="center")
        if b.button("Run now", key="jobs-run-now-btn", type="primary", width="stretch",
                    disabled=busy or params is None):
            require_edit("nokia_jobs", "jobs")     # checked again on the server
            user = current_user()
            try:
                request_run(cfg, jobs_cfg, jid, user.username if user else "", params)
            except RunBusy as exc:               # one repush at a time, for all users
                st.error(f"{job.name} was not started. {exc}.")
                return
            detail = job.name + (f" ({params['from']} to {params['to']})" if params else "")
            audit_action("Ran a job now", detail)
            st.session_state["jobs_toast"] = (f"{job.name} will start within "
                                              f"{jobs_cfg.scheduler.poll_seconds} seconds.")
            st.rerun()
        c.caption("Already running or waiting to start." if busy else
                  "Fix the inputs above to run it." if params is None else
                  "The run is recorded like a scheduled one, with your name as the trigger." +
                  (" Its result files appear on the Job results tab." if job.inputs else ""))


def _tab_results() -> None:
    # ---- results of a job run (the repush script's four CSVs in reports/repush/), newest first
    import json
    from datetime import datetime
    from src.jobs import results_dir
    from src.ui_repush import render_results
    with_files = {s.job.job_id: s.job.name for s in summary.statuses
                  if results_dir(cfg, jobs_cfg.record, s.job.job_id).is_dir()}
    if not with_files:
        st.info("No job has saved results yet. Run the repush with Run now on the Jobs today tab.")
        return
    a, b = st.columns([1.4, 2])
    jid = a.selectbox("Job", list(with_files), format_func=with_files.get, key="jobs-res-job")
    folders = sorted((p for p in results_dir(cfg, jobs_cfg.record, jid).iterdir()
                      if (p / "summary.json").is_file()), reverse=True)
    if not folders:
        st.info("No results for this job yet.")
        return

    def label(p):
        try:
            return datetime.strptime(p.name, "%Y%m%d_%H%M%S").strftime("%d %b %Y %H:%M:%S")
        except ValueError:
            return p.name
    run = b.selectbox("Run", folders, format_func=label, key="jobs-res-run")
    try:
        info = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    except Exception:
        info = {}
    render_results(info, "dl-res", ("nokia_jobs", "results"))


def _tab_history() -> None:
    names = {s.job.job_id: s.job.name for s in summary.statuses}
    f1, f2 = st.columns([1.4, 2])
    pick = f1.selectbox("Job", ["all", *names], format_func=lambda k: "All jobs" if k == "all" else names[k],
                        key="jobs-hist-job")
    mine = runs if pick == "all" else runs[runs["job_id"] == pick]
    st_pick = f2.segmented_control(
        "Status", ["All", SUCCEEDED, FAILED, RUNNING], default="All", key="jobs-hist-status",
        format_func=lambda s: f"{s} {len(mine) if s == 'All' else int((mine['status'] == s).sum())}")
    if st_pick not in (None, "All"):
        mine = mine[mine["status"] == st_pick]
    if mine.empty:
        st.info("No runs recorded for this choice." if not summary.error else "No run record to show.")
        return
    dur = (mine["end"].fillna(pd.Timestamp(now)) - mine["start"])
    table = pd.DataFrame({
        "Job": mine["job_id"].map(names).fillna(mine["job_id"]),
        "Started": mine["start"].dt.strftime("%d %b %Y %H:%M:%S"),
        "Finished": mine["end"].dt.strftime("%d %b %Y %H:%M:%S").fillna("—"),
        "Duration": [fmt_duration(d) for d in dur],
        "Status": mine["status"],
        "Message": mine["message"],
        "Started by": mine["trigger"].replace({"schedule": "Schedule"}),
    })
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"Message": st.column_config.TextColumn(width="large")})
    st.caption(f"Runs from the last {jobs_cfg.record.lookback_days} days, newest first.")
    download_csv(table, f"nokia_job_runs_{now:%Y%m%d}.csv", label="Download run history as CSV",
                 key="dl_job_runs", perm=("nokia_jobs", "history"))


for _key, _tab in subtabs("nokia_jobs").items():
    with _tab:
        {"jobs": _tab_jobs, "results": _tab_results, "history": _tab_history}[_key]()

