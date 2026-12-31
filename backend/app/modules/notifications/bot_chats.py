"""Channels that are chats of the installation's Telegram bot.

Such a channel stores no token: the bot has it. A private chat belongs to one
person, so it hears only what that person may see in PrintStash.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlmodel import Session, col, select

from app.db.models import (
    NotificationChannel,
    NotificationDelivery,
    NotificationTarget,
    TelegramBot,
    TelegramChat,
    User,
)
from app.db.models.telegram import TELEGRAM_BOT_ID
from app.db.scopes import live
from app.modules.identity import printer_rbac

Keyboard = list[list[dict[str, str]]]


@dataclass(frozen=True)
class ChatMessage:
    """A notification written for one chat, in its language and with its buttons."""

    text: str
    keyboard: Keyboard
    shows_photo: bool


Composer = Callable[
    [Session, TelegramChat, NotificationDelivery, dict[str, object]], ChatMessage
]


def allowed(
    session: Session, channels: Sequence[NotificationChannel], printer_id: int | None
) -> list[NotificationChannel]:
    """``channels`` without the private chats whose person may not see the event.

    An event about no printer is about the installation, so only administrators
    hear it in private.
    """
    candidates = [c.id for c in channels if c.target is NotificationTarget.TELEGRAM]
    if not candidates:
        return list(channels)
    owners = dict(
        session.exec(
            select(TelegramChat.channel_id, TelegramChat.user_id).where(
                col(TelegramChat.channel_id).in_(candidates),
                col(TelegramChat.user_id).is_not(None),
            )
        ).all()
    )
    if not owners:
        return list(channels)
    people = {
        user.id: user.is_superuser
        for user in session.exec(
            select(User).where(
                col(User.id).in_(owners.values()),
                col(User.is_active).is_(True),
                live(User),
            )
        )
    }
    granted = (
        printer_rbac.effective_roles_for_user_printer_pairs(
            session, [user_id for user_id in people if user_id], [printer_id]
        )
        if printer_id is not None
        else {}
    )

    def hears(channel: NotificationChannel) -> bool:
        if channel.id not in owners:
            return True
        user_id = owners[channel.id]
        return people.get(user_id, False) or (user_id, printer_id) in granted

    return [channel for channel in channels if hears(channel)]


def chat_of(session: Session, channel: NotificationChannel) -> TelegramChat | None:
    if channel.target is not NotificationTarget.TELEGRAM:
        return None
    return session.exec(
        select(TelegramChat).where(TelegramChat.channel_id == channel.id)
    ).first()


def credentials(session: Session, chat: TelegramChat) -> dict[str, str]:
    """What a send to ``chat`` needs, or nothing when the bot was removed."""
    bot = session.get(TelegramBot, TELEGRAM_BOT_ID)
    if bot is None:
        return {}
    return {"bot_token": bot.access_token, "chat_id": str(chat.chat_id)}
