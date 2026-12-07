"""Nokia ticket reports: the three Excel formulas, the D-1 pivot, Automation %
and the day-by-day category store (src/ticket_reports.py)."""
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from src.config import ConfigError
from src.daily_reports import render_html
from src.ticket_reports import (AGEING_MINUTE, AGEING_RANGE, NO_RANGE, RESOLVER_CATEGORY,
                                ageing_range, ageing_summary, ageing_table, category_matrix,
                                category_table, load_ticket_config, load_tickets, period_bounds,
                                resolver_category, save_category_days, stored_dates, stored_days)

SAMPLE = Path(__file__).resolve().parent.parent / "sample_data"
K = "Necessary Comments(Customer Visible)"


@pytest.fixture
def cfg(tmp_path):
    return replace(load_ticket_config(), folder=str(SAMPLE),
                   history_folder=str(tmp_path / "ticket_history"))


@pytest.mark.parametrize("minutes, label", [
    (0, "0 - 15 Min"), (15, "0 - 15 Min"), (15.01, "15 - 30 Min"), (30, "15 - 30 Min"),
    (31, "30 - 1 Hr"), (60, "30 - 1 Hr"), (61, "1 Hr - 2 Hr"), (120, "1 Hr - 2 Hr"),
    (150, "2 - 3 Hr"), (180, "2 - 3 Hr"), (200, "3 - 4 Hr"), (240, "3 - 4 Hr"),
    (241, ">4 Hr"), (480, ">4 Hr"), (481, ">8Hr"), (-1, NO_RANGE), (None, NO_RANGE),
])
def test_ageing_range_follows_the_excel_if(cfg, minutes, label):
    assert ageing_range(minutes, cfg) == label


@pytest.mark.parametrize("text, cat", [
    ("2026-11-25 18:55:27 - Sachin Kumar(A1QJFYVH) (Necessary Comments(Customer Visible))\n"
     "ALU. Order was stuck in provisioning.", "ALU."),
    ("x ((y)) GIS/TRC task Delayed.. NOW pending", "GIS/TRC task Delayed."),
    ("x ((y)) SRP WFM . Order pending", "SRP WFM ."),
    (None, "Automation"), ("", "Automation"), (float("nan"), "Automation"),
    ("no brackets. here", "Automation"),       # SEARCH("))") fails
    ("((y)) no dot", "Automation"),             # SEARCH(".") fails
    ("a.b ((y)) TEJAS.", "Automation"),         # first "." before "))": negative length
])
def test_resolver_category_follows_the_excel_mid(text, cat):
    assert resolver_category(text) == cat


def test_config_uses_the_ritm_export_headers():
    c = load_ticket_config()
    assert (c.opened_column, c.closed_column, c.resolver_text_column, c.resolver_group_column) == \
        ("Opened", "Resolved Date Time", K, "Resolver Group")
    assert c.range_order[0] == "0 - 15 Min" and c.range_order[-1] == ">8Hr"


def test_bad_range_order_is_a_config_error(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("ticket_reports:\n  ageing_ranges:\n    - {above: 15, label: a}\n"
                 "    - {above: 480, label: b}\n    - {from: 0, label: c}\n")
    with pytest.raises(ConfigError):
        load_ticket_config(str(p))


def test_sample_pivot_matches_the_reference_image(cfg):
    t = load_tickets(cfg, date(2026, 11, 25))
    assert t.available and not t.notes
    s = ageing_summary(t, cfg)
    p = s.pivot
    assert list(p.columns) == ["Automation", "Manual", "Grand Total"]
    assert p.at["0 - 15 Min", "Automation"] == 216
    assert p.at["1 Hr - 2 Hr", "Manual"] == 40
    assert p.at["Grand Total", "Grand Total"] == 315
    assert (s.automation, s.total, s.automation_pct) == (269, 315, 85.4)
    table = ageing_table(s, cfg)
    assert table.title == "NOKIA TICKET AGEING 25-NOV-2026"
    assert table.cells[0][-1] == "85.40"
    assert table.cells[-1][:4] == ["Grand Total", "269", "46", "315"]
    assert "rpt-kpi" in render_html(table)
    rows = t.day_rows()
    assert {AGEING_MINUTE, AGEING_RANGE, RESOLVER_CATEGORY} <= set(rows.columns)


def test_missing_d1_falls_back_to_latest_day_with_a_note(cfg):
    t = load_tickets(cfg, date(2026, 11, 30))
    assert t.report_date == date(2026, 11, 25)
    assert any("no tickets opened on 30 Nov 2026" in n for n in t.notes)


def test_no_export_gives_a_readable_message(cfg, tmp_path):
    t = load_tickets(replace(cfg, folder=str(tmp_path)), date(2026, 11, 25))
    assert not t.available and "No ticket export found" in t.error


def test_wrong_column_name_lists_the_file_columns(cfg):
    t = load_tickets(replace(cfg, opened_column="Opened At"), date(2026, 11, 25))
    assert "no 'Opened At' column" in t.error and "Resolver Group" in t.error


def test_blank_resolver_group_counts_as_manual(cfg, tmp_path):
    df = pd.DataFrame({"Number": ["R1", "R2", "R3"],
                       "Opened": ["2026-11-25 10:00:00"] * 3,
                       "Resolved Date Time": ["2026-11-25 10:05:00", "2026-11-25 12:00:00",
                                              "2026-11-25 10:20:00"],
                       "Resolver Group": ["Automation", None, "Manual"],
                       K: [None, None, "x ((y)) ZTE. done"]})
    df.to_csv(tmp_path / "RITM Report_x.csv", index=False)
    t = load_tickets(replace(cfg, folder=str(tmp_path)), date(2026, 11, 25))
    s = ageing_summary(t, cfg)
    assert list(s.pivot.columns) == ["Automation", "Manual", "Grand Total"]
    assert s.pivot.at["Grand Total", "Manual"] == 2
    assert (s.automation, s.total) == (1, 3)
    s2 = ageing_summary(load_tickets(replace(cfg, folder=str(tmp_path), blank_group_as=""),
                                     date(2026, 11, 25)), cfg)
    assert list(s2.pivot.columns) == ["Automation", "Manual", "(blank)", "Grand Total"]


def test_category_store_builds_the_month_day_by_day(cfg, tmp_path):
    root = Path(cfg.history_folder)
    root.mkdir(parents=True)
    pd.DataFrame({"category": ["Automation", "TEJAS."], "count": [244, 2]}).to_csv(
        root / "2026-11-17.csv", index=False)
    pd.DataFrame({"category": ["Automation"], "count": [99]}).to_csv(
        root / "2026-10-31.csv", index=False)                      # last month: not shown
    t = load_tickets(cfg, date(2026, 11, 25))
    assert save_category_days(t, cfg, date(2026, 11, 26)) == [date(2026, 11, 25)]
    assert save_category_days(t, cfg, date(2026, 11, 25)) == []    # day not complete yet
    m = category_matrix(stored_days(cfg, *period_bounds("month", date(2026, 11, 25))[:2]), cfg)
    assert list(m.columns) == [date(2026, 11, 17), date(2026, 11, 25)]
    assert m.index[0] == "Automation"
    assert m.at["Automation", date(2026, 11, 25)] == 269
    assert m.at["TEJAS.", date(2026, 11, 25)] == 9
    assert m.loc[:, date(2026, 11, 25)].sum() == 315
    table = category_table(m, cfg, "Nov 2026")
    assert table.title == "NOKIA CATEGORY WISE TICKETS NOV 2026"
    assert table.headers[1:3] == ["11/17/2026", "11/25/2026"]
    assert table.cells[-1][0] == "Grand Total"


def test_category_names_differing_only_in_case_are_one_row(cfg):
    days = {date(2026, 11, 24): pd.DataFrame({"category": ["order completed."], "count": [4]}),
            date(2026, 11, 25): pd.DataFrame({"category": ["Order Completed.", "order completed."],
                                              "count": [3, 1]})}
    m = category_matrix(days, cfg)
    assert list(m.index) == ["order completed."]
    assert list(m.loc["order completed."]) == [4, 4]


def test_history_is_kept_for_years_and_filtered_by_week_month_year(cfg):
    root = Path(cfg.history_folder)
    root.mkdir(parents=True)
    for d, n in [(date(2024, 3, 5), 7), (date(2026, 10, 31), 5), (date(2026, 11, 23), 2),
                 (date(2026, 11, 24), 3), (date(2026, 11, 25), 4)]:
        pd.DataFrame({"category": ["Automation"], "count": [n]}).to_csv(
            root / f"{d.isoformat()}.csv", index=False)
    t = load_tickets(cfg, date(2026, 11, 25))
    save_category_days(t, cfg, date(2026, 11, 26))
    assert stored_dates(cfg)[0] == date(2024, 3, 5)          # nothing pruned
    assert cfg.history_keep_days == 0
    # week Mon 23 Nov - Sun 29 Nov 2026
    assert period_bounds("week", date(2026, 11, 25))[:2] == (date(2026, 11, 23), date(2026, 11, 29))
    wk = category_matrix(stored_days(cfg, date(2026, 11, 23), date(2026, 11, 29)), cfg)
    assert list(wk.columns) == [date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25)]
    yr = category_matrix(stored_days(cfg, *period_bounds("year", date(2026, 11, 25))[:2]), cfg, "month")
    assert list(yr.columns) == [date(2026, 10, 1), date(2026, 11, 1)]
    assert yr.at["Automation", date(2026, 11, 1)] == 2 + 3 + 269
    assert category_table(yr, cfg, "2026", "month").headers[1:3] == ["Oct 2026", "Nov 2026"]
    assert period_bounds("month", date(2026, 2, 10))[:2] == (date(2026, 2, 1), date(2026, 2, 28))


def test_automation_percent_is_stored_per_day_for_the_graph(cfg):
    from src.ticket_panels import automation_figure
    from src.theme import load_theme
    from src.ticket_reports import load_automation_days, save_automation_day
    s = ageing_summary(load_tickets(cfg, date(2026, 11, 25)), cfg)
    assert not save_automation_day(s, cfg, date(2026, 11, 25))   # day not complete yet
    assert save_automation_day(s, cfg, date(2026, 11, 26))
    assert save_automation_day(s, cfg, date(2026, 11, 26))       # same day: replaced, not added
    days = load_automation_days(cfg, date(2026, 11, 1), date(2026, 11, 30))
    assert days.to_dict("records") == [{"day": date(2026, 11, 25), "automation": 269,
                                        "total": 315, "pct": 85.4}]
    fig = automation_figure(days, load_theme("airtel"), "Automation % by day")
    assert list(fig.data[0].text) == ["85.40%"]


def test_xlsx_without_openpyxl_says_how_to_fix(cfg, tmp_path, monkeypatch):
    import importlib.util
    (tmp_path / "RITM Report_1.xlsx").write_bytes(b"x")
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda n, *a: None if n == "openpyxl" else real(n, *a))
    t = load_tickets(replace(cfg, folder=str(tmp_path)), date(2026, 11, 25))
    assert "pip install -r requirements.txt" in t.error
