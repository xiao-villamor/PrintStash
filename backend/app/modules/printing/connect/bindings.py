"""A binding never silently changes machines, local policy or restored database epoch."""

from __future__ import annotations

import asyncio
from typing import Literal

from printstash_core.printers import Capability, ProviderCapabilities, ProviderError
from printstash_core.printers.catalog import PROVIDER_DEFINITIONS
from printstash_core.printers.models import ProviderId
from pydantic import ConfigDict, Field, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.models import LibraryRevision, Printer, PrinterProvider, PrinterStatus
from app.db.scopes import live
from app.modules.administration import audit
from app.modules.printing.connect import transport
from app.schemas.connect import (
    ConnectApproval,
    ConnectBind,
    ConnectInvite,
    ConnectPrinter,
    ConnectSite,
    ConnectSites,
    Device,
)


class Binding(ConnectBind):
    model_config = ConfigDict(extra="forbid", frozen=True)
    site: Device
    epoch: str = Field(min_length=1, max_length=32)
    policy: Literal["view", "upload", "start"]

    def target(self) -> dict[str, str]:
        return {
            "fingerprint": self.fingerprint,
            "printer": self.printer,
            "generation": self.generation,
        }

    def capabilities(self, printer: Printer) -> ProviderCapabilities:
        supported = {Capability.LIVE_STATUS}
        if (
            self.epoch == printer.edit_epoch
            and settings.connect_dir
            and printer.status != PrinterStatus.OFFLINE
            and printer.last_error
            not in {"connect_stale", "connect_denied", "connect_binding_changed"}
        ):
            if self.policy != "view":
                supported.add(Capability.UPLOAD)
            if self.policy == "start":
                supported.add(Capability.START)
        native = PROVIDER_DEFINITIONS[ProviderId(printer.provider)].capabilities
        return ProviderCapabilities(
            supported=frozenset(supported) & native.supported,
            accepted_print_formats=native.accepted_print_formats,
            support_level="beta",
            requires_ready_before_send=True,
        )


def binding_for(printer: Printer) -> Binding:
    if printer.connect_binding is None:
        raise ValueError("connect_binding_required")
    try:
        return Binding.model_validate_json(printer.connect_binding)
    except ValidationError:
        raise transport.failure("connect_invalid") from None


def _error(exc: ProviderError) -> OperationError:
    return OperationError(
        exc.code,
        kind=ErrorKind.CONFLICT
        if exc.code
        in {
            "connect_conflict",
            "connect_stale",
            "connect_busy",
            "connect_denied",
        }
        else ErrorKind.UNAVAILABLE,
    )


async def _site(site: str) -> ConnectSite:
    try:
        data = await transport.call(site, "site")
        return ConnectSite.model_validate({**data, "id": site})
    except ValidationError:
        raise transport.failure("connect_invalid_response") from None


async def sites(session: Session) -> ConnectSites:
    if not settings.connect_dir:
        return ConnectSites(enabled=False, sites=[])
    try:
        names = transport.discover()
    except ProviderError as exc:
        raise _error(exc) from exc
    # Bindings are immutable. Resolve them in one read, without per-printer
    # credential lookup or a transaction held open for each socket.
    bound = {}
    for pk, encoded, epoch in session.exec(
        select(Printer.id, Printer.connect_binding, Printer.edit_epoch).where(
            live(Printer), col(Printer.connect_binding).is_not(None)
        )
    ):
        if encoded:
            binding = Binding.model_validate_json(encoded)
            if binding.epoch == epoch:
                bound[
                    (
                        binding.site,
                        binding.fingerprint,
                        binding.printer,
                        binding.generation,
                    )
                ] = pk

    session.rollback()

    async def read(name: str) -> ConnectSite:
        try:
            site = await _site(name)
        except ProviderError:
            return ConnectSite(id=name, state="offline", fingerprint=None, printers=[])
        for row in site.printers:
            row.printer_id = bound.get((name, site.fingerprint, row.id, row.generation))
        return site

    found = await asyncio.gather(*(read(name) for name in names))
    return ConnectSites(enabled=True, sites=list(found))


async def invite(session: Session, site: str) -> ConnectInvite:
    try:
        result = ConnectInvite.model_validate(await transport.call(site, "invite"))
    except ValidationError:
        raise OperationError(
            "connect_invalid_response", kind=ErrorKind.UPSTREAM
        ) from None
    except ProviderError as exc:
        raise _error(exc) from exc
    audit.record(
        session,
        action="connect.invite",
        resource_type="connect_site",
        diff={"site": site},
    )
    return result


async def grant(
    session: Session,
    site: str,
    op: Literal["approve", "revoke"],
    approval: ConnectApproval,
) -> list[int]:
    try:
        await transport.call(site, op, fingerprint=approval.fingerprint)
    except ProviderError as exc:
        raise _error(exc) from exc
    affected: list[int] = []
    if op == "revoke":
        for printer in session.exec(
            select(Printer).where(
                live(Printer), col(Printer.connect_binding).is_not(None)
            )
        ):
            binding = binding_for(printer)
            if binding.site == site and binding.fingerprint == approval.fingerprint:
                printer.status = PrinterStatus.OFFLINE
                printer.last_error = "connect_denied"
                session.add(printer)
                assert printer.id is not None
                affected.append(printer.id)
    audit.record(
        session,
        action=f"connect.{op}",
        resource_type="connect_site",
        diff={"site": site, "fingerprint": approval.fingerprint},
    )
    return affected


def _binding(
    request: ConnectBind, site: str, epoch: str, row: ConnectPrinter
) -> Binding:
    return Binding(
        **request.model_dump(),
        site=site,
        epoch=epoch,
        policy="start" if row.start else "upload" if row.upload else "view",
    )


async def bind(session: Session, site: str, request: ConnectBind) -> Printer:
    try:
        info = await _site(site)
    except ProviderError as exc:
        raise _error(exc) from exc
    device = next((p for p in info.printers if p.id == request.printer), None)
    if (
        info.state != "online"
        or info.fingerprint != request.fingerprint
        or device is None
        or device.generation != request.generation
    ):
        raise OperationError("connect_binding_changed", kind=ErrorKind.CONFLICT)
    epoch = session.exec(
        select(LibraryRevision.epoch).where(LibraryRevision.id == 1)
    ).one()
    binding = _binding(request, site, epoch, device)
    printer = Printer(
        name=device.name,
        provider=PrinterProvider(device.provider),
        connect_binding=binding.model_dump_json(),
    )
    session.add(printer)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise OperationError("connect_conflict", kind=ErrorKind.CONFLICT) from None
    session.refresh(printer)
    return printer


async def resolve_operation(
    session: Session,
    printer: Printer,
    operation: str,
    *,
    decision: Literal["printed", "did_not_print"],
    superuser: bool,
) -> None:
    """Apply a confirmed decision without ever replaying a start.

    The agent's per-printer ledger survives local configuration changes.
    Only resolution can use a newer generation for that same device. Never
    send a previous site's operation to a replacement agent.
    """
    binding = binding_for(printer)
    device = None
    if binding.epoch == printer.edit_epoch:
        info = await _site(binding.site)
        if info.state == "offline":
            raise transport.failure("connect_offline")
        if info.state == "online" and info.fingerprint == binding.fingerprint:
            device = next((p for p in info.printers if p.id == binding.printer), None)
    if device is None or device.generation != binding.generation:
        if not superuser:
            raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    if device is not None:
        await transport.call(
            binding.site,
            "resolve",
            fingerprint=binding.fingerprint,
            printer=binding.printer,
            generation=device.generation,
            operation=operation,
        )
    audit.record(
        session,
        action="connect.resolve" if device else "connect.retire",
        resource_type="printers",
        resource_id=printer.id,
        diff={
            "site": binding.site,
            **binding.target(),
            "operation": operation,
            "decision": decision,
            "current_generation": device.generation if device else None,
        },
    )
