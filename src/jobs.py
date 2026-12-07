"""Nokia Jobs: the jobs coded in this application, their schedules and their results.

* The job code lives in src/job_tasks.py (one function per task).
* config/jobs.yaml lists the jobs: name, type (cron = runs on a schedule,
  automated = automation run on demand or on its own schedule), 5-field cron
  schedule, which task it runs, and options for the task.
* src/job_runner.py is the in-app scheduler: it starts with the app, runs each
  job when it is due (or when someone presses Run now) and records every run.
* This module reads that record and gives each job one status:

    Running      the latest run has started and not finished
    Missed       a scheduled start passed more than grace_minutes ago with no run
                 (e.g. the app was stopped at that time)
    Failed       the latest run failed
    Succeeded    the latest run succeeded
    Not due yet  no scheduled start has passed today and no run today (or never run)
    Disabled     enabled: false in config/jobs.yaml

Times are local wall-clock times in app.timezone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from src.config import AppConfig, ConfigError, PROJECT_ROOT, _read_yaml, resolve_path

JOBS_FILE = PROJECT_ROOT / "config" / "jobs.yaml"

SUCCEEDED, FAILED, RUNNING, MISSED, NOT_DUE, DISABLED = (
    "Succeeded", "Failed", "Running", "Missed", "Not due yet", "Disabled")
STATUS_ORDER = (FAILED, MISSED, RUNNING, NOT_DUE, SUCCEEDED, DISABLED)
JOB_TYPES = {"cron": "Cron", "automated": "Automated"}
INPUT_KINDS = ("", "datetime_range")
_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,80}$")

# ------------------------------------------------------------------ cron schedules
_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day of month", 1, 31), ("month", 1, 12),
           ("day of week", 0, 7))
_NAMES = {3: {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)},
          4: {d: i for i, d in enumerate("SUN MON TUE WED THU FRI SAT".split())}}
_MACROS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *",
           "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *",
           "@annually": "0 0 1 1 *"}
_DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]


@dataclass(frozen=True)
class CronSchedule:
    """A standard 5-field cron expression: minute hour day-of-month month day-of-week."""
    expr: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]          # 0 = Sunday ... 6 = Saturday
    any_day: bool                     # day-of-month field is *
    any_weekday: bool                 # day-of-week field is *

    def matches(self, t: datetime) -> bool:
        if t.minute not in self.minutes or t.hour not in self.hours or t.month not in self.months:
            return False
        dom, dow = t.day in self.days, (t.isoweekday() % 7) in self.weekdays
        if self.any_day or self.any_weekday:      # cron: both restricted -> either may match
            return dom and dow
        return dom or dow

    def _day_ok(self, t: datetime) -> bool:
        if t.month not in self.months:
            return False
        dom, dow = t.day in self.days, (t.isoweekday() % 7) in self.weekdays
        return (dom and dow) if (self.any_day or self.any_weekday) else (dom or dow)

    def _times_on(self, day: datetime) -> list[datetime]:
        if not self._day_ok(day):
            return []
        base = day.replace(hour=0, minute=0, second=0, microsecond=0)
        return [base.replace(hour=h, minute=m) for h in sorted(self.hours) for m in sorted(self.minutes)]

    def previous(self, now: datetime, max_days: int = 400) -> datetime | None:
        """The latest scheduled start at or before now."""
        for d in range(max_days + 1):
            day = now - timedelta(days=d)
            times = [t for t in self._times_on(day) if t <= now]
            if times:
                return times[-1]
        return None

    def next(self, now: datetime, max_days: int = 400) -> datetime | None:
        """The first scheduled start after now."""
        for d in range(max_days + 1):
            day = now + timedelta(days=d)
            times = [t for t in self._times_on(day) if t > now]
            if times:
                return times[0]
        return None

    def count_between(self, start: datetime, end: datetime) -> int:
        """Scheduled starts in [start, end)."""
        n, day = 0, start.replace(hour=0, minute=0, second=0, microsecond=0)
        while day < end:
            n += sum(1 for t in self._times_on(day) if start <= t < end)
            day += timedelta(days=1)
        return n

    def describe(self) -> str:
        """Short readable text, e.g. 'Every 15 min', 'Daily 06:00', 'Mon–Sat 09:00'."""
        parts = self.expr.split()
        m, h, dom, mon, dow = parts
        step = re.fullmatch(r"\*/(\d+)", m)
        if step and h == dom == mon == dow == "*":
            return f"Every {step.group(1)} min"
        if m == "*" and h == dom == mon == dow == "*":
            return "Every minute"
        if not m.isdigit() or dom != "*" or mon != "*":
            return self.expr
        hstep = re.fullmatch(r"\*/(\d+)", h)
        if h == "*":
            return "Hourly" + (f" at :{int(m):02d}" if int(m) else "")
        if hstep:
            return f"Every {hstep.group(1)} h" + (f" at :{int(m):02d}" if int(m) else "")
        if not h.isdigit():
            return self.expr
        at = f"{int(h):02d}:{int(m):02d}"
        if dow == "*":
            return f"Daily {at}"
        days = sorted(self.weekdays)
        if len(days) > 1 and days == list(range(days[0], days[-1] + 1)):
            return f"{_DAYS[days[0]]}–{_DAYS[days[-1]]} {at}"
        return ", ".join(_DAYS[d] for d in days) + f" {at}"


def _parse_field(text: str, idx: int) -> set[int]:
    name, lo, hi = _FIELDS[idx]
    out: set[int] = set()
    for part in text.split(","):
        part = part.strip().upper()
        for word, num in _NAMES.get(idx, {}).items():
            part = re.sub(rf"\b{word}\b", str(num), part)
        rng, _, step_s = part.partition("/")
        if step_s and not step_s.isdigit():
            raise ValueError(f"bad step in {name} field '{text}'")
        step = int(step_s) if step_s else 1
        if step < 1:
            raise ValueError(f"bad step in {name} field '{text}'")
        if rng == "*":
            a, b = lo, hi
        elif re.fullmatch(r"\d+-\d+", rng):
            a, b = (int(x) for x in rng.split("-"))
        elif rng.isdigit():
            a = int(rng)
            b = hi if step_s else a
        else:
            raise ValueError(f"bad {name} field '{text}'")
        if a < lo or b > hi or a > b:
            raise ValueError(f"{name} field '{text}' is out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: str) -> CronSchedule:
    """Parse a 5-field cron expression (also @daily, @hourly ...). Raises ValueError."""
    expr = " ".join(str(expr).split())
    expr = _MACROS.get(expr.lower(), expr)
    parts = expr.split(" ")
    if len(parts) != 5:
        raise ValueError(f"'{expr}' must have 5 fields: minute hour day-of-month month day-of-week")
    f = [_parse_field(p, i) for i, p in enumerate(parts)]
    weekdays = frozenset(d % 7 for d in f[4])
    return CronSchedule(expr, frozenset(f[0]), frozenset(f[1]), frozenset(f[2]), frozenset(f[3]),
                        weekdays, parts[2] == "*", parts[4] == "*")


# ------------------------------------------------------------------ configuration
@dataclass(frozen=True)
class JobDef:
    job_id: str
    name: str
    job_type: str = "cron"                  # cron | automated
    schedule: CronSchedule | None = None    # None = on demand (Run now only)
    schedule_label: str = ""
    program: str = "Nokia OSS"
    description: str = ""
    enabled: bool = True
    task: str = ""                          # task name in src/job_tasks.py (default: the job id)
    timeout_minutes: int = 60               # a run still open after this is shown as failed
    options: dict = field(default_factory=dict, hash=False, compare=False)
    inputs: str = ""                        # "datetime_range": the user enters From and To on Run now

    @property
    def type_label(self) -> str:
        return JOB_TYPES.get(self.job_type, self.job_type.title())

    @property
    def when(self) -> str:
        if self.schedule_label:
            return self.schedule_label
        return self.schedule.describe() if self.schedule else "On demand"

    @property
    def task_name(self) -> str:
        return self.task or self.job_id


@dataclass(frozen=True)
class RecordSettings:
    """Where the scheduler records each run (the page reads the same record)."""
    file: str = "job_runs.csv"              # a bare name is in the CSV folder (app.csv_folder)
    keep_days: int = 30                     # older runs are removed by the job_runs_prune job
    lookback_days: int = 7                  # Run history shows this many days


@dataclass(frozen=True)
class SchedulerSettings:
    enabled: bool = True                    # run the scheduler inside the app process
    poll_seconds: int = 20                  # how often it checks for due jobs and Run now requests


@dataclass(frozen=True)
class JobsConfig:
    jobs: tuple[JobDef, ...] = ()
    record: RecordSettings = field(default_factory=RecordSettings)
    scheduler: SchedulerSettings = field(default_factory=SchedulerSettings)
    grace_minutes: int = 15

    def for_program(self, program: str | None) -> list[JobDef]:
        return [j for j in self.jobs if program is None or j.program == program]

    def job(self, job_id: str) -> JobDef | None:
        return next((j for j in self.jobs if j.job_id == job_id), None)


def _int(raw, name: str, default: int, lo: int = 0) -> int:
    if raw is None or raw == "":
        return default
    try:
        v = int(raw)
    except (TypeError, ValueError):
        raise ConfigError(f"config/jobs.yaml: {name} must be a whole number (got '{raw}')") from None
    if v < lo:
        raise ConfigError(f"config/jobs.yaml: {name} must be {lo} or more")
    return v


def parse_jobs(raw: dict | None, tasks: set[str] | None = None) -> JobsConfig:
    """Parse config/jobs.yaml. tasks = known task names (checked when given)."""
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ConfigError("config/jobs.yaml must be a mapping with 'jobs', 'record' and 'scheduler'")
    r = raw.get("record") or {}
    sch = raw.get("scheduler") or {}
    if not isinstance(r, dict) or not isinstance(sch, dict):
        raise ConfigError("config/jobs.yaml: 'record' and 'scheduler' must be mappings")
    record = RecordSettings(str(r.get("file") or "job_runs.csv"),
                            _int(r.get("keep_days"), "record.keep_days", 30, 1),
                            _int(r.get("lookback_days"), "record.lookback_days", 7, 1))
    scheduler = SchedulerSettings(bool(sch.get("enabled", True)),
                                  _int(sch.get("poll_seconds"), "scheduler.poll_seconds", 20, 5))

    jobs, seen = [], set()
    for i, j in enumerate(raw.get("jobs") or []):
        where = f"config/jobs.yaml: jobs[{i}]"
        if not isinstance(j, dict) or not j.get("id"):
            raise ConfigError(f"{where} needs an 'id'")
        jid = str(j["id"]).strip()
        if not _ID_RE.match(jid):
            raise ConfigError(f"{where}: id '{jid}' may use letters, digits, _ . - only")
        if jid in seen:
            raise ConfigError(f"{where}: id '{jid}' is listed twice")
        seen.add(jid)
        jtype = str(j.get("type") or "cron").lower()
        if jtype not in JOB_TYPES:
            raise ConfigError(f"{where} ({jid}): type must be 'cron' or 'automated'")
        sched = None
        if j.get("schedule"):
            try:
                sched = parse_cron(str(j["schedule"]))
            except ValueError as exc:
                raise ConfigError(f"{where} ({jid}): schedule {exc}") from None
        elif jtype == "cron":
            raise ConfigError(f"{where} ({jid}): a cron job needs a schedule, e.g. '0 6 * * *'")
        task = str(j.get("task") or jid)
        if tasks is not None and task not in tasks:
            raise ConfigError(f"{where} ({jid}): no task '{task}' in src/job_tasks.py "
                              f"(known: {', '.join(sorted(tasks)) or 'none'})")
        inputs = str(j.get("inputs") or "").strip()
        if inputs not in INPUT_KINDS:
            raise ConfigError(f"{where} ({jid}): inputs must be one of {', '.join(INPUT_KINDS)}")
        if inputs and sched is not None:
            raise ConfigError(f"{where} ({jid}): a job with inputs runs only with Run now; "
                              "remove its schedule")
        opts = j.get("options") or {}
        if not isinstance(opts, dict):
            raise ConfigError(f"{where} ({jid}): options must be a mapping")
        jobs.append(JobDef(jid, str(j.get("name") or jid), jtype, sched,
                           str(j.get("schedule_label") or ""), str(j.get("program") or "Nokia OSS"),
                           str(j.get("description") or ""), bool(j.get("enabled", True)), task,
                           _int(j.get("timeout_minutes"), f"jobs[{i}].timeout_minutes", 60, 1), dict(opts), inputs))
    return JobsConfig(tuple(jobs), record, scheduler, _int(raw.get("grace_minutes"), "grace_minutes", 15))


def load_jobs_config(path: str | Path | None = None, check_tasks: bool = True) -> JobsConfig:
    file = Path(path) if path else JOBS_FILE
    tasks = None
    if check_tasks:
        from src.job_tasks import TASKS
        tasks = set(TASKS)
    return parse_jobs(_read_yaml(file) if file.is_file() else {}, tasks)


# ------------------------------------------------------------------ run record
# One row per finished run, written by the scheduler (src/job_runner.py). A run in
# progress is a small marker file in <record folder>/.jobs/running/<job id>.json.
RECORD_COLUMNS = ["JOB_ID", "START_TIME", "END_TIME", "STATUS", "MESSAGE", "TRIGGER"]
RUN_COLUMNS = ["job_id", "start", "end", "status", "message", "trigger"]
TIME_FMT = "%Y-%m-%d %H:%M:%S"


def record_path(cfg: AppConfig, rec: RecordSettings) -> Path:
    """The run record; a bare file name is in the CSV folder (app.csv_folder, CSV_DATA_FOLDER)."""
    p = Path(rec.file)
    return resolve_path(cfg.settings.csv_folder) / p if len(p.parts) == 1 else resolve_path(p)


def jobs_state_dir(cfg: AppConfig, rec: RecordSettings) -> Path:
    """Scheduler files: runner lock, running markers, Run now requests, last slot per job."""
    return record_path(cfg, rec).parent / ".jobs"


def results_dir(cfg: AppConfig, rec: RecordSettings, job_id: str, start: datetime | None = None) -> Path:
    """Result files of a job (a folder per run, named by its start time)."""
    base = record_path(cfg, rec).parent / "job_results" / job_id
    return base / start.strftime("%Y%m%d_%H%M%S") if start else base


def normalize_runs(df: pd.DataFrame) -> pd.DataFrame:
    """Run record rows -> job_id, start, end, status, message, trigger (newest first)."""
    if df is None or df.empty:
        return pd.DataFrame(columns=RUN_COLUMNS)
    upper = {str(c).strip().upper(): c for c in df.columns}
    missing = [c for c in ("JOB_ID", "START_TIME", "STATUS") if c not in upper]
    if missing:
        raise ValueError(f"the run record has no {', '.join(missing)} column")

    def col(name, default=""):
        return df[upper[name]] if name in upper else pd.Series(default, index=df.index)

    out = pd.DataFrame({
        "job_id": col("JOB_ID").astype(str).str.strip(),
        "start": pd.to_datetime(col("START_TIME"), errors="coerce"),
        "end": pd.to_datetime(col("END_TIME", None), errors="coerce"),
        "status": col("STATUS").astype(str).str.strip().str.upper().map(
            {"SUCCESS": SUCCEEDED, "SUCCEEDED": SUCCEEDED, "FAILED": FAILED, "RUNNING": RUNNING}
        ).fillna(FAILED),
        "message": col("MESSAGE").fillna("").astype(str),
        "trigger": col("TRIGGER").fillna("").astype(str),
    })
    out = out[out["start"].notna()]
    return out.sort_values("start", ascending=False).reset_index(drop=True)[RUN_COLUMNS]


def running_markers(cfg: AppConfig, jobs_cfg: JobsConfig, now: datetime) -> pd.DataFrame:
    """Runs in progress (marker files). One left over from a stopped app is shown as failed
    once the job's timeout_minutes has passed."""
    import json
    folder = jobs_state_dir(cfg, jobs_cfg.record) / "running"
    rows = []
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            m = json.loads(f.read_text(encoding="utf-8"))
            start = datetime.strptime(m["start"], TIME_FMT)
        except Exception:
            continue
        job = jobs_cfg.job(str(m.get("job_id")))
        limit = timedelta(minutes=job.timeout_minutes if job else 60)
        if now - start > limit:
            rows.append((m["job_id"], start, None, FAILED,
                         f"No result after {int(limit.total_seconds() // 60)} min (stopped or still "
                         "stuck; the app may have restarted during the run)", m.get("trigger", "")))
        else:
            rows.append((m["job_id"], start, None, RUNNING, "", m.get("trigger", "")))
    out = pd.DataFrame(rows, columns=RUN_COLUMNS)
    out["start"] = pd.to_datetime(out["start"])
    out["end"] = pd.to_datetime(out["end"])
    return out


def read_runs(cfg: AppConfig, jobs_cfg: JobsConfig, now: datetime) -> pd.DataFrame:
    """Finished runs of the last lookback_days plus the runs in progress, newest first."""
    since = (now - timedelta(days=jobs_cfg.record.lookback_days)).replace(hour=0, minute=0, second=0,
                                                                          microsecond=0)
    file = record_path(cfg, jobs_cfg.record)
    if file.is_file():
        raw = pd.read_csv(file, dtype=str, encoding="utf-8", keep_default_na=False, na_values=[""])
        runs = normalize_runs(raw)
    else:
        runs = pd.DataFrame(columns=RUN_COLUMNS)
    live = running_markers(cfg, jobs_cfg, now)
    if not live.empty:
        runs = pd.concat([live, runs], ignore_index=True) if not runs.empty else live
        runs = runs.sort_values("start", ascending=False).reset_index(drop=True)
    return runs[runs["start"] >= since].reset_index(drop=True)


def scheduler_status(cfg: AppConfig, jobs_cfg: JobsConfig, now: datetime) -> tuple[bool, str]:
    """(running, text) from the runner's heartbeat file."""
    import json
    if not jobs_cfg.scheduler.enabled:
        return False, "Scheduler is off (scheduler.enabled: false in config/jobs.yaml)"
    lock = jobs_state_dir(cfg, jobs_cfg.record) / "runner.lock"
    try:
        info = json.loads(lock.read_text(encoding="utf-8"))
        beat = datetime.strptime(info["heartbeat"], TIME_FMT)
    except Exception:
        return False, "Scheduler is not running yet (it starts with the app)"
    if now - beat > timedelta(seconds=max(120, 4 * jobs_cfg.scheduler.poll_seconds)):
        return False, f"Scheduler stopped: last check {beat:%d %b %H:%M:%S}"
    return True, f"Scheduler running on {info.get('host', '?')} (process {info.get('pid', '?')}), " \
                 f"last check {beat:%H:%M:%S}"


# ------------------------------------------------------------------ statuses
@dataclass(frozen=True)
class JobStatus:
    job: JobDef
    status: str
    last_start: datetime | None = None
    last_end: datetime | None = None
    duration: timedelta | None = None
    message: str = ""
    next_run: datetime | None = None
    runs_ok_today: int = 0
    runs_failed_today: int = 0
    runs_today: int = 0


@dataclass(frozen=True)
class JobsSummary:
    statuses: tuple[JobStatus, ...]
    now: datetime
    error: str = ""                 # run log could not be read

    def count(self, status: str) -> int:
        return sum(1 for s in self.statuses if s.status == status)

    @property
    def scheduled(self) -> int:
        """Jobs set up and enabled."""
        return sum(1 for s in self.statuses if s.status != DISABLED)

    @property
    def runs_ok_today(self) -> int:
        return sum(s.runs_ok_today for s in self.statuses)

    @property
    def runs_failed_today(self) -> int:
        return sum(s.runs_failed_today for s in self.statuses)

    def by_type(self, job_type: str | None) -> "JobsSummary":
        return JobsSummary(tuple(s for s in self.statuses if job_type is None or s.job.job_type == job_type),
                           self.now, self.error)


def fmt_duration(d: timedelta | None) -> str:
    if d is None or pd.isna(d):
        return "—"
    secs = max(0, int(d.total_seconds()))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


def job_status(job: JobDef, runs: pd.DataFrame, now: datetime, grace_minutes: int = 15) -> JobStatus:
    """One job's status from its runs (newest first) and its schedule. now is naive local time."""
    mine = runs[runs["job_id"] == job.job_id] if not runs.empty else runs
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_runs = mine[mine["start"] >= today] if not mine.empty else mine
    ok = int((today_runs["status"] == SUCCEEDED).sum()) if not today_runs.empty else 0
    bad = int((today_runs["status"] == FAILED).sum()) if not today_runs.empty else 0
    nxt = job.schedule.next(now) if job.schedule and job.enabled else None
    last = mine.iloc[0] if not mine.empty else None
    last_start = last["start"].to_pydatetime() if last is not None else None
    last_end = (last["end"].to_pydatetime() if last is not None and pd.notna(last["end"]) else None)
    msg = str(last["message"]) if last is not None else ""
    if last is not None and last["status"] == RUNNING:
        dur = now - last_start
    else:
        dur = (last_end - last_start) if last_start and last_end else None
    common = dict(last_start=last_start, last_end=last_end, duration=dur, message=msg, next_run=nxt,
                  runs_ok_today=ok, runs_failed_today=bad, runs_today=len(today_runs))
    if not job.enabled:
        return JobStatus(job, DISABLED, **common)
    if last is not None and last["status"] == RUNNING:
        return JobStatus(job, RUNNING, **common)
    if job.schedule:
        due = job.schedule.previous(now - timedelta(minutes=grace_minutes))
        # A run that started up to a minute early still counts for that slot.
        if due is not None and (last_start is None or last_start < due - timedelta(minutes=1)):
            if last_start is not None or due >= today:
                common["message"] = f"No run recorded for {due:%d %b %H:%M}"
                return JobStatus(job, MISSED, **common)
        prev = job.schedule.previous(now)
        if (prev is None or prev < today) and today_runs.empty:
            return JobStatus(job, NOT_DUE, **common)      # today's first start is still ahead
    if last is None:
        return JobStatus(job, NOT_DUE, **common)
    return JobStatus(job, SUCCEEDED if last["status"] == SUCCEEDED else FAILED, **common)


def summarize(jobs_cfg: JobsConfig, runs: pd.DataFrame, now: datetime,
              program: str | None = None, error: str = "") -> JobsSummary:
    out = [job_status(j, runs, now, jobs_cfg.grace_minutes) for j in jobs_cfg.for_program(program)]
    out.sort(key=lambda s: (STATUS_ORDER.index(s.status), s.job.name.lower()))
    return JobsSummary(tuple(out), now, error)


def local_now(cfg: AppConfig) -> datetime:
    return datetime.now(ZoneInfo(cfg.settings.timezone)).replace(tzinfo=None, microsecond=0)


def load_summary(cfg: AppConfig, program: str | None = "Nokia OSS",
                 jobs_cfg: JobsConfig | None = None, now: datetime | None = None
                 ) -> tuple[JobsSummary, pd.DataFrame]:
    """Everything the Nokia Jobs page and the Overview need. Never raises for a read error."""
    from src.logger import get_logger
    jobs_cfg = jobs_cfg or load_jobs_config()
    now = now or local_now(cfg)
    error = ""
    try:
        runs = read_runs(cfg, jobs_cfg, now)
    except Exception as exc:
        get_logger("jobs").exception("Job run record could not be read")
        error = f"{type(exc).__name__}: {exc}"
        runs = pd.DataFrame(columns=RUN_COLUMNS)
    ids = {j.job_id for j in jobs_cfg.for_program(program)}
    runs = runs[runs["job_id"].isin(ids)].reset_index(drop=True)
    return summarize(jobs_cfg, runs, now, program, error), runs


# ------------------------------------------------------------------ sample data
def sample_runs(jobs_cfg: JobsConfig, now: datetime) -> pd.DataFrame:
    """A plausible run record for yesterday and today (demo only), in the record's format.

    Every scheduled start gets a run, except that the 2nd scheduled job fails its
    latest run and the 3rd misses its last start, so the page shows those statuses.
    """
    import random
    rnd = random.Random(42)
    rows = []
    start_day = (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    scheduled = [j for j in jobs_cfg.jobs if j.enabled and j.schedule]
    for i, job in enumerate(scheduled):
        t, slots = start_day, []
        while True:
            t = job.schedule.next(t)
            if t is None or t > now:
                break
            slots.append(t)
        for k, slot in enumerate(slots):
            last = k == len(slots) - 1
            if i == 2 and last:
                continue                                    # missed
            fail = i == 1 and last
            secs = rnd.randint(1, 90)
            rows.append((job.job_id, slot + timedelta(seconds=rnd.randint(0, 5)),
                         slot + timedelta(seconds=secs), "FAILED" if fail else "SUCCESS",
                         "ConnectionError: database not reachable (sample)" if fail else "Completed (sample)",
                         "schedule"))
    df = pd.DataFrame(rows, columns=RECORD_COLUMNS)
    for c in ("START_TIME", "END_TIME"):
        df[c] = pd.to_datetime(df[c]).dt.strftime(TIME_FMT)
    return df.sort_values("START_TIME").reset_index(drop=True)
