"""Superuser-only enrollment of outbound lab agents."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response
from sqlmodel import Session

from app.api.v1.printers import printer_read
from app.bootstrap.dependencies import get_hub
from app.core.ratelimit import rate_limit
from app.core.security import require_auth, require_superuser
from app.db.models import JobKind
from app.db.session import get_session
from app.modules.printing.connect import bindings
from app.modules.printing.connect.transport import SITE_PATTERN
from app.modules.printing.printer_hub import PrinterHub
from app.modules.work import nudge
from app.schemas.connect import (
    ConnectApproval,
    ConnectBind,
    ConnectInvite,
    ConnectSites,
)
from app.schemas.printers import PrinterRead

router = APIRouter(
    prefix="/connect/sites",
    tags=["connect"],
    dependencies=[Depends(require_superuser), Depends(require_auth)],
)
Site = Annotated[str, Path(pattern=f"^{SITE_PATTERN}$")]
Db = Annotated[Session, Depends(get_session)]


@router.get("")
async def list_sites(session: Db) -> ConnectSites:
    return await bindings.sites(session)


@router.post("/{site}/invite", dependencies=[Depends(rate_limit(10, 60))])
async def create_invite(site: Site, session: Db, response: Response) -> ConnectInvite:
    response.headers["Cache-Control"] = "no-store"
    return await bindings.invite(session, site)


@router.post("/{site}/approve", status_code=204)
async def approve(site: Site, body: ConnectApproval, session: Db) -> Response:
    await bindings.grant(session, site, "approve", body)
    return Response(status_code=204)


@router.post("/{site}/revoke", status_code=204)
async def revoke(
    site: Site, body: ConnectApproval, session: Db, hub: PrinterHub = Depends(get_hub)
) -> Response:
    affected = await bindings.grant(session, site, "revoke", body)
    for printer_id in affected:
        await hub.remove_printer(printer_id)
    return Response(status_code=204)


@router.post("/{site}/bind", status_code=201)
async def bind(
    site: Site, body: ConnectBind, session: Db, hub: PrinterHub = Depends(get_hub)
) -> PrinterRead:
    printer = await bindings.bind(session, site, body)
    assert printer.id is not None
    await hub.add_printer(printer.id)
    nudge(JobKind.ANALYTICS_TELEMETRY)
    return printer_read(printer)
