"""The code of the jobs the app runs on a schedule (Nokia Jobs).

To add a job:
  1. Write a function here and register it with @task("<task name>"). It gets a
     JobContext (configuration, the job's options, a logger) and returns a short
     message for the Nokia Jobs page. Raise an exception to mark the run Failed;
     the exception text becomes the message.
  2. Add the job to config/jobs.yaml with its schedule and `task: <task name>`.

The scheduler (src/job_runner.py) records every run; nothing else is needed.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from src.config import AppConfig

TASKS: dict[str, Callable[["JobContext"], str]] = {}


def task(name: str):
    """Register a job function under a task name (used by `task:` in config/jobs.yaml)."""
    def wrap(fn):
        if name in TASKS:
            raise ValueError(f"task '{name}' is registered twice")
        TASKS[name] = fn
        return fn
    return wrap


@dataclass
class JobContext:
    cfg: AppConfig
    job_id: str
    now: datetime                          # local wall-clock time the run started
    options: dict = field(default_factory=dict)
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("dod.jobs"))
    trigger: str = "schedule"              # schedule | Run now by <user>
    params: dict = field(default_factory=dict)   # what the user entered on Run now (From, To ...)
    result_dir: Path | None = None         # where a job saves result files for the page
    progress: Callable[[str], None] = lambda text: None   # what the run is doing now (shown live)


class JobFailed(Exception):
    """Raise to mark a run Failed with a readable message."""


# ------------------------------------------------------------------ built-in jobs
@task("nokia_reports_load")
def nokia_reports_load(ctx: JobContext) -> str:
    """Load the Nokia daily reports the way the dashboard does (CSV mode: read the
    CSV files; DB mode: query the DB when the refresh schedule says so, else use the
    saved CSV). options.force: true queries the DB every run (DB mode)."""
    from src.backend_data_provider import BackendDataProvider
    from src.data_provider import build_time_window
    from src.models import ConnectionStatus

    provider = BackendDataProvider(ctx.cfg)
    window = build_time_window(ctx.cfg.settings.timezone)
    data = provider.load_dashboard_data(window)
    if ctx.options.get("force") and ctx.cfg.settings.data_source_mode != "csv":
        ids = [q for q in ctx.cfg.queries if provider.cache_applies(q)]
        data = provider.refetch_queries(data, ids, force=True)
    enabled = [r for r in data.query_results.values()
               if not (r.status == ConnectionStatus.DISABLED and r.error_summary == "Query disabled")]
    failed = data.fetch_failed()
    if failed:
        names = "; ".join(f"{r.display_name}: {r.error_summary or 'not loaded'}" for r in failed)
        raise JobFailed(f"{len(failed)} of {len(enabled)} reports did not load. {names}")
    src = "CSV files" if ctx.cfg.settings.data_source_mode == "csv" else "database / saved CSV"
    rows = sum(r.row_count or 0 for r in enabled)
    return f"{len(enabled)} of {len(enabled)} reports loaded from {src} ({rows:,} rows)"


@task("report_history_prune")
def report_history_prune(ctx: JobContext) -> str:
    """Delete D-1 history day folders older than app.history_keep_days."""
    from src.daily_reports import history_root, prune_history
    root = history_root(ctx.cfg.settings)
    before = sum(1 for p in root.iterdir() if p.is_dir()) if root.is_dir() else 0
    prune_history(ctx.cfg.settings, ctx.now.date())
    after = sum(1 for p in root.iterdir() if p.is_dir()) if root.is_dir() else 0
    return (f"{before - after} old day folder(s) deleted, {after} kept "
            f"(keep {ctx.cfg.settings.history_keep_days} days)")


@task("job_runs_prune")
def job_runs_prune(ctx: JobContext) -> str:
    """Remove runs older than record.keep_days from the run record."""
    from src.job_runner import prune_record
    from src.jobs import load_jobs_config
    removed, kept = prune_record(ctx.cfg, load_jobs_config(), ctx.now)
    return f"{removed} old run(s) removed, {kept} kept"


@task("scheduler_heartbeat")
def scheduler_heartbeat(ctx: JobContext) -> str:
    """Does nothing but succeed: a Missed heartbeat means the app (and its scheduler) was down."""
    return "Scheduler is running"


@task("atom_nokia_recon")
def atom_nokia_recon(ctx: JobContext) -> str:
    """Atom vs Nokia reconciliation and FlowOne repush: runs scripts/atom_nokia_repush.py
    for the From / To picked on Nokia Jobs > Order Repush. Connection settings come
    from the environment. The script writes its four CSVs to reports/repush/; their
    paths are kept with the run (summary.json) for the page."""
    import json
    from src.repush_job import RepushFailed, run_repush, summary_text
    start, end = ctx.params.get("from"), ctx.params.get("to")
    if not start or not end:
        raise JobFailed("From and To are required; start it on Nokia Jobs > Order Repush")
    try:
        summary = run_repush(start, end, ctx.progress)
    except RepushFailed as exc:
        raise JobFailed(f"The repush script stopped: {exc}")
    if ctx.result_dir is not None:
        ctx.result_dir.mkdir(parents=True, exist_ok=True)
        (ctx.result_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary_text(summary)
