"""A search listens on one UDP socket and always gives it back.

A leaked socket would keep the announcement port taken until PrintStash restarts.
"""

from __future__ import annotations

import asyncio
import socket

import pytest

from printstash_core.printers.discovery import datagrams

LOOPBACK = "127.0.0.1"


class TestUdpSocket:
    def test_fails_on_an_address_this_machine_does_not_have(self):
        with pytest.raises(OSError):
            datagrams.udp_socket(address="192.0.2.1")


class TestDatagrams:
    @pytest.mark.asyncio
    async def test_drops_a_packet_over_the_limit(self):
        heard: asyncio.Queue[tuple[bytes, str]] = asyncio.Queue()
        opened = datagrams.udp_socket(address=LOOPBACK)

        async with datagrams.datagrams(
            opened, lambda data, source: heard.put_nowait((data, source))
        ):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                port = opened.getsockname()[1]
                sender.sendto(b"x" * (datagrams.MAX_DATAGRAM + 1), (LOOPBACK, port))
                sender.sendto(b"small", (LOOPBACK, port))
            async with asyncio.timeout(2):
                first = await heard.get()
        await asyncio.sleep(0)

        assert first == (b"small", LOOPBACK)
        assert opened.fileno() == -1

    @pytest.mark.asyncio
    async def test_closes_the_socket_when_it_cannot_listen(self):
        opened = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

        with pytest.raises(ValueError):
            async with datagrams.datagrams(opened, lambda _data, _source: None):
                raise AssertionError("nothing can be heard on this socket")

        assert opened.fileno() == -1
