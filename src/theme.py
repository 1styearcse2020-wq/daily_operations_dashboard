"""Theme packs: brand, design tokens and CSS, loaded from themes/<name>/.

The active theme is chosen by THEME in .env (or app.theme in ui_config.yaml).
Python code reads colours and brand strings only from here, so a white-label
build replaces files, not code:

  themes/base.css            structural styling for every theme (token driven)
  themes/<name>/theme.yaml   brand strings, logos, fonts and design tokens
  themes/<name>/theme.css    optional brand-specific CSS overrides
  themes/<name>/assets/      logos
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.config import PROJECT_ROOT, ConfigError

THEMES_DIR = PROJECT_ROOT / "themes"
REQUIRED_COLOR_TOKENS = ("primary", "primary_dark", "primary_soft", "on_primary", "header_bg",
                         "header_fg", "page_bg", "surface", "border", "text", "text_muted",
                         "footer_bg", "footer_fg")
REQUIRED_STATUS_TOKENS = ("healthy", "healthy_bg", "failed", "failed_bg", "failed_mark",
                          "warning", "warning_bg", "warning_mark", "info", "info_bg",
                          "disabled", "disabled_bg")

# Daily report tables (src/daily_reports.py). Optional in theme.yaml under "report:";
# these defaults match the daily report images.
REPORT_DEFAULTS = {
    "title_bg": "#2E86C1", "title_fg": "#111111",
    "head_bg": "#BDD7EE", "head_fg": "#111111",
    "cell_bg": "#FFFFFF", "cell_fg": "#111111", "grid": "#1A1D23",
    "good_bg": "#2DB463", "good_fg": "#0B2615",
    "warn_bg": "#FFB547", "warn_fg": "#3D2600",
    "month_bg": "#FFF200", "month_fg": "#2B2600",
    "foot_bg": "#BDD7EE", "foot_fg": "#111111",
}


@dataclass(frozen=True)
class Theme:
    name: str
    folder: Path
    brand: dict[str, str]
    fonts: dict[str, str]
    colors: dict[str, str]
    status: dict[str, str]
    charts: dict[str, Any]
    radius: dict[str, str] = field(default_factory=dict)
    login: dict[str, Any] = field(default_factory=dict)   # sign-in screen text
    report: dict[str, str] = field(default_factory=lambda: dict(REPORT_DEFAULTS))

    # ---- brand
    @property
    def product_name(self) -> str:
        return self.brand.get("product_name") or "Daily Operations Dashboard"

    def asset(self, key: str) -> str | None:
        """Absolute path of a brand asset (logo, logo_icon, page_icon) or None."""
        rel = (self.brand.get(key) or "").strip()
        if not rel:
            return None
        path = (self.folder / rel).resolve()
        return str(path) if path.is_file() else None

    # ---- colours for Python-side rendering (Plotly)
    @property
    def series(self) -> list[str]:
        return list(self.charts.get("series") or ["#1F5FBF"])

    def status_color(self, status: str) -> str:
        """Chart-mark colour for a status label."""
        c = self.charts
        return {
            "Healthy": c.get("healthy"), "Successful": c.get("healthy"),
            "Processed": c.get("healthy"), "Correct": c.get("healthy"),
            "Failed": c.get("failed"), "Not correct": c.get("failed"),
            "Warning": c.get("warning"), "Pending": c.get("warning"),
            "CSV Loaded": self.series[0], "Other": self.series[0],
        }.get(status) or c.get("neutral", "#B8BCC6")

    def status_color_map(self) -> dict[str, str]:
        labels = ["Healthy", "Successful", "Processed", "Correct", "Failed", "Not correct",
                  "Warning", "Pending", "CSV Loaded", "Other", "Disabled", "Not Verified",
                  "No Attachment", "Unknown"]
        return {s: self.status_color(s) for s in labels}

    # ---- CSS
    def css_variables(self) -> str:
        lines = [f"  --font-family: {self.fonts.get('family', 'system-ui, sans-serif')};"]
        for group, values in (("color", self.colors), ("status", self.status),
                              ("radius", self.radius), ("report", self.report)):
            for key, value in values.items():
                lines.append(f"  --{group}-{key.replace('_', '-')}: {value};")
        for key in ("neutral", "grid", "text", "healthy", "failed", "warning"):
            if key in self.charts:
                lines.append(f"  --chart-{key}: {self.charts[key]};")
        return ":root {\n" + "\n".join(lines) + "\n}\n"

    def stylesheet(self) -> str:
        """Full CSS: font import, tokens, base.css, then the theme's own theme.css."""
        parts = []
        url = (self.fonts.get("import_url") or "").strip()
        if url:
            parts.append(f"@import url('{url}');")
        parts.append(self.css_variables())
        for css in (THEMES_DIR / "base.css", self.folder / "theme.css"):
            if css.is_file():
                parts.append(css.read_text(encoding="utf-8"))
        parts.append(self._logo_button_css())
        return "\n".join(parts)

    def _logo_button_css(self) -> str:
        """The "open sidebar" button (collapsed side panel) shows the brand's small logo."""
        icon = self.asset("logo_icon")
        if not icon:
            return ""
        import base64
        data = base64.b64encode(Path(icon).read_bytes()).decode("ascii")
        return ('[data-testid="stExpandSidebarButton"] { background: #FFFFFF '
                f'url("data:image/png;base64,{data}") center / 30px auto no-repeat !important; }}\n'
                '[data-testid="stExpandSidebarButton"]:hover { background-color: #F4F5F7 !important; }\n'
                '[data-testid="stExpandSidebarButton"] span, [data-testid="stExpandSidebarButton"] svg '
                '{ visibility: hidden; }\n')

    def plotly_layout(self) -> dict[str, Any]:
        """Layout defaults applied to every chart."""
        text = self.charts.get("text", self.colors.get("text", "#1A1D23"))
        return dict(
            font=dict(family=self.fonts.get("family", "sans-serif"), color=text, size=13),
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            colorway=self.series,
            xaxis=dict(gridcolor=self.charts.get("grid"), zeroline=False, showgrid=False),
            yaxis=dict(gridcolor=self.charts.get("grid"), zeroline=False),
            hoverlabel=dict(font=dict(family=self.fonts.get("family", "sans-serif"))),
        )


def active_theme_name(settings_theme: str | None = None) -> str:
    return (os.getenv("THEME") or settings_theme or "airtel").strip()


def load_theme(name: str) -> Theme:
    if not name.replace("_", "").replace("-", "").isalnum():
        raise ConfigError(f"Invalid theme name '{name}'")
    folder = THEMES_DIR / name
    path = folder / "theme.yaml"
    if not path.is_file():
        available = sorted(p.name for p in THEMES_DIR.iterdir() if (p / "theme.yaml").is_file())
        raise ConfigError(f"Theme '{name}' not found. Available themes: {', '.join(available)}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    colors = {str(k): str(v) for k, v in (raw.get("colors") or {}).items()}
    status = {str(k): str(v) for k, v in (raw.get("status") or {}).items()}
    missing = [f"colors.{k}" for k in REQUIRED_COLOR_TOKENS if k not in colors] + \
              [f"status.{k}" for k in REQUIRED_STATUS_TOKENS if k not in status]
    if missing:
        raise ConfigError(f"Theme '{name}' is missing tokens: {', '.join(missing)}")
    return Theme(name=name, folder=folder,
                 brand={str(k): str(v) for k, v in (raw.get("brand") or {}).items()},
                 fonts={str(k): str(v) for k, v in (raw.get("fonts") or {}).items()},
                 colors=colors, status=status, charts=dict(raw.get("charts") or {}),
                 radius={str(k): str(v) for k, v in (raw.get("radius") or {}).items()},
                 login=dict(raw.get("login") or {}),
                 report={**REPORT_DEFAULTS,
                         **{str(k): str(v) for k, v in (raw.get("report") or {}).items()}})


@lru_cache(maxsize=4)
def get_theme(name: str | None = None) -> Theme:
    return load_theme(name or active_theme_name())
