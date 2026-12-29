"""3MF files a user asked for from a Multipart Model, kept until they expire."""

from typing import ClassVar, Optional

from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint, Column, Index, Text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.models.base import SQLModel

MAX_EXPORT_BEDS = 20


class MultipartExport(SQLModel, table=True):
    """One requested export: what it holds and how long its files stay.

    The files live under the staging directory, outside the vault, so no
    backup holds them and a restored row points at nothing.
    """

    __audit_exclude__: ClassVar[bool] = True

    __tablename__ = "multipart_exports"
    __table_args__ = (
        CheckConstraint(
            f"file_count BETWEEN 0 AND {MAX_EXPORT_BEDS}", name="file_count_bounds"
        ),
        Index("ix_multipart_exports_owner_created", "owner_user_id", "created_at"),
    )

    id: str = Field(primary_key=True, max_length=64)
    owner_user_id: int = Field(foreign_key="users.id", ondelete="CASCADE")
    multipart_model_id: int = Field(
        foreign_key="multipart_models.id", index=True, ondelete="CASCADE"
    )
    job_id: Optional[str] = Field(
        default=None, foreign_key="jobs.id", index=True, ondelete="SET NULL"
    )
    name: str = Field(max_length=255)
    request_json: str = Field(sa_column=Column(Text, nullable=False))
    file_count: int = Field(default=0)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    expires_at: NaiveDatetime = Field(index=True)
