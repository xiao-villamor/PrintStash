"""One page of the printer queue: active jobs, then ended ones, newest first."""

from __future__ import annotations

from sqlalchemy import and_, case, func, or_, true
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, select

from app.db.models import JobPriority, PrintJob, PrintJobState
from app.db.models.printing import (
    ACTIVE_PRINT_STATE_PREDICATE,
    ACTIVE_PRINT_STATES,
    PENDING_RELEASE_PREDICATE,
)
from app.db.scopes import live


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
    history_scope = true()
    if visible_printer_ids is not None:
        assigned = col(PrintJob.printer_id).in_(visible_printer_ids)
        history_scope = (
            func.likely(assigned)
            if len(visible_printer_ids) > 1
            and session.get_bind().dialect.name == "sqlite"
            else assigned
        )
    terminal = list(
        session.exec(
            select(PrintJob)
            .where(
                col(PrintJob.state).notin_(ACTIVE_PRINT_STATES),
                live(PrintJob),
                history_scope,
            )
            .order_by(
                col(PrintJob.finished_at).desc(),
                col(PrintJob.created_at).desc(),
                col(PrintJob.id).desc(),
            )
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
