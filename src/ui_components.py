"""Reusable Streamlit / Plotly UI pieces. No database access here."""
from __future__ import annotations

import html
from dataclasses import asdict
from datetime import datetime

import pandas as pd
import plotly.express as px
import streamlit as st

from src.dashboard_cache import get_active_theme
from src.models import ConnectionStatus, DashboardData, SourceHealth
from src.theme import Theme

HIGHLIGHTS_PAGE = "views/07_System_Highlights.py"

NO_DATA_MESSAGE = "No data is available for today."

STATUS_ICON = {
    "Healthy": "●", "Successful": "●", "Processed": "●", "Correct": "●",
    "Failed": "✖", "Warning": "▲", "Pending": "◐", "Not correct": "✖",
    "Disabled": "○", "Not Verified": "◌", "No Attachment": "–", "Other": "·", "Unknown": "?",
    "CSV Loaded": "▤",
}

# status label -> pill class in themes/base.css
PILL_CLASS = {
    "Healthy": "healthy", "Successful": "healthy", "Processed": "healthy", "Correct": "healthy",
    "Published": "healthy",
    "Failed": "failed", "Not correct": "failed", "Check error": "warning",
    "Warning": "warning", "Pending": "warning",
    "CSV Loaded": "info", "Other": "info",
    # user management
    "Active": "healthy", "Locked": "failed", "Must set password": "warning", "Disabled": "disabled",
}


def theme() -> Theme:
    return get_active_theme()


def colors(_unused: dict | None = None) -> dict:
    """Chart colours from the active theme (kept as a dict for page code)."""
    t = theme()
    ch = t.charts
    return {"healthy": ch.get("healthy"), "failed": ch.get("failed"),
            "warning": ch.get("warning"), "info": t.series[0],
            "disabled": ch.get("neutral"), "series": t.series}


def status_color_map(_c: dict | None = None) -> dict[str, str]:
    return theme().status_color_map()


def pill(label: str, cls: str | None = None) -> str:
    cls = cls or PILL_CLASS.get(label, "disabled")
    return f"<span class='pill {cls}'>{html.escape(label)}</span>"


def fmt_dt(value: datetime | None) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    try:
        return value.strftime("%d %b %Y %H:%M:%S")
    except Exception:
        return str(value)


def fmt_num(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.0f}"


def status_label(status) -> str:
    s = status.value if isinstance(status, ConnectionStatus) else str(status)
    return f"{STATUS_ICON.get(s, '')} {s}".strip()


def for_display(df: pd.DataFrame, numeric_format: str = "{:,.0f}") -> pd.DataFrame:
    """Copy of df for st.dataframe with empty values shown as "—" instead of "None".

    Whole-number columns that contain gaps are formatted as text ("1,234" / "—");
    other columns only have their gaps replaced.
    """
    out = df.copy()
    for col in out.columns:
        s = out[col]
        if not s.isna().any() and not pd.api.types.is_float_dtype(s):
            continue
        if pd.api.types.is_numeric_dtype(s) or s.dropna().map(
                lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)).all():
            nums = pd.to_numeric(s, errors="coerce")
            whole = (nums.dropna() % 1 == 0).all()
            fmt = numeric_format if whole else "{:,.2f}"
            out[col] = [("—" if pd.isna(v) else fmt.format(v)) for v in nums]
        else:
            out[col] = s.astype(object).where(s.notna(), "—")
    return out


def inject_theme_css() -> None:
    """Load the active theme's stylesheet (tokens + base.css + theme.css)."""
    st.markdown(f"<style>{theme().stylesheet()}</style>", unsafe_allow_html=True)


def kpi_card(col, label: str, value: str, accent: str = "info", note: str = "") -> None:
    """KPI tile. accent: info | healthy | failed | warning | disabled (see base.css)."""
    col.markdown(
        f"<div class='kpi-card accent-{accent}'>"
        f"<div class='kpi-label'>{html.escape(label)}</div>"
        f"<div class='kpi-value'>{html.escape(value)}</div>"
        f"<div class='kpi-note'>{html.escape(note)}</div></div>", unsafe_allow_html=True)


def render_app_header(data: DashboardData | None, on_highlights_page: bool = False,
                      user=None, role=None) -> None:
    """Brand header band: title, data time, System Highlights button, user and Logout."""
    t = theme()
    count = data.highlight_count() if data is not None else 0
    show_hl = role is None or role.can_view("system_highlights")
    if role is not None:
        from src.auth.session import pages
        show_hl = role.can_view_any("system_highlights", pages())
    from src.app_settings import page_shown
    show_hl = show_hl and page_shown("system_highlights")   # an admin may hide it on Settings
    with st.container(key="app-header"):
        cols = st.columns([2.7, 1.9, 2.6, 2.3, 1.3] if user else [5, 3, 2],
                          vertical_alignment="center")
        cols[0].markdown(f"<div class='app-header-title'>{html.escape(t.product_name)}</div>",
                         unsafe_allow_html=True)
        if data is not None:
            cols[1].markdown(f"<div class='app-header-meta'>As of {data.window.date_label} · "
                             f"{data.refreshed_at:%H:%M}</div>", unsafe_allow_html=True)
        if show_hl:
            with cols[2].container(key="hl-link-active" if on_highlights_page else "hl-link"):
                st.page_link(HIGHLIGHTS_PAGE, label=f"System Highlights  {count}",
                             icon=":material/warning:",
                             help=f"{count} report(s) failed to fetch or are not correct")
        if user is not None:
            cols[3].markdown(
                f"<div class='user-chip'><span class='user-avatar'>{html.escape(user.initials)}</span>"
                f"<span class='user-meta'><span class='user-name'>{html.escape(user.full_name)}</span>"
                f"<span class='user-role'>{html.escape(role.name if role else user.role)}</span></span></div>",
                unsafe_allow_html=True)
            with cols[4].container(key="logout-btn"):
                if st.button("Logout", icon=":material/logout:", key="header-logout"):
                    from src.auth.session import logout
                    logout()
                    st.rerun()


def render_footer() -> None:
    b = theme().brand
    st.markdown(f"<div class='app-footer'><span>{html.escape(b.get('footer_left', ''))}</span>"
                f"<span>{html.escape(b.get('footer_right', ''))}</span></div>",
                unsafe_allow_html=True)


def attention_strip(data: DashboardData) -> None:
    """Overview banner linking to System Highlights when something needs attention."""
    failed, wrong = len(data.fetch_failed()), len(data.not_correct())
    if failed + wrong == 0:
        return
    from src.app_settings import page_shown
    from src.auth.session import current_role, pages
    role = current_role()
    linkable = page_shown("system_highlights") and (
        role is None or role.can_view_any("system_highlights", pages()))
    with st.container(key="attention-strip"):
        a, b = st.columns([5, 1.4], vertical_alignment="center")
        a.markdown(f"<span class='attention-title'>▲ {failed + wrong} report(s) need attention</span>"
                   f" &nbsp; <span class='attention-text'>{failed} failed to fetch · "
                   f"{wrong} marked not correct</span>", unsafe_allow_html=True)
        if linkable:
            with b:
                st.page_link(HIGHLIGHTS_PAGE, label="View System Highlights")


def data_as_of(res) -> str:
    """'fetched 01 Dec 2026 09:00, data for 30 Nov 2026' for a report shown from a CSV."""
    parts = []
    if res.saved_copy_at:
        parts.append(f"fetched {res.saved_copy_at:%d %b %Y %H:%M}")
    if res.data_day:
        parts.append(f"data for {res.data_day:%d %b %Y}")
    return ", ".join(parts) or "time unknown"


def refresh_pending_html(res) -> str:
    """The orange mark shown above a report whose latest refresh is pending ('' if none)."""
    if res is None or not getattr(res, "refresh_pending", None):
        return ""
    return (f"<div class='rpt-pending' data-report='{html.escape(res.query_id)}'>"
            f"<span class='rpt-pending-tag'>⏳ Latest data refresh pending</span> "
            f"Showing older data ({html.escape(data_as_of(res))}): "
            f"{html.escape(res.refresh_pending)}.</div>")


def pending_reports(data: DashboardData) -> list:
    return [r for r in data.query_results.values() if getattr(r, "refresh_pending", None)]


def page_header(title: str, data: DashboardData) -> None:
    st.title(title)
    st.caption(f"Today: **{data.window.date_label}** ({data.window.timezone}) · "
               f"Last refreshed: **{fmt_dt(data.refreshed_at)}**")
    pending = pending_reports(data)
    if pending:
        names = ", ".join(f"{r.display_name} ({data_as_of(r)})" for r in pending)
        st.warning(f"**Latest data refresh pending** for {len(pending)} report(s). Showing older "
                   f"data: {names}. The new data shows automatically on a later load.", icon="⏳")
    if data.data_source_mode == "csv":
        st.info("**CSV test mode.** Data comes from CSV files, not the database. "
                "Database status stays *Not Verified*. Set `DATA_SOURCE_MODE=db` in `.env` "
                "to query Oracle.", icon="📄")


def show_config_warnings(data: DashboardData) -> None:
    if data.config_warnings:
        with st.expander(f"Configuration notes ({len(data.config_warnings)})", expanded=False):
            for w in data.config_warnings:
                st.write(f"- {w}")


def health_frame(items: list[SourceHealth]) -> pd.DataFrame:
    rows = []
    for h in items:
        d = asdict(h)
        rows.append({
            "Source Name": h.display_name,
            "Source Key": h.source_name,
            "Source Type": h.source_type,
            "Enabled": "Enabled" if h.enabled else "Disabled",
            "Connection Status": status_label(h.status),
            "Last Successful Fetch": fmt_dt(h.last_successful_fetch),
            "Last Attempt": fmt_dt(h.last_attempt),
            "Records Received": d["records_received"],
            "Execution Time (s)": h.execution_seconds,
            "Error Summary": h.error_summary or "",
        })
    return pd.DataFrame(rows)


def style_plot(fig, height: int = 340):
    fig.update_layout(**theme().plotly_layout())
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=80, b=10),
                      title=dict(y=0.97, yanchor="top"),
                      legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0, title_text=""),
                      bargap=0.25, hoverlabel=dict(namelength=-1))
    return fig


def series_map(names: list[str], _c: dict | None = None) -> dict[str, str]:
    """Fixed categorical order from the theme; never cycles (extra series are neutral)."""
    t = theme()
    palette = t.series
    neutral = t.charts.get("neutral", "#B8BCC6")
    return {n: (palette[i] if i < len(palette) else neutral) for i, n in enumerate(names)}


def bar_chart(df: pd.DataFrame, x: str, y: str, color: str | None, title: str,
              color_map: dict | None = None, **kw):
    fig = px.bar(df, x=x, y=y, color=color, title=title,
                 color_discrete_map=color_map or {}, **kw)
    # Value on every bar, so a small bar (e.g. Failed 2,880 next to 1M Successful) stays readable.
    fig.update_traces(marker_line_width=0, texttemplate="%{value:,.0f}", textposition="auto",
                      cliponaxis=False)
    if color is not None and color in (x, y):
        fig.update_layout(showlegend=False)  # the axis already names each bar
    return style_plot(fig)


def empty_notice(message: str = NO_DATA_MESSAGE) -> None:
    st.info(message)


def download_csv(df: pd.DataFrame, file_name: str, label: str = "Download displayed data as CSV",
                 key: str | None = None, perm: tuple[str, str] | None = None) -> None:
    """CSV download. Shown only when the role has View & edit on perm = (page, sub-tab)."""
    from src.auth.session import can_edit
    if perm is None or not can_edit(*perm):
        return
    st.download_button(label, df.to_csv(index=False).encode("utf-8"), file_name=file_name,
                       mime="text/csv", key=key, disabled=df.empty)
