"""Controls that a printer declares, chosen by what its client can do.

Every route closes its session before it asks the printer: a slow answer must
not hold a database connection meanwhile.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Request
from printstash_core.printers import (
    LightClient,
    PrinterControl,
    ProviderError,
    SpeedProfileClient,
)
from sqlmodel import Session

from app.core.http import get_or_404
from app.core.security import require_user
from app.db.models import Printer, PrinterRole, User
from app.db.session import get_session
from app.modules.identity import printer_rbac
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    PrinterProviderRegistry,
    get_provider_client,
)
from app.modules.printing.printer_refusals import failure_status
from app.schemas.printer_controls import SetLight, SetSpeedProfile

router = APIRouter(prefix="/printers", tags=["printers"])


def _unsupported() -> HTTPException:
    return HTTPException(409, detail="operation_not_supported_for_provider")


def _controlled(
    request: Request, printer_id: int, user: User, session: Session
) -> PrinterProviderClient:
    """The client of a printer that this person may control."""
    printer_rbac.require_printer_role(session, user, printer_id, PrinterRole.CONTROL)
    printer = get_or_404(session, Printer, printer_id, "printer_not_found")
    registry: PrinterProviderRegistry = request.app.state.printer_provider_registry
    client = get_provider_client(printer, registry=registry)
    session.close()
    return client


@contextmanager
def _answered() -> Generator[None]:
    try:
        yield
    except ProviderError as exc:
        raise HTTPException(failure_status(exc.code), detail=exc.action_code) from exc


@router.post("/{printer_id}/light", summary="Turn one light of the printer on or off")
async def set_light(
    printer_id: int,
    payload: SetLight,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    client = _controlled(request, printer_id, current_user, session)
    if not (
        client.capabilities.offers(PrinterControl.LIGHT)
        and isinstance(client, LightClient)
    ):
        raise _unsupported()
    with _answered():
        await client.set_light(payload.light, payload.on)
    return {"ok": True}


@router.post(
    "/{printer_id}/speed-profile", summary="Set the speed of the current print"
)
async def set_speed_profile(
    printer_id: int,
    payload: SetSpeedProfile,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    client = _controlled(request, printer_id, current_user, session)
    if not (
        client.capabilities.offers(PrinterControl.SPEED_PROFILE)
        and isinstance(client, SpeedProfileClient)
    ):
        raise _unsupported()
    with _answered():
        await client.set_speed_profile(payload.profile)
    return {"ok": True}
