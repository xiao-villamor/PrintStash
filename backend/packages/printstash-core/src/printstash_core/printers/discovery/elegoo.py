"""Ask Elegoo Centauri printers to describe themselves.

Both generations answer a one-packet question, by broadcast on a local network or sent
straight to one address, which also works from behind a container's bridge. Port 3030 is
never opened: the Centauri Carbon stops answering it after a few abandoned connections.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterable
from dataclasses import dataclass

from ..models import ProviderId
from .datagrams import datagrams, udp_socket
from .models import (
    DiscoveryMethod,
    PrinterSighting,
    Report,
    ipv4,
    json_object,
    label,
    serial_number,
)

CC1_PORT = 3000
CC2_PORT = 52700
CC1_QUESTION = b"M99999"
CC2_QUESTION = b'{"id":0,"method":7000}'
_CC1_CONTROL_PORT = 3030
_CC2_CONTROL_PORT = 1883
_PACED_BATCH = 32
_PACE_SECONDS = 0.02


@dataclass(frozen=True)
class ElegooPorts:
    """Where each generation listens for the question."""

    cc1: int = CC1_PORT
    cc2: int = CC2_PORT


DEFAULT_PORTS = ElegooPorts()


def _sighting(
    method: DiscoveryMethod,
    source: str,
    *,
    port: int,
    serial: object,
    name: object,
    model: str | None,
    variant: str,
) -> PrinterSighting | None:
    host = ipv4(source)
    identity = serial_number(serial)
    if host is None or identity is None or model is None:
        return None
    if "centauri" not in model.lower():
        return None
    return PrinterSighting(
        provider_id=ProviderId.ELEGOO_CENTAURI,
        method=method,
        identity=identity,
        host=host,
        port=port,
        address=host,
        name=label(name),
        model=model,
        serial=identity,
        variant=variant,
    )


def elegoo_answer(
    datagram: bytes, source: str, *, method: DiscoveryMethod
) -> PrinterSighting | None:
    """Read an answer of either generation. Elegoo's resin printers are not ours."""
    document = json_object(datagram)
    if document is None:
        return None
    data, result = document.get("Data"), document.get("result")
    if isinstance(data, dict):
        announced = data.get("MainboardIP")
        if announced is not None and announced != source:
            return None
        return _sighting(
            method,
            source,
            port=_CC1_CONTROL_PORT,
            serial=data.get("MainboardID"),
            name=data.get("Name"),
            model=label(data.get("MachineName")),
            variant="elegoo_centauri_carbon",
        )
    if isinstance(result, dict):
        return _sighting(
            method,
            source,
            port=_CC2_CONTROL_PORT,
            serial=result.get("sn"),
            name=result.get("host_name"),
            model=label(result.get("machine_model")),
            variant="elegoo_centauri_carbon_2",
        )
    return None


async def ask_elegoo(
    report: Report,
    destinations: Iterable[str],
    *,
    method: DiscoveryMethod,
    seconds: float,
    ports: ElegooPorts = DEFAULT_PORTS,
    broadcast: bool = False,
) -> None:
    """Send the two questions to every destination and wait for answers.

    A unicast question accepts an answer only from an address that was asked.
    """
    asked: set[str] = set()

    def receive(data: bytes, source: str) -> None:
        if not broadcast and source not in asked:
            return
        sighting = elegoo_answer(data, source, method=method)
        if sighting is not None:
            report(sighting)

    opened = udp_socket()
    if broadcast:
        opened.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    async with datagrams(opened, receive) as transport:
        for count, destination in enumerate(destinations, start=1):
            asked.add(destination)
            transport.sendto(CC1_QUESTION, (destination, ports.cc1))
            transport.sendto(CC2_QUESTION, (destination, ports.cc2))
            if count % _PACED_BATCH == 0:
                await asyncio.sleep(_PACE_SECONDS)
        await asyncio.sleep(seconds)
