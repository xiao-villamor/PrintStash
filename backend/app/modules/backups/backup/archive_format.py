"""Persisted archive format parsing and validation."""

from __future__ import annotations

import gzip
import hashlib
import json
import tarfile
import zlib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import IO, Any, BinaryIO

import app.modules.backups.backup.contracts as _contracts_module
from app.core.logging import get_logger
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)

_EVIDENCE_VERSIONS = {
    _contracts_module._LEGACY_MANIFEST_V2,
    _contracts_module.MANIFEST_VERSION,
}

_CORRUPTION = (
    tarfile.TarError,
    gzip.BadGzipFile,
    zlib.error,
    EOFError,
    ValueError,
    RecursionError,
)


class _RestoreRefusal(StrEnum):
    MANIFEST = "backup_manifest_invalid"
    IDENTITY = "backup_storage_namespace_mismatch"


@dataclass(frozen=True)
class _ManifestDefect:
    """One broken structural rule: what verification names, what restore raises."""

    member: str
    refusal: _RestoreRefusal = _RestoreRefusal.MANIFEST


@dataclass(frozen=True)
class _MemberEvidence:
    """The size and digest a manifest declares for one member."""

    size: int
    sha256: str


@dataclass(frozen=True)
class _ManifestStructure:
    """What a manifest declares, judged without consulting the current storage.

    ``entries`` keeps the first declaration of every member, defective or not,
    so verification can still report on its bytes.
    """

    version: str
    entries: dict[str, dict]
    defects: tuple[_ManifestDefect, ...]


def _parse_manifest(content: bytes) -> dict | None:
    try:
        manifest = json.loads(content.decode("utf-8"))
    except ValueError, RecursionError:
        return None
    return manifest if isinstance(manifest, dict) else None


def _created_at(manifest: dict) -> str | None:
    """The backup's date, or nothing: one undated copy breaks every listing."""
    value = manifest.get("created_at")
    if not isinstance(value, str):
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def _read_manifest(archive_path: Path) -> _contracts_module.BackupMeta | None:
    with gzip.open(archive_path, "rb") as gz:
        with tarfile.open(fileobj=gz, mode="r|") as tar:
            for member in tar:
                if member.name == "manifest.json":
                    f = tar.extractfile(member)
                    if f is None:
                        return None
                    manifest = _parse_manifest(f.read())
                    if manifest is None:
                        return None
                    created_at = _created_at(manifest)
                    if created_at is None:
                        return None
                    return _contracts_module.BackupMeta(
                        # ``.stem`` only strips ``.gz`` from ``*.tar.gz`` and
                        # would leave a ``.tar`` suffix on the id, so the id here
                        # would not match the one ``create_backup`` returns.
                        id=archive_path.name.removesuffix(".tar.gz").rsplit("-", 1)[-1],
                        created_at=created_at,
                        size_bytes=archive_path.stat().st_size,
                        storage_backend=manifest.get("storage_backend", "local"),
                        file_count=manifest.get("file_count", 0),
                        app_version=manifest.get("app_version", "unknown"),
                        path=str(archive_path),
                        location="local",
                    )
    return None


def _read_manifest_from_stream(body: Any) -> _contracts_module.BackupMeta | None:
    """Read the first manifest from an S3 body without draining the archive.

    Backup creation writes ``manifest.json`` as the first tar member.  The
    stream mode therefore lets listing release the response after a small,
    bounded read instead of downloading and validating the entire archive.
    Full member/hash/SQLite validation belongs to explicit verification and
    recovery paths.
    """
    with gzip.GzipFile(fileobj=body, mode="rb") as gz:
        with tarfile.open(fileobj=gz, mode="r|") as tar:
            first = next(iter(tar), None)
            if first is None or first.name != "manifest.json" or not first.isfile():
                return None
            stream = tar.extractfile(first)
            if stream is None:
                return None
            parsed = _parse_manifest(stream.read())
            if parsed is None:
                return None
            created_at = _created_at(parsed)
            if created_at is None:
                return None
            return _contracts_module.BackupMeta(
                id="",
                created_at=created_at,
                size_bytes=0,
                storage_backend=str(parsed.get("storage_backend", "local")),
                file_count=int(parsed.get("file_count", 0)),
                app_version=str(parsed.get("app_version", "unknown")),
                path="",
                location="s3",
            )


def _unsafe_member_name(name: str) -> bool:
    path = PurePosixPath(name)
    return path.is_absolute() or ".." in path.parts or not name or "\\" in name


def _sha256_stream(source: BinaryIO) -> str:
    digest = hashlib.sha256()
    while chunk := source.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def _sha256_path(path: Path) -> str:
    with path.open("rb") as source:
        return _sha256_stream(source)


def _sha256_key(key: str) -> str:
    digest = hashlib.sha256()
    for chunk in get_backend().stream_chunks(key):
        digest.update(chunk)
    return digest.hexdigest()


def _has_member(tar: tarfile.TarFile, name: str) -> bool:
    try:
        tar.getmember(name)
        return True
    except KeyError:
        return False


def _database_evidence(manifest: dict) -> _MemberEvidence | None:
    """What the manifest declares about its database, when it declares it well.

    Archives written before the declaration existed have none. A malformed one
    is a manifest defect, which ``_manifest_structure`` reports.
    """
    declared = manifest.get("database")
    if not isinstance(declared, dict):
        return None
    size, sha256 = declared.get("size"), declared.get("sha256")
    if type(size) is not int or size < 0 or not _is_sha256(sha256):
        return None
    return _MemberEvidence(size=size, sha256=str(sha256))


def _restore_key_map(tar: tarfile.TarFile) -> dict[str, str]:
    """Return the arcname → original storage key map from the archive manifest.

    Empty for legacy archives that predate the map; callers fall back to the
    arcname transform in that case.
    """
    if not _has_member(tar, "manifest.json"):
        return {}
    f = tar.extractfile("manifest.json")
    if f is None:
        return {}
    try:
        manifest = json.loads(f.read().decode("utf-8"))
    except ValueError, UnicodeDecodeError:
        return {}
    result: dict[str, str] = {}
    for entry in manifest.get("files", []):
        if not isinstance(entry, dict):
            continue
        member = entry.get("member", entry.get("arc"))
        key = entry.get("key")
        if isinstance(member, str) and isinstance(key, str):
            result[member] = key
    return result


def read_archive_manifest(archive_path: Path) -> dict:
    """Read the restore manifest of an archive the caller has verified.

    The container is not read to its end again: the caller binds the bytes by
    digest, and that comparison is what reports a change since verification.
    """
    with tarfile.open(archive_path, "r:gz") as archive:
        manifest, _, _ = _restore_prerequisites(archive, archive.getmembers())
    return manifest


def _read_restore_archive(
    archive: tarfile.TarFile,
) -> tuple[dict, dict[str, dict], tuple[tarfile.TarInfo, dict] | None]:
    """Check the container and all restore prerequisites before staging any bytes."""
    return _restore_prerequisites(archive, _whole_archive_members(archive))


def _restore_prerequisites(
    archive: tarfile.TarFile, members: list[tarfile.TarInfo]
) -> tuple[dict, dict[str, dict], tuple[tarfile.TarInfo, dict] | None]:
    if any(_unsafe_member(member) for member in members):
        raise RuntimeError(_RestoreRefusal.MANIFEST.value)
    manifest, entries = _restore_manifest_entries(archive)
    telemetry = _telemetry_member(archive, manifest)
    counts = Counter(member.name for member in members)
    if counts["db.sqlite3"] != 1 or not archive.getmember("db.sqlite3").isfile():
        raise RuntimeError(_RestoreRefusal.MANIFEST.value)
    database = _database_evidence(manifest)
    if database is not None and archive.getmember("db.sqlite3").size != database.size:
        raise RuntimeError("backup_member_size_mismatch")
    if str(manifest["version"]) in _EVIDENCE_VERSIONS and (
        _undeclared_members(members, entries)
        or any(counts[name] != 1 for name in entries)
        or any(not member.isfile() and member.name in entries for member in members)
    ):
        raise RuntimeError(_RestoreRefusal.MANIFEST.value)
    return manifest, entries, telemetry


def _whole_archive_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """List an archive's members, having read its container to the end.

    ``tarfile`` stops at the end-of-archive marker. The gzip checksum and length
    come after it, so a stream whose bytes changed would otherwise go unnoticed.
    Every release pads the marker with zeros and writes nothing else there.
    """
    members = archive.getmembers()
    container = archive.fileobj
    assert container is not None
    container.seek(archive.offset)
    while chunk := container.read(1024 * 1024):
        if chunk.strip(b"\0"):
            raise tarfile.ReadError("data after the last archive member")
    return members


def _unsafe_member(member: tarfile.TarInfo) -> bool:
    return _unsafe_member_name(member.name) or member.issym() or member.islnk()


def _undeclared_members(
    members: list[tarfile.TarInfo], entries: dict[str, dict]
) -> list[str]:
    """Regular members a v2 or later archive carries without accounting for them."""
    from app.modules.analytics.telemetry_archive import ARTIFACT

    known = {"manifest.json", "db.sqlite3", ARTIFACT, *entries}
    return [
        member.name
        for member in members
        if member.isfile() and member.name not in known
    ]


def _load_manifest(tar: tarfile.TarFile) -> dict | None:
    """Return the archive's only manifest, or ``None`` when it has no usable one."""
    manifests = [
        member for member in tar.getmembers() if member.name == "manifest.json"
    ]
    if len(manifests) != 1 or not manifests[0].isfile():
        return None
    source = tar.extractfile(manifests[0])
    if source is None:
        return None
    return _parse_manifest(source.read())


def _manifest_structure(manifest: dict) -> _ManifestStructure:
    """Apply every manifest rule that holds whatever storage is configured.

    Verification and restore both judge a manifest here, so neither can accept
    a shape the other refuses. The version is compared as text once: a numeric
    ``3`` answers to the same rules as ``"3"``.
    """
    version = str(manifest.get("version"))
    defects: list[_ManifestDefect] = []
    entries: dict[str, dict] = {}
    if version not in _contracts_module._SUPPORTED_MANIFEST_VERSIONS:
        defects.append(_ManifestDefect("version"))
    if version == _contracts_module.MANIFEST_VERSION and (
        not isinstance(manifest.get("provider_id"), str)
        or not isinstance(manifest.get("transport"), str)
        or not isinstance(manifest.get("namespace"), (str, type(None)))
        or not isinstance(manifest.get("namespaces"), list)
        or any(not isinstance(value, str) for value in manifest["namespaces"])
    ):
        defects.append(_ManifestDefect("manifest.json"))
    if "database" in manifest and _database_evidence(manifest) is None:
        defects.append(_ManifestDefect("db.sqlite3"))
    declared = manifest.get("files")
    if not isinstance(declared, list):
        defects.append(_ManifestDefect("files"))
        return _ManifestStructure(version, entries, tuple(defects))

    keys: set[str] = set()
    for entry in declared:
        member = (
            entry.get("member", entry.get("arc")) if isinstance(entry, dict) else None
        )
        if not isinstance(member, str):
            defects.append(_ManifestDefect("files"))
            continue
        if member in entries:
            defects.append(_ManifestDefect(member))
            continue
        entries[member] = entry
        key = entry.get("key")
        if (
            not isinstance(key, str)
            or key in keys
            or _unsafe_member_name(member)
            or not member.startswith("files/")
        ):
            defects.append(_ManifestDefect(member))
        elif version in _EVIDENCE_VERSIONS and not _has_entry_evidence(version, entry):
            defects.append(_ManifestDefect(member, _RestoreRefusal.IDENTITY))
        if isinstance(key, str):
            keys.add(key)
    if version in _EVIDENCE_VERSIONS and (
        type(manifest.get("file_count")) is not int
        or manifest["file_count"] != len(declared)
    ):
        defects.append(_ManifestDefect("file_count"))
    if not defects and version in _EVIDENCE_VERSIONS:
        defects.extend(_identity_conflicts(version, manifest, entries))
    return _ManifestStructure(version, entries, tuple(defects))


def _has_entry_evidence(version: str, entry: dict) -> bool:
    """Whether a v2 or later entry carries all the evidence its version writes."""
    identity = ["provider", "namespace"]
    if version == _contracts_module.MANIFEST_VERSION:
        identity += ["provider_id", "transport"]
    size = entry.get("size")
    return (
        all(isinstance(entry.get(name), str) for name in identity)
        and type(size) is int
        and size >= 0
        and _is_sha256(entry.get("sha256"))
    )


def _identity_conflicts(
    version: str, manifest: dict, entries: dict[str, dict]
) -> list[_ManifestDefect]:
    """Contradictions that leave no storage the archive could be restored to."""
    conflicts: list[_ManifestDefect] = []
    if version == _contracts_module.MANIFEST_VERSION:
        namespaces = sorted({entry["namespace"] for entry in entries.values()})
        if manifest["namespaces"] != namespaces or manifest.get("namespace") != (
            namespaces[0] if len(namespaces) == 1 else None
        ):
            conflicts.append(_ManifestDefect("manifest.json", _RestoreRefusal.IDENTITY))
    provider = next((entry["provider"] for entry in entries.values()), None)
    for member, entry in entries.items():
        if entry["provider"] != provider or (
            version == _contracts_module.MANIFEST_VERSION
            and (
                entry["provider_id"] != manifest["provider_id"]
                or entry["transport"] != manifest["transport"]
            )
        ):
            conflicts.append(_ManifestDefect(member, _RestoreRefusal.IDENTITY))
    return conflicts


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _restore_manifest_entries(tar: tarfile.TarFile) -> tuple[dict, dict[str, dict]]:
    """Read and validate manifest metadata before any destination is written."""
    manifest = _load_manifest(tar)
    if manifest is None:
        raise RuntimeError(_RestoreRefusal.MANIFEST.value)
    structure = _manifest_structure(manifest)
    if structure.defects:
        raise RuntimeError(structure.defects[0].refusal.value)
    _require_current_storage(manifest, structure)
    return manifest, structure.entries


def _require_current_storage(manifest: dict, structure: _ManifestStructure) -> None:
    """Refuse a well-formed manifest that belongs to some other storage."""
    backend = get_backend()
    for entry in structure.entries.values():
        _validate_restore_key(entry["key"])
        if structure.version in _EVIDENCE_VERSIONS and (
            entry["namespace"] != backend.namespace_for(entry["key"])
            or entry["provider"] != backend.backend_name
        ):
            raise RuntimeError(_RestoreRefusal.IDENTITY.value)
    if structure.version == _contracts_module.MANIFEST_VERSION and (
        manifest["provider_id"]
        != str(getattr(backend, "provider_id", backend.backend_name))
        or manifest["transport"]
        != str(getattr(backend, "transport", backend.backend_name))
    ):
        raise RuntimeError(_RestoreRefusal.IDENTITY.value)


def _validate_restore_key(key: str) -> None:
    """Delegate destination policy to the active storage backend."""
    try:
        get_backend().validate_restore_key(key)
    except Exception as exc:
        raise RuntimeError("backup_restore_key_outside_storage") from exc


def _telemetry_member(tar: tarfile.TarFile, manifest: dict):
    """Validate declaration, membership and length of the optional ledger."""
    from app.modules.analytics.telemetry_archive import ARTIFACT

    members = [member for member in tar.getmembers() if member.name == ARTIFACT]
    if "analytics_telemetry" not in manifest:
        if members:
            raise RuntimeError("backup_telemetry_invalid")
        return None
    metadata = manifest["analytics_telemetry"]
    if (
        not isinstance(metadata, dict)
        or type(metadata.get("size")) is not int
        or type(metadata.get("rows")) is not int
        or metadata["size"] < 0
        or metadata["rows"] < 0
        or not _is_sha256(metadata.get("sha256"))
        or len(members) != 1
        or not members[0].isfile()
        or members[0].size != metadata["size"]
    ):
        raise RuntimeError("backup_telemetry_invalid")
    return members[0], metadata


class _DigestedLines:
    """A member read line by line while its digest accumulates.

    Rewinding a compressed archive decompresses it again from its start, so the
    rows and the digest come from one pass.
    """

    def __init__(self, stream: IO[bytes]) -> None:
        self._stream = stream
        self._digest = hashlib.sha256()

    def readline(self, size: int, /) -> bytes:
        line = self._stream.readline(size)
        self._digest.update(line)
        return line

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def _verify_telemetry_member(tar: tarfile.TarFile, manifest: dict) -> None:
    """Refuse a ledger restore could not install: its bytes, rows or count."""
    from app.modules.analytics.telemetry_archive import validate_ledger

    declared = _telemetry_member(tar, manifest)
    if declared is None:
        return
    member, metadata = declared
    stream = tar.extractfile(member)
    if stream is None:
        raise RuntimeError("backup_telemetry_invalid")
    with stream:
        lines = _DigestedLines(stream)
        validate_ledger(lines, metadata["rows"])
    if lines.hexdigest() != metadata["sha256"]:
        raise RuntimeError("backup_telemetry_invalid")
