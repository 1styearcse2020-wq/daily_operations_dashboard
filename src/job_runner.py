"""In-app job scheduler (Nokia Jobs).

Started by app.py when the app starts (one background thread per app process).
Every scheduler.poll_seconds it:
  * runs each enabled job whose cron start is due (at most grace_minutes late;
    a start missed while the app was down is not run late, the page shows it as
    Missed), and each job someone asked for with Run now;
  * records every run in the run record (config/jobs.yaml: record.file):
    a marker file while the job runs, then one CSV row with start, end, status,
    message and what started it.

Only one process runs jobs: the first one takes <record folder>/.jobs/runner.lock
and keeps its heartbeat fresh; another app process takes over if that heartbeat
stops for 2 minutes. A job never runs twice at the same time.

Run it without the web app (e.g. as a Windows service), or run one job now:
    python -m src.job_runner              # scheduler loop, Ctrl+C to stop
    python -m src.job_runner --run JOB    # run one job now and record it
    python -m src.job_runner --sample     # write a sample run record (demo)
Set JOBS_SCHEDULER=off to keep an app process from starting the scheduler.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from src.config import AppConfig, load_config
from src.jobs import (RECORD_COLUMNS, TIME_FMT, JobDef, JobsConfig, jobs_state_dir, load_jobs_config,
                      local_now, record_path)
from src.logger import get_logger

log = get_logger("job_runner")
STALE_LOCK_SECONDS = 120
_record_lock = threading.Lock()


# ------------------------------------------------------------------ file helpers
@contextlib.contextmanager
def _file_lock(path: Path, wait: float = 10.0):
    """Cross-process lock: an exclusive lock file (removed when stale)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > 60:
                    path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError(f"{path.name} is locked by another process")
            time.sleep(0.05)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def append_run(cfg: AppConfig, jobs_cfg: JobsConfig, row: dict) -> None:
    """Add one finished run to the run record."""
    file = record_path(cfg, jobs_cfg.record)
    line = pd.DataFrame([[row.get(c, "") for c in RECORD_COLUMNS]], columns=RECORD_COLUMNS)
    with _record_lock, _file_lock(file.with_suffix(".lock")):
        new = not file.is_file() or file.stat().st_size == 0
        file.parent.mkdir(parents=True, exist_ok=True)
        line.to_csv(file, mode="a", header=new, index=False, encoding="utf-8")


def prune_record(cfg: AppConfig, jobs_cfg: JobsConfig, now: datetime) -> tuple[int, int]:
    """Drop runs older than record.keep_days. Returns (removed, kept)."""
    file = record_path(cfg, jobs_cfg.record)
    if not file.is_file():
        return 0, 0
    cutoff = now - timedelta(days=jobs_cfg.record.keep_days)
    with _record_lock, _file_lock(file.with_suffix(".lock")):
        df = pd.read_csv(file, dtype=str, keep_default_na=False)
        start = pd.to_datetime(df.get("START_TIME"), errors="coerce")
        keep = df[start.isna() | (start >= cutoff)]
        if len(keep) != len(df):
            tmp = file.with_suffix(".prune.tmp")
            keep.to_csv(tmp, index=False, encoding="utf-8")
            os.replace(tmp, file)
    return len(df) - len(keep), len(keep)


class RunBusy(Exception):
    """A job with inputs (the order repush) is already waiting or running. .active says
    who started it, since when and with which From / To."""

    def __init__(self, active: dict):
        self.active = active
        who = active.get("by") or "the scheduler"
        what = "is running" if active.get("state") == "running" else "is waiting to start"
        super().__init__(f"Another run {what}: started by {who} at {active.get('since', '?')}")


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def active_run(cfg: AppConfig, jobs_cfg: JobsConfig, job_id: str,
               now: datetime | None = None) -> dict | None:
    """The run of job_id that is running now or waiting to start, for every user and app
    process (the files under <record folder>/.jobs), or None. A running marker older than
    the job's timeout_minutes is left over from a stopped app and does not count.
    Keys: state (running | queued), by, since, params, progress, updated."""
    state = jobs_state_dir(cfg, jobs_cfg.record)
    job = jobs_cfg.job(job_id)
    now = now or local_now(cfg)
    m = _read_json(state / "running" / f"{job_id}.json")
    if m.get("start"):
        try:
            start = datetime.strptime(m["start"], TIME_FMT)
        except ValueError:
            start = None
        limit = timedelta(minutes=job.timeout_minutes if job else 60)
        if start is not None and now - start <= limit:
            return {"state": "running", "by": m.get("by", ""), "since": m["start"],
                    "params": m.get("params") or {}, "progress": m.get("progress", ""),
                    "updated": m.get("updated", m["start"]), "trigger": m.get("trigger", "")}
    r = _read_json(state / "requests" / f"{job_id}.json")
    if r:
        return {"state": "queued", "by": r.get("by", ""), "since": r.get("at", ""),
                "params": r.get("params") or {}, "progress": "Waiting for the scheduler to start it",
                "updated": r.get("at", ""), "trigger": f"Run now by {r.get('by', '')}".strip()}
    return None


def request_run(cfg: AppConfig, jobs_cfg: JobsConfig, job_id: str, by: str,
                params: dict | None = None) -> None:
    """Ask the scheduler to run a job now (picked up on its next check). params: the
    values the user entered (e.g. From and To), passed to the job as ctx.params.

    A job with inputs (the order repush) runs once at a time for everyone: while one
    run waits or runs, this raises RunBusy (checked under a lock shared by all app
    processes, so two users pressing Run together cannot both start one)."""
    job = jobs_cfg.job(job_id)
    if job is None:
        raise KeyError(job_id)
    state = jobs_state_dir(cfg, jobs_cfg.record)
    with _file_lock(state / "requests.lock"):
        if job.inputs:
            busy = active_run(cfg, jobs_cfg, job_id)
            if busy:
                raise RunBusy(busy)
        _write_json(state / "requests" / f"{job_id}.json",
                    {"job_id": job_id, "by": by, "at": local_now(cfg).strftime(TIME_FMT),
                     "params": params or {}})


def cancel_request(cfg: AppConfig, jobs_cfg: JobsConfig, job_id: str) -> dict | None:
    """Remove a run that is still waiting to start (not one that is running). Returns it."""
    state = jobs_state_dir(cfg, jobs_cfg.record)
    with _file_lock(state / "requests.lock"):
        f = state / "requests" / f"{job_id}.json"
        info = _read_json(f)
        f.unlink(missing_ok=True)
    return info or None


def pending_requests(cfg: AppConfig, jobs_cfg: JobsConfig) -> set[str]:
    folder = jobs_state_dir(cfg, jobs_cfg.record) / "requests"
    return {p.stem for p in folder.glob("*.json")} if folder.is_dir() else set()


# ------------------------------------------------------------------ running one job
def run_job(cfg: AppConfig, jobs_cfg: JobsConfig, job: JobDef, trigger: str = "schedule",
            params: dict | None = None, by: str = "", on_started=None) -> dict:
    """Run one job in this thread and record it. Never raises.
    on_started: called once the running marker is written (the scheduler removes the
    Run now request then, so the run is always visible as waiting or running)."""
    from src.job_tasks import TASKS, JobContext
    from src.jobs import results_dir
    state = jobs_state_dir(cfg, jobs_cfg.record)
    marker = state / "running" / f"{job.job_id}.json"
    start = local_now(cfg)
    info = {"job_id": job.job_id, "start": start.strftime(TIME_FMT), "trigger": trigger,
            "pid": os.getpid(), "by": by, "params": dict(params or {}), "progress": "Starting",
            "updated": start.strftime(TIME_FMT)}
    _write_json(marker, info)
    if on_started is not None:
        try:
            on_started()
        except Exception:
            log.exception("on_started of job '%s' failed", job.job_id)
    out_dir = results_dir(cfg, jobs_cfg.record, job.job_id, start)
    if params:
        try:                                  # who asked for this run and with which inputs
            _write_json(out_dir / "request.json", {"by": by, "trigger": trigger,
                                                   "start": info["start"], "params": dict(params)})
        except Exception:
            log.exception("Could not save the inputs of job '%s'", job.job_id)

    def progress(text: str) -> None:
        info.update(progress=str(text)[:300], updated=local_now(cfg).strftime(TIME_FMT))
        _write_json(marker, info)

    log.info("Job '%s' started (%s)", job.job_id, trigger)
    try:
        fn = TASKS.get(job.task_name)
        if fn is None:
            raise LookupError(f"no task '{job.task_name}' in src/job_tasks.py")
        msg = fn(JobContext(cfg, job.job_id, start, dict(job.options), get_logger(f"job.{job.job_id}"),
                            trigger, dict(params or {}), out_dir, progress))
        status, message = "SUCCESS", str(msg or "Completed")
    except Exception as exc:
        status, message = "FAILED", (f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__)
        log.error("Job '%s' failed: %s\n%s", job.job_id, message, traceback.format_exc())
    row = {"JOB_ID": job.job_id, "START_TIME": start.strftime(TIME_FMT),
           "END_TIME": local_now(cfg).strftime(TIME_FMT), "STATUS": status,
           "MESSAGE": " ".join(message.split())[:500], "TRIGGER": trigger}
    try:
        append_run(cfg, jobs_cfg, row)
    except Exception:
        log.exception("Could not record the run of job '%s'", job.job_id)
    finally:
        marker.unlink(missing_ok=True)
    log.info("Job '%s' finished: %s", job.job_id, status)
    return row


# ------------------------------------------------------------------ scheduler
class Scheduler:
    def __init__(self, config_loader=load_config, jobs_loader=load_jobs_config):
        self._load_cfg, self._load_jobs = config_loader, jobs_loader
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.ident = f"{socket.gethostname()}:{os.getpid()}"

    # -- leader lock: only one process runs jobs
    def _hold_lock(self, cfg: AppConfig, jobs_cfg: JobsConfig, now: datetime) -> bool:
        lock = jobs_state_dir(cfg, jobs_cfg.record) / "runner.lock"
        try:
            info = json.loads(lock.read_text(encoding="utf-8"))
            beat = datetime.strptime(info["heartbeat"], TIME_FMT)
            if info.get("id") != self.ident and (now - beat).total_seconds() < STALE_LOCK_SECONDS:
                return False                      # another process is the scheduler
        except Exception:
            pass
        _write_json(lock, {"id": self.ident, "host": socket.gethostname(), "pid": os.getpid(),
                           "heartbeat": now.strftime(TIME_FMT)})
        return True

    def _state(self, cfg, jobs_cfg) -> tuple[Path, dict]:
        f = jobs_state_dir(cfg, jobs_cfg.record) / "last_start.json"
        try:
            return f, json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return f, {}

    def due_jobs(self, jobs_cfg: JobsConfig, now: datetime, last: dict) -> list[tuple[JobDef, datetime]]:
        """Jobs whose latest cron start is not run yet and at most grace_minutes old."""
        out = []
        grace = timedelta(minutes=jobs_cfg.grace_minutes)
        for job in jobs_cfg.jobs:
            if not job.enabled or job.schedule is None:
                continue
            slot = job.schedule.previous(now)
            if slot is None:
                continue
            done = last.get(job.job_id)
            if done and datetime.strptime(done, TIME_FMT) >= slot:
                continue
            if now - slot <= grace:
                out.append((job, slot))
        return out

    def tick(self) -> list[str]:
        """One check: start due and requested jobs. Returns the job ids started."""
        cfg = self._load_cfg()
        jobs_cfg = self._load_jobs()
        if not jobs_cfg.scheduler.enabled:
            return []
        now = local_now(cfg)
        if not self._hold_lock(cfg, jobs_cfg, now):
            return []
        started = []
        state_file, last = self._state(cfg, jobs_cfg)
        for job, slot in self.due_jobs(jobs_cfg, now, last):
            last[job.job_id] = slot.strftime(TIME_FMT)
            if self._start(cfg, jobs_cfg, job, "schedule"):
                started.append(job.job_id)
        _write_json(state_file, last)
        req_dir = jobs_state_dir(cfg, jobs_cfg.record) / "requests"
        for req in sorted(req_dir.glob("*.json")) if req_dir.is_dir() else []:
            job = jobs_cfg.job(req.stem)
            try:
                info = json.loads(req.read_text(encoding="utf-8"))
            except Exception:
                info = {}
            by, params = info.get("by", ""), info.get("params") or {}
            if job is None:
                req.unlink(missing_ok=True)
                continue
            if job.job_id in self._running:
                continue                          # still running: keep the request for later
            # the request file is removed once the running marker exists (never a moment
            # where the run is neither waiting nor running: one repush at a time)
            if self._start(cfg, jobs_cfg, job, f"Run now by {by}".strip(), params, by,
                           on_started=lambda r=req: r.unlink(missing_ok=True)):
                started.append(job.job_id)
        return started

    def _start(self, cfg, jobs_cfg, job: JobDef, trigger: str, params: dict | None = None,
               by: str = "", on_started=None) -> bool:
        with self._lock:
            if job.job_id in self._running:
                return False
            self._running.add(job.job_id)

        def work():
            try:
                run_job(cfg, jobs_cfg, job, trigger, params, by, on_started)
            finally:
                with self._lock:
                    self._running.discard(job.job_id)

        threading.Thread(target=work, name=f"job-{job.job_id}", daemon=True).start()
        return True

    def wait_idle(self, timeout: float = 30) -> None:
        end = time.monotonic() + timeout
        while self._running and time.monotonic() < end:
            time.sleep(0.05)

    def loop(self) -> None:
        log.info("Job scheduler started (%s)", self.ident)
        while not self._stop.is_set():
            poll = 20
            try:
                self.tick()
                poll = self._load_jobs().scheduler.poll_seconds
            except Exception:
                log.exception("Job scheduler check failed")
            self._stop.wait(poll)

    def start(self) -> None:
        self._thread = threading.Thread(target=self.loop, name="job-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


_app_scheduler: Scheduler | None = None
_app_lock = threading.Lock()


def start_in_app() -> Scheduler | None:
    """Start the scheduler once per app process (called by app.py on every run)."""
    global _app_scheduler
    if os.getenv("JOBS_SCHEDULER", "").strip().lower() in ("off", "0", "false", "no"):
        return None
    with _app_lock:
        if _app_scheduler is None:
            try:
                if not load_jobs_config().scheduler.enabled:
                    return None
            except Exception:
                log.exception("config/jobs.yaml has an error; the job scheduler is not started")
                return None
            _app_scheduler = Scheduler()
            _app_scheduler.start()
        return _app_scheduler


# ------------------------------------------------------------------ command line
def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Nokia Jobs scheduler")
    p.add_argument("--run", metavar="JOB", help="run one job now and record it")
    p.add_argument("--sample", action="store_true", help="write a sample run record (demo data)")
    a = p.parse_args(argv)
    cfg, jobs_cfg = load_config(), load_jobs_config()
    if a.sample:
        from src.jobs import sample_runs
        out = record_path(cfg, jobs_cfg.record)
        out.parent.mkdir(parents=True, exist_ok=True)
        sample_runs(jobs_cfg, local_now(cfg)).to_csv(out, index=False)
        print(f"Wrote {out}")
        return 0
    if a.run:
        job = jobs_cfg.job(a.run)
        if job is None:
            print(f"No job '{a.run}' in config/jobs.yaml")
            return 2
        row = run_job(cfg, jobs_cfg, job, "Run from the command line")
        print(f"{row['STATUS']}: {row['MESSAGE']}")
        return 0 if row["STATUS"] == "SUCCESS" else 1
    s = Scheduler()
    try:
        s.loop()
    except KeyboardInterrupt:
        s.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
