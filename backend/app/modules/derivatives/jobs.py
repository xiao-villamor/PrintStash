"""Job definitions for Artifact derivatives: one per producer group."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, cast

from sqlmodel import Session, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import File, JobKind, LaneName
from app.db.scopes import live
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.work.contracts import (
    DuringAdditions,
    JobContext,
    JobDefinition,
    JobExecution,
    JobOutcome,
    SkipReason,
    Step,
)

from . import policy, previews, producers, records
from .kinds import DerivativeGroup, file_id_of, group
from .preview_source import PreviewSource
from .source import DerivativeSource

if TYPE_CHECKING:
    from app.modules.media.three_mf_preview import ProjectAbsence


class Producer(Protocol):
    def __call__(
        self, file_id: int, *, execution: JobExecution | None = None
    ) -> producers.Outcome: ...


class PreviewProducer(Protocol):
    def __call__(
        self,
        file_id: int,
        *,
        execution: JobExecution | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> producers.Outcome: ...


def _step(
    produce: Producer, derivative_group: DerivativeGroup
) -> Callable[[JobContext], None]:
    def run(ctx: JobContext) -> None:
        try:
            execution = JobExecution(ctx.job_id, ctx.attempt, ctx.execution_epoch)
            if derivative_group.definition is JobKind.DERIVATIVES_PREVIEWS:
                outcome = cast(PreviewProducer, produce)(
                    file_id_of(ctx.subject_key),
                    execution=execution,
                    progress=lambda done, total: ctx.update(
                        processed=done, total=total
                    ),
                )
            else:
                outcome = produce(file_id_of(ctx.subject_key), execution=execution)
        except OperationError as exc:
            if exc.code != SkipReason.DERIVATIVE_GROUP_DISABLED:
                raise
            ctx.finish(
                JobOutcome.CANCELLED,
                error=SkipReason.DERIVATIVE_GROUP_DISABLED,
                retryable=False,
            )
            return
        if derivative_group.definition is JobKind.DERIVATIVES_PREVIEWS:
            ctx.update(result=outcome.as_result())
        else:
            ctx.update(result=outcome.as_result(), processed=1, total=1)

    return run


def _file(session: Session, subject_key: str) -> File | None:
    return session.exec(
        select(File).where(File.id == file_id_of(subject_key), live(File))
    ).first()


def _hooks(derivative_group: DerivativeGroup):
    def cancel(session: Session, subject_key: str) -> None:
        file_row = _file(session, subject_key)
        if file_row is not None:
            if derivative_group.definition is JobKind.DERIVATIVES_MESH:
                from . import preview_publication as publication
                from .mesh_continuations import withdraw_current_job

                withdraw_current_job(session, file_id_of(subject_key))
                # The pass ended before its views: a retry, never a verdict.
                publication.settle_stranded(
                    session,
                    file_id_of(subject_key),
                    ThumbnailFailureReason.WORKER_FAILED.value,
                )
            records.cancel(
                session,
                file_row,
                derivative_group.recipes_for(file_row.file_type),
                now=utcnow(),
            )

    def on_failure(session: Session, subject_key: str, reason: str) -> None:
        # Trashed Artifacts keep their rows; a purged one took them with it.
        file_row = session.get(File, file_id_of(subject_key))
        if file_row is None:
            return
        recipes = derivative_group.recipes_for(file_row.file_type)
        if derivative_group.definition is JobKind.DERIVATIVES_MESH:
            # Views a dead cover pass claimed would otherwise wait out the
            # stale window; as a retry, the batch renders them.
            from . import preview_publication as publication

            publication.settle_stranded(session, file_id_of(subject_key), reason)
        if reason == SkipReason.DERIVATIVE_GROUP_DISABLED:
            # Settle started work without spending attempts on outputs that
            # were never started. Re-enabling the group can discover them.
            records.fail_in_flight(
                session, file_id_of(subject_key), reason, now=utcnow(), kinds=recipes
            )
            return
        records.fail_unfinished(
            session,
            file_row,
            reason,
            now=utcnow(),
            kinds=recipes,
        )

    def retry(session: Session, subject_key: str) -> bool:
        policy.lock_enabled(session, derivative_group.definition)
        file_row = _file(session, subject_key)
        if file_row is None:
            return False
        records.reset(
            session, file_row, derivative_group.recipes_for(file_row.file_type)
        )
        return True

    return cancel, on_failure, retry


def _during_additions(name: JobKind) -> DuringAdditions:
    """How a derivative definition looks for work while Models are being added.

    A viewer mesh is what opening a Model in 3D waits for, and a canonical 3MF
    or a converted project what a download waits for; none of them yields.
    Mesh covers refill from committed Artifacts and accepted Job claims.
    Optional previews still look at a pace. The other groups wait for the last
    addition to settle, which stamps their sources.
    """
    if name in {
        JobKind.DERIVATIVES_VIEWER_STL,
        JobKind.DERIVATIVES_CANONICAL_3MF,
        JobKind.DERIVATIVES_PROJECT_CONVERSION,
        JobKind.DERIVATIVES_MESH,
    }:
        return DuringAdditions.RUNS
    if name is JobKind.DERIVATIVES_PREVIEWS:
        return DuringAdditions.PACED
    return DuringAdditions.WAITS


def _definition(name: JobKind, lane: LaneName, produce: Producer) -> JobDefinition:
    derivative_group = group(name)
    cancel, on_failure, retry = _hooks(derivative_group)
    return JobDefinition(
        name=name,
        lane=lane,
        steps=(Step(f"{name.value}.produce", _step(produce, derivative_group)),),
        source=PreviewSource(derivative_group)
        if name is JobKind.DERIVATIVES_PREVIEWS
        else DerivativeSource(derivative_group),
        cancel=cancel,
        on_failure=on_failure,
        retry=retry,
        completion_nudges={
            JobKind.DERIVATIVES_MESH: (JobKind.DERIVATIVES_PREVIEWS,),
            JobKind.DERIVATIVES_GCODE: (JobKind.DERIVATIVES_PREVIEWS,),
        }.get(name, ()),
        batch_interactive_discovery=name
        in {JobKind.DERIVATIVES_MESH, JobKind.DERIVATIVES_PLATES},
        label=derivative_group.label,
        admission=lambda session: policy.admission(session, name),
        during_additions=_during_additions(name),
    )


def definitions() -> list[JobDefinition]:
    return [
        _definition(
            JobKind.DERIVATIVES_PROJECT_PROFILE,
            LaneName.DERIVE_LIGHT,
            producers.derive_project_profile,
        ),
        _definition(
            JobKind.DERIVATIVES_PREVIEWS, LaneName.DERIVE_NATIVE, previews.derive
        ),
        _definition(
            JobKind.DERIVATIVES_VIEWER_STL,
            LaneName.DERIVE_NATIVE,
            producers.derive_viewer_stl,
        ),
        _definition(
            JobKind.DERIVATIVES_VIEWER_MESH,
            LaneName.DERIVE_NATIVE,
            producers.derive_viewer_mesh,
        ),
        _definition(
            JobKind.DERIVATIVES_CANONICAL_3MF,
            LaneName.DERIVE_NATIVE,
            producers.derive_canonical_3mf,
        ),
        _definition(
            JobKind.DERIVATIVES_PROJECT_CONVERSION,
            LaneName.DERIVE_NATIVE,
            producers.derive_project_conversion,
        ),
        _definition(
            JobKind.DERIVATIVES_MESH, LaneName.DERIVE_NATIVE, producers.derive_mesh
        ),
        _definition(
            JobKind.DERIVATIVES_GCODE, LaneName.DERIVE_LIGHT, producers.derive_gcode
        ),
        _definition(
            JobKind.DERIVATIVES_PLATES, LaneName.DERIVE_LIGHT, producers.derive_plates
        ),
        _definition(
            JobKind.DERIVATIVES_TOOLPATH,
            LaneName.DERIVE_NATIVE,
            producers.derive_toolpath,
        ),
    ]


def nudge_for(session: Session, file_row: File) -> None:
    """After an Artifact commit: nudge every group that applies to it."""
    from app.modules.work import nudge

    from .kinds import groups_for

    controls = policy.resolve(session)
    for derivative_group in groups_for(file_row):
        if controls[derivative_group.definition].enabled:
            nudge(derivative_group.definition, use_interactive_reserve=True)


def nudge_with_commit(
    session: Session, file_row: File, *, project_absence: ProjectAbsence | None = None
) -> None:
    """Inside an Artifact's transaction: nudge its groups as that commits.

    The dirty marks are written with the Artifact, so its derivative sources
    cost the commit no second transaction; a rollback nudges nothing.
    """
    from app.modules.work.submission import nudge_after_commit

    from .kinds import groups_for

    controls = policy.resolve(session)
    if project_absence is not None:
        from .project_metadata import record_initial_absence

        record_initial_absence(session, file_row, project_absence, controls)
    for derivative_group in groups_for(file_row):
        if controls[derivative_group.definition].enabled:
            nudge_after_commit(session, derivative_group.definition)
