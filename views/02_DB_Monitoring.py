"""DB Monitoring: per-database status and per-query details."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.report_panels import render_report_panels
from src.dashboard_cache import get_layout, get_config, get_provider, load_page_data
from src.data_transformer import truncate
from src.models import RecordStatus
from src.ui_components import (download_csv, empty_notice, fmt_dt, for_display, page_header,
                               status_label)
from src.models import ConnectionStatus
from src.auth.session import require_view, subtabs  # noqa: E402

require_view("db_monitoring")  # server-side check: this role may open this screen

cfg = get_config()
data = load_page_data()
page_header("DB Monitoring", data)
st.caption("Status stays **Not Verified** until a real query succeeds against the database.")

std = data.standardized


def _records(display_name: str):
    """Records today for one report (sum of record_count), None if nothing loaded."""
    sub = std[std["source_name"] == display_name] if not std.empty else std
    return float(sub["record_count"].sum()) if not sub.empty else None


def _status_counts(display_name: str, query_id: str) -> dict:
    sub = std[std["source_name"] == display_name] if not std.empty else std
    if sub.empty or (sub["status"] == RecordStatus.UNKNOWN.value).all():
        return {"Successful Records": None, "Failed Records": None, "Pending Records": None}
    by = sub.groupby("status")["record_count"].sum()
    # A summary report has only Successful / Failed columns: Pending is not reported.
    summary = cfg.queries[query_id].report_shape == "summary" if query_id in cfg.queries else False
    return {"Successful Records": by.get("Successful", 0), "Failed Records": by.get("Failed", 0),
            "Pending Records": None if summary else by.get("Pending", 0)}


def _tab_sources():
    db_rows = []
    for h in data.database_health:
        results = [r for r in data.query_results.values() if r.source_name == h.source_name]
        succ = fail = pend = records = None
        for r in results:
            sc = _status_counts(r.display_name, r.query_id)
            if sc["Successful Records"] is not None:
                succ = (succ or 0) + sc["Successful Records"]
                fail = (fail or 0) + sc["Failed Records"]
                if sc["Pending Records"] is not None:
                    pend = (pend or 0) + sc["Pending Records"]
            rec = _records(r.display_name)
            if rec is not None:
                records = (records or 0) + rec
        db_rows.append({
            "Source Name": h.display_name, "Database Type": h.source_type,
            "Connection Status": status_label(h.status), "Records Today": records,
            "Successful Records": succ, "Failed Records": fail, "Pending Records": pend,
            "Last Successful Fetch": fmt_dt(h.last_successful_fetch),
            "Last Attempt": fmt_dt(h.last_attempt),
            "Query Execution Time (s)": h.execution_seconds,
            "Error Summary": h.error_summary or "",
        })
    if db_rows:
        st.dataframe(for_display(pd.DataFrame(db_rows)), hide_index=True, width="stretch")
    else:
        empty_notice("No database sources are configured.")


def _tab_queries():
    q_rows = []
    for qid, r in data.query_results.items():
        sc = _status_counts(r.display_name, qid)
        q_rows.append({
            "Report": r.display_name, "Query ID": r.query_id, "Database": r.source_name,
            "Connection Status": status_label(r.status), "Rows Fetched": r.row_count,
            "Records Today": _records(r.display_name),
            **sc,
            "Today Filter": "Applied" if r.date_filter_applied else "Not configured",
            "Truncated": "Yes" if r.truncated else "",
            "Last Successful Fetch": fmt_dt(r.succeeded_at), "Last Attempt": fmt_dt(r.attempted_at),
            "Query Execution Time (s)": r.execution_seconds,
            "Error Summary": r.error_summary or "; ".join(r.warnings),
        })
    st.dataframe(for_display(pd.DataFrame(q_rows)), hide_index=True, width="stretch")
    st.caption("Rows Fetched = rows the query or CSV returned. Records Today = the records those "
               "rows count (a summary report has one row per node holding many records).")


def _tab_details():
    # Reports that loaded come first, so the default choice has data to show.
    loaded = (ConnectionStatus.HEALTHY, ConnectionStatus.CSV_LOADED, ConnectionStatus.WARNING)
    ordered = sorted(data.query_results.items(), key=lambda kv: kv[1].status not in loaded)
    options = {r.display_name: qid for qid, r in ordered}
    choice = st.selectbox("Select a source", list(options), index=0 if options else None)
    if choice:
        qid = options[choice]
        r = data.query_results[qid]
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Status", status_label(r.status))
        c2.metric("Rows", f"{r.row_count:,}")
        c3.metric("Execution time", f"{r.execution_seconds:.2f}s" if r.execution_seconds else "—")
        c4.metric("Columns", len(r.data.columns))
        if r.error_summary:
            st.error(r.error_summary)
        for w in r.warnings:
            st.warning(w)
        detail = get_provider().source_detail(data, qid)
        if detail.empty:
            empty_notice()
        else:
            shown, cut = truncate(detail, cfg.settings.max_display_rows)
            if cut:
                st.warning(f"Showing the first {cfg.settings.max_display_rows:,} of {len(detail):,} rows.")
            st.dataframe(for_display(shown), width="stretch", hide_index=True)
            dl, dcut = truncate(detail, cfg.settings.max_download_rows)
            if dcut:
                st.warning(f"Download limited to {cfg.settings.max_download_rows:,} rows.")
            download_csv(dl, f"{qid}_{data.window.start_of_day:%Y%m%d}.csv", key=f"dl_{qid}", perm=("db_monitoring", "details"))


def _tab_reports():
    # ---- Report panels placed on this screen by config/layout.yaml
    render_report_panels("db_monitoring", data)


# ---- sub-tab bar: one tab per sub-tab this role may see (config/roles.yaml)
_sections = {"sources": _tab_sources, "queries": _tab_queries, "details": _tab_details, "reports": _tab_reports}
_only = ["sources", "queries", "details"]
if get_layout().screen("db_monitoring").reports:  # report panels from config/layout.yaml
    _only.append("reports")
for _key, _tab in subtabs("db_monitoring", only=_only).items():
    with _tab:
        _sections[_key]()
