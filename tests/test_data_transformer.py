from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pandas as pd

from src.config import QueryConfig
from src.data_transformer import (FilterSpec, apply_filters, compute_kpis,
                                  hourly_trend, map_status, source_counts,
                                  standardize_query_result, status_distribution, truncate)
from src.models import STANDARD_COLUMNS, ConnectionStatus, QueryResult

TZ = ZoneInfo("Asia/Kolkata")
MAPPING = {"successful": ("SUCCESS", "COMPLETED"), "failed": ("FAILED",), "pending": ("PENDING",)}


def _query(**kw) -> QueryConfig:
    base = dict(query_id="q1", display_name="Report 1", source="db", sql="SELECT * FROM t",
                category="Cat", status_mapping=MAPPING)
    base.update(kw)
    return QueryConfig(**base)


def _result(df: pd.DataFrame) -> QueryResult:
    return QueryResult(query_id="q1", display_name="Report 1", source_name="db",
                       source_type="oracle", category="Cat", status=ConnectionStatus.HEALTHY,
                       data=df, row_count=len(df), succeeded_at=datetime(2026, 11, 19, 10, tzinfo=TZ))


RAW = pd.DataFrame({
    "CREATED_DATE": [datetime(2026, 11, 19, 9, 5), datetime(2026, 11, 19, 9, 40),
                     datetime(2026, 11, 19, 14, 0), None],
    "STATUS": ["success", "FAILED", " pending ", None],
    "CNT": [10, 2, "3", None],
    "ORDER_ID": ["A1", "A2", "A3", "A4"],
})


def test_standardize_without_config_keeps_all_rows():
    std = standardize_query_result(_result(RAW), _query())
    assert list(std.columns) == STANDARD_COLUMNS
    assert len(std) == 4
    assert set(std["status"]) == {"Unknown"}
    assert std["record_count"].sum() == 4
    assert std["raw_reference"].iloc[0] == "q1#1"


def test_standardize_with_columns_case_insensitive():
    q = _query(timestamp_column="created_date", status_column="status", count_column="cnt",
               reference_column="order_id")
    std = standardize_query_result(_result(RAW), q)
    assert list(std["status"]) == ["Successful", "Failed", "Pending", "Other"]
    assert std["record_count"].tolist() == [10, 2, 3, 0]
    assert std["record_time"].iloc[0] == time(9, 5)
    assert pd.isna(std["record_date"].iloc[3])
    assert std["raw_reference"].tolist() == ["A1", "A2", "A3", "A4"]


def test_standardize_empty():
    std = standardize_query_result(_result(pd.DataFrame()), _query())
    assert std.empty and list(std.columns) == STANDARD_COLUMNS


def test_map_status_handles_nulls():
    s = map_status(pd.Series(["COMPLETED", None, "weird"]), MAPPING)
    assert s.tolist() == ["Successful", "Other", "Other"]


def test_kpis():
    q = _query(timestamp_column="CREATED_DATE", status_column="STATUS", count_column="CNT")
    k = compute_kpis(standardize_query_result(_result(RAW), q))
    assert (k.total_records, k.successful, k.failed, k.pending) == (15, 10, 2, 3)
    unconfigured = compute_kpis(standardize_query_result(_result(RAW), _query()))
    assert unconfigured.successful is None and not unconfigured.status_configured
    assert compute_kpis(pd.DataFrame(columns=STANDARD_COLUMNS)).total_records == 0


def test_hourly_and_distributions():
    q = _query(timestamp_column="CREATED_DATE", status_column="STATUS")
    std = standardize_query_result(_result(RAW), q)
    hr = hourly_trend(std, today=date(2026, 11, 19))
    assert dict(zip(hr["hour"], hr["record_count"])) == {9: 2, 14: 1}
    assert hourly_trend(std, today=date(2026, 1, 1)).empty
    assert status_distribution(std)["record_count"].sum() == 4
    assert source_counts(std)["record_count"].iloc[0] == 4
    no_ts = standardize_query_result(_result(RAW), _query())
    assert hourly_trend(no_ts).empty
    assert status_distribution(no_ts).empty


def test_filters():
    q = _query(timestamp_column="CREATED_DATE", status_column="STATUS",
               reference_column="ORDER_ID")
    std = standardize_query_result(_result(RAW), q)
    assert len(apply_filters(std, FilterSpec())) == 4
    assert len(apply_filters(std, FilterSpec(statuses=["Failed"]))) == 1
    assert len(apply_filters(std, FilterSpec(time_from=time(9, 30), time_to=time(15)))) == 2
    assert len(apply_filters(std, FilterSpec(record_date=date(2026, 11, 19)))) == 3
    assert apply_filters(std, FilterSpec(search="a3"))["raw_reference"].tolist() == ["A3"]
    assert apply_filters(std, FilterSpec(sources=["missing"])).empty
    assert apply_filters(pd.DataFrame(), FilterSpec()).empty


def test_truncate():
    df = pd.DataFrame({"a": range(10)})
    out, cut = truncate(df, 3)
    assert len(out) == 3 and cut
    out, cut = truncate(df, 30)
    assert len(out) == 10 and not cut


