"""Streamlit side of sign-in: session state, login and set-password screens, guards.

Every page run re-checks the signed-in user against the store (still enabled,
same role, not signed out elsewhere) and the idle timeout. Pages call
require_view(page) and subtabs(page); buttons check can_edit(page, subtab) and
the action itself calls require_edit(page, subtab) again before doing anything.
"""
from __future__ import annotations

import html
import time

import streamlit as st

from src.auth.context import get_auth_service
from src.auth.roles import Role
from src.auth.service import AuthError, LoginOutcome
from src.auth.store import User

K_USER, K_VERSION, K_SEEN, K_BANNER = "auth_user", "auth_version", "auth_last_seen", "auth_banner"
K_PENDING = "auth_pending_pw"   # signed in with a temporary password; must set a new one

BANNERS = {
    "invalid": ("bad", "Invalid username or password.",
                "Check both and try again. For security we don't say which one was wrong."),
    "locked": ("bad", "Too many failed attempts.",
               "Sign-in is paused for {lock} minutes. Try again later or ask your administrator to unlock it."),
    "idle": ("info", "You were logged out after {idle} minutes of inactivity.",
             "Sign in again to continue where you left off."),
    "logged_out": ("ok", "You have been logged out.", "Your session has ended on this device."),
    "ended": ("info", "Your session has ended.",
              "Your access was changed or you were signed out by an administrator. Sign in again."),
    "password_changed": ("ok", "Password saved.", "Sign in with your new password."),
}


def _extra_views() -> dict[str, str]:
    """Custom screens from config/layout.yaml (key -> title); each can be granted like a page."""
    from src.dashboard_cache import get_layout
    return {s.key: s.title for s in get_layout().custom_screens()}


def pages():
    from src.auth.roles import page_defs
    return page_defs(_extra_views())


def service():
    return get_auth_service(_extra_views())


def client_ip() -> str:
    try:
        return st.context.ip_address or ""
    except Exception:  # pragma: no cover - not available in tests / old versions
        return ""


def _sign_in(user: User) -> None:
    st.session_state[K_USER] = user.username
    st.session_state[K_VERSION] = user.session_version
    st.session_state[K_SEEN] = time.time()
    st.session_state.pop(K_BANNER, None)


def audit_action(event: str, details: str = "") -> None:
    """Record an action of the signed-in user in the audit log. Never raises."""
    username = st.session_state.get(K_USER)
    if not username:
        return
    service().audit(str(username), str(event), "", str(details), str(client_ip() or ""))


def logout(reason: str = "logged_out", audit_event: str | None = "Logged out") -> None:
    username = st.session_state.get(K_USER) or st.session_state.get(K_PENDING)
    if username and audit_event:
        service().audit(username, audit_event, username, "", client_ip())
    for k in (K_USER, K_VERSION, K_SEEN, K_PENDING):
        st.session_state.pop(k, None)
    st.session_state[K_BANNER] = reason


def current_user() -> User | None:
    """The signed-in user, or None. Enforces idle timeout and server-side revocation."""
    username = st.session_state.get(K_USER)
    if not username:
        return None
    svc = service()
    idle = svc.settings.idle_timeout_minutes * 60
    if idle and time.time() - st.session_state.get(K_SEEN, 0) > idle:
        logout("idle", "Logged out (idle)")
        return None
    user = svc.session_valid(username, st.session_state.get(K_VERSION, -1))
    if user is None:
        logout("ended", None)
        return None
    st.session_state[K_SEEN] = time.time()
    return user


def current_role() -> Role | None:
    user = current_user()
    return service().role_of(user) if user else None


def level(page: str, subtab: str | None = None) -> str:
    """'edit', 'view' or 'none' for the signed-in user."""
    role = current_role()
    return role.level(page, subtab) if role else "none"


def can_view(page: str, subtab: str | None = None) -> bool:
    return level(page, subtab) != "none"


def can_edit(page: str, subtab: str | None = None) -> bool:
    return level(page, subtab) == "edit"


def require_view(page: str) -> User:
    """Page guard: stop the page unless the signed-in role may open it."""
    user = current_user()
    if user is None or not service().role_of(user).can_view_any(page, pages()):
        st.error("You do not have access to this screen.")
        st.stop()
    return user


def require_edit(page: str, subtab: str) -> None:
    """Action guard, called right before the action runs."""
    if not can_edit(page, subtab):
        raise PermissionError(f"Not allowed: {page}.{subtab}")


def subtabs(page: str, only: list[str] | None = None) -> dict[str, object]:
    """The sub-tab bar of a page: one st.tab per sub-tab the role may see.

    Returns {subtab_key: tab container}; hidden sub-tabs are simply absent, so
    pages write `if "x" in tabs: with tabs["x"]: ...`.
    """
    pdef = pages()[page]
    keys = [k for k in (only or pdef.subtabs) if can_view(page, k)]
    if not keys:
        st.info("Your role has no sub-tabs on this screen.")
        return {}
    return dict(zip(keys, st.tabs([pdef.subtabs[k] for k in keys])))


# ------------------------------------------------------------------ screens
def _banner(kind: str) -> None:
    style, title, text = BANNERS[kind]
    s = service().settings
    fill = {"idle": s.idle_timeout_minutes, "lock": s.lockout_minutes}
    st.markdown(f"<div class='auth-banner {style}'><strong>{html.escape(title.format(**fill))}</strong>"
                f"<span>{html.escape(text.format(**fill))}</span></div>", unsafe_allow_html=True)


def _auth_footer(theme) -> None:
    b, login = theme.brand, theme.login
    st.markdown(f"<div class='app-footer auth-footer'><span>{html.escape(b.get('footer_left', ''))}</span>"
                f"<span>{html.escape(login.get('footer_right', ''))}</span></div>",
                unsafe_allow_html=True)


def _logo_html(theme) -> str:
    import base64
    path = theme.asset("logo")
    if not path:
        return f"<div class='auth-wordmark'>{html.escape(theme.brand.get('name', ''))}</div>"
    data = base64.b64encode(open(path, "rb").read()).decode("ascii")
    return f"<img class='auth-logo' src='data:image/png;base64,{data}' alt='{html.escape(theme.brand.get('name', 'logo'))}'>"


def render_login(theme) -> None:
    """Sign-in screen (two panels: brand on the left, form on the right)."""
    svc = service()
    login = theme.login
    with st.container(key="login-page"):
        left, right = st.columns([1, 1.1], gap=None)
        with left.container(key="login-brand"):
            points = "".join(
                f"<li>{html.escape(str(p).format(idle_minutes=svc.settings.idle_timeout_minutes))}</li>"
                for p in login.get("points", []))
            st.markdown(f"<div class='auth-brand-logo'>{_logo_html(theme)}</div>"
                        f"<h1 class='auth-headline'>{html.escape(login.get('headline', theme.product_name))}</h1>"
                        f"<ul class='auth-points'>{points}</ul>", unsafe_allow_html=True)
        with right.container(key="login-form"):
            st.markdown(f"{_logo_html(theme)}<h2 class='auth-title'>Sign in</h2>"
                        "<p class='auth-sub'>Use the username and password from your administrator.</p>",
                        unsafe_allow_html=True)
            if st.session_state.get(K_BANNER) in BANNERS:
                _banner(st.session_state[K_BANNER])
            if svc.store.count() == 0:
                st.warning("No users exist yet. The administrator creates the first Admin with "
                           "`python -m src.auth.manage create-admin`, or restores the starting "
                           "accounts with `python -m src.auth.manage reset-users`.")
            with st.form("login", border=False):
                username = st.text_input("Username", max_chars=50, autocomplete="username")
                password = st.text_input("Password", type="password", max_chars=50,
                                         autocomplete="current-password")
                submitted = st.form_submit_button("Sign in", type="primary", width="stretch")
            st.markdown(f"<p class='auth-help'>{html.escape(login.get('help', ''))}</p>",
                        unsafe_allow_html=True)
    _auth_footer(theme)
    if submitted:
        result = svc.authenticate(username, password, client_ip())
        if result.outcome == LoginOutcome.OK:
            _sign_in(result.user)
            st.rerun()
        elif result.outcome == LoginOutcome.MUST_CHANGE_PASSWORD:
            st.session_state[K_PENDING] = result.user.username
            st.session_state.pop(K_BANNER, None)
            st.rerun()
        else:
            st.session_state[K_BANNER] = "locked" if result.outcome == LoginOutcome.LOCKED else "invalid"
            st.rerun()


def render_set_password(theme) -> None:
    """First sign-in (or after a reset): the user must choose their own password."""
    svc = service()
    username = st.session_state[K_PENDING]
    user = svc.store.get(username)
    if user is None or not user.enabled:
        logout("ended", None)
        st.rerun()
    with st.container(key="setpw-page"):
        top_l, top_r = st.columns([5, 1], vertical_alignment="center")
        top_l.markdown(f"{_logo_html(theme)}", unsafe_allow_html=True)
        if top_r.button("Logout", key="setpw-logout", icon=":material/logout:"):
            logout()
            st.rerun()
        with st.container(key="setpw-card"):
            st.markdown("<div class='auth-eyebrow'>First sign-in</div>"
                        "<h2 class='auth-title'>Set your own password</h2>"
                        "<p class='auth-sub'>Your administrator gave you a temporary password. Choose a "
                        "new one before you continue. You can't open any other screen until this is "
                        "done.</p>", unsafe_allow_html=True)
            current = st.text_input("Temporary password", type="password", max_chars=50,
                                    autocomplete="current-password")
            new = st.text_input("New password", type="password", max_chars=50,
                                autocomplete="new-password")
            confirm = st.text_input("Confirm new password", type="password", max_chars=50,
                                    autocomplete="new-password")
            rules = svc.check_new_password(user, new, confirm)
            items = "".join(f"<li class='{'ok' if r.ok else ''}'>{'✓' if r.ok else '○'} "
                            f"{html.escape(r.label)}</li>" for r in rules)
            st.markdown(f"<div class='auth-rules'><strong>Your password must</strong><ul>{items}</ul></div>",
                        unsafe_allow_html=True)
            if st.button("Save and continue", type="primary", width="stretch",
                         disabled=not all(r.ok for r in rules)):
                try:
                    svc.change_password(username, current, new, confirm, client_ip())
                except AuthError as exc:
                    st.error(str(exc))
                else:
                    st.session_state.pop(K_PENDING, None)
                    _sign_in(svc.store.get(username))
                    st.rerun()
            st.caption("Saving signs you out of any other device where this account is open.")
    _auth_footer(theme)
