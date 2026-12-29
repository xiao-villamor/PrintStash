"""Choose when a print should start to pay the least for its electricity.

A print is priced with the tariff revision in force at its start for its whole
duration, which is how a finished print is charged
(:mod:`app.modules.printing.energy.tariff_revisions`). Power draw is taken as
constant, so the cheapest start is the one with the lowest average rate.
"""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from app.modules.printing.energy.attribution import Interval
from app.modules.printing.energy.tariffs import (
    CalendarTariff,
    RateWindow,
    calendar_rates,
)
from app.modules.printing.energy.units import require_naive_utc

_US = timedelta(microseconds=1)


@dataclass(frozen=True, slots=True)
class TariffPeriod:
    """The starts one tariff revision prices, both ends included."""

    first: datetime
    last: datetime
    tariff: CalendarTariff

    def __post_init__(self) -> None:
        require_naive_utc(self.first)
        require_naive_utc(self.last)
        if self.last < self.first:
            raise ValueError("tariff period ends before it begins")


@dataclass(frozen=True, slots=True)
class PricedStart:
    at: datetime
    rate_per_kwh: Fraction
    currency: str


def is_flat(tariff: CalendarTariff) -> bool:
    """Whether every hour of every day costs the same."""
    days = [*tariff.weekdays, *(item.bands for item in tariff.exceptions)]
    return len({band.rate_per_kwh for bands in days for band in bands}) == 1


class _CumulativePrice:
    """Rate integrated over time, answered at any instant of the priced span."""

    def __init__(self, rates: Sequence[RateWindow]) -> None:
        self._origin = rates[0].window.start
        self._starts = [rate.window.start for rate in rates]
        self._prices = [Fraction(rate.price) for rate in rates]
        self._before = [Fraction()]
        for rate, price in zip(rates, self._prices, strict=True):
            span = (rate.window.end - rate.window.start) // _US
            self._before.append(self._before[-1] + price * span)

    @property
    def changes(self) -> list[datetime]:
        return self._starts

    def until(self, instant: datetime) -> Fraction:
        index = bisect_right(self._starts, instant) - 1
        inside = (instant - self._starts[index]) // _US
        return self._before[index] + self._prices[index] * inside


def _cheapest_in(period: TariffPeriod, duration: timedelta) -> PricedStart:
    """The average rate is linear between rate changes at either end of the print."""
    price = _CumulativePrice(
        calendar_rates(period.tariff, Interval(period.first, period.last + duration))
    )
    starts = {period.first, period.last}
    for change in price.changes:
        starts.update(
            start
            for start in (change, change - duration)
            if period.first < start < period.last
        )
    length = duration // _US
    rate, at = min(
        ((price.until(start + duration) - price.until(start)) / length, start)
        for start in starts
    )
    return PricedStart(at, rate, period.tariff.revision.currency)


def cheapest_start(
    periods: Sequence[TariffPeriod], duration: timedelta
) -> PricedStart | None:
    """The start with the lowest average rate; the earliest one when several tie.

    Prices in another currency than the first period's cannot be compared, so
    those periods are left out.
    """
    if duration < _US:
        raise ValueError("a print lasts longer than zero")
    if not periods:
        return None
    currency = periods[0].tariff.revision.currency
    choices = (
        _cheapest_in(period, duration)
        for period in periods
        if period.tariff.revision.currency == currency
    )
    return min(choices, key=lambda choice: (choice.rate_per_kwh, choice.at))


def rate_from(
    tariff: CalendarTariff, start: datetime, duration: timedelta
) -> PricedStart:
    """What a print would pay per kWh if it started at ``start``."""
    return _cheapest_in(TariffPeriod(start, start, tariff), duration)
