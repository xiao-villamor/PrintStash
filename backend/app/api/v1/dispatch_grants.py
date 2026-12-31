"""Allow PrintStash to send to a printer it otherwise only watches."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from sqlmodel import Session

from app.api.command_actor import CommandActor, command_session, require_command_user
from app.api.command_execution import run_command
from app.core.security import require_auth, require_superuser, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.printing import dispatch_grants
from app.modules.printing.expenses.money import INT64_MAX
from app.schemas.dispatch_grants import DispatchGrantRead, DispatchGrantWrite

router = APIRouter(prefix="/printers/{printer_id}/dispatch-grant", tags=["printers"])
PrinterID = Annotated[int, Path(gt=0, le=INT64_MAX)]
Actor = Annotated[CommandActor, Depends(require_command_user)]
SuperuserWrites = [Depends(require_auth), Depends(require_superuser)]


def _request(
    actor: CommandActor, printer_id: int, address: str
) -> dispatch_grants.GrantRequest:
    with command_session(actor) as (session, user):
        return dispatch_grants.request_grant(session, user, printer_id, address)


def _grant(
    actor: CommandActor, request: dispatch_grants.GrantRequest
) -> DispatchGrantRead:
    with command_session(actor) as (session, user):
        return dispatch_grants.grant(session, user, request)


@router.get("")
def read_dispatch_grant(
    printer_id: PrinterID,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_user)],
) -> DispatchGrantRead:
    return dispatch_grants.read(session, user, printer_id)


@router.put(
    "",
    dependencies=SuperuserWrites,
    description=(
        "Asks the printer for a reading and its model first. The permission holds "
        "for the saved address and credential, and changing either ends it."
    ),
)
async def allow_dispatch(
    request: Request, printer_id: PrinterID, payload: DispatchGrantWrite, actor: Actor
) -> DispatchGrantRead:
    wanted = await run_command(_request, actor, printer_id, payload.address)
    await dispatch_grants.confirm_machine(
        wanted, request.app.state.printer_provider_registry
    )
    return await run_command(_grant, actor, wanted)


@router.delete("", dependencies=SuperuserWrites)
def withdraw_dispatch(
    printer_id: PrinterID,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_superuser)],
) -> DispatchGrantRead:
    return dispatch_grants.withdraw(session, user, printer_id)
