"""From a sidecar to the provenance that each imported Artifact receives.

Owns the strict reading of both sidecar versions. An archive comes from another
machine, so an unknown key is refused, every link must name an Artifact of the
manifest, and the hashes must agree. Otherwise one Model's provenance could attach to
another Model's bytes. This runs before any write and writes nothing: the library's
provenance module stays the only writer of sources, captures and links.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from printstash_core.imports import (
    CaptureContractError,
    CaptureManifest,
    CaptureManifestV2,
    parse_capture_manifest,
)

from app.db.models import FileType
from app.modules.ingestion.library_transfer import archive_rules
from app.modules.ingestion.library_transfer.manifest import PortableManifest
from app.modules.ingestion.library_transfer.provenance_sidecar import PROVENANCE_FORMAT
from app.modules.library import provenance
from app.modules.storage import storage

type ArtifactKey = tuple[int, int]
type ArtifactContext = tuple[provenance.ProvenanceContext, dict[str, object]]
type ProvenanceContexts = dict[ArtifactKey, list[ArtifactContext]]

_SOURCE_KEYS = {
    "source_id",
    "provider",
    "source_item_id",
    "canonical_url",
    "source_revision",
    "fields",
    "latest_capture",
    "artifact_links",
}
_LINK_KEYS = {
    "artifact_source_id",
    "source_file_id",
    "source_filename",
    "container_entry_path",
    "source_revision",
    "blob_sha256",
}


@dataclass(frozen=True)
class ProvenArtifact:
    """What an archive declares of the bytes that a provenance link must name."""

    sha256: str
    file_type: FileType
    size_bytes: int


type ProvenArtifacts = Mapping[ArtifactKey, ProvenArtifact]


def proven_artifacts(manifest: PortableManifest) -> ProvenArtifacts:
    """Return the Artifacts a link can name. One without a source id has no name."""
    return {
        (model.source_id, artifact.source_id): ProvenArtifact(
            sha256=artifact.sha256,
            file_type=artifact.file_type,
            size_bytes=artifact.size_bytes,
        )
        for model in manifest.models
        for artifact in model.artifacts
        if artifact.source_id is not None
    }


def provenance_contexts(
    sidecar: dict[str, Any] | None, artifacts: ProvenArtifacts
) -> ProvenanceContexts:
    """Return the contexts and user overrides of each Artifact, by source ids.

    The key is the Model's source id and the Artifact's source id. An archive without a
    sidecar has none.
    """
    if sidecar is None:
        return {}
    if sidecar.get("format") == PROVENANCE_FORMAT:
        return _current_contexts(sidecar, artifacts)
    return _legacy_contexts(sidecar, artifacts)


def _model_source_id(model_row: dict[str, Any]) -> int:
    if set(model_row) != {"model_source_id", "sources"} or not isinstance(
        model_row["sources"], list
    ):
        raise ValueError("portable_provenance_invalid")
    model_source_id = model_row["model_source_id"]
    if not isinstance(model_source_id, int) or isinstance(model_source_id, bool):
        raise ValueError("portable_provenance_invalid")
    return model_source_id


def _captured_fields(
    source: dict[str, Any],
) -> tuple[dict[str, dict[str, object]], dict[str, object]]:
    """Return the captured fields of a source, and the overrides of its user."""
    fields: dict[str, dict[str, object]] = {}
    overrides: dict[str, object] = {}
    for field in source["fields"]:
        if (
            not isinstance(field, dict)
            or set(field)
            != {
                "field_name",
                "captured_value",
                "captured_origin",
                "user_value",
                "user_override_set",
            }
            or not isinstance(field["field_name"], str)
            or field["field_name"] in fields
            or not isinstance(field["user_override_set"], bool)
        ):
            raise ValueError("portable_provenance_invalid")
        fields[field["field_name"]] = {
            "value": field["captured_value"],
            "origin": field["captured_origin"],
        }
        if field["user_override_set"]:
            overrides[field["field_name"]] = field["user_value"]
    raw_overrides = source.get("overrides", [])
    if not isinstance(raw_overrides, list):
        raise ValueError("portable_provenance_invalid")
    for override in raw_overrides:
        if (
            not isinstance(override, dict)
            or set(override) != {"field_name", "user_value"}
            or not isinstance(override["field_name"], str)
            or override["field_name"] not in provenance.PROVENANCE_FIELD_NAMES
            or override["field_name"] in overrides
        ):
            raise ValueError("portable_provenance_invalid")
        overrides[override["field_name"]] = override["user_value"]
    return fields, overrides


def _current_contexts(
    sidecar: dict[str, Any], artifacts: ProvenArtifacts
) -> ProvenanceContexts:
    """Build contexts that carry the full capture snapshot of each source.

    Each Artifact of a source receives the same capture manifest, so importing one
    member cannot silently collapse a multi-file source to a one-file history.
    """
    contexts: ProvenanceContexts = {}
    seen_sources: set[tuple[int, int]] = set()
    seen_links: set[tuple[int, int, str, str]] = set()
    for model_row in sidecar["models"]:
        model_source_id = _model_source_id(model_row)
        for source in model_row["sources"]:
            if not isinstance(source, dict) or not (
                _SOURCE_KEYS
                <= set(source)
                <= _SOURCE_KEYS | {"cover", "overrides", "images"}
            ):
                raise ValueError("portable_provenance_invalid")
            source_id = source.get("source_id")
            if not isinstance(source_id, int) or isinstance(source_id, bool):
                raise ValueError("portable_provenance_invalid")
            source_key = (model_source_id, source_id)
            if source_key in seen_sources:
                raise ValueError("portable_provenance_invalid")
            seen_sources.add(source_key)
            for artifact_source_id, context in _current_source_contexts(
                source, model_source_id, artifacts, seen_links
            ):
                contexts.setdefault((model_source_id, artifact_source_id), []).append(
                    context
                )
    return contexts


def _current_source_contexts(
    source: dict[str, Any],
    model_source_id: int,
    artifacts: ProvenArtifacts,
    seen_links: set[tuple[int, int, str, str]],
) -> list[tuple[int, ArtifactContext]]:
    """Check one source against its snapshot, and return a context per link.

    ``seen_links`` holds the links of the whole sidecar, because a link may appear only
    once in it.
    """
    snapshot = _checked_snapshot(source)
    fields, overrides = _captured_fields(source)
    if set(fields) != set(snapshot["fields"]):
        raise ValueError("portable_provenance_invalid")
    for field_name, value in snapshot["fields"].items():
        if (
            not isinstance(value, dict)
            or set(value) != {"origin", "value"}
            or fields[field_name] != value
        ):
            raise ValueError("portable_provenance_invalid")

    links = source["artifact_links"]
    if not links or any(
        not isinstance(link, dict) or set(link) != _LINK_KEYS for link in links
    ):
        raise ValueError("portable_provenance_invalid")
    raw_files, artifact_file_ids = _snapshot_files(
        snapshot, links, model_source_id, artifacts
    )
    capture_manifest = _snapshot_manifest(
        snapshot, source["latest_capture"]["adapter_version"], raw_files
    )
    contexts: list[tuple[int, ArtifactContext]] = []
    for link in links:
        artifact_source_id = link["artifact_source_id"]
        artifact = artifacts[(model_source_id, artifact_source_id)]
        if (
            link["source_file_id"] != artifact_file_ids[artifact_source_id]
            or not isinstance(link["source_filename"], str)
            or link["source_file_id"] is None
            or link["container_entry_path"] is not None
            and not isinstance(link["container_entry_path"], str)
            or not archive_rules.safe_provenance_reference(link["container_entry_path"])
            or link["source_revision"] is not None
            and not isinstance(link["source_revision"], str)
            or link["source_revision"] != source["source_revision"]
            or not isinstance(link["blob_sha256"], str)
            or link["blob_sha256"].lower() != artifact.sha256.lower()
        ):
            raise ValueError("portable_provenance_invalid")
        link_key = (
            model_source_id,
            artifact_source_id,
            link["source_file_id"],
            link["source_filename"],
        )
        if link_key in seen_links:
            raise ValueError("portable_provenance_invalid")
        seen_links.add(link_key)
        context = provenance.ProvenanceContext(
            manifest=capture_manifest,
            source_file_id=link["source_file_id"],
            source_filename=link["source_filename"],
            container_entry_path=link["container_entry_path"],
            blob_sha256=artifact.sha256,
            source_selection_id=artifact_file_ids[artifact_source_id],
            actor_id=None,
        )
        contexts.append((artifact_source_id, (context, overrides)))
    return contexts


def snapshot_digest(snapshot: dict[str, object]) -> str:
    """Return the hash that a sidecar must declare for this capture snapshot."""
    encoded = json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _checked_snapshot(source: dict[str, Any]) -> dict[str, Any]:
    """Return the capture snapshot once its hash and its source row agree with it.

    The hash is computed from a canonical encoding rather than trusted.
    """
    capture = source.get("latest_capture")
    if (
        not isinstance(capture, dict)
        or set(capture) != {"adapter_version", "snapshot", "snapshot_sha256"}
        or not isinstance(capture["snapshot"], dict)
        or not isinstance(capture["snapshot_sha256"], str)
        or not isinstance(source.get("fields"), list)
        or not isinstance(source.get("artifact_links"), list)
    ):
        raise ValueError("portable_provenance_invalid")
    snapshot = capture["snapshot"]
    snapshot_keys = {
        "provider",
        "canonical_url",
        "source_item_id",
        "source_revision",
        "tags",
        "fields",
        "files",
    }
    if "profiles" in snapshot:
        snapshot_keys.add("profiles")
    if set(snapshot) != snapshot_keys:
        raise ValueError("portable_provenance_invalid")
    if (
        not re.fullmatch(r"[0-9a-fA-F]{64}", capture["snapshot_sha256"])
        or snapshot_digest(snapshot) != capture["snapshot_sha256"].lower()
        or snapshot["provider"] != source.get("provider")
        or snapshot["canonical_url"] != source.get("canonical_url")
        or snapshot["source_item_id"] != source.get("source_item_id")
        or snapshot["source_revision"] != source.get("source_revision")
        or not isinstance(snapshot["tags"], list)
        or not isinstance(snapshot["fields"], dict)
        or not isinstance(snapshot["files"], list)
        or not snapshot["files"]
    ):
        raise ValueError("portable_provenance_invalid")
    return snapshot


def _snapshot_files(
    snapshot: dict[str, Any],
    links: list[dict[str, Any]],
    model_source_id: int,
    artifacts: ProvenArtifacts,
) -> tuple[list[dict[str, object]], dict[int, str]]:
    """Match each file of a snapshot to exactly one link and one Artifact.

    Returns the files as the capture contract describes them, and the source file id of
    each Artifact. A link that no snapshot file names is refused as well.
    """
    raw_files: list[dict[str, object]] = []
    artifact_file_ids: dict[int, str] = {}
    matched_artifacts: set[int] = set()
    for snapshot_file in snapshot["files"]:
        if (
            not isinstance(snapshot_file, dict)
            or set(snapshot_file)
            != {"source_selection_id", "source_file_id", "source_filename"}
            or not isinstance(snapshot_file["source_file_id"], str)
            or not isinstance(snapshot_file["source_selection_id"], str)
            or not isinstance(snapshot_file["source_filename"], str)
        ):
            raise ValueError("portable_provenance_invalid")
        matches = [
            link
            for link in links
            if link["source_file_id"] == snapshot_file["source_file_id"]
            and link["source_filename"] == snapshot_file["source_filename"]
        ]
        if len(matches) != 1:
            raise ValueError("portable_provenance_invalid")
        link = matches[0]
        artifact_source_id = link["artifact_source_id"]
        artifact = artifacts.get((model_source_id, artifact_source_id))
        if (
            not isinstance(artifact_source_id, int)
            or isinstance(artifact_source_id, bool)
            or artifact is None
            or artifact_source_id in matched_artifacts
        ):
            raise ValueError("portable_provenance_invalid")
        matched_artifacts.add(artifact_source_id)
        artifact_file_ids[artifact_source_id] = snapshot_file["source_file_id"]
        try:
            storage.validate_leaf_name(snapshot_file["source_filename"])
        except storage.UnsafeStorageComponent:
            raise ValueError("portable_provenance_invalid") from None
        raw_files.append(
            {
                "id": snapshot_file["source_file_id"],
                "name": snapshot_file["source_filename"],
                "file_type": artifact.file_type.value,
                "size": artifact.size_bytes,
            }
        )
    if matched_artifacts != {link["artifact_source_id"] for link in links}:
        raise ValueError("portable_provenance_invalid")
    return raw_files, artifact_file_ids


def _snapshot_manifest(
    snapshot: dict[str, Any], adapter_version: object, raw_files: list[dict[str, Any]]
) -> CaptureManifest:
    raw_manifest = {
        "schema_version": 3 if "profiles" in snapshot else 2,
        **({"profiles": snapshot["profiles"]} if "profiles" in snapshot else {}),
        "kind": "model_files",
        "source": {
            "provider": snapshot["provider"],
            "canonical_url": snapshot["canonical_url"],
            "source_item_id": snapshot["source_item_id"],
            "source_revision": snapshot["source_revision"],
            "adapter_version": adapter_version,
            "tags": snapshot["tags"],
            "fields": snapshot["fields"],
        },
        "files": raw_files,
        "selected_ids": [file["id"] for file in raw_files],
    }
    try:
        return parse_capture_manifest(raw_manifest)
    except CaptureContractError, TypeError, ValueError:
        raise ValueError("portable_provenance_invalid") from None


def _legacy_contexts(
    sidecar: dict[str, Any], artifacts: ProvenArtifacts
) -> ProvenanceContexts:
    """Build contexts from a v1 sidecar, which describes each link on its own."""
    contexts: ProvenanceContexts = {}
    seen_links: set[tuple[int, int, str | None, str]] = set()
    for model_row in sidecar["models"]:
        model_source_id = _model_source_id(model_row)
        for source in model_row["sources"]:
            if not isinstance(source, dict) or not (
                set(source) == _SOURCE_KEYS
                or set(source) == _SOURCE_KEYS | {"overrides"}
            ):
                raise ValueError("portable_provenance_invalid")
            capture = source["latest_capture"]
            if (
                not isinstance(capture, dict)
                or set(capture) != {"adapter_version", "snapshot"}
                or not isinstance(capture["snapshot"], dict)
                or not isinstance(source["fields"], list)
                or not isinstance(source["artifact_links"], list)
            ):
                raise ValueError("portable_provenance_invalid")
            fields, overrides = _captured_fields(source)
            for link in source["artifact_links"]:
                artifact_source_id, context = _legacy_link_context(
                    link, source, fields, model_source_id, artifacts, seen_links
                )
                contexts.setdefault((model_source_id, artifact_source_id), []).append(
                    (context, overrides)
                )
    return contexts


def _legacy_link_context(
    link: Any,
    source: dict[str, Any],
    fields: dict[str, dict[str, object]],
    model_source_id: int,
    artifacts: ProvenArtifacts,
    seen_links: set[tuple[int, int, str | None, str]],
) -> tuple[int, provenance.ProvenanceContext]:
    """Check one v1 link, and return its Artifact's source id with its context.

    An older export may carry no source file id. A stable synthetic one keeps the link
    addressable. ``seen_links`` holds the links of the whole sidecar.
    """
    if not isinstance(link, dict) or set(link) != _LINK_KEYS:
        raise ValueError("portable_provenance_invalid")
    artifact_source_id = link["artifact_source_id"]
    artifact = artifacts.get((model_source_id, artifact_source_id))
    if (
        artifact is None
        or not isinstance(artifact_source_id, int)
        or isinstance(artifact_source_id, bool)
        or not isinstance(link["source_filename"], str)
        or link["source_file_id"] is not None
        and not isinstance(link["source_file_id"], str)
        or link["container_entry_path"] is not None
        and not isinstance(link["container_entry_path"], str)
        or not archive_rules.safe_provenance_reference(link["container_entry_path"])
        or link["source_revision"] is not None
        and not isinstance(link["source_revision"], str)
        or not isinstance(link["blob_sha256"], str)
        or link["blob_sha256"].lower() != artifact.sha256.lower()
    ):
        raise ValueError("portable_provenance_invalid")
    try:
        storage.validate_leaf_name(link["source_filename"])
    except storage.UnsafeStorageComponent:
        raise ValueError("portable_provenance_invalid") from None
    source_file_id = link["source_file_id"] or f"portable-artifact-{artifact_source_id}"
    link_key = (
        model_source_id,
        artifact_source_id,
        link["source_file_id"],
        link["source_filename"],
    )
    if link_key in seen_links:
        raise ValueError("portable_provenance_invalid")
    seen_links.add(link_key)
    raw_manifest = {
        "schema_version": 2,
        "kind": "model_files",
        "source": {
            "provider": source["provider"],
            "canonical_url": source["canonical_url"],
            "source_item_id": source["source_item_id"],
            "source_revision": source["source_revision"],
            "adapter_version": source["latest_capture"]["adapter_version"],
            "fields": fields,
        },
        "files": [
            {
                "id": source_file_id,
                "name": link["source_filename"],
                "file_type": artifact.file_type.value,
                "size": artifact.size_bytes,
            }
        ],
        "selected_ids": [source_file_id],
    }
    try:
        capture_manifest = CaptureManifestV2.from_dict(raw_manifest)
    except CaptureContractError, TypeError, ValueError:
        raise ValueError("portable_provenance_invalid") from None
    return artifact_source_id, provenance.ProvenanceContext(
        manifest=capture_manifest,
        source_file_id=source_file_id,
        source_filename=link["source_filename"],
        container_entry_path=link["container_entry_path"],
        blob_sha256=artifact.sha256,
        source_selection_id=source_file_id,
        actor_id=None,
    )
