"""Streamlit panels for the Nokia ticket reports (logic in src/ticket_reports.py).

Listed per screen under `ticket_reports:` in config/layout.yaml (shown below
the screen's report tables). The raw export is read again only when the newest
file in the folder changes (name, size or time).
"""
from __future__ import annotations

import html
from datetime import date

import streamlit as st

from src.daily_reports import render_html, report_date
from src.models import DashboardData
from src.ticket_reports import (AGEING_MINUTE, AGEING_RANGE, RESOLVER_CATEGORY, TicketData,
                                ageing_summary, ageing_table, category_matrix, category_table,
                                period_bounds, stored_dates, load_automation_days,
                                save_automation_day,
                                find_raw_file, load_ticket_config, load_tickets,
                                save_category_days, stored_days)
from src.ui_components import empty_notice

TITLES = {"ticket_ageing": "Nokia Ticket Ageing (Automation %)",
          "ticket_category": "Nokia Category Wise Tickets"}


@st.cache_data(show_spinner=False, max_entries=8)
def _load(stamp: str, wanted: date, run_date: date) -> tuple[TicketData, list[date]]:
    cfg = load_ticket_config()
    data = load_tickets(cfg, wanted)
    if data.available:
        save_automation_day(ageing_summary(data, cfg), cfg, run_date)
    return data, save_category_days(data, cfg, run_date)


def ticket_data(data: DashboardData) -> TicketData:
    from src.dashboard_cache import get_config
    cfg = load_ticket_config()
    run_date = data.window.start_of_day.date()
    path = find_raw_file(cfg)
    stamp = f"{path}|{path.stat().st_size}|{path.stat().st_mtime_ns}" if path else "none"
    tickets, _ = _load(stamp, report_date(get_config().settings, run_date), run_date)
    return tickets


def _source_caption(t: TicketData) -> None:
    if t.file is not None:
        st.caption(f"Source: {html.escape(t.file.name)} (raw ticket export)")
    for n in t.notes:
        st.caption(n)


def render_ticket_ageing(data: DashboardData) -> None:
    cfg = load_ticket_config()
    t = ticket_data(data)
    if not t.available:
        empty_notice(t.error)
        return
    s = ageing_summary(t, cfg)
    if s is None:
        empty_notice("The ticket export has no readable Opened dates.")
        return
    m = st.columns(3)
    m[0].metric("Automation %", f"{s.automation_pct:.2f}%" if s.automation_pct is not None else "—")
    m[1].metric(f"{cfg.automation_value} tickets", f"{s.automation:,}")
    m[2].metric("Total tickets", f"{s.total:,}")
    st.markdown(render_html(ageing_table(s, cfg)), unsafe_allow_html=True)
    _source_caption(t)
    render_automation_graph(cfg, s.day)
    with st.expander("Ticket rows with the three added columns"):
        rows = t.day_rows()
        show = [c for c in rows.columns if not str(c).startswith("_")]
        lead = [AGEING_MINUTE, AGEING_RANGE, RESOLVER_CATEGORY]
        st.dataframe(rows[lead + [c for c in show if c not in lead]], hide_index=True,
                     width="stretch")


def automation_figure(days, theme, title: str):
    """Daily Automation % as columns with the value on each, like the daily image."""
    import plotly.graph_objects as go
    fig = go.Figure(go.Bar(
        x=[d.strftime("%d %b") for d in days["day"]], y=days["pct"],
        text=[f"{v:.2f}%" for v in days["pct"]], textposition="outside",
        marker_color=theme.series[0], width=0.5 if len(days) < 6 else None,
        customdata=list(zip(days["automation"], days["total"])),
        hovertemplate="%{x}: %{y:.2f}%<br>%{customdata[0]} of %{customdata[1]} tickets<extra></extra>"))
    fig.update_layout(**theme.plotly_layout())
    fig.update_layout(title=title, height=320, margin=dict(l=10, r=10, t=56, b=10),
                      yaxis=dict(title="Automation %", range=[0, 110], ticksuffix="%"),
                      xaxis=dict(title=None, type="category"), showlegend=False)
    return fig


def render_automation_graph(cfg, day: date) -> None:
    """Automation % per day for the month of `day` (days are stored as they load)."""
    from src.ui_components import theme
    start, end, label = period_bounds("month", day)
    days = load_automation_days(cfg, start, end)
    if days.empty:
        return
    st.plotly_chart(automation_figure(days, theme(), f"Automation % by day · {label}"),
                    width="stretch", key=f"ticket-automation-{day.isoformat()}")


def render_ticket_category(data: DashboardData) -> None:
    """Category-wise tickets with a Week / Month / Year filter over the stored days."""
    cfg = load_ticket_config()
    t = ticket_data(data)
    latest = t.report_date or report_date(_settings(), data.window.start_of_day.date())
    days = stored_dates(cfg)
    if not days:
        empty_notice(t.error or "No daily ticket counts stored yet. They are saved each day "
                                "from the ticket export.")
        return
    c1, c2 = st.columns([2, 1])
    kind = c1.segmented_control("Show", ["Week", "Month", "Year"],
                                default=cfg.category_view.title(), key="ticket-cat-period")
    kind = (kind or cfg.category_view.title()).lower()
    first, last = days[0], max(days[-1], latest)
    anchor = c2.date_input("Period containing", value=min(latest, last), min_value=first,
                           max_value=last, format="DD/MM/YYYY", key="ticket-cat-anchor")
    start, end, label = period_bounds(kind, anchor)
    by = "month" if kind == "year" else "day"
    m = category_matrix(stored_days(cfg, start, end), cfg, by)
    if m.empty:
        empty_notice(f"No ticket counts stored for {label}. Stored days: "
                     f"{first:%d %b %Y} to {days[-1]:%d %b %Y}.")
        return
    st.markdown(render_html(category_table(m, cfg, label, by)), unsafe_allow_html=True)
    st.caption(f"Each day's counts are saved in '{cfg.history_folder}/' when that day's export "
               f"is loaded and kept for good. Stored: {len(days)} day(s), "
               f"{first:%d %b %Y} to {days[-1]:%d %b %Y}.")


def _settings():
    from src.dashboard_cache import get_config
    return get_config().settings


RENDERERS = {"ticket_ageing": render_ticket_ageing, "ticket_category": render_ticket_category}


def render_ticket_reports(report_ids, data: DashboardData) -> None:
    for rid in report_ids:
        st.write("")
        RENDERERS[rid](data)
