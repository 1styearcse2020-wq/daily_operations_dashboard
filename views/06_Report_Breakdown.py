"""Report Breakdown: one daily report at a time, as its one table (like the daily image).

Which reports are offered is set under screens.report_breakdown in
config/layout.yaml. Each part needs its own permission in config/roles.yaml.
"""
from __future__ import annotations

import streamlit as st

from src.dashboard_cache import get_layout, load_page_data
from src.report_panels import render_graphs, render_report_table
from src.ui_components import download_csv, empty_notice, page_header, refresh_pending_html
from src.auth.session import can_view, require_view  # noqa: E402

require_view("report_breakdown")  # server-side check: this role may open this screen

data = load_page_data()
page_header("Report Breakdown", data)

panels = get_layout().screen("report_breakdown").reports
if not panels:
    empty_notice("No reports are listed for this screen. Add them under "
                 "screens.report_breakdown in config/layout.yaml.")
    st.stop()

# ---- pick report
names = {}
for p in panels:
    res = data.query_results.get(p.report)
    names[res.display_name if res else p.report] = p
choice = st.selectbox("Report", list(names))
panel = names[choice]
summary = data.summaries.get(panel.report)
table = data.report_tables.get(panel.report)
_mark = refresh_pending_html(data.query_results.get(panel.report))
if _mark:
    st.markdown(_mark, unsafe_allow_html=True)


def _tab_summary():
    # ---- headline numbers (task performance reports only)
    if summary is None:
        return
    nodes = summary.nodes
    m = st.columns(4)
    total = nodes["total"].sum()
    m[0].metric("Total", f"{total:,.0f}")
    if "failed" in nodes.columns:
        failed = nodes["failed"].sum()
        m[1].metric("Successful", f"{total - failed:,.0f}")
        m[2].metric("Failed", f"{failed:,.0f}")
        m[3].metric("Failed %", f"{failed / total * 100:.2f}%" if total else "—")
    if table is not None:
        counts = table.tone_counts()
        st.caption(f"{counts['good']} green and {counts['warn']} orange cells. "
                   "Successful = Total − Failed.")


def _tab_table():
    # ---- the report table, then the data-quality notes and the download
    if not render_report_table(panel.report, data, show_pending=False):  # mark shown above
        return
    if panel.graphs:
        render_graphs(panel.report, panel.graphs, data, "breakdown")
    if summary is not None and summary.issues:
        with st.expander(f"Data-quality notes ({len(summary.issues)})"):
            for issue in summary.issues:
                st.write(f"- {issue}")
    download_csv(table.frame(), f"{panel.report}_{data.window.start_of_day:%Y%m%d}.csv",
                 label="Download this table as CSV", key="dl_breakdown",
                 perm=("report_breakdown", "nodes"))


_shown = False
for _key, _section in (("summary", _tab_summary), ("nodes", _tab_table)):
    if can_view("report_breakdown", _key):
        if _shown:
            st.write("")
        _section()
        _shown = True
if not _shown:
    st.info("Your role has no sub-tabs on this screen.")
