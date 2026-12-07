"""Daily Operations Dashboard - Streamlit entry point.

Run:  streamlit run app.py

Flow: sign in -> (first sign-in: set your own password) -> the screens your
role allows (config/roles.yaml). Look and feel comes from the active theme
pack (themes/<THEME>/); this file only builds the shell.
"""
from __future__ import annotations

import streamlit as st

from src.auth import session as auth
from src.app_settings import SETTINGS_PAGE, load_settings
from src.auth.session import audit_action, require_edit
from src.config import ConfigError
from src.job_runner import start_in_app
from src.layout import nav_entries
from src.dashboard_cache import (db_report_ids, get_active_theme, get_config, get_layout,
                                 load_page_data, refetch_db_reports,
                                 request_refresh)
from src.report_panels import render_custom_screen
from src.ui_components import (HIGHLIGHTS_PAGE, inject_theme_css, render_app_header,
                               render_footer)

# ---- configuration, theme, roles (fail with a readable message) --------------
try:
    config = get_config()
    theme = get_active_theme()
    layout = get_layout()          # config/layout.yaml: which reports go on which screen
    auth.service()                 # config/auth.yaml + config/roles.yaml + user store
except ConfigError as exc:
    st.set_page_config(page_title="Daily Operations Dashboard", layout="wide")
    st.error(f"Configuration error: {exc}")
    st.stop()
except Exception as exc:  # pragma: no cover - unexpected startup failure
    st.set_page_config(page_title="Daily Operations Dashboard", layout="wide")
    st.error(f"Application failed to start ({type(exc).__name__}). See logs/dashboard.log.")
    st.stop()

# In-app job scheduler (Nokia Jobs): one background thread per app process, started
# on the first page load; only one process runs the jobs (src/job_runner.py).
start_in_app()

st.set_page_config(page_title=theme.product_name, page_icon=theme.asset("page_icon") or "📊",
                   layout="wide", initial_sidebar_state="expanded")
inject_theme_css()

# ---- loading screen: only a loading icon while the app starts, while signing in and
# until the first page after sign-in is complete (themes/base.css .st-key-boot-loading)
BOOTED = "_page_ready"
if auth.current_user() is None:
    st.session_state[BOOTED] = False
if not st.session_state.get(BOOTED):
    with st.container(key="boot-loading"):
        st.markdown("<span class='boot-loading-marker'></span>", unsafe_allow_html=True)

# Every screen's address, so a bookmarked link opens the sign-in screen first and
# then the requested screen (if the role allows it).
URL_PATHS = ["overview", "order-status", "db-monitoring", "detailed-data", "source-health",
             "report-breakdown", "system-highlights", "users", "settings",
             "nokia-live", "nokia-jobs", "nokia-jobs-backup",
             *[s.url_path for s in layout.custom_screens()]]

# ---- sign-in gate: nothing below runs until the user is signed in ----------------
user = auth.current_user()
if user is None:
    if st.session_state.get(auth.K_PENDING):
        render, title = (lambda: auth.render_set_password(theme)), "Set your password"
    else:
        render, title = (lambda: auth.render_login(theme)), "Sign in"
    gate = [st.Page(render, title=title, url_path="login", default=True),
            *[st.Page(render, title=title, url_path=path) for path in URL_PATHS]]
    st.navigation(gate, position="hidden").run()
    st.stop()

role = auth.service().role_of(user)

# ---- navigation: only the screens this role may open and an admin has not hidden ---
if theme.asset("logo"):
    st.logo(theme.asset("logo"), icon_image=theme.asset("logo_icon"), size="large")

ALL_PAGES = [
    ("overview", st.Page("views/01_Overview.py", title="Overview", icon=":material/dashboard:",
                         url_path="overview", default=True)),
    ("order_status", st.Page("views/13_Order_Status.py", title="Order Status",
                             icon=":material/manage_search:", url_path="order-status")),
    ("db_monitoring", st.Page("views/02_DB_Monitoring.py", title="DB Monitoring",
                              icon=":material/database:", url_path="db-monitoring")),
    ("detailed_data", st.Page("views/04_Detailed_Data.py", title="Detailed Data",
                              icon=":material/table_view:", url_path="detailed-data")),
    ("source_health", st.Page("views/05_Source_Health.py", title="Source Health",
                              icon=":material/monitor_heart:", url_path="source-health")),
    ("report_breakdown", st.Page("views/06_Report_Breakdown.py", title="Report Breakdown",
                                 icon=":material/bar_chart:", url_path="report-breakdown")),
    # Extra screens defined only in config/layout.yaml
    *[(s.key, st.Page(lambda s=s: (auth.require_view(s.key),
                                   render_custom_screen(s, load_page_data())),
                      title=s.title, icon=f":material/{s.icon}:", url_path=s.url_path))
      for s in layout.custom_screens()],
    # Nokia OSS section, after the Nokia screens from config/layout.yaml (src/layout.py)
    ("nokia_live", st.Page("views/11_Nokia_Live.py", title="Nokia Live", icon=":material/sensors:",
                           url_path="nokia-live")),
    ("nokia_jobs_v2", st.Page("views/12_Nokia_Jobs.py", title="Nokia Jobs", icon=":material/schedule:",
                              url_path="nokia-jobs")),
    # The first Nokia Jobs page, kept unchanged as a backup (all jobs, run history)
    ("nokia_jobs", st.Page("views/10_Nokia_Jobs.py", title="Nokia Jobs (Backup)",
                           icon=":material/history:", url_path="nokia-jobs-backup")),
    ("system_highlights", st.Page(HIGHLIGHTS_PAGE, title="System Highlights",
                                  icon=":material/warning:", url_path="system-highlights")),
    ("user_management", st.Page("views/08_User_Management.py", title="Users & roles",
                                icon=":material/admin_panel_settings:", url_path="users")),
    # Admin only, always shown to admins (so a hidden page can be turned back on)
    (SETTINGS_PAGE, st.Page("views/09_Settings.py", title="Settings",
                            icon=":material/settings:", url_path="settings")),
]
page_defs = auth.pages()
nav_settings = load_settings()      # config/app_settings.yaml: pages an admin hid (Settings page)


def _allowed(key: str) -> bool:
    if key == SETTINGS_PAGE:
        return role.is_admin
    return nav_settings.shows(key) and role.can_view_any(key, page_defs)


# Side panel in sections: Overview on top, then each section named in config/layout.yaml
# (e.g. "Nokia OSS": Nokia Dashboards), then Monitoring and Administration (src/layout.py).
_page_of = dict(ALL_PAGES)
nav: dict[str, list] = {}
for entry in nav_entries(layout):
    if entry.key in _page_of and _allowed(entry.key):
        nav.setdefault(entry.section, []).append(_page_of[entry.key])
pages = [p for group in nav.values() for p in group]
# Pages in this user's side panel, so a page can link to another (Overview > Programs)
st.session_state["_nav_pages"] = {k: _page_of[k] for k in _page_of
                                  if any(_page_of[k] is p for p in pages)}
if not pages:
    st.error(f"The role '{role.name}' has no screens. Ask an administrator to update "
             "Users & roles, or to show more pages on Settings.")
    if st.button("Logout"):
        auth.logout()
        st.rerun()
    st.stop()
pg = st.navigation(nav)

# ---- sidebar: refresh controls (only for roles that may refresh) ------------------
with st.sidebar:
    # "Data refresh" in config/roles.yaml: refresh / force need View & edit
    may_refresh, may_force = role.can_edit("data_refresh", "refresh"), role.can_edit("data_refresh", "force")
    # "Fetch reports from database": Admin by default, other roles via Users & roles.
    may_db = (role.can_edit("data_refresh", "database")
              and config.settings.data_source_mode != "csv" and bool(db_report_ids()))
    if may_refresh or may_force or may_db:
        st.subheader("Data refresh")
    if may_refresh or may_force:
        force = may_force and st.checkbox(
            "Force refresh (bypass cache)", value=False,
            help="Re-reads the CSV files now. The database is still queried only on the "
                 "refresh schedule.")
        if st.button("Refresh Data", type="primary", width="stretch"):
            request_refresh(force)
    if may_db and st.button("Fetch reports from database", width="stretch", key="fetch-db",
                            help="Runs every report query on the database now and overwrites "
                                 "the CSV files, e.g. after a data fix. Everyone sees the new "
                                 "data on their next load."):
        st.session_state["_fetch_db"] = True
    _src = ("CSV files" if config.settings.data_source_mode == "csv" else "Oracle database")
    st.caption(f"Data source: **{_src}** (from {config.settings.data_source_origin})")
    if config.settings.data_source_mode != "csv":
        st.caption(f"DB refresh: every **{config.settings.refresh_frequency}** "
                   f"(from {config.settings.refresh_start_time}); users read the CSV files.")
    st.caption(f"Cache duration: {config.settings.cache_ttl_seconds // 60} min "
               f"({config.settings.cache_ttl_seconds}s) · Timezone: {config.settings.timezone}")

# ---- header (highlight count + signed-in user), page, footer ------------------------
if st.session_state.pop("_fetch_db", False):
    require_edit("data_refresh", "database")   # checked again on the server
    fetched = refetch_db_reports()
    ok = [r.display_name for q in db_report_ids()
          if (r := fetched.query_results.get(q)) and r.succeeded_at is not None and not r.stale]
    audit_action("Fetched reports from database",
                 f"{len(ok)} of {len(db_report_ids())} report(s) fetched and saved")
    st.toast(f"Fetched {len(ok)} of {len(db_report_ids())} reports from the database.")
data = load_page_data()
render_app_header(data, on_highlights_page=pg.title == "System Highlights", user=user, role=role)
pg.run()
render_footer()
st.session_state[BOOTED] = True   # first page after sign-in is complete
