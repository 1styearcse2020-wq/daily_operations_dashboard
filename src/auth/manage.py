"""Command-line setup for users.

    python -m src.auth.manage create-admin      first Admin (prompts; password is not echoed)
    python -m src.auth.manage list-users        usernames, roles and status (no hashes)
    python -m src.auth.manage init-db           create the user tables (USER_STORE_MODE=db)
    python -m src.auth.manage reset-users       CSV store: back to the starting users in
                                                config/users_seed.csv (old files are kept
                                                as data/user_accounts_backup_<time>)

Uses the same store as the app (USER_STORE_MODE in .env).
"""
from __future__ import annotations

import argparse
import getpass
import sys

from src.auth.context import build_auth_service
from src.auth.service import AuthError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.auth.manage")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ca = sub.add_parser("create-admin", help="create the first Admin")
    ca.add_argument("--username")
    ca.add_argument("--name")
    ca.add_argument("--email", default="")
    sub.add_parser("list-users")
    sub.add_parser("init-db")
    sub.add_parser("reset-users")
    args = parser.parse_args(argv)

    if args.cmd == "reset-users":
        from src.auth.settings import load_auth_settings
        from src.auth.store import seed_csv_store
        settings = load_auth_settings()
        if settings.user_store != "csv":
            print("reset-users only works with USER_STORE_MODE=csv.", file=sys.stderr)
            return 1
        if not seed_csv_store(settings.csv_folder, settings.seed_file, force=True):
            print("No seed file found (auth.seed_users_file in config/auth.yaml).", file=sys.stderr)
            return 1
        print(f"Users reset to the starting accounts in {settings.csv_folder}. Restart the app.")
        return 0

    service = build_auth_service()
    if args.cmd == "init-db":
        print(f"User store ready ({service.settings.user_store}).")
        return 0
    if args.cmd == "list-users":
        for u in service.store.list_users():
            print(f"{u.username:<20} {u.role:<12} {u.status():<18} {u.full_name}")
        return 0
    username = args.username or input("Username: ").strip()
    name = args.name or input("Full name: ").strip()
    pw = getpass.getpass("Password (12-50 characters, a letter and a number): ")
    if pw != getpass.getpass("Confirm password: "):
        print("Passwords do not match.", file=sys.stderr)
        return 1
    try:
        user = service.bootstrap_admin(name, username, pw, args.email)
    except AuthError as exc:
        print(f"Not created: {exc}", file=sys.stderr)
        return 1
    print(f"Admin '{user.username}' created. Sign in at the dashboard.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
