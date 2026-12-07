"""Detailed Data: standardized records with filters and CSV download."""
from __future__ import annotations

import streamlit as st

from src.report_panels import render_report_panels
from src.dashboard_cache import get_layout, get_config, get_provider, load_page_data
from src.data_transformer import FilterSpec, apply_filters, search_frame, truncate
from src.ui_components import download_csv, empty_notice, for_display, page_header
from src.auth.session import require_view, subtabs  # noqa: E402

require_view("detailed_data")  # server-side check: this role may open this screen

cfg = get_config()
data = load_page_data()
page_header("Detailed Data", data)
std = data.standardized

if std.empty:
    empty_notice()
    st.stop()


def _opts(col: str) -> list[str]:
    return sorted(str(v) for v in std[col].dropna().unique())


FKEY = "detail_filters"
if FKEY not in st.session_state:
    st.session_state[FKEY] = FilterSpec()


def _tab_records():
    has_dates = std["record_date"].notna().any()
    with st.form("filters"):
        c1, c2, c3 = st.columns(3)
        use_date = c1.checkbox("Filter by date", value=False, disabled=not has_dates,
                               help=None if has_dates else "Needs timestamp_column in queries.yaml")
        f_date = c1.date_input("Date", value=data.window.start_of_day.date(), disabled=not has_dates)
        use_time = c2.checkbox("Filter by time range", value=False, disabled=not has_dates)
        t_from = c2.time_input("From", value=None, disabled=not has_dates)
        t_to = c2.time_input("To", value=None, disabled=not has_dates)
        search = c3.text_input("Free-text search")
        c4, c5, c6, c7 = st.columns(4)
        sources = c4.multiselect("Source", _opts("source_name"))
        types = c5.multiselect("Source type", _opts("source_type"))
        cats = c6.multiselect("Category", _opts("category"))
        stats = c7.multiselect("Status", _opts("status"))
        b1, b2, _ = st.columns([1, 1, 6])
        applied = b1.form_submit_button("Apply Filters", type="primary")
        reset = b2.form_submit_button("Reset Filters")

    if reset:
        st.session_state[FKEY] = FilterSpec()
    elif applied:
        st.session_state[FKEY] = FilterSpec(
            record_date=f_date if use_date else None,
            time_from=t_from if use_time else None, time_to=t_to if use_time else None,
            sources=sources, source_types=types, categories=cats, statuses=stats, search=search)

    spec: FilterSpec = st.session_state[FKEY]
    filtered = apply_filters(std, spec)
    st.caption(f"{len(filtered):,} of {len(std):,} standardized records match the applied filters.")

    shown, cut = truncate(filtered, cfg.settings.max_display_rows)
    if cut:
        st.warning(f"Display truncated to {cfg.settings.max_display_rows:,} rows "
                   f"(of {len(filtered):,}). Narrow the filters or download the CSV.")
    st.dataframe(for_display(shown), hide_index=True, width="stretch")
    dl, dcut = truncate(filtered, cfg.settings.max_download_rows)
    if dcut:
        st.warning(f"Download limited to {cfg.settings.max_download_rows:,} rows.")
    download_csv(dl, f"detailed_data_{data.window.start_of_day:%Y%m%d}.csv", key="dl_std", perm=("detailed_data", "records"))


def _tab_raw():
    names = {r.display_name: qid for qid, r in data.query_results.items() if not r.data.empty}
    if not names:
        empty_notice()
    else:
        choice = st.selectbox("Source", list(names))
        raw = get_provider().source_detail(data, names[choice])
        raw = search_frame(raw, st.session_state[FKEY].search)  # same search as the records tab
        rshown, rcut = truncate(raw, cfg.settings.max_display_rows)
        if rcut:
            st.warning(f"Display truncated to {cfg.settings.max_display_rows:,} rows.")
        st.dataframe(for_display(rshown), hide_index=True, width="stretch")
        download_csv(truncate(raw, cfg.settings.max_download_rows)[0],
                     f"{names[choice]}_{data.window.start_of_day:%Y%m%d}.csv",
                     label="Download source data as CSV", key="dl_raw", perm=("detailed_data", "raw"))


def _tab_reports():
    # ---- Report panels placed on this screen by config/layout.yaml
    render_report_panels("detailed_data", data)


# ---- sub-tab bar: one tab per sub-tab this role may see (config/roles.yaml)
_sections = {"records": _tab_records, "raw": _tab_raw, "reports": _tab_reports}
_only = ["records", "raw"]
if get_layout().screen("detailed_data").reports:  # report panels from config/layout.yaml
    _only.append("reports")
for _key, _tab in subtabs("detailed_data", only=_only).items():
    with _tab:
        _sections[_key]()
