"""What an exported sidecar says about where the library's Artifacts came from.

Owns the reads behind ``provenance.json`` and its shape: each source with its fields,
its latest capture, its Artifact links and its images. It names the archive entry of
every image and reads the image once to declare its hash. Nothing here writes to the
database.

An import refuses a whole archive over one source it cannot read, and an export is often
the only backup. So every source is read back with the import's own reader before it is
written. The library can hold what the sidecar cannot say: a capture lists every file of
its page, also those never imported, in Trash, purged, or linked to another Model. Such a
source is described by the files that travel and by its current fields. One that is still
unreadable is left out, and the log says how many were.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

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
from app.modules.ingestion.library_transfer import (
    archive_rules,
    provenance_contexts,
    provenance_sidecar,
)
from app.modules.ingestion.library_transfer.export_manifest import ExportedManifest
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)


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
    session: Session, visible_ids: SelectOfScalar[int], library: ExportedManifest
) -> ExportedProvenance:
    """Describe the provenance of the Models in ``library``, the rows of ``visible_ids``."""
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
    narrowed = left_out = 0
    for model in library.models:
        assert model.id is not None
        portable_sources: list[dict[str, Any]] = []
        for source in sources_by_model.get(model.id, []):
            portable_source = _readable_source(
                source, relations, library.artifacts.get(model.id, []), portable_sources
            )
            if portable_source is None:
                left_out += 1
                continue
            recorded = relations.latest_captures[source.id].snapshot_sha256
            if portable_source["latest_capture"]["snapshot_sha256"] != recorded:
                narrowed += 1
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
            portable_sources.append(portable_source)
        if portable_sources:
            provenance_models.append(
                {"model_source_id": model.id, "sources": portable_sources}
            )
    if narrowed or left_out:
        logger.warning(
            "library export: %d provenance sources name only the exported files, "
            "%d were left out",
            narrowed,
            left_out,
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


def _readable_source(
    source: ModelProvenanceSource,
    relations: _SourceRelations,
    artifacts: list[dict[str, object]],
    accepted: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Describe one source so that an import can read it next to the ``accepted`` ones.

    The latest capture travels as it was recorded when it fits what the archive holds.
    ``None`` means that no description can be read. That includes a source without a
    capture, whose adapter version is never invented, and one whose Artifacts all stay.
    """
    latest = relations.latest_captures.get(source.id)
    links = relations.links.get(source.id, [])
    if latest is None or not links:
        return None
    snapshot = json.loads(latest.snapshot_json)
    fields = relations.fields.get(source.id, [])

    def describe(
        content: dict[str, Any], digest: str, described: list[ArtifactProvenanceLink]
    ) -> dict[str, Any] | None:
        portable = _portable_source(
            source, fields, latest.adapter_version, content, digest, described
        )
        readable = _reads_back([*accepted, portable], source.model_id, artifacts)
        return portable if readable else None

    recorded = describe(snapshot, latest.snapshot_sha256, links)
    if recorded is not None:
        return recorded
    travelling: dict[str, ArtifactProvenanceLink] = {}
    for link in sorted(links, key=lambda link: link.id or 0, reverse=True):
        if (
            link.source_file_id is not None
            and link.source_file_id not in travelling
            and all(link.file_id != other.file_id for other in travelling.values())
            and describe(*_current_snapshot(source, fields, snapshot, [link]), [link])
        ):
            travelling[link.source_file_id] = link
    if not travelling:
        return None
    current = [travelling[file_id] for file_id in sorted(travelling)]
    return describe(*_current_snapshot(source, fields, snapshot, current), current)


def _reads_back(
    sources: list[dict[str, Any]], model_id: int, artifacts: list[dict[str, object]]
) -> bool:
    """Whether an import accepts these sources for a Model with these Artifacts."""
    try:
        provenance_contexts.provenance_contexts(
            {
                "format": provenance_sidecar.PROVENANCE_FORMAT,
                "models": [{"model_source_id": model_id, "sources": sources}],
            },
            {"models": [{"source_id": model_id, "artifacts": artifacts}]},
        )
    except ValueError:
        return False
    return True


def _current_snapshot(
    source: ModelProvenanceSource,
    fields: list[ModelProvenanceField],
    latest: dict[str, Any],
    links: list[ArtifactProvenanceLink],
) -> tuple[dict[str, Any], str]:
    """Describe the source as the library holds it now, and return it with its hash.

    It names only the files of ``links``. The profiles come from the ``latest`` capture.
    """
    file_ids = {link.source_file_id for link in links}
    snapshot: dict[str, Any] = {
        "provider": source.provider,
        "canonical_url": source.canonical_url,
        "source_item_id": source.source_item_id,
        "source_revision": source.source_revision,
        "tags": json.loads(source.tags_json),
        "fields": {
            field.field_name: {
                "origin": field.captured_origin,
                "value": json.loads(field.captured_value_json),
            }
            for field in fields
            if field.captured_at is not None
        },
        "files": [
            {
                "source_selection_id": link.source_file_id,
                "source_file_id": link.source_file_id,
                "source_filename": link.source_filename,
            }
            for link in links
        ],
    }
    if "profiles" in latest:
        snapshot["profiles"] = {
            file_id: profile
            for file_id, profile in latest["profiles"].items()
            if file_id in file_ids
        }
    return snapshot, provenance_contexts.snapshot_digest(snapshot)


def _portable_source(
    source: ModelProvenanceSource,
    fields: list[ModelProvenanceField],
    adapter_version: str,
    snapshot: dict[str, Any],
    snapshot_sha256: str,
    links: list[ArtifactProvenanceLink],
) -> dict[str, Any]:
    portable_source: dict[str, Any] = {
        "source_id": source.id,
        "provider": source.provider,
        "source_item_id": source.source_item_id,
        "canonical_url": source.canonical_url,
        "source_revision": source.source_revision,
        "fields": _captured_fields(fields),
        "latest_capture": {
            "adapter_version": adapter_version,
            "snapshot": snapshot,
            "snapshot_sha256": snapshot_sha256,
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
    overrides = _uncaptured_overrides(fields)
    if overrides:
        portable_source["overrides"] = overrides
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
