"""Read-only smart meter integrations. Only printer-scoped measurements are shared."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.api.admission import RequestLimit
from app.core.security import require_auth, require_superuser, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.energy import bindings, connections
from app.schemas.energy import (
    BindingRead,
    BindingWrite,
    ConnectionCreate,
    ConnectionPage,
    ConnectionPatch,
    ConnectionRead,
    MeterRead,
    ProbeAccepted,
    ProbeRead,
    ProbeRequest,
    Version,
)

router = APIRouter(tags=["Printer energy"])
Admin = Annotated[User, Depends(require_superuser)]
Database = Annotated[Session, Depends(get_session)]
Writes = [Depends(require_auth)]
BASE = "/energy/connections"
DETAIL = BASE + "/{connection_id}"
BINDING = "/printers/{printer_id}/energy-binding"


@router.get(BASE)
def list_connections(
    session: Database,
    actor: Admin,
    cursor: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
) -> ConnectionPage:
    return connections.page(session, cursor, limit)


@router.post(BASE, status_code=201, dependencies=Writes)
def create_connection(
    session: Database, actor: Admin, payload: ConnectionCreate
) -> ConnectionRead:
    return connections.create(session, actor, payload)


@router.get(DETAIL)
def get_connection(
    session: Database, actor: Admin, connection_id: int
) -> ConnectionRead:
    return ConnectionRead.model_validate(connections.connection(session, connection_id))


@router.patch(DETAIL, dependencies=Writes)
def edit_connection(
    session: Database, actor: Admin, connection_id: int, payload: ConnectionPatch
) -> ConnectionRead:
    return connections.edit(session, actor, connection_id, payload)


@router.post(
    DETAIL + "/probe",
    status_code=202,
    dependencies=[*Writes, Depends(RequestLimit("energy", 20))],
)
def test_connection(
    session: Database, actor: Admin, connection_id: int, payload: ProbeRequest
) -> ProbeAccepted:
    return connections.queue_probe(session, actor, connection_id, payload)


@router.get(DETAIL + "/sensors")
def sensor_results(
    session: Database, actor: Admin, connection_id: int, probe_id: UUID
) -> ProbeRead:
    item = connections.probe(session, actor, probe_id, connection_id)
    connections.connection(session, connection_id, item.connection_version)
    return connections.probe_result(item)


@router.post(DETAIL + "/{action}", dependencies=Writes)
def change_connection(
    session: Database,
    actor: Admin,
    connection_id: int,
    action: connections.Action,
    payload: Version,
) -> ConnectionRead:
    return connections.change(session, actor, connection_id, payload.version, action)


@router.get(BINDING)
def read_binding(
    session: Database, actor: Admin, printer_id: int
) -> BindingRead | None:
    return bindings.current(session, printer_id)


@router.put(BINDING, dependencies=Writes)
def set_binding(
    session: Database, actor: Admin, printer_id: int, payload: BindingWrite
) -> BindingRead:
    return bindings.bind(session, actor, printer_id, payload)


@router.delete(BINDING, status_code=204, dependencies=Writes)
def remove_binding(
    session: Database, actor: Admin, printer_id: int, previous_id: int
) -> None:
    bindings.disconnect(session, actor, printer_id, previous_id)


@router.get("/printers/{printer_id}/energy")
def printer_energy(
    session: Database,
    actor: Annotated[User, Depends(require_user)],
    printer_id: int,
    hours: int = Query(24, ge=1, le=168),
    limit: int = Query(500, ge=1, le=2000),
) -> MeterRead:
    return bindings.meter(session, actor, printer_id, hours, limit)
