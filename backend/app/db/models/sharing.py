"""Print requests left by visitors of a shared Collection."""

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel


class PrintRequestState(StrEnum):
    """What the owner decided. Printing is read from the linked print jobs."""

    RECEIVED = "received"
    ACCEPTED = "accepted"
    READY = "ready"
    DECLINED = "declined"


class PrintRequest(SQLModel, table=True):
    """One visitor's wish, with the personal data they typed.

    The audit log outlives a request and records the address behind a change,
    so these rows stay out of it.
    """

    __tablename__ = "print_requests"
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (
        enum_check("state", PrintRequestState),
        CheckConstraint("quantity BETWEEN 1 AND 100", name="quantity_range"),
        CheckConstraint(
            "(state IN ('ready', 'declined')) = (closed_at IS NOT NULL)",
            name="closed_has_date",
        ),
        CheckConstraint(
            "decline_message IS NULL OR state = 'declined'",
            name="decline_message_state",
        ),
        Index("ix_print_requests_link_state", "share_link_id", "state"),
        Index("ix_print_requests_state_id", "state", "id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    share_link_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("share_links.id", ondelete="CASCADE"), nullable=False
        )
    )
    model_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("models.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )
    model_name: str = Field(max_length=255)
    token_hash: str = Field(max_length=64, unique=True, index=True)

    requester_name: str = Field(max_length=80)
    contact: str | None = Field(default=None, max_length=200)
    quantity: int
    material_wish: str | None = Field(default=None, max_length=200)
    message: str | None = Field(default=None, max_length=1000)

    state: PrintRequestState = Field(
        default=PrintRequestState.RECEIVED,
        sa_column=Column(EnumText(PrintRequestState), nullable=False),
    )
    decline_message: str | None = Field(default=None, max_length=500)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    accepted_at: NaiveDatetime | None = None
    closed_at: NaiveDatetime | None = Field(default=None, index=True)


class PrintRequestJob(SQLModel, table=True):
    """A print job made for a request. One job serves one request."""

    __tablename__ = "print_request_jobs"

    print_job_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("print_jobs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    request_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("print_requests.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
