"""Remove one print record for good, with the camera photos it owns."""

from sqlmodel import Session, col

from app.db.models import PrintJob
from app.modules.library.trash import (
    enqueue_purge_deletions,
    prepare_purge_deletions,
    require_destructive_maintenance_safe,
    require_storage_risk,
)
from app.modules.printing import print_photos


def hard_delete_print_job(
    session: Session, job: PrintJob, *, confirm_storage_risk: bool = False
) -> None:
    """Delete the record and retire its photos in the caller's transaction."""
    photos = print_photos.owned_keys(session, col(PrintJob.id) == job.id)
    require_storage_risk(
        operation="purge_print_job",
        storage_backed=bool(photos),
        confirmed=confirm_storage_risk,
    )
    deletions = prepare_purge_deletions(
        session, [job], confirm_storage_risk=confirm_storage_risk
    )
    require_destructive_maintenance_safe(session)
    session.delete(job)
    enqueue_purge_deletions(session, deletions)
