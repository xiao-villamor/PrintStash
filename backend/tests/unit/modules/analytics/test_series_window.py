"""The point budget counts the buckets the caller will actually see."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.modules.analytics.rollups import Resolution
from app.modules.analytics.series_window import (
    SeriesStep,
    SeriesWindow,
    SeriesWindowError,
)

_START = datetime(2026, 1, 1, tzinfo=UTC)


class TestSeriesWindow:
    @pytest.mark.parametrize(
        ("hours", "step", "count", "tier"),
        [
            pytest.param(0.25, SeriesStep.FIVE_SECONDS, 180, None, id="15-minutes"),
            pytest.param(1, SeriesStep.FIVE_SECONDS, 720, None, id="1-hour"),
            pytest.param(6, SeriesStep.THIRTY_SECONDS, 720, None, id="6-hours"),
            pytest.param(
                24, SeriesStep.FIVE_MINUTES, 288, Resolution.MINUTE, id="24-hours"
            ),
            pytest.param(
                168, SeriesStep.FIFTEEN_MINUTES, 672, Resolution.MINUTE, id="7-days"
            ),
            pytest.param(720, SeriesStep.HOUR, 720, Resolution.HOUR, id="30-days"),
            pytest.param(
                2160, SeriesStep.SIX_HOURS, 360, Resolution.HOUR, id="90-days"
            ),
        ],
    )
    def test_selects_smallest_automatic_step(self, hours, step, count, tier):
        window = SeriesWindow.plan(_START, _START + timedelta(hours=hours), "UTC")

        assert (window.step, len(window.buckets), window.tier) == (step, count, tier)

    def test_counts_both_partial_buckets_against_the_limit(self):
        start = _START + timedelta(seconds=1)
        end = start + timedelta(hours=1)

        window = SeriesWindow.plan(start, end, "Asia/Kathmandu")

        assert window.step is SeriesStep.FIFTEEN_SECONDS
        assert window.buckets[0].at == _START
        assert window.buckets[0].starts_at == start
        assert window.buckets[-1].ends_at == end
        assert window.buckets[-1].boundary == end + timedelta(seconds=14)

    @pytest.mark.parametrize(
        ("seconds", "count"), [(146, 30), (10000, 2000)], ids=["min", "max"]
    )
    def test_accepts_manual_point_limit_endpoints(self, seconds, count):
        window = SeriesWindow.plan(
            _START, _START + timedelta(seconds=seconds), "UTC", SeriesStep.FIVE_SECONDS
        )

        assert len(window.buckets) == count

    @pytest.mark.parametrize("seconds", [145, 10001], ids=["below-min", "above-max"])
    def test_rejects_manual_points_outside_the_limits(self, seconds):
        with pytest.raises(SeriesWindowError, match="30–2000 points"):
            SeriesWindow.plan(
                _START,
                _START + timedelta(seconds=seconds),
                "UTC",
                SeriesStep.FIVE_SECONDS,
            )

    def test_rejects_a_range_outside_automatic_capacity(self):
        with pytest.raises(SeriesWindowError, match="720 points"):
            SeriesWindow.plan(_START, _START + timedelta(days=721), "UTC")

    @pytest.mark.parametrize(
        ("date", "hours"),
        [("2026-03-29", 23), ("2026-10-25", 25)],
        ids=["spring", "autumn"],
    )
    def test_daily_bounds_follow_civil_time(self, date, hours):
        zone = ZoneInfo("Europe/Madrid")
        transition = datetime.fromisoformat(date).replace(tzinfo=zone)
        window = SeriesWindow.plan(
            transition - timedelta(days=15),
            transition + timedelta(days=15),
            zone.key,
            SeriesStep.DAY,
        )

        bucket = window.buckets[15]
        assert bucket.at.astimezone(zone) == transition
        assert bucket.ends_at - bucket.starts_at == timedelta(hours=hours)

    @pytest.mark.parametrize(
        ("date", "hours"),
        [("2026-03-29", 5), ("2026-10-25", 7)],
        ids=["spring", "autumn"],
    )
    def test_six_hour_bounds_follow_civil_time(self, date, hours):
        zone = ZoneInfo("Europe/Madrid")
        transition = datetime.fromisoformat(date).replace(tzinfo=zone)
        window = SeriesWindow.plan(
            transition - timedelta(days=4),
            transition + timedelta(days=4),
            zone.key,
            SeriesStep.SIX_HOURS,
        )

        bucket = window.buckets[16]
        assert bucket.at.astimezone(zone) == transition
        assert bucket.ends_at.astimezone(zone).hour == 6
        assert bucket.ends_at - bucket.starts_at == timedelta(hours=hours)

    @pytest.mark.parametrize("timezone", ["Asia/Kolkata", "Asia/Kathmandu"])
    @pytest.mark.parametrize("step", [SeriesStep.SIX_HOURS, SeriesStep.DAY])
    def test_subhour_local_boundaries_select_minute_rollups(self, timezone, step):
        start = _START.astimezone(ZoneInfo(timezone)).replace(hour=0, minute=0)
        window = SeriesWindow.plan(start, start + timedelta(days=31), timezone, step)

        assert window.buckets[0].at == start
        assert window.tier is Resolution.MINUTE

    def test_keeps_both_instants_of_a_repeated_local_hour(self):
        zone = ZoneInfo("Europe/Madrid")
        start = datetime(2026, 10, 25, 2, tzinfo=zone)
        end = start.replace(fold=1)

        window = SeriesWindow.plan(start, end, zone.key)

        assert window.buckets[-1].ends_at == end.astimezone(UTC)
        assert len(window.buckets) == 720

    @pytest.mark.parametrize(
        ("start", "end", "timezone", "message"),
        [
            pytest.param(_START, _START, "UTC", "precede", id="empty"),
            pytest.param(
                datetime.fromisoformat("0001-01-01T00:00:00+05:00"),
                _START,
                "UTC",
                "outside the supported calendar",
                id="utc-underflow",
            ),
            pytest.param(
                _START, _START - timedelta(seconds=1), "UTC", "precede", id="reversed"
            ),
            pytest.param(
                _START.replace(tzinfo=None),
                _START,
                "UTC",
                "include a timezone",
                id="naive",
            ),
            pytest.param(
                _START,
                _START + timedelta(seconds=1),
                "Invalid/Zone",
                "Unknown IANA",
                id="zone",
            ),
        ],
    )
    def test_rejects_invalid_query_bounds(self, start, end, timezone, message):
        with pytest.raises(SeriesWindowError, match=message):
            SeriesWindow.plan(start, end, timezone)
