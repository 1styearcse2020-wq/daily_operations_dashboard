"""Report check engine for System Highlights.

Conditions live in src/report_rules.py (one entry per report and graph). This
module only evaluates them; it contains no business limits.

Status rules:
* any condition not met            -> Not correct
* any condition raised an error    -> Check error (also highlighted)
* all conditions met               -> Correct
* no conditions defined            -> No conditions yet (never assumed correct)
* report did not load              -> Not published
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import pandas as pd

from src.backend.errors import sanitize_error
from src.logger import get_logger
from src.models import (CheckStatus, ConditionResult, GraphCheck, QueryResult, ReportCheck,
                        SummaryReport, TimeWindow)

log = get_logger("report_checks")


@dataclass(frozen=True)
class CheckContext:
    """Everything a condition can look at for one report."""

    query_id: str
    data: pd.DataFrame                 # raw rows exactly as fetched (DB or CSV)
    standardized: pd.DataFrame         # this report's rows in the standard model
    summary: SummaryReport | None      # per-node view for summary reports, else None
    window: TimeWindow


@dataclass(frozen=True)
class Condition:
    """One rule. `check` returns True when the condition is met (report is correct)."""

    name: str
    check: Callable[[CheckContext], bool]
    description: str = ""


@dataclass(frozen=True)
class ReportRules:
    """Graphs shown for a report and the conditions that decide if it is correct."""

    graphs: dict[str, str] = field(default_factory=dict)          # graph_id -> title
    report_conditions: list[Condition] = field(default_factory=list)
    graph_conditions: dict[str, list[Condition]] = field(default_factory=dict)


def _evaluate(conditions: list[Condition], ctx: CheckContext) -> list[ConditionResult]:
    out = []
    for cond in conditions:
        try:
            out.append(ConditionResult(cond.name, cond.description, passed=bool(cond.check(ctx))))
        except Exception as exc:  # a broken rule must not break the page
            log.exception("Condition '%s' for '%s' raised", cond.name, ctx.query_id)
            out.append(ConditionResult(cond.name, cond.description, passed=None,
                                       error=sanitize_error(exc)))
    return out


def _status(results: list[ConditionResult]) -> CheckStatus:
    if not results:
        return CheckStatus.NO_CONDITIONS
    if any(r.passed is False for r in results):
        return CheckStatus.NOT_CORRECT
    if any(r.passed is None for r in results):
        return CheckStatus.CHECK_ERROR
    return CheckStatus.CORRECT


def run_checks(result: QueryResult, rules: ReportRules | None, ctx: CheckContext) -> ReportCheck:
    rules = rules or ReportRules()
    if result.succeeded_at is None:
        graphs = [GraphCheck(g, t, CheckStatus.NOT_PUBLISHED) for g, t in rules.graphs.items()]
        return ReportCheck(result.query_id, result.display_name, CheckStatus.NOT_PUBLISHED,
                           graphs=graphs)
    report_results = _evaluate(rules.report_conditions, ctx)
    graphs = []
    for gid, title in rules.graphs.items():
        g_results = _evaluate(rules.graph_conditions.get(gid, []), ctx)
        graphs.append(GraphCheck(gid, title, _status(g_results), g_results))
    all_results = report_results + [c for g in graphs for c in g.conditions]
    return ReportCheck(result.query_id, result.display_name, _status(all_results),
                       report_results, graphs)
