"""What a backup operation reports: progress, results and lifecycle errors."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

from app.core.logging import get_logger

logger = get_logger(__name__)


class BackupStage(StrEnum):
    SNAPSHOTTING = "snapshotting"
    ARCHIVING = "archiving"
    VERIFYING = "verifying"
    PUBLISHING = "publishing"
    FINALIZING = "finalizing"


class BackupProgress(Protocol):
    def __call__(
        self,
        stage: BackupStage,
        *,
        processed: int | None = None,
        total: int | None = None,
        destination: str | None = None,
    ) -> None: ...


class DatabaseBackupNotSupportedError(RuntimeError):
    """Raised when the configured database has no integrated snapshot adapter."""


class BackupOwnershipError(RuntimeError):
    """A backup target lacks current operation-level ownership proof."""


class BackupDownloadError(RuntimeError):
    """A remote archive could not be fetched, or arrived different."""


class BackupDeleteUnsupportedError(BackupOwnershipError):
    """The destination has no safe deletion operation for this owned copy."""

    def __init__(self) -> None:
        super().__init__("backup_exact_delete_unsupported")


@dataclass(frozen=True)
class DatabaseBackupCapability:
    database_backend: str
    create_supported: bool
    restore_supported: bool


@dataclass
class BackupMeta:
    id: str
    created_at: str
    size_bytes: int
    storage_backend: str
    file_count: int
    app_version: str
    path: str  # local path to the tar.gz, or S3 key if cloud-only
    location: str = "local"  # "local" | "s3"
    # Content identity is deliberately separate from the human-facing id.  An
    # id is a filename convention and can collide after a copy or migration.
    archive_sha256: str | None = None
    provider_ref: str | None = None
    source_ref: str | None = None
    namespace: str | None = None
    # For a logical id with several sources these make the deterministic
    # precedence visible to operators.  They are presentation metadata only;
    # ``source_ref`` remains the sole authorization for an operation.
    canonical: bool = False
    precedence: int = 0
    run_id: str | None = None
    outcome: str | None = None
    destination_results: list[dict] | None = None


@dataclass
class BackupVerification:
    backup_id: str
    valid: bool
    app_compatible: bool
    manifest_version: str | None
    checked_members: int
    findings: list[dict[str, str | int]]


BackupOwnershipVerificationStatus = Literal[
    "valid", "missing", "inaccessible", "identity", "digest", "corrupt"
]


@dataclass(frozen=True)
class BackupOwnershipVerification:
    """Verification result for one exact ownership-ledger row."""

    ownership_id: int
    status: BackupOwnershipVerificationStatus
    verification: BackupVerification | None = None
    error: str | None = None
