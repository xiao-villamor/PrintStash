"""Who may link a chat, and what stops working when it is unlinked."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    AuditLog,
    BotLocale,
    NotificationChannel,
    NotificationDelivery,
    TelegramBot,
    TelegramButton,
    TelegramChat,
    TelegramChatKind,
    TelegramPairing,
    User,
)
from app.modules.administration.audit import install_audit_listeners
from app.modules.notifications import notifications
from app.modules.telegram import links
from app.modules.telegram.api import BotIdentity
from app.schemas.telegram import TelegramPairingState
from tests.factories import (
    build_notification_channel,
    build_notification_delivery,
    build_telegram_bot,
    build_telegram_button,
    build_telegram_chat,
    build_telegram_pairing,
    build_user,
)
from tests.fakes.telegram_bot import BOT_ID, TOKEN

PERSON, GROUP = TelegramChatKind.PERSON, TelegramChatKind.GROUP


@pytest.fixture
def bot(db_session: Session) -> TelegramBot:
    return build_telegram_bot(db_session)


@pytest.fixture
def ana(db_session: Session) -> User:
    return build_user(db_session, "ana")


def _redeem(
    session: Session,
    code: str,
    kind: TelegramChatKind = PERSON,
    chat_id: int = 77,
) -> TelegramChat | None:
    return links.redeem(
        session, BOT_ID, code, kind=kind, chat_id=chat_id, title="Workshop"
    )


def _code(invitation: links.Invitation) -> str:
    query = parse_qs(urlsplit(invitation.url).query)
    return next(iter(query.values()))[0]


@pytest.mark.usefixtures("bot")
class TestRedeem:
    def test_links_the_chat_to_the_person_who_made_the_code(
        self, db_session: Session, ana: User
    ) -> None:
        invitation = links.invite(db_session, ana, PERSON, BotLocale.SPANISH)
        chat = _redeem(db_session, _code(invitation))

        assert chat is not None
        assert (chat.user_id, chat.locale) == (ana.id, BotLocale.SPANISH)
        channel = db_session.get_one(NotificationChannel, chat.channel_id)
        assert channel.enabled and channel.include_photo
        assert channel.config_json == "{}"
        state = links.pairing_state(db_session, ana, invitation.pairing_id)
        assert state is TelegramPairingState.LINKED

    def test_the_stored_code_cannot_be_used(
        self, db_session: Session, ana: User
    ) -> None:
        links.invite(db_session, ana, PERSON, BotLocale.ENGLISH)
        stored = db_session.exec(select(TelegramPairing.code_hash)).one()
        assert _redeem(db_session, stored) is None

    def test_a_code_works_once(self, db_session: Session, ana: User) -> None:
        build_telegram_pairing(db_session, ana, code="once")
        assert _redeem(db_session, "once", chat_id=77) is not None
        assert _redeem(db_session, "once", chat_id=78) is None
        assert db_session.exec(select(TelegramChat.chat_id)).all() == [77]

    def test_an_expired_code_is_refused(self, db_session: Session, ana: User) -> None:
        past = utcnow() - timedelta(seconds=1)
        build_telegram_pairing(db_session, ana, code="late", expires_at=past)
        assert _redeem(db_session, "late") is None

    @pytest.mark.parametrize(
        ("made_for", "sent_from"), [(PERSON, GROUP), (GROUP, PERSON)]
    )
    def test_a_code_links_only_the_kind_of_chat_it_was_made_for(
        self,
        db_session: Session,
        made_for: TelegramChatKind,
        sent_from: TelegramChatKind,
    ) -> None:
        admin = build_user(db_session, superuser=True)
        build_telegram_pairing(db_session, admin, code="kind", kind=made_for)
        assert _redeem(db_session, "kind", sent_from) is None

    @pytest.mark.parametrize(
        "gone", [{"is_active": False}, {"deleted_at": utcnow()}], ids=["off", "trashed"]
    )
    def test_a_code_dies_with_its_account(
        self, db_session: Session, ana: User, gone: dict[str, object]
    ) -> None:
        build_telegram_pairing(db_session, ana, code="gone")
        for name, value in gone.items():
            setattr(ana, name, value)
        db_session.commit()
        assert _redeem(db_session, "gone") is None

    def test_a_group_code_dies_with_the_administrator_role(
        self, db_session: Session
    ) -> None:
        admin = build_user(db_session, superuser=True)
        build_telegram_pairing(db_session, admin, code="group", kind=GROUP)
        admin.is_superuser = False
        db_session.commit()
        assert _redeem(db_session, "group", GROUP) is None

    def test_a_new_phone_replaces_the_old_one(
        self, db_session: Session, ana: User
    ) -> None:
        build_telegram_chat(db_session, ana)
        build_telegram_pairing(db_session, ana, code="new")
        assert _redeem(db_session, "new", chat_id=99) is not None
        assert db_session.exec(select(TelegramChat.chat_id)).all() == [99]
        assert len(db_session.exec(select(NotificationChannel)).all()) == 1

    @pytest.mark.parametrize("kind", TelegramChatKind)
    def test_linking_again_keeps_what_the_chat_wants_to_hear(
        self, db_session: Session, ana: User, kind: TelegramChatKind
    ) -> None:
        person = kind is TelegramChatKind.PERSON
        ana.is_superuser = True
        chat = build_telegram_chat(
            db_session, ana if person else None, chat_id=77 if person else -77
        )
        channel = db_session.get_one(NotificationChannel, chat.channel_id)
        channel.enabled, channel.include_photo = False, False
        channel.events_json = '["print_failed"]'
        db_session.commit()
        build_telegram_pairing(
            db_session, ana, code="again", kind=kind, locale=BotLocale.FRENCH
        )
        again = _redeem(db_session, "again", kind, chat.chat_id)
        assert again is not None and again.channel_id == channel.id
        assert again.locale is BotLocale.FRENCH
        db_session.refresh(channel)
        assert (channel.enabled, channel.include_photo) == (False, False)
        assert channel.events_json == '["print_failed"]'

    def test_linking_again_wakes_a_chat_that_failures_turned_off(
        self, db_session: Session, ana: User
    ) -> None:
        chat = build_telegram_chat(db_session, ana, chat_id=77)
        channel = db_session.get_one(NotificationChannel, chat.channel_id)
        channel.enabled, channel.consecutive_failures = False, 5
        db_session.commit()
        build_telegram_pairing(db_session, ana, code="again")
        _redeem(db_session, "again")
        db_session.refresh(channel)
        assert (channel.enabled, channel.consecutive_failures) == (True, 0)

    def test_a_phone_that_changes_hands_leaves_its_first_owner(
        self, db_session: Session, ana: User
    ) -> None:
        build_telegram_chat(db_session, build_user(db_session, "ben"), chat_id=77)
        build_telegram_pairing(db_session, ana, code="ana")
        _redeem(db_session, "ana", chat_id=77)
        person = links.person_of(db_session, 77)
        assert person is not None and person.username == "ana"

    def test_is_audited_as_that_person(self, db_session: Session, ana: User) -> None:
        install_audit_listeners()
        build_telegram_pairing(db_session, ana, code="audit")
        _redeem(db_session, "audit")
        rows = db_session.exec(select(AuditLog).where(AuditLog.ip == "telegram")).all()
        assert {row.actor_id for row in rows} == {ana.id}


class TestInvite:
    def test_only_an_administrator_connects_a_group(
        self, db_session: Session, bot: TelegramBot, ana: User
    ) -> None:
        with pytest.raises(OperationError, match="admin_required"):
            links.invite(db_session, ana, GROUP, BotLocale.ENGLISH)

    def test_needs_a_bot(self, db_session: Session, ana: User) -> None:
        with pytest.raises(OperationError, match="telegram_bot_not_configured"):
            links.invite(db_session, ana, PERSON, BotLocale.ENGLISH)

    def test_a_new_code_ends_the_one_before(
        self, db_session: Session, bot: TelegramBot, ana: User
    ) -> None:
        first = links.invite(db_session, ana, PERSON, BotLocale.ENGLISH)
        links.invite(db_session, ana, PERSON, BotLocale.ENGLISH)
        assert _redeem(db_session, _code(first)) is None

    def test_another_person_cannot_follow_a_pairing(
        self, db_session: Session, bot: TelegramBot, ana: User
    ) -> None:
        invitation = links.invite(db_session, ana, PERSON, BotLocale.ENGLISH)
        other = build_user(db_session)
        state = links.pairing_state(db_session, other, invitation.pairing_id)
        assert state is TelegramPairingState.EXPIRED


class TestPersonOf:
    def test_a_deactivated_account_is_nobody(
        self, db_session: Session, bot: TelegramBot, ana: User
    ) -> None:
        chat = build_telegram_chat(db_session, ana)
        assert links.person_of(db_session, chat.chat_id) is not None
        ana.is_active = False
        db_session.commit()
        assert links.person_of(db_session, chat.chat_id) is None

    def test_a_group_is_nobody(self, db_session: Session, bot: TelegramBot) -> None:
        chat = build_telegram_chat(db_session)
        assert links.person_of(db_session, chat.chat_id) is None


class TestBot:
    def _save(self, session: Session, telegram_id: int = BOT_ID) -> None:
        links.save_bot(
            session,
            build_user(session, superuser=True),
            TOKEN,
            BotIdentity(telegram_id, "a_bot"),
            BotLocale.ENGLISH,
        )

    def test_the_first_bot_turns_notifications_on(self, db_session: Session) -> None:
        self._save(db_session)
        assert notifications.notifications_enabled(db_session)

    def test_a_switch_somebody_left_off_stays_off(self, db_session: Session) -> None:
        build_notification_channel(db_session)
        self._save(db_session)
        assert not notifications.notifications_enabled(db_session)

    def test_the_same_bot_with_a_new_token_keeps_its_chats(
        self, db_session: Session, bot: TelegramBot
    ) -> None:
        build_telegram_chat(db_session)
        self._save(db_session)
        assert db_session.exec(select(TelegramChat)).one()

    def test_another_bot_starts_without_chats(
        self, db_session: Session, bot: TelegramBot
    ) -> None:
        chat = build_telegram_chat(db_session)
        channel = db_session.get_one(NotificationChannel, chat.channel_id)
        build_notification_delivery(db_session, channel)
        self._save(db_session, telegram_id=BOT_ID + 1)
        assert db_session.exec(select(TelegramChat)).all() == []
        assert db_session.exec(select(NotificationChannel)).all() == []

    def test_removing_it_leaves_nothing_of_telegram(
        self, db_session: Session, bot: TelegramBot, ana: User
    ) -> None:
        kept = build_notification_channel(db_session)
        chat = build_telegram_chat(db_session, ana)
        channel = db_session.get_one(NotificationChannel, chat.channel_id)
        delivery = build_notification_delivery(db_session, channel)
        build_telegram_button(db_session, chat=chat, delivery_id=delivery.id)
        build_telegram_pairing(db_session, ana)
        links.remove_bot(db_session)
        for model in (
            TelegramBot,
            TelegramChat,
            TelegramButton,
            TelegramPairing,
            NotificationDelivery,
        ):
            assert db_session.exec(select(model)).all() == []
        assert db_session.exec(select(NotificationChannel.id)).all() == [kept.id]


class TestMigration:
    def test_a_group_keeps_its_buttons_when_telegram_gives_it_a_new_id(
        self, db_session: Session, bot: TelegramBot
    ) -> None:
        chat = build_telegram_chat(db_session, chat_id=-5)
        build_telegram_button(db_session, chat=chat)
        links.follow_migration(db_session, -5, -1005)
        db_session.expire_all()
        assert db_session.exec(select(TelegramChat.chat_id)).all() == [-1005]
        assert db_session.exec(select(TelegramButton.chat_id)).all() == [-1005]
