"""Daily report tables: each report shown as ONE table, like the daily report image.

The table layout comes from the `table:` block of the report in
config/queries.yaml. This module holds no Streamlit code, so it is unit tested
on its own.

Colour rules (task performance reports: Overall, Day, Night)
-------------------------------------------------------------
* FTD%         green when FTD% >= MTD%, orange when FTD% < MTD%.
* MTD%         compared with the same row of D-1 (yesterday):
               green when today's MTD% >= D-1 MTD%, orange when it is lower.
               With no D-1 value the cell takes the FTD% colour (as in the image).
* Failed FTD%  green when Failed FTD% <= Failed MTD%, orange when it is higher.
* Failed MTD%  compared with D-1: orange when today's Failed MTD% > D-1, else green.
               With no D-1 value the cell takes the Failed FTD% colour.
A blank value is never coloured.

Dates and the previous day
--------------------------
The reports always show D-1: run on 26 Nov, the data is for 25 Nov
(report_day_offset: 1). Its MTD is compared with the day before the data date
(24 Nov, i.e. D-2 of the run date).

In DB mode every successful load saves the report to
<history_folder>/<data date>/<id>.csv (the last load of the day wins); the next
day that file is the previous day. When there is no history file, a hand-placed
<previous_day_folder>/<id>.csv is used instead (CSV mode uses only these, since
its files do not change by themselves). When the previous day is in an earlier
month (MTD restarted on the 1st), or nothing is found, the comparison falls back
as described above and the page says so. Nothing is ever made up.
"""
from __future__ import annotations

import html
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from src.config import AppSettings, TableConfig, resolve_path
from src.logger import get_logger

log = get_logger("daily_reports")

GOOD, WARN, MONTH = "good", "warn", "month"
TONE_LABEL = {GOOD: "green", WARN: "orange", MONTH: "yellow"}


# --------------------------------------------------------------------------- D-1 store
@dataclass
class PreviousDay:
    """Yesterday's copy of one report, or why there is none."""

    data: pd.DataFrame | None = None
    as_of: date | None = None
    origin: str = "none"          # history | manual | none
    note: str = "No D-1 data yet."

    @property
    def available(self) -> bool:
        return self.data is not None and not self.data.empty


def report_date(settings: AppSettings, run_date: date) -> date:
    """The date the reports are for (D-1 of the run date by default)."""
    return run_date - timedelta(days=max(0, settings.report_day_offset))


def history_root(settings: AppSettings) -> Path:
    return resolve_path(settings.history_folder)


def _read_csv(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path, encoding="utf-8-sig", low_memory=False)
    except UnicodeDecodeError:
        return pd.read_csv(path, encoding="cp1252", low_memory=False)


def save_snapshot(settings: AppSettings, query_id: str, df: pd.DataFrame, day: date) -> Path | None:
    """Keep today's copy of a report so it can be D-1 tomorrow. Never raises."""
    if df is None or df.empty:
        return None
    try:
        folder = history_root(settings) / day.isoformat()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{query_id}.csv"
        tmp = path.with_suffix(".csv.tmp")
        df.to_csv(tmp, index=False, encoding="utf-8")
        tmp.replace(path)
        return path
    except Exception:  # the dashboard must keep working if the folder is read-only
        log.exception("Could not save the D-1 snapshot for '%s'", query_id)
        return None


def prune_history(settings: AppSettings, today: date) -> None:
    """Delete day folders older than history_keep_days. Never raises."""
    root = history_root(settings)
    if not root.is_dir() or settings.history_keep_days <= 0:
        return
    cutoff = today - timedelta(days=settings.history_keep_days)
    for d in root.iterdir():
        try:
            if d.is_dir() and date.fromisoformat(d.name) < cutoff:
                shutil.rmtree(d)
        except ValueError:
            continue  # not a day folder; leave it alone
        except Exception:
            log.exception("Could not delete old history folder %s", d.name)


def load_previous(settings: AppSettings, query_id: str, today: date) -> PreviousDay:
    """The day before `today` (the data date) for one report:
    history/<that day>/<id>.csv, else previous/<id>.csv."""
    yesterday = today - timedelta(days=1)
    if yesterday.month != today.month:
        return PreviousDay(note=f"No previous-day comparison on the 1st: MTD restarted this "
                                f"month ({yesterday:%d %b} is in the previous month).")
    hist = history_root(settings) / yesterday.isoformat() / f"{query_id}.csv"
    manual = resolve_path(settings.previous_day_folder) / f"{query_id}.csv"
    for path, origin in ((hist, "history"), (manual, "manual")):
        if not path.is_file():
            continue
        try:
            df = _read_csv(path)
        except Exception:
            log.exception("Could not read D-1 file %s", path)
            continue
        if df.empty:
            continue
        where = "saved by the app" if origin == "history" else f"from {settings.previous_day_folder}/"
        return PreviousDay(df, yesterday, origin,
                           f"Data for {today:%d %b %Y}; MTD compared with {yesterday:%d %b %Y} ({where}).")
    return PreviousDay(note=f"No data for {yesterday:%d %b %Y} yet: MTD% and Failed MTD% use the "
                            "FTD comparison until it arrives.")


# --------------------------------------------------------------------------- table model
def _col(df: pd.DataFrame, name: str | None) -> str | None:
    if not name:
        return None
    if name in df.columns:
        return name
    low = {str(c).strip().lower(): c for c in df.columns}
    hit = low.get(name.strip().lower())
    if hit is not None:
        return hit
    # "<1_Sec", "< 1 Sec", "<1 SEC" and "Failed_FTD%" / "Failed FTD%" are the same column
    loose = {_loose(c): c for c in df.columns}
    return loose.get(_loose(name))


def _loose(name) -> str:
    return "".join(ch for ch in str(name).lower() if ch not in " _\t")


def order_rows(data: pd.DataFrame, cfg: TableConfig) -> tuple[pd.DataFrame, list[str]]:
    """Put the rows in cfg.row_order (matched on key_columns, case-insensitive).
    Rows that are not listed keep their order and go after the listed ones."""
    if not cfg.row_order or not cfg.key_columns:
        return data, []
    keys = [_col(data, k) for k in cfg.key_columns]
    if any(k is None for k in keys):
        return data, []
    n = len(keys)
    rank = {}
    for i, entry in enumerate(cfg.row_order):
        rank.setdefault(tuple(v.strip().upper() for v in entry[:n]), i)
    row_keys = [tuple(str(v).strip().upper() for v in row)
                for row in data[keys].astype("string").fillna("").itertuples(index=False)]
    pos = [rank.get(k, len(rank) + j) for j, k in enumerate(row_keys)]
    out = data.iloc[sorted(range(len(data)), key=pos.__getitem__)].reset_index(drop=True)
    extra = [" / ".join(k) for k in row_keys if k not in rank]
    notes = ([f"Row(s) not in the usual report order, shown at the end: {', '.join(extra)}"]
             if extra else [])
    return out, notes


def _num(series: pd.Series) -> pd.Series:
    s = series.astype("string").str.replace("%", "", regex=False).str.replace(",", "", regex=False)
    return pd.to_numeric(s.str.strip(), errors="coerce")


def row_keys(df: pd.DataFrame, key_columns: tuple[str, ...]) -> pd.Series:
    """A key per row: the key columns (case-insensitive) plus the occurrence number,
    so a node that appears twice is matched with its own D-1 row, never merged."""
    cols = [c for c in (_col(df, k) for k in key_columns) if c is not None]
    if not cols:
        base = pd.Series([""] * len(df), index=df.index)
    else:
        base = df[cols].astype("string").fillna("").apply(
            lambda r: "|".join(v.strip().upper() for v in r), axis=1)
    occ = base.groupby(base).cumcount().astype(str)
    return base + "#" + occ


def fmt_percent(v) -> str:
    if pd.isna(v):
        return ""
    return f"{float(v):.2f}".rstrip("0").rstrip(".") + "%"


def fmt_value(v) -> str:
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


@dataclass
class ReportTable:
    query_id: str
    title: str
    headers: list[str]
    columns: list[str]                 # data column for each header
    cells: list[list[str]]             # display text
    tones: list[list[str]]             # "", good, warn, month
    previous: PreviousDay = field(default_factory=PreviousDay)
    notes: list[str] = field(default_factory=list)
    footer: str = ""

    def frame(self) -> pd.DataFrame:
        """The table as shown (for downloads)."""
        return pd.DataFrame(self.cells, columns=self.headers)

    def tone_counts(self) -> dict[str, int]:
        out = {GOOD: 0, WARN: 0, MONTH: 0}
        for row in self.tones:
            for t in row:
                if t in out:
                    out[t] += 1
        return out


def colour_task_rows(df: pd.DataFrame, cfg: TableConfig,
                     previous: PreviousDay | None = None) -> pd.DataFrame:
    """Tones for the FTD% / MTD% / Failed FTD% / Failed MTD% cells.

    Returns a frame with the same index as df and one column per coloured data
    column ("" = not coloured). See the module docstring for the rules.
    """
    tones = pd.DataFrame(index=df.index)
    ftd_c, mtd_c = _col(df, cfg.ftd_column), _col(df, cfg.mtd_column)
    fftd_c, fmtd_c = _col(df, cfg.failed_ftd_column), _col(df, cfg.failed_mtd_column)

    prev_vals: dict[str, pd.Series] = {}
    if previous is not None and previous.available:
        p = previous.data
        pk = row_keys(p, cfg.key_columns)
        for name in (cfg.mtd_column, cfg.failed_mtd_column):
            pc = _col(p, name)
            if name and pc is not None:
                prev_vals[name] = pd.Series(_num(p[pc]).values, index=pk.values)
    keys = row_keys(df, cfg.key_columns)

    def prev_for(name: str | None) -> pd.Series:
        s = prev_vals.get(name or "")
        if s is None:
            return pd.Series([float("nan")] * len(df), index=df.index)
        s = s[~s.index.duplicated()]
        return pd.Series(keys.map(s).values, index=df.index, dtype="float64")

    def tone(good: pd.Series, known: pd.Series) -> pd.Series:
        return pd.Series(["" if not k else (GOOD if g else WARN) for g, k in zip(good, known)],
                         index=df.index, dtype="object")

    if ftd_c and mtd_c:
        ftd, mtd = _num(df[ftd_c]), _num(df[mtd_c])
        base = tone(ftd >= mtd, ftd.notna() & mtd.notna())
        tones[ftd_c] = base
        prev = prev_for(cfg.mtd_column)
        d1 = tone(mtd >= prev, mtd.notna() & prev.notna())
        tones[mtd_c] = d1.where(d1 != "", base.where(mtd.notna(), ""))
    if fftd_c and fmtd_c:
        fftd, fmtd = _num(df[fftd_c]), _num(df[fmtd_c])
        base_f = tone(fftd <= fmtd, fftd.notna() & fmtd.notna())
        tones[fftd_c] = base_f
        prev = prev_for(cfg.failed_mtd_column)
        d1 = tone(~(fmtd > prev), fmtd.notna() & prev.notna())
        tones[fmtd_c] = d1.where(d1 != "", base_f.where(fmtd.notna(), ""))
    return tones


def d1_matches(df: pd.DataFrame, cfg: TableConfig, previous: PreviousDay) -> int:
    """How many of today's rows have a D-1 row."""
    if not previous.available:
        return 0
    return int(row_keys(df, cfg.key_columns).isin(set(row_keys(previous.data, cfg.key_columns))).sum())


def _compare_tone(data: pd.DataFrame, key0: str, rows: pd.Series, rule, cfg: TableConfig) -> str | None:
    """Sum of the rule's value columns in its row vs the compare_to row: less is warn."""
    keys = {k.upper() for k in cfg.key_columns}
    cols = [f for c in rule.columns if c.upper() not in keys and (f := _col(data, c))]
    other = data[key0].astype("string").str.strip().str.upper() == rule.compare_to.strip().upper()
    mine, theirs = rows.fillna(False).values, other.fillna(False).values
    if not cols or not mine.any() or not theirs.any():
        return None
    vals = data[cols].apply(_num)
    a, b = vals[mine].iloc[0], vals[theirs].iloc[0]
    if a.isna().all() or b.isna().all():
        return None
    return "warn" if a.sum() < b.sum() else "good"


def _to_dates(series: pd.Series) -> pd.Series:
    """Parse dates in any common format (format="mixed" needs pandas 2; older pandas guesses)."""
    try:
        return pd.to_datetime(series, errors="coerce", format="mixed")
    except (TypeError, ValueError):
        return pd.to_datetime(series, errors="coerce")


def _sort_and_dates(data: pd.DataFrame, cfg: TableConfig) -> pd.DataFrame:
    """table.sort (by value: dates and numbers sort properly) and table.date_columns."""
    if cfg.sort_column and (c := _col(data, cfg.sort_column)) is not None:
        key = _to_dates(data[c]) \
            if cfg.sort_column in cfg.date_columns else pd.to_numeric(data[c], errors="coerce")
        if key.isna().all():
            key = data[c].astype("string")
        data = data.assign(_k=key).sort_values("_k", ascending=not cfg.sort_descending,
                                                na_position="last", kind="stable")
        data = data.drop(columns="_k").reset_index(drop=True)
    for name in cfg.date_columns:
        c = _col(data, name)
        if c is None:
            continue
        d = _to_dates(data[c])
        data = data.copy()
        data[c] = [x.strftime(cfg.date_format) if pd.notna(x) else v for x, v in zip(d, data[c])]
    return data


def build_report_table(query_id: str, df: pd.DataFrame, cfg: TableConfig,
                       previous: PreviousDay | None = None) -> ReportTable:
    previous = previous or PreviousDay()
    data, notes = order_rows(df.reset_index(drop=True), cfg)
    data = _sort_and_dates(data, cfg)
    pairs = [(c, h) for c, h in cfg.columns] or [(str(c), str(c)) for c in data.columns]
    found = [(_col(data, c), h, c) for c, h in pairs]
    missing = [c for f, _, c in found if f is None]
    if missing:
        notes.append("Columns not in the data (left out): " + ", ".join(missing))
    present = [(f, h) for f, h, _ in found if f is not None]
    used = {f for f, _ in present}
    extra = [c for c in data.columns if c not in used]
    if cfg.columns and extra:
        notes.append("Extra columns in the data (shown at the end): " + ", ".join(map(str, extra)))
        present += [(c, str(c)) for c in extra]

    pct = {_col(data, c) for c in cfg.percent_columns} - {None}
    tones = pd.DataFrame(index=data.index)
    if cfg.colours_by_rules:
        tones = colour_task_rows(data, cfg, previous)
        if previous.available:
            n = d1_matches(data, cfg, previous)
            if n < len(data):
                notes.append(f"{len(data) - n} row(s) have no previous-day row; their MTD "
                             "cells use the FTD comparison.")
    key0 = _col(data, cfg.key_columns[0]) if cfg.key_columns else None
    for rule in cfg.highlights:
        if key0 is None:
            continue
        wanted = {r.strip().upper() for r in rule.rows}
        rows = data[key0].astype("string").str.strip().str.upper().isin(wanted)
        tone_now = rule.tone
        if rule.compare_to:
            tone_now = _compare_tone(data, key0, rows, rule, cfg) or rule.tone
        for c in rule.columns:
            f = _col(data, c)
            if f is None:
                continue
            if f not in tones.columns:
                tones[f] = ""
            tones.loc[rows.fillna(False).values, f] = tone_now

    cells, tone_rows = [], []
    for i in data.index:
        row, trow = [], []
        for f, _ in present:
            v = data.at[i, f]
            if f in pct:
                num = _num(pd.Series([v])).iloc[0]
                row.append(fmt_percent(num) if pd.notna(num) else fmt_value(v))
            else:
                row.append(fmt_value(v))
            t = tones.at[i, f] if f in tones.columns else ""
            trow.append(t if isinstance(t, str) else "")
        cells.append(row)
        tone_rows.append(trow)
    return ReportTable(query_id, cfg.title, [h for _, h in present], [f for f, _ in present],
                       cells, tone_rows, previous, notes, cfg.footer)


# --------------------------------------------------------------------------- HTML
def render_html(t: ReportTable) -> str:
    """The table as HTML (classes styled in themes/base.css). All text is escaped."""
    e = html.escape
    head = "".join(f"<th>{e(h)}</th>" for h in t.headers)
    body = []
    for row, tones in zip(t.cells, t.tones):
        tds = "".join(f"<td class='rpt-{tone}'>{e(v)}</td>" if tone else f"<td>{e(v)}</td>"
                      for v, tone in zip(row, tones))
        body.append(f"<tr>{tds}</tr>")
    foot = (f"<div class='rpt-foot'>{e(t.footer)}</div>" if t.footer else "")
    return (f"<div class='rpt' data-report='{e(t.query_id)}'>"
            f"<div class='rpt-title'>{e(t.title)}</div>"
            f"<div class='rpt-scroll'><table class='rpt-table'><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table></div>{foot}</div>")
