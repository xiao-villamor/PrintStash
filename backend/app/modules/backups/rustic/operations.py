"""Perform one durable snapshot request without holding a database transaction."""

from dataclasses import dataclass
from datetime import datetime

from sqlmodel import col, select

from app.core.time import utcnow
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
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work.contracts import JobContext

from . import bindings, catalog, commands, recovery
from .cli import Repository, Rustic, RusticError


@dataclass(frozen=True)
class Result:
    identity: str
    entries: list[RusticSnapshot] | None = None
    published: RusticSnapshot | None = None
    verified_at: datetime | None = None
    export_id: str | None = None
    maintenance: dict | None = None
    reconciled: tuple[RusticSnapshot, ...] = ()


def _identity(cli: Rustic, repo: Repository, row: RusticRepository) -> str:
    actual = cli.identity(repo)
    if row.rustic_id is not None and row.rustic_id != actual:
        raise RusticError("rustic_repository_changed")
    return actual


def _publishing(task: RusticTask, digest: str | None = None) -> None:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        record = session.get(RusticTask, task.id, with_for_update=True)
        if record is None or record.state != SnapshotState.QUEUED:
            raise RusticError("rustic_cancelled")
        record.state = SnapshotState.PUBLISHING
        record.manifest_sha256 = digest
        session.commit()


def _published(task: RusticTask, identifier: str) -> None:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        record = session.get(RusticTask, task.id, with_for_update=True)
        if record is None or record.state != SnapshotState.PUBLISHING:
            raise RusticError("rustic_cancelled")
        record.snapshot_id = identifier
        session.commit()


def _reconcile(
    cli: Rustic, repo: Repository, row: RusticRepository, entries: list[RusticSnapshot]
) -> tuple[RusticSnapshot, ...]:
    with get_session_factory().scoped_session() as session:
        interrupted = session.exec(
            select(RusticTask).where(
                RusticTask.repository_id == row.id,
                RusticTask.target == row.target,
                RusticTask.action == SnapshotAction.CREATE,
                col(RusticTask.state).in_(
                    (SnapshotState.FAILED, SnapshotState.CANCELLED)
                ),
                col(RusticTask.manifest_sha256).is_not(None),
            )
        ).all()
    recovered = []
    runs = {e.backup_id for e in entries}
    for task in interrupted:
        if task.run_id not in runs:
            continue
        entry = _primary(entries, task, task.manifest_sha256, task.snapshot_id)
        _verify(cli, repo, entry)
        entry.verified_at = utcnow()
        recovered.append(entry)
    if recovered:
        _identity(cli, repo, row)
    return tuple(recovered)


def _primary(
    entries: list[RusticSnapshot],
    task: RusticTask,
    digest: str | None,
    snapshot_id: str | None,
) -> RusticSnapshot:
    entry = catalog.unique(entries, digest=digest, run_id=task.run_id)
    if (
        entry.original is not None
        or entry.scheduled != task.scheduled
        or (snapshot_id is not None and snapshot_id != entry.snapshot_id)
    ):
        raise RusticError("rustic_catalog_conflict")
    return entry


def _verify(
    cli: Rustic, repo: Repository, entry: RusticSnapshot, *, keep: bool = False
) -> str | None:
    return recovery.prepare_export(
        cli, repo, entry.snapshot_id, entry.manifest_sha256, keep=keep
    )


def _capture(
    ctx: JobContext,
    cli: Rustic,
    repo: Repository,
    row: RusticRepository,
    task: RusticTask,
    identity: str,
) -> Result:
    from .capture import capture

    if not isinstance(get_backend(), LocalStorageBackend):
        raise RusticError("rustic_source_unsupported")
    snapshot_id = task.snapshot_id
    digest = task.manifest_sha256
    if task.state == SnapshotState.QUEUED:
        with capture(
            task.run_id, task.created_at, ctx.cancelled, repository=repo.folder
        ) as sealed:
            digest = sealed.manifest_sha256
            _publishing(task, digest)
            _identity(cli, repo, row)
            snapshot_id = cli.backup(
                repo,
                sealed.path,
                catalog.tags(task.run_id, digest, scheduled=task.scheduled),
            )
            _published(task, snapshot_id)
    entries = catalog.inventory(row.id, cli.snapshots(repo))
    entry = _primary(entries, task, digest, snapshot_id)
    verified = None
    if task.state == SnapshotState.PUBLISHING:
        _verify(cli, repo, entry)
        verified = utcnow()
    else:
        recovery.inspect_manifest(
            cli.manifest(repo, entry.snapshot_id), entry.manifest_sha256
        )
    _identity(cli, repo, row)
    return Result(identity, entries, entry, verified)


def _replicate(
    cli: Rustic, repo: Repository, row: RusticRepository, task: RusticTask
) -> Result:
    if (
        not task.source_id
        or task.source_id != row.primary_id
        or not task.source_snapshot_id
    ):
        raise RusticError("rustic_retry_unavailable")
    with get_session_factory().scoped_session() as session:
        primary = commands.repository(session, task.source_id)
        if not primary.enabled or primary.state != RepositoryState.READY:
            raise RusticError("rustic_primary_unavailable")
        source = bindings.resolve(session, primary)
    _identity(cli, source, primary)
    source_entry = catalog.unique(
        catalog.inventory(primary.id, cli.snapshots(source)),
        snapshot_id=task.source_snapshot_id,
        digest=task.manifest_sha256,
    )
    initialize = task.action == SnapshotAction.INITIALIZE
    if task.state == SnapshotState.QUEUED:
        _verify(cli, source, source_entry)
        if initialize:
            bindings.require_empty(repo)
        else:
            _identity(cli, repo, row)
        _publishing(task, task.manifest_sha256)
        _identity(cli, source, primary)
        cli.copy(source, repo, source_entry.snapshot_id, initialize=initialize)
    identity = _identity(cli, repo, row)
    entries = catalog.inventory(row.id, cli.snapshots(repo))
    entry = catalog.unique(
        entries,
        digest=task.manifest_sha256,
        run_id=source_entry.backup_id,
        original=source_entry.original or source_entry.snapshot_id,
    )
    _verify(cli, repo, entry)
    return Result(identity, entries, entry, utcnow())


def perform(
    ctx: JobContext, task: RusticTask, row: RusticRepository, repo: Repository
) -> Result:

    cli = Rustic(
        cancelled=ctx.cancelled,
        progress=lambda done, total: ctx.update(processed=done, total=total),
    )
    action = task.action
    if task.target != row.target or task.revision != row.revision:
        raise RusticError("rustic_target_changed")
    if action in (SnapshotAction.INITIALIZE, SnapshotAction.OPEN):
        if row.state != RepositoryState.PENDING:
            raise RusticError("rustic_repository_changed")
        if action == SnapshotAction.INITIALIZE:
            if row.primary_id:
                return _replicate(cli, repo, row, task)
            if task.state != SnapshotState.QUEUED:
                raise RusticError("rustic_open_existing_required")
            _publishing(task)
            return Result(bindings.initialize(cli, repo))
        return Result(
            _identity(cli, repo, row), catalog.inventory(row.id, cli.snapshots(repo))
        )
    if row.state != RepositoryState.READY or not row.rustic_id:
        raise RusticError("rustic_repository_not_ready")
    if (
        action in (SnapshotAction.CREATE, SnapshotAction.COPY, *commands.RETENTION)
        and not row.enabled
    ):
        raise RusticError("rustic_read_only")
    identity = _identity(cli, repo, row)
    if action == SnapshotAction.CREATE:
        return _capture(ctx, cli, repo, row, task, identity)
    if action == SnapshotAction.COPY:
        return _replicate(cli, repo, row, task)
    if action == SnapshotAction.CHECK:
        cli.check(repo)
        return Result(identity)
    if action in commands.RETENTION:
        from . import retention

        if action != SnapshotAction.PREVIEW:
            if task.state != SnapshotState.QUEUED:
                raise RusticError("rustic_review_required")
            _publishing(task)
        result = retention.execute(cli, repo, row, task)
        refreshed = (
            catalog.inventory(row.id, cli.snapshots(repo))
            if action == SnapshotAction.FORGET
            else None
        )
        return Result(identity, entries=refreshed, maintenance=result)
    entries = catalog.inventory(row.id, cli.snapshots(repo))
    if action == SnapshotAction.REFRESH:
        return Result(identity, entries, reconciled=_reconcile(cli, repo, row, entries))
    if (
        action not in (SnapshotAction.VERIFY, SnapshotAction.EXPORT)
        or not task.snapshot_id
    ):
        raise RusticError("rustic_snapshot_id_invalid")
    entry = catalog.unique(
        entries, digest=task.manifest_sha256, snapshot_id=task.snapshot_id
    )
    export_id = _verify(cli, repo, entry, keep=action == SnapshotAction.EXPORT)
    return Result(identity, entries, entry, utcnow(), export_id)
