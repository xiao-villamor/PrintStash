"""What Telegram sends to the bot, reduced to what the bot reads."""

from enum import StrEnum

from pydantic import BaseModel, Field

from app.modules.telegram.rich import kept_photos
from app.modules.telegram.texts import command_names, menu_names


class ChatType(StrEnum):
    PRIVATE = "private"
    GROUP = "group"
    SUPERGROUP = "supergroup"
    CHANNEL = "channel"


class Account(BaseModel):
    id: int


class Chat(BaseModel):
    id: int
    type: ChatType
    title: str | None = None

    @property
    def is_group(self) -> bool:
        return self.type in {ChatType.GROUP, ChatType.SUPERGROUP}


class Message(BaseModel):
    message_id: int
    chat: Chat
    date: int
    sender: Account | None = Field(default=None, alias="from")
    text: str | None = None
    photo: list[object] | None = None
    rich_message: dict[str, object] | None = None
    migrate_to_chat_id: int | None = None
    is_topic_message: bool = False
    message_thread_id: int | None = None

    @property
    def topic_id(self) -> int | None:
        """The topic of a forum it is in. A thread of replies elsewhere is none."""
        return self.message_thread_id if self.is_topic_message else None

    @property
    def photos(self) -> tuple[str, ...]:
        return kept_photos(self.rich_message)


class Press(BaseModel):
    id: str
    sender: Account = Field(alias="from")
    message: Message | None = None
    data: str | None = None


class Update(BaseModel):
    message: Message | None = None
    callback_query: Press | None = None


class Command(BaseModel):
    name: str
    argument: str | None


def command(text: str | None, username: str) -> Command | None:
    """The command in ``text``, unless it is addressed to another bot."""
    if text is None or not text.startswith("/"):
        return None
    word, *rest = text.split(maxsplit=1)
    name, _, addressed = word[1:].partition("@")
    if addressed and addressed.casefold() != username.casefold():
        return None
    asked = name.casefold()
    known = asked if asked == "start" else command_names().get(asked)
    if known is None:
        return Command(name="unknown", argument=f"/{name}")
    return Command(name=known, argument=rest[0].strip() if rest else None)


def menu_choice(text: str | None) -> Command | None:
    """The command behind a key of the menu under a private chat."""
    found = None if text is None else menu_names().get(text.strip().casefold())
    return None if found is None else Command(name=found[0], argument=found[1])
