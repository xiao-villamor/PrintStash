"""What each private chat shows at its end, so that one answer replaces another.

Only in memory: after a restart the first answer leaves the one before in the chat.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum, auto

from app.db.models import TelegramPeriod


class Keys(Enum):
    """The keys that a private chat can have under its messages."""

    MAIN = auto()
    CAMERAS = auto()
    TOPICS = auto()


class Overtaken(Exception):
    """The person asked for something else before this answer was written."""


@dataclass(frozen=True)
class Place:
    """A message of the bot that is already in a chat.

    ``photos`` are the names that Telegram gave to those it shows.
    """

    chat_id: int
    message_id: int
    photos: tuple[str, ...] = ()


@dataclass(frozen=True)
class Figures:
    """The statistics of a private chat, which its keys turn.

    ``place`` is ``None`` when something else arrived below them, so that the next
    ones are written at the end, where the person looks.
    """

    place: Place | None
    period: TelegramPeriod


@dataclass
class Screen:
    """The end of one private chat.

    ``pages`` are the messages of the last answer and ``helper`` is the one that
    brought the keys. ``cameras`` are the printers behind the keys that are there.
    ``keys`` is ``None`` until the bot has brought some. ``newest`` is the last
    message known in the chat.
    """

    pages: tuple[int, ...] = ()
    helper: int | None = None
    keys: Keys | None = None
    cameras: Mapping[str, int] = field(default_factory=dict)
    figures: Figures | None = None
    newest: int | None = None
    _asked: int = 0

    def turn(self) -> "Turn":
        """Take the word. What was asked before and is not written yet is dropped."""
        self._asked += 1
        return Turn(self, self._asked)

    def wrote(self, numbers: Sequence[int]) -> None:
        """Remember what the bot sent to this chat from here."""
        self.newest = max([*numbers, self.newest or 0])

    def heard(self, number: int) -> None:
        """Take a message of the person, and notice what came before it.

        Telegram numbers what a bot reads and sends one after another. A gap is a
        message that was not sent from here, such as a notice.
        """
        if self.newest is None or number > self.newest + 1:
            if self.figures is not None:
                self.figures = replace(self.figures, place=None)
        self.wrote([number])

    def is_last(self, number: int) -> bool:
        return self._asked == number

    def keep(self, number: int) -> None:
        """Count an older message as part of the answer: the person used it."""
        if number not in self.pages:
            self.pages = (*self.pages, number)

    def turned(self, numbers: Sequence[int]) -> tuple[int, ...]:
        """Remember the messages of a new answer. Returns those it replaces."""
        before, self.pages = self.pages, tuple(numbers)
        self.figures = None
        return before


@dataclass(frozen=True)
class Turn:
    """One thing a person asked for in a private chat, by a key or in words."""

    screen: Screen
    number: int

    def check(self) -> None:
        """Raise ``Overtaken`` when the chat has asked for something else since."""
        if not self.screen.is_last(self.number):
            raise Overtaken
