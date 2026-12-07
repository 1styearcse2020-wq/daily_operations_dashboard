"""Pure pandas transformations: standardization, KPIs, chart data and filters.

No I/O here, so everything is unit-testable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
from typing import Iterable

import pandas as pd

from src.config import QueryConfig
from src.models import STANDARD_COLUMNS, QueryResult, RecordStatus, SummaryReport


def _find_column(df: pd.DataFrame, name: str | None) -> str | None:
    """Case-insensitive column lookup (Oracle reports names upper-case)."""
    if not name:
        return None
    lookup = {str(c).upper(): c for c in df.columns}
    return lookup.get(name.upper())


def map_status(series: pd.Series, mapping: dict[str, tuple[str, ...]]) -> pd.Series:
    """Map raw status values to Successful / Failed / Pending / Other."""
    norm = series.astype("string").str.strip().str.upper()
    out = pd.Series(RecordStatus.OTHER.value, index=series.index, dtype="object")
    for key, label in (("successful", RecordStatus.SUCCESSFUL), ("failed", RecordStatus.FAILED),
                       ("pending", RecordStatus.PENDING)):
        values = set(mapping.get(key, ()))
        if values:
            out[norm.isin(values).fillna(False).astype(bool)] = label.value
    out[series.isna()] = RecordStatus.OTHER.value
    return out


def standardize_query_result(result: QueryResult, query: QueryConfig) -> pd.DataFrame:
    """Convert a raw query result into the standard model. Raw data is kept separately."""
    df = result.data
    if df is None or df.empty:
        return pd.DataFrame(columns=STANDARD_COLUMNS)
    n = len(df)
    out = pd.DataFrame(index=range(n))
    out["source_name"] = result.display_name
    out["source_type"] = result.source_type
    ts_col = _find_column(df, query.timestamp_column or query.date_filter.column)
    if ts_col is not None:
        ts = pd.to_datetime(df[ts_col].reset_index(drop=True), errors="coerce")
        out["record_date"] = ts.dt.date
        out["record_time"] = ts.dt.time
    else:
        out["record_date"] = None
        out["record_time"] = None
    out["category"] = result.category
    st_col = _find_column(df, query.status_column)
    if st_col is not None:
        out["status"] = map_status(df[st_col].reset_index(drop=True), query.status_mapping).values
    else:
        out["status"] = RecordStatus.UNKNOWN.value
    cnt_col = _find_column(df, query.count_column)
    if cnt_col is not None:
        out["record_count"] = pd.to_numeric(df[cnt_col].reset_index(drop=True),
                                            errors="coerce").fillna(0).values
    else:
        out["record_count"] = 1
    desc_col = _find_column(df, query.description_column)
    out["description"] = (df[desc_col].astype("string").fillna("").values
                          if desc_col is not None else "")
    ref_col = _find_column(df, query.reference_column)
    if ref_col is not None:
        out["raw_reference"] = df[ref_col].astype("string").fillna("").values
    else:
        out["raw_reference"] = [f"{result.query_id}#{i + 1}" for i in range(n)]
    out["fetched_at"] = result.succeeded_at
    return out[STANDARD_COLUMNS]


# --------------------------------------------------------------------------- summary reports
def build_summary(result: QueryResult, query: QueryConfig) -> SummaryReport | None:
    """Interpret a pre-aggregated report (one row per node).

    Rules (documented in README):
    * Total = TOTAL column, Failed = Failed column, Successful = Total - Failed.
    * Rows are never merged: a node that appears more than once keeps one row per
      occurrence, labelled "<node> (row N)", and is reported as a data-quality issue.
    * Blank numeric values are treated as 0 for totals and reported; blank metric
      values (e.g. percentages) stay blank and are never recomputed.
    Returns None when the configured key columns are missing (caller falls back to rows).
    """
    s = query.summary
    df = result.data
    if s is None or df is None or df.empty:
        return None
    dim = _find_column(df, s.dimension_column)
    tot = _find_column(df, s.total_column)
    fail = _find_column(df, s.failed_column)
    issues: list[str] = []
    if dim is None or tot is None:
        missing = [c for c, f in ((s.dimension_column, dim), (s.total_column, tot)) if f is None]
        issues.append("Summary mapping not applied, columns missing: " + ", ".join(missing))
        result.warnings.extend(issues)
        return None
    if s.failed_column and fail is None:
        issues.append(f"Failed column '{s.failed_column}' not found; Failed treated as unknown")

    data = df.reset_index(drop=True)
    node = data[dim].astype("string").fillna("(blank)").str.strip()
    row_no = pd.Series(range(1, len(data) + 1))
    dup_mask = node.duplicated(keep=False)
    label = node.where(~dup_mask, node + " (row " + row_no.astype(str) + ")")
    for name, grp in node[dup_mask].groupby(node[dup_mask]):
        rows = ", ".join(str(r) for r in row_no[grp.index])
        issues.append(f"Duplicate {s.dimension_label.lower()} '{name}' appears {len(grp)} times "
                      f"(data rows {rows}). Shown separately, not merged. TODO: confirm with "
                      "the report owner which row is correct.")

    def num(col: str, what: str) -> pd.Series:
        raw = data[col]
        vals = pd.to_numeric(raw, errors="coerce")
        blank = vals.isna()
        if blank.any():
            issues.append(f"Blank/non-numeric {what} '{col}' for: "
                          + ", ".join(label[blank].tolist()) + " (counted as 0)")
        return vals.fillna(0)

    total = num(tot, "total")
    failed = num(fail, "failed count") if fail is not None else None
    nodes = pd.DataFrame({"row_number": row_no, "node": node, "node_label": label,
                          "duplicate": dup_mask, "total": total})
    if failed is not None:
        nodes["failed"] = failed
        nodes["successful"] = total - failed
        nodes["failed_pct"] = (failed / total.where(total != 0) * 100).round(2)
        neg = nodes["successful"] < 0
        if neg.any():
            issues.append("Failed exceeds total for: " + ", ".join(label[neg].tolist()))

    bucket_cols = [(c, _find_column(data, c)) for c in s.bucket_columns]
    missing_b = [c for c, f in bucket_cols if f is None]
    if missing_b:
        issues.append("Latency bucket columns not found: " + ", ".join(missing_b))
    present = [(c, f) for c, f in bucket_cols if f is not None]
    bucket_vals = {c: pd.to_numeric(data[f], errors="coerce").fillna(0) for c, f in present}
    for c, v in bucket_vals.items():
        nodes[c] = v
    if present and s.check_total and failed is not None and not missing_b:
        expected = sum(bucket_vals.values()) + failed
        bad = (expected - total).abs() > 0.5
        if bad.any():
            issues.append("Total does not equal sum of buckets + Failed for: "
                          + ", ".join(label[bad].tolist()))

    metrics: list[str] = []
    for c in s.metric_columns:
        f = _find_column(data, c)
        if f is None:
            issues.append(f"Metric column '{c}' not found")
            continue
        vals = pd.to_numeric(data[f], errors="coerce")
        blank = vals.isna()
        if blank.any():
            issues.append(f"Blank '{c}' for: " + ", ".join(label[blank].tolist())
                          + " (left blank, not recomputed)")
        nodes[c] = vals
        metrics.append(c)

    buckets = pd.DataFrame({"bucket": list(bucket_vals),
                            "record_count": [float(v.sum()) for v in bucket_vals.values()]})
    by_node = (nodes.melt(id_vars=["node_label"], value_vars=list(bucket_vals),
                          var_name="bucket", value_name="record_count")
               if bucket_vals else pd.DataFrame(columns=["node_label", "bucket", "record_count"]))
    return SummaryReport(query_id=result.query_id, display_name=result.display_name,
                         dimension_label=s.dimension_label, nodes=nodes, buckets=buckets,
                         bucket_by_node=by_node, metric_columns=metrics, issues=issues)


def standardize_summary(result: QueryResult, summary: SummaryReport) -> pd.DataFrame:
    """Standard model for a summary report: per node one Successful and one Failed row."""
    n = summary.nodes
    rows = []
    has_failed = "failed" in n.columns
    for r in n.itertuples(index=False):
        ref = f"{result.query_id}:{r.node_label}"
        if has_failed:
            parts = ((RecordStatus.SUCCESSFUL.value, r.successful), (RecordStatus.FAILED.value, r.failed))
        else:
            parts = ((RecordStatus.UNKNOWN.value, r.total),)
        for status, count in parts:
            rows.append({"source_name": result.display_name, "source_type": result.source_type,
                         "record_date": None, "record_time": None, "category": result.category,
                         "status": status, "record_count": float(count),
                         "description": f"{summary.dimension_label}: {r.node_label}",
                         "raw_reference": ref, "fetched_at": result.succeeded_at})
    return pd.DataFrame(rows, columns=STANDARD_COLUMNS)


def combine(frames: Iterable[pd.DataFrame]) -> pd.DataFrame:
    frames = [f for f in frames if f is not None and not f.empty]
    if not frames:
        return pd.DataFrame(columns=STANDARD_COLUMNS)
    return pd.concat(frames, ignore_index=True)


# --------------------------------------------------------------------------- KPIs
@dataclass
class Kpis:
    total_records: float = 0
    successful: float | None = None
    failed: float | None = None
    pending: float | None = None
    status_configured: bool = False


def compute_kpis(std: pd.DataFrame, pending_supported: bool = True) -> Kpis:
    """KPIs from the standard model.

    pending_supported=False when no loaded source can report a pending state
    (e.g. only summary reports with TOTAL/Failed), so Pending shows "—" instead of 0.
    """
    if std is None or std.empty:
        return Kpis()
    total = float(pd.to_numeric(std["record_count"], errors="coerce").fillna(0).sum())
    configured = bool((std["status"] != RecordStatus.UNKNOWN.value).any())
    if not configured:
        return Kpis(total_records=total)
    by = std.groupby("status")["record_count"].sum()
    return Kpis(total_records=total,
                successful=float(by.get(RecordStatus.SUCCESSFUL.value, 0)),
                failed=float(by.get(RecordStatus.FAILED.value, 0)),
                pending=(float(by.get(RecordStatus.PENDING.value, 0)) if pending_supported
                         else None),
                status_configured=True)


def hourly_trend(std: pd.DataFrame, today: date | None = None) -> pd.DataFrame:
    """Records per hour (only rows with a known time; optionally only today)."""
    if std is None or std.empty or std["record_time"].isna().all():
        return pd.DataFrame(columns=["hour", "source_name", "record_count"])
    df = std.dropna(subset=["record_time"])
    if today is not None:
        df = df[df["record_date"] == today]
    if df.empty:
        return pd.DataFrame(columns=["hour", "source_name", "record_count"])
    df = df.assign(hour=df["record_time"].map(lambda t: t.hour))
    return (df.groupby(["hour", "source_name"], as_index=False)["record_count"].sum()
              .sort_values("hour"))


def status_distribution(std: pd.DataFrame) -> pd.DataFrame:
    if std is None or std.empty or (std["status"] == RecordStatus.UNKNOWN.value).all():
        return pd.DataFrame(columns=["status", "record_count"])
    return std.groupby("status", as_index=False)["record_count"].sum()


def source_counts(std: pd.DataFrame) -> pd.DataFrame:
    if std is None or std.empty:
        return pd.DataFrame(columns=["source_name", "record_count"])
    return (std.groupby("source_name", as_index=False)["record_count"].sum()
              .sort_values("record_count", ascending=False))


# --------------------------------------------------------------------------- filters
@dataclass
class FilterSpec:
    record_date: date | None = None
    time_from: time | None = None
    time_to: time | None = None
    sources: list[str] = field(default_factory=list)
    source_types: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    search: str = ""


def apply_filters(std: pd.DataFrame, spec: FilterSpec) -> pd.DataFrame:
    if std is None or std.empty:
        return pd.DataFrame(columns=STANDARD_COLUMNS)
    mask = pd.Series(True, index=std.index)
    if spec.record_date is not None:
        mask &= std["record_date"] == spec.record_date
    if spec.time_from is not None or spec.time_to is not None:
        t = std["record_time"]
        has_t = t.notna()
        tm = pd.Series(True, index=std.index)
        if spec.time_from is not None:
            tm &= t.map(lambda v: v is not None and not pd.isna(v) and v >= spec.time_from)
        if spec.time_to is not None:
            tm &= t.map(lambda v: v is not None and not pd.isna(v) and v <= spec.time_to)
        mask &= has_t & tm
    for col, values in (("source_name", spec.sources), ("source_type", spec.source_types),
                        ("category", spec.categories), ("status", spec.statuses)):
        if values:
            mask &= std[col].isin(values)
    if spec.search.strip():
        needle = spec.search.strip().lower()
        text = (std[["source_name", "category", "status", "description", "raw_reference"]]
                .astype("string").fillna("").agg(" ".join, axis=1).str.lower())
        mask &= text.str.contains(needle, regex=False)
    return std[mask.astype(bool)]


def search_frame(df: pd.DataFrame, needle: str) -> pd.DataFrame:
    """Free-text search across all columns of a source-specific frame."""
    if df is None or df.empty or not needle.strip():
        return df
    n = needle.strip().lower()
    text = df.astype("string").fillna("").agg(" ".join, axis=1).str.lower()
    return df[text.str.contains(n, regex=False)]


def truncate(df: pd.DataFrame, max_rows: int) -> tuple[pd.DataFrame, bool]:
    if df is None:
        return pd.DataFrame(), False
    if len(df) > max_rows:
        return df.head(max_rows), True
    return df, False
