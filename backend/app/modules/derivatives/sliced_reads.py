"""Read published plate estimates and meshless archive images for sliced Artifacts."""

import json
from collections.abc import Collection
from functools import lru_cache

from sqlalchemy import BindParameter, bindparam, cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Session, col
from sqlmodel import select as select_rows

from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeState,
    File,
    FileType,
)
from app.db.scopes import live
from app.modules.derivatives.kinds import recipes_for
from app.modules.media.sliced_archive import ArchiveImage, SlicedGeometry
from app.schemas.plates import GcodePlateMetadataRead


def plate_metadata(session: Session, file: File) -> list[GcodePlateMetadataRead]:
    """Return plate estimates from the current published metadata derivative."""
    assert file.id is not None
    return plate_metadata_for(session, [file]).get(file.id, [])


def plate_metadata_for(
    session: Session, files: Collection[File]
) -> dict[int, list[GcodePlateMetadataRead]]:
    """Plate estimates of several Artifacts, from one statement."""
    recipes = {
        file.id: recipes_for(file).get(DerivativeKind.METADATA)
        for file in files
        if file.id is not None
    }
    if not recipes:
        return {}
    rows = session.exec(
        select_rows(ArtifactDerivative).where(
            col(ArtifactDerivative.file_id).in_(recipes)
        )
    )
    return {
        row.file_id: [
            GcodePlateMetadataRead.model_validate(item)
            for item in json.loads(row.output_json).get("plate_metadata", [])
        ]
        for row in rows
        if row.kind is DerivativeKind.METADATA
        and row.state is DerivativeState.READY
        and row.recipe_version == recipes[row.file_id]
    }


def meshless_archive_rows(dialect: str, model_ids: BindParameter):
    """Select only publications that describe the Artifact's current bytes.

    *model_ids* is the caller's expanding bind parameter, so the statement keeps
    one structure while each read binds its own Models.
    """
    output = col(ArtifactDerivative.output_json)
    if dialect == "postgresql":
        document = cast(output, JSONB)
        geometry = document["geometry"].astext
        source_sha256 = document["source_sha256"].astext
    else:
        geometry = func.json_extract(output, "$.geometry")
        source_sha256 = func.json_extract(output, "$.source_sha256")
    requested = select(col(File.id)).where(
        col(File.model_id).in_(model_ids),
        col(File.file_type).in_((FileType.THREE_MF, FileType.GCODE)),
        live(File),
    )
    return (
        select(
            col(File.id).label("file_id"),
            col(File.model_id).label("model_id"),
            col(File.design_version_id).label("design_version_id"),
            col(File.sha256).label("sha256"),
            output.label("output"),
            col(File.version).label("file_version"),
            col(ArtifactDerivative.recipe_version).label("recipe_version"),
        )
        .select_from(ArtifactDerivative)
        .join(File, col(File.id) == col(ArtifactDerivative.file_id))
        .where(
            # Keying the publications by the requested Artifacts lets SQLite
            # use the (file_id, kind) key before it decodes any JSON, rather
            # than reading every Metadata publication in the catalog.
            col(ArtifactDerivative.file_id).in_(requested),
            col(ArtifactDerivative.kind) == DerivativeKind.METADATA,
            col(ArtifactDerivative.state) == DerivativeState.READY,
            geometry == SlicedGeometry.GCODE_ONLY.value,
            source_sha256 == col(File.sha256),
        )
    )


@lru_cache(maxsize=2)
def _meshless_archives_query(dialect: str):
    """Immutable statement structure; each read binds its own Models."""
    candidates = meshless_archive_rows(
        dialect, bindparam("archive_model_ids", expanding=True)
    ).subquery()
    return select(
        candidates.c.file_id,
        candidates.c.model_id,
        candidates.c.sha256,
        candidates.c.output,
    ).order_by(candidates.c.file_version.desc(), candidates.c.recipe_version.desc())


def meshless_archives(session: Session, model_ids: list[int]):
    rows = session.execute(
        _meshless_archives_query(session.get_bind().dialect.name),
        {"archive_model_ids": model_ids},
    )
    result: dict[int, tuple[int, str, tuple[ArchiveImage, ...]]] = {}
    for file_id, model_id, sha256, output in rows:
        data = json.loads(output)
        if (
            file_id is not None
            and file_id not in result
            and data.get("geometry") == SlicedGeometry.GCODE_ONLY.value
            and data.get("source_sha256") == sha256
        ):
            images = tuple(ArchiveImage(**image) for image in data["archive_images"])
            result[file_id] = (model_id, sha256, images)
    return result
