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
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import IO, Any

from app.core.logging import get_logger
from app.modules.backups.backup.contracts import BackupMeta
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)

MANIFEST_VERSION = "3"

_LEGACY_MANIFEST_V2 = "2"

_SUPPORTED_MANIFEST_VERSIONS = {"1", _LEGACY_MANIFEST_V2, MANIFEST_VERSION}

_EVIDENCE_VERSIONS = {_LEGACY_MANIFEST_V2, MANIFEST_VERSION}

ARCHIVE_CORRUPTION = (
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
class ManifestDefect:
    """One broken structural rule: what verification names, what restore raises."""

    member: str
    refusal: _RestoreRefusal = _RestoreRefusal.MANIFEST


@dataclass(frozen=True)
class MemberEvidence:
    """The size and digest a manifest declares for one member."""

    size: int
    sha256: str


@dataclass(frozen=True)
class ManifestStructure:
    """What a manifest declares, judged without consulting the current storage.

    ``entries`` keeps the first declaration of every member, defective or not,
    so verification can still report on its bytes.
    """

    version: str
    entries: dict[str, dict]
    defects: tuple[ManifestDefect, ...]

    @property
    def accounts_for_every_member(self) -> bool:
        """Whether this version must declare, with evidence, all it carries."""
        return self.version in _EVIDENCE_VERSIONS


class InspectedArchive:
    """An open archive as verification judges it, whatever storage is configured.

    Creating one reads the container to its end. The manifest is read on first
    use, so a caller can report on the members of an archive that has none.
    """

    def __init__(self, tar: tarfile.TarFile) -> None:
        self._tar = tar
        self.members = _whole_archive_members(tar)

    @cached_property
    def manifest(self) -> dict | None:
        """The archive's only manifest, or ``None`` when it has no usable one."""
        return _load_manifest(self._tar)

    @cached_property
    def structure(self) -> ManifestStructure | None:
        return None if self.manifest is None else _manifest_structure(self.manifest)

    @property
    def database(self) -> MemberEvidence | None:
        """What the manifest declares about the database, when it declares it well."""
        return None if self.manifest is None else _database_evidence(self.manifest)

    def unsafe_members(self) -> list[tarfile.TarInfo]:
        return [member for member in self.members if _unsafe_member(member)]

    def undeclared_members(self) -> list[str]:
        """Regular members the manifest does not account for."""
        entries = {} if self.structure is None else self.structure.entries
        return _undeclared_members(self.members, entries)

    def verify_telemetry(self) -> None:
        """Refuse a ledger restore could not install: its bytes, rows or count."""
        if self.manifest is not None:
            _verify_telemetry_member(self._tar, self.manifest)


@dataclass(frozen=True)
class RestorableArchive:
    """An open archive that the current storage can take back.

    ``telemetry`` is the optional ledger's member with what the manifest declares
    about it.
    """

    tar: tarfile.TarFile
    members: list[tarfile.TarInfo]
    manifest: dict
    entries: dict[str, dict]
    telemetry: tuple[tarfile.TarInfo, dict] | None

    @property
    def database(self) -> MemberEvidence | None:
        return _database_evidence(self.manifest)

    def storage_keys(self) -> dict[str, str]:
        """Which storage key each member goes back to, read from the archive."""
        return _restore_key_map(self.tar)

    def open_database(self) -> IO[bytes] | None:
        """The database's bytes, or ``None`` when the archive has no such file."""
        if not _has_member(self.tar, "db.sqlite3"):
            return None
        return self.tar.extractfile("db.sqlite3")

    def undeclared_members(self) -> list[str]:
        return _undeclared_members(self.members, self.entries)


@dataclass(frozen=True)
class DeclaredContents:
    """What a manifest promises, before any archive with those members exists."""

    created_at: datetime
    database_bytes: int
    members: dict[str, int]

    @property
    def expanded_bytes(self) -> int:
        return sum(self.members.values())


def read_declared_contents(content: bytes) -> DeclaredContents:
    """Check every restore prerequisite that a manifest alone can prove.

    Only a manifest that declares its database and accounts for all its members is
    accepted, because nothing else describes the bytes that will follow it.
    """
    from app.modules.analytics.telemetry_archive import ARTIFACT

    manifest = _parse_manifest(content)
    if manifest is None:
        raise RuntimeError(_RestoreRefusal.MANIFEST.value)
    structure = _restorable_structure(manifest)
    created_at = _created_at(manifest)
    database = _database_evidence(manifest)
    if (
        created_at is None
        or database is None
        or not structure.accounts_for_every_member
    ):
        raise RuntimeError(_RestoreRefusal.MANIFEST.value)
    members = {"manifest.json": len(content), "db.sqlite3": database.size}
    if "analytics_telemetry" in manifest:
        members[ARTIFACT] = _telemetry_declaration(manifest)["size"]
    members.update({name: entry["size"] for name, entry in structure.entries.items()})
    return DeclaredContents(
        created_at=datetime.fromisoformat(created_at),
        database_bytes=database.size,
        members=members,
    )


def require_declared_members(
    archive: tarfile.TarFile, declared: DeclaredContents
) -> None:
    """Refuse an archive whose members are not exactly the declared files."""
    files = [member for member in archive.getmembers() if not member.isdir()]
    if (
        any(not member.isfile() for member in files)
        or len(files) != len(declared.members)
        or {member.name: member.size for member in files} != declared.members
    ):
        raise RuntimeError(_RestoreRefusal.MANIFEST.value)


def supports_manifest_version(version: str | None) -> bool:
    """Whether this release can restore an archive with such a manifest."""
    return version in _SUPPORTED_MANIFEST_VERSIONS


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


def describe_archive(archive_path: Path) -> BackupMeta | None:
    """What a listing shows about an archive, or ``None`` without a usable manifest."""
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
                    return BackupMeta(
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


def describe_archive_stream(body: Any) -> BackupMeta | None:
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
            return BackupMeta(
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


def sha256_stream(source: IO[bytes]) -> str:
    digest = hashlib.sha256()
    while chunk := source.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def sha256_path(path: Path) -> str:
    with path.open("rb") as source:
        return sha256_stream(source)


def _has_member(tar: tarfile.TarFile, name: str) -> bool:
    try:
        tar.getmember(name)
        return True
    except KeyError:
        return False


def _database_evidence(manifest: dict) -> MemberEvidence | None:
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
    return MemberEvidence(size=size, sha256=str(sha256))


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


def read_archive_manifest(archive_path: Path) -> dict:
    """Read the restore manifest of an archive the caller has verified.

    The container is not read to its end again: the caller binds the bytes by
    digest, and that comparison is what reports a change since verification.
    """
    with tarfile.open(archive_path, "r:gz") as archive:
        return _restore_prerequisites(archive, archive.getmembers()).manifest


def read_restorable_archive(archive: tarfile.TarFile) -> RestorableArchive:
    """Check the container and all restore prerequisites before staging any bytes."""
    return _restore_prerequisites(archive, _whole_archive_members(archive))


def _restore_prerequisites(
    archive: tarfile.TarFile, members: list[tarfile.TarInfo]
) -> RestorableArchive:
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
    return RestorableArchive(archive, members, manifest, entries, telemetry)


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


def _manifest_structure(manifest: dict) -> ManifestStructure:
    """Apply every manifest rule that holds whatever storage is configured.

    Verification and restore both judge a manifest here, so neither can accept
    a shape the other refuses. The version is compared as text once: a numeric
    ``3`` answers to the same rules as ``"3"``.
    """
    version = str(manifest.get("version"))
    defects: list[ManifestDefect] = []
    entries: dict[str, dict] = {}
    if version not in _SUPPORTED_MANIFEST_VERSIONS:
        defects.append(ManifestDefect("version"))
    if version == MANIFEST_VERSION and (
        not isinstance(manifest.get("provider_id"), str)
        or not isinstance(manifest.get("transport"), str)
        or not isinstance(manifest.get("namespace"), (str, type(None)))
        or not isinstance(manifest.get("namespaces"), list)
        or any(not isinstance(value, str) for value in manifest["namespaces"])
    ):
        defects.append(ManifestDefect("manifest.json"))
    if "database" in manifest and _database_evidence(manifest) is None:
        defects.append(ManifestDefect("db.sqlite3"))
    declared = manifest.get("files")
    if not isinstance(declared, list):
        defects.append(ManifestDefect("files"))
        return ManifestStructure(version, entries, tuple(defects))

    keys: set[str] = set()
    for entry in declared:
        member = (
            entry.get("member", entry.get("arc")) if isinstance(entry, dict) else None
        )
        if not isinstance(member, str):
            defects.append(ManifestDefect("files"))
            continue
        if member in entries:
            defects.append(ManifestDefect(member))
            continue
        entries[member] = entry
        key = entry.get("key")
        if (
            not isinstance(key, str)
            or key in keys
            or _unsafe_member_name(member)
            or not member.startswith("files/")
        ):
            defects.append(ManifestDefect(member))
        elif version in _EVIDENCE_VERSIONS and not _has_entry_evidence(version, entry):
            defects.append(ManifestDefect(member, _RestoreRefusal.IDENTITY))
        if isinstance(key, str):
            keys.add(key)
    if version in _EVIDENCE_VERSIONS and (
        type(manifest.get("file_count")) is not int
        or manifest["file_count"] != len(declared)
    ):
        defects.append(ManifestDefect("file_count"))
    if not defects and version in _EVIDENCE_VERSIONS:
        defects.extend(_identity_conflicts(version, manifest, entries))
    return ManifestStructure(version, entries, tuple(defects))


def _has_entry_evidence(version: str, entry: dict) -> bool:
    """Whether a v2 or later entry carries all the evidence its version writes."""
    identity = ["provider", "namespace"]
    if version == MANIFEST_VERSION:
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
) -> list[ManifestDefect]:
    """Contradictions that leave no storage the archive could be restored to."""
    conflicts: list[ManifestDefect] = []
    if version == MANIFEST_VERSION:
        namespaces = sorted({entry["namespace"] for entry in entries.values()})
        if manifest["namespaces"] != namespaces or manifest.get("namespace") != (
            namespaces[0] if len(namespaces) == 1 else None
        ):
            conflicts.append(ManifestDefect("manifest.json", _RestoreRefusal.IDENTITY))
    provider = next((entry["provider"] for entry in entries.values()), None)
    for member, entry in entries.items():
        if entry["provider"] != provider or (
            version == MANIFEST_VERSION
            and (
                entry["provider_id"] != manifest["provider_id"]
                or entry["transport"] != manifest["transport"]
            )
        ):
            conflicts.append(ManifestDefect(member, _RestoreRefusal.IDENTITY))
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
    return manifest, _restorable_structure(manifest).entries


def _restorable_structure(manifest: dict) -> ManifestStructure:
    """Refuse a manifest that is defective or belongs to some other storage."""
    structure = _manifest_structure(manifest)
    if structure.defects:
        raise RuntimeError(structure.defects[0].refusal.value)
    _require_current_storage(manifest, structure)
    return structure


def _require_current_storage(manifest: dict, structure: ManifestStructure) -> None:
    """Refuse a well-formed manifest that belongs to some other storage."""
    backend = get_backend()
    for entry in structure.entries.values():
        require_restorable_key(entry["key"])
        if structure.version in _EVIDENCE_VERSIONS and (
            entry["namespace"] != backend.namespace_for(entry["key"])
            or entry["provider"] != backend.backend_name
        ):
            raise RuntimeError(_RestoreRefusal.IDENTITY.value)
    if structure.version == MANIFEST_VERSION and (
        manifest["provider_id"]
        != str(getattr(backend, "provider_id", backend.backend_name))
        or manifest["transport"]
        != str(getattr(backend, "transport", backend.backend_name))
    ):
        raise RuntimeError(_RestoreRefusal.IDENTITY.value)


def require_restorable_key(key: str) -> None:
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
    metadata = _telemetry_declaration(manifest)
    if (
        len(members) != 1
        or not members[0].isfile()
        or members[0].size != metadata["size"]
    ):
        raise RuntimeError("backup_telemetry_invalid")
    return members[0], metadata


def _telemetry_declaration(manifest: dict) -> dict:
    metadata = manifest["analytics_telemetry"]
    if (
        not isinstance(metadata, dict)
        or type(metadata.get("size")) is not int
        or type(metadata.get("rows")) is not int
        or metadata["size"] < 0
        or metadata["rows"] < 0
        or not _is_sha256(metadata.get("sha256"))
    ):
        raise RuntimeError("backup_telemetry_invalid")
    return metadata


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


def validate_created_archive(archive_path: Path) -> None:
    """Prove a new archive, which must also declare its database."""
    manifest = validate_archive_payload(archive_path)
    if "database" not in manifest:
        raise RuntimeError("backup_manifest_invalid")


def validate_archive_payload(archive_path: Path) -> dict:
    """Prove an archive carries the bytes its manifest declares, and return it.

    Another release may have written it, and those before the database
    declaration made none. Members are judged in archive order, because going
    back to an earlier one decompresses the archive again.
    """
    with tarfile.open(archive_path, mode="r:gz") as archive:
        manifests = archive.getmembers()
        manifest_members = [
            member
            for member in manifests
            if member.name == "manifest.json" and member.isfile()
        ]
        if len(manifest_members) != 1:
            raise RuntimeError("backup_manifest_invalid")
        stream = archive.extractfile(manifest_members[0])
        if stream is None:
            raise RuntimeError("backup_manifest_invalid")
        manifest = json.loads(stream.read().decode("utf-8"))
        if (
            not isinstance(manifest, dict)
            or manifest.get("version") != MANIFEST_VERSION
        ):
            raise RuntimeError("backup_manifest_invalid")
        if "database" in manifest:
            _validate_declared_database(archive, manifest)
        _verify_telemetry_member(archive, manifest)
        entries = manifest.get("files")
        if not isinstance(entries, list):
            raise RuntimeError("backup_manifest_invalid")
        by_name: dict[str, list[tarfile.TarInfo]] = {}
        for member in manifests:
            by_name.setdefault(member.name, []).append(member)
        for entry in entries:
            if not isinstance(entry, dict):
                raise RuntimeError("backup_manifest_invalid")
            member_name = entry.get("member")
            expected_size = entry.get("size")
            expected_sha256 = entry.get("sha256")
            if (
                not isinstance(member_name, str)
                or not isinstance(expected_size, int)
                or not isinstance(expected_sha256, str)
            ):
                raise RuntimeError("backup_manifest_invalid")
            members = by_name.get(member_name, [])
            if len(members) != 1 or not members[0].isfile():
                raise RuntimeError("backup_manifest_invalid")
            if members[0].size != expected_size:
                raise RuntimeError("backup_blob_size_changed")
            source = archive.extractfile(members[0])
            if source is None:
                raise RuntimeError("backup_manifest_invalid")
            digest = hashlib.sha256()
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
            if digest.hexdigest() != expected_sha256:
                raise RuntimeError("backup_blob_hash_changed")
    return manifest


def _validate_declared_database(archive: tarfile.TarFile, manifest: dict) -> None:
    declared = _database_evidence(manifest)
    if declared is None:
        raise RuntimeError("backup_manifest_invalid")
    source = archive.extractfile("db.sqlite3")
    if source is None or sha256_stream(source) != declared.sha256:
        raise RuntimeError("backup_database_changed")
