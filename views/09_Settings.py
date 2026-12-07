"""Settings (Admin only): choices that apply to every user.

Sub-tabs (more settings are added here as new tabs):
* Left navigation: show or hide each page in the side panel, for every user.
  Saved to config/app_settings.yaml (src/app_settings.py) and written to the
  audit log. Settings itself is always shown to admins, so a hidden page can
  always be turned back on. Role permissions still apply to the shown pages.
"""
from __future__ import annotations

import streamlit as st

from src.app_settings import ALWAYS_SHOWN, AppSettings, load_settings, save_settings
from src.auth.session import audit_action, current_role
from src.dashboard_cache import get_layout
from src.layout import nav_entries
from src.ui_components import kpi_card, pill

NOTES = {
    "overview": "Start page. When hidden, users start on the first shown page.",
    "order_status": "Look up the status of up to 50 orders in Siebel, Atom, Nokia and Airtel Works.",
    "nokia_live": "Live reports: CDFEE, order count for the day, non-field orders.",
    "nokia_jobs_v2": "Order Repush: From / To, the repush running now and the repush history.",
    "nokia_jobs": "The first Nokia Jobs page, kept as a backup. Also hides the jobs figures in the Nokia OSS card on the Overview.",
    "system_highlights": "Also hides the System Highlights button in the header.",
    "user_management": "Admins can turn it back on here.",
    "settings": "Always shown to admins. Other roles never see it.",
}


def _require_admin() -> None:
    """Server-side check, run on every load and again right before a save."""
    role = current_role()
    if role is None or not role.is_admin:
        st.error("Only admins can open Settings.")
        st.stop()


_require_admin()

st.title("Settings")
st.caption("Admins only · Choices on this page apply to every user.")
if "settings_toast" in st.session_state:
    st.toast(st.session_state.pop("settings_toast"))


def _tab_navigation() -> None:
    entries = nav_entries(get_layout())
    saved = load_settings()
    gen = st.session_state.get("nav-gen", 0)
    start_all = st.session_state.get("nav-start-all") == gen

    def key(page: str) -> str:
        return f"nav-show-{page}-{gen}"

    # current choice on screen (unsaved until Save changes)
    draft = {e.key: (True if e.key in ALWAYS_SHOWN
                     else bool(st.session_state.get(key(e.key), start_all or saved.shows(e.key))))
             for e in entries}
    changed = [e for e in entries if e.key not in ALWAYS_SHOWN and draft[e.key] != saved.shows(e.key)]
    shown = sum(saved.shows(e.key) for e in entries)

    c = st.columns(3)
    kpi_card(c[0], "Shown", str(shown), "healthy", f"of {len(entries)} pages, saved")
    kpi_card(c[1], "Hidden", str(len(entries) - shown), "disabled", "for every user, admins too")
    kpi_card(c[2], "Unsaved changes", str(len(changed)), "warning",
             "press Save changes to apply" if changed else "everything is saved")

    with st.container(border=True, key="nav-settings"):
        head, btn = st.columns([5, 1.3], vertical_alignment="center")
        head.markdown("**Pages in the left navigation**  \n"
                      "Turn a page off to remove it from the side panel. A hidden page cannot be "
                      "opened from a link or bookmark either.")
        if btn.button("Show all pages", key="nav-show-all", width="stretch",
                      disabled=all(draft.values())):
            st.session_state["nav-gen"] = gen + 1
            st.session_state["nav-start-all"] = gen + 1
            st.rerun()

        cols = [2.2, 1.6, 1.6, 4]
        h = st.columns(cols)
        for col, label in zip(h, ("Page", "Section", "Show in left nav", "Note")):
            col.markdown(f"<span class='resp-note'><strong>{label.upper()}</strong></span>",
                         unsafe_allow_html=True)
        for e in entries:
            r = st.columns(cols, vertical_alignment="center")
            r[0].markdown(f"**{e.title}**")
            r[1].markdown(e.section or "Top of panel")
            locked = e.key in ALWAYS_SHOWN
            r[2].toggle("Shown (locked)" if locked else "Shown", value=draft[e.key],
                        key=key(e.key), disabled=locked,
                        help="Settings is always shown to admins." if locked else None)
            note = NOTES.get(e.key, "")
            if e in changed:
                r[3].markdown(pill("Unsaved change", "warning") + f" &nbsp; {note}",
                              unsafe_allow_html=True)
            else:
                r[3].markdown(note)

        foot, discard, save = st.columns([4, 1.3, 1.3], vertical_alignment="center")
        foot.caption(f"{len(changed)} unsaved change{'s' if len(changed) != 1 else ''}: " +
                     ", ".join(f"{e.title} {'shown' if draft[e.key] else 'hidden'}" for e in changed)
                     if changed else "The side panel on the left shows the saved choice.")
        if discard.button("Discard changes", key="nav-discard", width="stretch", disabled=not changed):
            st.session_state["nav-gen"] = gen + 1
            st.rerun()
        if save.button("Save changes", key="nav-save", type="primary", width="stretch",
                       disabled=not changed):
            _require_admin()
            known = {e.key for e in entries}
            # keep hidden keys of screens that are not in the layout now (they come back hidden)
            hidden = {k for k in saved.hidden_pages if k not in known}
            hidden |= {e.key for e in entries if not draft[e.key] and e.key not in ALWAYS_SHOWN}
            save_settings(AppSettings(frozenset(hidden)))
            details = "; ".join(f"{e.title}: {'shown' if draft[e.key] else 'hidden'}" for e in changed)
            audit_action("Changed left navigation", details)
            st.session_state["nav-gen"] = gen + 1
            st.session_state["settings_toast"] = (
                f"Left navigation saved ({len(changed)} change{'s' if len(changed) != 1 else ''}). "
                "Everyone sees it on their next click.")
            st.rerun()

    st.caption("Role permissions still apply on top of this setting: a shown page appears only for "
               "roles allowed to view it (Users & roles > Roles & responsibilities). Every save is "
               "written to the audit log.")


tabs = st.tabs(["Left navigation"])
with tabs[0]:
    _tab_navigation()
