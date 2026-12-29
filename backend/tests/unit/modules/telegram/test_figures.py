"""A period is whole days or months, and a sum never hides what is unknown."""

from datetime import date, datetime

import pytest

from app.db.models import TelegramPeriod
from app.modules.telegram.figures import Report, Span

NOW = datetime(2026, 1, 15, 9, 30)


def _report(*rows: tuple[dict[str, object], dict[str, object]]) -> Report:
    return Report([{"keys": keys, "values": values} for keys, values in rows], {})


def _value(value: float | None) -> dict[str, float | None]:
    return {"value": value}


class TestSpan:
    @pytest.mark.parametrize(
        ("period", "start", "steps"),
        [
            (TelegramPeriod.WEEK, date(2026, 1, 9), 7),
            (TelegramPeriod.MONTH, date(2025, 12, 17), 30),
            (TelegramPeriod.YEAR, date(2025, 2, 1), 12),
        ],
    )
    def test_ends_now_after_whole_steps(
        self, period: TelegramPeriod, start: date, steps: int
    ) -> None:
        span = Span.of(period, NOW)
        found = span.steps([])
        assert (span.start, found[0], len(found)) == (start, start, steps)
        assert found[-1] <= NOW.date()

    def test_all_time_begins_with_the_first_print(self) -> None:
        span = Span.of(TelegramPeriod.ALL_TIME, NOW)
        assert span.query == {} and span.length is None
        assert span.steps([date(2025, 11, 1)]) == [
            date(2025, 11, 1),
            date(2025, 12, 1),
            date(2026, 1, 1),
        ]

    def test_all_time_without_prints_is_this_month(self) -> None:
        assert Span.of(TelegramPeriod.ALL_TIME, NOW).steps([]) == [date(2026, 1, 1)]

    def test_asks_in_utc(self) -> None:
        assert Span.of(TelegramPeriod.WEEK, NOW).query == {
            "from": "2026-01-09T00:00:00Z",
            "to": "2026-01-15T09:30:00Z",
        }


class TestReport:
    def test_a_total_without_records_is_unknown(self) -> None:
        nothing = _report(({}, {"grams": _value(None)}))
        some = _report(({}, {"grams": _value(None)}), ({}, {"grams": _value(2)}))
        assert nothing.total("grams") is None and some.total("grams") == 2

    def test_a_rate_of_nothing_is_unknown(self) -> None:
        none = _report(({}, {"rate": {"numerator": 0, "denominator": 0}}))
        half = _report(({}, {"rate": {"numerator": 1, "denominator": 2}}))
        assert none.rate("rate") is None and half.rate("rate") == 0.5

    def test_a_step_without_prints_is_zero(self) -> None:
        span = Span.of(TelegramPeriod.WEEK, NOW)
        report = _report(({"bucket": "2026-01-10"}, {"count": _value(3)}))
        found = report.over_time(span, "count")
        assert [parts[0] for _day, parts in found] == [0, 3, 0, 0, 0, 0, 0]

    def test_adds_up_the_rows_of_one_key(self) -> None:
        report = _report(
            ({"model": 1}, {"count": _value(3)}),
            ({"model": 2}, {"count": _value(5)}),
            ({"model": 1}, {"count": _value(None)}),
        )
        assert report.by("model", "count") == {1: [3], 2: [5]}
        assert report.where("model", 2).total("count") == 5
