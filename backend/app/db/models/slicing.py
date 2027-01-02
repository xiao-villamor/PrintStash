from typing import ClassVar
from uuid import uuid4

from pydantic import NaiveDatetime
from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
)
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel
from app.db.models.types import SliceStage


class SliceRequest(SQLModel, table=True):
    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "slice_requests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["model_id", "design_version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_slice_requests_design_version",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "owner_user_id", "idempotency_key", name="uq_slice_requests_owner_key"
        ),
        Index(
            "ix_slice_requests_history", "owner_user_id", "model_id", "created_at", "id"
        ),
        Index("ix_slice_requests_owner_stage", "owner_user_id", "stage"),
        Index("ix_slice_requests_version", "model_id", "design_version_id"),
        enum_check("stage", SliceStage),
        CheckConstraint(
            "(stage = 'saved') = (revision_file_id IS NOT NULL)", name="saved_revision"
        ),
        CheckConstraint(
            "(stage IN ('completed','saved','expired')) = (result_json IS NOT NULL)",
            name="result_stage",
        ),
        CheckConstraint(
            "(result_json IS NULL) = (effective_settings_json IS NULL)",
            name="result_settings",
        ),
        CheckConstraint(
            "(stage = 'failed') = (error IS NOT NULL)", name="failed_error"
        ),
        CheckConstraint(
            "(stage = 'completed') = (expires_at IS NOT NULL)", name="draft_expiry"
        ),
    )

    id: str = Field(
        default_factory=lambda: uuid4().hex, primary_key=True, max_length=32
    )
    owner_user_id: int = Field(foreign_key="users.id")
    owner_auth_version: int
    idempotency_key: str = Field(max_length=36)
    model_id: int
    design_version_id: int
    source_file_id: int | None = Field(
        foreign_key="files.id", ondelete="SET NULL", index=True
    )
    job_id: str | None = Field(
        default=None,
        foreign_key="jobs.id",
        ondelete="SET NULL",
        unique=True,
        max_length=64,
    )
    revision_file_id: int | None = Field(
        default=None, foreign_key="files.id", ondelete="CASCADE", unique=True
    )
    stage: SliceStage = Field(
        default=SliceStage.QUEUED,
        sa_column=Column(EnumText(SliceStage), nullable=False),
    )
    plan_json: str = Field(sa_column=Column(Text, nullable=False))
    result_json: str | None = Field(default=None, sa_column=Column(Text))
    effective_settings_json: str | None = Field(default=None, sa_column=Column(Text))
    error: str | None = Field(default=None, max_length=64)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    expires_at: NaiveDatetime | None = Field(default=None, index=True)
