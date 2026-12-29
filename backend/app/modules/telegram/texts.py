"""What the bot says, in the languages of the interface."""

import json
import re
import unicodedata
from collections.abc import Collection, Sequence
from datetime import date
from functools import cache
from itertools import batched
from pathlib import Path

from app.db.models import BotLocale, TelegramTopic

_MESSAGES = Path(__file__).parent / "messages"
_ENDING = re.compile(r"(\.gcode)?\.(gcode|bgcode|gco|g|3mf|stl)$", re.IGNORECASE)
_POINT_FIRST = frozenset({BotLocale.ENGLISH, BotLocale.JAPANESE, BotLocale.CHINESE})
_THOUSANDS = {BotLocale.FRENCH: "\u202f"}
_SIGNS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥"}
_DECIMALS = {"JPY": 0, "KWD": 3}


@cache
def catalogue(locale: BotLocale) -> dict[str, str]:
    path = _MESSAGES / f"{locale.value}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def say(locale: BotLocale, key: str, **values: object) -> str:
    """The message ``key``. A missing key or value raises, it is never shown."""
    return catalogue(locale)[key].format(**values)


def fold(text: str) -> str:
    """The text without case or accents, as people write it on a phone."""
    parts = unicodedata.normalize("NFKD", text.strip().casefold())
    return "".join(each for each in parts if not unicodedata.combining(each))


MENU = ("status", "camera", "queue", "history", "stats")
COMMANDS = (*MENU, "help")


def menu(locale: BotLocale) -> list[list[dict[str, str]]]:
    """The keys under a private chat: the printers above, the rest in pairs."""
    printers, *others = [{"text": say(locale, f"menu.{name}")} for name in MENU]
    return [
        [{**printers, "style": "primary"}],
        *(list(row) for row in batched(others, 2, strict=False)),
    ]


def _back(locale: BotLocale) -> list[dict[str, str]]:
    return [{"text": say(locale, "menu.back")}]


def topics_menu(locale: BotLocale) -> list[list[dict[str, str]]]:
    """The keys under a private chat while somebody looks at the statistics."""
    topics = [{"text": say(locale, f"topic.{topic.value}")} for topic in TelegramTopic]
    return [*(list(row) for row in batched(topics, 3, strict=False)), _back(locale)]


def camera_keys(
    locale: BotLocale, printers: Sequence[tuple[int, str]]
) -> dict[str, int]:
    """The printer behind the words of each key, which no other key has."""
    keys: dict[str, int] = {}
    taken = {fold(say(locale, "menu.back"))}
    for printer_id, name in printers:
        label, copies = name.strip(), 1
        while fold(label) in taken:
            copies += 1
            label = f"{name.strip()} ({copies})"
        taken.add(fold(label))
        keys[label] = printer_id
    return keys


def names_menu(locale: BotLocale, names: Collection[str]) -> list[list[dict[str, str]]]:
    """A key for each printer, which opens it."""
    keys = [{"text": name} for name in names]
    return [*(list(row) for row in batched(keys, 2, strict=False)), _back(locale)]


def help_text(locale: BotLocale, *, keys: bool) -> str:
    """What the bot does: by its keys in private, by its commands in a group."""
    lines = [say(locale, "help.notices"), ""]
    for name in MENU:
        word = (
            say(locale, f"menu.{name}") if keys else f"/{say(locale, f'name.{name}')}"
        )
        lines.append(f"<b>{word}</b>: {say(locale, f'help.{name}')}")
    return "\n".join(lines)


@cache
def command_names() -> dict[str, str]:
    """What a command asks for, by its name in any language."""
    return {
        say(locale, f"name.{name}"): name for locale in BotLocale for name in COMMANDS
    }


@cache
def menu_names() -> dict[str, tuple[str, str | None]]:
    """What each key asks for, in any language: a chat keeps the keys it was sent."""
    topics = {
        say(locale, f"topic.{topic.value}").casefold(): ("topic", topic.value)
        for locale in BotLocale
        for topic in TelegramTopic
    }
    return topics | {
        say(locale, f"menu.{name}").casefold(): (name, None)
        for locale in BotLocale
        for name in (*MENU, "back")
    }


def speaks(locale: BotLocale, word: str) -> bool:
    """Whether the bot writes ``word`` on a key in this language."""
    keys = [f"menu.{name}" for name in (*MENU, "back")]
    keys += [f"topic.{topic.value}" for topic in TelegramTopic]
    return word.strip().casefold() in {say(locale, key).casefold() for key in keys}


def duration(locale: BotLocale, seconds: float) -> str:
    hours, minutes = divmod(max(1, round(seconds / 60)), 60)
    if hours:
        return say(locale, "line.hours", hours=hours, minutes=minutes)
    return say(locale, "line.minutes", minutes=minutes)


def print_name(name: str) -> str:
    """The name of a print without the ending of its file."""
    return _ENDING.sub("", name) or name


def number(locale: BotLocale, value: float, decimals: int) -> str:
    text = f"{value:,.{decimals}f}"
    if locale in _POINT_FIRST:
        return text
    thousands = _THOUSANDS.get(locale, ".")
    return text.translate({ord(","): thousands, ord("."): ","})


def plain(locale: BotLocale, value: float) -> str:
    """A number with only the decimals it needs, for the marks of an axis."""
    decimals = next(n for n in range(4) if n == 3 or round(value, n) == round(value, 3))
    return number(locale, value, decimals)


def percent(locale: BotLocale, share: float) -> str:
    space = "" if locale in _POINT_FIRST else "\u00a0"
    return f"{share * 100:.0f}{space}%"


def weight(locale: BotLocale, kilograms: float) -> str:
    if kilograms < 1:
        return f"{number(locale, kilograms * 1000, 0)}\u00a0g"
    return f"{number(locale, kilograms, 1)}\u00a0kg"


def money(locale: BotLocale, amount: float, *, code: str, short: bool = False) -> str:
    """An amount in the currency of the vault. ``short`` ones drop empty decimals."""
    text = (
        plain(locale, amount)
        if short
        else number(locale, amount, _DECIMALS.get(code, 2))
    )
    sign = _SIGNS.get(code)
    if sign is not None and locale in _POINT_FIRST:
        return f"{sign}{text}"
    return f"{text}\u00a0{sign or code}"


def month(locale: BotLocale, day: date) -> str:
    return say(locale, "date.months").split()[day.month - 1]
