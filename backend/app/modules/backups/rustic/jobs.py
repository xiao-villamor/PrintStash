"""Transactional snapshot outcomes, cancellation and restart reconciliation."""

import json
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import JobKind, LaneName
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.work import ActiveJobExists
from app.modules.work.contracts import (
    JobContext,
    JobDefinition,
    JobOutcome,
    RetryPolicy,
    Step,
)
from app.modules.work.sources import ScheduleSource
from app.runtime.maintenance import exclusive_backup_operation

from . import bindings, catalog, commands, operations, recovery
from .cli import RusticError


class BackupBusy(Exception):
    pass


def _abort(
    session: Session, task: RusticTask, state: SnapshotState, reason: str
) -> None:
    if task.state not in commands.ACTIVE:
        return
    task.state = state
    task.error_code = reason
    row = session.get(RusticRepository, task.repository_id)
    if row and row.latest_job_id == task.id:
        row.error_code = reason
        if row.state == RepositoryState.PENDING:
            _close(row)
    if task.action == SnapshotAction.CREATE:
        for copy in _copies(session, task):
            copy.state = SnapshotState.CANCELLED
            copy.error_code = "rustic_primary_failed"


def _close(row: RusticRepository) -> None:
    if row.rustic_id is None:
        row.state = RepositoryState.FAILED
    else:
        row.state = RepositoryState.LOCKED
        row.password_secret = None


def _copies(session: Session, task: RusticTask) -> list[RusticTask]:
    return list(
        session.exec(
            select(RusticTask).where(
                RusticTask.run_id == task.run_id,
                RusticTask.action == SnapshotAction.COPY,
                RusticTask.state == SnapshotState.QUEUED,
            )
        )
    )


def pause_restored_jobs(session: Session) -> None:
    for task in session.exec(
        select(RusticTask).where(col(RusticTask.state).in_(commands.ACTIVE))
    ).all():
        _abort(session, task, SnapshotState.CANCELLED, "rustic_restored")


def _settle(session: Session, subject: str, reason: str | None = None) -> None:
    row = session.get(RusticRepository, subject.removeprefix("snapshot/"))
    if row and row.latest_job_id:
        task = session.get(RusticTask, row.latest_job_id)
        if task:
            if reason is None:
                _abort(session, task, SnapshotState.CANCELLED, "rustic_cancelled")
            else:
                _abort(session, task, SnapshotState.FAILED, "rustic_interrupted")


def _result(task: RusticTask) -> dict:
    if task.action in commands.RETENTION and task.retention_json:
        return json.loads(task.retention_json)
    return {
        "repository_id": task.repository_id,
        "snapshot_id": task.snapshot_id,
        "export_id": task.export_id,
        "run_id": task.run_id,
    }


def _record_recovery(session: Session, entry: RusticSnapshot) -> None:
    task = session.get(RusticTask, entry.backup_id, with_for_update=True)
    if task is None or task.state not in (
        SnapshotState.CANCELLED,
        SnapshotState.FAILED,
    ):
        raise RusticError("rustic_catalog_conflict")
    task.snapshot_id = entry.snapshot_id
    task.state = SnapshotState.COMPLETED
    task.error_code = None
    previous = session.get(RusticSnapshot, (entry.repository_id, entry.snapshot_id))
    if previous:
        previous.verified_at = entry.verified_at
    for copy in session.exec(
        select(RusticTask).where(
            RusticTask.run_id == task.run_id,
            RusticTask.action == SnapshotAction.COPY,
            RusticTask.state == SnapshotState.CANCELLED,
            RusticTask.error_code == "rustic_primary_failed",
        )
    ):
        copy.source_snapshot_id = entry.snapshot_id
        copy.manifest_sha256 = entry.manifest_sha256
        copy.error_code = "rustic_interrupted"


def _complete(job_id: str, result: operations.Result) -> dict:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        task = session.get(RusticTask, job_id, with_for_update=True)
        if task is None or task.state not in commands.ACTIVE:
            raise RusticError("rustic_cancelled")
        row = commands.repository(session, task.repository_id, lock=True)
        if row.target != task.target or row.revision != task.revision:
            raise RusticError("rustic_target_changed")
        if row.state == RepositoryState.PENDING:
            row.state = RepositoryState.READY
            if row.rustic_id is None:
                row.rustic_id = result.identity
            else:
                row.revision += 1
            row.enabled = task.action == SnapshotAction.INITIALIZE
        if row.rustic_id != result.identity:
            raise RusticError("rustic_repository_changed")
        if result.published:
            entry = result.published
            task.snapshot_id = entry.snapshot_id
            task.manifest_sha256 = entry.manifest_sha256
            if result.verified_at:
                previous = session.get(RusticSnapshot, (row.id, entry.snapshot_id))
                if previous:
                    previous.verified_at = result.verified_at
                entry.verified_at = result.verified_at
        for recovered in result.reconciled:
            _record_recovery(session, recovered)
        if result.entries is not None:
            catalog.replace(session, row.id, result.entries)
        if task.action == SnapshotAction.CHECK:
            row.checked_at = utcnow()
        if result.maintenance is not None:
            task.retention_json = json.dumps(result.maintenance)
        task.export_id = result.export_id
        task.state = SnapshotState.COMPLETED
        if task.action == SnapshotAction.CREATE:
            for copy in _copies(session, task):
                replica = commands.repository(session, copy.repository_id, lock=True)
                copy.source_snapshot_id = task.snapshot_id
                copy.manifest_sha256 = task.manifest_sha256
                commands.submit(session, replica, copy, None)
        receipt = _result(task)
        session.commit()
        return receipt


@exclusive_backup_operation
def _execute(ctx: JobContext) -> dict:
    with get_session_factory().scoped_session() as session:
        task = session.get(RusticTask, ctx.job_id)
        if task is None:
            raise RusticError("rustic_task_missing")
        if task.state == SnapshotState.COMPLETED:
            return _result(task)
        if task.state not in commands.ACTIVE:
            raise RusticError("rustic_cancelled")
        row = commands.repository(session, task.repository_id)
        repo = bindings.resolve(session, row)
    recovery.expire_exports()
    result = operations.perform(ctx, task, row, repo)
    return _complete(task.id, result)


def _run(ctx: JobContext) -> None:
    try:
        receipt = _execute(ctx)
    except RusticError as exc:
        if exc.code in {
            "rustic_listing_failed",
            "rustic_manifest_unavailable",
            "rustic_repository_unavailable",
            "rustic_timeout",
            "rustic_backup_failed",
        }:
            with get_session_factory().scoped_session() as session:
                task = session.get(RusticTask, ctx.job_id)
                if task and task.action in (SnapshotAction.CREATE, SnapshotAction.COPY):
                    raise BackupBusy from exc
        reason = exc.code
    except OperationError as exc:
        if exc.kind == ErrorKind.BUSY:
            raise BackupBusy from exc
        reason = exc.code
    except OperationalError as exc:
        raise BackupBusy from exc
    except IntegrityError:
        reason = "rustic_repository_conflict"
    else:
        ctx.nudge(JobKind.BACKUPS_SNAPSHOT)
        ctx.update(result=receipt, succeeded=1)
        return
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        task = session.get(RusticTask, ctx.job_id, with_for_update=True)
        if task:
            _abort(session, task, SnapshotState.FAILED, reason)
            session.commit()
    ctx.finish(JobOutcome.FAILED, error=reason)


def _cron(session: Session) -> str | None:
    enabled = session.exec(
        select(RusticRepository.id).where(col(RusticRepository.automatic)).limit(1)
    ).first()
    return "* * * * *" if enabled else "0 * * * *"


def _due(session: Session, key: str, now: datetime) -> bool:
    begin_write(session, immediate=True)
    row = commands.repository(session, key, lock=True)
    if not row.automatic or not row.enabled or commands.is_busy(session, key):
        return False
    if row.time_utc <= now.strftime("%H:%M") and (
        row.last_attempt_at is None or row.last_attempt_at.date() < now.date()
    ):
        commands.queue(session, row, SnapshotAction.CREATE, None, scheduled_at=now)
        return True
    latest = session.exec(
        select(RusticTask.created_at)
        .where(
            RusticTask.repository_id == key, RusticTask.action == SnapshotAction.CHECK
        )
        .order_by(col(RusticTask.created_at).desc())
        .limit(1)
    ).first()
    if row.last_attempt_at and (latest is None or latest < now - timedelta(days=7)):
        commands.queue(session, row, SnapshotAction.CHECK, None)
        return True
    return False


def _tick(ctx: JobContext) -> None:
    now = utcnow()
    if now.minute == 0:
        recovery.expire_exports()
    with get_session_factory().scoped_session() as session:
        keys = session.exec(
            select(RusticRepository.id).where(col(RusticRepository.automatic))
        ).all()
    for key in keys:
        with get_session_factory().scoped_session() as session:
            try:
                if _due(session, key, now):
                    session.commit()
                    ctx.nudge(JobKind.BACKUPS_SNAPSHOT)
            except OperationError, ActiveJobExists:
                session.rollback()


def definitions() -> list[JobDefinition]:
    return [
        JobDefinition(
            name=JobKind.BACKUPS_SNAPSHOT,
            lane=LaneName.MAINTENANCE,
            steps=(
                Step(
                    "backups.snapshot.execute",
                    _run,
                    RetryPolicy(
                        max_attempts=5,
                        interval_seconds=15,
                        backoff_rate=1,
                        retry_on=(BackupBusy,),
                    ),
                ),
            ),
            cancel=_settle,
            on_failure=_settle,
            retry=lambda _session, _subject: False,
            survives_restore=False,
            label="Backup snapshots",
        ),
        JobDefinition(
            name=JobKind.BACKUPS_SNAPSHOT_SCHEDULE,
            lane=LaneName.MAINTENANCE,
            steps=(Step("backups.snapshot_schedule.claim", _tick),),
            source=ScheduleSource(JobKind.BACKUPS_SNAPSHOT_SCHEDULE, _cron),
            retry=lambda _session, _subject: False,
            survives_restore=False,
            label="Scheduled snapshots",
        ),
    ]
