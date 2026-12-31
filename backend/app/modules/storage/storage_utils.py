"""The single source of truth for "which blobs does the database still own?".

Backup manifests and vault audits both need a complete, identical answer to
this question.  The census is deliberately read-only: destructive maintenance
never treats absence from this snapshot as evidence that a discovered file is
safe to delete.  The census used to cover ``File.path`` alone, which made every
Document blob appear unowned.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.db.models import (
    SENTINEL_FILE_HASH,
    ArtifactDerivative,
    Collection,
    Document,
    File,
    ModelCover,
    ModelSourceCover,
    MultipartModel,
    PrintPhoto,
    PrintTimelapse,
    RevisionProject,
)
from app.modules.storage.collection_images import cover_filename
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.modules.storage.storage_backend.runtime import get_backend

_COLLECTION_IMAGE_RE = re.compile(r"/collections/(\d+)/images/([^\s)\]?#]+)")
_DOCUMENT_IMAGE_RE = re.compile(r"/documents/(\d+)/images/([^\s)\]?#]+)")


@dataclass(frozen=True)
class OwnedBlob:
    key: str
    resource_type: str
    resource_id: int
    expected_size: int | None = None
    expected_sha256: str | None = None
    display_name: str | None = None


@dataclass
class StorageOwnershipSnapshot:
    primary: list[OwnedBlob] = field(default_factory=list)
    external: list[OwnedBlob] = field(default_factory=list)
    derived: list[OwnedBlob] = field(default_factory=list)
    embedded: list[OwnedBlob] = field(default_factory=list)
    discovered_keys: set[str] = field(default_factory=set)

    @property
    def claimed_keys(self) -> set[str]:
        return {
            blob.key
            for group in (self.primary, self.derived, self.embedded)
            for blob in group
        }


def _photo_blobs(session: Session, backend: StorageBackend) -> list[OwnedBlob]:
    return [
        OwnedBlob(
            key=backend.print_photo_key(photo.job_id, photo.filename),
            resource_type="print_photo",
            resource_id=photo.id,
            expected_size=photo.size_bytes,
            expected_sha256=photo.sha256,
            display_name=photo.filename,
        )
        for photo in session.exec(select(PrintPhoto))
        if photo.id is not None
    ]


def _timelapse_blobs(session: Session, backend: StorageBackend) -> list[OwnedBlob]:
    return [
        OwnedBlob(
            key=backend.print_photo_key(video.job_id, video.token),
            resource_type="print_timelapse",
            resource_id=video.job_id,
            expected_size=video.size_bytes,
            expected_sha256=video.sha256,
            display_name=video.name,
        )
        for video in session.exec(
            select(PrintTimelapse).where(col(PrintTimelapse.sha256).is_not(None))
        )
    ]


def _project_blobs(session: Session, backend: StorageBackend) -> list[OwnedBlob]:
    return [
        OwnedBlob(
            key=backend.revision_project_key(project.file_id, project.filename),
            resource_type="revision_project",
            resource_id=project.file_id,
            expected_size=project.size_bytes,
            expected_sha256=project.sha256,
            display_name=project.filename,
        )
        for project in session.exec(select(RevisionProject))
    ]


def ownership_snapshot(
    session: Session, *, discover: bool = True, backend: StorageBackend | None = None
) -> StorageOwnershipSnapshot:
    """Typed census for audit/backup; never used to widen trash deletion."""
    backend = backend or get_backend()
    result = StorageOwnershipSnapshot()

    files = session.execute(
        sa_select(
            col(File.id),
            col(File.path),
            col(File.sha256),
            col(File.size_bytes),
            col(File.is_external),
            col(File.thumbnail_path),
            col(File.original_filename),
        )
    ).all()
    generation_keys: dict[int, set[str]] = {}
    for file_id, storage_key in session.execute(
        sa_select(col(ArtifactDerivative.file_id), col(ArtifactDerivative.storage_key))
    ):
        if storage_key:
            generation_keys.setdefault(file_id, set()).add(storage_key)
    for row in files:
        # External print jobs use a database-only placeholder whose path is
        # /dev/null. It is not a vault blob and must never enter backup,
        # restore, or audit ownership sets. Match the reserved hash as well as
        # the path so a real missing vault artifact is still surfaced by
        # backup.stat_size() rather than silently omitted.
        if row.path == "/dev/null" and row.sha256 == SENTINEL_FILE_HASH:
            continue
        blob = OwnedBlob(
            key=row.path,
            resource_type="file",
            resource_id=row.id,
            expected_size=row.size_bytes,
            expected_sha256=row.sha256,
            display_name=row.original_filename,
        )
        (result.external if row.is_external else result.primary).append(blob)
        default_thumbnail = backend.thumbnail_key(row.id)
        current_thumbnail = row.thumbnail_path or default_thumbnail
        result.derived.append(
            OwnedBlob(
                key=current_thumbnail,
                resource_type="thumbnail",
                resource_id=row.id,
                display_name=row.original_filename,
            )
        )
        if current_thumbnail != default_thumbnail:
            result.derived.append(
                OwnedBlob(
                    key=default_thumbnail,
                    resource_type="legacy_webp_thumbnail",
                    resource_id=row.id,
                    display_name=row.original_filename,
                )
            )
        for generation_key in sorted(generation_keys.get(row.id, set())):
            if generation_key == current_thumbnail:
                continue
            result.derived.append(
                OwnedBlob(
                    key=generation_key,
                    resource_type="artifact_derivative",
                    resource_id=row.id,
                    display_name=row.original_filename,
                )
            )
        result.derived.append(
            OwnedBlob(
                key=backend.legacy_thumbnail_key(row.id),
                resource_type="legacy_thumbnail",
                resource_id=row.id,
                display_name=row.original_filename,
            )
        )
        if row.sha256:
            result.derived.append(
                OwnedBlob(
                    key=backend.stl_cache_key(row.sha256),
                    resource_type="stl_cache",
                    resource_id=row.id,
                    display_name=row.original_filename,
                )
            )

    documents = list(session.exec(select(Document)).all())
    for row in documents:
        if row.id is None:
            continue
        if row.filename:
            result.primary.append(
                OwnedBlob(
                    key=backend.document_file_key(row.id, row.filename),
                    resource_type="document",
                    resource_id=row.id,
                    expected_size=row.size_bytes,
                    expected_sha256=row.sha256,
                    display_name=row.filename,
                )
            )
        for doc_id, name in _DOCUMENT_IMAGE_RE.findall(row.body or ""):
            if int(doc_id) == row.id:
                result.embedded.append(
                    OwnedBlob(
                        key=backend.document_image_key(row.id, name),
                        resource_type="document_image",
                        resource_id=row.id,
                        display_name=name,
                    )
                )

    for row in session.exec(select(Collection)).all():
        if row.id is None:
            continue
        names = {
            name
            for collection_id, name in _COLLECTION_IMAGE_RE.findall(row.readme or "")
            if int(collection_id) == row.id
        }
        cover = cover_filename(row)
        if cover is not None:
            names.add(cover)
        for name in sorted(names):
            result.embedded.append(
                OwnedBlob(
                    key=backend.collection_image_key(row.id, name),
                    resource_type="collection_image",
                    resource_id=row.id,
                    display_name=name,
                )
            )

    # Provenance covers are vault-owned blobs even though they are not attached
    # to a File.  Keep them in the census so backup/restore cannot silently lose
    # the private representative image.
    for row in session.exec(select(ModelSourceCover)).all():
        result.primary.append(
            OwnedBlob(
                key=row.storage_key,
                resource_type="model_source_cover",
                resource_id=row.id or 0,
                expected_size=row.size_bytes,
                display_name="source-cover.webp",
            )
        )
    for row in session.exec(select(ModelCover)).all():
        result.primary.append(
            OwnedBlob(
                key=backend.model_cover_key(row.model_id, row.filename),
                resource_type="model_cover",
                resource_id=row.model_id,
                expected_size=row.size_bytes,
                expected_sha256=row.sha256,
                display_name="model-cover.webp",
            )
        )
    for row in session.exec(select(MultipartModel)).all():
        if row.id is None or row.cover_filename is None:
            continue
        result.primary.append(
            OwnedBlob(
                key=backend.multipart_model_cover_key(row.id, row.cover_filename),
                resource_type="multipart_model_cover",
                resource_id=row.id,
                expected_size=row.cover_size_bytes,
                display_name="multipart-cover.webp",
            )
        )
    result.primary.extend(_photo_blobs(session, backend))
    result.primary.extend(_timelapse_blobs(session, backend))
    result.primary.extend(_project_blobs(session, backend))
    if discover:
        result.discovered_keys.update(backend.walk_keys())
        # Local storage keeps derived objects under a separate root. S3's
        # default walk already covers every vault-data prefix.
        if backend.direct_path(backend.thumbnail_key(0)) is not None:
            from pathlib import Path

            result.discovered_keys.update(
                backend.walk_keys(str(Path(backend.thumbnail_key(0)).parent))
            )
    return result


def all_owned_blob_keys(session: Session) -> set[str]:
    """Every storage key a DB row lays claim to, across all owning tables.

    Trashed rows are included on purpose: their bytes must survive until the
    row is hard-deleted, otherwise restoring from trash yields an empty file.

    Includes derived and embedded keys for backup/audit completeness. External
    paths remain included for compatibility even though their bytes are always
    user-owned.
    """
    snapshot = ownership_snapshot(session, discover=False)
    # Compatibility contract: external File.path values historically appeared
    # here even though trash and backup callers separately avoid deleting them.
    return snapshot.claimed_keys | {blob.key for blob in snapshot.external}
