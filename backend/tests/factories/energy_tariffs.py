"""Saved electricity tariffs, written as a day of hourly bands."""

from datetime import datetime

from sqlmodel import Session

from app.db.models import Printer
from app.db.models.energy_tariffs import EnergyTariff, TariffKind
from tests.factories._support import save

NIGHT_RATE = ((0, 6, "0.10"), (6, 22, "0.30"), (22, 24, "0.10"))
ONE_PRICE = ((0, 24, "0.30"),)


def build_energy_tariff(
    session: Session,
    printer: Printer,
    hours: tuple[tuple[int, int, str], ...] | None = NIGHT_RATE,
    *,
    effective_at: datetime = datetime(2025, 1, 1),
    version: int = 1,
    zone: str = "UTC",
    currency: str = "EUR",
) -> EnergyTariff:
    """One revision charging *hours* every day; ``None`` turns the calendar off."""
    day = [
        {"start_minute": start * 60, "end_minute": end * 60, "rate_per_kwh": price}
        for start, end, price in hours or ()
    ]
    return save(
        session,
        EnergyTariff(
            printer_id=printer.id,
            version=version,
            effective_at=effective_at,
            recorded_at=min(effective_at, datetime(2025, 1, 1)),
            created_by=None,
            kind=TariffKind.CALENDAR if hours else TariffKind.DISABLED,
            calendar={"currency": currency, "zone": zone, "weekdays": [day] * 7}
            if hours
            else None,
        ),
    )
