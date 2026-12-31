"""Encrypted repository bindings, operation intent and the recoverable snapshot index."""

from enum import StrEnum
from uuid import uuid4

from pydantic import NaiveDatetime
from sqlalchemy import BigInteger, CheckConstraint, Column, Index, UniqueConstraint
from sqlmodel import Field

from app.core.time import utcnow
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel


class RepositoryState(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"
    LOCKED = "locked"


class SnapshotAction(StrEnum):
    INITIALIZE = "initialize"
    OPEN = "open"
    CREATE = "create"
    REFRESH = "refresh"
    CHECK = "check"
    VERIFY = "verify"
    EXPORT = "export"
    COPY = "copy"
    PREVIEW = "preview"
    FORGET = "forget"
    PRUNE = "prune"


class SnapshotState(StrEnum):
    QUEUED = "queued"
    PUBLISHING = "publishing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RusticRepository(SQLModel, table=True):
    __tablename__ = "rustic_repositories"
    __table_args__ = (
        enum_check("state", RepositoryState),
        CheckConstraint(
            "state != 'ready' OR (rustic_id IS NOT NULL AND password_secret IS NOT NULL)",
            name="ready_identity",
        ),
        CheckConstraint(
            "NOT automatic OR (enabled AND primary_id IS NULL)", name="primary_schedule"
        ),
        Index("ix_rustic_schedule", "automatic", "time_utc", "last_attempt_at"),
    )

    id: str = Field(
        default_factory=lambda: uuid4().hex, primary_key=True, max_length=32
    )
    name: str = Field(max_length=100)
    location: str = Field(max_length=64)
    connection_id: int | None = Field(
        default=None, foreign_key="storage_connections.id", index=True
    )
    target: str = Field(max_length=64, unique=True)
    rustic_id: str | None = Field(default=None, max_length=64, unique=True)
    password_secret: str | None = Field(
        sa_column=Column(EncryptedText(), nullable=True), repr=False
    )
    state: RepositoryState = Field(
        default=RepositoryState.PENDING,
        sa_column=Column(EnumText(RepositoryState), nullable=False),
    )
    primary_id: str | None = Field(
        default=None, foreign_key="rustic_repositories.id", index=True
    )
    revision: int = 1
    enabled: bool = False
    automatic: bool = False
    time_utc: str = Field(default="02:00", max_length=5)
    last_attempt_at: NaiveDatetime | None = None
    checked_at: NaiveDatetime | None = None
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    error_code: str | None = Field(default=None, max_length=128)
    latest_job_id: str | None = Field(default=None, max_length=64)


class RusticTask(SQLModel, table=True):
    __tablename__ = "rustic_tasks"
    __table_args__ = (
        enum_check("action", SnapshotAction),
        enum_check("state", SnapshotState),
        Index("ix_rustic_repo_activity", "repository_id", "state", "created_at"),
        Index("ix_rustic_source_activity", "source_id", "state"),
        UniqueConstraint("run_id", "repository_id"),
    )
    id: str = Field(primary_key=True, max_length=64)
    run_id: str = Field(max_length=64)
    repository_id: str = Field(max_length=32)
    target: str = Field(max_length=64)
    revision: int
    action: SnapshotAction = Field(
        sa_column=Column(EnumText(SnapshotAction), nullable=False)
    )
    state: SnapshotState = Field(
        default=SnapshotState.QUEUED,
        sa_column=Column(EnumText(SnapshotState), nullable=False),
    )
    scheduled: bool = False
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    source_id: str | None = Field(default=None, max_length=32)
    source_snapshot_id: str | None = Field(default=None, max_length=64)
    snapshot_id: str | None = Field(default=None, max_length=64)
    manifest_sha256: str | None = Field(default=None, max_length=64)
    error_code: str | None = Field(default=None, max_length=128)
    export_id: str | None = Field(default=None, max_length=128)
    retention_json: str | None = None


class RusticSnapshot(SQLModel, table=True):
    __tablename__ = "rustic_snapshots"
    __table_args__ = (
        Index("ix_rustic_snapshots_page", "repository_id", "created_at", "snapshot_id"),
    )
    repository_id: str = Field(
        primary_key=True, foreign_key="rustic_repositories.id", ondelete="CASCADE"
    )
    snapshot_id: str = Field(primary_key=True, max_length=64)
    backup_id: str = Field(max_length=64)
    manifest_sha256: str = Field(max_length=64)
    original: str | None = Field(default=None, max_length=64)
    created_at: NaiveDatetime
    verified_at: NaiveDatetime | None = None
    size_bytes: int = Field(sa_column=Column(BigInteger, nullable=False))
    added_bytes: int = Field(sa_column=Column(BigInteger, nullable=False))
    scheduled: bool = False
