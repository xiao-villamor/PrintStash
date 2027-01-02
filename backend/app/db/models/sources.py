"""External libraries, scan checkpoints, discovery inventories and tombstones."""

from typing import ClassVar, Optional
from uuid import uuid4

from pydantic import NaiveDatetime
from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, column_property
from sqlmodel import Field, select

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel
from .library import LibraryRevision
from .types import (
    ArchiveSkipReason,
    ExternalLibraryArchiveMode,
    ExternalLibraryCollectionMode,
    ExternalLibraryScanStatus,
    ExternalLibraryWatchMode,
    LibrarySourceKind,
)


class ExternalLibrary(SQLModel, table=True):
    """A user-managed mounted or remote source indexed into the catalog.

    The source is authoritative. PrintStash stores generated thumbnails and
    metadata, then reads originals through ArtifactContent. Every source is
    read-only unless a mounted one has write-back switched on, which allows
    create-only writes. S3, WebDAV, SFTP, and Google Drive sources are always
    read-only.
    Trash and garbage collection never delete source bytes.
    """

    __tablename__ = "external_libraries"
    __table_args__ = (enum_check("archive_mode", ExternalLibraryArchiveMode),)

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    edit_identity: str = Field(default_factory=lambda: uuid4().hex, max_length=32)
    database_epoch: ClassVar[Mapped[str]]
    name: str = Field(max_length=128)
    root_path: str = Field(max_length=1024)
    source_kind: LibrarySourceKind = Field(
        default=LibrarySourceKind.MOUNTED, index=True
    )
    connection_id: Optional[int] = Field(
        default=None, foreign_key="storage_connections.id", index=True
    )
    source_prefix: str = Field(default="", max_length=1024)
    # Create-only write-back into a mounted source. Off by default: a source
    # is read-only and PrintStash writes nothing into it. Remote sources never
    # enable it.
    writeback_enabled: bool = Field(default=False)
    # Random, durable identity for the exact external root, proven by the
    # marker file write-back creates. Set whenever write-back is on; a
    # read-only source never needs one.
    root_identity: Optional[str] = Field(default=None, max_length=64, index=True)
    enabled: bool = Field(default=True, index=True)
    # Legacy fixed-interval scheduling. Retained for back-compat / migration
    # source; ``scan_schedule`` (cron) is now the source of truth.
    scan_interval_minutes: int = Field(default=60)
    # Cron expression driving scheduled scans. Empty string = manual only.
    scan_schedule: str = Field(default="0 * * * *", max_length=128)
    # Whether to watch the folder for real-time changes (see enum docstring).
    watch_mode: ExternalLibraryWatchMode = Field(default=ExternalLibraryWatchMode.AUTO)
    # Last-detected filesystem class ("local" / "network" / "unknown"). Display
    # only — explains why watching is or isn't active. Refreshed on each scan /
    # watcher (re)start.
    fs_kind: Optional[str] = Field(default=None, max_length=16)

    collection_mode: ExternalLibraryCollectionMode = Field(
        default=ExternalLibraryCollectionMode.MIRROR
    )
    target_collection_id: Optional[int] = Field(
        default=None, foreign_key="collections.id"
    )
    # Whether scans list the source's archive files (see the enum). Off for
    # every source until an administrator switches it on.
    archive_mode: ExternalLibraryArchiveMode = Field(
        default=ExternalLibraryArchiveMode.IGNORE,
        sa_column=Column(
            EnumText(ExternalLibraryArchiveMode),
            nullable=False,
            server_default=ExternalLibraryArchiveMode.IGNORE.value,
        ),
    )

    last_scanned_at: Optional[NaiveDatetime] = Field(default=None)
    last_scan_status: Optional[ExternalLibraryScanStatus] = Field(default=None)
    # JSON blob: {"added": n, "updated": n, "removed": n, "skipped": n,
    #             "errors": [..], "error": "..."}
    last_scan_summary: Optional[str] = Field(default=None, sa_column=Column(Text))
    scan_claim_token: Optional[str] = Field(default=None, max_length=64, index=True)
    scan_claim_expires_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    scan_job_id: Optional[str] = Field(default=None, max_length=64, index=True)
    # A scan someone asked for (the "scan now" button, the folder watcher).
    # Intent the scan source reads; the scan clears it when it starts.
    # ``scan_requested_path`` narrows the request to one folder; two requests
    # for different folders widen it to a full scan.
    scan_requested_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    scan_requested_path: Optional[str] = Field(default=None, max_length=4096)
    # Removals the last complete scan proposed but did not apply, because
    # they were more than the absence guard lets a scan conclude on its own.
    # NULL when nothing awaits approval.
    pending_removal_count: Optional[int] = Field(default=None)
    # The proposal an administrator approved; the next full scan consumes it
    # and applies at most this many removals.
    approved_removal_count: Optional[int] = Field(default=None)

    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class ExternalLibraryTrialDigest(SQLModel, table=True):
    """Bytes that require review even after a mounted file changes or disappears."""

    __tablename__ = "external_library_trial_digests"
    __table_args__ = (CheckConstraint("length(sha256) = 64", name="sha256_length"),)

    library_id: int = Field(
        foreign_key="external_libraries.id", ondelete="CASCADE", primary_key=True
    )
    sha256: str = Field(primary_key=True, max_length=64)


class ExternalLibraryTombstone(SQLModel, table=True):
    """Suppress automatic re-import after a source-backed Artifact is trashed."""

    __tablename__ = "external_library_tombstones"
    __table_args__ = (
        UniqueConstraint(
            "library_id", "source_key", name="uq_external_tombstone_source_key"
        ),
        Index(
            "ix_external_tombstones_active_digest",
            "library_id",
            "sha256",
            sqlite_where=text("cleared_at IS NULL AND sha256 IS NOT NULL"),
            postgresql_where=text("cleared_at IS NULL AND sha256 IS NOT NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    library_id: int = Field(
        foreign_key="external_libraries.id", index=True, ondelete="CASCADE"
    )
    source_key: str = Field(max_length=4096)
    sha256: Optional[str] = Field(default=None, max_length=64)
    reason: str = Field(default="removed", max_length=32)
    created_at: NaiveDatetime = Field(default_factory=utcnow, index=True)
    cleared_at: Optional[NaiveDatetime] = Field(default=None, index=True)


class ExternalLibraryCheckpoint(SQLModel, table=True):
    """Restart-safe cursor and complete-epoch evidence for bounded scans."""

    __tablename__ = "external_library_checkpoints"
    __table_args__ = (
        UniqueConstraint("library_id", name="uq_external_library_checkpoint"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    library_id: int = Field(foreign_key="external_libraries.id", ondelete="CASCADE")
    epoch: str = Field(max_length=64, index=True)
    cursor: Optional[str] = Field(default=None, max_length=2048)
    complete: bool = Field(default=False, index=True)
    observed_keys_json: str = Field(
        default="[]", sa_column=Column(Text, nullable=False)
    )
    metadata_ops: int = 0
    bytes_read: int = Field(default=0, sa_column=Column(BigInteger, nullable=False))
    backoff_until: Optional[NaiveDatetime] = Field(default=None, index=True)
    started_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
    completed_at: Optional[NaiveDatetime] = None


class RemoteDiscoveryInventory(SQLModel, table=True):
    """Target-bound snapshot; incomplete listings grant no absence evidence."""

    __tablename__ = "remote_discovery_inventories"
    id: str = Field(primary_key=True, max_length=64)
    target_ref: str = Field(max_length=64, index=True)
    prefix: str = Field(sa_column=Column(Text, nullable=False))
    complete: bool = False
    metadata_ops: int = 0
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow, index=True)


class RemoteDiscoveryDirectory(SQLModel, table=True):
    __tablename__ = "remote_discovery_directories"
    __table_args__ = (
        UniqueConstraint("inventory_id", "path_hash", name="uq_discovery_directory"),
        Index("ix_discovery_directory_pending", "inventory_id", "complete", "id"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    inventory_id: str = Field(
        foreign_key="remote_discovery_inventories.id", ondelete="CASCADE", index=True
    )
    parent_id: Optional[int] = Field(
        default=None,
        foreign_key="remote_discovery_directories.id",
        ondelete="CASCADE",
        index=True,
    )
    path: str = Field(sa_column=Column(Text, nullable=False))
    path_hash: str = Field(max_length=64)
    complete: bool = False
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class RemoteDiscoveryEntry(SQLModel, table=True):
    __tablename__ = "remote_discovery_entries"
    __table_args__ = (
        UniqueConstraint("inventory_id", "key_hash", name="uq_discovery_entry"),
        Index("ix_discovery_entry_page", "inventory_id", "id"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    inventory_id: str = Field(
        foreign_key="remote_discovery_inventories.id", ondelete="CASCADE", index=True
    )
    directory_id: int = Field(
        foreign_key="remote_discovery_directories.id", ondelete="CASCADE", index=True
    )
    source_key: str = Field(sa_column=Column(Text, nullable=False))
    key_hash: str = Field(max_length=64)
    size: int = Field(sa_column=Column(BigInteger, nullable=False))
    modified_at: Optional[NaiveDatetime] = None
    etag: Optional[str] = None
    version_id: Optional[str] = None
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class ExternalLibraryObservation(SQLModel, table=True):
    """Indexed seen-key evidence bound to the epoch's linked File row."""

    __tablename__ = "external_library_observations"
    __table_args__ = (
        UniqueConstraint("checkpoint_id", "key_hash", name="uq_library_observation"),
        Index("ix_library_observation_file", "checkpoint_id", "file_id"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    checkpoint_id: int = Field(
        foreign_key="external_library_checkpoints.id", ondelete="CASCADE", index=True
    )
    key_hash: str = Field(max_length=64)
    file_id: Optional[int] = Field(
        default=None, foreign_key="files.id", ondelete="CASCADE"
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class SourceArchive(SQLModel, table=True):
    """An archive file a Library source holds, listed in its folder.

    A scan of a source whose ``archive_mode`` lists archives mirrors each
    archive file it sees into one row, and removes the row once the archive
    is gone. It is neither a Model nor an Artifact: nothing is extracted,
    hashed or copied, and a download streams the source's current bytes after
    checking they are still the size (and mtime) the scan recorded.
    """

    __tablename__ = "source_archives"
    __table_args__ = (
        UniqueConstraint("library_id", "source_key", name="uq_source_archive_key"),
        # The folder listing: one collection's archives by name.
        Index("ix_source_archive_collection_name", "collection_id", "name"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # Reads by library use the unique (library_id, source_key) index.
    library_id: int = Field(foreign_key="external_libraries.id", ondelete="CASCADE")
    # Source-relative path, as ``File.source_key`` for linked files.
    source_key: str = Field(max_length=4096)
    # The folder's collection; NULL files it at the library root.
    collection_id: Optional[int] = Field(
        default=None, foreign_key="collections.id", ondelete="SET NULL"
    )
    name: str = Field(max_length=1024)
    size_bytes: int = Field(sa_column=Column(BigInteger, nullable=False))
    # The source's modification time; NULL when a remote listing has none.
    source_mtime: Optional[float] = None
    # The scan that last saw the archive: the mounted scan's claim or the
    # remote discovery epoch. A completed scan removes rows it did not see.
    observed_scan: str = Field(max_length=64)
    # The size, mtime and ETag the models inside were last indexed at, by a
    # source that indexes archives. An archive still at that signature is not
    # read again; ``indexed_size`` is NULL until it has been read.
    indexed_size: Optional[int] = Field(
        default=None, sa_column=Column(BigInteger, nullable=True)
    )
    indexed_mtime: Optional[float] = None
    indexed_etag: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class ArchiveIndexSkip(SQLModel, table=True):
    """Part of an indexed archive that was not read, and why.

    Rewritten each time the archive is read, so it describes the archive's
    current bytes. ``path`` is the entry's path inside the archive, inner
    archives as folders (``parts/arm.rar/v2/arm.stl``); NULL is the archive
    itself, none of whose models are then indexed.
    """

    __tablename__ = "archive_index_skips"
    __table_args__ = (enum_check("reason", ArchiveSkipReason),)

    id: Optional[int] = Field(default=None, primary_key=True)
    archive_id: int = Field(
        foreign_key="source_archives.id", ondelete="CASCADE", index=True
    )
    path: Optional[str] = Field(default=None, max_length=4096)
    # Archive layer of the entry: 1 is the archive in the source.
    layer: int = Field(ge=1)
    reason: ArchiveSkipReason = Field(
        sa_column=Column(EnumText(ArchiveSkipReason), nullable=False)
    )


class ArchiveMember(SQLModel, table=True):
    """Where inside a source's archive an indexed Artifact's bytes are.

    The Artifact (a linked ``File``) is indexed in place like a file of the
    source: ``File.source_key`` is its path with each archive as a folder
    (``kits/bundle.zip/parts/arm.rar/v2/arm.stl``), unique in the source, so
    trash and discovery tombstones treat it as any linked file. This row
    keeps what reading it needs: the archive in the source, the member's name
    in each archive layer, and the archive's size and mtime when it was read.
    """

    __tablename__ = "archive_members"
    __table_args__ = (
        Index("ix_archive_member_library_archive", "library_id", "archive_key"),
        Index("uq_archive_member_file", "file_id", unique=True),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    file_id: int = Field(foreign_key="files.id", ondelete="CASCADE")
    library_id: int = Field(foreign_key="external_libraries.id", ondelete="CASCADE")
    # The archive's source-relative path, as ``SourceArchive.source_key``.
    archive_key: str = Field(max_length=4096)
    # The member's name in each archive layer, outermost first, with ``/``
    # between folders; the last names the Artifact's own file.
    chain: list[str] = Field(sa_column=Column(JSON, nullable=False))
    # The archive as it was read. A read of the member refuses an archive
    # that no longer matches; a remote listing may lack an mtime or ETag.
    archive_size: int = Field(sa_column=Column(BigInteger, nullable=False))
    archive_mtime: Optional[float] = None
    archive_etag: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )


ExternalLibrary.database_epoch = column_property(
    select(LibraryRevision.epoch).where(LibraryRevision.id == 1).scalar_subquery()
)
