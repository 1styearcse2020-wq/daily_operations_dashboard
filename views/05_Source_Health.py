"""Source Health: every source handled independently."""
from __future__ import annotations

import streamlit as st

from src.report_panels import render_report_panels
from src.dashboard_cache import get_layout, get_config, get_provider, load_page_data
from src.models import ConnectionStatus
from src.ui_components import empty_notice, for_display, health_frame, page_header
from src.auth.session import require_view, subtabs  # noqa: E402

require_view("source_health")  # server-side check: this role may open this screen

cfg = get_config()
data = load_page_data()
page_header("Source Health", data)

items = data.source_health
counts = {s: sum(1 for h in items if h.status == s) for s in ConnectionStatus}
cols = st.columns(len(counts))
for col, (s, n) in zip(cols, counts.items()):
    col.metric(s.value, n)


def _tab_sources():
    if items:
        st.dataframe(for_display(health_frame(items)), hide_index=True, width="stretch")
    else:
        empty_notice("No sources are configured.")


def _tab_connections():
    st.dataframe(for_display(health_frame(data.database_health)), hide_index=True, width="stretch")


def _tab_config():
    with st.expander("Query configuration (non-sensitive)"):
        st.dataframe(for_display(get_provider().configuration_summary()), hide_index=True,
                     width="stretch")
    st.caption("Technical error details are written to logs/dashboard.log; only sanitized "
               "summaries are shown here.")


def _tab_reports():
    # ---- Report panels placed on this screen by config/layout.yaml
    render_report_panels("source_health", data)


# ---- sub-tab bar: one tab per sub-tab this role may see (config/roles.yaml)
_sections = {"sources": _tab_sources, "connections": _tab_connections, "config": _tab_config, "reports": _tab_reports}
_only = ["sources", "connections", "config"]
if get_layout().screen("source_health").reports:  # report panels from config/layout.yaml
    _only.append("reports")
for _key, _tab in subtabs("source_health", only=_only).items():
    with _tab:
        _sections[_key]()
