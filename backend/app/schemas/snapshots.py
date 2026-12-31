"""Administrative control of encrypted backup repositories."""

from datetime import datetime
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from app.db.models.rustic import RepositoryState, SnapshotState


class Enrollment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["create", "open"]
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    location: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    connection_id: int | None = Field(default=None, gt=0)
    primary_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    password: SecretStr
    confirmed: Literal[True]


class Unlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    password: SecretStr


class RepositoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    enabled: bool
    automatic: bool
    time_utc: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


class SnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    snapshot_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class RetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    action: Literal["preview", "forget", "prune"]
    daily: int = Field(ge=1, le=100)
    weekly: int = Field(ge=1, le=100)
    monthly: int = Field(ge=1, le=100)
    token: str | None = Field(default=None, min_length=1, max_length=4096)
    confirmed: Literal[True] | None = None

    @model_validator(mode="after")
    def require_confirmation(self) -> Self:
        if self.action != "preview" and (not self.token or self.confirmed is not True):
            raise ValueError("rustic_confirmation_required")
        return self


class RestoreConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirmed: Literal[True]


class ProblemKind(StrEnum):
    SNAPSHOT = "snapshot"
    COPY = "copy"
    CHECK = "check"
    DAMAGE = "damage"
    CONTENTS = "contents"


class RepositoryProblem(BaseModel):
    kind: ProblemKind
    code: str
    at: datetime


class RepositoryView(BaseModel):
    id: str
    name: str
    location: str
    connection_id: int | None
    rustic_id: str | None
    state: RepositoryState
    primary_id: str | None
    revision: int
    enabled: bool
    automatic: bool
    time_utc: str
    checked_at: datetime | None
    last_snapshot_at: datetime | None
    problems: list[RepositoryProblem]
    error_code: str | None
    same_disk: bool
    latest_job_id: str | None
    latest_outcome: SnapshotState | None


class Overview(BaseModel):
    available: bool
    reason: str | None
    root: str
    retention_enabled: bool
    repositories: list[RepositoryView]


class Entry(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    snapshot_id: str
    created_at: datetime
    verified_at: datetime | None
    failed_check_at: datetime | None = None
    size_bytes: int
    added_bytes: int
    backup_id: str
    original: str | None


class SnapshotPage(BaseModel):
    items: list[Entry]
    total: int


class PreparedExport(BaseModel):
    export_id: str
    snapshot_id: str
    repository_name: str | None
    created_at: datetime
    size_bytes: int
    expires_at: datetime
    interrupted: bool
