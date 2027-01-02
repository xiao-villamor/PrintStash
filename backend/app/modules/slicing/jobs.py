import json
from datetime import datetime
from pathlib import Path

from sqlmodel import Session, col, select

from app.core.cancellation import OperationCancelled
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    JobKind,
    JobState,
    LaneName,
    SliceRequest,
    SliceStage,
    StagingLease,
)
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.ingestion import staging_cleanup, staging_leases
from app.modules.storage import artifact_content
from app.modules.storage.capacity import CapacityManager
from app.modules.work.contracts import (
    JobContext,
    JobDefinition,
    JobOutcome,
    RetryPolicy,
    Step,
    WorkItem,
)
from app.modules.work.jobs import jobs
from app.schemas.slicing import (
    MAX_GCODE_BYTES,
    MAX_PLATE_BYTES,
    MAX_SETTINGS_BYTES,
    SliceOutcome,
    SlicePlan,
)

from . import access, engines, provider, repository, staging

_ERRORS = {
    "slicing_busy",
    "slicing_browser_output",
    "slicing_browser_invalid",
    "slicing_cancelled",
    "slicing_expired",
    "slicing_failed",
    "slicing_incompatible",
    "slicing_import_limit",
    "slicing_import_unsupported",
    "slicing_import_unavailable",
    "slicing_project_review",
    "slicing_invalid_plate",
    "slicing_invalid_source",
    "slicing_layer_mismatch",
    "slicing_needs_support",
    "slicing_profile_changed",
    "slicing_policy_invalid",
    "slicing_registry_invalid",
    "slicing_spool_changed",
    "slicing_stale",
    "slicing_timeout",
    "slicing_unavailable",
    "slicing_unsupported_color",
    "storage_capacity_exceeded",
    "storage_capacity_unavailable",
    "storage_insufficient_space",
}


class _Unavailable(RuntimeError):
    pass


def _lock(session: Session, ctx: JobContext) -> SliceRequest:
    job = jobs.lock_execution(
        session,
        ctx.job_id,
        epoch=ctx.execution_epoch,
        attempt=ctx.attempt,
        states=(JobState.RUNNING,),
    )
    if job is None:
        raise OperationCancelled()
    row = repository.request(session, ctx.subject_key, lock=True)
    if row is None or row.job_id != job.id or row.owner_user_id != job.owner_user_id:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return row


def _prepare(
    ctx: JobContext,
) -> tuple[SlicePlan, artifact_content.ArtifactHandle, dict[str, Path]] | None:
    with get_session_factory().scoped_session() as session:
        row = _lock(session, ctx)
        if row.stage not in repository.ACTIVE:
            return None
        plan = repository.plan_of(row)
        user = access.account(session, row.owner_user_id, row.owner_auth_version)
        source = access.authorize(session, user, plan)
        extras = staging.retain_sources(
            session, user, plan.extras, active_job_id=ctx.job_id
        )
        session.expunge(source)
        row.stage = SliceStage.PREPARING
        session.commit()
    ctx.update(label=SliceStage.PREPARING.value, progress=5)
    return plan, artifact_content.resolve(source), extras


def _progress(ctx: JobContext, stage: SliceStage) -> None:
    progress = {SliceStage.SLICING: 25, SliceStage.CHECKING: 90}[stage]
    with get_session_factory().scoped_session() as session:
        row = _lock(session, ctx)
        if row.stage not in repository.ACTIVE:
            raise OperationCancelled()
        row.stage = stage
        session.commit()
    ctx.update(label=stage.value, progress=progress)


def _complete(
    ctx: JobContext,
    plan: SlicePlan,
    outcome: SliceOutcome,
    item: staging.Incoming | None,
) -> None:
    snapshot = json.dumps(
        outcome.effective_settings, separators=(",", ":"), allow_nan=False
    )
    result = outcome.result.model_dump_json()
    with get_session_factory().scoped_session() as session:
        row = _lock(session, ctx)
        if row.stage not in repository.ACTIVE:
            return
        if repository.plan_of(row) != plan:
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
        user = access.account(session, row.owner_user_id, row.owner_auth_version)
        access.authorize(session, user, plan)
        CapacityManager.serialize_admission(session)
        if item is not None:
            lease = staging.attach(session, ctx.job_id, row.owner_user_id, item)
        else:
            if (
                plan.client_output is None
                or plan.client_output.sha256 != outcome.result.sha256
            ):
                raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
            staging.retained_output(
                session, ctx.job_id, row.owner_user_id, outcome.result.sha256
            )
            lease = staging_leases.renew_job_lease(session, job_id=ctx.job_id)
        staging.retain_sources(
            session, user, plan.extras, lease.expires_at, active_job_id=ctx.job_id
        )
        row.result_json = result
        row.effective_settings_json = snapshot
        row.expires_at = lease.expires_at
        row.stage = SliceStage.COMPLETED
        session.flush()
        if item is not None:
            item.retained = True
        session.commit()


def _verify_browser(
    ctx: JobContext,
    plan: SlicePlan,
    source: Path,
    extras: dict[str, Path],
    directory: Path,
) -> None:
    receipt = plan.client_output
    if receipt is None:
        raise OperationError("slicing_browser_output", kind=ErrorKind.UNPROCESSABLE)
    catalog = engines.catalog(plan.engine.id)
    if catalog.identity != plan.engine or plan.profile not in catalog.profiles:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    model_height = provider.validate_plate(plan, source, extras, directory)
    _progress(ctx, SliceStage.CHECKING)
    with get_session_factory().scoped_session() as session:
        row = _lock(session, ctx)
        staging.retained_output(session, ctx.job_id, row.owner_user_id, receipt.sha256)
        custody = staging_leases.open_job_input(session, ctx.job_id)
    from . import browser_output

    with custody as path:
        outcome = browser_output.inspect(
            path,
            plan,
            receipt.sha256,
            cancelled=ctx.cancelled,
            model_height_mm=model_height,
        )
        if ctx.cancelled():
            raise OperationCancelled()
        _complete(ctx, plan, outcome, None)


def _run(ctx: JobContext) -> None:
    from . import workspace

    inputs = _prepare(ctx)
    if inputs is None:
        return
    plan, handle, extras = inputs
    if plan.engine.execution == "browser":
        with workspace.prepare(
            handle, output_bytes=MAX_PLATE_BYTES if plan.project else 0
        ) as prepared:
            _verify_browser(ctx, plan, prepared.source, extras, prepared.directory)
        return
    with workspace.prepare(
        handle,
        output_bytes=MAX_GCODE_BYTES
        + MAX_SETTINGS_BYTES
        + (MAX_PLATE_BYTES if plan.project else 0),
        preview_bytes=MAX_GCODE_BYTES,
    ) as prepared:
        outcome = provider.slice_plate(
            plan,
            prepared.source,
            extras,
            prepared.directory,
            cancelled=ctx.cancelled,
            progress=lambda stage: _progress(ctx, stage),
        )
        if ctx.cancelled():
            raise OperationCancelled()
        with staging.gcode(
            prepared.directory / "plate.gcode", outcome.result.sha256
        ) as item:
            _complete(ctx, plan, outcome, item)


def _slice(ctx: JobContext) -> None:
    try:
        _run(ctx)
    except OperationError as exc:
        if ctx.cancelled():
            raise OperationCancelled() from exc
        if exc.code == "slicing_unavailable":
            raise _Unavailable(exc.code) from exc
        if exc.code == "slicing_cancelled":
            ctx.finish(JobOutcome.CANCELLED, error=exc.code, retryable=False)
            return
        error = exc.code if exc.code in _ERRORS else "slicing_stale"
        ctx.finish(JobOutcome.FAILED, error=error, retryable=False)
    except staging_leases.StagingCapacityExceeded:
        ctx.finish(JobOutcome.FAILED, error="slicing_busy", retryable=False)
    except artifact_content.ArtifactContentError:
        ctx.finish(JobOutcome.FAILED, error="slicing_invalid_source", retryable=False)
    except OSError, staging_leases.StagingLeaseError:
        ctx.finish(JobOutcome.FAILED, error="slicing_failed", retryable=False)


def _expire_upload(session: Session, row: SliceRequest) -> None:
    """Keep cleanup transactional. The staging owner reclaims exact bytes after commit."""
    if row.job_id is not None:
        for lease in staging_leases.job_leases(session, row.job_id):
            lease.expires_at = utcnow()


def _cancel(session: Session, subject: str) -> None:
    row = repository.request(session, subject, lock=True)
    if row is None:
        return
    if row.stage not in repository.ACTIVE:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    row.stage = SliceStage.CANCELLED
    _expire_upload(session, row)


def _failed(session: Session, subject: str, error: str) -> None:
    row = repository.request(session, subject, lock=True)
    if row is None or row.stage not in repository.ACTIVE:
        return
    _expire_upload(session, row)
    if error in {"slicing_cancelled", "cancelled_by_user"}:
        row.stage = SliceStage.CANCELLED
        return
    row.stage = SliceStage.FAILED
    row.error = error if error in _ERRORS else "slicing_failed"


class ExpirySource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        due = self.next_due(session, now=now)
        if limit > 0 and due is not None and due <= ensure_utc(now):
            return [WorkItem(subject_key="expired")]
        return []

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        first = session.exec(
            select(SliceRequest.expires_at)
            .where(col(SliceRequest.expires_at).is_not(None))
            .order_by(col(SliceRequest.expires_at))
            .limit(1)
        ).first()
        return ensure_utc(first) if first is not None else None


def _expire(ctx: JobContext) -> None:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        rows = session.exec(
            select(SliceRequest)
            .options(repository.defer_snapshot())
            .where(col(SliceRequest.expires_at) <= utcnow())
            .order_by(col(SliceRequest.expires_at))
            .limit(128)
            .with_for_update()
        ).all()
        job_ids = [row.job_id for row in rows if row.job_id is not None]
        leases = session.exec(
            select(StagingLease).where(col(StagingLease.job_id).in_(job_ids))
        ).all()
        for lease in leases:
            staging_cleanup.release_lease(session, lease)
        for row in rows:
            row.stage = SliceStage.EXPIRED
            row.expires_at = None
        session.commit()
    ctx.update(processed=len(rows))


def definitions() -> list[JobDefinition]:
    retry = RetryPolicy(max_attempts=2, retry_on=(_Unavailable,))
    return [
        JobDefinition(
            name=JobKind.SLICING_SLICE,
            lane=LaneName.DERIVE_NATIVE,
            steps=(Step("slicing.slice.run", _slice, retry=retry),),
            cancel=_cancel,
            on_failure=_failed,
            retry=lambda _session, _subject: False,
            label="Slice a plate",
        ),
        JobDefinition(
            name=JobKind.SLICING_CLEANUP,
            lane=LaneName.MAINTENANCE,
            steps=(Step("slicing.cleanup.run", _expire),),
            source=ExpirySource(),
            drain=True,
            label="Expired slicing previews",
        ),
    ]
