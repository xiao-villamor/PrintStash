"""Outbound notifications: transactional-outbox enqueue + delivery dispatcher.

Two halves:

* :func:`enqueue_for_event` is called **inside** the printer hub's existing DB
  transactions (see :mod:`app.modules.printing.printer_hub`). For each enabled channel
  subscribed to the event and matching its printer scope, it adds a
  :class:`NotificationDelivery` row to the *same session*. Because it shares the
  caller's transaction, an event and its deliveries commit atomically — the
  outbox can't be lost — and because the hub edge-triggers state changes, an
  event is enqueued exactly once.

* Delivery is the ``notifications.deliver`` Job, one per delivery, on a lane
  partitioned (and rate-limited) per channel. Its source reports due rows; the
  enqueue nudges it after the caller's commit, and its ``next_due`` is the
  earliest scheduled retry, so backoff needs no polling loop. Each Job renders
  the delivery via :mod:`app.modules.notifications.notification_renderers`,
  POSTs it, and records success / retry / failure with exponential backoff,
  surfacing a "last notification" status on the channel for the UI.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any, Dict, List, Optional, TypedDict
from urllib.parse import urlsplit

import httpx
from sqlalchemy import delete, or_
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
from app.core.url_safety import (
    PinnedTarget,
    UnsafeUrlError,
    pinned_transport,
    resolve_public_target,
)
from app.db.models import (
    InsightKind,
    InsightSubscription,
    JobKind,
    Model,
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationFailure,
    NotificationTarget,
    Printer,
    PrintJob,
    SystemConfig,
    TelegramChat,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.notifications import bot_chats, photo_delivery
from app.modules.notifications import notification_renderers as renderers
from app.modules.notifications.links import maintenance_link, public_link

logger = get_logger(__name__)

# Config keys whose values are secret-bearing (webhook URLs embed tokens). The
# API masks these on read and preserves them across updates when re-sent blank.
_SECRET_CONFIG_KEYS: Dict[NotificationTarget, set] = {
    NotificationTarget.WEBHOOK: {"url", "secret"},
    NotificationTarget.DISCORD: {"url"},
    NotificationTarget.TELEGRAM: {"bot_token"},
    NotificationTarget.NTFY: {"token"},
    NotificationTarget.BARK: {"device_key"},
    NotificationTarget.WECOM: {"url"},
    NotificationTarget.FEISHU: {"url", "secret"},
    NotificationTarget.DINGTALK: {"url", "secret"},
}

# Backoff (seconds) applied *after* attempt N fails, indexed by N-1. When a
# delivery's attempt count exceeds this list it is marked permanently failed —
# so the schedule below allows ``len + 1`` total attempts.
_BACKOFF_SECONDS: List[int] = [30, 120, 600, 1800]
_MAX_ATTEMPTS = len(_BACKOFF_SECONDS) + 1

# Per-request network timeout.
_REQUEST_TIMEOUT_S = 15.0
# A delivery left in SENDING longer than this is assumed orphaned by a lost
# delivery Job and is reported pending again. Generous vs. the request timeout.
_STUCK_SENDING_SECONDS = 300
# Cap on an honoured Retry-After so a hostile/huge value can't park a delivery.
_MAX_RETRY_AFTER_SECONDS = 3600
# Consecutive permanently-failed deliveries before a channel is auto-disabled.
_CIRCUIT_BREAKER_THRESHOLD = 10
# Delivered/failed rows older than this are pruned by ``notifications.retention``.
_DELIVERY_RETENTION_DAYS = 30


def _client_for(target: PinnedTarget) -> httpx.AsyncClient:
    """HTTP client bound to the address the SSRF guard validated.

    A seam: the dispatcher's only network egress, so tests replace this rather
    than the guard itself.
    """
    return httpx.AsyncClient(
        transport=pinned_transport(target), timeout=_REQUEST_TIMEOUT_S
    )


def next_retry_delay(attempts: int) -> Optional[int]:
    """Seconds to wait before retry after ``attempts`` failures, or ``None`` if exhausted.

    ``attempts`` is the number of attempts already made (1 after the first
    failure). Returns ``None`` once the retry budget is spent so the caller
    marks the delivery permanently failed.
    """
    idx = attempts - 1
    if 0 <= idx < len(_BACKOFF_SECONDS):
        return _BACKOFF_SECONDS[idx]
    return None


# --------------------------------------------------------------------------- #
# Enqueue (runs inside the caller's transaction)
# --------------------------------------------------------------------------- #


def build_context(
    session: Session,
    event_type: NotificationEventType,
    *,
    printer_id: Optional[int],
    job: Optional[PrintJob] = None,
) -> Dict[str, Any]:
    """Assemble the normalised event context dict used by the renderers."""
    printer_name: Optional[str] = None
    if printer_id is not None:
        printer = session.get(Printer, printer_id)
        printer_name = printer.name if printer else None

    ctx: Dict[str, Any] = {
        "event": event_type.value,
        "printer_id": printer_id,
        "printer_name": printer_name,
        "timestamp": utcnow().isoformat().replace("+00:00", "Z"),
    }
    if job is not None:
        model_name: Optional[str] = None
        model_url: Optional[str] = None
        if job.model_id:
            model = session.get(Model, job.model_id)
            # The external-job sentinel model has no meaningful name; skip it.
            model_name = model.name if model and model.name else None
            # The source page (Printables/MakerWorld, etc.) the model was
            # imported from — surfaced as a "View model" link by the renderers.
            model_url = model.source_url if model and model.source_url else None
        ctx.update(
            {
                "job_id": job.id,
                "filename": job.remote_filename,
                "model_name": model_name,
                "model_url": model_url,
                "duration_s": job.actual_duration_s,
                "filament_used_g": job.filament_used_g,
                "error": job.error,
            }
        )
        job_link = public_link(f"/printers/{job.printer_id}?tab=jobs&job={job.id}")
        if job.printer_id is not None and job_link is not None:
            ctx["job_url"] = job_link
    return ctx


def _channel_subscribes(
    channel: NotificationChannel,
    event_type: NotificationEventType,
    printer_id: Optional[int],
    *,
    explicitly_subscribed: bool = False,
) -> bool:
    """Whether ``channel`` wants this event for this printer."""
    try:
        events = json.loads(channel.events_json or "[]")
    except TypeError, ValueError:
        events = []
    if not explicitly_subscribed and event_type.value not in events:
        return False
    if channel.printer_ids_json:
        try:
            scoped = json.loads(channel.printer_ids_json)
        except TypeError, ValueError:
            scoped = None
        # A non-empty scope restricts to listed printers (printer_id may be None
        # for printer-less events, which scoped channels then never match).
        if scoped:
            return printer_id in scoped
    return True


class AlertReach(StrEnum):
    """Whether anybody hears about an event outside PrintStash."""

    SENT = "sent"
    NOT_CHOSEN = "not_chosen"
    NO_CHANNEL = "no_channel"


def alert_reach(
    session: Session, event_type: NotificationEventType, printer_id: int | None
) -> AlertReach:
    """What happens to this event now, by the rules that send it."""
    if not notifications_enabled(session):
        return AlertReach.NO_CHANNEL
    channels = [
        channel
        for channel in session.exec(
            select(NotificationChannel).where(
                col(NotificationChannel.enabled).is_(True)
            )
        )
        if _channel_subscribes(
            channel, event_type, printer_id, explicitly_subscribed=True
        )
    ]
    channels = bot_chats.allowed(session, channels, printer_id)
    if any(_channel_subscribes(row, event_type, printer_id) for row in channels):
        return AlertReach.SENT
    return AlertReach.NOT_CHOSEN if channels else AlertReach.NO_CHANNEL


def subscribed_insight_channels(session: Session, kind: InsightKind) -> set[int]:
    return set(
        session.exec(
            select(InsightSubscription.channel_id)
            .join(User, col(User.id) == col(InsightSubscription.user_id))
            .where(
                InsightSubscription.kind == kind,
                col(User.is_superuser).is_(True),
                col(User.is_active).is_(True),
                live(User),
            )
            .distinct()
        )
    )


def notifications_enabled(session: Session) -> bool:
    """Master opt-in switch for outbound notifications. Off by default."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.notifications_enabled)


def enqueue_for_event(
    session: Session,
    event_type: NotificationEventType,
    *,
    printer_id: Optional[int] = None,
    job: Optional[PrintJob] = None,
    event_context: dict[str, object] | None = None,
    insight_kind: InsightKind | None = None,
    photo_owed: bool = False,
) -> int:
    """Add a delivery row per matching channel to ``session`` (no commit).

    ``photo_owed`` says a photo of ``job`` is being taken: channels that carry
    photos wait for it, for at most ``photo_delivery.WAIT_FOR_PHOTO``.

    Returns the number of deliveries enqueued. No-op (returns 0) while the
    notifications master switch is off or no channel matches. The caller's
    transaction is responsible for committing — that atomicity is the whole
    point of the transactional outbox.
    """
    if not notifications_enabled(session):
        return 0
    channels = session.exec(
        select(NotificationChannel).where(NotificationChannel.enabled == True)  # noqa: E712
    ).all()
    if event_type is NotificationEventType.ANALYTICS_INSIGHT:
        if insight_kind is None:
            raise ValueError("An insight event requires a kind")
        opted_in = subscribed_insight_channels(session, insight_kind)
        matching = [
            c
            for c in channels
            if c.id in opted_in
            and _channel_subscribes(
                c, event_type, printer_id, explicitly_subscribed=True
            )
        ]
    else:
        matching = [
            c for c in channels if _channel_subscribes(c, event_type, printer_id)
        ]
    matching = bot_chats.allowed(session, matching, printer_id)
    if not matching:
        return 0

    context = build_context(session, event_type, printer_id=printer_id, job=job)
    if event_context:
        context.update(event_context)
    if insight_kind is not None:
        context["insight_kind"] = insight_kind.value
    context_json = json.dumps(context)
    now = utcnow()
    for channel in matching:
        assert channel.id is not None
        session.add(
            NotificationDelivery(
                channel_id=channel.id,
                event_type=event_type,
                printer_id=printer_id,
                print_job_id=job.id if job is not None else None,
                context_json=context_json,
                status=NotificationDeliveryStatus.PENDING,
                next_retry_at=(
                    now + photo_delivery.WAIT_FOR_PHOTO
                    if photo_owed and photo_delivery.carries(channel)
                    else now
                ),
            )
        )
    logger.info(
        "enqueued %d notification(s) for %s (printer=%s)",
        len(matching),
        event_type.value,
        printer_id,
    )
    from app.modules.work.submission import nudge_after_commit

    nudge_after_commit(session, JobKind.NOTIFICATIONS_DELIVER)
    return len(matching)


# --------------------------------------------------------------------------- #
# Dispatcher (background loop)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SendFailure:
    """A failed send as it is stored and shown: a closed code, never provider text."""

    code: NotificationFailure
    http_status: Optional[int] = None


class NotificationChannelNotFound(LookupError):
    """The channel was deleted before its test send could load it."""


def _http_failure(resp: httpx.Response, *, subject: str) -> SendFailure:
    # The body can echo webhook URLs or tokens, so it goes to the log only.
    logger.warning(
        "notification %s answered HTTP %s: %s",
        subject,
        resp.status_code,
        (resp.text or "")[:200],
    )
    return SendFailure(NotificationFailure.HTTP, resp.status_code)


def _refused_failure(refusal: renderers.Refusal, *, subject: str) -> SendFailure:
    logger.warning(
        "notification %s was refused by its receiver: code %s", subject, refusal.code
    )
    return SendFailure(NotificationFailure.REFUSED)


def _send_exception_failure(exc: Exception, *, subject: str) -> SendFailure:
    if isinstance(exc, httpx.TimeoutException):
        code = NotificationFailure.TIMEOUT
    elif isinstance(exc, httpx.ConnectError):
        code = NotificationFailure.UNREACHABLE
    else:
        code = NotificationFailure.TRANSPORT
    logger.warning(
        "notification %s failed to send: %s", subject, code.value, exc_info=exc
    )
    return SendFailure(code)


def _render_failure(exc: renderers.RenderError, *, subject: str) -> SendFailure:
    logger.warning("notification %s could not be rendered: %s", subject, exc)
    return SendFailure(NotificationFailure.RENDER_FAILED)


def _unresolved_failure(url: str, *, subject: str) -> SendFailure:
    """A name nobody could resolve now, as when the network is down. It may later."""
    host = urlsplit(url).hostname or url
    logger.warning("notification %s failed to send: %s not found", subject, host)
    return SendFailure(NotificationFailure.UNREACHABLE)


def _blocked_failure(url: str, *, subject: str) -> SendFailure:
    host = urlsplit(url).hostname or url
    logger.warning("notification %s blocked: %s is not a public host", subject, host)
    return SendFailure(NotificationFailure.BLOCKED_HOST)


def _record_result(
    delivery_id: int,
    channel_id: int,
    *,
    failure: Optional[SendFailure],
    permanent: bool = False,
    retry_after: Optional[int] = None,
) -> None:
    """Persist a delivery attempt's outcome + the channel's last-status (thread-side).

    ``failure`` is ``None`` for a delivered notification.

    ``permanent`` marks a non-transient failure (e.g. invalid channel config or
    a blocked URL) that retrying cannot fix, so the delivery fails immediately
    without consuming the retry budget. ``retry_after`` (seconds, from a 429/503
    ``Retry-After`` header) reschedules the delivery *without* counting an
    attempt, so a rate limit doesn't exhaust the retry budget.

    On a terminal failure the channel's ``consecutive_failures`` advances and,
    past ``_CIRCUIT_BREAKER_THRESHOLD``, the channel is auto-disabled; any
    success resets the counter.
    """
    now = utcnow()
    with get_session_factory().session() as session:
        delivery = session.get(NotificationDelivery, delivery_id)
        channel = session.get(NotificationChannel, channel_id)
        if delivery is None:
            return
        delivery.updated_at = now
        delivery.last_failure = failure.code if failure else None
        delivery.last_failure_http_status = failure.http_status if failure else None
        if failure is None:
            delivery.attempts += 1
            delivery.status = NotificationDeliveryStatus.SENT
            delivery.delivered_at = now
        elif retry_after is not None and not permanent:
            # Rate-limited: honour the server's delay, keep the row PENDING, and
            # do not spend an attempt.
            delivery.status = NotificationDeliveryStatus.PENDING
            delivery.next_retry_at = now + timedelta(
                seconds=min(retry_after, _MAX_RETRY_AFTER_SECONDS)
            )
        else:
            delivery.attempts += 1
            delay = None if permanent else next_retry_delay(delivery.attempts)
            if delay is None:
                delivery.status = NotificationDeliveryStatus.FAILED
            else:
                delivery.status = NotificationDeliveryStatus.PENDING
                delivery.next_retry_at = now + timedelta(seconds=delay)
        session.add(delivery)
        if channel is not None:
            channel.last_status = delivery.status.value
            channel.last_failure = delivery.last_failure
            channel.last_failure_http_status = delivery.last_failure_http_status
            channel.updated_at = now
            if failure is None:
                channel.last_delivered_at = now
                channel.consecutive_failures = 0
            elif delivery.status == NotificationDeliveryStatus.FAILED:
                channel.consecutive_failures += 1
                if (
                    channel.enabled
                    and channel.consecutive_failures >= _CIRCUIT_BREAKER_THRESHOLD
                ):
                    # The UI reads a disabled channel with failures as auto-disabled;
                    # the last failure stays the reason.
                    channel.enabled = False
                    logger.warning(
                        "notification channel %s auto-disabled after %d failures",
                        channel_id,
                        channel.consecutive_failures,
                    )
            session.add(channel)
        session.commit()


def _parse_retry_after(value: Optional[str]) -> Optional[int]:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP-date) to seconds."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    delta = (when - datetime.now(timezone.utc)).total_seconds()
    return max(0, int(delta))


@dataclass(frozen=True)
class SendAttempt:
    """What one request did. ``failure`` is ``None`` when it was accepted."""

    failure: Optional[SendFailure]
    permanent: bool = False
    retry_after: Optional[int] = None


class _Payload(TypedDict, total=False):
    json: object
    content: bytes | None
    data: dict[str, str] | None
    files: dict[str, tuple[str, bytes, str]]


def _payload(req: renderers.OutboundRequest) -> _Payload:
    if req.files is not None:
        return {"data": req.form, "files": req.files}
    if req.content is not None:
        return {"content": req.content}
    return {
        "json": req.json,
        "content": req.data.encode("utf-8") if req.data is not None else None,
    }


async def _transmit(
    receiver: NotificationTarget,
    req: renderers.OutboundRequest,
    headers: Dict[str, str],
    *,
    subject: str,
) -> SendAttempt:
    """Send one request behind the SSRF guard.

    A user-supplied URL that resolves to a private, loopback or link-local host
    is never dialled. DNS resolution blocks, so it runs in a thread, and the
    resolved address is the one dialled: a hostile DNS server cannot answer
    differently between this check and the connection.
    """
    try:
        target = await asyncio.to_thread(resolve_public_target, req.url)
    except UnsafeUrlError as exc:
        if exc.reason == "url_dns_resolution_failed":
            return SendAttempt(_unresolved_failure(req.url, subject=subject))
        return SendAttempt(_blocked_failure(req.url, subject=subject), permanent=True)
    try:
        async with _client_for(target) as client:
            resp = await client.request(
                req.method, req.url, headers=headers or None, **_payload(req)
            )
    except Exception as exc:  # noqa: BLE001 — network boundary
        return SendAttempt(_send_exception_failure(exc, subject=subject))
    if 200 <= resp.status_code < 300:
        refusal = renderers.read_refusal(receiver, resp.content)
        if refusal is None:
            return SendAttempt(None)
        return SendAttempt(
            _refused_failure(refusal, subject=subject), retry_after=refusal.retry_after
        )
    return SendAttempt(
        _http_failure(resp, subject=subject),
        retry_after=(
            _parse_retry_after(resp.headers.get("Retry-After"))
            if resp.status_code in (429, 503)
            else None
        ),
    )


async def _send_one(item: Dict[str, Any]) -> None:
    """Render and send a single delivery, then record the outcome."""
    delivery_id = item["delivery_id"]
    channel_id = item["channel_id"]
    subject = f"delivery {delivery_id}"
    message: bot_chats.ChatMessage | None = item["message"]
    try:
        req = (
            renderers.render(item["target"], item["context"], item["config"])
            if message is None
            else renderers.telegram_message(
                item["config"]["bot_token"],
                item["config"]["chat_id"],
                message.text,
                message.keyboard,
            )
        )
    except renderers.RenderError as exc:
        # Config/render errors are not transient — fail without burning retries.
        await asyncio.to_thread(
            _record_result,
            delivery_id,
            channel_id,
            failure=_render_failure(exc, subject=subject),
            permanent=True,
        )
        return

    # Stable idempotency key per delivery: lets a receiver dedupe a retry (or a
    # reclaimed stuck send), since delivery is at-least-once.
    identity = {
        "Idempotency-Key": f"printstash-delivery-{delivery_id}",
        "X-PrintStash-Delivery-Id": str(delivery_id),
    }
    pictured = (
        renderers.attach_photo(item["target"], req, item["photo"])
        if item["photo"] is not None
        else None
    )
    attempt: Optional[SendAttempt] = None
    if pictured is not None:
        attempt = await _transmit(
            item["target"],
            pictured,
            {**identity, **pictured.headers},
            subject=f"{subject} photo",
        )
        if attempt.failure is not None and attempt.retry_after is None:
            attempt = None
    if attempt is None:
        attempt = await _transmit(
            item["target"], req, {**identity, **req.headers}, subject=subject
        )
        separate = (
            renderers.photo_message(item["target"], req, item["photo"])
            if attempt.failure is None and item["photo"] is not None
            else None
        )
        if separate is not None:
            await _transmit(
                item["target"], separate, separate.headers, subject=f"{subject} photo"
            )
    await asyncio.to_thread(
        _record_result,
        delivery_id,
        channel_id,
        failure=attempt.failure,
        permanent=attempt.permanent,
        retry_after=attempt.retry_after,
    )


def _withhold(session: Session, delivery: NotificationDelivery) -> None:
    """End a delivery whose chat may no longer hear it. The channel did not fail."""
    delivery.status = NotificationDeliveryStatus.FAILED
    delivery.last_failure = NotificationFailure.CANCELLED
    delivery.updated_at = utcnow()
    session.add(delivery)
    session.commit()


def _claim_delivery(
    delivery_id: int,
    read_photo: photo_delivery.PhotoReader,
    compose: bot_chats.Composer,
) -> Dict[str, Any] | None:
    """Claim one delivery for its Job: PENDING (or its own stale SENDING) -> SENDING.

    The Job's active-subject claim makes it the only sender of this delivery,
    so a resubmitted Job may take back a SENDING row its lost attempt left.
    """
    now = utcnow()
    with get_session_factory().session() as session:
        pair = session.exec(
            select(NotificationDelivery, NotificationChannel)
            .join(
                NotificationChannel,
                NotificationDelivery.channel_id == NotificationChannel.id,  # type: ignore[arg-type]
            )
            .where(NotificationDelivery.id == delivery_id)
        ).first()
        if pair is None:
            return None
        delivery, channel = pair
        if delivery.status not in {
            NotificationDeliveryStatus.PENDING,
            NotificationDeliveryStatus.SENDING,
        }:
            return None
        try:
            config = json.loads(channel.config_json or "{}")
        except TypeError, ValueError:
            config = {}
        try:
            context = json.loads(delivery.context_json or "{}")
        except TypeError, ValueError:
            context = {}
        if delivery.event_type is NotificationEventType.ANALYTICS_INSIGHT:
            try:
                kind = InsightKind(context.get("insight_kind"))
            except ValueError:
                kind = None
            if (
                kind is None
                or channel.id not in subscribed_insight_channels(session, kind)
                or not channel.enabled
                or not notifications_enabled(session)
                or not _channel_subscribes(
                    channel,
                    delivery.event_type,
                    delivery.printer_id,
                    explicitly_subscribed=True,
                )
            ):
                delivery.status = NotificationDeliveryStatus.FAILED
                delivery.last_failure = (
                    NotificationFailure.INSIGHT_SUBSCRIPTION_WITHDRAWN
                )
                delivery.updated_at = now
                session.add(delivery)
                session.commit()
                return None
        chat = bot_chats.chat_of(session, channel)
        message = None
        if chat is not None:
            config = bot_chats.credentials(session, chat)
            if not config or not bot_chats.allowed(
                session, [channel], delivery.printer_id
            ):
                _withhold(session, delivery)
                return None
            message = compose(session, chat, delivery, context)
        pictured = photo_delivery.carries(channel) and (
            message is None or message.shows_photo
        )
        live_printer_id = (
            photo_delivery.live_printer(channel, delivery, context, now=now)
            if pictured
            else None
        )
        context, photo = photo_delivery.resolve(
            session, channel, delivery, context, pictured=pictured
        )
        delivery.status = NotificationDeliveryStatus.SENDING
        delivery.updated_at = now
        session.add(delivery)
        session.commit()
        return {
            "delivery_id": delivery.id,
            "channel_id": channel.id,
            "target": channel.target,
            "config": config,
            "context": context,
            "message": message,
            "photo": photo_delivery.load(photo, read_photo),
            "live_printer_id": live_printer_id,
            "attempts": delivery.attempts,
        }


def deliver(
    delivery_id: int,
    read_photo: photo_delivery.PhotoReader,
    photograph: photo_delivery.Photographer,
    compose: bot_chats.Composer,
) -> bool:
    """Send one delivery now. ``False`` when it was not pending."""
    from app.modules.work.async_steps import run_async

    item = _claim_delivery(delivery_id, read_photo, compose)
    if item is None:
        return False
    if item["live_printer_id"] is not None:
        item["photo"] = photo_delivery.take(item["live_printer_id"], photograph)
    run_async(_send_one(item))
    return True


class DeliverySource:
    """Due deliveries of the transactional outbox, one Job per delivery.

    ``next_due`` is the earliest scheduled retry, so a backoff is honoured by
    a delayed nudge rather than a polling loop.
    """

    def pending(self, session: Session, *, now: datetime, limit: int):
        from app.db.models import WorkPriority
        from app.modules.work.contracts import WorkItem

        stuck_cutoff = now - timedelta(seconds=_STUCK_SENDING_SECONDS)
        rows = session.exec(
            select(NotificationDelivery.id, NotificationDelivery.channel_id)
            .where(
                or_(
                    (
                        col(NotificationDelivery.status)
                        == NotificationDeliveryStatus.PENDING
                    )
                    & (col(NotificationDelivery.next_retry_at) <= now),
                    (
                        col(NotificationDelivery.status)
                        == NotificationDeliveryStatus.SENDING
                    )
                    & (col(NotificationDelivery.updated_at) < stuck_cutoff),
                )
            )
            .order_by(
                col(NotificationDelivery.next_retry_at), col(NotificationDelivery.id)
            )
            .limit(limit)
        ).all()
        return [
            WorkItem(
                subject_key=f"channel/{channel_id}/delivery/{delivery_id}",
                priority=WorkPriority.INTERACTIVE,
            )
            for delivery_id, channel_id in rows
        ]

    def next_due(self, session: Session, *, now: datetime):
        from sqlalchemy import func

        due = session.exec(
            select(func.min(NotificationDelivery.next_retry_at)).where(
                NotificationDelivery.status == NotificationDeliveryStatus.PENDING,
                NotificationDelivery.next_retry_at > now,  # type: ignore[operator]
            )
        ).one()
        return due


def _cancel_delivery(session: Session, subject: str) -> None:
    delivery = session.get(NotificationDelivery, int(subject.rsplit("/", 1)[1]))
    if delivery is not None and delivery.status in {
        NotificationDeliveryStatus.PENDING,
        NotificationDeliveryStatus.SENDING,
    }:
        delivery.status = NotificationDeliveryStatus.FAILED
        delivery.last_failure = NotificationFailure.CANCELLED
        session.add(delivery)


def _channel_partition(subject: str) -> str:
    return subject.split("/", 2)[1]


def definitions(
    read_photo: photo_delivery.PhotoReader,
    photograph: photo_delivery.Photographer,
    compose: bot_chats.Composer,
):
    from app.db.models import LaneName
    from app.modules.work.contracts import JobDefinition, Step
    from app.modules.work.sources import fixed, scheduled

    def deliver_step(ctx) -> None:
        delivery_id = int(ctx.subject_key.rsplit("/", 1)[1])
        ctx.update(
            result={"sent": deliver(delivery_id, read_photo, photograph, compose)}
        )

    return [
        scheduled(
            JobKind.NOTIFICATIONS_RETENTION,
            cron=fixed("25 * * * *"),
            run=prune_deliveries,
            label="Notification history retention",
        ),
        JobDefinition(
            name=JobKind.NOTIFICATIONS_DELIVER,
            lane=LaneName.NOTIFY,
            steps=(Step(f"{JobKind.NOTIFICATIONS_DELIVER.value}.send", deliver_step),),
            source=DeliverySource(),
            cancel=_cancel_delivery,
            partition=_channel_partition,
            retry=lambda _session, _subject: False,
            label="Notifications",
        ),
    ]


def prune_deliveries(retention_days: int = _DELIVERY_RETENTION_DAYS) -> int:
    """Delete terminal (SENT/FAILED) deliveries older than ``retention_days``.

    Bounds unbounded growth of the outbox. PENDING/SENDING rows are never
    pruned. Run hourly by the ``notifications.retention`` schedule. Returns the number
    deleted.
    """
    cutoff = utcnow() - timedelta(days=max(1, retention_days))
    with get_session_factory().session() as session:
        rows = session.exec(
            select(NotificationDelivery).where(
                NotificationDelivery.status.in_(  # type: ignore[attr-defined]
                    [
                        NotificationDeliveryStatus.SENT,
                        NotificationDeliveryStatus.FAILED,
                    ]
                ),
                NotificationDelivery.created_at < cutoff,
            )
        ).all()
        for row in rows:
            session.delete(row)
        if rows:
            session.commit()
        return len(rows)


# --------------------------------------------------------------------------- #
# Channel management (superuser API layer below uses these)
# --------------------------------------------------------------------------- #


def _secret_keys(target: NotificationTarget) -> set:
    return _SECRET_CONFIG_KEYS.get(target, set())


def serialize_channel(
    channel: NotificationChannel,
    chat: TelegramChat | None = None,
    *,
    mask: bool = True,
) -> Dict[str, Any]:
    """Project a channel to an API dict, masking secret config values.

    Secret values are replaced by a fixed placeholder and exposed as a
    ``has_<key>`` boolean so the UI can show "configured" without leaking the
    value. Non-secret config (chat_id, topic, server_url) is returned as-is.
    """
    try:
        config = json.loads(channel.config_json or "{}")
    except TypeError, ValueError:
        config = {}
    try:
        events = json.loads(channel.events_json or "[]")
    except TypeError, ValueError:
        events = []
    printer_ids = None
    if channel.printer_ids_json:
        try:
            printer_ids = json.loads(channel.printer_ids_json)
        except TypeError, ValueError:
            printer_ids = None

    secrets = _secret_keys(channel.target)
    out_config: Dict[str, Any] = {}
    has: Dict[str, bool] = {}
    for key, value in config.items():
        if mask and key in secrets:
            has[f"has_{key}"] = bool(value)
            if value:
                out_config[key] = "********"
        else:
            out_config[key] = value
    from app.modules.notifications.editing import channel_base

    return {
        **channel_base(channel).model_dump(),
        "id": channel.id,
        "name": channel.name,
        "target": channel.target.value,
        "enabled": channel.enabled,
        "include_photo": channel.include_photo,
        "config": out_config,
        "config_flags": has,
        "telegram_chat": None if chat is None else chat.kind.value,
        "events": events,
        "printer_ids": printer_ids,
        "last_status": channel.last_status,
        "last_failure": channel.last_failure,
        "last_failure_http_status": channel.last_failure_http_status,
        "last_delivered_at": (
            channel.last_delivered_at.isoformat() if channel.last_delivered_at else None
        ),
        "consecutive_failures": channel.consecutive_failures,
    }


def list_channels(session: Session) -> List[Dict[str, Any]]:
    channels = session.exec(
        select(NotificationChannel).order_by(NotificationChannel.id)  # type: ignore[arg-type]
    ).all()
    chats = {chat.channel_id: chat for chat in session.exec(select(TelegramChat))}
    return [serialize_channel(c, chats.get(stored_id(c))) for c in channels]


class NotificationConfigError(ValueError):
    """A channel's config/events are invalid (surfaced as HTTP 400)."""


# Required config keys per target, validated at save time so bad config is
# caught immediately rather than at first send.
_REQUIRED_CONFIG_FIELDS: Dict[NotificationTarget, List[str]] = {
    NotificationTarget.WEBHOOK: ["url"],
    NotificationTarget.DISCORD: ["url"],
    NotificationTarget.TELEGRAM: ["bot_token", "chat_id"],
    NotificationTarget.NTFY: ["topic"],
    NotificationTarget.BARK: ["device_key"],
    NotificationTarget.WECOM: ["url"],
    NotificationTarget.FEISHU: ["url"],
    NotificationTarget.DINGTALK: ["url"],
}
# Config keys that, when present, must be http(s) URLs.
_URL_CONFIG_FIELDS: Dict[NotificationTarget, List[str]] = {
    NotificationTarget.WEBHOOK: ["url"],
    NotificationTarget.DISCORD: ["url"],
    NotificationTarget.NTFY: ["server_url"],
    NotificationTarget.BARK: ["server_url"],
    NotificationTarget.WECOM: ["url"],
    NotificationTarget.FEISHU: ["url"],
    NotificationTarget.DINGTALK: ["url"],
}


def _is_http_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _require_events(events: List[str]) -> None:
    if not events:
        raise NotificationConfigError("select at least one event")


def validate_channel(
    target: NotificationTarget, config: Dict[str, Any], events: List[str]
) -> None:
    """Raise :class:`NotificationConfigError` if a channel's state is unusable."""
    _require_events(events)
    config = config or {}
    for field in _REQUIRED_CONFIG_FIELDS.get(target, []):
        value = config.get(field)
        if not value or not str(value).strip():
            raise NotificationConfigError(f"{target.value} channel requires '{field}'")
    for field in _URL_CONFIG_FIELDS.get(target, []):
        value = config.get(field)
        if value and not _is_http_url(str(value)):
            raise NotificationConfigError(f"'{field}' must be an http(s) URL")


def get_channel(session: Session, channel_id: int) -> Optional[NotificationChannel]:
    return session.get(NotificationChannel, channel_id)


def create_channel(
    session: Session,
    *,
    name: str,
    target: NotificationTarget,
    config: Dict[str, Any],
    events: List[str],
    printer_ids: Optional[List[int]] = None,
    enabled: bool = True,
    include_photo: bool = True,
) -> NotificationChannel:
    cleaned_events = _clean_events(events)
    validate_channel(target, config or {}, cleaned_events)
    channel = NotificationChannel(
        name=name,
        target=target,
        enabled=enabled,
        include_photo=include_photo,
        config_json=json.dumps(config or {}),
        events_json=json.dumps(cleaned_events),
        printer_ids_json=json.dumps(printer_ids) if printer_ids is not None else None,
    )
    session.add(channel)
    session.commit()
    session.refresh(channel)
    return channel


def _refuse_kept_secret_elsewhere(
    saved: Mapping[str, object], wanted: Mapping[str, object], secrets: set[str]
) -> None:
    """A stored key belongs to its server: another one needs it typed again."""
    if (saved.get("server_url") or "") == (wanted.get("server_url") or ""):
        return
    for key in sorted(secrets):
        if saved.get(key) and saved.get(key) == wanted.get(key):
            raise NotificationConfigError(f"enter '{key}' again for the new server")


def update_channel(
    session: Session,
    channel: NotificationChannel,
    *,
    name: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
    events: Optional[List[str]] = None,
    printer_ids: Optional[List[int]] = None,
    printer_ids_set: bool = False,
    enabled: Optional[bool] = None,
    include_photo: Optional[bool] = None,
    commit: bool = True,
) -> NotificationChannel:
    """Patch a channel. Empty/omitted secret config values are preserved.

    ``printer_ids_set`` distinguishes "clear the scope" (explicit null) from
    "leave the scope unchanged" (field omitted), which a bare ``None`` cannot.
    Re-enabling a channel resets its failure counter so it gets a fresh chance.
    """
    # Compute the resulting events + config and validate before persisting.
    if events is not None:
        final_events = _clean_events(events)
    else:
        try:
            final_events = json.loads(channel.events_json or "[]")
        except TypeError, ValueError:
            final_events = []
    if config is not None:
        try:
            existing = json.loads(channel.config_json or "{}")
        except TypeError, ValueError:
            existing = {}
        secrets = _secret_keys(channel.target)
        merged = dict(existing)
        for key, value in config.items():
            # A blank secret means "keep what's stored"; anything else overwrites.
            if key in secrets and (value is None or value == "" or value == "********"):
                continue
            merged[key] = value
        _refuse_kept_secret_elsewhere(existing, merged, secrets)
    else:
        try:
            merged = json.loads(channel.config_json or "{}")
        except TypeError, ValueError:
            merged = {}
    if bot_chats.chat_of(session, channel) is None:
        validate_channel(channel.target, merged, final_events)
    else:
        _require_events(final_events)
        if merged:
            raise NotificationConfigError("this chat is configured by its bot")

    if name is not None:
        channel.name = name
    if enabled is not None:
        # Re-enabling (manually or after auto-disable) clears the failure count.
        if enabled and not channel.enabled:
            channel.consecutive_failures = 0
        channel.enabled = enabled
    if include_photo is not None:
        channel.include_photo = include_photo
    if events is not None:
        channel.events_json = json.dumps(final_events)
    if printer_ids_set:
        channel.printer_ids_json = (
            json.dumps(printer_ids) if printer_ids is not None else None
        )
    if config is not None:
        channel.config_json = json.dumps(merged)
    channel.updated_at = utcnow()
    session.add(channel)
    if commit:
        session.commit()
    else:
        session.flush()
    session.refresh(channel)
    return channel


def delete_channel(session: Session, channel: NotificationChannel) -> None:
    """Delete a channel with its delivery history, which nothing else keeps."""
    session.execute(
        delete(NotificationDelivery).where(
            col(NotificationDelivery.channel_id) == channel.id
        )
    )
    session.delete(channel)
    session.commit()


def _clean_events(events: List[str]) -> List[str]:
    """Keep only valid, de-duplicated event-type values, preserving order."""
    valid = {e.value for e in NotificationEventType}
    seen: set = set()
    out: List[str] = []
    for e in events or []:
        if e in valid and e not in seen:
            seen.add(e)
            out.append(e)
    return out


def list_recent_deliveries(
    session: Session, *, limit: int = 50
) -> List[Dict[str, Any]]:
    rows = session.exec(
        select(NotificationDelivery)
        .order_by(
            col(NotificationDelivery.created_at).desc(),
            col(NotificationDelivery.id).desc(),
        )
        .limit(limit)
    ).all()
    out: List[Dict[str, Any]] = []
    for d in rows:
        out.append(
            {
                "id": d.id,
                "channel_id": d.channel_id,
                "event_type": d.event_type.value,
                "printer_id": d.printer_id,
                "status": d.status.value,
                "attempts": d.attempts,
                "last_failure": d.last_failure,
                "last_failure_http_status": d.last_failure_http_status,
                "created_at": d.created_at.isoformat() if d.created_at else None,
                "delivered_at": d.delivered_at.isoformat() if d.delivered_at else None,
            }
        )
    return out


_SAMPLE_CONTEXT_EXTRA = {
    "job_id": 0,
    "filename": "sample.gcode",
    "model_name": "Sample model",
    "model_url": "https://www.printables.com/model/123456-sample-model",
    "duration_s": 3661,
    "filament_used_g": 12.3,
    "error": None,
}


async def send_test(channel_id: int) -> Dict[str, Any]:
    """Send a synthetic event to one channel; return ``{ok, failure, http_status}``.

    Used by the channel "Test" button. Sends immediately (no queue) so the UI
    gets instant feedback, and updates the channel's last-status like a real
    delivery would.
    """

    def _load() -> Optional[Dict[str, Any]]:
        with get_session_factory().session() as session:
            channel = session.get(NotificationChannel, channel_id)
            if channel is None:
                return None
            try:
                config = json.loads(channel.config_json or "{}")
            except TypeError, ValueError:
                config = {}
            chat = bot_chats.chat_of(session, channel)
            if chat is not None:
                config = bot_chats.credentials(session, chat)
            return {"target": channel.target, "config": config}

    loaded = await asyncio.to_thread(_load)
    if loaded is None:
        raise NotificationChannelNotFound(channel_id)
    subject = f"channel {channel_id} test"

    context = {
        "event": NotificationEventType.PRINT_COMPLETED.value,
        "printer_id": None,
        "printer_name": "Test printer",
        "timestamp": utcnow().isoformat().replace("+00:00", "Z"),
        **_SAMPLE_CONTEXT_EXTRA,
    }
    try:
        req = renderers.render(loaded["target"], context, loaded["config"])
    except renderers.RenderError as exc:
        return await _finish_test(channel_id, _render_failure(exc, subject=subject))
    attempt = await _transmit(loaded["target"], req, req.headers, subject=subject)
    return await _finish_test(channel_id, attempt.failure)


async def _finish_test(
    channel_id: int, failure: Optional[SendFailure]
) -> Dict[str, Any]:
    await asyncio.to_thread(_record_channel_test, channel_id, failure)
    return {
        "ok": failure is None,
        "failure": failure.code.value if failure else None,
        "http_status": failure.http_status if failure else None,
    }


def _record_channel_test(channel_id: int, failure: Optional[SendFailure]) -> None:
    now = utcnow()
    ok = failure is None
    with get_session_factory().session() as session:
        channel = session.get(NotificationChannel, channel_id)
        if channel is None:
            return
        channel.last_status = "sent" if ok else "failed"
        channel.last_failure = failure.code if failure else None
        channel.last_failure_http_status = failure.http_status if failure else None
        if ok:
            channel.last_delivered_at = now
        channel.updated_at = now
        session.add(channel)
        session.commit()


def enqueue_storage_event(
    session: Session,
    event_type: NotificationEventType,
    *,
    run_id: int | None,
    mode: str,
    summary: dict[str, int],
    channel_ids: list[int] | None = None,
    duration_s: float = 0,
    categories: list[str] | None = None,
) -> list[NotificationDelivery]:
    """Enqueue a storage-only context; caller owns the event/outbox transaction.

    Returns the deliveries it added, so a caller can space them (an audit's
    notification cooldown) without guessing which pending rows are its own.
    """
    if not event_type.value.startswith("storage_"):
        raise ValueError("storage_event_required")
    if not notifications_enabled(session):
        return []
    context = {
        "event": event_type.value,
        "audit_run_id": run_id,
        "audit_mode": mode,
        "timestamp": utcnow().isoformat(),
        "duration_s": max(0, duration_s),
        "categories": categories or [],
        "maintenance_path": maintenance_link(),
        "summary": {
            key: int(summary.get(key, 0))
            for key in ("new", "worsened", "unchanged", "improved", "resolved")
        },
    }
    matching = [
        row
        for row in session.exec(
            select(NotificationChannel).where(
                col(NotificationChannel.enabled).is_(True)
            )
        ).all()
        if _channel_subscribes(row, event_type, None)
        and (not channel_ids or row.id in channel_ids)
    ]
    matching = bot_chats.allowed(session, matching, None)
    deliveries: list[NotificationDelivery] = []
    for channel in matching:
        assert channel.id is not None
        deliveries.append(
            NotificationDelivery(
                channel_id=channel.id,
                event_type=event_type,
                context_json=json.dumps(context),
            )
        )
    session.add_all(deliveries)
    if deliveries:
        from app.modules.work.submission import nudge_after_commit

        nudge_after_commit(session, JobKind.NOTIFICATIONS_DELIVER)
    return deliveries
