import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import time  # noqa: E402

import pytest  # noqa: E402

TEST_ADMIN = "test.admin"
TEST_ADMIN_PW = "AdminTestPass2026"


@pytest.fixture(autouse=True)
def history_env(tmp_path, monkeypatch):
    """D-1 snapshots go to a temp folder, never into the project's data/ folder."""
    monkeypatch.setenv("HISTORY_FOLDER", str(tmp_path / "history"))
    monkeypatch.setenv("PREVIOUS_DAY_FOLDER", str(tmp_path / "previous"))
    # Ticket reports: daily category counts are saved in a temp folder too
    monkeypatch.setenv("TICKET_HISTORY_FOLDER", str(tmp_path / "ticket_history"))


@pytest.fixture(autouse=True)
def no_job_scheduler(monkeypatch):
    """App tests never start the in-app job scheduler (tests/test_jobs.py drives it directly)."""
    monkeypatch.setenv("JOBS_SCHEDULER", "off")


@pytest.fixture(autouse=True)
def app_settings_env(tmp_path, monkeypatch):
    """Admin settings (Settings page) go to a temp file, never config/app_settings.yaml."""
    monkeypatch.setenv("APP_SETTINGS_FILE", str(tmp_path / "app_settings.yaml"))


@pytest.fixture(autouse=True)
def data_env(tmp_path, monkeypatch):
    """The CSV folder is a temp copy of sample_data/, so DB-mode tests that write the
    CSV cache never touch the project's data/ folder."""
    import shutil
    folder = tmp_path / "data"
    shutil.copytree(ROOT / "sample_data", folder, ignore=shutil.ignore_patterns("previous", ".refresh"))
    monkeypatch.setenv("CSV_DATA_FOLDER", str(folder))
    yield folder
    for project_folder in ("data", "sample_data"):     # tests must never write there
        assert not (ROOT / project_folder / ".refresh").exists(), project_folder


@pytest.fixture(autouse=True)
def auth_env(tmp_path, monkeypatch):
    """Every test gets its own CSV user store with one Admin; hashing is made fast."""
    import src.auth.passwords as pw
    from src.auth.context import reset_auth_service
    from src.auth.roles import load_roles
    from src.auth.service import AuthService
    from src.auth.settings import AuthSettings
    from src.auth.store import CsvUserStore

    monkeypatch.setattr(pw, "ITERATIONS", 1_000)
    monkeypatch.delenv("USER_STORE_MODE", raising=False)
    settings = AuthSettings(user_store="csv", csv_folder=tmp_path / "users")
    service = AuthService(CsvUserStore(settings.csv_folder), settings, load_roles())
    service.bootstrap_admin("Test Admin", TEST_ADMIN, TEST_ADMIN_PW)
    reset_auth_service(service)
    yield service
    reset_auth_service(None)


def sign_in(at, service, username: str = TEST_ADMIN):
    """Put a signed-in session into an AppTest before at.run()."""
    user = service.store.get(username)
    at.session_state["auth_user"] = user.username
    at.session_state["auth_version"] = user.session_version
    at.session_state["auth_last_seen"] = time.time()
    return at
