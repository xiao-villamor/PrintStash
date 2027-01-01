"""Verify the saved Revision before sending headers and pin its bytes through delivery."""

import hashlib
import os
import stat
from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack
from io import BufferedReader

from app.core.cancellation import checkpoint
from app.core.errors import ErrorKind, OperationError
from app.db.models import File
from app.modules.storage import artifact_content
from app.schemas.slicing import MAX_GCODE_BYTES

from .staging import LeaseChunks

_CHUNK_SIZE = 1024**2


class _SavedChunks(Iterator[bytes]):
    def __init__(
        self, source: BufferedReader, hashes: deque[bytes], lifetime: ExitStack
    ) -> None:
        self._source = source
        self._hashes = hashes
        self._lifetime = lifetime

    def close(self) -> None:
        self._hashes.clear()
        self._lifetime.close()

    def __next__(self) -> bytes:
        if not self._hashes:
            raise StopIteration
        try:
            chunk = self._source.read(_CHUNK_SIZE)
            if hashlib.sha256(chunk).digest() != self._hashes.popleft():
                raise OSError("slicing_stale")
            if not self._hashes:
                self.close()
            return chunk
        except BaseException:
            self.close()
            raise


type Download = tuple[LeaseChunks | _SavedChunks, int]


def _verify(source: BufferedReader, revision: File) -> deque[bytes]:
    info = os.fstat(source.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size != revision.size_bytes:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    remaining = revision.size_bytes
    digest = hashlib.sha256()
    hashes = deque[bytes]()
    while remaining:
        checkpoint()
        length = min(remaining, _CHUNK_SIZE)
        chunk = source.read(length)
        if len(chunk) != length:
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
        digest.update(chunk)
        hashes.append(hashlib.sha256(chunk).digest())
        remaining -= length
    if source.read(1) or digest.hexdigest() != revision.sha256:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    source.seek(0)
    return hashes


def _open_without_links(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def open_saved(revision: File) -> Download:
    if not 0 < revision.size_bytes <= MAX_GCODE_BYTES:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    try:
        with ExitStack() as lifetime:
            path = lifetime.enter_context(
                artifact_content.resolve(revision).materialize(authoritative=True)
            )
            source = lifetime.enter_context(
                open(path, "rb", opener=_open_without_links)
            )
            hashes = _verify(source, revision)
            return _SavedChunks(source, hashes, lifetime.pop_all()), revision.size_bytes
    except (OSError, artifact_content.ArtifactContentError) as exc:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT) from exc
