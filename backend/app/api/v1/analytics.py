"""Read-only analytics endpoints, scoped like the established print statistics."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session

from app.core.security import require_superuser, require_user
from app.core.time import ensure_utc
from app.db.models import PrinterRole, User
from app.db.session import get_session
from app.modules.analytics.reads import (
    MonthlyAnalyticsReport,
    MonthlyAnalyticsUnavailable,
    PrintRevision,
    monthly_report,
)
from app.modules.analytics.telemetry_series import (
    TemperatureSeries,
    read_temperature_series,
)
from app.modules.identity.printer_rbac import require_printer_role

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get(
    "/prints/monthly",
    dependencies=[Depends(require_superuser)],
    summary="Read projected monthly print totals by printer",
)
def monthly_prints(
    fresh: Annotated[
        str | None, Query(pattern=r"^[a-f0-9]{32}\.[1-9][0-9]{0,17}\.[1-9][0-9]{0,17}$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> MonthlyAnalyticsReport | MonthlyAnalyticsUnavailable:
    revision = PrintRevision.parse(fresh) if fresh is not None else None
    return monthly_report(limit, offset, revision)


@router.get(
    "/printers/{printer_id}/temperatures",
    summary="Read bounded temperature bands for a printer",
)
def printer_temperature_series(
    printer_id: int,
    start_at: datetime,
    end_at: datetime,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> TemperatureSeries | MonthlyAnalyticsUnavailable:
    require_printer_role(session, current_user, printer_id, PrinterRole.VIEW)
    if ensure_utc(start_at) >= ensure_utc(end_at):
        raise HTTPException(status_code=422, detail="invalid_telemetry_range")
    return read_temperature_series(printer_id, start_at, end_at)
