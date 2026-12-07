"""Graph builders shared by every screen and by System Highlights.

Every graph has an id (see GRAPHS at the bottom). config/layout.yaml places
graphs on screens by id, and src/report_rules.py attaches conditions by id.

Two kinds of graph:
* summary graphs need a summary report (report_shape: summary), e.g. per node;
* row graphs work for any report, from its standardized rows.

Builders return a Plotly figure, or None when the data needed is missing.
Colours come from the theme.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from src.data_transformer import hourly_trend as _hourly_trend
from src.data_transformer import status_distribution
from src.models import DashboardData, RecordStatus, SummaryReport
from src.theme import Theme


def _style(fig: go.Figure, theme: Theme, height: int, mini: bool) -> go.Figure:
    fig.update_layout(**theme.plotly_layout())
    fig.update_traces(marker_line_width=0)
    if mini:
        fig.update_layout(height=height, margin=dict(l=4, r=4, t=4, b=4), showlegend=False,
                          title=None)
        fig.update_xaxes(visible=False)
        fig.update_yaxes(visible=False)
    else:
        fig.update_layout(height=height, margin=dict(l=10, r=28, t=56, b=10),
                          title=dict(y=0.97, yanchor="top"))
    return fig


def volume_by_node(summary: SummaryReport, theme: Theme, mini: bool = False,
                   highlight: bool = False) -> go.Figure | None:
    nodes = summary.nodes
    order = nodes.sort_values("total")["node_label"].tolist()
    fig = px.bar(nodes, x="total", y="node_label", orientation="h",
                 title=None if mini else f"Total volume by {summary.dimension_label.lower()}",
                 labels={"total": "Records", "node_label": summary.dimension_label},
                 color_discrete_sequence=[theme.series[0]])
    fig.update_yaxes(categoryorder="array", categoryarray=order)
    return _style(fig, theme, 140 if mini else max(320, 22 * len(nodes) + 120), mini)


def failed_by_node(summary: SummaryReport, theme: Theme, mini: bool = False,
                   highlight: bool = False) -> go.Figure | None:
    nodes = summary.nodes
    if "failed" not in nodes.columns:
        return None
    order = nodes.sort_values("total")["node_label"].tolist()
    fig = px.bar(nodes, x="failed", y="node_label", orientation="h",
                 title=None if mini else f"Failed by {summary.dimension_label.lower()}",
                 labels={"failed": "Failed", "node_label": summary.dimension_label,
                         "failed_pct": "Failed %"},
                 hover_data={"failed_pct": True, "total": True},
                 color_discrete_sequence=[theme.charts.get("failed", "#C8001A")])
    fig.update_yaxes(categoryorder="array", categoryarray=order)
    return _style(fig, theme, 140 if mini else max(320, 22 * len(nodes) + 120), mini)


def latency_distribution(summary: SummaryReport, theme: Theme, mini: bool = False,
                         highlight: bool = False, node: str | None = None) -> go.Figure | None:
    if summary.buckets.empty:
        return None
    if node:
        bdf = summary.bucket_by_node[summary.bucket_by_node["node_label"] == node][
            ["bucket", "record_count"]]
        title = f"Latency bucket distribution: {node}"
    else:
        bdf, title = summary.buckets, "Latency bucket distribution (all nodes)"
    fig = px.bar(bdf, x="bucket", y="record_count", title=None if mini else title,
                 labels={"bucket": "Response time bucket", "record_count": "Records"},
                 color_discrete_sequence=[theme.series[0]])
    fig.update_xaxes(categoryorder="array", categoryarray=list(summary.buckets["bucket"]))
    return _style(fig, theme, 140 if mini else 340, mini)


def _metric_pair_by_node(summary: SummaryReport, theme: Theme, mini: bool, failed: bool,
                         title: str) -> go.Figure | None:
    """Grouped bars of the report's own % columns per node, e.g. FTD% next to MTD%.

    Uses metric_columns from config/queries.yaml: names starting with "Failed" when
    failed=True, the others when failed=False. Blank cells in the CSV stay blank
    (no bar) and are listed in the data-quality notes, never recomputed.
    """
    cols = [c for c in summary.metric_columns
            if c in summary.nodes.columns and c.lower().startswith("failed") == failed]
    if not cols or summary.nodes[cols].isna().all().all():
        return None
    nodes = summary.nodes
    order = nodes.sort_values("total")["node_label"].tolist()
    long = nodes.melt(id_vars=["node_label"], value_vars=cols, var_name="Metric", value_name="Percent")
    fig = px.bar(long, x="Percent", y="node_label", color="Metric", orientation="h", barmode="group",
                 title=None if mini else title,
                 labels={"node_label": summary.dimension_label, "Percent": "%"},
                 color_discrete_sequence=([theme.charts.get("failed", "#C8001A"), theme.series[-1]]
                                          if failed else theme.series))
    fig.update_yaxes(categoryorder="array", categoryarray=order)
    fig = _style(fig, theme, 140 if mini else max(360, 34 * len(nodes) + 160), mini)
    if not mini:  # legend under the plot so it never covers the title
        fig.update_layout(legend=dict(orientation="h", y=-0.06, yanchor="top", x=0, title=None),
                          margin=dict(b=70))
    return fig


def ftd_vs_mtd(summary: SummaryReport, theme: Theme, mini: bool = False,
               highlight: bool = False) -> go.Figure | None:
    return _metric_pair_by_node(summary, theme, mini, False,
                                f"FTD% vs MTD% by {summary.dimension_label.lower()}")


def failed_pct_ftd_vs_mtd(summary: SummaryReport, theme: Theme, mini: bool = False,
                          highlight: bool = False) -> go.Figure | None:
    return _metric_pair_by_node(summary, theme, mini, True,
                                f"Failed % (FTD vs MTD) by {summary.dimension_label.lower()}")


def status_breakdown(rows: pd.DataFrame, theme: Theme, mini: bool = False,
                     title: str = "Records by status") -> go.Figure | None:
    """Records per status for one report (needs status_column, or a summary report)."""
    if rows.empty or (rows["status"] == RecordStatus.UNKNOWN.value).all():
        return None
    dist = status_distribution(rows)
    fig = px.bar(dist, x="status", y="record_count", color="status", title=None if mini else title,
                 labels={"record_count": "Records", "status": "Status"},
                 color_discrete_map=theme.status_color_map())
    fig.update_layout(showlegend=False)
    if not mini:
        fig.update_traces(texttemplate="%{y:,.0f}", textposition="outside", cliponaxis=False)
    return _style(fig, theme, 140 if mini else 340, mini)


def hourly_records(rows: pd.DataFrame, theme: Theme, mini: bool = False,
                   title: str = "Records per hour today", today=None) -> go.Figure | None:
    """Records per hour for one report (needs timestamp_column)."""
    trend = _hourly_trend(rows, today=today)
    if trend.empty:
        return None
    trend = (trend.groupby("hour", as_index=False)["record_count"].sum()
             .set_index("hour").reindex(range(24), fill_value=0).reset_index())
    fig = px.line(trend, x="hour", y="record_count", title=None if mini else title,
                  labels={"hour": "Hour of day", "record_count": "Records"},
                  color_discrete_sequence=[theme.series[0]])
    fig.update_traces(line_width=2)
    return _style(fig, theme, 140 if mini else 340, mini)


@dataclass(frozen=True)
class GraphSpec:
    title: str
    needs_summary: bool
    builder: Callable[..., go.Figure | None]
    missing_note: str  # shown when the builder has nothing to draw


# graph_id -> spec. Add a builder above and register it here to make a new graph
# available to config/layout.yaml and src/report_rules.py.
GRAPHS: dict[str, GraphSpec] = {
    "volume_by_node": GraphSpec("Total volume by node", True, volume_by_node,
                                "No node rows in this report."),
    "failed_by_node": GraphSpec("Failed by node", True, failed_by_node,
                                "No Failed column is mapped for this report."),
    "latency_distribution": GraphSpec("Latency distribution", True, latency_distribution,
                                      "No latency buckets are configured for this report."),
    "ftd_vs_mtd": GraphSpec("FTD% vs MTD% by node", True, ftd_vs_mtd,
                            "No FTD% / MTD% metric_columns are configured for this report."),
    "failed_pct_ftd_vs_mtd": GraphSpec("Failed % FTD vs MTD by node", True, failed_pct_ftd_vs_mtd,
                                       "No Failed_FTD% / Failed_MTD% metric_columns are configured."),
    "status_breakdown": GraphSpec("Records by status", False, status_breakdown,
                                  "Needs a status_column in config/queries.yaml."),
    "hourly_trend": GraphSpec("Records per hour today", False, hourly_records,
                              "Needs a timestamp_column in config/queries.yaml."),
}
SUMMARY_GRAPHS = {k: v.builder for k, v in GRAPHS.items() if v.needs_summary}


def report_rows(data: DashboardData, report_id: str) -> pd.DataFrame:
    """Standardized rows of one report."""
    res = data.query_results.get(report_id)
    std = data.standardized
    if res is None or std.empty:
        return std.iloc[0:0] if not std.empty else std
    return std[std["source_name"] == res.display_name]


def build_report_graph(graph_id: str, report_id: str, data: DashboardData, theme: Theme,
                       mini: bool = False, **kw) -> go.Figure | None:
    """Build any graph for any report; None when the report cannot provide it."""
    spec = GRAPHS.get(graph_id)
    if spec is None:
        return None
    if spec.needs_summary:
        summary = data.summaries.get(report_id)
        return spec.builder(summary, theme, mini=mini, **kw) if summary is not None else None
    if graph_id == "hourly_trend":
        kw.setdefault("today", data.window.start_of_day.date())
    return spec.builder(report_rows(data, report_id), theme, mini=mini, **kw)


def build_graph(graph_id: str, summary: SummaryReport | None, theme: Theme,
                mini: bool = False) -> go.Figure | None:
    """Summary graphs only (kept for callers that already hold a SummaryReport)."""
    builder = SUMMARY_GRAPHS.get(graph_id)
    if builder is None or summary is None:
        return None
    return builder(summary, theme, mini=mini)
