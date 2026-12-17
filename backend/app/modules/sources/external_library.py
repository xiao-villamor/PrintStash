"""Mounted and remote library-source scan and reconciliation engine.

The configured source is the source of truth. Mounted sources may accept
create-only write-back. S3, WebDAV, and SFTP sources are read-only: scans page
through their namespace and materialize only the objects that need indexing or
verification. PrintStash never overwrites or deletes source bytes.

Safety: a scan never mass-deletes on an unmounted/empty root. If ``root_path`` is
missing/unreadable, or it yields zero candidate files while the library still has
live indexed files, the scan aborts with an error and changes nothing.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import stat
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import batched
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import Callable, Iterator, Optional

from croniter import croniter
from printstash_core.files import slugify
from sqlalchemy import exists, func, or_, update
from sqlalchemy.orm import lazyload
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    ArchiveMember,
    ArchiveSkipReason,
    Collection,
    ExternalLibrary,
    ExternalLibraryArchiveMode,
    ExternalLibraryCheckpoint,
    ExternalLibraryCollectionMode,
    ExternalLibraryObservation,
    ExternalLibraryScanStatus,
    ExternalLibraryTombstone,
    ExternalLibraryWatchMode,
    File,
    JobKind,
    LibrarySourceKind,
    Model,
    SourceArchive,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.session import SessionFactory, get_session_factory
from app.modules.ingestion.archive_walk import RefusedArchive
from app.modules.ingestion.ingestion import (
    ArtifactCommand,
    ExternalIndexed,
    SourceDesign,
    persist_artifact,
    resolve_or_create_model,
)
from app.modules.library import taxonomy
from app.modules.sources.library_source import (
    LibrarySource,
    LibrarySourceError,
    SourceEntry,
    source_for_library,
)
from app.modules.sources.library_source import (
    timestamp as source_timestamp,
)
from app.modules.sources.remote_discovery import report_progress
from app.modules.storage.filesystem import FsKind, detect_fs_kind
from app.modules.storage.hashing import sha256_file
from app.modules.storage.root_markers import (
    read_root_marker_fd,
)
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of

from . import archived_models, source_archives
from .absence_guard import AbsenceEvidence, AbsenceVerdict, judge_absences
from .linked_files import (
    follow_moved_models,
    invalidate_derivatives,
    move_linked_file,
    remove_linked_file,
)
from .root_binding import (
    ExternalRootBindingError,
    assert_root_binding,
    assert_source_root,
    expected_root_marker,
)

logger = get_logger(__name__)

# Filesystem mtime granularity varies wildly (FAT rounds to 2 s, SMB/CIFS round,
# floats lose precision on round-trip), so the cheap "unchanged" skip needs real
# slack — 1e-6 absorbed nothing and forced a full sha256 re-hash of every file
# with sub-second mtime jitter on each scan. 2 s covers the worst case (FAT);
# the hash compare in _reindex_changed still catches any genuine edit on the
# next size change, so this only trades a re-hash storm for the cheap skip.
_MTIME_TOLERANCE_S = 2.0
# A scan's progress is a Job write and a notice to every open Tasks panel; once
# a second is as often as a person can read it.
_PROGRESS_FLUSH_INTERVAL_S = 1.0
_PROGRESS_PERCENT_STEP = 1

_PINNED_READ_PATHS: contextvars.ContextVar[dict[str, Path] | None] = (
    contextvars.ContextVar("external_library_pinned_read_paths", default=None)
)
_REMOTE_SCAN_LOCK = threading.Lock()
_REMOTE_PAGE_LIMIT = 1000
_REMOTE_SLICE_MAX_BYTES = 2 * 1024 * 1024 * 1024
_REMOTE_SLICE_MAX_SECONDS = 15 * 60
_SOURCE_HASH_MAX_AGE = timedelta(days=7)
# Source keys a blocked scan keeps so an administrator can see what is missing.
_MISSING_SAMPLE = 20


@dataclass
class _ScanProgressCoalescer:
    """Bound progress writes by time or percentage while always flushing final."""

    total: int
    last_flush_at: float = field(default_factory=monotonic)
    last_percent: int = 0

    def should_flush(self, processed: int, *, now: float | None = None) -> bool:
        if self.total <= 0:
            return processed > 0
        current = monotonic() if now is None else now
        percent = min(100, int(processed * 100 / self.total))
        if (
            processed >= self.total
            or percent >= self.last_percent + _PROGRESS_PERCENT_STEP
            or current - self.last_flush_at >= _PROGRESS_FLUSH_INTERVAL_S
        ):
            self.last_percent = percent
            self.last_flush_at = current
            return True
        return False


def should_watch(library: ExternalLibrary, fs_kind: FsKind) -> bool:
    """Whether real-time watching is active for *library* given its watch mode."""
    if not library.enabled:
        return False
    if library.source_kind != LibrarySourceKind.MOUNTED:
        return False
    if library.watch_mode == ExternalLibraryWatchMode.OFF:
        return False
    if library.watch_mode == ExternalLibraryWatchMode.EVENTS:
        return True
    # AUTO: only watch local filesystems.
    return fs_kind == "local"


def is_due(schedule: str, last_scanned_at: Optional[datetime], now: datetime) -> bool:
    """True if a cron *schedule* has fired since *last_scanned_at*.

    Empty/invalid schedules are manual-only and never due. A library that has
    never been scanned is due as soon as it has a valid schedule.
    """
    if not schedule or not croniter.is_valid(schedule):
        return False
    if last_scanned_at is None:
        return True
    base = ensure_utc(last_scanned_at)
    next_fire = croniter(schedule, base).get_next(datetime)
    return next_fire <= now


@dataclass
class ScanSummary:
    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    moved: int = 0
    # Archive files the scan listed (sources that list archives).
    archives: int = 0
    # Parts of archives that were not read, by reason, and some of them
    # (sources that index archives); they describe the archives as they are.
    archive_skips: dict[str, int] = field(default_factory=dict)
    archive_skip_sample: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    error: Optional[str] = None
    aborted: bool = False
    # Set when the absence guard blocked: how many removals the scan proposes
    # and a sample of their source keys for the administrator to review.
    pending_removals: Optional[int] = None
    missing_sample: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "added": self.added,
            "updated": self.updated,
            "removed": self.removed,
            "skipped": self.skipped,
            "moved": self.moved,
            "archives": self.archives,
            "archive_skips": self.archive_skips,
            "archive_skip_sample": self.archive_skip_sample,
            "errors": self.errors,
            "error": self.error,
            "aborted": self.aborted,
            "pending_removals": self.pending_removals,
            "missing_sample": self.missing_sample,
        }

    def block_removals(self, missing_keys: list[str]) -> None:
        """Record a removal proposal the absence guard refused to apply."""
        self.error = "mass_removal_blocked"
        self.aborted = True
        self.pending_removals = len(missing_keys)
        self.missing_sample = sorted(missing_keys)[:_MISSING_SAMPLE]


@dataclass(frozen=True)
class _RemovalJudgement:
    """A full scan's absence verdict, stored on the library when it finishes.

    ``pending`` is the number of removals awaiting approval (``None`` when
    the scan applied them). Judging consumes any approval either way.
    """

    pending: int | None


_DIRECTORY_FLAGS = (
    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
)


@dataclass(frozen=True)
class _PinnedFile:
    path: str
    name: str
    parent: tuple[str, ...]
    size: int
    mtime: float
    device: int
    inode: int


@dataclass
class _PinnedSnapshot:
    """One traversal of a mounted root, anchored to the root's descriptor.

    Only the root descriptor stays open for the scan. A file is reopened
    component by component from it with ``O_NOFOLLOW``, and every directory
    on the way must still be the one the traversal saw (device and inode),
    so a directory swapped for a symlink or another directory after the walk
    is refused instead of followed. Holding one descriptor per directory
    would exhaust ``RLIMIT_NOFILE`` on a large tree.
    """

    root_fd: int
    root_device: int
    root_inode: int
    files: dict[str, _PinnedFile] = field(default_factory=dict)
    # Archive files, when the source lists them; never opened by the scan.
    archives: dict[str, _PinnedFile] = field(default_factory=dict)
    directories: dict[tuple[str, ...], tuple[int, int]] = field(default_factory=dict)
    _parent: tuple[tuple[str, ...], int] | None = None

    def parent_fd(self, parent: tuple[str, ...]) -> int:
        """A descriptor for the walked directory ``parent`` (cached: one)."""
        if not parent:
            return self.root_fd
        if self._parent is not None and self._parent[0] == parent:
            return self._parent[1]
        self._release_parent()
        fd = self.root_fd
        try:
            for depth in range(1, len(parent) + 1):
                child = os.open(parent[depth - 1], _DIRECTORY_FLAGS, dir_fd=fd)
                if fd != self.root_fd:
                    os.close(fd)
                fd = child
                info = os.fstat(fd)
                if self.directories.get(parent[:depth]) != (info.st_dev, info.st_ino):
                    raise ExternalRootBindingError("mismatch", "external_file_changed")
        except BaseException:
            if fd != self.root_fd:
                os.close(fd)
            raise
        self._parent = (parent, fd)
        return fd

    def _release_parent(self) -> None:
        if self._parent is not None:
            os.close(self._parent[1])
            self._parent = None

    def assert_root_unchanged(self, root: Path) -> None:
        """Refuse a root path that no longer names the directory walked.

        A share that drops and remounts, or another directory renamed into
        the root's path, gets a different device or inode. The scan then
        stops before its listing becomes catalog truth.
        """
        try:
            info = os.stat(root, follow_symlinks=False)
        except OSError as exc:
            raise ExternalRootBindingError(
                "mismatch", "root_changed_during_scan"
            ) from exc
        if (info.st_dev, info.st_ino) != (self.root_device, self.root_inode):
            raise ExternalRootBindingError("mismatch", "root_changed_during_scan")

    def close(self) -> None:
        self._release_parent()
        if self.root_fd >= 0:
            os.close(self.root_fd)
            self.root_fd = -1


def _walk_pinned(
    root: Path,
    scope: tuple[str, ...] = (),
    *,
    expected_marker: dict[str, object] | None = None,
    archives: bool = False,
) -> _PinnedSnapshot:
    """List the supported regular files under ``root/scope`` in one traversal.

    With ``archives``, archive files (by name) are listed beside them.

    Symlinks are never followed, so a source cannot escape its root. Any
    listing or stat error aborts the traversal: a skipped directory would
    make every file in it look deleted. ``expected_marker`` (write-back
    sources) must match the marker read through the same root descriptor.
    The returned paths keep the configured spelling.
    """
    root_fd = os.open(root, _DIRECTORY_FLAGS)
    info = os.fstat(root_fd)
    snapshot = _PinnedSnapshot(root_fd, info.st_dev, info.st_ino)
    snapshot.directories[()] = (info.st_dev, info.st_ino)
    opened: list[int] = []
    try:
        if expected_marker is not None:
            if read_root_marker_fd(root_fd) != expected_marker:
                raise ExternalRootBindingError("mismatch", "root_marker_mismatch")

        def visit(directory_fd: int, directory: Path, parts: tuple[str, ...]) -> None:
            with os.scandir(directory_fd) as entries:
                for entry in entries:
                    name = entry.name
                    if entry.is_symlink():
                        continue
                    path = directory / name
                    if entry.is_dir(follow_symlinks=False):
                        child_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=directory_fd)
                        try:
                            child = os.fstat(child_fd)
                            child_parts = (*parts, name)
                            snapshot.directories[child_parts] = (
                                child.st_dev,
                                child.st_ino,
                            )
                            visit(child_fd, path, child_parts)
                        finally:
                            os.close(child_fd)
                        continue
                    supported = path.suffix.lower() in SUFFIX_TO_FILE_TYPE
                    if not supported and not (
                        archives and source_archives.archive_format(name) is not None
                    ):
                        continue
                    stat_result = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(stat_result.st_mode):
                        continue
                    listing = snapshot.files if supported else snapshot.archives
                    listing[str(path)] = _PinnedFile(
                        path=str(path),
                        name=name,
                        parent=parts,
                        size=stat_result.st_size,
                        mtime=stat_result.st_mtime,
                        device=stat_result.st_dev,
                        inode=stat_result.st_ino,
                    )

        directory_fd = root_fd
        for depth, part in enumerate(scope, start=1):
            directory_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=directory_fd)
            opened.append(directory_fd)
            scoped = os.fstat(directory_fd)
            snapshot.directories[scope[:depth]] = (scoped.st_dev, scoped.st_ino)
        visit(directory_fd, root.joinpath(*scope), scope)
        return snapshot
    except BaseException:
        snapshot.close()
        raise
    finally:
        for fd in opened:
            os.close(fd)


def _descriptor_path(fd: int) -> Path:
    """A path that reopens exactly the pinned descriptor ``fd``.

    ``/proc/<pid>/fd`` on Linux, which a helper process (an archive
    extractor) can open too; ``/dev/fd`` elsewhere (macOS), where opening it
    duplicates the same open file.
    """
    proc = Path(f"/proc/{os.getpid()}/fd/{fd}")
    return proc if proc.parent.is_dir() else Path(f"/dev/fd/{fd}")


@contextmanager
def _open_pinned_file(snapshot: _PinnedSnapshot, entry: _PinnedFile) -> Iterator[Path]:
    """Pin the walked file, refusing one that changed; yields a path to it."""
    fd = os.open(
        entry.name,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
        dir_fd=snapshot.parent_fd(entry.parent),
    )
    try:
        stat_result = os.fstat(fd)
        if (
            not stat.S_ISREG(stat_result.st_mode)
            or stat_result.st_dev != entry.device
            or stat_result.st_ino != entry.inode
            or stat_result.st_size != entry.size
            or stat_result.st_mtime != entry.mtime
        ):
            raise ExternalRootBindingError("mismatch", "external_file_changed")
        current = dict(_PINNED_READ_PATHS.get() or {})
        current[entry.path] = _descriptor_path(fd)
        token = _PINNED_READ_PATHS.set(current)
        try:
            yield current[entry.path]
        finally:
            _PINNED_READ_PATHS.reset(token)
    finally:
        os.close(fd)


def _read_path(source_path: Path) -> Path:
    return (_PINNED_READ_PATHS.get() or {}).get(str(source_path), source_path)


def _collection_path_for(
    session: Session, library: ExternalLibrary, source_path: Path
) -> Optional[str]:
    """Resolve the collection (raw '/'-joined) path for a scanned file."""
    library_root = Path(library.root_path).expanduser().resolve(strict=False)
    source_path = source_path.expanduser().resolve(strict=False)
    if library.collection_mode == ExternalLibraryCollectionMode.MIRROR:
        try:
            rel = source_path.parent.relative_to(library_root)
        except ValueError:
            return None
        parts = [p for p in rel.parts if p not in ("", ".")]
        return "/".join(parts) if parts else None
    # SINGLE mode: everything lands in the configured target collection.
    if library.target_collection_id is not None:
        from app.db.models import Collection

        coll = session.get(Collection, library.target_collection_id)
        if coll is not None and coll.deleted_at is None:
            return coll.path
    return None


def _repair_mirrored_collection_names(
    session: Session,
    root: Path,
    disk_paths: set[str],
    indexed: dict[str, File],
) -> None:
    """Separate old catalog rows merged by case or punctuation-insensitive slugs.

    Only a Model still filed under a slug-equivalent folder is eligible. A
    deliberate move to a different folder remains the user's choice.
    """
    collections = session.exec(select(Collection)).all()
    by_id = {collection.id: collection for collection in collections}

    def names_for(collection: Collection) -> tuple[str, ...]:
        names: list[str] = []
        seen: set[int] = set()
        current: Collection | None = collection
        while current is not None and current.id not in seen:
            if current.id is not None:
                seen.add(current.id)
            names.append(current.name)
            current = by_id.get(current.parent_id)
        return tuple(reversed(names))

    model_dirs: dict[int, set[str]] = {}
    for path, file_row in indexed.items():
        if path in disk_paths:
            relative = Path(path).parent.relative_to(root).as_posix()
            model_dirs.setdefault(file_row.model_id, set()).add(relative)

    model_collections: dict[int, int | None] = {}
    model_ids = list(model_dirs)
    for start in range(0, len(model_ids), 500):
        model_collections.update(
            session.exec(
                select(Model.id, Model.collection_id).where(
                    Model.id.in_(model_ids[start : start + 500])
                )
            ).all()
        )

    checked_models: set[int] = set()
    for path, file_row in indexed.items():
        if path not in disk_paths:
            continue
        if file_row.model_id in checked_models:
            continue
        checked_models.add(file_row.model_id)
        relative = Path(path).parent.relative_to(root)
        if len(model_dirs.get(file_row.model_id, ())) != 1:
            continue
        collection_id = model_collections.get(file_row.model_id)
        collection = by_id.get(collection_id)
        if collection is None:
            continue
        current_names = names_for(collection)
        if current_names == relative.parts or tuple(
            map(slugify, current_names)
        ) != tuple(map(slugify, relative.parts)):
            continue
        target = taxonomy.resolve_or_create_mirrored_collection(
            session, relative.as_posix()
        )
        if target is not None and target.id != collection_id:
            model = session.get(Model, file_row.model_id)
            if model is None:
                continue
            model.collection_id = target.id
            session.add(model)
            content_changed(session, "model", [model.id])
            session.commit()


class _ScanHomes:
    """The Collection each folder of one scan files its Models under.

    Thousands of files share a folder. Resolving the folder for every file
    walked its whole chain, one statement per level; a remembered folder costs
    one primary-key read, which also notices a Collection trashed meanwhile and
    resolves it again (the resolver revives it, as it always has). A rollback
    can discard a Collection this scan created, so the scan forgets them all.

    Only ids are kept. Holding the rows themselves kept thousands of objects
    in the session, and every commit expired all of them: on a 16,000-file
    library that cost more than the reads it saved.
    """

    def __init__(self) -> None:
        self._by_path: dict[str, int] = {}

    def mirrored(self, session: Session, path: str) -> Collection | None:
        remembered_id = self._by_path.get(path)
        if remembered_id is not None:
            remembered = session.get(Collection, remembered_id)
            if remembered is not None and remembered.deleted_at is None:
                return remembered
        resolved = taxonomy.resolve_or_create_mirrored_collection(session, path)
        if resolved is not None and resolved.id is not None:
            self._by_path[path] = resolved.id
        return resolved

    def forget(self) -> None:
        self._by_path.clear()


def _index_external_file(
    session: Session,
    library: ExternalLibrary,
    source_path: Path,
    size: int,
    mtime: float,
    *,
    blob_hash: str | None = None,
    homes: _ScanHomes | None = None,
) -> None:
    """Index a not-yet-known on-disk file as an external (in-place) artifact.

    ``blob_hash`` is the digest the scan already computed for these pinned
    bytes while looking for a move, so they are read once.
    """
    file_type = SUFFIX_TO_FILE_TYPE[source_path.suffix.lower()]
    try:
        source_key = source_path.relative_to(
            Path(library.root_path).expanduser().resolve(strict=False)
        ).as_posix()
    except ValueError as exc:
        raise ExternalRootBindingError("mismatch", "path_outside_library_root") from exc
    if blob_hash is None:
        blob_hash = sha256_file(_read_path(source_path))

    def home() -> Collection | None:
        coll_path = _collection_path_for(session, library, source_path)
        if not coll_path:
            return None
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return session.get(Collection, library.target_collection_id)
        if homes is None:
            return taxonomy.resolve_or_create_mirrored_collection(session, coll_path)
        return homes.mirrored(session, coll_path)

    model, created = resolve_or_create_model(
        session,
        dedup_hash=blob_hash,
        model_name=source_path.stem,
        actor=None,
        collection=home,
    )

    if not created and model.collection_id is None:
        coll = home()
        if coll is not None:
            model.collection_id = coll.id
            session.add(model)
            session.commit()
            session.refresh(model)

    persist_artifact(
        session,
        ArtifactCommand(
            model=model,
            staged_path=source_path,
            original_filename=source_path.name,
            file_type=file_type,
            blob_hash=blob_hash,
            design=SourceDesign(blob_hash),
            destination=ExternalIndexed(
                str(source_path),
                library.id,
                source_key=source_key,
                verified_at=utcnow(),
                source_mtime=mtime,
            ),
        ),
    )


def _reindex_changed(
    session: Session,
    file_row: File,
    source_path: Path,
    size: int,
    mtime: float | None,
) -> bool:
    """Refresh an indexed file whose on-disk size/mtime changed.

    Returns True if the content actually changed (its derivatives are then
    re-derived), False when only the mtime moved (we just record the new
    signature)."""
    read_path = _read_path(source_path)
    new_hash = sha256_file(read_path)
    if new_hash == file_row.sha256:
        file_row.size_bytes = size
        file_row.source_mtime = mtime
        file_row.source_verified_at = utcnow()
        session.add(file_row)
        session.commit()
        return False

    file_row.sha256 = new_hash
    file_row.size_bytes = size
    file_row.source_mtime = mtime
    file_row.source_verified_at = utcnow()
    file_row.uploaded_at = utcnow()
    session.add(file_row)
    # One commit: a new signature is only ever confirmed together with the
    # invalidation of what was derived from the old bytes.
    invalidate_derivatives(session, file_row)
    return True


def _mounted_collection(session: Session, source_key: str) -> Collection | None:
    """The mirrored collection for a mounted source key's folder."""
    folder = PurePosixPath(source_key).parent.as_posix()
    if folder in {"", "."}:
        return None
    return taxonomy.resolve_or_create_mirrored_collection(session, folder)


def _remote_collection(
    session: Session, library: ExternalLibrary, source_key: str
) -> Collection | None:
    """The mirrored collection for a remote source key's folder."""
    path = _remote_collection_path(library, source_key)
    return taxonomy.resolve_or_create_collection(session, path) if path else None


def _target_home(session: Session, library: ExternalLibrary) -> Collection | None:
    """A single-collection source's live target collection, if it has one."""
    if library.target_collection_id is None:
        return None
    target = session.get(Collection, library.target_collection_id)
    return target if target is not None and target.deleted_at is None else None


def _mounted_archive_home(
    session: Session, library: ExternalLibrary, homes: _ScanHomes
) -> Callable[[str], Collection | None]:
    """The collection a mounted archive's folder files into, as its Models'."""

    def home(source_key: str) -> Collection | None:
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return _target_home(session, library)
        folder = PurePosixPath(source_key).parent.as_posix()
        return None if folder in {"", "."} else homes.mirrored(session, folder)

    return home


def _remote_archive_home(
    session: Session, library: ExternalLibrary
) -> Callable[[str], Collection | None]:
    """The collection a remote archive's folder files into."""

    def home(source_key: str) -> Collection | None:
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return _target_home(session, library)
        path = _remote_collection_path(library, source_key)
        return taxonomy.resolve_or_create_collection(session, path) if path else None

    return home


@dataclass
class _ArchiveMoves:
    """Archives found at a new key holding what a vanished archive held."""

    # New archive key -> the vanished archive's key.
    origins: dict[str, str] = field(default_factory=dict)
    # Readings made to compare, kept so the archive is not read twice.
    readings: dict[str, archived_models.ArchiveReading] = field(default_factory=dict)


def _find_archive_moves(
    snapshot: _PinnedSnapshot,
    listed: dict[str, _PinnedFile],
    indexed: dict[str, archived_models.IndexedArchive],
) -> _ArchiveMoves:
    """Match new archives to vanished indexed ones by size, then by contents.

    Only a new archive of a vanished one's size is read here, and its reading
    is kept for indexing, so detecting a move reads nothing indexing would
    not. An archive that cannot be read is left to indexing, which records
    the error.
    """
    moves = _ArchiveMoves()
    vanished = {key: archive for key, archive in indexed.items() if key not in listed}
    sizes = {archive.size for archive in vanished.values()}
    for key, entry in listed.items():
        if key in indexed or entry.size not in sizes:
            continue
        try:
            with _open_pinned_file(snapshot, entry) as read_path:
                reading = archived_models.read_archive(read_path, key)
        except OSError, ExternalRootBindingError:
            continue
        moves.readings[key] = reading
        origin = archived_models.find_move(
            key,
            archived_models.ArchiveSignature(entry.size, entry.mtime),
            reading,
            {
                old: archive
                for old, archive in vanished.items()
                if old not in moves.origins.values()
            },
        )
        if origin is not None:
            moves.origins[key] = origin
    return moves


def _index_mounted_archives(
    session: Session,
    library: ExternalLibrary,
    snapshot: _PinnedSnapshot,
    listed: dict[str, _PinnedFile],
    readings: dict[str, archived_models.ArchiveReading],
    placement: archived_models.ArchivePlacement,
    outcome: archived_models.ArchiveOutcome,
    summary: ScanSummary,
) -> None:
    """Read each listed archive not indexed at its signature, and apply it.

    An archive that cannot be read this time keeps the models it had: the
    failure is the scan's error, not evidence of what the archive holds.
    """
    indexed_rows = {
        row.source_key: row
        for row in session.exec(
            select(SourceArchive).where(SourceArchive.library_id == library.id)
        ).all()
    }
    for key, entry in listed.items():
        signature = archived_models.ArchiveSignature(entry.size, entry.mtime)
        try:
            reading = readings.get(key)
            if reading is None:
                if archived_models.indexed_at(indexed_rows.get(key), signature):
                    continue
                with _open_pinned_file(snapshot, entry) as read_path:
                    reading = archived_models.read_archive(read_path, key)
            archived_models.apply_reading(
                session, library, key, signature, reading, placement, outcome
            )
        except Exception as exc:  # noqa: BLE001 — per-archive boundary
            session.rollback()
            logger.exception("scan[lib=%s] failed on archive %s", library.id, key)
            summary.errors.append(f"{entry.path}: {exc}")


def _report_archives(
    session: Session,
    library_id: int,
    summary: ScanSummary,
    outcome: archived_models.ArchiveOutcome,
    indexing: bool,
) -> None:
    """Fold what indexing archives changed, and skipped, into the summary."""
    summary.added += outcome.added
    summary.updated += outcome.updated
    summary.removed += outcome.removed
    summary.skipped += outcome.skipped
    summary.moved += outcome.moved
    if indexing:
        report = archived_models.skip_report(session, library_id)
        summary.archive_skips = report.counts
        summary.archive_skip_sample = report.sample
    else:
        archived_models.forget_index(session, library_id)


def _finish(
    session: Session,
    library: ExternalLibrary,
    status: ExternalLibraryScanStatus,
    summary: ScanSummary,
    *,
    claim_token: str,
    judgement: _RemovalJudgement | None = None,
) -> None:
    session.refresh(library)
    if library.scan_claim_token != claim_token:
        logger.warning(
            "scan[lib=%s] lost claim before terminal update; preserving newer claim",
            library.id,
        )
        return
    if judgement is not None:
        library.pending_removal_count = judgement.pending
        library.approved_removal_count = None
    library.last_scanned_at = utcnow()
    library.last_scan_status = status
    library.last_scan_summary = json.dumps(summary.as_dict())
    library.scan_claim_token = None
    library.scan_claim_expires_at = None
    library.scan_job_id = None
    library.updated_at = utcnow()
    session.add(library)
    session.commit()


def _remote_uri(library: ExternalLibrary, key: str) -> str:
    return f"source://{library.connection_id}/{key.lstrip('/')}"


def _remote_collection_path(library: ExternalLibrary, key: str) -> str | None:
    if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
        return None
    prefix = library.source_prefix.strip("/")
    relative = (
        key[len(prefix) :].lstrip("/") if prefix and key.startswith(prefix) else key
    )
    parent = Path(relative).parent.as_posix()
    return None if parent in {"", "."} else parent


def _index_remote_file(
    session: Session,
    library: ExternalLibrary,
    source: LibrarySource,
    entry: SourceEntry,
    *,
    moved_from: Callable[[str], File | None],
) -> tuple[File, bool]:
    """Index a new remote key, or recognise it as an indexed file that moved.

    ``moved_from(digest)`` returns the indexed row these bytes used to be at,
    if any; that row then follows the key instead of a new File being made.
    Returns the row and whether it moved.
    """
    source_name = Path(entry.key)
    file_type = SUFFIX_TO_FILE_TYPE[source_name.suffix.lower()]
    with source.materialize(entry.key, expected=entry) as content:
        read_path = content.path
        blob_hash = sha256_file(read_path)
        collection_path = _remote_collection_path(library, entry.key)
        previous = moved_from(blob_hash)
        if previous is not None:
            move_linked_file(
                session,
                previous,
                path=_remote_uri(library, entry.key),
                source_key=entry.key,
                source_mtime=source_timestamp(content.entry.modified_at),
            )
            previous.source_etag = content.entry.etag
            previous.source_version_id = content.entry.version_id
            session.add(previous)
            session.commit()
            follow_moved_models(
                session,
                library,
                {previous.model_id},
                lambda key: _remote_collection(session, library, key),
            )
            return previous, True

        def home() -> Collection | None:
            if not collection_path:
                return None
            return taxonomy.resolve_or_create_collection(session, collection_path)

        model, created = resolve_or_create_model(
            session,
            dedup_hash=blob_hash,
            model_name=source_name.stem,
            actor=None,
            collection=home,
        )
        if not created and model.collection_id is None:
            collection = home()
            if collection is not None:
                model.collection_id = collection.id
                session.add(model)
                session.commit()
                session.refresh(model)
        row = persist_artifact(
            session,
            ArtifactCommand(
                model=model,
                staged_path=read_path,
                original_filename=source_name.name,
                file_type=file_type,
                blob_hash=blob_hash,
                design=SourceDesign(blob_hash),
                destination=ExternalIndexed(
                    _remote_uri(library, entry.key),
                    library.id,
                    source_key=entry.key,
                    verified_at=utcnow(),
                    source_mtime=source_timestamp(content.entry.modified_at),
                    source_etag=content.entry.etag,
                    source_version_id=content.entry.version_id,
                ),
            ),
        )
        return row, False


def _remote_move_origin(
    session: Session,
    library_id: int,
    checkpoint_id: int,
    entry: SourceEntry,
    listed_keys: set[str],
) -> Callable[[str], File | None]:
    """Find the indexed row a new remote key's bytes used to live at.

    A remote listing arrives page by page, so absence is only certain at the
    end of an epoch. A row qualifies as the origin of a move when it holds
    the same bytes, is not listed on this page and has not been observed in
    this epoch. If its old key turns up later after all, that key is indexed
    as a copy: identities may swap between identical files, but nothing is
    lost or removed.
    """

    def origin(digest: str) -> File | None:
        observed = exists().where(
            ExternalLibraryObservation.checkpoint_id == checkpoint_id,
            ExternalLibraryObservation.file_id == File.id,
        )
        candidates = session.exec(
            select(File)
            .where(
                File.external_library_id == library_id,
                live(File),
                File.size_bytes == entry.size,
                File.sha256 == digest,
                File.source_key != None,  # noqa: E711
                File.source_key != entry.key,
                ~observed,
            )
            .order_by(col(File.id))
        ).all()
        return next(
            (row for row in candidates if row.source_key not in listed_keys), None
        )

    return origin


def _reindex_remote_file(
    session: Session,
    file_row: File,
    source: LibrarySource,
    entry: SourceEntry,
) -> bool:
    with source.materialize(entry.key, expected=entry) as content:
        read_path = content.path
        display_path = Path(file_row.path)
        current = dict(_PINNED_READ_PATHS.get() or {})
        current[str(display_path)] = read_path
        token = _PINNED_READ_PATHS.set(current)
        try:
            changed = _reindex_changed(
                session,
                file_row,
                display_path,
                content.entry.size,
                source_timestamp(content.entry.modified_at),
            )
            file_row.source_etag = content.entry.etag
            file_row.source_version_id = content.entry.version_id
            session.add(file_row)
            session.commit()
            return changed
        finally:
            _PINNED_READ_PATHS.reset(token)


def _source_hash_due(file_row: File, now: datetime) -> bool:
    verified_at = file_row.source_verified_at
    return verified_at is None or ensure_utc(verified_at) <= now - _SOURCE_HASH_MAX_AGE


def _remote_markers_unchanged(file_row: File, entry: SourceEntry) -> bool:
    if file_row.size_bytes != entry.size:
        return False
    usable = False
    mtime = source_timestamp(entry.modified_at)
    if mtime is not None:
        usable = True
        if (
            file_row.source_mtime is None
            or abs(file_row.source_mtime - mtime) > _MTIME_TOLERANCE_S
        ):
            return False
    if entry.etag:
        usable = True
        if entry.etag != file_row.source_etag:
            return False
    if entry.version_id and entry.version_id != "null":
        usable = True
        if entry.version_id != file_row.source_version_id:
            return False
    return usable


def _archived():
    """Whether a File is a model inside an archive (reconciled per archive)."""
    return exists().where(col(ArchiveMember.file_id) == col(File.id))


def _remote_signature(entry: SourceEntry) -> archived_models.ArchiveSignature:
    return archived_models.ArchiveSignature(
        entry.size, source_timestamp(entry.modified_at), entry.etag
    )


def _remote_placement(
    session: Session, library: ExternalLibrary
) -> archived_models.ArchivePlacement:
    """How a remote source names and files the models inside its archives."""

    def tombstoned(key: str) -> bool:
        return (
            session.exec(
                select(ExternalLibraryTombstone.id).where(
                    ExternalLibraryTombstone.library_id == library.id,
                    ExternalLibraryTombstone.source_key == key,
                    ExternalLibraryTombstone.cleared_at == None,  # noqa: E711
                )
            ).first()
            is not None
        )

    def taken(key: str) -> bool:
        return (
            session.exec(
                select(File.id).where(
                    File.external_library_id == library.id,
                    File.source_key == key,
                    live(File),
                    ~_archived(),
                )
            ).first()
            is not None
        )

    return archived_models.ArchivePlacement(
        uri=lambda key: _remote_uri(library, key),
        home=_remote_archive_home(session, library),
        tombstoned=tombstoned,
        taken=taken,
    )


def _index_remote_archive(
    session: Session,
    library: ExternalLibrary,
    source: LibrarySource,
    entry: SourceEntry,
    epoch: str,
    listed_keys: set[str],
    placement: archived_models.ArchivePlacement,
    outcome: archived_models.ArchiveOutcome,
) -> None:
    """Index one remote archive's models unless they are at its signature.

    A new archive holding exactly what an indexed one not seen this epoch
    held is that archive moved (the same rule, and caveat, as a moved file:
    see :func:`_remote_move_origin`).
    """
    library_id = int(library.id)  # type: ignore[arg-type]
    signature = _remote_signature(entry)
    row = session.exec(
        select(SourceArchive).where(
            SourceArchive.library_id == library_id,
            SourceArchive.source_key == entry.key,
        )
    ).first()
    if archived_models.indexed_at(row, signature):
        return
    with source.materialize(entry.key, expected=entry) as content:
        reading = archived_models.read_archive(content.path, entry.key)
    indexed = archived_models.indexed_archives(session, library_id)
    if entry.key not in indexed:
        seen = set(
            session.exec(
                select(SourceArchive.source_key).where(
                    SourceArchive.library_id == library_id,
                    SourceArchive.observed_scan == epoch,
                )
            ).all()
        )
        origin = archived_models.find_move(
            entry.key,
            signature,
            reading,
            {
                key: archive
                for key, archive in indexed.items()
                if key not in seen and key not in listed_keys
            },
        )
        if origin is not None:
            outcome.moved += archived_models.move_archive(
                session, library, origin, entry.key, indexed[origin], placement
            )
    archived_models.apply_reading(
        session, library, entry.key, signature, reading, placement, outcome
    )


def _remote_checkpoint(
    session: Session, library: ExternalLibrary
) -> ExternalLibraryCheckpoint:
    checkpoint = session.exec(
        select(ExternalLibraryCheckpoint).where(
            ExternalLibraryCheckpoint.library_id == library.id
        )
    ).first()
    if (
        checkpoint is None
        or checkpoint.complete
        or checkpoint.observed_keys_json != "[]"
        or (checkpoint.cursor is not None and checkpoint.cursor.startswith("["))
    ):
        if checkpoint is not None:
            session.delete(checkpoint)
            session.flush()
        checkpoint = ExternalLibraryCheckpoint(
            library_id=int(library.id), epoch=uuid.uuid4().hex
        )
        session.add(checkpoint)
        session.flush()
    return checkpoint


def _discovery_reporter(job_context: JobContext | None):
    """Tell the Job what a long listing has found, at most once a second."""
    last = 0.0

    def report(found: int, listed: int, folder: str) -> None:
        nonlocal last
        now = monotonic()
        if job_context is None or now - last < 1.0:
            return
        last = now
        job_context.update(
            stage="discovering",
            processed=found,
            current_item=f"{folder or '/'} · {listed} folders",
        )

    return report


def scan_remote_library(
    library_id: int,
    *,
    job_context: JobContext | None = None,
    session_factory: SessionFactory | None = None,
) -> dict:
    """Process one bounded remote page; absence is applied only at epoch end."""
    if session_factory is None:
        session_factory = get_session_factory()
    if not _REMOTE_SCAN_LOCK.acquire(blocking=False):
        return {"coalesced": True, "reason": "remote_scan_busy"}
    summary = ScanSummary()
    scan_started = monotonic()
    from app.modules.storage.remote_deadline import remote_budget

    budget = remote_budget(deadline=scan_started + _REMOTE_SLICE_MAX_SECONDS)
    budget.__enter__()
    try:
        with session_factory.scoped_session() as session:
            library = session.get(ExternalLibrary, library_id)
            if library is None:
                raise ValueError(f"external library {library_id} not found")
            if library.source_kind == LibrarySourceKind.MOUNTED:
                raise ValueError("library_source_is_mounted")
            checkpoint = _remote_checkpoint(session, library)
            if (
                checkpoint.backoff_until
                and ensure_utc(checkpoint.backoff_until) > utcnow()
            ):
                return {
                    **summary.as_dict(),
                    "backoff_until": checkpoint.backoff_until.isoformat(),
                }
            source = source_for_library(library)
            library.last_scan_status = ExternalLibraryScanStatus.RUNNING
            session.add(library)
            session.commit()
            try:
                if monotonic() - scan_started >= _REMOTE_SLICE_MAX_SECONDS:
                    raise LibrarySourceError("remote_scan_slice_deadline")
                with report_progress(_discovery_reporter(job_context)):
                    page = source.list_page(
                        library.source_prefix,
                        cursor=checkpoint.cursor,
                        limit=_REMOTE_PAGE_LIMIT,
                    )
                selected: list[SourceEntry] = []
                bytes_in_slice = 0
                consumed = 0
                indexing = library.archive_mode == ExternalLibraryArchiveMode.INDEX
                for index, entry in enumerate(page.entries):
                    # An archive to index is read like a file; one larger than
                    # a whole slice is refused as too large without reading.
                    supported = Path(entry.key).suffix.lower() in SUFFIX_TO_FILE_TYPE or (
                        indexing
                        and source_archives.archive_format(entry.key) is not None
                        and entry.size <= _REMOTE_SLICE_MAX_BYTES
                    )
                    if (
                        supported
                        and bytes_in_slice + entry.size > _REMOTE_SLICE_MAX_BYTES
                    ):
                        if not page.entry_cursors or consumed == 0:
                            raise LibrarySourceError("remote_scan_slice_byte_limit")
                        page = replace(
                            page,
                            next_cursor=page.entry_cursors[consumed - 1],
                            complete=False,
                        )
                        break
                    consumed = index + 1
                    if supported:
                        selected.append(entry)
                        bytes_in_slice += entry.size
                # Archives first: a restart resumes after the last committed
                # file's cursor, which must not skip an archive before it.
                if library.archive_mode != ExternalLibraryArchiveMode.IGNORE:
                    summary.archives = source_archives.record_archives(
                        session,
                        library,
                        (
                            source_archives.ArchiveSighting(
                                entry.key,
                                entry.size,
                                source_timestamp(entry.modified_at),
                            )
                            for entry in page.entries[:consumed]
                            if source_archives.archive_format(entry.key) is not None
                        ),
                        scan=checkpoint.epoch,
                        home=_remote_archive_home(session, library),
                        remark=True,
                    )
                cursors_by_key = dict(
                    zip(
                        (entry.key for entry in page.entries),
                        page.entry_cursors,
                        strict=False,
                    )
                )
                page_keys = [entry.key for entry in selected]
                listed_keys = {entry.key for entry in page.entries}
                tombstones = set(
                    session.exec(
                        select(ExternalLibraryTombstone.source_key).where(
                            ExternalLibraryTombstone.library_id == library_id,
                            ExternalLibraryTombstone.cleared_at == None,  # noqa: E711
                            ExternalLibraryTombstone.source_key.in_(page_keys),
                        )
                    ).all()
                )
                live_files = session.exec(
                    select(File).where(
                        File.external_library_id == library_id,
                        live(File),
                        File.source_key.in_(page_keys),
                        ~_archived(),
                    )
                ).all()
                by_key = {row.source_key: row for row in live_files if row.source_key}
                placement = _remote_placement(session, library)
                outcome = archived_models.ArchiveOutcome()
                if indexing:
                    for entry in page.entries[:consumed]:
                        if (
                            source_archives.archive_format(entry.key) is not None
                            and entry.size > _REMOTE_SLICE_MAX_BYTES
                        ):
                            archived_models.apply_reading(
                                session,
                                library,
                                entry.key,
                                _remote_signature(entry),
                                RefusedArchive(ArchiveSkipReason.TOO_LARGE),
                                placement,
                                outcome,
                            )
                from app.modules.sources.remote_discovery import key_hash

                observation_time = utcnow()
                for entry in selected:
                    # Blocking provider and parser calls cannot be interrupted safely.
                    # Enforce the wall-clock slice between objects so a slow source
                    # cannot turn one scheduled scan into an unbounded network job.
                    if monotonic() - scan_started >= _REMOTE_SLICE_MAX_SECONDS:
                        raise LibrarySourceError("remote_scan_slice_deadline")
                    existing = by_key.get(entry.key)
                    if (
                        indexing
                        and source_archives.archive_format(entry.key) is not None
                    ):
                        _index_remote_archive(
                            session,
                            library,
                            source,
                            entry,
                            checkpoint.epoch,
                            listed_keys,
                            placement,
                            outcome,
                        )
                    elif entry.key in tombstones:
                        summary.skipped += 1
                    elif existing is None:
                        existing, moved = _index_remote_file(
                            session,
                            library,
                            source,
                            entry,
                            moved_from=_remote_move_origin(
                                session,
                                library_id,
                                checkpoint.id,
                                entry,
                                listed_keys,
                            ),
                        )
                        if moved:
                            summary.moved += 1
                        else:
                            summary.added += 1
                    elif _remote_markers_unchanged(
                        existing, entry
                    ) and not _source_hash_due(existing, observation_time):
                        summary.skipped += 1
                    elif _reindex_remote_file(session, existing, source, entry):
                        summary.updated += 1
                    else:
                        summary.skipped += 1
                    observation = session.exec(
                        select(ExternalLibraryObservation).where(
                            ExternalLibraryObservation.checkpoint_id == checkpoint.id,
                            ExternalLibraryObservation.key_hash == key_hash(entry.key),
                        )
                    ).first()
                    if observation is None:
                        observation = ExternalLibraryObservation(
                            checkpoint_id=checkpoint.id, key_hash=key_hash(entry.key)
                        )
                    observation.file_id = existing.id if existing is not None else None
                    session.add(observation)
                    if entry.key in cursors_by_key:
                        checkpoint.cursor = cursors_by_key[entry.key]
                        checkpoint.updated_at = utcnow()
                        session.add(checkpoint)
                        session.commit()
                checkpoint.cursor = page.next_cursor
                checkpoint.complete = page.complete
                checkpoint.metadata_ops += page.metadata_ops
                checkpoint.bytes_read += bytes_in_slice
                checkpoint.updated_at = utcnow()
                # A finished scan that observed no model file at all: the root is
                # empty, missing (S3 keys are case-sensitive) or holds no
                # supported format. The summary says so rather than a quiet "+0".
                no_files_found = False
                if page.complete:
                    session.flush()
                    seen = exists().where(
                        ExternalLibraryObservation.checkpoint_id == checkpoint.id,
                        ExternalLibraryObservation.file_id == File.id,
                    )
                    suppressed = exists().where(
                        ExternalLibraryTombstone.library_id == library_id,
                        ExternalLibraryTombstone.source_key == File.source_key,
                        ExternalLibraryTombstone.cleared_at == None,  # noqa: E711
                    )
                    indexed_rows = (
                        select(func.count())
                        .select_from(File)
                        .where(
                            File.external_library_id == library_id,
                            live(File),
                            File.source_key != None,  # noqa: E711
                            ~suppressed,
                            ~_archived(),
                        )
                    )
                    total = session.exec(indexed_rows).one()
                    missing_count = session.exec(indexed_rows.where(~seen)).one()
                    # An archive this epoch did not see is one absence,
                    # however many models it held.
                    indexed = archived_models.indexed_archives(session, library_id)
                    gone_archives = (
                        sorted(
                            set(indexed)
                            - set(
                                session.exec(
                                    select(SourceArchive.source_key).where(
                                        SourceArchive.library_id == library_id,
                                        SourceArchive.observed_scan
                                        == checkpoint.epoch,
                                    )
                                ).all()
                            )
                        )
                        if indexing
                        else []
                    )
                    if indexing:
                        total += len(indexed)
                    plain_missing = missing_count
                    missing_count += len(gone_archives)
                    observed_count = session.exec(
                        select(func.count())
                        .select_from(ExternalLibraryObservation)
                        .where(
                            ExternalLibraryObservation.checkpoint_id == checkpoint.id,
                        )
                    ).one()
                    no_files_found = observed_count == 0 and summary.skipped == 0
                    verdict = judge_absences(
                        AbsenceEvidence(indexed=total, absent=missing_count),
                        approved=library.approved_removal_count,
                    )
                    missing = session.exec(
                        select(File)
                        .where(
                            File.external_library_id == library_id,
                            live(File),
                            File.source_key != None,  # noqa: E711
                            ~seen,
                            ~suppressed,
                            ~_archived(),
                        )
                        .order_by(col(File.source_key))
                        .limit(
                            _MISSING_SAMPLE
                            if verdict is AbsenceVerdict.BLOCK
                            else plain_missing
                        )
                    ).all()
                    library.approved_removal_count = None
                    if verdict is AbsenceVerdict.BLOCK:
                        summary.block_removals(
                            [row.source_key for row in missing if row.source_key]
                            + gone_archives
                        )
                        summary.pending_removals = missing_count
                        library.pending_removal_count = missing_count
                    else:
                        library.pending_removal_count = None
                        for row in missing:
                            remove_linked_file(session, row)
                            summary.removed += 1
                        outcome.removed += archived_models.remove_archived(
                            session,
                            (
                                row
                                for key, archive in indexed.items()
                                if not indexing or key in gone_archives
                                for row in archive.files.values()
                            ),
                        )
                        # Every archive this epoch saw carries its stamp.
                        source_archives.forget_absent(
                            session, library_id, scan=checkpoint.epoch
                        )
                    checkpoint.completed_at = utcnow()
                _report_archives(session, library_id, summary, outcome, indexing)
                session.add(checkpoint)
                library.last_scanned_at = utcnow()
                library.last_scan_status = (
                    ExternalLibraryScanStatus.ERROR
                    if summary.aborted
                    else ExternalLibraryScanStatus.PARTIAL
                    if summary.errors
                    else ExternalLibraryScanStatus.OK
                )
                result = {
                    **summary.as_dict(),
                    "epoch": checkpoint.epoch,
                    "complete": checkpoint.complete,
                    "cursor": checkpoint.cursor,
                    "metadata_ops": checkpoint.metadata_ops,
                    "bytes_read": checkpoint.bytes_read,
                    "no_files_found": no_files_found,
                }
                library.last_scan_summary = json.dumps(result)
                if not checkpoint.complete:
                    # A manual scan covers the whole epoch, not just this page.
                    # Commit its continuation beside the checkpoint so a restart
                    # cannot strand a bounded slice between Jobs.
                    library.scan_requested_at = library.scan_requested_at or utcnow()
                library.updated_at = utcnow()
                session.add(library)
                session.commit()
                if checkpoint.complete and page.inventory_id is not None:
                    from sqlalchemy.exc import SQLAlchemyError

                    from app.modules.sources.remote_discovery import retire_inventory

                    try:
                        retire_inventory(page.inventory_id)
                    except SQLAlchemyError:
                        logger.warning("remote discovery inventory cleanup deferred")
                if job_context is not None:
                    job_context.finish(JobOutcome.COMPLETED, result=result)
                return result
            except asyncio.CancelledError as exc:
                session.rollback()
                checkpoint = _remote_checkpoint(session, library)
                checkpoint.cursor = (
                    getattr(exc, "discovery_cursor", None) or checkpoint.cursor
                )
                checkpoint.updated_at = utcnow()
                library.last_scan_status = ExternalLibraryScanStatus.PARTIAL
                summary.error = "remote_scan_cancelled"
                summary.aborted = True
                library.last_scan_summary = json.dumps(summary.as_dict())
                session.add(checkpoint)
                session.add(library)
                session.commit()
                raise
            except Exception as exc:
                session.rollback()
                checkpoint = _remote_checkpoint(session, library)
                if getattr(exc, "discovery_cursor", None):
                    checkpoint.cursor = exc.discovery_cursor
                deadline_reached = str(exc) == "remote_scan_slice_deadline"
                checkpoint.backoff_until = (
                    None if deadline_reached else utcnow() + timedelta(hours=24)
                )
                checkpoint.updated_at = utcnow()
                library.last_scanned_at = utcnow()
                library.last_scan_status = (
                    ExternalLibraryScanStatus.PARTIAL
                    if deadline_reached
                    else ExternalLibraryScanStatus.ERROR
                )
                summary.error = failure_of(exc)
                summary.aborted = True
                if deadline_reached:
                    library.scan_requested_at = library.scan_requested_at or utcnow()
                library.last_scan_summary = json.dumps(summary.as_dict())
                session.add(checkpoint)
                session.add(library)
                session.commit()
                if job_context is not None:
                    if deadline_reached:
                        # Exhausting the slice is a successful handoff. Marking
                        # the Job failed would clear its continuation intent in
                        # the failure callback and overwrite PARTIAL with ERROR.
                        job_context.finish(
                            JobOutcome.COMPLETED, result=summary.as_dict()
                        )
                    else:
                        job_context.finish(JobOutcome.FAILED, error=summary.error)
                return summary.as_dict()
    finally:
        budget.__exit__(None, None, None)
        _REMOTE_SCAN_LOCK.release()


def _source_root_error(library: ExternalLibrary, exc: ExternalRootBindingError) -> str:
    """The scan error recorded for a mounted root that cannot be scanned."""
    if not library.writeback_enabled and exc.state in {"missing", "unreadable"}:
        return "root_path_missing_or_unreadable"
    return failure_of(exc)


def _abort_scan(
    session: Session,
    library: ExternalLibrary,
    summary: ScanSummary,
    error: str | None,
    *,
    claim_token: str,
    job_context: JobContext | None,
    judgement: _RemovalJudgement | None = None,
) -> dict:
    """Finish a claimed scan as an error that changed nothing further.

    A scan the absence guard blocked did its job: it found the source and
    proposes removals for approval. Its Job completes with that proposal as
    its result (a failed Job would replace the library's summary with the
    bare error); the library still shows the error until it is resolved.
    """
    if error is not None:
        summary.error = error
    summary.aborted = True
    _finish(
        session,
        library,
        ExternalLibraryScanStatus.ERROR,
        summary,
        claim_token=claim_token,
        judgement=judgement,
    )
    if job_context is not None:
        if summary.pending_removals is not None:
            job_context.finish(JobOutcome.COMPLETED, result=summary.as_dict())
        else:
            job_context.finish(JobOutcome.FAILED, error=summary.error)
    return summary.as_dict()


@dataclass
class _Moves:
    """New paths whose bytes are an absent indexed file's: the file moved."""

    files: dict[str, File] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


def _find_moves(
    snapshot: _PinnedSnapshot, new_paths: list[str], absent: list[File]
) -> _Moves:
    """Match new files to absent rows by size, then by content digest.

    Only a new file whose size equals an absent row's is read here, and its
    digest is kept for indexing, so detecting a move never reads more bytes
    than indexing the new file would. A file that cannot be read is left to
    the indexing pass, which records the error.
    """
    moves = _Moves()
    by_size: dict[int, list[File]] = {}
    for row in absent:
        by_size.setdefault(row.size_bytes, []).append(row)
    for path in new_paths:
        entry = snapshot.files[path]
        candidates = by_size.get(entry.size)
        if not candidates:
            continue
        try:
            with _open_pinned_file(snapshot, entry):
                digest = sha256_file(_read_path(Path(path)))
        except OSError, ExternalRootBindingError:
            continue
        moves.hashes[path] = digest
        match = next((row for row in candidates if row.sha256 == digest), None)
        if match is not None:
            candidates.remove(match)
            moves.files[path] = match
    return moves


def scan_library(
    library_id: int,
    *,
    relative_path: str | None = None,
    job_context: JobContext | None = None,
    session_factory: SessionFactory | None = None,
) -> dict:
    """Reconcile a library's index with its on-disk folder. Returns the summary.

    A read-only source is never written to. Its root is pinned by device and
    inode for the whole scan; absence is judged by the shared absence guard
    before any catalog row changes, after matching moved files to the rows
    they used to be.
    """
    job_id = job_context.job_id if job_context is not None else None
    if session_factory is None:
        session_factory = get_session_factory()

    with session_factory.scoped_session() as source_session:
        source_library = source_session.get(ExternalLibrary, library_id)
        if (
            source_library is not None
            and source_library.source_kind != LibrarySourceKind.MOUNTED
        ):
            return scan_remote_library(
                library_id, job_context=job_context, session_factory=session_factory
            )

    summary = ScanSummary()
    with session_factory.scoped_session() as session:
        # A request can arrive while a root is unmounted or replaced.  Refuse
        # before claiming/RUNNING so callers never queue work against an
        # unusable namespace.
        preflight = session.get(ExternalLibrary, library_id)
        if preflight is None:
            raise ValueError(f"external library {library_id} not found")
        try:
            assert_source_root(preflight)
        except ExternalRootBindingError as exc:
            summary.error = _source_root_error(preflight, exc)
            summary.aborted = True
            preflight.last_scanned_at = utcnow()
            preflight.last_scan_status = ExternalLibraryScanStatus.ERROR
            preflight.last_scan_summary = json.dumps(summary.as_dict())
            preflight.updated_at = utcnow()
            session.add(preflight)
            session.commit()
            if job_context is not None:
                job_context.finish(JobOutcome.FAILED, error=summary.error)
            return summary.as_dict()
        claim_token = uuid.uuid4().hex
        now = utcnow()
        claimed = session.execute(
            update(ExternalLibrary)
            .execution_options(synchronize_session=False)
            .where(
                ExternalLibrary.id == library_id,
                or_(
                    ExternalLibrary.scan_claim_token == None,  # noqa: E711
                    ExternalLibrary.scan_claim_expires_at <= now,
                ),
            )
            .values(
                scan_claim_token=claim_token,
                scan_claim_expires_at=now + timedelta(hours=1),
                scan_job_id=job_id,
            )
            .returning(ExternalLibrary.id)
        ).scalar_one_or_none()
        session.commit()
        if claimed is None:
            current = session.get(ExternalLibrary, library_id)
            result = {
                "coalesced": True,
                "job_id": current.scan_job_id if current is not None else None,
            }
            if job_context is not None:
                job_context.finish(JobOutcome.COMPLETED, result=result)
            return result
        library = session.get(ExternalLibrary, library_id)
        if library is None:
            raise ValueError(f"external library {library_id} not found")

        library.last_scan_status = ExternalLibraryScanStatus.RUNNING
        session.add(library)
        session.commit()
        snapshot: _PinnedSnapshot | None = None

        def abort(error: str | None, **kwargs) -> dict:  # type: ignore[no-untyped-def]
            nonlocal snapshot
            if snapshot is not None:
                snapshot.close()
                snapshot = None
            return _abort_scan(
                session,
                library,
                summary,
                error,
                claim_token=claim_token,
                job_context=job_context,
                **kwargs,
            )

        # Everything past the RUNNING commit runs under a blanket guard: only the
        # per-file loop below has its own boundary, so a failure in the walk (a
        # NAS mount dropping mid-scan), the deletion loop, or _finish would
        # otherwise escape with the row stranded RUNNING. libraries_due_for_scan
        # skips RUNNING libraries, so that strands all future scheduled scans
        # until a restart runs reset_orphaned_scans. Instead, always land in a
        # terminal state (#24 follow-up).
        try:
            root = Path(library.root_path).expanduser().resolve(strict=False)

            # Revalidate after the transaction/claim boundary.  A mount may be
            # replaced between the first probe and the actual walk.
            try:
                assert_source_root(library)
            except ExternalRootBindingError as exc:
                logger.warning(
                    "scan[lib=%s] aborted: root %s not usable", library_id, root
                )
                return abort(_source_root_error(library, exc))

            # Refresh the detected filesystem class so the UI / watcher know
            # whether real-time watching can work for this root.
            library.fs_kind = detect_fs_kind(root)
            session.add(library)
            session.commit()

            scope: tuple[str, ...] = ()
            if relative_path:
                candidate = (root / relative_path).resolve()
                if candidate != root and root not in candidate.parents:
                    raise ValueError("path_outside_library_root")
                if not candidate.is_dir() or not os.access(candidate, os.R_OK):
                    raise ValueError("path_missing_or_unreadable")
                scope = candidate.relative_to(root).parts

            # One traversal, anchored to the root's descriptor. The root must
            # still be that directory before the listing becomes catalog truth:
            # a replacement mount must not become a new index or deletion set.
            try:
                snapshot = _walk_pinned(
                    root,
                    scope,
                    expected_marker=expected_root_marker(library)
                    if library.writeback_enabled
                    else None,
                    archives=library.archive_mode != ExternalLibraryArchiveMode.IGNORE,
                )
                snapshot.assert_root_unchanged(root)
                if library.writeback_enabled:
                    assert_root_binding(library)
            except ExternalRootBindingError as exc:
                return abort(failure_of(exc))
            disk = snapshot.files
            indexing = library.archive_mode == ExternalLibraryArchiveMode.INDEX
            # Models inside archives are reconciled per archive, below.
            archived_ids = archived_models.archived_file_ids(session, library_id)

            live_files = [
                row
                for row in session.exec(
                    select(File).where(
                        File.external_library_id == library_id,
                        live(File),
                    )
                ).all()
                if row.id not in archived_ids
            ]
            if scope:
                prefix = str(root.joinpath(*scope)) + os.sep
                live_files = [row for row in live_files if row.path.startswith(prefix)]
            db_by_path = {f.path: f for f in live_files}
            tombstones = {
                row.source_key
                for row in session.exec(
                    select(ExternalLibraryTombstone).where(
                        ExternalLibraryTombstone.library_id == library_id,
                        ExternalLibraryTombstone.cleared_at == None,  # noqa: E711
                    )
                ).all()
            }

            def key_of(path: str) -> str:
                return Path(path).relative_to(root).as_posix()

            new_paths = [
                path
                for path in disk
                if path not in db_by_path and key_of(path) not in tombstones
            ]
            absent = [row for path, row in db_by_path.items() if path not in disk]
            moves = _find_moves(snapshot, new_paths, absent)
            moved_ids = {row.id for row in moves.files.values()}
            missing = [row for row in absent if row.id not in moved_ids]
            listed_archives = {
                key_of(path): entry for path, entry in snapshot.archives.items()
            }
            indexed = archived_models.indexed_archives(
                session, library_id, under="/".join(scope) if scope else None
            )
            archive_moves = (
                _find_archive_moves(snapshot, listed_archives, indexed)
                if indexing
                else _ArchiveMoves()
            )
            # An archive gone from the source is one absence, however many
            # models it held. Without indexing they all go, by choice.
            gone_archives = (
                [
                    key
                    for key in indexed
                    if key not in listed_archives
                    and key not in archive_moves.origins.values()
                ]
                if indexing
                else []
            )
            verdict = judge_absences(
                AbsenceEvidence(
                    indexed=len(db_by_path) + (len(indexed) if indexing else 0),
                    absent=len(missing) + len(gone_archives),
                ),
                approved=None if scope else library.approved_removal_count,
            )
            if verdict is AbsenceVerdict.BLOCK:
                summary.block_removals(
                    [row.source_key or row.path for row in missing] + gone_archives
                )
                logger.warning(
                    "scan[lib=%s] blocked: %d of %d indexed files absent",
                    library_id,
                    len(missing),
                    len(db_by_path),
                )
                if scope:
                    # A folder cannot judge its whole source: a full scan
                    # decides, and asks for approval if it must.
                    result = abort(None)
                    request_scan(session, library_id)
                    from app.modules.work import nudge

                    nudge(JobKind.SOURCES_SCAN)
                    return result
                return abort(
                    None,
                    judgement=_RemovalJudgement(len(missing) + len(gone_archives)),
                )

            moved_models: set[int] = set()
            for path, row in moves.files.items():
                del db_by_path[row.path]
                move_linked_file(
                    session,
                    row,
                    path=path,
                    source_key=key_of(path),
                    source_mtime=disk[path].mtime,
                )
                db_by_path[path] = row
                moved_models.add(row.model_id)
                summary.moved += 1
            follow_moved_models(
                session,
                library,
                moved_models,
                lambda key: _mounted_collection(session, key),
            )
            homes = _ScanHomes()
            summary.archives = source_archives.record_archives(
                session,
                library,
                [
                    source_archives.ArchiveSighting(key, entry.size, entry.mtime)
                    for key, entry in listed_archives.items()
                ],
                scan=claim_token,
                home=_mounted_archive_home(session, library, homes),
                remark=False,
            )
            placement = archived_models.ArchivePlacement(
                uri=lambda key: str(root / key),
                home=_mounted_archive_home(session, library, homes),
                tombstoned=lambda key: key in tombstones,
            )
            outcome = archived_models.ArchiveOutcome()
            for new_key, old_key in archive_moves.origins.items():
                outcome.moved += archived_models.move_archive(
                    session, library, old_key, new_key, indexed[old_key], placement
                )

            if job_context is not None:
                job_context.update(
                    stage="hashing",
                    total_steps=len(disk) or 1,
                    total=len(disk),
                )
            progress_updates = _ScanProgressCoalescer(total=len(disk))
            observation_time = utcnow()

            for index, (path, entry) in enumerate(disk.items(), start=1):
                if job_context is not None and progress_updates.should_flush(index):
                    job_context.update(
                        step=index,
                        total_steps=len(disk),
                        label="hashing",
                        stage="hashing",
                        current_item=entry.name,
                        processed=index,
                        progress=index / len(disk) * 100,
                    )
                if path in moves.files:
                    continue
                existing = db_by_path.get(path)
                size, mtime = entry.size, entry.mtime
                try:
                    if existing is None and key_of(path) in tombstones:
                        summary.skipped += 1
                        continue
                    if (
                        existing is not None
                        and existing.size_bytes == size
                        and existing.source_mtime is not None
                        and abs(existing.source_mtime - mtime) <= _MTIME_TOLERANCE_S
                        and not _source_hash_due(existing, observation_time)
                    ):
                        summary.skipped += 1
                        continue
                    with _open_pinned_file(snapshot, entry):
                        if existing is None:
                            _index_external_file(
                                session,
                                library,
                                Path(path),
                                size,
                                mtime,
                                blob_hash=moves.hashes.get(path),
                                homes=homes,
                            )
                            summary.added += 1
                        elif _reindex_changed(
                            session, existing, Path(path), size, mtime
                        ):
                            summary.updated += 1
                        else:
                            summary.skipped += 1
                except Exception as exc:  # noqa: BLE001 — per-file boundary
                    # A failed flush leaves the transaction unusable; without a
                    # rollback every later file fails with PendingRollbackError
                    # and the whole scan ends in ERROR (#633).
                    session.rollback()
                    homes.forget()
                    logger.exception("scan[lib=%s] failed on %s", library_id, path)
                    summary.errors.append(f"{path}: {exc}")

            if indexing:
                _index_mounted_archives(
                    session,
                    library,
                    snapshot,
                    listed_archives,
                    archive_moves.readings,
                    placement,
                    outcome,
                    summary,
                )

            # The listing is applied as absence only while the root is still
            # the directory that was walked.
            try:
                snapshot.assert_root_unchanged(root)
                if library.writeback_enabled:
                    assert_root_binding(library)
            except ExternalRootBindingError as exc:
                return abort(failure_of(exc))
            source_archives.forget_absent(
                session,
                library_id,
                present=set(listed_archives),
                scope="/".join(scope) if scope else None,
            )
            if library.collection_mode == ExternalLibraryCollectionMode.MIRROR:
                _repair_mirrored_collection_names(session, root, set(disk), db_by_path)
            for file_row in missing:
                remove_linked_file(session, file_row)
                summary.removed += 1
            outcome.removed += archived_models.remove_archived(
                session,
                (
                    row
                    for key, archive in indexed.items()
                    if not indexing or key in gone_archives
                    for row in archive.files.values()
                ),
            )
            _report_archives(session, library_id, summary, outcome, indexing)

            # A clean run is OK; a run that completed but had per-file failures is
            # PARTIAL so the green status never hides a persistent error.
            final_status = (
                ExternalLibraryScanStatus.PARTIAL
                if summary.errors
                else ExternalLibraryScanStatus.OK
            )
            snapshot.close()
            snapshot = None
            _finish(
                session,
                library,
                final_status,
                summary,
                claim_token=claim_token,
                judgement=None if scope else _RemovalJudgement(None),
            )
            logger.info(
                "scan[lib=%s] done added=%d updated=%d moved=%d removed=%d "
                "skipped=%d errors=%d",
                library_id,
                summary.added,
                summary.updated,
                summary.moved,
                summary.removed,
                summary.skipped,
                len(summary.errors),
            )
            if job_context is not None:
                # The job itself completed even with per-file errors; the PARTIAL
                # signal lives on the library status and in result.errors.
                job_context.finish(
                    JobOutcome.COMPLETED,
                    result=summary.as_dict(),
                    processed=len(disk),
                    total=len(disk),
                    succeeded=summary.added + summary.updated,
                    skipped=summary.skipped,
                    failed=len(summary.errors),
                    retryable=bool(summary.errors),
                    failed_items=[
                        {
                            "name": item.split(":", 1)[0],
                            "reason": item.split(":", 1)[-1],
                            "retryable": True,
                        }
                        for item in summary.errors
                    ],
                )
        except Exception as exc:  # noqa: BLE001 — never leave the row RUNNING
            logger.exception("scan[lib=%s] crashed", library_id)
            return abort(f"scan_failed: {exc}")

    return summary.as_dict()


def purge_library_index(session: Session, library_id: int) -> int:
    """Soft-delete every indexed file for a library and trash now-empty models.

    Used when a library is removed. NAS bytes are never touched. Returns the
    number of files trashed."""
    now = utcnow()
    files = session.exec(
        select(File).where(File.external_library_id == library_id, live(File))
    ).all()
    affected_models: set[int] = set()
    for f in files:
        f.deleted_at = now
        # The library row is about to be deleted and `files.external_library_id` is a
        # RESTRICT foreign key, so a file still pointing at it makes that delete fail.
        # Detaching here rather than relying on the constraint being absent: it is
        # present on a fresh install and missing on an upgraded one, so leaving it set
        # meant the endpoint returned 500 or 200 depending on how the operator's
        # database came to exist.
        f.external_library_id = None
        session.add(f)
        if f.model_id is not None:
            affected_models.add(f.model_id)
    # Files already in the trash still point at the library, and the same RESTRICT
    # foreign key blocks the delete for them. They stay trashed; only the link goes.
    session.exec(
        update(File)
        .where(File.external_library_id == library_id)
        .values(external_library_id=None)
    )
    content_changed(session, "model", affected_models)
    session.commit()

    surviving_file = (
        select(col(File.id)).where(File.model_id == Model.id, live(File)).exists()
    )
    for model_ids in batched(sorted(affected_models), 500, strict=False):
        empty_models = session.exec(
            select(Model)
            .options(lazyload(Model.tags), lazyload(Model.collection_rel))
            .where(col(Model.id).in_(model_ids), live(Model), ~surviving_file)
        ).all()
        for model in empty_models:
            model.deleted_at = now
            model.updated_at = now
            session.add(model)
    content_changed(session, "model", affected_models)
    session.commit()
    return len(files)


def settle_failed_scan(session: Session, library_id: int, reason: str) -> None:
    """Settle a scan whose Job gave up (its resubmits ran out, or it failed).

    Marks the library ERROR, releases its claim and stamps ``last_scanned_at``
    so the next attempt waits for the library's schedule. Without the stamp, a
    scan that crashes the process (a pathological file, issue #24) would be due
    again immediately and crash-loop; with it, at most one attempt per
    interval, and a manual scan is always still available.
    """
    library = session.get(ExternalLibrary, library_id)
    if library is None:
        return
    now = utcnow()
    library.last_scan_status = ExternalLibraryScanStatus.ERROR
    library.last_scan_summary = json.dumps({"error": reason})
    library.last_scanned_at = now
    library.scan_claim_token = None
    library.scan_claim_expires_at = None
    library.scan_job_id = None
    library.scan_requested_at = None
    library.scan_requested_path = None
    library.updated_at = now
    session.add(library)


def request_scan(
    session: Session, library_id: int, *, relative_path: str | None = None
) -> ExternalLibrary:
    """Record that a scan was asked for; the scan source turns it into a Job.

    Coalesces: a pending request for another folder (or for the whole
    library) widens this one to a full scan.
    """
    library = session.get(ExternalLibrary, library_id)
    if library is None:
        raise ValueError(f"external library {library_id} not found")
    if library.scan_requested_at is None:
        library.scan_requested_path = relative_path
    elif library.scan_requested_path != relative_path:
        library.scan_requested_path = None
    library.scan_requested_at = utcnow()
    session.add(library)
    session.commit()
    session.refresh(library)
    return library


def _take_request(library_id: int) -> tuple[bool, str | None]:
    """Clear and return a pending request as this scan starts."""
    with get_session_factory().scoped_session() as session:
        library = session.get(ExternalLibrary, library_id)
        if library is None:
            return False, None
        requested = library.scan_requested_at is not None
        path = library.scan_requested_path
        library.scan_requested_at = None
        library.scan_requested_path = None
        session.add(library)
        session.commit()
        return requested, path


def libraries_due_for_scan(
    session: Session, *, now: datetime | None = None
) -> list[int]:
    """IDs of enabled libraries a scan is owed to right now.

    A library is owed a scan when someone requested one, when its cron
    schedule has fired since its last scan (manual-only libraries never are),
    or when a scan left it RUNNING and its claim has expired (the process
    running it died). A library whose scan is running under a live claim is
    skipped, so scans never overlap.
    """
    now = now or utcnow()
    due: list[int] = []
    for lib in session.exec(
        select(ExternalLibrary).where(ExternalLibrary.enabled)
    ).all():
        if lib.id is None:
            continue
        claim_live = (
            lib.scan_claim_token is not None
            and lib.scan_claim_expires_at is not None
            and ensure_utc(lib.scan_claim_expires_at) > now
        )
        if claim_live:
            continue
        if lib.scan_requested_at is not None:
            due.append(lib.id)
            continue
        if lib.last_scan_status == ExternalLibraryScanStatus.RUNNING:
            # Stranded: RUNNING with no live claim.
            due.append(lib.id)
            continue
        # last_scanned_at is naive when read back from the DB; ``is_due``
        # normalises it before comparing against the aware ``now``.
        if is_due(lib.scan_schedule, lib.last_scanned_at, now):
            due.append(lib.id)
    return due


def next_scheduled_scan(session: Session, *, now: datetime) -> datetime | None:
    """When the earliest library schedule fires next."""
    upcoming: list[datetime] = []
    for lib in session.exec(
        select(ExternalLibrary).where(ExternalLibrary.enabled)
    ).all():
        if not lib.scan_schedule or not croniter.is_valid(lib.scan_schedule):
            continue
        base = ensure_utc(lib.last_scanned_at) if lib.last_scanned_at else now
        upcoming.append(
            ensure_utc(croniter(lib.scan_schedule, base).get_next(datetime))
        )
    return min(upcoming) if upcoming else None


SCAN_DEFINITION = "sources.scan"


class ScanSource:
    """Libraries owed a scan: requested, scheduled, or stranded."""

    def pending(self, session: Session, *, now: datetime, limit: int):
        from app.db.models import WorkPriority
        from app.modules.administration.runtime_config import external_libraries_enabled
        from app.modules.work.contracts import WorkItem

        if not external_libraries_enabled(session):
            return []
        requested = {
            lib.id
            for lib in session.exec(
                select(ExternalLibrary).where(
                    col(ExternalLibrary.scan_requested_at).is_not(None)
                )
            ).all()
        }
        return [
            WorkItem(
                subject_key=f"library/{library_id}",
                priority=WorkPriority.INTERACTIVE
                if library_id in requested
                else WorkPriority.BACKFILL,
            )
            for library_id in libraries_due_for_scan(session, now=now)[:limit]
        ]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        return next_scheduled_scan(session, now=now)


def _library_id(subject: str) -> int:
    return int(subject.split("/", 1)[1])


def _scan_step(ctx) -> None:
    library_id = _library_id(ctx.subject_key)
    _requested, relative_path = _take_request(library_id)
    scan_library(library_id, relative_path=relative_path, job_context=ctx)


def _cancel_scan(session: Session, subject: str) -> None:
    library = session.get(ExternalLibrary, _library_id(subject))
    if library is not None:
        library.scan_requested_at = None
        library.scan_requested_path = None
        session.add(library)


def _failed_scan(session: Session, subject: str, reason: str) -> None:
    settle_failed_scan(session, _library_id(subject), reason)


def _retry_scan(session: Session, subject: str) -> bool:
    library = session.get(ExternalLibrary, _library_id(subject))
    if library is None:
        return False
    library.scan_requested_at = utcnow()
    session.add(library)
    return True


def definitions():
    from app.db.models import LaneName
    from app.modules.work.contracts import JobDefinition, Step

    return [
        JobDefinition(
            name=JobKind.SOURCES_SCAN,
            lane=LaneName.MAINTENANCE,
            steps=(Step(f"{JobKind.SOURCES_SCAN.value}.run", _scan_step),),
            source=ScanSource(),
            cancel=_cancel_scan,
            on_failure=_failed_scan,
            retry=_retry_scan,
            label="Library scans",
            adds_to_library=True,
        )
    ]
