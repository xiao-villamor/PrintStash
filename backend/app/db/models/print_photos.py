"""Camera photos kept with a print attempt, and the ones still owed."""

from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint, Column, Index, text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel
from .types import PrintPhotoKind, PrintPhotoType


class PrintPhoto(SQLModel, table=True):
    """One stored camera frame; its attempt owns the bytes at ``filename``."""

    __tablename__ = "print_photos"
    __table_args__ = (
        enum_check("kind", PrintPhotoKind),
        enum_check("content_type", PrintPhotoType),
        CheckConstraint(
            "size_bytes > 0 AND width > 0 AND height > 0", name="photo_size_positive"
        ),
        Index("ix_print_photos_job_captured", "job_id", "captured_at", "id"),
        Index(
            "uq_print_photos_finish",
            "job_id",
            unique=True,
            sqlite_where=text("kind = 'finish'"),
            postgresql_where=text("kind = 'finish'"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="print_jobs.id", ondelete="CASCADE")
    kind: PrintPhotoKind = Field(
        sa_column=Column(EnumText(PrintPhotoKind), nullable=False)
    )
    captured_at: NaiveDatetime
    filename: str = Field(max_length=64)
    content_type: PrintPhotoType = Field(
        sa_column=Column(EnumText(PrintPhotoType), nullable=False)
    )
    size_bytes: int
    sha256: str = Field(max_length=64)
    width: int
    height: int


class PrintPhotoRequest(SQLModel, table=True):
    """A print at its end whose photo nobody has taken, or given up on, yet."""

    __tablename__ = "print_photo_requests"

    job_id: int = Field(
        foreign_key="print_jobs.id", ondelete="CASCADE", primary_key=True
    )
    finished_at: NaiveDatetime = Field(default_factory=utcnow, index=True)
