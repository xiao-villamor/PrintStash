"""Restore coordination across maintenance, storage and database phases."""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import asdict
from functools import wraps
from pathlib import Path
from types import TracebackType
from typing import ParamSpec, Self

from sqlalchemy import and_, func, or_
from sqlmodel import col, select

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    Job,
    JobKind,
    JobState,
    StagingLease,
)
from app.db.session import get_session_factory
from app.modules.administration import audit
from app.modules.backups.backup import (
    caches,
    recovery,
    restore_access,
    restore_phases,
)
from app.modules.backups.backup.restore_phases import (
    FinishedRestore,
    RestoreUnresolvedError,
)
from app.modules.backups.backup.restore_staging import RESTORE_STAGING_PREFIX
from app.modules.backups.rustic import exports
from app.modules.backups.rustic.exports import RecoveryExport
from app.modules.ingestion.staging_leases import active_slice_sources
from app.modules.storage import capacity_estimates
from app.modules.storage.capacity import (
    CapacityManager,
    CapacityReservationHandle,
)
from app.modules.work.jobs import active_job_predicate
from app.runtime.maintenance import (
    RestoreConflictError,
    begin_restore_maintenance,
    end_restore_maintenance,
    exclusive_backup_operation,
    guarded_destructive_operation,
)

logger = get_logger(__name__)

_RESTORE_GRACE_PERIOD_S = 2.0

_P = ParamSpec("_P")


def _records_completion(restore: Callable[_P, dict]) -> Callable[_P, dict]:
    """Audit a finished restore, whether it ran now or had finished before a cut.

    The journal is gone by then, so an audit row that cannot be written, on a full disk
    for example, is logged and never turns the finished restore into a failure.
    """

    @wraps(restore)
    def recorded(*args: _P.args, **kwargs: _P.kwargs) -> dict:
        # Captured before any DB swap: the actor/IP behind this restore, for the
        # post-swap "complete" row (the ambient ContextVar survives the swap, but
        # writing it from a session bound to the restored DB is easiest to read).
        restoring_actor_id, restoring_ip = audit.current_audit_context()
        outcome = restore(*args, **kwargs)

        logger.info(
            "backup %s restored: %d files",
            outcome["backup_id"],
            outcome["restored_files"],
        )

        # Written against the now-restored database. The pre-restore actor may not
        # exist there (an older/different backup's users table), so validate
        # before trusting the id — a foreign-key violation here must not turn a
        # successful restore into a failure.
        try:
            with get_session_factory().session() as session:
                audit.record(
                    session,
                    action="restore.complete",
                    resource_type="backup",
                    actor_id=restore_access.known_actor(session, restoring_actor_id),
                    ip=restoring_ip,
                    diff=outcome,
                )
        except Exception:  # noqa: BLE001 - reported in the log instead
            logger.exception(
                "restore of %s finished without its audit row", outcome["backup_id"]
            )
        return outcome

    return recorded


class _RestoreWindow:
    """The maintenance a restore runs in, and what it must give back at the end.

    Maintenance ends only when no journal is left to recover. A restore whose outcome
    is unknown also keeps its reserved space and its cached archive for the retry.
    """

    def __init__(self, backup_id: str) -> None:
        self._backup_id = backup_id
        self._claim: CapacityReservationHandle | None = None
        self._cache_path: Path | None = None
        self._unresolved = False

    def __enter__(self) -> Self:
        """Stop the application's writes, or audit that they did not drain in time."""
        try:
            begin_restore_maintenance()
        except RestoreConflictError:
            _audit(self._backup_id, "restore.failed", reason="writes_active")
            raise
        return self

    def reserve(self, expanded_bytes: int) -> None:
        self._claim = CapacityManager(get_session_factory()).reserve(
            f"restore:{self._backup_id}",
            capacity_estimates.backup_restore(expanded_bytes),
        )

    def discard_when_settled(self, cache_path: Path | None) -> None:
        self._cache_path = cache_path

    @contextmanager
    def watching_the_outcome(self) -> Generator[None]:
        """Remember an unknown outcome, even if cleaning up after it fails too."""
        try:
            yield
        except RestoreUnresolvedError:
            self._unresolved = True
            raise

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        settled = not self._unresolved and not recovery.restore_journal_pending()
        try:
            if self._claim is not None and not self._unresolved:
                self._claim.release()
            if settled and self._cache_path is not None:
                caches.cleanup_backup_cache(self._cache_path)
        except Exception:
            logger.exception("restore left space reserved or a cached archive behind")
        if settled:
            end_restore_maintenance()
        else:
            logger.critical(
                "restore outcome is unknown; leaving the application in maintenance mode",
                extra={"backup_id": self._backup_id},
            )


def _audit(backup_id: str, action: str, **facts: str | int) -> None:
    with get_session_factory().session() as session:
        audit.record(
            session,
            action=action,
            resource_type="backup",
            diff={"backup_id": backup_id, **facts},
        )


@contextmanager
def _auditing_failure(backup_id: str) -> Generator[None]:
    """Audit a restore that failed; an unwritable row never hides the failure."""
    try:
        yield
    except Exception:
        try:
            _audit(backup_id, "restore.failed", reason="restore_error")
        except Exception:
            logger.exception(
                "restore %s failed and audit recording also failed", backup_id
            )
        raise


def _require_no_unfinished_upload(backup_id: str) -> None:
    """Refuse while staged bytes still belong to an upload a restore would lose.

    Job steps are admitted mutations, so the maintenance fence already drained every
    running step in every process, and a Job waiting on it does nothing.

    A completed ZIP inspection keeps its archive for an optional file selection. It is
    idle review state, not an unfinished upload: an inspection in the restored
    snapshot can still hand those bytes to a selection Job, and the fence prevents
    that handoff from racing the swap. Slice uploads and temporary meshes are
    disposable after settlement. An active Job still owns its inputs even if
    its lease deadline passed while it was waiting for a worker.
    """
    active_owner = select(Job.id).where(active_job_predicate())
    retained_review = (
        select(Job.id)
        .where(
            Job.id == StagingLease.job_id,
            or_(
                col(Job.kind) == JobKind.SLICING_SLICE,
                and_(
                    col(Job.kind) == JobKind.INGESTION_ARCHIVE_INSPECT,
                    col(Job.state) == JobState.COMPLETED,
                ),
            ),
        )
        .exists()
    )
    with get_session_factory().scoped_session() as session:
        claimed = active_slice_sources(session)
        active = session.exec(
            select(func.count())
            .select_from(StagingLease)
            .where(
                or_(
                    col(StagingLease.job_id).in_(active_owner),
                    col(StagingLease.id).in_(claimed),
                    and_(
                        col(StagingLease.expires_at) > utcnow(),
                        col(StagingLease.slice_filename).is_(None),
                        ~retained_review,
                    ),
                )
            )
        ).one()
    if active:
        _audit(
            backup_id, "restore.failed", reason="staging_active", staging_leases=active
        )
        raise RestoreConflictError(f"{active} staging lease(s) active")


@exclusive_backup_operation
@guarded_destructive_operation
@_records_completion
def restore_backup(backup_id: str, *, source_ref: str | None = None) -> dict:
    """Restore a backup with staged blobs and SQLite's online backup API.

    Downloads from S3 if the backup is only in cloud storage. A ``source_ref`` may
    instead name a private snapshot export, which is withdrawn once it is restored.
    WARNING: This replaces the current database. Archived files are created or
    reused when byte-identical; conflicting live storage keys are never
    overwritten.

    Sets a process-wide gate so background loops (GC, external scans, printer
    sync) skip their tick instead of racing the restore. Refuses with
    ``RestoreConflictError`` if ingestion work is still running after a short
    grace period, rather than restoring underneath it.
    """
    admitted = restore_phases.admit_restore(backup_id, source_ref=source_ref)
    with _RestoreWindow(backup_id) as window:
        _audit(backup_id, "restore.start")
        time.sleep(_RESTORE_GRACE_PERIOD_S)
        _require_no_unfinished_upload(backup_id)
        with _auditing_failure(backup_id):
            fetched = restore_phases.fetch_archive(admitted)
            window.reserve(fetched.expanded_bytes)
            window.discard_when_settled(fetched.cache_path)
            settings.backup_dir.mkdir(parents=True, exist_ok=True)
            with (
                tempfile.TemporaryDirectory(
                    prefix=RESTORE_STAGING_PREFIX, dir=settings.backup_dir
                ) as staging_dir,
                window.watching_the_outcome(),
            ):
                finished = _run_phases(fetched, Path(staging_dir))
    if isinstance(admitted.source, RecoveryExport):
        exports.release(admitted.source)
    return {
        "backup_id": finished.backup_id,
        "restored_files": finished.restored_files,
        "lost_credentials": [asdict(lost) for lost in finished.lost_credentials],
    }


def _run_phases(
    fetched: restore_phases.FetchedRestore, staging_dir: Path
) -> FinishedRestore:
    staged = restore_phases.stage_restore(fetched, staging_dir)
    opened = restore_phases.open_journal(staged)
    if isinstance(opened, FinishedRestore):
        return opened
    published = restore_phases.publish_files(opened)
    swapped = restore_phases.swap_database(published)
    return restore_phases.finish_restore(swapped)
