"""Put together a report on one printer that is safe to give to someone else."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from printstash_core.printers import ProviderCapabilities
from printstash_core.printers.message_shapes import STATUS
from printstash_core.printers.redaction import redact

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import Printer
from app.modules.printing.connection_checks import (
    Check,
    ClientBuilder,
    check_everything,
)
from app.modules.printing.connection_problems import problem_named
from app.modules.printing.message_log import LoggedMessage, MessageLog, secrets_of
from app.modules.printing.printer_provider import detect_printer_model
from app.schemas.printer_diagnostics import (
    CheckName,
    DiagnosticReport,
    PrinterMessage,
    PrinterMessages,
    ReportedCheck,
)


def readable(entries: Iterable[LoggedMessage]) -> list[PrinterMessage]:
    return [
        PrinterMessage(
            at=entry.at,
            kind=entry.kind,
            content=entry.content if isinstance(entry.content, dict) else None,
            withheld=entry.withheld,
            problem=entry.problem,
        )
        for entry in entries
    ]


def heard(entries: Iterable[LoggedMessage] | None) -> PrinterMessages:
    return PrinterMessages(
        heard_here=entries is not None, messages=readable(entries or ())
    )


def _reported(check: Check) -> ReportedCheck:
    return ReportedCheck(
        name=CheckName(str(check["name"])),
        ok=bool(check["ok"]),
        problem=None if check["ok"] else problem_named(check["code"]),
    )


async def write_report(
    printer: Printer,
    *,
    build: ClientBuilder,
    capabilities: ProviderCapabilities,
    snapshot: Mapping[str, object],
    before: Iterable[LoggedMessage] | None,
) -> DiagnosticReport:
    secrets = secrets_of(printer)
    log = MessageLog(secrets)
    status = redact(STATUS, snapshot, secrets)
    checks = await check_everything(printer, build, log)
    return DiagnosticReport(
        created_at=utcnow(),
        app_version=settings.app_version,
        provider=printer.provider,
        model=detect_printer_model(printer),
        actions=capabilities.action_flags(),
        checks=[_reported(check) for check in checks],
        status=status.value if isinstance(status.value, dict) else {},
        status_withheld=status.withheld,
        said_while_checking=readable(log.entries()),
        said_before=heard(before),
    )
