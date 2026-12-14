"""Publish the negative evidence shared by both slicer-project readers."""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeState,
    FilePlate,
    Job,
    JobKind,
)
from app.modules.work.jobs import active_job_predicate

from . import policy, records
from .kinds import group, subject_key

SKIP_REASONS = {
    DerivativeKind.PLATES: "no_plate_layout",
    DerivativeKind.PROJECT_PROFILE: "no_project_settings",
}


def mark_absent(
    session: Session, attempt: records.DerivativeAttempt
) -> dict[DerivativeKind, DerivativeState]:
    """Record both absences when the peer has no independent work in flight.

    The first skip fences the Job, generation, Model, source and token, retaining
    the locks until both records commit. Never claim a second running attempt:
    a lost process must leave the other group immediately discoverable.
    """
    now = utcnow()
    records.mark_skipped(session, attempt, SKIP_REASONS[attempt.kind], now=now)
    result = {attempt.kind: DerivativeState.SKIPPED}
    if attempt.kind is DerivativeKind.PLATES:
        peer = JobKind.DERIVATIVES_PROJECT_PROFILE
    else:
        peer = JobKind.DERIVATIVES_PLATES
    if attempt.source.is_external or not policy.resolve(session)[peer].enabled:
        return result
    ((kind, recipe),) = group(peer).recipes_for(attempt.source.file_type).items()
    regenerated = records.regenerations(session, definitions=[peer]).get(kind)
    if regenerated != dict(attempt.other_generations).get(kind):
        return result
    if (
        session.exec(
            select(Job.id)
            .where(
                Job.kind == peer,
                Job.subject_key == subject_key(attempt.file_id),
                active_job_predicate(),
            )
            .limit(1)
        ).first()
        is not None
    ):
        return result
    # Only the plates producer replaces a previous layout. Let it run even
    # when an invalidation removed its derivative row but retained the plates.
    if (
        kind is DerivativeKind.PLATES
        and session.exec(
            select(FilePlate.id).where(FilePlate.file_id == attempt.file_id).limit(1)
        ).first()
        is not None
    ):
        return result
    # A prior row (including cancellation, backoff or another worker's token)
    # always wins. The unique recipe key also covers a concurrent first insert.
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    created = session.execute(
        insert(ArtifactDerivative)
        .values(
            file_id=attempt.file_id,
            kind=kind,
            recipe_version=recipe,
            state=DerivativeState.SKIPPED,
            attempts=1,
            failure_reason=SKIP_REASONS[kind],
            output_json="{}",
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["file_id", "kind", "recipe_version"])
        .returning(col(ArtifactDerivative.id))
    ).scalar_one_or_none()
    if created is not None:
        result[kind] = DerivativeState.SKIPPED
    return result
