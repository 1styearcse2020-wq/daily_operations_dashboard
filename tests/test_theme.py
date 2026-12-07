"""Theme packs: loading, validation and switching (white-label support)."""
import shutil

import pytest
import yaml

import src.theme as theme_mod
from src.config import ConfigError, load_config
from src.theme import active_theme_name, load_theme


@pytest.mark.parametrize("name", ["airtel", "neutral"])
def test_bundled_themes_load(name):
    t = load_theme(name)
    css = t.stylesheet()
    assert "--color-primary:" in css and "--status-failed-bg:" in css
    assert ".st-key-app-header" in css          # base.css is included
    assert t.series and t.product_name
    assert t.plotly_layout()["colorway"] == t.series


def test_airtel_assets_exist():
    t = load_theme("airtel")
    assert t.asset("logo") and t.asset("logo_icon")


def test_unknown_theme_raises():
    with pytest.raises(ConfigError, match="not found"):
        load_theme("does-not-exist")


def test_invalid_theme_name_raises():
    with pytest.raises(ConfigError, match="Invalid"):
        load_theme("../etc")


def test_missing_token_raises(tmp_path, monkeypatch):
    src = theme_mod.THEMES_DIR / "neutral"
    dst = tmp_path / "broken"
    shutil.copytree(src, dst)
    raw = yaml.safe_load((dst / "theme.yaml").read_text())
    del raw["colors"]["primary"]
    (dst / "theme.yaml").write_text(yaml.safe_dump(raw))
    monkeypatch.setattr(theme_mod, "THEMES_DIR", tmp_path)
    with pytest.raises(ConfigError, match="colors.primary"):
        load_theme("broken")


def test_theme_env_switch(monkeypatch):
    monkeypatch.setenv("THEME", "neutral")
    assert active_theme_name("airtel") == "neutral"
    assert load_config(env_file="/nonexistent.env").settings.theme == "neutral"
    monkeypatch.delenv("THEME")
    assert active_theme_name("airtel") == "airtel"


def test_bad_theme_fails_validation(monkeypatch):
    monkeypatch.setenv("THEME", "does-not-exist")
    with pytest.raises(ConfigError):
        load_config(env_file="/nonexistent.env")


def test_no_hex_colours_in_pages():
    """Pages must take colours from the theme, so a white-label swap needs no code edits."""
    import re
    from src.config import PROJECT_ROOT
    for page in (PROJECT_ROOT / "views").glob("*.py"):
        assert not re.search(r"#[0-9A-Fa-f]{6}\b", page.read_text()), page.name
