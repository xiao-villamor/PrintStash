"""An announcement is believed only about the address it came from."""

from __future__ import annotations

import asyncio
import socket

import pytest

from printstash_core.printers.discovery import bambu
from printstash_core.printers.discovery.models import PrinterSighting
from printstash_core.printers.models import ProviderId
from printstash_core_testkit.mock_announcements import bambu_notify

SOURCE = "127.0.0.1"


class TestBambuAnnouncement:
    def test_reads_the_printer_description(self):
        found = bambu.bambu_announcement(bambu_notify(), SOURCE)

        assert found is not None
        assert found.provider_id is ProviderId.BAMBU_LAN
        assert (found.identity, found.serial) == ("01P00A000000001",) * 2
        assert (found.name, found.model) == ("Workshop P1S", "Bambu Lab P1S")
        assert found.address == SOURCE

    @pytest.mark.parametrize(
        ("code", "model"),
        [
            ("BL-P001", "Bambu Lab X1 Carbon"),
            ("N7", "Bambu Lab P2S"),
            ("O1C2", "Bambu Lab H2C"),
        ],
    )
    def test_names_the_model_behind_an_announced_code(self, code, model):
        found = bambu.bambu_announcement(bambu_notify(model=code), SOURCE)

        assert found is not None
        assert found.model == model

    def test_leaves_an_unknown_model_unnamed(self):
        found = bambu.bambu_announcement(bambu_notify(model="Z9"), SOURCE)

        assert found is not None
        assert found.model is None

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("x" * 121, id="over-max"),
            pytest.param("P1S\u202egnp.exe", id="bidi"),
            pytest.param("P1S\x1b[31m", id="terminal-escape"),
        ],
    )
    def test_drops_a_name_not_fit_to_show(self, name):
        found = bambu.bambu_announcement(bambu_notify(name=name), SOURCE)

        assert found is not None
        assert found.name is None

    @pytest.mark.parametrize(
        "datagram",
        [
            pytest.param(bambu_notify(location="10.0.0.9"), id="other-address"),
            pytest.param(bambu_notify(location="http://127.0.0.1/"), id="url"),
            pytest.param(bambu_notify(serial="../../etc"), id="serial-with-path"),
            pytest.param(bambu_notify(serial="1" * 65), id="serial-over-max"),
            pytest.param(bambu_notify(device="upnp:rootdevice"), id="other-device"),
            pytest.param(b"M-SEARCH * HTTP/1.1\r\n\r\n", id="search"),
            pytest.param(b"NOTIFY \xff\xff", id="binary"),
            pytest.param(b"NOTIFY *\r\n" + b"a: b\r\n" * 99, id="too-many-headers"),
            pytest.param(b"", id="empty"),
        ],
    )
    def test_ignores_anything_else(self, datagram):
        assert bambu.bambu_announcement(datagram, SOURCE) is None


class TestListenForBambu:
    @pytest.mark.asyncio
    async def test_reports_a_printer_heard_during_the_window(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((SOURCE, 0))
            port = probe.getsockname()[1]
        heard: list[PrinterSighting] = []
        listening = asyncio.create_task(
            bambu.listen_for_bambu(
                heard.append, seconds=0.4, interfaces=[SOURCE], ports=[port]
            )
        )
        await asyncio.sleep(0.1)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as printer:
            printer.sendto(b"noise", (SOURCE, port))
            printer.sendto(bambu_notify(), (SOURCE, port))

        await listening

        assert [found.serial for found in heard] == ["01P00A000000001"]
