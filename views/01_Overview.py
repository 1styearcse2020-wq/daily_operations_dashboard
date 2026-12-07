"""Overview: a summary card per program (Nokia OSS: reports, tasks, jobs), report
fetch status and key figures."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.dashboard_cache import get_layout, get_config, load_page_data
from src.data_transformer import compute_kpis
from src.models import ConnectionStatus
from src.report_panels import render_panel
from src.ui_components import (attention_strip, empty_notice, fmt_dt, fmt_num, kpi_card, page_header,
                               pill, show_config_warnings)
from src.auth.session import can_view, require_view  # noqa: E402

require_view("overview")  # server-side check: this role may open this screen

cfg = get_config()
data = load_page_data()
page_header(cfg.settings.title, data)
attention_strip(data)
show_config_warnings(data)

std = data.standardized
# Totals come from the reports counted in totals (the Overall report; Day and Night
# are parts of it, see in_totals in config/queries.yaml).
loaded = [qid for qid, r in data.query_results.items()
          if not r.data.empty and cfg.queries[qid].in_totals]
# Pending is only meaningful when a row-level source maps a status column.
pending_supported = any(cfg.queries[q].report_shape == "rows" and cfg.queries[q].status_column
                        for q in loaded)
only_summaries = bool(loaded) and all(q in data.summaries for q in loaded)
k = compute_kpis(std, pending_supported=pending_supported)
db_health = data.database_health
db_total = len(db_health)
db_ok = sum(1 for h in db_health if h.status == ConnectionStatus.HEALTHY)
db_failed = sum(1 for h in db_health if h.status == ConnectionStatus.FAILED)
cached = [r for r in data.query_results.values() if r.saved_copy_at is not None and not r.stale]
next_refresh = min((r.next_refresh_at for r in data.query_results.values() if r.next_refresh_at),
                   default=None)
status_note = "" if k.status_configured else "status column not configured"


def report_fetch_counts(data) -> dict[str, int]:
    """Reports by fetch state: fetched, failed (same as System Highlights), pending
    (enabled but not fetched yet, e.g. its CSV file has not arrived)."""
    enabled = [r for r in data.query_results.values()
               if not (r.status == ConnectionStatus.DISABLED and r.error_summary == "Query disabled")]
    failed_ids = {r.query_id for r in data.fetch_failed()}
    fetched = [r for r in enabled if r.succeeded_at is not None and r.query_id not in failed_ids]
    failed = [r for r in enabled if r.query_id in failed_ids]
    return {"total": len(enabled), "fetched": len(fetched), "failed": len(failed),
            "pending": len(enabled) - len(fetched) - len(failed)}


def _report_status():
    # ---- how many reports were fetched, are pending or failed
    st.subheader("Report fetch status")
    n = report_fetch_counts(data)
    r = st.columns(4)
    kpi_card(r[0], "Reports", str(n["total"]), "info", "enabled in config/queries.yaml")
    kpi_card(r[1], "Fetched successfully", str(n["fetched"]), "healthy",
             "loaded from CSV files" if data.data_source_mode == "csv" else "fetched from the DB")
    kpi_card(r[2], "Pending", str(n["pending"]), "warning", "not fetched yet (e.g. file not arrived)")
    kpi_card(r[3], "Failed", str(n["failed"]), "failed", "see System Highlights" if n["failed"] else "")
    rows = []
    failed_ids = {r.query_id for r in data.fetch_failed()}
    for res in data.query_results.values():
        state = ("Refresh pending" if res.refresh_pending and res.succeeded_at is not None else
                 "Failed" if res.query_id in failed_ids else
                 "Fetched" if res.succeeded_at is not None else "Pending")
        rows.append({"Report": res.display_name, "Status": state,
                     "Rows": res.row_count if res.succeeded_at else None,
                     "Last attempt": fmt_dt(res.attempted_at) if res.attempted_at else "—",
                     "Note": res.error_summary or (
                         f"From the CSV fetched {fmt_dt(res.saved_copy_at)}; next DB refresh "
                         + (fmt_dt(res.next_refresh_at) if res.next_refresh_at else "on next load")
                         if res.saved_copy_at else "")})
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def _tab_kpis():
    st.subheader("Tasks today")
    r1 = st.columns(4)
    any_fetched = any(r.succeeded_at for r in data.query_results.values())
    kpi_card(r1[0], "Total tasks", fmt_num(k.total_records) if any_fetched else "—", "info",
             "no source fetched yet" if not any_fetched else
             ("" if any(r.date_filter_applied for r in data.query_results.values())
              else "sum of TOTAL in the Overall report" if only_summaries
              else "no today-filter configured: all rows"))
    kpi_card(r1[1], "Successful tasks", fmt_num(k.successful), "healthy", status_note)
    kpi_card(r1[2], "Failed tasks", fmt_num(k.failed), "failed", status_note)
    pct = (f"{k.failed / k.total_records * 100:.2f}%"
           if k.failed is not None and k.total_records else "—")
    kpi_card(r1[3], "Failed %", pct, "warning", "Failed ÷ Total, Overall report")
    st.write("")
    r2 = st.columns(4)
    kpi_card(r2[0], "Total DB Sources", str(db_total), "info")
    csv_mode = data.data_source_mode == "csv"
    kpi_card(r2[1], "Healthy DB Sources", str(db_ok), "healthy",
             "CSV test mode: DB not contacted" if csv_mode
             else "Not Verified until a real query succeeds")
    kpi_card(r2[2], "Failed DB Sources", str(db_failed), "failed")
    if csv_mode:
        kpi_card(r2[3], "Next DB refresh", "—", "disabled", "CSV mode: the DB is never queried")
    else:
        kpi_card(r2[3], "Next DB refresh", fmt_dt(next_refresh) if next_refresh else "Next load",
                 "info", f"{len(cached)} report(s) served from CSV, every "
                         f"{cfg.settings.refresh_frequency}")


def _tab_reports():
    # ---- the daily report tables placed on this screen by config/layout.yaml,
    # one tab per report (same order as the daily share)
    panels = get_layout().screen("overview").reports
    if not panels:
        empty_notice("No reports are listed for the Overview in config/layout.yaml.")
        return
    names = []
    for p in panels:
        res = data.query_results.get(p.report)
        names.append(res.display_name if res else p.report)
    for panel, tab in zip(panels, st.tabs(names)):
        with tab:
            render_panel(panel, data, "overview")


def _open_link(key: str) -> None:
    page = st.session_state.get("_nav_pages", {}).get(key)
    if page is not None:
        st.page_link(page, label="Open")


def _programs():
    # ---- one card per program: Nokia OSS (reports, tasks, jobs). More programs add cards here.
    st.subheader("Programs")
    shown = st.session_state.get("_nav_pages", {})
    jobs = None
    if "nokia_jobs" in shown and can_view("nokia_jobs", "jobs"):
        from src.config import ConfigError
        from src.jobs import load_jobs_config, load_summary
        try:
            jobs_cfg = load_jobs_config()
            if jobs_cfg.for_program("Nokia OSS"):
                jobs = load_summary(cfg, "Nokia OSS", jobs_cfg)[0]
        except ConfigError as exc:
            st.warning(f"Nokia Jobs: configuration error: {exc}")
    with st.container(border=True, key="program-nokia"):
        head, badge = st.columns([1, 2], vertical_alignment="center")
        head.markdown("#### Nokia OSS")
        if jobs is not None and not jobs.error:
            from src.jobs import FAILED, MISSED
            bad, missed = jobs.count(FAILED), jobs.count(MISSED)
            badge.markdown(
                "<div style='text-align:right'>" +
                (pill(f"Needs a look: {bad} job{'s' if bad != 1 else ''} failed, {missed} missed", "failed")
                 if bad or missed else pill("All jobs on track", "healthy")) + "</div>",
                unsafe_allow_html=True)
        n = report_fetch_counts(data)
        t, lk = st.columns([4, 1], vertical_alignment="center")
        t.markdown("**Nokia Dashboards**")
        with lk:
            _open_link("nokia_dashboards")
        c = st.columns(3)
        kpi_card(c[0], "Reports fetched", f"{n['fetched']} of {n['total']}", "healthy",
                 f"{n['pending']} pending · {n['failed']} failed")
        any_fetched = any(r.succeeded_at for r in data.query_results.values())
        kpi_card(c[1], "Tasks today", fmt_num(k.total_records) if any_fetched else "—", "info")
        pct = (f"{k.failed / k.total_records * 100:.2f}%"
               if k.failed is not None and k.total_records else "—")
        kpi_card(c[2], "Failed %", pct, "failed", "Failed ÷ Total, Overall report")
        if jobs is not None:
            from src.jobs import FAILED, MISSED, SUCCEEDED
            st.write("")
            t, lk = st.columns([4, 1], vertical_alignment="center")
            t.markdown("**Nokia Jobs (today)**")
            with lk:
                _open_link("nokia_jobs")
            if jobs.error:
                st.warning(f"Job results could not be read: {jobs.error}")
            c = st.columns(4)
            kpi_card(c[0], "Scheduled", str(jobs.scheduled), "info", "cron and automated jobs")
            kpi_card(c[1], "Succeeded", str(jobs.count(SUCCEEDED)), "healthy",
                     f"{jobs.runs_ok_today:,} runs ok today")
            kpi_card(c[2], "Failed", str(jobs.count(FAILED)), "failed",
                     f"{jobs.runs_failed_today:,} failed runs today")
            kpi_card(c[3], "Missed", str(jobs.count(MISSED)), "warning", "expected run not recorded")
        if "nokia_live" in shown:
            st.write("")
            t, lk = st.columns([4, 1], vertical_alignment="center")
            t.markdown("**Nokia Live** · being set up (SQL and design to follow)")
            with lk:
                _open_link("nokia_live")


if can_view("overview", "programs"):
    _programs()
    st.write("")
if can_view("overview", "kpis"):
    _report_status()
    st.write("")
    _tab_kpis()
if can_view("overview", "reports") and get_layout().screen("overview").reports:
    st.write("")
    st.subheader("Daily reports")
    _tab_reports()
if not any(can_view("overview", t) for t in ("programs", "kpis", "reports")):
    st.info("Your role has no sub-tabs on this screen.")
