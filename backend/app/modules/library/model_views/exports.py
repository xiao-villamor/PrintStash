"""Library metadata export projections."""

from __future__ import annotations

import csv
import io
import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Select
from sqlalchemy.orm import class_mapper, lazyload
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import (
    SENTINEL_MODEL_HASH,
    ArtifactProvenanceLink,
    Collection,
    File,
    FileType,
    Metadata,
    Model,
    ModelProvenanceSource,
    ModelSourceCover,
    ModelTagLink,
    ProvenanceCapture,
    Tag,
    User,
)
from app.db.scopes import live
from app.modules.printing.costing import cost_profiles
from app.schemas.models import (
    FileRead,
)

from .access import _apply_model_access
from .projections import (
    _file_tag_names,
    automatic_known_good,
    lazy_model_tags,
    metadata_read,
    thumb_url,
)

_EXPORT_CSV_FIELDS = [
    "model_id",
    "model_name",
    "model_slug",
    "model_source_url",
    "collection",
    "tags",
    "file_id",
    "file_type",
    "version",
    "original_filename",
    "size_bytes",
    "sha256",
    "revision_label",
    "revision_status",
    "revision_notes",
    "is_recommended",
    "uploaded_at",
    "slicer_name",
    "slicer_version",
    "printer_model",
    "nozzle_diameter_mm",
    "layer_height_mm",
    "first_layer_height_mm",
    "infill_percent",
    "wall_loops",
    "top_shell_layers",
    "bottom_shell_layers",
    "support_material",
    "nozzle_temperature_c",
    "bed_temperature_c",
    "estimated_time_s",
    "filament_weight_g",
    "filament_length_mm",
    "filament_cost",
    "material_type",
    "material_brand",
    "bbox_x_mm",
    "bbox_y_mm",
    "bbox_z_mm",
    "volume_mm3",
    "triangle_count",
    "volume_state",
    "volume_unit",
    "volume_method",
    "volume_cause",
]


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def export_payload(session: Session, user: User) -> dict:
    """Describe every Model *user* can see, without its bytes or any secret."""
    scope = _apply_model_access(
        select(Model)
        .where(live(Model))
        .where(Model.hash != SENTINEL_MODEL_HASH)
        .order_by(col(Model.name).asc(), col(Model.id).asc()),
        session,
        user,
    )
    collection_rel = class_mapper(Model).get_property("collection_rel").class_attribute
    model_rows = session.exec(
        scope.options(lazy_model_tags(), lazyload(collection_rel))
    ).all()
    models = _model_entries(session, model_rows, scope) if model_rows else []
    return {
        "export_version": 2,
        "app": {"name": settings.app_name, "version": settings.app_version},
        "generated_at": utcnow().isoformat(),
        "contents": {
            "kind": "metadata_only",
            "includes": [
                "models",
                "collections",
                "tags",
                "stored file metadata",
                "slicer/mesh metadata",
                "G-code revision labels and outcomes",
                "provenance/source summaries and API references",
            ],
            "excludes": ["raw STL/3MF/G-code blobs", "secrets", "printer credentials"],
        },
        "counts": {
            "models": len(models),
            "files": sum(len(model["files"]) for model in models),
        },
        "models": models,
    }


def _model_entries(
    session: Session, model_rows: Sequence[Model], scope: SelectOfScalar[Model]
) -> list[dict]:
    """The exported form of *model_rows*, which are the Models *scope* selects.

    Everything attached to them is read through the scope as a subquery, so no
    statement binds one parameter per Model.
    """
    unordered = scope.order_by(None)
    model_ids = unordered.with_only_columns(col(Model.id))
    provenance = _provenance_by_model(session, model_ids)
    collections = _collection_paths(
        session, unordered.with_only_columns(col(Model.collection_id))
    )
    tags = _tag_names_by_model(session, model_ids)
    files = _file_entries_by_model(session, model_ids)
    return [
        {
            "id": model.id,
            "name": model.name,
            "slug": model.slug,
            "hash": model.hash,
            "collection": collections.get(model.collection_id),
            "collection_id": model.collection_id,
            "description": model.description,
            "source_url": model.source_url,
            "tags": tags.get(model.id or 0, []),
            "thumbnail_url": thumb_url(model),
            "created_at": model.created_at.isoformat(),
            "updated_at": model.updated_at.isoformat(),
            "files": files.get(model.id or 0, []),
            "active_design_version_id": model.active_design_version_id,
            "provenance": {
                "schema_version": 2,
                "sources": provenance.get(model.id or 0, []),
            },
        }
        for model in model_rows
    ]


def _provenance_by_model(
    session: Session, model_ids: Select[int | None]
) -> dict[int, list[dict[str, object]]]:
    """Where each Model came from: its sources with their captures and images."""
    sources = session.exec(
        select(ModelProvenanceSource)
        .where(col(ModelProvenanceSource.model_id).in_(model_ids))
        .order_by(
            col(ModelProvenanceSource.model_id).asc(),
            col(ModelProvenanceSource.id).asc(),
        )
    ).all()
    if not sources:
        return {}
    source_ids = select(col(ModelProvenanceSource.id)).where(
        col(ModelProvenanceSource.model_id).in_(model_ids)
    )
    captures: defaultdict[int, list[ProvenanceCapture]] = defaultdict(list)
    for capture in session.exec(
        select(ProvenanceCapture)
        .where(col(ProvenanceCapture.provenance_source_id).in_(source_ids))
        .order_by(col(ProvenanceCapture.captured_at).desc())
    ).all():
        captures[capture.provenance_source_id].append(capture)
    links: defaultdict[int, list[ArtifactProvenanceLink]] = defaultdict(list)
    for link in session.exec(
        select(ArtifactProvenanceLink)
        .where(col(ArtifactProvenanceLink.provenance_source_id).in_(source_ids))
        .order_by(col(ArtifactProvenanceLink.file_id).asc())
    ).all():
        links[link.provenance_source_id].append(link)
    images: defaultdict[int, list[ModelSourceCover]] = defaultdict(list)
    for image in session.exec(
        select(ModelSourceCover)
        .where(col(ModelSourceCover.provenance_source_id).in_(source_ids))
        .order_by(col(ModelSourceCover.position))
    ).all():
        images[image.provenance_source_id].append(image)

    entries: defaultdict[int, list[dict[str, object]]] = defaultdict(list)
    for source in sources:
        assert source.id is not None
        entries[source.model_id].append(
            {
                "id": source.id,
                "provider": source.provider,
                "source_item_id": source.source_item_id,
                "canonical_url": source.canonical_url,
                "source_revision": source.source_revision,
                "tags": json.loads(source.tags_json),
                "captures": [_capture_entry(row) for row in captures[source.id]],
                "artifacts": [_artifact_entry(row) for row in links[source.id]],
                **_image_entries(source, images[source.id]),
            }
        )
    return entries


def _capture_entry(capture: ProvenanceCapture) -> dict[str, object]:
    return {
        "snapshot_sha256": capture.snapshot_sha256,
        "adapter_version": capture.adapter_version,
        "source_revision": capture.source_revision,
        "captured_at": capture.captured_at.isoformat(),
    }


def _artifact_entry(link: ArtifactProvenanceLink) -> dict[str, object]:
    return {
        "artifact_id": link.file_id,
        "artifact_api_ref": f"/api/v1/files/{link.file_id}/download",
        "source_file_id": link.source_file_id,
        "source_filename": link.source_filename,
        "source_revision": link.source_revision,
        "blob_sha256": link.blob_sha256,
    }


def _image_entries(
    source: ModelProvenanceSource, images: Sequence[ModelSourceCover]
) -> dict[str, object]:
    """The source's cover, and its gallery when it has one.

    Every reference is a path a client can call. A storage key is internal.
    """
    cover_ref = f"/api/v1/models/{source.model_id}/provenance/{source.id}/cover"
    cover = next((image for image in images if image.position == 0), None)
    entries: dict[str, object] = {
        "cover": {
            "api_ref": cover_ref,
            "content_api_ref": f"{cover_ref}/content",
            "content_type": cover.content_type,
            "size_bytes": cover.size_bytes,
            "updated_at": cover.updated_at.isoformat(),
        }
        if cover is not None
        else None
    }
    if images:
        entries["images"] = [
            {
                "position": image.position,
                "content_api_ref": f"{cover_ref}/content?position={image.position}",
                "content_type": image.content_type,
                "size_bytes": image.size_bytes,
                "updated_at": image.updated_at.isoformat(),
            }
            for image in images
        ]
    return entries


def _collection_paths(
    session: Session, collection_ids: Select[int | None]
) -> dict[int | None, str]:
    return dict(
        session.exec(
            select(col(Collection.id), col(Collection.path)).where(
                col(Collection.id).in_(collection_ids)
            )
        ).all()
    )


def _tag_names_by_model(
    session: Session, model_ids: Select[int | None]
) -> dict[int, list[str]]:
    names: defaultdict[int, list[str]] = defaultdict(list)
    for model_id, name in session.exec(
        select(ModelTagLink.model_id, Tag.name)
        .join(Tag, col(Tag.id) == col(ModelTagLink.tag_id))
        .where(col(ModelTagLink.model_id).in_(model_ids))
        .order_by(col(ModelTagLink.model_id).asc(), col(Tag.name).asc())
    ).all():
        if model_id is not None:
            names[model_id].append(name)
    return names


def _file_entries_by_model(
    session: Session, model_ids: Select[int | None]
) -> dict[int, list[dict]]:
    """Live Artifacts by version. G-code revisions are numbered within a Design
    Version, as in the detail."""
    profiles = cost_profiles(session)
    rows = session.exec(
        select(File, Metadata)
        .where(col(File.model_id).in_(model_ids))
        .where(live(File))
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .order_by(col(File.model_id).asc(), col(File.version).asc())
    ).all()
    if not rows:
        return {}
    tags = _file_tag_names(
        session,
        select(col(File.id)).where(col(File.model_id).in_(model_ids), live(File)),
    )
    automatic = automatic_known_good(session, model_ids)
    entries: defaultdict[int, list[dict]] = defaultdict(list)
    gcode_revisions: Counter[int] = Counter()
    for file, metadata in rows:
        assert file.id is not None
        revision = None
        if file.file_type == FileType.GCODE:
            gcode_revisions[file.design_version_id] += 1
            revision = gcode_revisions[file.design_version_id]
        entries[file.model_id].append(
            FileRead(
                id=file.id,
                model_id=file.model_id,
                design_version_id=file.design_version_id,
                original_filename=file.original_filename,
                file_type=file.file_type,
                version=file.version,
                gcode_revision_number=revision,
                size_bytes=file.size_bytes,
                sha256=file.sha256,
                revision_label=file.revision_label,
                revision_status=file.revision_status,
                revision_status_automatic=file.id in automatic,
                revision_notes=file.revision_notes,
                is_recommended=file.is_recommended,
                is_external=file.is_external,
                uploaded_at=file.uploaded_at,
                tags=tags.get(file.id, []),
                metadata=metadata_read(session, metadata, profiles)
                if metadata
                else None,
            ).model_dump(mode="json")
        )
    return entries


def _csv_cell(value: Any) -> Any:
    """Render a CSV cell, preserving a legitimate ``0`` / ``False``.

    A plain ``value or ""`` collapses real zeros — 0 % infill (vase mode), a
    0 °C unheated bed, 0 top-shell layers (open-top print) — into blanks. Only
    ``None`` (genuinely absent) should become an empty cell.
    """
    return "" if value is None else value


def export_csv(payload: dict) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=_EXPORT_CSV_FIELDS)
    writer.writeheader()
    for model in payload["models"]:
        tags = ",".join(model["tags"])
        for file_row in model["files"]:
            metadata = file_row.get("metadata") or {}
            volume = metadata["volume_measurement"] if metadata else None
            writer.writerow(
                {
                    "model_id": model["id"],
                    "model_name": model["name"],
                    "model_slug": model["slug"],
                    "model_source_url": model.get("source_url") or "",
                    "collection": model.get("collection") or "",
                    "tags": tags,
                    "file_id": file_row["id"],
                    "file_type": file_row["file_type"],
                    "version": file_row["version"],
                    "original_filename": file_row["original_filename"],
                    "size_bytes": file_row["size_bytes"],
                    "sha256": file_row["sha256"],
                    "revision_label": file_row.get("revision_label") or "",
                    "revision_status": file_row.get("revision_status") or "",
                    "revision_notes": file_row.get("revision_notes") or "",
                    "is_recommended": file_row["is_recommended"],
                    "uploaded_at": file_row["uploaded_at"],
                    "slicer_name": _csv_cell(metadata.get("slicer_name")),
                    "slicer_version": _csv_cell(metadata.get("slicer_version")),
                    "printer_model": _csv_cell(metadata.get("printer_model")),
                    "nozzle_diameter_mm": _csv_cell(metadata.get("nozzle_diameter_mm")),
                    "layer_height_mm": _csv_cell(metadata.get("layer_height_mm")),
                    "first_layer_height_mm": _csv_cell(
                        metadata.get("first_layer_height_mm")
                    ),
                    "infill_percent": _csv_cell(metadata.get("infill_percent")),
                    "wall_loops": _csv_cell(metadata.get("wall_loops")),
                    "top_shell_layers": _csv_cell(metadata.get("top_shell_layers")),
                    "bottom_shell_layers": _csv_cell(
                        metadata.get("bottom_shell_layers")
                    ),
                    "support_material": _csv_cell(metadata.get("support_material")),
                    "nozzle_temperature_c": _csv_cell(
                        metadata.get("nozzle_temperature_c")
                    ),
                    "bed_temperature_c": _csv_cell(metadata.get("bed_temperature_c")),
                    "estimated_time_s": _csv_cell(metadata.get("estimated_time_s")),
                    "filament_weight_g": _csv_cell(metadata.get("filament_weight_g")),
                    "filament_length_mm": _csv_cell(metadata.get("filament_length_mm")),
                    "filament_cost": _csv_cell(metadata.get("filament_cost")),
                    "material_type": _csv_cell(metadata.get("material_type")),
                    "material_brand": _csv_cell(metadata.get("material_brand")),
                    "bbox_x_mm": _csv_cell(metadata.get("bbox_x_mm")),
                    "bbox_y_mm": _csv_cell(metadata.get("bbox_y_mm")),
                    "bbox_z_mm": _csv_cell(metadata.get("bbox_z_mm")),
                    "volume_mm3": _csv_cell(metadata.get("volume_mm3")),
                    "triangle_count": _csv_cell(metadata.get("triangle_count")),
                    "volume_state": _csv_cell(
                        volume["state"] if volume is not None else None
                    ),
                    "volume_unit": _csv_cell(
                        volume["unit"] if volume is not None else None
                    ),
                    "volume_method": _csv_cell(
                        volume["method"] if volume is not None else None
                    ),
                    "volume_cause": _csv_cell(
                        volume["cause"] if volume is not None else None
                    ),
                }
            )
    return out.getvalue()
