"""What a committed import reports, and how its Job is settled with it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlmodel import select

from app.db.models import File
from app.db.session import SessionFactory
from app.modules.work.contracts import JobContext, JobOutcome


@dataclass(frozen=True)
class CommitOutcome:
    model_id: int
    file_id: int
    created: bool
    deduplicated: bool
    committed_at: datetime
    resumed: bool = False


def resumed_outcome(committed: File) -> CommitOutcome:
    """The outcome of an attempt that finds its Artifact already committed."""
    assert committed.id is not None
    return CommitOutcome(
        model_id=committed.model_id,
        file_id=committed.id,
        created=False,
        deduplicated=False,
        committed_at=committed.uploaded_at,
        resumed=True,
    )


def settle_if_committed(
    job_context: JobContext,
    *,
    original_filename: str,
    session_factory: SessionFactory,
    ingestion_key: str | None = None,
) -> bool:
    """Settle a Job whose Artifact an earlier, killed attempt already committed.

    Asked before the staged bytes are opened: the commit consumed them, so an
    attempt that starts from its input would report a stored file as lost.
    """
    key = ingestion_key or job_context.job_id
    with session_factory.scoped_session() as session:
        committed = session.exec(select(File).where(File.ingestion_key == key)).first()
        if committed is None:
            return False
        outcome = resumed_outcome(committed)
    settle_committed(job_context, outcome, original_filename)
    return True


def settle_committed(
    job_context: JobContext, outcome: CommitOutcome, original_filename: str
) -> None:
    job_context.settle(
        JobOutcome.COMPLETED,
        completion="complete",
        model_id=outcome.model_id,
        file_id=outcome.file_id,
        committed_at=outcome.committed_at,
        processed=1,
        total=1,
        succeeded=1,
        deduplicated=1 if outcome.deduplicated else 0,
        result={
            "created": outcome.created,
            "name": original_filename,
            **({"resumed": True} if outcome.resumed else {}),
            **({"deduplicated": True} if outcome.deduplicated else {}),
        },
    )
