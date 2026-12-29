"""A service is reported at the address that answered, whatever the answer claims."""

from __future__ import annotations

import random
import socket

import pytest
from zeroconf import (
    DNSAddress,
    DNSOutgoing,
    DNSPointer,
    DNSRecord,
    DNSService,
    DNSText,
)

from printstash_core.printers.discovery import mdns
from printstash_core.printers.discovery.models import PrinterSighting
from printstash_core.printers.models import ProviderId
from printstash_core_testkit.mock_announcements import UdpResponder, dns_answers

SOURCE = "127.0.0.1"
OCTOPRINT = "_octoprint._tcp.local."
MOONRAKER = "_moonraker._tcp.local."
IN = 1


def text(**fields: str) -> bytes:
    pairs = [f"{name}={value}".encode() for name, value in fields.items()]
    return b"".join(bytes([len(pair)]) + pair for pair in pairs)


def service(
    kind: str, name: str, port: int, txt: bytes, host: str = "pi.local."
) -> list[DNSRecord]:
    full = f"{name}.{kind}"
    return [
        DNSPointer(kind, 12, IN, 120, full),
        DNSService(full, 33, IN, 120, 0, 0, port, host),
        DNSText(full, 16, IN, 120, txt),
        DNSAddress(host, 1, IN, 120, socket.inet_aton("203.0.113.9")),
    ]


def packet(records: list[DNSRecord], flags: int = 0x8400) -> bytes:
    outgoing = DNSOutgoing(flags)
    for record in records:
        outgoing.add_answer_at_time(record, 0)
    (sent,) = outgoing.packets()
    return sent


class TestServiceAnswers:
    def test_reads_an_octoprint_with_a_base_path(self):
        answer = packet(service(OCTOPRINT, "OctoPrint pi", 80, text(path="/octo/")))

        (found,) = mdns.ServiceAnswers().read(answer, SOURCE)

        assert found.provider_id is ProviderId.OCTOPRINT
        assert found.address == "http://127.0.0.1/octo"
        assert found.name == "OctoPrint pi"

    def test_reads_a_moonraker(self):
        answer = packet(service(MOONRAKER, "voron", 7125, text(route_prefix="")))

        (found,) = mdns.ServiceAnswers().read(answer, SOURCE)

        assert (found.identity, found.address) == (
            "127.0.0.1:7125",
            "http://127.0.0.1:7125",
        )

    def test_waits_for_a_description_sent_later(self):
        pointer, *rest = service(MOONRAKER, "voron", 7125, text(uuid="x"))
        answers = mdns.ServiceAnswers()

        assert answers.read(packet([pointer]), SOURCE) == []
        assert answers.unanswered() == ["voron._moonraker._tcp.local."]
        assert len(answers.read(packet(rest), SOURCE)) == 1
        assert answers.unanswered() == []

    @pytest.mark.parametrize(
        "path",
        [
            pytest.param("/../admin", id="parent"),
            pytest.param("/a//b", id="empty-segment"),
            pytest.param("/@evil.example/", id="userinfo"),
            pytest.param("/a?next=b", id="query"),
            pytest.param("/" + "a" * 200, id="over-max"),
        ],
    )
    def test_ignores_a_service_with_a_hostile_path(self, path):
        answer = packet(service(OCTOPRINT, "pi", 80, text(path=path)))

        assert mdns.ServiceAnswers().read(answer, SOURCE) == []

    @pytest.mark.parametrize(
        "records",
        [
            pytest.param(service("_ipp._tcp.local.", "Office", 631, b""), id="paper"),
            pytest.param(
                [
                    DNSPointer(OCTOPRINT, 12, IN, 120, "nas._smb._tcp.local."),
                    DNSService("nas._smb._tcp.local.", 33, IN, 120, 0, 0, 445, "n."),
                    DNSText("nas._smb._tcp.local.", 16, IN, 120, b""),
                ],
                id="pointer-to-another-kind",
            ),
            pytest.param(service(OCTOPRINT, "pi", 0, text(path="/")), id="port-zero"),
        ],
    )
    def test_ignores_other_services(self, records):
        assert mdns.ServiceAnswers().read(packet(records), SOURCE) == []

    def test_ignores_a_question(self):
        asked = packet(service(OCTOPRINT, "pi", 80, text(path="/")), flags=0)

        assert mdns.ServiceAnswers().read(asked, SOURCE) == []

    def test_survives_damaged_packets(self):
        whole = packet(service(OCTOPRINT, "pi", 80, text(path="/")))
        noise = random.Random(7)
        answers = mdns.ServiceAnswers()

        for _ in range(500):
            damaged = bytearray(whole)
            for _ in range(4):
                damaged[noise.randrange(len(damaged))] = noise.randrange(256)
            for found in answers.read(bytes(damaged[: noise.randrange(300)]), SOURCE):
                assert found.host == SOURCE

    def test_remembers_a_bounded_number_of_services(self):
        answers = mdns.ServiceAnswers()

        for number in range(300):
            name = f"pi{number}.{OCTOPRINT}"
            answers.read(packet([DNSPointer(OCTOPRINT, 12, IN, 120, name)]), SOURCE)

        assert len(answers.unanswered()) == 256


class TestBrowseMdns:
    @pytest.mark.asyncio
    async def test_reports_a_responder_that_describes_itself_when_asked(self):
        records = service(OCTOPRINT, "OctoPrint pi", 80, text(path="/"))
        found: list[PrinterSighting] = []

        with UdpResponder(lambda asked: dns_answers(asked, records)) as responder:
            await mdns.browse_mdns(
                found.append,
                seconds=1.3,
                interfaces=[SOURCE],
                group=(SOURCE, responder.port),
            )

        assert {printer.address for printer in found} == {"http://127.0.0.1"}


class TestResolveLocalName:
    @pytest.mark.asyncio
    async def test_returns_the_answered_address(self):
        records: list[DNSRecord] = [
            DNSAddress("mk4.local.", 1, IN, 120, socket.inet_aton("192.168.1.40"))
        ]

        with UdpResponder(lambda asked: dns_answers(asked, records)) as responder:
            found = await mdns.resolve_local_name(
                "MK4.local",
                seconds=1,
                interfaces=[SOURCE],
                group=(SOURCE, responder.port),
            )

        assert found == "192.168.1.40"

    @pytest.mark.asyncio
    async def test_gives_up_on_a_silent_name(self):
        with UdpResponder(lambda _: None) as responder:
            found = await mdns.resolve_local_name(
                "gone.local",
                seconds=0.2,
                interfaces=[SOURCE],
                group=(SOURCE, responder.port),
            )

        assert found is None
