"""Calendar revisions select by physical start and apply time-of-use prices."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlmodel import Session

from app.db.models.production_attempts import AttemptEnergySource
from app.modules.printing.energy.attribution import Source
from app.modules.printing.expenses.attempt_costs import compose_attempt
from tests.factories.energy_meters import (
    Meter,
)
from tests.factories.energy_meters import (
    meter as meter,
)
from tests.factories.protocols import MakeUser

DAY = [{"start_minute": 0, "end_minute": 1440, "rate_per_kwh": "0.25"}]
CALENDAR = {
    "kind": "calendar",
    "currency": "EUR",
    "zone": "America/Los_Angeles",
    "weekdays": [DAY] * 7,
}


class TestTariffSchedule:
    @pytest.mark.parametrize(
        ("start", "end", "hours", "peak"),
        [
            (datetime(2026, 3, 8, 8), datetime(2026, 3, 9, 7), 23, 1),
            (datetime(2026, 11, 1, 7), datetime(2026, 11, 2, 8), 25, 2),
        ],
    )
    def test_prices_persisted_calendar_across_dst(
        self,
        db_session: Session,
        make_user: MakeUser,
        meter: Meter,
        monkeypatch: pytest.MonkeyPatch,
        start: datetime,
        end: datetime,
        hours: int,
        peak: int,
    ) -> None:
        from app.modules.printing.energy import tariff_schedule
        from app.modules.printing.energy.evidence import summarize
        from app.schemas.energy_tariffs import CalendarWrite

        monkeypatch.setattr(
            tariff_schedule, "utcnow", lambda: start - timedelta(days=1)
        )
        bands = [
            {"start_minute": 0, "end_minute": 60, "rate_per_kwh": "0.25"},
            {"start_minute": 60, "end_minute": 120, "rate_per_kwh": "0.50"},
            {"start_minute": 120, "end_minute": 1440, "rate_per_kwh": "0.25"},
        ]
        tariff_schedule.append(
            db_session,
            make_user(superuser=True),
            meter.printer_id,
            CalendarWrite.model_validate(
                CALENDAR
                | {
                    "previous_version": None,
                    "exceptions": [{"day": start.date(), "bands": bands}],
                }
            ),
        )
        attempt = meter.attempt((start, end))
        binding = meter.bind(start=start)
        for hour in range(hours + 1):
            meter.reading(binding, start + timedelta(hours=hour), hour * 1_000_000)
        db_session.commit()
        result = summarize(db_session, attempt)
        assert (result.source, result.energy_mwh) == (
            Source.MEASURED_COUNTER,
            hours * 1_000_000,
        )
        assert (
            result.tariff_version,
            result.tariff_currency,
            result.tariff_amount,
        ) == (
            1,
            "EUR",
            Decimal(hours + peak) * Decimal("0.25"),
        )

    def test_cross_rate_provider_total_keeps_the_quoted_revision_pending(
        self,
        db_session: Session,
        make_user: MakeUser,
        meter: Meter,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.modules.printing.energy import tariff_schedule
        from app.modules.printing.energy.evidence import summarize
        from app.schemas.energy_tariffs import CalendarWrite, DisableWrite

        start = datetime(2026, 1, 1, 19, 30)
        now = start - timedelta(days=1)
        monkeypatch.setattr(tariff_schedule, "utcnow", lambda: now)
        actor = make_user(superuser=True)
        split = [
            {"start_minute": 0, "end_minute": 720, "rate_per_kwh": "0.25"},
            {"start_minute": 720, "end_minute": 1440, "rate_per_kwh": "0.50"},
        ]
        tariff_schedule.append(
            db_session,
            actor,
            meter.printer_id,
            CalendarWrite.model_validate(
                CALENDAR | {"previous_version": None, "weekdays": [split] * 7}
            ),
        )
        known = {
            "energy_kwh": 0.4,
            "provider_energy_kwh": 0.4,
            "energy_source": AttemptEnergySource.PROVIDER_HISTORY,
        }
        attempt = meter.attempt(
            (start, start + timedelta(hours=1)),
            production_rates={
                "currency": "EUR",
                "machine_per_hour": 1.65,
                "electricity_per_hour": 0.05,
                "electricity_per_kwh": 0.99,
                "material_per_kg": 20,
                "slicer_seconds": None,
                "slicer_grams": None,
            },
            filament_used_g=0,
            **known,
        )
        historic = meter.attempt((now - timedelta(hours=1), now), ordinal=2, **known)
        open_ended = meter.attempt((start, None), ordinal=3, **known)
        previously_priced = meter.attempt(
            (start - timedelta(hours=2), start - timedelta(hours=1)),
            ordinal=5,
            **known,
        )
        db_session.commit()
        result = summarize(db_session, attempt)
        assert result.tariff_version == 1
        assert result.tariff_currency == "EUR"
        assert result.energy_mwh == 400_000
        assert result.tariff_amount is None
        assert (
            result.model_dump(mode="json")["evidence"]["tariff"]["pending_reason"]
            == "temporal_evidence"
        )
        charge = compose_attempt(
            attempt,
            result.energy_mwh,
            energy_estimated=result.estimated,
            scheduled=True,
            scheduled_amount=result.tariff_amount,
        )
        assert charge.breakdown["electricity"] is None
        assert charge.breakdown["machine"] == "1.600000"
        assert summarize(db_session, historic).tariff_version is None
        assert summarize(db_session, open_ended).tariff_version == 1
        assert summarize(db_session, open_ended).tariff_amount is None
        original = summarize(db_session, previously_priced)
        assert original.tariff_amount == Decimal("0.100000")

        now = start + timedelta(minutes=15)
        tariff_schedule.append(
            db_session,
            actor,
            meter.printer_id,
            DisableWrite.model_validate({"kind": "disabled", "previous_version": 1}),
        )
        latest = meter.attempt((now, now + timedelta(hours=1)), ordinal=4, **known)
        db_session.commit()
        assert summarize(db_session, attempt).tariff_version == 1
        disabled = summarize(db_session, latest)
        assert disabled.tariff_version is None
        assert (
            disabled.model_dump(mode="json")["evidence"]["tariff"]["kind"] == "disabled"
        )
        assert summarize(db_session, previously_priced) == original
