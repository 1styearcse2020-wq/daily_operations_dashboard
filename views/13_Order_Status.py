"""Order Status: the status of one or many orders in Siebel, Atom, Nokia and Airtel Works.

Paste up to 50 order numbers (comma, space or one per line; quotes optional), then
Get status. Systems, SQL and connections: config/order_status.yaml (src/order_status.py).
"""
from __future__ import annotations

import streamlit as st

from src.auth.session import require_view, subtabs
from src.config import ConfigError
from src.dashboard_cache import get_active_theme, get_config
from src.order_status import (NOT_FOUND, NOT_SET_UP, limit_error, load_order_status, lookup,
                              parse_orders, result_table)
from src.ui_components import download_csv

require_view("order_status")  # server-side check: this role may open this screen

st.title("Order Status")
st.caption("The status of each order in Siebel, Atom, Nokia and Airtel Works")

cfg = get_config()
try:
    os_cfg = load_order_status(cfg)
except ConfigError as exc:
    st.error(f"Configuration error: {exc}")
    st.stop()

RESULT = "_order_status_result"


_theme = get_active_theme()
_MUTED = _theme.colors.get("text_muted", "gray")
_FAILED = _theme.status.get("failed", "red")


def _colour(value: str) -> str:
    """Grey for Not found / Not set up, the theme's failed colour for errors."""
    if value == NOT_FOUND:
        return f"color: {_MUTED}"
    if value.startswith(NOT_SET_UP):
        return f"color: {_MUTED}; font-style: italic"
    if value.startswith("Error"):
        return f"color: {_FAILED}"
    return ""

for _key, _tab in subtabs("order_status").items():
    with _tab:
        with st.form("order-status-form", border=False):
            text = st.text_area(
                f"Order numbers (up to {os_cfg.max_orders})", key="order-status-input", height=160,
                placeholder="21-183452052555, 21-197473945567\nor one per line; quotes are optional")
            submitted = st.form_submit_button("Get status", type="primary")
        parsed = parse_orders(text)
        if submitted:
            st.session_state.pop(RESULT, None)
            err = limit_error(len(parsed.orders), os_cfg.max_orders)
            if not parsed.orders and not parsed.invalid:
                st.warning("Enter at least one order number.")
            elif err:
                st.error(err)
            elif parsed.orders:
                with st.spinner(f"Looking up {len(parsed.orders)} order(s)..."):
                    results = lookup(parsed.orders, cfg, os_cfg)
                st.session_state[RESULT] = (parsed.orders, results)
            if parsed.invalid:
                shown = ", ".join(parsed.invalid[:10]) + (" ..." if len(parsed.invalid) > 10 else "")
                st.warning(f"{len(parsed.invalid)} entr{'y is' if len(parsed.invalid) == 1 else 'ies are'} "
                           f"not an order number and {'was' if len(parsed.invalid) == 1 else 'were'} "
                           f"skipped: {shown}")
            if parsed.duplicates:
                st.info(f"{parsed.duplicates} repeated order number(s) removed.")

        saved = st.session_state.get(RESULT)
        if saved:
            orders, results = saved
            df = result_table(orders, results)
            src = ("CSV files (test mode)" if cfg.settings.data_source_mode == "csv"
                   else "the databases")
            st.caption(f"**{len(orders)}** order(s) · from {src}")
            st.dataframe(df.style.map(_colour, subset=[r.title for r in results]),
                         hide_index=True, width="stretch")
            not_set = [r.title for r in results if r.error.startswith(NOT_SET_UP)]
            if not_set:
                st.caption("Not set up yet: " + ", ".join(not_set) + ". Add the query in "
                           "config/order_status.yaml and the connection in config/databases.yaml.")
            download_csv(df, "order_status.csv", label="Download as CSV", key="order-status-dl",
                         perm=("order_status", "lookup"))
