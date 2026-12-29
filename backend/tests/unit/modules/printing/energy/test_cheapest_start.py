"""A cheapest start pays the lowest average rate over the whole print.

The price is the one the print will be charged: the tariff revision in force at
its start, at the effective local rate, through clock changes and date
exceptions. Among equal prices the print starts as early as it can.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from zoneinfo import ZoneInfo

import pytest

from app.modules.printing.energy.cheapest_start import (
    TariffPeriod,
    cheapest_start,
    is_flat,
    rate_from,
)
from app.modules.printing.energy.tariffs import (
    CalendarTariff,
    DateException,
    RateBand,
    TariffRevision,
)

HOUR = timedelta(hours=1)
PEAK = Decimal("0.30")
CHEAP = Decimal("0.10")
MONDAY = datetime(2026, 1, 5)


def bands(*prices: tuple[int, int, Decimal]) -> tuple[RateBand, ...]:
    return tuple(RateBand(start * 60, end * 60, price) for start, end, price in prices)


OVERNIGHT = bands((0, 6, CHEAP), (6, 22, PEAK), (22, 24, CHEAP))
FLAT = bands((0, 24, PEAK))


def calendar(
    day: tuple[RateBand, ...] = OVERNIGHT,
    *,
    zone: str = "UTC",
    exceptions: tuple[DateException, ...] = (),
    currency: str = "EUR",
) -> CalendarTariff:
    return CalendarTariff(
        TariffRevision(1, currency, datetime(2025, 1, 1), reference="tariff"),
        ZoneInfo(zone),
        (day,) * 7,
        exceptions,
    )


def choose(
    tariff: CalendarTariff, first: datetime, last: datetime, duration: timedelta
):
    choice = cheapest_start([TariffPeriod(first, last, tariff)], duration)
    assert choice is not None
    return choice


class TestCheapestStart:
    def test_waits_for_the_cheap_band(self) -> None:
        choice = choose(calendar(), MONDAY + 18 * HOUR, MONDAY + 32 * HOUR, 2 * HOUR)

        assert choice.at == MONDAY + 22 * HOUR
        assert choice.rate_per_kwh == Fraction(CHEAP)

    def test_starts_at_once_inside_a_cheap_band_that_fits(self) -> None:
        choice = choose(calendar(), MONDAY + 23 * HOUR, MONDAY + 32 * HOUR, 2 * HOUR)

        assert choice.at == MONDAY + 23 * HOUR

    def test_prices_an_overnight_band_across_midnight_as_one(self) -> None:
        choice = choose(calendar(), MONDAY + 18 * HOUR, MONDAY + 32 * HOUR, 8 * HOUR)

        assert choice.at == MONDAY + 22 * HOUR
        assert choice.rate_per_kwh == Fraction(CHEAP)

    def test_covers_the_whole_cheap_band_with_a_longer_print(self) -> None:
        choice = choose(calendar(), MONDAY + 12 * HOUR, MONDAY + 40 * HOUR, 10 * HOUR)

        assert choice.at == MONDAY + 20 * HOUR
        assert choice.rate_per_kwh == (Fraction(CHEAP) * 8 + Fraction(PEAK) * 2) / 10

    def test_takes_the_latest_start_when_the_price_only_falls(self) -> None:
        last = MONDAY + 21 * HOUR

        choice = choose(calendar(), MONDAY + 18 * HOUR, last, 3 * HOUR)

        assert choice.at == last

    def test_breaks_a_tie_with_the_earliest_start(self) -> None:
        choice = choose(calendar(), MONDAY + 18 * HOUR, MONDAY + 80 * HOUR, 2 * HOUR)

        assert choice.at == MONDAY + 22 * HOUR

    def test_the_only_possible_start_is_the_cheapest(self) -> None:
        choice = choose(calendar(), MONDAY, MONDAY, HOUR)

        assert choice.at == MONDAY

    @pytest.mark.parametrize(
        ("now", "expected"),
        [
            pytest.param(
                datetime(2026, 1, 5, 17), datetime(2026, 1, 6, 6), id="winter"
            ),
            pytest.param(
                datetime(2026, 7, 6, 17), datetime(2026, 7, 7, 5), id="summer"
            ),
        ],
    )
    def test_reads_bands_in_the_tariffs_own_zone(
        self, now: datetime, expected: datetime
    ) -> None:
        tariff = calendar(
            bands((0, 1, PEAK), (1, 3, CHEAP), (3, 24, PEAK)), zone="America/New_York"
        )

        assert choose(tariff, now, now + 24 * HOUR, 2 * HOUR).at == expected

    def test_a_skipped_hour_shortens_the_cheap_band(self) -> None:
        """02:00 to 03:00 does not exist on 29 March in Madrid."""
        tariff = calendar(
            bands((0, 1, PEAK), (1, 4, CHEAP), (4, 24, PEAK)), zone="Europe/Madrid"
        )
        now = datetime(2026, 3, 28, 12)

        choice = choose(tariff, now, now + 18 * HOUR, 3 * HOUR)

        assert choice.rate_per_kwh == (Fraction(CHEAP) * 2 + Fraction(PEAK)) / 3
        assert choice.at == datetime(2026, 3, 28, 23)

    def test_a_repeated_hour_lengthens_the_cheap_band(self) -> None:
        """02:00 to 03:00 happens twice on 25 October in Madrid."""
        tariff = calendar(
            bands((0, 1, PEAK), (1, 4, CHEAP), (4, 24, PEAK)), zone="Europe/Madrid"
        )
        now = datetime(2026, 10, 24, 12)

        choice = choose(tariff, now, now + 18 * HOUR, 4 * HOUR)

        assert choice.at == datetime(2026, 10, 24, 23)
        assert choice.rate_per_kwh == Fraction(CHEAP)

    def test_follows_a_date_exception(self) -> None:
        holiday = DateException(date(2026, 1, 5), bands((0, 24, Decimal("0.05"))))
        tariff = calendar(exceptions=(holiday,))

        choice = choose(tariff, MONDAY - 2 * HOUR, MONDAY + 40 * HOUR, 6 * HOUR)

        assert choice.at == MONDAY
        assert choice.rate_per_kwh == Fraction(Decimal("0.05"))

    def test_moves_to_a_cheaper_later_revision(self) -> None:
        change = MONDAY + 24 * HOUR
        periods = [
            TariffPeriod(MONDAY, change - timedelta(minutes=1), calendar()),
            TariffPeriod(
                change, MONDAY + 48 * HOUR, calendar(bands((0, 24, Decimal("0.01"))))
            ),
        ]

        choice = cheapest_start(periods, HOUR)

        assert choice is not None
        assert choice.at == change

    def test_prices_a_print_that_outlives_its_revision_with_the_one_it_began_in(
        self,
    ) -> None:
        change = MONDAY + 2 * HOUR
        periods = [
            TariffPeriod(MONDAY, change - timedelta(minutes=1), calendar()),
            TariffPeriod(change, change, calendar(bands((0, 24, Decimal("9"))))),
        ]

        choice = cheapest_start(periods, 6 * HOUR)

        assert choice is not None
        assert (choice.at, choice.rate_per_kwh) == (MONDAY, Fraction(CHEAP))

    def test_leaves_out_prices_in_another_currency(self) -> None:
        periods = [
            TariffPeriod(MONDAY, MONDAY + HOUR, calendar(FLAT)),
            TariffPeriod(
                MONDAY + 2 * HOUR,
                MONDAY + 9 * HOUR,
                calendar(bands((0, 24, Decimal("0.01"))), currency="USD"),
            ),
        ]

        choice = cheapest_start(periods, HOUR)

        assert choice is not None
        assert (choice.at, choice.currency) == (MONDAY, "EUR")

    def test_has_no_answer_without_a_tariff(self) -> None:
        assert cheapest_start([], HOUR) is None

    def test_rejects_a_print_without_duration(self) -> None:
        with pytest.raises(ValueError, match="longer than zero"):
            cheapest_start([TariffPeriod(MONDAY, MONDAY, calendar())], timedelta())


class TestRateFrom:
    def test_averages_the_bands_the_print_crosses(self) -> None:
        priced = rate_from(calendar(), MONDAY + 21 * HOUR, 2 * HOUR)

        assert priced.rate_per_kwh == (Fraction(PEAK) + Fraction(CHEAP)) / 2


class TestIsFlat:
    @pytest.mark.parametrize(
        ("tariff", "flat"),
        [
            pytest.param(calendar(FLAT), True, id="one-price"),
            pytest.param(calendar(), False, id="bands"),
            pytest.param(
                calendar(
                    FLAT,
                    exceptions=(
                        DateException(date(2026, 1, 1), bands((0, 24, CHEAP))),
                    ),
                ),
                False,
                id="exception",
            ),
        ],
    )
    def test_says_whether_the_price_ever_changes(
        self, tariff: CalendarTariff, flat: bool
    ) -> None:
        assert is_flat(tariff) is flat


class TestTariffPeriod:
    def test_rejects_an_end_before_its_start(self) -> None:
        with pytest.raises(ValueError, match="ends before"):
            TariffPeriod(MONDAY, MONDAY - HOUR, calendar())
