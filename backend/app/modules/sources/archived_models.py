"""Models inside a Library source's archives, indexed where they lie.

A source whose ``archive_mode`` is ``index`` reads each archive it holds
(ZIP, 7z, RAR, tar, and the archives inside them up to the layer limit) and
indexes every model file inside as a linked Artifact. The archive is never
copied, extracted to the source or changed: a scan streams each model through
its digest (:mod:`app.modules.ingestion.archive_walk`), and a later read
extracts that one member into a verified temporary file.

The archive is a folder of the source as far as the catalog goes: its models
are named ``kits/bundle.zip/parts/arm.rar/v2/arm.stl``, so they mirror into
the collections ``bundle.zip``, ``parts``, ``arm.rar`` and ``v2``, and trash
and discovery tombstones treat them as any linked file. ``ArchiveMember``
keeps where each one is, and the archive's ``SourceArchive`` row records the
signature it was read at and what of it was skipped.

An archive still at its recorded signature is not read again. A changed one
is read whole and its models reconciled: new ones added, changed ones
refreshed, and the ones it no longer holds removed. An archive the limits
refuse loses its models the same way. An archive that vanished is one unit of
the scan's absence guard, however many models it held; one that reappears
elsewhere in the source with the same models is a move, and its Artifacts
follow it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import batched
from pathlib import Path, PurePosixPath
from typing import Protocol

from sqlalchemy import ColumnElement, delete, exists, func, update
from sqlmodel import Session, col, select

from app.core.cancellation import checkpoint
from app.core.time import utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    ArchiveIndexSkip,
    ArchiveMember,
    ArchiveSkipReason,
    Collection,
    ExternalLibrary,
    File,
    SourceArchive,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.ingestion.archive_formats import named_format
from app.modules.ingestion.archive_walk import (
    ArchiveContents,
    RefusedArchive,
    configured_limits,
    walk_members,
)
from app.modules.ingestion.ingestion import (
    ArtifactCommand,
    ExternalArchived,
    SourceDesign,
    persist_artifact,
    resolve_or_create_model,
)

from .archive_member_content import scratch_workspace
from .linked_files import (
    follow_moved_models,
    invalidate_derivatives,
    move_linked_file,
    remove_linked_file,
)
from .source_archives import MTIME_TOLERANCE_S

# ``File.path`` and ``File.source_key`` hold at most this many characters.
MAX_KEY = 4096
# Keys bound into one statement.
_BATCH = 500
# Skipped parts of archives a scan summary names, beside the counts.
SKIP_SAMPLE = 20

ArchiveReading = ArchiveContents | RefusedArchive


@dataclass(frozen=True)
class ArchiveSignature:
    """What a listing says about an archive's bytes: their size and markers."""

    size: int
    mtime: float | None
    etag: str | None = None


class IndexedSignature(Protocol):
    """The signature an archive's models were last indexed at, if they were."""

    @property
    def indexed_size(self) -> int | None: ...
    @property
    def indexed_mtime(self) -> float | None: ...
    @property
    def indexed_etag(self) -> str | None: ...


def indexed_at(row: IndexedSignature | None, signature: ArchiveSignature) -> bool:
    """Whether the archive's models were indexed at exactly this signature.

    A signature with neither an mtime nor an ETag proves nothing, so such an
    archive is read on every scan, as a linked file without markers is.
    """
    if row is None or row.indexed_size != signature.size:
        return False
    usable = False
    if signature.mtime is not None:
        usable = True
        if (
            row.indexed_mtime is None
            or abs(row.indexed_mtime - signature.mtime) > MTIME_TOLERANCE_S
        ):
            return False
    if signature.etag:
        usable = True
        if signature.etag != row.indexed_etag:
            return False
    return usable


def wanted(name: str) -> bool:
    """Whether a member named *name* is a file the library indexes."""
    return PurePosixPath(name).suffix.lower() in SUFFIX_TO_FILE_TYPE


def view_key(archive_key: str, member_path: str) -> str:
    """A member's source key: its archive's key, then its path inside."""
    return f"{archive_key}/{member_path}"


def read_archive(path: Path, archive_key: str) -> ArchiveReading:
    """Read the archive at *path*, which the source keeps at *archive_key*.

    An ``OSError`` reading *path* itself propagates: the archive could not be
    read this time, which says nothing about what it holds.
    """
    archive = named_format(archive_key)
    if archive is None:
        raise ValueError(f"{archive_key!r} does not name an archive")
    return walk_members(
        path,
        archive,
        limits=configured_limits(),
        wanted=wanted,
        workspace=scratch_workspace,
        on_chunk=checkpoint,
    )


@dataclass
class IndexedArchive:
    """The live models one archive's last reading indexed, by source key."""

    size: int
    files: dict[str, File] = field(default_factory=dict)

    def fingerprint(self, archive_key: str) -> frozenset[tuple[str, str]]:
        start = len(archive_key) + 1
        return frozenset((key[start:], row.sha256) for key, row in self.files.items())


def fingerprint(contents: ArchiveContents) -> frozenset[tuple[str, str]]:
    """What an archive holds, as a move compares it: each path and digest."""
    return frozenset((member.path, member.sha256) for member in contents.members)


def indexed_archives(
    session: Session,
    library_id: int,
    *,
    archive_keys: Iterable[str] | None = None,
    under: str | None = None,
) -> dict[str, IndexedArchive]:
    """The archives of a source with live indexed models, by archive key.

    ``archive_keys`` limits the read to those archives and ``under`` to the
    archives inside that folder of the source.
    """
    query = (
        select(File, ArchiveMember)
        .join(ArchiveMember, col(ArchiveMember.file_id) == col(File.id))
        .where(col(ArchiveMember.library_id) == library_id, live(File))
    )
    if under:
        query = query.where(col(ArchiveMember.archive_key).startswith(f"{under}/"))
    rows: list[tuple[File, ArchiveMember]] = []
    if archive_keys is None:
        rows.extend(session.exec(query).all())
    else:
        for keys in batched(sorted(set(archive_keys)), _BATCH, strict=False):
            rows.extend(
                session.exec(
                    query.where(col(ArchiveMember.archive_key).in_(keys))
                ).all()
            )
    archives: dict[str, IndexedArchive] = {}
    for file_row, member in rows:
        indexed = archives.setdefault(
            member.archive_key, IndexedArchive(member.archive_size)
        )
        indexed.files[file_row.source_key or file_row.path] = file_row
    return archives


def indexed_archive_keys(
    session: Session, library_id: int, *, under: str | None = None
) -> frozenset[str]:
    """The keys :func:`indexed_archives` would answer, without their models."""
    query = (
        select(ArchiveMember.archive_key)
        .join(File, col(File.id) == col(ArchiveMember.file_id))
        .where(col(ArchiveMember.library_id) == library_id, live(File))
        .distinct()
    )
    if under:
        query = query.where(col(ArchiveMember.archive_key).startswith(f"{under}/"))
    return frozenset(session.exec(query).all())


def is_archived() -> ColumnElement[bool]:
    """Whether a File is a model inside an archive (reconciled per archive)."""
    return exists().where(col(ArchiveMember.file_id) == col(File.id))


@dataclass(frozen=True)
class ArchivePlacement:
    """How one source names and files the models inside its archives.

    Each callable takes a model's source key. ``uri`` is the File's path,
    ``home`` the collection a new Model is filed in, ``tombstoned`` whether
    the user trashed it, and ``taken`` whether another linked file of the
    source already has that key (a remote source can hold a real object at
    ``bundle.zip/a.stl`` beside the archive ``bundle.zip``).
    """

    uri: Callable[[str], str]
    home: Callable[[str], Collection | None]
    tombstoned: Callable[[str], bool]
    taken: Callable[[str], bool] = lambda _key: False


@dataclass
class ArchiveOutcome:
    """What indexing archives changed, for the scan summary."""

    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    moved: int = 0


def _archive_row(session: Session, library_id: int, archive_key: str) -> SourceArchive:
    row = session.exec(
        select(SourceArchive).where(
            col(SourceArchive.library_id) == library_id,
            col(SourceArchive.source_key) == archive_key,
        )
    ).first()
    if row is None:
        # The scan records every archive it lists before reading any.
        raise RuntimeError(f"archive {archive_key!r} was read before it was listed")
    return row


def apply_reading(
    session: Session,
    library: ExternalLibrary,
    archive_key: str,
    signature: ArchiveSignature,
    reading: ArchiveReading,
    placement: ArchivePlacement,
    outcome: ArchiveOutcome,
) -> None:
    """Make the archive's indexed models what this reading of it found."""
    library_id = stored_id(library)
    archive_row = _archive_row(session, library_id, archive_key)
    existing = indexed_archives(session, library_id, archive_keys=[archive_key])
    files = existing[archive_key].files if archive_key in existing else {}
    skips: list[tuple[str | None, int, ArchiveSkipReason]] = []
    if isinstance(reading, RefusedArchive):
        skips.append((None, 1, reading.reason))
        members: tuple = ()
    else:
        skips.extend((item.path, item.layer, item.reason) for item in reading.skipped)
        members = reading.members
    for member in members:
        key = view_key(archive_key, member.path)
        uri = placement.uri(key)
        if len(key) > MAX_KEY or len(uri) > MAX_KEY:
            skips.append(
                (member.path, len(member.chain), ArchiveSkipReason.PATH_TOO_DEEP)
            )
            continue
        row = files.pop(key, None)
        if row is None:
            if placement.tombstoned(key):
                outcome.skipped += 1
            elif placement.taken(key):
                skips.append(
                    (member.path, len(member.chain), ArchiveSkipReason.DUPLICATE_ENTRY)
                )
            else:
                _index_member(
                    session,
                    library,
                    archive_key,
                    signature,
                    member,
                    key,
                    uri,
                    placement,
                )
                outcome.added += 1
        elif row.sha256 == member.sha256 and row.size_bytes == member.size:
            outcome.skipped += 1
        else:
            row.sha256 = member.sha256
            row.size_bytes = member.size
            row.source_mtime = signature.mtime
            row.source_verified_at = utcnow()
            row.uploaded_at = utcnow()
            session.add(row)
            # One commit: the new digest is confirmed together with the
            # invalidation of what was derived from the old bytes.
            invalidate_derivatives(session, row)
            outcome.updated += 1
    for row in files.values():
        remove_linked_file(session, row)
        outcome.removed += 1
    session.execute(
        update(ArchiveMember)
        .where(
            col(ArchiveMember.library_id) == library_id,
            col(ArchiveMember.archive_key) == archive_key,
        )
        .values(
            archive_size=signature.size,
            archive_mtime=signature.mtime,
            archive_etag=signature.etag,
        )
    )
    session.execute(
        delete(ArchiveIndexSkip).where(
            col(ArchiveIndexSkip.archive_id) == archive_row.id
        )
    )
    for path, layer, reason in skips:
        session.add(
            ArchiveIndexSkip(
                archive_id=stored_id(archive_row),
                path=path,
                layer=layer,
                reason=reason,
            )
        )
    archive_row.indexed_size = signature.size
    archive_row.indexed_mtime = signature.mtime
    archive_row.indexed_etag = signature.etag
    session.add(archive_row)
    session.commit()


def _index_member(
    session: Session,
    library: ExternalLibrary,
    archive_key: str,
    signature: ArchiveSignature,
    member,
    key: str,
    uri: str,
    placement: ArchivePlacement,
) -> None:
    name = PurePosixPath(member.chain[-1]).name
    model, created = resolve_or_create_model(
        session,
        dedup_hash=member.sha256,
        model_name=PurePosixPath(name).stem,
        actor=None,
        collection=lambda: placement.home(key),
    )
    if not created and model.collection_id is None:
        home = placement.home(key)
        if home is not None:
            model.collection_id = home.id
            session.add(model)
            session.commit()
            session.refresh(model)
    persist_artifact(
        session,
        ArtifactCommand(
            model=model,
            # Never read for an archived member: see ExternalArchived.
            staged_path=Path(uri),
            original_filename=name,
            file_type=SUFFIX_TO_FILE_TYPE[PurePosixPath(name).suffix.lower()],
            blob_hash=member.sha256,
            design=SourceDesign(member.sha256),
            destination=ExternalArchived(
                uri,
                stored_id(library),
                source_key=key,
                verified_at=utcnow(),
                source_mtime=signature.mtime,
                size=member.size,
                archive_key=archive_key,
                chain=member.chain,
                archive_size=signature.size,
                archive_mtime=signature.mtime,
                archive_etag=signature.etag,
            ),
        ),
    )


def find_move(
    archive_key: str,
    signature: ArchiveSignature,
    reading: ArchiveReading,
    vanished: dict[str, IndexedArchive],
) -> str | None:
    """The vanished archive a newly seen one is, moved: same size, same models."""
    if not isinstance(reading, ArchiveContents) or not reading.members:
        return None
    found = fingerprint(reading)
    return next(
        (
            old_key
            for old_key, indexed in sorted(vanished.items())
            if old_key != archive_key
            and indexed.size == signature.size
            and indexed.fingerprint(old_key) == found
        ),
        None,
    )


def move_archive(
    session: Session,
    library: ExternalLibrary,
    old_key: str,
    new_key: str,
    indexed: IndexedArchive,
    placement: ArchivePlacement,
) -> int:
    """Point every model of a moved archive at the archive's new location.

    Each File keeps its id, derivatives and links, as a moved linked file
    does; a Model follows into the collection of its new folder. The caller
    then applies the archive's reading at its new key.
    """
    library_id = stored_id(library)
    start = len(old_key)
    for old_view, row in indexed.files.items():
        new_view = new_key + old_view[start:]
        move_linked_file(
            session,
            row,
            path=placement.uri(new_view),
            source_key=new_view,
            source_mtime=row.source_mtime,
        )
    session.execute(
        update(ArchiveMember)
        .where(
            col(ArchiveMember.library_id) == library_id,
            col(ArchiveMember.archive_key) == old_key,
        )
        .values(archive_key=new_key)
    )
    # Should the old archive turn up after all (a remote listing is not yet
    # complete), it is read anew rather than trusted to still be indexed.
    session.execute(
        update(SourceArchive)
        .where(
            col(SourceArchive.library_id) == library_id,
            col(SourceArchive.source_key) == old_key,
        )
        .values(indexed_size=None, indexed_mtime=None, indexed_etag=None)
    )
    session.commit()
    follow_moved_models(
        session,
        library,
        {row.model_id for row in indexed.files.values()},
        placement.home,
    )
    return len(indexed.files)


def remove_archived(session: Session, files: Iterable[File]) -> int:
    """Remove models whose archive is gone, as gone linked files are."""
    removed = 0
    for row in files:
        remove_linked_file(session, row)
        removed += 1
    return removed


def forget_index(session: Session, library_id: int) -> None:
    """Forget what a source's archives were read at, once it stops indexing.

    Its models are removed by the same scan. Should it index archives again,
    every archive is read anew rather than trusted to be indexed already.
    """
    archive_ids = select(SourceArchive.id).where(
        col(SourceArchive.library_id) == library_id
    )
    session.execute(
        delete(ArchiveIndexSkip).where(
            col(ArchiveIndexSkip.archive_id).in_(archive_ids)
        )
    )
    session.execute(
        update(SourceArchive)
        .where(
            col(SourceArchive.library_id) == library_id,
            col(SourceArchive.indexed_size).is_not(None),
        )
        .values(indexed_size=None, indexed_mtime=None, indexed_etag=None)
    )
    session.commit()


def reread_archive_holding(session: Session, library_id: int, source_key: str) -> None:
    """Have the next scan read the archive that holds *source_key* again.

    A rediscovered model inside an unchanged archive would otherwise wait for
    the archive to change. The caller commits.
    """
    session.execute(
        update(SourceArchive)
        .where(
            col(SourceArchive.library_id) == library_id,
            func.substr(source_key, 1, func.length(SourceArchive.source_key) + 1)
            == SourceArchive.source_key + "/",
        )
        .values(indexed_size=None, indexed_mtime=None, indexed_etag=None)
    )


@dataclass(frozen=True)
class SkipReport:
    """Every part of a source's archives that was not read, summarised."""

    counts: dict[str, int]
    sample: list[str]


def skip_report(session: Session, library_id: int) -> SkipReport:
    rows = session.exec(
        select(SourceArchive.source_key, ArchiveIndexSkip.path, ArchiveIndexSkip.reason)
        .join(SourceArchive, col(SourceArchive.id) == col(ArchiveIndexSkip.archive_id))
        .where(col(SourceArchive.library_id) == library_id)
        .order_by(col(SourceArchive.source_key), col(ArchiveIndexSkip.path))
    ).all()
    counts: dict[str, int] = {}
    sample: list[str] = []
    for archive_key, path, raw_reason in rows:
        reason = ArchiveSkipReason(raw_reason)
        counts[reason.value] = counts.get(reason.value, 0) + 1
        if len(sample) < SKIP_SAMPLE:
            where = archive_key if path is None else view_key(archive_key, path)
            sample.append(f"{where}: {reason.value}")
    return SkipReport(counts, sample)
