"""Read the figures of the Statistics page, as the person who asks for them."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.db.models import TelegramPeriod
from app.modules.analytics.configuration import AnalyticsUnavailableReason
from app.modules.analytics.metric_catalog import CalendarGrain, MetricKind
from app.modules.telegram.links import Person
from app.modules.telegram.requests import AsPerson

_DAYS = {TelegramPeriod.WEEK: 7, TelegramPeriod.MONTH: 30}


class Unavailable(Exception):
    """This installation has no figures now."""

    def __init__(self, reason: AnalyticsUnavailableReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


def _months_before(day: date, count: int) -> date:
    years, month = divmod(day.year * 12 + day.month - 1 - count, 12)
    return date(years, month + 1, 1)


@dataclass(frozen=True)
class Span:
    """Whole UTC days or months until now. Without a start it has no beginning."""

    start: date | None
    now: datetime
    step: CalendarGrain

    @classmethod
    def of(cls, period: TelegramPeriod, now: datetime) -> "Span":
        today = now.date()
        if period in _DAYS:
            start = today - timedelta(days=_DAYS[period] - 1)
            return cls(start, now, CalendarGrain.DAY)
        start = _months_before(today, 11) if period is TelegramPeriod.YEAR else None
        return cls(start, now, CalendarGrain.MONTH)

    @property
    def length(self) -> timedelta | None:
        """How far back the same stretch of time before this one begins."""
        if self.start is None:
            return None
        if self.step is CalendarGrain.MONTH:
            return self.start - _months_before(self.start, 12)
        return self.now.date() - self.start + timedelta(days=1)

    @property
    def query(self) -> dict[str, str | int]:
        if self.start is None:
            return {}
        return {
            "from": f"{self.start.isoformat()}T00:00:00Z",
            "to": f"{self.now.isoformat()}Z",
        }

    def steps(self, known: Iterable[date]) -> list[date]:
        """Every step of the span, also those in which nothing was printed."""
        first = self.start or min(known, default=self.now.date())
        if self.step is CalendarGrain.DAY:
            days = (self.now.date() - first).days
            return [first + timedelta(days=n) for n in range(days + 1)]
        last = self.now.date()
        count = (last.year - first.year) * 12 + last.month - first.month
        return [_months_before(last, count - n) for n in range(count + 1)]


@dataclass(frozen=True)
class Report:
    rows: list[dict]
    names: dict[str, str]

    def total(self, *measures: str) -> float | None:
        """Measures over the whole period. ``None`` when no print recorded them."""
        known = [
            value
            for row in self.rows
            for measure in measures
            if (value := row["values"][measure]["value"]) is not None
        ]
        return sum(known) if known else None

    def rate(self, measure: str) -> float | None:
        for row in self.rows:
            rate = row["values"][measure]
            if rate["denominator"]:
                return rate["numerator"] / rate["denominator"]
        return None

    def where(self, key: str, *values: object) -> "Report":
        return Report(
            [row for row in self.rows if row["keys"][key] in values], self.names
        )

    def by(self, key: str, *measures: str) -> dict:
        """The sum of each measure for each value of ``key``."""
        found: dict = {}
        for row in self.rows:
            sums = found.setdefault(row["keys"][key], [0.0] * len(measures))
            for at, measure in enumerate(measures):
                sums[at] += row["values"][measure]["value"] or 0
        return found

    def over_time(
        self, span: Span, *measures: str
    ) -> list[tuple[date, Sequence[float]]]:
        found = {
            date.fromisoformat(day): sums
            for day, sums in self.by("bucket", *measures).items()
        }
        nothing = [0.0] * len(measures)
        return [(step, found.get(step, nothing)) for step in span.steps(found)]


@dataclass(frozen=True)
class Figures:
    """The metrics of one person over one span. Reading raises ``Unavailable``."""

    as_person: AsPerson
    person: Person
    span: Span

    async def read(self, metric: MetricKind, **more: int) -> Report:
        return await self._read(metric.value, self.span.query | more)

    async def over_time(self, metric: MetricKind) -> Report:
        params = {**self.span.query, "step": self.span.step.value}
        return await self._read(f"{metric.value}/series", params)

    async def before(self, metric: MetricKind) -> Report | None:
        """The same stretch of time just before, unless this one has no start."""
        length = self.span.length
        if self.span.start is None or length is None:
            return None
        earlier = Span(self.span.start - length, self.span.now - length, self.span.step)
        return await self._read(metric.value, earlier.query)

    async def _read(self, path: str, params: Mapping[str, str | int]) -> Report:
        response = await self.as_person(
            self.person, "GET", f"analytics/metrics/{path}", params=params
        )
        response.raise_for_status()
        report = response.json()
        if report.get("status") == "unavailable":
            raise Unavailable(AnalyticsUnavailableReason(report["reason"]))
        labels = report.get("labels") or {}
        names = {**labels.get("printers", {}), **labels.get("models", {})}
        return Report(report["rows"], names)
