"""Internal printer energy notices, available only to administrators."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path
from sqlmodel import Session

from app.core.security import require_auth, require_superuser
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.energy import alerts
from app.modules.printing.expenses.money import INT64_MAX
from app.schemas.energy_alerts import AlertsRead, RuleRead, RuleWrite

router = APIRouter(tags=["Printer energy alerts"])
Admin = Annotated[User, Depends(require_superuser)]
Database = Annotated[Session, Depends(get_session)]
PrinterID = Annotated[int, Path(gt=0, le=INT64_MAX)]
BASE = "/printers/{printer_id}/energy-alerts"


@router.get(BASE)
def read_alerts(session: Database, actor: Admin, printer_id: PrinterID) -> AlertsRead:
    return alerts.read(session, printer_id)


@router.put(BASE, dependencies=[Depends(require_auth)])
def configure_rule(
    session: Database, actor: Admin, printer_id: PrinterID, payload: RuleWrite
) -> RuleRead:
    return alerts.configure(session, actor, printer_id, payload)
