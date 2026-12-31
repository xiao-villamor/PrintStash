"""A photo travels with the notification, and never costs the text.

Deliveries go through the real outbox and Job; only the HTTP client is fake.
"""

import base64
import json
from collections.abc import Callable
from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.time import ensure_utc, utcnow
from app.core.url_safety import PinnedTarget
from app.db.models import (
    JobKind,
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationFailure,
    NotificationTarget,
    PrintJobState,
    PrintPhotoKind,
)
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.notifications import bot_chats, notifications, photo_delivery
from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.printing import print_photos
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work import nudge
from tests.factories import build_stored_print_photo, jpeg_bytes

CONFIGS = {
    NotificationTarget.WEBHOOK: {"url": "https://hooks.example/x"},
    NotificationTarget.DISCORD: {"url": "https://hooks.example/x"},
    NotificationTarget.TELEGRAM: {"bot_token": "1:A", "chat_id": "5"},
    NotificationTarget.NTFY: {"topic": "prints"},
    NotificationTarget.BARK: {"device_key": "k"},
    NotificationTarget.WECOM: {"url": "https://hooks.example/x"},
    NotificationTarget.FEISHU: {"url": "https://hooks.example/x"},
    NotificationTarget.DINGTALK: {"url": "https://hooks.example/x"},
}
WITH_IMAGE = [
    NotificationTarget.DISCORD,
    NotificationTarget.TELEGRAM,
    NotificationTarget.NTFY,
]
TEXT_ONLY = [
    NotificationTarget.BARK,
    NotificationTarget.FEISHU,
    NotificationTarget.DINGTALK,
]
ACCEPTED = {
    NotificationTarget.BARK: {"code": 200},
    NotificationTarget.WECOM: {"errcode": 0},
    NotificationTarget.FEISHU: {"code": 0},
    NotificationTarget.DINGTALK: {"errcode": 0},
}


def _written_by_the_bot(*_args) -> bot_chats.ChatMessage:
    raise AssertionError("only a chat of the bot has a message written for it")


def _has_photo(body: bytes) -> bool:
    return jpeg_bytes() in body or base64.b64encode(jpeg_bytes()) in body


class Receiver:
    """The other end of a channel: what arrived, and how it answers a photo."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []
        self.photo_answer: Callable[[], httpx.Response] = lambda: httpx.Response(200)
        self.text_answer: Callable[[], httpx.Response] = lambda: httpx.Response(200)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        self.bodies.append(body)
        return self.photo_answer() if _has_photo(body) else self.text_answer()

    def client(self, _target: PinnedTarget) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    @property
    def pictured(self) -> list[bool]:
        return [_has_photo(body) for body in self.bodies]


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch):
    receiver = Receiver()
    monkeypatch.setattr(notifications, "_client_for", receiver.client)
    target = PinnedTarget(
        url="https://hooks.example/x",
        host="hooks.example",
        port=443,
        ip="93.184.216.34",
    )
    with patch.object(notifications, "resolve_public_target", return_value=target):
        yield receiver


@pytest.fixture
def channel(db_session: Session):
    set_notifications_enabled(db_session, True)

    def _channel(
        target: NotificationTarget = NotificationTarget.DISCORD,
        *,
        include_photo: bool = True,
    ) -> NotificationChannel:
        return notifications.create_channel(
            db_session,
            name=target.value,
            target=target,
            config=dict(CONFIGS[target]),
            events=[event.value for event in NotificationEventType],
            include_photo=include_photo,
        )

    return _channel


@pytest.fixture
def job(make_print_job, make_file, make_model, make_printer):
    return make_print_job(
        make_file(make_model()),
        printer=make_printer("Voron"),
        state=PrintJobState.COMPLETED,
    )


@pytest.fixture
def make_stored_print_photo(db_session: Session):
    def _make(job, **overrides):
        return build_stored_print_photo(db_session, get_backend(), job, **overrides)

    return _make


@pytest.fixture
def announce(db_session: Session, job):
    def _announce(
        event: NotificationEventType = NotificationEventType.PRINT_COMPLETED,
        *,
        photo_owed: bool = False,
        context: dict[str, object] | None = None,
    ) -> None:
        notifications.enqueue_for_event(
            db_session,
            event,
            printer_id=job.printer_id,
            job=job,
            photo_owed=photo_owed,
            event_context=context,
        )
        db_session.commit()

    return _announce


def _delivery(session: Session) -> NotificationDelivery:
    session.expire_all()
    return session.exec(select(NotificationDelivery)).one()


class TestDeliveredPhoto:
    @pytest.mark.parametrize("target", WITH_IMAGE)
    def test_the_finish_photo_travels_with_the_notification(
        self,
        job,
        channel,
        announce,
        receiver,
        make_stored_print_photo,
        work_engine,
        target,
    ) -> None:
        make_stored_print_photo(job)
        channel(target)

        announce()
        work_engine.drain()

        assert receiver.pictured == [True]

    def test_wecom_receives_the_photo_after_the_text(
        self, job, channel, announce, receiver, make_stored_print_photo, work_engine
    ) -> None:
        make_stored_print_photo(job)
        channel(NotificationTarget.WECOM)
        receiver.text_answer = lambda: httpx.Response(200, json={"errcode": 0})

        announce()
        work_engine.drain()

        assert receiver.pictured == [False, True]

    @pytest.mark.parametrize("target", TEXT_ONLY)
    def test_a_target_that_takes_no_photo_receives_the_text(
        self,
        db_session,
        job,
        channel,
        announce,
        receiver,
        make_stored_print_photo,
        work_engine,
        target,
    ) -> None:
        make_stored_print_photo(job)
        channel(target)
        receiver.text_answer = lambda: httpx.Response(200, json=ACCEPTED[target])

        announce()
        work_engine.drain()

        assert receiver.pictured == [False]
        assert _delivery(db_session).status is NotificationDeliveryStatus.SENT

    def test_a_webhook_receives_a_description_of_the_photo(
        self, job, channel, announce, receiver, make_stored_print_photo, work_engine
    ) -> None:
        photo = make_stored_print_photo(job)
        channel(NotificationTarget.WEBHOOK)

        announce()
        work_engine.drain()

        [body] = receiver.bodies
        described = json.loads(body)["data"]["photo"]
        assert (described["id"], described["kind"]) == (photo.id, "finish")
        assert (described["content_type"], described["size_bytes"]) == (
            "image/jpeg",
            len(jpeg_bytes()),
        )
        assert receiver.pictured == [False]

    @pytest.mark.parametrize(
        "target", [NotificationTarget.DISCORD, NotificationTarget.WEBHOOK]
    )
    def test_a_channel_without_photos_receives_only_the_text(
        self,
        job,
        channel,
        announce,
        receiver,
        make_stored_print_photo,
        work_engine,
        target,
    ) -> None:
        make_stored_print_photo(job)
        channel(target, include_photo=False)

        announce()
        work_engine.drain()

        [body] = receiver.bodies
        assert receiver.pictured == [False]
        assert b"photo" not in body

    def test_an_event_may_name_its_own_photo(
        self, job, channel, announce, receiver, make_stored_print_photo, work_engine
    ) -> None:
        make_stored_print_photo(job)
        alert = make_stored_print_photo(job, kind=PrintPhotoKind.ALERT)
        channel(NotificationTarget.WEBHOOK)

        announce(NotificationEventType.PRINT_CANCELLED, context={"photo_id": alert.id})
        work_engine.drain()

        [body] = receiver.bodies
        data = json.loads(body)["data"]
        assert data["photo"]["id"] == alert.id
        assert "photo_id" not in data

    def test_another_event_carries_no_finish_photo(
        self, job, channel, announce, receiver, make_stored_print_photo, work_engine
    ) -> None:
        make_stored_print_photo(job)
        channel()

        announce(NotificationEventType.PRINT_CANCELLED)
        work_engine.drain()

        assert receiver.pictured == [False]

    @pytest.mark.parametrize(
        "answer",
        [
            lambda: httpx.Response(413),
            lambda: httpx.Response(500),
            lambda: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
        ],
        ids=["too-large", "server-error", "timeout"],
    )
    def test_a_refused_photo_never_costs_the_text(
        self,
        db_session,
        job,
        channel,
        announce,
        receiver,
        make_stored_print_photo,
        work_engine,
        answer,
    ) -> None:
        make_stored_print_photo(job)
        channel()
        receiver.photo_answer = answer

        announce()
        work_engine.drain()

        assert receiver.pictured == [True, False]
        assert _delivery(db_session).status is NotificationDeliveryStatus.SENT

    @pytest.mark.parametrize(
        "answer",
        [
            lambda: httpx.Response(200, json={"errcode": 45009}),
            lambda: httpx.Response(500),
            lambda: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
        ],
        ids=["rate-limit", "server-error", "timeout"],
    )
    def test_a_photo_wecom_refuses_never_repeats_the_text(
        self,
        db_session,
        job,
        channel,
        announce,
        receiver,
        make_stored_print_photo,
        work_engine,
        answer,
    ) -> None:
        make_stored_print_photo(job)
        channel(NotificationTarget.WECOM)
        receiver.text_answer = lambda: httpx.Response(200, json={"errcode": 0})
        receiver.photo_answer = answer

        announce()
        work_engine.drain()

        assert receiver.pictured == [False, True]
        assert _delivery(db_session).status is NotificationDeliveryStatus.SENT

    def test_a_text_wecom_refuses_takes_no_photo_along(
        self, job, channel, announce, receiver, make_stored_print_photo, work_engine
    ) -> None:
        make_stored_print_photo(job)
        channel(NotificationTarget.WECOM)
        receiver.text_answer = lambda: httpx.Response(200, json={"errcode": 93000})

        announce()
        work_engine.drain()

        assert receiver.pictured == [False]

    def test_a_rate_limit_keeps_the_photo_for_the_next_attempt(
        self,
        db_session,
        job,
        channel,
        announce,
        receiver,
        make_stored_print_photo,
    ) -> None:
        make_stored_print_photo(job)
        channel()
        receiver.photo_answer = lambda: httpx.Response(
            429, headers={"Retry-After": "60"}
        )

        announce()
        notifications.deliver(
            _delivery(db_session).id,
            print_photos.read_original,
            lambda _printer_id: None,
            _written_by_the_bot,
        )

        assert receiver.pictured == [True]
        delivery = _delivery(db_session)
        assert delivery.status is NotificationDeliveryStatus.PENDING
        assert delivery.attempts == 0

    def test_a_missing_file_sends_the_text(
        self, job, channel, announce, receiver, make_print_photo, work_engine
    ) -> None:
        make_print_photo(job)
        channel()

        announce()
        work_engine.drain()

        assert receiver.pictured == [False]


class Camera:
    """The camera of a printer: what it was asked for, and how it answers."""

    def __init__(self) -> None:
        self.asked: list[int] = []
        self.answer: Callable[[], NotificationPhoto | None] = lambda: NotificationPhoto(
            jpeg_bytes(), "image/jpeg", "camera.jpg"
        )

    def photograph(self, printer_id: int) -> NotificationPhoto | None:
        self.asked.append(printer_id)
        return self.answer()


def _broken_camera() -> NotificationPhoto | None:
    raise RuntimeError("camera unplugged")


SHOWN_LIVE = [
    pytest.param(NotificationEventType.PRINT_CANCELLED, {}, id="cancelled"),
    pytest.param(
        NotificationEventType.PRINTER_NEEDS_YOU, {"need": "paused"}, id="paused"
    ),
    pytest.param(
        NotificationEventType.PRINTER_NEEDS_YOU,
        {"need": "release_bed"},
        id="release-bed",
    ),
]


class TestLivePhoto:
    @pytest.fixture
    def camera(self) -> Camera:
        return Camera()

    @pytest.fixture
    def send(self, db_session, camera, announce):
        """Announce an event and send it, as long after it as ``late`` says."""

        def _send(
            event: NotificationEventType,
            context: dict[str, object],
            *,
            late: timedelta = timedelta(0),
        ) -> None:
            announce(event, context=context)
            delivery = _delivery(db_session)
            delivery.created_at = utcnow() - late
            db_session.add(delivery)
            db_session.commit()
            notifications.deliver(
                delivery.id,
                print_photos.read_original,
                camera.photograph,
                _written_by_the_bot,
            )

        return _send

    @pytest.mark.parametrize(("event", "context"), SHOWN_LIVE)
    def test_shows_the_printer_as_it_is_now(
        self, job, channel, send, receiver, camera, event, context
    ) -> None:
        channel()

        send(event, context)

        assert receiver.pictured == [True]
        assert camera.asked == [job.printer_id]

    @pytest.mark.parametrize(
        ("event", "context"),
        [
            pytest.param(NotificationEventType.PRINT_COMPLETED, {}, id="completed"),
            pytest.param(NotificationEventType.PRINTER_OFFLINE, {}, id="offline"),
            pytest.param(
                NotificationEventType.PRINTER_NEEDS_YOU,
                {"need": "print_held"},
                id="held",
            ),
        ],
    )
    def test_an_event_that_shows_nothing_new_asks_no_camera(
        self, channel, send, receiver, camera, event, context
    ) -> None:
        channel()

        send(event, context)

        assert receiver.pictured == [False]
        assert camera.asked == []

    @pytest.mark.parametrize(
        ("target", "include_photo"),
        [
            pytest.param(NotificationTarget.WEBHOOK, True, id="webhook"),
            pytest.param(NotificationTarget.BARK, True, id="takes-no-photo"),
            pytest.param(NotificationTarget.DISCORD, False, id="switched-off"),
        ],
    )
    def test_a_channel_that_shows_no_photo_asks_no_camera(
        self, channel, send, receiver, camera, target, include_photo
    ) -> None:
        channel(target, include_photo=include_photo)

        send(NotificationEventType.PRINT_CANCELLED, {})

        assert receiver.pictured == [False]
        assert camera.asked == []

    @pytest.mark.parametrize(
        ("late", "pictured"),
        [
            pytest.param(timedelta(minutes=4, seconds=50), True, id="in-time"),
            pytest.param(timedelta(minutes=5, seconds=1), False, id="too-late"),
        ],
    )
    def test_a_late_notice_shows_no_other_moment(
        self, channel, send, receiver, late, pictured
    ) -> None:
        channel()

        send(NotificationEventType.PRINT_CANCELLED, {}, late=late)

        assert receiver.pictured == [pictured]

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(lambda: None, id="no-camera"),
            pytest.param(_broken_camera, id="broken"),
        ],
    )
    def test_a_camera_that_gives_nothing_never_costs_the_text(
        self, db_session, channel, send, receiver, camera, answer
    ) -> None:
        channel()
        camera.answer = answer

        send(NotificationEventType.PRINT_CANCELLED, {})

        assert receiver.pictured == [False]
        assert _delivery(db_session).status is NotificationDeliveryStatus.SENT


class TestWaitForPhoto:
    def test_a_channel_with_photos_waits_at_most_twenty_seconds(
        self, db_session, channel, announce
    ) -> None:
        channel()
        before = utcnow()

        announce(photo_owed=True)

        due = ensure_utc(_delivery(db_session).next_retry_at)
        assert timedelta(seconds=20) <= due - before < timedelta(seconds=25)

    def test_the_text_leaves_when_no_photo_came_in_time(
        self, db_session, channel, announce, receiver, work_engine
    ) -> None:
        channel()
        announce(photo_owed=True)
        waiting = _delivery(db_session)
        waiting.next_retry_at = utcnow()
        db_session.add(waiting)
        db_session.commit()

        nudge(JobKind.NOTIFICATIONS_DELIVER)
        work_engine.drain()

        assert receiver.pictured == [False]

    @pytest.mark.parametrize("target", TEXT_ONLY)
    def test_a_target_that_takes_no_photo_never_waits_for_one(
        self, db_session, channel, announce, target
    ) -> None:
        channel(target)

        announce(photo_owed=True)

        assert ensure_utc(_delivery(db_session).next_retry_at) <= utcnow()

    @pytest.mark.parametrize(
        ("include_photo", "photo_owed"), [(False, True), (True, False)]
    )
    def test_nothing_else_waits(
        self, db_session, channel, announce, include_photo, photo_owed
    ) -> None:
        channel(include_photo=include_photo)

        announce(photo_owed=photo_owed)

        assert ensure_utc(_delivery(db_session).next_retry_at) <= utcnow()


class TestRelease:
    def test_lets_the_waiting_notification_leave_with_its_photo(
        self,
        db_session,
        job,
        channel,
        announce,
        receiver,
        make_stored_print_photo,
        work_engine,
    ) -> None:
        channel()
        announce(photo_owed=True)
        make_stored_print_photo(job)

        photo_delivery.release(db_session, job.id)
        db_session.commit()
        work_engine.drain()

        assert receiver.pictured == [True]

    def test_leaves_a_delivery_that_is_backing_off_alone(
        self, db_session, job, channel, announce
    ) -> None:
        channel()
        announce(photo_owed=True)
        limited = _delivery(db_session)
        limited.last_failure = NotificationFailure.HTTP
        db_session.add(limited)
        db_session.commit()
        due = limited.next_retry_at

        photo_delivery.release(db_session, job.id)
        db_session.commit()

        assert _delivery(db_session).next_retry_at == due


class TestJobLink:
    def test_names_the_print_under_the_public_address(
        self, job, channel, announce, receiver, work_engine, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "public_url", "https://stash.example/")
        channel(NotificationTarget.WEBHOOK)

        announce()
        work_engine.drain()

        [body] = receiver.bodies
        assert json.loads(body)["data"]["job_url"] == (
            f"https://stash.example/printers/{job.printer_id}?tab=jobs&job={job.id}"
        )

    def test_is_absent_without_a_public_address(
        self, channel, announce, receiver, work_engine
    ) -> None:
        channel(NotificationTarget.WEBHOOK)

        announce()
        work_engine.drain()

        [body] = receiver.bodies
        assert "job_url" not in json.loads(body)["data"]
