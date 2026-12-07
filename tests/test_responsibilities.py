"""Per-user responsibilities: View / Action ticks per page sub-tab on top of the role."""
import pytest
from sqlalchemy import create_engine, inspect, text
from streamlit.testing.v1 import AppTest

from src.auth.roles import (EDIT, NONE, PAGES, VIEW, effective_role, levels_from_ticks, load_roles,
                            normalize_overrides, role_subtab_levels)
from src.auth.service import AuthError, AuthService
from src.auth.settings import AuthSettings
from src.auth.store import CsvUserStore, DbUserStore, User
from tests.conftest import sign_in
from tests.test_auth import csv_data  # noqa: F401  (fixture)

ROLES = load_roles()


def test_role_defaults_follow_roles_yaml():
    l1 = role_subtab_levels(ROLES["L1"], PAGES)
    assert l1["report_breakdown.nodes"] == VIEW and l1["data_refresh.refresh"] == EDIT
    assert l1["data_refresh.force"] == NONE and l1["user_management.users"] == NONE
    l2 = role_subtab_levels(ROLES["L2"], PAGES)
    assert l2["report_breakdown.nodes"] == EDIT and l2["system_highlights.failed"] == EDIT


def test_overrides_keep_only_real_changes():
    l1 = ROLES["L1"]
    ticks = role_subtab_levels(l1, PAGES)
    assert normalize_overrides(ticks, l1, PAGES) == {}
    ticks["report_breakdown.nodes"] = EDIT        # actionable: kept
    ticks["overview.kpis"] = EDIT                 # no Action on this sub-tab: becomes View = default
    ticks["bogus.key"] = EDIT                     # unknown: dropped
    assert normalize_overrides(ticks, l1, PAGES) == {"report_breakdown.nodes": EDIT}


def test_effective_role_applies_ticks():
    l2 = ROLES["L2"]
    hide = {f"report_breakdown.{s}": NONE for s in PAGES["report_breakdown"].subtabs}
    r = effective_role(l2, {**hide, "detailed_data.raw": VIEW}, PAGES)
    assert not r.can_view_any("report_breakdown", PAGES)        # whole page leaves the side panel
    assert r.can_view("detailed_data", "raw") and not r.can_edit("detailed_data", "raw")
    assert r.can_edit("detailed_data", "records")              # untouched default
    l1 = effective_role(ROLES["L1"], {"report_breakdown.nodes": EDIT}, PAGES)
    assert l1.can_edit("report_breakdown", "nodes")
    assert effective_role(ROLES["Admin"], hide, PAGES) is ROLES["Admin"]   # Admin can't be cut


def test_levels_from_ticks_sets_page_to_highest_subtab():
    ticks = {f"report_breakdown.{s}": NONE for s in PAGES["report_breakdown"].subtabs}
    ticks["report_breakdown.summary"] = VIEW
    out = levels_from_ticks(ticks, {"report_breakdown": PAGES["report_breakdown"]})
    assert out["report_breakdown"] == VIEW


# ------------------------------------------------------------------ stores
def test_csv_store_round_trip_and_old_files(tmp_path):
    store = CsvUserStore(tmp_path)
    u = User("p.sharma", "Priya Sharma", "L1")
    u.set_overrides({"report_breakdown.nodes": EDIT})
    store.add(u)
    assert store.get("p.sharma").overrides == {"report_breakdown.nodes": EDIT}
    # a users.csv written before this column existed still loads
    old = tmp_path / "old"
    old.mkdir()
    (old / "users.csv").write_text("username,full_name,role,enabled\nx.y,X Y,L1,1\n", encoding="utf-8")
    assert CsvUserStore(old).get("x.y").overrides == {}


def test_db_store_round_trip_and_adds_missing_column(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'u.db'}")
    with eng.begin() as c:   # a table from before responsibilities existed
        c.execute(text("CREATE TABLE dod_users (username VARCHAR(50) PRIMARY KEY, full_name VARCHAR(80) "
                       "NOT NULL, email VARCHAR(254), user_role VARCHAR(30) NOT NULL, enabled INTEGER NOT NULL, "
                       "must_change_password INTEGER NOT NULL, password_hash VARCHAR(255) NOT NULL, "
                       "failed_attempts INTEGER NOT NULL, locked_until DATETIME, last_sign_in DATETIME, "
                       "session_version INTEGER NOT NULL, created_at DATETIME, updated_at DATETIME)"))
    store = DbUserStore(eng, "DOD_")
    assert "responsibilities" in {c["name"] for c in inspect(eng).get_columns("dod_users")}
    u = User("a.verma", "Amit Verma", "L2", password_hash="x")
    u.set_overrides({"detailed_data.raw": VIEW})
    store.add(u)
    assert store.get("a.verma").overrides == {"detailed_data.raw": VIEW}


# ------------------------------------------------------------------ service
@pytest.fixture(params=["csv", "db"])
def svc(request, tmp_path):
    settings = AuthSettings(user_store=request.param, csv_folder=tmp_path / "u")
    store = CsvUserStore(settings.csv_folder) if request.param == "csv" else \
        DbUserStore(create_engine(f"sqlite:///{tmp_path / 'users.db'}"), "DOD_")
    s = AuthService(store, settings, load_roles())
    s.bootstrap_admin("Rajvinder Singh", "r.singh", "AdminPass2026x")
    return s


def test_create_user_stores_only_the_changes(svc):
    admin = svc.store.get("r.singh")
    ticks = role_subtab_levels(svc.roles["L2"], svc.pages)
    ticks["report_breakdown.nodes"] = NONE
    user, _ = svc.create_user(admin, "Amit Verma", "a.verma", "L2", responsibilities=ticks)
    assert svc.store.get("a.verma").overrides == {"report_breakdown.nodes": NONE}
    role = svc.role_of(svc.store.get("a.verma"))
    assert role.can_view_any("report_breakdown", svc.pages)       # Headline numbers still ticked
    assert not role.can_view("report_breakdown", "nodes")
    events = [e.event for e in svc.store.list_audit()]
    assert "Responsibility set" in events


def test_update_responsibilities_signs_out_and_audits(svc):
    admin = svc.store.get("r.singh")
    svc.create_user(admin, "Priya Sharma", "p.sharma", "L1")
    before = svc.store.get("p.sharma").session_version
    ticks = role_subtab_levels(svc.roles["L1"], svc.pages)
    ticks["detailed_data.records"] = EDIT
    svc.update_user(admin, "p.sharma", responsibilities=ticks)
    u = svc.store.get("p.sharma")
    assert u.overrides == {"detailed_data.records": EDIT} and u.session_version == before + 1
    assert svc.role_of(u).can_edit("detailed_data", "records")
    assert any(e.event == "Responsibilities changed" for e in svc.store.list_audit())
    # same ticks again: nothing changes
    svc.update_user(admin, "p.sharma", responsibilities=ticks)
    assert svc.store.get("p.sharma").session_version == before + 1
    # a new role without ticks starts from that role's defaults
    svc.update_user(admin, "p.sharma", role="L2")
    assert svc.store.get("p.sharma").overrides == {}


def test_admin_cannot_change_own_ticks_and_admin_keeps_everything(svc):
    admin = svc.store.get("r.singh")
    ticks = {k: NONE for k in role_subtab_levels(svc.roles["Admin"], svc.pages)}
    svc.update_user(admin, "r.singh", responsibilities=ticks)      # ignored for an Admin
    assert svc.store.get("r.singh").overrides == {}
    svc.create_user(admin, "Neha Gupta", "n.gupta", "Automation")
    n = svc.store.get("n.gupta")
    ticks = role_subtab_levels(svc.roles["Automation"], svc.pages)
    ticks["detailed_data.raw"] = NONE
    with pytest.raises(AuthError, match="permission"):
        svc.update_user(n, "n.gupta", responsibilities=ticks)       # no permission anyway
    assert svc.store.get("n.gupta").overrides == {}


# ------------------------------------------------------------------ pages use the person's ticks
def _user(auth_env, role, overrides):
    admin = auth_env.store.get("test.admin")
    ticks = role_subtab_levels(auth_env.roles[role], auth_env.pages)
    ticks.update(overrides)
    auth_env.create_user(admin, f"{role} Person", "some.person", role, responsibilities=ticks)
    u = auth_env.store.get("some.person")
    u.must_change_password = False
    auth_env.store.save(u)
    return u.username


def test_l1_with_action_ticked_gets_the_download(csv_data, auth_env):
    username = _user(auth_env, "L1", {"report_breakdown.nodes": EDIT})
    at = AppTest.from_file("../views/06_Report_Breakdown.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    assert not at.exception
    assert len(at.get("download_button")) == 1


def test_l2_with_page_unticked_cannot_open_it(csv_data, auth_env):
    username = _user(auth_env, "L2", {f"report_breakdown.{s}": NONE
                                      for s in PAGES["report_breakdown"].subtabs})
    at = AppTest.from_file("../views/06_Report_Breakdown.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    assert any("do not have access" in e.value for e in at.error)


def test_l2_with_one_tab_unticked_does_not_see_it(csv_data, auth_env):
    username = _user(auth_env, "L2", {"report_breakdown.nodes": NONE})
    at = AppTest.from_file("../views/06_Report_Breakdown.py", default_timeout=30)
    sign_in(at, auth_env, username)
    at.run()
    assert not at.exception
    assert at.metric                                                   # numbers shown
    assert not any("class='rpt'" in m.value for m in at.markdown)      # report table hidden


def test_user_management_shows_ticks(csv_data, auth_env):
    _user(auth_env, "L2", {"report_breakdown.nodes": NONE})
    at = AppTest.from_file("../views/08_User_Management.py", default_timeout=30)
    sign_in(at, auth_env)
    at.run()
    assert not at.exception, at.exception
    html = " ".join(m.value for m in at.markdown)
    assert "Custom · 1 change" in html and "Admin defaults" in html
    assert any(b.label == "Save defaults" for b in at.button)


def test_saving_role_defaults_unchanged_is_a_no_op_and_one_tick_saves(tmp_path):
    import shutil

    from src.auth.roles import ROLES_FILE, levels_from_ticks
    path = tmp_path / "roles.yaml"
    shutil.copy(ROLES_FILE, path)
    settings = AuthSettings(user_store="csv", csv_folder=tmp_path / "u")
    s = AuthService(CsvUserStore(settings.csv_folder), settings, load_roles(path))
    admin = s.bootstrap_admin("Rajvinder Singh", "r.singh", "AdminPass2026x")
    same = {rk: levels_from_ticks(role_subtab_levels(r, s.pages), s.pages, r)
            for rk, r in s.roles.items() if rk != "Admin"}
    assert s.update_role_levels(admin, same, s.pages, path) == []
    ticks = role_subtab_levels(s.roles["L1"], s.pages)
    ticks["report_breakdown.nodes"] = EDIT
    same["L1"] = levels_from_ticks(ticks, s.pages, s.roles["L1"])
    changes = s.update_role_levels(admin, same, s.pages, path)
    assert changes == ["L1: report_breakdown.nodes View only → View & edit"]
    assert load_roles(path)["L1"].can_edit("report_breakdown", "nodes")
