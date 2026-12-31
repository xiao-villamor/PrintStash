"""Whether a printer connects, and a report about it that is safe to share."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.bootstrap.dependencies import get_hub
from app.core.http import get_or_404
from app.core.security import require_user
from app.db.models import Printer, PrinterRole, User
from app.db.session import get_session
from app.modules.identity import printer_rbac
from app.modules.printing import connection_checks, diagnostic_report, observations
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import (
    PrinterProviderRegistry,
    provider_diagnostic_summary,
)
from app.schemas.printer_diagnostics import DiagnosticReport, PrinterMessages

router = APIRouter(prefix="/printers", tags=["printers"])


def _administered_printer(
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Printer:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    return get_or_404(session, Printer, printer_id, "printer_not_found")


@router.get(
    "/{printer_id}/diagnostics",
    summary="Check provider configuration and connectivity",
    description=(
        "Returns the provider's capabilities, unsupported actions and notes, and "
        "live configuration/connectivity checks without exposing stored secrets."
    ),
)
async def printer_diagnostics(
    request: Request,
    printer: Printer = Depends(_administered_printer),
    session: Session = Depends(get_session),
) -> dict:
    registry: PrinterProviderRegistry = request.app.state.printer_provider_registry
    summary = provider_diagnostic_summary(
        printer.provider, registry=registry, printer=printer
    )
    session.close()
    checks = await connection_checks.check_everything(printer, registry)
    return {
        "printer_id": printer.id,
        "provider": printer.provider.value,
        "capabilities": summary["capabilities"],
        "unsupported_actions": summary["unsupported_actions"],
        "notes": summary["notes"],
        "checks": checks,
        "ok": all(bool(check["ok"]) for check in checks),
    }


@router.get(
    "/{printer_id}/diagnostic-report",
    summary="Check a printer and write a report that is safe to share",
    description=(
        "Runs the connection checks and returns only fields known to be harmless. "
        "Names, serials, addresses, access codes and file names are left out."
    ),
)
async def printer_diagnostic_report(
    request: Request,
    printer_id: int,
    printer: Printer = Depends(_administered_printer),
    hub: PrinterHub = Depends(get_hub),
    session: Session = Depends(get_session),
) -> DiagnosticReport:
    registry: PrinterProviderRegistry = request.app.state.printer_provider_registry
    snapshot = observations.snapshots(session, {printer_id}).get(printer_id, {})
    session.close()
    return await diagnostic_report.write_report(
        printer,
        build=registry,
        capabilities=effective_capabilities(
            printer, registry.capabilities(printer.provider.value)
        ),
        snapshot=snapshot,
        before=hub.messages(printer_id),
    )


@router.get(
    "/{printer_id}/messages",
    summary="List the last messages of a printer without what identifies it",
    dependencies=[Depends(_administered_printer)],
)
def printer_messages(
    printer_id: int, hub: PrinterHub = Depends(get_hub)
) -> PrinterMessages:
    return diagnostic_report.heard(hub.messages(printer_id))
