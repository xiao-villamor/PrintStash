"""Background work and actionable failures for administrators."""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, and_, false, func, or_
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    DerivativeState,
    File,
    Job,
    JobKind,
    JobState,
    Model,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.derivatives import kinds, policy
from app.modules.work import catalog as catalog_module
from app.modules.work import executors
from app.modules.work.jobs import NEWEST_FIRST, DefinitionActivity, jobs, status_of
from app.modules.work.staging_views import attach_summaries
from app.schemas.jobs import (
    DefinitionRead,
    ExecutorRead,
    FailedFile,
    FailedOperation,
    LaneRead,
    WorkFailure,
    WorkFailureArtifact,
    WorkOverview,
)

FAILED_FILE_LIMIT = 50


def failed_jobs(
    *, limit: int = 50, excluded_kinds: Sequence[JobKind] = ()
) -> list[WorkFailure]:
    with get_session_factory().scoped_session() as session:
        query = (
            select(Job)
            .where(Job.state == JobState.FAILED, col(Job.kind).not_in(excluded_kinds))
            .order_by(*NEWEST_FIRST)
            .limit(limit)
        )
        rows = session.exec(query).all()
        statuses = [status_of(row) for row in rows]
        attach_summaries(
            session,
            statuses,
            select(Job.id).where(col(Job.id).in_([row.id for row in rows])),
        )
        targets: dict[str, int] = {}
        for row in rows:
            if not kinds.is_derivative(row.kind):
                continue
            try:
                targets[row.id] = kinds.file_id_of(row.subject_key)
            except ValueError:
                continue
        artifacts = (
            {
                file_id: WorkFailureArtifact(
                    model_id=model_id, model_name=model_name, filename=filename
                )
                for file_id, model_id, model_name, filename in session.exec(
                    select(File.id, File.model_id, Model.name, File.original_filename)
                    .join(Model, col(Model.id) == col(File.model_id))
                    .where(
                        live(File),
                        live(Model),
                        col(File.id).in_(set(targets.values())),
                    )
                )
            }
            if targets
            else {}
        )
        return [
            WorkFailure(
                **status.model_dump(),
                artifact=artifacts.get(file_id)
                if (file_id := targets.get(status.job_id)) is not None
                else None,
            )
            for status in statuses
        ]


def _failed_files(
    session: Session, failing: Sequence[ColumnElement[bool]]
) -> list[FailedFile]:
    """The newest files with a failed output, each with every output it misses."""
    files = (
        select(col(File.id))
        .join(ArtifactDerivative, col(ArtifactDerivative.file_id) == col(File.id))
        .join(Model, col(Model.id) == col(File.model_id))
        .where(*failing)
        .distinct()
        .order_by(col(File.id).desc())
        .limit(FAILED_FILE_LIMIT)
        .subquery()
    )
    details: dict[int, FailedFile] = {}
    for file, model_name, output in session.exec(
        select(File, col(Model.name), ArtifactDerivative)
        .join(Model, col(Model.id) == col(File.model_id))
        .join(ArtifactDerivative, col(ArtifactDerivative.file_id) == col(File.id))
        .where(col(File.id).in_(select(files.c.id)), *failing)
        .order_by(col(File.id).desc(), col(ArtifactDerivative.kind))
    ).all():
        file_id = stored_id(file)
        detail = details.setdefault(
            file_id,
            FailedFile(
                file_id=file_id,
                model_id=file.model_id,
                model_name=model_name,
                filename=file.original_filename,
                operations=[],
            ),
        )
        detail.operations.append(
            FailedOperation(kind=output.kind, reason=output.failure_reason)
        )
    return list(details.values())


def overview(*, now: datetime | None = None) -> WorkOverview:
    now = now or utcnow()
    catalog = catalog_module.get_catalog()
    engine = catalog_module.get_engine()
    defaults = catalog_module.default_lanes()
    lanes: list[LaneRead] = []
    for name, lane in sorted(catalog.lanes.items()):
        depth = engine.lane_depth(name)
        lanes.append(
            LaneRead(
                name=name,
                concurrency=lane.concurrency,
                default_concurrency=defaults[name].concurrency,
                overridden=lane.concurrency != defaults[name].concurrency,
                scope=lane.scope,
                partitioned=lane.partitioned,
                queued=depth.queued,
                running=depth.running,
            )
        )
    activity = jobs.activity_by_definition()
    definitions: list[DefinitionRead] = []
    with get_session_factory().scoped_session() as session:
        controls = policy.resolve(session)
        disabled = [d for d, control in controls.items() if not control.enabled]
        for name, definition in sorted(catalog.definitions.items()):
            item = activity.get(name, DefinitionActivity())
            per_state = item.counts
            next_due = (
                definition.source.next_due(session, now=now)
                if definition.source is not None
                else None
            )
            definitions.append(
                DefinitionRead(
                    name=name,
                    enabled=controls[name].enabled if name in controls else True,
                    default_enabled=controls[name].default_enabled
                    if name in controls
                    else True,
                    overridden=controls[name].overridden if name in controls else False,
                    label=definition.label,
                    lane=definition.lane,
                    queued=per_state.get(JobState.QUEUED, 0),
                    running=per_state.get(JobState.RUNNING, 0),
                    interrupted=per_state.get(JobState.INTERRUPTED, 0),
                    failed=0 if name in disabled else per_state.get(JobState.FAILED, 0),
                    completed=per_state.get(JobState.COMPLETED, 0),
                    derivative_kinds=list(kinds.group(name).kinds)
                    if kinds.is_derivative(name)
                    else [],
                    next_due_at=next_due,
                    last_finished_at=item.last_finished_at,
                )
            )
        failing = (
            or_(
                false(),
                *(
                    and_(g.applies(), col(ArtifactDerivative.kind).in_(g.kinds))
                    for g in kinds.GROUPS
                    if controls[g.definition].enabled
                ),
            ),
            live(File),
            live(Model),
            col(ArtifactDerivative.state) == DerivativeState.FAILED,
        )
        failed_derivatives, failed_files = session.exec(
            select(
                func.count(col(ArtifactDerivative.id)),
                func.count(func.distinct(col(ArtifactDerivative.file_id))),
            )
            .join(File, col(File.id) == col(ArtifactDerivative.file_id))
            .join(Model, col(Model.id) == col(File.model_id))
            .where(*failing)
        ).one()
        failed_file_details = _failed_files(session, failing)
    executors_read = [
        ExecutorRead(
            executor_id=row.executor_id,
            role=row.role,
            hostname=row.hostname,
            app_version=row.app_version,
            lanes=executors.lanes_of(row),
            started_at=row.started_at,
            heartbeat_at=row.heartbeat_at,
            stale=executors.is_stale(row, now=now),
        )
        for row in executors.all_executors()
    ]
    return WorkOverview(
        lanes=lanes,
        definitions=definitions,
        executors=executors_read,
        failed_jobs=failed_jobs(limit=50, excluded_kinds=disabled),
        failed_derivatives=failed_derivatives,
        failed_files=failed_files,
        failed_file_details=failed_file_details,
    )
