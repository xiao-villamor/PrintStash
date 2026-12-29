"""Try a printer's connection step by step, until a step names the reason.

An address that does not resolve fails every later check with a generic
transport error, so the steps stop where a later one says nothing more. A
printer that does not answer is then asked at its port alone, which tells a
printer that is off from one that refuses this kind of connection.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Protocol

from printstash_core.printers import ProviderError
from printstash_core.printers.bambu_device import DeveloperMode
from printstash_core.printers.dialing import dial_host_async

from app.db.models import Printer, PrinterProvider
from app.modules.printing.connection_problems import ConnectionProblem
from app.modules.printing.message_log import MessageLog
from app.modules.printing.printer_address import (
    check_printer_address,
    printer_hostname,
    printer_port,
)
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    status_from_reply,
)

CHECK_TIMEOUT_SECONDS = 5.0
_PORT_TIMEOUT_SECONDS = 3.0
_BAMBU_STATUS_PORT = 8883
_BAMBU_FILE_PORT = 990
_SILENT = frozenset({"provider_timeout", "provider_transport_error", "provider_error"})

Check = dict[str, object]


class ClientBuilder(Protocol):
    def __call__(self, printer: Printer) -> PrinterProviderClient: ...


async def _check(name: str, action: Callable[[], Awaitable[object]]) -> Check:
    timeout = CHECK_TIMEOUT_SECONDS
    try:
        await asyncio.wait_for(action(), timeout=timeout)
        return {"name": name, "ok": True}
    except TimeoutError:
        return {
            "name": name,
            "ok": False,
            "code": "provider_timeout",
            "detail": f"timed out after {timeout:.0f}s",
        }
    except ProviderError as exc:
        return {"name": name, "ok": False, "code": exc.code, "detail": exc.detail}


async def _dial(host: str, port: int) -> None:
    _, writer = await asyncio.open_connection(await dial_host_async(host), port)
    writer.close()


async def _require_open(host: str, port: int) -> None:
    try:
        await asyncio.wait_for(_dial(host, port), timeout=_PORT_TIMEOUT_SECONDS)
    except ConnectionRefusedError:
        code = ConnectionProblem.PORT_CLOSED
    except OSError:
        code = ConnectionProblem.UNREACHABLE
    else:
        return
    raise ProviderError(f"port {port}", code=code.value)


async def _require_file_port(host: str) -> None:
    try:
        await _require_open(host, _BAMBU_FILE_PORT)
    except ProviderError as exc:
        raise ProviderError(
            exc.detail, code=ConnectionProblem.FILE_PORT_CLOSED.value
        ) from None


async def _require_developer_mode(status: Mapping[str, object]) -> None:
    device = status.get("device")
    if isinstance(device, dict) and device.get("developer_mode") == DeveloperMode.OFF:
        code = ConnectionProblem.BAMBU_DEVELOPER_MODE_OFF.value
        raise ProviderError(code, code=code)


def _status_port(printer: Printer) -> int | None:
    if printer.provider is PrinterProvider.BAMBU_LAN:
        return _BAMBU_STATUS_PORT
    return printer_port(printer)


async def check_connection(printer: Printer, build: ClientBuilder) -> list[Check]:
    """What a new printer has to pass before it can be watched."""
    checks, _ = await _connect(printer, build)
    return checks


async def check_everything(
    printer: Printer, build: ClientBuilder, log: MessageLog | None = None
) -> list[Check]:
    """The connection, and then what printing from here needs besides it.

    ``log`` keeps what the printer said while it was being checked.
    """
    checks, status = await _connect(printer, build, log)
    if status is None or printer.provider is not PrinterProvider.BAMBU_LAN:
        return checks
    host = printer_hostname(printer)
    return [
        *checks,
        await _check("file_transfer", lambda: _require_file_port(host)),
        await _check("developer_mode", lambda: _require_developer_mode(status)),
    ]


async def _connect(
    printer: Printer, build: ClientBuilder, log: MessageLog | None = None
) -> tuple[list[Check], Mapping[str, object] | None]:
    try:
        client = build(printer)
    except ProviderError as exc:
        failed = {"ok": False, "code": exc.code, "detail": exc.detail}
        return [{"name": "configuration", **failed}], None
    hears_messages = log is not None and log.listen_to(client)
    address = await _check("address", lambda: check_printer_address(printer))
    checks: list[Check] = [{"name": "configuration", "ok": True}, address]
    if not address["ok"]:
        return checks, None
    replies: list[Mapping[str, object]] = []

    async def read_status() -> None:
        status = status_from_reply(await client.query_status()) or {}
        replies.append(status)
        if log is not None and not hears_messages:
            log.status(status)

    checks.append(await _check("provider_info", client.info))
    live = await _check("live_status", read_status)
    port = _status_port(printer)
    if not live["ok"] and live["code"] in _SILENT and port is not None:
        host = printer_hostname(printer)
        reachable = await _check("reachable", lambda: _require_open(host, port))
        checks.insert(2, reachable)
    return [*checks, live], replies[0] if replies else None
