"""The bot of the installation, and the chats people and groups link to it."""

import hashlib
import json
import secrets
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, update
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    BotLocale,
    NotificationChannel,
    NotificationDelivery,
    NotificationEventType,
    NotificationTarget,
    TelegramBot,
    TelegramBotProblem,
    TelegramButton,
    TelegramChat,
    TelegramChatKind,
    TelegramPairing,
    User,
)
from app.db.models.telegram import TELEGRAM_BOT_ID
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.administration import audit, runtime_config
from app.modules.telegram.api import BotIdentity
from app.schemas.telegram import TelegramPairingState

PAIRING_LIFETIME = timedelta(minutes=10)
FIRST_EVENTS = (
    NotificationEventType.PRINT_COMPLETED,
    NotificationEventType.PRINT_FAILED,
    NotificationEventType.PRINT_CANCELLED,
    NotificationEventType.PRINT_FAILURE_SUSPECTED,
    NotificationEventType.PRINTER_OFFLINE,
    NotificationEventType.PRINTER_NEEDS_YOU,
)


@dataclass(frozen=True)
class Person:
    """The PrintStash account behind a Telegram account."""

    user_id: int
    username: str
    is_superuser: bool
    auth_version: int
    locale: BotLocale


@dataclass(frozen=True)
class Invitation:
    pairing_id: int
    url: str
    expires_at: datetime


def read_bot(session: Session) -> TelegramBot | None:
    return session.get(TelegramBot, TELEGRAM_BOT_ID, populate_existing=True)


def save_bot(
    session: Session, user: User, token: str, identity: BotIdentity, locale: BotLocale
) -> TelegramBot:
    """Use this bot from now on. Chats of another bot cannot be written to by it."""
    others = session.exec(
        select(TelegramChat).where(TelegramChat.bot_id != identity.telegram_id)
    ).all()
    _forget(session, others)
    if session.exec(select(NotificationChannel.id).limit(1)).first() is None:
        runtime_config.set_notifications_enabled(session, True, commit=False)
    bot = read_bot(session)
    if bot is None:
        bot = TelegramBot(
            access_token=token,
            telegram_id=identity.telegram_id,
            username=identity.username,
            locale=locale,
            updated_by=user.id,
        )
    else:
        bot.access_token = token
        bot.telegram_id = identity.telegram_id
        bot.username = identity.username
        bot.locale = locale
        bot.problem = None
        bot.updated_at = utcnow()
        bot.updated_by = user.id
    session.add(bot)
    session.commit()
    return bot


def remove_bot(session: Session) -> None:
    _forget(session, session.exec(select(TelegramChat)).all())
    session.exec(delete(TelegramPairing))
    session.exec(delete(TelegramButton))
    bot = read_bot(session)
    if bot is not None:
        session.delete(bot)
    session.commit()


def report(session: Session, bot_id: int, problem: TelegramBotProblem | None) -> None:
    """Record why the bot hears nothing, or that it hears again."""
    session.exec(
        update(TelegramBot)
        .where(
            col(TelegramBot.telegram_id) == bot_id,
            col(TelegramBot.problem).is_distinct_from(problem),
        )
        .values(problem=problem)
    )
    session.commit()


def _forget_buttons(session: Session, chat: TelegramChat) -> None:
    session.exec(
        delete(TelegramButton).where(col(TelegramButton.chat_id) == chat.chat_id)
    )


def _open_channel(session: Session, name: str) -> int:
    """The channel of a chat that is new, which hears what most people want."""
    channel = NotificationChannel(
        name=f"Telegram · {name}"[:128],
        target=NotificationTarget.TELEGRAM,
        events_json=json.dumps([event.value for event in FIRST_EVENTS]),
    )
    session.add(channel)
    session.flush()
    return stored_id(channel)


def _wake(channel: NotificationChannel) -> None:
    """Turn a channel on again that failures turned off. A person's choice stays."""
    if channel.consecutive_failures:
        channel.enabled, channel.consecutive_failures = True, 0


def _forget(session: Session, chats: Collection[TelegramChat]) -> None:
    """Drop chats with the channels they are, before the rows that name them."""
    for chat in chats:
        channel_id = chat.channel_id
        _forget_buttons(session, chat)
        session.exec(
            delete(NotificationDelivery).where(
                col(NotificationDelivery.channel_id) == channel_id
            )
        )
        session.delete(chat)
        session.flush()
        session.delete(session.get_one(NotificationChannel, channel_id))
        session.flush()


def chat_of_user(session: Session, user: User) -> TelegramChat | None:
    return session.exec(
        select(TelegramChat).where(TelegramChat.user_id == user.id)
    ).first()


def speak(session: Session, user: User, locale: BotLocale) -> None:
    """Use the language ``user`` chose in PrintStash.

    Their own chat follows it. Groups, and people the bot does not know, are
    answered in the language of the administrator who set the bot up.
    """
    follows = col(TelegramChat.user_id) == user.id
    bot = read_bot(session)
    if bot is not None and user.is_superuser and bot.updated_by == user.id:
        bot.locale = locale
        session.add(bot)
        follows |= col(TelegramChat.kind) == TelegramChatKind.GROUP
    session.exec(update(TelegramChat).where(follows).values(locale=locale))
    session.commit()


def unlink_user(session: Session, user: User) -> None:
    chat = chat_of_user(session, user)
    if chat is not None:
        _forget(session, [chat])
        session.commit()


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def invite(
    session: Session, user: User, kind: TelegramChatKind, locale: BotLocale
) -> Invitation:
    """A link that opens the bot and links the chat it is opened in, once."""
    if kind is TelegramChatKind.GROUP and not user.is_superuser:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    bot = read_bot(session)
    if bot is None:
        raise OperationError("telegram_bot_not_configured", kind=ErrorKind.CONFLICT)
    now = utcnow()
    session.exec(
        delete(TelegramPairing).where(
            (col(TelegramPairing.expires_at) < now - PAIRING_LIFETIME)
            | (
                (col(TelegramPairing.user_id) == user.id)
                & (col(TelegramPairing.kind) == kind)
            )
        )
    )
    code = secrets.token_urlsafe(24)
    pairing = TelegramPairing(
        kind=kind,
        code_hash=_digest(code),
        user_id=stored_id(user),
        locale=locale,
        expires_at=now + PAIRING_LIFETIME,
    )
    session.add(pairing)
    session.commit()
    start = "start" if kind is TelegramChatKind.PERSON else "startgroup"
    return Invitation(
        stored_id(pairing),
        f"https://t.me/{bot.username}?{start}={code}",
        ensure_utc(pairing.expires_at),
    )


def pairing_state(
    session: Session, user: User, pairing_id: int
) -> TelegramPairingState:
    pairing = session.get(TelegramPairing, pairing_id)
    if pairing is None or pairing.user_id != user.id:
        return TelegramPairingState.EXPIRED
    if pairing.used_at is not None:
        return TelegramPairingState.LINKED
    if ensure_utc(pairing.expires_at) < utcnow():
        return TelegramPairingState.EXPIRED
    return TelegramPairingState.WAITING


def redeem(
    session: Session,
    bot_id: int,
    code: str,
    *,
    kind: TelegramChatKind,
    chat_id: int,
    title: str | None,
) -> TelegramChat | None:
    """Link the chat a code was sent from. ``None`` when the code is of no use.

    A code works once, before it expires, in the kind of chat it was made for,
    and while the account that made it may still make it. Somebody who is linked
    already, or a group that is, keeps the channel with what it was told to send.
    """
    now = utcnow()
    found = session.exec(
        select(TelegramPairing, User)
        .join(User, col(User.id) == col(TelegramPairing.user_id))
        .where(
            TelegramPairing.code_hash == _digest(code),
            TelegramPairing.kind == kind,
            col(TelegramPairing.expires_at) >= now,
            col(User.is_active).is_(True),
            live(User),
        )
    ).first()
    if found is None:
        return None
    pairing, user = found
    if kind is TelegramChatKind.GROUP and not user.is_superuser:
        return None
    taken = session.exec(
        update(TelegramPairing)
        .where(
            col(TelegramPairing.id) == pairing.id,
            col(TelegramPairing.used_at).is_(None),
        )
        .values(used_at=now)
    )
    if taken.rowcount != 1:
        session.rollback()
        return None
    owner = stored_id(user) if kind is TelegramChatKind.PERSON else None
    replaced = session.exec(
        select(TelegramChat).where(
            (col(TelegramChat.chat_id) == chat_id)
            | (
                col(TelegramChat.user_id).is_not(None)
                & (col(TelegramChat.user_id) == owner)
            )
        )
    ).all()
    audit.set_audit_context(actor_id=user.id, ip="telegram")
    try:
        chat = next(
            (each for each in replaced if (each.kind, each.user_id) == (kind, owner)),
            None,
        )
        _forget(session, [each for each in replaced if each is not chat])
        name = user.username if owner is not None else (title or "Telegram")
        if chat is None:
            chat = TelegramChat(
                kind=kind,
                chat_id=chat_id,
                bot_id=bot_id,
                channel_id=_open_channel(session, name),
                user_id=owner,
                name=name[:128],
                locale=pairing.locale,
            )
        else:
            _forget_buttons(session, chat)
            _wake(session.get_one(NotificationChannel, chat.channel_id))
            chat.chat_id, chat.bot_id = chat_id, bot_id
            chat.name, chat.locale = name[:128], pairing.locale
            chat.linked_at = now
        session.add(chat)
        session.commit()
    finally:
        audit.clear_audit_context()
    session.refresh(chat)
    return chat


def follow_migration(session: Session, chat_id: int, moved_to: int) -> None:
    """A group that became a supergroup has a new ID and is the same group."""
    for model in (TelegramChat, TelegramButton):
        session.exec(
            update(model).where(col(model.chat_id) == chat_id).values(chat_id=moved_to)
        )
    session.commit()


def person_of(session: Session, telegram_id: int) -> Person | None:
    """The account a Telegram account is linked to, if it may still sign in."""
    found = session.exec(
        select(TelegramChat, User)
        .join(User, col(User.id) == col(TelegramChat.user_id))
        .where(
            TelegramChat.chat_id == telegram_id,
            TelegramChat.kind == TelegramChatKind.PERSON,
            col(User.is_active).is_(True),
            live(User),
        )
        .execution_options(populate_existing=True)
    ).first()
    if found is None:
        return None
    chat, user = found
    return Person(
        stored_id(user),
        user.username,
        user.is_superuser,
        user.auth_version,
        chat.locale,
    )


def linked_chat(session: Session, chat_id: int) -> TelegramChat | None:
    return session.exec(
        select(TelegramChat).where(TelegramChat.chat_id == chat_id)
    ).first()
