"""Queue a finished print again as it was sent, on the same printer."""

from sqlmodel import Session

from app.db.models import PrintJob, PrintJobState
from app.db.stored_ids import stored_id
from app.modules.printing import feed_assignments
from app.schemas.feed_assignments import FeedSelection
from app.schemas.fleet import QueueJobCreate

_ENDED = frozenset(
    {PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED}
)
_SAVED_REVISION = frozenset({"vault", "printer_history", "manual"})


def can_repeat(job: PrintJob) -> bool:
    """Whether the attempt is a finished print of a revision in the Library.

    A transfer that only uploaded a file also ends as completed, without a
    start. The copies of a batch are counted by their batch.
    """
    return (
        job.printer_id is not None
        and job.state in _ENDED
        and job.source in _SAVED_REVISION
        and not (job.source == "vault" and job.started_at is None)
        and job.artifact_evidence == "vault"
        and job.batch_id is None
        and job.deleted_at is None
        and job.model_id > 0
        and job.file_id > 0
    )


def request(session: Session, job: PrintJob) -> QueueJobCreate:
    """The queue request that repeats ``job`` with the filament slots it used."""
    job_id = stored_id(job)
    chosen = feed_assignments.selections_for_jobs(session, {job_id}).get(job_id, [])
    return QueueJobCreate(
        file_id=job.file_id,
        plate_index=job.plate_index,
        printer_id=job.printer_id,
        feed_assignment=[
            FeedSelection(
                filament_index=row.filament_index,
                slot_key=row.slot_key,
                expected_material=row.expected_material,
                expected_color=row.expected_color,
                expected_tray_uuid=row.expected_tray_uuid,
            )
            for row in chosen
        ],
    )
