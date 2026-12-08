from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from src.backend.database_manager import ExecutionOutput
from src.config import load_config
from scripts.export_nokia_task_history import export_history


class FakeDatabaseManager:
    def __init__(self):
        self.calls = []

    def execute(self, source, sql, params, max_rows, timeout_seconds):
        self.calls.append((source, sql, params, max_rows, timeout_seconds))
        report_day = params["start_of_day"].date()
        received = [
            datetime.combine(report_day, datetime.min.time()).replace(hour=7, minute=59),
            datetime.combine(report_day, datetime.min.time()).replace(hour=8),
            datetime.combine(report_day, datetime.min.time()).replace(hour=20, minute=59),
            datetime.combine(report_day, datetime.min.time()).replace(hour=21),
        ]
        frame = pd.DataFrame({
            "TASK_ID": [1, 2, 3, 4],
            "RECEIVED_TIME": received,
            "NE_COMPLETION_TIME": [value + timedelta(minutes=30) for value in received],
            "DOD_EXPORT_ELAPSED_INTERVAL": [timedelta(minutes=30)] * 4,
            "HRS": [0.5] * 4,
        })
        return ExecutionOutput(frame, truncated=False, elapsed_seconds=0.01)


class EmptyDatabaseManager:
    def execute(self, source, sql, params, max_rows, timeout_seconds):
        frame = pd.DataFrame(columns=[
            "TASK_ID",
            "RECEIVED_TIME",
            "NE_COMPLETION_TIME",
            "DOD_EXPORT_ELAPSED_INTERVAL",
            "HRS",
        ])
        return ExecutionOutput(frame, truncated=False, elapsed_seconds=0.01)


def test_default_exports_only_task_performance_for_each_prior_date(tmp_path: Path):
    config = load_config(env_file="/nonexistent.env")
    manager = FakeDatabaseManager()
    today = date(2026, 12, 8)

    results = export_history(config, manager, tmp_path, today=today)

    assert len(manager.calls) == 90
    assert manager.calls[0][2]["start_of_day"].date() == date(2026, 12, 7)
    assert manager.calls[-1][2]["start_of_day"].date() == date(2026, 9, 9)
    assert all(call[3] is None for call in manager.calls)
    assert len(results) == 90

    folder = tmp_path / "2026-12-07"
    overall = pd.read_csv(folder / "task_performance.csv")
    assert overall["TASK_ID"].tolist() == [1, 2, 3, 4]
    assert "HRS" in overall.columns
    assert "DOD_EXPORT_ELAPSED_INTERVAL" not in overall.columns
    assert sorted(path.name for path in folder.glob("*.csv")) == ["task_performance.csv"]


@pytest.mark.parametrize(("report_id", "expected_ids"), [
    ("task_day", [2, 3]),
    ("task_night", [1, 4]),
])
def test_exports_only_selected_shift_report(tmp_path: Path, report_id, expected_ids):
    config = load_config(env_file="/nonexistent.env")

    export_history(config, FakeDatabaseManager(), tmp_path, days=1,
                   today=date(2026, 12, 8), report_id=report_id)

    folder = tmp_path / "2026-12-07"
    selected = pd.read_csv(folder / f"{report_id}.csv")
    assert selected["TASK_ID"].tolist() == expected_ids
    assert sorted(path.name for path in folder.glob("*.csv")) == [f"{report_id}.csv"]


def test_empty_day_writes_only_selected_header_csv(tmp_path: Path):
    config = load_config(env_file="/nonexistent.env")

    export_history(config, EmptyDatabaseManager(), tmp_path, days=1, today=date(2026, 12, 8))

    folder = tmp_path / "2026-12-07"
    frame = pd.read_csv(folder / "task_performance.csv")
    assert frame.empty
    assert "HRS" in frame.columns
    assert sorted(path.name for path in folder.glob("*.csv")) == ["task_performance.csv"]


def test_rejects_unknown_report(tmp_path: Path):
    config = load_config(env_file="/nonexistent.env")

    with pytest.raises(ValueError, match="Unknown report"):
        export_history(config, FakeDatabaseManager(), tmp_path, days=1,
                       today=date(2026, 12, 8), report_id="nonfield_order")
