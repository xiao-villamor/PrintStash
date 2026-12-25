"""One printer per outlet, preserving closed intervals and stale-write fences."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import JobKind, Printer, PrinterRole, PrinterStatus, User
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyHealth,
    EnergyReading,
    EnergyWork,
    Quantity,
)
from app.db.scopes import live
from app.modules.identity import printer_rbac
from app.modules.printing.energy import connections
from app.modules.work.submission import nudge_after_commit
from app.schemas.energy import (
    BindingRead,
    BindingWrite,
    MeterRead,
    Point,
    ProbeEvidence,
    ProbeRequest,
)


def require_printer(
    session: Session, printer_id: int, *, lock: bool = False
) -> Printer:
    query = select(Printer).where(Printer.id == printer_id, live(Printer))
    if lock:
        query = query.with_for_update()
    row = session.exec(query).first()
    if row is None:
        raise OperationError("printer_not_found", kind=ErrorKind.NOT_FOUND)
    return row


def _active(
    session: Session, printer_id: int, *, lock: bool = False
) -> EnergyBinding | None:
    query = select(EnergyBinding).where(
        col(EnergyBinding.printer_id) == printer_id,
        col(EnergyBinding.ended_at).is_(None),
    )
    if lock:
        query = query.with_for_update()
    return session.exec(query).one_or_none()


# A power sample older than this no longer describes the outlet's present draw.
POWER_FRESHNESS = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class PowerSnapshot:
    """The outlet bound to a printer and its latest power report, if recent."""

    connection_name: str
    health: EnergyHealth
    milliwatts: int | None
    observed_at: datetime | None


def power_snapshots(
    session: Session, printer_ids: Collection[int]
) -> dict[int, PowerSnapshot]:
    """Read every active outlet and its newest power sample in two bounded queries."""
    if not printer_ids:
        return {}
    bound = session.exec(
        select(EnergyBinding, EnergyConnection.name)
        .join(EnergyConnection, col(EnergyConnection.id) == EnergyBinding.connection_id)
        .where(
            col(EnergyBinding.printer_id).in_(printer_ids),
            col(EnergyBinding.ended_at).is_(None),
        )
    ).all()
    if not bound:
        return {}
    since = utcnow() - POWER_FRESHNESS
    ranked = (
        select(
            col(EnergyReading.binding_id),
            col(EnergyReading.value),
            col(EnergyReading.observed_at),
            func.row_number()
            .over(
                partition_by=col(EnergyReading.binding_id),
                order_by=(
                    col(EnergyReading.observed_at).desc(),
                    col(EnergyReading.id).desc(),
                ),
            )
            .label("rank"),
        )
        .where(
            col(EnergyReading.binding_id).in_([row.id for row, _ in bound]),
            col(EnergyReading.quantity) == Quantity.POWER,
            col(EnergyReading.observed_at) >= since,
        )
        .subquery()
    )
    latest = {
        binding_id: (value, observed_at)
        for binding_id, value, observed_at in session.exec(
            select(ranked.c.binding_id, ranked.c.value, ranked.c.observed_at).where(
                ranked.c.rank == 1
            )
        ).all()
    }
    snapshots: dict[int, PowerSnapshot] = {}
    for row, name in bound:
        assert row.printer_id is not None and row.id is not None
        value, observed_at = latest.get(row.id, (None, None))
        snapshots[row.printer_id] = PowerSnapshot(name, row.health, value, observed_at)
    return snapshots


def current(session: Session, printer_id: int) -> BindingRead | None:
    require_printer(session, printer_id)
    row = _active(session, printer_id)
    return BindingRead.model_validate(row) if row else None


def _close(
    session: Session, printer_id: int, previous_id: int | None, now: datetime
) -> None:
    row = _active(session, printer_id, lock=True)
    if (row.id if row else None) != previous_id:
        raise OperationError("energy_binding_changed", kind=ErrorKind.CONFLICT)
    if row:
        if now < ensure_utc(row.started_at):
            raise OperationError("energy_clock_changed", kind=ErrorKind.CONFLICT)
        row.ended_at = now
        session.exec(
            update(EnergyWork)
            .where(col(EnergyWork.binding_id) == row.id)
            .values(due_at=None, lease_id=None, health=EnergyHealth.PAUSED)
        )
        session.flush()


def disconnect(
    session: Session, actor: User, printer_id: int, previous_id: int
) -> None:
    connections.require_admin(session, actor)
    require_printer(session, printer_id, lock=True)
    _close(session, printer_id, previous_id, utcnow())
    session.commit()


def bind(
    session: Session, actor: User, printer_id: int, payload: BindingWrite
) -> BindingRead:
    actor_id = connections.require_admin(session, actor)
    item = connections.probe(session, actor, payload.probe_id)
    connections.connection(session, item.connection_id, item.connection_version)
    printer = require_printer(session, printer_id, lock=True)
    session.refresh(item, with_for_update=True)
    if (
        not connections.probe_result(item).bindable
        or item.expires_at is None
        or ensure_utc(item.expires_at) <= utcnow()
    ):
        raise OperationError("energy_probe_required", kind=ErrorKind.CONFLICT)
    if (
        printer.status in (PrinterStatus.PRINTING, PrinterStatus.PAUSED)
        and not payload.immediate
    ):
        raise OperationError("energy_print_in_progress", kind=ErrorKind.CONFLICT)
    selection = ProbeRequest.model_validate(item.selection)
    evidence = ProbeEvidence.model_validate(item.result)
    assert selection.physical_id
    outlet = selection.physical_id.casefold()
    now = utcnow()
    _close(session, printer_id, payload.previous_id, now)
    # No backdating is admitted. Checking every interval ending after now
    # covers clock regression as well as an existing open interval.
    collision = session.exec(
        select(col(EnergyBinding.id))
        .where(
            or_(
                col(EnergyBinding.printer_id) == printer_id,
                col(EnergyBinding.physical_id) == outlet,
            ),
            col(EnergyBinding.printer_id).is_not(None),
            or_(
                col(EnergyBinding.ended_at).is_(None), col(EnergyBinding.ended_at) > now
            ),
        )
        .limit(1)
    ).first()
    if collision is not None:
        raise OperationError("energy_outlet_in_use", kind=ErrorKind.CONFLICT)
    sensors = {sensor.quantity: sensor.entity_id for sensor in evidence.sensors}
    row = EnergyBinding(
        printer_id=printer_id,
        physical_id=outlet,
        connection_id=item.connection_id,
        connection_version=item.connection_version,
        created_by=actor_id,
        started_at=now,
        energy_entity=sensors.get(Quantity.ENERGY),
        power_entity=sensors.get(Quantity.POWER),
        fingerprint=evidence.fingerprint,
        derived=selection.derived,
        confirmed_total=selection.confirmed_total,
        cadence_s=selection.cadence_s,
        publication_s=selection.publication_s,
        max_power_w=selection.max_power_w,
    )
    session.add(row)
    try:
        session.flush()
        assert row.id is not None
        session.add(
            EnergyWork(
                connection_id=row.connection_id,
                connection_version=row.connection_version,
                binding_id=row.id,
                selection=item.selection,
                result=item.result,
            )
        )
        item.expires_at = now
        nudge_after_commit(session, JobKind.PRINTING_ENERGY)
        result = BindingRead.model_validate(row)
        session.commit()
        return result
    except IntegrityError as error:
        session.rollback()
        raise OperationError("energy_outlet_in_use", kind=ErrorKind.CONFLICT) from error


def meter(
    session: Session, actor: User, printer_id: int, hours: int, limit: int
) -> MeterRead:
    printer_rbac.require_printer_role(session, actor, printer_id, PrinterRole.VIEW)
    require_printer(session, printer_id)
    row = _active(session, printer_id)
    due = (
        session.exec(
            select(EnergyWork.due_at).where(EnergyWork.binding_id == row.id)
        ).first()
        if row
        else None
    )
    now = utcnow()
    readings = session.exec(
        select(EnergyReading)
        .join(EnergyBinding, col(EnergyReading.binding_id) == EnergyBinding.id)
        .where(
            col(EnergyBinding.printer_id) == printer_id,
            EnergyReading.observed_at >= now - timedelta(hours=hours),
            EnergyReading.observed_at <= now,
        )
        .order_by(col(EnergyReading.observed_at).desc(), col(EnergyReading.id).desc())
        .limit(limit + 1)
    ).all()
    return MeterRead(
        health=row.health if row else None,
        last_success=row.last_success if row else None,
        next_due=due,
        error_code=row.error_code if row else None,
        points=[
            Point.model_validate(point, from_attributes=True)
            for point in reversed(readings[:limit])
        ],
        truncated=len(readings) > limit,
    )
