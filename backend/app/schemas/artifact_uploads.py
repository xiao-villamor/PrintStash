"""Public, provider-neutral schemas for resumable Artifact uploads."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.db.models import FileRevisionStatus
from app.schemas.instants import UtcInstant

UploadPurpose = Literal[
    "model",
    "gcode",
    "revision",
    "design_version",
    "archive",
    "browser_capture",
    "url_import",
    "slicer",
    "external_writeback",
]


class ArtifactUploadCreate(BaseModel):
    purpose: UploadPurpose
    target_role: str = Field(min_length=1, max_length=32)
    target_id: str | None = Field(default=None, max_length=128)
    filename: str = Field(min_length=1, max_length=512)
    media_type: str = Field(default="application/octet-stream", max_length=128)
    size_bytes: int = Field(gt=0)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    model_name: str | None = Field(default=None, max_length=255)
    collection: str | None = Field(default=None, max_length=1024)
    tags: str | None = Field(default=None, max_length=2048)
    source_hash: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    target_library_id: int | None = Field(default=None, ge=1)
    revision_label: str | None = Field(default=None, max_length=128)
    revision_status: FileRevisionStatus | None = FileRevisionStatus.NEEDS_TEST
    revision_notes: str | None = Field(default=None, max_length=4096)
    is_recommended: bool = False
    # A "revision" joins this Design Version; required when the Model has
    # several. A "design_version" names the parents of the version it creates.
    design_version_id: int | None = Field(default=None, ge=1)
    parent_version_ids: list[int] | None = Field(default=None, max_length=8)
    version_label: str | None = Field(default=None, max_length=128)
    version_notes: str | None = Field(default=None, max_length=4096)

    @field_validator("filename")
    @classmethod
    def filename_is_a_leaf(cls, value: str) -> str:
        if value in {".", ".."} or "/" in value or "\\" in value or "\x00" in value:
            raise ValueError("filename_must_be_a_leaf")
        return value


class ArtifactUploadPartRead(BaseModel):
    index: int
    offset: int
    size_bytes: int
    sha256: str


class ArtifactUploadRead(BaseModel):
    id: str
    purpose: str
    target_role: str
    target_id: str | None
    filename: str
    media_type: str
    size_bytes: int
    state: str
    mode: str
    received_bytes: int
    verified_size: int | None
    verified_sha256: str | None
    job_id: str | None
    retryable: bool
    error_code: str | None
    created_at: UtcInstant
    updated_at: UtcInstant
    expires_at: UtcInstant
    parts: list[ArtifactUploadPartRead] = Field(default_factory=list)


class ArtifactUploadPlanRead(BaseModel):
    session_id: str
    mode: Literal["api_chunks", "native_parts", "simple"]
    chunk_size: int
    max_parallel: int
    upload_path: str
    uploaded_parts: list[ArtifactUploadPartRead]
    expires_at: UtcInstant


class ArtifactUploadNativePartSign(BaseModel):
    checksum_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class ArtifactUploadNativePartInstruction(BaseModel):
    url: str
    method: Literal["PUT"] = "PUT"
    headers: dict[str, str]
    expires_at: UtcInstant


class ArtifactUploadNativePartReceipt(BaseModel):
    size_bytes: int = Field(gt=0)
    checksum_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    etag: str = Field(min_length=1, max_length=256)


class ArtifactUploadChunkRead(BaseModel):
    session: ArtifactUploadRead
    part: ArtifactUploadPartRead
