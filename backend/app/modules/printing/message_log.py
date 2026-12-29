"""The last messages of each printer, already stripped of what identifies it.

Messages are redacted when they arrive, so nothing private waits in memory for
someone to remember it. They live in the process that listens to the printer
and are lost with it.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from printstash_core.printers import MessageSource
from printstash_core.printers.message_shapes import BAMBU_MESSAGE, STATUS
from printstash_core.printers.redaction import Rule, Secrets, redact

from app.core.time import utcnow
from app.db.models import Printer
from app.modules.printing.connection_problems import ConnectionProblem, problem_of

_KEPT_MESSAGES = 100

IDENTIFYING_FIELDS = (
    "moonraker_url",
    "api_key",
    "bambu_host",
    "bambu_serial",
    "bambu_access_code",
    "prusalink_url",
    "prusalink_username",
    "prusalink_password",
    "prusalink_api_key",
    "elegoo_centauri_host",
    "elegoo_centauri_access_code",
    "elegoo_centauri_mainboard_id",
    "octoprint_url",
    "octoprint_api_key",
    "creality_url",
    "duet_url",
    "duet_password",
    "ultimaker_url",
    "raise3d_url",
    "raise3d_password",
    "flashforge_url",
    "flashforge_serial",
    "flashforge_check_code",
)


def secrets_of(printer: Printer) -> Secrets:
    return Secrets(getattr(printer, field) for field in IDENTIFYING_FIELDS)


class MessageKind(StrEnum):
    MESSAGE = "message"
    STATUS = "status"
    PROBLEM = "problem"


@dataclass(frozen=True)
class LoggedMessage:
    at: datetime
    kind: MessageKind
    content: object = None
    withheld: int = 0
    problem: ConnectionProblem | None = None


class MessageLog:
    """Safe to write from a printer's network thread."""

    def __init__(self, secrets: Secrets | None = None) -> None:
        self._secrets = secrets or Secrets(())
        self._entries: deque[LoggedMessage] = deque(maxlen=_KEPT_MESSAGES)
        self._lock = threading.Lock()

    def protect(self, secrets: Secrets) -> None:
        """Follow the settings of a printer that was edited."""
        self._secrets = secrets

    def listen_to(self, client: object) -> bool:
        """Read raw messages where the client offers them."""
        if not isinstance(client, MessageSource):
            return False
        client.observe_messages(self._message)
        return True

    def status(self, status: Mapping[str, object]) -> None:
        self._read(MessageKind.STATUS, STATUS, status)

    def problem(self, error: BaseException) -> None:
        self._add(
            LoggedMessage(utcnow(), MessageKind.PROBLEM, problem=problem_of(error))
        )

    def entries(self) -> list[LoggedMessage]:
        with self._lock:
            return list(self._entries)

    def _message(self, body: Mapping[str, object]) -> None:
        self._read(MessageKind.MESSAGE, BAMBU_MESSAGE, body)

    def _read(self, kind: MessageKind, shape: Rule, value: object) -> None:
        found = redact(shape, value, self._secrets)
        self._add(LoggedMessage(utcnow(), kind, found.value, found.withheld))

    def _add(self, entry: LoggedMessage) -> None:
        with self._lock:
            self._entries.append(entry)
