"""The optional ``provenance.json`` sidecar and the source images it declares.

Owns the sidecar versions, its reading, the images that belong to each source and the
check of their bytes. Everything here runs before the first database or storage write.
The sidecar versions are independent of the manifest's.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from typing import Any

from app.modules.ingestion.library_transfer import archive_rules
from app.modules.ingestion.library_transfer.manifest import PortableManifest

PROVENANCE_FORMAT = "printstash-provenance-v2"
LEGACY_PROVENANCE_FORMAT = "printstash-provenance-v1"


def read_sidecar(
    archive: zipfile.ZipFile, manifest: PortableManifest
) -> dict[str, Any] | None:
    """Validate the optional portable sidecar before any storage/DB write."""
    names = [info.filename for info in archive.infolist()]
    if names.count("manifest.json") != 1 or names.count("provenance.json") > 1:
        raise ValueError("portable_manifest_invalid")
    if "provenance.json" not in names:
        return None
    info = archive.getinfo("provenance.json")
    if info.is_dir() or info.file_size > archive_rules.MAX_MANIFEST_BYTES:
        raise ValueError("portable_provenance_invalid")
    try:
        raw = archive.read(info)
        sidecar = json.loads(raw)
    except json.JSONDecodeError, UnicodeDecodeError:
        raise ValueError("portable_provenance_invalid") from None
    if (
        not isinstance(sidecar, dict)
        or sidecar.get("format") not in {PROVENANCE_FORMAT, LEGACY_PROVENANCE_FORMAT}
        or not isinstance(sidecar.get("models"), list)
    ):
        raise ValueError("portable_provenance_invalid")
    manifest_ids = {model.source_id for model in manifest.models}
    sidecar_ids = [
        row.get("model_source_id") for row in sidecar["models"] if isinstance(row, dict)
    ]
    if (
        len(sidecar_ids) != len(sidecar["models"])
        or len(sidecar_ids) != len(set(sidecar_ids))
        or not set(sidecar_ids) <= manifest_ids
    ):
        raise ValueError("portable_provenance_invalid")
    return sidecar


def source_images(source: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    """Read legacy primary cover plus explicitly positioned gallery images."""
    result = [(0, source["cover"])] if "cover" in source else []
    images = source.get("images", [])
    if not isinstance(images, list):
        raise ValueError("portable_provenance_invalid")
    seen = {0}
    for image in images:
        if not isinstance(image, dict):
            raise ValueError("portable_provenance_invalid")
        position = image.get("position")
        if (
            not isinstance(position, int)
            or isinstance(position, bool)
            or position <= 0
            or position in seen
        ):
            raise ValueError("portable_provenance_invalid")
        seen.add(position)
        result.append(
            (
                position,
                {key: value for key, value in image.items() if key != "position"},
            )
        )
    return result


def appended_images[Image](
    kept: list[tuple[int, Image]], extra: list[tuple[int, Image]]
) -> list[tuple[int, Image]]:
    """Add the images of a merged source behind those of the source that stays.

    Its cover becomes the cover only when the other source has none.
    """
    images = dict(kept)
    for position, image in sorted(extra, key=lambda item: item[0]):
        if position != 0 or 0 in images:
            position = max(images, default=0) + 1
        images[position] = image
    return sorted(images.items(), key=lambda item: item[0])


def validate_cover_members(
    archive: zipfile.ZipFile, sidecar: dict[str, Any] | None
) -> None:
    """Preflight portable cover relationships and bytes before any writes.

    One page may be several sources, but only one of them may hold a given position.
    """
    if sidecar is None:
        return
    seen_entries: set[str] = set()
    for model_row in sidecar["models"]:
        if not isinstance(model_row, dict) or not isinstance(
            model_row.get("sources"), list
        ):
            raise ValueError("portable_provenance_invalid")
        seen_positions: set[tuple[str, int]] = set()
        for source in model_row["sources"]:
            if not isinstance(source, dict):
                raise ValueError("portable_provenance_invalid")
            page = json.dumps(
                [
                    source.get("provider"),
                    source.get("source_item_id"),
                    source.get("source_item_id") or source.get("canonical_url"),
                ]
            )
            for position, cover in source_images(source):
                if (page, position) in seen_positions:
                    raise ValueError("portable_provenance_invalid")
                seen_positions.add((page, position))
                if not isinstance(cover, dict) or set(cover) != {
                    "entry",
                    "content_type",
                    "size_bytes",
                    "sha256",
                }:
                    raise ValueError("portable_provenance_invalid")
                entry = cover["entry"]
                content_type = cover["content_type"]
                size_bytes = cover["size_bytes"]
                expected_sha256 = cover["sha256"]
                if (
                    not isinstance(entry, str)
                    or not archive_rules.safe_entry(entry)
                    or not entry.startswith("covers/")
                    or not isinstance(content_type, str)
                    or content_type != "image/webp"
                    or not isinstance(size_bytes, int)
                    or isinstance(size_bytes, bool)
                    or size_bytes < 0
                    or size_bytes > archive_rules.MAX_COVER_BYTES
                    or not isinstance(expected_sha256, str)
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256)
                ):
                    raise ValueError("portable_provenance_invalid")
                if (
                    entry in seen_entries
                    or sum(info.filename == entry for info in archive.infolist()) != 1
                ):
                    raise ValueError("portable_provenance_invalid")
                seen_entries.add(entry)
                try:
                    info = archive.getinfo(entry)
                except KeyError as exc:
                    raise ValueError("portable_provenance_invalid") from exc
                if info.is_dir() or info.file_size != size_bytes:
                    raise ValueError("portable_provenance_invalid")
                digest = hashlib.sha256()
                actual_size = 0
                with archive.open(info) as stream:
                    while chunk := stream.read(archive_rules.HASH_CHUNK_SIZE):
                        actual_size += len(chunk)
                        if actual_size > size_bytes:
                            raise ValueError("portable_provenance_invalid")
                        digest.update(chunk)
                if (
                    actual_size != size_bytes
                    or digest.hexdigest() != expected_sha256.lower()
                ):
                    raise ValueError("portable_provenance_invalid")
