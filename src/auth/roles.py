"""Roles and their responsibilities, at two levels: pages and their sub-tabs.

Every page in the left navigation has sub-tabs (the bar under the page title).
A role gives each page and each sub-tab one level:

    edit  - View & edit: see it and use its buttons (refetch, download, manage ...)
    view  - View only:   see it, buttons are hidden
    none  - No access:   hidden (a page with No access is not in the navigation)

config/roles.yaml stores the levels as keys "page" or "page.subtab", plus "*"
as the default for anything not listed. A sub-tab takes its own key first, then
its page's key, then "*". A page with No access hides all of its sub-tabs.
Admins change the levels on Users & roles, which writes config/roles.yaml.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.config import PROJECT_ROOT, ConfigError, _read_yaml

ROLES_FILE = PROJECT_ROOT / "config" / "roles.yaml"
ADMIN_ROLE = "Admin"

EDIT, VIEW, NONE = "edit", "view", "none"
LEVELS = (EDIT, VIEW, NONE)
LEVEL_LABELS = {EDIT: "View & edit", VIEW: "View only", NONE: "No access"}
_RANK = {NONE: 0, VIEW: 1, EDIT: 2}


@dataclass(frozen=True)
class PageDef:
    key: str
    title: str
    subtabs: dict[str, str]          # subtab key -> label (in display order)
    edit_means: str = ""             # what "View & edit" allows, shown to Admins
    in_nav: bool = True
    # sub-tab -> what "Action" allows there. Sub-tabs not listed are view only.
    actions: dict[str, str] = field(default_factory=dict)

    def actionable(self, subtab: str) -> bool:
        return subtab in self.actions


# Built-in pages and their sub-tabs. Custom screens from config/layout.yaml are
# added at runtime with one sub-tab, "reports".
PAGES: dict[str, PageDef] = {p.key: p for p in [
    PageDef("overview", "Overview",
            {"programs": "Programs", "kpis": "Key figures", "reports": "Daily reports"}),
    PageDef("order_status", "Order Status", {"lookup": "Order lookup"},
            "Download the order status table", actions={"lookup": "Download the order status table"}),
    PageDef("nokia_live", "Nokia Live", {"live": "Live view"}),
    PageDef("nokia_jobs_v2", "Nokia Jobs",
            {"repush": "Order Repush"},
            "Start an order repush, cancel one waiting to start, download repush results",
            actions={"repush": "Start an order repush, cancel one waiting to start, download its results"}),
    PageDef("nokia_jobs", "Nokia Jobs (Backup)",
            {"jobs": "Jobs today", "results": "Job results", "history": "Run history"},
            "Run a job now; download job results and the run history",
            actions={"jobs": "Run a job now", "results": "Download job result files",
                     "history": "Download the run history"}),
    PageDef("db_monitoring", "DB Monitoring",
            {"sources": "Database sources", "queries": "Queries / reports", "details": "Source details",
             "reports": "Report panels"}, "Download the rows of a source",
            actions={"details": "Download the rows of a source"}),
    PageDef("detailed_data", "Detailed Data",
            {"records": "Standardized records", "raw": "Source-specific columns", "reports": "Report panels"},
            "Download the data", actions={"records": "Download the records", "raw": "Download the source data"}),
    PageDef("source_health", "Source Health",
            {"sources": "Sources", "connections": "Database connections", "config": "Query configuration",
             "reports": "Report panels"}),
    PageDef("report_breakdown", "Report Breakdown",
            {"summary": "Headline numbers", "nodes": "Report table"},
            "Download the report table", actions={"nodes": "Download the report table"}),
    PageDef("system_highlights", "System Highlights",
            {"failed": "Failed to fetch", "not_correct": "Not correct"},
            "Refetch failed reports", actions={"failed": "Refetch failed reports"}),
    PageDef("user_management", "Users & roles",
            {"users": "Users", "roles": "Roles & responsibilities", "audit": "Audit log"},
            "Add and change users, unlock, reset passwords; change role defaults",
            actions={"users": "Add and edit users, unlock, reset passwords",
                     "roles": "Change the role defaults"}),
    PageDef("data_refresh", "Data refresh (sidebar)",
            {"refresh": "Refresh data", "force": "Force refresh",
             "database": "Fetch reports from database"},
            "Use the Refresh button / Force refresh / Fetch reports from database", in_nav=False,
            actions={"refresh": "Refresh data (5-minute cache)", "force": "Force refresh (bypass the cache)",
                     "database": "Fetch the four daily reports from the database again "
                                 "and overwrite today's saved CSV"}),
]}


def page_defs(custom_screens: dict[str, str] | None = None) -> dict[str, PageDef]:
    """Built-in pages plus custom screens (key -> title) from the layout."""
    out = dict(PAGES)
    for key, title in (custom_screens or {}).items():
        out[key] = PageDef(key, title, {"reports": "Report panels"})
    return out


def permission_keys(pages: dict[str, PageDef]) -> list[str]:
    keys = []
    for p in pages.values():
        keys.append(p.key)
        keys.extend(f"{p.key}.{s}" for s in p.subtabs)
    return keys


@dataclass(frozen=True)
class Role:
    key: str
    name: str
    description: str
    permissions: dict[str, str] = field(default_factory=dict)   # key -> level, incl. "*"

    def level(self, page: str, subtab: str | None = None) -> str:
        p = self.permissions
        page_level = p.get(page, p.get("*", NONE))
        if subtab is None or page_level == NONE:
            return page_level
        return p.get(f"{page}.{subtab}", page_level)

    def can_view(self, page: str, subtab: str | None = None) -> bool:
        return self.level(page, subtab) != NONE

    def can_edit(self, page: str, subtab: str | None = None) -> bool:
        return self.level(page, subtab) == EDIT

    def can_view_any(self, page: str, pages: dict[str, PageDef]) -> bool:
        """The page is in the navigation only if it and at least one sub-tab are visible."""
        if not self.can_view(page):
            return False
        pd = pages.get(page)
        return not pd or any(self.can_view(page, s) for s in pd.subtabs)

    @property
    def is_admin(self) -> bool:
        return self.key == ADMIN_ROLE


# Screens removed from the app. Their keys in an older roles.yaml are ignored.
REMOVED_PAGES = {"email_monitoring"}


def _parse_role(key: str, body: dict, known: set[str]) -> Role:
    perms_raw = body.get("permissions") or {}
    if not isinstance(perms_raw, dict):
        raise ConfigError(f"config/roles.yaml: role '{key}' permissions must be a mapping")
    perms = {}
    for k, v in perms_raw.items():
        k, v = str(k), str(v).strip().lower()
        if k.partition(".")[0] in REMOVED_PAGES:
            continue          # a screen that no longer exists (old roles.yaml): ignore it
        if k != "*" and k not in known:
            raise ConfigError(f"config/roles.yaml: role '{key}' has unknown page or sub-tab '{k}'. "
                              f"Known: {', '.join(sorted(known))}")
        if v not in LEVELS:
            raise ConfigError(f"config/roles.yaml: role '{key}', '{k}' must be one of "
                              f"{', '.join(LEVELS)} (got '{v}')")
        perms[k] = v
    return Role(key, str(body.get("name") or key), str(body.get("description") or ""), perms)


def load_roles(path: str | Path | None = None, extra_views: set[str] | dict | None = None) -> dict[str, Role]:
    """Parse and validate roles. extra_views = custom screen keys (or key -> title)."""
    file = Path(path) if path else ROLES_FILE
    raw = _read_yaml(file).get("roles") or {}
    if not isinstance(raw, dict) or not raw:
        raise ConfigError("config/roles.yaml must define at least one role under 'roles'")
    custom = extra_views if isinstance(extra_views, dict) else {k: k for k in (extra_views or ())}
    known = set(permission_keys(page_defs(custom)))
    roles = {str(k): _parse_role(str(k), b or {}, known) for k, b in raw.items()}
    validate_roles(roles)
    return roles


def validate_roles(roles: dict[str, Role]) -> None:
    if ADMIN_ROLE not in roles:
        raise ConfigError("config/roles.yaml must keep the 'Admin' role")
    admin = roles[ADMIN_ROLE]
    for sub in ("users", "roles"):
        if not admin.can_edit("user_management", sub):
            raise ConfigError("The Admin role must keep 'View & edit' on Users & roles "
                              f"({sub}), so nobody is locked out")


# ------------------------------------------------------------------ responsibilities
# A user's responsibilities are their role's levels for every sub-tab ("View" =
# view, "Action" = edit), plus their own changes ("overrides", stored with the
# user). A page's own level is the highest level of its sub-tabs, so a page is
# in the side panel when at least one of its sub-tabs is ticked.

def subtab_keys(pages: dict[str, PageDef]) -> list[str]:
    return [f"{p.key}.{s}" for p in pages.values() for s in p.subtabs]


def _max_level(levels) -> str:
    return max(levels, key=_RANK.__getitem__, default=NONE)


def role_subtab_levels(role: Role, pages: dict[str, PageDef]) -> dict[str, str]:
    """The role's default level for every sub-tab (edit only where an Action exists)."""
    out = {}
    for p in pages.values():
        for s in p.subtabs:
            lv = role.level(p.key, s)
            out[f"{p.key}.{s}"] = VIEW if lv == EDIT and not p.actionable(s) else lv
    return out


def normalize_overrides(overrides: dict | None, role: Role, pages: dict[str, PageDef]) -> dict[str, str]:
    """Keep only valid sub-tab keys whose level differs from the role default."""
    defaults = role_subtab_levels(role, pages)
    out = {}
    for k, v in (overrides or {}).items():
        k, v = str(k), str(v).strip().lower()
        if k not in defaults or v not in LEVELS:
            continue
        page, _, sub = k.partition(".")
        if v == EDIT and not pages[page].actionable(sub):
            v = VIEW
        if v != defaults[k]:
            out[k] = v
    return out


def effective_role(role: Role, overrides: dict | None, pages: dict[str, PageDef]) -> Role:
    """The role with one user's own ticks applied. Admin always keeps the full role."""
    if role.is_admin or not overrides:
        return role
    levels = role_subtab_levels(role, pages)
    levels.update(normalize_overrides(overrides, role, pages))
    perms = {"*": NONE}
    for p in pages.values():
        subs = [levels[f"{p.key}.{s}"] for s in p.subtabs]
        perms[p.key] = _max_level(subs) if subs else role.level(p.key)
        for s in p.subtabs:
            perms[f"{p.key}.{s}"] = levels[f"{p.key}.{s}"]
    return Role(role.key, role.name, role.description, perms)


def levels_from_ticks(subtab_levels: dict[str, str], pages: dict[str, PageDef],
                      role: Role | None = None) -> dict[str, str]:
    """Sub-tab levels -> levels for every page and sub-tab.

    A page is No access when none of its sub-tabs is ticked. Otherwise it keeps the
    role's current page level (so nothing changes needlessly), or View when it had none.
    """
    out = dict(subtab_levels)
    for p in pages.values():
        subs = [subtab_levels.get(f"{p.key}.{s}", NONE) for s in p.subtabs]
        if all(v == NONE for v in subs):
            out[p.key] = NONE
        else:
            old = role.level(p.key) if role else NONE
            out[p.key] = old if old != NONE else (VIEW if role else _max_level(subs))
    return out


def describe_overrides(overrides: dict[str, str], role: Role, pages: dict[str, PageDef]) -> list[str]:
    """Readable list such as 'Detailed Data > Standardized records: View only → View & edit'."""
    defaults = role_subtab_levels(role, pages)
    out = []
    for k, v in overrides.items():
        page, _, sub = k.partition(".")
        p = pages.get(page)
        if p:
            out.append(f"{p.title} > {p.subtabs.get(sub, sub)}: {LEVEL_LABELS[defaults[k]]} → {LEVEL_LABELS[v]}")
    return out


# ------------------------------------------------------------------ saving
def compact_permissions(levels: dict[str, str], pages: dict[str, PageDef], default: str) -> dict[str, str]:
    """Smallest mapping that gives the same levels: '*', then pages, then sub-tabs that differ."""
    out = {"*": default}
    for p in pages.values():
        pl = levels.get(p.key, default)
        if pl != default:
            out[p.key] = pl
        for s in p.subtabs:
            sl = levels.get(f"{p.key}.{s}", pl)
            if sl != pl and pl != NONE:
                out[f"{p.key}.{s}"] = sl
    return out


HEADER = """\
# Roles and what each one can see and do, per page and per sub-tab.
#
# Levels:  edit = View & edit   view = View only   none = No access
# Keys:    "*" (default for everything not listed), "<page>", "<page>.<sub-tab>".
#          A sub-tab uses its own key, then its page's key, then "*".
#          A page set to none is hidden with all its sub-tabs.
# Pages and sub-tabs:
{catalogue}
#
# Admins can change these levels on Users & roles > Roles & responsibilities, which
# rewrites this file. Every page and button checks the level on the server.

"""


def save_roles(roles: dict[str, Role], pages: dict[str, PageDef], path: str | Path | None = None) -> None:
    validate_roles(roles)
    file = Path(path) if path else ROLES_FILE
    catalogue = "\n".join(
        f"#   {p.key:<18} {', '.join(p.subtabs)}" + (f"   (edit: {p.edit_means})" if p.edit_means else "")
        for p in pages.values())
    data = {"roles": {r.key: {"name": r.name, "description": r.description,
                              "permissions": dict(r.permissions)} for r in roles.values()}}
    text = HEADER.format(catalogue=catalogue) + yaml.safe_dump(data, sort_keys=False, allow_unicode=True,
                                                               width=100)
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix="roles", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, file)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
