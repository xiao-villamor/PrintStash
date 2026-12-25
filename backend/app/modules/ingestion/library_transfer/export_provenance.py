"""What an exported sidecar says about where the library's Artifacts came from.

Owns the reads behind ``provenance.json`` and its shape: each source with its fields,
its latest capture, its Artifact links and its images. It names the archive entry of
every image and reads the image once to declare its hash. Nothing here writes to the
database.

The log says how many sources and links do not travel as the library holds them.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from typing import TypedDict

from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.logging import get_logger
from app.db.models import (
    ArtifactProvenanceLink,
    ModelProvenanceField,
    ModelProvenanceSource,
    ModelSourceCover,
    ProvenanceCapture,
)
from app.modules.ingestion.library_transfer import archive_rules, portable_sources
from app.modules.ingestion.library_transfer.export_manifest import ExportedManifest
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)


class ModelProvenance(TypedDict):
    """The sources of one Model, as the sidecar holds them."""

    model_source_id: int
    sources: list[portable_sources.JsonObject]


@dataclass(frozen=True)
class ExportedProvenance:
    """The Models of a sidecar ready to encode, with the images that go beside it."""

    models: list[ModelProvenance]
    cover_entries: list[tuple[ModelSourceCover, str]]


@dataclass(frozen=True)
class _SourceRelations:
    """The rows that belong to the exported sources, keyed by source id."""

    fields: dict[int, list[ModelProvenanceField]]
    links: dict[int, list[ArtifactProvenanceLink]]
    covers: dict[int, list[ModelSourceCover]]
    latest_captures: dict[int, ProvenanceCapture]

    def record(self, source: ModelProvenanceSource) -> portable_sources.SourceRecord:
        assert source.id is not None
        return portable_sources.SourceRecord.from_rows(
            source,
            self.fields.get(source.id, []),
            self.links.get(source.id, []),
            self.covers.get(source.id, []),
            self.latest_captures.get(source.id),
        )


def build_provenance(
    session: Session, visible_ids: SelectOfScalar[int], library: ExportedManifest
) -> ExportedProvenance:
    """Describe the provenance of the Models in ``library``, the rows of ``visible_ids``."""
    sources_by_model: defaultdict[int, list[ModelProvenanceSource]] = defaultdict(list)
    source_scope = select(ModelProvenanceSource).where(
        col(ModelProvenanceSource.model_id).in_(visible_ids)
    )
    for source in session.exec(source_scope.order_by(col(ModelProvenanceSource.id))):
        sources_by_model[source.model_id].append(source)
    relations = _source_relations(
        session, source_scope, any_exported=bool(sources_by_model)
    )
    allowance = portable_sources.RepeatAllowance()
    provenance_models: list[ModelProvenance] = []
    cover_entries: list[tuple[ModelSourceCover, str]] = []
    changed = left_out = dropped_links = 0
    for model in library.models:
        assert model.id is not None
        artifacts = library.artifacts.get(model.id, {})
        taken: set[portable_sources.LinkKey] = set()
        entries: list[portable_sources.JsonObject] = []
        for record in portable_sources.merge_pages(
            [relations.record(source) for source in sources_by_model[model.id]]
        ):
            portable = portable_sources.describe(record, artifacts, taken, allowance)
            dropped_links += portable.dropped_links
            if not portable.entries:
                left_out += 1
                continue
            changed += portable.changed
            images: list[dict[str, object]] = []
            for position, cover in record.images:
                cover_entry = (
                    f"covers/{model.id}-{record.source.id}"
                    f"{'-' + str(position) if position else ''}.webp"
                )
                portable_image = _portable_image(cover, cover_entry)
                cover_entries.append((cover, cover_entry))
                if position == 0:
                    portable.entries[0]["cover"] = portable_image
                else:
                    images.append({**portable_image, "position": position})
            if images:
                portable.entries[0]["images"] = images
            entries.extend(portable.entries)
        if entries:
            provenance_models.append({"model_source_id": model.id, "sources": entries})
    if changed or left_out or dropped_links:
        logger.warning(
            "library export: %d provenance sources changed to fit the archive, "
            "%d sources left out, %d file links left out",
            changed,
            left_out,
            dropped_links,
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
