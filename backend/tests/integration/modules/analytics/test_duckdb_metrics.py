"""Local calendar buckets agree with converting every fact to local time."""

import duckdb
import pytest

from app.modules.analytics.duckdb_metrics import _bucket, _calendar_facts
from app.modules.analytics.metric_catalog import CalendarGrain
from app.modules.analytics.metric_reads import Calendar, WeekStart

# Midnight DST changes (Havana, Santiago, Asuncion, Beirut), half-hour DST
# (Lord Howe), and fractional offsets (Kathmandu, Chatham, St John's).
_ZONES = (
    "Europe/Madrid",
    "America/Havana",
    "America/Santiago",
    "America/Asuncion",
    "Asia/Beirut",
    "Australia/Lord_Howe",
    "Asia/Kathmandu",
    "Pacific/Chatham",
    "America/St_Johns",
)
_CALENDARS = [Calendar(CalendarGrain.DAY, zone) for zone in _ZONES] + [
    Calendar(CalendarGrain.WEEK, "America/Havana", WeekStart.SUNDAY),
    Calendar(CalendarGrain.MONTH, "Pacific/Chatham"),
]


@pytest.fixture(scope="module")
def facts():
    engine = duckdb.connect()
    # Every seven minutes for two years, plus one fact with no time.
    engine.execute(
        """
        CREATE TABLE source AS
        SELECT sample AS occurred_at
        FROM range(TIMESTAMP '2024-01-01', TIMESTAMP '2026-01-01', INTERVAL 7 MINUTE)
            AS samples(sample)
        UNION ALL SELECT NULL
        """
    )
    yield engine
    engine.close()


class TestCalendarFacts:
    @pytest.mark.parametrize(
        "calendar", _CALENDARS, ids=lambda c: f"{c.grain.value}-{c.timezone}"
    )
    def test_boundaries_match_converting_each_fact(self, facts, calendar):
        bindings: dict = {}
        reference = facts.execute(
            f"""
            SELECT {_bucket(calendar, "occurred_at", bindings)} AS bucket, count(*)
            FROM source GROUP BY bucket ORDER BY bucket NULLS LAST
            """,
            bindings,
        ).fetchall()
        bindings = {}
        ctes = _calendar_facts(
            calendar, "occurred_at", "SELECT * FROM source", bindings
        )

        bucketed = facts.execute(
            f"WITH {', '.join(ctes)} "
            "SELECT bucket, count(*) FROM facts GROUP BY bucket ORDER BY bucket NULLS LAST",
            bindings,
        ).fetchall()

        assert bucketed == reference
