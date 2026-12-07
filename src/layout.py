"""Screen layout: which reports and graphs appear on which screen.

Read from config/layout.yaml, so moving a report between screens is a config
change, not a code change. Validated at startup: an unknown report id, graph
id, or a summary-only graph on a row report stops the app with a clear message.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.config import AppConfig, ConfigError, _read_yaml, resolve_path
from src.report_graphs import GRAPHS

LAYOUT_FILE = "config/layout.yaml"

# Built-in screens: key -> (title, page file). Custom screens use the generic renderer.
BUILTIN_SCREENS = {
    "overview": "Overview",
    "db_monitoring": "DB Monitoring",
    "detailed_data": "Detailed Data",
    "source_health": "Source Health",
    "report_breakdown": "Report Breakdown",
    "nokia_live": "Nokia Live",          # its report tables: screens.nokia_live in layout.yaml
}
# Built-in pages listed in a program's section of the side panel (after the
# section's screens from config/layout.yaml): key -> (title, section).
PROGRAM_PAGES = {
    "nokia_live": ("Nokia Live", "Nokia OSS"),
    "nokia_jobs_v2": ("Nokia Jobs", "Nokia OSS"),          # Order Repush
    "nokia_jobs": ("Nokia Jobs (Backup)", "Nokia OSS"),    # the first Nokia Jobs page, unchanged
}
RESERVED_KEYS = {"system_highlights", "nokia_jobs", "nokia_jobs_v2", "order_status"}
# Reports built from the raw ticket export (src/ticket_reports.py, config/ticket_reports.yaml)
TICKET_REPORTS = ("ticket_ageing", "ticket_category")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


@dataclass(frozen=True)
class ReportPanel:
    report: str
    graphs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Screen:
    key: str
    title: str
    icon: str = "insights"
    builtin: bool = False
    reports: tuple[ReportPanel, ...] = ()
    section: str = ""          # side-panel section, e.g. "Nokia OSS" (new screens only)
    view: str = "stacked"      # stacked = all report tables on one page; tabs = one tab per report
    ticket_reports: tuple[str, ...] = ()   # ticket_ageing, ticket_category (shown after the reports)

    @property
    def url_path(self) -> str:
        return self.key.replace("_", "-")


@dataclass(frozen=True)
class Layout:
    screens: dict[str, Screen] = field(default_factory=dict)

    def screen(self, key: str) -> Screen:
        return self.screens.get(key) or Screen(key, BUILTIN_SCREENS.get(key, key), builtin=True)

    def custom_screens(self) -> list[Screen]:
        return [s for s in self.screens.values() if not s.builtin]

    def screens_for_report(self, report_id: str) -> list[str]:
        return [s.key for s in self.screens.values() if any(p.report == report_id for p in s.reports)]


def _parse_panel(screen: str, i: int, raw, cfg: AppConfig) -> ReportPanel:
    where = f"config/layout.yaml: screens.{screen}.reports[{i}]"
    if isinstance(raw, str):  # shorthand: just the report id, no graphs
        raw = {"report": raw}
    if not isinstance(raw, dict) or not raw.get("report"):
        raise ConfigError(f"{where} needs 'report: <report id>'")
    rid = str(raw["report"])
    if rid not in cfg.queries:
        known = ", ".join(sorted(cfg.queries)) or "(none)"
        raise ConfigError(f"{where}: unknown report '{rid}'. Known reports: {known}")
    graphs = raw.get("graphs") or []
    if isinstance(graphs, str):
        graphs = [graphs]
    for g in graphs:
        spec = GRAPHS.get(g)
        if spec is None:
            raise ConfigError(f"{where}: unknown graph '{g}'. Available: {', '.join(GRAPHS)}")
        if spec.needs_summary and cfg.queries[rid].report_shape != "summary":
            raise ConfigError(f"{where}: graph '{g}' needs a summary report, "
                              f"but '{rid}' has report_shape: rows")
    return ReportPanel(rid, tuple(str(g) for g in graphs))


def load_layout(cfg: AppConfig, path: str | None = None) -> Layout:
    """Parse and validate the layout. A missing file means no report panels."""
    file = resolve_path(path or LAYOUT_FILE)
    raw = _read_yaml(file) if file.is_file() else {}
    screens_raw = (raw or {}).get("screens") or {}
    if not isinstance(screens_raw, dict):
        raise ConfigError("config/layout.yaml: 'screens' must be a mapping of screen keys")
    screens: dict[str, Screen] = {}
    for key, body in screens_raw.items():
        key = str(key)
        body = body or {}
        if key in RESERVED_KEYS or not _KEY_RE.match(key):
            raise ConfigError(f"config/layout.yaml: invalid screen key '{key}' "
                              "(use lowercase letters, digits and _; system_highlights and "
                              "nokia_jobs, nokia_jobs_v2, order_status are reserved)")
        builtin = key in BUILTIN_SCREENS
        title = str(body.get("title") or BUILTIN_SCREENS.get(key) or "")
        if not title:
            raise ConfigError(f"config/layout.yaml: new screen '{key}' needs a title")
        panels = tuple(_parse_panel(key, i, p, cfg) for i, p in enumerate(body.get("reports") or []))
        view = str(body.get("view") or "stacked").lower()
        if view not in ("stacked", "tabs"):
            raise ConfigError(f"config/layout.yaml: screens.{key}.view must be 'stacked' or 'tabs'")
        tickets = body.get("ticket_reports") or []
        tickets = [tickets] if isinstance(tickets, str) else list(tickets)
        for t in tickets:
            if t not in TICKET_REPORTS:
                raise ConfigError(f"config/layout.yaml: screens.{key}.ticket_reports: unknown "
                                  f"'{t}'. Available: {', '.join(TICKET_REPORTS)}")
        screens[key] = Screen(key, title, str(body.get("icon") or "insights"), builtin, panels,
                              str(body.get("section") or ""), view, tuple(map(str, tickets)))
    return Layout(screens)


# ------------------------------------------------------------------ left navigation
@dataclass(frozen=True)
class NavEntry:
    key: str
    title: str
    section: str          # "" = top of the side panel (Overview)


def nav_entries(layout: Layout) -> list[NavEntry]:
    """Every page of the left navigation, in side-panel order, with its section.

    Overview on top, then each section from config/layout.yaml (e.g. Nokia OSS:
    Nokia Dashboards, then Nokia Live and Nokia Jobs), then Monitoring and Administration. app.py and the Settings page both use this.
    """
    out = [NavEntry("overview", BUILTIN_SCREENS["overview"], ""),
           NavEntry("order_status", "Order Status", "")]      # directly below Overview
    out += [NavEntry(k, BUILTIN_SCREENS[k], "Monitoring")
            for k in ("db_monitoring", "detailed_data", "source_health", "report_breakdown")]
    out += [NavEntry(s.key, s.title, s.section or "Reports") for s in layout.custom_screens()]
    out += [NavEntry(k, title, section) for k, (title, section) in PROGRAM_PAGES.items()]
    out += [NavEntry("system_highlights", "System Highlights", "Monitoring"),
            NavEntry("user_management", "Users & roles", "Administration"),
            NavEntry("settings", "Settings", "Administration")]
    sections = [e.section for e in out]
    first = {s: sections.index(s) for s in sections}
    tail = ("Monitoring", "Administration")
    # Top first, then custom sections in file order, then Monitoring, then Administration.
    return sorted(out, key=lambda e: (e.section != "", e.section in tail,
                                      tail.index(e.section) if e.section in tail else first[e.section]))
