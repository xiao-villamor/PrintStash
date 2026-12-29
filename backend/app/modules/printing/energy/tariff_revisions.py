"""Which saved tariff revision prices a print, and the calendar it holds."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models.energy_tariffs import EnergyTariff
from app.modules.printing.energy.tariffs import (
    CalendarTariff,
    DateException,
    RateBand,
    TariffRevision,
)
from app.schemas.energy_tariffs import DayBands, TariffCalendar


def revision_at(
    session: Session, printer_id: int, start: datetime
) -> EnergyTariff | None:
    """Choose the newest admitted revision effective at this physical start.

    A newer revision supersedes all previously scheduled revisions effective
    at or after it, including on an explicit return to the frozen fixed rate.
    """
    return session.exec(
        select(EnergyTariff)
        .where(
            col(EnergyTariff.printer_id) == printer_id,
            col(EnergyTariff.effective_at) <= ensure_utc(start).replace(tzinfo=None),
        )
        .order_by(col(EnergyTariff.version).desc())
        .limit(1)
    ).first()


def calendar_for(row: EnergyTariff, config: TariffCalendar) -> CalendarTariff:
    """Read a revision as the tariff of any attempt that starts under it.

    Revisions are selected once at start. The next revision is a rule for another
    attempt's start, so it does not end this attempt's tariff.
    """

    def bands(day: DayBands) -> tuple[RateBand, ...]:
        return tuple(
            RateBand(item.start_minute, item.end_minute, item.rate_per_kwh)
            for item in day
        )

    return CalendarTariff(
        TariffRevision(
            row.version,
            config.currency,
            row.effective_at,
            f"printer-tariff/{row.version}",
        ),
        ZoneInfo(config.zone),
        tuple(bands(day) for day in config.weekdays),
        tuple(DateException(item.day, bands(item.bands)) for item in config.exceptions),
    )


def revisions_for_starts(
    session: Session, printer_id: int, first: datetime, last: datetime
) -> list[tuple[datetime, EnergyTariff]]:
    """Each revision that prices a start in ``[first, last]``, from when it does.

    A start before the first entry has no tariff. An older revision scheduled
    for later than a newer one never takes effect.
    """
    current = revision_at(session, printer_id, first)
    later = session.exec(
        select(EnergyTariff)
        .where(
            col(EnergyTariff.printer_id) == printer_id,
            col(EnergyTariff.effective_at) > first,
            col(EnergyTariff.effective_at) <= last,
        )
        .order_by(col(EnergyTariff.effective_at), col(EnergyTariff.version))
    ).all()
    in_force = [(first, current)] if current is not None else []
    for row in later:
        if not in_force or row.version > in_force[-1][1].version:
            if in_force and in_force[-1][0] == row.effective_at:
                in_force.pop()
            in_force.append((row.effective_at, row))
    return in_force
