"""Prints asked for with an upload, before the uploaded Revision exists."""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class SlicerPrintState(StrEnum):
    WAITING = "waiting"
    QUEUED = "queued"
    REFUSED = "refused"


class SlicerPrintRequest(SQLModel, table=True):
    """One "Upload and print" from a slicer, recorded with its upload Job."""

    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "slicer_print_requests"
    __table_args__ = (
        enum_check("state", SlicerPrintState),
        CheckConstraint(
            "(state = 'refused') = (refusal_code IS NOT NULL)", name="refusal_coded"
        ),
        CheckConstraint(
            "(state = 'waiting') = (settled_at IS NULL)", name="settled_dated"
        ),
        CheckConstraint(
            "plate_index IS NULL OR plate_index > 0", name="positive_plate"
        ),
        Index(
            "ix_slicer_print_requests_waiting",
            "created_at",
            "upload_job_id",
            sqlite_where=text("state = 'waiting'"),
            postgresql_where=text("state = 'waiting'"),
        ),
    )

    upload_job_id: str = Field(
        sa_column=Column(
            String(64), ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    user_id: int = Field(foreign_key="users.id", index=True)
    api_key_id: int = Field(foreign_key="api_keys.id", index=True)
    printer_id: int = Field(foreign_key="printers.id", index=True, ondelete="CASCADE")
    ingestion_key: str = Field(max_length=64)
    plate_index: int | None = None
    state: SlicerPrintState = Field(
        default=SlicerPrintState.WAITING,
        sa_column=Column(EnumText(SlicerPrintState), nullable=False),
    )
    refusal_code: str | None = Field(default=None, max_length=128)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    settled_at: NaiveDatetime | None = None
