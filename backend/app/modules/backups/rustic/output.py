"""Decode the machine-readable output of the pinned Rustic release."""

import json
from collections.abc import Callable
from typing import Annotated

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    NonNegativeInt,
    StringConstraints,
    TypeAdapter,
    ValidationError,
)

MAX_LINE_BYTES = 1024 * 1024

FullId = Annotated[str, StringConstraints(pattern=r"\A[0-9a-f]{64}\z")]


class InvalidOutput(Exception):
    """Rustic answered with something its pinned release does not produce."""


class OutputTooLarge(Exception):
    """Rustic answered with more bytes than the caller accepts."""


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)


class SnapshotSummary(_Record):
    total_bytes_processed: NonNegativeInt
    data_added_packed: NonNegativeInt
    error_count: NonNegativeInt = 0


class SnapshotRecord(_Record):
    id: FullId
    tree: FullId
    time: AwareDatetime
    tags: tuple[str, ...] = ()
    original: FullId | None = None
    summary: SnapshotSummary


class _SnapshotGroup(_Record):
    snapshots: tuple[SnapshotRecord, ...]


class _Configuration(_Record):
    id: FullId


class _Status(_Record):
    bytes_done: NonNegativeInt
    total_bytes: NonNegativeInt


class _BackupSummary(_Record):
    snapshot_id: FullId


class _FileUsage(_Record):
    tpe: str
    count: NonNegativeInt
    size: NonNegativeInt


class _BlobUsage(_Record):
    blob_type: str
    count: NonNegativeInt
    size: NonNegativeInt


class _PackUsage(_Record):
    blob_type: str
    count: NonNegativeInt


class _Files(_Record):
    repo: tuple[_FileUsage, ...]


class _Index(_Record):
    blobs: tuple[_BlobUsage, ...]
    blobs_delete: tuple[_BlobUsage, ...]
    packs: tuple[_PackUsage, ...]
    packs_delete: tuple[_PackUsage, ...]


class StorageReport(_Record):
    files: _Files
    index: _Index


_GROUPS = TypeAdapter(tuple[_SnapshotGroup, ...])


def snapshot_records(payload: bytes) -> list[SnapshotRecord]:
    try:
        groups = _GROUPS.validate_json(payload)
    except ValidationError as error:
        raise InvalidOutput from error
    return [record for group in groups for record in group.snapshots]


def repository_id(payload: bytes) -> str:
    try:
        return _Configuration.model_validate_json(payload).id
    except ValidationError as error:
        raise InvalidOutput from error


def storage_report(payload: bytes) -> StorageReport:
    try:
        return StorageReport.model_validate_json(payload)
    except ValidationError as error:
        raise InvalidOutput from error


class Buffer:
    """Collect one complete answer up to a fixed size."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._content = bytearray()

    def __call__(self, chunk: bytes) -> None:
        if len(self._content) + len(chunk) > self._limit:
            raise OutputTooLarge
        self._content += chunk

    def content(self) -> bytes:
        return bytes(self._content)


class Events:
    """Follow newline-delimited events and keep only what decides the outcome."""

    def __init__(self, progress: Callable[[int, int], None]) -> None:
        self._progress = progress
        self._pending = bytearray()
        self._snapshot_ids: list[str] = []
        self._malformed = False
        self.source_errors = 0

    def __call__(self, chunk: bytes) -> None:
        self._pending += chunk
        *lines, rest = self._pending.split(b"\n")
        if max(map(len, (*lines, rest))) > MAX_LINE_BYTES:
            raise OutputTooLarge
        self._pending = rest
        for line in lines:
            self._accept(line)

    def snapshot_id(self) -> str:
        self._accept(self._pending)
        if self._malformed or len(self._snapshot_ids) != 1:
            raise InvalidOutput
        return self._snapshot_ids[0]

    def _accept(self, line: bytes | bytearray) -> None:
        if not line.strip():
            return
        try:
            event = json.loads(line)
            kind = event["message_type"]
            if kind == "status" and "total_bytes" in event:
                status = _Status.model_validate(event)
            elif kind == "summary":
                summary = _BackupSummary.model_validate(event)
                self._snapshot_ids.append(summary.snapshot_id)
                return
            elif kind == "error":
                self.source_errors += 1
                return
            else:
                return
        except ValueError, KeyError, TypeError:
            self._malformed = True
            return
        self._progress(status.bytes_done, status.total_bytes)
