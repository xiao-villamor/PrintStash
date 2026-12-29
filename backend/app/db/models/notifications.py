"""Notification channels and their recorded delivery outcomes."""

from typing import ClassVar, Optional
from uuid import uuid4

from pydantic import NaiveDatetime
from sqlalchemy import (
    BigInteger,
    Column,
    Text,
)
from sqlalchemy.orm import Mapped, column_property
from sqlmodel import Field, select

from app.core.time import utcnow
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel
from .library import LibraryRevision
from .types import (
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationFailure,
    NotificationTarget,
)


class NotificationChannel(SQLModel, table=True):
    """A configured outbound notification target (superuser-managed).

    Secret-bearing fields live in ``config_json`` (e.g. Telegram bot token,
    webhook URLs); the API masks them on read, mirroring the S3/MakerWorld
    secret handling. ``events_json`` and ``printer_ids_json`` hold the
    per-event and per-printer subscription filters as JSON arrays of strings;
    a null/empty ``printer_ids_json`` means "all printers".
    """

    __tablename__ = "notification_channels"
    __table_args__ = (
        enum_check("target", NotificationTarget),
        enum_check("last_failure", NotificationFailure),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    edit_identity: str = Field(default_factory=lambda: uuid4().hex, max_length=32)
    database_epoch: ClassVar[Mapped[str]]
    name: str = Field(max_length=128)
    target: NotificationTarget = Field(
        sa_column=Column(EnumText(NotificationTarget), nullable=False, index=True)
    )
    enabled: bool = Field(default=True, index=True)
    include_photo: bool = Field(default=True, sa_column_kwargs={"server_default": "0"})

    # Target-specific connection config (url, bot_token, chat_id, topic, ...).
    config_json: str = Field(
        default="{}", sa_column=Column(EncryptedText(), nullable=False)
    )
    # JSON array of NotificationEventType values this channel subscribes to.
    events_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    # JSON array of printer ids; null = all printers.
    printer_ids_json: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )

    # Visible "last notification" status surfaced in the UI.
    last_status: Optional[str] = Field(default=None, max_length=16)
    last_failure: Optional[NotificationFailure] = Field(
        default=None,
        sa_column=Column(EnumText(NotificationFailure), nullable=True),
    )
    last_failure_http_status: Optional[int] = Field(default=None)
    last_delivered_at: Optional[NaiveDatetime] = Field(default=None)

    # Circuit breaker: consecutive permanently-failed deliveries. Reset to 0 on
    # any success; once it crosses the threshold the channel is auto-disabled so
    # a dead endpoint stops generating failures for every event.
    consecutive_failures: int = Field(default=0)

    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


NotificationChannel.database_epoch = column_property(
    select(LibraryRevision.epoch).where(LibraryRevision.id == 1).scalar_subquery()
)


class NotificationDelivery(SQLModel, table=True):
    """Outbox / work-queue row: one per (event x matching channel).

    Rows are inserted in the *same transaction* as the print-job/printer-status
    change that produced the event (transactional outbox), so events are never
    lost and — because emission is edge-triggered — never duplicated. A
    background dispatcher polls ``status in (pending)`` with
    ``next_retry_at <= now`` and delivers them with exponential backoff.

    ``context_json`` snapshots the rendered event context at enqueue time so a
    later channel-config edit can't retroactively change a queued payload.
    """

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        enum_check("event_type", NotificationEventType),
        enum_check("last_failure", NotificationFailure),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    channel_id: int = Field(foreign_key="notification_channels.id", index=True)
    event_type: NotificationEventType = Field(
        sa_column=Column(EnumText(NotificationEventType), nullable=False, index=True)
    )
    printer_id: Optional[int] = Field(
        default=None, foreign_key="printers.id", index=True
    )
    print_job_id: Optional[int] = Field(
        default=None, foreign_key="print_jobs.id", index=True
    )

    context_json: str = Field(default="{}", sa_column=Column(Text, nullable=False))

    status: NotificationDeliveryStatus = Field(
        default=NotificationDeliveryStatus.PENDING, index=True
    )
    attempts: int = Field(default=0)
    last_failure: Optional[NotificationFailure] = Field(
        default=None,
        sa_column=Column(EnumText(NotificationFailure), nullable=True),
    )
    last_failure_http_status: Optional[int] = Field(default=None)
    next_retry_at: NaiveDatetime = Field(default_factory=utcnow, index=True)
    delivered_at: Optional[NaiveDatetime] = Field(default=None)

    created_at: NaiveDatetime = Field(default_factory=utcnow, index=True)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
