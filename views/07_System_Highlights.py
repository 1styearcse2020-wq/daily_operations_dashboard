"""System Highlights: only the reports that need action.

Shows reports that failed to fetch (with refetch) and reports marked not
correct by the conditions in src/report_rules.py. Reports that are correct or
have no conditions yet are counted but not listed.
"""
from __future__ import annotations

import html

import streamlit as st

from src.dashboard_cache import (db_report_ids, get_config, get_layout, load_page_data,
                                 refetch_db_reports, refetch_failed, refetch_one)
from src.models import CheckStatus, ConditionResult
from src.report_graphs import build_report_graph
from src.ui_components import fmt_dt, kpi_card, page_header, pill, theme
from src.app_settings import page_shown
from src.auth.session import (audit_action, can_edit, current_role, pages, require_edit,  # noqa: E402
                              require_view, subtabs)


def can_view_any_page(key: str) -> bool:
    role = current_role()
    return bool(role and role.can_view_any(key, pages()))


require_view("system_highlights")  # server-side check: this role may open this screen

t = theme()
cfg = get_config()
data = load_page_data()
page_header("System Highlights", data)
st.caption("Reports that failed to load or are marked not correct. "
           "Conditions per report are defined in src/report_rules.py.")

failed = data.fetch_failed()
published = data.published()
wrong = data.not_correct()
enabled = [r for r in data.query_results.values() if r.status.value != "Disabled"]
graph_total = sum(len(c.graphs) for c in data.report_checks.values())
wrong_graphs = sum(len(c.failing_graphs) for c in wrong)

# ---- fetch summary + refetch ------------------------------------------------------
top = st.columns([1, 1, 1, 1, 1.3], vertical_alignment="center")
kpi_card(top[0], "Reports", str(len(enabled)), "info", f"{graph_total} graphs defined")
kpi_card(top[1], "Published", str(len(published)),
         "healthy", "loaded from CSV files" if data.data_source_mode == "csv" else "fetched from the DB")
kpi_card(top[2], "Failed to fetch", str(len(failed)), "failed", "not published")
kpi_card(top[3], "Not correct", str(len(wrong)), "warning",
         f"{len(wrong)} report(s), {wrong_graphs} graph(s)")
may_refetch = can_edit("system_highlights", "failed")  # View & edit on "Failed to fetch"
with top[4]:
    if may_refetch and st.button(f"Refetch failed reports ({len(failed)})" if failed else "No failed reports",
                 type="primary", disabled=not failed, width="stretch", key="refetch-all"):
        require_edit("system_highlights", "failed")
        refetch_failed()
        st.session_state["hl_refetched"] = True
        st.rerun()
    st.caption("Queries only the failed reports again." if may_refetch
               else "Your role can see failures but not refetch them.")

# ---- reports: queried on the refresh schedule, then served from the CSV files ---------
daily = [data.query_results[q] for q in db_report_ids() if q in data.query_results]
if daily:
    saved = [r for r in daily if r.saved_copy_at is not None and not r.stale]
    when = max((r.saved_copy_at for r in saved), default=None)
    nxt = min((r.next_refresh_at for r in daily if r.next_refresh_at), default=None)
    note = (f"Reports are queried from the database every {cfg.settings.refresh_frequency} and "
            f"saved as CSV; everyone reads those files. {len(saved)} of {len(daily)} were served "
            "from the CSV" + (f" (fetched {fmt_dt(when)})" if when else "")
            + (f"; next database refresh {fmt_dt(nxt)}." if nxt else "."))
    with st.container(key="hl-daily-row"):
        a, b = st.columns([4, 1.3], vertical_alignment="center")
        a.caption(note)
        if can_edit("data_refresh", "database") and b.button(
                "Fetch reports from database", key="refetch-daily",
                                    width="stretch",
                                    help="Runs every report query on the DB now and "
                                         "overwrites the CSV files, e.g. after a data fix."):
            require_edit("data_refresh", "database")
            refetch_db_reports()
            audit_action("Fetched reports from database", "from System Highlights")
            st.rerun()


def _tab_failed():
    # ---- failed to fetch ----------------------------------------------------------------
    if st.session_state.pop("hl_refetched", False) and not failed:
        with st.container(key="hl-ok-row"):
            st.markdown(f"**All reports fetched.** {pill('Published')}", unsafe_allow_html=True)
    if not failed:
        st.markdown("<span class='hl-note'>Every enabled report loaded.</span>", unsafe_allow_html=True)
    for r in failed:
        with st.container(key=f"hl-failed-row-{r.query_id}"):
            a, b, c, d = st.columns([2.2, 4, 1, 1.1], vertical_alignment="center")
            a.markdown(f"<div class='hl-row-title'>{html.escape(r.display_name)}</div>"
                       f"<div class='hl-row-sub'>{html.escape(r.query_id)} · {html.escape(r.source_name)}</div>",
                       unsafe_allow_html=True)
            b.markdown(f"<div class='hl-row-error'>{html.escape(r.error_summary or 'Not loaded')}"
                       f" Last attempt {fmt_dt(r.attempted_at)}.</div>", unsafe_allow_html=True)
            c.markdown(pill("Failed") + ("<div class='hl-row-sub'>last CSV shown</div>"
                                         if r.stale else ""), unsafe_allow_html=True)
            if may_refetch and d.button("Refetch", key=f"refetch-{r.query_id}", width="stretch"):
                require_edit("system_highlights", "failed")
                refetch_one(r.query_id)
                st.session_state["hl_refetched"] = True
                st.rerun()


def _tab_not_correct():
    # ---- not correct ------------------------------------------------------------------------
    others = len(published) - len(wrong)
    st.markdown(f"<div class='hl-section-head'><h2>Not correct</h2><span class='hl-note'>"
                f"{others} other published report(s) are correct or have no conditions yet, "
                f"so they are not listed here.</span></div>", unsafe_allow_html=True)


    def _cond_line(c: ConditionResult) -> str:
        if c.passed is True:
            mark, cls = "✓", "ok"
        elif c.passed is False:
            mark, cls = "✕", "bad"
        else:
            mark, cls = "!", "err"
        desc = f" · {html.escape(c.description)}" if c.description else ""
        err = f" · error: {html.escape(c.error)}" if c.error else ""
        return (f"<div class='hl-cond'><span class='hl-cond-mark {cls}'>{mark}</span>"
                f"<span><strong>{html.escape(c.name)}</strong>{desc}{err}</span></div>")


    if not wrong:
        st.markdown("<span class='hl-note'>No report is marked not correct.</span>",
                    unsafe_allow_html=True)
    for check in wrong:
        with st.container(key=f"hl-report-{check.query_id}"):
            h1, h2 = st.columns([6, 1.2], vertical_alignment="center")
            h1.markdown(f"### {check.display_name}")
            h2.markdown(f"<div class='hl-right'>{pill(check.status.value)}</div>",
                        unsafe_allow_html=True)
            if check.conditions:
                st.markdown("".join(_cond_line(c) for c in check.conditions), unsafe_allow_html=True)
            if check.graphs:
                cols = st.columns(min(3, len(check.graphs)))
                for i, g in enumerate(check.graphs):
                    bad = g.status in (CheckStatus.NOT_CORRECT, CheckStatus.CHECK_ERROR)
                    with cols[i % len(cols)].container(
                            key=f"hl-graph-{'bad' if bad else 'ok'}-{check.query_id}-{g.graph_id}"):
                        st.markdown(f"<div class='hl-graph-head'><span>{html.escape(g.title)}</span>"
                                    f"{pill(g.status.value)}</div>", unsafe_allow_html=True)
                        fig = build_report_graph(g.graph_id, check.query_id, data, t, mini=True)
                        if fig is not None:
                            st.plotly_chart(fig, width="stretch", key=f"hl-fig-{check.query_id}-{g.graph_id}",
                                            config={"displayModeBar": False, "staticPlot": True})
                        for c in g.conditions:
                            if c.passed is not True:
                                st.markdown(_cond_line(c), unsafe_allow_html=True)
            if ("report_breakdown" in get_layout().screens_for_report(check.query_id)
                    and page_shown("report_breakdown") and can_view_any_page("report_breakdown")):
                st.page_link("views/06_Report_Breakdown.py", label="Open in Report Breakdown",
                             icon=":material/open_in_new:")

    st.markdown("<p class='hl-note'>A report is <strong>Not correct</strong> when any of its "
                "conditions, or a condition on one of its graphs, is not met. Only reports that failed "
                "to fetch or are not correct appear here; the graph that broke a condition is "
                "outlined in red.</p>", unsafe_allow_html=True)


# ---- sub-tab bar: one tab per sub-tab this role may see (config/roles.yaml)
_sections = {"failed": _tab_failed, "not_correct": _tab_not_correct}
_only = list(_sections)
for _key, _tab in subtabs("system_highlights", only=_only).items():
    with _tab:
        _sections[_key]()
