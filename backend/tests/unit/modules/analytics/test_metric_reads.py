"""Metric period input must identify real instants and valid calendar zones."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.modules.analytics.metric_catalog import CalendarGrain
from app.modules.analytics.metric_reads import Calendar, MetricFilters

_MAR_29 = datetime(2026, 3, 29, tzinfo=UTC)
_AS_OF = datetime(2026, 3, 30, tzinfo=UTC)


class TestCalendarPeriod:
    def test_period_compares_repeated_wall_times_as_instants(self):
        madrid = ZoneInfo("Europe/Madrid")
        time = datetime(2026, 10, 25, 2, 30, tzinfo=madrid)
        bounds = MetricFilters(start_at=time, end_at=time.replace(fold=1))
        assert bounds.end_at.timestamp() - bounds.start_at.timestamp() == 3600

    def test_rejects_reversed_period(self):
        with pytest.raises(ValueError, match="start must precede"):
            MetricFilters(start_at=_AS_OF, end_at=_MAR_29)

    def test_rejects_naive_period(self):
        with pytest.raises(ValueError, match="include a timezone"):
            MetricFilters(start_at=_MAR_29.replace(tzinfo=None))

    def test_rejects_unknown_calendar_timezone(self):
        with pytest.raises(ValueError, match="Unknown IANA timezone"):
            Calendar(CalendarGrain.DAY, "Unknown/Timezone")


class TestMetricFilters:
    @pytest.mark.parametrize(
        "reference", ["printer_id", "collection_id", "model_id", "spool_filament_id"]
    )
    def test_refuses_a_reference_no_row_can_have(self, reference):
        with pytest.raises(ValueError, match="64-bit"):
            MetricFilters(**{reference: 2**63})

    def test_accepts_the_largest_reference(self):
        assert MetricFilters(printer_id=2**63 - 1).printer_id == 2**63 - 1
