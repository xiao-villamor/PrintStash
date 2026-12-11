"""Plan bounded, half-open telemetry buckets independently of the storage engine."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from itertools import islice, pairwise
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.modules.analytics.layout import SAMPLE_SECONDS
from app.modules.analytics.rollups import PUBLIC_RESOLUTIONS, Resolution

AUTO_MAX_POINTS = 720
MANUAL_MIN_POINTS = 30
MANUAL_MAX_POINTS = 2000
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_DAY = timedelta(days=1)


class SeriesStep(StrEnum):
    FIVE_SECONDS = "5s"
    FIFTEEN_SECONDS = "15s"
    THIRTY_SECONDS = "30s"
    MINUTE = "1m"
    FIVE_MINUTES = "5m"
    FIFTEEN_MINUTES = "15m"
    HOUR = "1h"
    SIX_HOURS = "6h"
    DAY = "1d"

    @property
    def width(self) -> timedelta:
        amount = int(self.value[:-1])
        return timedelta(
            seconds=amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[self.value[-1]]
        )


class SeriesWindowError(ValueError):
    pass


@dataclass(frozen=True)
class SeriesBucket:
    at: datetime
    starts_at: datetime
    ends_at: datetime
    boundary: datetime

    @property
    def expected_samples(self) -> int:
        cadence = timedelta(seconds=SAMPLE_SECONDS)
        # Count the capture slots intersecting the clipped bucket.
        slots, remainder = divmod(self.ends_at - self.starts_at, cadence)
        return slots + bool(remainder)


@dataclass(frozen=True)
class SeriesWindow:
    step: SeriesStep
    tier: Resolution | None
    buckets: tuple[SeriesBucket, ...]

    @classmethod
    def plan(
        cls,
        start: datetime,
        end: datetime,
        timezone: str,
        step: SeriesStep | None = None,
        *,
        manual_limits: bool = True,
        shortest: timedelta = timedelta(0),
    ) -> "SeriesWindow":
        """Plan buckets; an automatic step is never shorter than ``shortest``.

        Telemetry passes its sampling interval, so a short range sampled every
        30 seconds is not split into 5-second buckets that are mostly empty.
        """
        if start.utcoffset() is None or end.utcoffset() is None:
            raise SeriesWindowError("Series bounds must include a timezone")
        try:
            start, end = start.astimezone(UTC), end.astimezone(UTC)
        except OverflowError:
            raise SeriesWindowError(
                "Series bounds are outside the supported calendar"
            ) from None
        if start >= end:
            raise SeriesWindowError("Series start must precede its end")
        try:
            zone = ZoneInfo(timezone)
        except ValueError, ZoneInfoNotFoundError:
            raise SeriesWindowError("Unknown IANA timezone") from None

        maximum = AUTO_MAX_POINTS if step is None else MANUAL_MAX_POINTS
        candidates = (
            tuple(candidate for candidate in SeriesStep if candidate.width >= shortest)
            if step is None
            else (step,)
        )
        try:
            for candidate in candidates:
                buckets = tuple(
                    islice(_buckets(start, end, zone, candidate), maximum + 1)
                )
                if len(buckets) <= maximum:
                    if (
                        manual_limits
                        and step is not None
                        and len(buckets) < MANUAL_MIN_POINTS
                    ):
                        raise SeriesWindowError("Manual step must yield 30–2000 points")
                    return cls(candidate, _tier(candidate, buckets), buckets)
        except OverflowError:
            raise SeriesWindowError(
                "Series bounds are outside the supported calendar"
            ) from None
        if step is not None:
            raise SeriesWindowError("Manual step must yield 30–2000 points")
        raise SeriesWindowError(
            "No automatic step can fit this range within 720 points"
        )


def _boundaries(
    start: datetime, zone: ZoneInfo, step: SeriesStep
) -> Iterator[datetime]:
    width = step.width
    if width <= timedelta(hours=1):
        boundary = start - (start - _EPOCH) % width
        while True:
            yield boundary
            boundary += width

    # Six-hour and daily steps follow civil time. Choose the earlier fold for
    # ambiguous boundaries and shift nonexistent boundaries forward. Skipped
    # dates can map to a boundary already emitted.
    day = start.astimezone(zone).date() - _DAY
    previous = None
    while True:
        for hour in range(0, 24, width // timedelta(hours=1)):
            boundary = datetime.combine(day, time(hour), zone).astimezone(UTC)
            if previous is None or previous < boundary:
                yield boundary
                previous = boundary
        day += _DAY


def _buckets(
    start: datetime, end: datetime, zone: ZoneInfo, step: SeriesStep
) -> Iterator[SeriesBucket]:
    for at, boundary in pairwise(_boundaries(start, zone, step)):
        if at >= end:
            break
        if boundary > start:
            yield SeriesBucket(at, max(start, at), min(end, boundary), boundary)
        if boundary >= end:
            break


def _tier(step: SeriesStep, buckets: tuple[SeriesBucket, ...]) -> Resolution | None:
    for tier in PUBLIC_RESOLUTIONS:
        if step.width >= timedelta(seconds=tier) and all(
            tier.floor(point.at) == point.at
            and tier.floor(point.boundary) == point.boundary
            for point in buckets
        ):
            return tier
    return None
