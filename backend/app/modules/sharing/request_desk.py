"""The owner's side of print requests: read, decide, and link print jobs.

A request belongs to the creator of the link it came through. Superusers see
every request; to anyone else it does not exist.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, delete, exists, func, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    Collection,
    PrintJob,
    PrintRequest,
    PrintRequestJob,
    PrintRequestState,
    ShareLink,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.identity import rbac
from app.schemas.sharing import (
    PrintRequestJobRead,
    PrintRequestPage,
    PrintRequestRead,
    PrintRequestStatus,
    PrintRequestSummary,
)

from .print_requests import OPEN_STATES, is_printing, printing_flag, status_of


def _own_links(user: User):
    """Links whose requests *user* handles. Only these ever receive any."""
    links = select(ShareLink.id).where(col(ShareLink.allow_requests).is_(True))
    return links if user.is_superuser else links.where(ShareLink.created_by == user.id)


def _visible(user: User):
    return col(PrintRequest.share_link_id).in_(_own_links(user))


def summary(session: Session, user: User) -> PrintRequestSummary:
    open_count = session.exec(
        select(func.count())
        .select_from(PrintRequest)
        .where(_visible(user), col(PrintRequest.state).in_(OPEN_STATES))
    ).one()
    accepting = _own_links(user).where(
        col(ShareLink.revoked_at).is_(None), col(ShareLink.expires_at) > utcnow()
    )
    received = select(PrintRequest.id).where(_visible(user))
    visible = (
        open_count > 0
        or session.exec(select(exists(accepting) | exists(received))).one()
    )
    return PrintRequestSummary(visible=visible, open=open_count)


def _with_status(status: PrintRequestStatus):
    if status is PrintRequestStatus.PRINTING:
        return (is_printing(),)
    if status is PrintRequestStatus.ACCEPTED:
        return (
            col(PrintRequest.state) == PrintRequestState.ACCEPTED,
            ~is_printing(),
        )
    return (col(PrintRequest.state) == PrintRequestState(status.value),)


def page(
    session: Session,
    user: User,
    *,
    status: PrintRequestStatus | None,
    limit: int,
    before_id: int | None,
) -> PrintRequestPage:
    query = select(PrintRequest, printing_flag()).where(_visible(user))
    if status is not None:
        query = query.where(*_with_status(status))
    if before_id is not None:
        query = query.where(col(PrintRequest.id) < before_id)
    rows = session.exec(
        query.order_by(col(PrintRequest.id).desc()).limit(limit + 1)
    ).all()
    shown = [(row, printing) for row, printing in rows[:limit]]
    return PrintRequestPage(
        items=_read(session, user, shown),
        next_before_id=stored_id(shown[-1][0]) if len(rows) > limit else None,
    )


def read(session: Session, user: User, request_id: int) -> PrintRequestRead:
    found = session.exec(
        select(PrintRequest, printing_flag()).where(
            PrintRequest.id == request_id, _visible(user)
        )
    ).first()
    if found is None:
        raise _not_found()
    return _read(session, user, [(found[0], found[1])])[0]


def _read(
    session: Session, user: User, rows: list[tuple[PrintRequest, int]]
) -> list[PrintRequestRead]:
    request_ids = [stored_id(row) for row, _ in rows]
    model_ids = {row.model_id for row, _ in rows if row.model_id is not None}
    reachable = set(
        session.exec(
            rbac.accessible_live_model_ids_stmt(session, user).where(
                col(rbac.Model.id).in_(model_ids)
            )
        )
    )
    names = {
        link_id: name
        for link_id, name in session.exec(
            select(ShareLink.id, Collection.name)
            .join(Collection, col(Collection.id) == col(ShareLink.collection_id))
            .where(col(ShareLink.id).in_({row.share_link_id for row, _ in rows}))
        )
    }
    jobs: dict[int, list[PrintRequestJobRead]] = defaultdict(list)
    for request_id, job_id, state in session.exec(
        select(PrintRequestJob.request_id, PrintJob.id, PrintJob.state)
        .join(PrintJob, col(PrintJob.id) == col(PrintRequestJob.print_job_id))
        .where(col(PrintRequestJob.request_id).in_(request_ids), live(PrintJob))
        .order_by(col(PrintJob.id))
    ):
        if job_id is None:
            raise RuntimeError("print_request_job_without_job")
        jobs[request_id].append(PrintRequestJobRead(id=job_id, state=state))
    return [
        PrintRequestRead(
            id=stored_id(row),
            model_id=row.model_id if row.model_id in reachable else None,
            model_name=row.model_name,
            collection_name=names[row.share_link_id],
            requester_name=row.requester_name,
            contact=row.contact,
            quantity=row.quantity,
            material_wish=row.material_wish,
            message=row.message,
            status=status_of(row, printing),
            decline_message=row.decline_message,
            created_at=row.created_at,
            closed_at=row.closed_at,
            jobs=jobs[stored_id(row)],
        )
        for row, printing in rows
    ]


def _not_found() -> OperationError:
    return OperationError("print_request_not_found", kind=ErrorKind.NOT_FOUND)


def _move(
    session: Session,
    user: User,
    request_id: int,
    *,
    before: tuple[PrintRequestState, ...],
    after: PrintRequestState,
    **values: object,
) -> PrintRequestRead:
    """Compare and set, so two owners cannot both decide one request."""
    with rollback_on_failure(session):
        moved = session.exec(
            update(PrintRequest)
            .where(
                col(PrintRequest.id) == request_id,
                _visible(user),
                col(PrintRequest.state).in_(before),
            )
            .values(state=after, **values)
            .execution_options(synchronize_session=False)
        ).rowcount
        if not moved and read(session, user, request_id):
            raise OperationError(
                "print_request_already_decided", kind=ErrorKind.CONFLICT
            )
        session.commit()
    return read(session, user, request_id)


def accept(session: Session, user: User, request_id: int) -> PrintRequestRead:
    return _move(
        session,
        user,
        request_id,
        before=(PrintRequestState.RECEIVED,),
        after=PrintRequestState.ACCEPTED,
        accepted_at=utcnow(),
    )


def decline(
    session: Session, user: User, request_id: int, message: str | None
) -> PrintRequestRead:
    return _move(
        session,
        user,
        request_id,
        before=OPEN_STATES,
        after=PrintRequestState.DECLINED,
        decline_message=message,
        closed_at=utcnow(),
    )


def mark_ready(session: Session, user: User, request_id: int) -> PrintRequestRead:
    return _move(
        session,
        user,
        request_id,
        before=(PrintRequestState.ACCEPTED,),
        after=PrintRequestState.READY,
        closed_at=utcnow(),
    )


def link_jobs(
    session: Session, user: User, request_id: int, job_ids: list[int]
) -> PrintRequestRead:
    """Attach jobs *user* made for this accepted request, so its status follows."""
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        request = session.exec(
            select(PrintRequest)
            .where(PrintRequest.id == request_id, _visible(user))
            .with_for_update()
        ).first()
        if request is None:
            raise _not_found()
        if request.state is not PrintRequestState.ACCEPTED:
            raise OperationError("print_request_not_accepted", kind=ErrorKind.CONFLICT)
        wanted = set(job_ids)
        jobs = session.exec(
            select(PrintJob).where(col(PrintJob.id).in_(wanted), live(PrintJob))
        ).all()
        if len(jobs) != len(wanted) or not all(
            _made_for(request, job, user) for job in jobs
        ):
            raise OperationError("print_job_not_for_request", kind=ErrorKind.INVALID)
        linked = {
            link.print_job_id: link.request_id
            for link in session.exec(
                select(PrintRequestJob).where(
                    col(PrintRequestJob.print_job_id).in_(wanted)
                )
            )
        }
        if any(owner != request_id for owner in linked.values()):
            raise OperationError("print_job_already_linked", kind=ErrorKind.CONFLICT)
        for job_id in sorted(wanted - linked.keys()):
            session.add(PrintRequestJob(print_job_id=job_id, request_id=request_id))
        try:
            session.commit()
        except IntegrityError:
            raise OperationError(
                "print_job_already_linked", kind=ErrorKind.CONFLICT
            ) from None
    return read(session, user, request_id)


def _made_for(request: PrintRequest, job: PrintJob, user: User) -> bool:
    """Direct sends record no requester, so an absent one is accepted."""
    if request.accepted_at is None:
        raise RuntimeError("accepted_request_without_date")
    return (
        job.model_id == request.model_id
        and job.requested_by in (None, user.id)
        and ensure_utc(job.created_at) >= ensure_utc(request.accepted_at)
    )


def prune_closed(*, batch_size: int = 1000) -> int:
    """Delete one batch of requests closed longer ago than the retention period."""
    cutoff = utcnow() - timedelta(days=settings.print_request_retention_days)
    with get_session_factory().scoped_session() as session:
        expired = (
            select(PrintRequest.id)
            .where(col(PrintRequest.closed_at) <= cutoff)
            .order_by(col(PrintRequest.closed_at))
            .limit(batch_size)
        )
        removed = session.exec(
            delete(PrintRequest).where(col(PrintRequest.id).in_(expired))
        ).rowcount
        session.commit()
        return removed
