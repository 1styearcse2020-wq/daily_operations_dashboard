"""Users & roles: add people, pick their role and responsibilities, read the audit log.

Sub-tabs: Users, Roles & responsibilities, Audit log.
* Add / Edit user: pick a role, which pre-ticks its default responsibilities
  (View / Action per page sub-tab), then tick or untick for this person only.
  Only the ticks that differ from the role are stored with the user.
* Roles & responsibilities: the default ticks of each role (config/roles.yaml).
Every change is checked again in src/auth/service.py and written to the audit log.
"""
from __future__ import annotations

import html
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from src.auth.roles import (ADMIN_ROLE, EDIT, NONE, VIEW, levels_from_ticks, normalize_overrides,
                            role_subtab_levels)
from src.auth.session import can_edit, client_ip, pages, require_view, service, subtabs
from src.auth.service import AuthError
from src.auth.store import User
from src.config import ConfigError
from src.dashboard_cache import get_config
from src.ui_components import kpi_card, pill

me = require_view("user_management")
svc = service()
tz = ZoneInfo(get_config().settings.timezone)
roles = svc.roles
ip = client_ip()
may_manage = can_edit("user_management", "users")


def role_pill(role_key: str) -> str:
    return pill(role_key, "failed" if role_key == ADMIN_ROLE else "info")


def when(dt) -> str:
    return dt.astimezone(tz).strftime("%d-%b-%Y %H:%M") if dt else "Never"


# ------------------------------------------------------------------ responsibilities
def _tick_rows(levels: dict[str, str]) -> pd.DataFrame:
    """One row per page sub-tab: Page, Sub-tab, View, Action, Action allows."""
    rows = []
    for p in pages().values():
        for sk, label in p.subtabs.items():
            lv = levels.get(f"{p.key}.{sk}", NONE)
            rows.append({"Page": p.title, "Sub-tab": label, "View": lv != NONE,
                         "Action": lv == EDIT and p.actionable(sk),
                         "Action allows": p.actions.get(sk, "— (view only)")})
    return pd.DataFrame(rows)


def _ticks_to_levels(df: pd.DataFrame, view_col: str = "View", action_col: str = "Action") -> dict[str, str]:
    """Ticks -> levels. Action also gives View; a sub-tab without an Action can only be View."""
    out, i = {}, 0
    for p in pages().values():
        for sk in p.subtabs:
            row = df.iloc[i]
            i += 1
            act = bool(row[action_col]) and p.actionable(sk)
            out[f"{p.key}.{sk}"] = EDIT if act else (VIEW if bool(row[view_col]) or bool(row[action_col]) else NONE)
    return out


def _admin_levels() -> dict[str, str]:
    return {f"{p.key}.{s}": (EDIT if p.actionable(s) else VIEW) for p in pages().values() for s in p.subtabs}


def _start_levels(key: str, role_key: str, user: User | None) -> dict[str, str]:
    """Ticks to start from: the person's own when their role is unchanged, else the role defaults."""
    if role_key == ADMIN_ROLE:
        return _admin_levels()
    if st.session_state.get(f"{key}-use-defaults-{role_key}"):
        return role_subtab_levels(roles[role_key], pages())
    if user is not None and user.role == role_key:
        r = svc.role_of(user)
        return {k: r.level(*k.split(".", 1)) for k in role_subtab_levels(roles[role_key], pages())}
    return role_subtab_levels(roles[role_key], pages())


def responsibilities_editor(role_key: str, user: User | None, key: str, locked: bool) -> dict[str, str]:
    """The View / Action checkbox list, pre-ticked from the role. Returns sub-tab -> level."""
    role = roles[role_key]
    reset_n = st.session_state.get(f"{key}-reset", 0)
    is_admin = role_key == ADMIN_ROLE
    edited = st.data_editor(
        _tick_rows(_start_levels(key, role_key, user)), hide_index=True, width="stretch",
        key=f"{key}-ticks-{role_key}-{reset_n}",
        disabled=["Page", "Sub-tab", "Action allows"] + (["View", "Action"] if locked or is_admin else []),
        column_config={"View": st.column_config.CheckboxColumn(width="small"),
                       "Action": st.column_config.CheckboxColumn(width="small"),
                       "Action allows": st.column_config.TextColumn(width="medium")},
        height=35 * len(_admin_levels()) + 40)
    levels = _ticks_to_levels(edited)
    n = 0 if is_admin else len(normalize_overrides(levels, role, pages()))
    shown = sum(any(levels[f"{p.key}.{s}"] != NONE for s in p.subtabs)
                for p in pages().values() if p.in_nav)
    note = (f" &nbsp; <span class='resp-note'>{shown} page{'s' if shown != 1 else ''} in the side panel · "
            f"Action on {sum(v == EDIT for v in levels.values())} sub-tabs</span>")
    c1, c2 = st.columns([3, 1.3], vertical_alignment="center")
    if is_admin:
        c1.markdown(pill("Admins always have every responsibility", "info") + note, unsafe_allow_html=True)
    elif n:
        c1.markdown(pill(f"Custom · {n} change{'s' if n != 1 else ''} from the {role_key} defaults",
                         "warning") + note, unsafe_allow_html=True)
        if not locked and c2.button(f"Reset to {role_key} defaults", key=f"{key}-resetbtn-{role_key}"):
            st.session_state[f"{key}-reset"] = reset_n + 1
            st.session_state[f"{key}-use-defaults-{role_key}"] = True
            st.rerun(scope="fragment")
    else:
        c1.markdown(pill(f"Matches the {role_key} defaults", "info") + note, unsafe_allow_html=True)
    return levels


def resp_summary(u: User) -> str:
    if u.role not in roles:
        return pill("Unknown role", "failed")
    n = 0 if u.role == ADMIN_ROLE else len(normalize_overrides(u.overrides, roles[u.role], pages()))
    if n:
        return pill(f"Custom · {n} change{'s' if n != 1 else ''}", "warning")
    return pill(f"{u.role} defaults", "disabled")


def _forget(prefix: str) -> None:
    for k in [k for k in st.session_state if str(k).startswith(prefix)]:
        del st.session_state[k]


def show_temp_password(temp: str) -> None:
    with st.container(key="temp-pw"):
        st.markdown("**Temporary password, shown only once**")
        st.code(temp, language=None)
        st.caption("Give it to the user in person or by phone. They must set their own password "
                   "when they first sign in.")


def _role_label(r: str) -> str:
    return f"{roles[r].name}: {roles[r].description}"


# ------------------------------------------------------------------ dialogs
@st.dialog("Add user", width="large")
def add_user_dialog() -> None:
    created = st.session_state.get("um_created")
    a, b = st.columns(2)
    name = a.text_input("Full name", max_chars=80, disabled=bool(created))
    username = b.text_input("Username", max_chars=50, help="Letters, digits, '.', '_' or '-'",
                            disabled=bool(created))
    email = st.text_input("Work email (optional)", max_chars=254, disabled=bool(created))
    st.markdown("**1. Role**")
    role = st.radio("Role", list(roles), format_func=_role_label, index=0, key="add-role",
                    label_visibility="collapsed", disabled=bool(created))
    st.markdown("**2. Responsibilities**")
    st.caption("Picking a role pre-ticks its defaults. Tick or untick for this person only. "
               "Action also gives View.")
    ticks = responsibilities_editor(role, None, "add", locked=bool(created))
    st.caption("A temporary password is created and shown once. The person must set their own "
               "password at first sign-in.")
    if created:
        show_temp_password(created)
        if st.button("Done", type="primary"):
            st.session_state.pop("um_created", None)
            st.rerun()
        return
    if st.button("Create user", type="primary"):
        try:
            _, temp = svc.create_user(me, name, username, role, email, ip, responsibilities=ticks)
        except AuthError as exc:
            st.error(str(exc))
        else:
            st.session_state["um_created"] = temp
            st.rerun(scope="fragment")


@st.dialog("Edit user", width="large")
def edit_user_dialog(username: str) -> None:
    u = svc.store.get(username)
    if u is None:
        st.error("This user no longer exists.")
        return
    is_me = u.username == me.username
    st.markdown(f"**{html.escape(u.full_name)}** · {html.escape(u.username)} · "
                f"Last sign-in {when(u.last_sign_in)} &nbsp; {pill(u.status())}",
                unsafe_allow_html=True)
    if st.session_state.get("um_temp"):
        show_temp_password(st.session_state["um_temp"])
    a, b = st.columns(2)
    name = a.text_input("Full name", value=u.full_name, max_chars=80)
    email = b.text_input("Work email (optional)", value=u.email, max_chars=254)
    keys = list(roles)
    st.markdown("**1. Role**")
    role = st.radio("Role", keys, index=keys.index(u.role) if u.role in keys else 0,
                    format_func=_role_label, disabled=is_me, key=f"edit-role-{u.username}",
                    label_visibility="collapsed")
    if is_me:
        st.caption("You can't change your own role or responsibilities, or disable yourself. "
                   "Another admin has to do it, and the last admin can't be removed.")
    st.markdown("**2. Responsibilities**")
    ekey = f"edit-{u.username}"
    ticks = responsibilities_editor(role, u, ekey, locked=is_me or not may_manage)
    if st.button("Save changes", type="primary", disabled=not may_manage):
        try:
            svc.update_user(me, u.username, full_name=name, email=email,
                            role=None if is_me else role, ip=ip,
                            responsibilities=None if is_me else ticks)
        except AuthError as exc:
            st.error(str(exc))
        else:
            st.session_state.pop("um_temp", None)
            st.session_state["um_toast"] = f"Saved {u.username}."
            st.rerun()

    st.markdown("**Account**")
    a, b, c, d = st.columns(4)
    try:
        if u.is_locked() and a.button("Unlock", disabled=not may_manage):
            svc.unlock(me, u.username, ip)
            st.rerun(scope="fragment")
        if b.button("Reset password", disabled=not may_manage):
            st.session_state["um_temp"] = svc.reset_password(me, u.username, ip)
            st.rerun(scope="fragment")
        if c.button("Sign out of all devices", disabled=not may_manage):
            svc.sign_out_everywhere(me, u.username, ip)
            st.session_state["um_toast"] = f"{u.username} was signed out everywhere."
            st.rerun()
        label = "Enable account" if not u.enabled else "Disable account"
        if d.button(label, disabled=is_me or not may_manage):
            svc.set_enabled(me, u.username, not u.enabled, ip)
            st.rerun(scope="fragment")
    except AuthError as exc:
        st.error(str(exc))
    if u.status() == "Locked":
        st.caption(f"Locked after {svc.settings.max_failed_attempts} failed sign-ins.")
    st.caption("Changing the role or responsibilities, disabling or resetting the password signs "
               "this person out of every device at once, so the change applies straight away.")


# ------------------------------------------------------------------ sub-tabs
def _tab_users() -> None:
    st.caption("Add people, pick their role and tick what they can see and do.")
    users: list[User] = svc.store.list_users()
    k = st.columns(4)
    kpi_card(k[0], "Total users", str(len(users)), "failed")
    kpi_card(k[1], "Active", str(sum(u.status() == "Active" for u in users)), "failed")
    kpi_card(k[2], "Locked", str(sum(u.status() == "Locked" for u in users)), "failed")
    kpi_card(k[3], "Awaiting first sign-in",
             str(sum(u.status() == "Must set password" for u in users)), "failed")

    f1, f2, f3 = st.columns([5, 2, 1.4], vertical_alignment="bottom")
    query = f1.text_input("Search", max_chars=50, placeholder="Name or username").strip().lower()
    role_filter = f2.selectbox("Role", ["All roles"] + list(roles))
    if may_manage and f3.button("Add user", type="primary", icon=":material/add:", width="stretch"):
        st.session_state.pop("um_created", None)
        _forget("add-")
        add_user_dialog()

    rows = [u for u in users
            if (role_filter == "All roles" or u.role == role_filter)
            and (not query or query in u.full_name.lower() or query in u.username)]
    widths = [3, 1.2, 2, 1.7, 1.8, 0.9]
    with st.container(key="user-table"):
        h = st.columns(widths, vertical_alignment="center")
        for col, title in zip(h, ["User", "Role", "Responsibilities", "Status", "Last sign-in", ""]):
            col.markdown(f"<span class='ut-head'>{title}</span>", unsafe_allow_html=True)
        if not rows:
            st.caption("No users match your search.")
        for u in rows:
            c = st.columns(widths, vertical_alignment="center")
            c[0].markdown(f"<div class='ut-user'><span class='user-avatar soft'>{html.escape(u.initials)}</span>"
                          f"<span><strong>{html.escape(u.full_name)}</strong><br>"
                          f"<span class='ut-sub'>{html.escape(u.username)}</span></span></div>",
                          unsafe_allow_html=True)
            c[1].markdown(role_pill(u.role), unsafe_allow_html=True)
            c[2].markdown(resp_summary(u), unsafe_allow_html=True)
            c[3].markdown(pill(u.status()), unsafe_allow_html=True)
            c[4].markdown(when(u.last_sign_in))
            if c[5].button("Edit", key=f"edit-{u.username}", disabled=not may_manage):
                st.session_state.pop("um_temp", None)
                _forget(f"edit-{u.username}-")
                edit_user_dialog(u.username)


def _tab_roles() -> None:
    st.caption("The responsibilities each role gets by default. They are pre-ticked when you add a "
               "user or change their role; you can then adjust them for that person.")
    users = svc.store.list_users()
    pdefs = pages()
    cards = st.columns(len(roles))
    for col, (key, r) in zip(cards, roles.items()):
        n = sum(u.role == key for u in users)
        custom = sum(u.role == key and key != ADMIN_ROLE
                     and bool(normalize_overrides(u.overrides, r, pdefs)) for u in users)
        lv = _admin_levels() if key == ADMIN_ROLE else role_subtab_levels(r, pdefs)
        extra = f"<br><span class='resp-custom'>{custom} user{'s' if custom != 1 else ''} customised</span>" \
            if custom else ""
        col.markdown(f"<div class='role-card'><div class='role-card-head'>{role_pill(key)}"
                     f"<span>{n} user{'s' if n != 1 else ''}</span></div>"
                     f"<div class='role-card-name'>{html.escape(r.name)}</div>"
                     f"<p>{html.escape(r.description)}</p>"
                     f"<div class='role-card-foot'>Defaults: view {sum(v != NONE for v in lv.values())} "
                     f"sub-tabs · action on {sum(v == EDIT for v in lv.values())}{extra}</div></div>",
                     unsafe_allow_html=True)

    st.subheader("Default responsibilities for each role")
    may_edit_roles = can_edit("user_management", "roles")
    rows = []
    defaults = {rk: (_admin_levels() if rk == ADMIN_ROLE else role_subtab_levels(r, pdefs))
                for rk, r in roles.items()}
    for p in pdefs.values():
        for sk, label in p.subtabs.items():
            k = f"{p.key}.{sk}"
            row = {"Page": p.title, "Sub-tab": label, "Action allows": p.actions.get(sk, "— (view only)")}
            for rk in roles:
                row[f"{rk}: View"] = defaults[rk][k] != NONE
                row[f"{rk}: Action"] = defaults[rk][k] == EDIT
            rows.append(row)
    col_cfg = {"Action allows": st.column_config.TextColumn(width="medium")}
    locked_cols = ["Page", "Sub-tab", "Action allows"]
    for rk in roles:
        for kind in ("View", "Action"):
            col_cfg[f"{rk}: {kind}"] = st.column_config.CheckboxColumn(
                f"{rk}: {kind}",
                help="Admin always keeps every responsibility" if rk == ADMIN_ROLE else None)
            if rk == ADMIN_ROLE or not may_edit_roles:
                locked_cols.append(f"{rk}: {kind}")
    edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch",
                            height=35 * len(rows) + 40, column_config=col_cfg, key="role-defaults",
                            disabled=locked_cols)
    st.caption("Action also gives View. A page shows in the side panel when at least one of its "
               "sub-tabs is ticked. People you customised keep their own changes; everyone else "
               "gets new defaults on their next click. Saved to config/roles.yaml.")
    if may_edit_roles and st.button("Save defaults", type="primary", icon=":material/save:"):
        levels = {rk: levels_from_ticks(_ticks_to_levels(edited, f"{rk}: View", f"{rk}: Action"), pdefs, r)
                  for rk, r in roles.items() if rk != ADMIN_ROLE}
        try:
            changes = svc.update_role_levels(me, levels, pdefs, ip=ip)
        except (AuthError, ConfigError, OSError) as exc:
            st.error(f"Not saved: {exc}")
        else:
            st.session_state["um_toast"] = (f"Saved {len(changes)} change(s) to the role defaults."
                                            if changes else "No changes to save.")
            st.rerun()


def _tab_audit() -> None:
    st.caption(f"Sign-ins, lockouts and every admin change, newest first. Kept for "
               f"{svc.settings.audit_retention_days} days.")
    events = svc.list_audit(me, limit=1000)
    df = pd.DataFrame([{"Time": when(e.time), "By": e.actor, "Event": e.event, "User": e.target,
                        "Details": e.details, "IP address": e.ip_address} for e in events])
    if df.empty:
        st.info("No audit events yet.")
    else:
        st.dataframe(df, hide_index=True, width="stretch")


# ------------------------------------------------------------------ page
st.title("User management")
if "um_toast" in st.session_state:
    st.toast(st.session_state.pop("um_toast"))
_sections = {"users": _tab_users, "roles": _tab_roles, "audit": _tab_audit}
for _key, _tab in subtabs("user_management").items():
    with _tab:
        _sections[_key]()
