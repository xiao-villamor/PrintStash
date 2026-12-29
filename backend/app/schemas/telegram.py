"""The Telegram bot of the installation and the chats linked to it."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.db.models import BotLocale, TelegramBotProblem, TelegramChatKind
from app.schemas.instants import UtcInstant


class TelegramBotWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: SecretStr = Field(description="The token that BotFather gives for the bot.")
    locale: BotLocale = Field(
        description="The language for people the bot does not know yet."
    )


class TelegramBotRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    username: str
    locale: BotLocale
    problem: TelegramBotProblem | None = Field(
        description="Why the bot hears nothing. Null while it listens."
    )
    updated_at: UtcInstant


class TelegramBotState(BaseModel):
    bot: TelegramBotRead | None


class TelegramLinkRead(BaseModel):
    bot_username: str | None = Field(description="Null when no bot is configured.")
    linked_at: UtcInstant | None = Field(
        description="When the caller linked their Telegram. Null when they have not."
    )


class TelegramLanguageWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locale: BotLocale = Field(description="The language the caller uses PrintStash in.")


class TelegramPairingWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: TelegramChatKind
    locale: BotLocale


class TelegramPairingCreated(BaseModel):
    id: int
    url: str = Field(description="Opens Telegram and links one chat, once.")
    expires_at: UtcInstant


class TelegramPairingState(StrEnum):
    WAITING = "waiting"
    LINKED = "linked"
    EXPIRED = "expired"


class TelegramPairingRead(BaseModel):
    state: TelegramPairingState
