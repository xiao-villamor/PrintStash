"""Compare live and reserved S3 namespaces without loading storage secrets."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import PurePosixPath

from sqlmodel import Session, col, select

from app.db.models import LibrarySourceKind, StorageConnection
from app.db.models.rustic import RusticRepository
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.modules.storage.storage_backend.s3 import S3StorageBackend
from app.modules.storage.storage_connections import parse_connection_config
from app.modules.storage.storage_providers import resolve_transport
from app.modules.storage.target_identity import StorageTargetIdentity
from app.modules.storage.transports.s3 import s3_target

_NO_CREDENTIALS = {"access_key": "-", "secret_key": "-"}


@dataclass(frozen=True)
class S3Prefix:
    """A folder of one bucket, compared without credentials."""

    bucket: StorageTargetIdentity
    path: PurePosixPath

    def overlaps(self, other: S3Prefix) -> bool:
        return self.bucket.target_ref == other.bucket.target_ref and (
            self.path.is_relative_to(other.path) or other.path.is_relative_to(self.path)
        )


def vault_prefix(backend: S3StorageBackend) -> S3Prefix:
    root = backend.blob_key("vault", 1, "root").removesuffix("files/vault/v1/root")
    return S3Prefix(backend.storage_target, PurePosixPath(root))


def validate_migration_destination(session: Session, backend: StorageBackend) -> None:
    if not isinstance(backend, S3StorageBackend):
        return
    requested = vault_prefix(backend)
    for kind, config, location in session.exec(
        select(
            StorageConnection.kind,
            StorageConnection.config_json,
            RusticRepository.location,
        ).join(
            RusticRepository,
            col(RusticRepository.connection_id) == col(StorageConnection.id),
        )
    ):
        prefix = connection_prefix(LibrarySourceKind(kind), config)
        if requested.overlaps(S3Prefix(prefix.bucket, prefix.path / location)):
            raise ValueError("migration_destination_roots_overlap")


def connection_prefix(kind: LibrarySourceKind, config_json: str) -> S3Prefix:
    try:
        config = parse_connection_config(kind, json.loads(config_json), _NO_CREDENTIALS)
        options = resolve_transport(config).options
        bucket = s3_target(
            endpoint=str(options["endpoint_url"]), bucket=str(options["bucket"])
        )
    except ValueError as exc:
        raise ValueError("migration_destination_identity_required") from exc
    return S3Prefix(bucket, PurePosixPath(str(options["root"])))
