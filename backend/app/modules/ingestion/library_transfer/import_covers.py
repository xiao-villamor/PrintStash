"""Restoring the source images that an archive carries for its provenance.

Owns the last transaction over library rows: the images and whatever the caller stages
inside ``committed_with_covers``, which is the Print Jobs, commit together or not at all.

Every image is published before the first of those rows is written. A publication records
its own durable reservation on a second connection, and on SQLite that writer would wait
for ever on a caller that already holds the write lock. Until the commit no row points at
an image, so an import that stops leaves the visible covers as they were, and the
reservation lets the orphan sweep retire the bytes.
"""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlmodel import Session, col, select

from app.db.models import Model, ModelProvenanceSource, User
from app.modules.ingestion.library_transfer import provenance_sidecar
from app.modules.library import source_covers
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import abandon_publication


@contextmanager
def committed_with_covers(
    session: Session,
    archive: zipfile.ZipFile,
    sidecar: dict[str, Any] | None,
    source_models: dict[int, Model],
    user: User,
) -> Iterator[None]:
    """Publish the images of the sidecar, then commit them with the rows of the block.

    The session must have no uncommitted write on entry. A failure, in the block or in
    the commit, rolls the block back and retires every image published for it.
    """
    candidates: list[source_covers.SourceCoverCandidate] = []
    try:
        for source_id, position, cover_data in _portable_covers(
            session, sidecar, source_models
        ):
            candidates.append(
                source_covers.prepare_candidate(
                    session,
                    get_backend(),
                    provenance_source_id=source_id,
                    actor_id=user.id,
                    data=archive.read(cover_data["entry"]),
                    content_type=cover_data["content_type"],
                    position=position,
                )
            )
        yield
        for candidate in candidates:
            source_covers.attach_candidate(session, candidate)
        session.flush()
        for candidate in candidates:
            source_covers.adopt_candidate(session, candidate)
        session.commit()
    except BaseException:
        session.rollback()
        for candidate in candidates:
            abandon_publication(session, candidate.publication)
        raise


def _portable_covers(
    session: Session,
    sidecar: dict[str, Any] | None,
    source_models: dict[int, Model],
) -> list[tuple[int, int, dict[str, Any]]]:
    """Match each image of the sidecar to its imported source, ordered by both.

    A page captured by its URL alone, and again with its item id, is two sources in the
    sidecar. The library merges the first into the second when it meets them in that
    order. The images of the merged one then only fill the positions left free.
    """
    if sidecar is None:
        return []
    covers: dict[tuple[int, int], dict[str, Any]] = {}
    merged: dict[tuple[int, int], dict[str, Any]] = {}
    for model_row in sidecar["models"]:
        model = source_models.get(model_row["model_source_id"])
        if model is None or model.id is None:
            raise ValueError("portable_provenance_invalid")
        for source_data in model_row["sources"]:
            images = provenance_sidecar.source_images(source_data)
            if not images:
                continue
            page = session.exec(
                select(ModelProvenanceSource)
                .where(
                    ModelProvenanceSource.model_id == model.id,
                    ModelProvenanceSource.provider == source_data["provider"],
                    ModelProvenanceSource.canonical_url == source_data["canonical_url"],
                )
                .order_by(col(ModelProvenanceSource.id))
            ).all()
            source_item_id = source_data["source_item_id"]
            sources = [row for row in page if row.source_item_id == source_item_id]
            placed = covers
            if not sources and source_item_id is None:
                sources, placed = list(page[:1]), merged
            if len(sources) != 1 or sources[0].id is None:
                raise ValueError("portable_provenance_invalid")
            for position, cover_data in images:
                placed[sources[0].id, position] = cover_data
    return [
        (source_id, position, cover_data)
        for (source_id, position), cover_data in sorted(
            {**merged, **covers}.items(), key=lambda cover: cover[0]
        )
    ]
