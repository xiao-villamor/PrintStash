"""How a source of a Model is described so that an import can read it.

Owns the choices between what the library holds and what the sidecar can say. An import
refuses a whole archive over one source it cannot read, and an export is often the only
backup, so every description is read back with the import's own reader first.

The two disagree in three ways. A capture lists every file of its page, also those never
imported, in Trash, purged, or linked to another Model: such a source is described by the
files that travel and by its current fields. The reader accepts one link per file of a
page, but the files unpacked from one ZIP share theirs: the other links travel in more
entries of the same page, which an import joins again. And a page captured by its URL
alone, and again with its item id, is two sources that the library merges when it meets
them: they are merged here by the same rule. Nothing here reads or writes the database.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace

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

type JsonObject = dict[str, object]
type LinkKey = tuple[int, str | None, str]


@dataclass(frozen=True)
class SourceField:
    """One field, with ``captured`` as the snapshot states it when a provider gave it.

    A field that only has an override stores an empty string as its captured value and
    no capture time. That placeholder never travels: the capture contract rejects it.
    """

    name: str
    captured: JsonObject | None
    override_set: bool
    user_value: object

    @classmethod
    def from_row(cls, row: ModelProvenanceField) -> SourceField:
        return cls(
            name=row.field_name,
            captured=(
                {
                    "origin": row.captured_origin,
                    "value": json.loads(row.captured_value_json),
                }
                if row.captured_at is not None
                else None
            ),
            override_set=row.user_override_set,
            user_value=(
                json.loads(row.user_value_json)
                if row.user_value_json is not None
                else None
            ),
        )


@dataclass(frozen=True)
class SourceRecord:
    """One source as the library holds it, with everything that belongs to it."""

    source: ModelProvenanceSource
    tags: list[str]
    fields: list[SourceField]
    links: list[ArtifactProvenanceLink]
    images: list[tuple[int, ModelSourceCover]]
    capture: ProvenanceCapture | None
    profiles: JsonObject | None
    merged: bool = False

    @classmethod
    def from_rows(
        cls,
        source: ModelProvenanceSource,
        fields: Sequence[ModelProvenanceField],
        links: list[ArtifactProvenanceLink],
        covers: Sequence[ModelSourceCover],
        capture: ProvenanceCapture | None,
    ) -> SourceRecord:
        return cls(
            source=source,
            tags=json.loads(source.tags_json),
            fields=[SourceField.from_row(row) for row in fields],
            links=links,
            images=[(cover.position, cover) for cover in covers],
            capture=capture,
            profiles=(
                json.loads(capture.snapshot_json).get("profiles")
                if capture is not None
                else None
            ),
        )


@dataclass(frozen=True)
class PortableSource:
    """The sidecar entries of one source, and what they do not say as recorded.

    The first entry describes the source, and the caller adds its images there. Without
    entries the source does not travel. ``changed`` is true when it was merged or no
    longer states its latest capture. ``dropped_links`` counts the exported Artifacts'
    links that no entry can carry.
    """

    entries: list[JsonObject]
    changed: bool
    dropped_links: int


class RepeatAllowance:
    """How many bytes of repeated captures one sidecar may still hold.

    An extra entry repeats its capture, so that an import adds none to the history. Long
    texts over many files would grow the sidecar past what an import accepts, so entries
    beyond the allowance leave the fields to the first one.
    """

    def __init__(self) -> None:
        self._remaining = archive_rules.MAX_MANIFEST_BYTES // 4

    def covers(self, entry: JsonObject) -> bool:
        self._remaining -= len(json.dumps(entry))
        return self._remaining >= 0


def merge_pages(records: list[SourceRecord]) -> list[SourceRecord]:
    """Merge each URL-only source into the source of the same page with an item id."""
    stable = {
        (record.source.provider, record.source.canonical_url): record
        for record in reversed(records)
        if record.source.source_item_id is not None
    }
    merged: dict[int | None, SourceRecord] = {}
    for record in records:
        page = (record.source.provider, record.source.canonical_url)
        if record.source.source_item_id is not None:
            merged.setdefault(record.source.id, record)
        elif page in stable:
            target = stable[page].source.id
            merged[target] = _merge(merged.get(target, stable[page]), record)
        else:
            merged[record.source.id] = record
    return list(merged.values())


def _merge(target: SourceRecord, obsolete: SourceRecord) -> SourceRecord:
    """Merge as the library does: ``target`` wins, and gains what only the other has.

    Every image of the other one is kept, behind those of ``target``.
    """
    fields = {field.name: field for field in target.fields}
    for field in obsolete.fields:
        current = fields.setdefault(field.name, field)
        if field.override_set and not current.override_set:
            fields[field.name] = replace(
                current, override_set=True, user_value=field.user_value
            )
    profiles = {**(obsolete.profiles or {}), **(target.profiles or {})}
    return SourceRecord(
        source=target.source,
        tags=target.tags or obsolete.tags,
        fields=list(fields.values()),
        links=[*obsolete.links, *target.links],
        images=provenance_sidecar.appended_images(target.images, obsolete.images),
        capture=target.capture or obsolete.capture,
        profiles=profiles or target.profiles,
        merged=True,
    )


def describe(
    record: SourceRecord,
    artifacts: dict[int, provenance_contexts.ProvenArtifact],
    taken: set[LinkKey],
    allowance: RepeatAllowance,
) -> PortableSource:
    """Describe one source of a Model whose exported ``artifacts`` are given by id.

    A sidecar may state each link only once. A source can hold the same one twice, after
    its page was captured with and without an item id, and the last one is kept.
    ``taken`` holds the links that the other sources of the Model already state, and
    gains those of this source. A source without a capture does not travel, since its
    adapter version is never invented, and neither does one whose Artifacts all stay.
    """
    links = list(
        {
            _link_key(link): link for link in record.links if link.file_id in artifacts
        }.values()
    )
    bare = replace(record, fields=[])
    readable = [
        link
        for link in sorted(links, key=lambda link: link.id or 0, reverse=True)
        if _link_key(link) not in taken
        and _entry(bare, [link], artifacts, record.source.id) is not None
    ]
    entries: list[JsonObject] = []
    stated: list[ArtifactProvenanceLink] = []
    for group in _one_link_per_file(readable):
        source_id = -(group[0].id or 0) if entries else record.source.id
        entry = _entry(record, group, artifacts, source_id)
        if entry is not None and entries and not allowance.covers(entry):
            entry = _entry(bare, group, artifacts, source_id)
        if entry is None:
            continue
        entries.append(entry)
        stated.extend(group)
    taken.update(_link_key(link) for link in stated)
    return PortableSource(
        entries=entries,
        changed=bool(entries)
        and (record.merged or not _states_latest_capture(record, entries[0])),
        dropped_links=len(links) - len(stated),
    )


def _link_key(link: ArtifactProvenanceLink) -> LinkKey:
    return (link.file_id, link.source_file_id, link.source_filename)


def _one_link_per_file(
    links: list[ArtifactProvenanceLink],
) -> list[list[ArtifactProvenanceLink]]:
    """Split links so that no group repeats an Artifact or a file of the page."""
    groups: list[dict[int, ArtifactProvenanceLink]] = []
    for link in links:
        group = next(
            (
                group
                for group in groups
                if link.file_id not in group
                and all(
                    link.source_file_id != other.source_file_id
                    for other in group.values()
                )
            ),
            None,
        )
        if group is None:
            groups.append({link.file_id: link})
        else:
            group[link.file_id] = link
    return [list(group.values()) for group in groups]


def _entry(
    record: SourceRecord,
    links: list[ArtifactProvenanceLink],
    artifacts: dict[int, provenance_contexts.ProvenArtifact],
    source_id: int | None,
) -> JsonObject | None:
    """Describe the source with these links, or ``None`` when no import can read it.

    The latest capture travels as it was recorded when it fits.
    """
    if record.capture is None:
        return None
    recorded: tuple[JsonObject, str] = (
        json.loads(record.capture.snapshot_json),
        record.capture.snapshot_sha256,
    )
    for snapshot, digest in (recorded, _current_snapshot(record, links)):
        entry = _portable_source(
            record, links, source_id, record.capture.adapter_version, snapshot, digest
        )
        if _reads_back(
            entry, {link.file_id: artifacts[link.file_id] for link in links}
        ):
            return entry
    return None


def _reads_back(
    entry: JsonObject, artifacts: dict[int, provenance_contexts.ProvenArtifact]
) -> bool:
    """Whether an import accepts this entry for a Model with these Artifacts."""
    try:
        provenance_contexts.provenance_contexts(
            {
                "format": provenance_sidecar.PROVENANCE_FORMAT,
                "models": [{"model_source_id": 1, "sources": [entry]}],
            },
            {(1, file_id): artifact for file_id, artifact in artifacts.items()},
        )
    except ValueError:
        return False
    return True


def _states_latest_capture(record: SourceRecord, entry: JsonObject) -> bool:
    stated = entry["latest_capture"]
    return (
        record.capture is not None
        and isinstance(stated, dict)
        and stated["snapshot_sha256"] == record.capture.snapshot_sha256
    )


def _current_snapshot(
    record: SourceRecord, links: list[ArtifactProvenanceLink]
) -> tuple[JsonObject, str]:
    """State the source as the library holds it now, and return that with its hash.

    It names only the files of ``links``.
    """
    file_ids = {link.source_file_id for link in links}
    snapshot: JsonObject = {
        "provider": record.source.provider,
        "canonical_url": record.source.canonical_url,
        "source_item_id": record.source.source_item_id,
        "source_revision": record.source.source_revision,
        "tags": record.tags,
        "fields": {
            field.name: field.captured
            for field in record.fields
            if field.captured is not None
        },
        "files": [
            {
                "source_selection_id": link.source_file_id,
                "source_file_id": link.source_file_id,
                "source_filename": link.source_filename,
            }
            for link in sorted(links, key=lambda link: link.source_file_id or "")
        ],
    }
    if record.profiles is not None:
        snapshot["profiles"] = {
            file_id: profile
            for file_id, profile in record.profiles.items()
            if file_id in file_ids
        }
    return snapshot, provenance_contexts.snapshot_digest(snapshot)


def _portable_source(
    record: SourceRecord,
    links: list[ArtifactProvenanceLink],
    source_id: int | None,
    adapter_version: str,
    snapshot: JsonObject,
    snapshot_sha256: str,
) -> JsonObject:
    """Encode one entry.

    The overrides of fields that no provider captured go under an optional key, so a
    sidecar without any keeps the original schema.
    """
    entry: JsonObject = {
        "source_id": source_id,
        "provider": record.source.provider,
        "source_item_id": record.source.source_item_id,
        "canonical_url": record.source.canonical_url,
        "source_revision": record.source.source_revision,
        "fields": [
            {
                "field_name": field.name,
                "captured_value": field.captured["value"],
                "captured_origin": field.captured["origin"],
                "user_value": field.user_value,
                "user_override_set": field.override_set,
            }
            for field in record.fields
            if field.captured is not None
        ],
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
    overrides = [
        {"field_name": field.name, "user_value": field.user_value}
        for field in record.fields
        if field.captured is None and field.override_set
    ]
    if overrides:
        entry["overrides"] = overrides
    return entry
