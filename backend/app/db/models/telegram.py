"""The Telegram bot of this vault, the chats it serves and the buttons it sent."""

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import BigInteger, CheckConstraint, Column, Index, Text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel

TELEGRAM_BOT_ID = 1


class BotLocale(StrEnum):
    """A language the bot speaks: the languages of the interface."""

    ENGLISH = "en"
    SPANISH = "es"
    FRENCH = "fr"
    GERMAN = "de"
    JAPANESE = "ja"
    CHINESE = "zh-CN"


class TelegramBotProblem(StrEnum):
    """Why the bot hears nothing."""

    UNAUTHORIZED = "unauthorized"
    ANOTHER_READER = "another_reader"
    WEBHOOK = "webhook"
    UNREACHABLE = "unreachable"


class TelegramChatKind(StrEnum):
    PERSON = "person"
    GROUP = "group"


class TelegramAction(StrEnum):
    """What a button does. The first ones only read, so they work more than once."""

    SHOW_PRINTERS = "show_printers"
    SHOW_PRINTER = "show_printer"
    SHOW_CAMERA = "show_camera"
    SHOW_HISTORY = "show_history"
    SHOW_PRINT = "show_print"
    SHOW_STATISTICS = "show_statistics"
    BACK = "back"
    REVIEW_GOOD = "review_good"
    REVIEW_BAD = "review_bad"
    DISMISS_ALERT = "dismiss_alert"
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"
    RELEASE_BED = "release_bed"
    REPRINT = "reprint"


class TelegramView(StrEnum):
    """What the message of a button shows, to write it again as things are now."""

    NOTICE = "notice"
    PRINTER = "printer"
    PRINT = "print"
    PAGE = "page"


class TelegramTopic(StrEnum):
    """What a picture of the statistics is about."""

    OVERVIEW = "overview"
    PRINTERS = "printers"
    MODELS = "models"
    FILAMENT = "filament"
    FAILURES = "failures"
    COSTS = "costs"


class TelegramPeriod(StrEnum):
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"
    ALL_TIME = "all_time"


class TelegramOutcome(StrEnum):
    DONE = "done"
    REFUSED = "refused"


class TelegramBot(SQLModel, table=True):
    """The one bot of the vault. No row means Telegram has no buttons."""

    __tablename__ = "telegram_bot"
    __table_args__ = (
        CheckConstraint(f"id = {TELEGRAM_BOT_ID}", name="single_row"),
        enum_check("locale", BotLocale),
        enum_check("problem", TelegramBotProblem),
    )

    id: int = Field(default=TELEGRAM_BOT_ID, primary_key=True)
    access_token: str = Field(
        repr=False, sa_column=Column(EncryptedText(), nullable=False)
    )
    telegram_id: int = Field(sa_column=Column(BigInteger, nullable=False))
    username: str = Field(max_length=64)
    locale: BotLocale = Field(sa_column=Column(EnumText(BotLocale), nullable=False))
    problem: TelegramBotProblem | None = Field(
        default=None, sa_column=Column(EnumText(TelegramBotProblem), nullable=True)
    )
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")


class TelegramChat(SQLModel, table=True):
    """A chat the bot serves, through the notification channel it created.

    A private chat belongs to one person and has the same ID as their Telegram
    account, which is how a press is matched to a PrintStash user. ``bot_id`` is
    the bot it talks to: another one cannot write to it.
    """

    __tablename__ = "telegram_chats"
    __table_args__ = (
        enum_check("kind", TelegramChatKind),
        enum_check("locale", BotLocale),
        CheckConstraint(
            "(kind = 'person') = (user_id IS NOT NULL)", name="person_has_user"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    kind: TelegramChatKind = Field(
        sa_column=Column(EnumText(TelegramChatKind), nullable=False)
    )
    chat_id: int = Field(sa_column=Column(BigInteger, nullable=False, unique=True))
    bot_id: int = Field(sa_column=Column(BigInteger, nullable=False))
    channel_id: int = Field(
        foreign_key="notification_channels.id", ondelete="CASCADE", unique=True
    )
    user_id: int | None = Field(
        default=None, foreign_key="users.id", ondelete="CASCADE", unique=True
    )
    name: str = Field(max_length=128)
    locale: BotLocale = Field(sa_column=Column(EnumText(BotLocale), nullable=False))
    linked_at: NaiveDatetime = Field(default_factory=utcnow)


class TelegramPairing(SQLModel, table=True):
    """A single-use code that links the chat it is sent from."""

    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "telegram_pairings"
    __table_args__ = (
        enum_check("kind", TelegramChatKind),
        enum_check("locale", BotLocale),
    )

    id: int | None = Field(default=None, primary_key=True)
    kind: TelegramChatKind = Field(
        sa_column=Column(EnumText(TelegramChatKind), nullable=False)
    )
    code_hash: str = Field(max_length=64, unique=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    locale: BotLocale = Field(sa_column=Column(EnumText(BotLocale), nullable=False))
    expires_at: NaiveDatetime
    used_at: NaiveDatetime | None = None


class TelegramButton(SQLModel, table=True):
    """One button of one message. Telegram only carries its random ``token``.

    ``delivery_id`` names the notification the button belongs to. A button that
    changes something works once: ``used_at`` is written before the printer is
    asked, so ``used_at`` without an ``outcome`` means nobody knows. ``page`` is
    the page of the history a button opens, or the one its print was opened from.
    """

    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "telegram_buttons"
    __table_args__ = (
        enum_check("action", TelegramAction),
        enum_check("view", TelegramView),
        enum_check("outcome", TelegramOutcome),
        CheckConstraint(
            "outcome IS NULL OR used_at IS NOT NULL", name="outcome_was_used"
        ),
        CheckConstraint(
            "(view = 'notice') = (delivery_id IS NOT NULL)", name="notice_has_delivery"
        ),
        enum_check("topic", TelegramTopic),
        enum_check("period", TelegramPeriod),
        CheckConstraint(
            "(action = 'show_statistics') = (topic IS NOT NULL)"
            " AND (topic IS NULL) = (period IS NULL)",
            name="statistics_have_topic",
        ),
        CheckConstraint(
            "(view = 'print' OR action IN ('show_history', 'show_print'))"
            " = (page IS NOT NULL) AND (page IS NULL OR page >= 0)",
            name="history_has_page",
        ),
        Index("ix_telegram_buttons_expires_at", "expires_at"),
    )

    token: str = Field(sa_column=Column(Text, primary_key=True))
    action: TelegramAction = Field(
        sa_column=Column(EnumText(TelegramAction), nullable=False)
    )
    view: TelegramView = Field(sa_column=Column(EnumText(TelegramView), nullable=False))
    confirmed: bool = Field(default=False)
    chat_id: int = Field(sa_column=Column(BigInteger, nullable=False))
    delivery_id: int | None = Field(
        default=None,
        foreign_key="notification_deliveries.id",
        ondelete="CASCADE",
        index=True,
    )
    printer_id: int | None = Field(
        default=None, foreign_key="printers.id", ondelete="CASCADE", index=True
    )
    job_id: int | None = Field(
        default=None, foreign_key="print_jobs.id", ondelete="CASCADE", index=True
    )
    alert_id: int | None = Field(
        default=None,
        foreign_key="print_failure_alerts.id",
        ondelete="CASCADE",
        index=True,
    )
    topic: TelegramTopic | None = Field(
        default=None, sa_column=Column(EnumText(TelegramTopic), nullable=True)
    )
    period: TelegramPeriod | None = Field(
        default=None, sa_column=Column(EnumText(TelegramPeriod), nullable=True)
    )
    page: int | None = Field(default=None)
    expires_at: NaiveDatetime
    used_at: NaiveDatetime | None = None
    used_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL", index=True
    )
    outcome: TelegramOutcome | None = Field(
        default=None, sa_column=Column(EnumText(TelegramOutcome), nullable=True)
    )
