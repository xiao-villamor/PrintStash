"""Maintenance across the fleet: what is due, what is planned and what was done.

These reads cover the printers the caller administers. One printer's windows
and records, for anyone who may see it, stay under ``/fleet/printers/{id}``.
"""

from fastapi import APIRouter, Depends, Query, status
from sqlmodel import Session

from app.core.security import require_superuser, require_user
from app.db.models import PrinterRole, User
from app.db.session import get_session
from app.modules.identity import printer_rbac
from app.modules.printing import printer_care
from app.schemas.fleet import MaintenanceLogRead
from app.schemas.printer_care import (
    CareIntervalRead,
    CareIntervalsUpdate,
    FleetCareRead,
    ServiceCreate,
    ServicePage,
)

router = APIRouter(prefix="/fleet", tags=["fleet"])


@router.get("/maintenance", response_model=FleetCareRead)
def get_fleet_care(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FleetCareRead:
    return printer_care.read_fleet_care(
        session,
        printer_rbac.accessible_printer_ids(session, current_user, PrinterRole.ADMIN),
    )


@router.patch(
    "/maintenance/intervals",
    response_model=list[CareIntervalRead],
    dependencies=[Depends(require_superuser)],
)
def patch_intervals(
    payload: CareIntervalsUpdate, session: Session = Depends(get_session)
) -> list[CareIntervalRead]:
    """Set the print hours between two rounds of each kind of care, on every printer."""
    return printer_care.change_intervals(session, payload.print_hours)


@router.get("/maintenance/services", response_model=ServicePage)
def get_services(
    printer_id: int | None = Query(default=None, gt=0, le=2**31 - 1),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**31 - 1),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ServicePage:
    if printer_id is None:
        printers = printer_rbac.accessible_printer_ids(
            session, current_user, PrinterRole.ADMIN
        )
    else:
        printer_rbac.require_printer_role(
            session, current_user, printer_id, PrinterRole.ADMIN
        )
        printers = {printer_id}
    return printer_care.read_services(session, printers, limit=limit, offset=offset)


@router.post(
    "/printers/{printer_id}/services",
    response_model=list[MaintenanceLogRead],
    status_code=status.HTTP_201_CREATED,
)
def post_service(
    printer_id: int,
    payload: ServiceCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[MaintenanceLogRead]:
    """Record one visit to a printer as one entry for each kind of care."""
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    return printer_care.record_service(session, printer_id, payload, current_user)
