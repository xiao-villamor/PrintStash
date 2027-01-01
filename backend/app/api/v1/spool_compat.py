"""Spoolman HTTP operations for authenticated local inventory clients."""

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Path, Query
from sqlmodel import Session

from app.core.security import require_auth, require_superuser
from app.db.integer_range import MAX_INTEGER
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.spool_inventory import compat, stock
from app.schemas.spool_compat import LengthUse, SpoolRecord, WeightUse

Admin = Annotated[User, Depends(require_superuser)]
Database = Annotated[Session, Depends(get_session)]
SpoolId = Annotated[int, Path(gt=0, le=MAX_INTEGER)]


router = APIRouter(prefix="/spool", tags=["inventory"])


@router.get("", dependencies=[Depends(require_superuser)])
def list_spools(
    session: Database,
    allow_archived: bool = False,
    offset: Annotated[int, Query(ge=0, le=MAX_INTEGER)] = 0,
    limit: Annotated[int | None, Query(ge=1, le=MAX_INTEGER)] = None,
) -> list[SpoolRecord]:
    return compat.records(session, allow_archived, offset, limit)


@router.get("/{spool_id}", dependencies=[Depends(require_superuser)])
def get_spool(spool_id: SpoolId, session: Database) -> SpoolRecord:
    return compat.record(compat.roll(session, spool_id))


@router.put("/{spool_id}/use", dependencies=[Depends(require_auth)])
def use_spool(
    spool_id: SpoolId,
    payload: LengthUse | WeightUse,
    actor: Admin,
    session: Database,
    idempotency_key: Annotated[UUID | None, Header()] = None,
) -> SpoolRecord:
    return stock.report_usage(
        session, actor, spool_id, payload, idempotency_key or uuid4()
    )
