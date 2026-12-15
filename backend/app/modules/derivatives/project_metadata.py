"""Publish the negative evidence shared by both slicer-project readers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeState,
    File,
    FilePlate,
    FileType,
    Job,
    JobKind,
)
from app.modules.work.jobs import active_job_predicate

from . import policy, records
from .kinds import group, subject_key

if TYPE_CHECKING:
    from app.modules.media.three_mf_preview import ProjectAbsence


SKIP_REASONS = {
    DerivativeKind.PLATES: "no_plate_layout",
    DerivativeKind.PROJECT_PROFILE: "no_project_settings",
}


def record_initial_absence(
    session: Session,
    file: File,
    proof: ProjectAbsence,
    controls: dict[JobKind, policy.GroupPolicy],
) -> None:
    """Set initial state only for a newly inserted, uncommitted vault Artifact.

    No reader could have claimed the new File. Its authorized import transaction
    owns these rows and rolls them back with the File. Keep the inspection time
    so a later regeneration remains due, even if it raced the Artifact commit.
    """
    if (
        file.file_type is not FileType.THREE_MF
        or file.is_external
        or file.sha256 != proof.sha256
    ):
        return
    assert file.id is not None
    for definition in (JobKind.DERIVATIVES_PLATES, JobKind.DERIVATIVES_PROJECT_PROFILE):
        producer = group(definition)
        if not controls[definition].enabled or not producer.applies_to(file):
            continue
        ((kind, recipe),) = producer.recipes_for(file.file_type).items()
        session.add(
            ArtifactDerivative(
                file_id=file.id,
                kind=kind,
                recipe_version=recipe,
                state=DerivativeState.SKIPPED,
                attempts=1,
                failure_reason=SKIP_REASONS[kind],
                created_at=proof.observed_at,
                updated_at=proof.observed_at,
            )
        )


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
