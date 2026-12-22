"""The background work of a library import.

Owns the Job Definition, its step, and what a cancellation or a retry does to the staged
archive. The step reads the archive from the Job's staging lease, reports each file, and
releases the lease only after the import completed, so a failed import can be retried.
"""

from __future__ import annotations

from pathlib import Path

from app.db.models import JobKind, User
from app.modules.ingestion.library_transfer.library_import import import_archive
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of
from app.modules.work.jobs import jobs as registry


def run_import_job(
    *, job_context: JobContext, archive_path: Path, user_id: int, session_factory
) -> None:
    """Durable job boundary for portable imports; partial progress remains visible."""
    job_context.update(stage="ingesting")

    def report(
        processed: int,
        total: int,
        succeeded: int,
        skipped: int,
        current_item: str | None,
    ) -> None:
        job_context.update(
            processed=processed,
            total=total,
            succeeded=succeeded,
            skipped=skipped,
            current_item=current_item,
        )

    try:
        with session_factory.scoped_session() as session:
            user = session.get(User, user_id)
            if user is None:
                raise ValueError("user_not_found")
            result = import_archive(
                session,
                archive_path,
                user,
                progress=report,
            )
        job_context.finish(
            JobOutcome.COMPLETED,
            completion="complete",
            result=result,
            processed=result["created_files"] + result["skipped_files"],
            total=result["created_files"] + result["skipped_files"],
            succeeded=result["created_files"],
            skipped=result["skipped_files"],
        )
        from app.modules.ingestion.ingestion import release_job_staging

        release_job_staging(job_context)
    except Exception as exc:  # noqa: BLE001 - durable job boundary
        job_context.finish(JobOutcome.FAILED, error=failure_of(exc), retryable=True)


def _import_step(ctx) -> None:
    from app.db.session import get_session_factory
    from app.modules.ingestion import staging_leases

    job_id = ctx.job_id
    with get_session_factory().scoped_session() as session:
        leases = staging_leases.job_leases(session, job_id)
        job = registry.row(session, job_id)
        owner = job.owner_user_id if job is not None else None
    if not leases or owner is None or not Path(leases[0].path).exists():
        ctx.finish(JobOutcome.FAILED, error="staging_expired")
        return
    run_import_job(
        job_context=ctx,
        archive_path=Path(leases[0].path),
        user_id=owner,
        session_factory=get_session_factory(),
    )


def _cancel_import(session, subject_key: str) -> None:
    from app.modules.ingestion import staging_leases

    job_id = subject_key.split("/", 1)[1]
    for lease in staging_leases.job_leases(session, job_id):
        Path(lease.path).unlink(missing_ok=True)
        session.delete(lease)


def _retry_import(session, subject_key: str) -> bool:
    from app.modules.ingestion import staging_leases

    job_id = subject_key.split("/", 1)[1]
    leases = staging_leases.job_leases(session, job_id)
    if not leases or not all(Path(lease.path).exists() for lease in leases):
        return False
    staging_leases.renew_job_lease(session, job_id=job_id)
    return True


def definitions():
    from app.db.models import LaneName
    from app.modules.work.contracts import JobDefinition, Step

    return [
        JobDefinition(
            name=JobKind.INGESTION_LIBRARY_IMPORT,
            lane=LaneName.INGEST,
            steps=(
                Step(f"{JobKind.INGESTION_LIBRARY_IMPORT.value}.run", _import_step),
            ),
            cancel=_cancel_import,
            retry=_retry_import,
            label="Library imports",
            adds_to_library=True,
        )
    ]
