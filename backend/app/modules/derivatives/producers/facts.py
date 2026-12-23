"""Writing what was measured or sliced into an Artifact's metadata."""

from __future__ import annotations

import zipfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from printstash_core.mesh.measurements import (
    VolumeNotCalculated,
    VolumeNotCalculatedCause,
)
from sqlmodel import Session, col, delete, select

from app.core.time import utcnow
from app.db.models import ArtifactMaterialRequirement, File, Metadata
from app.db.session import get_session_factory
from app.modules.library.volume_metadata import apply_volume
from app.modules.media.mesh_contracts import MeshMeasurements
from app.modules.media.sliced_archive import SlicedArchive, inspect_sliced_archive
from app.modules.media.three_mf_preview import EmbeddedGcodeError

from .. import records


def metadata_row(session: Session, file_id: int) -> Metadata:
    row = session.exec(select(Metadata).where(Metadata.file_id == file_id)).first()
    if row is None:
        row = Metadata(file_id=file_id)
        session.add(row)
    return row


def apply_measurements(meta: Metadata, measurements: MeshMeasurements) -> None:
    meta.bbox_x_mm = measurements.geometry.get("bbox_x_mm")
    meta.bbox_y_mm = measurements.geometry.get("bbox_y_mm")
    meta.bbox_z_mm = measurements.geometry.get("bbox_z_mm")
    count = measurements.geometry.get("triangle_count")
    meta.triangle_count = cast(int | None, count)
    apply_volume(meta, measurements.volume)


def sliced_archive(path: Path) -> SlicedArchive | None:
    """The archive's sliced plates, or ``None`` if it is not one.

    An archive that cannot be read is left to the ordinary reader, which
    reports what is wrong with it.
    """
    try:
        return inspect_sliced_archive(path)
    except EmbeddedGcodeError, zipfile.BadZipFile:
        return None


def sliced_output(file: File, sliced: SlicedArchive) -> dict[str, Any]:
    return {
        "geometry": sliced.geometry.value,
        "source_sha256": file.sha256,
        "archive_images": [asdict(image) for image in sliced.images],
    }


def publish_sliced_metadata(
    file_id: int, attempt: records.DerivativeAttempt, sliced: SlicedArchive
) -> None:
    with get_session_factory().scoped_session() as session:
        file, _ = records.claim_running(session, attempt)
        records.mark_ready(
            session,
            attempt,
            now=utcnow(),
            output={
                **sliced_output(file, sliced),
                "plate_metadata": sliced.plate_metadata,
            },
        )
        row = metadata_row(session, file_id)
        apply_volume(row, VolumeNotCalculated(VolumeNotCalculatedCause.NOT_APPLICABLE))
        row.bbox_x_mm = row.bbox_y_mm = row.bbox_z_mm = None
        row.triangle_count = None
        for name, value in sliced.metadata.items():
            setattr(row, name, value)
        session.add(row)
        session.commit()


def replace_material_requirements(
    session: Session, file_id: int, requirements: Any
) -> None:
    session.exec(
        delete(ArtifactMaterialRequirement).where(
            col(ArtifactMaterialRequirement.file_id) == file_id
        )
    )
    if not isinstance(requirements, list):
        return
    for requirement in requirements:
        if not isinstance(requirement, dict):
            continue
        material_type = requirement.get("material_type")
        if not isinstance(material_type, str) or not material_type.strip():
            continue
        session.add(
            ArtifactMaterialRequirement(
                file_id=file_id,
                tool_index=int(requirement.get("tool_index") or 0),
                material_type=material_type.strip(),
                color_hex=requirement.get("color_hex"),
            )
        )
