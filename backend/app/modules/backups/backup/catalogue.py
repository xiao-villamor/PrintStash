"""Catalogue discovery and projections for owned backup archives."""

from __future__ import annotations

from pathlib import Path

from sqlmodel import col, select

from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import (
    OwnedStorageObject,
    StorageObjectState,
)
from app.db.session import get_session_factory
from app.modules.backups import backup_destination
from app.modules.backups.backup import archive_format, downloads, publications, targets
from app.modules.backups.backup.archive_names import (
    archives_in,
    backup_id_from_archive_name,
)
from app.modules.backups.backup.contracts import BackupMeta
from app.modules.backups.backup_catalogue import BackupCatalogue
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_ownership import provider_ref_for_backend

logger = get_logger(__name__)


def _committed_backup_keys(
    backend: str,
    namespace: str | None = None,
    provider_ref: str | None = None,
) -> set[str]:
    """Return only archives whose publication reached COMMITTED in the ledger."""
    with get_session_factory().session() as session:
        statement = select(OwnedStorageObject.key).where(
            OwnedStorageObject.backend == backend,
            col(OwnedStorageObject.object_kind).in_(("backup", "backup-legacy")),
            OwnedStorageObject.state == StorageObjectState.COMMITTED,
        )
        if namespace is not None:
            statement = statement.where(OwnedStorageObject.namespace == namespace)
        if provider_ref is not None:
            statement = statement.where(OwnedStorageObject.provider_ref == provider_ref)
        return {str(key) for key in session.exec(statement).all()}


def s3_ownership_rows(
    *, key: str | None = None, bucket: str | None = None
) -> list[OwnedStorageObject]:
    """Load committed/incomplete S3 backup evidence for exact locators."""
    with get_session_factory().session() as session:
        statement = select(OwnedStorageObject).where(
            OwnedStorageObject.backend == "backup-s3",
            col(OwnedStorageObject.object_kind).in_(("backup", "backup-legacy")),
            col(OwnedStorageObject.state).in_(
                (StorageObjectState.COMMITTED, StorageObjectState.BLOCKED)
            ),
        )
        if key is not None:
            statement = statement.where(OwnedStorageObject.key == key)
        if bucket is not None:
            statement = statement.where(
                OwnedStorageObject.namespace.startswith(f"{bucket}/")
            )
        return list(session.exec(statement).all())


def committed_local_archives() -> set[str]:
    """Paths of the archives this installation owns in its backup directory."""
    root = settings.backup_dir.expanduser().resolve(strict=False)
    return _committed_backup_keys(
        "local",
        provider_ref=provider_ref_for_backend(
            LocalStorageBackend(), namespace=f"backup:{root}"
        ),
    )


def _list_local_backups() -> list[BackupMeta]:
    results: list[BackupMeta] = []
    if not settings.backup_dir.exists():
        return results
    committed = committed_local_archives()

    for archive in archives_in(settings.backup_dir):
        if str(archive) not in committed:
            # A visible archive can be left by a crash between publication and
            # its ownership commit; it is not a listable backup yet.
            continue
        try:
            meta = archive_format.describe_archive(archive)
            if meta is not None:
                meta.location = "local"
                meta.path = str(archive)
                meta.archive_sha256 = archive_format.sha256_path(archive)
                meta.namespace = LocalStorageBackend().namespace_for(str(archive))
                meta.provider_ref = provider_ref_for_backend(
                    LocalStorageBackend(), namespace=meta.namespace
                )
                meta.source_ref = targets.source_reference(
                    location="local",
                    namespace=meta.namespace,
                    path=meta.path,
                    provider_ref=meta.provider_ref,
                )
                results.append(meta)
        except Exception:
            logger.warning("backup: cannot read manifest from %s", archive.name)

    return results


def _list_s3_backups() -> list[BackupMeta]:
    target = targets.configured_s3_target()
    if target is None:
        return []
    results: list[BackupMeta] = []
    try:
        for listed in target.listed_archives():
            try:
                ownership = next(
                    (
                        row
                        for row in s3_ownership_rows(
                            key=listed.key, bucket=target.bucket
                        )
                        if row.namespace == listed.namespace
                        and row.state == StorageObjectState.COMMITTED
                        and row.provider_ref == target.provider_ref
                    ),
                    None,
                )
                # Unowned/legacy objects remain in the explicit admin
                # discovery view. Listing is ownership-only.
                # A content hash alone does not bind an operation to a
                # stable remote object. Historical rows lacking both a
                # version id and an ETag are therefore fail-closed and
                # must be re-adopted after an operator can prove the
                # exact object identity.
                if (
                    ownership is None
                    or not ownership.sha256
                    or (not ownership.version_id and not ownership.etag)
                ):
                    continue
                if not target.holds(ownership) or ownership.size_bytes is None:
                    continue
                # Listing is a metadata operation. The durable ledger
                # already carries the archive's content hash and exact
                # remote identity; do not download and fully validate
                # every historical archive whenever the UI refreshes.
                # The GET is conditional and consumes only the first
                # manifest member (created archives put it first).
                downloaded = target.get_owned(ownership)
                body = downloaded.get("Body")
                try:
                    targets.require_owned_identity(downloaded, ownership)
                    if body is None or not hasattr(body, "read"):
                        continue
                    meta = archive_format.describe_archive_stream(body)
                finally:
                    if body is not None and hasattr(body, "close"):
                        body.close()
                target.confirm_owned(ownership)
                if meta is None:
                    continue
                meta.id = backup_id_from_archive_name(listed.name)
                meta.path = listed.key
                meta.location = "s3"
                meta.size_bytes = ownership.size_bytes
                meta.archive_sha256 = ownership.sha256
                meta.provider_ref = ownership.provider_ref
                meta.namespace = listed.namespace
                meta.source_ref = targets.source_reference(
                    location="s3",
                    namespace=listed.namespace,
                    path=listed.key,
                    provider_ref=ownership.provider_ref,
                )
                results.append(meta)
            except Exception:
                logger.warning("backup: cannot read S3 manifest for %s", listed.key)
                continue
    except Exception:
        logger.warning("backup: failed to list S3 backups", exc_info=True)

    return results


def _list_opendal_backups() -> list[BackupMeta]:
    """List owned replicas for the currently configured OpenDAL destinations."""
    results: list[BackupMeta] = []
    for destination in backup_destination.configured_destinations():
        try:
            with get_session_factory().scoped_session() as session:
                rows = session.exec(
                    select(OwnedStorageObject).where(
                        OwnedStorageObject.backend == destination.backend.backend_name,
                        OwnedStorageObject.namespace == destination.namespace,
                        OwnedStorageObject.provider_ref == destination.provider_ref,
                        col(OwnedStorageObject.object_kind).in_(
                            ("backup", "backup-legacy")
                        ),
                        OwnedStorageObject.state == StorageObjectState.COMMITTED,
                    )
                ).all()
                for row in rows:
                    try:
                        with destination.open_owned(row) as body:
                            meta = archive_format.describe_archive_stream(body)
                        if meta is None:
                            continue
                        archive_name = row.key.rsplit("/", 1)[-1]
                        meta.id = backup_id_from_archive_name(archive_name)
                        meta.path = row.key
                        meta.location = destination.location
                        meta.size_bytes = int(row.size_bytes or 0)
                        meta.archive_sha256 = row.sha256
                        meta.provider_ref = row.provider_ref
                        meta.namespace = row.namespace
                        meta.source_ref = targets.source_reference(
                            location=destination.location,
                            namespace=row.namespace,
                            path=row.key,
                            provider_ref=row.provider_ref,
                        )
                        results.append(meta)
                    except Exception:
                        logger.warning(
                            "backup: cannot read OpenDAL manifest for %s", row.key
                        )
        except Exception:
            logger.warning(
                "backup: failed to list OpenDAL destination %s",
                destination.name,
                exc_info=True,
            )
    return results


def list_backups() -> list[BackupMeta]:
    """List logical archives, retaining visibility of ambiguous identities."""
    return BackupCatalogue(list_backup_sources()).backups()


def list_backup_sources(*, reconcile: bool = True) -> list[BackupMeta]:
    """Return every owned source; canonical display never authorizes a target."""
    if reconcile:
        publications.reconcile_backup_publications()
    return BackupCatalogue(
        [*_list_local_backups(), *_list_s3_backups(), *_list_opendal_backups()]
    ).sources()


def get_backup(backup_id: str, *, source_ref: str | None = None) -> BackupMeta | None:
    return BackupCatalogue(list_backup_sources()).select(
        backup_id, source_ref=source_ref
    )


def get_backup_archive_path(backup_id: str, *, source_ref: str | None = None) -> Path:
    """Return a local archive path, downloading cloud-only backups first."""
    meta = get_backup(backup_id, source_ref=source_ref)
    if meta is None:
        raise FileNotFoundError(f"backup {backup_id} not found")
    return downloads.download_backup_to_local(meta)
