"""Nokia ticket reports built from the raw ticket export (config/ticket_reports.yaml).

The raw export (the file that arrives by email each day) is dropped in the data
folder. Three columns are added to it, exactly like the Excel sheet:

* Ageing Minute     = (closed - opened) x 1440           Excel: =(D2-C2)*1440
* Ageing_Range      = bucket of Ageing Minute            Excel: =IF(T2>480,">8Hr",IF(T2>240,...
* Resolver Category = text of the resolver column between "))" and the first "."
                      (the "." included)                 Excel: =MID(K2,SEARCH("))",K2)+2,...)
                      Blank or an error -> "Automation".

Two reports are built from it:

1. Ticket ageing (D-1): Ageing_Range rows x Resolver Group columns, a Grand
   Total row and column, and Automation % = Automation tickets / all tickets x 100.
   Only tickets opened on the report date (D-1) are counted (the pivot's
   "Opened" filter).
2. Category-wise tickets: tickets per Resolver Category per day. Each day's
   counts are saved to <history folder>/<YYYY-MM-DD>.csv, so the month builds up
   day by day even though each export only holds D-1.

No Streamlit code here, so it is unit tested on its own (tests/test_ticket_reports.py).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from src.config import ConfigError, _read_yaml, resolve_path
from src.daily_reports import ReportTable, PreviousDay
from src.logger import get_logger

log = get_logger("ticket_reports")

CONFIG_FILE = "config/ticket_reports.yaml"
REPORT_IDS = ("ticket_ageing", "ticket_category")
AGEING_MINUTE, AGEING_RANGE, RESOLVER_CATEGORY = "Ageing Minute", "Ageing_Range", "Resolver Category"
NO_RANGE = "No ageing"
PERIODS = ("week", "month", "year")   # filters on the category-wise report          # Excel's FALSE: closed time blank or before opened
_DAY_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.csv$")

# Excel formula, top to bottom: the first rule whose "above" the minutes exceed wins;
# the last rule (from: 0) is ">=".
DEFAULT_RANGES = (
    (480, ">8Hr"), (240, ">4 Hr"), (180, "3 - 4 Hr"), (120, "2 - 3 Hr"),
    (60, "1 Hr - 2 Hr"), (30, "30 - 1 Hr"), (15, "15 - 30 Min"),
)
DEFAULT_LAST = "0 - 15 Min"


# --------------------------------------------------------------------------- config
@dataclass(frozen=True)
class TicketConfig:
    enabled: bool = True
    folder: str = "data"
    file_pattern: str = "RITM*"
    sheet: str | int = 0
    dayfirst: bool = True
    date_format: str | None = None
    number_column: str = "Number"
    opened_column: str = "Opened"
    closed_column: str = "Resolved Date Time"
    resolver_text_column: str = "Necessary Comments(Customer Visible)"
    resolver_group_column: str = "Resolver Group"
    automation_value: str = "Automation"
    automation_category: str = "Automation"
    ranges: tuple[tuple[float, str], ...] = DEFAULT_RANGES
    last_range: str = DEFAULT_LAST
    ageing_title: str = "Nokia Ticket Ageing {date:%d-%b-%Y}"
    category_title: str = "Nokia Category Wise Tickets {period}"
    history_folder: str = "data/ticket_history"
    history_keep_days: int = 0            # 0 = keep every day (years of history)
    category_view: str = "month"          # default filter: week | month | year
    blank_group_as: str = "Manual"        # Resolver Group used when the cell is empty
    date_header_format: str = "%m/%d/%Y"

    @property
    def range_order(self) -> list[str]:
        """Ascending, as shown in the report (formula order reversed)."""
        return [self.last_range, *[label for _, label in reversed(self.ranges)]]


def load_ticket_config(path: str | None = None) -> TicketConfig:
    file = resolve_path(path or CONFIG_FILE)
    if not file.is_file():
        return TicketConfig(enabled=False)
    raw = (_read_yaml(file).get("ticket_reports") or {})
    src, cols = raw.get("source") or {}, raw.get("columns") or {}
    ranges, last = list(DEFAULT_RANGES), DEFAULT_LAST
    if raw.get("ageing_ranges"):
        ranges, last = [], None
        for i, r in enumerate(raw["ageing_ranges"]):
            if not isinstance(r, dict) or "label" not in r:
                raise ConfigError(f"{CONFIG_FILE}: ageing_ranges[{i}] needs 'label' and 'above' or 'from'")
            if "above" in r:
                ranges.append((float(r["above"]), str(r["label"])))
            else:
                last = str(r["label"])
        if last is None:
            raise ConfigError(f"{CONFIG_FILE}: the last ageing range needs 'from: 0'")
        if [a for a, _ in ranges] != sorted((a for a, _ in ranges), reverse=True):
            raise ConfigError(f"{CONFIG_FILE}: ageing_ranges must go from the largest 'above' down, "
                              "like the Excel IF formula")
    view = str(raw.get("category_view", "month")).strip().lower()
    if view not in PERIODS:
        raise ConfigError(f"{CONFIG_FILE}: category_view must be one of {', '.join(PERIODS)}")
    d = TicketConfig()
    return TicketConfig(
        enabled=bool(raw.get("enabled", True)),
        folder=str(os.getenv("TICKET_EXPORT_FOLDER") or src.get("folder", d.folder)),
        file_pattern=str(src.get("file_pattern", d.file_pattern)),
        sheet=src.get("sheet", d.sheet),
        dayfirst=bool(src.get("dayfirst", d.dayfirst)),
        date_format=src.get("date_format") or None,
        number_column=str(cols.get("number", d.number_column)),
        opened_column=str(cols.get("opened", d.opened_column)),
        closed_column=str(cols.get("closed", d.closed_column)),
        resolver_text_column=str(cols.get("resolver_text", d.resolver_text_column)),
        resolver_group_column=str(cols.get("resolver_group", d.resolver_group_column)),
        automation_value=str(raw.get("automation_value", d.automation_value)),
        automation_category=str(raw.get("automation_category", d.automation_category)),
        ranges=tuple(ranges), last_range=last,
        ageing_title=str(raw.get("ageing_title", d.ageing_title)),
        category_title=str(raw.get("category_title", d.category_title)),
        history_folder=str(os.getenv("TICKET_HISTORY_FOLDER") or raw.get("history_folder", d.history_folder)),
        history_keep_days=int(raw.get("history_keep_days", d.history_keep_days)),
        category_view=view,
        blank_group_as=str(raw.get("blank_group_as", d.blank_group_as)),
        date_header_format=str(raw.get("date_header_format", d.date_header_format)),
    )


# --------------------------------------------------------------------------- raw file
def find_raw_file(cfg: TicketConfig) -> Path | None:
    """Newest .csv / .xlsx / .xls in the folder whose name matches file_pattern."""
    folder = resolve_path(cfg.folder)
    if not folder.is_dir():
        return None
    files = [p for p in folder.glob(cfg.file_pattern)
             if p.is_file() and p.suffix.lower() in (".csv", ".xlsx", ".xls")]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def read_raw(path: Path, cfg: TicketConfig) -> pd.DataFrame:
    if path.suffix.lower() in (".xlsx", ".xls"):
        import importlib.util
        if path.suffix.lower() == ".xlsx" and importlib.util.find_spec("openpyxl") is None:
            raise RuntimeError("Reading .xlsx needs the openpyxl package: run "
                               "'pip install -r requirements.txt' and restart the app.")
        import warnings
        with warnings.catch_warnings():   # exports often carry no default style
            warnings.simplefilter("ignore", UserWarning)
            return pd.read_excel(path, sheet_name=cfg.sheet)
    try:
        return pd.read_csv(path, encoding="utf-8-sig", low_memory=False)
    except UnicodeDecodeError:
        return pd.read_csv(path, encoding="cp1252", low_memory=False)


def _find(df: pd.DataFrame, name: str) -> str | None:
    if name in df.columns:
        return name
    low = {str(c).strip().lower(): c for c in df.columns}
    return low.get(name.strip().lower())


def parse_times(s: pd.Series, cfg: TicketConfig) -> pd.Series:
    """Excel serial numbers, real datetimes or text, all to datetime (NaT when unreadable)."""
    if pd.api.types.is_datetime64_any_dtype(s):
        return s
    num = pd.to_numeric(s, errors="coerce")
    if len(s) and num.notna().sum() >= max(1, s.notna().sum()) * 0.9:
        return pd.to_datetime(num, unit="D", origin="1899-12-30", errors="coerce")
    if cfg.date_format:
        return pd.to_datetime(s, format=cfg.date_format, errors="coerce")
    return pd.to_datetime(s, dayfirst=cfg.dayfirst, errors="coerce", format="mixed")


# --------------------------------------------------------------------------- formulas
def ageing_range(minutes: float, cfg: TicketConfig) -> str:
    """=IF(T2>480,">8Hr",IF(T2>240,">4 Hr",...,IF(T2>=0,"0 - 15 Min")))"""
    if minutes is None or pd.isna(minutes):
        return NO_RANGE
    for above, label in cfg.ranges:
        if minutes > above:
            return label
    return cfg.last_range if minutes >= 0 else NO_RANGE


def resolver_category(text, automation: str = "Automation") -> str:
    """=MID(K2,SEARCH("))",K2)+2,(SEARCH(".",K2)-SEARCH("))",K2)-1)); blank or error -> Automation.

    The result runs from just after "))" up to and including the first "." in
    the text. No "))", no ".", or the first "." before "))" is an error in Excel.
    """
    if text is None or (not isinstance(text, str) and pd.isna(text)):
        return automation
    k = str(text)
    p, d = k.find("))"), k.find(".")
    if p < 0 or d < 0 or d - p - 1 < 0:
        return automation
    out = k[p + 2:d + 1].strip()
    return out or automation


def add_derived_columns(df: pd.DataFrame, cfg: TicketConfig) -> tuple[pd.DataFrame, list[str]]:
    """Adds Ageing Minute, Ageing_Range, Resolver Category (+ parsed opened date).
    Returns the frame and the list of configured columns that are missing."""
    names = {"opened": cfg.opened_column, "closed": cfg.closed_column,
             "resolver_text": cfg.resolver_text_column, "resolver_group": cfg.resolver_group_column}
    found = {k: _find(df, v) for k, v in names.items()}
    missing = [f"{names[k]} ({k})" for k, v in found.items() if v is None]
    if found["opened"] is None:
        return df, missing
    out = df.copy()
    opened = parse_times(out[found["opened"]], cfg)
    closed = (parse_times(out[found["closed"]], cfg) if found["closed"]
              else pd.Series(pd.NaT, index=out.index))
    out["_opened"] = opened
    out[AGEING_MINUTE] = ((closed - opened).dt.total_seconds() / 60).round(2)
    out[AGEING_RANGE] = out[AGEING_MINUTE].map(lambda m: ageing_range(m, cfg))
    text = out[found["resolver_text"]] if found["resolver_text"] else pd.Series(None, index=out.index)
    out[RESOLVER_CATEGORY] = text.map(lambda t: resolver_category(t, cfg.automation_category))
    grp = found["resolver_group"]
    blank = cfg.blank_group_as or "(blank)"
    group = (out[grp].astype("string").str.strip() if grp
             else pd.Series(pd.NA, index=out.index, dtype="string"))
    out["_group"] = group.mask(group.fillna("") == "", blank)
    return out, missing


# --------------------------------------------------------------------------- loaded data
@dataclass
class TicketData:
    """The raw export with the derived columns, or why it is not there."""

    frame: pd.DataFrame | None = None
    file: Path | None = None
    report_date: date | None = None
    notes: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def available(self) -> bool:
        return self.frame is not None and not self.error

    def day_rows(self, day: date | None = None) -> pd.DataFrame:
        day = day or self.report_date
        if self.frame is None or day is None:
            return pd.DataFrame()
        return self.frame[self.frame["_opened"].dt.date == day]


def load_tickets(cfg: TicketConfig, wanted: date) -> TicketData:
    """Read the newest raw export and add the derived columns. Never raises."""
    if not cfg.enabled:
        return TicketData(error="Ticket reports are disabled in config/ticket_reports.yaml.")
    path = find_raw_file(cfg)
    if path is None:
        return TicketData(error=f"No ticket export found: put the raw export in '{cfg.folder}/' "
                                f"with a name like '{cfg.file_pattern.replace('*', '')}.xlsx' (or .csv).")
    try:
        raw = read_raw(path, cfg)
    except Exception as exc:
        log.exception("Could not read ticket export %s", path.name)
        why = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        return TicketData(file=path, error=f"Could not read {path.name}: {why}")
    df, missing = add_derived_columns(raw, cfg)
    if "_opened" not in df.columns:
        return TicketData(file=path, error=f"{path.name}: no '{cfg.opened_column}' column. Set the "
                                           "real column names under 'columns:' in config/ticket_reports.yaml. "
                                           f"Columns in the file: {', '.join(map(str, raw.columns))}")
    data = TicketData(df, path, wanted)
    if missing:
        data.notes.append("Columns not found in the export (set them in config/ticket_reports.yaml): "
                          + ", ".join(missing))
    bad = int(df["_opened"].isna().sum())
    if bad:
        data.notes.append(f"{bad} row(s) have an unreadable '{cfg.opened_column}' date and are left out.")
    if data.day_rows(wanted).empty:
        days = df["_opened"].dropna().dt.date
        latest = days.max() if len(days) else None
        if latest is not None:
            data.report_date = latest
            data.notes.append(f"The export has no tickets opened on {wanted:%d %b %Y} (D-1); "
                              f"showing its latest day, {latest:%d %b %Y}.")
    return data


# --------------------------------------------------------------------------- report 1
@dataclass
class AgeingSummary:
    day: date
    pivot: pd.DataFrame           # rows: ranges (ascending) + Grand Total; cols: groups + Grand Total
    automation: int
    total: int

    @property
    def automation_pct(self) -> float | None:
        return round(self.automation / self.total * 100, 2) if self.total else None


def ageing_summary(data: TicketData, cfg: TicketConfig) -> AgeingSummary | None:
    rows = data.day_rows()
    if data.report_date is None:
        return None
    pivot = pd.crosstab(rows[AGEING_RANGE], rows["_group"]) if not rows.empty else pd.DataFrame()
    auto = cfg.automation_value.strip().lower()
    # Automation first, then the other groups, "(blank)" (no Resolver Group) last
    groups = sorted(pivot.columns, key=lambda g: (str(g).strip().lower() != auto,
                                                  str(g) == "(blank)", str(g).lower()))
    order = list(cfg.range_order)
    if NO_RANGE in pivot.index:
        order.append(NO_RANGE)
    pivot = pivot.reindex(index=order, columns=groups, fill_value=0)
    pivot["Grand Total"] = pivot.sum(axis=1)
    pivot.loc["Grand Total"] = pivot.sum(axis=0)
    automation = int(sum(pivot.at["Grand Total", g] for g in groups if str(g).strip().lower() == auto))
    return AgeingSummary(data.report_date, pivot, automation, int(len(rows)))


def ageing_table(s: AgeingSummary, cfg: TicketConfig) -> ReportTable:
    """Laid out like the Excel pivot: Row Labels, groups, Grand Total, Automation %."""
    cols = list(s.pivot.columns)
    headers = ["Ageing Range", *map(str, cols), "Automation %"]
    cells, tones = [], []
    pct = s.automation_pct
    for i, (label, row) in enumerate(s.pivot.iterrows()):
        total = label == "Grand Total"
        vals = ["" if (v == 0 and not total) else str(int(v)) for v in row]
        side = f"{pct:.2f}" if (i == 0 and pct is not None) else ""
        cells.append([str(label), *vals, side])
        tones.append((["total"] * (len(vals) + 1) if total else [""] * (len(vals) + 1))
                     + (["kpi"] if (i == 0 or total) else [""]))
    title = cfg.ageing_title.format(date=s.day).upper()
    return ReportTable("ticket_ageing", title, headers, headers, cells, tones, PreviousDay(), [],
                       f"Automation % = {s.automation} / {s.total} x 100 = "
                       f"{pct:.2f}" if pct is not None else "No tickets opened on this day.")


# --------------------------------------------------------------------------- report 2
def history_root(cfg: TicketConfig) -> Path:
    return resolve_path(cfg.history_folder)


def category_counts(rows: pd.DataFrame) -> pd.DataFrame:
    c = rows[RESOLVER_CATEGORY].value_counts()
    return pd.DataFrame({"category": c.index.astype(str), "count": c.values.astype(int)})


def save_category_days(data: TicketData, cfg: TicketConfig, run_date: date) -> list[date]:
    """Store the per-category counts of the report day (D-1).

    Only the report day is saved (a stray ticket opened earlier must not create
    a day with 1 ticket). The newest export rewrites that day; a day on or after
    the run date is not complete and is not saved. Never raises; returns the
    days written.
    """
    day = data.report_date
    if not data.available or day is None or day >= run_date:
        return []
    root = history_root(cfg)
    try:
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"{day.isoformat()}.csv"
        tmp = path.with_suffix(".csv.tmp")
        category_counts(data.day_rows(day)).to_csv(tmp, index=False, encoding="utf-8")
        tmp.replace(path)
        prune_category_history(cfg, run_date)
        return [day]
    except Exception:
        log.exception("Could not save the daily ticket category counts")
        return []


AUTOMATION_FILE = "automation_daily.csv"   # in history_folder: day, automation, total


def save_automation_day(s: "AgeingSummary", cfg: TicketConfig, run_date: date) -> bool:
    """Keep the day's Automation % (counts) for the trend graph. Never raises."""
    if s is None or s.day >= run_date or not s.total:
        return False
    path = history_root(cfg) / AUTOMATION_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        old = load_automation_days(cfg)
        old = old[old["day"] != s.day]
        new = pd.concat([old, pd.DataFrame([{"day": s.day, "automation": s.automation,
                                             "total": s.total}])], ignore_index=True)
        new = new.sort_values("day")
        tmp = path.with_suffix(".csv.tmp")
        new.to_csv(tmp, index=False, encoding="utf-8")
        tmp.replace(path)
        return True
    except Exception:
        log.exception("Could not save the daily Automation %")
        return False


def load_automation_days(cfg: TicketConfig, start: date | None = None,
                         end: date | None = None) -> pd.DataFrame:
    """day, automation, total, pct (Automation %) for each stored day, oldest first."""
    path = history_root(cfg) / AUTOMATION_FILE
    cols = ["day", "automation", "total", "pct"]
    if not path.is_file():
        return pd.DataFrame(columns=cols)
    try:
        df = pd.read_csv(path, encoding="utf-8-sig")
        df["day"] = pd.to_datetime(df["day"]).dt.date
    except Exception:
        log.exception("Could not read %s", path.name)
        return pd.DataFrame(columns=cols)
    if start:
        df = df[df["day"] >= start]
    if end:
        df = df[df["day"] <= end]
    df = df[df["total"] > 0].copy()
    df["pct"] = (df["automation"] / df["total"] * 100).round(2)
    return df[cols].reset_index(drop=True)


def prune_category_history(cfg: TicketConfig, today: date) -> None:
    root = history_root(cfg)
    if cfg.history_keep_days <= 0 or not root.is_dir():
        return
    cutoff = today - timedelta(days=cfg.history_keep_days)
    for p in root.iterdir():
        m = _DAY_FILE.match(p.name)
        if m and date.fromisoformat(m.group(1)) < cutoff:
            p.unlink(missing_ok=True)


def period_bounds(kind: str, anchor: date) -> tuple[date, date, str]:
    """First and last day of the week (Mon-Sun), month or year holding `anchor`, and a label."""
    if kind == "week":
        start = anchor - timedelta(days=anchor.weekday())
        end = start + timedelta(days=6)
        return start, end, f"Week {start:%d %b} - {end:%d %b %Y}"
    if kind == "year":
        return date(anchor.year, 1, 1), date(anchor.year, 12, 31), f"{anchor:%Y}"
    if kind != "month":
        raise ValueError(f"unknown period '{kind}'")
    nxt = (anchor.replace(day=28) + timedelta(days=4)).replace(day=1)
    return anchor.replace(day=1), nxt - timedelta(days=1), f"{anchor:%b %Y}"


def stored_dates(cfg: TicketConfig) -> list[date]:
    """Every day with saved counts, oldest first."""
    root = history_root(cfg)
    if not root.is_dir():
        return []
    return sorted(date.fromisoformat(m.group(1)) for p in root.iterdir()
                  if (m := _DAY_FILE.match(p.name)))


def stored_days(cfg: TicketConfig, start: date, end: date) -> dict[date, pd.DataFrame]:
    """The saved daily counts from start to end (both included)."""
    out = {}
    for d in stored_dates(cfg):
        if start <= d <= end:
            try:
                out[d] = pd.read_csv(history_root(cfg) / f"{d.isoformat()}.csv", encoding="utf-8-sig")
            except Exception:
                log.exception("Could not read the ticket counts of %s", d)
    return out


def category_matrix(days: dict[date, pd.DataFrame], cfg: TicketConfig, by: str = "day") -> pd.DataFrame:
    """Categories x days (by="day") or x months (by="month", columns = 1st of each month).
    Automation first, then by total tickets, largest first."""
    if not days:
        return pd.DataFrame()
    # Like an Excel pivot, "Order Completed." and "order completed." are one row,
    # shown with the spelling seen first.
    cols, shown = {}, {}
    for d, df in sorted(days.items()):
        if {"category", "count"} <= set(df.columns):
            names = df["category"].astype(str).str.strip()
            for n in names:
                shown.setdefault(n.lower(), n)
            counts = df["count"].groupby(names.str.lower().map(shown)).sum()
            key = d.replace(day=1) if by == "month" else d
            cols[key] = counts if key not in cols else cols[key].add(counts, fill_value=0)
    if not cols:
        return pd.DataFrame()
    m = pd.DataFrame(cols).fillna(0).astype(int)
    auto = cfg.automation_category
    order = sorted(m.index, key=lambda c: (c != auto, -int(m.loc[c].sum()), c.lower()))
    return m.reindex(order)


def category_table(m: pd.DataFrame, cfg: TicketConfig, label: str, by: str = "day") -> ReportTable:
    fmt = "%b %Y" if by == "month" else cfg.date_header_format
    headers = ["Resolver Category", *[d.strftime(fmt) for d in m.columns], "Total"]
    cells, tones = [], []
    for cat, row in m.iterrows():
        cells.append([str(cat), *["" if v == 0 else str(int(v)) for v in row], str(int(row.sum()))])
        tones.append([""] * len(row) + ["", "total"])
    tot = m.sum(axis=0)
    cells.append(["Grand Total", *[str(int(v)) for v in tot], str(int(tot.sum()))])
    tones.append(["total"] * (len(tot) + 2))
    title = cfg.category_title.format(period=label).upper()
    unit = "month(s)" if by == "month" else "day(s)"
    return ReportTable("ticket_category", title, headers, headers, cells, tones, PreviousDay(), [],
                       f"{len(m.columns)} {unit} with stored data")
