"""Administrative current and future electricity tariffs for a printer."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlmodel import Session

from app.core.security import require_auth, require_superuser
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.energy import tariff_schedule
from app.modules.printing.expenses.money import INT64_MAX
from app.schemas.energy_tariffs import TariffRead, TariffScheduleRead, TariffWrite

router = APIRouter(tags=["Printer energy tariffs"])
Admin = Annotated[User, Depends(require_superuser)]
Database = Annotated[Session, Depends(get_session)]
PrinterID = Annotated[int, Path(gt=0, le=INT64_MAX)]
BASE = "/printers/{printer_id}/energy-tariffs"


@router.get(BASE)
def get_schedule(
    session: Database,
    actor: Admin,
    printer_id: PrinterID,
    after_version: Annotated[int, Query(ge=0, le=INT64_MAX)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TariffScheduleRead:
    return tariff_schedule.schedule(
        session, printer_id, after_version=after_version, limit=limit
    )


@router.post(BASE, status_code=201, dependencies=[Depends(require_auth)])
def add_revision(
    session: Database, actor: Admin, printer_id: PrinterID, payload: TariffWrite
) -> TariffRead:
    return tariff_schedule.append(session, actor, printer_id, payload)
