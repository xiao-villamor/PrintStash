"""Immutable batch inputs and explicit unit outcomes."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from app.db.models.types import IngestionEntryState
from app.modules.work.contracts import JobExecution

if TYPE_CHECKING:
    from app.modules.media.three_mf_preview import ProjectAbsence


def _text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name}_required")


def _positive(value: int, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name}_positive")


@dataclass(frozen=True)
class JobBatch:
    job_id: str

    def __post_init__(self) -> None:
        _text(self.job_id, "job_id")


@dataclass(frozen=True)
class InboxBatch:
    item_id: int

    def __post_init__(self) -> None:
        _positive(self.item_id, "item_id")


BatchOwner = JobBatch | InboxBatch


@dataclass(frozen=True)
class ArchiveDigest:
    """Identity evidence for a digest in an exclusively owned scratch window."""

    sha256: str
    device: int
    inode: int
    size: int
    ctime_ns: int
    mtime_ns: int

    @classmethod
    def seal(cls, sha256: str, info: os.stat_result) -> ArchiveDigest:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("batch_snapshot_mismatch")
        return cls(
            sha256,
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_ctime_ns,
            info.st_mtime_ns,
        )


@dataclass(frozen=True)
class StagedArchiveEntry:
    path: Path
    name: str
    digest: ArchiveDigest | None
    on_reserved: Callable[[], None] | None = None
    project_absence: ProjectAbsence | None = None

    def received_sha256(self) -> str | None:
        if self.digest is None:
            return None
        if self.digest != ArchiveDigest.seal(self.digest.sha256, self.path.lstat()):
            raise ValueError("batch_snapshot_mismatch")
        return self.digest.sha256


class EntrySourceKind(StrEnum):
    LOCAL = "local"
    ARCHIVE = "archive"
    REMOTE = "remote"
    COLLECTION = "collection"


@dataclass(frozen=True)
class LocalSource:
    source_id: str

    def __post_init__(self) -> None:
        _text(self.source_id, "source_id")


@dataclass(frozen=True)
class RemoteSource:
    source_id: str

    def __post_init__(self) -> None:
        _text(self.source_id, "source_id")


@dataclass(frozen=True)
class CollectionSource:
    source_id: str

    def __post_init__(self) -> None:
        _text(self.source_id, "source_id")


@dataclass(frozen=True)
class ArchiveSource:
    source_id: str
    entry_id: str

    def __post_init__(self) -> None:
        _text(self.source_id, "source_id")
        _text(self.entry_id, "entry_id")


SourceDescriptor = LocalSource | RemoteSource | CollectionSource | ArchiveSource


def encode_source_descriptor(source: SourceDescriptor) -> str:
    kinds = {
        LocalSource: EntrySourceKind.LOCAL,
        RemoteSource: EntrySourceKind.REMOTE,
        CollectionSource: EntrySourceKind.COLLECTION,
        ArchiveSource: EntrySourceKind.ARCHIVE,
    }
    kind = kinds[type(source)]
    value = {"version": 1, "kind": kind.value, "source_id": source.source_id}
    if isinstance(source, ArchiveSource):
        value["entry_id"] = source.entry_id
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def decode_source_descriptor(raw: str) -> SourceDescriptor:
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        raise ValueError("invalid_entry_descriptor_version")
    kind = EntrySourceKind(value.get("kind"))
    expected = (
        {"version", "kind", "source_id", "entry_id"}
        if kind is EntrySourceKind.ARCHIVE
        else {"version", "kind", "source_id"}
    )
    if set(value) != expected:
        raise ValueError("invalid_entry_descriptor")
    if kind is EntrySourceKind.ARCHIVE:
        return ArchiveSource(value["source_id"], value["entry_id"])
    factories = {
        EntrySourceKind.LOCAL: LocalSource,
        EntrySourceKind.REMOTE: RemoteSource,
        EntrySourceKind.COLLECTION: CollectionSource,
    }
    return factories[kind](value["source_id"])


@dataclass(frozen=True)
class LegacyCandidate:
    """Immutable evidence for an old indexed-key Artifact within one Job."""

    ingestion_key: str
    original_filename: str
    sha256: str

    def __post_init__(self) -> None:
        _text(self.ingestion_key, "ingestion_key")
        _text(self.original_filename, "original_filename")
        if (
            not isinstance(self.sha256, str)
            or len(self.sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.sha256)
        ):
            raise ValueError("invalid_legacy_sha256")


@dataclass(frozen=True)
class EntrySpec:
    identity: str
    display_name: str
    descriptor: SourceDescriptor
    size_bytes: int | None

    def __post_init__(self) -> None:
        _text(self.identity, "identity")
        _text(self.display_name, "display_name")
        if len(self.display_name) > 512:
            raise ValueError("display_name_too_long")
        if not isinstance(self.descriptor, SourceDescriptor):
            raise TypeError("source_descriptor_required")
        if self.size_bytes is not None and (
            type(self.size_bytes) is not int or self.size_bytes < 0
        ):
            raise ValueError("invalid_entry_size")

    @property
    def key(self) -> str:
        return hashlib.sha256(
            self.identity.encode("utf-8", "surrogatepass")
        ).hexdigest()


def ingestion_key(owner: BatchOwner, key: str) -> str:
    namespace = (
        f"job:{owner.job_id}"
        if isinstance(owner, JobBatch)
        else f"inbox:{owner.item_id}"
    )
    return hashlib.sha256(f"{namespace}\0{key}".encode()).hexdigest()


@dataclass(frozen=True)
class Imported:
    model_id: int
    file_id: int

    def __post_init__(self) -> None:
        _positive(self.model_id, "model_id")
        _positive(self.file_id, "file_id")


@dataclass(frozen=True)
class Deduplicated:
    model_id: int
    file_id: int

    def __post_init__(self) -> None:
        _positive(self.model_id, "model_id")
        _positive(self.file_id, "file_id")


@dataclass(frozen=True)
class Failed:
    error_code: str
    retryable: bool

    def __post_init__(self) -> None:
        _text(self.error_code, "error_code")
        if len(self.error_code) > 128 or type(self.retryable) is not bool:
            raise ValueError("invalid_entry_failure")


class PermanentFailure(StrEnum):
    """Failures the same bytes repeat: only another file or another review helps."""

    EMPTY_FILE = "empty_file"
    MODEL_NAME_TOO_LONG = "model_name_too_long"
    ENTRY_TOO_LARGE = "batch_entry_too_large"
    DOCUMENT_TOO_LARGE = "upload_too_large"
    DOCUMENT_NAME_INVALID = "document_name_invalid"
    DOCUMENT_MISSING = "archive_document_missing"
    COVER_MISSING = "archive_cover_missing"
    SET_INCOMPLETE = "archive_set_incomplete"
    ARCHIVE_ENTRY_MISSING = "archive_entry_missing"
    ARCHIVE_REVIEW_STALE = "archive_review_stale"
    ARCHIVE_INVALID = "archive_invalid"
    ARCHIVE_ENCRYPTED = "archive_encrypted"
    ARCHIVE_UNSAFE_ENTRY = "archive_unsafe_entry"
    ARCHIVE_DUPLICATE_ENTRY = "archive_duplicate_entry"
    ARCHIVE_PATH_TOO_DEEP = "archive_path_too_deep"
    ARCHIVE_ENTRY_TOO_LARGE = "archive_entry_too_large"
    ARCHIVE_TOO_LARGE = "archive_too_large"
    ARCHIVE_TOO_MANY_ENTRIES = "archive_too_many_entries"


def is_permanent(error_code: str) -> bool:
    return error_code in frozenset(PermanentFailure)


def downloads_again(source: SourceDescriptor) -> bool:
    """Whether a retry fetches this source anew instead of reading the same bytes."""
    return isinstance(source, RemoteSource | CollectionSource)


@dataclass(frozen=True)
class Skipped:
    reason: str

    def __post_init__(self) -> None:
        _text(self.reason, "reason")
        if len(self.reason) > 128:
            raise ValueError("invalid_entry_skip")


EntryOutcome = Imported | Deduplicated | Failed | Skipped


@dataclass(frozen=True)
class EntryRecord:
    id: int
    key: str
    ingestion_key: str
    spec: EntrySpec
    ordinal: int
    state: IngestionEntryState
    model_id: int | None
    file_id: int | None
    error_code: str | None
    retryable: bool

    @property
    def published(self) -> bool:
        return self.state in (
            IngestionEntryState.IMPORTED,
            IngestionEntryState.DEDUPLICATED,
        )


@dataclass(frozen=True)
class BatchCounts:
    total: int
    pending: int
    imported: int
    deduplicated: int
    failed: int
    skipped: int

    @property
    def processed(self) -> int:
        return self.total - self.pending

    @property
    def succeeded(self) -> int:
        return self.imported + self.deduplicated


@dataclass(frozen=True)
class BatchCommitReference:
    owner: BatchOwner
    entry_id: int
    execution: JobExecution
    project_absence: ProjectAbsence | None = None

    def __post_init__(self) -> None:
        _positive(self.entry_id, "entry_id")


@dataclass(frozen=True)
class ImportedDocument:
    name: str
    document_id: int

    def __post_init__(self) -> None:
        _text(self.name, "document_name")
        _positive(self.document_id, "document_id")


@dataclass(frozen=True)
class FinalizationFailure:
    name: str
    error_code: str

    def __post_init__(self) -> None:
        _text(self.name, "finalization_name")
        _text(self.error_code, "finalization_error")

    @property
    def retryable(self) -> bool:
        return not is_permanent(self.error_code)


@dataclass(frozen=True)
class DocumentsHome:
    """The collection an import filed its guides in."""

    collection_id: int
    path: str
    label: str


@dataclass(frozen=True)
class BatchSupplement:
    documents: tuple[ImportedDocument, ...] = ()
    documents_home: DocumentsHome | None = None
    failures: tuple[FinalizationFailure, ...] = ()
    multipart_model_id: int | None = None

    def __post_init__(self) -> None:
        if self.multipart_model_id is not None:
            _positive(self.multipart_model_id, "multipart_model_id")
