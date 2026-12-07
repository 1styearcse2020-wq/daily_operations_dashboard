"""Builds the process-wide AuthService (store + settings + roles)."""
from __future__ import annotations

import threading

from src.auth.roles import load_roles, page_defs
from src.auth.service import AuthService
from src.auth.settings import load_auth_settings
from src.auth.store import build_store

_lock = threading.Lock()
_service: AuthService | None = None


def build_auth_service(extra_views: set[str] | None = None) -> AuthService:
    from src.config import PROJECT_ROOT, _load_env_file
    _load_env_file(PROJECT_ROOT / ".env", override=False)
    settings = load_auth_settings()
    return AuthService(build_store(settings), settings, load_roles(extra_views=extra_views),
                       page_defs(_as_dict(extra_views)))


def _as_dict(extra_views) -> dict[str, str]:
    return extra_views if isinstance(extra_views, dict) else {k: k for k in (extra_views or ())}


def get_auth_service(extra_views: set[str] | None = None) -> AuthService:
    """Cached per process. Roles are re-read on each call so edits apply on refresh."""
    global _service
    with _lock:
        if _service is None:
            _service = build_auth_service(extra_views)
            try:
                _service.purge_old_audit()   # keep audit_retention_days of history
            except Exception:  # pragma: no cover - never block start-up on housekeeping
                pass
        else:
            _service.roles = load_roles(extra_views=extra_views)
            _service.pages = page_defs(_as_dict(extra_views))
        return _service


def reset_auth_service(service: AuthService | None = None) -> None:
    """Tests: replace or clear the cached service."""
    global _service
    with _lock:
        _service = service
