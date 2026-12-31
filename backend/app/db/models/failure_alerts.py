"""Failure alerts: the detector, which printers it watches, and what it suspected."""

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint, Column, Index, text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel

FAILURE_DETECTOR_ID = 1
_OPEN = text("state = 'open'")


class FailureSensitivity(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class DetectorKind(StrEnum):
    """Who looks at the photos: PrintStash with Obico's model, or a server."""

    MODEL = "model"
    SERVER = "server"


class DetectorProblem(StrEnum):
    """Why the detector gave no answer about a photo."""

    ADDRESS_NOT_ALLOWED = "address_not_allowed"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    UNAUTHORIZED = "unauthorized"
    PHOTO_UNREACHABLE = "photo_unreachable"
    UNEXPECTED_ANSWER = "unexpected_answer"
    MODEL_MISSING = "model_missing"
    MODEL_FAILED = "model_failed"
    OUT_OF_MEMORY = "out_of_memory"


class WatchProblem(StrEnum):
    """Why a print that should be watched is not."""

    NO_CAMERA = "no_camera"
    CAMERA_UNAVAILABLE = "camera_unavailable"
    DETECTOR_UNAVAILABLE = "detector_unavailable"


class FailureAlertState(StrEnum):
    OPEN = "open"
    DISMISSED = "dismissed"
    ENDED = "ended"


class FailureDetector(SQLModel, table=True):
    """The one detector of the vault. No row means failure alerts are off.

    A ``model`` runs here and its row appears once it is installed. Only a
    ``server`` has addresses: ``photo_base_url`` is PrintStash as the server
    reaches it, because it downloads every photo itself.
    """

    __tablename__ = "failure_detector"
    __table_args__ = (
        CheckConstraint(f"id = {FAILURE_DETECTOR_ID}", name="single_row"),
        enum_check("kind", DetectorKind),
        enum_check("problem", DetectorProblem),
        CheckConstraint(
            "(kind = 'server' AND url IS NOT NULL AND photo_base_url IS NOT NULL)"
            " OR (kind = 'model' AND url IS NULL AND photo_base_url IS NULL"
            " AND access_token IS NULL)",
            name="addresses_of_a_server",
        ),
        CheckConstraint(
            "problem IS NULL OR checked_at IS NOT NULL", name="problem_was_checked"
        ),
    )

    id: int = Field(default=FAILURE_DETECTOR_ID, primary_key=True)
    kind: DetectorKind = Field(sa_column=Column(EnumText(DetectorKind), nullable=False))
    url: str | None = Field(default=None, max_length=512)
    access_token: str | None = Field(
        default=None, repr=False, sa_column=Column(EncryptedText())
    )
    photo_base_url: str | None = Field(default=None, max_length=512)
    problem: DetectorProblem | None = Field(
        default=None, sa_column=Column(EnumText(DetectorProblem), nullable=True)
    )
    checked_at: NaiveDatetime | None = None
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")


class PrinterFailureSettings(SQLModel, table=True):
    """A printer whose prints are watched, or were. No row means never enabled."""

    __tablename__ = "printer_failure_settings"
    __table_args__ = (enum_check("sensitivity", FailureSensitivity),)

    printer_id: int = Field(
        primary_key=True, foreign_key="printers.id", ondelete="CASCADE"
    )
    enabled: bool
    sensitivity: FailureSensitivity = Field(
        sa_column=Column(EnumText(FailureSensitivity), nullable=False)
    )
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")


class PrintFailureWatch(SQLModel, table=True):
    """The running evidence about one active print, deleted when it ends."""

    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "print_failure_watches"
    __table_args__ = (
        enum_check("problem", WatchProblem),
        CheckConstraint(
            "watched_s >= 0 AND recent BETWEEN 0 AND 1 AND baseline BETWEEN 0 AND 1",
            name="evidence_range",
        ),
        CheckConstraint("dismissals >= 0 AND failures >= 0", name="counts"),
        CheckConstraint("(problem IS NULL) = (failures = 0)", name="problem_counted"),
        Index("ix_print_failure_watches_due", "due_at", "job_id"),
    )

    job_id: int = Field(
        primary_key=True, foreign_key="print_jobs.id", ondelete="CASCADE"
    )
    printer_id: int = Field(foreign_key="printers.id", ondelete="CASCADE", index=True)
    due_at: NaiveDatetime
    observed_at: NaiveDatetime | None = None
    watched_s: float = 0
    recent: float = 0
    baseline: float = 0
    dismissals: int = 0
    problem: WatchProblem | None = Field(
        default=None, sa_column=Column(EnumText(WatchProblem), nullable=True)
    )
    failures: int = 0


class PrintFailureAlert(SQLModel, table=True):
    """One suspicion raised about a print. A print has at most one open alert."""

    __tablename__ = "print_failure_alerts"
    __table_args__ = (
        enum_check("state", FailureAlertState),
        CheckConstraint("(state = 'open') = (closed_at IS NULL)", name="closed_once"),
        CheckConstraint(
            "state = 'dismissed' OR dismissed_by IS NULL", name="dismissed_by_person"
        ),
        Index(
            "uq_print_failure_alerts_open",
            "job_id",
            unique=True,
            sqlite_where=_OPEN,
            postgresql_where=_OPEN,
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="print_jobs.id", ondelete="CASCADE", index=True)
    printer_id: int = Field(foreign_key="printers.id", ondelete="CASCADE", index=True)
    photo_id: int | None = Field(
        default=None, foreign_key="print_photos.id", ondelete="SET NULL", index=True
    )
    raised_at: NaiveDatetime
    state: FailureAlertState = Field(
        default=FailureAlertState.OPEN,
        sa_column=Column(EnumText(FailureAlertState), nullable=False),
    )
    closed_at: NaiveDatetime | None = None
    dismissed_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )


OPEN_ALERT_PREDICATE = text(f"{PrintFailureAlert.__tablename__}.{_OPEN.text}")
