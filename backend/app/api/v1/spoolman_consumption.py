"""Administrative routes for per-printer ownership and receipt reconciliation."""

from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from printstash_core.printers import ProviderError
from printstash_core.printers.moonraker_spoolman import (
    SpoolmanComponentAbsent,
    SpoolmanNativeStatus,
    SpoolmanUnavailable,
)
from sqlmodel import Session

from app.api.edit_preconditions import edit_precondition
from app.core.errors import ErrorKind, OperationError
from app.core.security import require_superuser
from app.core.time import ensure_utc, utcnow
from app.db.models import Printer, PrinterProvider, User
from app.db.session import get_session
from app.modules.printing import (
    estimated_consumption,
    spool_consumption,
    spool_consumption_admin,
    spoolman_editing,
)
from app.modules.printing.printer_provider import get_provider_client
from app.schemas.editing import EditPrecondition
from app.schemas.spool_consumption import (
    SpoolConsumptionPage,
    SpoolConsumptionRead,
    SpoolConsumptionReconcile,
    SpoolConsumptionSpool,
    SpoolOwnershipRead,
)
from app.schemas.spool_consumption import (
    SpoolOwnershipReason as Reason,
)

router = APIRouter(dependencies=[Depends(require_superuser)])


def _ownership(
    printer_id: int,
    owner: Literal["disabled", "native", "printstash", "unknown"],
    reason: Reason,
    time: datetime,
    spool_id: int | None = None,
) -> SpoolOwnershipRead:
    return SpoolOwnershipRead(
        printer_id=printer_id,
        owner=owner,
        reason=reason,
        observed_at=ensure_utc(time),
        fresh_until=ensure_utc(time + timedelta(seconds=30)),
        active_spool_id=spool_id,
    )


@router.get("/printers/{printer_id}/ownership")
async def inspect_ownership(
    printer_id: int,
    request: Request,
    response: Response,
    actor: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> SpoolOwnershipRead:
    response.headers["Cache-Control"] = "no-store"
    assert actor.id is not None
    actor_id, auth_version = actor.id, actor.auth_version
    spool_consumption_admin.require_current_admin(session, actor_id, auth_version)
    printer = session.get(Printer, printer_id)
    if printer is None or printer.deleted_at is not None:
        raise OperationError("printer_not_found", kind=ErrorKind.NOT_FOUND)
    edit, config = spoolman_editing.read(session)
    if config is None or not config.spoolman_enabled:
        return _ownership(printer_id, "disabled", Reason.INTEGRATION_DISABLED, utcnow())
    if not config.spoolman_base_url:
        return _ownership(printer_id, "unknown", Reason.NOT_CONFIGURED, utcnow())
    if printer.provider in estimated_consumption.ESTIMATING_PROVIDERS:
        if not config.spoolman_write_enabled:
            return _ownership(printer_id, "disabled", Reason.WRITE_DISABLED, utcnow())
        return _ownership(printer_id, "printstash", Reason.SLICER_ESTIMATE, utcnow())
    if printer.provider is not PrinterProvider.MOONRAKER:
        return _ownership(printer_id, "unknown", Reason.PROVIDER_UNSUPPORTED, utcnow())
    write_enabled = config.spoolman_write_enabled
    printer_version = printer.edit_version
    try:
        client = get_provider_client(
            printer, registry=request.app.state.printer_provider_registry
        )
    except ProviderError:
        return _ownership(printer_id, "unknown", Reason.PROVIDER_UNAVAILABLE, utcnow())
    if not isinstance(client, spool_consumption.Inspector):
        return _ownership(printer_id, "unknown", Reason.PROVIDER_UNSUPPORTED, utcnow())
    session.rollback()
    try:
        observation = await spool_consumption.inspect(client)
    finally:
        await client.aclose()
    spool_consumption_admin.require_current_admin(session, actor_id, auth_version)
    current_printer = session.get(Printer, printer_id)
    if current_printer is None or current_printer.deleted_at is not None:
        raise OperationError("printer_not_found", kind=ErrorKind.NOT_FOUND)
    current_edit, _ = spoolman_editing.read(session)
    if current_printer.edit_version != printer_version or current_edit != edit:
        return _ownership(printer_id, "unknown", Reason.CONFIGURATION_CHANGED, utcnow())
    if isinstance(observation, SpoolmanNativeStatus):
        reason = Reason(spool_consumption.native_reason(observation, None).value)
        owner = (
            "native"
            if reason in (Reason.NATIVE_ACTIVE, Reason.NATIVE_PENDING)
            else "unknown"
        )
        return _ownership(
            printer_id,
            owner,
            reason,
            observation.observed_at,
            observation.active_spool_id,
        )
    if isinstance(observation, SpoolmanUnavailable):
        reason = Reason(spool_consumption.unavailable_reason(observation).value)
        return _ownership(printer_id, "unknown", reason, observation.observed_at)
    assert isinstance(observation, SpoolmanComponentAbsent)
    if write_enabled:
        return _ownership(
            printer_id, "printstash", Reason.COMPONENT_ABSENT, observation.observed_at
        )
    return _ownership(
        printer_id, "disabled", Reason.WRITE_DISABLED, observation.observed_at
    )


@router.get("/consumption-receipts")
def list_receipts(
    status: spool_consumption_admin.ReceiptFilter = "needs_review",
    printer_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    session: Session = Depends(get_session),
) -> SpoolConsumptionPage:
    return spool_consumption_admin.read_page(
        session,
        status=status,
        printer_id=printer_id,
        limit=limit,
        cursor=cursor,
    )


@router.get("/consumption-receipts/{receipt_id}")
def get_receipt(
    receipt_id: int,
    response: Response,
    session: Session = Depends(get_session),
) -> SpoolConsumptionRead:
    receipt = spool_consumption_admin.read_receipt(session, receipt_id)
    response.headers["ETag"] = spool_consumption_admin.receipt_etag(receipt)
    return receipt


@router.post("/consumption-receipts/{receipt_id}/reconcile")
def reconcile_receipt(
    receipt_id: int,
    body: SpoolConsumptionReconcile,
    response: Response,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> SpoolConsumptionRead:
    receipt = spool_consumption_admin.reconcile(
        session,
        actor,
        receipt_id,
        precondition,
        body.resolution,
    )
    response.headers["ETag"] = spool_consumption_admin.receipt_etag(receipt)
    return receipt


@router.post("/consumption-receipts/{receipt_id}/spool")
def choose_receipt_spool(
    receipt_id: int,
    body: SpoolConsumptionSpool,
    response: Response,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> SpoolConsumptionRead:
    receipt = spool_consumption_admin.choose_spool(
        session,
        actor,
        receipt_id,
        precondition,
        body.spool_id,
        body.spool_selection_target,
    )
    response.headers["ETag"] = spool_consumption_admin.receipt_etag(receipt)
    return receipt
