"""A selected card recording belongs to one print attempt."""

from uuid import uuid4

from sqlalchemy import CheckConstraint
from sqlmodel import Field

from .base import SQLModel


class PrintTimelapse(SQLModel, table=True):
    __tablename__ = "print_timelapses"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="timelapse_size_positive"),
        CheckConstraint("NOT failed OR sha256 IS NULL", name="timelapse_failure"),
    )

    job_id: int = Field(
        primary_key=True, foreign_key="print_jobs.id", ondelete="CASCADE"
    )
    token: str = Field(default_factory=lambda: uuid4().hex, unique=True, max_length=32)
    requested_by: int
    name: str = Field(max_length=255)
    card_etag: str = Field(max_length=66, unique=True)
    size_bytes: int
    sha256: str | None = Field(default=None, max_length=64)
    failed: bool = False
