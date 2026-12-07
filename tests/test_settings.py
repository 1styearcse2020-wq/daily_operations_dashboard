"""Settings page (Admin only): pages shown in the left navigation."""
import pytest

from src.app_settings import AppSettings, load_settings, parse_settings, save_settings, settings_file
from src.config import ConfigError

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.test_ui_smoke import csv_provider  # noqa: E402,F401  (fixture)

SETTINGS = "views/09_Settings.py"


# ------------------------------------------------------------------ storage
def test_defaults_show_every_page():
    s = load_settings()
    assert not settings_file().exists()
    assert s.shows("overview") and s.shows("user_management") and s.shows("settings")


def test_save_and_load_round_trip():
    save_settings(AppSettings(frozenset({"detailed_data", "source_health"})))
    s = load_settings()
    assert s.hidden_pages == {"detailed_data", "source_health"}
    assert not s.shows("detailed_data") and s.shows("overview")
    assert "hidden_pages" in settings_file().read_text(encoding="utf-8")


def test_settings_page_can_never_be_hidden():
    assert parse_settings({"navigation": {"hidden_pages": ["settings", "overview"]}}).hidden_pages == {"overview"}
    save_settings(AppSettings(frozenset({"settings"})))
    assert load_settings().shows("settings")


def test_bad_file_is_a_clear_error():
    with pytest.raises(ConfigError):
        parse_settings({"navigation": {"hidden_pages": {"a": 1}}})


def test_saving_a_setting_does_not_reload_the_data(monkeypatch, tmp_path):
    import src.config as config
    import src.dashboard_cache as dc
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    before = dc._config_files_stamp()
    (tmp_path / "app_settings.yaml").write_text("navigation: {hidden_pages: [overview]}\n")
    assert dc._config_files_stamp() == before


# ------------------------------------------------------------------ app
def _app(username=None, page=None):
    from src.auth.context import get_auth_service
    from tests.conftest import TEST_ADMIN, sign_in
    at = AppTest.from_file("../app.py", default_timeout=30)
    sign_in(at, get_auth_service(), username or TEST_ADMIN)
    at.run()
    if page:
        at.switch_page(page)
        at.run()
    return at


def _l1_user():
    from src.auth.context import get_auth_service
    svc = get_auth_service()
    user, _ = svc.create_user(svc.store.get("test.admin"), "Priya Sharma", "p.sharma", "L1")
    return user.username


def test_admin_opens_settings_and_hides_a_page(csv_provider):
    at = _app(page=SETTINGS)
    assert not at.exception, at.exception
    assert any(t.value == "Settings" for t in at.title)
    toggles = {t.key.rsplit("-", 1)[0].removeprefix("nav-show-"): t for t in at.toggle}
    assert toggles["settings"].disabled and toggles["settings"].value
    assert not toggles["detailed_data"].disabled

    toggles["detailed_data"].set_value(False).run()
    assert not at.exception, at.exception
    assert any("Unsaved change" in m.value for m in at.markdown)
    next(b for b in at.button if b.key == "nav-save").click().run()
    assert not at.exception, at.exception
    assert load_settings().hidden_pages == {"detailed_data"}

    from src.auth.context import get_auth_service
    events = [e.event for e in get_auth_service().list_audit(get_auth_service().store.get("test.admin"))]
    assert "Changed left navigation" in events


def test_non_admin_cannot_open_settings(csv_provider):
    from src.auth.context import get_auth_service
    from tests.conftest import sign_in
    at = AppTest.from_file("../views/09_Settings.py", default_timeout=30)
    sign_in(at, get_auth_service(), _l1_user())
    at.run()
    assert any("Only admins" in e.value for e in at.error)
    assert not at.toggle


@pytest.mark.parametrize("hidden", [{"system_highlights"}, {"overview"},
                                    {"overview", "db_monitoring", "detailed_data", "source_health",
                                     "report_breakdown", "system_highlights", "user_management",
                                     "nokia_dashboards"}])
def test_app_runs_with_pages_hidden(csv_provider, hidden):
    save_settings(AppSettings(frozenset(hidden)))
    at = _app()
    assert not at.exception, at.exception
    if "system_highlights" in hidden:     # header button hidden with the page
        assert not any("System Highlights" in str(getattr(p, "label", "")) for p in at.get("page_link"))


def test_hidden_page_cannot_be_opened(csv_provider):
    save_settings(AppSettings(frozenset({"detailed_data"})))
    at = _app()
    try:
        at.switch_page("views/04_Detailed_Data.py")
        at.run()
    except Exception:
        return                                  # not registered with st.navigation: refused
    assert not any(t.value == "Detailed Data" for t in at.title)


def test_role_with_every_page_hidden_gets_a_message(csv_provider):
    save_settings(AppSettings(frozenset({"overview", "db_monitoring", "detailed_data", "source_health",
                                         "report_breakdown", "system_highlights", "nokia_dashboards",
                                         "nokia_live", "nokia_jobs", "nokia_jobs_v2", "order_status"})))
    at = _app(_l1_user())
    assert not at.exception, at.exception
    assert any("has no screens" in e.value for e in at.error)


def test_missing_setting_falls_back_to_its_default():
    """An AppSettings made by older code (still in memory after an update) lacks new fields."""
    from types import SimpleNamespace
    from src.config import setting
    old = SimpleNamespace(timezone="Asia/Kolkata")
    assert setting(old, "fetch_wait_seconds") == 45 and setting(old, "refresh_retry_seconds") == 900
    assert setting(old, "timezone") == "Asia/Kolkata"


def test_config_made_by_old_code_is_rebuilt(monkeypatch):
    from dataclasses import dataclass
    import src.dashboard_cache as dc

    @dataclass(frozen=True)
    class OldSettings:                     # an AppSettings class from before an update
        timezone: str = "Asia/Kolkata"

    cfg = dc.get_config()
    monkeypatch.setattr(dc, "_config", type(cfg)(OldSettings(), cfg.databases, cfg.queries))
    assert type(dc.get_config().settings).__name__ == "AppSettings"
    assert dc.get_config().settings.fetch_wait_seconds == 45
