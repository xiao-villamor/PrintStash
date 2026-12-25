"""Writing a person's library to one portable archive.

Owns the export: it asks the manifest and the sidecar what the library contains,
refuses a library that the import limits would not accept, and writes the archive to a
temporary file under a capacity claim. Every stored byte is hashed on its way in, so an
archive never carries content that differs from what its manifest declares. A failed
export removes its temporary file. Nothing here writes to the library.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Literal

from sqlmodel import Session

import app.modules.library.model_views.access as models_access
from app.db.models import File, ModelSourceCover, User
from app.db.session import get_session_factory
from app.modules.ingestion.library_transfer import (
    archive_rules,
    export_manifest,
    export_provenance,
    provenance_sidecar,
)
from app.modules.storage import capacity_estimates
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.modules.storage.capacity import CapacityManager
from app.modules.storage.storage_backend.runtime import get_backend


def create_archive(session: Session, user: User, *, version: Literal[1, 2] = 2) -> Path:
    """Export every Model the user can see, and return the path of the archive.

    The caller owns the returned file and removes it.
    """
    visible_ids = models_access.accessible_live_model_ids_stmt(session, user)
    library = export_manifest.build_manifest(
        session, user, visible_ids, version=version
    )
    manifest_bytes = json.dumps(library.content, indent=2).encode("utf-8")
    exported = export_provenance.build_provenance(session, visible_ids, library)
    provenance_bytes = json.dumps(
        {"format": provenance_sidecar.PROVENANCE_FORMAT, "models": exported.models},
        separators=(",", ":"),
    ).encode("utf-8")
    expected_size = _checked_size(manifest_bytes, provenance_bytes, library, exported)

    with CapacityManager(get_session_factory()).hold(
        f"archive-export:{uuid.uuid4().hex}",
        capacity_estimates.archive_export(expected_size),
    ):
        return _write_archive(manifest_bytes, provenance_bytes, library, exported)


def _checked_size(
    manifest_bytes: bytes,
    provenance_bytes: bytes,
    library: export_manifest.ExportedManifest,
    exported: export_provenance.ExportedProvenance,
) -> int:
    """Return the uncompressed size, or refuse what an import would refuse."""
    if len(manifest_bytes) > archive_rules.MAX_MANIFEST_BYTES:
        raise ValueError("archive_too_large")
    if len(provenance_bytes) > archive_rules.MAX_MANIFEST_BYTES:
        raise ValueError("archive_too_large")
    expected_size = (
        len(manifest_bytes)
        + len(provenance_bytes)
        + sum(row.size_bytes for row, _ in library.file_entries)
        + sum(row.size_bytes for row, _ in exported.cover_entries)
    )
    if (
        len(library.file_entries) + len(exported.cover_entries) + 2
        > archive_rules.MAX_ENTRIES
        or expected_size > archive_rules.MAX_UNCOMPRESSED
    ):
        raise ValueError("archive_too_large")
    return expected_size


def _write_archive(
    manifest_bytes: bytes,
    provenance_bytes: bytes,
    library: export_manifest.ExportedManifest,
    exported: export_provenance.ExportedProvenance,
) -> Path:
    """Write the archive through the descriptor that ``mkstemp`` opened.

    Reopening the random path by name would leave a moment in which an unrelated file
    there could be truncated.
    """
    fd, filename = tempfile.mkstemp(suffix=".printstash.zip")
    try:
        with open(fd, "w+b", closefd=True) as output:
            with zipfile.ZipFile(
                output, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
            ) as archive:
                actual_size = len(manifest_bytes)
                for artifact, entry in library.file_entries:
                    actual_size += _write_artifact(
                        archive, artifact, entry, written=actual_size
                    )
                    if actual_size > archive_rules.MAX_UNCOMPRESSED:
                        raise ValueError("archive_too_large")
                for cover, entry in exported.cover_entries:
                    actual_size += _write_cover(archive, cover, entry, exported.models)
                    if actual_size > archive_rules.MAX_UNCOMPRESSED:
                        raise ValueError("archive_too_large")
                archive.writestr("manifest.json", manifest_bytes)
                archive.writestr("provenance.json", provenance_bytes)
        return Path(filename)
    except Exception:
        Path(filename).unlink(missing_ok=True)
        raise


def _write_artifact(
    archive: zipfile.ZipFile, artifact: File, entry: str, *, written: int
) -> int:
    """Copy one Artifact in, and return its size once its bytes match its row.

    ``written`` is what the archive already holds. The limit applies during the copy,
    because a stored file can be larger than its row says.
    """
    try:
        with resolve(artifact).materialize(capacity_claimed=True) as source:
            digest = hashlib.sha256()
            artifact_size = 0
            with (
                source.open("rb") as source_file,
                archive.open(entry, "w", force_zip64=True) as archive_entry,
            ):
                while chunk := source_file.read(archive_rules.HASH_CHUNK_SIZE):
                    artifact_size += len(chunk)
                    if written + artifact_size > archive_rules.MAX_UNCOMPRESSED:
                        raise ValueError("archive_too_large")
                    digest.update(chunk)
                    archive_entry.write(chunk)
    except ArtifactContentError as exc:
        raise ValueError("archive_blob_hash_mismatch") from exc
    if (
        artifact_size != artifact.size_bytes
        or digest.hexdigest() != artifact.sha256.lower()
    ):
        raise ValueError("archive_blob_hash_mismatch")
    return artifact_size


def _write_cover(
    archive: zipfile.ZipFile,
    cover: ModelSourceCover,
    entry: str,
    provenance_models: list[export_provenance.ModelProvenance],
) -> int:
    """Copy one source image in, and return its size.

    The image is read again here, so it must still match what the sidecar declares.
    """
    data = get_backend().read_bytes(cover.storage_key)
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != cover.size_bytes or digest != next(
        image["sha256"]
        for model_data in provenance_models
        for source in model_data["sources"]
        for _position, image in provenance_sidecar.source_images(source)
        if image["entry"] == entry
    ):
        raise ValueError("archive_blob_hash_mismatch")
    archive.writestr(entry, data)
    return len(data)
