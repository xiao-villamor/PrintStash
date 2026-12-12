"""Public physical attempts and administration-only economic receipts."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from sqlmodel import Session

from app.core.security import require_auth, require_superuser, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.expenses import attempt_receipts as receipts
from app.schemas.attempt_receipts import (
    AttemptPage,
    EnergyRead,
    ReceiptInput,
    ReceiptPage,
    ReceiptRead,
)

router = APIRouter(tags=["Production attempts"])
Admin = Annotated[User, Depends(require_superuser)]
Viewer = Annotated[User, Depends(require_user)]
Database = Annotated[Session, Depends(get_session)]
CommandKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[!-~]+$"),
]
Writes = [Depends(require_auth)]
ATTEMPT = "/production-attempts/{attempt_id}"
RECEIPT = "/cost-receipts/{receipt_id}"


@router.get("/print-jobs/{job_id}/attempts")
def list_attempts(
    session: Database,
    actor: Viewer,
    job_id: int,
    cursor: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
) -> AttemptPage:
    return receipts.attempts(session, actor, job_id, cursor, limit)


@router.get(ATTEMPT + "/energy")
def energy(session: Database, actor: Viewer, attempt_id: int) -> EnergyRead:
    attempt = receipts.execution(session, attempt_id, actor)
    return receipts.energy_read(session, attempt)


@router.get(ATTEMPT + "/cost")
def cost(session: Database, actor: Admin, attempt_id: int) -> ReceiptRead:
    return receipts.preview(session, receipts.execution(session, attempt_id, actor))


@router.get(ATTEMPT + "/proposal")
def proposal(session: Database, actor: Admin, attempt_id: int) -> ReceiptRead | None:
    receipts.execution(session, attempt_id, actor)
    return receipts.proposal(session, attempt_id)


@router.post(ATTEMPT + "/reconcile", dependencies=Writes)
def reconcile(
    session: Database,
    actor: Admin,
    attempt_id: int,
    payload: ReceiptInput,
    key: CommandKey,
) -> ReceiptRead:
    return receipts.write(session, actor, attempt_id, payload, key)


@router.post(RECEIPT + "/corrections", dependencies=Writes)
def correct(
    session: Database,
    actor: Admin,
    receipt_id: int,
    payload: ReceiptInput,
    key: CommandKey,
) -> ReceiptRead:
    return receipts.write(
        session,
        actor,
        receipts.receipt_attempt(session, receipt_id),
        payload,
        key,
        correction=receipt_id,
    )


@router.get(RECEIPT + "/history")
def history(
    session: Database,
    actor: Admin,
    receipt_id: int,
    cursor: int | None = Query(None, gt=0),
    limit: int = Query(50, ge=1, le=100),
) -> ReceiptPage:
    receipts.execution(session, receipts.receipt_attempt(session, receipt_id), actor)
    return receipts.history(session, receipt_id, cursor, limit)
