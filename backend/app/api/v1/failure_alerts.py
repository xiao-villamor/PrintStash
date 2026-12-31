"""Failure alerts: detector settings, one-time photos, and each printer's alert."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from sqlmodel import Session

from app.core.security import require_auth, require_superuser, require_user
from app.db.models import PrinterRole, User
from app.db.session import get_session
from app.modules.identity.printer_rbac import require_printer_role
from app.modules.printing.expenses.money import INT64_MAX
from app.modules.printing.failure_alerts import alerts, configuration, photos
from app.schemas.failure_alerts import (
    FailureDetectorState,
    FailureDetectorTest,
    FailureDetectorWrite,
    PrinterFailureAlertsRead,
    PrinterFailureAlertsWrite,
)

router = APIRouter(tags=["failure alerts"])
Admin = Annotated[User, Depends(require_superuser)]
Viewer = Annotated[User, Depends(require_user)]
Database = Annotated[Session, Depends(get_session)]
RecordID = Annotated[int, Path(gt=0, le=INT64_MAX)]
Writes = [Depends(require_auth)]
DETECTOR = "/failure-detector"
PRINTER = "/printers/{printer_id}/failure-alerts"


@router.get(DETECTOR)
def read_failure_detector(session: Database, _admin: Admin) -> FailureDetectorState:
    return configuration.read_detector(session)


@router.put(DETECTOR, dependencies=Writes)
def save_failure_detector(
    session: Database, admin: Admin, payload: FailureDetectorWrite
) -> FailureDetectorState:
    return configuration.save_detector(session, admin, payload)


@router.delete(DETECTOR, status_code=204, dependencies=Writes)
def remove_failure_detector(session: Database, _admin: Admin) -> Response:
    configuration.remove_detector(session)
    return Response(status_code=204)


@router.post(f"{DETECTOR}/model", status_code=202, dependencies=Writes)
def install_failure_model(session: Database, admin: Admin) -> FailureDetectorState:
    """Download Obico's model and watch with it once it is installed."""
    return configuration.install_model(session, admin)


@router.post(f"{DETECTOR}/test", dependencies=Writes)
async def test_failure_detector(
    session: Database, _admin: Admin, payload: FailureDetectorWrite
) -> FailureDetectorTest:
    return await configuration.test_detector(session, payload)


@router.get(
    f"{DETECTOR}/photos/{{token}}",
    response_class=Response,
    summary="Download one photo offered to the failure detector, once",
)
def take_detector_photo(token: Annotated[str, Path(max_length=128)]) -> Response:
    photo = photos.take(token)
    if photo is None:
        raise HTTPException(
            404, "photo_not_found", headers={"Cache-Control": "no-store"}
        )
    return Response(
        photo.data,
        media_type=photo.media_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(PRINTER)
def read_failure_alerts(
    session: Database, user: Viewer, printer_id: RecordID
) -> PrinterFailureAlertsRead:
    require_printer_role(session, user, printer_id, PrinterRole.VIEW)
    return alerts.read_printer(session, user, printer_id)


@router.put(PRINTER, dependencies=Writes)
def configure_failure_alerts(
    session: Database,
    user: Viewer,
    printer_id: RecordID,
    payload: PrinterFailureAlertsWrite,
) -> PrinterFailureAlertsRead:
    require_printer_role(session, user, printer_id, PrinterRole.ADMIN)
    configuration.configure_printer(session, user, printer_id, payload)
    return alerts.read_printer(session, user, printer_id)


@router.post(f"{PRINTER}/{{alert_id}}/dismiss", dependencies=Writes)
def dismiss_failure_alert(
    session: Database, user: Viewer, printer_id: RecordID, alert_id: RecordID
) -> PrinterFailureAlertsRead:
    require_printer_role(session, user, printer_id, PrinterRole.CONTROL)
    alerts.dismiss(session, user, printer_id, alert_id)
    return alerts.read_printer(session, user, printer_id)
