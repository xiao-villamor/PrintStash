"""Exact backup receipt reclamation after durable storage retirement.

Credentials/connection availability remain with backup owners, who hand
``reclaim_receipt`` to every drain of the shared outbox they run. The outbox
supplies immutable evidence; this owner never changes a receipt's provider
binding or falls back to a path-only delete.
"""

from __future__ import annotations

from dataclasses import replace

from botocore.exceptions import ClientError

from app.db.models import OwnedStorageObject, StorageObjectState
from app.modules.backups import backup_destination
from app.modules.backups.backup import targets
from app.modules.storage.storage_backend.contracts import CreationReceipt
from app.modules.storage.storage_publication import ReceiptReclaimResult


def _destination(
    receipt: CreationReceipt,
) -> backup_destination.RemoteBackupDestination | None:
    """Locate the exact saved destination, from the binding fields only."""
    return backup_destination.destination_for_ownership(
        OwnedStorageObject(
            backend=receipt.backend,
            namespace=receipt.namespace,
            key=receipt.key,
            provider_ref=receipt.provider_ref,
            object_kind="backup",
            state=StorageObjectState.RETIRING,
        )
    )


def can_reclaim_receipt(receipt: CreationReceipt) -> bool:
    """Whether the configured destination is the receipt's, without calling it.

    Provider, bucket, prefix and immutable version must all match the settings
    in force now. ``reclaim_receipt`` checks the binding again as it deletes.
    """
    if receipt.backend != "backup-s3":
        destination = _destination(receipt)
        return destination is not None and destination.can_delete_receipt(receipt)
    target = targets._get_backup_s3_target()
    prefix = targets._s3_prefix_for_key(receipt.key)
    return (
        target is not None
        and prefix is not None
        and receipt.namespace == f"{target.bucket}/{prefix}"
        and receipt.provider_ref == target.provider_ref
        and receipt.version_id not in (None, "", "null")
    )


def reclaim_receipt(receipt: CreationReceipt) -> ReceiptReclaimResult:
    if receipt.backend == "backup-s3":
        target = targets._get_backup_s3_target()
        if target is None:
            raise RuntimeError("backup_delete_provider_unavailable")
        bucket = receipt.namespace.split("/", 1)[0]
        if not target.bucket:
            target = replace(target, bucket=bucket)
        if target.bucket != bucket or target.provider_ref != receipt.provider_ref:
            return ReceiptReclaimResult.PROVIDER_MISMATCH
        if not receipt.version_id or receipt.version_id == "null":
            return ReceiptReclaimResult.UNSUPPORTED
        kwargs: dict[str, str] = {"Bucket": bucket, "Key": receipt.key}
        kwargs["VersionId"] = receipt.version_id
        try:
            target.client.delete_object(**kwargs)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "NoSuchVersion", "404", "NotFound"}:
                return ReceiptReclaimResult.ABSENT
            if code in {"PreconditionFailed", "412"}:
                return ReceiptReclaimResult.MISMATCH
            raise
        return ReceiptReclaimResult.REMOVED
    if receipt.backend.startswith("backup-opendal-"):
        destination = _destination(receipt)
        if destination is None:
            raise RuntimeError("backup_delete_provider_unavailable")
        if not destination.can_delete_receipt(receipt):
            return ReceiptReclaimResult.UNSUPPORTED
        return (
            ReceiptReclaimResult.REMOVED
            if destination.delete_receipt(receipt)
            else ReceiptReclaimResult.UNSUPPORTED
        )
    raise ValueError("backup_delete_backend_unsupported")
