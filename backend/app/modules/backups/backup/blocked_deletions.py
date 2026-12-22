"""Backup deletions an earlier release stopped by mistake, and their retry.

0.15.0 to 0.17.1 could compare a pending backup deletion with the Vault's own
storage and block it as ``storage_backend_mismatch`` without asking the backup
destination. The label proves nothing about the copy: a deletion the destination
would have refused carries it too. Each retry therefore proves the retired
version and its destination again, then uses the ordinary backup deletion.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    OwnedStorageObject,
    StorageDeleteIntent,
    StorageObjectState,
)
from app.modules.administration import audit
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
    backend: str
    provider_ref: str | None
    retryable: bool


def _proves_retired_version(session: Session, intent: StorageDeleteIntent) -> bool:
    """Whether the ledger still shows this exact version retired by its owner."""
    if (
        intent.authorization_mode != "verified"
        or intent.provider_ref is None
        or intent.version_id in (None, "", "null")
    ):
        return False
    receipt = intent_receipt(intent)
    claims = [
        row.state
        for row in session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.backend == intent.backend,
                OwnedStorageObject.namespace == intent.namespace,
                OwnedStorageObject.key == intent.key,
                OwnedStorageObject.provider_ref == intent.provider_ref,
                col(OwnedStorageObject.token).is_not(None),
                col(OwnedStorageObject.size_bytes).is_not(None),
            )
        ).all()
        if same_creation(owned_receipt(row), receipt)
    ]
    return bool(claims) and all(
        state is StorageObjectState.RETIRING for state in claims
    )


def blocked_backup_deletions(session: Session) -> list[BlockedBackupDeletion]:
    """Diagnose from the database alone: no write and no provider call."""
    found = []
    for intent in misrouted_backup_intents(session):
        assert intent.id is not None
        found.append(
            BlockedBackupDeletion(
                intent_id=intent.id,
                archive_name=intent.key.rsplit("/", 1)[-1],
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
        archive_name = intent.key.rsplit("/", 1)[-1]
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
