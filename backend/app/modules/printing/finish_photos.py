"""Photograph a print when it ends, outside the printer's status path.

The status path only records that a photo is owed. The ``printing.finish_photo``
Job asks the camera, keeps the photo and settles the request, whatever happened.
The bed may be cleared at any moment, so a request older than ``FRESH_FOR`` is
dropped: a photo of an empty bed would say nothing about the print.

Bambu Lab printers lower or move the bed before they report the end. While they
unload the filament after the last layer, or finish without unloading it, the
print is whole and still in view, so those stages already ask for the photo.
"""

from collections.abc import Mapping
from datetime import datetime, timedelta

from printstash_core.printers import PrintStage
from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    JobKind,
    LaneName,
    Printer,
    PrintJob,
    PrintJobState,
    PrintPhoto,
    PrintPhotoKind,
    PrintPhotoRequest,
    WorkPriority,
)
from app.db.session import get_session_factory
from app.modules.notifications import photo_delivery
from app.modules.printing import cameras, print_photos
from app.modules.printing.camera_frames import capture_primary_frame
from app.modules.printing.camera_media.network import CameraUnavailable
from app.modules.work import events
from app.modules.work.async_steps import run_async
from app.modules.work.contracts import (
    JobContext,
    JobDefinition,
    RetryPolicy,
    Step,
    WorkItem,
)
from app.modules.work.submission import nudge_after_commit

FRESH_FOR = timedelta(minutes=5)
_PRINTED_OUT = frozenset({PrintStage.FINAL_FILAMENT_UNLOADING, PrintStage.FINISHING})
_PHOTOGRAPHED = frozenset(
    {PrintJobState.PRINTING, PrintJobState.COMPLETED, PrintJobState.FAILED}
)


def printed_out(print_stats: Mapping[str, object]) -> bool:
    """Whether the printer says every layer is done, though it has not ended."""
    return print_stats.get("stage") in _PRINTED_OUT


def _finish_photo(session: Session, job_id: int) -> int | None:
    return session.exec(
        select(PrintPhoto.id).where(
            PrintPhoto.job_id == job_id, PrintPhoto.kind == PrintPhotoKind.FINISH
        )
    ).first()


def request(session: Session, job: PrintJob, printer: Printer | None) -> bool:
    """Record that a print seen ending just now is owed a photo.

    Part of the transaction that records the end. ``False`` when its printer has
    no camera to ask, its photos are off, or the photo is already kept.
    """
    if (
        job.id is None
        or printer is None
        or job.state not in _PHOTOGRAPHED
        or not cameras.photographs_finish(session, printer)
    ):
        return False
    if session.get(PrintPhotoRequest, job.id) is not None:
        return True
    if _finish_photo(session, job.id) is not None:
        return False
    session.add(PrintPhotoRequest(job_id=job.id))
    nudge_after_commit(session, JobKind.PRINTING_FINISH_PHOTO)
    return True


def _subject(job_id: int) -> str:
    return f"print/{job_id}"


def _job_id(subject: str) -> int:
    prefix, _, value = subject.partition("/")
    if prefix != "print":
        raise ValueError("invalid_finish_photo_subject")
    return int(value)


class FinishPhotoSource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        owed = session.exec(
            select(PrintPhotoRequest.job_id)
            .order_by(col(PrintPhotoRequest.finished_at))
            .limit(limit)
        )
        return [
            WorkItem(_subject(job_id), priority=WorkPriority.INTERACTIVE)
            for job_id in owed
        ]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        return None


def _settle(session: Session, job_id: int) -> None:
    """Withdraw the request: the photo is kept, or there will be none.

    Notifications waiting for the photo have nothing left to wait for.
    """
    session.execute(
        delete(PrintPhotoRequest).where(col(PrintPhotoRequest.job_id) == job_id)
    )
    photo_delivery.release(session, job_id)


def _owed_printer(session: Session, job_id: int) -> int | None:
    """The printer to photograph, unless the photo exists or came too late."""
    owed = session.get(PrintPhotoRequest, job_id)
    job = session.get(PrintJob, job_id)
    if owed is None or job is None or job.deleted_at is not None:
        return None
    if utcnow() - ensure_utc(owed.finished_at) > FRESH_FOR:
        return None
    return job.printer_id if _finish_photo(session, job_id) is None else None


def _photograph(ctx: JobContext) -> None:
    job_id = _job_id(ctx.subject_key)
    with get_session_factory().scoped_session() as session:
        printer_id = _owed_printer(session, job_id)
    frame = (
        run_async(capture_primary_frame(printer_id)) if printer_id is not None else None
    )
    if frame is not None:
        print_photos.store_print_photo(job_id, PrintPhotoKind.FINISH, frame)
    with get_session_factory().scoped_session() as session:
        _settle(session, job_id)
        job = session.get(PrintJob, job_id)
        model_id = None if job is None else job.model_id
        session.commit()
    ctx.update(result={"photo": frame is not None})
    if frame is not None and model_id is not None:
        events.model_changed(model_id)


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.PRINTING_FINISH_PHOTO,
        lane=LaneName.NETWORK,
        label="Photo of a finished print",
        source=FinishPhotoSource(),
        steps=(
            Step(
                "printing.finish_photo.capture",
                _photograph,
                RetryPolicy(
                    max_attempts=4,
                    interval_seconds=2,
                    retry_on=(CameraUnavailable,),
                ),
            ),
        ),
        cancel=lambda session, subject: _settle(session, _job_id(subject)),
        on_failure=lambda session, subject, _error: _settle(session, _job_id(subject)),
        retry=lambda _session, _subject: False,
    )
