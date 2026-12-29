"""Record and settle the print a slicer asked for with its upload."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import ColumnElement, literal, update
from sqlmodel import Session, col

from app.core.time import utcnow
from app.db.affected import affected
from app.db.models import JobKind, SlicerPrintRequest, SlicerPrintState
from app.modules.work.submission import nudge_after_commit


class SlicerPrintRefusal(StrEnum):
    UPLOAD_MISSING = "slicer_upload_missing"
    KEY_NOT_ALLOWED = "slicer_key_not_allowed"
    CANCELLED = "slicer_print_cancelled"
    INTERRUPTED = "slicer_print_interrupted"
    RESTORED = "slicer_print_restored"


def waiting() -> ColumnElement[bool]:
    """Spell the state out, so SQLite can match the partial index on it."""
    return col(SlicerPrintRequest.state) == literal(
        SlicerPrintState.WAITING.value, literal_execute=True
    )


def record(
    session: Session,
    upload_job_id: str,
    *,
    user_id: int,
    api_key_id: int,
    printer_id: int,
    ingestion_key: str,
    plate_index: int | None,
) -> None:
    """Keep the request in the transaction that accepts the upload."""
    session.add(
        SlicerPrintRequest(
            upload_job_id=upload_job_id,
            user_id=user_id,
            api_key_id=api_key_id,
            printer_id=printer_id,
            ingestion_key=ingestion_key,
            plate_index=plate_index,
        )
    )
    nudge_after_commit(session, JobKind.PRINTING_SLICER_QUEUE)


def _settle(
    session: Session,
    upload_job_id: str | None,
    *,
    state: SlicerPrintState,
    refusal_code: str | None = None,
) -> int:
    settling = update(SlicerPrintRequest).where(waiting())
    if upload_job_id is not None:
        settling = settling.where(
            col(SlicerPrintRequest.upload_job_id) == upload_job_id
        )
    return affected(
        session,
        settling.values(
            state=state, refusal_code=refusal_code, settled_at=utcnow()
        ).execution_options(synchronize_session=False),
    )


def claim(session: Session, upload_job_id: str) -> bool:
    """Take a waiting request in the transaction that queues its print."""
    return _settle(session, upload_job_id, state=SlicerPrintState.QUEUED) == 1


def refuse(session: Session, upload_job_id: str, code: str) -> bool:
    return (
        _settle(
            session,
            upload_job_id,
            state=SlicerPrintState.REFUSED,
            refusal_code=code,
        )
        == 1
    )


def refuse_restored(session: Session) -> int:
    """A backup cannot tell whether this print has already run."""
    return _settle(
        session,
        None,
        state=SlicerPrintState.REFUSED,
        refusal_code=SlicerPrintRefusal.RESTORED,
    )


def reopen(session: Session, upload_job_id: str) -> bool:
    """Let a person ask again for a print that was refused."""
    return (
        affected(
            session,
            update(SlicerPrintRequest)
            .where(
                col(SlicerPrintRequest.upload_job_id) == upload_job_id,
                col(SlicerPrintRequest.state) == SlicerPrintState.REFUSED,
            )
            .values(state=SlicerPrintState.WAITING, refusal_code=None, settled_at=None)
            .execution_options(synchronize_session=False),
        )
        == 1
    )
