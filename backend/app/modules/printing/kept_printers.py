"""Printers kept free so that a scheduled print can start at its hour.

A person who schedules a print expects it to start then. Another print goes first
only if its estimate ends before that hour. When the hour has come, nothing else
goes first until the scheduled print starts.

Only a print bound to one printer keeps it. With automatic routing any printer
will do, so none is kept.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from sqlalchemy import case, or_
from sqlmodel import Session, col, func, select

from app.core.time import ensure_utc
from app.db.models import File, Metadata, Printer, PrintJob, RoutingStrategy
from app.db.models.printing import SCHEDULED_START_PREDICATE
from app.db.scopes import live
from app.modules.derivatives.sliced_reads import plate_metadata_for
from app.modules.media.sliced_gcode import is_container
from app.modules.printing import fleet, spool_reservations, start_schedule

UNKNOWN_DURATION = timedelta(hours=24)
"""How long a print without an estimate is assumed to take."""


def starts(session: Session, now: datetime) -> dict[int, datetime]:
    """When each printer must be free. A past hour means its print is waiting."""
    start = col(PrintJob.scheduled_start_at)
    default_printer = (
        select(col(Printer.id))
        .where(live(Printer), col(Printer.is_default).is_(True))
        .limit(1)
        .scalar_subquery()
    )
    printer_id = case(
        (
            col(PrintJob.routing_strategy) == RoutingStrategy.MANUAL,
            col(PrintJob.printer_id),
        ),
        (col(PrintJob.routing_strategy) == RoutingStrategy.DEFAULT, default_printer),
    )
    rows = session.exec(
        select(printer_id, func.min(start))
        .where(
            SCHEDULED_START_PREDICATE,
            start.is_not(None),
            col(PrintJob.hold_reason).is_(None),
            col(PrintJob.dispatch_claimed_at).is_(None),
            col(PrintJob.id).not_in(spool_reservations.held_jobs()),
            live(PrintJob),
            printer_id.is_not(None),
            or_(
                ~start_schedule.due(now),
                start_schedule.may_start(now)
                & or_(
                    col(PrintJob.blocked_reason).is_(None),
                    col(PrintJob.blocked_reason).in_(
                        start_schedule.WAITS_FOR_A_PRINTER
                    ),
                ),
            ),
        )
        .group_by(printer_id)
    )
    return {int(printer): at for printer, at in rows if at is not None}


def _estimates(
    session: Session, files: Collection[File]
) -> dict[tuple[int, int | None], int]:
    """The slicer's seconds for every file and plate a queued print may name."""
    estimates: dict[tuple[int, int | None], int] = {}
    containers = [file for file in files if is_container(file)]
    plain = [file.id for file in files if not is_container(file)]
    for file_id, seconds in session.exec(
        select(col(Metadata.file_id), col(Metadata.estimated_time_s)).where(
            col(Metadata.file_id).in_(plain)
        )
    ):
        if seconds:
            estimates[int(file_id), None] = seconds
    for file_id, plates in plate_metadata_for(session, containers).items():
        for plate in plates:
            if plate.metadata.estimated_time_s:
                estimates[file_id, plate.number] = plate.metadata.estimated_time_s
                if len(plates) == 1:
                    estimates[file_id, None] = plate.metadata.estimated_time_s
    return estimates


@dataclass(frozen=True)
class KeptPrinters:
    now: datetime
    starts: Mapping[int, datetime] = field(default_factory=dict)
    estimates: Mapping[tuple[int, int | None], int] = field(default_factory=dict)

    @classmethod
    def read(
        cls,
        session: Session,
        now: datetime,
        jobs: Sequence[PrintJob],
        files: Collection[File],
    ) -> "KeptPrinters":
        now = ensure_utc(now).replace(tzinfo=None)
        kept = starts(session, now)
        if not kept or not jobs:
            return cls(now)
        return cls(now, kept, _estimates(session, files))

    def from_job(self, job: PrintJob) -> frozenset[int]:
        """The printers ``job`` would still occupy at their scheduled hour."""
        seconds = self.estimates.get((job.file_id, job.plate_index))
        ends = self.now + (timedelta(seconds=seconds) if seconds else UNKNOWN_DURATION)
        own = job.scheduled_start_at
        return frozenset(
            printer_id
            for printer_id, at in self.starts.items()
            if ends > at and (own is None or own > at)
        )

    def routing_for(
        self, job: PrintJob, routing: fleet.RoutingSnapshot
    ) -> fleet.RoutingSnapshot:
        kept = self.from_job(job)
        return replace(routing, kept_ids=kept) if kept else routing
