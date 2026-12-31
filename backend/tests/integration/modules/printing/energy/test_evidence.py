"""Resolve attempt evidence through persisted windows, channels and tariff revisions."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.db.models import Printer
from app.db.models.energy import (
    EnergyReading,
    Quantity,
)
from app.db.models.production_attempts import (
    AttemptEnergySource,
)
from app.db.models.types import PrintJobState
from app.modules.printing.energy.attribution import Source
from app.modules.printing.expenses.attempt_costs import compose_attempt
from tests._statements import StatementLog
from tests.factories.energy_meters import MINUTE, RATES, START, Meter
from tests.factories.energy_meters import meter as meter
from tests.factories.energy_tariffs import (
    NIGHT_RATE,
    ONE_PRICE,
    build_energy_tariff,
)
from tests.factories.protocols import MakeUser

AWAY = timedelta(hours=48)
ESTIMATED = RATES | {"power_watts": 200, "slicer_seconds": 7200}
ESTIMATED_MWH = 400_000


class TestEvidence:
    def test_replaying_a_reset_preserves_the_gap(self, meter: Meter) -> None:
        attempt = meter.attempt((START, START + 3 * MINUTE))
        binding = meter.bind()
        for i, value in enumerate((20_000, 30_000, 1_000, 11_000)):
            meter.reading(binding, START + i * MINUTE, value)
        with pytest.raises(IntegrityError), meter.session.begin_nested():
            meter.reading(binding, START + MINUTE, 30_000)
        meter.session.commit()

        from app.modules.printing.energy.evidence import summarize

        result = summarize(meter.session, attempt)
        assert result.energy_mwh is None
        assert (result.counter_mwh, result.counter_coverage) == (
            20_000,
            pytest.approx(2 / 3),
        )
        assert "counter_decreased" in result.diagnostics
        assert not meter.session.dirty

    @pytest.mark.parametrize("verified_middle", [True, False])
    def test_partial_power_series_uses_only_verified_time(
        self,
        meter: Meter,
        verified_middle: bool,
    ) -> None:
        attempt = meter.attempt((START, START + MINUTE))
        binding = meter.bind()
        meter.reading(binding, START, 100_000, quantity=Quantity.POWER)
        meter.reading(
            binding,
            START + MINUTE / 2,
            120_000,
            quantity=Quantity.POWER,
            verified=verified_middle,
        )
        meter.reading(binding, START + MINUTE, 140_000, quantity=Quantity.POWER)
        meter.session.commit()

        from app.modules.printing.energy.evidence import summarize

        summary = summarize(meter.session, attempt)
        assert summary.counter_mwh is None
        if verified_middle:
            assert (summary.source, summary.energy_mwh, summary.estimated) == (
                Source.POWER,
                2_000,
                True,
            )
            assert summary.power_coverage == 1
            assert summary.diagnostics == []
        else:
            assert summary.energy_mwh is None
            assert summary.power_coverage == 0
            assert "unverified_time" in summary.diagnostics

    def test_shelly_summary_preserves_estimate_with_query_endpoints(
        self, meter: Meter
    ) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START + timedelta(seconds=2), START + timedelta(seconds=58))
        )
        binding = meter.bind()
        for quantity, points in (
            (Quantity.POWER, ((1, 120_000), (59, 120_000))),
            (Quantity.ENERGY, ((5, 200), (55, 1000))),
        ):
            for at, value in points:
                meter.reading(
                    binding,
                    START + timedelta(seconds=at),
                    value,
                    quantity=quantity,
                    verified=False,
                    query_bounds=(
                        START + timedelta(seconds=at - 1),
                        START + timedelta(seconds=at + 1),
                    ),
                )
        meter.session.commit()

        summary = summarize(meter.session, attempt)
        assert (summary.source, summary.energy_mwh, summary.estimated) == (
            Source.POWER,
            1867,
            True,
        )
        assert summary.diagnostics == ["query_window"]
        assert summary.counter_mwh == 800
        assert summary.counter_coverage == pytest.approx(50 / 56)
        evidence = summary.model_dump(mode="json")["evidence"]
        assert evidence["counter"]["time_quality"] == "query_window"
        assert evidence["power"]["time_quality"] == "query_window"
        assert evidence["channels"][0]["epochs"][1]["first"] == {
            "query_window": {
                "start": "2026-01-15T12:00:00+00:00",
                "end": "2026-01-15T12:00:02+00:00",
            },
            "representative_at": "2026-01-15T12:00:01+00:00",
            "verified_time": False,
            "value": 120_000,
            "unit": "W",
            "resolution": 1,
        }

    @pytest.mark.parametrize("split", [False, True])
    def test_query_power_calendar_refuses_unverified_rate_split(
        self,
        meter: Meter,
        make_user: MakeUser,
        monkeypatch: pytest.MonkeyPatch,
        split: bool,
    ) -> None:
        from app.modules.printing.energy import tariff_schedule
        from app.modules.printing.energy.evidence import summarize
        from app.schemas.energy_tariffs import CalendarWrite

        second = timedelta(seconds=1)
        monkeypatch.setattr(tariff_schedule, "utcnow", lambda: START - MINUTE)
        bands = (
            [
                {"start_minute": 0, "end_minute": 720, "rate_per_kwh": "0.25"},
                {"start_minute": 720, "end_minute": 1440, "rate_per_kwh": "0.50"},
            ]
            if split
            else [{"start_minute": 0, "end_minute": 1440, "rate_per_kwh": "0.25"}]
        )
        tariff_schedule.append(
            meter.session,
            make_user(superuser=True),
            meter.printer_id,
            CalendarWrite.model_validate(
                {
                    "kind": "calendar",
                    "previous_version": None,
                    "currency": "EUR",
                    "zone": "UTC",
                    "weekdays": [bands] * 7,
                }
            ),
        )
        attempt = meter.attempt((START - 28 * second, START + 28 * second))
        binding = meter.bind(start=START - 30 * second)
        for at in (START - 29 * second, START, START + 29 * second):
            meter.reading(
                binding,
                at,
                120_000,
                quantity=Quantity.POWER,
                verified=False,
                query_bounds=(at - second, at + second),
            )
        meter.session.commit()

        summary = summarize(meter.session, attempt)
        assert summary.energy_mwh == 1867
        tariff = summary.model_dump(mode="json")["evidence"]["tariff"]
        if split:
            assert summary.tariff_amount is None
            assert tariff["pending_reason"] == "temporal_evidence"
        else:
            assert summary.tariff_amount == Decimal("0.000467")
            assert tariff["estimated"] is True

    @pytest.mark.parametrize("quantity", [Quantity.POWER, Quantity.ENERGY])
    def test_query_uncertainty_reaches_another_attempt(
        self, meter: Meter, quantity: Quantity
    ) -> None:
        from app.modules.printing.energy.evidence import summarize

        first = meter.attempt((START, START + timedelta(seconds=30)))
        second = meter.attempt(
            (START + timedelta(seconds=30), START + MINUTE), ordinal=2
        )
        binding = meter.bind()
        for at, start, end, value in [
            (5, 4, 6, 100_000),
            (29, 27, 31, 100_100),
            (40, 39, 41, 100_200),
        ]:
            meter.reading(
                binding,
                START + timedelta(seconds=at),
                value,
                quantity=quantity,
                verified=False,
                query_bounds=(
                    START + timedelta(seconds=start),
                    START + timedelta(seconds=end),
                ),
            )
        meter.session.commit()

        for attempt in (first, second):
            summary = summarize(meter.session, attempt)
            assert (
                summary.energy_mwh is summary.power_mwh is summary.counter_mwh is None
            )
            assert "query_window_boundary" in summary.diagnostics
            if quantity is Quantity.ENERGY:
                evidence = summary.model_dump(mode="json")["evidence"]
                assert evidence["channels"][0]["balance"]["unassigned_mwh"] == (
                    200 if attempt == first else 100
                )

    def test_enclosing_counter_pair_spanning_two_attempts_is_unassigned(
        self,
        meter: Meter,
    ) -> None:
        attempt = meter.attempt((START + MINUTE, START + 2 * MINUTE))
        meter.attempt((START + 2 * MINUTE, START + 3 * MINUTE), ordinal=2)
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + 3 * MINUTE, 30_000)
        meter.session.commit()

        from app.modules.printing.energy.evidence import summarize

        result = summarize(meter.session, attempt)
        assert result.energy_mwh is None
        assert result.counter_coverage == 0
        assert result.model_dump(mode="json")["evidence"]["channels"][0]["balance"] == {
            "valid_mwh": 30_000,
            "printing_mwh": 0,
            "idle_mwh": 0,
            "other_mwh": 0,
            "unassigned_mwh": 30_000,
        }

    def test_channel_replacement_preserves_certified_provider_evidence(
        self,
        meter: Meter,
        sql_statements: StatementLog,
    ) -> None:
        end = START + 30 * MINUTE
        switch = START + 15 * MINUTE
        attempt = meter.attempt(
            (START, end),
            production_rates=RATES,
            actual_duration_s=1800,
            filament_used_g=0,
            energy_kwh=0.5,
            provider_energy_kwh=0.5,
            energy_source=AttemptEnergySource.PROVIDER_HISTORY,
        )
        old = meter.bind(end=switch)
        new = meter.bind(start=switch)
        for binding, first, last, base, delta in (
            (old, START, switch, 12_400_000, 150_000),
            (new, switch, end, 100_000, 250_000),
        ):
            meter.reading(binding, first, base)
            meter.reading(binding, last, base + delta)
        meter.session.commit()

        from app.modules.printing.energy.evidence import summarize

        meter.session.refresh(attempt)
        with sql_statements.recording():
            result = summarize(meter.session, attempt)
        assert sql_statements.count == 4
        assert all(
            statement.sql.startswith("SELECT")
            for statement in sql_statements.statements
        )
        assert (result.source, result.energy_mwh, result.counter_coverage) == (
            Source.MEASURED_COUNTER,
            400_000,
            1,
        )
        assert result.alternatives == {"provider": 500_000}
        assert result.requires_review
        assert [
            channel["balance"]["valid_mwh"]
            for channel in result.model_dump(mode="json")["evidence"]["channels"]
        ] == [150_000, 250_000]
        serialized = json.dumps(result.model_dump(mode="json"))
        assert "private" not in serialized
        assert "Wh" in serialized

        charge = compose_attempt(
            attempt, result.energy_mwh, energy_estimated=result.estimated
        )
        assert charge.breakdown["machine"] == "0.800000"
        assert charge.breakdown["electricity"] == "0.100000"

    @pytest.mark.parametrize(
        ("legacy", "certified"), [(False, True), (True, True), (True, False)]
    )
    def test_energy_selection_preserves_frozen_legacy_pricing(
        self, meter: Meter, legacy: bool, certified: bool
    ) -> None:
        rates = RATES.copy()
        if legacy:
            rates.pop("electricity_per_hour")
        attempt = meter.attempt(
            (None, None),
            production_rates=rates,
            filament_used_g=0,
            production_cost=(
                {
                    "currency": "EUR",
                    "material": 0,
                    "machine": 1.25,
                    "total": 1.25,
                    "estimated": False,
                }
                if legacy
                else None
            ),
            energy_kwh=0.4,
            provider_energy_kwh=0.4 if certified else None,
            energy_source=AttemptEnergySource.PROVIDER_HISTORY if certified else None,
        )
        meter.session.commit()

        from app.modules.printing.energy.evidence import summarize

        result = summarize(meter.session, attempt)
        assert result.tariff_version is None
        assert result.counter_coverage is None
        charge = compose_attempt(
            attempt, result.energy_mwh, energy_estimated=result.estimated
        )
        if legacy:
            assert charge.breakdown["energy_mwh"] == (400_000 if certified else None)
            assert (
                result.model_dump(mode="json")["evidence"]["provider_totals"][0][
                    "energy_mwh"
                ]
                == 400_000
            )
            assert charge.breakdown["machine"] == "1.250000"
            assert charge.breakdown["electricity"] is None
        else:
            assert result.source is Source.PROVIDER
            assert charge.breakdown["machine"] is None
            assert Decimal(str(charge.breakdown["electricity"])) == Decimal("0.1")

    @pytest.mark.parametrize(
        ("limit", "diagnostic"),
        [
            ("_BINDING_LIMIT", "bindings_truncated"),
            ("_READING_LIMIT", "readings_truncated"),
            ("_ATTEMPT_LIMIT", "attempts_truncated"),
        ],
    )
    def test_truncated_input_cannot_produce_a_meter_total(
        self,
        meter: Meter,
        monkeypatch: pytest.MonkeyPatch,
        limit: str,
        diagnostic: str,
    ) -> None:
        attempt = meter.attempt((START, START + MINUTE))
        meter.attempt((START, START + MINUTE), ordinal=2)
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1_000)
        meter.session.commit()

        from app.modules.printing.energy import evidence

        monkeypatch.setattr(evidence, limit, 0)
        result = evidence.summarize(meter.session, attempt)
        assert result.requires_review
        assert result.energy_mwh is None
        assert result.counter_mwh is None
        assert diagnostic in result.diagnostics

    def test_retained_evidence_is_read_without_flushing(
        self,
        meter: Meter,
    ) -> None:
        from sqlalchemy import delete

        from app.modules.printing.energy.evidence import summarize
        from app.schemas.attempt_receipts import EnergySummary

        attempt = meter.attempt((START, START + MINUTE))
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1_000)
        meter.session.commit()
        pending = EnergyReading(
            binding_id=binding,
            quantity=Quantity.ENERGY,
            observed_at=START,
            received_at=START,
            source_key="pending",
            value=10,
            unit="Wh",
        )
        meter.session.add(pending)
        frozen = summarize(meter.session, attempt).model_dump_json()
        assert pending.id is None
        assert pending in meter.session.new
        meter.session.expunge(pending)

        meter.session.execute(delete(EnergyReading))
        meter.session.commit()
        assert summarize(meter.session, attempt).counter_mwh is None
        assert EnergySummary.model_validate_json(frozen).counter_mwh == 1_000

    @pytest.mark.parametrize("state", [PrintJobState.PRINTING, PrintJobState.COMPLETED])
    def test_open_active_neighbor_prevents_exclusive_attribution(
        self,
        meter: Meter,
        state: PrintJobState,
    ) -> None:
        attempt = meter.attempt((START, START + MINUTE))
        meter.attempt((START, None), ordinal=2, state=state)
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + MINUTE, 1_000)
        meter.session.commit()

        from app.modules.printing.energy.evidence import summarize

        result = summarize(meter.session, attempt)
        if state is PrintJobState.PRINTING:
            assert result.requires_review
            assert result.energy_mwh is None
        else:
            assert not result.requires_review
            assert result.energy_mwh == 1_000

    def test_nominal_leaves_out_the_time_a_print_stood_still(
        self, meter: Meter
    ) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + 60 * MINUTE),
            production_rates={"power_watts": 100},
            actual_duration_s=900,
        )
        meter.session.commit()

        assert summarize(meter.session, attempt).energy_mwh == 25_000

    def test_the_meter_covers_each_part_of_a_resumed_print(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        parts = [
            meter.attempt((START, START + 10 * MINUTE), state=PrintJobState.FAILED),
            meter.attempt((START + 20 * MINUTE, START + 30 * MINUTE), ordinal=2),
        ]
        binding = meter.bind()
        for minute, value in ((0, 0), (10, 5_000), (20, 5_100), (30, 12_100)):
            meter.reading(binding, START + minute * MINUTE, value)
        meter.session.commit()

        assert [summarize(meter.session, part).energy_mwh for part in parts] == [
            5_000,
            7_000,
        ]

    def test_nominal_uses_only_the_frozen_profile(self, meter: Meter) -> None:
        attempt = meter.attempt(
            (START, START + 15 * MINUTE), production_rates={"power_watts": 100}
        )
        meter.session.commit()

        from app.modules.printing.energy.evidence import summarize

        result = summarize(meter.session, attempt)
        assert (result.source, result.energy_mwh, result.estimated) == (
            Source.NOMINAL,
            25_000,
            True,
        )
        assert result.counter_coverage == 0


class TestUnwatchedPrint:
    """Its window tells when PrintStash heard of the print, not how long it took."""

    def test_a_complete_counter_does_not_charge_the_outage(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + AWAY), elapsed_known=False, production_rates=ESTIMATED
        )
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + AWAY, 5_000_000)
        meter.session.commit()

        result = summarize(meter.session, attempt)

        assert (result.source, result.energy_mwh) == (Source.NOMINAL, ESTIMATED_MWH)
        assert result.counter_mwh == 5_000_000
        assert not result.requires_review

    @pytest.mark.parametrize(
        ("quantity", "first", "last"),
        [(Quantity.ENERGY, 0, 1_000), (Quantity.POWER, 100_000, 100_000)],
    )
    def test_a_meter_of_only_its_last_minute_is_not_its_energy(
        self, meter: Meter, quantity: Quantity, first: int, last: int
    ) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + MINUTE), elapsed_known=False, production_rates=ESTIMATED
        )
        binding = meter.bind()
        meter.reading(binding, START, first, quantity=quantity)
        meter.reading(binding, START + MINUTE, last, quantity=quantity)
        meter.session.commit()

        result = summarize(meter.session, attempt)

        assert (result.source, result.energy_mwh) == (Source.NOMINAL, ESTIMATED_MWH)

    def test_without_an_estimate_its_energy_is_unknown(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + AWAY),
            elapsed_known=False,
            production_rates=ESTIMATED | {"slicer_seconds": None},
        )
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + AWAY, 5_000_000)
        meter.session.commit()

        result = summarize(meter.session, attempt)

        assert (result.source, result.energy_mwh) == (None, None)

    def test_the_estimate_needs_no_window(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (None, START), elapsed_known=False, production_rates=ESTIMATED
        )
        meter.session.commit()

        assert summarize(meter.session, attempt).energy_mwh == ESTIMATED_MWH

    @pytest.mark.parametrize(("seconds", "energy"), [(900, 50_000), (0, 0)])
    def test_a_measured_duration_is_not_cut_to_the_window(
        self, meter: Meter, seconds: int, energy: int
    ) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + MINUTE),
            elapsed_known=False,
            actual_duration_s=seconds,
            production_rates=ESTIMATED,
        )
        meter.session.commit()

        assert summarize(meter.session, attempt).energy_mwh == energy

    def test_the_energy_its_printer_measured_is_kept(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + AWAY),
            elapsed_known=False,
            production_rates=ESTIMATED,
            energy_kwh=0.3,
            provider_energy_kwh=0.3,
            energy_source=AttemptEnergySource.PROVIDER_HISTORY,
        )
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + AWAY, 5_000_000)
        meter.session.commit()

        result = summarize(meter.session, attempt)

        assert (result.source, result.energy_mwh) == (Source.PROVIDER, 300_000)
        assert not result.requires_review

    def test_a_stop_is_metered_until_it_was_last_seen(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        seen = START + 30 * MINUTE
        attempt = meter.attempt(
            (START, START + AWAY),
            state=PrintJobState.FAILED,
            elapsed_known=False,
            production_rates=ESTIMATED | {"last_seen_printing": seen.isoformat()},
        )
        binding = meter.bind()
        for at, value in ((START, 0), (seen, 50_000), (START + AWAY, 5_000_000)):
            meter.reading(binding, at, value)
        meter.session.commit()

        result = summarize(meter.session, attempt)

        assert (result.source, result.energy_mwh) == (Source.MEASURED_COUNTER, 50_000)

    def test_a_stop_without_frozen_terms_has_no_metered_energy(
        self, meter: Meter
    ) -> None:
        """Nothing tells whether its end was watched."""
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + AWAY), state=PrintJobState.FAILED, elapsed_known=False
        )
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + AWAY, 5_000_000)
        meter.session.commit()

        assert summarize(meter.session, attempt).energy_mwh is None

    def test_a_watched_print_keeps_its_meter(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        attempt = meter.attempt(
            (START, START + AWAY), elapsed_known=True, production_rates=ESTIMATED
        )
        binding = meter.bind()
        meter.reading(binding, START, 0)
        meter.reading(binding, START + AWAY, 5_000_000)
        meter.session.commit()

        result = summarize(meter.session, attempt)

        assert (result.source, result.energy_mwh) == (
            Source.MEASURED_COUNTER,
            5_000_000,
        )

    @pytest.mark.parametrize(
        ("hours", "amount", "pending"),
        [
            pytest.param(ONE_PRICE, Decimal("0.12"), None, id="one-price"),
            pytest.param(NIGHT_RATE, None, "temporal_evidence", id="night-rate"),
        ],
    )
    def test_only_a_tariff_of_one_price_prices_the_estimate(
        self,
        meter: Meter,
        hours: tuple[tuple[int, int, str], ...],
        amount: Decimal | None,
        pending: str | None,
    ) -> None:
        """Nobody knows in which hours it printed."""
        from app.modules.printing.energy.evidence import summarize

        build_energy_tariff(
            meter.session, meter.session.get_one(Printer, meter.printer_id), hours
        )
        attempt = meter.attempt(
            (START, START + MINUTE), elapsed_known=False, production_rates=ESTIMATED
        )
        meter.session.commit()

        result = summarize(meter.session, attempt)

        assert result.tariff_amount == amount
        tariff = result.model_dump(mode="json")["evidence"]["tariff"]
        assert tariff["pending_reason"] == pending

    def test_a_dearer_holiday_leaves_the_estimate_unpriced(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        tariff = build_energy_tariff(
            meter.session, meter.session.get_one(Printer, meter.printer_id), ONE_PRICE
        )
        assert tariff.calendar is not None
        holiday = {"start_minute": 0, "end_minute": 1440, "rate_per_kwh": "0.50"}
        tariff.calendar = tariff.calendar | {
            "exceptions": [{"day": "2026-12-25", "bands": [holiday]}]
        }
        attempt = meter.attempt(
            (START, START + MINUTE), elapsed_known=False, production_rates=ESTIMATED
        )
        meter.session.commit()

        assert summarize(meter.session, attempt).tariff_amount is None

    def test_a_stop_is_priced_in_the_hours_it_was_seen(self, meter: Meter) -> None:
        from app.modules.printing.energy.evidence import summarize

        build_energy_tariff(
            meter.session, meter.session.get_one(Printer, meter.printer_id), NIGHT_RATE
        )
        seen = START + 30 * MINUTE
        attempt = meter.attempt(
            (START, START + AWAY),
            state=PrintJobState.CANCELLED,
            elapsed_known=False,
            production_rates=ESTIMATED | {"last_seen_printing": seen.isoformat()},
        )
        meter.session.commit()

        assert summarize(meter.session, attempt).tariff_amount == Decimal("0.03")
