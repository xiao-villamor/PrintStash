"""Per-user notification opt-in for findings on existing channels."""

from datetime import datetime

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import (
    InsightFinding,
    InsightKind,
    InsightSubscription,
    NotificationChannel,
    NotificationEventType,
    User,
)
from app.db.transactions import begin_write
from app.modules.notifications.notifications import enqueue_for_event


def subscriptions_for_channel(
    session: Session, actor: User, channel_id: int
) -> list[InsightKind]:
    return sorted(
        session.exec(
            select(col(InsightSubscription.kind)).where(
                InsightSubscription.user_id == actor.id,
                InsightSubscription.channel_id == channel_id,
            )
        ).all()
    )


def set_insight_subscription(
    session: Session, actor: User, channel_id: int, kind: InsightKind, enabled: bool
) -> None:
    if kind is InsightKind.QUEUE_RISK:
        raise OperationError("insight_subscription_invalid", kind=ErrorKind.INVALID)
    begin_write(session, immediate=True)
    # Serialize repeat confirmations for the channel. The existing channel ACL
    # is administrative and applies to this destination as well.
    channel = session.exec(
        select(NotificationChannel)
        .where(NotificationChannel.id == channel_id)
        .with_for_update()
    ).first()
    if channel is None:
        raise OperationError("notification_channel_not_found", kind=ErrorKind.NOT_FOUND)
    prior = session.get(InsightSubscription, (actor.id, kind, channel_id))
    if enabled and prior is None:
        assert actor.id is not None
        session.add(
            InsightSubscription(user_id=actor.id, kind=kind, channel_id=channel_id)
        )
    elif not enabled and prior is not None:
        session.delete(prior)
    session.commit()


def notify_opened_insights(session: Session, through: datetime) -> None:
    opened = ensure_utc(through).replace(tzinfo=None)
    for kind, printer_id in session.exec(
        select(InsightFinding.kind, InsightFinding.printer_id)
        .where(InsightFinding.opened_at == opened)
        .distinct()
    ):
        enqueue_for_event(
            session,
            NotificationEventType.ANALYTICS_INSIGHT,
            printer_id=printer_id,
            insight_kind=kind,
            event_context={"insight_path": "/statistics?tab=insights"},
        )
