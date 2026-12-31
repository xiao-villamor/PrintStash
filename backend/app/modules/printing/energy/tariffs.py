"""Price energy using an already resolved, frozen tariff revision."""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from itertools import pairwise
from zoneinfo import ZoneInfo

from .attribution import Interval, Segment, Source
from .units import require_naive_utc, require_nonnegative_units, round_units

_MINUTES_PER_DAY = 1440


def _validate_rate(rate: Decimal) -> None:
    if not rate.is_finite() or rate < 0:
        raise ValueError("rate must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class TariffRevision:
    version: int
    currency: str
    started_at: datetime
    reference: str
    ended_at: datetime | None = None

    def __post_init__(self) -> None:
        require_naive_utc(self.started_at)
        if self.ended_at is not None:
            Interval(self.started_at, self.ended_at)
        if self.version <= 0 or not self.reference.strip():
            raise ValueError("tariff requires a positive version and provenance")
        if len(self.currency) != 3 or any(
            letter not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" for letter in self.currency
        ):
            raise ValueError("tariff requires a three-letter currency code")


@dataclass(frozen=True, slots=True)
class FixedTariff:
    revision: TariffRevision
    rate_per_kwh: Decimal

    def __post_init__(self) -> None:
        _validate_rate(self.rate_per_kwh)


@dataclass(frozen=True, slots=True)
class RateBand:
    start_minute: int
    end_minute: int
    rate_per_kwh: Decimal

    def __post_init__(self) -> None:
        if not 0 <= self.start_minute < self.end_minute <= _MINUTES_PER_DAY:
            raise ValueError("rate band must be within one local day")
        _validate_rate(self.rate_per_kwh)


def _daily_schedule(bands: tuple[RateBand, ...]) -> tuple[RateBand, ...]:
    ordered = tuple(sorted(bands, key=lambda band: band.start_minute))
    next_minute = 0
    for band in ordered:
        if band.start_minute != next_minute:
            raise ValueError("rate bands must tile the local day")
        next_minute = band.end_minute
    if next_minute != _MINUTES_PER_DAY:
        raise ValueError("rate bands must tile the local day")
    return ordered


@dataclass(frozen=True, slots=True)
class DateException:
    day: date
    bands: tuple[RateBand, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "bands", _daily_schedule(self.bands))


@dataclass(frozen=True, slots=True)
class CalendarTariff:
    revision: TariffRevision
    zone: ZoneInfo
    weekdays: tuple[tuple[RateBand, ...], ...]
    exceptions: tuple[DateException, ...] = ()

    def __post_init__(self) -> None:
        if not self.zone.key:
            raise ValueError("calendar tariff requires an IANA zone")
        if len(self.weekdays) != 7:
            raise ValueError("calendar tariff requires seven local days")
        object.__setattr__(self, "weekdays", tuple(map(_daily_schedule, self.weekdays)))
        if len({item.day for item in self.exceptions}) != len(self.exceptions):
            raise ValueError("duplicate exception date")
        object.__setattr__(
            self,
            "exceptions",
            tuple(sorted(self.exceptions, key=lambda item: item.day)),
        )


class PendingReason(StrEnum):
    MISSING_ENERGY = "missing_energy"
    MISSING_TARIFF = "missing_tariff"
    OUTSIDE_REVISION = "outside_revision"
    TEMPORAL_EVIDENCE = "temporal_evidence"


@dataclass(frozen=True, slots=True)
class PricedPart:
    window: Interval
    energy_mwh: int
    rate_per_kwh: Decimal


@dataclass(frozen=True, slots=True)
class EnergyCharge:
    amount: Decimal | None
    currency: str | None
    revision: TariffRevision | None
    pending_reason: PendingReason | None
    estimated: bool = False
    parts: tuple[PricedPart, ...] = ()
    applied_rate_per_kwh: Decimal | None = None


def _local(instant: datetime, zone: ZoneInfo) -> datetime:
    return instant.replace(tzinfo=UTC).astimezone(zone)


def _utc_projection(wall: datetime, zone: ZoneInfo, fold: int) -> datetime:
    return wall.replace(tzinfo=zone, fold=fold).astimezone(UTC).replace(tzinfo=None)


def _utc_boundaries(wall: datetime, zone: ZoneInfo) -> tuple[datetime, ...]:
    early, late = sorted(
        (_utc_projection(wall, zone, 0), _utc_projection(wall, zone, 1))
    )
    if early == late:
        return (early,)

    # A missing or repeated wall time straddles a clock transition. Include the
    # jump itself: it can cross a band boundary without ever reaching that label.
    offset_before = _local(early, zone).utcoffset()
    low, high = early, late
    while high - low > timedelta(microseconds=1):
        middle = low + (high - low) // 2
        if _local(middle, zone).utcoffset() == offset_before:
            low = middle
        else:
            high = middle
    if _local(early, zone).replace(tzinfo=None) == wall:
        return (early, high, late)
    return (high,)


@dataclass(frozen=True, slots=True)
class RateWindow:
    window: Interval
    price: Decimal


def calendar_rates(tariff: CalendarTariff, window: Interval) -> tuple[RateWindow, ...]:
    exceptions = {exception.day: exception.bands for exception in tariff.exceptions}
    boundaries = {window.start, window.end}
    # UTC offsets have magnitude below one day, even around date-line changes.
    first_day = max(date.min.toordinal(), window.start.date().toordinal() - 1)
    last_day = min(date.max.toordinal(), window.end.date().toordinal() + 1)
    for ordinal in range(first_day, last_day + 1):
        day = date.fromordinal(ordinal)
        midnight = datetime.combine(day, time.min)
        for band in exceptions.get(day, tariff.weekdays[day.weekday()]):
            wall = midnight + timedelta(minutes=band.start_minute)
            boundaries.update(
                at
                for at in _utc_boundaries(wall, tariff.zone)
                if window.start < at < window.end
            )

    result: list[RateWindow] = []
    for start, end in pairwise(sorted(boundaries)):
        local = _local(start, tariff.zone)
        minute = local.hour * 60 + local.minute
        day = local.date()
        bands = exceptions.get(day, tariff.weekdays[day.weekday()])
        price = next(band.rate_per_kwh for band in bands if minute < band.end_minute)
        if result and result[-1].price == price:
            start = result.pop().window.start
        result.append(RateWindow(Interval(start, end), price))
    return tuple(result)


def _priced_segments(
    segments: Sequence[Segment],
    rates: tuple[RateWindow, ...],
    window: Interval,
    total_mwh: int,
) -> tuple[tuple[PricedPart, ...], bool] | None:
    ends = [rate.window.end for rate in rates]
    ordered = sorted(segments, key=lambda segment: segment.window)
    cursor = window.start
    complete = True
    for segment in ordered:
        if segment.window.start < cursor or segment.window.end > window.end:
            raise ValueError("pricing segments overlap or lie outside the attempt")
        complete &= segment.window.start == cursor
        cursor = segment.window.end
    if sum(segment.energy_mwh for segment in ordered) != total_mwh:
        raise ValueError("pricing segments do not match the energy total")
    if not complete or cursor != window.end:
        return None

    parts: list[PricedPart] = []
    estimated = False
    for segment in ordered:
        span = segment.window
        index = bisect_right(ends, span.start)
        estimated |= segment.method in (Source.POWER, Source.ESTIMATED_COUNTER)
        if span.end <= rates[index].window.end:
            parts.append(PricedPart(span, segment.energy_mwh, rates[index].price))
            continue
        if not segment.can_split and segment.energy_mwh != 0:
            return None
        estimated |= segment.energy_mwh != 0
        # Round cumulative energy from this segment so the tariff splits sum
        # to exactly the selected energy, including at a half-mWh boundary.
        weight = segment.weight(span)
        allocated = 0
        start = span.start
        while start < span.end:
            end = min(span.end, rates[index].window.end)
            cumulative = 0
            if weight and segment.energy_mwh:
                through = segment.weight(Interval(span.start, end))
                cumulative = round_units(segment.energy_mwh * through / weight)
            parts.append(
                PricedPart(
                    Interval(start, end), cumulative - allocated, rates[index].price
                )
            )
            allocated = cumulative
            start = end
            index += 1
    return tuple(parts), estimated


def _charge(
    revision: TariffRevision,
    energy_times_rate: Fraction,
    *,
    estimated: bool = False,
    parts: tuple[PricedPart, ...] = (),
    applied_rate_per_kwh: Decimal | None = None,
) -> EnergyCharge:
    # mWh per kWh and monetary micros per currency unit cancel. Round once,
    # after adding the complete line, independently of the caller's context.
    micros = round_units(energy_times_rate)
    require_nonnegative_units(micros)
    return EnergyCharge(
        Decimal(f"{micros}e-6"),
        revision.currency,
        revision,
        None,
        estimated,
        parts,
        applied_rate_per_kwh,
    )


def price_energy(
    tariff: FixedTariff | CalendarTariff | None,
    energy_mwh: int | None,
    *,
    window: Interval | None = None,
    segments: Sequence[Segment] = (),
    accepted_average_rate: Decimal | None = None,
) -> EnergyCharge:
    """Value one selected energy total. A calendar split needs temporal evidence."""
    revision = tariff.revision if tariff is not None else None
    currency = revision.currency if revision is not None else None
    if energy_mwh is None:
        return EnergyCharge(None, currency, revision, PendingReason.MISSING_ENERGY)
    require_nonnegative_units(energy_mwh)
    if tariff is None:
        return EnergyCharge(None, None, None, PendingReason.MISSING_TARIFF)
    revision = tariff.revision
    if window is not None and (
        window.start < revision.started_at
        or (revision.ended_at is not None and revision.ended_at < window.end)
    ):
        return EnergyCharge(None, currency, revision, PendingReason.OUTSIDE_REVISION)
    if isinstance(tariff, FixedTariff):
        return _charge(
            revision,
            energy_mwh * Fraction(tariff.rate_per_kwh),
            applied_rate_per_kwh=tariff.rate_per_kwh,
        )
    if energy_mwh == 0:
        return _charge(revision, Fraction())
    if window is not None:
        rates = calendar_rates(tariff, window)
        if len(rates) == 1:
            return _charge(
                revision,
                energy_mwh * Fraction(rates[0].price),
                applied_rate_per_kwh=rates[0].price,
            )
        if segments:
            priced = _priced_segments(segments, rates, window, energy_mwh)
            if priced is not None:
                parts, estimated = priced
                energy_times_rate = sum(
                    (part.energy_mwh * Fraction(part.rate_per_kwh) for part in parts),
                    Fraction(),
                )
                return _charge(
                    revision, energy_times_rate, estimated=estimated, parts=parts
                )
    if accepted_average_rate is not None:
        _validate_rate(accepted_average_rate)
        return _charge(
            revision,
            energy_mwh * Fraction(accepted_average_rate),
            estimated=True,
            applied_rate_per_kwh=accepted_average_rate,
        )
    return EnergyCharge(None, currency, revision, PendingReason.TEMPORAL_EVIDENCE)
