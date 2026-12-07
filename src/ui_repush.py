"""Order repush on the page: the From / To pickers and the script's CSVs of a run.
Used by Nokia Jobs > Order Repush and by Nokia Jobs (Backup)."""
from __future__ import annotations

from datetime import datetime, time as dtime, timedelta

import pandas as pd
import streamlit as st

from src.repush_job import RESULT_FILES, result_path, to_oracle_time, validate_range
from src.ui_components import download_csv, kpi_card


def range_inputs(now: datetime, prefix: str) -> dict | None:
    """Start (From) and End (To) date and time for the script. None until valid."""
    default_to = now.replace(minute=0, second=0, microsecond=0)
    c = st.columns(4)
    fd = c[0].date_input("From date", value=(default_to - timedelta(hours=1)).date(), key=f"{prefix}-from-d",
                         format="DD-MM-YYYY")
    ft = c[1].time_input("From time", value=(default_to - timedelta(hours=1)).time(), key=f"{prefix}-from-t",
                         step=timedelta(minutes=1))
    td = c[2].date_input("To date", value=default_to.date(), key=f"{prefix}-to-d", format="DD-MM-YYYY")
    tt = c[3].time_input("To time", value=default_to.time(), key=f"{prefix}-to-t", step=timedelta(minutes=1))
    if not all((fd, ft, td, tt)):
        st.error("Enter From and To.")
        return None
    start = datetime.combine(fd, ft if isinstance(ft, dtime) else dtime())
    end = datetime.combine(td, tt if isinstance(tt, dtime) else dtime())
    errors = validate_range(start, end)
    for e in errors:
        st.error(e)
    if errors:
        return None
    st.caption(f"The script runs for **{to_oracle_time(start)}** to **{to_oracle_time(end)}**.")
    return {"from": to_oracle_time(start), "to": to_oracle_time(end)}


def render_results(summary: dict, key_prefix: str, perm: tuple[str, str]) -> None:
    """Counts and the four CSVs the script wrote for one run (reports/repush/)."""
    if not summary:
        st.info("No summary was saved for this run.")
        return
    st.caption(f"**{summary.get('mode', '')}** · Range {summary.get('from')} to {summary.get('to')}")
    if not summary.get("files"):
        st.info(summary.get("note") or "The script wrote no CSV for this run.")
        return
    k = st.columns(4)
    kpi_card(k[0], "Atom orders", f"{summary.get('total_atom', 0):,}", "info", "Nokia-bound, in the range")
    kpi_card(k[1], "Found in Nokia", f"{summary.get('found_in_nokia', 0):,}", "healthy")
    kpi_card(k[2], "Missing in Nokia", f"{summary.get('missing', 0):,}", "warning")
    kpi_card(k[3], "Repushed", f"{summary.get('repushed', 0):,}", "healthy",
             ", ".join(f"{s} {n}" for s, n in (summary.get("breakdown") or {}).items()))
    files = [(key, result_path(summary["files"][key]), title) for key, (_, title) in RESULT_FILES.items()
             if key in summary["files"]]
    for (key, path, title), tab in zip(files, st.tabs([t for _, _, t in files])):
        with tab:
            if not path.is_file():
                st.warning(f"{path.name} is no longer in reports/repush/.")
                continue
            try:
                df = pd.read_csv(path, dtype=str, keep_default_na=False)
            except pd.errors.EmptyDataError:
                df = pd.DataFrame()
            if df.empty:
                st.info(f"{title}: no rows.")
            else:
                st.dataframe(df, hide_index=True, width="stretch",
                             column_config={"PAYLOAD": st.column_config.TextColumn(width="medium"),
                                            "API_MESSAGE": st.column_config.TextColumn(width="medium")})
                st.caption(f"{len(df):,} rows · {path.name}")
            download_csv(df, path.name, label=f"Download {title} CSV", key=f"{key_prefix}-{key}", perm=perm)
