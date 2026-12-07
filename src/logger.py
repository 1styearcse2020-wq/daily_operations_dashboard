"""Rotating file logging with secret redaction."""
from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

_CONFIGURED = False

_REDACT_PATTERNS = [
    re.compile(r"(?i)(password|passwd|pwd|secret|token|client_secret|authorization)(\s*[=:]\s*)([^\s,;'\"]+)"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"),
    # user/password@host style connect strings
    re.compile(r"([A-Za-z0-9_]+)/([^@\s]+)@"),
]


def redact(text: str) -> str:
    out = text
    out = _REDACT_PATTERNS[0].sub(r"\1\2***", out)
    out = _REDACT_PATTERNS[1].sub(r"\1***", out)
    out = _REDACT_PATTERNS[2].sub(r"\1/***@", out)
    return out


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - malformed log call
            return True
        record.msg = redact(msg)
        record.args = ()
        return True


def setup_logging(directory: str | Path = "logs", file_name: str = "dashboard.log",
                  level: str = "INFO", max_bytes: int = 5 * 1024 * 1024,
                  backup_count: int = 5) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    log_dir = Path(directory)
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-8s | %(threadName)s | %(name)s | %(message)s")
    file_handler = RotatingFileHandler(log_dir / file_name, maxBytes=max_bytes,
                                       backupCount=backup_count, encoding="utf-8")
    file_handler.setFormatter(fmt)
    file_handler.addFilter(RedactingFilter())
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.addFilter(RedactingFilter())
    root = logging.getLogger("dod")
    root.setLevel(level.upper())
    root.addHandler(file_handler)
    root.addHandler(console)
    root.propagate = False
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"dod.{name}")
