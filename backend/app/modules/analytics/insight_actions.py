"""User feedback and explicit duration-correction commands."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    DurationCorrection,
    InsightFeedback,
    InsightFinding,
    InsightKind,
    InsightMaintenance,
    PrinterMaintenanceWindow,
    User,
)
from app.db.transactions import begin_write
from app.modules.analytics.catalog_findings import subject_permission
from app.modules.printing.maintenance import add_maintenance_window
from app.schemas.fleet import MaintenanceWindowCreate


class _FeedbackCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opened_at: AwareDatetime


class DismissInsight(_FeedbackCommand):
    action: Literal["dismiss"]


class SnoozeInsight(_FeedbackCommand):
    action: Literal["snooze"]
    days: int = Field(ge=1, le=30)


class RateInsight(_FeedbackCommand):
    action: Literal["rate"]
    helpful: bool


type FeedbackCommand = Annotated[
    DismissInsight | SnoozeInsight | RateInsight, Field(discriminator="action")
]


class ConfirmDurationCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observed_through: AwareDatetime
    confirmed: Literal[True]


@dataclass(frozen=True)
class DurationCorrectionReceipt:
    finding_id: int
    observed_through: datetime
    factor: float


def _finding_for_update(
    session: Session, finding_id: int, actor: User
) -> InsightFinding:
    begin_write(session, immediate=True)
    finding = session.exec(
        select(InsightFinding)
        .where(InsightFinding.id == finding_id, subject_permission(session, actor))
        .with_for_update()
    ).first()
    if finding is None:
        raise OperationError("insight_not_found", kind=ErrorKind.NOT_FOUND)
    return finding


def record_feedback(
    session: Session, finding_id: int, actor: User, command: FeedbackCommand
) -> None:
    finding = _finding_for_update(session, finding_id, actor)
    user_id = actor.id
    assert user_id is not None
    opened_at = ensure_utc(command.opened_at).replace(tzinfo=None)
    if finding.resolved_at is not None or finding.opened_at != opened_at:
        raise OperationError("insight_changed", kind=ErrorKind.CONFLICT)
    feedback = session.get(InsightFeedback, (finding_id, user_id, opened_at))
    if feedback is None:
        feedback = InsightFeedback(
            finding_id=finding_id, user_id=user_id, opened_at=opened_at
        )
        session.add(feedback)
    if isinstance(command, DismissInsight):
        feedback.dismissed_at = feedback.dismissed_at or utcnow()
    elif isinstance(command, SnoozeInsight):
        feedback.snoozed_until = utcnow() + timedelta(days=command.days)
    else:
        feedback.helpful = command.helpful
    session.commit()


def confirm_duration_correction(
    session: Session, finding_id: int, actor: User, command: ConfirmDurationCorrection
) -> DurationCorrectionReceipt:
    finding = _finding_for_update(session, finding_id, actor)
    if (
        finding.kind is not InsightKind.DURATION_DRIFT
        or finding.duration_factor is None
    ):
        raise OperationError("insight_not_found", kind=ErrorKind.NOT_FOUND)
    requested = ensure_utc(command.observed_through).replace(tzinfo=None)
    correction = session.get(DurationCorrection, finding_id)
    if correction is not None and correction.observed_through == requested:
        return DurationCorrectionReceipt(
            finding_id, command.observed_through, correction.factor
        )
    if (
        finding.resolved_at is not None
        or finding.observed_through != requested
        or finding.duration_factor <= 0
    ):
        raise OperationError("insight_changed", kind=ErrorKind.CONFLICT)
    if correction is None:
        correction = DurationCorrection(
            finding_id=finding_id,
            observed_through=requested,
            factor=finding.duration_factor,
        )
        session.add(correction)
    else:
        correction.observed_through = requested
        correction.factor = finding.duration_factor
    receipt = DurationCorrectionReceipt(
        finding_id, ensure_utc(requested), correction.factor
    )
    session.commit()
    return receipt


class ConfirmMaintenance(ConfirmDurationCorrection):
    starts_at: AwareDatetime
    ends_at: AwareDatetime


def confirm_maintenance_window(
    session: Session, finding_id: int, actor: User, command: ConfirmMaintenance
) -> PrinterMaintenanceWindow:
    finding = _finding_for_update(session, finding_id, actor)
    if finding.kind is not InsightKind.MAINTENANCE_DRIFT or finding.printer_id is None:
        raise OperationError("insight_not_found", kind=ErrorKind.NOT_FOUND)
    prior = session.get(InsightMaintenance, (finding_id, finding.opened_at))
    starts = ensure_utc(command.starts_at).replace(tzinfo=None)
    ends = ensure_utc(command.ends_at).replace(tzinfo=None)
    if prior is not None:
        existing = session.get_one(PrinterMaintenanceWindow, prior.window_id)
        if existing.deleted_at is None and (existing.starts_at, existing.ends_at) == (
            starts,
            ends,
        ):
            return existing
        raise OperationError("insight_maintenance_exists", kind=ErrorKind.CONFLICT)
    requested = ensure_utc(command.observed_through).replace(tzinfo=None)
    if finding.resolved_at is not None or finding.observed_through != requested:
        raise OperationError("insight_changed", kind=ErrorKind.CONFLICT)
    if command.starts_at < utcnow() or ends <= starts:
        raise OperationError("maintenance_window_invalid", kind=ErrorKind.INVALID)
    window = add_maintenance_window(
        session,
        finding.printer_id,
        MaintenanceWindowCreate(starts_at=starts, ends_at=ends, reason=finding.label),
        actor,
    )
    session.flush()
    assert window.id is not None
    session.add(
        InsightMaintenance(
            finding_id=finding_id, opened_at=finding.opened_at, window_id=window.id
        )
    )
    session.commit()
    session.refresh(window)
    return window
