"""Restore blob publication and exact-receipt compensation."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    OwnedStorageObject,
)
from app.modules.backups.backup import archive_format, restore_journal
from app.modules.backups.backup.restore_journal import AppliedBlob, RestoreJournalState
from app.modules.backups.backup.restore_staging import StagedBlob
from app.modules.storage.storage_backend.contracts import CreationReceipt
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import provider_ref_for_backend
from app.runtime.maintenance import RestoreConflictError

logger = get_logger(__name__)


def rollback_applied_blobs(applied: list[AppliedBlob], *, journal_path: Path) -> None:
    """Take back what a failed restore created, while the old database is in place.

    Once the journal on disk announces the swap, or cannot be read, this process
    cannot tell which database needs the files. They stay, and so does maintenance,
    until a retry finishes the restore.
    """
    backend = get_backend()
    try:
        state = restore_journal.load_restore_journal(journal_path)
    except RestoreConflictError:
        state = None
    if state is None or state.database_swap_intent:
        logger.error("restore keeps the files it created for a retry")
        return
    for item in reversed(applied):
        try:
            removed = backend.rollback_create(item.receipt)
            if removed:
                restore_journal.record_retraction(
                    journal_path, state, item.key, item.generation
                )
            else:
                logger.error(
                    "restore rollback preserved uncertain storage key %s", item.key
                )
        except Exception:
            logger.exception("restore rollback failed for storage key %s", item.key)


def bind_restored_database(
    database_path: Path,
    applied: list[AppliedBlob],
    *,
    archive_ownership: OwnedStorageObject,
    cache_ownership: OwnedStorageObject | None,
) -> None:
    """Make a staged database describe this installation and the files it now has."""
    _sync_restored_ownership(
        database_path,
        applied,
        archive_ownership=archive_ownership,
        cache_ownership=cache_ownership,
    )
    _sync_restored_storage_identity(database_path)


def _sync_restored_ownership(
    database_path: Path,
    applied: list[AppliedBlob],
    *,
    archive_ownership: OwnedStorageObject,
    cache_ownership: OwnedStorageObject | None = None,
) -> None:
    """Replace archived fingerprints with proof from this restore operation."""
    with closing(sqlite3.connect(database_path)) as connection, connection:
        for item in applied:
            receipt = item.receipt
            current_provider_ref = provider_ref_for_backend(
                get_backend(), namespace=receipt.namespace
            )
            existing = connection.execute(
                """
                SELECT object_kind FROM owned_storage_objects
                WHERE backend = ? AND namespace = ? AND key = ?
                  AND provider_ref = ? AND state != 'retiring' LIMIT 1
                """,
                (receipt.backend, receipt.namespace, item.key, current_provider_ref),
            ).fetchone()
            object_kind = str(existing[0]) if existing else "restored"
            # Archived inode/ETag values prove an old object, not the one just
            # created. Replace them with this operation's current receipt.
            connection.execute(
                """
                UPDATE owned_storage_objects SET state = 'retiring', next_recovery_at = NULL
                WHERE backend = ? AND namespace = ? AND key = ?
                  AND provider_ref = ?
                """,
                (receipt.backend, receipt.namespace, item.key, current_provider_ref),
            )
            connection.execute(
                """
                INSERT INTO owned_storage_objects (
                    backend, namespace, key, provider_ref, object_kind, state, token,
                    size_bytes, sha256, etag, version_id, device, inode, ctime_ns,
                    committed_at, created_at, publication_generation
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt.backend,
                    receipt.namespace,
                    receipt.key,
                    provider_ref_for_backend(
                        get_backend(), namespace=receipt.namespace
                    ),
                    object_kind,
                    "committed",
                    receipt.token,
                    receipt.size,
                    item.sha256,
                    receipt.etag,
                    receipt.version_id,
                    receipt.device,
                    receipt.inode,
                    receipt.ctime_ns,
                    utcnow().isoformat(sep=" "),
                    utcnow().isoformat(sep=" "),
                    secrets.token_hex(32),
                ),
            )
        connection.execute(
            """
            UPDATE owned_storage_objects SET state = 'retiring', next_recovery_at = NULL
            WHERE backend = ? AND namespace = ? AND key = ?
              AND provider_ref IS ?
            """,
            (
                archive_ownership.backend,
                archive_ownership.namespace,
                archive_ownership.key,
                archive_ownership.provider_ref,
            ),
        )
        connection.execute(
            """
            INSERT INTO owned_storage_objects (
                backend, namespace, key, provider_ref, object_kind, state, token,
                size_bytes, sha256, etag, version_id, device, inode, ctime_ns,
                committed_at, created_at, last_error, publication_generation
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                archive_ownership.backend,
                archive_ownership.namespace,
                archive_ownership.key,
                archive_ownership.provider_ref,
                archive_ownership.object_kind,
                archive_ownership.state.value,
                archive_ownership.token,
                archive_ownership.size_bytes,
                archive_ownership.sha256,
                archive_ownership.etag,
                archive_ownership.version_id,
                archive_ownership.device,
                archive_ownership.inode,
                archive_ownership.ctime_ns,
                archive_ownership.committed_at,
                archive_ownership.created_at,
                archive_ownership.last_error,
                archive_ownership.publication_generation,
            ),
        )
        if cache_ownership is not None:
            # The cache is a rebuildable derivative, but while this restore is
            # unresolved it is still an exact source locator.  Carrying its
            # receipt into the staged DB makes terminal cleanup work after the
            # database swap instead of orphaning the private cache file.
            connection.execute(
                """
                UPDATE owned_storage_objects SET state = 'retiring', next_recovery_at = NULL
                WHERE backend = ? AND namespace = ? AND key = ?
                  AND provider_ref IS ?
                """,
                (
                    cache_ownership.backend,
                    cache_ownership.namespace,
                    cache_ownership.key,
                    cache_ownership.provider_ref,
                ),
            )
            connection.execute(
                """
                INSERT INTO owned_storage_objects (
                    backend, namespace, key, provider_ref, object_kind, state, token,
                    size_bytes, sha256, etag, version_id, device, inode, ctime_ns,
                    committed_at, created_at, last_error, publication_generation
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_ownership.backend,
                    cache_ownership.namespace,
                    cache_ownership.key,
                    cache_ownership.provider_ref,
                    cache_ownership.object_kind,
                    cache_ownership.state.value,
                    cache_ownership.token,
                    cache_ownership.size_bytes,
                    cache_ownership.sha256,
                    cache_ownership.etag,
                    cache_ownership.version_id,
                    cache_ownership.device,
                    cache_ownership.inode,
                    cache_ownership.ctime_ns,
                    cache_ownership.committed_at,
                    cache_ownership.created_at,
                    cache_ownership.last_error,
                    cache_ownership.publication_generation,
                ),
            )
        connection.commit()


def _sync_restored_storage_identity(database_path: Path) -> None:
    """Carry the current installation binding into a restored database.

    v1/v2 databases predate the durable identity column (or contain a NULL
    value).  Swapping one in while the existing mount sentinel retains the
    current identity would otherwise make the next startup classify every
    managed root as a foreign mount.  The target identity is trusted only from
    the already-running, validated installation and is written before the DB
    swap PONR.
    """
    identity = str(getattr(settings, "storage_identity", "") or "").strip()
    if not identity:
        return
    with closing(sqlite3.connect(database_path)) as connection, connection:
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(system_config)")
        }
        if "storage_identity" not in columns:
            return
        connection.execute(
            "UPDATE system_config SET storage_identity = ? WHERE id = 1",
            (identity,),
        )
        connection.commit()


def apply_staged_blobs(
    blobs: list[StagedBlob],
    rollback_dir: Path,
    *,
    journal_path: Path,
    journal_state: RestoreJournalState,
) -> tuple[list[AppliedBlob], list[AppliedBlob]]:
    """Publish a restore into empty or byte-identical, in-bound destinations.

    Restore used to overwrite every manifest key and then attempt a best-effort
    rollback. A malicious/stale manifest or remapped root could therefore
    clobber unrelated bytes. Conflicting restores now fail before the first
    write. Existing bytes are reused only when their size and SHA-256 match the
    archive, and that adoption is journalled before it can affect ownership.

    A journal that announces the swap takes no more records about files. A retry
    that finds one of them gone writes it again under the record it already has.
    """
    del rollback_dir
    backend = get_backend()
    applied: list[AppliedBlob] = []
    created: list[AppliedBlob] = []
    announced = journal_state.database_swap_intent

    seen: set[str] = set()
    matching_existing: list[StagedBlob] = []
    for blob in blobs:
        archive_format.require_restorable_key(blob.key)
        if blob.key in seen:
            raise RestoreConflictError("restore_duplicate_destination")
        seen.add(blob.key)
        if not backend.exists(blob.key):
            continue
        if blob.key not in journal_state.intents:
            if not stored_blob_matches(blob):
                logger.error(
                    "restore refused: %s exists and differs from the backup", blob.key
                )
                raise RestoreConflictError("restore_destination_exists")
            matching_existing.append(blob)
            continue
        if not journal_state.intends(blob):
            raise RestoreConflictError("restore_destination_exists")
        if not stored_blob_matches(blob):
            raise RestoreConflictError("restore_destination_changed")

    backend.discard_interrupted_creates(
        journal_state.intents.keys() - journal_state.published.keys()
    )

    # Complete collision preflight before recording adoption intent. This
    # keeps a later conflicting key from leaving partial restore evidence.
    for blob in matching_existing:
        restore_journal.record_intent(journal_path, journal_state, blob)

    try:
        for blob in blobs:
            published = journal_state.published.get(blob.key)
            if backend.exists(blob.key):
                receipt = _adopt_restored_blob(blob, published)
                assert blob.key in journal_state.intents
                item = AppliedBlob(
                    key=blob.key,
                    receipt=receipt,
                    sha256=blob.sha256,
                    generation=journal_state.generation_of(blob.key),
                )
                applied.append(item)
                if published is None:
                    restore_journal.record_publication(
                        journal_path, journal_state, item
                    )
                continue

            if published is not None and not announced:
                restore_journal.record_retraction(
                    journal_path,
                    journal_state,
                    blob.key,
                    journal_state.generation_of(blob.key),
                )
            if blob.key not in journal_state.intents:
                restore_journal.record_intent(journal_path, journal_state, blob)
            with blob.path.open("rb") as source:
                receipt = backend.create_stream(source, blob.key)
            if receipt.size != blob.path.stat().st_size:
                raise RuntimeError("restore_blob_size_mismatch")
            if not stored_blob_matches(blob):
                backend.rollback_create(receipt)
                raise RuntimeError("restore_blob_hash_mismatch")
            item = AppliedBlob(
                key=blob.key,
                receipt=receipt,
                sha256=blob.sha256,
                generation=journal_state.generation_of(blob.key),
            )
            applied.append(item)
            created.append(item)
            if not announced:
                restore_journal.record_publication(journal_path, journal_state, item)
    except Exception:
        rollback_applied_blobs(created, journal_path=journal_path)
        raise
    return applied, created


def _sha256_key(key: str) -> str:
    digest = hashlib.sha256()
    for chunk in get_backend().stream_chunks(key):
        digest.update(chunk)
    return digest.hexdigest()


def stored_blob_matches(blob: StagedBlob) -> bool:
    backend = get_backend()
    try:
        return (
            backend.stat_size(blob.key) == blob.size
            and _sha256_key(blob.key) == blob.sha256
        )
    except FileNotFoundError:
        return False


def _adopt_restored_blob(
    blob: StagedBlob, published: dict[str, object] | None
) -> CreationReceipt:
    backend = get_backend()
    if published is not None:
        receipt = restore_journal.published_receipt(published, blob)
        try:
            if backend.creation_matches(receipt):
                return receipt
        except Exception as exc:
            raise RestoreConflictError("restore_destination_changed") from exc
    try:
        return backend.adopt_existing(
            blob.key,
            expected_size=blob.size,
            expected_sha256=blob.sha256,
        )
    except NotImplementedError:
        # Guarded transports deliberately cannot promise a deletable identity.
        # The content hash is nevertheless sufficient to resume without
        # overwriting or deleting the existing object; ownership keeps that SHA.
        return CreationReceipt(
            key=blob.key,
            size=blob.size,
            token=blob.sha256,
            backend=backend.backend_name,
            namespace=blob.namespace,
        )
    except Exception as exc:
        raise RestoreConflictError("restore_destination_changed") from exc
