"""A report covers 93 local dates, however many hours the clocks add or remove.

When this goes red the page offers a period that the server then refuses, or the
server reads a longer period than its limits were measured for.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.schemas.cost_reports import CostReportQuery

LOS_ANGELES = "America/Los_Angeles"


def _local_days(first: str, after_last: str, timezone: str) -> CostReportQuery:
    zone = ZoneInfo(timezone)
    return CostReportQuery(
        currency="USD",
        start=datetime.fromisoformat(first).replace(tzinfo=zone),
        end=datetime.fromisoformat(after_last).replace(tzinfo=zone),
        timezone=timezone,
    )


class TestCostReportQuery:
    @pytest.mark.parametrize(
        ("first", "after_last", "timezone"),
        [
            pytest.param("2026-09-29", "2026-12-31", LOS_ANGELES, id="autumn"),
            pytest.param("2026-01-01", "2026-04-04", LOS_ANGELES, id="spring"),
            pytest.param("2026-09-29", "2026-12-31", "UTC", id="utc"),
        ],
    )
    def test_accepts_ninety_three_local_dates(
        self, first: str, after_last: str, timezone: str
    ) -> None:
        query = _local_days(first, after_last, timezone)

        assert query.start.date().isoformat() == first

    @pytest.mark.parametrize(
        "end",
        [
            pytest.param("2026-04-01T09:00:00+00:00", id="spring"),
            pytest.param("2026-12-30T09:00:00+00:00", id="autumn"),
        ],
    )
    def test_accepts_ninety_three_rolling_days(self, end: str) -> None:
        instant = datetime.fromisoformat(end)

        query = CostReportQuery(
            currency="USD",
            start=instant - timedelta(days=93),
            end=instant,
            timezone=LOS_ANGELES,
        )

        assert query.end == instant

    @pytest.mark.parametrize(
        ("first", "after_last", "timezone", "admissible"),
        [
            pytest.param(
                "2026-09-28", "2026-12-31", LOS_ANGELES, "2026-09-29", id="autumn"
            ),
            pytest.param(
                "2025-12-31", "2026-04-04", LOS_ANGELES, "2026-01-01", id="spring"
            ),
            pytest.param("2026-09-28", "2026-12-31", "UTC", "2026-09-29", id="utc"),
        ],
    )
    def test_names_the_first_date_a_longer_range_could_use(
        self, first: str, after_last: str, timezone: str, admissible: str
    ) -> None:
        with pytest.raises(ValidationError, match=admissible):
            _local_days(first, after_last, timezone)
