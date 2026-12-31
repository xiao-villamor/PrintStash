"""Serialize binding edits and freeze the full destination set at submission."""

from datetime import datetime
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import or_
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import JobKind, StorageConnection, SystemConfig, VaultMigrationRun
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.db.transactions import begin_write
from app.modules.work import service
from app.schemas.snapshots import Enrollment, RepositoryUpdate, Unlock

from . import bindings
from .cli import RusticError

ACTIVE = (SnapshotState.QUEUED, SnapshotState.PUBLISHING)
RETENTION = (SnapshotAction.PREVIEW, SnapshotAction.FORGET, SnapshotAction.PRUNE)


def conflict(code: str) -> OperationError:
    return OperationError(code, kind=ErrorKind.CONFLICT)


def repository(session: Session, key: str, *, lock: bool = False) -> RusticRepository:
    row = session.get(
        RusticRepository, key, with_for_update=lock, populate_existing=lock
    )
    if row is None:
        raise OperationError("rustic_repository_missing", kind=ErrorKind.NOT_FOUND)
    return row


def is_busy(session: Session, key: str) -> bool:
    return (
        session.exec(
            select(RusticTask.id)
            .where(
                or_(
                    col(RusticTask.repository_id) == key,
                    col(RusticTask.source_id) == key,
                ),
                col(RusticTask.state).in_(ACTIVE),
            )
            .limit(1)
        ).first()
        is not None
    )


def claim(session: Session, key: str, revision: int) -> RusticRepository:
    begin_write(session, immediate=True)
    row = repository(session, key, lock=True)
    if row.revision != revision:
        raise conflict("rustic_revision_changed")
    if is_busy(session, key):
        raise conflict("rustic_busy")
    return row


def update(session: Session, key: str, body: RepositoryUpdate) -> RusticRepository:
    row = claim(session, key, body.revision)
    if row.state != RepositoryState.READY or (
        body.automatic and (not body.enabled or row.primary_id)
    ):
        raise conflict("rustic_repository_not_ready")
    if body.enabled:
        bindings.resolve(session, row)
    row.revision += 1
    row.enabled = body.enabled
    row.automatic = body.automatic
    row.time_utc = body.time_utc
    return row


def disconnect(session: Session, key: str, revision: int) -> None:
    row = claim(session, key, revision)
    if session.exec(
        select(RusticRepository.id).where(RusticRepository.primary_id == key).limit(1)
    ).first():
        raise conflict("rustic_has_replicas")
    session.delete(row)


def _new_task(
    row: RusticRepository,
    action: SnapshotAction,
    *,
    parent: RusticTask | None = None,
    scheduled: bool = False,
) -> RusticTask:
    key = uuid4().hex
    return RusticTask(
        id=key,
        run_id=parent.run_id if parent else key,
        repository_id=row.id,
        target=row.target,
        revision=row.revision,
        action=action,
        scheduled=scheduled,
        source_id=row.primary_id if parent else None,
    )


def submit(
    session: Session, row: RusticRepository, task: RusticTask, owner: int | None
) -> str:
    row.latest_job_id = task.id
    row.error_code = None
    session.add(task)
    return service.request(
        session,
        definition=JobKind.BACKUPS_SNAPSHOT,
        subject_key=f"snapshot/{row.id}",
        owner_user_id=owner,
        job_id=task.id,
    )


def _source(task: RusticTask, entry: RusticSnapshot) -> None:
    task.source_id = entry.repository_id
    task.source_snapshot_id = entry.snapshot_id
    task.manifest_sha256 = entry.manifest_sha256
    task.scheduled = entry.scheduled


def _password(secret: SecretStr, *, shortest: int = 1) -> str:
    password = secret.get_secret_value()
    if (
        not password.strip()
        or password.startswith("enc:v1:")
        or not shortest <= len(password) <= 1024
    ):
        raise RusticError("rustic_password_invalid")
    return password


def unlock(session: Session, key: str, body: Unlock, owner: int | None) -> str:
    """Try a missing password on the same record, which stays pinned to its identity."""
    password = _password(body.password)
    row = claim(session, key, body.revision)
    if row.state != RepositoryState.LOCKED or row.rustic_id is None:
        raise conflict("rustic_repository_not_locked")
    row.password_secret = password
    row.state = RepositoryState.PENDING
    bindings.resolve(session, row)
    return submit(session, row, _new_task(row, SnapshotAction.OPEN), owner)


def enroll(session: Session, body: Enrollment, owner: int | None) -> str:
    password = _password(body.password, shortest=12 if body.mode == "create" else 1)
    if body.primary_id and body.mode != "create":
        raise conflict("rustic_replica_requires_create")
    begin_write(session, immediate=True)
    session.get(SystemConfig, 1, with_for_update=True)
    if body.connection_id is not None:
        if (
            session.exec(
                select(VaultMigrationRun.id)
                .where(
                    col(VaultMigrationRun.state).not_in(
                        ("active", "cleaned", "discarded", "complete")
                    )
                )
                .limit(1)
            ).first()
            is not None
        ):
            raise conflict("migration_already_running")
        session.get(StorageConnection, body.connection_id, with_for_update=True)
    row = RusticRepository(
        name=body.name.strip(),
        location=body.location,
        connection_id=body.connection_id,
        primary_id=body.primary_id,
        password_secret=password,
        target="",
    )
    row.target = bindings.target(bindings.resolve(session, row))
    task = _new_task(
        row, SnapshotAction.OPEN if body.mode == "open" else SnapshotAction.INITIALIZE
    )
    if body.primary_id:
        primary = repository(session, body.primary_id, lock=True)
        if (
            primary.primary_id
            or primary.state != RepositoryState.READY
            or not primary.enabled
            or is_busy(session, primary.id)
        ):
            raise conflict("rustic_primary_unavailable")
        entry = session.exec(
            select(RusticSnapshot)
            .where(RusticSnapshot.repository_id == primary.id)
            .order_by(
                col(RusticSnapshot.created_at).desc(),
                col(RusticSnapshot.snapshot_id).desc(),
            )
            .limit(1)
        ).first()
        if entry is None:
            raise conflict("rustic_snapshot_missing")
        _source(task, entry)
    session.add(row)
    session.flush()
    return submit(session, row, task, owner)


def latest_copy(session: Session, replica: str, source: str) -> RusticTask | None:
    return session.exec(
        select(RusticTask)
        .where(
            RusticTask.repository_id == replica,
            RusticTask.source_id == source,
            RusticTask.action == SnapshotAction.COPY,
            col(RusticTask.source_snapshot_id).is_not(None),
        )
        .order_by(col(RusticTask.created_at).desc(), col(RusticTask.id).desc())
        .limit(1)
    ).first()


def _retry(session: Session, row: RusticRepository, task: RusticTask) -> None:
    if not row.primary_id:
        raise conflict("rustic_retry_unavailable")
    source = repository(session, row.primary_id, lock=True)
    if is_busy(session, source.id) or not source.enabled:
        raise conflict("rustic_primary_unavailable")
    last = latest_copy(session, row.id, source.id)
    if (
        last is None
        or last.state not in (SnapshotState.FAILED, SnapshotState.CANCELLED)
        or last.target != row.target
        or not last.source_snapshot_id
    ):
        raise conflict("rustic_retry_unavailable")
    entry = session.get(RusticSnapshot, (source.id, last.source_snapshot_id))
    if entry is None or last.manifest_sha256 != entry.manifest_sha256:
        raise conflict("rustic_snapshot_missing")
    _source(task, entry)


def queue(
    session: Session,
    row: RusticRepository,
    action: SnapshotAction,
    owner: int | None,
    *,
    snapshot_id: str | None = None,
    scheduled_at: datetime | None = None,
    retention_json: str | None = None,
) -> str:
    if row.state != RepositoryState.READY:
        raise conflict("rustic_repository_not_ready")
    if (
        action in (SnapshotAction.CREATE, SnapshotAction.COPY, *RETENTION)
        and not row.enabled
    ):
        raise conflict("rustic_read_only")
    if (action in (SnapshotAction.VERIFY, SnapshotAction.EXPORT)) != (
        snapshot_id is not None
    ):
        raise OperationError("rustic_snapshot_id_invalid")
    task = _new_task(row, action, scheduled=scheduled_at is not None)
    if snapshot_id:
        entry = session.get(RusticSnapshot, (row.id, snapshot_id))
        if entry is None:
            raise conflict("rustic_snapshot_missing")
        task.snapshot_id = entry.snapshot_id
        task.manifest_sha256 = entry.manifest_sha256
    if action == SnapshotAction.CREATE:
        if row.primary_id:
            raise conflict("rustic_replica_read_only")
        if scheduled_at:
            row.last_attempt_at = scheduled_at
        for replica in session.exec(
            select(RusticRepository)
            .where(RusticRepository.primary_id == row.id, col(RusticRepository.enabled))
            .order_by(RusticRepository.id)
            .with_for_update()
        ).all():
            if is_busy(session, replica.id):
                raise conflict("rustic_busy")
            session.add(
                _new_task(
                    replica, SnapshotAction.COPY, parent=task, scheduled=task.scheduled
                )
            )
    if action == SnapshotAction.COPY:
        _retry(session, row, task)
    if action in RETENTION:
        task.retention_json = retention_json
    return submit(session, row, task, owner)
