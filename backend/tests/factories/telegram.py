"""Builders for the vault's Telegram bot, its chats, their buttons and pairings.

A private chat hears about a printer only while its person may see it, so a test
of a delivery to one also needs a grant: see `grant_printer_role`.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    BotLocale,
    NotificationChannel,
    NotificationTarget,
    TelegramAction,
    TelegramBot,
    TelegramButton,
    TelegramChat,
    TelegramChatKind,
    TelegramPairing,
    TelegramView,
    User,
)
from app.db.models.telegram import TELEGRAM_BOT_ID
from app.modules.telegram.links import FIRST_EVENTS
from tests.factories._support import nth, reject_aliases, save
from tests.factories.identity import build_user
from tests.factories.ops import build_notification_channel
from tests.fakes.telegram_bot import BOT_ID, TOKEN, USERNAME

_FIRST_PERSON = 5_000_000_000
_FIRST_GROUP = -1_001_000_000_000


def build_telegram_bot(session: Session, **fields: Any) -> TelegramBot:
    """The vault's one bot, which Telegram knows and nothing else reads."""
    fields.setdefault("access_token", TOKEN)
    fields.setdefault("telegram_id", BOT_ID)
    fields.setdefault("username", USERNAME)
    fields.setdefault("locale", BotLocale.ENGLISH)
    fields.setdefault("updated_by", None)
    return save(session, TelegramBot(**fields))


def build_telegram_chat(
    session: Session,
    user: User | None = None,
    *,
    events: list[str] | None = None,
    channel: NotificationChannel | None = None,
    **fields: Any,
) -> TelegramChat:
    """A linked chat with the notification channel that linking it creates.

    With a `user` it is their private chat, whose ID is also their Telegram ID.
    Without one it is a group. It belongs to the bot of the vault, or to the
    default bot when the vault has none, and hears what a new chat hears unless
    `events` says otherwise.
    """
    reject_aliases(fields, {"user_id": "user", "channel_id": "channel", "kind": "user"})
    number = nth("telegram_chat")
    bot = session.get(TelegramBot, TELEGRAM_BOT_ID)
    fields.setdefault("bot_id", BOT_ID if bot is None else bot.telegram_id)
    fields.setdefault("locale", BotLocale.ENGLISH)
    if user is None:
        kind = TelegramChatKind.GROUP
        fields.setdefault("chat_id", _FIRST_GROUP - number)
        fields.setdefault("name", f"Workshop {number}")
    else:
        kind = TelegramChatKind.PERSON
        fields.setdefault("chat_id", _FIRST_PERSON + number)
        fields.setdefault("name", user.username)
    if channel is None:
        channel = build_notification_channel(
            session,
            target=NotificationTarget.TELEGRAM,
            events=[event.value for event in FIRST_EVENTS]
            if events is None
            else events,
            name=f"Telegram · {fields['name']}",
            config_json="{}",
        )
    return save(
        session,
        TelegramChat(
            kind=kind,
            user_id=None if user is None else user.id,
            channel_id=channel.id,
            **fields,
        ),
    )


def build_telegram_button(
    session: Session, *, chat: TelegramChat | None = None, **fields: Any
) -> TelegramButton:
    """An unused button that lists the printers, on a message of `chat`."""
    if chat is not None:
        fields.setdefault("chat_id", chat.chat_id)
    fields.setdefault("chat_id", _FIRST_PERSON)
    fields.setdefault("token", f"button-{nth('telegram_button')}")
    fields.setdefault("action", TelegramAction.SHOW_PRINTERS)
    notified = fields.get("delivery_id") is not None
    fields.setdefault("view", TelegramView.NOTICE if notified else TelegramView.PAGE)
    fields.setdefault("expires_at", utcnow() + timedelta(days=1))
    return save(session, TelegramButton(**fields))


def build_telegram_pairing(
    session: Session,
    user: User | None = None,
    *,
    code: str | None = None,
    **fields: Any,
) -> TelegramPairing:
    """An unused invitation of `user` to link their private chat with `code`."""
    reject_aliases(fields, {"code_hash": "code"})
    if "user_id" not in fields:
        fields["user_id"] = (build_user(session) if user is None else user).id
    secret = f"pairing-{nth('telegram_pairing')}" if code is None else code
    fields.setdefault("kind", TelegramChatKind.PERSON)
    fields.setdefault("locale", BotLocale.ENGLISH)
    fields.setdefault("expires_at", utcnow() + timedelta(minutes=10))
    return save(
        session,
        TelegramPairing(
            code_hash=hashlib.sha256(secret.encode()).hexdigest(), **fields
        ),
    )
