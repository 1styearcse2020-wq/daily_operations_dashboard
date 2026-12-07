"""Sign-in, roles, user store (CSV and database) and the access rules."""
import time
from datetime import timedelta

import pytest
from sqlalchemy import create_engine

from src.auth.passwords import (generate_temp_password, hash_password, password_rules,
                                verify_password)
from src.auth.roles import PAGES, Role, load_roles, permission_keys
from src.auth.service import AuthError, AuthService, LoginOutcome
from src.auth.settings import AuthSettings, load_auth_settings
from src.auth.store import CsvUserStore, DbUserStore, utcnow
from src.config import ConfigError
from tests.conftest import TEST_ADMIN, TEST_ADMIN_PW

NEW_PW = "BlueRiver2026x"


# ------------------------------------------------------------------ passwords
def test_hash_and_verify():
    h = hash_password("CorrectHorse42")
    assert h.startswith("pbkdf2_sha256$") and "CorrectHorse42" not in h
    assert verify_password("CorrectHorse42", h)
    assert not verify_password("correcthorse42", h)
    assert not verify_password("x", "garbage") and not verify_password("x", "")
    assert hash_password("same") != hash_password("same")  # random salt


def test_password_rules():
    ok = password_rules("BlueRiver2026x", "BlueRiver2026x", "p.sharma")
    assert all(r.ok for r in ok)
    labels = {r.label: r.ok for r in password_rules("p.sharma2026xx", "other", "p.sharma")}
    assert labels["Not contain your username"] is False
    assert labels["Match the confirmation"] is False
    assert not all(r.ok for r in password_rules("short1", "short1", "u"))
    assert not all(r.ok for r in password_rules("password123456", "password123456", "u"))


def test_temp_password_meets_rules():
    for _ in range(20):
        t = generate_temp_password()
        assert all(r.ok for r in password_rules(t, t, "someone"))


# ------------------------------------------------------------------ roles
def test_shipped_roles():
    roles = load_roles()
    assert list(roles) == ["L1", "L2", "Automation", "Admin"]
    l1, l2, auto, admin = (roles[k] for k in ("L1", "L2", "Automation", "Admin"))
    # L1 sees every monitoring page and sub-tab, view only
    for page, pdef in PAGES.items():
        if page in ("user_management", "data_refresh"):
            continue
        assert l1.level(page) == "view"
        assert all(l1.level(page, s) == "view" for s in pdef.subtabs), page
    assert l1.can_edit("data_refresh", "refresh") and not l1.can_view("data_refresh", "force")
    assert not l1.can_edit("system_highlights", "failed")
    assert l2.can_edit("system_highlights", "failed") and l2.level("system_highlights", "not_correct") == "view"
    assert l2.can_edit("detailed_data", "records") and l2.level("overview", "kpis") == "view"
    assert auto.permissions == l2.permissions
    assert not any(r.can_view("user_management") for r in (l1, l2, auto))
    assert all(admin.can_edit(p, s) for p, d in PAGES.items() for s in d.subtabs)


def test_level_resolution():
    r = Role("X", "X", "", {"*": "view", "overview": "none", "detailed_data": "edit",
                            "detailed_data.raw": "view", "overview.kpis": "edit"})
    assert r.level("source_health", "sources") == "view"           # "*"
    assert r.level("detailed_data", "records") == "edit"           # page
    assert r.level("detailed_data", "raw") == "view"               # own key
    assert r.level("overview", "kpis") == "none"                   # page hidden hides sub-tabs
    assert not r.can_view_any("overview", PAGES)
    only_one = Role("Y", "Y", "", {"*": "none", "system_highlights": "view",
                                   "system_highlights.failed": "none"})
    assert only_one.can_view_any("system_highlights", PAGES)          # "Not correct" still visible
    nothing = Role("Z", "Z", "", {"*": "none", "overview": "view", "overview.kpis": "none",
                                  "overview.reports": "none", "overview.programs": "none"})
    assert not nothing.can_view_any("overview", PAGES)                # no sub-tab left


@pytest.mark.parametrize("yaml_text, match", [
    ("roles:\n  L1:\n    permissions: {nope: view}\n  Admin:\n    permissions: {'*': edit}\n",
     "unknown page or sub-tab"),
    ("roles:\n  L1:\n    permissions: {overview: maybe}\n  Admin:\n    permissions: {'*': edit}\n",
     "must be one of"),
    ("roles:\n  L1:\n    permissions: {'*': view}\n", "keep the 'Admin' role"),
    ("roles:\n  Admin:\n    permissions: {'*': edit, user_management.roles: view}\n", "locked out"),
])
def test_bad_roles_file(tmp_path, yaml_text, match):
    p = tmp_path / "roles.yaml"
    p.write_text(yaml_text)
    with pytest.raises(ConfigError, match=match):
        load_roles(p)


def test_custom_screen_can_be_granted(tmp_path):
    p = tmp_path / "roles.yaml"
    p.write_text("roles:\n  L1:\n    permissions: {'*': none, ops_review: view}\n"
                 "  Admin:\n    permissions: {'*': edit}\n")
    roles = load_roles(p, extra_views={"ops_review": "Ops Review"})
    assert roles["L1"].can_view("ops_review", "reports")


def test_admin_changes_levels_and_file_round_trips(tmp_path, monkeypatch):
    import shutil

    import src.auth.roles as roles_mod
    path = tmp_path / "roles.yaml"
    shutil.copy(roles_mod.ROLES_FILE, path)
    settings = AuthSettings(csv_folder=tmp_path / "u")
    s = AuthService(CsvUserStore(settings.csv_folder), settings, load_roles(path))
    s.bootstrap_admin("Admin", "boss", "AdminPass2026x")
    keys = permission_keys(PAGES)
    want = {rk: {k: s.roles[rk].level(*((k.split(".", 1) + [None])[:2])) for k in keys}
            for rk in ("L1", "L2", "Automation")}
    want["L1"]["detailed_data"] = "none"                    # hide a whole page
    want["L1"]["system_highlights.failed"] = "edit"         # allow refetch
    changes = s.update_role_levels(s.store.get("boss"), want, PAGES, path=path)
    assert any("L1: detailed_data View only → No access" in c for c in changes)
    reloaded = load_roles(path)
    assert not reloaded["L1"].can_view("detailed_data")
    assert reloaded["L1"].can_edit("system_highlights", "failed")
    assert reloaded["L2"].permissions == s.roles["L2"].permissions      # untouched
    assert "Role permission changed" in [e.event for e in s.store.list_audit()]
    assert s.update_role_levels(s.store.get("boss"), want, PAGES, path=path) == []   # no-op
    # a non-admin cannot change levels
    s.create_user(s.store.get("boss"), "Priya", "p.sharma", "L2")
    with pytest.raises(AuthError, match="permission"):
        s.update_role_levels(s.store.get("p.sharma"), want, PAGES, path=path)


# ------------------------------------------------------------------ settings
def test_settings_env_override(monkeypatch):
    monkeypatch.setenv("USER_STORE_MODE", "csv")
    assert load_auth_settings().user_store == "csv"
    monkeypatch.setenv("USER_STORE_MODE", "ldap")
    with pytest.raises(ConfigError):
        load_auth_settings()


def test_shipped_db_settings_use_env_names_only():
    db = load_auth_settings().database
    assert db.username_env == "USERS_DB_USERNAME" and db.password_env == "USERS_DB_PASSWORD"


# ------------------------------------------------------------------ service (both stores)
@pytest.fixture(params=["csv", "db"])
def svc(request, tmp_path):
    settings = AuthSettings(user_store=request.param, csv_folder=tmp_path / "u")
    if request.param == "csv":
        store = CsvUserStore(settings.csv_folder)
    else:
        store = DbUserStore(create_engine(f"sqlite:///{tmp_path / 'users.db'}"), "DOD_")
    s = AuthService(store, settings, load_roles())
    s.bootstrap_admin("Rajvinder Singh", "r.singh", "AdminPass2026x")
    return s


def _admin(s):
    return s.store.get("r.singh")


def test_new_user_first_sign_in(svc):
    user, temp = svc.create_user(_admin(svc), "Priya Sharma", "P.Sharma", "L1", "priya@example.com")
    assert user.username == "p.sharma" and user.status() == "Must set password"
    assert svc.authenticate("p.sharma", temp).outcome == LoginOutcome.MUST_CHANGE_PASSWORD
    with pytest.raises(AuthError, match="rules"):
        svc.change_password("p.sharma", temp, "short", "short")
    with pytest.raises(AuthError, match="not correct"):
        svc.change_password("p.sharma", "wrong", NEW_PW, NEW_PW)
    svc.change_password("p.sharma", temp, NEW_PW, NEW_PW)
    r = svc.authenticate("P.SHARMA ", NEW_PW)
    assert r.outcome == LoginOutcome.OK and r.user.last_sign_in is not None
    assert svc.store.get("p.sharma").status() == "Active"


def test_wrong_username_and_password_look_the_same(svc):
    assert svc.authenticate("nobody", "x").outcome == LoginOutcome.INVALID
    assert svc.authenticate("r.singh", "x").outcome == LoginOutcome.INVALID


def test_lockout_and_unlock(svc):
    _, temp = svc.create_user(_admin(svc), "Amit Verma", "a.verma", "L2")
    for _ in range(4):
        assert svc.authenticate("a.verma", "bad").outcome == LoginOutcome.INVALID
    assert svc.authenticate("a.verma", "bad").outcome == LoginOutcome.LOCKED
    assert svc.store.get("a.verma").status() == "Locked"
    assert svc.authenticate("a.verma", temp).outcome == LoginOutcome.LOCKED  # even the right one
    svc.unlock(_admin(svc), "a.verma")
    assert svc.authenticate("a.verma", temp).outcome == LoginOutcome.MUST_CHANGE_PASSWORD


def test_lock_expires(svc):
    _, temp = svc.create_user(_admin(svc), "Amit Verma", "a.verma", "L2")
    u = svc.store.get("a.verma")
    u.locked_until = utcnow() - timedelta(seconds=1)
    svc.store.save(u)
    assert svc.authenticate("a.verma", temp).outcome == LoginOutcome.MUST_CHANGE_PASSWORD


def test_disabled_user_cannot_sign_in(svc):
    _, temp = svc.create_user(_admin(svc), "Sunil Rao", "s.rao", "L1")
    svc.set_enabled(_admin(svc), "s.rao", False)
    assert svc.authenticate("s.rao", temp).outcome == LoginOutcome.DISABLED
    svc.set_enabled(_admin(svc), "s.rao", True)
    assert svc.authenticate("s.rao", temp).outcome == LoginOutcome.MUST_CHANGE_PASSWORD


def test_changes_end_open_sessions(svc):
    user, _ = svc.create_user(_admin(svc), "Neha Gupta", "n.gupta", "L1")
    v = user.session_version
    assert svc.session_valid("n.gupta", v)
    svc.update_user(_admin(svc), "n.gupta", role="L2")
    assert svc.session_valid("n.gupta", v) is None
    v = svc.store.get("n.gupta").session_version
    svc.sign_out_everywhere(_admin(svc), "n.gupta")
    assert svc.session_valid("n.gupta", v) is None
    v = svc.store.get("n.gupta").session_version
    temp = svc.reset_password(_admin(svc), "n.gupta")
    assert svc.session_valid("n.gupta", v) is None
    assert svc.store.get("n.gupta").must_change_password
    assert svc.authenticate("n.gupta", temp).outcome == LoginOutcome.MUST_CHANGE_PASSWORD


def test_admin_safety_rules(svc):
    me = _admin(svc)
    with pytest.raises(AuthError, match="own role"):
        svc.update_user(me, "r.singh", role="L1")
    with pytest.raises(AuthError, match="disable yourself"):
        svc.set_enabled(me, "r.singh", False)
    svc.create_user(me, "Second Admin", "admin2", "Admin")
    other = svc.store.get("admin2")
    svc.update_user(other, "r.singh", role="L1")        # allowed: another admin, not the last
    # admin2 is now the only Admin. Even another Admin actor could not demote or disable it.
    from dataclasses import replace
    actor = replace(other, username="someone.else")
    with pytest.raises(AuthError, match="last Admin"):
        svc.update_user(actor, "admin2", role="L1")
    with pytest.raises(AuthError, match="last Admin"):
        svc.set_enabled(actor, "admin2", False)


def test_non_admin_cannot_manage(svc):
    svc.create_user(_admin(svc), "Priya Sharma", "p.sharma", "L1")
    l1 = svc.store.get("p.sharma")
    with pytest.raises(AuthError, match="permission"):
        svc.create_user(l1, "X Y", "x.y", "Admin")
    with pytest.raises(AuthError, match="permission"):
        svc.reset_password(l1, "r.singh")
    with pytest.raises(AuthError, match="permission"):
        svc.list_audit(l1)


def test_input_validation(svc):
    me = _admin(svc)
    with pytest.raises(AuthError, match="already taken"):
        svc.create_user(me, "Dup", "r.singh", "L1")
    with pytest.raises(AuthError, match="Username"):
        svc.create_user(me, "Bad", "a b", "L1")
    with pytest.raises(AuthError, match="cannot start"):
        svc.create_user(me, "=HYPERLINK(1)", "ok.user", "L1")
    with pytest.raises(AuthError, match="Unknown role"):
        svc.create_user(me, "Ok User", "ok.user", "Viewer")
    with pytest.raises(AuthError, match="email"):
        svc.create_user(me, "Ok User", "ok.user", "L1", "not-an-email")


def test_bootstrap_only_once(svc):
    with pytest.raises(AuthError, match="already exists"):
        svc.bootstrap_admin("Another", "another", "AnotherPass2026")


def test_audit_log(svc):
    svc.authenticate("r.singh", "nope", ip="10.0.0.1")
    svc.authenticate("r.singh", "AdminPass2026x", ip="10.0.0.1")
    events = svc.list_audit(_admin(svc))
    assert [e.event for e in events[:2]] == ["Signed in", "Sign-in failed"]
    assert events[0].ip_address == "10.0.0.1"
    assert svc.purge_old_audit() == 0


def test_no_plain_text_passwords_on_disk(tmp_path):
    settings = AuthSettings(csv_folder=tmp_path / "u")
    s = AuthService(CsvUserStore(settings.csv_folder), settings, load_roles())
    s.bootstrap_admin("Admin", "adm", "PlainTextCheck2026")
    _, temp = s.create_user(s.store.get("adm"), "Priya Sharma", "p.sharma", "L1")
    blob = "".join(p.read_text() for p in (tmp_path / "u").glob("*.csv"))
    assert "PlainTextCheck2026" not in blob and temp not in blob


# ------------------------------------------------------------------ Streamlit flow
pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

import src.dashboard_cache as dc  # noqa: E402
from tests.conftest import sign_in  # noqa: E402


@pytest.fixture()
def csv_data(monkeypatch, tmp_path):
    from src.backend_data_provider import BackendDataProvider
    from src.config import load_config
    from tests.test_csv_mode import SUMMARY_CSV
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    (tmp_path / "task_performance.csv").write_text(SUMMARY_CSV, encoding="utf-8")
    cfg = load_config(env_file="/nonexistent.env")
    monkeypatch.setattr(dc, "_config", cfg)
    monkeypatch.setattr(dc, "_provider", BackendDataProvider(cfg))
    dc.clear_cache()
    yield
    dc.clear_cache()


def test_app_starts_on_sign_in(csv_data):
    at = AppTest.from_file("../app.py", default_timeout=30)
    at.run()
    assert not at.exception
    assert [t.label for t in at.text_input] == ["Username", "Password"]
    assert not at.get("plotly_chart")          # no dashboard before sign-in


def test_sign_in_through_the_form(csv_data, auth_env):
    at = AppTest.from_file("../app.py", default_timeout=30)
    at.run()
    at.text_input[0].input(TEST_ADMIN)
    at.text_input[1].input("wrong-password")
    at.button[0].click().run()
    assert at.session_state["auth_banner"] == "invalid"
    at.text_input[0].input(TEST_ADMIN)
    at.text_input[1].input(TEST_ADMIN_PW)
    at.button[0].click().run()
    assert not at.exception, at.exception
    assert at.session_state["auth_user"] == TEST_ADMIN
    assert any(t.value == "Daily Operations Dashboard" for t in at.title)


def test_first_sign_in_shows_set_password(csv_data, auth_env):
    _, temp = auth_env.create_user(auth_env.store.get(TEST_ADMIN), "Priya Sharma", "p.sharma", "L1")
    at = AppTest.from_file("../app.py", default_timeout=30)
    at.run()
    at.text_input[0].input("p.sharma")
    at.text_input[1].input(temp)
    at.button[0].click().run()
    assert [t.label for t in at.text_input] == ["Temporary password", "New password",
                                                "Confirm new password"]
    at.text_input[0].input(temp)
    at.text_input[1].input(NEW_PW)
    at.text_input[2].input(NEW_PW)
    at.run()
    save = next(b for b in at.button if b.label == "Save and continue")
    save.click().run()
    assert not at.exception, at.exception
    assert at.session_state["auth_user"] == "p.sharma"


def _as_role(auth_env, role):
    auth_env.create_user(auth_env.store.get(TEST_ADMIN), f"{role} User", f"{role.lower()}.user", role)
    u = auth_env.store.get(f"{role.lower()}.user")
    u.must_change_password = False
    auth_env.store.save(u)
    return u.username


@pytest.mark.parametrize("role, page, allowed", [
    ("L1", "01_Overview", True),
    ("L1", "02_DB_Monitoring", True),
    ("L1", "04_Detailed_Data", True),
    ("L1", "06_Report_Breakdown", True),
    ("L1", "08_User_Management", False),
    ("L2", "04_Detailed_Data", True),
    ("L2", "08_User_Management", False),
    ("Automation", "07_System_Highlights", True),
    ("Admin", "08_User_Management", True),
])
def test_pages_check_the_role_on_the_server(csv_data, auth_env, role, page, allowed):
    username = _as_role(auth_env, role)
    at = AppTest.from_file(f"../views/{page}.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    denied = any("do not have access" in e.value for e in at.error)
    assert denied != allowed


def test_admin_user_management_page(csv_data, auth_env):
    at = AppTest.from_file("../views/08_User_Management.py", default_timeout=30)
    sign_in(at, auth_env)
    at.run()
    assert not at.exception, at.exception
    assert [t.label for t in at.tabs] == ["Users", "Roles & responsibilities", "Audit log"]
    assert any(b.label == "Add user" for b in at.button)


def test_l1_has_no_refetch_or_download(csv_data, auth_env):
    username = _as_role(auth_env, "L1")
    at = AppTest.from_file("../views/07_System_Highlights.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    assert not at.exception
    assert not any("Refetch" in b.label for b in at.button)
    assert [t.label for t in at.tabs] == ["Failed to fetch", "Not correct"]
    at = AppTest.from_file("../views/06_Report_Breakdown.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    # one page: headline numbers and the report table, no tab bar, no graphs
    assert not at.tabs
    assert [m.label for m in at.metric][:1] == ["Total"]
    assert not at.get("plotly_chart")
    assert any("class='rpt'" in m.value for m in at.markdown)
    assert not at.get("download_button")


def test_hidden_subtab_is_not_rendered(csv_data, auth_env, tmp_path, monkeypatch):
    from dataclasses import replace
    l1 = auth_env.roles["L1"]
    auth_env.roles["L1"] = replace(l1, permissions={**l1.permissions,
                                                    "report_breakdown.nodes": "none",
                                                    "report_breakdown.summary": "edit"})
    import src.auth.context as ctx
    monkeypatch.setattr(ctx, "load_roles", lambda extra_views=None: auth_env.roles)
    username = _as_role(auth_env, "L1")
    at = AppTest.from_file("../views/06_Report_Breakdown.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    assert not at.exception
    assert at.metric                                                   # numbers shown
    assert not any("class='rpt'" in m.value for m in at.markdown)      # report table hidden


def test_l2_can_download_where_allowed(csv_data, auth_env):
    username = _as_role(auth_env, "L2")
    at = AppTest.from_file("../views/06_Report_Breakdown.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    assert len(at.get("download_button")) == 1


def test_revoked_session_returns_to_sign_in(csv_data, auth_env):
    at = AppTest.from_file("../app.py", default_timeout=30)
    sign_in(at, auth_env)
    at.run()
    auth_env.sign_out_everywhere(auth_env.store.get(TEST_ADMIN), TEST_ADMIN)
    at.run()
    assert at.session_state["auth_banner"] == "ended"
    assert [t.label for t in at.text_input] == ["Username", "Password"]


def test_idle_timeout(csv_data, auth_env):
    at = AppTest.from_file("../app.py", default_timeout=30)
    sign_in(at, auth_env)
    at.session_state["auth_last_seen"] = time.time() - 16 * 60
    at.run()
    assert at.session_state["auth_banner"] == "idle"


def test_old_roles_file_with_removed_email_screen_still_loads(tmp_path):
    from src.auth.roles import load_roles
    from src.config import CONFIG_DIR
    text = (CONFIG_DIR / "roles.yaml").read_text(encoding="utf-8").replace(
        "      data_refresh.database: none   # Admin only by default; set to edit to allow",
        "      email_monitoring.emails: edit\n"
        "      data_refresh.database: none   # Admin only by default; set to edit to allow", 1)
    assert "email_monitoring" in text
    f = tmp_path / "roles.yaml"
    f.write_text(text, encoding="utf-8")
    roles = load_roles(f)
    assert "email_monitoring.emails" not in roles["L2"].permissions
