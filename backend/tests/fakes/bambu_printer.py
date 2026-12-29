"""One emulated Bambu printer: MQTT commands and a memory card over real TLS.

Every client the application builds while it runs reaches this printer, so a
route is tested with the transport it uses in production.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from printstash_core.printers import bambu_storage

from app.modules.printing.bambu_adapter import BambuLanProvider
from tests.fakes.bambu_card import FakeCard, bambu_card
from tests.fakes.mock_bambu import FakeMqttClient, FakePanel, make_mqtt_factory
from tests.fakes.print_sim import PrintSim

SERIAL = "01P00A000000001"
ACCESS_CODE = "12345678"


@dataclass(frozen=True)
class EmulatedPrinter:
    provider: BambuLanProvider
    sim: PrintSim
    panel: FakePanel
    card: FakeCard
    wires: list[FakeMqttClient]

    def sent(self, section: str) -> list[dict[str, Any]]:
        """Every command of one section, from every connection."""
        return [
            body[section]
            for wire in self.wires
            for body in wire.published
            if section in body
        ]


@contextmanager
def emulated_printer(
    monkeypatch: pytest.MonkeyPatch, directory: Path, **behaviour: Any
) -> Iterator[EmulatedPrinter]:
    sim = PrintSim(total_mm=1000, total_seconds=100, print_seconds=60)
    panel = FakePanel(light=False, speed_level=2)
    factory, wires = make_mqtt_factory(sim, panel=panel, **behaviour)
    provider = BambuLanProvider(
        "127.0.0.1", SERIAL, ACCESS_CODE, mqtt_client_factory=factory
    )
    provider.answer_timeout = 0.05
    monkeypatch.setattr(BambuLanProvider, "from_config", lambda _config: provider)
    monkeypatch.setattr(bambu_storage, "_GOODBYE_SECONDS", 0.1)
    with bambu_card(directory) as card:
        monkeypatch.setattr(
            provider, "_ftps_client", card.reached_by(provider._ftps_client)
        )
        yield EmulatedPrinter(provider, sim, panel, card, wires)
