"""Starting users shipped in config/users_seed.csv (CSV user store)."""
from src.auth.manage import main as manage_main
from src.auth.roles import load_roles
from src.auth.service import AuthService, LoginOutcome
from src.auth.settings import AuthSettings, load_auth_settings
from src.auth.store import CsvUserStore, build_store, seed_csv_store

SEED_PW = "Start#Dash2026"   # starting password; each account must change it at first sign-in


def test_settings_point_to_the_seed():
    s = load_auth_settings()
    assert s.seed_file is not None and s.seed_file.is_file()
    assert s.csv_folder.name == "user_accounts"


def test_fresh_folder_gets_the_four_starting_users_and_they_can_sign_in(tmp_path):
    settings = AuthSettings(user_store="csv", csv_folder=tmp_path / "accounts")
    store = build_store(settings)
    users = {u.username: u.role for u in store.list_users()}
    assert users == {"admin": "Admin", "l1.user": "L1", "l2.user": "L2", "automation.user": "Automation"}
    svc = AuthService(store, settings, load_roles())
    for name in users:
        assert svc.authenticate(name, SEED_PW).outcome == LoginOutcome.MUST_CHANGE_PASSWORD
    assert svc.authenticate("admin", "wrong-password-1").outcome == LoginOutcome.INVALID


def test_existing_users_are_never_overwritten_but_reset_backs_them_up(tmp_path, monkeypatch):
    folder = tmp_path / "accounts"
    settings = AuthSettings(user_store="csv", csv_folder=folder)
    store = build_store(settings)
    u = store.get("admin")
    u.full_name = "Changed"
    store.save(u)
    build_store(settings)                                   # second start: kept
    assert CsvUserStore(folder).get("admin").full_name == "Changed"
    assert seed_csv_store(folder, settings.seed_file, force=True)
    assert CsvUserStore(folder).get("admin").full_name == "Dashboard Admin"
    backups = [p for p in tmp_path.iterdir() if p.name.startswith("accounts_backup_")]
    assert len(backups) == 1 and CsvUserStore(backups[0]).get("admin").full_name == "Changed"


def test_reset_users_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("USER_STORE_MODE", "csv")
    monkeypatch.setenv("USER_STORE_CSV_FOLDER", str(tmp_path / "accounts"))
    assert manage_main(["reset-users"]) == 0
    assert CsvUserStore(tmp_path / "accounts").get("l2.user").role == "L2"
    assert "reset" in capsys.readouterr().out
