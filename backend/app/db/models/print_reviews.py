"""Whether a completed print came out well, as a person saw it."""

from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint, Column, Index, text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel
from .types import FailureCategory, FileRevisionStatus, PrintVerdict


class PrintReview(SQLModel, table=True):
    """The verdict of one attempt. The printer's own state stays as reported."""

    __tablename__ = "print_reviews"
    __table_args__ = (
        enum_check("verdict", PrintVerdict),
        enum_check("failure_category", FailureCategory),
        CheckConstraint(
            "verdict = 'bad' OR failure_category IS NULL", name="review_reason_bad"
        ),
        Index(
            "ix_print_reviews_bad",
            "job_id",
            sqlite_where=text("verdict = 'bad'"),
            postgresql_where=text("verdict = 'bad'"),
        ),
    )

    job_id: int = Field(
        foreign_key="print_jobs.id", ondelete="CASCADE", primary_key=True
    )
    verdict: PrintVerdict = Field(
        sa_column=Column(EnumText(PrintVerdict), nullable=False)
    )
    failure_category: FailureCategory | None = Field(
        default=None, sa_column=Column(EnumText(FailureCategory), nullable=True)
    )
    reviewed_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    reviewed_at: NaiveDatetime = Field(default_factory=utcnow)


class AutomaticPromotion(SQLModel, table=True):
    """A revision PrintStash marked known good by itself, and what it was before.

    Absent when a person chose the status, so a bad print never overrules them.
    """

    __tablename__ = "automatic_promotions"
    __table_args__ = (enum_check("previous_status", FileRevisionStatus),)

    file_id: int = Field(foreign_key="files.id", ondelete="CASCADE", primary_key=True)
    previous_status: FileRevisionStatus | None = Field(
        default=None, sa_column=Column(EnumText(FileRevisionStatus), nullable=True)
    )
