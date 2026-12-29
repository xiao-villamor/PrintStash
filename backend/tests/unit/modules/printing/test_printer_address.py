"""Whether a printer's configured address resolves, and why not when it does not.

The diagnostics endpoint runs this before talking to the printer. Its value is
the reason it reports: a ``.local`` name that cannot resolve inside a bridge
container is a different fix (use the IP) from a misspelled hostname, and both
differ from a printer that is merely off. The system resolver is stood in for
in every test; no lookup leaves the process.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import pytest
from printstash_core.printers import ProviderError

from app.db.models import PrinterProvider
from app.modules.printing import local_names, printer_address
from app.modules.printing.discovery import network
from app.modules.printing.printer_address import (
    AddressFailure,
    check_printer_address,
    printer_hostname,
)
from tests.factories import printer_config
from tests.fakes.discovery_network import FakeNetwork


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every name sent to the resolver; resolve all of them."""

    seen: list[str] = []

    async def resolve(host: str) -> object:
        seen.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", 0))]

    monkeypatch.setattr(printer_address, "_system_resolve", resolve)
    return seen


@pytest.fixture
def unresolvable(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str) -> object:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(printer_address, "_system_resolve", resolve)


@pytest.fixture
def lan() -> Iterator[FakeNetwork]:
    lan = FakeNetwork(names={"mk4.local": "192.168.1.50"})
    network.bind(lan)
    yield lan
    network.bind(None)


class TestLocalNames:
    def test_asks_once_for_a_while(self, lan: FakeNetwork) -> None:
        answers = {local_names.find(name) for name in ("mk4.local", "MK4.local.")}

        assert answers == {"192.168.1.50"}
        assert lan.asked == ["mk4.local"]

    @pytest.mark.parametrize(
        ("name", "after", "questions"),
        [
            pytest.param("mk4.local", 59, 1, id="found, reused"),
            pytest.param("mk4.local", 61, 2, id="found, too old"),
            pytest.param("off.local", 14, 1, id="missing, reused"),
            pytest.param("off.local", 16, 2, id="missing, too old"),
        ],
    )
    def test_asks_again_later(
        self,
        lan: FakeNetwork,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        after: int,
        questions: int,
    ) -> None:
        now = 1000.0
        monkeypatch.setattr(local_names, "monotonic", lambda: now)
        local_names.find(name)
        now += after
        local_names.find(name)

        assert len(lan.asked) == questions


class TestPrinterHostname:
    @pytest.mark.parametrize(
        ("provider", "field", "value", "expected"),
        [
            (
                PrinterProvider.MOONRAKER,
                "moonraker_url",
                "http://voron.local:7125",
                "voron.local",
            ),
            (
                PrinterProvider.PRUSALINK,
                "prusalink_url",
                "http://mk4.local/",
                "mk4.local",
            ),
            (
                PrinterProvider.OCTOPRINT,
                "octoprint_url",
                "https://octopi.lan/print/",
                "octopi.lan",
            ),
            (
                PrinterProvider.FLASHFORGE,
                "flashforge_url",
                "http://ad5x.local:8898",
                "ad5x.local",
            ),
            (
                PrinterProvider.CREALITY_LAN,
                "creality_url",
                "ws://k1.local:9999",
                "k1.local",
            ),
            (PrinterProvider.ULTIMAKER, "ultimaker_url", "http://um.local", "um.local"),
            (
                PrinterProvider.RAISE3D,
                "raise3d_url",
                "http://pro2.local:10800",
                "pro2.local",
            ),
            (PrinterProvider.DUET, "duet_url", "http://duet.local", "duet.local"),
            (PrinterProvider.BAMBU_LAN, "bambu_host", "192.168.1.50", "192.168.1.50"),
            (
                PrinterProvider.ELEGOO_CENTAURI,
                "elegoo_centauri_host",
                " cc1.local ",
                "cc1.local",
            ),
        ],
    )
    def test_reads_the_host_from_the_provider_address_field(
        self, provider: PrinterProvider, field: str, value: str, expected: str
    ) -> None:
        address: dict[str, Any] = {field: value}
        printer = printer_config(provider=provider, **address)

        assert printer_hostname(printer) == expected

    def test_keeps_a_bare_ipv6_host_whole(self) -> None:
        printer = printer_config(
            provider=PrinterProvider.BAMBU_LAN, bambu_host="fe80::1"
        )

        assert printer_hostname(printer) == "fe80::1"

    def test_unwraps_a_bracketed_ipv6_url(self) -> None:
        printer = printer_config(moonraker_url="http://[fd00::5]:7125")

        assert printer_hostname(printer) == "fd00::5"

    def test_rejects_a_printer_without_an_address(self) -> None:
        printer = printer_config(moonraker_url="")

        with pytest.raises(ValueError, match="no address"):
            printer_hostname(printer)


class TestCheckPrinterAddress:
    @pytest.mark.asyncio
    async def test_accepts_an_ip_address_without_a_lookup(
        self, lookups: list[str]
    ) -> None:
        printer = printer_config(moonraker_url="http://192.168.1.50:7125")

        await check_printer_address(printer)

        assert lookups == []

    @pytest.mark.asyncio
    async def test_accepts_a_name_the_resolver_knows(self, lookups: list[str]) -> None:
        printer = printer_config(moonraker_url="http://voron.lan:7125")

        await check_printer_address(printer)

        assert lookups == ["voron.lan"]

    @pytest.mark.asyncio
    async def test_accepts_a_local_name_the_network_answers(
        self, unresolvable: None, lan: FakeNetwork
    ) -> None:
        printer = printer_config(moonraker_url="http://mk4.local:7125")

        await check_printer_address(printer)

        assert lan.asked == ["mk4.local"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("host", ["mk4.local", "MK4.LOCAL", "mk4.local."])
    async def test_names_an_unresolved_local_name_as_mdns(
        self, unresolvable: None, host: str
    ) -> None:
        printer = printer_config(moonraker_url=f"http://{host}:7125")

        with pytest.raises(ProviderError) as raised:
            await check_printer_address(printer)

        assert raised.value.code == AddressFailure.MDNS_HOST_UNRESOLVED.value
        assert raised.value.detail == host.lower()

    @pytest.mark.asyncio
    async def test_names_any_other_unresolved_name_as_unresolved(
        self, unresolvable: None
    ) -> None:
        printer = printer_config(moonraker_url="http://voron.lan:7125")

        with pytest.raises(ProviderError) as raised:
            await check_printer_address(printer)

        assert raised.value.code == AddressFailure.HOST_UNRESOLVED.value
        assert raised.value.detail == "voron.lan"
