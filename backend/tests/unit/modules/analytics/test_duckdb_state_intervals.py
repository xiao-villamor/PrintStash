"""Printer state ranges require unambiguous ascending UTC instants."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.modules.analytics.duckdb_state_intervals import StateIntervalRange

_START = datetime(2026, 3, 1, tzinfo=UTC)


class TestStateIntervalRange:
    @pytest.mark.parametrize("seconds", [-1, 0])
    def test_rejects_nonascending_bounds(self, seconds):
        with pytest.raises(ValueError, match="start must precede"):
            StateIntervalRange(_START, _START + timedelta(seconds=seconds))

    def test_rejects_naive_bounds(self):
        with pytest.raises(ValueError, match="include a timezone"):
            StateIntervalRange(
                _START.replace(tzinfo=None), _START + timedelta(seconds=1)
            )

    def test_accepts_distinct_instants_at_the_same_wall_time(self):
        zone = ZoneInfo("Europe/Madrid")
        repeated = datetime(2026, 10, 25, 2, 30, tzinfo=zone)
        period = StateIntervalRange(repeated, repeated.replace(fold=1))
        assert period.end_at.timestamp() - period.start_at.timestamp() == 3600
