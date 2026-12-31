"""Print requests: the visitor's status page and the owner's list."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.api.admission import RequestLimit
from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.sharing import print_requests, request_desk
from app.schemas.sharing import (
    PrintRequestDecline,
    PrintRequestJobs,
    PrintRequestPage,
    PrintRequestRead,
    PrintRequestStatus,
    PrintRequestSummary,
    PublicPrintRequestRead,
)

public_router = APIRouter(
    prefix="/print-request-status",
    tags=["share"],
    dependencies=[Depends(RequestLimit("print-request-status", 120))],
)
router = APIRouter(prefix="/print-requests", tags=["print-requests"])


@public_router.get("/{token}", summary="Status of one print request")
def get_public_print_request(
    token: str, session: Session = Depends(get_session)
) -> PublicPrintRequestRead:
    return print_requests.public_status(session, token)


@router.get("/summary", summary="Open print requests this user handles")
def get_print_request_summary(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintRequestSummary:
    return request_desk.summary(session, current_user)


@router.get("", summary="List print requests, newest first")
def list_print_requests(
    status: PrintRequestStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintRequestPage:
    return request_desk.page(
        session, current_user, status=status, limit=limit, before_id=before_id
    )


@router.get("/{request_id}", summary="One print request")
def get_print_request(
    request_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintRequestRead:
    return request_desk.read(session, current_user, request_id)


@router.post("/{request_id}/accept", summary="Accept a print request")
def accept_print_request(
    request_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintRequestRead:
    return request_desk.accept(session, current_user, request_id)


@router.post("/{request_id}/decline", summary="Decline a print request")
def decline_print_request(
    request_id: int,
    body: PrintRequestDecline,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintRequestRead:
    return request_desk.decline(session, current_user, request_id, body.message)


@router.post("/{request_id}/ready", summary="Mark a print request ready")
def mark_print_request_ready(
    request_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintRequestRead:
    return request_desk.mark_ready(session, current_user, request_id)


@router.post("/{request_id}/jobs", summary="Link print jobs made for a request")
def link_print_request_jobs(
    request_id: int,
    body: PrintRequestJobs,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintRequestRead:
    return request_desk.link_jobs(session, current_user, request_id, body.job_ids)
