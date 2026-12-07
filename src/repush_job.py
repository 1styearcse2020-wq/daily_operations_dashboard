"""Runs the Atom vs Nokia reconciliation and FlowOne repush script for the dashboard.

The script is scripts/atom_nokia_repush.py. It reads database and FlowOne connection
settings from the project's .env/environment; its reconciliation and push behavior is
unchanged. Start and End come from the date and time pickers on Nokia Jobs > Order Repush,
and REPORT_DIR is <app>/reports/repush/.

This module does not change what the script does. It calls the script's main() with
the From / To the user picked, listens to the script's own log lines to show what it
is doing now, and afterwards finds the four CSVs the script wrote to REPORT_DIR so the
page can show them.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Callable

import pandas as pd

ORACLE_FMT = "%d-%b-%y %I:%M:%S %p"      # the script's format, e.g. 17-NOV-26 01:00:00 PM

# key -> (file name start used by the script's create_csv_reports, title on the page)
RESULT_FILES = {
    "atom": ("atom_orders", "Atom orders"),
    "missing": ("missing_orders", "Missing in Nokia"),
    "success": ("repush_success_orders", "Repushed successfully"),
    "audit": ("repush_full_audit", "Full audit"),
}


class RepushFailed(Exception):
    """The script logged a critical error (its main() catches it and carries on)."""


def to_oracle_time(dt: datetime) -> str:
    return dt.strftime(ORACLE_FMT).upper()


def validate_range(start: datetime, end: datetime) -> list[str]:
    """The script's own check: End cannot be earlier than Start."""
    if end < start:
        return ["End Date cannot be earlier than Start Date."]
    return []


def _script():
    """The script module (imported on first use: it needs cx_Oracle)."""
    from scripts import atom_nokia_repush
    return atom_nokia_repush


class _Listen(logging.Handler):
    """Keeps the script's log records; turns the main steps into a live status."""

    def __init__(self, progress: Callable[[str], None]):
        super().__init__(level=logging.INFO)
        self.progress = progress
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        try:
            msg, args = str(record.msg), record.args or ()
            if msg.startswith("Fetching distinct Nokia-bound orders"):
                self.progress("Fetching Nokia-bound orders from Atom")
            elif msg.startswith("Querying Nokia DB batch"):
                self.progress(f"Checking orders in Nokia: batch {args[0]} of {args[1]}")
            elif msg.startswith("--- Processing missing order"):
                self.progress(f"Repushing missing orders: {args[0]} of {args[1]} ({args[2]})")
            elif msg.startswith("Writing Atom orders CSV"):
                self.progress("Writing the CSV reports")
        except Exception:
            pass


def _rows(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    except (pd.errors.EmptyDataError, FileNotFoundError):
        return pd.DataFrame()


def run_repush(start_dt: str, end_dt: str, progress: Callable[[str], None] = lambda t: None) -> dict:
    """Run the script for Start / End (format 17-NOV-26 01:00:00 PM). Returns a summary:
    mode, from, to, total_atom, found_in_nokia, missing, repushed, breakdown, files
    (key -> path of the CSV the script wrote). Raises RepushFailed on a critical error."""
    script = _script()
    report_dir = Path(script.REPORT_DIR)
    before = set(os.listdir(report_dir)) if report_dir.is_dir() else set()
    listen = _Listen(progress)
    old_level = script.logger.level
    script.logger.addHandler(listen)
    if script.logger.getEffectiveLevel() > logging.INFO:
        script.logger.setLevel(logging.INFO)    # the script logs at INFO (its basicConfig)
    try:
        script.main(start_dt, end_dt)
    finally:
        script.logger.removeHandler(listen)
        script.logger.setLevel(old_level)

    for r in listen.records:
        if r.levelno >= logging.ERROR and str(r.msg).startswith("Critical error"):
            exc = r.exc_info[1] if r.exc_info else None
            raise RepushFailed(f"{type(exc).__name__}: {exc}" if exc else r.getMessage())

    new = sorted(set(os.listdir(report_dir)) - before) if report_dir.is_dir() else []
    files: dict[str, str] = {}
    atom = [n for n in new if n.startswith("atom_orders_") and n.endswith(".csv")]
    if atom:
        stamp = atom[-1][len("atom_orders_"):-len(".csv")]
        for key, (prefix, _) in RESULT_FILES.items():
            f = report_dir / f"{prefix}_{stamp}.csv"
            if f.is_file():
                files[key] = str(f.resolve())
    data = {k: _rows(Path(p)) for k, p in files.items()}
    audit = data.get("audit", pd.DataFrame())
    total = len(data.get("atom", pd.DataFrame()))
    missing = len(data.get("missing", pd.DataFrame()))
    return {
        "mode": "DRY_RUN (API Not Called)" if script.DRY_RUN else "LIVE PUSH",
        "from": start_dt, "to": end_dt,
        "total_atom": total, "found_in_nokia": total - missing, "missing": missing,
        "repushed": len(data.get("success", pd.DataFrame())),
        "breakdown": ({str(k): int(v) for k, v in audit["PUSH_STATUS"].value_counts().items()}
                      if "PUSH_STATUS" in audit.columns and not audit.empty else {}),
        "files": files,
        "note": "" if files else "No orders found in Atom DB for the given time range.",
    }


def summary_text(summary: dict) -> str:
    if not summary.get("files"):
        return f"No orders found in Atom DB for {summary['from']} to {summary['to']}."
    text = (f"{summary['mode']}: {summary['total_atom']:,} Atom orders, {summary['missing']:,} missing "
            f"in Nokia, {summary['repushed']:,} repushed")
    if summary.get("breakdown"):
        text += " (" + ", ".join(f"{k} {v}" for k, v in summary["breakdown"].items()) + ")"
    return text + f". Range {summary['from']} to {summary['to']}."


def result_path(path: str) -> Path:
    """A CSV path from a run's summary; if the app folder moved, look in REPORT_DIR."""
    p = Path(path)
    if p.is_file():
        return p
    from src.config import PROJECT_ROOT
    return PROJECT_ROOT / "reports" / "repush" / p.name
