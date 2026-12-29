"""One UDP endpoint whose packets reach a plain function."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

MAX_DATAGRAM = 9000

Receive = Callable[[bytes, str], None]


class _Endpoint(asyncio.DatagramProtocol):
    def __init__(self, receive: Receive) -> None:
        self._receive = receive

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) <= MAX_DATAGRAM:
            self._receive(data, addr[0])

    def error_received(self, exc: Exception) -> None:
        """A host that refuses a datagram is a host without that printer."""


def udp_socket(*, address: str = "0.0.0.0", port: int = 0) -> socket.socket:  # noqa: S104
    """Bind an IPv4 UDP socket that shares its port with other listeners."""
    opened = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        opened.setblocking(False)
        opened.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        opened.bind((address, port))
    except OSError:
        opened.close()
        raise
    return opened


@asynccontextmanager
async def datagrams(
    opened: socket.socket, receive: Receive
) -> AsyncGenerator[asyncio.DatagramTransport]:
    """Deliver every packet of ``opened`` to ``receive`` until the block ends."""
    loop = asyncio.get_running_loop()
    try:
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Endpoint(receive), sock=opened
        )
    except BaseException:
        opened.close()
        raise
    try:
        yield transport
    finally:
        transport.close()
