"""The vault's detector and each printer's switch."""

from sqlalchemy import update
from sqlmodel import Session

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import (
    FailureDetector,
    JobKind,
    PrinterFailureSettings,
    PrintFailureWatch,
    User,
)
from app.db.models.failure_alerts import FAILURE_DETECTOR_ID
from app.db.transactions import begin_write
from app.modules.printing.failure_alerts import detector
from app.modules.printing.failure_alerts.detector import Detector
from app.modules.work.submission import nudge_after_commit
from app.schemas.failure_alerts import (
    FailureDetectorRead,
    FailureDetectorState,
    FailureDetectorTest,
    FailureDetectorWrite,
    PrinterFailureAlertsWrite,
)


def _read(row: FailureDetector) -> FailureDetectorRead:
    return FailureDetectorRead(
        url=row.url,
        photo_base_url=row.photo_base_url,
        has_access_token=row.access_token is not None,
        problem=row.problem,
        checked_at=row.checked_at,
    )


def read_detector(session: Session) -> FailureDetectorState:
    row = session.get(FailureDetector, FAILURE_DETECTOR_ID)
    return FailureDetectorState(
        detector=_read(row) if row is not None else None,
        public_url=settings.public_url.strip() or None,
    )


def _access_token(
    row: FailureDetector | None, payload: FailureDetectorWrite
) -> str | None:
    """A saved token is never sent to an address it was not entered for."""
    if "access_token" in payload.model_fields_set:
        return payload.access_token
    if row is None or row.url != payload.url:
        return None
    return row.access_token


def _look_again(session: Session) -> None:
    session.exec(
        update(PrintFailureWatch).values(due_at=utcnow(), problem=None, failures=0)
    )
    nudge_after_commit(session, JobKind.PRINTING_FAILURE_WATCH)


def save_detector(
    session: Session, user: User, payload: FailureDetectorWrite
) -> FailureDetectorState:
    begin_write(session, immediate=True)
    row = session.get(FailureDetector, FAILURE_DETECTOR_ID, with_for_update=True)
    token = _access_token(row, payload)
    if row is None:
        row = FailureDetector(
            url=payload.url,
            photo_base_url=payload.photo_base_url,
            access_token=token,
            updated_by=user.id,
        )
    else:
        row.url = payload.url
        row.photo_base_url = payload.photo_base_url
        row.access_token = token
        row.problem = None
        row.checked_at = None
        row.updated_at = utcnow()
        row.updated_by = user.id
    session.add(row)
    _look_again(session)
    session.commit()
    return read_detector(session)


def remove_detector(session: Session) -> None:
    begin_write(session, immediate=True)
    row = session.get(FailureDetector, FAILURE_DETECTOR_ID, with_for_update=True)
    if row is not None:
        session.delete(row)
        nudge_after_commit(session, JobKind.PRINTING_FAILURE_WATCH)
    session.commit()


async def test_detector(
    session: Session, payload: FailureDetectorWrite
) -> FailureDetectorTest:
    row = session.get(FailureDetector, FAILURE_DETECTOR_ID)
    target = Detector(payload.url, _access_token(row, payload), payload.photo_base_url)
    session.rollback()
    return FailureDetectorTest(problem=await detector.probe(target))


def configure_printer(
    session: Session, user: User, printer_id: int, payload: PrinterFailureAlertsWrite
) -> None:
    begin_write(session, immediate=True)
    row = session.get(PrinterFailureSettings, printer_id, with_for_update=True)
    if row is None:
        row = PrinterFailureSettings(
            printer_id=printer_id,
            enabled=payload.enabled,
            sensitivity=payload.sensitivity,
            updated_by=user.id,
        )
    else:
        row.enabled = payload.enabled
        row.sensitivity = payload.sensitivity
        row.updated_at = utcnow()
        row.updated_by = user.id
    session.add(row)
    nudge_after_commit(session, JobKind.PRINTING_FAILURE_WATCH)
    session.commit()
