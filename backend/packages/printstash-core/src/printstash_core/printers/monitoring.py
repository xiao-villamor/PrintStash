"""Common status contract for devices without dispatch or control support."""

from __future__ import annotations

import asyncio
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Never
from urllib.parse import urlsplit

import httpx

from ..networking.http_address import require_http_address
from .contracts import SnapshotCallback
from .dialing import http_transport
from .models import (
    Capability,
    PrinterConfig,
    PrinterSnapshot,
    ProviderCapabilities,
    ProviderError,
)

MONITORING_CAPABILITIES = ProviderCapabilities(frozenset({Capability.LIVE_STATUS}))


class _BorrowedTransport(httpx.AsyncBaseTransport):
    """Leave a caller-owned connection pool open when an individual poll ends."""

    def __init__(self, transport: httpx.AsyncBaseTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._transport.handle_async_request(request)


def poll_transport(
    transport: httpx.AsyncBaseTransport | None,
) -> httpx.AsyncBaseTransport:
    if transport is not None:
        return _BorrowedTransport(transport)
    return http_transport(trust_env=False)


def _valid_host(host: bytes) -> bool:
    if b":" in host:
        return True
    name = host.removesuffix(b".")
    return len(name) <= 253 and all(
        re.fullmatch(rb"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in name.split(b".")
    )


def monitor_address(value: str, provider: str) -> httpx.URL:
    url = value
    try:
        require_http_address(url)
        address = httpx.URL(url)
        parts = urlsplit(url)
        if (
            address.scheme in {"http", "https"}
            and _valid_host(address.raw_host)
            and parts.hostname == address.host
            and parts.port != 0
            and not parts.netloc.endswith(":")
            and parts.path in ("", "/")
            and all(
                c.isprintable() and not c.isspace() and c not in "@\\?#%" for c in url
            )
        ):
            return address
    except httpx.InvalidURL, ValueError:
        pass
    raise ValueError(f"{provider}_url_invalid")


def _unsupported() -> Never:
    raise ProviderError(
        "operation_not_supported_for_provider",
        code="operation_not_supported_for_provider",
    )


class MonitoringClient(ABC):
    capabilities = MONITORING_CAPABILITIES
    config: PrinterConfig

    def _require_config[Config: PrinterConfig](self, kind: type[Config]) -> Config:
        config = self.config
        if not isinstance(config, kind):
            raise ProviderError(
                "provider_config_mismatch", code="provider_config_mismatch"
            )
        return config

    async def info(self) -> dict[str, Any]:
        status = (await self.query_status())["result"]["status"]
        return {
            "result": {
                "provider": self.config.provider_id.value,
                "state": status["print_stats"]["state"],
            }
        }

    @abstractmethod
    async def query_status(self) -> dict[str, Any]: ...

    @abstractmethod
    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None: ...

    async def query_snapshot(self) -> PrinterSnapshot:
        return PrinterSnapshot.from_legacy_payload(await self.query_status())

    async def model_code(self) -> str | None:
        """Take a live reading and return the model the printer reported.

        ``None`` means the printer answered without naming its model.
        """
        await self.query_status()
        return None

    async def server_info(self) -> Never:
        _unsupported()

    async def server_config(self) -> Never:
        _unsupported()

    async def printer_config(self) -> Never:
        _unsupported()

    async def list_files(self) -> Never:
        _unsupported()

    async def upload(self, local_path: Path, remote_filename: str) -> Never:
        _unsupported()

    async def delete_file(self, remote_filename: str) -> Never:
        _unsupported()

    async def start(self, remote_filename: str) -> Never:
        _unsupported()

    async def pause(self) -> Never:
        _unsupported()

    async def resume(self) -> Never:
        _unsupported()

    async def cancel(self) -> Never:
        _unsupported()

    async def run_gcode(self, script: str) -> Never:
        _unsupported()

    async def emergency_stop(self) -> Never:
        _unsupported()

    async def subscribe_snapshots(
        self,
        on_snapshot: SnapshotCallback,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        async def convert(status: dict[str, Any]) -> None:
            await on_snapshot(PrinterSnapshot.from_legacy_payload(status))

        await self.subscribe_status(convert, stop_event=stop_event)


class PollingMonitor(MonitoringClient):
    @abstractmethod
    async def _status(self) -> dict[str, Any]: ...

    async def query_status(self) -> dict[str, Any]:
        return {"result": {"status": await self._status()}}

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        while stop_event is None or not stop_event.is_set():
            await on_status(await self._status())
            if stop_event is None:
                await asyncio.sleep(2.0)
                return
            if stop_event.is_set():
                return
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=2.0)
            except TimeoutError:
                continue
            return
