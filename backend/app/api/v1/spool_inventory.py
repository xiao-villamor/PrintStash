"""Filament rolls PrintStash keeps itself: list, register, edit, weigh, history."""

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Path, Query
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST
from sqlmodel import Session

from app.core.security import require_auth, require_superuser
from app.db.integer_range import MAX_INTEGER
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.spool_inventory import catalog, compat, metrics, stock
from app.schemas.spool_compat import LengthUse, SpoolRecord, WeightUse
from app.schemas.spool_inventory import (
    CatalogPage,
    InventoryRead,
    LocalSpoolRead,
    SpoolCreate,
    SpoolMovementRead,
    SpoolUpdate,
    SpoolWeigh,
)
from app.schemas.spoolman_snapshot import ImportReceipt, SpoolmanSnapshot

router = APIRouter(prefix="/inventory", tags=["inventory"])

Admin = Annotated[User, Depends(require_superuser)]
Database = Annotated[Session, Depends(get_session)]
SpoolId = Annotated[int, Path(gt=0, le=MAX_INTEGER)]


@router.get("", dependencies=[Depends(require_superuser)])
def read_inventory(session: Database) -> InventoryRead:
    return stock.inventory(session)


@router.post("/spools", status_code=201, dependencies=[Depends(require_auth)])
def create_spool(
    payload: SpoolCreate, actor: Admin, session: Database
) -> LocalSpoolRead:
    return stock.create(session, actor, payload)


@router.patch("/spools/{spool_id}", dependencies=[Depends(require_auth)])
def update_spool(
    spool_id: SpoolId, payload: SpoolUpdate, actor: Admin, session: Database
) -> LocalSpoolRead:
    return stock.update(session, actor, spool_id, payload)


@router.post("/spools/{spool_id}/weigh", dependencies=[Depends(require_auth)])
def weigh_spool(
    spool_id: SpoolId, payload: SpoolWeigh, actor: Admin, session: Database
) -> LocalSpoolRead:
    return stock.weigh(session, actor, spool_id, payload)


@router.get("/spools/{spool_id}/history", dependencies=[Depends(require_superuser)])
def read_spool_history(
    spool_id: SpoolId,
    session: Database,
    before: Annotated[int | None, Query(gt=0, le=MAX_INTEGER)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[SpoolMovementRead]:
    return stock.history(session, spool_id, before=before, limit=limit)


@router.get("/catalog", dependencies=[Depends(require_superuser)])
def search_catalog(
    q: Annotated[str, Query(max_length=200)] = "",
    offset: Annotated[int, Query(ge=0, le=MAX_INTEGER)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> CatalogPage:
    return catalog.search(q, offset, limit)


@router.post("/import/spoolman", dependencies=[Depends(require_auth)])
def import_spoolman_snapshot(
    payload: SpoolmanSnapshot, actor: Admin, session: Database
) -> ImportReceipt:
    return stock.import_snapshot(session, actor, payload)


@router.get(
    "/metrics",
    dependencies=[Depends(require_superuser)],
    response_class=PlainTextResponse,
)
def read_inventory_metrics(session: Database) -> PlainTextResponse:
    return PlainTextResponse(metrics.render(session), media_type=CONTENT_TYPE_LATEST)


spool_router = APIRouter(prefix="/spool", tags=["inventory"])


@spool_router.get("", dependencies=[Depends(require_superuser)])
def list_spools(
    session: Database,
    allow_archived: bool = False,
    offset: Annotated[int, Query(ge=0, le=MAX_INTEGER)] = 0,
    limit: Annotated[int | None, Query(ge=1, le=MAX_INTEGER)] = None,
) -> list[SpoolRecord]:
    return compat.records(session, allow_archived, offset, limit)


@spool_router.get("/{spool_id}", dependencies=[Depends(require_superuser)])
def get_spool(spool_id: SpoolId, session: Database) -> SpoolRecord:
    return compat.record(compat.roll(session, spool_id))


@spool_router.put("/{spool_id}/use", dependencies=[Depends(require_auth)])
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
