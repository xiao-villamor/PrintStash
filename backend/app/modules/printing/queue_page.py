"""One page of the printer queue: active jobs, then ended ones, newest first."""

from __future__ import annotations

from sqlalchemy import and_, case, or_
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, select

from app.db.models import JobPriority, Printer, PrintJob, PrintJobState
from app.db.models.printing import (
    ACTIVE_PRINT_STATE_PREDICATE,
    ACTIVE_PRINT_STATES,
    PENDING_RELEASE_PREDICATE,
)
from app.db.scopes import live

_ENDED = aliased(PrintJob)
_NEWEST = aliased(PrintJob)


def visible_jobs(
    printer_ids: set[int],
    include_unassigned_queue: bool,
    *,
    job: type[PrintJob] = PrintJob,
) -> ColumnElement[bool]:
    assigned = col(job.printer_id).in_(printer_ids)
    if include_unassigned_queue:
        return or_(
            assigned,
            and_(
                col(job.printer_id).is_(None),
                col(job.state) == PrintJobState.QUEUED,
            ),
        )
    return assigned


def queue_order():
    """Fleet display order within the assigned queue and ordinary list."""
    return (
        case(
            (col(PrintJob.priority) == JobPriority.RUSH, 0),
            (col(PrintJob.priority) == JobPriority.NORMAL, 1),
            else_=2,
        ),
        col(PrintJob.queue_position),
        col(PrintJob.created_at),
        col(PrintJob.id),
    )


def list_queue_page(
    session: Session,
    *,
    history_limit: int = 20,
    history_offset: int = 0,
    visible_printer_ids: set[int] | None = None,
    include_unassigned_queue: bool = False,
) -> list[PrintJob]:
    """Active jobs, a page of ended ones, and on the first every unreleased bed.

    A job without a printer is visible only while queued, so the ended jobs filter
    by printer alone and read that printer's index without an OR.
    """
    if visible_printer_ids == set() and not include_unassigned_queue:
        return []
    visibility = (
        visible_jobs(visible_printer_ids, include_unassigned_queue)
        if visible_printer_ids is not None
        else True
    )
    active = list(
        session.exec(
            select(PrintJob)
            .where(ACTIVE_PRINT_STATE_PREDICATE, live(PrintJob), visibility)
            .order_by(*queue_order())
        ).all()
    )
    history = select(PrintJob).where(
        col(PrintJob.state).notin_(ACTIVE_PRINT_STATES), live(PrintJob)
    )
    if visible_printer_ids is not None:
        history = history.where(
            _in_newest_per_printer(visible_printer_ids, history_limit)
            if history_offset == 0
            and len(visible_printer_ids) > 1
            and session.get_bind().dialect.name == "sqlite"
            else col(PrintJob.printer_id).in_(visible_printer_ids)
        )
    terminal = list(
        session.exec(
            history.order_by(*_newest_first(PrintJob))
            .offset(history_offset)
            .limit(history_limit)
        ).all()
    )
    if history_offset == 0:
        listed = {job.id for job in terminal}
        terminal += [
            job
            for job in _awaiting_release(session, visible_printer_ids)
            if job.id not in listed
        ]
    return [*active, *terminal]


def _newest_first(job: type[PrintJob]):
    return (
        col(job.finished_at).desc(),
        col(job.created_at).desc(),
        col(job.id).desc(),
    )


def _in_newest_per_printer(printer_ids: set[int], count: int) -> ColumnElement[bool]:
    """Match the newest ended jobs of each printer, enough to fill the first page.

    Without statistics SQLite reads and sorts every visible printer's whole
    history. A bounded run of each printer's index costs the same however the
    history is spread between visible and hidden printers.
    """
    run = (
        select(_ENDED.id)
        .where(
            col(_ENDED.printer_id) == Printer.id,
            col(_ENDED.state).notin_(ACTIVE_PRINT_STATES),
            live(_ENDED),
        )
        .order_by(*_newest_first(_ENDED))
        .limit(count)
        .correlate(Printer)
    )
    return col(PrintJob.id).in_(
        select(_NEWEST.id)
        .select_from(Printer)
        .join(_NEWEST, col(_NEWEST.id).in_(run))
        .where(col(Printer.id).in_(printer_ids))
    )


def _awaiting_release(
    session: Session, visible_printer_ids: set[int] | None
) -> list[PrintJob]:
    """The ended prints whose bed nobody has released, however old they are.

    Each one keeps its printer from starting the next print, so the first page
    of history must offer all of them.
    """
    query = select(PrintJob).where(
        PENDING_RELEASE_PREDICATE,
        col(PrintJob.state).notin_(ACTIVE_PRINT_STATES),
        live(PrintJob),
    )
    if visible_printer_ids is not None:
        query = query.where(col(PrintJob.printer_id).in_(visible_printer_ids))
    newest_first = (col(PrintJob.finished_at).desc(), col(PrintJob.id).desc())
    return list(session.exec(query.order_by(*newest_first)).all())
