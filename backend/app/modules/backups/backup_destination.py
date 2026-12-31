"""Remote backup replicas backed by reusable storage connections."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import BinaryIO, Iterator

from sqlmodel import col, select

from app.db.models import (
    OwnedStorageObject,
    StorageConnection,
    StorageConnectionPurpose,
    StorageObjectState,
    SystemConfig,
)
from app.db.session import get_session_factory
from app.modules.storage.access_errors import raise_storage_access_error
from app.modules.storage.remote_io import RemoteIO
from app.modules.storage.remote_io_adapters import remote_io_for
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageConfigurationError,
    StorageObjectInfo,
)
from app.modules.storage.storage_connections import (
    StorageConnectionConfigError,
    load_connection_config,
)
from app.modules.storage.storage_providers import resolve_transport
from app.modules.storage.storage_receipts import provider_ref_for_backend

BACKUP_PREFIX = "printstash-backups"
logger = logging.getLogger(__name__)


class BackupTrigger(str, Enum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"


class BackupDestinationError(RuntimeError):
    """A configured remote backup destination cannot satisfy an operation."""


def local_destination_enabled(trigger: BackupTrigger) -> bool:
    with get_session_factory().scoped_session() as session:
        config = session.get(SystemConfig, 1)
        if config is None:
            return True
        return bool(
            config.manual_local_backup_enabled
            if trigger is BackupTrigger.MANUAL
            else config.automatic_local_backup_enabled
        )


@dataclass(frozen=True)
class RemoteBackupDestination:
    connection_id: int
    name: str
    provider: str
    backend: RemoteIO
    provider_ref: str

    @property
    def namespace(self) -> str:
        return self.backend.source_namespace

    @property
    def location(self) -> str:
        return f"opendal:{self.provider}"

    def key(self, archive_name: str) -> str:
        return self.backend.source_key(f"{BACKUP_PREFIX}/{archive_name}")

    def probe(self) -> dict[str, object]:
        try:
            self.backend.check()
        except Exception as exc:
            raise_storage_access_error(exc)
            raise BackupDestinationError("storage_connection_probe_failed") from exc
        capabilities = self.backend.operations
        return {
            "ok": True,
            "provider": self.provider,
            "endpoint_proven": {
                "access": True,
                "publication": False,
                "physical_delete": False,
            },
            "read": bool(getattr(capabilities, "read", False)),
            "write": bool(getattr(capabilities, "write", False)),
            "conditional_create": bool(capabilities.conditional_create),
            "versioned_delete": bool(capabilities.versioned_delete),
        }

    def require_owned(self, row: OwnedStorageObject) -> None:
        if (
            row.backend != self.backend.backend_name
            or row.namespace != self.namespace
            or row.provider_ref != self.provider_ref
            or row.state != StorageObjectState.COMMITTED
            or row.size_bytes is None
            or row.sha256 is None
        ):
            raise BackupDestinationError("backup_storage_ownership_unverified")
        try:
            info = self.backend.object_info(row.key)
        except Exception as exc:
            raise BackupDestinationError("backup_remote_metadata_failed") from exc
        if info is None or info.size != row.size_bytes:
            raise BackupDestinationError("backup_remote_identity_mismatch")
        if row.etag and info.etag != row.etag:
            raise BackupDestinationError("backup_remote_identity_mismatch")
        if row.version_id and info.version_id != row.version_id:
            raise BackupDestinationError("backup_remote_identity_mismatch")

    @contextmanager
    def open_owned(self, row: OwnedStorageObject) -> Iterator[BinaryIO]:
        self.require_owned(row)
        with self.backend.open_reader(
            row.key,
            expected=StorageObjectInfo(
                size=row.size_bytes or 0, etag=row.etag, version_id=row.version_id
            ),
        ) as reader:
            yield reader
        self.require_owned(row)

    def download_owned(
        self,
        row: OwnedStorageObject,
        destination: Path,
        *,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        self.require_owned(row)
        assert row.size_bytes is not None
        digest = hashlib.sha256()
        written = 0
        created = False
        try:
            with destination.open("xb") as output:
                created = True
                with self.open_owned(row) as reader:
                    while chunk := reader.read(
                        min(1024 * 1024, row.size_bytes - written + 1)
                    ):
                        if progress is not None:
                            progress(len(chunk))
                        written += len(chunk)
                        if written > row.size_bytes:
                            raise BackupDestinationError(
                                "backup_download_digest_mismatch"
                            )
                        output.write(chunk)
                        digest.update(chunk)
            self.require_owned(row)
            if written != row.size_bytes or digest.hexdigest() != row.sha256:
                raise BackupDestinationError("backup_download_digest_mismatch")
        except BaseException as exc:
            if created:
                destination.unlink(missing_ok=True)
            if isinstance(exc, BackupDestinationError) or not isinstance(
                exc, Exception
            ):
                raise
            raise BackupDestinationError("backup_remote_read_failed") from exc

    def can_delete_receipt(self, receipt: CreationReceipt) -> bool:
        """Pure capability/binding check for immutable generation deletion."""
        return (
            receipt.backend == self.backend.backend_name
            and receipt.namespace == self.namespace
            and receipt.provider_ref == self.provider_ref
            and receipt.version_id is not None
            and receipt.version_id != "null"
            and self.backend.exact_deletion is not None
        )

    def delete_receipt(self, receipt: CreationReceipt) -> bool:
        """Consume exact outbox evidence after its transaction commits."""
        if not self.can_delete_receipt(receipt):
            return False
        extension = self.backend.exact_deletion
        assert extension is not None and receipt.version_id is not None
        try:
            extension.delete_versioned(receipt.key, receipt.version_id)
        except StorageConfigurationError:
            return False
        return True

    def delete_owned(self, row: OwnedStorageObject) -> bool:
        """Delete only through an immutable version identity.

        Consumer-cloud and WebDAV transports deliberately return ``False``;
        their path-only delete can race a replacement and is therefore never
        used by automatic retention.
        """
        if not row.version_id or row.version_id == "null":
            return False
        extension = self.backend.exact_deletion
        if extension is None:
            return False
        self.require_owned(row)
        try:
            extension.delete_versioned(row.key, row.version_id)
        except StorageConfigurationError:
            return False
        return True


def destination_from_connection(
    connection: StorageConnection, *, require_enabled: bool = True
) -> RemoteBackupDestination:
    if require_enabled and not connection.enabled:
        raise BackupDestinationError("storage_connection_disabled")
    if not connection.purpose.allows(StorageConnectionPurpose.BACKUP):
        raise BackupDestinationError("storage_connection_not_backup")
    try:
        parsed = load_connection_config(connection)
        backend = remote_io_for(resolve_transport(parsed))
    except StorageConfigurationError as exc:
        if str(exc) == "gdrive_transport_unavailable":
            raise BackupDestinationError(str(exc)) from exc
        raise BackupDestinationError("storage_connection_invalid") from exc
    except (StorageConnectionConfigError, ValueError, RuntimeError) as exc:
        raise BackupDestinationError("storage_connection_invalid") from exc
    backend.backend_name = f"backup-opendal-{connection.kind.value}"
    if connection.id is None:
        raise BackupDestinationError("storage_connection_invalid")
    # Bind durable ownership to the saved profile as well as its endpoint/root.
    # This distinguishes two OAuth accounts whose public Google Drive settings
    # are otherwise identical, without ever hashing or persisting a secret.
    transport_ref = provider_ref_for_backend(
        backend, namespace=backend.source_namespace
    )
    provider_ref = hashlib.sha256(
        f"{transport_ref}\x1fconnection:{connection.id}".encode()
    ).hexdigest()
    return RemoteBackupDestination(
        connection_id=connection.id,
        name=connection.name,
        provider=connection.kind.value,
        backend=backend,
        provider_ref=provider_ref,
    )


def configured_destinations(
    trigger: BackupTrigger | None = None,
) -> list[RemoteBackupDestination]:
    with get_session_factory().scoped_session() as session:
        statement = select(StorageConnection).where(
            col(StorageConnection.purpose).in_(
                [
                    StorageConnectionPurpose.BACKUP,
                    StorageConnectionPurpose.BOTH,
                ]
            ),
            col(StorageConnection.enabled).is_(True),
        )
        if trigger is not None:
            selected = (
                StorageConnection.manual_backup_enabled
                if trigger is BackupTrigger.MANUAL
                else StorageConnection.automatic_backup_enabled
            )
            statement = statement.where(col(selected).is_(True))
        rows = session.exec(statement.order_by(col(StorageConnection.id).asc())).all()
        # Encrypted values are materialized while the session is alive.
        snapshots = []
        for row in rows:
            row.config_json = str(row.config_json)
            row.secret_json = str(row.secret_json)
            snapshots.append(row)
        destinations: list[RemoteBackupDestination] = []
        for row in snapshots:
            try:
                destinations.append(destination_from_connection(row))
            except BackupDestinationError:
                logger.warning(
                    "backup destination %s is unavailable",
                    row.name,
                    exc_info=True,
                )
        return destinations


def destination_for_ownership(
    row: OwnedStorageObject,
) -> RemoteBackupDestination | None:
    for destination in configured_destinations():
        if (
            destination.backend.backend_name == row.backend
            and destination.namespace == row.namespace
            and destination.provider_ref == row.provider_ref
        ):
            return destination
    return None
