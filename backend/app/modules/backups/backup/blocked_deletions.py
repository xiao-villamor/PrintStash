"""Backup deletions an earlier release stopped by mistake, and their retry.

0.15.0 to 0.17.1 could compare a pending backup deletion with the Vault's own
storage and block it as ``storage_backend_mismatch`` without asking the backup
destination. The label proves nothing about the copy: a deletion the destination
would have refused carries it too. Each retry therefore proves the retired
version and its destination again, then uses the ordinary backup deletion.

Two destinations can name one physical copy. ``provider_ref``, namespace and
backend all change with the connection, the spelling of the endpoint, the bucket
alias or the root, so none of them can show that two rows are different copies.
The provider's version id and the archive name survive every spelling: a row that
is not retiring and shares both keeps the copy. So does one that has not recorded
its version at the same bucket path, because it may be this version.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    OwnedStorageObject,
    StorageDeleteIntent,
    StorageObjectState,
)
from app.modules.administration import audit
from app.modules.backups import backup_destination
from app.modules.backups.backup.receipt_cleanup import (
    can_reclaim_receipt,
    reclaim_receipt,
)
from app.modules.storage.storage_deletion import (
    intent_receipt,
    misrouted_backup_intents,
    process_storage_delete_intents,
    reopen_misrouted_backup_intent,
)
from app.modules.storage.storage_publication import same_creation
from app.modules.storage.storage_receipts import owned_receipt


@dataclass(frozen=True)
class BlockedBackupDeletion:
    intent_id: int
    archive_name: str
    destination: str
    location: str
    version_id: str | None
    authorized_at: datetime
    backend: str
    provider_ref: str | None
    retryable: bool


def _archive_name(key: str) -> str:
    return key.rsplit("/", 1)[-1]


def _bucket_path(row: OwnedStorageObject | StorageDeleteIntent) -> str:
    """``bucket/folder/archive``, however the S3 client that wrote it says it."""
    if row.backend == "backup-s3":
        return f"{row.namespace.split('/', 1)[0]}/{row.key}"
    return row.key.removeprefix("s3/")


def _has_live_owner(session: Session, intent: StorageDeleteIntent) -> bool:
    """Whether any row, under any identity, may still own this version."""
    rows = session.exec(
        select(OwnedStorageObject).where(
            OwnedStorageObject.state != StorageObjectState.RETIRING,
            col(OwnedStorageObject.key).endswith(
                _archive_name(intent.key), autoescape=True
            ),
        )
    ).all()
    return any(
        row.version_id == intent.version_id
        or (row.version_id in (None, "") and _bucket_path(row) == _bucket_path(intent))
        for row in rows
    )


def _proves_retired_version(session: Session, intent: StorageDeleteIntent) -> bool:
    """Whether its owner retired this exact version and nobody else lists it."""
    if (
        intent.authorization_mode != "verified"
        or intent.provider_ref is None
        or intent.version_id in (None, "", "null")
    ):
        return False
    receipt = intent_receipt(intent)
    retired = session.exec(
        select(OwnedStorageObject).where(
            OwnedStorageObject.backend == intent.backend,
            OwnedStorageObject.namespace == intent.namespace,
            OwnedStorageObject.key == intent.key,
            OwnedStorageObject.provider_ref == intent.provider_ref,
            OwnedStorageObject.state == StorageObjectState.RETIRING,
            col(OwnedStorageObject.token).is_not(None),
            col(OwnedStorageObject.size_bytes).is_not(None),
        )
    ).all()
    return any(
        same_creation(owned_receipt(row), receipt) for row in retired
    ) and not _has_live_owner(session, intent)


def blocked_backup_deletions(session: Session) -> list[BlockedBackupDeletion]:
    """Diagnose from the database alone: no write and no provider call."""
    intents = misrouted_backup_intents(session)
    connections = (
        {
            destination.provider_ref: destination.name
            for destination in backup_destination.configured_destinations()
        }
        if any(intent.backend != "backup-s3" for intent in intents)
        else {}
    )
    found = []
    for intent in intents:
        assert intent.id is not None
        location, _, archive_name = _bucket_path(intent).rpartition("/")
        bucket = location.split("/", 1)[0]
        found.append(
            BlockedBackupDeletion(
                intent_id=intent.id,
                archive_name=archive_name,
                destination=(
                    connections.get(intent.provider_ref, bucket)
                    if intent.provider_ref is not None
                    else bucket
                ),
                location=location,
                version_id=intent.version_id,
                authorized_at=intent.authorized_at,
                backend=intent.backend,
                provider_ref=intent.provider_ref,
                retryable=_proves_retired_version(session, intent),
            )
        )
    return found


def retry_blocked_backup_deletion(session: Session, intent_id: int) -> bool:
    """Retry one stopped deletion; ``True`` once its exact version is gone.

    ``False`` means the deletion is not one of these, and it is left as it was.
    A refusal raises and keeps the block. A provider that did not confirm raises
    ``backup_deletion_pending``, and the hourly cleanup retries that version.
    """
    intent = next(
        (row for row in misrouted_backup_intents(session) if row.id == intent_id), None
    )
    if intent is not None:
        if not _proves_retired_version(session, intent):
            raise OperationError(
                "backup_deletion_evidence_missing", kind=ErrorKind.CONFLICT
            )
        archive_name = _archive_name(intent.key)
        if not can_reclaim_receipt(intent_receipt(intent)):
            raise OperationError(
                "backup_deletion_target_unavailable", kind=ErrorKind.CONFLICT
            )
        if reopen_misrouted_backup_intent(session, intent_id):
            audit.record(
                session,
                action="backup.retry_deletion",
                resource_type="storage_delete_intent",
                resource_id=intent_id,
                diff={"archive": archive_name},
            )
            process_storage_delete_intents(
                intent_ids=(intent_id,), reclaim_backup=reclaim_receipt
            )
    session.expire_all()
    current = session.get(StorageDeleteIntent, intent_id)
    if current is None or current.status == "blocked":
        return False
    if current.status != "completed":
        raise OperationError("backup_deletion_pending", kind=ErrorKind.UNAVAILABLE)
    return True
