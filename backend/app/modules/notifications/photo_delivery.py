"""The photo of a print in its notifications.

A notification about a finished print waits a moment for the photo being taken,
then leaves without it. The photo is looked up when the delivery is sent, so a
retry carries a photo that arrived late, and one that was deleted is not sent.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import update
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    JobKind,
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationTarget,
    PrintPhoto,
    PrintPhotoKind,
)
from app.modules.notifications.notification_renderers import (
    NotificationPhoto,
    takes_photo,
)

logger = get_logger(__name__)

WAIT_FOR_PHOTO = timedelta(seconds=20)
_ENDINGS = frozenset(
    {NotificationEventType.PRINT_COMPLETED, NotificationEventType.PRINT_FAILED}
)


PhotoReader = Callable[[int, str], bytes]


def carries(channel: NotificationChannel) -> bool:
    """Whether this channel's messages come with a photo."""
    return channel.include_photo and takes_photo(channel.target)


@dataclass(frozen=True)
class StoredPhoto:
    job_id: int
    filename: str
    content_type: str


def release(session: Session, job_id: int) -> None:
    """Let the notifications waiting for this print's photo leave now."""
    from app.modules.work.submission import nudge_after_commit

    now = utcnow()
    session.execute(
        update(NotificationDelivery)
        .where(
            col(NotificationDelivery.print_job_id) == job_id,
            col(NotificationDelivery.event_type).in_(_ENDINGS),
            col(NotificationDelivery.status) == NotificationDeliveryStatus.PENDING,
            col(NotificationDelivery.attempts) == 0,
            col(NotificationDelivery.last_failure).is_(None),
            col(NotificationDelivery.next_retry_at) > now,
        )
        .values(next_retry_at=now)
        .execution_options(synchronize_session=False)
    )
    nudge_after_commit(session, JobKind.NOTIFICATIONS_DELIVER)


def _photo(
    session: Session, delivery: NotificationDelivery, photo_id: object
) -> PrintPhoto | None:
    if photo_id is not None:
        return session.get(PrintPhoto, photo_id) if isinstance(photo_id, int) else None
    if delivery.print_job_id is None or delivery.event_type not in _ENDINGS:
        return None
    return session.exec(
        select(PrintPhoto).where(
            PrintPhoto.job_id == delivery.print_job_id,
            PrintPhoto.kind == PrintPhotoKind.FINISH,
        )
    ).first()


def resolve(
    session: Session,
    channel: NotificationChannel,
    delivery: NotificationDelivery,
    context: dict[str, object],
) -> tuple[dict[str, object], StoredPhoto | None]:
    """The context to render, and the image to send with it.

    An event may name its own photo as ``photo_id``; a finished print carries its
    finish photo. A webhook receives what describes the photo, never its bytes.
    """
    described = {key: value for key, value in context.items() if key != "photo_id"}
    if not carries(channel):
        return described, None
    photo = _photo(session, delivery, context.get("photo_id"))
    if photo is None:
        return described, None
    if channel.target is NotificationTarget.WEBHOOK:
        described["photo"] = {
            "id": photo.id,
            "kind": photo.kind.value,
            "captured_at": ensure_utc(photo.captured_at)
            .isoformat()
            .replace("+00:00", "Z"),
            "content_type": photo.content_type.value,
            "size_bytes": photo.size_bytes,
            "width": photo.width,
            "height": photo.height,
        }
        return described, None
    return described, StoredPhoto(
        photo.job_id,
        photo.filename,
        photo.content_type.value,
    )


def load(photo: StoredPhoto | None, read: PhotoReader) -> NotificationPhoto | None:
    """The image itself, or ``None`` when storage cannot give it."""
    if photo is None:
        return None
    try:
        content = read(photo.job_id, photo.filename)
    except Exception as exc:  # noqa: BLE001 — the text must leave without it
        logger.warning(
            "notification photo %s of print %s is unreadable",
            photo.filename,
            photo.job_id,
            exc_info=exc,
        )
        return None
    return NotificationPhoto(content, photo.content_type, photo.filename)
