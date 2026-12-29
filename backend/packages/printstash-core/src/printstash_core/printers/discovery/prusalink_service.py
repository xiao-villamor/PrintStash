"""The service a Prusa printer announces, and the way its firmware wants to be asked.

The firmware of a printer (Prusa-Firmware-Buddy, ``lwIP`` responder) ignores a packet
from an ordinary port that holds more than one question. It describes the service with
no fields, so its name is the network name the printer has.

A Prusa Connect server that a person hosts announces the same service for the Prusa
apps. Only that server says which version of the interface it speaks.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

PRUSALINK_SERVICE = "_prusalink._tcp.local."
_SERVER_FIELD = "api"

type Question = tuple[str, int]


def is_prusa_connect(fields: Mapping[str, str]) -> bool:
    return _SERVER_FIELD in fields


def packets_of(questions: Iterable[Question]) -> list[list[Question]]:
    """Split the questions of one round into packets that every printer answers."""
    shared: list[Question] = []
    alone: list[list[Question]] = []
    for question in questions:
        if question[0].lower().endswith(PRUSALINK_SERVICE):
            alone.append([question])
        else:
            shared.append(question)
    return [shared, *alone] if shared else alone
