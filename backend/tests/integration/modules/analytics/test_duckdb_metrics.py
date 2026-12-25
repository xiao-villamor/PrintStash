"""DuckDB metric facts: their sources and their local calendar buckets."""

import duckdb
import pytest

from app.modules.analytics.duckdb_metrics import _bucket, _calendar_facts, _source
from app.modules.analytics.metric_catalog import (
    METRICS,
    CalendarGrain,
    MetricDefinition,
    MetricSource,
)
from app.modules.analytics.metric_reads import Calendar, MetricFilters, WeekStart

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


def _definition(source: MetricSource) -> MetricDefinition:
    return next(d for d in METRICS.values() if d.source is source)


class TestSource:
    # Only these sources feed a calendar series, so only their time column
    # decides which bucket a fact lands in.
    @pytest.mark.parametrize(
        ("source", "time"),
        [
            (MetricSource.PRINT_JOB, "occurred_at"),
            (MetricSource.ARTIFACT, "uploaded_at"),
            (MetricSource.THERMAL_SUMMARY, "occurred_at"),
        ],
        ids=str,
    )
    def test_calendar_source_buckets_facts_by_its_time_column(self, source, time):
        facts = _source(_definition(source), MetricFilters(), {}, {}, "TRUE")

        assert facts.time == time

    def test_printer_state_intervals_have_no_sql_source(self):
        with pytest.raises(RuntimeError, match="no SQL fact source"):
            _source(
                _definition(MetricSource.PRINTER_STATE_INTERVAL),
                MetricFilters(),
                {},
                {},
                "TRUE",
            )
