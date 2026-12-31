"""Open the connections of every printer client.

A name ending in ``.local`` is answered by the machine that carries it, over multicast,
which most system resolvers do not ask. The process says how to find one with
``use_local_names``. Every client dials through this module, so all of them reach such a
printer the same way and none has to know how.

Only the address dialled changes. The URL keeps the name, and with it the ``Host`` header
and the certificate check. A name nobody answers for goes to the system resolver, like
every other host.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import httpx
import websockets
from httpcore import AsyncNetworkBackend, AsyncNetworkStream

LocalNameLookup = Callable[[str], str | None]
_Connect = Callable[..., AbstractAsyncContextManager[Any]]


def _nowhere(_name: str) -> None:
    return None


_lookup: LocalNameLookup = _nowhere


def use_local_names(lookup: LocalNameLookup | None) -> None:
    """Find ``.local`` names with ``lookup``, or leave them to the system with ``None``.

    ``lookup`` is called from any thread, may block for a bounded time and returns an
    IPv4 address or ``None``.
    """
    global _lookup
    _lookup = _nowhere if lookup is None else lookup


def is_local_name(host: str) -> bool:
    return host.lower().rstrip(".").endswith(".local")


def dial_host(host: str) -> str:
    """The host to dial for ``host``. Blocks; see ``dial_host_async``."""
    if not is_local_name(host):
        return host
    return _lookup(host) or host


async def dial_host_async(host: str) -> str:
    if not is_local_name(host):
        return host
    return await asyncio.to_thread(dial_host, host)


class _DialingBackend(AsyncNetworkBackend):
    def __init__(self, backend: AsyncNetworkBackend) -> None:
        self._backend = backend

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> AsyncNetworkStream:
        return await self._backend.connect_tcp(
            await dial_host_async(host),
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> AsyncNetworkStream:
        return await self._backend.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def _dialing(transport: httpx.AsyncHTTPTransport) -> httpx.AsyncHTTPTransport:
    pool: Any = transport._pool  # pyright: ignore[reportPrivateUsage]
    pool._network_backend = _DialingBackend(pool._network_backend)
    return transport


def http_transport(**options: Any) -> httpx.AsyncHTTPTransport:
    return _dialing(httpx.AsyncHTTPTransport(**options))


def http_client(**options: Any) -> httpx.AsyncClient:
    """Build a client for a printer. A transport passed in is used as it is."""
    client = httpx.AsyncClient(**options)
    transport = client._transport  # pyright: ignore[reportPrivateUsage]
    if options.get("transport") is None and isinstance(
        transport, httpx.AsyncHTTPTransport
    ):
        _dialing(transport)
    return client


@asynccontextmanager
async def printer_websocket(
    url: str, *, connect: _Connect | None = None, **options: Any
) -> AsyncGenerator[Any]:
    """Open ``url`` with ``connect``, at the address its host was found at."""
    connect = connect or websockets.connect
    host = urlsplit(url).hostname
    if host is not None and (found := await dial_host_async(host)) != host:
        options["host"] = found
        if "proxy" in inspect.signature(connect).parameters:
            options["proxy"] = None
    async with connect(url, **options) as socket:
        yield socket
