"""Report panels: render the reports config/layout.yaml puts on a screen.

Each report is ONE table, laid out like the daily report image (src/daily_reports.py).
Graphs are no longer shown by default; a panel only draws graphs when they are
listed for it in config/layout.yaml.
"""
from __future__ import annotations

import html

import streamlit as st

from src.dashboard_cache import get_layout
from src.layout import ReportPanel, Screen
from src.daily_reports import render_html
from src.models import DashboardData
from src.report_graphs import GRAPHS, build_report_graph
from src.ui_components import empty_notice, page_header, refresh_pending_html, theme


def legend_html(table) -> str:
    """Colour key and the D-1 status under a report table."""
    counts = table.tone_counts()
    parts = []
    if counts["good"] or counts["warn"]:
        parts.append("<span><span class='sw good'></span>Green: on track</span>")
        parts.append("<span><span class='sw warn'></span>Orange: needs a look</span>")
    if counts["month"]:
        parts.append("<span><span class='sw month'></span>Yellow: month highlight</span>")
    if table.tones and any(t in ("good", "warn") for row in table.tones for t in row):
        cls = "rpt-d1" if table.previous.available else "rpt-d1 missing"
        parts.append(f"<span class='{cls}'>{html.escape(table.previous.note)}</span>")
    return f"<div class='rpt-legend'>{''.join(parts)}</div>" if parts else ""


def render_report_table(report_id: str, data: DashboardData, show_pending: bool = True) -> bool:
    """The report's one table, its colour key and notes. False when not available."""
    res = data.query_results.get(report_id)
    if res is None:
        empty_notice("This report is disabled or was skipped (no CSV file).")
        return False
    if res.succeeded_at is None:
        st.error(f"{res.display_name} did not load: {res.error_summary or res.status.value}. "
                 "Use System Highlights to refetch it.")
        return False
    table = data.report_tables.get(report_id)
    if table is None:
        empty_notice(f"{res.display_name}: no rows today." if res.data.empty else
                     f"{res.display_name}: no table layout under 'table:' in config/queries.yaml.")
        return False
    mark = refresh_pending_html(res) if show_pending else ""
    if mark:
        st.markdown(mark, unsafe_allow_html=True)
    st.markdown(render_html(table), unsafe_allow_html=True)
    st.markdown(legend_html(table), unsafe_allow_html=True)
    for note in table.notes:
        st.caption(note)
    return True


def render_panel(panel: ReportPanel, data: DashboardData, key_prefix: str) -> None:
    """One report: its table (like the daily image), then any graphs listed for it."""
    if render_report_table(panel.report, data) and panel.graphs:
        render_graphs(panel.report, panel.graphs, data, key_prefix)


def render_graphs(report_id: str, graph_ids, data: DashboardData, key_prefix: str) -> None:
    """Graphs of one report, two per row, in the listed order."""
    t = theme()
    graph_ids = list(graph_ids)
    for start in range(0, len(graph_ids), 2):
        pair = graph_ids[start:start + 2]
        cols = st.columns(2) if len(pair) == 2 else [st.container()]
        for col, gid in zip(cols, pair):
            with col:
                fig = build_report_graph(gid, report_id, data, t)
                if fig is None:
                    st.markdown(f"**{GRAPHS[gid].title}**")
                    empty_notice(GRAPHS[gid].missing_note)
                else:
                    st.plotly_chart(fig, width="stretch", key=f"{key_prefix}-{report_id}-{gid}")


def render_report_panels(screen_key: str, data: DashboardData) -> None:
    """Add the report panels that config/layout.yaml lists for this screen."""
    panels = get_layout().screen(screen_key).reports
    for i, panel in enumerate(panels):
        if i:
            st.write("")
        render_panel(panel, data, screen_key)


def render_custom_screen(screen: Screen, data: DashboardData) -> None:
    """A screen defined only in config/layout.yaml (e.g. Nokia Graphs, Nokia Dashboards).

    view: tabs     one tab per report, one table at a time (as shared each day)
    view: stacked  every report table on one page
    """
    from src.auth.session import can_view
    page_header(screen.title, data)
    if not screen.reports and not screen.ticket_reports:
        empty_notice(f"No reports are listed for '{screen.key}' in config/layout.yaml.")
        return
    if not can_view(screen.key, "reports"):
        st.info("Your role has no sub-tabs on this screen.")
        return
    window = data.window.start_of_day.date()
    source_note(data, [p.report for p in screen.reports])
    st.caption(f"Data for {report_date_label(data)} (D-1 of {window:%d %b %Y}).")
    if screen.view == "tabs":
        from src.ticket_panels import RENDERERS, TITLES
        names = []
        for p in screen.reports:
            res = data.query_results.get(p.report)
            names.append(res.display_name if res else p.report)
        tabs = st.tabs(names + [TITLES[t] for t in screen.ticket_reports])
        for panel, tab in zip(screen.reports, tabs):
            with tab:
                render_panel(panel, data, screen.key)
        for rid, tab in zip(screen.ticket_reports, tabs[len(screen.reports):]):
            with tab:
                RENDERERS[rid](data)
        return
    for i, panel in enumerate(screen.reports):
        if i:
            st.write("")
        render_panel(panel, data, screen.key)
    if screen.ticket_reports:
        from src.ticket_panels import render_ticket_reports
        render_ticket_reports(screen.ticket_reports, data)


def source_note(data: DashboardData, report_ids) -> None:
    """Say where the tables come from, and how to fix it when none loaded."""
    from src.dashboard_cache import get_config
    s = get_config().settings
    loaded = [r for r in report_ids if r in data.report_tables]
    if data.data_source_mode == "csv":
        st.caption(f"Source: CSV files in '{s.csv_folder}' · previous day from "
                   f"'{s.previous_day_folder}'.")
        if not loaded:
            st.warning(f"No report CSV was found in '{s.csv_folder}'. Put task_performance.csv, "
                       "task_day.csv, task_night.csv and nonfield_order.csv there, or set "
                       "CSV_DATA_FOLDER in .env.")
    else:
        saved = [data.query_results[r].saved_copy_at for r in report_ids
                 if r in data.query_results and data.query_results[r].saved_copy_at]
        if saved:
            st.caption(f"Source: CSV files in '{s.csv_folder}', fetched from the database every "
                       f"{s.refresh_frequency} (latest fetch {max(saved):%d %b %Y %H:%M}).")
        else:
            st.caption(f"Source: Oracle database (data source mode 'db', from {s.data_source_origin}).")
        if not loaded:
            st.warning(f"No report loaded from the database. The app is in DB mode because of "
                       f"{s.data_source_origin}. To use the CSV files in data/ instead, set "
                       "DATA_SOURCE_MODE=csv there (or remove it) and reload the page.")


def report_date_label(data: DashboardData) -> str:
    from src.dashboard_cache import get_config
    from src.daily_reports import report_date
    return f"{report_date(get_config().settings, data.window.start_of_day.date()):%d %b %Y}"
