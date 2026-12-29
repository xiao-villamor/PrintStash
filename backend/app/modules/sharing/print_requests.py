"""Print requests left by visitors, and the status page each one gets."""

from __future__ import annotations

import base64

from sqlalchemy import ColumnElement, and_, case, func, or_
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.opaque_tokens import token_digest
from app.db.models import (
    NotificationEventType,
    PrintJob,
    PrintJobState,
    PrintRequest,
    PrintRequestJob,
    PrintRequestState,
    ShareLink,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.identity import share
from app.modules.identity.admission import admit
from app.modules.notifications.notifications import enqueue_for_event
from app.schemas.sharing import (
    PrintRequestCreate,
    PrintRequestStatus,
    PublicPrintRequestRead,
)

from . import public_collections
from .public_collections import SharedCollection
from .references import derived_secret

MAX_OPEN_PER_LINK = 50
_LINK_LIMIT = 30
_LINK_WINDOW_SECONDS = 3600
OPEN_STATES = (PrintRequestState.RECEIVED, PrintRequestState.ACCEPTED)


def submit(
    session: Session,
    shared: SharedCollection,
    model_reference: str,
    wish: PrintRequestCreate,
) -> str:
    """Record one request and return the token of its status page.

    The token is computed from the visitor's request key, so a repeated
    submission gets the same page back without the server storing the token.
    """
    if not shared.link.allow_requests:
        raise OperationError("requests_disabled", kind=ErrorKind.FORBIDDEN)
    model = public_collections.model(session, shared, model_reference)
    link_id = stored_id(shared.link)
    token = _status_token(link_id, wish)
    row = PrintRequest(
        share_link_id=link_id,
        model_id=stored_id(model),
        model_name=model.name,
        token_hash=token_digest(token),
        requester_name=wish.name,
        contact=wish.contact,
        quantity=wish.quantity,
        material_wish=wish.material_wish,
        message=wish.message,
    )
    if _already_sent(session, row):
        return token
    session.rollback()
    if not admit("print-request-link", str(link_id), _LINK_LIMIT, _LINK_WINDOW_SECONDS):
        raise OperationError("rate_limited", kind=ErrorKind.BUSY)
    with rollback_on_failure(session):
        _lock_open_link(session, link_id)
        if _already_sent(session, row):
            session.rollback()
            return token
        if _open_requests(session, link_id) >= MAX_OPEN_PER_LINK:
            raise OperationError("too_many_open_requests", kind=ErrorKind.CONFLICT)
        session.add(row)
        enqueue_for_event(
            session,
            NotificationEventType.PRINT_REQUEST_RECEIVED,
            event_context={"model_name": row.model_name, "quantity": row.quantity},
        )
        session.commit()
    return token


def _status_token(link_id: int, wish: PrintRequestCreate) -> str:
    secret = derived_secret("print-request", link_id, wish.request_key)
    return base64.urlsafe_b64encode(secret[:32]).rstrip(b"=").decode()


def _wish(row: PrintRequest) -> tuple[object, ...]:
    return (
        row.model_id,
        row.requester_name,
        row.contact,
        row.quantity,
        row.material_wish,
        row.message,
    )


def _already_sent(session: Session, row: PrintRequest) -> bool:
    earlier = session.exec(
        select(PrintRequest).where(PrintRequest.token_hash == row.token_hash)
    ).first()
    if earlier is None:
        return False
    if _wish(earlier) != _wish(row):
        raise OperationError("print_request_key_reused", kind=ErrorKind.CONFLICT)
    return True


def _lock_open_link(session: Session, link_id: int) -> None:
    """Serialize submissions per link, so its cap holds under concurrency."""
    begin_write(session, immediate=True)
    link = session.exec(
        select(ShareLink)
        .where(ShareLink.id == link_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if not share.is_active(link):
        raise OperationError("not_found", kind=ErrorKind.NOT_FOUND)


def _open_requests(session: Session, link_id: int) -> int:
    return session.exec(
        select(func.count())
        .select_from(PrintRequest)
        .where(
            PrintRequest.share_link_id == link_id,
            col(PrintRequest.state).in_(OPEN_STATES),
        )
    ).one()


def _being_printed() -> ColumnElement[bool]:
    """Whether a linked job reached a printer. An upload alone does not count."""
    return (
        select(PrintRequestJob.print_job_id)
        .join(PrintJob, col(PrintJob.id) == col(PrintRequestJob.print_job_id))
        .where(
            col(PrintRequestJob.request_id) == col(PrintRequest.id),
            live(PrintJob),
            or_(
                col(PrintJob.state).in_(
                    (
                        PrintJobState.STARTED,
                        PrintJobState.PRINTING,
                        PrintJobState.PAUSED,
                    )
                ),
                and_(
                    col(PrintJob.state) == PrintJobState.COMPLETED,
                    col(PrintJob.start_requested_at).is_not(None),
                ),
            ),
        )
        .exists()
    )


def is_printing() -> ColumnElement[bool]:
    return and_(col(PrintRequest.state) == PrintRequestState.ACCEPTED, _being_printed())


def printing_flag() -> ColumnElement[int]:
    return case((is_printing(), 1), else_=0)


def status_of(row: PrintRequest, printing: int) -> PrintRequestStatus:
    if printing:
        return PrintRequestStatus.PRINTING
    return PrintRequestStatus(row.state.value)


def public_status(session: Session, token: str) -> PublicPrintRequestRead:
    found = session.exec(
        select(PrintRequest, printing_flag()).where(
            PrintRequest.token_hash == token_digest(token)
        )
    ).first()
    if found is None:
        raise OperationError("not_found", kind=ErrorKind.NOT_FOUND)
    row, printing = found
    return PublicPrintRequestRead(
        model_name=row.model_name,
        quantity=row.quantity,
        material_wish=row.material_wish,
        status=status_of(row, printing),
        decline_message=row.decline_message,
        created_at=row.created_at,
        retention_days=settings.print_request_retention_days,
    )
