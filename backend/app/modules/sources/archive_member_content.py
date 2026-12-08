"""The bytes of a model indexed inside a Library source's archive.

A read extracts that one member, along its chain of archives, into a
temporary file the caller owns, verified against the size and SHA-256 the
scan indexed. Only the archives on its way are copied out, each into a
bounded scratch window. Nothing is kept: no extracted copy is written to the
source or the vault. An archive that changed or vanished since the scan
refuses the read instead of serving other bytes.

This module serves :mod:`app.modules.storage.artifact_content`, so it must not
depend on ingestion or derivative owners (:mod:`.archived_models` indexes).
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath

from printstash_core.files.archives import ArchivePolicyError
from sqlmodel import Session, col, select

from app.core.cancellation import checkpoint
from app.db.models import ArchiveMember, ExternalLibrary, File, LibrarySourceKind
from app.db.models.ingestion_scratch import ScratchWindowKind
from app.modules.ingestion import scratch_windows
from app.modules.ingestion.archive_formats import named_format
from app.modules.ingestion.archive_walk import (
    MemberNotFound,
    configured_limits,
    extract_member,
)
from app.modules.storage.hashing import sha256_file

from .library_source import LibrarySourceError, SourceEntry, source_for_library
from .library_source import timestamp as source_timestamp
from .root_binding import ExternalRootBindingError
from .source_archives import MTIME_TOLERANCE_S, open_mounted


@contextmanager
def scratch_workspace(max_bytes: int) -> Iterator[Path]:
    """A scratch window for one archive copied out of another."""
    with scratch_windows.open_window(
        kind=ScratchWindowKind.ARCHIVE_ENTRY, max_bytes=max_bytes
    ) as window:
        yield window.directory


class ArchivedMemberMissing(LookupError):
    """The archive holding an indexed model is gone from its source."""


class ArchivedMemberChanged(RuntimeError):
    """The archive no longer holds the bytes its model was indexed with."""


def archived_member(session: Session, file_id: int) -> ArchiveMember | None:
    return session.exec(
        select(ArchiveMember).where(col(ArchiveMember.file_id) == file_id)
    ).first()


def _descriptor_path(fd: int) -> Path:
    """A path that names the open descriptor *fd* for a helper process too.

    ``/proc/self`` would be the helper's own; an extractor such as ``unrar``
    runs in a child process. ``/dev/fd`` (macOS) only serves this process.
    """
    proc = Path(f"/proc/{os.getpid()}/fd/{fd}")
    return proc if proc.parent.is_dir() else Path(f"/dev/fd/{fd}")


@contextmanager
def _open_archive(
    library: ExternalLibrary, member: ArchiveMember, directory: Path | None
) -> Iterator[Path]:
    """A readable path to the archive, refused unless it matches *member*."""
    with ExitStack() as stack:
        if library.source_kind == LibrarySourceKind.MOUNTED:
            try:
                reader = stack.enter_context(open_mounted(library, member.archive_key))
            except (FileNotFoundError, ExternalRootBindingError) as exc:
                raise ArchivedMemberMissing(member.archive_key) from exc
            info = os.fstat(reader.fileno())
            mtime = info.st_mtime
            size = info.st_size
            path = _descriptor_path(reader.fileno())
        else:
            source = source_for_library(library, scan_limits=False)
            try:
                content = stack.enter_context(
                    source.materialize(
                        member.archive_key,
                        expected=SourceEntry(
                            member.archive_key,
                            member.archive_size,
                            etag=member.archive_etag,
                        ),
                        **({"directory": directory} if directory is not None else {}),
                    )
                )
            except LibrarySourceError as exc:
                if str(exc) == "library_source_changed":
                    raise ArchivedMemberChanged(member.archive_key) from exc
                raise ArchivedMemberMissing(member.archive_key) from exc
            mtime = source_timestamp(content.entry.modified_at)
            size = content.entry.size
            path = content.path
        if size != member.archive_size or (
            member.archive_mtime is not None
            and (mtime is None or abs(mtime - member.archive_mtime) > MTIME_TOLERANCE_S)
        ):
            raise ArchivedMemberChanged(member.archive_key)
        yield path


def materialize_member(
    file: File,
    member: ArchiveMember,
    library: ExternalLibrary,
    directory: Path | None = None,
) -> Path:
    """Extract one indexed model to a temporary file, verified against *file*.

    Only the archives on its way are copied out, each into a bounded scratch
    window released before this returns. The caller owns the returned file.
    """
    archive = named_format(member.archive_key)
    if archive is None:
        raise ArchivedMemberMissing(member.archive_key)
    fd, raw = tempfile.mkstemp(
        suffix=PurePosixPath(member.chain[-1]).suffix, dir=directory
    )
    os.close(fd)
    temp = Path(raw)
    try:
        with _open_archive(library, member, directory) as archive_path:
            try:
                extract_member(
                    archive_path,
                    archive,
                    tuple(member.chain),
                    temp,
                    limits=configured_limits(),
                    workspace=scratch_workspace,
                    on_chunk=checkpoint,
                )
            except (MemberNotFound, ArchivePolicyError) as exc:
                raise ArchivedMemberChanged(member.archive_key) from exc
        if temp.stat().st_size != file.size_bytes or (
            sha256_file(temp, on_chunk=checkpoint) != file.sha256.lower()
        ):
            raise ArchivedMemberChanged(member.archive_key)
        return temp
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
