"""How many print hours each kind of care has left on every printer.

A printer's own prints are the clock. A print counts the time the printer
measured. A completed print without one counts the time from its start to its
finish when PrintStash knows both, and its slicer estimate otherwise. One that stopped
early without a measured time counts nothing, because nobody knows how far it
got. A deleted Model does not take back the hours its prints put on a machine.
"""

from collections.abc import Collection, Mapping

from sqlalchemy import Float, Subquery, case, cast, extract, func
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    MaintenanceCare,
    MaintenanceInterval,
    Metadata,
    PrinterMaintenanceLog,
    PrinterMaintenanceWindow,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.scopes import live
from app.modules.printing.fleet import require_printer
from app.modules.printing.sent_files import is_print
from app.schemas.fleet import MaintenanceLogRead, MaintenanceWindowRead
from app.schemas.printer_care import (
    CareIntervalRead,
    FleetCareRead,
    PrinterCareRead,
    PrinterCaresRead,
    ServiceCreate,
    ServicePage,
)

DEFAULT_PRINT_HOURS: Mapping[MaintenanceCare, int] = {
    MaintenanceCare.LUBRICATION: 500,
    MaintenanceCare.BELTS: 800,
    MaintenanceCare.NOZZLE: 300,
}
MAX_PLANNED = 100
_ENDED = (PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED)


def read_intervals(session: Session) -> list[CareIntervalRead]:
    chosen = {
        row.care: row.print_hours for row in session.exec(select(MaintenanceInterval))
    }
    return [
        CareIntervalRead(care=care, print_hours=chosen.get(care, default))
        for care, default in DEFAULT_PRINT_HOURS.items()
    ]


def change_intervals(
    session: Session, print_hours: Mapping[MaintenanceCare, int]
) -> list[CareIntervalRead]:
    for care, hours in print_hours.items():
        session.merge(MaintenanceInterval(care=care, print_hours=hours))
    session.commit()
    return read_intervals(session)


def read_fleet_care(session: Session, printer_ids: Collection[int]) -> FleetCareRead:
    return FleetCareRead(
        intervals=read_intervals(session),
        printers=_printers(session, printer_ids),
        planned=_planned(session, printer_ids),
    )


def _printers(session: Session, printer_ids: Collection[int]) -> list[PrinterCaresRead]:
    done = _last_done(printer_ids)
    last_done = {
        printer_id: dict(zip(MaintenanceCare, instants, strict=True))
        for printer_id, *instants in session.connection().execute(sa_select(done))
    }
    hours = _print_hours(session, printer_ids, done)
    return [
        PrinterCaresRead(
            printer_id=printer_id,
            print_hours=hours.get((printer_id, None), 0.0),
            cares=[
                PrinterCareRead(
                    care=care,
                    last_done_at=instant,
                    print_hours_since=hours.get((printer_id, care), 0.0),
                )
                for care, instant in last_done.get(printer_id, {}).items()
                if instant is not None
            ],
        )
        for printer_id in sorted(printer_ids)
    ]


def _last_done(printer_ids: Collection[int]) -> Subquery:
    """One row for each printer, with a column for each kind of care."""
    category = func.lower(col(PrinterMaintenanceLog.category))
    performed_at = col(PrinterMaintenanceLog.performed_at)
    return (
        select(
            col(PrinterMaintenanceLog.printer_id),
            *(
                func.max(case((category == care.value, performed_at))).label(care.value)
                for care in MaintenanceCare
            ),
        )
        .where(
            col(PrinterMaintenanceLog.printer_id).in_(printer_ids),
            live(PrinterMaintenanceLog),
        )
        .group_by(col(PrinterMaintenanceLog.printer_id))
        .subquery()
    )


def _print_hours(
    session: Session, printer_ids: Collection[int], done: Subquery
) -> dict[tuple[int, MaintenanceCare | None], float]:
    """Hours in total under ``None``, and since each kind of care was last done."""
    completed = col(PrintJob.state) == PrintJobState.COMPLETED
    started_at, finished_at = col(PrintJob.started_at), col(PrintJob.finished_at)
    known = col(PrintJob.start_time_known) & col(PrintJob.finish_time_known)
    elapsed = cast(extract("epoch", finished_at) - extract("epoch", started_at), Float)
    seconds = func.coalesce(
        col(PrintJob.actual_duration_s),
        case((completed & known & (finished_at > started_at), elapsed)),
        case((completed, col(Metadata.estimated_time_s))),
        0,
    )
    ended = func.coalesce(col(PrintJob.finished_at), col(PrintJob.created_at))
    since = (
        func.sum(case((ended > done.c[care.value], seconds), else_=0))
        for care in MaintenanceCare
    )
    rows = session.exec(
        select(col(PrintJob.printer_id), func.sum(seconds), *since)
        .select_from(PrintJob)
        .outerjoin(Metadata, col(Metadata.file_id) == col(PrintJob.file_id))
        .outerjoin(done, done.c.printer_id == col(PrintJob.printer_id))
        .where(
            col(PrintJob.printer_id).in_(printer_ids),
            live(PrintJob),
            col(PrintJob.state).in_(_ENDED),
            is_print(),
        )
        .group_by(col(PrintJob.printer_id))
    )
    return {
        (printer_id, kind): value / 3600
        for printer_id, *sums in rows
        if printer_id is not None
        for kind, value in zip((None, *MaintenanceCare), sums, strict=True)
    }


def _planned(
    session: Session, printer_ids: Collection[int]
) -> list[MaintenanceWindowRead]:
    rows = session.exec(
        select(PrinterMaintenanceWindow)
        .where(
            col(PrinterMaintenanceWindow.printer_id).in_(printer_ids),
            live(PrinterMaintenanceWindow),
            col(PrinterMaintenanceWindow.ends_at) > utcnow(),
        )
        .order_by(
            col(PrinterMaintenanceWindow.starts_at), col(PrinterMaintenanceWindow.id)
        )
        .limit(MAX_PLANNED)
    )
    return [MaintenanceWindowRead(**row.model_dump()) for row in rows]


def read_services(
    session: Session, printer_ids: Collection[int], *, limit: int, offset: int
) -> ServicePage:
    recorded = (
        col(PrinterMaintenanceLog.printer_id).in_(printer_ids),
        live(PrinterMaintenanceLog),
    )
    rows = session.exec(
        select(PrinterMaintenanceLog)
        .where(*recorded)
        .order_by(
            col(PrinterMaintenanceLog.performed_at).desc(),
            col(PrinterMaintenanceLog.id).desc(),
        )
        .limit(limit)
        .offset(offset)
    )
    return ServicePage(
        items=[MaintenanceLogRead(**row.model_dump()) for row in rows],
        total=session.exec(
            select(func.count()).select_from(PrinterMaintenanceLog).where(*recorded)
        ).one(),
    )


def record_service(
    session: Session, printer_id: int, service: ServiceCreate, actor: User
) -> list[MaintenanceLogRead]:
    require_printer(session, printer_id)
    performed_at = ensure_utc(service.performed_at or utcnow())
    rows = [
        PrinterMaintenanceLog(
            printer_id=printer_id,
            performed_at=performed_at,
            category=name,
            note=service.note and service.note.strip(),
            created_by=actor.id,
            updated_by=actor.id,
        )
        for name in service.done
    ]
    session.add_all(rows)
    session.commit()
    for row in rows:
        session.refresh(row)
    return [MaintenanceLogRead(**row.model_dump()) for row in rows]
