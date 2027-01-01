"""Until when maintenance alone keeps a whole group from a print any of it may take.

Nobody has chosen a printer for these jobs. The hour is told only when every
printer that could take the print is in maintenance and would take it now if it
were not. With another reason in the way, that hour would promise a start that
does not come.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from sqlalchemy import NotNullable
from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    CompatibilityPolicy,
    File,
    Printer,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.identity import printer_rbac
from app.modules.printing import fleet, spool_reservations, start_schedule
from app.modules.printing.kept_printers import KeptPrinters
from app.modules.printing.maintenance_windows import maintenance_ends
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.printer_fit import RoutingSnapshot
from app.modules.printing.printer_names import MachineFit
from app.modules.printing.printer_provider import (
    can_schedule_printer,
    capabilities_for_provider,
    routing_capabilities,
)

_WAITS_FOR_THE_GROUP = frozenset(
    {None, "no_eligible_printer", fleet.NO_MACHINE_COMPATIBLE_PRINTER}
)


def _may_go_to_any(job: PrintJob, now: datetime) -> bool:
    return (
        job.state is PrintJobState.QUEUED
        and job.printer_id is None
        and job.routing_strategy is RoutingStrategy.LEAST_BUSY
        and job.target_group is not None
        and job.hold_reason is None
        and job.blocked_reason in _WAITS_FOR_THE_GROUP
        and start_schedule.not_due_until(job, now) is None
    )


def _ends_by_group(
    session: Session, reader: User, groups: set[str | None], now: datetime
) -> dict[str, dict[int, datetime]]:
    """When maintenance ends in each group the reader can see all of."""
    rows = session.exec(
        select(NotNullable(col(Printer.id)), col(Printer.group)).where(
            col(Printer.group).in_(groups), live(Printer)
        )
    ).all()
    ends = maintenance_ends(session, {printer_id for printer_id, _ in rows}, now)
    if not ends:
        return {}
    visible = printer_rbac.accessible_printer_ids(session, reader)
    hidden = {group for printer_id, group in rows if printer_id not in visible}
    found: dict[str, dict[int, datetime]] = {}
    for printer_id, group in rows:
        if group is not None and group not in hidden and printer_id in ends:
            found.setdefault(group, {})[printer_id] = ends[printer_id]
    return found


def _held_jobs(session: Session, jobs: Sequence[PrintJob]) -> set[int]:
    bound = {stored_id(job) for job in jobs if job.spool_selection_target is not None}
    if not bound:
        return set()
    return set(
        session.exec(
            select(NotNullable(col(PrintJob.id))).where(
                col(PrintJob.id).in_(bound),
                col(PrintJob.id).in_(spool_reservations.held_jobs()),
            )
        )
    )


def _could_ever_take(
    printer: Printer,
    file_id: int,
    snapshot: RoutingSnapshot,
) -> bool:
    """Whether automatic routing may send the file here once the printer is free."""
    base = routing_capabilities(capabilities_for_provider, printer.provider)
    if base is None:
        return False
    effective = effective_capabilities(printer, base)
    artifact_format = snapshot.artifact_formats_by_file.get(file_id)
    return (
        can_schedule_printer(effective)
        and (artifact_format is None or effective.accepts_format(artifact_format))
        and snapshot.machine_fit(printer.id, file_id) is not MachineFit.OTHER
    )


def _earliest_end(
    session: Session,
    job: PrintJob,
    ends: dict[int, datetime],
    routing: RoutingSnapshot,
    kept: KeptPrinters,
) -> datetime | None:
    found: list[datetime] = []
    for printer in routing.printers:
        if printer.group != job.target_group or not _could_ever_take(
            printer, job.file_id, routing
        ):
            continue
        end = ends.get(stored_id(printer))
        if end is None:
            return None
        after = replace(
            routing, printers=(printer,), active_maintenance_ids=frozenset()
        )
        _, reason = fleet.choose_printer(
            session,
            job.routing_strategy,
            None,
            snapshot=replace(kept, now=end.replace(tzinfo=None)).routing_for(
                job, after
            ),
            file_id=job.file_id,
            plate_index=job.plate_index,
            check_feeds=True,
            target_group=job.target_group,
            compatibility_policy=(
                CompatibilityPolicy.SAFE
                if job.spool_selection_target is not None
                else job.compatibility_policy
            ),
        )
        if reason is not None:
            return None
        found.append(end)
    return min(found, default=None)


def maintenance_ends_for(
    session: Session, reader: User, jobs: Sequence[PrintJob], now: datetime
) -> dict[int, datetime]:
    waiting = [job for job in jobs if _may_go_to_any(job, now)]
    if not waiting:
        return {}
    by_group = _ends_by_group(
        session, reader, {job.target_group for job in waiting}, now
    )
    waiting = [job for job in waiting if job.target_group in by_group]
    if not waiting:
        return {}
    held = _held_jobs(session, waiting)
    file_ids = {job.file_id for job in waiting}
    routing = fleet.build_routing_snapshot(session, file_ids)
    files = session.exec(select(File).where(col(File.id).in_(file_ids))).all()
    kept = KeptPrinters.read(session, now, waiting, files)
    answers: dict[tuple[object, ...], datetime | None] = {}
    found: dict[int, datetime] = {}
    for job in waiting:
        if stored_id(job) in held or job.target_group is None:
            continue
        route = (
            job.target_group,
            job.file_id,
            job.plate_index,
            job.compatibility_policy,
            job.spool_selection_target is None,
            job.scheduled_start_at,
        )
        if route not in answers:
            answers[route] = _earliest_end(
                session, job, by_group[job.target_group], routing, kept
            )
        if (end := answers[route]) is not None:
            found[stored_id(job)] = ensure_utc(end)
    return found
