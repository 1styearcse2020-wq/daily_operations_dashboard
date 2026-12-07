"""Nokia Jobs (Nokia OSS section). Sub page: Order Repush.

Order Repush runs the team's repush script, scripts/atom_nokia_repush.py (job
atom_nokia_recon in config/jobs.yaml), for the From / To the user picks here; the
script is otherwise unchanged. The page shows:
  * Current activity: the repush running now or waiting to start (who started it,
    since when, From / To, and what the script is doing now), refreshed every few
    seconds;
  * Start a repush: From / To date and time pickers (End not earlier than Start).
    Only one repush can wait or run at a time, for all users (src/job_runner.py
    request_run, checked under a lock shared by every app process);
  * Repush history: every repush of the last days with its From / To and counts,
    and the four CSVs the script wrote to reports/repush/ for a picked run.
The first Nokia Jobs page is kept unchanged as Nokia Jobs (Backup).
"""
from __future__ import annotations

import html
import json
from datetime import datetime

import pandas as pd
import streamlit as st

from src.auth.session import audit_action, can_edit, current_user, require_edit, require_view, subtabs
from src.config import ConfigError
from src.dashboard_cache import get_config
from src.job_runner import RunBusy, active_run, cancel_request, request_run
from src.jobs import (FAILED, RUNNING, SUCCEEDED, TIME_FMT, fmt_duration, load_jobs_config, local_now,
                      read_runs, results_dir, scheduler_status)
from src.ui_components import download_csv, kpi_card
from src.ui_repush import range_inputs, render_results

PAGE = "nokia_jobs_v2"
JOB_ID = "atom_nokia_recon"
REFRESH_SECONDS = 5

require_view(PAGE)  # server-side check: this role may open this screen

cfg = get_config()
st.title("Nokia Jobs")
try:
    jobs_cfg = load_jobs_config()
except ConfigError as exc:
    st.error(f"Configuration error: {exc}")
    st.stop()
job = jobs_cfg.job(JOB_ID)
now = local_now(cfg)
st.caption(f"Nokia OSS · Jobs run by this app · Today **{now:%d-%b-%Y}**, updated **{now:%H:%M}**")
if "repush_toast" in st.session_state:
    st.toast(st.session_state.pop("repush_toast"))
if job is None:
    st.error(f"The order repush job `{JOB_ID}` is not in config/jobs.yaml.")
    st.stop()
_ok, _text = scheduler_status(cfg, jobs_cfg, now)
if not _ok:
    st.warning(_text + ". A repush you start waits until the scheduler is running again.", icon="⏸️")


def _when(text: str) -> str:
    try:
        return datetime.strptime(text, TIME_FMT).strftime("%d %b %Y %H:%M:%S")
    except (TypeError, ValueError):
        return text or "—"


def _who(active: dict) -> str:
    return active.get("by") or active.get("trigger") or "the scheduler"


# ------------------------------------------------------------------ current activity
@st.fragment(run_every=REFRESH_SECONDS)
def _current() -> None:
    active = active_run(cfg, jobs_cfg, JOB_ID)
    # when a run starts or ends, refresh the whole page (start form and history)
    sig = (active or {}).get("state"), (active or {}).get("since")
    if st.session_state.get("repush_sig", sig) != sig:
        st.session_state["repush_sig"] = sig
        st.rerun(scope="app")
    st.session_state["repush_sig"] = sig
    st.markdown("**Current activity**")
    if not active:
        st.success("No order repush is running. You can start one below.", icon="✅")
        return
    p = active["params"]
    state = "running" if active["state"] == "running" else "waiting to start"
    rows = [("Status", f"<span class='pill {'info' if state == 'running' else 'warning'}'>"
                       f"{'Running' if state == 'running' else 'Waiting to start'}</span>"),
            ("Started by", html.escape(_who(active))),
            ("Since", html.escape(_when(active["since"]))),
            ("From", html.escape(str(p.get("from", "—")))),
            ("To", html.escape(str(p.get("to", "—")))),
            ("Now", html.escape(active.get("progress") or "—")
             + f" <span class='resp-note'>(updated {html.escape(_when(active.get('updated', '')))})</span>")]
    body = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)
    st.markdown(f"<div class='jobs-table-wrap'><table class='jobs-table repush-now'>{body}</table></div>",
                unsafe_allow_html=True)
    try:
        since = datetime.strptime(active["since"], TIME_FMT)
        st.caption(f"Running for {fmt_duration(local_now(cfg) - since)} · refreshed every "
                   f"{REFRESH_SECONDS} seconds · a run with no result after {job.timeout_minutes} min "
                   "is shown as failed.")
    except (KeyError, ValueError):
        pass
    if active["state"] == "queued" and can_edit(PAGE, "repush"):
        if st.button("Cancel this waiting repush", key="rp-cancel"):
            require_edit(PAGE, "repush")
            info = cancel_request(cfg, jobs_cfg, JOB_ID)
            if info:
                audit_action("Cancelled an order repush",
                             f"{(info.get('params') or {}).get('from')} to {(info.get('params') or {}).get('to')}, "
                             f"started by {info.get('by', '')}")
                st.session_state["repush_toast"] = "The waiting repush was cancelled."
            st.rerun(scope="app")


# ------------------------------------------------------------------ start a repush
def _start_form() -> None:
    if not can_edit(PAGE, "repush"):
        st.caption("Your role can view repushes but not start one.")
        return
    if not job.enabled:
        st.info("The order repush job is disabled in config/jobs.yaml.")
        return
    active = active_run(cfg, jobs_cfg, JOB_ID)
    with st.container(border=True, key="rp-start"):
        st.markdown("**Start a repush** · Atom orders started between From and To that are missing "
                    "in Nokia are sent to FlowOne again")
        params = range_inputs(now, "rp")
        b, c = st.columns([1, 4], vertical_alignment="center")
        pressed = b.button("Start repush", key="rp-run", type="primary", width="stretch",
                           disabled=active is not None or params is None)
        if active is not None:
            p = active["params"]
            c.error(f"Another repush is {'running' if active['state'] == 'running' else 'waiting to start'}: "
                    f"started by **{_who(active)}** at **{_when(active['since'])}** "
                    f"({p.get('from', '?')} to {p.get('to', '?')}). "
                    "Only one repush can run at a time; start yours when it has finished.")
        elif params is None:
            c.caption("Fix the inputs above to start it.")
        else:
            c.caption(f"The scheduler starts it within {jobs_cfg.scheduler.poll_seconds} seconds. "
                      "It is recorded with your name.")
        if pressed and params is not None:
            require_edit(PAGE, "repush")        # checked again on the server
            user = current_user()
            try:
                request_run(cfg, jobs_cfg, JOB_ID, user.username if user else "", params)
            except RunBusy as exc:              # someone else started one a moment ago
                st.error(f"The repush was not started. {exc}. Only one repush can run at a time.")
                return
            audit_action("Started an order repush", f"{params['from']} to {params['to']}")
            st.session_state["repush_toast"] = "Order repush requested. It starts within seconds."
            st.rerun()


# ------------------------------------------------------------------ history
def _run_files(start: pd.Timestamp) -> tuple[dict, dict]:
    """Who asked for the run with which From / To, and the script's results (summary.json)."""
    folder = results_dir(cfg, jobs_cfg.record, JOB_ID, start.to_pydatetime())

    def read(name):
        try:
            return json.loads((folder / name).read_text(encoding="utf-8"))
        except Exception:
            return {}
    return read("request.json"), read("summary.json")


def _history() -> None:
    st.markdown("**Repush history**")
    try:
        runs = read_runs(cfg, jobs_cfg, now)
    except Exception as exc:                    # the page still works without the record
        st.error(f"The run record could not be read: {exc}")
        return
    runs = runs[runs["job_id"] == JOB_ID]
    if runs.empty:
        st.info(f"No repush in the last {jobs_cfg.record.lookback_days} days.")
        return
    rows, results = [], {}
    for _, r in runs.iterrows():
        req, summ = _run_files(r["start"])
        params = req.get("params") or {}
        end = r["end"] if pd.notna(r["end"]) else None
        rows.append({
            "Started": r["start"].strftime("%d %b %Y %H:%M:%S"),
            "Finished": end.strftime("%d %b %Y %H:%M:%S") if end is not None else "—",
            "Duration": fmt_duration((end or pd.Timestamp(now)) - r["start"]),
            "Started by": req.get("by") or str(r["trigger"]).replace("Run now by ", ""),
            "From": summ.get("from") or params.get("from", "—"),
            "To": summ.get("to") or params.get("to", "—"),
            "Mode": ("Dry run" if "DRY" in str(summ.get("mode", "")).upper() else "LIVE push")
            if summ else "—",
            "Status": r["status"],
            "Atom orders": summ.get("total_atom"),
            "Missing in Nokia": summ.get("missing"),
            "Repushed": summ.get("repushed"),
            "Message": r["message"],
        })
        if summ:
            results[rows[-1]["Started"]] = summ
    table = pd.DataFrame(rows)
    for c in ("Atom orders", "Missing in Nokia", "Repushed"):      # whole numbers, blank while running
        table[c] = pd.to_numeric(table[c], errors="coerce").astype("Int64")
    k = st.columns(4)
    kpi_card(k[0], "Repushes", str(len(table)), "info", f"last {jobs_cfg.record.lookback_days} days")
    kpi_card(k[1], "Succeeded", str(int((table["Status"] == SUCCEEDED).sum())), "healthy")
    kpi_card(k[2], "Failed", str(int((table["Status"] == FAILED).sum())), "failed")
    kpi_card(k[3], "Orders repushed", f"{int(pd.to_numeric(table['Repushed'], errors='coerce').fillna(0).sum()):,}",
             "healthy", "live and dry runs")
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"Message": st.column_config.TextColumn(width="large")})
    st.caption("Newest first. " + (f"{(table['Status'] == RUNNING).sum()} running now." if
                                   (table["Status"] == RUNNING).any() else ""))
    download_csv(table, f"order_repush_history_{now:%Y%m%d}.csv", label="Download repush history as CSV",
                 key="rp-dl-hist", perm=(PAGE, "repush"))

    if not results:
        return
    st.markdown("**Results of a repush**")
    pick = st.selectbox("Repush started at", list(results), key="rp-run-pick")
    render_results(results[pick], "rp-dl", (PAGE, "repush"))


def _tab_repush() -> None:
    _current()
    _start_form()
    _history()


for _key, _tab in subtabs(PAGE).items():
    with _tab:
        {"repush": _tab_repush}[_key]()
