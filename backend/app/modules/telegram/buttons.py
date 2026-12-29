"""The buttons of the bot's messages. A button that changes something works once."""

import secrets
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import batched

from sqlalchemy import delete, update
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    BotLocale,
    TelegramAction,
    TelegramButton,
    TelegramOutcome,
    TelegramPeriod,
    TelegramTopic,
    TelegramView,
)
from app.modules.notifications.bot_chats import Keyboard
from app.modules.telegram.texts import say

NOTIFICATION_LIFETIME = timedelta(days=7)
CARD_LIFETIME = timedelta(days=1)
CONFIRMATION_LIFETIME = timedelta(seconds=60)
_KEPT = timedelta(days=1)
_SAME_TAP = timedelta(seconds=10)

READING = frozenset(
    {
        TelegramAction.SHOW_PRINTERS,
        TelegramAction.SHOW_PRINTER,
        TelegramAction.SHOW_CAMERA,
        TelegramAction.SHOW_HISTORY,
        TelegramAction.SHOW_PRINT,
        TelegramAction.SHOW_STATISTICS,
        TelegramAction.BACK,
    }
)
CONFIRMED_FIRST = frozenset(
    {
        TelegramAction.RESUME,
        TelegramAction.CANCEL,
        TelegramAction.RELEASE_BED,
        TelegramAction.REPRINT,
    }
)


@dataclass(frozen=True)
class Subject:
    """What the buttons of one message are about.

    ``page`` is where in the history they are or came from.
    """

    chat_id: int
    view: TelegramView
    delivery_id: int | None = None
    printer_id: int | None = None
    job_id: int | None = None
    alert_id: int | None = None
    topic: TelegramTopic | None = None
    period: TelegramPeriod | None = None
    page: int | None = None

    def of(self, printer_id: int | None, job_id: int | None = None) -> "Subject":
        return replace(self, printer_id=printer_id, job_id=job_id)


@dataclass(frozen=True)
class Buttons:
    """Mints the buttons of one message. The caller commits before it is sent."""

    session: Session
    locale: BotLocale
    subject: Subject
    lifetime: timedelta

    def button(
        self,
        action: TelegramAction,
        *,
        label: str | None = None,
        subject: Subject | None = None,
        confirmed: bool = False,
        main: bool = False,
    ) -> dict[str, str]:
        """One button. ``main`` is the one the message asks for, the only coloured."""
        about = subject or self.subject
        token = secrets.token_urlsafe(24)
        self.session.add(
            TelegramButton(
                token=token,
                action=action,
                view=about.view,
                confirmed=confirmed,
                chat_id=about.chat_id,
                delivery_id=about.delivery_id,
                printer_id=about.printer_id,
                job_id=about.job_id,
                alert_id=about.alert_id,
                topic=about.topic,
                period=about.period,
                page=about.page,
                expires_at=utcnow()
                + (CONFIRMATION_LIFETIME if confirmed else self.lifetime),
            )
        )
        prefix = "confirm" if confirmed else "button"
        text = label or say(self.locale, f"{prefix}.{action.value}")
        style = None
        if confirmed and action is TelegramAction.CANCEL:
            style = "danger"
        elif confirmed or main:
            style = "primary"
        return {
            "text": text,
            "callback_data": token,
            **({"style": style} if style else {}),
        }

    def choices(
        self, actions: Sequence[TelegramAction], main: TelegramAction | None = None
    ) -> Keyboard:
        """The buttons of a message: the main one alone above, the rest in pairs."""
        others = [self.button(action) for action in actions if action is not main]
        rows = [list(row) for row in batched(others, 2, strict=False)]
        if main is None or main not in actions:
            return rows
        return [[self.button(main, main=True)], *rows]

    def question(self, action: TelegramAction, *, camera: bool) -> Keyboard:
        """The confirmation of ``action``, with a way to look first and one back."""
        second = [self.button(TelegramAction.BACK)]
        if camera:
            second.insert(0, self.button(TelegramAction.SHOW_CAMERA))
        return [[self.button(action, confirmed=True)], second]


def prune(session: Session, now: datetime) -> None:
    """Forget long expired buttons. A fresh one still says which message it is on."""
    session.exec(
        delete(TelegramButton).where(col(TelegramButton.expires_at) < now - _KEPT)
    )


def is_expired(button: TelegramButton, now: datetime) -> bool:
    return ensure_utc(button.expires_at) < now


def claim(session: Session, token: str, user_id: int, now: datetime) -> bool:
    """Take the only use of a button. ``False`` when somebody already did."""
    taken = session.exec(
        update(TelegramButton)
        .where(
            col(TelegramButton.token) == token, col(TelegramButton.used_at).is_(None)
        )
        .values(
            used_at=now,
            used_by=user_id,
            expires_at=now + NOTIFICATION_LIFETIME,
        )
    )
    session.commit()
    return taken.rowcount == 1


def is_repeated(session: Session, token: str, user_id: int, now: datetime) -> bool:
    """Whether this person took the button a moment ago, as a double tap does."""
    button = session.get(TelegramButton, token, populate_existing=True)
    return (
        button is not None
        and button.used_by == user_id
        and button.used_at is not None
        and now - ensure_utc(button.used_at) <= _SAME_TAP
    )


def settle(session: Session, token: str, outcome: TelegramOutcome) -> None:
    session.exec(
        update(TelegramButton)
        .where(col(TelegramButton.token) == token)
        .values(outcome=outcome)
    )
    session.commit()


def used(session: Session, delivery_id: int) -> list[TelegramButton]:
    """What people did from one notification, oldest first, without refusals."""
    return list(
        session.exec(
            select(TelegramButton)
            .where(
                TelegramButton.delivery_id == delivery_id,
                col(TelegramButton.used_at).is_not(None),
                col(TelegramButton.outcome).is_distinct_from(TelegramOutcome.REFUSED),
            )
            .order_by(col(TelegramButton.used_at))
        )
    )
