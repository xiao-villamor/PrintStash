"""Pooled ``httpx.AsyncClient``s, one per running event loop.

A single connection pool per loop, shared by the outbound HTTP on that loop
(Spoolman, single sign-on). An ``AsyncClient`` binds its transport to the
loop that first uses it, so the API's loop and the job loop each get their own;
sharing one across loops fails the moment the second loop touches it.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable

import httpx

LIMITS = httpx.Limits(max_connections=20, max_keepalive_connections=10)


class HttpClientPool:
    def __init__(self, build: Callable[[], httpx.AsyncClient]) -> None:
        self._build = build
        self._clients: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, httpx.AsyncClient
        ] = weakref.WeakKeyDictionary()
        # The client used outside any running loop (synchronous construction sites).
        self._loopless: httpx.AsyncClient | None = None

    def get(self) -> httpx.AsyncClient:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if self._loopless is None or self._loopless.is_closed:
                self._loopless = self._build()
            return self._loopless
        client = self._clients.get(loop)
        if client is None or client.is_closed:
            client = self._build()
            self._clients[loop] = client
        return client

    async def close(self) -> None:
        """Close the running loop's client (and the loop-less one, if any)."""
        client = self._clients.pop(asyncio.get_running_loop(), None)
        loopless, self._loopless = self._loopless, None
        for opened in (client, loopless):
            if opened is not None and not opened.is_closed:
                await opened.aclose()

    def forget(self) -> None:
        """Drop every cached client without touching loops that may be closed."""
        self._clients.clear()
        self._loopless = None


_shared = HttpClientPool(lambda: httpx.AsyncClient(limits=LIMITS))


def get_http_client() -> httpx.AsyncClient:
    return _shared.get()


async def close_http_client() -> None:
    await _shared.close()


def reset_for_tests() -> None:
    _shared.forget()
