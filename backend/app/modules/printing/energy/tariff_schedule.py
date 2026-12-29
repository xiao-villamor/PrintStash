"""Resolve a printer's start-time tariff and admit immutable schedule revisions."""

from zoneinfo import ZoneInfoNotFoundError

from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import Printer, User
from app.db.models.energy_tariffs import EnergyTariff, TariffKind
from app.db.scopes import live
from app.db.transactions import read_snapshot, rollback_on_failure
from app.modules.printing import start_schedule
from app.modules.printing.dispatch_wake import wake_dispatch_after_commit
from app.modules.printing.energy.connections import require_admin
from app.modules.printing.energy.tariff_revisions import calendar_for, revision_at
from app.schemas.energy_tariffs import (
    CalendarRead,
    CalendarWrite,
    DisableRead,
    TariffCalendar,
    TariffRead,
    TariffScheduleRead,
    TariffWrite,
)


def _printer(session: Session, printer_id: int, *, lock: bool = False) -> None:
    query = select(col(Printer.id)).where(Printer.id == printer_id, live(Printer))
    if lock:
        query = query.with_for_update()
    if session.exec(query).one_or_none() is None:
        raise OperationError("printer_not_found", kind=ErrorKind.NOT_FOUND)


def _latest(session: Session, printer_id: int) -> EnergyTariff | None:
    return session.exec(
        select(EnergyTariff)
        .where(col(EnergyTariff.printer_id) == printer_id)
        .order_by(col(EnergyTariff.version).desc())
        .limit(1)
    ).first()


def _project(row: EnergyTariff) -> TariffRead:
    revision = dict(
        version=row.version,
        effective_at=ensure_utc(row.effective_at),
        recorded_at=ensure_utc(row.recorded_at),
    )
    if row.kind is TariffKind.DISABLED:
        return DisableRead.model_validate(revision)
    config = TariffCalendar.model_validate(row.calendar)
    return CalendarRead.model_validate(revision | config.model_dump())


def schedule(
    session: Session, printer_id: int, *, after_version: int, limit: int
) -> TariffScheduleRead:
    now = utcnow().replace(tzinfo=None)
    with read_snapshot(session):
        _printer(session, printer_id)
        current = revision_at(session, printer_id, now)
        latest = _latest(session, printer_id)
        newer = aliased(EnergyTariff)
        superseded = (
            select(col(newer.version))
            .where(
                col(newer.printer_id) == printer_id,
                col(newer.version) > col(EnergyTariff.version),
                col(newer.effective_at) <= col(EnergyTariff.effective_at),
            )
            .exists()
        )
        rows = list(
            session.exec(
                select(EnergyTariff)
                .where(
                    col(EnergyTariff.printer_id) == printer_id,
                    col(EnergyTariff.version)
                    > max(after_version, current.version if current else 0),
                    col(EnergyTariff.effective_at) > now,
                    ~superseded,
                )
                .order_by(col(EnergyTariff.version))
                .limit(limit + 1)
            )
        )
        return TariffScheduleRead(
            latest_version=latest.version if latest else None,
            current=_project(current) if current else None,
            future=[_project(row) for row in rows[:limit]],
            has_more=len(rows) > limit,
        )


def append(
    session: Session, actor: User, printer_id: int, payload: TariffWrite
) -> TariffRead:
    with rollback_on_failure(session):
        # The admin guard reserves the SQLite writer. PostgreSQL serializes
        # revisions for each printer on its row, even before revision 1 exists.
        actor_id = require_admin(session, actor)
        _printer(session, printer_id, lock=True)
        latest = _latest(session, printer_id)
        previous = latest.version if latest else None
        if payload.previous_version != previous:
            raise OperationError("energy_tariff_changed", kind=ErrorKind.CONFLICT)

        now = utcnow().replace(tzinfo=None)
        if latest and now < latest.recorded_at:
            raise OperationError("energy_clock_changed", kind=ErrorKind.CONFLICT)
        effective = (
            ensure_utc(payload.effective_at).replace(tzinfo=None)
            if payload.effective_at
            else now
        )
        if effective < now:
            raise OperationError(
                "energy_tariff_backdated", kind=ErrorKind.UNPROCESSABLE
            )

        row = EnergyTariff(
            printer_id=printer_id,
            version=(previous or 0) + 1,
            effective_at=effective,
            recorded_at=now,
            created_by=actor_id,
            kind=payload.kind,
            calendar=None,
        )
        if isinstance(payload, CalendarWrite):
            config = TariffCalendar.model_validate(
                payload.model_dump(exclude={"kind", "effective_at", "previous_version"})
            )
            try:
                calendar_for(row, config)
            except (ValueError, ZoneInfoNotFoundError) as exc:
                raise OperationError(
                    "energy_tariff_invalid_calendar", kind=ErrorKind.UNPROCESSABLE
                ) from exc
            row.calendar = config.model_dump(mode="json")

        result = _project(row)
        session.add(row)
        session.flush()
        if start_schedule.replan_for_printer(session, printer_id):
            wake_dispatch_after_commit(session)
        session.commit()
        return result
