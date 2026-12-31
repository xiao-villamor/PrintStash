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
    MachineControlError,
    ObjectSkipClient,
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
from app.modules.printing.command_deadline import in_time
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    PrinterProviderRegistry,
    get_provider_client,
)
from app.modules.printing.printer_refusals import failure_status
from app.schemas.printer_controls import (
    PrintObjectsRead,
    SetLight,
    SetSpeedProfile,
    SkipObject,
)

router = APIRouter(prefix="/printers", tags=["printers"])


def _unsupported() -> HTTPException:
    return HTTPException(409, detail="operation_not_supported_for_provider")


def _client(
    request: Request,
    printer_id: int,
    user: User,
    session: Session,
    role: PrinterRole = PrinterRole.CONTROL,
) -> PrinterProviderClient:
    """The client of a printer on which this person has the role."""
    printer_rbac.require_printer_role(session, user, printer_id, role)
    printer = get_or_404(session, Printer, printer_id, "printer_not_found")
    registry: PrinterProviderRegistry = request.app.state.printer_provider_registry
    client = get_provider_client(printer, registry=registry)
    session.close()
    return client


@contextmanager
def _answered() -> Generator[None]:
    try:
        yield
    except MachineControlError as exc:
        raise HTTPException(409, detail=exc.reason.value) from exc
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
    client = _client(request, printer_id, current_user, session)
    if not (
        client.capabilities.offers(PrinterControl.LIGHT)
        and isinstance(client, LightClient)
    ):
        raise _unsupported()
    with _answered():
        await in_time(client.set_light(payload.light, payload.on))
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
    client = _client(request, printer_id, current_user, session)
    if not (
        client.capabilities.offers(PrinterControl.SPEED_PROFILE)
        and isinstance(client, SpeedProfileClient)
    ):
        raise _unsupported()
    with _answered():
        await in_time(client.set_speed_profile(payload.profile))
    return {"ok": True}


def _skips_objects(client: PrinterProviderClient) -> ObjectSkipClient:
    if not (
        client.capabilities.offers(PrinterControl.SKIP_OBJECT)
        and isinstance(client, ObjectSkipClient)
    ):
        raise _unsupported()
    return client


@router.get(
    "/{printer_id}/objects", summary="List the objects of the print on the printer now"
)
async def read_print_objects(
    printer_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintObjectsRead:
    client = _skips_objects(
        _client(request, printer_id, current_user, session, PrinterRole.VIEW)
    )
    with _answered():
        return PrintObjectsRead.model_validate(await client.print_objects())


@router.post(
    "/{printer_id}/objects/skip",
    summary="Skip one object of the current print, which cannot be undone",
)
async def skip_print_object(
    printer_id: int,
    payload: SkipObject,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    client = _skips_objects(_client(request, printer_id, current_user, session))
    with _answered():
        await in_time(
            client.skip_object(payload.name, payload.filename, payload.started_at)
        )
    return {"ok": True}
