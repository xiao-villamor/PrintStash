"""Restoring the source images that an archive carries for its provenance.

Owns the last transaction over library rows: the adoption of the images and whatever
the caller has already staged, which is the Print Jobs, commit together. Each image is
published before that, under a recovery row that ``source_covers`` commits on its own.
If the shared commit fails, every published image is rolled back in storage too.
"""

from __future__ import annotations

import zipfile
from typing import Any

from sqlmodel import Session, select

from app.db.models import Model, ModelProvenanceSource, User
from app.modules.ingestion.library_transfer import provenance_sidecar
from app.modules.library import source_covers
from app.modules.storage.storage_backend.runtime import get_backend


def commit_with_covers(
    session: Session,
    archive: zipfile.ZipFile,
    sidecar: dict[str, Any] | None,
    source_models: dict[int, Model],
    user: User,
) -> None:
    """Publish the images of the sidecar and commit them with the staged rows."""
    cover_writes = _restore_portable_covers(
        session, archive, sidecar, source_models, user
    )
    try:
        session.flush()
        for write in sorted(cover_writes, key=lambda value: value.cover.storage_key):
            source_covers.adopt_write(session, write)
        session.commit()
    except Exception:
        session.rollback()
        for write in cover_writes:
            source_covers.rollback_after_commit_failure(session, get_backend(), write)
        raise


def _restore_portable_covers(
    session: Session,
    archive: zipfile.ZipFile,
    sidecar: dict[str, Any] | None,
    source_models: dict[int, Model],
    user: User,
) -> list[source_covers.SourceCoverWrite]:
    """Restore sidecar covers through the private source-cover seam."""
    if sidecar is None:
        return []
    writes: list[source_covers.SourceCoverWrite] = []
    for model_row in sidecar["models"]:
        model = source_models.get(model_row["model_source_id"])
        if model is None or model.id is None:
            raise ValueError("portable_provenance_invalid")
        for source_data in model_row["sources"]:
            images = provenance_sidecar.source_images(source_data)
            if not images:
                continue
            source_query = select(ModelProvenanceSource).where(
                ModelProvenanceSource.model_id == model.id,
                ModelProvenanceSource.provider == source_data["provider"],
                ModelProvenanceSource.canonical_url == source_data["canonical_url"],
            )
            source_item_id = source_data["source_item_id"]
            source_query = source_query.where(
                ModelProvenanceSource.source_item_id.is_(None)
                if source_item_id is None
                else ModelProvenanceSource.source_item_id == source_item_id
            )
            sources = session.exec(source_query).all()
            if len(sources) != 1 or sources[0].id is None:
                raise ValueError("portable_provenance_invalid")
            source = sources[0]
            for position, cover_data in images:
                data = archive.read(cover_data["entry"])
                writes.append(
                    source_covers.prepare_put(
                        session,
                        get_backend(),
                        provenance_source_id=source.id,
                        actor_id=user.id,
                        data=data,
                        content_type=cover_data["content_type"],
                        position=position,
                    )
                )
    return writes
