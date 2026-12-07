"""Nokia Live (Nokia OSS section): live reports, one table each, like the daily reports.

Which reports are shown is set under screens.nokia_live in config/layout.yaml (now:
CDFEE). They are queried from the DB at most every refresh_frequency (config/queries.yaml),
so this page shows near-live data; the time of the data is shown above each table.
"""
from __future__ import annotations

import streamlit as st

from src.auth.session import require_view, subtabs
from src.dashboard_cache import get_layout, load_page_data
from src.report_panels import render_report_table
from src.ui_components import empty_notice, fmt_dt

require_view("nokia_live")  # server-side check: this role may open this screen

data = load_page_data()
st.title("Nokia Live")
st.caption("Nokia OSS · Live figures")
panels = get_layout().screen("nokia_live").reports
for _key, _tab in subtabs("nokia_live").items():
    with _tab:
        if not panels:
            empty_notice("No reports are listed for Nokia Live. Add them under "
                         "screens.nokia_live in config/layout.yaml.")
        for panel in panels:
            res = data.query_results.get(panel.report)
            if res is not None and res.succeeded_at is not None:
                when = res.saved_copy_at or res.succeeded_at
                nxt = (f" · next DB refresh {fmt_dt(res.next_refresh_at)}"
                       if res.next_refresh_at and data.data_source_mode != "csv" else "")
                st.caption(f"Data as of **{fmt_dt(when)}**{nxt}")
            render_report_table(panel.report, data)
            st.write("")
