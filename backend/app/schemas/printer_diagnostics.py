"""What the diagnostics of a printer show, and what a shared report may carry."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from app.db.models import PrinterProvider
from app.modules.printing.connection_problems import ConnectionProblem
from app.modules.printing.message_log import MessageKind
from app.schemas.instants import UtcInstant


class CheckName(StrEnum):
    CONFIGURATION = "configuration"
    ADDRESS = "address"
    REACHABLE = "reachable"
    PROVIDER_INFO = "provider_info"
    LIVE_STATUS = "live_status"
    FILE_TRANSFER = "file_transfer"
    DEVELOPER_MODE = "developer_mode"


class PrinterMessage(BaseModel):
    """One message without what identifies the printer. ``withheld`` counts it."""

    at: UtcInstant
    kind: MessageKind
    content: dict[str, object] | None
    withheld: int
    problem: ConnectionProblem | None


class PrinterMessages(BaseModel):
    """``heard_here`` is false when another process listens to this printer."""

    heard_here: bool
    messages: list[PrinterMessage]


class ReportedCheck(BaseModel):
    name: CheckName
    ok: bool
    problem: ConnectionProblem | None


class DiagnosticReport(BaseModel):
    """Written to be sent to someone else, so it names no printer or place."""

    format: Literal["printstash-printer-report-1"] = "printstash-printer-report-1"
    created_at: UtcInstant
    app_version: str
    provider: PrinterProvider
    model: str | None
    actions: dict[str, bool]
    checks: list[ReportedCheck]
    status: dict[str, object]
    status_withheld: int
    said_while_checking: list[PrinterMessage]
    said_before: PrinterMessages
