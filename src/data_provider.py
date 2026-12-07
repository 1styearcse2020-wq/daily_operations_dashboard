"""DataProvider interface used by every Streamlit page."""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from src.models import DashboardData, TimeWindow


def build_time_window(timezone_name: str, now: datetime | None = None) -> TimeWindow:
    """Today's [start, end) window as timezone-aware datetimes."""
    tz = ZoneInfo(timezone_name)
    now = now.astimezone(tz) if now else datetime.now(tz)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    # Add a calendar day and re-localize so DST zones stay correct.
    end = (start.replace(tzinfo=None) + timedelta(days=1)).replace(tzinfo=tz)
    return TimeWindow(start_of_day=start, end_of_day=end, now=now, timezone=timezone_name)


class DataProvider(ABC):
    """Frontend-facing contract. Implementations return DataFrames / typed results only."""

    @abstractmethod
    def load_dashboard_data(self, window: TimeWindow) -> DashboardData:
        """Fetch all enabled sources for the window. Must never raise for one source failing."""

    @abstractmethod
    def refetch_queries(self, data: DashboardData, query_ids: list[str]) -> DashboardData:
        """Fetch only the given reports again; other results are kept."""

    @abstractmethod
    def source_detail(self, data: DashboardData, query_id: str) -> pd.DataFrame:
        """Return the source-specific (raw) DataFrame of one query."""

    @abstractmethod
    def configuration_summary(self) -> pd.DataFrame:
        """Non-sensitive overview of configured sources (no env values)."""
