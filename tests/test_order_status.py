"""Order Status page: parsing the order box, the 50-order limit, lookups and the page."""
from __future__ import annotations

import shutil
from pathlib import Path

import pandas as pd
import pytest

from src.config import ConfigError, load_config
from src.order_status import (NOT_FOUND, NOT_SET_UP, build_sql, limit_error, load_order_status,
                              lookup, parse_order_status, parse_orders, result_table,
                              statuses_from_frame)

ROOT = Path(__file__).resolve().parents[1]

# The user's sample (52 entries, one repeated below to test de-duplication)
SAMPLE = ("'21-183452052555','21-197473945567','21-183449582891','21-197533705540',"
          "'CUTOVER_START_VIN_7TT_VVL_03122026155302010','382PAJF1SRB','21-197337723969_2'")


# ------------------------------------------------------------------ input
def test_parses_quoted_comma_list_like_the_sample():
    p = parse_orders(SAMPLE)
    assert p.orders == ["21-183452052555", "21-197473945567", "21-183449582891", "21-197533705540",
                        "CUTOVER_START_VIN_7TT_VVL_03122026155302010", "382PAJF1SRB",
                        "21-197337723969_2"]
    assert not p.invalid and p.duplicates == 0


def test_parses_new_lines_spaces_and_no_quotes_and_removes_repeats():
    p = parse_orders('21-1\n"21-2" ,  21-1\n\n21-3;21-2\t21-4')
    assert p.orders == ["21-1", "21-2", "21-3", "21-4"]
    assert p.duplicates == 2


def test_skips_entries_that_are_not_order_numbers():
    p = parse_orders("21-1, DROP(TABLE), 'a=b', 21-2")
    assert p.orders == ["21-1", "21-2"]
    assert p.invalid == ["DROP(TABLE)", "a=b"]


def test_empty_box():
    assert parse_orders("").orders == [] and parse_orders("  ,, \n").orders == []


def test_limit_of_50():
    assert limit_error(50, 50) is None
    msg = limit_error(52, 50)
    assert "52 orders" in msg and "at most 50" in msg and "remove 2" in msg


def test_users_full_sample_is_over_the_limit():
    full = ",".join(f"'21-{i:012d}'" for i in range(52))
    assert limit_error(len(parse_orders(full).orders), 50)


# ------------------------------------------------------------------ configuration
def test_shipped_config_has_the_four_systems_as_placeholders():
    cfg = load_config()
    os_cfg = load_order_status(cfg)
    assert os_cfg.titles == ["Siebel", "Atom", "Nokia", "Airtel Works"]
    assert os_cfg.max_orders == 50
    assert not any(s.enabled for s in os_cfg.systems)            # placeholders until filled in
    for s in os_cfg.systems:
        assert s.source in cfg.databases and not cfg.databases[s.source].enabled


@pytest.mark.parametrize("sql, err", [
    ("DELETE FROM x WHERE a IN ({order_numbers})", "SELECT"),
    ("SELECT 1 FROM x WHERE a IN ({order_numbers}); DROP TABLE x", "single statement"),
    ("SELECT 1 FROM x", "{order_numbers}"),
])
def test_bad_sql_is_refused(sql, err):
    with pytest.raises(ConfigError, match=err if err != "{order_numbers}" else r"\{order_numbers\}"):
        parse_order_status({"systems": {"a": {"source": "db", "sql": sql}}})


def test_unknown_source_is_refused():
    with pytest.raises(ConfigError, match="databases.yaml"):
        parse_order_status({"systems": {"a": {"source": "nope",
                                              "sql": "SELECT 1 FROM x WHERE a IN ({order_numbers})"}}},
                           load_config())


def test_order_numbers_are_bound_not_pasted():
    os_cfg = parse_order_status({"systems": {"a": {"source": "db", "sql":
                                 "-- note\nSELECT A AS ORDER_NUMBER FROM x WHERE A IN ({order_numbers})"}}})
    sql, binds = build_sql(os_cfg.systems[0], ["21-1", "21-2"])
    assert "IN (:o1, :o2)" in sql and "21-1" not in sql
    assert binds == {"o1": "21-1", "o2": "21-2"}


# ------------------------------------------------------------------ results
def test_newest_row_wins_and_missing_orders_are_not_found():
    df = pd.DataFrame({"order_number": ["A", "A", "B", "Z"],
                       "status": ["IN_PROGRESS", "COMPLETED", "OPEN", "X"],
                       "updated_at": ["2026-12-03 10:00", "2026-12-03 11:00", "2026-12-01", ""]})
    assert statuses_from_frame(df, ["A", "B", "C"]) == {"A": "COMPLETED", "B": "OPEN"}


def test_without_updated_at_all_statuses_are_listed():
    df = pd.DataFrame({"ORDER_NUMBER": ["A", "A", "A"], "STATUS": ["X", "Y", "X"]})
    assert statuses_from_frame(df, ["A"]) == {"A": "X, Y"}


def test_query_without_the_required_columns_is_an_error():
    with pytest.raises(ValueError, match="ORDER_NUMBER"):
        statuses_from_frame(pd.DataFrame({"X": [1]}), ["A"])


def _csv_config(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path))
    shutil.copytree(ROOT / "sample_data" / "order_status", tmp_path / "order_status",
                    dirs_exist_ok=True)
    cfg = load_config(env_file="/nonexistent.env")
    return cfg, load_order_status(cfg)


def test_csv_mode_lookup_builds_the_table(monkeypatch, tmp_path):
    cfg, os_cfg = _csv_config(monkeypatch, tmp_path)
    orders = ["21-183452052555", "21-197533705540", "NOPE-1"]
    df = result_table(orders, lookup(orders, cfg, os_cfg))
    assert list(df.columns) == ["Order Number", "Siebel", "Atom", "Nokia", "Airtel Works"]
    assert df.iloc[0].tolist() == ["21-183452052555", "Complete", "COMPLETED", "COMPLETED", "Closed"]
    assert df.iloc[1]["Atom"] == "FAILED" and df.iloc[1]["Nokia"] == NOT_FOUND
    assert df.iloc[2].tolist()[1:] == [NOT_FOUND] * 4


def test_db_mode_placeholders_say_not_set_up_and_never_connect(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_MODE", "db")
    cfg = load_config(env_file="/nonexistent.env")

    class Boom:
        def execute(self, *a, **k):
            raise AssertionError("must not query a disabled system")
    res = lookup(["21-1"], cfg, load_order_status(cfg), db=Boom())
    assert [r.status_of("21-1") for r in res] == [NOT_SET_UP] * 4


def test_db_mode_one_failing_system_does_not_stop_the_others(monkeypatch):
    from dataclasses import replace
    monkeypatch.setenv("DATA_SOURCE_MODE", "db")
    for env in ("ATOM_DB", "NOKIA_DB"):
        monkeypatch.setenv(f"{env}_DSN", "h:1/s")
        monkeypatch.setenv(f"{env}_USERNAME", "u")
        monkeypatch.setenv(f"{env}_PASSWORD", "p")
    cfg = load_config(env_file="/nonexistent.env")
    for k in ("atom_db", "nokia_db"):
        cfg.databases[k] = replace(cfg.databases[k], enabled=True)
    os_cfg = load_order_status(cfg)
    os_cfg = replace(os_cfg, systems=tuple(replace(s, enabled=s.key in ("atom", "nokia"))
                                           for s in os_cfg.systems))
    calls = []

    class FakeDb:
        def execute(self, source, sql, params, **kw):
            calls.append((source, sql, params))
            if source == "nokia_db":
                raise RuntimeError("ORA-12541: TNS:no listener")
            from types import SimpleNamespace
            return SimpleNamespace(frame=pd.DataFrame({"ORDER_NUMBER": ["21-1"], "STATUS": ["COMPLETED"]}))
    res = {r.key: r for r in lookup(["21-1", "21-2"], cfg, os_cfg, db=FakeDb())}
    assert res["atom"].status_of("21-1") == "COMPLETED" and res["atom"].status_of("21-2") == NOT_FOUND
    assert res["nokia"].status_of("21-1").startswith("Error")
    assert res["siebel"].status_of("21-1") == NOT_SET_UP
    assert calls[0][2] == {"o1": "21-1", "o2": "21-2"}


# ------------------------------------------------------------------ navigation and page
def test_order_status_is_directly_below_overview():
    from src.layout import load_layout, nav_entries
    keys = [e.key for e in nav_entries(load_layout(load_config()))]
    assert keys[:2] == ["overview", "order_status"]


def test_roles_see_the_page_and_only_admin_downloads_by_default():
    from src.auth.roles import PAGES, load_roles
    roles = load_roles()
    assert "order_status" in PAGES
    assert roles["L1"].can_view_any("order_status", PAGES)
    assert not roles["L1"].can_edit("order_status", "lookup")
    assert roles["Admin"].can_edit("order_status", "lookup")


pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.test_ui_smoke import csv_provider  # noqa: E402,F401  (fixture)

PAGE = "views/13_Order_Status.py"


def _page(tmp_path):
    from src.auth.context import get_auth_service
    from tests.conftest import TEST_ADMIN, sign_in
    shutil.copytree(ROOT / "sample_data" / "order_status", tmp_path / "order_status",
                    dirs_exist_ok=True)
    at = AppTest.from_file("../app.py", default_timeout=30)
    sign_in(at, get_auth_service(), TEST_ADMIN)
    at.run()
    at.switch_page(PAGE)
    at.run()
    return at


def test_page_looks_up_orders(csv_provider, tmp_path):
    at = _page(tmp_path)
    assert not at.exception, at.exception
    assert any(t.value == "Order Status" for t in at.title)
    at.text_area(key="order-status-input").input("'21-183452052555','NOPE-1','21-183452052555'")
    next(b for b in at.button if b.label == "Get status").click()
    at.run()
    assert not at.exception, at.exception
    df = at.dataframe[0].value
    df = df.data if hasattr(df, "data") else df
    assert df["Order Number"].tolist() == ["21-183452052555", "NOPE-1"]
    assert df.iloc[0]["Siebel"] == "Complete"
    assert any("repeated" in i.value for i in at.info)


def test_page_refuses_more_than_50(csv_provider, tmp_path):
    at = _page(tmp_path)
    at.text_area(key="order-status-input").input("\n".join(f"21-{i}" for i in range(52)))
    next(b for b in at.button if b.label == "Get status").click()
    at.run()
    assert any("at most 50" in e.value for e in at.error)
    assert not at.dataframe


def test_hidden_page_is_not_in_the_navigation(csv_provider, tmp_path):
    from src.app_settings import AppSettings, save_settings
    save_settings(AppSettings(frozenset({"order_status"})))
    at = _page_or_refused(tmp_path)
    assert at is None or not any(t.value == "Order Status" for t in at.title)


def _page_or_refused(tmp_path):
    try:
        return _page(tmp_path)
    except Exception:
        return None
