"""Queue the print a slicer asked for once its uploaded Revision is ready."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, or_
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import OperationError
from app.core.time import ensure_utc
from app.db.models import (
    ACTIVE_JOB_STATES,
    ApiKey,
    ApiKeyAccess,
    ArtifactDerivative,
    CollectionRole,
    DerivativeKind,
    DerivativeState,
    File,
    Job,
    JobKind,
    LaneName,
    Model,
    PrinterRole,
    PrintJob,
    SlicerPrintRequest,
    SlicerPrintState,
    User,
    WorkPriority,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.derivatives import policy
from app.modules.identity import printer_rbac, rbac
from app.modules.identity.auth import api_key_is_active
from app.modules.printing import fleet, plate_reading, slicer_prints
from app.modules.printing.jobs import wake_dispatch
from app.modules.printing.slicer_prints import SlicerPrintRefusal
from app.modules.work.contracts import (
    JobContext,
    JobDefinition,
    JobOutcome,
    Step,
    WorkItem,
)
from app.modules.work.jobs import active_job_predicate, jobs
from app.schemas.fleet import QueueJobCreate

KIND = JobKind.PRINTING_SLICER_QUEUE
_PREFIX = "slicer_upload/"
_DETAILS_DEADLINE = timedelta(minutes=10)
_SHORTEST_CHECK = timedelta(seconds=2)
_LONGEST_CHECK = timedelta(minutes=1)


class PrintRefused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def subject_key(upload_job_id: str) -> str:
    return f"{_PREFIX}{upload_job_id}"


def _upload_job_id(subject: str) -> str:
    if not subject.startswith(_PREFIX):
        raise ValueError("invalid_slicer_upload_subject")
    return subject[len(_PREFIX) :]


def _details_settled(session: Session, now: datetime) -> ColumnElement[bool]:
    """Material checks read the parsed file, so they wait for it, but not forever."""
    settled = (
        select(ArtifactDerivative.id)
        .where(
            col(ArtifactDerivative.file_id) == col(File.id),
            col(ArtifactDerivative.kind) == DerivativeKind.METADATA,
            or_(
                col(ArtifactDerivative.state).in_(
                    (
                        DerivativeState.READY,
                        DerivativeState.SKIPPED,
                        DerivativeState.CANCELLED,
                    )
                ),
                and_(
                    col(ArtifactDerivative.state) == DerivativeState.FAILED,
                    col(ArtifactDerivative.attempts)
                    >= settings.derivative_max_attempts,
                ),
            ),
        )
        .exists()
    )
    overdue = col(SlicerPrintRequest.created_at) <= now - _DETAILS_DEADLINE
    if not policy.resolve(session)[JobKind.DERIVATIVES_GCODE].enabled:
        return col(File.id).is_not(None)
    return and_(col(File.id).is_not(None), or_(overdue, settled))


class SlicerPrintSource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if limit <= 0:
            return []
        queueing = (
            select(Job.id)
            .where(
                Job.kind == KIND,
                active_job_predicate(),
                col(Job.subject_key) == _PREFIX + col(SlicerPrintRequest.upload_job_id),
            )
            .exists()
        )
        upload_ended = (
            select(Job.id)
            .where(
                Job.id == SlicerPrintRequest.upload_job_id,
                col(Job.state).not_in(ACTIVE_JOB_STATES),
            )
            .exists()
        )
        rows = session.exec(
            select(SlicerPrintRequest.upload_job_id, SlicerPrintRequest.user_id)
            .outerjoin(
                File, col(File.ingestion_key) == col(SlicerPrintRequest.ingestion_key)
            )
            .where(
                slicer_prints.waiting(),
                ~queueing,
                or_(
                    and_(col(File.id).is_(None), upload_ended),
                    _details_settled(session, now),
                ),
            )
            .order_by(
                col(SlicerPrintRequest.created_at),
                col(SlicerPrintRequest.upload_job_id),
            )
            .limit(limit)
        ).all()
        return [
            WorkItem(
                subject_key=subject_key(upload_job_id),
                priority=WorkPriority.INTERACTIVE,
                owner_user_id=user_id,
            )
            for upload_job_id, user_id in rows
        ]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        newest = session.exec(
            select(SlicerPrintRequest.created_at)
            .where(slicer_prints.waiting())
            .order_by(
                col(SlicerPrintRequest.created_at).desc(),
                col(SlicerPrintRequest.upload_job_id).desc(),
            )
            .limit(1)
        ).first()
        if newest is None:
            return None
        waited = now - ensure_utc(newest)
        return now + min(_LONGEST_CHECK, max(_SHORTEST_CHECK, waited / 2))


def _requester(session: Session, wanted: SlicerPrintRequest) -> User:
    user = session.get(User, wanted.user_id)
    key = session.get(ApiKey, wanted.api_key_id)
    if (
        user is None
        or not user.is_active
        or user.deleted_at is not None
        or key is None
        or key.user_id != wanted.user_id
        or key.access != ApiKeyAccess.ACCOUNT
        or not api_key_is_active(key)
    ):
        raise PrintRefused(SlicerPrintRefusal.KEY_NOT_ALLOWED)
    return user


def _uploaded(session: Session, wanted: SlicerPrintRequest, user: User) -> File:
    artifact = session.exec(
        select(File).where(File.ingestion_key == wanted.ingestion_key, live(File))
    ).first()
    model = session.get(Model, artifact.model_id) if artifact is not None else None
    if artifact is None or model is None or model.deleted_at is not None:
        raise PrintRefused(SlicerPrintRefusal.UPLOAD_MISSING)
    rbac.require_model_collection_role(
        session, user, model.collection_id, CollectionRole.EDIT
    )
    return artifact


def _enqueue(session: Session, upload_job_id: str) -> PrintJob | None:
    """Queue through the ordinary admission; claiming and queueing commit as one."""
    wanted = session.get_one(SlicerPrintRequest, upload_job_id)
    user = _requester(session, wanted)
    printer_rbac.require_printer_role(
        session, user, wanted.printer_id, PrinterRole.PRINT
    )
    artifact = _uploaded(session, wanted, user)
    assert artifact.id is not None
    payload = QueueJobCreate(
        file_id=artifact.id,
        printer_id=wanted.printer_id,
        plate_index=wanted.plate_index,
    )
    plate = plate_reading.read_plate_in_job(
        session, file_id=payload.file_id, plate_index=payload.plate_index
    )
    session.rollback()
    begin_write(session, immediate=True)
    if not slicer_prints.claim(session, upload_job_id):
        session.rollback()
        return None
    queued = fleet.enqueue_job(
        session, payload, user, request_id=UUID(upload_job_id), plate=plate
    )
    session.commit()
    return queued


def _queue(ctx: JobContext) -> None:
    upload_job_id = _upload_job_id(ctx.subject_key)
    with get_session_factory().scoped_session() as session:
        wanted = session.get_one(SlicerPrintRequest, upload_job_id)
        if wanted.state is SlicerPrintState.WAITING:
            try:
                queued = _enqueue(session, upload_job_id)
            except (PrintRefused, OperationError, fleet.FleetError) as exc:
                session.rollback()
                slicer_prints.refuse(session, upload_job_id, exc.code)
                session.commit()
            else:
                if queued is not None:
                    wake_dispatch()
        wanted = session.get_one(
            SlicerPrintRequest, upload_job_id, populate_existing=True
        )
        state, refusal = wanted.state, wanted.refusal_code
    upload = jobs.get(upload_job_id)
    filename = upload.current_item if upload is not None else None
    if state is SlicerPrintState.QUEUED:
        ctx.finish(
            JobOutcome.COMPLETED,
            current_item=filename,
            processed=1,
            total=1,
            succeeded=1,
        )
        return
    assert refusal is not None
    ctx.finish(
        JobOutcome.FAILED,
        current_item=filename,
        error=refusal,
        retryable=refusal != SlicerPrintRefusal.KEY_NOT_ALLOWED,
    )


def _cancel(session: Session, subject: str) -> None:
    slicer_prints.refuse(session, _upload_job_id(subject), SlicerPrintRefusal.CANCELLED)


def _failed(session: Session, subject: str, _error: str) -> None:
    slicer_prints.refuse(
        session, _upload_job_id(subject), SlicerPrintRefusal.INTERRUPTED
    )


def _retry(session: Session, subject: str) -> bool:
    return slicer_prints.reopen(session, _upload_job_id(subject))


def definition() -> JobDefinition:
    return JobDefinition(
        name=KIND,
        lane=LaneName.INGEST,
        steps=(Step(f"{KIND.value}.queue", _queue),),
        source=SlicerPrintSource(),
        label="Prints sent from a slicer",
        cancel=_cancel,
        on_failure=_failed,
        retry=_retry,
    )
