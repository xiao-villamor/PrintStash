"""Frozen tariffs value energy at the effective local rate.

Clock changes and absent temporal evidence cannot invent a consumption profile.
"""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

import pytest

from app.modules.printing.energy.attribution import (
    AttemptWindow,
    Binding,
    Interval,
    Quantity,
    Reading,
    attribute_energy,
)
from app.modules.printing.energy.tariffs import (
    CalendarTariff,
    DateException,
    FixedTariff,
    PendingReason,
    RateBand,
    TariffRevision,
    price_energy,
)

RATE = Decimal("0.25")
START = datetime(2026, 1, 1)
REVISION = TariffRevision(1, "EUR", START, reference="launch")
FIXED = FixedTariff(REVISION, RATE)
BANDS = (
    RateBand(0, 60, RATE),
    RateBand(60, 180, Decimal("0.50")),
    RateBand(180, 1440, RATE),
)


def calendar(
    zone: str = "UTC", bands: tuple[RateBand, ...] = BANDS, **changes
) -> CalendarTariff:
    return replace(CalendarTariff(REVISION, ZoneInfo(zone), (bands,) * 7), **changes)


def series(window: Interval, points: list[tuple[int, int]], quantity=Quantity.ENERGY):
    binding = Binding(
        id=1,
        connection_id=1,
        connection_version=1,
        printer_id=1,
        physical_id="outlet",
        started_at=window.start,
        energy_entity="energy",
        power_entity="power",
    )
    readings = [
        Reading(
            id=index,
            binding_id=1,
            quantity=quantity,
            observed_at=window.start + timedelta(seconds=second),
            received_at=window.start + timedelta(seconds=second),
            source_key=str(index),
            epoch=0,
            value=value,
            unit="mWh" if quantity is Quantity.ENERGY else "mW",
        )
        for index, (second, value) in enumerate(points, start=1)
    ]
    attributed = attribute_energy([binding], readings, [AttemptWindow(1, 1, window)])
    return (
        attributed.attempts[1].counter
        if quantity is Quantity.ENERGY
        else attributed.attempts[1].power
    )


class TestPriceEnergy:
    def test_prices_known_energy_without_duration(self):
        charge = price_energy(FIXED, 400_000)
        assert (charge.amount, charge.currency) == (Decimal("0.100000"), "EUR")

    @pytest.mark.parametrize(
        ("start", "end", "hours", "amount"),
        [
            (datetime(2026, 3, 8, 8), datetime(2026, 3, 9, 7), 23, "6.000000"),
            (datetime(2026, 11, 1, 7), datetime(2026, 11, 2, 8), 25, "7.000000"),
        ],
    )
    def test_bills_effective_elapsed_time_on_dst_days(self, start, end, hours, amount):
        window = Interval(start, end)
        evidence = series(
            window, [(3600 * hour, 1_000_000 * hour) for hour in range(hours + 1)]
        )
        charge = price_energy(
            calendar("America/Los_Angeles"),
            evidence.energy_mwh,
            window=window,
            segments=evidence.segments,
        )
        assert charge.amount == Decimal(amount)
        assert sum(part.energy_mwh for part in charge.parts) == hours * 1_000_000

    @pytest.mark.parametrize(
        ("tariff", "value", "amount", "reason"),
        [
            (FixedTariff(REVISION, Decimal(0)), 1, Decimal("0.000000"), None),
            (FIXED, 0, Decimal("0.000000"), None),
            (FIXED, None, None, PendingReason.MISSING_ENERGY),
            (None, 42, None, PendingReason.MISSING_TARIFF),
        ],
    )
    def test_distinguishes_a_zero_price_or_quantity_from_absence(
        self, tariff, value, amount, reason
    ):
        charge = price_energy(tariff, value)
        assert (charge.amount, charge.pending_reason) == (amount, reason)

    def test_replaces_weekday_rates_with_a_dated_exception(self):
        exceptional = (RateBand(0, 1440, Decimal("1.00")),)
        tariff = calendar(exceptions=(DateException(date(2026, 1, 2), exceptional),))
        friday = Interval(datetime(2026, 1, 2, 1), datetime(2026, 1, 2, 2))
        saturday = Interval(datetime(2026, 1, 3, 1), datetime(2026, 1, 3, 2))
        assert price_energy(tariff, 1_000_000, window=friday).amount == Decimal("1.00")
        assert price_energy(tariff, 1_000_000, window=saturday).amount == Decimal(
            "0.50"
        )

    @pytest.mark.parametrize(
        "bands", [(RateBand(1, 1440, RATE),), (*BANDS, RateBand(0, 10, RATE))]
    )
    def test_rejects_gaps_or_overlaps_in_schedule(self, bands):
        with pytest.raises(ValueError, match="tile"):
            calendar(bands=bands)

    def test_rejects_duplicate_exception_dates(self):
        exception = DateException(date(2026, 1, 2), BANDS)
        with pytest.raises(ValueError, match="duplicate exception"):
            calendar(exceptions=(exception, exception))

    def test_rejects_invalid_revision(self):
        with pytest.raises(ValueError, match="currency"):
            TariffRevision(1, "", START, reference="launch")

    @pytest.mark.parametrize("with_long_pair", [False, True])
    def test_leaves_cross_rate_totals_pending_without_temporal_evidence(
        self, with_long_pair
    ):
        window = Interval(START, START + timedelta(hours=2))
        segments = ()
        if with_long_pair:
            evidence = series(window, [(0, 0), (7200, 1_000_000)])
            segments = evidence.segments
        charge = price_energy(calendar(), 1_000_000, window=window, segments=segments)
        assert charge.pending_reason is PendingReason.TEMPORAL_EVIDENCE
        assert charge.amount is None

    def test_prices_a_cross_rate_total_using_an_accepted_average(self):
        window = Interval(START, START + timedelta(hours=2))
        charge = price_energy(
            calendar(), 1_000_000, window=window, accepted_average_rate=Decimal("0.40")
        )
        assert charge.amount == Decimal("0.40")
        assert charge.estimated

    @pytest.mark.parametrize(
        ("quantity", "points", "energy", "split", "amount"),
        [
            (Quantity.POWER, [(0, 0), (60, 240_000)], 2000, (500, 1500), "0.000875"),
            (Quantity.ENERGY, [(0, 0), (60, 2000)], 2000, (1000, 1000), "0.000750"),
        ],
    )
    def test_prices_temporal_segments_at_their_effective_rates(
        self, quantity, points, energy, split, amount
    ):
        window = Interval(
            START + timedelta(seconds=3570), START + timedelta(seconds=3630)
        )
        evidence = series(window, points, quantity)
        charge = price_energy(
            calendar(), evidence.energy_mwh, window=window, segments=evidence.segments
        )
        assert evidence.energy_mwh == energy
        assert tuple(part.energy_mwh for part in charge.parts) == split
        assert charge.amount == Decimal(amount)
        assert charge.estimated

    def test_rejects_pricing_outside_a_frozen_revision(self):
        tariff = replace(
            FIXED, revision=replace(REVISION, ended_at=START + timedelta(hours=1))
        )
        charge = price_energy(
            tariff, 1_000_000, window=Interval(START, START + timedelta(hours=2))
        )
        assert charge.pending_reason is PendingReason.OUTSIDE_REVISION

    def test_consolidates_money_with_half_up_rounding(self):
        with localcontext(prec=1):
            charge = price_energy(FixedTariff(REVISION, Decimal("0.50")), 1)
        assert charge.amount == Decimal("0.000001")

    @pytest.mark.parametrize(
        ("window", "split"),
        [
            (
                Interval(
                    datetime(2026, 3, 8, 9, 59, 30), datetime(2026, 3, 8, 10, 0, 30)
                ),
                ("0.25", "0.50"),
            ),
            (
                Interval(
                    datetime(2026, 11, 1, 8, 59, 30), datetime(2026, 11, 1, 9, 0, 30)
                ),
                ("0.50", "0.25"),
            ),
        ],
    )
    def test_prices_a_transition_that_crosses_a_wall_clock_boundary(
        self, window, split
    ):
        boundary = 150 if window.start.month == 3 else 90
        bands = (RateBand(0, boundary, RATE), RateBand(boundary, 1440, Decimal("0.50")))
        evidence = series(window, [(0, 0), (60, 1000)])
        charge = price_energy(
            calendar("America/Los_Angeles", bands),
            1000,
            window=window,
            segments=evidence.segments,
        )
        assert tuple(part.rate_per_kwh for part in charge.parts) == tuple(
            map(Decimal, split)
        )
        assert tuple(part.energy_mwh for part in charge.parts) == (500, 500)
