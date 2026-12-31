"""Both Centauri generations answer one datagram, and nobody else is believed."""

from __future__ import annotations

import json
import time

import pytest

from printstash_core.printers.discovery import elegoo
from printstash_core.printers.discovery.elegoo import ElegooPorts
from printstash_core.printers.discovery.models import DiscoveryMethod, PrinterSighting
from printstash_core_testkit.mock_announcements import (
    UdpResponder,
    centauri_carbon,
    centauri_carbon_2,
)

SOURCE = "127.0.0.1"
PROBE = DiscoveryMethod.NETWORK_PROBE


def _cc1(**changes: object) -> bytes:
    data = {
        "Name": "Shelf",
        "MachineName": "Centauri Carbon",
        "MainboardIP": SOURCE,
        "MainboardID": "000000000001d354",
    }
    return json.dumps({"Id": "1", "Data": data | changes}).encode()


class TestElegooAnswer:
    def test_reads_the_first_generation(self):
        found = elegoo.elegoo_answer(_cc1(), SOURCE, method=PROBE)

        assert found is not None
        assert found.identity == "000000000001d354"
        assert (found.name, found.variant) == ("Shelf", "elegoo_centauri_carbon")

    @pytest.mark.parametrize(
        "datagram",
        [
            pytest.param(_cc1(MainboardIP="10.0.0.9"), id="other-address"),
            pytest.param(_cc1(MachineName="Saturn 4 Ultra"), id="resin-printer"),
            pytest.param(_cc1(MachineName=7), id="model-not-text"),
            pytest.param(_cc1(MainboardID="a b"), id="serial-with-space"),
            pytest.param(b'{"result": {"sn": "CC2000000000001"}}', id="no-model"),
            pytest.param(b'{"Data": [], "result": null}', id="wrong-types"),
            pytest.param(b'{"Id": "1"}', id="no-description"),
            pytest.param(b"M99999", id="echo"),
        ],
    )
    def test_ignores_anything_else(self, datagram):
        assert elegoo.elegoo_answer(datagram, SOURCE, method=PROBE) is None


class TestAskElegoo:
    @pytest.mark.asyncio
    async def test_finds_both_generations(self):
        found: list[PrinterSighting] = []
        with (
            UdpResponder(centauri_carbon) as first,
            UdpResponder(centauri_carbon_2) as second,
        ):
            await elegoo.ask_elegoo(
                found.append,
                [SOURCE],
                method=PROBE,
                seconds=0.4,
                ports=ElegooPorts(cc1=first.port, cc2=second.port),
            )

        assert {(printer.variant, printer.serial) for printer in found} == {
            ("elegoo_centauri_carbon", "000000000001d354"),
            ("elegoo_centauri_carbon_2", "CC2000000000001"),
        }
        assert first.questions == [b"M99999"]
        assert second.questions == [b'{"id":0,"method":7000}']

    @pytest.mark.asyncio
    async def test_believes_only_an_address_that_was_asked(self):
        found: list[PrinterSighting] = []
        with UdpResponder(centauri_carbon) as printer:
            relayed = elegoo.udp_socket

            def also_told() -> object:
                opened = relayed()
                opened.sendto(b"M99999", (SOURCE, printer.port))
                return opened

            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(elegoo, "udp_socket", also_told)
                await elegoo.ask_elegoo(found.append, [], method=PROBE, seconds=0.3)

        assert printer.questions == [b"M99999"]
        assert found == []

    @pytest.mark.asyncio
    async def test_takes_any_answer_to_a_broadcast(self):
        found: list[PrinterSighting] = []
        with UdpResponder(centauri_carbon) as printer:
            await elegoo.ask_elegoo(
                found.append,
                [SOURCE],
                method=DiscoveryMethod.NETWORK_PROBE,
                seconds=0.3,
                ports=ElegooPorts(cc1=printer.port, cc2=1),
                broadcast=True,
            )

        assert [item.serial for item in found] == ["000000000001d354"]

    @pytest.mark.asyncio
    async def test_reports_nothing_for_an_answer_that_is_no_printer(self):
        found: list[PrinterSighting] = []
        with UdpResponder(lambda _question: b"hello") as stranger:
            await elegoo.ask_elegoo(
                found.append,
                [SOURCE],
                method=PROBE,
                seconds=0.3,
                ports=ElegooPorts(cc1=stranger.port, cc2=1),
            )

        assert stranger.questions == [b"M99999"]
        assert found == []

    @pytest.mark.asyncio
    async def test_pauses_between_batches_of_questions(self, monkeypatch):
        monkeypatch.setattr(elegoo, "_PACE_SECONDS", 0.1)
        monkeypatch.setattr(elegoo, "_PACED_BATCH", 2)
        began = time.monotonic()

        await elegoo.ask_elegoo(
            lambda _found: None,
            [SOURCE] * 4,
            method=PROBE,
            seconds=0,
            ports=ElegooPorts(cc1=1, cc2=1),
        )

        assert time.monotonic() - began >= 0.2
