"""Sign-in and user management rules, shared by the DB and CSV stores.

* Wrong username and wrong password give the same message (no user enumeration).
* After max_failed_attempts failures the account is locked for lockout_minutes;
  an admin can unlock it sooner.
* New users and password resets get a temporary password, shown once, and must
  set their own password at the next sign-in.
* Changing a role, disabling, resetting a password or "sign out everywhere"
  bumps session_version, which ends that user's open sessions on their next click.
* Admins cannot change their own role or disable themselves, and the last
  enabled Admin cannot be removed.
* Each user has a role plus their own responsibilities: View / Action ticks per
  page sub-tab, pre-ticked from the role. Only the ticks that differ from the
  role are stored; role_of(user) gives the levels that apply to that person.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import timedelta
from enum import Enum

from src.auth.passwords import (dummy_verify, generate_temp_password, hash_password,
                                password_rules, verify_password)
from src.auth.roles import (ADMIN_ROLE, PageDef, Role, describe_overrides, effective_role,
                            normalize_overrides, page_defs)
from src.auth.settings import AuthSettings
from src.auth.store import AuditEvent, User, UserExistsError, UserStore, utcnow
from src.logger import get_logger

log = get_logger("auth")

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,49}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthError(Exception):
    """A rule was broken; the message is safe to show to the user."""


class LoginOutcome(str, Enum):
    OK = "ok"
    MUST_CHANGE_PASSWORD = "must_change_password"
    INVALID = "invalid"
    LOCKED = "locked"
    DISABLED = "disabled"   # shown to users as INVALID (no account-state leak)


@dataclass
class LoginResult:
    outcome: LoginOutcome
    user: User | None = None


def _clean_text(value: str, field: str, max_len: int) -> str:
    value = (value or "").strip()
    if len(value) > max_len:
        raise AuthError(f"{field} can be at most {max_len} characters.")
    if value[:1] in ("=", "+", "-", "@"):  # avoid spreadsheet formula injection in CSV exports
        raise AuthError(f"{field} cannot start with =, +, - or @.")
    return value


class AuthService:
    def __init__(self, store: UserStore, settings: AuthSettings, roles: dict[str, Role],
                 pages: dict[str, PageDef] | None = None):
        self.store = store
        self.settings = settings
        self.roles = roles
        self.pages = pages or page_defs()

    # ---------------------------------------------------------------- audit
    def audit(self, actor: str, event: str, target: str = "", details: str = "", ip: str = "") -> None:
        try:
            self.store.add_audit(AuditEvent(utcnow(), actor or "-", event, target, details, ip or ""))
        except Exception:  # auditing must never block sign-in; failure is logged
            log.exception("Could not write audit event '%s'", event)

    # ---------------------------------------------------------------- sign-in
    def authenticate(self, username: str, password: str, ip: str = "") -> LoginResult:
        key = (username or "").strip().lower()
        user = self.store.get(key) if key else None
        now = utcnow()
        if user is None:
            dummy_verify(password)
            self.audit(key or "-", "Sign-in failed", key, "Unknown username", ip)
            return LoginResult(LoginOutcome.INVALID)
        if user.is_locked(now):
            self.audit(key, "Sign-in blocked", key, "Account is locked", ip)
            return LoginResult(LoginOutcome.LOCKED, user)
        if not verify_password(password, user.password_hash):
            user.failed_attempts += 1
            details = f"Wrong password ({user.failed_attempts} of {self.settings.max_failed_attempts})"
            if user.failed_attempts >= self.settings.max_failed_attempts:
                user.locked_until = now + timedelta(minutes=self.settings.lockout_minutes)
                user.failed_attempts = 0
                self.store.save(user)
                self.audit(key, "Account locked", key,
                           f"{self.settings.max_failed_attempts} failed sign-ins", ip)
                return LoginResult(LoginOutcome.LOCKED, user)
            self.store.save(user)
            self.audit(key, "Sign-in failed", key, details, ip)
            return LoginResult(LoginOutcome.INVALID)
        if not user.enabled:
            self.audit(key, "Sign-in failed", key, "Account is disabled", ip)
            return LoginResult(LoginOutcome.DISABLED)
        if user.role not in self.roles:
            self.audit(key, "Sign-in failed", key, f"Role '{user.role}' no longer exists", ip)
            return LoginResult(LoginOutcome.DISABLED)
        user.failed_attempts, user.locked_until, user.last_sign_in = 0, None, now
        self.store.save(user)
        self.audit(key, "Signed in", key, "Password sign-in", ip)
        if user.must_change_password:
            return LoginResult(LoginOutcome.MUST_CHANGE_PASSWORD, user)
        return LoginResult(LoginOutcome.OK, user)

    def session_valid(self, username: str, session_version: int) -> User | None:
        """Re-checked on every page run: the user still exists, is enabled and not signed out."""
        user = self.store.get(username)
        if user is None or not user.enabled or user.session_version != session_version \
                or user.role not in self.roles:
            return None
        return user

    def role_of(self, user: User) -> Role:
        """The role with this user's own responsibility ticks applied."""
        return effective_role(self.roles[user.role], user.overrides, self.pages)

    def _overrides_for(self, role: str, responsibilities: dict[str, str] | None) -> dict[str, str]:
        """Ticks (sub-tab -> level) -> what to store: only the ticks that differ from the role."""
        if role == ADMIN_ROLE or not responsibilities:
            return {}
        return normalize_overrides(responsibilities, self.roles[role], self.pages)

    # ---------------------------------------------------------------- passwords
    def check_new_password(self, user: User, new: str, confirm: str) -> list:
        return password_rules(new, confirm, user.username, self.settings.password_min_length,
                              self.settings.password_max_length)

    def change_password(self, username: str, current: str, new: str, confirm: str, ip: str = "") -> User:
        user = self.store.get(username)
        if user is None or not verify_password(current, user.password_hash):
            self.audit(username, "Password change failed", username, "Current password was wrong", ip)
            raise AuthError("The current (temporary) password is not correct.")
        failed = [r.label for r in self.check_new_password(user, new, confirm) if not r.ok]
        if failed:
            raise AuthError("The new password does not meet the rules: " + "; ".join(failed) + ".")
        if verify_password(new, user.password_hash):
            raise AuthError("Choose a password different from the current one.")
        user.password_hash = hash_password(new)
        user.must_change_password = False
        user.session_version += 1  # sign out any other device
        user.updated_at = utcnow()
        self.store.save(user)
        self.audit(username, "Password changed", username, "Set by the user", ip)
        return user

    # ---------------------------------------------------------------- admin
    # action -> (page, sub-tab, level needed) in config/roles.yaml
    _ACTIONS = {
        "manage_users": ("user_management", "users", "edit"),
        "reset_passwords": ("user_management", "users", "edit"),
        "view_audit_log": ("user_management", "audit", "view"),
        "edit_roles": ("user_management", "roles", "edit"),
    }

    def _require(self, actor: User, action: str) -> None:
        page, sub, need = self._ACTIONS[action]
        role = self.role_of(actor) if actor.role in self.roles else None
        ok = role is not None and (role.can_edit(page, sub) if need == "edit" else role.can_view(page, sub))
        if not ok:
            self.audit(actor.username, "Permission denied", "", f"{page}.{sub}")
            raise AuthError("You do not have permission to do this.")

    def update_role_levels(self, actor: User, levels: dict[str, dict[str, str]], pages,
                           path=None, ip: str = "") -> list[str]:
        """Admin changes page / sub-tab levels. levels = {role: {key: level}} for every key.

        Writes config/roles.yaml and returns the list of changes (also audited).
        """
        from dataclasses import replace as dc_replace

        from src.auth.roles import (ADMIN_ROLE, LEVEL_LABELS, compact_permissions, permission_keys,
                                    save_roles)
        self._require(actor, "edit_roles")
        keys = permission_keys(pages)
        new_roles, changes = {}, []
        for rk, role in self.roles.items():
            if rk == ADMIN_ROLE or rk not in levels:
                new_roles[rk] = role
                continue
            want = levels[rk]
            for k in keys:
                page, _, sub = k.partition(".")
                old = role.level(page, sub or None)
                new = want.get(k, old)
                if sub and want.get(page, role.level(page)) == "none":
                    new = "none"            # a hidden page hides its sub-tabs
                if new != old:
                    changes.append(f"{rk}: {k} {LEVEL_LABELS[old]} → {LEVEL_LABELS[new]}")
            default = role.permissions.get("*", "none")
            new_roles[rk] = dc_replace(role, permissions=compact_permissions(want, pages, default))
        if not changes:
            return []
        save_roles(new_roles, pages, path)
        self.roles = new_roles
        for c in changes:
            self.audit(actor.username, "Role permission changed", "", c, ip)
        # Roles are re-read on every page run, so the new levels apply on everyone's next click.
        return changes

    def _enabled_admins(self) -> list[User]:
        return [u for u in self.store.list_users() if u.role == ADMIN_ROLE and u.enabled]

    def create_user(self, actor: User | None, full_name: str, username: str, role: str,
                    email: str = "", ip: str = "",
                    responsibilities: dict[str, str] | None = None) -> tuple[User, str]:
        """Returns the new user and the temporary password (show it once, never store it)."""
        if actor is not None:
            self._require(actor, "manage_users")
        key = (username or "").strip().lower()
        if not USERNAME_RE.match(key):
            raise AuthError("Username must be 2 to 50 characters: letters, digits, '.', '_' or '-'.")
        name = _clean_text(full_name, "Full name", 80)
        if not name:
            raise AuthError("Full name is required.")
        email = _clean_text(email, "Work email", 254)
        if email and not EMAIL_RE.match(email):
            raise AuthError("Work email does not look like an email address.")
        if role not in self.roles:
            raise AuthError(f"Unknown role '{role}'.")
        temp = generate_temp_password()
        now = utcnow()
        user = User(username=key, full_name=name, role=role, email=email, enabled=True,
                    must_change_password=True, password_hash=hash_password(temp),
                    created_at=now, updated_at=now)
        overrides = self._overrides_for(role, responsibilities)
        user.set_overrides(overrides)
        try:
            self.store.add(user)
        except UserExistsError as exc:
            raise AuthError(f"The username '{key}' is already taken.") from exc
        how = f"{len(overrides)} change(s) from the {role} defaults" if overrides else f"{role} defaults"
        self.audit(actor.username if actor else "setup", "User created", key, f"Role {role}, {how}", ip)
        for line in describe_overrides(overrides, self.roles[role], self.pages):
            self.audit(actor.username if actor else "setup", "Responsibility set", key, line, ip)
        return user, temp

    def bootstrap_admin(self, full_name: str, username: str, password: str, email: str = "") -> User:
        """First Admin, from the command line. Only allowed while no Admin exists."""
        if self._enabled_admins():
            raise AuthError("An Admin already exists. Use the Users & roles screen instead.")
        user, _ = self.create_user(None, full_name, username, ADMIN_ROLE, email)
        failed = [r.label for r in password_rules(password, password, user.username,
                                                  self.settings.password_min_length,
                                                  self.settings.password_max_length) if not r.ok]
        if failed:
            raise AuthError("Password does not meet the rules: " + "; ".join(failed))
        user.password_hash = hash_password(password)
        user.must_change_password = False
        self.store.save(user)
        self.audit("setup", "Admin created", user.username, "Command-line setup")
        return user

    def update_user(self, actor: User, username: str, *, full_name: str | None = None,
                    email: str | None = None, role: str | None = None, ip: str = "",
                    responsibilities: dict[str, str] | None = None) -> User:
        """responsibilities = the ticks (sub-tab -> level); None keeps them, or resets
        them to the new role's defaults when the role changes."""
        self._require(actor, "manage_users")
        user = self._get(username)
        changes = []
        if full_name is not None and full_name.strip() != user.full_name:
            user.full_name = _clean_text(full_name, "Full name", 80) or user.full_name
            changes.append("name")
        if email is not None and email.strip() != user.email:
            email = _clean_text(email, "Work email", 254)
            if email and not EMAIL_RE.match(email):
                raise AuthError("Work email does not look like an email address.")
            user.email = email
            changes.append("email")
        if role is not None and role != user.role:
            if role not in self.roles:
                raise AuthError(f"Unknown role '{role}'.")
            if user.username == actor.username:
                raise AuthError("You can't change your own role. Another admin has to do it.")
            if user.role == ADMIN_ROLE and len(self._enabled_admins()) <= 1:
                raise AuthError("This is the last Admin, so the role can't be changed.")
            self.audit(actor.username, "Role changed", user.username, f"{user.role} → {role}", ip)
            user.role = role
            user.session_version += 1
            if responsibilities is None:
                user.set_overrides({})          # a new role starts from its defaults
        if responsibilities is not None:
            new = self._overrides_for(user.role, responsibilities)
            if new != user.overrides:
                if user.username == actor.username:
                    raise AuthError("You can't change your own responsibilities. Another admin has to do it.")
                user.set_overrides(new)
                user.session_version += 1        # applies straight away
                lines = describe_overrides(new, self.roles[user.role], self.pages)
                self.audit(actor.username, "Responsibilities changed", user.username,
                           "; ".join(lines)[:480] if lines else f"Back to the {user.role} defaults", ip)
        if changes:
            self.audit(actor.username, "User updated", user.username, ", ".join(changes), ip)
        user.updated_at = utcnow()
        self.store.save(user)
        return user

    def set_enabled(self, actor: User, username: str, enabled: bool, ip: str = "") -> User:
        self._require(actor, "manage_users")
        user = self._get(username)
        if not enabled:
            if user.username == actor.username:
                raise AuthError("You can't disable yourself. Another admin has to do it.")
            if user.role == ADMIN_ROLE and len(self._enabled_admins()) <= 1:
                raise AuthError("This is the last Admin, so it can't be disabled.")
            user.session_version += 1
        user.enabled = enabled
        user.updated_at = utcnow()
        self.store.save(user)
        self.audit(actor.username, "Account enabled" if enabled else "Account disabled", user.username, "", ip)
        return user

    def unlock(self, actor: User, username: str, ip: str = "") -> User:
        self._require(actor, "reset_passwords")
        user = self._get(username)
        user.locked_until, user.failed_attempts = None, 0
        self.store.save(user)
        self.audit(actor.username, "Account unlocked", user.username, "", ip)
        return user

    def reset_password(self, actor: User, username: str, ip: str = "") -> str:
        """Returns a new temporary password (show it once)."""
        self._require(actor, "reset_passwords")
        user = self._get(username)
        temp = generate_temp_password()
        user.password_hash = hash_password(temp)
        user.must_change_password = True
        user.locked_until, user.failed_attempts = None, 0
        user.session_version += 1
        user.updated_at = utcnow()
        self.store.save(user)
        self.audit(actor.username, "Password reset", user.username, "Temporary password issued", ip)
        return temp

    def sign_out_everywhere(self, actor: User, username: str, ip: str = "") -> None:
        self._require(actor, "reset_passwords")
        user = self._get(username)
        user.session_version += 1
        self.store.save(user)
        self.audit(actor.username, "Signed out of all devices", user.username, "", ip)

    def list_audit(self, actor: User, limit: int = 500):
        self._require(actor, "view_audit_log")
        return self.store.list_audit(limit)

    def purge_old_audit(self) -> int:
        return self.store.purge_audit(utcnow() - timedelta(days=self.settings.audit_retention_days))

    def _get(self, username: str) -> User:
        user = self.store.get(username)
        if user is None:
            raise AuthError(f"User '{username}' was not found.")
        return user


__all__ = ["AuthService", "AuthError", "LoginOutcome", "LoginResult", "replace"]
