"""Give and withdraw a printer's permission to receive files and commands."""

from collections.abc import Callable
from dataclasses import dataclass

from printstash_core.printers import ProviderError, ProviderId
from printstash_core.printers.evidence import (
    ACTIONS,
    LAN_QUEUE_PROVIDERS,
    identify,
    queue_machines,
    weakest_evidence,
)
from printstash_core.printers.monitoring import MonitoringClient
from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    Printer,
    PrinterDispatchGrant,
    PrinterProvider,
    PrinterRole,
    User,
)
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write
from app.modules.administration import audit
from app.modules.identity.printer_rbac import require_printer_role
from app.modules.printing.dispatch_wake import wake_dispatch_after_commit
from app.modules.printing.native_dispatch import (
    GrantSource,
    authorization,
    connection_address,
    connection_digest,
)
from app.modules.printing.printer_provider import (
    DelegatingProvider,
    PrinterProviderClient,
)
from app.schemas.dispatch_grants import (
    ActionEvidence,
    DispatchGrantRead,
    DispatchGrantState,
)


@dataclass(frozen=True)
class GrantRequest:
    """The connection a superuser asked to allow, held while the printer answers."""

    printer: Printer
    address: str
    digest: str


def _conflict(code: str) -> OperationError:
    return OperationError(code, kind=ErrorKind.CONFLICT)


def _lan_printer(session: Session, user: User, printer_id: int) -> Printer:
    require_printer_role(session, user, printer_id, PrinterRole.ADMIN)
    printer = session.get_one(Printer, printer_id)
    if ProviderId(printer.provider.value) not in LAN_QUEUE_PROVIDERS:
        raise _conflict("dispatch_grant_not_applicable")
    return printer


def _state(printer: Printer) -> DispatchGrantState:
    allowed = authorization(printer)
    if allowed is not None:
        return (
            DispatchGrantState.GRANTED
            if allowed.source is GrantSource.PRINTER
            else DispatchGrantState.ENABLED_BY_SERVER
        )
    if printer.provider == PrinterProvider.ULTIMAKER:
        return DispatchGrantState.NEEDS_SERVER
    if printer.dispatch_grant is not None:
        return DispatchGrantState.CONNECTION_CHANGED
    return DispatchGrantState.OFF


def _read(printer: Printer) -> DispatchGrantRead:
    machines = queue_machines(ProviderId(printer.provider.value))
    return DispatchGrantRead(
        state=_state(printer),
        address=connection_address(printer),
        machines=[machine.label for machine in machines],
        evidence=[
            ActionEvidence(action=action, level=weakest_evidence(machines, action))
            for action in ACTIONS
        ],
    )


def read(session: Session, user: User, printer_id: int) -> DispatchGrantRead:
    return _read(_lan_printer(session, user, printer_id))


def _require_superuser(user: User) -> None:
    if not user.is_superuser:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)


def request_grant(
    session: Session, user: User, printer_id: int, address: str
) -> GrantRequest:
    """Check what can be known without the printer."""
    _require_superuser(user)
    printer = _lan_printer(session, user, printer_id)
    if printer.provider == PrinterProvider.ULTIMAKER:
        raise _conflict("dispatch_needs_server_pairing")
    digest = connection_digest(printer)
    if digest is None:
        raise _conflict("provider_credentials_missing")
    if connection_address(printer) != address:
        raise _conflict("dispatch_connection_changed")
    return GrantRequest(printer, address, digest)


async def confirm_machine(
    request: GrantRequest, build: Callable[[Printer], PrinterProviderClient]
) -> None:
    """Ask the printer what it is, and refuse a machine nobody taught to print."""
    provider = build(request.printer)
    client = provider.client if isinstance(provider, DelegatingProvider) else None
    if not isinstance(client, MonitoringClient):
        raise _conflict("dispatch_grant_not_applicable")
    try:
        code = await client.model_code()
    except ProviderError as exc:
        raise OperationError(exc.code, kind=ErrorKind.UPSTREAM) from exc
    provider_id = ProviderId(request.printer.provider.value)
    if not any(machine.codes for machine in queue_machines(provider_id)):
        return
    machine = None if code is None else identify(provider_id, code)
    if machine is None:
        raise _conflict("dispatch_model_unknown")
    if not machine.lan_queue:
        raise _conflict("dispatch_model_unsupported")


def grant(session: Session, user: User, request: GrantRequest) -> DispatchGrantRead:
    """Record the permission if the connection is still the one that answered."""
    _require_superuser(user)
    printer_id = stored_id(request.printer)
    begin_write(session, immediate=True)
    session.get(Printer, printer_id, with_for_update=True, populate_existing=True)
    printer = _lan_printer(session, user, printer_id)
    if connection_digest(printer) != request.digest:
        raise _conflict("dispatch_connection_changed")
    row = session.get(PrinterDispatchGrant, printer_id)
    if row is None:
        row = PrinterDispatchGrant(
            printer_id=printer_id,
            address=request.address,
            connection_digest=request.digest,
            granted_by=user.id,
        )
    else:
        row.address = request.address
        row.connection_digest = request.digest
        row.granted_by = user.id
        row.granted_at = utcnow()
    session.add(row)
    session.flush()
    session.refresh(printer)
    receipt = _read(printer)
    wake_dispatch_after_commit(session)
    _record(session, "printer.dispatch_granted", row)
    return receipt


def withdraw(session: Session, user: User, printer_id: int) -> DispatchGrantRead:
    """Stop new starts. A print that already started is not touched."""
    _require_superuser(user)
    begin_write(session, immediate=True)
    printer = _lan_printer(session, user, printer_id)
    row = session.get(PrinterDispatchGrant, printer_id, with_for_update=True)
    if row is None:
        return _read(printer)
    session.delete(row)
    session.flush()
    session.refresh(printer)
    receipt = _read(printer)
    _record(session, "printer.dispatch_withdrawn", row)
    return receipt


def _record(session: Session, action: str, row: PrinterDispatchGrant) -> None:
    audit.record(
        session,
        action=action,
        resource_type="printers",
        resource_id=row.printer_id,
        diff={"address": row.address},
    )
