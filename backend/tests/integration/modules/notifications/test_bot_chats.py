"""A private chat of the bot hears only what its person may see in PrintStash.

The person's access can end between the event and the send, so it is asked twice.
Only the HTTP client and the words of the message are stood in for.
"""

import json
from collections.abc import Callable
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.core.url_safety import PinnedTarget
from app.db.models import (
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationFailure,
    NotificationTarget,
    Printer,
    PrinterPermission,
    PrinterRole,
    TelegramBot,
    TelegramChat,
    User,
)
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.notifications import notifications
from app.modules.notifications.bot_chats import ChatMessage, Keyboard
from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.notifications.notifications import AlertReach
from tests.factories import (
    build_print_job,
    build_telegram_chat,
    build_user,
    grant_printer_role,
    jpeg_bytes,
)

OFFLINE = NotificationEventType.PRINTER_OFFLINE
BUTTONS: Keyboard = [[{"text": "Open", "callback_data": "token"}]]


@pytest.fixture
def printer(db_session: Session, make_printer) -> Printer:
    set_notifications_enabled(db_session, True)
    return make_printer("Voron")


@pytest.fixture
def elsewhere(make_printer) -> Printer:
    return make_printer("Another printer")


def _granted(session: Session, printer: Printer, _elsewhere: Printer, **who) -> User:
    user = build_user(session, "ana", **who)
    grant_printer_role(session, user, printer, PrinterRole.VIEW)
    return user


def _granted_elsewhere(session: Session, _printer: Printer, elsewhere: Printer) -> User:
    return _granted(session, elsewhere, elsewhere)


def _stranger(session: Session, _printer: Printer, _elsewhere: Printer) -> User:
    return build_user(session, "ana")


def _administrator(
    session: Session, _printer: Printer, _elsewhere: Printer, **who
) -> User:
    return build_user(session, "ana", superuser=True, **who)


PEOPLE = [
    pytest.param(_granted, True, id="may-watch-it"),
    pytest.param(_administrator, True, id="administrator"),
    pytest.param(_stranger, False, id="no-access"),
    pytest.param(_granted_elsewhere, False, id="another-printer"),
    pytest.param(
        lambda *where: _granted(*where, active=False), False, id="deactivated"
    ),
    pytest.param(
        lambda *where: _granted(*where, deleted_at=utcnow()), False, id="removed"
    ),
    pytest.param(
        lambda *where: _administrator(*where, active=False),
        False,
        id="deactivated-administrator",
    ),
]


def _audited(session: Session) -> int:
    return len(
        notifications.enqueue_storage_event(
            session,
            NotificationEventType.STORAGE_AUDIT_FAILED,
            run_id=None,
            mode="full",
            summary={},
        )
    )


def _requested(session: Session) -> int:
    return notifications.enqueue_for_event(
        session, NotificationEventType.PRINT_REQUEST_RECEIVED
    )


class TestWhoHears:
    @pytest.mark.parametrize(("person", "hears"), PEOPLE)
    def test_a_private_chat_hears_about_a_printer_its_person_sees(
        self, db_session, printer, elsewhere, person, hears
    ) -> None:
        build_telegram_chat(db_session, person(db_session, printer, elsewhere))

        sent = notifications.enqueue_for_event(
            db_session, OFFLINE, printer_id=printer.id
        )

        assert sent == int(hears)

    @pytest.mark.parametrize(("person", "hears"), PEOPLE)
    def test_the_promised_reach_is_what_happens(
        self, db_session, printer, elsewhere, person, hears
    ) -> None:
        build_telegram_chat(db_session, person(db_session, printer, elsewhere))

        reach = notifications.alert_reach(db_session, OFFLINE, printer.id)

        assert reach is (AlertReach.SENT if hears else AlertReach.NO_CHANNEL)

    @pytest.mark.parametrize("superuser", [True, False], ids=["admin", "member"])
    @pytest.mark.parametrize("happen", [_audited, _requested])
    def test_what_concerns_no_printer_is_for_administrators(
        self,
        db_session: Session,
        printer: Printer,
        happen: Callable[[Session], int],
        superuser: bool,
    ) -> None:
        user = build_user(db_session, superuser=superuser)
        grant_printer_role(db_session, user, printer, PrinterRole.ADMIN)
        build_telegram_chat(
            db_session,
            user,
            events=[
                NotificationEventType.STORAGE_AUDIT_FAILED.value,
                NotificationEventType.PRINT_REQUEST_RECEIVED.value,
            ],
        )

        assert happen(db_session) == int(superuser)

    def test_a_group_hears_about_every_printer(self, db_session, printer) -> None:
        build_telegram_chat(db_session)

        assert (
            notifications.enqueue_for_event(db_session, OFFLINE, printer_id=printer.id)
            == 1
        )

    def test_a_refused_chat_silences_no_other_channel(
        self, db_session, printer, make_notification_channel
    ) -> None:
        build_telegram_chat(db_session, build_user(db_session))
        others = {
            build_telegram_chat(db_session).channel_id,
            *(
                make_notification_channel(target=target, events=[OFFLINE.value]).id
                for target in (NotificationTarget.TELEGRAM, NotificationTarget.WEBHOOK)
            ),
        }

        notifications.enqueue_for_event(db_session, OFFLINE, printer_id=printer.id)

        assert set(db_session.exec(select(NotificationDelivery.channel_id))) == others

    def test_deciding_costs_the_same_for_every_number_of_chats(
        self, db_session, printer, sql_statements
    ) -> None:
        def reads() -> int:
            db_session.expire_all()
            with sql_statements.recording() as log:
                notifications.alert_reach(db_session, OFFLINE, printer.id)
                notifications.enqueue_for_event(
                    db_session, OFFLINE, printer_id=printer.id
                )
            return sum(s.sql.lstrip().startswith("SELECT") for s in log.statements)

        def link(people: int) -> None:
            for _ in range(people):
                user = build_user(db_session)
                grant_printer_role(db_session, user, printer, PrinterRole.VIEW)
                build_telegram_chat(db_session, user)

        link(1)
        one = reads()
        db_session.rollback()
        link(9)

        assert reads() == one


class Telegram:
    """The Bot API as a delivery sees it, and what each message asked of it."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def _answer(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        return httpx.Response(200, json={"ok": True})

    def client(self, _target: PinnedTarget) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))


@pytest.fixture
def telegram(monkeypatch: pytest.MonkeyPatch):
    telegram = Telegram()
    monkeypatch.setattr(notifications, "_client_for", telegram.client)
    target = PinnedTarget(
        url="https://api.telegram.org",
        host="api.telegram.org",
        port=443,
        ip="149.154.167.220",
    )
    with patch.object(notifications, "resolve_public_target", return_value=target):
        yield telegram


class Sender:
    """Sends the only delivery there is, with the words and the camera of a test."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.shows_photo = True
        self.asked: list[int] = []

    def _compose(
        self,
        _session: Session,
        chat: TelegramChat,
        delivery: NotificationDelivery,
        _context: dict[str, object],
    ) -> ChatMessage:
        return ChatMessage(
            f"{delivery.event_type.value} for {chat.name}", BUTTONS, self.shows_photo
        )

    def _photograph(self, printer_id: int) -> NotificationPhoto:
        self.asked.append(printer_id)
        return NotificationPhoto(jpeg_bytes(), "image/jpeg", "camera.jpg")

    @property
    def delivery(self) -> NotificationDelivery:
        self.session.expire_all()
        return self.session.exec(select(NotificationDelivery)).one()

    def send(self) -> bool:
        delivery_id = self.delivery.id
        assert delivery_id is not None
        self.session.commit()
        return notifications.deliver(
            delivery_id,
            lambda _job, _name: jpeg_bytes(),
            self._photograph,
            self._compose,
        )


@pytest.fixture
def sender(db_session: Session) -> Sender:
    return Sender(db_session)


@pytest.fixture
def ana(db_session: Session, printer: Printer) -> User:
    user = build_user(db_session, "ana")
    grant_printer_role(db_session, user, printer, PrinterRole.VIEW)
    return user


def _revoke(session: Session, _user: User) -> None:
    session.exec(delete(PrinterPermission))


def _deactivate(session: Session, user: User) -> None:
    user.is_active = False
    session.add(user)


def _remove(session: Session, user: User) -> None:
    user.deleted_at = utcnow()
    session.add(user)


def _remove_the_bot(session: Session, _user: User) -> None:
    session.exec(delete(TelegramBot))


class TestDelivery:
    def test_the_bot_writes_its_own_message_to_the_chat(
        self, db_session, printer, ana, telegram, sender, make_telegram_bot
    ) -> None:
        bot = make_telegram_bot()
        chat = build_telegram_chat(db_session, ana)
        notifications.enqueue_for_event(db_session, OFFLINE, printer_id=printer.id)

        assert sender.send()

        (request,) = telegram.requests
        assert request.url.path == f"/bot{bot.access_token}/sendMessage"
        assert json.loads(request.content) == {
            "chat_id": str(chat.chat_id),
            "text": "printer_offline for ana",
            "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": BUTTONS},
        }
        assert sender.delivery.status is NotificationDeliveryStatus.SENT

    def test_a_group_hears_without_anybodys_permission(
        self, db_session, printer, telegram, sender, make_telegram_bot
    ) -> None:
        make_telegram_bot()
        chat = build_telegram_chat(db_session)
        notifications.enqueue_for_event(db_session, OFFLINE, printer_id=printer.id)

        sender.send()

        (request,) = telegram.requests
        assert json.loads(request.content)["chat_id"] == str(chat.chat_id)

    def test_a_channel_with_its_own_token_keeps_its_message(
        self,
        db_session,
        printer,
        telegram,
        sender,
        make_telegram_bot,
        make_notification_channel,
    ) -> None:
        make_telegram_bot()
        make_notification_channel(
            target=NotificationTarget.TELEGRAM,
            events=[OFFLINE.value],
            config_json=json.dumps({"bot_token": "7:own", "chat_id": "8"}),
        )
        notifications.enqueue_for_event(db_session, OFFLINE, printer_id=printer.id)

        sender.send()

        (request,) = telegram.requests
        sent = json.loads(request.content)
        assert (request.url.path, sent["chat_id"]) == ("/bot7:own/sendMessage", "8")
        assert "Voron" in sent["text"]
        assert "reply_markup" not in sent

    @pytest.mark.parametrize("change", [_revoke, _deactivate, _remove, _remove_the_bot])
    def test_nothing_is_sent_once_the_chat_may_not_hear_it(
        self,
        db_session,
        printer,
        ana,
        telegram,
        sender,
        make_telegram_bot,
        change,
    ) -> None:
        make_telegram_bot()
        build_telegram_chat(db_session, ana)
        notifications.enqueue_for_event(db_session, OFFLINE, printer_id=printer.id)
        change(db_session, ana)
        db_session.commit()

        assert not sender.send()

        assert telegram.requests == []
        withheld = sender.delivery
        assert (withheld.status, withheld.last_failure) == (
            NotificationDeliveryStatus.FAILED,
            NotificationFailure.CANCELLED,
        )

    def test_a_withheld_notice_is_no_failure_of_the_channel(
        self, db_session, printer, ana, telegram, sender, make_telegram_bot
    ) -> None:
        make_telegram_bot()
        chat = build_telegram_chat(db_session, ana)
        notifications.enqueue_for_event(db_session, OFFLINE, printer_id=printer.id)
        _revoke(db_session, ana)
        db_session.commit()

        sender.send()

        channel = db_session.exec(
            select(NotificationChannel).where(
                col(NotificationChannel.id) == chat.channel_id
            )
        ).one()
        assert channel.enabled
        assert (channel.consecutive_failures, channel.last_failure) == (0, None)


class TestPhotoOfAChat:
    @pytest.mark.parametrize("shows_photo", [True, False], ids=["may-see", "may-not"])
    def test_shows_the_camera_only_to_who_may_see_it(
        self,
        db_session,
        printer,
        ana,
        telegram,
        sender,
        make_telegram_bot,
        shows_photo,
    ) -> None:
        make_telegram_bot()
        build_telegram_chat(db_session, ana)
        sender.shows_photo = shows_photo
        notifications.enqueue_for_event(
            db_session, NotificationEventType.PRINT_CANCELLED, printer_id=printer.id
        )

        sender.send()

        (request,) = telegram.requests
        assert (jpeg_bytes() in request.content) is shows_photo
        assert sender.asked == ([printer.id] if shows_photo else [])

    def test_a_photo_carries_the_buttons(
        self, db_session, printer, ana, telegram, sender, make_telegram_bot
    ) -> None:
        make_telegram_bot()
        build_telegram_chat(db_session, ana)
        notifications.enqueue_for_event(
            db_session, NotificationEventType.PRINT_CANCELLED, printer_id=printer.id
        )

        sender.send()

        (request,) = telegram.requests
        assert request.url.path.endswith("/sendPhoto")
        assert json.dumps({"inline_keyboard": BUTTONS}).encode() in request.content

    @pytest.mark.parametrize("shows_photo", [True, False], ids=["may-see", "may-not"])
    def test_a_stored_photo_stays_with_who_may_see_the_camera(
        self,
        db_session,
        printer,
        ana,
        telegram,
        sender,
        make_telegram_bot,
        make_print_photo,
        make_file,
        make_model,
        shows_photo,
    ) -> None:
        job = build_print_job(db_session, make_file(make_model()), printer=printer)
        make_print_photo(job)
        make_telegram_bot()
        build_telegram_chat(db_session, ana)
        sender.shows_photo = shows_photo
        notifications.enqueue_for_event(
            db_session,
            NotificationEventType.PRINT_COMPLETED,
            printer_id=printer.id,
            job=job,
        )

        sender.send()

        (request,) = telegram.requests
        assert (jpeg_bytes() in request.content) is shows_photo
