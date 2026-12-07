"""Exception types and user-safe error summaries.

Technical details (full exception text, tracebacks) go to the log file only.
User-facing summaries never include hosts, DSNs, usernames, passwords or tokens.
"""
from __future__ import annotations

import re


class BackendError(Exception):
    """Base class for backend errors with a user-safe summary."""

    def __init__(self, summary: str, *, technical: str | None = None):
        super().__init__(summary)
        self.summary = summary
        self.technical = technical or summary


class MissingConfigurationError(BackendError):
    pass


class DriverNotInstalledError(BackendError):
    pass


_KNOWN_CODES = {
    "ORA-01017": "Invalid username or password",
    "ORA-28000": "Database account is locked",
    "ORA-28001": "Database password has expired",
    "ORA-00942": "Table or view does not exist, or no SELECT privilege",
    "ORA-01031": "Insufficient privileges",
    "ORA-12541": "No listener at the configured address",
    "ORA-12514": "Service name is not known to the listener",
    "ORA-12170": "Connection timed out",
    "ORA-03113": "Connection lost to the database",
    "ORA-03135": "Connection lost to the database",
    "ORA-00904": "Invalid column name in query configuration",
    "ORA-01013": "Query cancelled (timeout)",
    "ORA-01036": "Bind variable mismatch",
    "DPY-6005": "Cannot connect to the database (network/listener)",
    "DPY-6000": "Cannot connect: listener refused connection",
    "DPY-4011": "Database connection closed unexpectedly",
    "DPY-4024": "Query exceeded the configured timeout",
    "DPY-3010": "Database version not supported in thin mode (thick mode required)",
    "DPI-1047": "Oracle Client libraries not found (thick mode)",
}

_CODE_RE = re.compile(r"\b(ORA-\d{5}|DPY-\d{4}|DPI-\d{4})\b")


def sanitize_error(exc: BaseException) -> str:
    """Return a short, safe summary for display."""
    if isinstance(exc, BackendError):
        return exc.summary
    text = str(exc)
    match = _CODE_RE.search(text)
    if match:
        code = match.group(1)
        return f"{code}: {_KNOWN_CODES.get(code, 'Database error')} (details in log)"
    name = type(exc).__name__
    if "Timeout" in name or "timed out" in text.lower():
        return "Operation timed out (details in log)"
    if "OperationalError" in name or "InterfaceError" in name:
        return "Database connection error (details in log)"
    if "ProgrammingError" in name or "DatabaseError" in name:
        return "Database query error (details in log)"
    return f"{name} (details in log)"
