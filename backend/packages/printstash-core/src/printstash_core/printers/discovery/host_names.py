"""Ask the local network which machine carries a ``.local`` name."""

# pyright: reportPrivateImportUsage=false

from __future__ import annotations

import re
import selectors
import socket
import time
from collections.abc import Sequence
from contextlib import ExitStack, suppress

from zeroconf import DNSAddress, DNSIncoming, DNSOutgoing, DNSQuestion

from .datagrams import MAX_DATAGRAM, udp_socket
from .mdns import MDNS_GROUP, multicast_through
from .models import ipv4
from .ranges import is_private_host

_QUERY, _IN, _A = 0x0000, 1, 1
_ASK_AT = (0.0, 0.25, 0.75)
_NAME = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)+local", re.IGNORECASE
)


def read_address(packet: bytes, source: str, name: str) -> str | None:
    """Return the private IPv4 address one answer gives for ``name``.

    A machine with several networks lists them all. The one it answered from is known
    to reach it.
    """
    incoming = DNSIncoming(packet)
    if not incoming.valid or not incoming.is_response():
        return None
    given = [
        host
        for record in incoming.answers()
        if isinstance(record, DNSAddress)
        and record.type == _A
        and record.name.lower().rstrip(".") == name
        and (host := ipv4(socket.inet_ntoa(record.address))) is not None
        and is_private_host(host)
    ]
    return source if source in given else next(iter(given), None)


def find_host(
    name: str,
    *,
    seconds: float,
    interfaces: Sequence[str],
    group: tuple[str, int] = MDNS_GROUP,
) -> str | None:
    """Block for at most ``seconds`` until a machine answers to ``name``."""
    wanted = name.lower().rstrip(".")
    if _NAME.fullmatch(wanted) is None:
        return None
    outgoing = DNSOutgoing(_QUERY)
    outgoing.add_question(DNSQuestion(f"{wanted}.", _A, _IN))
    (question,) = outgoing.packets()

    with ExitStack() as stack:
        selector = stack.enter_context(selectors.DefaultSelector())
        askers = []
        for interface in interfaces:
            asker = stack.enter_context(udp_socket(address=interface))
            multicast_through(asker, interface)
            selector.register(asker, selectors.EVENT_READ, asker)
            askers.append(asker)
        began = time.monotonic()
        ask_at = [moment for moment in _ASK_AT if moment < seconds]
        for until in (*ask_at[1:], seconds):
            for asker in askers:
                with suppress(OSError):
                    asker.sendto(question, group)
            while (left := began + until - time.monotonic()) > 0:
                for key, _ in selector.select(left):
                    try:
                        packet, (source, _port) = key.data.recvfrom(MAX_DATAGRAM)
                    except OSError:
                        continue
                    found = read_address(packet, source, wanted)
                    if found is not None:
                        return found
    return None
