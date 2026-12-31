"""Printers that announce themselves or answer a question over loopback UDP.

The packets follow the shapes in docs/provider-support.md with synthetic names, serial
numbers and addresses.
"""

# pyright: reportPrivateImportUsage=false

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from zeroconf import (
    DNSIncoming,
    DNSOutgoing,
    DNSPointer,
    DNSRecord,
    DNSService,
    DNSText,
)

_RESPONSE = 0x8400
_PTR, _TXT, _SRV, _IN, _TTL = 12, 16, 33, 1, 120
_SHORT_TTL = 10

Reply = Callable[[bytes], bytes | None]


def bambu_notify(
    *,
    location: str = "127.0.0.1",
    serial: str = "01P00A000000001",
    model: str = "C12",
    name: str = "Workshop P1S",
    device: str = "urn:bambulab-com:device:3dprinter:1",
) -> bytes:
    """One Bambu Lab announcement."""
    return (
        "NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
        "Server: UPnP/1.0\r\n"
        f"Location: {location}\r\nNT: {device}\r\nUSN: {serial}\r\n"
        "Cache-Control: max-age=1800\r\n"
        f"DevModel.bambu.com: {model}\r\nDevName.bambu.com: {name}\r\n"
        "DevSignal.bambu.com: -44\r\nDevConnect.bambu.com: lan\r\n"
        "DevBind.bambu.com: free\r\nDevseclink.bambu.com: secure\r\n"
        "DevVersion.bambu.com: 01.08.02.00\r\n\r\n"
    ).encode()


def centauri_carbon(question: bytes) -> bytes | None:
    """The first Centauri Carbon's answer to ``M99999``."""
    if question != b"M99999":
        return None
    return json.dumps(
        {
            "Id": "979d4C788A4a78bC777A870F1A02867A",
            "Data": {
                "Name": "Centauri Carbon",
                "MachineName": "Centauri Carbon",
                "BrandName": "ELEGOO",
                "MainboardIP": "127.0.0.1",
                "MainboardID": "000000000001d354",
                "ProtocolVersion": "V3.0.0",
                "FirmwareVersion": "V1.1.40",
            },
        }
    ).encode()


def centauri_carbon_2(question: bytes) -> bytes | None:
    """The Centauri Carbon 2's answer to method 7000."""
    if json.loads(question) != {"id": 0, "method": 7000}:
        return None
    return json.dumps(
        {
            "id": 0,
            "result": {
                "host_name": "Shelf CC2",
                "machine_model": "Centauri Carbon 2",
                "sn": "CC2000000000001",
                "token_status": 1,
                "lan_status": 1,
            },
        }
    ).encode()


def prusalink_on_a_pi(hostname: str = "shelf-pi") -> list[DNSRecord]:
    """PrusaLink's three services on a Raspberry Pi, one of them for old slicers."""
    records: list[DNSRecord] = []
    for service in ("prusalink", "http", "octoprint"):
        kind = f"_{service}._tcp.local."
        name = f"PrusaLink at {hostname}.{kind}"
        records += [
            DNSPointer(kind, _PTR, _IN, _TTL, name),
            DNSService(name, _SRV, _IN, _TTL, 0, 0, 80, f"{hostname}.local."),
            DNSText(name, _TXT, _IN, _TTL, b"\x06path=/"),
        ]
    return records


def prusa_printer(hostname: str = "shelf-mk4") -> Reply:
    """A Prusa printer whose own firmware runs PrusaLink.

    Its responder drops a question from an ordinary port unless it comes alone in the
    packet, answers only what was asked, and describes the service with no fields.
    """
    kind = "_prusalink._tcp.local."
    name = f"{hostname}.{kind}"
    records: list[DNSRecord] = [
        DNSPointer(kind, _PTR, _IN, _SHORT_TTL, name),
        DNSService(name, _SRV, _IN, _SHORT_TTL, 0, 0, 80, f"{hostname}.local."),
        DNSText(name, _TXT, _IN, _SHORT_TTL, b""),
    ]

    def reply(question: bytes) -> bytes | None:
        if len(DNSIncoming(question).questions) != 1:
            return None
        return dns_answers(question, records)

    return reply


def prusa_connect_server(hostname: str = "shelf-server") -> list[DNSRecord]:
    """A Prusa Connect that a person hosts, which shares the service of a printer."""
    kind = "_prusalink._tcp.local."
    name = f"Prusa Connect.{kind}"
    return [
        DNSPointer(kind, _PTR, _IN, _TTL, name),
        DNSService(name, _SRV, _IN, _TTL, 0, 0, 8080, f"{hostname}.local."),
        DNSText(name, _TXT, _IN, _TTL, b"\x06path=/\x0dversion=1.0.0\x06api=v1"),
    ]


def dns_answers(question: bytes, records: list[DNSRecord]) -> bytes | None:
    """Answer the records asked for, the way a responder answers a one-shot query."""
    wanted = {
        (entry.name.lower(), entry.type) for entry in DNSIncoming(question).questions
    }
    given = [
        record for record in records if (record.name.lower(), record.type) in wanted
    ]
    if not given:
        return None
    outgoing = DNSOutgoing(_RESPONSE)
    for record in given:
        outgoing.add_answer_at_time(record, 0)
    (packet,) = outgoing.packets()
    return packet


@dataclass
class UdpResponder:
    """A machine on loopback that answers datagrams with ``reply``."""

    reply: Reply
    questions: list[bytes] = field(default_factory=list)

    def __enter__(self) -> UdpResponder:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.settimeout(0.1)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    @property
    def port(self) -> int:
        return self._socket.getsockname()[1]

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                question, sender = self._socket.recvfrom(9000)
            except TimeoutError:
                continue
            self.questions.append(question)
            answer = self.reply(question)
            if answer is not None:
                self._socket.sendto(answer, sender)

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._socket.close()
