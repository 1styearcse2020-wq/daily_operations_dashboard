"""Conditions that decide whether each report (and each of its graphs) is correct.

THIS IS THE FILE TO EDIT when you define your rules. Every condition list is
empty on purpose: until you add conditions, a report shows "No conditions yet"
and is never assumed correct. System Highlights lists only reports that failed
to fetch or have a condition that is not met (or errors).

How to add a condition
----------------------
A Condition has a name, an optional description and a `check` function that
receives a CheckContext and returns True when the report is CORRECT:

    ctx.data          raw rows as fetched (pandas DataFrame, DB/CSV column names)
    ctx.standardized  this report's rows in the standard model
                      (status, record_count, record_date, record_time, ...)
    ctx.summary       per-node view for summary reports (task_performance):
                      ctx.summary.nodes has node_label, total, failed, successful,
                      failed_pct, the bucket columns and FTD%/MTD% metrics;
                      ctx.summary.buckets has bucket, record_count
    ctx.window        today's start_of_day / end_of_day / now

Example (NOT active, the numbers are illustrative only):

    Condition(
        name="Report is not empty",
        description="At least one row was returned",
        check=lambda ctx: len(ctx.data) > 0,
    )

Put report-wide conditions in `report_conditions`, and conditions about one
graph in `graph_conditions[<graph_id>]`, so that graph is outlined in red.
"""
from __future__ import annotations

from src.report_checks import Condition, ReportRules

__all__ = ["Condition", "ReportRules", "REPORT_RULES"]  # Condition is used when you add rules

REPORT_RULES: dict[str, ReportRules] = {
    # Task Performance - Day Report (ilink.TASK_PERFORMANCE_DAY_REPORT)
    "task_day": ReportRules(
        graphs={},
        report_conditions=[
            # TODO: add conditions provided by the business
        ],
        graph_conditions={},
    ),

    # Task Performance - Night Report (ilink.TASK_PERFORMANCE_NIGHT_REPORT)
    "task_night": ReportRules(
        graphs={},
        report_conditions=[
            # TODO: add conditions provided by the business
        ],
        graph_conditions={},
    ),

    # Nokia Task Performance, Overall (ilink.TASK_PERFORMANCE_REPORT_NEW)
    # The report is shown as one table (no graphs); use report_conditions.
    "task_performance": ReportRules(
        graphs={},
        report_conditions=[
            # TODO: add conditions provided by the business
        ],
        graph_conditions={},
    ),

    # Non-Field Order Report (ilink.nonfield_order_report)
    "nonfield_order": ReportRules(
        graphs={},
        report_conditions=[
            # TODO: add conditions provided by the business
        ],
        graph_conditions={},
    ),
}
