"""The phases of a restore, in the order its journal records them.

Each phase takes the value the one before it returned and gives back its own, so a
restore can only publish files a journal announces, swap a database whose files are
in place, and finish what the live database proves. Only ``restore.restore_backup``
runs them, inside the maintenance window.
"""

from __future__ import annotations

import tarfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import URL

from app.core.config import settings
from app.core.logging import get_logger
from app.db.migrate import run_migrations
from app.modules.backups.backup import (
    archive_format,
    caches,
    catalogue,
    downloads,
    recovery,
    restore_access,
    restore_blobs,
    restore_journal,
    restore_meters,
    restore_queue,
    restore_secrets,
    restore_staging,
    snapshot,
)
from app.modules.backups.backup.contracts import BackupMeta, LostCredential
from app.modules.backups.backup.restore_journal import AppliedBlob, RestoreJournalState
from app.modules.backups.backup.restore_staging import StagedBlob
from app.modules.backups.rustic import bindings, exports
from app.modules.backups.rustic.exports import RecoveryExport
from app.modules.storage.storage_ownership import OwnedStorageObject
from app.runtime.maintenance import RestoreConflictError, restore_in_progress

logger = get_logger(__name__)


class RestoreUnresolvedError(RestoreConflictError):
    """The restore stopped where only a retry or an operator can settle it.

    The live database may already be the restored one, so the files stay and the
    application stays in maintenance.
    """


@dataclass(frozen=True)
class AdmittedRestore:
    """A backup that may be restored now, or whose interrupted restore may go on."""

    backup_id: str
    source: BackupMeta | RecoveryExport
    journal_path: Path


@dataclass(frozen=True)
class FetchedRestore:
    """The archive on local disk, and the room its contents need."""

    admitted: AdmittedRestore
    archive_path: Path
    expanded_bytes: int

    @property
    def cache_path(self) -> Path | None:
        """The archive, when it is only a local copy of a remote backup."""
        source = self.admitted.source
        remote = isinstance(source, BackupMeta) and source.location == "s3"
        return self.archive_path if remote else None


@dataclass(frozen=True)
class StagedRestore:
    """A checked archive, extracted and upgraded in private. Nothing live changed."""

    fetched: FetchedRestore
    database_path: Path
    blobs: list[StagedBlob]
    ledger_path: Path | None
    archive_ownership: OwnedStorageObject | None
    cache_ownership: OwnedStorageObject | None

    @property
    def backup_id(self) -> str:
        return self.fetched.admitted.backup_id

    @property
    def journal_path(self) -> Path:
        return self.fetched.admitted.journal_path


@dataclass(frozen=True)
class JournaledRestore:
    """A staged restore whose journal is on disk and agrees with the live vault."""

    staged: StagedRestore
    journal: RestoreJournalState


@dataclass(frozen=True)
class PublishedRestore:
    """A restore with every file in the vault, and which of them it created."""

    journaled: JournaledRestore
    applied: list[AppliedBlob]
    created: list[AppliedBlob]


@dataclass(frozen=True)
class SwappedRestore:
    """A restore whose database is the live one, as its journal acknowledges."""

    staged: StagedRestore
    journal: RestoreJournalState


@dataclass(frozen=True)
class FinishedRestore:
    """A restore with nothing left to recover."""

    backup_id: str
    restored_files: int
    lost_credentials: list[LostCredential]


def admit_restore(backup_id: str, *, source_ref: str | None) -> AdmittedRestore:
    """Resolve the backup to restore, or refuse before anything can change.

    While a restore is unresolved, only that same backup may enter, from the vault
    and the archive its journal names. The vault is checked before discovery or
    download: a changed remote endpoint must never resume a journal against the same
    keys on a different provider. The archive is checked before an audit row is
    written: a same-id archive from another provider or prefix must not enter at all.
    """
    snapshot.require_database_backup_support(restore=True)
    journal_path = settings.backup_dir / f".restore-{backup_id}.journal"
    resumable: RestoreJournalState | None = None
    resuming = restore_in_progress()
    if resuming:
        if recovery.unresolved_restore_backup_id() != backup_id:
            raise RestoreConflictError("restore_recovery_required")
        resumable = restore_journal.load_resumable_journal(journal_path)
    source: BackupMeta | RecoveryExport | None = exports.find_restorable(
        backup_id, source_ref=source_ref, resuming=resuming
    ) or catalogue.get_backup(backup_id, source_ref=source_ref)
    if source is None:
        raise FileNotFoundError(f"backup {backup_id} not found")
    if resuming:
        try:
            pending = resumable or restore_journal.load_restore_journal(journal_path)
        except Exception as exc:
            raise RestoreConflictError("restore_journal_invalid") from exc
        if not pending.restores_archive(source.archive_sha256):
            raise RestoreConflictError("restore_journal_mismatch")
    return AdmittedRestore(backup_id, source, journal_path)


def fetch_archive(admitted: AdmittedRestore) -> FetchedRestore:
    """Bring the archive to local disk and measure what it expands to."""
    source = admitted.source
    archive_path = (
        exports.require_unchanged(source)
        if isinstance(source, RecoveryExport)
        else downloads.download_backup_to_local(source)
    )
    with tarfile.open(archive_path, "r:gz") as archive:
        expanded_bytes = sum(member.size for member in archive)
    return FetchedRestore(admitted, archive_path, expanded_bytes)


def stage_restore(fetched: FetchedRestore, staging_dir: Path) -> StagedRestore:
    """Extract, check and upgrade the archive inside ``staging_dir``.

    The archive's ownership is read again after extraction, to detect a replacement
    or a change in place before any live file or row moves. The receipt that is kept
    is the authoritative remote one: the local path is a cache of one source, and must
    never replace that source in the restored ledger. A private export has no ledger
    receipt: its own digest binds it when the journal opens.

    The private database is upgraded here, so an old backup stays restorable and has
    the ownership ledger this restore writes its receipts to.
    """
    from app.modules.analytics.telemetry_archive import require_ledger_destination

    source = fetched.admitted.source
    database_path, blobs, ledger_path = restore_staging.stage_restore_archive(
        fetched.archive_path, staging_dir
    )
    require_ledger_destination(ledger_path)
    archive_ownership = (
        None
        if isinstance(source, RecoveryExport)
        else downloads.require_backup_archive_owned(source)
    )
    cache_ownership = (
        caches.cache_ownership_for_path(fetched.cache_path)
        if fetched.cache_path is not None
        else None
    )
    run_migrations(str(URL.create("sqlite", database=str(database_path))))
    return StagedRestore(
        fetched=fetched,
        database_path=database_path,
        blobs=blobs,
        ledger_path=ledger_path,
        archive_ownership=archive_ownership,
        cache_ownership=cache_ownership,
    )


def open_journal(staged: StagedRestore) -> JournaledRestore | FinishedRestore:
    """Start the journal, or take up the one an interrupted restore left.

    A complete journal can remain when the process died while removing it. The marker
    in the live database is the only proof that the restore finished, so neither its
    files nor its swap are replayed.

    A journal that never announced a swap is not compared with the live database: an
    active marker there would be another restore's.
    """
    journal = _prepare_journal(staged)
    if journal.database_swap_intent:
        _reconcile_with_live_database(staged, journal)
    if journal.complete:
        if restore_journal.marker_is_active(journal) is not True:
            raise RestoreUnresolvedError("restore_database_state_unknown")
        finished = _finished(staged)
        restore_journal.remove_restore_journal(staged.journal_path)
        return finished
    if journal.database_active:
        _require_published_files_unchanged(staged.blobs)
    return JournaledRestore(staged, journal)


def _prepare_journal(staged: StagedRestore) -> RestoreJournalState:
    fetched = staged.fetched
    source = fetched.admitted.source
    archive_sha256 = archive_format.sha256_path(fetched.archive_path)
    if isinstance(source, RecoveryExport) and archive_sha256 != source.archive_sha256:
        raise RestoreConflictError("rustic_export_changed")
    journal = restore_journal.prepare_restore_journal(
        staged.journal_path,
        backup_id=staged.backup_id,
        archive_sha256=archive_sha256,
        blobs=staged.blobs,
    )
    if fetched.cache_path is not None:
        try:
            restore_journal.record_cache_pin(
                staged.journal_path, journal, fetched.cache_path
            )
        except Exception:
            restore_journal.abandon_restore_journal(staged.journal_path, journal)
            raise
    return journal


def _reconcile_with_live_database(
    staged: StagedRestore, journal: RestoreJournalState
) -> None:
    """Settle, for a journal that announced its swap, whether the swap happened.

    The marker in the live database decides, because the process may have died between
    the swap and its acknowledgement. The acknowledgement is then written as its own
    record, so another cut here is still visible to the next retry.
    """
    swapped = restore_journal.marker_is_active(journal)
    if swapped is None or (journal.database_active and not swapped):
        raise RestoreUnresolvedError("restore_database_state_unknown")
    if swapped:
        restore_journal.record_database_active(staged.journal_path, journal)
    if not journal.proves_exactly(staged.blobs):
        raise RestoreUnresolvedError("restore_journal_invalid")


def _require_published_files_unchanged(blobs: list[StagedBlob]) -> None:
    """Refuse to go on over a published file that is missing or changed.

    Once the restored database is live the journal only leads forward: such a file is
    an unresolved change, not permission to publish a replacement.
    """
    changed = [
        blob.key for blob in blobs if not restore_blobs.stored_blob_matches(blob)
    ]
    if changed:
        logger.error(
            "restore refused: %s is missing or changed since the restore published it",
            ", ".join(changed),
        )
        raise RestoreUnresolvedError("restore_destination_changed")


def publish_files(journaled: JournaledRestore) -> PublishedRestore:
    """Put every archived file in the vault, or take back the ones this created."""
    staged = journaled.staged
    try:
        applied, created = restore_blobs.apply_staged_blobs(
            staged.blobs,
            journal_path=staged.journal_path,
            journal_state=journaled.journal,
        )
    except Exception:
        restore_journal.abandon_restore_journal(staged.journal_path, journaled.journal)
        raise
    published = PublishedRestore(journaled, applied, created)
    with _withdrawing_files_on_failure(published):
        if any(not restore_blobs.stored_blob_matches(blob) for blob in staged.blobs):
            raise RestoreConflictError("restore_destination_changed")
    return published


def swap_database(published: PublishedRestore) -> SwappedRestore:
    """Make the staged database the live one: the restore's point of no return.

    The swap comes last, so until it succeeds every file can go back under the
    database that is still current. After it, no failure retracts a file the restored
    database refers to: a retry finishes the journal instead.
    """
    staged = published.journaled.staged
    journal = published.journaled.journal
    if journal.database_active:
        return SwappedRestore(staged, journal)
    with _withdrawing_files_on_failure(published):
        _prepare_database(published)
        restore_journal.record_swap_intent(staged.journal_path, journal)
        _replace_live_database(staged.database_path, journal)
    with _recovering_forward():
        restore_journal.record_database_active(staged.journal_path, journal)
    return SwappedRestore(staged, journal)


def _prepare_database(published: PublishedRestore) -> None:
    """Make the staged database fit this installation and carry the swap's marker.

    The marker is committed before the journal announces the swap: it is the proof,
    across both stores, of which database is live.
    """
    staged = published.journaled.staged
    restore_secrets.forget_unreadable_secrets(staged.database_path)
    restore_blobs.bind_restored_database(
        staged.database_path,
        published.applied,
        archive_ownership=staged.archive_ownership,
        cache_ownership=staged.cache_ownership,
    )
    restore_meters.pause_restored_meters(staged.database_path)
    restore_queue.hold_restored_queue(staged.database_path)
    bindings.pause_restored_repositories(staged.database_path)
    restore_access.close_restored_access(staged.database_path)
    restore_journal.stage_marker_of(published.journaled.journal, staged.database_path)


def _replace_live_database(database_path: Path, journal: RestoreJournalState) -> None:
    """Swap the database in, and believe the marker rather than SQLite's report.

    SQLite's online backup can fail after it replaced the destination. An active
    marker means the swap happened, whatever was reported. An absent one proves the
    old database is still live, so the files can be withdrawn. When the marker cannot
    be read nothing is proved, and keeping the files is the only safe answer.
    """
    failure: Exception | None = None
    try:
        snapshot.restore_database_from_path(database_path)
    except Exception as exc:  # noqa: BLE001 - the marker decides what it means
        failure = exc
    swapped = restore_journal.marker_is_active(journal)
    if swapped is None:
        raise RestoreUnresolvedError("restore_database_state_unknown") from failure
    if not swapped:
        if failure is not None:
            raise failure
        raise RestoreConflictError("restore_database_swap_not_active")


def finish_restore(swapped: SwappedRestore) -> FinishedRestore:
    """Restore the telemetry ledger and retire the journal.

    Both are idempotent, so a retry after the swap repeats them. The maintenance
    window still holds every analytics Job.
    """
    from app.modules.analytics.telemetry_archive import restore_ledger

    staged = swapped.staged
    with _recovering_forward():
        restore_ledger(staged.ledger_path)
        finished = _finished(staged)
        restore_journal.finish_restore_journal(staged.journal_path, swapped.journal)
    return finished


def _finished(staged: StagedRestore) -> FinishedRestore:
    """Report what the live database says, which an earlier attempt may have written."""
    return FinishedRestore(
        backup_id=staged.backup_id,
        restored_files=len(staged.blobs),
        lost_credentials=restore_secrets.reported_losses(),
    )


@contextmanager
def _withdrawing_files_on_failure(published: PublishedRestore) -> Generator[None]:
    """Take back the files this restore created, unless the outcome is unknown."""
    try:
        yield
    except RestoreUnresolvedError:
        raise
    except Exception:
        restore_blobs.rollback_applied_blobs(
            published.created,
            journal_path=published.journaled.staged.journal_path,
        )
        raise


@contextmanager
def _recovering_forward() -> Generator[None]:
    """Turn any failure past the swap into one a retry finishes, never undoes."""
    try:
        yield
    except Exception:  # noqa: BLE001 - the restored database is already live
        raise RestoreUnresolvedError("restore_post_swap_recovery_required") from None
