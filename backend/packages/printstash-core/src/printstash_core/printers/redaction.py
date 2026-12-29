"""Let out only what a shape names, and count the rest.

A rule gives back a value of its own making: a bounded number, a flag, one of
its own words, or what a reader extracted. Text a printer wrote never passes
as it came.
"""

from __future__ import annotations

import ipaddress
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from .models import telemetry_number

_CERTAIN_LENGTH = 4


def _host(text: str) -> str | None:
    try:
        return urlsplit(text if "://" in text else f"//{text}").hostname
    except ValueError:
        return None


class Secrets:
    """What a printer's own settings say must not leave, in the forms it takes."""

    def __init__(self, values: Iterable[object]) -> None:
        texts = {str(value).strip() for value in values if value is not None}
        texts |= {host for text in texts if (host := _host(text))}
        self._texts = frozenset(text.casefold() for text in texts if text)
        self._numbers = frozenset(self._as_numbers())

    def _as_numbers(self) -> Iterable[int]:
        for text in self._texts:
            if text.isascii() and text.isdecimal():
                yield int(text)
            try:
                packed = ipaddress.ip_address(text).packed
            except ValueError:
                continue
            yield int.from_bytes(packed, "big")
            yield int.from_bytes(packed, "little")

    def appear_in(self, value: object) -> bool:
        if isinstance(value, int | float) and value in self._numbers:
            return True
        text = str(value).casefold()
        return any(
            secret in text if len(secret) >= _CERTAIN_LENGTH else secret == text
            for secret in self._texts
        )


class Refused(Exception):
    """A value that does not fit its rule."""


class Outflow:
    """One value on its way out: what may not be in it, and what stayed behind."""

    def __init__(self, secrets: Secrets) -> None:
        self.withheld = 0
        self._secrets = secrets

    def free_of_secrets[Value](self, original: object, value: Value) -> Value:
        if self._secrets.appear_in(original) or self._secrets.appear_in(value):
            raise Refused
        return value


class Rule(ABC):
    @abstractmethod
    def read(self, value: object, out: Outflow) -> object:
        """The value that may leave, or ``Refused``."""


@dataclass(frozen=True)
class Number(Rule):
    low: float
    high: float

    def read(self, value: object, out: Outflow) -> int | float:
        number = telemetry_number(value)
        if number is None or not self.low <= number <= self.high:
            raise Refused
        return out.free_of_secrets(
            value, int(number) if number.is_integer() else number
        )


@dataclass(frozen=True)
class Flag(Rule):
    def read(self, value: object, out: Outflow) -> bool:
        if value is True or value is False:
            return value
        raise Refused


class OneOf(Rule):
    """Words of our own. The answer is our copy of the word, not the printer's."""

    def __init__(self, *words: str) -> None:
        self._words = {str(word): str(word) for word in words}

    def read(self, value: object, out: Outflow) -> str:
        if isinstance(value, str) and (word := self._words.get(value)) is not None:
            return word
        raise Refused


@dataclass(frozen=True)
class Reads(Rule):
    """What ``reader`` makes of the value. ``None`` means it made nothing."""

    reader: Callable[[object], str | int | None]

    def read(self, value: object, out: Outflow) -> str | int:
        if isinstance(value, dict | list):
            raise Refused
        found = self.reader(value)
        if found is None:
            raise Refused
        return out.free_of_secrets(value, found)


@dataclass(frozen=True)
class Record(Rule):
    fields: Mapping[str, Rule]

    def read(self, value: object, out: Outflow) -> dict[str, object]:
        if not isinstance(value, Mapping):
            raise Refused
        found: dict[str, object] = {}
        for name, rule in self.fields.items():
            if name not in value:
                continue
            if value[name] is None:
                found[name] = None
                continue
            try:
                found[name] = rule.read(value[name], out)
            except Refused:
                out.withheld += 1
        out.withheld += sum(name not in self.fields for name in value)
        return found


@dataclass(frozen=True)
class Every(Rule):
    item: Rule
    most: int

    def read(self, value: object, out: Outflow) -> list[object]:
        if not isinstance(value, list):
            raise Refused
        found: list[object] = []
        for item in value[: self.most]:
            try:
                found.append(self.item.read(item, out))
            except Refused:
                out.withheld += 1
        out.withheld += max(0, len(value) - self.most)
        return found


@dataclass(frozen=True)
class Redacted:
    value: object
    withheld: int


def redact(rule: Rule, value: object, secrets: Secrets) -> Redacted:
    """What of ``value`` may leave, and how many of its fields stayed behind."""
    out = Outflow(secrets)
    try:
        found = rule.read(value, out)
    except Refused:
        return Redacted(None, out.withheld + 1)
    return Redacted(found, out.withheld)
