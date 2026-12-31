"""A ``.local`` name yields a private IPv4 address of the machine that answers, or nothing."""

from __future__ import annotations

import socket
import time

import pytest
from zeroconf import DNSAddress, DNSIncoming, DNSOutgoing, DNSRecord

from printstash_core.printers.discovery.host_names import find_host, read_address
from printstash_core_testkit.mock_announcements import UdpResponder, dns_answers

IN, A, AAAA = 1, 1, 28
SOURCE = "192.168.1.60"


def address(name: str, host: str, kind: int = A) -> DNSRecord:
    family = socket.AF_INET if kind == A else socket.AF_INET6
    return DNSAddress(name, kind, IN, 120, socket.inet_pton(family, host))


def packet(*records: DNSRecord, flags: int = 0x8400) -> bytes:
    outgoing = DNSOutgoing(flags)
    for record in records:
        outgoing.add_answer_at_time(record, 0)
    (sent,) = outgoing.packets()
    return sent


def ask(responder: UdpResponder, name: str, *, seconds: float = 1.0) -> str | None:
    return find_host(
        name,
        seconds=seconds,
        interfaces=["127.0.0.1"],
        group=("127.0.0.1", responder.port),
    )


class TestReadAddress:
    def test_reads_the_address_of_the_name(self):
        answer = packet(address("MK4.local.", "192.168.1.50"))

        assert read_address(answer, SOURCE, "mk4.local") == "192.168.1.50"

    def test_prefers_the_network_the_machine_answered_from(self):
        answer = packet(
            address("mk4.local.", "172.17.0.1"), address("mk4.local.", SOURCE)
        )

        assert read_address(answer, SOURCE, "mk4.local") == SOURCE

    @pytest.mark.parametrize(
        "host", ["8.8.8.8", "127.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1"]
    )
    def test_refuses_an_address_outside_the_home_network(self, host):
        answer = packet(address("mk4.local.", host))

        assert read_address(answer, SOURCE, "mk4.local") is None

    def test_ignores_an_ipv6_address(self):
        answer = packet(address("mk4.local.", "fd00::5", AAAA))

        assert read_address(answer, SOURCE, "mk4.local") is None

    def test_ignores_another_name(self):
        answer = packet(address("nas.local.", "192.168.1.50"))

        assert read_address(answer, SOURCE, "mk4.local") is None

    def test_ignores_a_question(self):
        question = packet(address("mk4.local.", "192.168.1.50"), flags=0)

        assert read_address(question, SOURCE, "mk4.local") is None

    @pytest.mark.parametrize("damaged", [b"", b"\x00", b"\xff" * 40])
    def test_survives_damaged_packets(self, damaged):
        assert read_address(damaged, SOURCE, "mk4.local") is None


class TestFindHost:
    def test_asks_for_the_name_once_answered(self):
        records = [address("mk4.local.", "192.168.1.50")]
        with UdpResponder(lambda asked: dns_answers(asked, records)) as printer:
            assert ask(printer, "MK4.local.") == "192.168.1.50"

        (question,) = printer.questions
        assert [entry.name for entry in DNSIncoming(question).questions] == [
            "mk4.local."
        ]

    def test_asks_again_when_the_first_question_is_lost(self):
        records = [address("mk4.local.", "192.168.1.50")]
        heard: list[bytes] = []

        def second_time(asked: bytes) -> bytes | None:
            heard.append(asked)
            return dns_answers(asked, records) if len(heard) > 1 else None

        with UdpResponder(second_time) as printer:
            assert ask(printer, "mk4.local") == "192.168.1.50"

    def test_keeps_listening_after_an_answer_about_another_name(self):
        other = packet(address("nas.local.", "192.168.1.70"))
        records = [address("mk4.local.", "192.168.1.50")]
        heard: list[bytes] = []

        def other_first(asked: bytes) -> bytes | None:
            heard.append(asked)
            return other if len(heard) == 1 else dns_answers(asked, records)

        with UdpResponder(other_first) as printer:
            assert ask(printer, "mk4.local") == "192.168.1.50"

    def test_gives_up_in_time_when_nobody_listens(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reserved:
            reserved.bind(("127.0.0.1", 0))
            closed = reserved.getsockname()[1]

        found = find_host(
            "mk4.local",
            seconds=0.3,
            interfaces=["127.0.0.1"],
            group=("127.0.0.1", closed),
        )

        assert found is None

    def test_gives_up_in_time(self):
        with UdpResponder(lambda _asked: None) as printer:
            began = time.monotonic()
            found = ask(printer, "mk4.local", seconds=0.4)

        assert found is None
        assert time.monotonic() - began < 1.0

    @pytest.mark.parametrize(
        "name",
        ["mk4.lan", ".local", "local", "a b.local", f"{'a' * 64}.local", "ñ.local"],
    )
    def test_never_asks_for_anything_else(self, name):
        with UdpResponder(lambda _asked: None) as printer:
            assert ask(printer, name, seconds=0.1) is None

        assert printer.questions == []
