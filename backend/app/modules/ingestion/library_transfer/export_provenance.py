"""What an exported sidecar says about where the library's Artifacts came from.

Owns the reads behind ``provenance.json`` and its shape: each source with its fields,
its latest capture, its Artifact links and its images. It names the archive entry of
every image and reads the image once to declare its hash. Nothing here writes to the
database.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.db.models import (
    ArtifactProvenanceLink,
    Model,
    ModelProvenanceField,
    ModelProvenanceSource,
    ModelSourceCover,
    ProvenanceCapture,
)
from app.modules.ingestion.library_transfer import archive_rules
from app.modules.storage.storage_backend.runtime import get_backend


@dataclass(frozen=True)
class ExportedProvenance:
    """The Models of a sidecar ready to encode, with the images that go beside it."""

    models: list[dict[str, Any]]
    cover_entries: list[tuple[ModelSourceCover, str]]


@dataclass(frozen=True)
class _SourceRelations:
    """The rows that belong to the exported sources, keyed by source id."""

    fields: dict[int, list[ModelProvenanceField]]
    links: dict[int, list[ArtifactProvenanceLink]]
    covers: dict[int, list[ModelSourceCover]]
    latest_captures: dict[int, ProvenanceCapture]


def build_provenance(
    session: Session, visible_ids: SelectOfScalar[int], models: Sequence[Model]
) -> ExportedProvenance:
    """Describe the provenance of ``models``, which are the rows of ``visible_ids``."""
    sources_by_model: defaultdict[int, list[ModelProvenanceSource]] = defaultdict(list)
    source_scope = select(ModelProvenanceSource).where(
        col(ModelProvenanceSource.model_id).in_(visible_ids)
    )
    for source in session.exec(source_scope):
        sources_by_model[source.model_id].append(source)
    relations = _source_relations(
        session, source_scope, any_exported=bool(sources_by_model)
    )
    provenance_models: list[dict[str, Any]] = []
    cover_entries: list[tuple[ModelSourceCover, str]] = []
    for model in models:
        portable_sources: list[dict[str, Any]] = []
        for source in sources_by_model.get(model.id, []):
            portable_source = _portable_source(source, relations)
            if portable_source is None:
                continue
            for cover in relations.covers.get(source.id, []):
                cover_entry = (
                    f"covers/{model.id}-{source.id}"
                    f"{'-' + str(cover.position) if cover.position else ''}.webp"
                )
                portable_image = _portable_image(cover, cover_entry)
                cover_entries.append((cover, cover_entry))
                if cover.position == 0:
                    portable_source["cover"] = portable_image
                else:
                    portable_source.setdefault("images", []).append(
                        {**portable_image, "position": cover.position}
                    )
            overrides = _uncaptured_overrides(relations.fields.get(source.id, []))
            if overrides:
                portable_source["overrides"] = overrides
            portable_sources.append(portable_source)
        if portable_sources:
            provenance_models.append(
                {"model_source_id": model.id, "sources": portable_sources}
            )
    return ExportedProvenance(models=provenance_models, cover_entries=cover_entries)


def _source_relations(
    session: Session,
    source_scope: SelectOfScalar[ModelProvenanceSource],
    *,
    any_exported: bool,
) -> _SourceRelations:
    source_ids = source_scope.with_only_columns(col(ModelProvenanceSource.id))
    fields_by_source: defaultdict[int, list[ModelProvenanceField]] = defaultdict(list)
    links_by_source: defaultdict[int, list[ArtifactProvenanceLink]] = defaultdict(list)
    covers_by_source: defaultdict[int, list[ModelSourceCover]] = defaultdict(list)
    latest_by_source: dict[int, ProvenanceCapture] = {}
    if any_exported:
        for field in session.exec(
            select(ModelProvenanceField).where(
                col(ModelProvenanceField.provenance_source_id).in_(source_ids)
            )
        ):
            fields_by_source[field.provenance_source_id].append(field)
        for link in session.exec(
            select(ArtifactProvenanceLink)
            .where(col(ArtifactProvenanceLink.provenance_source_id).in_(source_ids))
            .order_by(col(ArtifactProvenanceLink.file_id))
        ):
            links_by_source[link.provenance_source_id].append(link)
        for cover in session.exec(
            select(ModelSourceCover)
            .where(col(ModelSourceCover.provenance_source_id).in_(source_ids))
            .order_by(col(ModelSourceCover.position))
        ):
            covers_by_source[cover.provenance_source_id].append(cover)
        newest_capture = (
            select(col(ProvenanceCapture.id))
            .where(ProvenanceCapture.provenance_source_id == ModelProvenanceSource.id)
            .order_by(
                col(ProvenanceCapture.captured_at).desc(), col(ProvenanceCapture.id)
            )
            .limit(1)
            .correlate(ModelProvenanceSource)
            .scalar_subquery()
        )
        for capture in session.exec(
            select(ProvenanceCapture).where(
                col(ProvenanceCapture.id).in_(
                    source_scope.with_only_columns(
                        newest_capture, maintain_column_froms=True
                    )
                )
            )
        ):
            latest_by_source[capture.provenance_source_id] = capture
    return _SourceRelations(
        fields=fields_by_source,
        links=links_by_source,
        covers=covers_by_source,
        latest_captures=latest_by_source,
    )


def _portable_source(
    source: ModelProvenanceSource, relations: _SourceRelations
) -> dict[str, Any] | None:
    """Describe one source, or ``None`` when it has no Artifact provenance to restore.

    That is the case without a capture or without an Artifact link. An adapter version
    is never invented for an older source row created by hand.
    """
    latest = relations.latest_captures.get(source.id)
    links = relations.links.get(source.id, [])
    if latest is None or not links:
        return None
    portable_source: dict[str, Any] = {
        "source_id": source.id,
        "provider": source.provider,
        "source_item_id": source.source_item_id,
        "canonical_url": source.canonical_url,
        "source_revision": source.source_revision,
        "fields": _captured_fields(relations.fields.get(source.id, [])),
        "latest_capture": {
            "adapter_version": latest.adapter_version,
            "snapshot": json.loads(latest.snapshot_json),
            "snapshot_sha256": latest.snapshot_sha256,
        },
        "artifact_links": [
            {
                "artifact_source_id": link.file_id,
                "source_file_id": link.source_file_id,
                "source_filename": link.source_filename,
                "container_entry_path": link.container_entry_path,
                "source_revision": link.source_revision,
                "blob_sha256": link.blob_sha256,
            }
            for link in links
        ],
    }
    if any(
        not archive_rules.safe_provenance_reference(link.container_entry_path)
        for link in links
    ):
        raise ValueError("portable_provenance_invalid")
    return portable_source


def _captured_fields(fields: list[ModelProvenanceField]) -> list[dict[str, object]]:
    """Describe the fields that a provider captured.

    A field that only has an override stores an empty string as its captured value and
    no capture time. That placeholder is not a captured value, so it never travels as
    one: the capture contract rejects empty strings.
    """
    return [
        {
            "field_name": field.field_name,
            "captured_value": json.loads(field.captured_value_json),
            "captured_origin": field.captured_origin,
            "user_value": json.loads(field.user_value_json)
            if field.user_value_json is not None
            else None,
            "user_override_set": field.user_override_set,
        }
        for field in fields
        if field.captured_at is not None
    ]


def _uncaptured_overrides(
    fields: list[ModelProvenanceField],
) -> list[dict[str, object]]:
    """Describe the overrides of fields that no provider captured.

    The sidecar carries them under an optional key, so a sidecar without any keeps the
    original schema.
    """
    return [
        {
            "field_name": field.field_name,
            "user_value": json.loads(field.user_value_json)
            if field.user_value_json is not None
            else None,
        }
        for field in fields
        if field.captured_at is None and field.user_override_set
    ]


def _portable_image(cover: ModelSourceCover, entry: str) -> dict[str, object]:
    if cover.size_bytes < 0 or cover.size_bytes > archive_rules.MAX_COVER_BYTES:
        raise ValueError("archive_blob_hash_mismatch")
    return {
        "entry": entry,
        "content_type": cover.content_type,
        "size_bytes": cover.size_bytes,
        "sha256": hashlib.sha256(
            get_backend().read_bytes(cover.storage_key)
        ).hexdigest(),
    }
