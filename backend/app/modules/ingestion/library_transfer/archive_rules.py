"""The limits and member rules that every portable library archive meets.

Owns the size limits, which the export checks against itself so that an install can
import what it exported, and the checks on one archive member: a name that stays
inside the archive, and bytes that match what the manifest declares.

``MAX_ENTRIES`` is a ceiling against hostile archives. An archive holds one entry per
Artifact, so the ceiling leaves room for the largest supported library.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import PurePosixPath

MAX_ENTRIES = 250_000
MAX_UNCOMPRESSED = 100 * 1024 * 1024 * 1024
MAX_MANIFEST_BYTES = 128 * 1024 * 1024
MAX_COVER_BYTES = 15 * 1024 * 1024
HASH_CHUNK_SIZE = 1024 * 1024


def safe_entry(name: str) -> bool:
    path = PurePosixPath(name)
    return not path.is_absolute() and ".." not in path.parts and "\\" not in name


def safe_provenance_reference(value: str | None) -> bool:
    """Allow only archive-relative link metadata, never URLs or credentials."""
    return value is None or (
        isinstance(value, str)
        and safe_entry(value)
        and "://" not in value
        and "?" not in value
        and "#" not in value
        and "\x00" not in value
    )


def validate_artifact_member(archive: zipfile.ZipFile, artifact: dict) -> None:
    """Validate one Artifact member without materializing its bytes in memory."""
    try:
        entry = str(artifact["entry"])
        expected_size = int(artifact["size_bytes"])
        expected_sha256 = str(artifact["sha256"]).lower()
        info = archive.getinfo(entry)
    except KeyError as exc:
        raise ValueError("archive_blob_missing") from exc
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_manifest") from exc

    if info.is_dir() or info.file_size != expected_size:
        raise ValueError("archive_blob_hash_mismatch")

    digest = hashlib.sha256()
    actual_size = 0
    with archive.open(info) as source:
        while chunk := source.read(HASH_CHUNK_SIZE):
            actual_size += len(chunk)
            if actual_size > expected_size:
                raise ValueError("archive_blob_hash_mismatch")
            digest.update(chunk)
    if actual_size != expected_size or digest.hexdigest() != expected_sha256:
        raise ValueError("archive_blob_hash_mismatch")
