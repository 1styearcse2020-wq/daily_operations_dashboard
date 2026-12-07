"""The four daily report tables: shipped CSVs, colour rules and the D-1 store."""
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from src.backend_data_provider import BackendDataProvider
from src.config import load_config
from src.daily_reports import (GOOD, MONTH, WARN, PreviousDay, build_report_table,
                               colour_task_rows, fmt_percent, load_previous, prune_history,
                               render_html, save_snapshot)
from src.data_provider import build_time_window
from src.models import ConnectionStatus as CS

SAMPLE = Path(__file__).resolve().parent.parent / "sample_data"
TZ = ZoneInfo("Asia/Kolkata")
WINDOW = build_time_window("Asia/Kolkata", datetime(2026, 11, 26, 12, tzinfo=TZ))
REPORTS = ["task_performance", "task_day", "task_night", "nonfield_order"]
COUNTS = ["<1_Sec", "1-5 Sec", "6-10 Sec", "11-15 Sec", "16-30 Sec", "31-60 Sec",
          "1-5 Min", "5-30 Min", ">30Min", "Failed", "TOTAL"]


@pytest.fixture()
def cfg(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_MODE", "csv")
    monkeypatch.setenv("CSV_DATA_FOLDER", str(SAMPLE))
    return load_config(env_file="/nonexistent.env")


@pytest.fixture()
def data(cfg):
    return BackendDataProvider(cfg).load_dashboard_data(WINDOW)


def _tones(table, header):
    i = table.headers.index(header)
    nodes = table.headers.index("Nodes")
    return {row[nodes]: tones[i] for row, tones in zip(table.cells, table.tones)}


# ------------------------------------------------------------------ shipped CSVs (today)
def test_four_csvs_ship_and_load(data):
    for qid in REPORTS:
        assert (SAMPLE / f"{qid}.csv").is_file()
        assert data.query_results[qid].status == CS.CSV_LOADED
        assert qid in data.report_tables


def test_day_plus_night_equals_overall():
    o, d, n = (pd.read_csv(SAMPLE / f"{q}.csv") for q in ("task_performance", "task_day", "task_night"))
    assert list(o["NODES"]) == list(d["NODES"]) == list(n["NODES"])
    assert (o[COUNTS] == d[COUNTS] + n[COUNTS]).all().all()
    for df in (o, d, n):   # buckets + Failed = TOTAL on every row
        assert (df[COUNTS[:-1]].sum(axis=1) == df["TOTAL"]).all()


def test_overall_numbers_and_totals_count_once(data):
    n = data.summaries["task_performance"].nodes
    assert len(n) == 22 and n["total"].sum() == 942_427 and n["failed"].sum() == 2_772
    assert not data.summaries["task_performance"].issues
    # Day and Night are parts of Overall, so the Overview totals use Overall only
    assert data.standardized["record_count"].sum() == 942_427


def test_tables_look_like_the_images(data):
    t = data.report_tables["task_day"]
    assert t.title == "NOKIA DAY TASK PERFORMANCE"
    assert t.headers[:4] == ["Node TYPE", "Nodes", "FTD%", "MTD%"] and t.headers[-1] == "Total"
    assert t.cells[0][:4] == ["BRAS", "BRAS", "0%", "0%"]
    gis = t.cells[2]
    assert gis[1] == "GIS" and gis[2] == "33.36%" and gis[14] == "2.7%"
    nf = data.report_tables["nonfield_order"]
    assert nf.headers[0] == "ACTION TYPE" and nf.cells[-1][-1] == "100%"
    assert nf.footer.startswith("For Any discrepancy")


@pytest.mark.parametrize("qid", ["task_performance", "task_day", "task_night"])
def test_without_d1_colours_match_the_image(data, qid):
    """No D-1 yet: every cell is coloured as in the uploaded images."""
    t = data.report_tables[qid]
    assert not t.previous.available
    image = {   # node: (FTD/MTD colour, Failed colour) read off the images
        "task_performance": {"BRAS": (GOOD, GOOD), "GIS": (GOOD, WARN), "GIS COPPER DB": (WARN, WARN),
                             "TAS": (WARN, GOOD), "HSS_NORTH": (WARN, GOOD), "SOLACE": None,
                             "NOTIFICATION": (WARN, GOOD), "LIB": (GOOD, GOOD), "UIV": (WARN, WARN)},
        "task_day": {"BRAS": (GOOD, WARN), "GIS FTTH DB": (WARN, WARN), "GIS COPPER DB": (WARN, GOOD),
                     "ENUM": (GOOD, GOOD), "NOTIFICATION": (WARN, GOOD), "ALTIPLANO_EMS": (WARN, GOOD)},
        "task_night": {"BRAS": (GOOD, GOOD), "GIS": (GOOD, WARN), "LIB": (GOOD, GOOD),
                       "NOTIFICATIONB2B": (GOOD, WARN), "SOUTH EMS": (GOOD, GOOD), "WEST LDAP": (WARN, WARN)},
    }[qid]
    ftd, mtd = _tones(t, "FTD%"), _tones(t, "MTD%")
    fftd, fmtd = _tones(t, "Failed FTD%"), _tones(t, "Failed MTD%")
    for node, want in image.items():
        if want is None:
            continue
        assert ftd[node] == mtd[node] == want[0], node
        assert fftd[node] == fmtd[node] == want[1], node
    assert "No data for 24 Nov 2026" in t.previous.note


def test_nonfield_fixed_highlights(data):
    t = data.report_tables["nonfield_order"]
    rows = {r[0]: tones for r, tones in zip(t.cells, t.tones)}
    assert rows["TOTAL_FOR_DAY IN %"][:6] == [GOOD] * 6 and rows["TOTAL_FOR_DAY IN %"][6] == ""
    assert rows["TOTAL_FOR_THE_MONTH IN %"][:6] == [MONTH] * 6
    assert set(rows["CHANGE"]) == {""}


# ------------------------------------------------------------------ colour rules with D-1
def _frame(ftd, mtd, fftd, fmtd):
    return pd.DataFrame({"NODE_TYPE": ["X"], "NODES": ["N1"], "FTD%": [ftd], "MTD%": [mtd],
                         "Failed_FTD%": [fftd], "Failed_MTD%": [fmtd], "TOTAL": [1]})


def _tbl(cfg):
    return cfg.queries["task_day"].table


@pytest.mark.parametrize("mtd_today, mtd_d1, want", [
    (95.0, 94.0, GOOD),   # MTD went up      -> green
    (93.0, 94.0, WARN),   # MTD went down    -> orange
    (94.0, 94.0, GOOD),   # unchanged        -> green (did not drop)
])
def test_mtd_vs_d1(cfg, mtd_today, mtd_d1, want):
    today = _frame(99.0, mtd_today, 0.1, 0.1)       # FTD >= MTD, so FTD% stays green
    prev = PreviousDay(_frame(0, mtd_d1, 0, 0.1), date(2026, 11, 25), "history", "x")
    tones = colour_task_rows(today, _tbl(cfg), prev)
    assert tones["FTD%"][0] == GOOD
    assert tones["MTD%"][0] == want


@pytest.mark.parametrize("fmtd_today, fmtd_d1, want", [
    (0.20, 0.10, WARN),   # failures rose    -> orange
    (0.10, 0.10, GOOD),   # equal            -> green
    (0.05, 0.10, GOOD),   # failures fell    -> green
])
def test_failed_mtd_vs_d1(cfg, fmtd_today, fmtd_d1, want):
    today = _frame(90, 90, 5.0, fmtd_today)        # Failed FTD > Failed MTD -> orange
    prev = PreviousDay(_frame(0, 0, 0, fmtd_d1), date(2026, 11, 25), "history", "x")
    tones = colour_task_rows(today, _tbl(cfg), prev)
    assert tones["Failed_FTD%"][0] == WARN
    assert tones["Failed_MTD%"][0] == want


def test_ftd_rules_and_blanks(cfg):
    df = pd.concat([_frame(90, 95, 0.1, 0.2), _frame(None, 95, None, 0.2)], ignore_index=True)
    df.loc[1, "NODES"] = "N2"
    tones = colour_task_rows(df, _tbl(cfg), None)
    assert tones["FTD%"].tolist() == [WARN, ""]        # FTD < MTD -> orange; blank -> none
    assert tones["MTD%"].tolist() == [WARN, ""]        # no D-1: follows FTD%
    assert tones["Failed_FTD%"].tolist() == [GOOD, ""]
    assert tones["Failed_MTD%"].tolist() == [GOOD, ""]


def test_d1_matched_by_node_type_and_node(cfg):
    today = pd.concat([_frame(99, 95, 0, 0), _frame(99, 95, 0, 0)], ignore_index=True)
    today.loc[1, "NODES"] = "NEW NODE"
    prev = PreviousDay(_frame(0, 96, 0, 0), date(2026, 11, 25), "history", "x")
    tones = colour_task_rows(today, _tbl(cfg), prev)
    assert tones["MTD%"].tolist() == [WARN, GOOD]      # matched -> dropped; unmatched -> falls back
    t = build_report_table("task_day", today, _tbl(cfg), prev)
    assert any("1 row(s) have no previous-day row" in n for n in t.notes)


# ------------------------------------------------------------------ D-1 store
def test_csv_mode_never_writes_history(data, cfg):
    assert not Path(cfg.settings.history_folder).exists()


def test_reports_show_d1_of_the_run_date(cfg):
    from src.daily_reports import report_date
    assert report_date(cfg.settings, date(2026, 11, 26)) == date(2026, 11, 25)


@pytest.fixture()
def with_d2(monkeypatch, cfg):
    """The shipped previous-day files: the 24 Nov (D-2) reports."""
    monkeypatch.setenv("PREVIOUS_DAY_FOLDER", str(SAMPLE / "previous"))
    c = load_config(env_file="/nonexistent.env")
    return BackendDataProvider(c).load_dashboard_data(WINDOW)


def test_shipped_d2_files_cross_check():
    o, d, n = (pd.read_csv(SAMPLE / "previous" / f"{q}.csv")
               for q in ("task_performance", "task_day", "task_night"))
    for df in (o, d, n):
        assert (df[COUNTS[:-1]].sum(axis=1) == df["TOTAL"]).all()
    s = lambda df: df.groupby("NODES")[COUNTS].sum()
    assert (s(o) == s(d).add(s(n), fill_value=0)).all().all()


def test_mtd_compared_with_d2(with_d2):
    t = with_d2.report_tables["task_performance"]
    assert t.previous.available and t.previous.as_of == date(2026, 11, 24)
    assert "Data for 25 Nov 2026; MTD compared with 24 Nov 2026" in t.previous.note
    mtd, fmtd = _tones(t, "MTD%"), _tones(t, "Failed MTD%")
    # GIS FTTH DB: MTD 94.96 (25 Nov) vs 95 (24 Nov) -> dropped -> orange
    assert mtd["GIS FTTH DB"] == WARN
    # TAS: 73.77 vs 73.89 -> orange; ENUM: 91.28 vs 91.36 -> orange; GIS COPPER DB: 37.12 vs 37.15
    assert mtd["TAS"] == mtd["ENUM"] == mtd["GIS COPPER DB"] == WARN
    # NORTH EMS: 41.4 vs 41.33 -> up -> green; ZTE NMS 65.38 vs 65.25 -> green
    assert mtd["NORTH EMS"] == mtd["ZTE NMS"] == GOOD
    # Failed MTD: GIS 2.29 vs 2.27 -> rose -> orange; NOTIFICATIONB2B 6.05 vs 6.21 -> fell -> green
    assert fmtd["GIS"] == WARN and fmtd["NOTIFICATIONB2B"] == GOOD
    # ALTIPLANO_EMS appears twice on 24 Nov: matched with its first row (23.22), not merged
    assert mtd["ALTIPLANO_EMS"] == WARN          # 22.99 < 23.22
    # FTD% keeps the FTD-vs-MTD rule (same as the image)
    assert _tones(t, "FTD%")["GIS FTTH DB"] == GOOD


def test_snapshot_then_previous_day(cfg):
    s = cfg.settings
    df = pd.read_csv(SAMPLE / "task_day.csv")
    assert save_snapshot(s, "task_day", df, date(2026, 11, 25)).is_file()
    prev = load_previous(s, "task_day", date(2026, 11, 26))
    assert prev.available and prev.origin == "history" and prev.as_of == date(2026, 11, 25)
    assert len(prev.data) == 22


def test_manual_previous_file_is_used_when_history_is_missing(cfg):
    s = cfg.settings
    folder = Path(s.previous_day_folder)
    folder.mkdir(parents=True)
    (folder / "task_night.csv").write_text((SAMPLE / "task_night.csv").read_text())
    prev = load_previous(s, "task_night", date(2026, 11, 26))
    assert prev.available and prev.origin == "manual"


def test_no_d1_on_first_of_month(cfg):
    s = cfg.settings
    save_snapshot(s, "task_day", pd.read_csv(SAMPLE / "task_day.csv"), date(2026, 11, 30))
    prev = load_previous(s, "task_day", date(2026, 12, 1))
    assert not prev.available and "MTD restarted" in prev.note


def test_db_mode_saves_the_data_date_and_uses_it_next_day(cfg, tmp_path):
    from dataclasses import replace
    from src.backend.csv_source_service import CsvSourceService
    # the "DB" reads sample_data/; the CSV cache is written to a temp folder;
    # refresh_frequency 0 = query on each load (the schedule is tested in test_csv_cache.py)
    db_cfg = replace(cfg, settings=replace(cfg.settings, data_source_mode="db",
                                           csv_folder=str(tmp_path / "cache"),
                                           refresh_frequency="0"))
    p = BackendDataProvider(db_cfg, query_service=CsvSourceService(cfg))
    p.load_dashboard_data(WINDOW)          # run on 26 Nov -> data for 25 Nov
    assert (Path(cfg.settings.history_folder) / "2026-11-25" / "task_day.csv").is_file()
    tomorrow = build_time_window("Asia/Kolkata", datetime(2026, 11, 27, 9, tzinfo=TZ))
    d = p.load_dashboard_data(tomorrow)    # data for 26 Nov, compared with 25 Nov
    t = d.report_tables["task_day"]
    assert t.previous.available and t.previous.as_of == date(2026, 11, 25)
    # same data both days: MTD unchanged -> green; Failed MTD unchanged -> green
    assert set(_tones(t, "MTD%").values()) == {GOOD}
    assert set(_tones(t, "Failed MTD%").values()) == {GOOD}


def test_prune_keeps_recent_days(cfg):
    s = cfg.settings
    df = pd.DataFrame({"A": [1]})
    save_snapshot(s, "x", df, date(2026, 9, 1))
    save_snapshot(s, "x", df, date(2026, 11, 20))
    prune_history(s, date(2026, 11, 26))
    left = sorted(p.name for p in Path(s.history_folder).iterdir())
    assert left == ["2026-11-20"]


# ------------------------------------------------------------------ HTML
def test_html_escapes_and_marks_cells(cfg):
    df = _frame(90, 95, 0.1, 0.2)
    df.loc[0, "NODES"] = "<b>x</b>"
    out = render_html(build_report_table("task_day", df, _tbl(cfg)))
    assert "&lt;b&gt;x&lt;/b&gt;" in out and "<b>x</b>" not in out
    assert "class='rpt-warn'>90%" in out and "data-report='task_day'" in out


def test_percent_format():
    assert [fmt_percent(v) for v in (0, 31, 0.03, 96.75, 7.9)] == ["0%", "31%", "0.03%", "96.75%", "7.9%"]


# ------------------------------------------------------------------ non field order: day vs month
def _nonfield(day, month):
    cols = ["ACTION_TYPE", "<1 Sec", "1-5 Sec", "6-10 Sec", "11-15 Sec", "16-30 Sec", "31-60 Sec", "Total"]
    return pd.DataFrame([["CHANGE", 1, 2, 3, 4, 5, 6, 21],
                         ["TOTAL_FOR_DAY IN %", *day, "100%"],
                         ["TOTAL_FOR_THE_MONTH IN %", *month, "100%"]], columns=cols)


@pytest.mark.parametrize("day, want", [
    (["1%", "70%", "10%", "5%", "6%", "8%"], GOOD),    # 92 vs 91  -> green
    (["1%", "69%", "10%", "5%", "6%", "9%"], GOOD),    # 91 vs 91  -> green (equal)
    (["1%", "60%", "10%", "5%", "6%", "18%"], WARN),   # 82 vs 91  -> orange
])
def test_nonfield_day_vs_month(cfg, day, want):
    month = ["1%", "69%", "10%", "5%", "6%", "9%"]
    t = build_report_table("nonfield_order", _nonfield(day, month), cfg.queries["nonfield_order"].table,
                           PreviousDay())
    rows = {r[0]: tones for r, tones in zip(t.cells, t.tones)}
    day_row = rows["TOTAL_FOR_DAY IN %"]
    assert day_row[:6] == [want] * 6                      # ACTION_TYPE + < 1 Sec .. 16-30 Sec
    assert rows["TOTAL_FOR_THE_MONTH IN %"][:6] == [MONTH] * 6
    assert set(rows["CHANGE"]) == {""}


# ------------------------------------------------------------------ order as in the daily emails
EMAIL_HEADERS = ["Node TYPE", "Nodes", "FTD%", "MTD%", "< 1 Sec", "1-5 Sec", "6-10 Sec",
                 "11-15 Sec", "16-30 Sec", "31-60 Sec", "1-5 Min", "5-30 Min", "> 30 Min",
                 "Failed", "Failed FTD%", "Failed MTD%", "Total"]
EMAIL_ROWS = [("BRAS", "BRAS"), ("GIS", "GIS FTTH DB"), ("GIS", "GIS"), ("GIS", "GIS COPPER DB"),
              ("IMS", "TAS"), ("IMS", "HSS_NORTH"), ("IMS", "HSS_SOUTH"), ("IMS", "ENUM"),
              ("LDAP", "WEST LDAP"), ("LDAP", "NORTH LDAP"), ("LDAP", "SOUTH LDAP"),
              ("LEO", "NOTIFICATIONB2B"), ("NMS", "ZTE NMS"), ("NMS", "NORTH EMS"),
              ("NMS", "ALTIPLANO_EMS"), ("NMS", "HUAWEI NMS"), ("NMS", "SOUTH EMS"),
              ("NMS", "TEJAS"), ("Nokia", "UIV"), ("Nokia", "FO_DB"), ("Nokia", "LIB"),
              ("SOLACE", "NOTIFICATION")]


@pytest.mark.parametrize("qid", ["task_performance", "task_day", "task_night"])
def test_rows_and_columns_follow_the_email_whatever_the_db_order(cfg, qid):
    df = pd.read_csv(SAMPLE / f"{qid}.csv")
    shuffled = df.sample(frac=1, random_state=7)[list(reversed(df.columns))]   # DB order
    t = build_report_table(qid, shuffled, cfg.queries[qid].table)
    assert t.headers == EMAIL_HEADERS
    assert [(r[0], r[1]) for r in t.cells] == EMAIL_ROWS


def test_column_names_with_spaces_instead_of_underscores_still_match(cfg):
    df = pd.read_csv(SAMPLE / "task_day.csv").rename(
        columns={"<1_Sec": "< 1 Sec", "Failed_FTD%": "FAILED FTD%", ">30Min": "> 30 MIN"})
    t = build_report_table("task_day", df, cfg.queries["task_day"].table)
    assert t.headers == EMAIL_HEADERS and not any("not in the data" in n for n in t.notes)


def test_unknown_rows_go_last_with_a_note(cfg):
    df = pd.read_csv(SAMPLE / "task_day.csv")
    extra = df.iloc[[0]].assign(NODE_TYPE="NEW", NODES="NEW NODE")
    t = build_report_table("task_day", pd.concat([extra, df]), cfg.queries["task_day"].table)
    assert (t.cells[-1][0], t.cells[-1][1]) == ("NEW", "NEW NODE")
    assert any("NEW / NEW NODE" in n for n in t.notes)
