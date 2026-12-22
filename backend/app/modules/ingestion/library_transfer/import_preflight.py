"""Everything an archive must prove before an import writes anything.

Owns the order of the checks: the size limits, the member names, the manifest, the
sidecar, the images, and the hash of every Artifact. An import that fails here leaves
no row and no stored byte behind.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from typing import Any

from app.modules.ingestion.library_transfer import (
    archive_rules,
    provenance_contexts,
    provenance_sidecar,
)
from app.modules.ingestion.library_transfer.manifest import (
    FORMAT,
    LEGACY_FORMAT,
    PortableManifest,
)
from app.modules.storage import storage


@dataclass(frozen=True)
class ValidatedArchive:
    """What a checked archive contains.

    ``has_standalone_compositions`` is false for an archive that has none at the top
    level. Such an archive may hold them below its Models, as part groups.
    """

    manifest: dict[str, Any]
    sidecar: dict[str, Any] | None
    contexts: provenance_contexts.ProvenanceContexts
    has_standalone_compositions: bool
    uncompressed_size: int
    artifact_count: int


def validate_archive(archive: zipfile.ZipFile) -> ValidatedArchive:
    """Check the whole archive, and return its manifest and provenance."""
    infos = archive.infolist()
    if (
        len(infos) > archive_rules.MAX_ENTRIES
        or sum(item.file_size for item in infos) > archive_rules.MAX_UNCOMPRESSED
    ):
        raise ValueError("archive_too_large")
    if any(not archive_rules.safe_entry(item.filename) for item in infos):
        raise ValueError("unsafe_archive_path")
    manifest, has_standalone_compositions = _read_manifest(archive)
    sidecar = provenance_sidecar.read_sidecar(archive, manifest)
    provenance_sidecar.validate_cover_members(archive, sidecar)
    for model_data in manifest["models"]:
        for artifact in model_data.get("artifacts", []):
            try:
                artifact["original_filename"] = storage.validate_leaf_name(
                    artifact["original_filename"]
                )
            except (KeyError, TypeError, storage.UnsafeStorageComponent) as exc:
                raise ValueError("portable_manifest_invalid") from exc
            archive_rules.validate_artifact_member(archive, artifact)
    contexts = provenance_contexts.provenance_contexts(sidecar, manifest)
    return ValidatedArchive(
        manifest=manifest,
        sidecar=sidecar,
        contexts=contexts,
        has_standalone_compositions=has_standalone_compositions,
        uncompressed_size=sum(item.file_size for item in infos),
        artifact_count=sum(
            len(model.get("artifacts", [])) for model in manifest["models"]
        ),
    )


def _read_manifest(archive: zipfile.ZipFile) -> tuple[dict[str, Any], bool]:
    """Return the manifest, and whether it has compositions at the top level.

    The size is checked on the declared length and again on the bytes read. The retired
    ``families`` member of older archives is dropped, and the rest stays importable.
    """
    try:
        manifest_info = archive.getinfo("manifest.json")
        if (
            manifest_info.is_dir()
            or manifest_info.file_size > archive_rules.MAX_MANIFEST_BYTES
        ):
            raise ValueError("portable_manifest_invalid")
        with archive.open(manifest_info) as manifest_file:
            manifest_bytes = manifest_file.read(archive_rules.MAX_MANIFEST_BYTES + 1)
        if len(manifest_bytes) > archive_rules.MAX_MANIFEST_BYTES:
            raise ValueError("portable_manifest_invalid")
        raw_manifest = json.loads(manifest_bytes)
        if not isinstance(raw_manifest, dict):
            raise ValueError("portable_manifest_invalid")
        has_standalone_compositions = bool(raw_manifest.get("multipart_models"))
        raw_manifest.pop("families", None)
        manifest = PortableManifest.model_validate(raw_manifest).model_dump(mode="json")
    except ValueError as exc:
        if str(exc) == "portable_manifest_invalid":
            raise
        raise ValueError("portable_manifest_invalid") from exc
    except (KeyError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("portable_manifest_invalid") from exc
    if manifest.get("format") not in {FORMAT, LEGACY_FORMAT} or not isinstance(
        manifest.get("models"), list
    ):
        raise ValueError("unsupported_archive_format")
    return manifest, has_standalone_compositions
